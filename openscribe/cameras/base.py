"""Camera driver interface. Backends (gphoto2, vendor SDKs, simulator) implement Camera."""
from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass


class CameraError(RuntimeError):
    """A camera could not be reached or did not return an image."""


@dataclass
class Shot:
    role: str
    jpeg: bytes
    camera_time: float  # seconds from trigger to file received
    camera_file: str  # file name as the camera reported it


class Camera(ABC):
    def __init__(self, role: str):
        self.role = role

    @abstractmethod
    def status(self) -> dict:
        """Return {"role", "model", "port", "ok", "detail"}."""

    @abstractmethod
    def capture(self, scene: str | None = None) -> Shot:
        """Fire the shutter and return the JPEG. `scene` is a hint used only by the simulator."""


class CameraRig:
    """The cameras of one station, keyed by role (left, right, insert)."""

    def __init__(self, cameras: dict[str, Camera]):
        self.cameras = cameras

    def status(self) -> list[dict]:
        return [cam.status() for cam in self.cameras.values()]

    def shoot(self, roles: list[str], scenes: dict[str, str] | None = None) -> dict[str, Shot]:
        """Fire the given cameras at the same moment and wait for every image."""
        scenes = scenes or {}
        missing = [r for r in roles if r not in self.cameras]
        if missing:
            raise CameraError(f"No camera configured for: {', '.join(missing)}")
        results: dict[str, Shot] = {}
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=len(roles)) as pool:
            futures = {r: pool.submit(self.cameras[r].capture, scenes.get(r)) for r in roles}
            for role, future in futures.items():
                try:
                    results[role] = future.result()
                except Exception as exc:  # report every camera, not just the first
                    errors.append(f"{role}: {exc}")
        if errors:
            raise CameraError("; ".join(errors))
        return results
