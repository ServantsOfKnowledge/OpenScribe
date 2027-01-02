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
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


def resource_root() -> Path:
    """Resolve packaged data directory (supports normal checkouts, wheels, and PyInstaller bundles)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        cand = Path(meipass) / "openscribe"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent


def default_user_data_dir() -> Path:
    """Return a writable OS-standard data directory when running as a frozen desktop bundle."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SOK OpenScribe" / "data"
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "SOK OpenScribe" / "data"
    return Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")) / "openscribe" / "data"

# Provisional list: the full list still has to come from Scribe3's page type menu.
PAGE_TYPES = ["Normal", "Cover", "Title", "Technical", "Index", "Color Card", "Foldout", "Map", "Insert"]
RIGHTS_STATUSES = ("", "public_domain", "permission", "in_copyright", "unsure")
LICENSE_PRESETS = (
    {"url": "", "code": "none", "label": "No license selected"},
    {"url": "https://creativecommons.org/publicdomain/mark/1.0/", "code": "pdm-1.0", "label": "Public Domain Mark 1.0 (No known copyright)"},
    {"url": "https://creativecommons.org/publicdomain/zero/1.0/", "code": "cc0-1.0", "label": "CC0 1.0 Universal (Public Domain Dedication)"},
    {"url": "https://creativecommons.org/licenses/by/4.0/", "code": "cc-by-4.0", "label": "CC BY 4.0 (Attribution)"},
    {"url": "https://creativecommons.org/licenses/by-sa/4.0/", "code": "cc-by-sa-4.0", "label": "CC BY-SA 4.0 (Attribution-ShareAlike)"},
    {"url": "https://creativecommons.org/licenses/by-nd/4.0/", "code": "cc-by-nd-4.0", "label": "CC BY-ND 4.0 (Attribution-NoDerivatives)"},
    {"url": "https://creativecommons.org/licenses/by-nc/4.0/", "code": "cc-by-nc-4.0", "label": "CC BY-NC 4.0 (Attribution-NonCommercial)"},
    {"url": "https://creativecommons.org/licenses/by-nc-sa/4.0/", "code": "cc-by-nc-sa-4.0", "label": "CC BY-NC-SA 4.0 (Attribution-NonCommercial-ShareAlike)"},
    {"url": "https://creativecommons.org/licenses/by-nc-nd/4.0/", "code": "cc-by-nc-nd-4.0", "label": "CC BY-NC-ND 4.0 (Attribution-NonCommercial-NoDerivatives)"},
)
LICENSE_URL_LABELS = {entry["url"]: entry["label"] for entry in LICENSE_PRESETS if entry["url"]}
ROTATIONS = [-90, 0, 90, 180, 270]
ROLES = ("left", "right", "insert")
SCAN_MODES = ("book", "folio", "book_folio")
DESTINATIONS = ("repub", "ia")
ARCHIVE_AUTO_PRUNE_MODES = ("off", "raw_only", "full_local")
ARCHIVE_FORMATS = ("ia_jp2", "legacy_zip")
CAMERA_BACKENDS = ("simulated", "gphoto2", "ptp", "http", "v4l2", "mobile")
PAGE_PROGRESSIONS = ("lr", "rl")
DEFAULT_ROTATION = {"left": -90, "right": 90, "insert": 90}
APP_VERSION = "0.4.3"
DEFAULT_MANTAPA_URL = "https://mantapa.servantsofknowledge.in"


def clean_mantapa_url(url: str) -> str:
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        return ""
    if "://" not in clean:
        clean = f"https://{clean}"
    if clean.lower().endswith("/api"):
        clean = clean[:-4].rstrip("/")
    return clean
