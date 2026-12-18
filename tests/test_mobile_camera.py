"""Mobile phone browser camera (/camera) and video device index support."""
import io
import threading
import time

from PIL import Image

from openscribe.cameras.ptp_camera import UsbVideoCamera
from conftest import signed_in_client


def _tiny_jpeg(color=(120, 80, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, "JPEG")
    return buf.getvalue()


def test_mobile_camera_auth_test_shot_and_spread(tmp_path):
    client = signed_in_client(tmp_path)
    st_info = client.get("/api/station").json()
    token = st_info["camera_token"]
    assert token

    # Mobile camera page loads; API routes require valid camera token (or signed-in session)
    assert client.get("/camera").status_code == 200
    anon = client.app
    from fastapi.testclient import TestClient
    no_auth = TestClient(anon, headers={"X-OpenScribe": "1"})
    assert no_auth.get("/api/mobile-camera/left/wait?token=wrong&timeout=1").status_code == 401
    assert no_auth.post("/api/mobile-camera/left/shot/bad?token=wrong", content=b"x").status_code == 401

    # Save left & right as mobile cameras
    put = client.put("/api/station", json={"cameras": {
        "left": {"backend": "mobile", "port": "left"},
        "right": {"backend": "mobile", "port": "right"},
    }})
    assert put.status_code == 200

    # Spin up two simulated phone pollers for left & right using the pairing token
    stop = threading.Event()
    errors = []

    def phone_loop(channel: str, color):
        c = TestClient(client.app, headers={"X-OpenScribe": "1"})
        while not stop.is_set():
            r = c.get(f"/api/mobile-camera/{channel}/wait", params={"token": token, "label": f"Phone {channel}", "timeout": 1.5})
            if r.status_code != 200:
                errors.append((channel, r.status_code, r.text))
                break
            cid = r.json().get("capture_id")
            if cid:
                up = c.post(f"/api/mobile-camera/{channel}/shot/{cid}", params={"token": token}, content=_tiny_jpeg(color))
                if up.status_code != 200:
                    errors.append((channel, up.status_code, up.text))
                    break

    t_left = threading.Thread(target=phone_loop, args=("left", (200, 10, 10)), daemon=True)
    t_right = threading.Thread(target=phone_loop, args=("right", (10, 10, 200)), daemon=True)
    t_left.start()
    t_right.start()
    try:
        # Wait briefly for phones to register on /wait
        deadline = time.time() + 5
        while time.time() < deadline:
            cams = {c["role"]: c for c in client.get("/api/cameras").json()}
            if cams["left"]["ok"] and cams["right"]["ok"]:
                break
            time.sleep(0.05)
        assert cams["left"]["ok"] and cams["right"]["ok"]

        # Detect includes connected mobile phones
        found = client.get("/api/station/cameras/detect").json()["cameras"]
        assert any(c["backend"] == "mobile" and c["port"] == "left" for c in found)

        # Test shot works
        shot = client.post("/api/station/cameras/test", json={"role": "left", "config": {"backend": "mobile", "port": "left", "rotation": -90}})
        assert shot.status_code == 200 and shot.json()["ok"] is True

        # Shoot a real spread using both phones in parallel
        assert client.post("/api/items", json={"identifier": "sok.mobile.0001", "title": "Mobile Book"}).status_code == 201
        spread = client.post("/api/items/sok.mobile.0001/shoot")
        assert spread.status_code == 200 and len(spread.json()) == 2
        assert not errors
    finally:
        stop.set()
        t_left.join(timeout=3)
        t_right.join(timeout=3)


def test_usb_video_camera_accepts_numeric_index():
    cam = UsbVideoCamera("left", "0")
    assert cam._source() == 0
    assert UsbVideoCamera("left", "/dev/video0")._source() == "/dev/video0"


def test_gphoto2_releases_macos_ptp_and_retries_on_claim_error(monkeypatch):
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from openscribe.cameras import gphoto2_driver

    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")

    def fake_run(cmd, capture_output=True, text=True, timeout=30):
        calls.append(cmd)
        if cmd[0] == "pkill":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        gphoto_calls = [c for c in calls if c[0] == "gphoto2"]
        if len(gphoto_calls) == 1:
            return SimpleNamespace(returncode=1, stdout="", stderr="*** Error (-53: 'Could not claim the USB device') ***")
        target = Path(cmd[cmd.index("--filename") + 1])
        target.write_bytes(_tiny_jpeg())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(gphoto2_driver.subprocess, "run", fake_run)
    shot = gphoto2_driver.Gphoto2Camera("left", "usb:002,003").capture()
    assert len([c for c in calls if c[0] == "gphoto2"]) == 2
    assert any(c[:3] == ["pkill", "-9", "-x"] for c in calls)
    assert shot.jpeg.startswith(b"\xff\xd8")


def test_pull_and_set_gphoto2_camera_config(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from openscribe.cameras import gphoto2_driver

    sample = """/main/status/cameramodel
Label: Camera Model
Readonly: 1
Type: TEXT
Current: Canon EOS M50m2
END
/main/status/batterylevel
Label: Battery Level
Readonly: 1
Type: TEXT
Current: 100%
END
/main/imgsettings/imageformat
Label: Image Format
Readonly: 0
Type: RADIO
Current: Large Fine JPEG
Choice: 0 Large Fine JPEG
Choice: 1 RAW
END
"""
    monkeypatch.setattr(gphoto2_driver, "release_macos_ptp", lambda: None)
    set_calls = []

    def fake_run(cmd, capture_output=True, text=True, timeout=25):
        if "--list-all-config" in cmd:
            return SimpleNamespace(returncode=0, stdout=sample, stderr="")
        if "--set-config" in cmd:
            set_calls.append(cmd[cmd.index("--set-config") + 1])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(gphoto2_driver.subprocess, "run", fake_run)
    client = signed_in_client(tmp_path)
    got = client.post("/api/station/cameras/config", json={"role": "left", "config": {"backend": "gphoto2", "port": "usb:002,003"}})
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["summary"][0]["value"] == "Canon EOS M50m2"
    assert body["controls"][0]["choices"] == ["Large Fine JPEG", "RAW"]

    upd = client.post("/api/station/cameras/config/set", json={
        "role": "left", "config": {"backend": "gphoto2", "port": "usb:002,003"},
        "path": "/main/imgsettings/imageformat", "value": "Large Fine JPEG",
    })
    assert upd.status_code == 200
    assert set_calls == ["/main/imgsettings/imageformat=Large Fine JPEG"]


def test_camera_config_parity_check_and_sync(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from openscribe.cameras import gphoto2_driver
    configs = {
        "usb:002,003": {
            "/main/imgsettings/iso": ("ISO Speed", "RADIO", "400", ["100", "400", "800"]),
            "/main/capturesettings/shutterspeed": ("Shutter Speed", "RADIO", "1/125", ["1/60", "1/125", "1/250"]),
            "/main/imgsettings/whitebalance": ("White Balance", "RADIO", "Daylight", ["Auto", "Daylight"]),
        },
        "usb:002,004": {
            "/main/imgsettings/iso": ("ISO Speed", "RADIO", "800", ["100", "400", "800"]),
            "/main/capturesettings/shutterspeed": ("Shutter Speed", "RADIO", "1/60", ["1/60", "1/125", "1/250"]),
            "/main/imgsettings/whitebalance": ("White Balance", "RADIO", "Auto", ["Auto", "Daylight"]),
        },
    }

    def render_cfg(port):
        out = []
        for path, (label, kind, cur, choices) in configs[port].items():
            out.append(f"{path}\nLabel: {label}\nReadonly: 0\nType: {kind}\nCurrent: {cur}")
            for idx, c in enumerate(choices):
                out.append(f"Choice: {idx} {c}")
            out.append("END")
        return "\n".join(out)

    monkeypatch.setattr(gphoto2_driver, "release_macos_ptp", lambda: None)

    def fake_run(cmd, capture_output=True, text=True, timeout=25):
        if "--auto-detect" in cmd:
            return SimpleNamespace(returncode=0, stdout="Model\n---\nCanon M50m2   usb:002,003\nCanon M50m2   usb:002,004\n", stderr="")
        port = cmd[cmd.index("--port") + 1]
        if "--list-all-config" in cmd:
            return SimpleNamespace(returncode=0, stdout=render_cfg(port), stderr="")
        if "--set-config" in cmd:
            path, val = cmd[cmd.index("--set-config") + 1].split("=", 1)
            label, kind, _, choices = configs[port][path]
            configs[port][path] = (label, kind, val, choices)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(gphoto2_driver.subprocess, "run", fake_run)
    client = signed_in_client(tmp_path)
    st = client.get("/api/station").json()["settings"]
    st["cameras"]["left"] = {"backend": "gphoto2", "port": "usb:002,003", "rotation": -90, "ptp_ip": False, "http_auth": None}
    st["cameras"]["right"] = {"backend": "gphoto2", "port": "usb:002,004", "rotation": 90, "ptp_ip": False, "http_auth": None}
    assert client.put("/api/station", json=st).status_code == 200

    chk = client.post("/api/station/cameras/check-parity")
    assert chk.status_code == 200
    body = chk.json()
    assert body["ok"] is False and len(body["mismatches"]) == 3

    sync = client.post("/api/station/cameras/sync-config", json={"source_role": "left"})
    assert sync.status_code == 200
    sbody = sync.json()
    assert sbody["ok"] is True and sbody["parity"]["mismatches"] == []
    assert configs["usb:002,004"]["/main/imgsettings/iso"][2] == "400"
    assert configs["usb:002,004"]["/main/capturesettings/shutterspeed"][2] == "1/125"
    assert configs["usb:002,004"]["/main/imgsettings/whitebalance"][2] == "Daylight"

    # Mixed backends report mismatch when require_same_camera_config=True, and clear when disabled
    st["cameras"]["right"] = {"backend": "v4l2", "port": "0", "rotation": 90, "ptp_ip": False, "http_auth": None}
    assert client.put("/api/station", json=st).status_code == 200
    assert client.get("/api/config").json()["camera_parity"]["ok"] is False
    assert client.put("/api/station", json={"require_same_camera_config": False}).status_code == 200
    par_off = client.get("/api/config").json()["camera_parity"]
    assert par_off["ok"] is True and par_off["mismatches"] == [] and par_off["enforced"] is False


def test_optimize_cameras_during_calibration(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from openscribe.cameras import gphoto2_driver
    book_payload = {"identifier": "sok.cam.opt", "title": "Camera Optimization Test"}

    configs = {
        "usb:002,003": {
            "/main/imgsettings/iso": ("ISO Speed", "RADIO", "Auto", ["Auto", "100", "200", "400"]),
            "/main/imgsettings/imageformat": ("Image Format", "RADIO", "Medium Normal JPEG", ["Large Fine JPEG", "Medium Normal JPEG", "Small Fine JPEG", "RAW"]),
            "/main/imgsettings/whitebalance": ("White Balance", "RADIO", "Auto", ["Auto", "Daylight", "Tungsten"]),
            "/main/capturesettings/aperture": ("Aperture", "RADIO", "2.8", ["2.8", "4", "5.6", "8", "11"]),
            "/main/capturesettings/shutterspeed": ("Shutter Speed", "RADIO", "1/10", ["1/10", "1/30", "1/60", "1/100", "1/250"]),
            "/main/capturesettings/focusmode": ("Focus Mode", "RADIO", "Continuous", ["One Shot", "Continuous"]),
        },
        "usb:002,004": {
            "/main/imgsettings/iso": ("ISO Speed", "RADIO", "Auto", ["Auto", "100", "200", "400"]),
            "/main/imgsettings/imageformat": ("Image Format", "RADIO", "Large Fine JPEG", ["Large Fine JPEG", "Medium Normal JPEG"]),
            "/main/imgsettings/whitebalance": ("White Balance", "RADIO", "Auto", ["Auto", "Daylight"]),
            "/main/capturesettings/aperture": ("Aperture", "RADIO", "4", ["2.8", "4", "8"]),
            "/main/capturesettings/shutterspeed": ("Shutter Speed", "RADIO", "1/100", ["1/60", "1/100"]),
            "/main/capturesettings/focusmode": ("Focus Mode", "RADIO", "One Shot", ["One Shot", "Continuous"]),
        },
    }

    def render_cfg(port):
        out = []
        for path, (label, kind, cur, choices) in configs[port].items():
            out.append(f"{path}\nLabel: {label}\nReadonly: 0\nType: {kind}\nCurrent: {cur}")
            for idx, c in enumerate(choices):
                out.append(f"Choice: {idx} {c}")
            out.append("END")
        return "\n".join(out)

    monkeypatch.setattr(gphoto2_driver, "release_macos_ptp", lambda: None)

    def fake_run(cmd, capture_output=True, text=True, timeout=25):
        if "--auto-detect" in cmd:
            return SimpleNamespace(returncode=0, stdout="Model\n---\nCanon M50m2   usb:002,003\nCanon M50m2   usb:002,004\n", stderr="")
        port = cmd[cmd.index("--port") + 1]
        if "--list-all-config" in cmd:
            return SimpleNamespace(returncode=0, stdout=render_cfg(port), stderr="")
        if "--set-config" in cmd:
            path, val = cmd[cmd.index("--set-config") + 1].split("=", 1)
            label, kind, _, choices = configs[port][path]
            configs[port][path] = (label, kind, val, choices)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=1, stdout="", stderr="unexpected")

    monkeypatch.setattr(gphoto2_driver.subprocess, "run", fake_run)
    client = signed_in_client(tmp_path)
    st = client.get("/api/station").json()["settings"]
    st["cameras"]["left"] = {"backend": "gphoto2", "port": "usb:002,003", "rotation": -90, "ptp_ip": False, "http_auth": None}
    st["cameras"]["right"] = {"backend": "gphoto2", "port": "usb:002,004", "rotation": 90, "ptp_ip": False, "http_auth": None}
    assert client.put("/api/station", json=st).status_code == 200
    assert client.post("/api/items", json=book_payload).status_code == 201
    base = f"/api/items/{book_payload['identifier']}"

    # 1. Dry-run inspection recommends optimal archival settings without mutating cameras
    dry = client.post(f"{base}/optimize-cameras", json={"apply": False})
    assert dry.status_code == 200, dry.text
    lrecs = {r["key"]: r for r in dry.json()["plans"]["left"]["recommendations"]}
    assert lrecs["iso"]["recommended"] == "100"
    assert lrecs["imageformat"]["recommended"] == "Large Fine JPEG"
    assert lrecs["whitebalance"]["recommended"] == "Daylight"
    assert lrecs["aperture"]["recommended"] == "8"
    assert lrecs["shutterspeed"]["recommended"] == "1/100"
    assert lrecs["focusmode"]["recommended"] == "One Shot"
    assert configs["usb:002,003"]["/main/imgsettings/iso"][2] == "Auto"

    # 2. Apply optimization during book calibration -> both cameras updated cleanly & event recorded
    applied = client.post(f"{base}/optimize-cameras", json={"apply": True, "sync_to_left": True})
    assert applied.status_code == 200, applied.text
    assert applied.json()["parity"]["ok"] is True
    for port in ("usb:002,003", "usb:002,004"):
        assert configs[port]["/main/imgsettings/iso"][2] == "100"
        assert configs[port]["/main/imgsettings/imageformat"][2] == "Large Fine JPEG"
        assert configs[port]["/main/imgsettings/whitebalance"][2] == "Daylight"
        assert configs[port]["/main/capturesettings/aperture"][2] == "8"
        assert configs[port]["/main/capturesettings/shutterspeed"][2] == "1/100"
        assert configs[port]["/main/capturesettings/focusmode"][2] == "One Shot"
    assert any(e["event"] == "cameras_optimized" for e in client.get(f"{base}/history").json())

