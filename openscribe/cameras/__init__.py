from __future__ import annotations

from ..config import ROLES, Settings, CameraConfig
from .base import Camera, CameraError, CameraRig, Shot
from .gphoto2_driver import Gphoto2Camera, detect_cameras
from .simulated import SimulatedCamera
from .ptp_camera import PtpCamera, HttpCamera, UsbVideoCamera

__all__ = ["Camera", "CameraError", "CameraRig", "Shot", "build_rig", "detect_cameras", "CameraConfig"]


def build_rig(settings: Settings) -> CameraRig:
    cams = {}
    for role in ROLES:
        cfg = settings.get_camera_config(role)
        if cfg.backend == "simulated":
            cams[role] = SimulatedCamera(role, settings.sim_size)
        elif cfg.backend == "gphoto2" and cfg.port:
            cams[role] = Gphoto2Camera(role, cfg.port)
        elif cfg.backend == "ptp" and cfg.port:
            cams[role] = PtpCamera(role, cfg.port, use_ptp_ip=cfg.ptp_ip)
        elif cfg.backend == "http" and cfg.port:
            auth = tuple(cfg.http_auth) if cfg.http_auth else None
            cams[role] = HttpCamera(role, cfg.port, auth)
        elif cfg.backend == "v4l2" and cfg.port:
            cams[role] = UsbVideoCamera(role, cfg.port)
        else:
            # Fallback to simulated
            cams[role] = SimulatedCamera(role, settings.sim_size)
    if not cams:
        raise CameraError("No cameras configured; check settings")
    return CameraRig(cams)