RELEASE_CODENAME = "Takshashila"
RELEASE_LABEL = f"v{APP_VERSION} · {RELEASE_CODENAME}"
DEFAULT_COLLECTION_SETS = resource_root() / "collection_sets.json"
STATION_FILE = "station.json"
# Set in the central portal when the station is connected to one; cameras stay local.
CENTRAL_KEYS = ("scanner", "scanning_center", "jp2_ratio", "jp2_workers", "background_jp2",
                "pdf_identifier_qr", "pdf_qr_url_prefix", "auto_update",
                "auto_assert_first", "auto_assert_last", "auto_package_on_finish",
                "archive_format", "include_orig_raw_zip", "include_cropped_zip",
                "archive_sync_enabled", "archive_auto_prune", "archive_pipeline_concurrency",
                "book_defaults", "allowed_collection_sets",
                "session_hours", "repub_url", "repub_token")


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
    sensor_width_mm: float = 22.3       # physical sensor width in mm (used to measure artifact scale)
    focal_length_mm: float = 50.0       # lens focal length in mm
    working_distance_mm: float = 700.0  # lens-to-book-plane working distance in mm
    serial: str = ""                    # hardware serial number (survives USB BUS,DEV number changes)
    model: str = ""                     # detected camera model label

    @classmethod
    def from_dict(cls, data: dict, role: str = "") -> "CameraConfig":
        known = {f.name for f in fields(cls)}
        raw = {k: v for k, v in data.items() if k in known}
        for num in ("sensor_width_mm", "focal_length_mm", "working_distance_mm"):
            if num in raw and raw[num] is not None:
                raw[num] = float(raw[num])
        for txt in ("serial", "model"):
            if txt in raw:
                raw[txt] = str(raw[txt] or "").strip()
        cfg = cls(**raw)
        if "rotation" not in data and role:
            cfg.rotation = DEFAULT_ROTATION[role]
        return cfg

    def validate(self, role: str) -> None:
        if self.backend not in CAMERA_BACKENDS:
            raise SettingsError(f"{role} camera: unknown backend {self.backend!r}")
        if self.backend not in ("simulated", "mobile") and not self.port:
            raise SettingsError(f"{role} camera: {self.backend} needs a port")
        if self.rotation not in ROTATIONS:
            raise SettingsError(f"{role} camera: rotation must be one of {ROTATIONS}")
        if not 1.0 <= float(self.sensor_width_mm) <= 100.0:
            raise SettingsError(f"{role} camera: sensor width must be between 1 and 100 mm")
        if not 1.0 <= float(self.focal_length_mm) <= 1000.0:
            raise SettingsError(f"{role} camera: focal length must be between 1 and 1000 mm")
        if not float(self.focal_length_mm) < float(self.working_distance_mm) <= 10000.0:
            raise SettingsError(f"{role} camera: working distance must exceed focal length (up to 10000 mm)")


def _default_cameras() -> dict[str, CameraConfig]:
    return {role: CameraConfig(rotation=DEFAULT_ROTATION[role]) for role in ROLES}


def _default_book() -> dict:
    return {"language": "Eng", "collection_set": "ServantsOfKnowledge-Print", "page_progression": "lr", "ppi": 360, "destination": "repub"}


def _default_laser() -> dict:
    return {"enabled": True, "color": "red", "left_x": 0.08, "right_x": 0.92,
            "top_y": 0.06, "bottom_y": 0.94, "auto_crop": True, "hardware_cmd": ""}


