"""Station settings vs book settings, reopen, and background JP2 conversion."""
import json
import sqlite3
import time
import zipfile
from xml.etree import ElementTree as ET

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from openscribe.app import create_app
from openscribe.config import Settings, SettingsError, load_settings
from openscribe.store import Store

BOOK = {"identifier": "sok.test.book0001", "title": "Settings Book", "operator": "om"}




def shoot(client, base, spreads):
    for _ in range(spreads):
        assert client.post(f"{base}/shoot").status_code == 200


def wait_jp2(client, base, total, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        jp2 = client.get(base).json()["jp2"]
        if jp2["ready"] == total:
            return jp2
        time.sleep(0.1)
    raise AssertionError(f"JP2 not ready: {jp2}")


# ---- station settings ------------------------------------------------------------

def test_station_settings_save_to_the_data_folder(client, tmp_path):
    put = client.put("/api/station", json={"scanner": "ttscribe20.sok.archive.org",
                                           "cameras": {"insert": {"rotation": 180}},
                                           "book_defaults": {"ppi": 400, "language": "Kan"}})
    assert put.status_code == 200, put.text
    saved = json.loads((tmp_path / "station.json").read_text())
    assert saved["scanner"] == "ttscribe20.sok.archive.org"
    assert saved["cameras"]["insert"]["rotation"] == 180
    assert saved["cameras"]["left"]["rotation"] == -90  # untouched roles keep their values
    assert saved["book_defaults"] == {"language": "Kan", "collection_set": "ServantsOfKnowledge-Print",
                                      "page_progression": "lr", "ppi": 400, "destination": "repub"}
    reloaded = load_settings(path="/nonexistent.json", data_dir=tmp_path)
    assert reloaded.scanner == "ttscribe20.sok.archive.org" and reloaded.default_rotation("insert") == 180


@pytest.mark.parametrize("bad", [
    {"cameras": {"left": {"rotation": 45}}},
    {"cameras": {"left": {"backend": "gphoto2", "port": None}}},
    {"cameras": {"top": {"backend": "simulated"}}},
    {"jp2_ratio": 0},
    {"book_defaults": {"ppi": 10}},
    {"book_defaults": {"collection_set": "Nope"}},
    {"book_defaults": {"destination": "invalid_dest"}},
    {"scanner": "  "},
    {"title": "a book field is not a station setting"},
])
def test_invalid_station_settings_are_rejected_and_nothing_changes(client, tmp_path, bad):
    before = client.get("/api/station").json()["settings"]
    assert client.put("/api/station", json=bad).status_code == 422
    assert client.get("/api/station").json()["settings"] == before
    assert not (tmp_path / "station.json").exists()


def test_station_camera_rotation_is_the_default_for_new_leaves(client):
    client.put("/api/station", json={"cameras": {"left": {"rotation": 0}, "insert": {"rotation": 270}}})
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    shoot(client, base, 1)
    insert = client.post(f"{base}/shoot-insert").json()
    leaves = client.get(base).json()["leaves"]
    assert [l["rotate_degree"] for l in leaves] == [0, 90, 270]
    assert insert["rotate_degree"] == 270


def test_legacy_config_file_is_migrated(tmp_path):
    cfg = tmp_path / "openscribe.json"
    cfg.write_text(json.dumps({"camera_backend": "gphoto2", "camera_ports": {"left": "usb:001,008", "right": "usb:001,007"},
                               "ppi": 300, "scanner": "ttscribe14.sok.archive.org"}))
    s = load_settings(path=str(cfg), data_dir=tmp_path / "data")
    assert (s.camera("left").backend, s.camera("left").port, s.camera("left").rotation) == ("gphoto2", "usb:001,008", -90)
    assert s.camera("insert").backend == "simulated"  # no port given for insert
    assert s.ppi == 300 and s.scanner == "ttscribe14.sok.archive.org"


def test_unknown_key_in_config_file_is_an_error(tmp_path):
    cfg = tmp_path / "openscribe.json"
    cfg.write_text(json.dumps({"scaner": "typo"}))
    with pytest.raises(SettingsError):
        load_settings(path=str(cfg), data_dir=tmp_path)


# ---- book settings ---------------------------------------------------------------

def test_new_book_takes_station_defaults_then_keeps_its_own(client):
    client.put("/api/station", json={"book_defaults": {"language": "Kan", "ppi": 400, "page_progression": "rl"}})
    made = client.post("/api/items", json=BOOK).json()
    assert (made["language"], made["ppi"], made["page_progression"]) == ("Kan", 400, "rl")
    client.put("/api/station", json={"book_defaults": {"language": "Eng", "ppi": 360}})
    book = client.get(f"/api/items/{BOOK['identifier']}").json()
    assert (book["language"], book["ppi"]) == ("Kan", 400)  # a station change does not touch existing books
    other = client.post("/api/items", json={**BOOK, "identifier": "sok.test.book0002", "ppi": 300}).json()
    assert other["ppi"] == 300 and other["language"] == "Eng"  # values on the form win over defaults


def test_book_details_edit_and_lock(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    edited = client.patch(base, json={"publisher": "Mysore Press", "date": "1921", "ppi": 400})
    assert edited.status_code == 200 and edited.json()["publisher"] == "Mysore Press"
    assert client.patch(base, json={"scanner": "x"}).status_code == 422  # station field, not a book field
    assert client.patch(base, json={"title": " "}).status_code == 422
    assert client.patch(base, json={"ppi": 5}).status_code == 422
    assert client.patch(base, json={"collection_set": "Nope"}).status_code == 422
    shoot(client, base, 2)
    client.post(f"{base}/finish")
    assert client.patch(base, json={"volume": "2"}).status_code == 200  # still editable before packaging
    client.post(f"{base}/package")
    locked = client.patch(base, json={"volume": "3"})
    assert locked.status_code == 409 and "Reopen" in locked.json()["detail"]

    pkg = client.get(base).json()
    meta = ET.parse(client.app.state.station.item_dir(BOOK["identifier"]) / "package" / f"{BOOK['identifier']}_meta.xml").getroot()
    assert meta.findtext("publisher") == "Mysore Press" and meta.findtext("date") == "1921" and meta.findtext("volume") == "2"
    assert meta.findtext("ppi") == "400" and pkg["ppi"] == 400


def test_book_ppi_goes_into_scandata(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json={**BOOK, "ppi": 300})
    shoot(client, base, 2)
    client.post(f"{base}/finish")
    zip_path = client.post(f"{base}/package").json()["zip"]
    with zipfile.ZipFile(zip_path) as zf:
        scandata = json.loads(zf.read("scandata.json"))
    assert scandata["bookData"]["ppi"] == 300 and scandata["pageData"]["2"]["ppi"] == 300


def test_old_database_gets_new_book_columns(tmp_path):
    db = tmp_path / "station.db"
    con = sqlite3.connect(db)
    con.executescript("""CREATE TABLE items (id TEXT PRIMARY KEY, identifier TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
        creator TEXT NOT NULL DEFAULT '', language TEXT NOT NULL DEFAULT 'Eng', collection_set TEXT NOT NULL,
        page_progression TEXT NOT NULL DEFAULT 'lr', operator TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
        created_at REAL NOT NULL, updated_at REAL NOT NULL);
        INSERT INTO items VALUES ('1','old.book','Old','','Eng','ServantsOfKnowledge','lr','','scribing',0,0);""")
    con.commit(); con.close()
    item = Store(db).get_item("old.book")
    assert item["ppi"] == 360 and item["publisher"] == ""


# ---- flow ---------------------------------------------------------------------

def test_reopen_discards_the_package_and_allows_more_pages(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    shoot(client, base, 2)
    assert client.post(f"{base}/reopen").status_code == 409  # still scribing
    client.post(f"{base}/finish")
    client.post(f"{base}/package")
    pkg_dir = client.app.state.station.item_dir(BOOK["identifier"]) / "package"
    assert pkg_dir.exists()
    reopened = client.post(f"{base}/reopen").json()
    assert reopened["state"] == "scribing" and not pkg_dir.exists()
    shoot(client, base, 1)
    qc = client.get(f"{base}/qc").json()
    assert any("middle of the book at leaf 3" in w for w in qc["warnings"])
    # the old closing spread is now in the middle of the book; retype it
    client.patch(f"{base}/leaves/2", json={"page_type": "Normal"})
    client.patch(f"{base}/leaves/3", json={"page_type": "Normal"})
    assert client.get(f"{base}/qc").json()["warnings"] == []
    assert client.post(f"{base}/finish").status_code == 200
    summary = client.post(f"{base}/package").json()
    assert summary["zip_files"] == 7
    events = [e["event"] for e in client.get(f"{base}/history").json()]
    assert "capture_resumed" in events and events.count("packaging_completed") == 2
    client.post(f"{base}/push")
    # Locally-queued books (no remote Repub job_id) can be reopened to fix/delete pages
    reopened_local = client.post(f"{base}/reopen")
    assert reopened_local.status_code == 200
    assert reopened_local.json()["state"] == "scribing"
    assert not pkg_dir.exists()
    assert not (client.app.state.station.local_books_dir() / BOOK["identifier"]).exists()
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    assert client.post(f"{base}/push").status_code == 200
    # Once submitted to a remote Repub job_id, reopen is blocked
    uid = client.app.state.station.store.get_item(BOOK["identifier"])["id"]
    client.app.state.station.store.set_repub_status(uid, repub_job_id="job-remote-1", repub_state="pending")
    assert client.post(f"{base}/reopen").status_code == 409  # submitted to Repub: no reopening


def test_no_free_form_state_changes(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    assert client.post(f"{base}/state", json={"state": "packaging_completed"}).status_code in (404, 405)


def test_background_jp2_is_reused_at_packaging(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    shoot(client, base, 2)
    client.post(f"{base}/shoot-insert")
    wait_jp2(client, base, 5)
    client.post(f"{base}/leaves/3/retake")  # the retaken leaf is converted again
    wait_jp2(client, base, 5)
    client.post(f"{base}/finish")
    summary = client.post(f"{base}/package").json()
    assert summary["jp2_reused"] == 5 and summary["jp2_converted"] == 0
    item_dir = client.app.state.station.item_dir(BOOK["identifier"])
    assert not (item_dir / "jp2").exists()  # the stack is cleaned after zipping, as on the scribe
    with zipfile.ZipFile(summary["zip"]) as zf:
        jp2s = sorted(n for n in zf.namelist() if n.endswith(".jp2"))
        assert jp2s == [f"{BOOK['identifier']}_jp2/{n:04d}.jp2" for n in range(5)]
        assert "scandata.json" in zf.namelist()
        assert not [n for n in zf.namelist() if n.endswith(".part")]


def test_stale_jp2_is_converted_again(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    shoot(client, base, 2)
    wait_jp2(client, base, 4)
    item_dir = client.app.state.station.item_dir(BOOK["identifier"])
    capture = item_dir / "capture" / "0002.jpg"
    later = time.time() + 5
    import os
    os.utime(capture, (later, later))  # the camera file is now newer than its JP2
    assert client.get(base).json()["jp2"]["ready"] == 3
    client.post(f"{base}/finish")
    summary = client.post(f"{base}/package").json()
    assert summary["jp2_reused"] == 3 and summary["jp2_converted"] == 1


def test_upright_image_follows_the_leaf_rotation(client):
    base = f"/api/items/{BOOK['identifier']}"
    client.post("/api/items", json=BOOK)
    shoot(client, base, 2)
    import io
    raw = Image.open(client.app.state.station.item_dir(BOOK["identifier"]) / "capture" / "0002.jpg")
    turned = Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content))
    assert raw.size == (300, 200) and turned.size == (200, 300)  # -90: landscape frame, portrait page
    client.patch(f"{base}/leaves/2", json={"rotate_degree": 0})
    assert Image.open(io.BytesIO(client.get(f"{base}/leaves/2/image").content)).size == (300, 200)


def test_camera_test_shot_and_detect(client):
    import base64, io
    shot = client.post("/api/station/cameras/test", json={"role": "insert", "config": {"backend": "simulated", "rotation": 0}})
    assert shot.status_code == 200 and shot.json()["jpeg_base64"]
    assert shot.json()["width"] == 300 and shot.json()["height"] == 200 and shot.json()["rotation"] == 0
    shot_rot = client.post("/api/station/cameras/test", json={"role": "right", "config": {"backend": "simulated", "rotation": -90}})
    assert shot_rot.status_code == 200
    rd = shot_rot.json()
    assert rd["rotation"] == -90 and rd["width"] == 200 and rd["height"] == 300
    assert Image.open(io.BytesIO(base64.b64decode(rd["jpeg_base64"]))).size == (200, 300)
    bad = client.post("/api/station/cameras/test", json={"role": "left", "config": {"backend": "gphoto2"}})
    assert bad.status_code == 422  # gphoto2 needs a port
    detect = client.get("/api/station/cameras/detect").json()
    assert "cameras" in detect and "problems" in detect
    cams = client.get("/api/cameras").json()
    assert all(c["simulated"] is True and c["port"] == "sim" for c in cams)
    prev = client.post("/api/cameras/right/preview")
    assert prev.status_code == 200
    pd = prev.json()
    assert pd["ok"] and pd["role"] == "right" and pd["width"] > 0 and pd["height"] > 0
    assert pd["blur_score"] >= 0 and pd["jpeg_base64"]
    assert client.post("/api/cameras/unknown/preview").status_code == 422


def test_station_system_info_and_scanner_env(client, tmp_path, monkeypatch):
    from openscribe.config import load_settings
    monkeypatch.setenv("OPENSCRIBE_SCANNER", "ttscribe42.local")
    cfg = load_settings(data_dir=tmp_path / "env-test")
    assert cfg.scanner == "ttscribe42.local"

    res = client.get("/api/station/system-info")
    assert res.status_code == 200
    data = res.json()
    assert "host" in data and data["host"]["python"]
    tool_ids = {t["id"] for t in data["tools"]}
    assert {"gphoto2", "tesseract", "pymupdf", "opencv", "pillow", "openssl"}.issubset(tool_ids)
    svc_ids = {s["id"] for s in data["services"]}
    assert {"sqlite", "host_entry", "jp2_pool", "ocr_pool", "cameras", "portal_sync", "repub"}.issubset(svc_ids)
    # Agents cannot inspect admin system-info
    assert client.get("/api/station/diagnostics").status_code == 200

    from openscribe.diagnostics import camera_troubleshoot_hint
    docker_hint = camera_troubleshoot_hint(
        "gphoto2",
        "left camera on usb:003,067 failed: An error occurred in the io-library ('Could not find the requested device on the USB port'): No error description available",
        containerized=True,
    )
    assert "docker-compose.usb.yml" in docker_hint
    native_hint = camera_troubleshoot_hint(
        "gphoto2",
        "left camera on usb:003,067 failed: An error occurred in the io-library ('Could not find the requested device on the USB port')",
        containerized=False,
    )
    assert "Detect cameras" in native_hint


def test_unhandled_server_error_returns_json_detail(tmp_path):
    from fastapi.testclient import TestClient
    from openscribe.app import create_app
    from openscribe.config import Settings
    from tests.conftest import ADMIN
    app = create_app(Settings(data_dir=tmp_path / "err", sim_size=(300, 200)))
    with TestClient(app, headers={"X-OpenScribe": "1"}, raise_server_exceptions=False) as c:
        c.post("/api/auth/setup", json=ADMIN)
        def boom(*a, **kw):
            raise RuntimeError("simulated disk failure")
        app.state.station.create_item = boom
        r = c.post("/api/items", json={"identifier": "sok.err.test", "title": "Err"})
        assert r.status_code == 500
        assert "Server error (RuntimeError" in r.json()["detail"]
        assert "simulated disk failure" in r.json()["detail"]


def test_model_dict_supports_pydantic_v1_and_v2():
    from openscribe.app import NewItem, _model_dict
    m = NewItem(identifier="sok.v1.test", title="T")
    assert _model_dict(m)["identifier"] == "sok.v1.test"

    class V1Like:
        def dict(self):
            return {"identifier": "sok.v1.compat", "title": "V1"}

    assert _model_dict(V1Like()) == {"identifier": "sok.v1.compat", "title": "V1"}


def test_jp2_detection_initializes_pillow():
    import subprocess, sys
    out = subprocess.check_output(
        [sys.executable, "-c", "from PIL import Image; assert not Image.SAVE; from openscribe.diagnostics import _pillow_jp2_available; assert _pillow_jp2_available() is True; assert 'JPEG2000' in Image.SAVE; print('OK')"],
        text=True,
    )
    assert out.strip() == "OK"


def test_qa_light_check_ignores_dark_cradle_margins(tmp_path):
    from PIL import Image, ImageDraw
    from openscribe.config import Settings
    from openscribe.service import Station
    import numpy as np
    st = Station(Settings(data_dir=tmp_path / "qa-light", jp2_workers=1))
    # Simulate an uncropped black platen (velvet ~20) with a bright top edge rail & small shifted book page (like Left L20)
    im = Image.new("RGB", (800, 1200), (20, 20, 20))
    draw = ImageDraw.Draw(im)
    draw.rectangle([0, 0, 800, 35], fill=(210, 210, 210))  # bright outer cradle bar at top
    draw.rectangle([380, 280, 680, 760], fill=(220, 220, 215))  # shifted small digest page
    p = tmp_path / "shifted.jpg"
    im.save(p, format="JPEG", quality=92)
    bgr = np.array(im)[:, :, ::-1].copy()
    box = st._detect_crop(bgr)
    assert box is not None
    assert 350 <= box[0] <= 410 and 260 <= box[1] <= 310
    assert 650 <= box[2] <= 700 and 730 <= box[3] <= 780
    notes, mean_luma, _ = st._evaluate_leaf_qa(p, 0, "Normal", 200.0, auto_actions=[])
    assert mean_luma >= 180.0
    assert not any(n["code"] == "uneven_lighting" for n in notes)


def test_allowed_collection_sets_and_defaults(client):
    all_sets = client.get("/api/config").json()["all_collection_sets"]
    assert len(all_sets) >= 2
    first_name = all_sets[0]["name"]
    second_name = all_sets[1]["name"]

    # Disallow all but first_name -> default must be in allowed sets
    bad = client.put("/api/station", json={"allowed_collection_sets": [second_name], "book_defaults": {"collection_set": first_name}})
    assert bad.status_code == 422

    # Allow first_name and second_name with second_name as station default
    ok = client.put("/api/station", json={"allowed_collection_sets": [first_name, second_name], "book_defaults": {"collection_set": second_name}})
    assert ok.status_code == 200
    cfg = client.get("/api/config").json()
    assert [c["name"] for c in cfg["collection_sets"]] == [first_name, second_name]
    assert len(cfg["all_collection_sets"]) >= len(cfg["collection_sets"])
    assert client.get("/api/station").json()["settings"]["book_defaults"]["collection_set"] == second_name

    # Book without collection_set uses station default; operator can override to another allowed collection
    b_def = client.post("/api/items", json={"identifier": "acs-default-book", "title": "Default Collection"})
    assert b_def.status_code == 201 and b_def.json()["collection_set"] == second_name
    b_chg = client.post("/api/items", json={"identifier": "acs-override-book", "title": "Allowed Override", "collection_set": first_name})
    assert b_chg.status_code == 201 and b_chg.json()["collection_set"] == first_name

    # Restrict strictly to second_name -> first_name is now blocked for new books, while existing b_chg keeps working
    assert client.put("/api/station", json={"allowed_collection_sets": [second_name], "book_defaults": {"collection_set": second_name}}).status_code == 200
    assert client.post("/api/items", json={"identifier": "acs-blocked-book", "title": "Disallowed", "collection_set": first_name}).status_code == 422
    assert client.patch("/api/items/acs-override-book", json={"title": "Still Editable"}).status_code == 200

    # Scanning type default can be saved from capture-pipeline or station update and inherited by new books
    assert client.post("/api/station/capture-pipeline", json={"scan_mode": "folio"}).status_code == 200
    b_fol = client.post("/api/items", json={"identifier": "acs-folio-default", "title": "Folio Default"})
    assert b_fol.status_code == 201
    assert client.get("/api/items/acs-folio-default").json()["effective_scan_mode"] == "folio"


def test_desktop_shortcut_url_tray_and_tray_helpers(tmp_path):
    from openscribe.__main__ import create_desktop_shortcut
    from openscribe.tray import fetch_station_status, format_status_line, make_tray_icon

    p_url = create_desktop_shortcut(tmp_path, platform_name="linux", url="https://portal.opensok.com", name="SOK OpenScribe Portal")
    txt = p_url.read_text()
    assert "Name=SOK OpenScribe Portal" in txt
    assert "app --url https://portal.opensok.com --title 'SOK OpenScribe Portal'" in txt

    t_lin = create_desktop_shortcut(tmp_path, platform_name="linux", url="http://127.0.0.1:8001", tray=True)
    assert "tray --url http://127.0.0.1:8001" in t_lin.read_text()

    t_mac = create_desktop_shortcut(tmp_path / "mac", platform_name="darwin", url="http://127.0.0.1:8001", name="SOK Portal")
    assert (t_mac / "Contents" / "MacOS" / "OpenScribe").exists()

    off = fetch_station_status("http://127.0.0.1:1")
    assert off["online"] is False and format_status_line(off) == "Status: Station offline"
    assert format_status_line({"online": True, "scanner": "ttscribe08", "portal_enrolled": True, "portal_online": True}) == "Online · ttscribe08 · Portal ok"
    im = make_tray_icon(online=True, size=64)
    assert im.size == (64, 64)
    from openscribe.tray import detect_camera_summary
    assert detect_camera_summary(None).startswith("Cameras:")


def test_station_disk_usage_warning_at_80_pct(client, monkeypatch):
    from collections import namedtuple
    import shutil
    from openscribe.diagnostics import collect_disk_status

    Usage = namedtuple("usage", ["total", "used", "free"])
    gb = 1024 ** 3

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(100 * gb, 79 * gb, 21 * gb))
    ok = collect_disk_status(client.app.state.station.root)
    assert ok["used_pct"] == 79.0 and ok["high_usage"] is False and ok["message"] == ""

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: Usage(100 * gb, 83 * gb, 17 * gb))
    st = client.get("/api/auth/status").json()["disk"]
    assert st["used_pct"] == 83.0 and st["high_usage"] is True and st["critical"] is False
    assert "admin" in st["message"].lower()
    assert "package" in st["message"].lower() and "sync" in st["message"].lower()

    cfg_disk = client.get("/api/config").json()["disk"]
    assert cfg_disk["high_usage"] is True and cfg_disk["free_gb"] == 17.0

    chk = client.get("/api/station/scribe-check").json()
    assert chk["disk_used_pct"] == 83.0 and chk["disk_high"] is True

