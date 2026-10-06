"""PTP/IP camera backend for iPhones, Android, and network cameras.

Supports:
- PTP over USB (iPhone, some cameras)
- PTP/IP over network (WiFi cameras, AI cameras)
- HTTP/RTSP streams (IP cameras)
"""
from __future__ import annotations

import io
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

from .base import Camera, CameraError, Shot


class PtpCamera(Camera):
    """PTP camera using gphoto2 with PTP-specific options."""
    
    def __init__(self, role: str, port: str, use_ptp_ip: bool = False):
        super().__init__(role)
        self.port = port
        self.use_ptp_ip = use_ptp_ip
        self._capabilities: Optional[dict] = None

    def status(self) -> dict:
        try:
            caps = self._get_capabilities()
            return {
                "role": self.role,
                "model": caps.get("model", "PTP Camera"),
                "port": self.port,
                "ok": True,
                "detail": f"PTP{' over IP' if self.use_ptp_ip else ''}",
            }
        except CameraError as e:
            return {"role": self.role, "model": "", "port": self.port, "ok": False, "detail": str(e)}

    def capture(self, scene: str | None = None) -> Shot:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "shot.jpg"
            start = time.perf_counter()
            
            # Try different capture methods
            cmd = self._build_capture_cmd(target)
            
            try:
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                raise CameraError(f"{self.role} camera: {exc}") from exc
            
            if result.returncode != 0 or not target.exists():
                # Fallback: try generic PTP capture
                fallback_cmd = self._build_fallback_cmd(target)
                try:
                    result = subprocess.run(fallback_cmd, capture_output=True, text=True, timeout=30)
                except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                    raise CameraError(f"{self.role} fallback: {exc}") from exc
                
                if result.returncode != 0 or not target.exists():
                    detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or ["no output"]
                    raise CameraError(f"{self.role} camera on {self.port} failed: {detail[0]}")
            
            elapsed = time.perf_counter() - start
            return Shot(self.role, target.read_bytes(), elapsed, f"{self.role}-{int(start)}.JPG")

    def _build_capture_cmd(self, target: Path) -> list[str]:
        """Build capture command based on connection type."""
        if self.use_ptp_ip:
            # PTP/IP network camera
            return [
                "gphoto2", "--port", f"ptpip:{self.port}",
                "--capture-image-and-download",
                "--filename", str(target), "--force-overwrite"
            ]
        else:
            # USB PTP
            return [
                "gphoto2", "--port", self.port,
                "--capture-image-and-download",
                "--filename", str(target), "--force-overwrite"
            ]

    def _build_fallback_cmd(self, target: Path) -> list[str]:
        """Fallback for cameras that don't support --capture-image-and-download."""
        if self.use_ptp_ip:
            return [
                "gphoto2", "--port", f"ptpip:{self.port}",
                "--get-all-files", "--filename", str(target), "--force-overwrite"
            ]
        else:
            return [
                "gphoto2", "--port", self.port,
                "--get-all-files", "--filename", str(target), "--force-overwrite"
            ]

    def _get_capabilities(self) -> dict:
        """Get camera capabilities."""
        if self._capabilities:
            return self._capabilities
        
        try:
            if self.use_ptp_ip:
                cmd = ["gphoto2", "--port", f"ptpip:{self.port}", "--summary"]
            else:
                cmd = ["gphoto2", "--port", self.port, "--summary"]
            
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                # Parse summary for model info
                for line in result.stdout.splitlines():
                    if "Model" in line and ":" in line:
                        self._capabilities = {"model": line.split(":", 1)[1].strip()}
                        return self._capabilities
        except Exception:
            pass
        
        self._capabilities = {"model": "PTP Camera"}
        return self._capabilities


class HttpCamera(Camera):
    """HTTP/RTSP camera for IP cameras, AI cameras, webcams."""
    
    def __init__(self, role: str, url: str, auth: Optional[tuple] = None):
        super().__init__(role)
        self.url = url
        self.auth = auth
        self._session = None

    def status(self) -> dict:
        try:
            import requests
            resp = requests.get(self.url, auth=self.auth, timeout=5, stream=True)
            ok = resp.status_code == 200
            return {
                "role": self.role,
                "model": f"HTTP Camera ({self.url[:50]})",
                "port": self.url,
                "ok": ok,
                "detail": "HTTP/RTSP stream" if ok else f"HTTP {resp.status_code}",
            }
        except Exception as e:
            return {"role": self.role, "model": "", "port": self.url, "ok": False, "detail": str(e)}

    def capture(self, scene: str | None = None) -> Shot:
        import requests
        start = time.perf_counter()
        
        try:
            resp = requests.get(self.url, auth=self.auth, timeout=15, stream=True)
            resp.raise_for_status()
            
            # Read image data
            img_data = resp.content
            if not img_data:
                raise CameraError("Empty response from camera")
            
            elapsed = time.perf_counter() - start
            return Shot(self.role, img_data, elapsed, f"{self.role}-{int(start)}.JPG")
            
        except Exception as e:
            raise CameraError(f"HTTP capture failed: {e}") from e


class UsbVideoCamera(Camera):
    """Linux v4l2 / macOS AVFoundation / Windows DirectShow camera."""
    
    def __init__(self, role: str, device: str = "/dev/video0"):
        super().__init__(role)
        self.device = device

    def status(self) -> dict:
        import os
        exists = os.path.exists(self.device)
        return {
            "role": self.role,
            "model": f"Video Device ({self.device})",
            "port": self.device,
            "ok": exists,
            "detail": "V4L2/AVFoundation" if exists else "Device not found",
        }

    def capture(self, scene: str | None = None) -> Shot:
        import cv2
        start = time.perf_counter()
        
        cap = cv2.VideoCapture(self.device)
        if not cap.isOpened():
            raise CameraError(f"Cannot open video device {self.device}")
        
        # Set resolution if possible
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 6000)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 4000)
        
        ret, frame = cap.read()
        cap.release()
        
        if not ret or frame is None:
            raise CameraError("Failed to capture frame")
        
        # Encode as JPEG
        import numpy as np
        _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        img_data = buf.tobytes()
        
        elapsed = time.perf_counter() - start
        return Shot(self.role, img_data, elapsed, f"{self.role}-{int(start)}.JPG")


def detect_ptp_cameras() -> list[tuple[str, str]]:
    """Detect PTP cameras (USB and network)."""
    cameras = []
    
    # USB PTP
    try:
        out = subprocess.run(["gphoto2", "--auto-detect"], capture_output=True, text=True, timeout=15)
        for line in out.stdout.splitlines()[2:]:
            import re
            m = re.match(r"^(.*?)\s{2,}(usb:\d+,\d+)\s*$", line.strip())
            if m:
                cameras.append((m.group(1).strip(), m.group(2)))
    except Exception:
        pass
    
    # Network PTP/IP (bonjour/avahi)
    try:
        out = subprocess.run(["avahi-browse", "-t", "-r", "_ptp._tcp"], 
                           capture_output=True, text=True, timeout=10)
        # Parse avahi output for PTP/IP cameras
        # Format: = wlan0 IPv4 Camera Name _ptp._tcp local hostname port
        for line in out.stdout.splitlines():
            if "= " in line and "_ptp._tcp" in line:
                parts = line.split()
                if len(parts) >= 8:
                    name = " ".join(parts[7:-3])
                    host = parts[-3]
                    port = parts[-2]
                    cameras.append((name, f"{host}:{port}"))
    except Exception:
        pass
    
    return cameras