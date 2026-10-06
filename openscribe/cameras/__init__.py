from __future__ import annotations

from ..config import ROLES, Settings
from .base import Camera, CameraError, CameraRig, Shot
from .gphoto2_driver import Gphoto2Camera, detect_cameras
from .simulated import SimulatedCamera

__all__ = ["Camera", "CameraError", "CameraRig", "Shot", "build_rig", "detect_cameras"]


def build_rig(settings: Settings) -> CameraRig:
    if settings.camera_backend == "simulated":
        return CameraRig({r: SimulatedCamera(r, settings.sim_size) for r in ROLES})
    if settings.camera_backend == "gphoto2":
        cams = {}
        for role in ROLES:
            port = settings.camera_ports.get(role)
            if port:
                cams[role] = Gphoto2Camera(role, port)
        if not cams:
            raise CameraError("camera_backend is gphoto2 but camera_ports is empty; run `gphoto2 --auto-detect`")
        return CameraRig(cams)
    raise ValueError(f"Unknown camera_backend: {settings.camera_backend}")
