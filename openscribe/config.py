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

# Provisional list: the full list still has to come from Scribe3's page type menu.
PAGE_TYPES = ["Normal", "Cover", "Title", "Index", "Color Card", "Foldout", "Map", "Insert"]
ROTATIONS = [-90, 0, 90, 180, 270]
ROLES = ("left", "right", "insert")
DEFAULT_COLLECTION_SETS = Path(__file__).with_name("collection_sets.json")


@dataclass
class Settings:
    data_dir: Path = Path("data")
    scanner: str = "openscribe-poc.sok.archive.org"
    scanning_center: str = "tt_sok"
    software: str = "openscribe-0.1"
    camera_backend: str = "simulated"  # "simulated" or "gphoto2"
    camera_ports: dict = field(default_factory=lambda: {"left": None, "right": None, "insert": None})
    sim_size: tuple = (1500, 1000)  # width, height of simulated shots (real sensor: 6000 x 4000)
    ppi: int = 360
    default_rotation: dict = field(default_factory=lambda: {"left": -90, "right": 90, "insert": 90})
    jp2_ratio: float = 30.0  # about 2.4 MB for a 24 MP frame (the sample files are 2.3 to 3.0 MB)
    jp2_workers: int = 0  # 0 = number of CPUs
    auto_assert_first: bool = True  # first spread: Color Card (left), Cover (right)
    auto_assert_last: bool = True  # last spread: Cover (left), Color Card (right)
    omit_orig_name_on_first_leaf: bool = True  # leaf 0 has no origFileName in the sample
    collection_sets_file: Path = DEFAULT_COLLECTION_SETS

    def collection_sets(self) -> dict:
        data = json.loads(Path(self.collection_sets_file).read_text())
        return {c["name"]: c for c in data}


def load_settings(path: str | None = None) -> Settings:
    """Read settings from a JSON file (OPENSCRIBE_CONFIG or ./openscribe.json) and env."""
    s = Settings()
    path = path or os.environ.get("OPENSCRIBE_CONFIG")
    if not path and Path("openscribe.json").exists():
        path = "openscribe.json"
    if path:
        for key, value in json.loads(Path(path).read_text()).items():
            if not hasattr(s, key):
                raise ValueError(f"Unknown setting in {path}: {key}")
            if key in ("data_dir", "collection_sets_file"):
                value = Path(value)
            if key == "sim_size":
                value = tuple(value)
            setattr(s, key, value)
    if os.environ.get("OPENSCRIBE_DATA"):
        s.data_dir = Path(os.environ["OPENSCRIBE_DATA"])
    return s
