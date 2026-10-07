"""Settings, split by scope.

Station settings (this module) belong to the capture station and apply to every book:
who the station is, which camera sits in which role, capture defaults, the page-type
rules and the defaults a new book starts from. They live in one JSON file in the data
folder (``<data_dir>/station.json``) and are edited on the Station page.

Book settings (identifier, title, creator, language, collection set, page progression,
operator, ppi and the optional bibliographic fields) belong to one book and live in the
station database. A new book copies its defaults from ``book_defaults`` here; after that
the book keeps its own values. Leaf settings (page type, rotation) belong to one leaf.

Defaults come from the sample item and the Scribe3 settings reviewed so far: ppi 360,
rotation -90 left / 90 right / 90 insert, page type Normal unless the operator sets
another, color card and cover auto-asserted on the first and last spreads.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

# Provisional list: the full list still has to come from Scribe3's page type menu.
PAGE_TYPES = ["Normal", "Cover", "Title", "Index", "Color Card", "Foldout", "Map", "Insert"]
ROTATIONS = [-90, 0, 90, 180, 270]
ROLES = ("left", "right", "insert")
CAMERA_BACKENDS = ("simulated", "gphoto2", "ptp", "http", "v4l2")
PAGE_PROGRESSIONS = ("lr", "rl")
DEFAULT_ROTATION = {"left": -90, "right": 90, "insert": 90}
DEFAULT_COLLECTION_SETS = Path(__file__).with_name("collection_sets.json")
STATION_FILE = "station.json"
# Set in the central portal when the station is connected to one; cameras stay local.
CENTRAL_KEYS = ("scanner", "scanning_center", "jp2_ratio", "jp2_workers", "background_jp2",
                "auto_assert_first", "auto_assert_last", "book_defaults", "session_hours")


class SettingsError(ValueError):
    """A setting has a value the station cannot use."""


@dataclass
class CameraConfig:
    """The camera bound to one role (left, right or insert)."""
    backend: str = "simulated"          # simulated, gphoto2, ptp, http, v4l2
    port: str | None = None             # usb:BUS,DEV (gphoto2/ptp), host:port (PTP/IP), URL (http), /dev/videoN (v4l2)
    rotation: int = 0                   # default rotation for leaves this camera shoots
    ptp_ip: bool = False                # PTP over the network instead of USB
    http_auth: list[str] | None = None  # [username, password] for http cameras

    @classmethod
    def from_dict(cls, data: dict, role: str = "") -> "CameraConfig":
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        if "rotation" not in data and role:
            cfg.rotation = DEFAULT_ROTATION[role]
        return cfg

    def validate(self, role: str) -> None:
        if self.backend not in CAMERA_BACKENDS:
            raise SettingsError(f"{role} camera: unknown backend {self.backend!r}")
        if self.backend != "simulated" and not self.port:
            raise SettingsError(f"{role} camera: {self.backend} needs a port")
        if self.rotation not in ROTATIONS:
            raise SettingsError(f"{role} camera: rotation must be one of {ROTATIONS}")


def _default_cameras() -> dict[str, CameraConfig]:
    return {role: CameraConfig(rotation=DEFAULT_ROTATION[role]) for role in ROLES}


def _default_book() -> dict:
    return {"language": "Eng", "collection_set": "ServantsOfKnowledge-Print", "page_progression": "lr", "ppi": 360}


@dataclass
class Settings:
    """Station settings. Everything here applies to every book shot on this station."""
    # identity, written into each book's metadata
    scanner: str = "openscribe-poc.sok.archive.org"
    scanning_center: str = "tt_sok"
    software: str = "openscribe-0.2"
    # cameras by role
    cameras: dict = field(default_factory=_default_cameras)
    sim_size: tuple = (1500, 1000)      # simulated shots (a real sensor is 6000 x 4000)
    # packaging
    jp2_ratio: float = 30.0             # JPEG 2000 compression ratio; 30 gives about 2.4 MB per 24 MP page
    jp2_workers: int = 0                # 0 = number of CPUs minus one
    background_jp2: bool = True         # convert each leaf to JP2 right after it is shot
    omit_orig_name_on_first_leaf: bool = True  # leaf 0 has no origFileName in the sample
    # page-type rules
    auto_assert_first: bool = True      # first spread: Color Card (left), Cover (right)
    auto_assert_last: bool = True       # last spread: Cover (left), Color Card (right)
    # what a new book starts from
    book_defaults: dict = field(default_factory=_default_book)
    # agent sign-in
    session_hours: int = 12             # a sign-in lasts one shift
    # not editable from the UI
    data_dir: Path = Path("data")
    collection_sets_file: Path = DEFAULT_COLLECTION_SETS
    managed: bool = False               # True while a central portal sets the CENTRAL_KEYS
    portal_sync_seconds: int = 30       # 0 turns the background sync off (tests)

    EDITABLE = ("scanner", "scanning_center", "cameras", "sim_size", "jp2_ratio", "jp2_workers",
                "background_jp2", "auto_assert_first", "auto_assert_last", "book_defaults", "session_hours")

    # ---- derived values ------------------------------------------------
    def collection_sets(self) -> dict:
        data = json.loads(Path(self.collection_sets_file).read_text())
        return {c["name"]: c for c in data}

    def camera(self, role: str) -> CameraConfig:
        return self.cameras[role]

    def default_rotation(self, role: str) -> int:
        return self.cameras[role].rotation

    @property
    def ppi(self) -> int:
        """Default ppi for new books."""
        return int(self.book_defaults.get("ppi", 360))

    def worker_count(self) -> int:
        return self.jp2_workers or max(1, (os.cpu_count() or 2) - 1)

    @property
    def station_file(self) -> Path:
        return Path(self.data_dir) / STATION_FILE

    # ---- validation and (de)serialisation -------------------------------
    def validate(self) -> None:
        if not self.scanner.strip():
            raise SettingsError("Scanner name is required")
        if not self.scanning_center.strip():
            raise SettingsError("Scanning center is required")
        for role in ROLES:
            if role not in self.cameras:
                raise SettingsError(f"No camera configured for {role}")
            self.cameras[role].validate(role)
        if not 1 <= float(self.jp2_ratio) <= 200:
            raise SettingsError("JP2 compression ratio must be between 1 and 200")
        if int(self.jp2_workers) < 0:
            raise SettingsError("JP2 workers cannot be negative")
        if not 1 <= int(self.session_hours) <= 72:
            raise SettingsError("Sign-in length must be between 1 and 72 hours")
        b = self.book_defaults
        if b.get("page_progression") not in PAGE_PROGRESSIONS:
            raise SettingsError("Default page progression must be lr or rl")
        if not 72 <= int(b.get("ppi", 0)) <= 1200:
            raise SettingsError("Default ppi must be between 72 and 1200")
        if b.get("collection_set") not in self.collection_sets():
            raise SettingsError(f"Unknown default collection set: {b.get('collection_set')}")

    def to_dict(self) -> dict:
        out = {k: getattr(self, k) for k in self.EDITABLE}
        out["cameras"] = {r: asdict(c) for r, c in self.cameras.items()}
        out["sim_size"] = list(self.sim_size)
        return out

    def apply(self, data: dict, central: bool = False) -> None:
        """Apply a partial update, validate, and keep the old values if it is invalid.
        While the station is managed by a portal, only the portal (central=True) may change
        the central keys."""
        unknown = set(data) - set(self.EDITABLE)
        if unknown:
            raise SettingsError(f"Not a station setting: {', '.join(sorted(unknown))}")
        if self.managed and not central:
            locked = sorted(set(data) & set(CENTRAL_KEYS))
            if locked:
                raise SettingsError(f"Set in the central portal: {', '.join(locked)}")
        before = {k: getattr(self, k) for k in self.EDITABLE}
        try:
            for key, value in data.items():
                if key == "cameras":
                    merged = dict(self.cameras)
                    for role, cfg in value.items():
                        if role not in ROLES:
                            raise SettingsError(f"Unknown camera role: {role}")
                        merged[role] = CameraConfig.from_dict({**asdict(self.cameras[role]), **cfg}, role)
                    value = merged
                elif key == "book_defaults":
                    value = {**self.book_defaults, **value}
                elif key == "sim_size":
                    value = tuple(int(v) for v in value)
                elif key in ("jp2_ratio",):
                    value = float(value)
                elif key in ("jp2_workers", "session_hours"):
                    value = int(value)
                elif key in ("background_jp2", "auto_assert_first", "auto_assert_last"):
                    value = bool(value)
                elif key in ("scanner", "scanning_center"):
                    value = str(value).strip()
                setattr(self, key, value)
            self.validate()
        except (SettingsError, TypeError, ValueError) as exc:
            for key, value in before.items():
                setattr(self, key, value)
            raise exc if isinstance(exc, SettingsError) else SettingsError(str(exc))

    def local_dict(self) -> dict:
        """What station.json holds: everything while standalone, only local keys while managed."""
        data = self.to_dict()
        return {k: v for k, v in data.items() if k not in CENTRAL_KEYS} if self.managed else data

    def save(self) -> Path:
        path = self.station_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.local_dict(), indent=2))
        tmp.replace(path)  # atomic, so a crash never leaves half a settings file
        return path


def _migrate_legacy(raw: dict) -> dict:
    """Accept older config files: camera_backend + camera_ports, default_rotation, top-level ppi."""
    raw = dict(raw)
    backend = raw.pop("camera_backend", None)
    ports = raw.pop("camera_ports", None) or {}
    rotations = raw.pop("default_rotation", None) or {}
    if "cameras" not in raw and (backend or ports or rotations):
        raw["cameras"] = {}
        for role in ROLES:
            cfg = {"rotation": rotations.get(role, DEFAULT_ROTATION[role])}
            if backend and backend != "simulated" and ports.get(role):
                cfg.update(backend=backend, port=ports[role])
            raw["cameras"][role] = cfg
    if "ppi" in raw:
        raw.setdefault("book_defaults", {})["ppi"] = raw.pop("ppi")
    for gone in ("software",):  # set by the code, not by the station
        raw.pop(gone, None)
    return raw


def _apply_file(s: Settings, raw: dict, source: str) -> None:
    raw = _migrate_legacy(raw)
    for key in ("data_dir", "collection_sets_file"):
        if key in raw:
            setattr(s, key, Path(raw.pop(key)))
    if "cameras" in raw:
        raw["cameras"] = {r: CameraConfig.from_dict(v, r) for r, v in raw["cameras"].items()}
        for role in ROLES:
            raw["cameras"].setdefault(role, s.cameras[role])
    if "book_defaults" in raw:
        raw["book_defaults"] = {**s.book_defaults, **raw["book_defaults"]}
    if "sim_size" in raw:
        raw["sim_size"] = tuple(raw["sim_size"])
    for key, value in raw.items():
        if key not in Settings.EDITABLE:
            raise SettingsError(f"Unknown setting in {source}: {key}")
        setattr(s, key, value)


def load_settings(path: str | None = None, data_dir: str | Path | None = None) -> Settings:
    """Build station settings from, in order: built-in defaults, the bootstrap file
    (OPENSCRIBE_CONFIG or ./openscribe.json), then the saved <data_dir>/station.json.
    The bootstrap file seeds a new station; the Station page edits station.json."""
    s = Settings()
    path = path or os.environ.get("OPENSCRIBE_CONFIG")
    if not path and Path("openscribe.json").exists():
        path = "openscribe.json"
    if path and Path(path).exists():
        _apply_file(s, json.loads(Path(path).read_text()), path)
    if data_dir or os.environ.get("OPENSCRIBE_DATA"):
        s.data_dir = Path(data_dir or os.environ["OPENSCRIBE_DATA"])
    if s.station_file.exists():
        _apply_file(s, json.loads(s.station_file.read_text()), str(s.station_file))
    s.validate()
    return s
