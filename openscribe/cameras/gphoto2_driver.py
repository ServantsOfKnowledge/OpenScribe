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
import tempfile
import time
from pathlib import Path

from .base import Camera, CameraError, Shot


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
            try:
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                raise CameraError(f"{self.role} camera: {exc}") from exc
            if run.returncode != 0 or not target.exists():
                detail = (run.stderr or run.stdout).strip().splitlines()[-1:] or ["no output"]
                raise CameraError(f"{self.role} camera on {self.port} failed: {detail[0]}")
            elapsed = time.perf_counter() - start
            return Shot(self.role, target.read_bytes(), elapsed, f"{self.role}-{int(start)}.JPG")