@dataclass
class Settings:
    """Station settings. Everything here applies to every book shot on this station."""
    # identity, written into each book's metadata
    scanner: str = "openscribe-poc.sok.archive.org"
    scanning_center: str = "tt_sok"
    software: str = f"openscribe-{APP_VERSION}"
    # cameras by role & scanning type
    scan_mode: str = "book_folio"       # book (2 cam), folio (1 cam), or book_folio (2 + 1 cam)
    cameras: dict = field(default_factory=_default_cameras)
    sim_size: tuple = (1500, 1000)      # simulated shots (a real sensor is 6000 x 4000)
    # packaging
    jp2_ratio: float = 30.0             # JPEG 2000 compression ratio; 30 gives about 2.4 MB per 24 MP page
    jp2_workers: int = 0                # 0 = number of CPUs minus one
    background_jp2: bool = True         # convert each leaf to JP2 right after it is shot
    background_process: bool = True     # run auto-deskew, crop & QA in a background thread after shot
    auto_package_on_finish: bool = False  # package immediately in background when book is marked Finished
    archive_format: str = "ia_jp2"      # 'ia_jp2' (<id>_orig_jp2.tar + <id>_jp2.zip) or 'legacy_zip' (_preimage.zip + _orig_raw.zip + _cropped.zip)
    include_orig_raw_zip: bool = True   # pack untouched originals (<id>_orig_jp2.tar or _orig_raw.zip) on package
    include_cropped_zip: bool = True    # (legacy_zip only) pack cropped/straightened working JPEGs + scandata.json into <id>_cropped.zip
    archive_sync_enabled: bool = True   # sync packaged deliverables + _orig_raw.zip + _cropped.zip to Portal storage/backups
    archive_auto_prune: str = "off"     # 'off' | 'raw_only' | 'full_local' after live SHA-256 verification
    archive_pipeline_concurrency: int = 1  # sequential 1-book package -> sync -> prune by default (1..10 admin)
    generate_pdf_ocr: bool = False      # optionally generate searchable <id>.pdf, _hocr.html[.gz], and _djvu.txt
    background_ocr: bool = False        # run per-leaf OCR on a background thread while capturing
    ocr_language: str = "eng"           # tesseract language spec (e.g. 'eng' or 'eng+kan')
    pdf_identifier_qr: bool = True      # embed transparent identifier QR on 1st page of Spread 2 (page after Cover) in generated PDF
    pdf_qr_url_prefix: str = ""         # optional base URL prefix (blank = identifier string only)
    omit_orig_name_on_first_leaf: bool = True  # leaf 0 has no origFileName in the sample
    # page-type rules
    auto_assert_first: bool = True      # first spread: Color Card (left), Cover (right)
    auto_assert_last: bool = True       # last spread: Cover (left), Color Card (right)
    # quality, on-the-fly processing & rig alignment
    blur_threshold: float = 60.0        # Laplacian variance floor (0 disables blur warnings)
    auto_crop_on_capture: bool = True   # crop unwanted borders on the fly while preserving raw captures
    auto_deskew_on_capture: bool = True # auto-straighten skewed pages on the fly
    auto_qa: bool = True                # run automated QA checks on capture and record system notes
    require_same_camera_config: bool = True
    auto_apply_laser_preset: bool = True  # auto-lock last saved laser preset on newly created books
    laser_guide: dict = field(default_factory=_default_laser)
    calibration: dict = field(default_factory=dict)  # saved station baselines by profile ('book', 'folio')
    # what a new book starts from
    book_defaults: dict = field(default_factory=_default_book)
    allowed_collection_sets: list[str] = field(default_factory=list)  # empty = all collection sets allowed
    # agent sign-in
    session_hours: int = 12             # a sign-in lasts one shift
    # Repub server & offline local archive folder (blank repub_url or unreachable = local_books_dir/<identifier>/)
    repub_url: str = ""
    repub_token: str = ""
    local_books_dir: str = "scribe_books"
    # SOK Mantapa (sok-remaster) staff portal auth + live scan-activity sync
    sok_portal_enabled: bool = False
    sok_portal_url: str = DEFAULT_MANTAPA_URL
    sok_portal_station_id: str = ""
    sok_portal_station_name: str = ""
    sok_portal_project_id: str = ""
    sok_portal_project_name: str = ""
    # not editable from the UI
    data_dir: Path = Path("data")
    collection_sets_file: Path = DEFAULT_COLLECTION_SETS
    managed: bool = False               # True while a central portal sets the CENTRAL_KEYS
    require_approved_auth: bool = False # True to block open first-run local admin setup (require Mantapa or Portal enroll)
    portal_sync_seconds: int = 30       # 0 turns the background sync off (tests)
    auto_update: bool = False           # automatically update when Portal advertises a newer release

    EDITABLE = ("scanner", "scanning_center", "scan_mode", "cameras", "sim_size", "jp2_ratio", "jp2_workers",
                "background_jp2", "background_process", "auto_package_on_finish", "archive_format", "include_orig_raw_zip",
                "include_cropped_zip", "archive_sync_enabled", "archive_auto_prune", "archive_pipeline_concurrency", "generate_pdf_ocr", "background_ocr", "ocr_language",
                "pdf_identifier_qr", "pdf_qr_url_prefix", "auto_update", "require_approved_auth",
                "auto_assert_first", "auto_assert_last", "book_defaults", "allowed_collection_sets",
                "session_hours", "repub_url", "repub_token", "local_books_dir", "blur_threshold",
                "auto_crop_on_capture", "auto_deskew_on_capture", "auto_qa", "require_same_camera_config",
                "auto_apply_laser_preset", "laser_guide", "calibration",
                "sok_portal_enabled", "sok_portal_url", "sok_portal_station_id",
                "sok_portal_station_name", "sok_portal_project_id", "sok_portal_project_name")

    def active_roles(self, mode: str | None = None) -> tuple[str, ...]:
        m = mode or self.scan_mode
        if m == "book":
            return ("left", "right")
        if m == "folio":
            return ("insert",)
        return ROLES

    # ---- derived values ------------------------------------------------
    def collection_sets(self) -> dict:
        data = json.loads(Path(self.collection_sets_file).read_text())
        return {c["name"]: c for c in data}

    def allowed_collection_sets_map(self) -> dict:
        """Collection sets permitted for scanning on this station."""
        all_sets = self.collection_sets()
        if not self.allowed_collection_sets:
            return all_sets
        allowed = {name: all_sets[name] for name in self.allowed_collection_sets if name in all_sets}
        return allowed or all_sets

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

    def resolved_books_dir(self) -> Path:
        p = Path(str(self.local_books_dir or "scribe_books").strip() or "scribe_books")
        return p if p.is_absolute() else Path(self.data_dir) / p

    # ---- validation and (de)serialisation -------------------------------
    def validate(self) -> None:
        if not self.scanner.strip():
            raise SettingsError("Scanner name is required")
        if not self.scanning_center.strip():
            raise SettingsError("Scanning center is required")
        if self.scan_mode not in SCAN_MODES:
            raise SettingsError(f"scan_mode must be one of {SCAN_MODES}")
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
        if self.repub_url and not self.repub_url.startswith(("http://", "https://")):
            raise SettingsError("Repub URL must start with http:// or https://")
        if self.sok_portal_url and not self.sok_portal_url.startswith(("http://", "https://")):
            raise SettingsError("SOK Mantapa URL must start with http:// or https://")
        if self.sok_portal_enabled and not str(self.sok_portal_url or "").strip():
            raise SettingsError("SOK Mantapa URL is required when SOK Mantapa integration is enabled")
        if self.pdf_qr_url_prefix and not self.pdf_qr_url_prefix.startswith(("http://", "https://")):
            raise SettingsError("PDF QR URL prefix must start with http:// or https://")
        if not str(self.local_books_dir or "").strip():
            raise SettingsError("Local books folder cannot be empty")
        if str(self.archive_auto_prune or "off") not in ARCHIVE_AUTO_PRUNE_MODES:
            raise SettingsError(f"archive_auto_prune must be one of {ARCHIVE_AUTO_PRUNE_MODES}")
        if not 1 <= int(self.archive_pipeline_concurrency or 1) <= 10:
            raise SettingsError("archive_pipeline_concurrency must be between 1 and 10")
        if str(self.archive_format or "ia_jp2") not in ARCHIVE_FORMATS:
            raise SettingsError(f"archive_format must be one of {ARCHIVE_FORMATS}")
        b = self.book_defaults
        if b.get("page_progression") not in PAGE_PROGRESSIONS:
            raise SettingsError("Default page progression must be lr or rl")
        if b.get("destination", "repub") not in DESTINATIONS:
            raise SettingsError("Default destination must be repub or ia")
        if not 72 <= int(b.get("ppi", 0)) <= 1200:
            raise SettingsError("Default ppi must be between 72 and 1200")
        all_sets = self.collection_sets()
        if self.allowed_collection_sets:
            unknown_acs = [n for n in self.allowed_collection_sets if n not in all_sets]
            if unknown_acs:
                raise SettingsError(f"Unknown allowed collection set(s): {', '.join(unknown_acs)}")
        if b.get("collection_set") not in all_sets:
            raise SettingsError(f"Unknown default collection set: {b.get('collection_set')}")
        if self.allowed_collection_sets and b.get("collection_set") not in self.allowed_collection_sets:
            raise SettingsError(f"Default collection set {b.get('collection_set')} must be one of the allowed collection sets")
        if not 0 <= float(self.blur_threshold) <= 10000:
            raise SettingsError("Blur threshold must be between 0 and 10000")
        lg = self.laser_guide or {}
        if lg.get("color", "red") not in ("red", "green"):
            raise SettingsError("Laser beam color must be red or green")
        if not (0.0 <= float(lg.get("left_x", 0.08)) < float(lg.get("right_x", 0.92)) <= 1.0):
            raise SettingsError("Laser horizontal edges must satisfy 0 <= left < right <= 1")
        if not (0.0 <= float(lg.get("top_y", 0.06)) < float(lg.get("bottom_y", 0.94)) <= 1.0):
            raise SettingsError("Laser vertical edges must satisfy 0 <= top < bottom <= 1")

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
                        prev_cam = asdict(self.cameras[role])
                        if (cfg.get("backend") == "simulated") or (
                            cfg.get("port") and cfg.get("port") != prev_cam.get("port") and "serial" not in cfg
                        ):
                            prev_cam["serial"] = ""
                            prev_cam["model"] = ""
                        merged[role] = CameraConfig.from_dict({**prev_cam, **cfg}, role)
                    value = merged
                elif key == "book_defaults":
                    value = {**self.book_defaults, **value}
                elif key == "allowed_collection_sets":
                    seen: list[str] = []
                    for entry in (value or []):
                        s_val = str(entry or "").strip()
                        if s_val and s_val not in seen:
                            seen.append(s_val)
                    value = seen
                elif key == "laser_guide":
                    lg = {**self.laser_guide, **value}
                    for coord in ("left_x", "right_x", "top_y", "bottom_y"):
                        lg[coord] = float(lg[coord])
                    lg["enabled"] = bool(lg.get("enabled"))
                    lg["auto_crop"] = bool(lg.get("auto_crop"))
                    lg["color"] = str(lg.get("color") or "red").strip().lower()
                    lg["hardware_cmd"] = str(lg.get("hardware_cmd") or "").strip()
                    value = lg
                elif key == "calibration":
                    clean_cal: dict = {}
                    for prof, entry in (value or {}).items():
                        if prof not in ("book", "folio") or not isinstance(entry, dict):
                            continue
                        clean_entry: dict = {}
                        for k in ("scale_ppi", "calibrated_at", "book_width_mm", "book_height_mm"):
                            if entry.get(k) is not None:
                                clean_entry[k] = float(entry[k])
                        for k in ("rot_left", "rot_right", "rot_insert"):
                            if entry.get(k) is not None:
                                clean_entry[k] = int(entry[k])
                        if entry.get("scale_unit") in ("cm", "in"):
                            clean_entry["scale_unit"] = entry["scale_unit"]
                        if entry.get("scale_source"):
                            clean_entry["scale_source"] = str(entry["scale_source"])[:32]
                        if clean_entry:
                            clean_cal[prof] = clean_entry
                    value = clean_cal
                elif key == "sim_size":
                    value = tuple(int(v) for v in value)
                elif key in ("jp2_ratio", "blur_threshold"):
                    value = float(value)
                elif key in ("jp2_workers", "session_hours"):
                    value = int(value)
                elif key in ("background_jp2", "background_process", "generate_pdf_ocr", "background_ocr", "pdf_identifier_qr", "auto_update",
                             "auto_assert_first", "auto_assert_last", "auto_crop_on_capture",
                             "auto_deskew_on_capture", "auto_qa", "require_same_camera_config", "auto_apply_laser_preset",
                             "sok_portal_enabled"):
                    value = bool(value)
                elif key == "pdf_qr_url_prefix":
                    value = str(value or "").strip()
                elif key == "ocr_language":
                    value = str(value or "eng").strip() or "eng"
                elif key in ("scanner", "scanning_center", "scan_mode"):
                    value = str(value).strip()
                elif key == "archive_auto_prune":
                    value = str(value or "off").strip().lower() or "off"
                elif key == "repub_url":
                    value = str(value or "").strip().rstrip("/")
                elif key == "sok_portal_url":
                    value = clean_mantapa_url(value)
                elif key in ("sok_portal_station_id", "sok_portal_station_name", "sok_portal_project_id", "sok_portal_project_name"):
                    value = str(value or "").strip()
                elif key == "repub_token":
                    value = str(value or "").strip()
                elif key == "local_books_dir":
                    value = str(value or "scribe_books").strip()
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
    if "laser_guide" in raw:
        raw["laser_guide"] = {**s.laser_guide, **raw["laser_guide"]}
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
    elif getattr(sys, "frozen", False):
        s.data_dir = default_user_data_dir()
    local_sets = s.data_dir / "collection_sets.json"
    if local_sets.exists():
        s.collection_sets_file = local_sets
    if s.station_file.exists():
        _apply_file(s, json.loads(s.station_file.read_text()), str(s.station_file))
    if os.environ.get("OPENSCRIBE_SCANNER"):
        s.scanner = os.environ["OPENSCRIBE_SCANNER"].strip()
    if os.environ.get("OPENSCRIBE_LOCAL_BOOKS"):
        s.local_books_dir = os.environ["OPENSCRIBE_LOCAL_BOOKS"].strip()
    if os.environ.get("OPENSCRIBE_REPUB_URL"):
        s.repub_url = os.environ["OPENSCRIBE_REPUB_URL"].strip().rstrip("/")
    if os.environ.get("OPENSCRIBE_REPUB_TOKEN"):
        s.repub_token = os.environ["OPENSCRIBE_REPUB_TOKEN"].strip()
    if os.environ.get("OPENSCRIBE_SOK_PORTAL_URL"):
        s.sok_portal_url = clean_mantapa_url(os.environ["OPENSCRIBE_SOK_PORTAL_URL"])
        if os.environ.get("OPENSCRIBE_SOK_PORTAL_ENABLED") is None:
            s.sok_portal_enabled = True
    if os.environ.get("OPENSCRIBE_SOK_PORTAL_ENABLED") is not None:
        s.sok_portal_enabled = os.environ["OPENSCRIBE_SOK_PORTAL_ENABLED"].strip().lower() not in ("", "0", "false", "no", "off")
    if os.environ.get("OPENSCRIBE_REQUIRE_APPROVED_AUTH") is not None:
        s.require_approved_auth = os.environ["OPENSCRIBE_REQUIRE_APPROVED_AUTH"].strip().lower() not in ("", "0", "false", "no", "off")
    s.validate()
    return s
