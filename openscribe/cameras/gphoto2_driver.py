"""gphoto2 backend. Calls the gphoto2 command line tool, one process per shot.

NOT YET TESTED ON HARDWARE. Scribe3 drives Sony A6000/A6300/A7R II, Nikon J3-5 and
Canon EOS 5D Mark II through gphoto2 2.5.10 / libgphoto2 0.12.0; use those versions
as the baseline when validating a body here.

Cameras are bound to roles by USB port (for example usb:001,008). Ports can change
when a cable is replugged, so the Settings page should always show the bound ports.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .base import Camera, CameraError, Shot


def release_macos_ptp() -> None:
    """On macOS, launchd spawns ptpcamerad / mscamerad-xpc which claim USB PTP devices (-53)."""
    if sys.platform != "darwin":
        return
    for proc in ("ptpcamerad", "mscamerad-xpc"):
        subprocess.run(["pkill", "-9", "-x", proc], capture_output=True)


_SUMMARY_KEYS = ("cameramodel", "manufacturer", "serialnumber", "deviceversion", "batterylevel")
_CONTROL_KEYS = ("imageformat", "iso", "shutterspeed", "aperture", "f-number", "whitebalance",
                 "focusmode", "exposurecompensation", "drivemode", "capturetarget", "artist", "copyright")


def parse_gphoto2_config(text: str) -> list[dict]:
    """Parse ``gphoto2 --list-all-config`` output into widget dicts."""
    widgets: list[dict] = []
    cur: dict | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "END":
            if cur:
                widgets.append(cur)
                cur = None
            continue
        if line.startswith("/"):
            if cur:
                widgets.append(cur)
            cur = {"path": line, "key": line.rsplit("/", 1)[-1].lower(),
                   "label": line.rsplit("/", 1)[-1], "type": "TEXT",
                   "readonly": False, "current": "", "choices": []}
            continue
        if not cur:
            continue
        if line.startswith("Label:"):
            cur["label"] = line[6:].strip()
        elif line.startswith("Readonly:"):
            cur["readonly"] = line[9:].strip() == "1"
        elif line.startswith("Type:"):
            cur["type"] = line[5:].strip()
        elif line.startswith("Current:"):
            cur["current"] = line[8:].strip()
        elif line.startswith("Choice:"):
            parts = line[7:].strip().split(" ", 1)
            cur["choices"].append(parts[1] if len(parts) > 1 else parts[0])
    if cur:
        widgets.append(cur)
    return widgets


def _port_arg(port: str, ptp_ip: bool = False) -> str:
    return f"ptpip:{port}" if ptp_ip and not port.startswith("ptpip:") else port


def _run_gphoto2(args: list[str], ptp_ip: bool = False, timeout: int = 20) -> subprocess.CompletedProcess:
    cmd = ["gphoto2", *args]
    run = None
    for attempt in range(2):
        if not ptp_ip:
            release_macos_ptp()
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise CameraError(f"gphoto2 failed: {exc}") from exc
        if run.returncode == 0:
            return run
        err = run.stderr or run.stdout
        if attempt == 0 and not ptp_ip and sys.platform == "darwin" and "Could not claim the USB device" in err:
            continue
        detail = err.strip().splitlines()[-1:] or ["gphoto2 error"]
        raise CameraError(detail[0])
    return run


def read_camera_config(port: str, ptp_ip: bool = False) -> dict:
    """Pull live configuration widgets from a connected gphoto2/PTP camera."""
    run = _run_gphoto2(["--port", _port_arg(port, ptp_ip), "--list-all-config"], ptp_ip=ptp_ip, timeout=25)
    widgets = parse_gphoto2_config(run.stdout)
    summary = []
    controls = []
    seen_summary = set()
    for w in widgets:
        if w["key"] in _SUMMARY_KEYS and w["key"] not in seen_summary:
            seen_summary.add(w["key"])
            summary.append({"key": w["key"], "label": w["label"], "value": w["current"]})
        elif (w["path"].startswith(("/main/imgsettings/", "/main/capturesettings/"))
              or w["key"] in _CONTROL_KEYS) and w["type"] in ("RADIO", "MENU", "TEXT", "TOGGLE"):
            controls.append({
                "path": w["path"], "key": w["key"], "label": w["label"],
                "type": w["type"], "readonly": w["readonly"],
                "current": w["current"], "choices": w["choices"],
            })
    # Sort preferred capture/image controls first
    order = {k: i for i, k in enumerate(_CONTROL_KEYS)}
    controls.sort(key=lambda c: (order.get(c["key"], 999), c["label"]))
    return {"port": port, "summary": summary, "controls": controls, "total": len(widgets)}


def write_camera_config(port: str, path: str, value: str, ptp_ip: bool = False) -> None:
    """Set one gphoto2 configuration widget on a connected camera."""
    if not path.startswith("/main/"):
        raise CameraError("Invalid camera config path")
    _run_gphoto2(["--port", _port_arg(port, ptp_ip), "--set-config", f"{path}={value}"], ptp_ip=ptp_ip, timeout=20)


_DETECT_CACHE: tuple[float, list] = (0.0, [])
_DETECT_TTL = 5.0  # seconds; status checks for three cameras share one auto-detect


def detect_cameras(fresh: bool = False) -> list[tuple[str, str]]:
    """Return [(model, port)] from `gphoto2 --auto-detect`."""
    global _DETECT_CACHE
    if not fresh and time.monotonic() - _DETECT_CACHE[0] < _DETECT_TTL:
        return _DETECT_CACHE[1]
    try:
        out = subprocess.run(["gphoto2", "--auto-detect"], capture_output=True, text=True, timeout=15)
    except FileNotFoundError as exc:
        raise CameraError("gphoto2 is not installed (sudo apt install gphoto2)") from exc
    except subprocess.TimeoutExpired as exc:
        raise CameraError("gphoto2 --auto-detect timed out; check the USB connections") from exc
    found = []
    for line in out.stdout.splitlines()[2:]:
        m = re.match(r"^(.*?)\s{2,}(usb:\d+,\d+)\s*$", line.strip())
        if m:
            found.append((m.group(1).strip(), m.group(2)))
    _DETECT_CACHE = (time.monotonic(), found)
    return found


class Gphoto2Camera(Camera):
    def __init__(self, role: str, port: str):
        super().__init__(role)
        self.port = port

    def status(self) -> dict:
        try:
            ports = {p: model for model, p in detect_cameras()}
        except CameraError as exc:
            return {"role": self.role, "model": "", "port": self.port, "ok": False, "detail": str(exc)}
        ok = self.port in ports
        return {
            "role": self.role,
            "model": ports.get(self.port, ""),
            "port": self.port,
            "ok": ok,
            "detail": "" if ok else f"No camera on {self.port}",
        }

    def capture(self, scene: str | None = None) -> Shot:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "shot.jpg"
            start = time.perf_counter()
            cmd = ["gphoto2", "--port", self.port, "--capture-image-and-download",
                   "--filename", str(target), "--force-overwrite"]
            run = None
            for attempt in range(2):
                release_macos_ptp()
                try:
                    run = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    raise CameraError(f"{self.role} camera: {exc}") from exc
                if run.returncode == 0 and target.exists():
                    break
                err_text = (run.stderr or run.stdout)
                if attempt == 0 and sys.platform == "darwin" and "Could not claim the USB device" in err_text:
                    continue
                detail = err_text.strip().splitlines()[-1:] or ["no output"]
                raise CameraError(f"{self.role} camera on {self.port} failed: {detail[0]}")
            elapsed = time.perf_counter() - start
            return Shot(self.role, target.read_bytes(), elapsed, f"{self.role}-{int(start)}.JPG")
