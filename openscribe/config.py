"""Station settings for the OpenScribe proof of concept.

Defaults come from the sample item and Scribe3 settings reviewed so far:
ppi 360, rotation -90 (left) / 90 (right) / 90 (insert), page type Normal
unless the operator sets another, auto-assert color card / cover on the first
spread and cover / color card on the last spread.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Provisional list: the full list still has to come from Scribe3's page type menu.
PAGE_TYPES = ["Normal", "Cover", "Title", "Index", "Color Card", "Foldout", "Map", "Insert"]
ROTATIONS = [-90, 0, 90, 180, 270]
ROLES = ("left", "right", "insert")
CAMERA_BACKENDS = ("simulated", "gphoto2", "ptp", "http", "v4l2")
DEFAULT_COLLECTION_SETS = Path(__file__).with_name("collection_sets.json")


@dataclass
class CameraConfig:
    """Per-role camera configuration."""
    backend: str = "simulated"          # simulated, gphoto2, ptp, http, v4l2
    port: str | None = None             # USB port (gphoto2/ptp), URL (http), device path (v4l2)
    rotation: int = 0                   # override default rotation
    ptp_ip: bool = False                # use PTP/IP for gphoto2
    http_auth: list[str] | None = None  # [username, password] for HTTP
    width: int = 6000                   # capture width
    height: int = 4000                  # capture height
    
    def to_dict(self) -> dict:
        return {
            "backend": self.backend,
            "port": self.port,
            "rotation": self.rotation,
            "ptp_ip": self.ptp_ip,
            "http_auth": self.http_auth,
            "width": self.width,
            "height": self.height,
        }
    
    @classmethod
    def from_dict(cls, d: dict) -> "CameraConfig":
        return cls(
            backend=d.get("backend", "simulated"),
            port=d.get("port"),
            rotation=d.get("rotation", 0),
            ptp_ip=d.get("ptp_ip", False),
            http_auth=d.get("http_auth"),
            width=d.get("width", 6000),
            height=d.get("height", 4000),
        )


@dataclass
class Settings:
    data_dir: Path = Path("data")
    scanner: str = "openscribe-poc.sok.archive.org"
    scanning_center: str = "tt_sok"
    software: str = "openscribe-0.1"
    camera_backend: str = "simulated"  # deprecated: use cameras dict
    camera_ports: dict = field(default_factory=lambda: {"left": None, "right": None, "insert": None})
    cameras: dict = field(default_factory=lambda: {
        "left": CameraConfig(backend="simulated", rotation=-90).to_dict(),
        "right": CameraConfig(backend="simulated", rotation=90).to_dict(),
        "insert": CameraConfig(backend="simulated", rotation=90).to_dict(),
    })
    sim_size: tuple = (1500, 1000)
    ppi: int = 360
    jp2_ratio: float = 30.0
    jp2_workers: int = 0
    auto_assert_first: bool = True
    auto_assert_last: bool = True
    omit_orig_name_on_first_leaf: bool = True
    collection_sets_file: Path = DEFAULT_COLLECTION_SETS

    def collection_sets(self) -> dict:
        data = json.loads(Path(self.collection_sets_file).read_text())
        return {c["name"]: c for c in data}
    
    def get_camera_config(self, role: str) -> CameraConfig:
        """Get CameraConfig for a role, with backward compatibility."""
        if role in self.cameras:
            return CameraConfig.from_dict(self.cameras[role])
        # Legacy: camera_backend + camera_ports
        if self.camera_backend == "gphoto2" and self.camera_ports.get(role):
            return CameraConfig(backend="gphoto2", port=self.camera_ports[role], rotation=0)
        return CameraConfig(backend="simulated", rotation=0)

    def default_rotation(self) -> dict:
        """Backward compatible default_rotation property."""
        return {role: self.get_camera_config(role).rotation for role in ROLES}


def load_settings(path: str | None = None) -> Settings:
    """Read settings from a JSON file (OPENSCRIBE_CONFIG or ./openscribe.json) and env."""
    s = Settings()
    path = path or os.environ.get("OPENSCRIBE_CONFIG")
    if not path and Path("openscribe.json").exists():
        path = "openscribe.json"
    if path:
        raw = json.loads(Path(path).read_text())
        for key, value in raw.items():
            if not hasattr(s, key):
                raise ValueError(f"Unknown setting in {path}: {key}")
            if key in ("data_dir", "collection_sets_file"):
                value = Path(value)
            if key == "sim_size":
                value = tuple(value)
            if key == "cameras":
                value = {r: CameraConfig.from_dict(v).to_dict() for r, v in value.items()}
            setattr(s, key, value)
    if os.environ.get("OPENSCRIBE_DATA"):
        s.data_dir = Path(os.environ["OPENSCRIBE_DATA"])
    return s
