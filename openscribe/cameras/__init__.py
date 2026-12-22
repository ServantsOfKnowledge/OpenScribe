from __future__ import annotations

from ..config import ROLES, CameraConfig, Settings
from .base import Camera, CameraError, CameraRig, Shot
from .gphoto2_driver import Gphoto2Camera, detect_cameras, detect_cameras_info
from .mobile import MobileCamera, MobileCameraHub
from .ptp_camera import HttpCamera, PtpCamera, UsbVideoCamera, detect_video_cameras
from .simulated import SimulatedCamera

__all__ = ["Camera", "CameraError", "CameraRig", "MobileCamera", "MobileCameraHub", "Shot",
           "build_rig", "camera_for", "detect_cameras", "detect_cameras_info", "detect_video_cameras", "CameraConfig"]


def camera_for(role: str, cfg: CameraConfig, sim_size: tuple = (1500, 1000),
               mobile_hub: MobileCameraHub | None = None, rebind_fn=None) -> Camera:
    """Make the driver for one camera binding."""
    if cfg.backend == "gphoto2" and cfg.port:
        return Gphoto2Camera(role, cfg.port, serial=cfg.serial, model=cfg.model, rebind_fn=rebind_fn)
    if cfg.backend == "ptp" and cfg.port:
        return PtpCamera(role, cfg.port, use_ptp_ip=cfg.ptp_ip, serial=cfg.serial, model=cfg.model, rebind_fn=rebind_fn)
    if cfg.backend == "http" and cfg.port:
        return HttpCamera(role, cfg.port, tuple(cfg.http_auth) if cfg.http_auth else None)
    if cfg.backend == "v4l2" and cfg.port:
        return UsbVideoCamera(role, cfg.port)
    if cfg.backend == "mobile" and mobile_hub is not None:
        return MobileCamera(role, cfg.port or role, hub=mobile_hub)
    return SimulatedCamera(role, sim_size)  # simulated, or a binding with no port


def build_rig(settings: Settings, mobile_hub: MobileCameraHub | None = None, rebind_fn=None) -> CameraRig:
    return CameraRig({role: camera_for(role, settings.camera(role), settings.sim_size,
                                       mobile_hub=mobile_hub, rebind_fn=rebind_fn)
                      for role in ROLES})
