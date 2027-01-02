"""The capture workflow. Framework independent, so the CLI, tests and web app share it.

Book states, using the scribe's event names:

    identifier_assigned -> scribing -> ready_for_packaging -> packaging -> packaging_completed -> upload_queued
                              ^                |                                   |            |  ^
                              +---- reopen ----+-----------------------------------+            v  |
                                                                                          under_correction

Moves between states happen only through the actions below (shoot, finish, reopen,
package, queue_upload, sync_repub_status, submit_corrections), each with its own checks.
There is no free-form state change.
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import statistics
import subprocess
import threading
import time
import urllib.request
import uuid
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from .cameras import CameraRig, MobileCameraHub, build_rig
from .config import DESTINATIONS, LICENSE_URL_LABELS, PAGE_PROGRESSIONS, PAGE_TYPES, RIGHTS_STATUSES, ROLES, ROTATIONS, SCAN_MODES, Settings, SettingsError
from . import auth, processor
from .auth import AuthError
from .diagnostics import StationLogBuffer
from .metadata_extract import build_metadata_suggestion, suggestion_signature
from .packager import build_meta_xml, build_package, build_scandata, classify_book_size, convert_legacy_package_dir, convert_to_jp2, jp2_is_fresh
from .pagination import analyze_page_sequence, extract_printed_page_number, infer_page_number_plan, propagate_page_numbers
from .portal_link import PortalError, PortalLink
from .archive_sync import ArchiveSyncError, ArchiveSyncWorker, sha256_file
from .mantapa_link import MantapaError, MantapaLink
from .repub import RepubApiClient, RepubClient, RepubError, build_repub_client
from .identifier_gen import IDENTIFIER_ERR, IDENTIFIER_MAX, IDENTIFIER_RE, clean_prefix, compose_identifier, random_uid, transliterate_text
from .store import BOOK_FIELDS, Store

CAPTURING = ("identifier_assigned", "scribing")                 # shooting allowed
REVIEWING = CAPTURING + ("ready_for_packaging",)                # leaf and book edits allowed
LEAF_EDITABLE = REVIEWING + ("under_correction",)               # retake/retype allowed during corrections too
REOPENABLE = ("ready_for_packaging", "packaging_completed", "upload_queued")  # back to scribing (upload_queued only while local / no repub_job_id)
SPREAD_SIDES = ("left", "right")
THUMB_SIZE = 900
SMALL_SIZE = 240


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class Station:
    def __init__(self, settings: Settings, rig: CameraRig | None = None,
                 store: Store | None = None, repub: RepubClient | None = None, portal_http=None,
                 mantapa_http=None, isbn_fetcher=None):
        self.s = settings
        self.root = Path(settings.data_dir)
        (self.root / "items").mkdir(parents=True, exist_ok=True)
        self.store = store or Store(self.root / "station.db")
        self.mobile_hub = MobileCameraHub()
        self._cam_rebind_lock = threading.Lock()
        self._last_rebind_attempt = 0.0
        self.rig = rig or build_rig(settings, mobile_hub=self.mobile_hub, rebind_fn=self._rebind_camera_port)
        self._custom_repub = repub is not None
        self.repub = repub or build_repub_client(settings, self.local_books_dir())
        self.collection_sets = settings.collection_sets()
        self.camera_token = self._load_camera_token()
        self._jobs: dict[tuple[str, int], Future] = {}
        self._proc_jobs: dict[tuple[str, int], Future] = {}
        self._ocr_jobs: dict[tuple[str, int], Future] = {}
        self._page_jobs: dict[tuple[str, int], Future] = {}
        self._meta_jobs: dict[str, Future] = {}
        self._pkg_jobs: dict[str, dict] = {}
        self._isbn_fetcher = isbn_fetcher
        self._page_num_reader = None
        self._jobs_lock = threading.Lock()
        self._pkg_cond = threading.Condition(self._jobs_lock)
        self._pkg_active = 0
        self._pkg_closing = False
        self._pkg_concurrency_override: int | None = None
        self._capture_lock = threading.Lock()
        self._capture_inflight = 0
        self._last_capture_at = 0.0
        self._update_pause: dict = {"enabled": False, "reason": "", "started_at": None, "started_by": "station-auto"}
        workers = settings.worker_count()
        # Separate pools so foreground capture & preview thumbnails never queue behind JP2/OCR CPU work
        self._capture_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cap")
        self._proc_pool = ThreadPoolExecutor(max_workers=min(4, max(2, workers)), thread_name_prefix="proc")
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jp2")
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
        self._pkg_pool = ThreadPoolExecutor(max_workers=10, thread_name_prefix="pkg")
        self.throttle = auth.LoginThrottle()
        self.log_buffer = StationLogBuffer()
        logging.getLogger("openscribe").addHandler(self.log_buffer)
        self.last_detected: dict | None = None
        self.last_camera_configs: dict | None = None
        self.migrate_uuid_storage(dry_run=False)
        self._clear_finalized_undo_dirs()
        self._recover_interrupted_packaging()
        try:
            self.resolve_all_existing_page_numbers(
                only_with_issues=True, fallback_start_first=False, include_packaged=True, strong_only=True, quiet=True,
            )
        except Exception as exc:
            log.debug("Startup existing-book pagination sweep skipped: %s", exc)
        self.portal = PortalLink(self, http=portal_http)
        self.archive_sync = ArchiveSyncWorker(self, http=portal_http)
        self.mantapa = MantapaLink(self, http=mantapa_http)

    def _load_camera_token(self) -> str:
        path = self.root / "camera_token"
        if path.exists():
            tok = path.read_text().strip()
            if tok:
                return tok
        tok = secrets.token_urlsafe(18)
        path.write_text(tok + "\n")
        return tok

    def close(self) -> None:
        self.portal.stop()
        if hasattr(self, "archive_sync"):
            self.archive_sync.stop()
        self.mantapa.stop()
        try:
            self.rig.close()
        except Exception:
            pass
        logging.getLogger("openscribe").removeHandler(self.log_buffer)
        with self._pkg_cond:
            self._pkg_closing = True
            self._pkg_cond.notify_all()
        self._pkg_pool.shutdown(wait=True)
        self._capture_pool.shutdown(wait=True)
        self._proc_pool.shutdown(wait=True)
        self._pool.shutdown(wait=True)
        self._ocr_pool.shutdown(wait=True)

    def prewarm_cameras(self, roles: list[str] | None = None) -> dict[str, bool]:
        """Warm up persistent gphoto2/tethered camera sessions ahead of first trigger."""
        active = roles or list(self.s.active_roles())
        return self.rig.prewarm(active)

    @contextmanager
    def _capture_guard(self):
        with self._capture_lock:
            self._capture_inflight += 1
        try:
            yield
        finally:
            with self._capture_lock:
                self._capture_inflight = max(0, self._capture_inflight - 1)
                self._last_capture_at = time.monotonic()

    def is_capturing(self, window_s: float = 1.25) -> bool:
        """True while a camera shot is executing or finished within `window_s`."""
        with self._capture_lock:
            return self._capture_inflight > 0 or (
                self._last_capture_at > 0 and (time.monotonic() - self._last_capture_at) < window_s
            )

    def _bg_yield_if_capturing(self) -> None:
        deadline = time.monotonic() + 1.0
        while self.is_capturing(0.4) and time.monotonic() < deadline:
            time.sleep(0.03)

    def set_update_pause(
        self, enabled: bool, reason: str = "", *, started_by: str = "station-auto", ttl_s: float = 30.0,
    ) -> dict:
        """Temporarily pause new captures, packaging, and uploads during the final seconds of a restart."""
        with self._capture_lock:
            if enabled:
                self._update_pause = {
                    "enabled": True,
                    "reason": str(reason or "Software update & restart in progress").strip(),
                    "started_at": self._update_pause.get("started_at") or time.time(),
                    "started_by": started_by,
                    "ttl_s": max(5.0, float(ttl_s or 30.0)),
                }
            else:
                self._update_pause = {"enabled": False, "reason": "", "started_at": None, "started_by": "", "ttl_s": 0.0}
            return dict(self._update_pause)

    def active_work_summary(self, *, capture_window_s: float = 2.0) -> dict:
        """Report active in-flight capture, processing, packaging, OCR, and archive sync jobs."""
        capturing = self.is_capturing(capture_window_s)
        with self._jobs_lock:
            proc_busy = sum(1 for f in self._proc_jobs.values() if f and not f.done())
            jp2_busy = sum(1 for f in self._jobs.values() if f and not f.done())
            ocr_busy = sum(1 for f in self._ocr_jobs.values() if f and not f.done())
            page_busy = sum(1 for f in self._page_jobs.values() if f and not f.done())
            meta_busy = sum(1 for f in self._meta_jobs.values() if f and not f.done())
            pkg_busy = sum(1 for j in self._pkg_jobs.values() if isinstance(j, dict) and j.get("status") in ("queued", "running"))
        sync_busy = 1 if (hasattr(self, "archive_sync") and self.archive_sync.is_busy()) else 0
        total = (1 if capturing else 0) + proc_busy + jp2_busy + ocr_busy + page_busy + meta_busy + pkg_busy + sync_busy
        reasons: list[str] = []
        if capturing:
            reasons.append("capture")
        if proc_busy or jp2_busy or ocr_busy or page_busy or meta_busy:
            reasons.append(f"{proc_busy + jp2_busy + ocr_busy + page_busy + meta_busy} background job(s)")
        if pkg_busy:
            reasons.append(f"{pkg_busy} packaging job(s)")
        if sync_busy:
            reasons.append("archive sync")
        return {
            "active_count": total,
            "capturing": capturing,
            "processing": proc_busy + jp2_busy + ocr_busy + page_busy + meta_busy,
            "packaging": pkg_busy,
            "archive_sync": sync_busy,
            "reasons": reasons,
        }

    def wait_until_idle(self, timeout_s: float = 12.0, poll_s: float = 0.25) -> dict:
        """Wait for in-flight station captures, background jobs, and uploads to finish before update/restart."""
        snap = self.active_work_summary()
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while snap["active_count"] > 0 and time.monotonic() < deadline:
            time.sleep(min(max(0.05, float(poll_s)), max(0.01, deadline - time.monotonic())))
            snap = self.active_work_summary()
        return snap

    def maintenance_status(self) -> dict:
        with self._capture_lock:
            up = dict(self._update_pause)
            if up.get("enabled"):
                ttl = float(up.get("ttl_s") or 30.0)
                started = float(up.get("started_at") or 0.0)
                if started and (time.time() - started) > ttl:
                    self._update_pause = {"enabled": False, "reason": "", "started_at": None, "started_by": "", "ttl_s": 0.0}
                    up = dict(self._update_pause)
        if up.get("enabled"):
            return {
                "enabled": True,
                "reason": str(up.get("reason") or "Software update & restart in progress"),
                "started_at": up.get("started_at"),
                "started_by": str(up.get("started_by") or "station-auto"),
                "local_update_pause": True,
            }
        if not (hasattr(self, "portal") and self.portal.enrolled):
            return {"enabled": False, "reason": "", "started_at": None, "started_by": ""}
        m = self.portal.state.get("maintenance")
        if not isinstance(m, dict):
            return {"enabled": False, "reason": "", "started_at": None, "started_by": ""}
        enabled = bool(m.get("enabled"))
        if enabled and m.get("auto_for_update"):
            started = float(m.get("started_at") or 0.0)
            ttl = float(m.get("ttl_s") or 30.0)
            if started and (time.time() - started) > ttl:
                enabled = False
        return {
            "enabled": enabled,
            "reason": str(m.get("reason") or "") if enabled else "",
            "started_at": m.get("started_at") if enabled else None,
            "started_by": str(m.get("started_by") or "") if enabled else "",
        }

    def is_maintenance_paused(self) -> bool:
        return bool(self.maintenance_status().get("enabled"))

    def _require_not_maintenance(self, action: str = "continue") -> None:
        m = self.maintenance_status()
        if m.get("enabled"):
            reason = m.get("reason") or "Portal server maintenance is in progress"
            raise WorkflowError(
                f"Station paused for Portal maintenance ({reason}). Please wait until the administrator clears maintenance mode on the Portal before trying to {action}.",
                503,
            )

    @staticmethod
    def _usb_port_key(port: str) -> tuple[int, int, str]:
        m = re.match(r"^usb:(\d+),(\d+)$", (port or "").strip())
        return (int(m.group(1)), int(m.group(2)), port) if m else (9999, 9999, port or "")

    def rebind_usb_cameras(
        self,
        trigger_role: str | None = None,
        failed_port: str | None = None,
        *,
        force: bool = False,
    ) -> dict[str, dict]:
        """Re-attach moved USB gphoto2/ptp cameras using saved hardware serial numbers (or model/order)."""
        usb_roles = [
            r for r in ROLES
            if self.s.cameras[r].backend in ("gphoto2", "ptp")
            and not (self.s.cameras[r].backend == "ptp" and self.s.cameras[r].ptp_ip)
            and (self.s.cameras[r].port or "").startswith("usb:")
        ]
        if not usb_roles:
            return {}
        with self._cam_rebind_lock:
            now = time.monotonic()
            if not force and (now - self._last_rebind_attempt) < 4.0:
                return {}
            self._last_rebind_attempt = now
            from .cameras.gphoto2_driver import detect_cameras_info
            try:
                detected = [
                    d for d in detect_cameras_info(fresh=True, include_serial=True)
                    if "iphone" not in (d.get("model") or "").lower()
                    and "ipad" not in (d.get("model") or "").lower()
                ]
            except Exception:
                return {}
            if not detected:
                return {}

            by_port = {d["port"]: d for d in detected}
            healthy_roles: set[str] = set()
            dirty = False
            rebound: dict[str, dict] = {}

            for r in usb_roles:
                cam = self.s.cameras[r]
                det = by_port.get(cam.port or "")
                if not det:
                    continue
                if cam.port == failed_port and (trigger_role is None or r == trigger_role) and force:
                    # Port reported an I/O failure on shoot — verify serial still belongs here
                    if cam.serial and det.get("serial") and det["serial"] != cam.serial:
                        continue
                if cam.serial and det.get("serial") and det["serial"] != cam.serial:
                    continue
                healthy_roles.add(r)
                if det.get("serial") and not cam.serial:
                    cam.serial = det["serial"]
                    dirty = True
                if det.get("model") and not cam.model:
                    cam.model = det["model"]
                    dirty = True
                live_cam = self.rig.cameras.get(r)
                if live_cam is not None:
                    if hasattr(live_cam, "serial") and cam.serial:
                        live_cam.serial = cam.serial
                    if hasattr(live_cam, "model") and cam.model:
                        live_cam.model = cam.model

            taken = {self.s.cameras[r].port for r in healthy_roles if self.s.cameras[r].port}
            free = sorted((d for d in detected if d["port"] not in taken), key=lambda d: self._usb_port_key(d["port"]))
            missing = [r for r in usb_roles if r not in healthy_roles]

            assignments: list[tuple[str, dict]] = []
            # Pass 1: Exact hardware serial number match (keeps paired identical cameras distinct)
            for r in list(missing):
                want_sn = (self.s.cameras[r].serial or "").strip()
                if not want_sn:
                    continue
                hit = next((d for d in free if (d.get("serial") or "").strip() == want_sn), None)
                if hit:
                    assignments.append((r, hit))
                    free.remove(hit)
                    missing.remove(r)

            # Pass 2: Legacy configs without saved serial — match unique model or sorted order
            if missing and free:
                unserial_missing = [r for r in missing if not (self.s.cameras[r].serial or "").strip()]
                for r in list(unserial_missing):
                    want_model = (self.s.cameras[r].model or "").strip().lower()
                    if want_model:
                        same_model = [d for d in free if (d.get("model") or "").strip().lower() == want_model]
                        if len(same_model) == 1:
                            assignments.append((r, same_model[0]))
                            free.remove(same_model[0])
                            missing.remove(r)
                # Remaining unserialed roles mapped deterministically in USB bus/dev order
                rem_missing = sorted(
                    [r for r in missing if not (self.s.cameras[r].serial or "").strip()],
                    key=lambda r: self._usb_port_key(self.s.cameras[r].port or ""),
                )
                for r, hit in zip(rem_missing, list(free)):
                    assignments.append((r, hit))
                    free.remove(hit)

            for r, hit in assignments:
                cam = self.s.cameras[r]
                old_port = cam.port or ""
                new_port = hit["port"]
                new_sn = hit.get("serial") or cam.serial
                new_model = hit.get("model") or cam.model
                cam.port = new_port
                if new_sn:
                    cam.serial = new_sn
                if new_model:
                    cam.model = new_model
                live_cam = self.rig.cameras.get(r)
                if live_cam is not None:
                    if hasattr(live_cam, "port"):
                        live_cam.port = new_port
                    if hasattr(live_cam, "serial") and new_sn:
                        live_cam.serial = new_sn
                    if hasattr(live_cam, "model") and new_model:
                        live_cam.model = new_model
                if old_port != new_port:
                    rebound[r] = {"old": old_port, "new": new_port, "serial": new_sn, "model": new_model}
                    logging.getLogger("openscribe").warning(
                        "Camera %s auto-rebound USB %s -> %s (SN %s)", r, old_port, new_port, new_sn or "n/a",
                    )
                dirty = True

            if dirty:
                try:
                    self.s.save()
                except Exception:
                    pass
            return rebound

    def _rebind_camera_port(self, role: str, failed_port: str, force: bool = False) -> str | None:
        self.rebind_usb_cameras(trigger_role=role, failed_port=failed_port, force=force)
        cam = self.s.cameras.get(role)
        return cam.port if cam and cam.port else None

    def _notify_mantapa(self, item_or_uid: dict | str, *, immediate: bool = False) -> None:
        if not getattr(self, "mantapa", None) or not self.mantapa.enabled:
            return
        item = item_or_uid if isinstance(item_or_uid, dict) else self.store.get_item_by_id(self._job_key(item_or_uid))
        if not item or item.get("state") == "identifier_assigned":
            return
        self.mantapa.request_book_sync(item["id"], immediate=immediate)

    def _finish_capture_append_mantapa_sync(self, uid: str) -> None:
        self._notify_mantapa(uid, immediate=False)

    def resize_pool(self) -> None:
        old, self._pool = self._pool, ThreadPoolExecutor(max_workers=self.s.worker_count(), thread_name_prefix="jp2")
        old.shutdown(wait=False)

    def local_books_dir(self) -> Path:
        return self.s.resolved_books_dir()

    def refresh_repub_client(self) -> None:
        if not self._custom_repub:
            self.repub = build_repub_client(self.s, self.local_books_dir())

    # ---- station settings -------------------------------------------------
    def station_settings(self) -> dict:
        return self.s.to_dict()

    def update_station(self, data: dict) -> dict:
        """Apply station settings, save them to <data_dir>/station.json and rebind cameras."""
        old_workers = self.s.worker_count()
        try:
            self.s.apply(data)
        except SettingsError as exc:
            raise WorkflowError(str(exc), 422) from exc
        self.s.save()
        if "cameras" in data or "sim_size" in data:
            det_map = {
                c.get("port"): c for c in ((self.last_detected or {}).get("cameras") or [])
                if c.get("port")
            }
            for role, cam in self.s.cameras.items():
                if cam.port and cam.port in det_map:
                    if det_map[cam.port].get("serial") and not cam.serial:
                        cam.serial = det_map[cam.port]["serial"]
                    if det_map[cam.port].get("model") and not cam.model:
                        cam.model = det_map[cam.port]["model"]
            self.s.save()
            try:
                self.rig.close()
            except Exception:
                pass
            self.rig = build_rig(self.s, mobile_hub=self.mobile_hub, rebind_fn=self._rebind_camera_port)
        if "repub_url" in data or "repub_token" in data or "local_books_dir" in data:
            self.refresh_repub_client()
        if any(k.startswith("sok_portal_") for k in data) and getattr(self, "mantapa", None):
            self.mantapa.refresh_config()
        if self.s.worker_count() != old_workers:
            self.resize_pool()
        return self.station_settings()

    def save_collection_set(self, data: dict, existing_name: str | None = None) -> dict:
        """Create or update a collection set on a standalone station."""
        if self.portal.enrolled:
            raise WorkflowError("Collection sets are managed in the central portal", 409)
        if existing_name is not None:
            if existing_name not in self.collection_sets:
                raise WorkflowError(f"Unknown collection set: {existing_name}", 404)
            data = {**self.collection_sets[existing_name], **data}
        name = str(data.get("name", "")).strip()
        collections = data.get("collections")
        if isinstance(collections, str):
            collections = [c.strip() for c in collections.replace(",", ";").split(";")]
        collections = [c for c in (collections or []) if c]
        contributor = str(data.get("contributor", "")).strip()
        if not name or not collections or not contributor:
            raise WorkflowError("Name, collections and contributor are required", 422)
        entry = {
            "name": name,
            "partner": str(data.get("partner", "")).strip(),
            "sponsor": str(data.get("sponsor") or "No Sponsor").strip(),
            "contributor": contributor,
            "collections": collections,
            "never_index": bool(data.get("never_index", False)),
        }
        current = list(self.collection_sets.values())
        if existing_name is None:
            if name in self.collection_sets:
                raise WorkflowError(f"Collection set {name} already exists")
            current.append(entry)
        else:
            if name != existing_name and name in self.collection_sets:
                raise WorkflowError(f"Collection set {name} already exists")
            current = [entry if c["name"] == existing_name else c for c in current]
        dest = self.root / "collection_sets.json"
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(current, indent=2) + "\n")
        tmp.replace(dest)
        self.s.collection_sets_file = dest
        self.collection_sets = self.s.collection_sets()
        if existing_name is None and self.s.allowed_collection_sets and name not in self.s.allowed_collection_sets:
            self.s.apply({"allowed_collection_sets": [*self.s.allowed_collection_sets, name]})
            self.s.save()
        elif existing_name is not None and name != existing_name and self.s.allowed_collection_sets:
            updated_acs = [name if c == existing_name else c for c in self.s.allowed_collection_sets]
            patch: dict = {"allowed_collection_sets": updated_acs}
            if self.s.book_defaults.get("collection_set") == existing_name:
                patch["book_defaults"] = {"collection_set": name}
            self.s.apply(patch)
            self.s.save()
        return entry

    def allowed_collection_sets(self) -> dict:
        """Return only the collection sets allowed for scanning at this station."""
        return self.s.allowed_collection_sets_map()

    # ---- helpers -------------------------------------------------------
    _UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

    def _job_key(self, identifier: str) -> str:
        raw = str(identifier or "").strip()
        if not raw or self._UUID_RE.match(raw):
            return raw
        item = self.store.get_item(raw)
        return item["id"] if item and item.get("id") else raw

    def _write_item_manifest(self, item: dict, folder: Path | None = None) -> None:
        if not item or not item.get("id"):
            return
        dst = (folder or (self.root / "items" / item["id"])) / "item.json"
        dst.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "uuid": item["id"],
            "identifier": item.get("identifier") or "",
            "title": item.get("title") or "",
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
        }
        tmp = dst.with_suffix(".json.part")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
        tmp.replace(dst)

    @classmethod
    def _merge_legacy_tree(cls, src: Path, dst: Path) -> None:
        dst.mkdir(parents=True, exist_ok=True)
        for entry in src.iterdir():
            target = dst / entry.name
            if entry.is_dir():
                cls._merge_legacy_tree(entry, target)
            elif not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(entry), str(target))

    def migrate_uuid_storage(self, *, dry_run: bool = False) -> dict:
        """Ensure every book uses a UUID workspace under items/<uuid>/ and quarantine unlinked stray dirs."""
        with self.store.conn() as c:
            existing_rows = [dict(r) for r in c.execute("SELECT id, identifier, title, created_at, updated_at FROM items")]
        if dry_run:
            uuids_backfilled = sum(1 for r in existing_rows if not self._UUID_RE.match(str(r.get("id") or "")))
        else:
            uuids_backfilled = self.store.ensure_item_uuids()
        all_items = self.store.list_items()
        known_uuids = {r["id"] for r in all_items if self._UUID_RE.match(str(r.get("id") or ""))}
        known_idents = {r["identifier"] for r in all_items if r.get("identifier")}

        items_root = self.root / "items"
        migrated: list[dict] = []
        merged: list[dict] = []
        manifests_written = 0
        cleaned_empty: list[str] = []
        orphaned: list[dict] = []
        if not items_root.exists():
            return {
                "dry_run": dry_run,
                "uuids_backfilled": uuids_backfilled,
                "migrated": migrated,
                "merged": merged,
                "manifests_written": manifests_written,
                "cleaned_empty": cleaned_empty,
                "orphaned": orphaned,
            }

        # Map historical identifiers from identifier_renamed events so interrupted legacy renames also recover cleanly.
        aliases_by_item: dict[str, list[str]] = {}
        with self.store.conn() as c:
            ren_rows = c.execute(
                "SELECT item_id, event FROM status_history WHERE event LIKE 'identifier_renamed (%' ORDER BY id"
            ).fetchall()
        for rr in ren_rows:
            ev = str(rr["event"] or "")
            if ev.startswith("identifier_renamed (") and " -> " in ev and ev.endswith(")"):
                old_a = ev[len("identifier_renamed ("):-1].split(" -> ", 1)[0].strip()
                if old_a:
                    aliases_by_item.setdefault(str(rr["item_id"]), []).append(old_a)

        orphan_root = self.root / "orphan_items"
        dry_claimed_names: set[str] = set()
        for item in all_items:
            uid = str(item.get("id") or "")
            ident = str(item.get("identifier") or "")
            has_valid_uuid = bool(uid and self._UUID_RE.match(uid))
            if not has_valid_uuid and not dry_run:
                continue
            target_uid = uid if has_valid_uuid else "(new-uuid)"
            uuid_dir = items_root / target_uid
            legacy_candidates: list[Path] = []
            if ident:
                legacy_candidates.append(items_root / ident)
            for alias in aliases_by_item.get(uid, []):
                if alias and alias != ident:
                    legacy_candidates.append(items_root / alias)
            if orphan_root.exists() and not (uuid_dir.exists() and any(uuid_dir.iterdir())):
                for name in ([ident] + [a for a in aliases_by_item.get(uid, []) if a != ident]):
                    if name:
                        legacy_candidates.extend(sorted(orphan_root.glob(f"{name}_*")))

            touched = False
            seen_cand: set[Path] = set()
            for legacy_dir in legacy_candidates:
                if legacy_dir in seen_cand:
                    continue
                seen_cand.add(legacy_dir)
                if not (legacy_dir.exists() and legacy_dir.is_dir() and legacy_dir != uuid_dir):
                    continue
                if legacy_dir.parent == items_root:
                    dry_claimed_names.add(legacy_dir.name)
                if not uuid_dir.exists() and not touched:
                    migrated.append({"identifier": ident, "uuid": uid, "action": "moved"})
                    if not dry_run:
                        shutil.move(str(legacy_dir), str(uuid_dir))
                else:
                    merged.append({"identifier": ident, "uuid": uid, "action": "merged"})
                    if not dry_run:
                        self._merge_legacy_tree(legacy_dir, uuid_dir)
                        shutil.rmtree(legacy_dir, ignore_errors=True)
                touched = True
            if uuid_dir.exists() or (touched and dry_run):
                manifest_missing = not (uuid_dir / "item.json").exists() if uuid_dir.exists() else True
                if touched or manifest_missing:
                    manifests_written += 1
                    if not dry_run:
                        self._write_item_manifest(item, uuid_dir)
                if touched and not dry_run:
                    self.store.bump_updated_at(uid)

        ts_tag = str(int(time.time()))
        for entry in sorted(items_root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            if entry.name in known_uuids:
                continue
            if dry_run and (entry.name in known_idents or entry.name in dry_claimed_names):
                continue
            try:
                has_contents = any(entry.iterdir())
            except OSError:
                has_contents = True
            if not has_contents:
                cleaned_empty.append(entry.name)
                if not dry_run:
                    shutil.rmtree(entry, ignore_errors=True)
            else:
                q_dst = orphan_root / f"{entry.name}_{ts_tag}"
                idx = 1
                while q_dst.exists():
                    idx += 1
                    q_dst = orphan_root / f"{entry.name}_{ts_tag}_{idx}"
                orphaned.append({"folder": entry.name, "quarantined_to": str(q_dst)})
                if not dry_run:
                    q_dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(entry), str(q_dst))

        return {
            "dry_run": dry_run,
            "uuids_backfilled": uuids_backfilled,
            "migrated": migrated,
            "merged": merged,
            "manifests_written": manifests_written,
            "cleaned_empty": cleaned_empty,
            "orphaned": orphaned,
        }

    def item_dir(self, identifier: str) -> Path:
        raw = str(identifier or "").strip()
        if raw:
            if self._UUID_RE.match(raw):
                return self.root / "items" / raw
            item = self.store.get_item(raw)
            if item and item.get("id"):
                return self.root / "items" / item["id"]
        return self.root / "items" / raw

    def _item(self, identifier: str) -> dict:
        item = self.store.get_item(identifier)
        if not item and self._UUID_RE.match(str(identifier or "").strip()):
            item = self.store.get_item_by_id(str(identifier).strip())
        if not item:
            raise WorkflowError(f"No item {identifier}", 404)
        return item

    def _event(self, item: dict, event: str, actor: dict | None = None) -> None:
        ts = self.store.add_event(item["id"], event, operator=actor["username"] if actor else "")
        folder = self.item_dir(item["id"])
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "status_history.log", "a") as fh:
            fh.write(f"{ts:.7f},{event}\n")

    def _is_packaging_active(self, item: dict) -> bool:
        if not item:
            return False
        uid = item["id"]
        ident = item.get("identifier", "")
        with self._jobs_lock:
            job = self._pkg_jobs.get(uid) or self._pkg_jobs.get(ident)
            if job and job.get("state") in ("queued", "running"):
                return True
        return item.get("state") == "packaging"

    def _require_state(self, item: dict, allowed: tuple[str, ...], action: str) -> None:
        if "packaging" not in allowed and self._is_packaging_active(item):
            raise WorkflowError(f"Cannot {action} while packaging is queued or running", 409)
        if item["state"] not in allowed:
            raise WorkflowError(f"Cannot {action} while the book is {item['state'].replace('_', ' ')}")

    def _capture_path(self, identifier: str, leaf_number: int) -> Path:
        return self.item_dir(identifier) / "capture" / f"{leaf_number:04d}.jpg"

    def _raw_path(self, identifier: str, leaf_number: int) -> Path:
        return self.item_dir(identifier) / "raw" / f"{leaf_number:04d}.jpg"

    def _jp2_path(self, identifier: str, leaf_number: int) -> Path:
        return self.item_dir(identifier) / "jp2" / f"{leaf_number:04d}.jp2"

    @staticmethod
    def _hardlink_or_copy(src: Path, dst: Path) -> None:
        """Create a zero-copy hardlink when on the same filesystem, else copy2."""
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst.unlink(missing_ok=True)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def _write_thumbs_from_source(
        self,
        source: Path | bytes | None,
        identifier: str,
        leaf_number: int,
        rotate_degree: int,
        *,
        upright_bgr=None,
    ) -> tuple[int, int] | None:
        """Upright preview (900 px) and list thumbnail (240 px) written atomically without full-frame re-decode when possible."""
        folder = self.item_dir(identifier) / "thumbs"
        (folder / "small").mkdir(parents=True, exist_ok=True)
        p1 = folder / f"{leaf_number:04d}.jpg"
        p2 = folder / "small" / f"{leaf_number:04d}.jpg"

        cv2 = processor.cv2

        def _write_cv_thumbs(img_bgr) -> None:
            h, w = img_bgr.shape[:2]
            if max(h, w) > THUMB_SIZE:
                sc = THUMB_SIZE / max(h, w)
                t_img = cv2.resize(img_bgr, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
            else:
                t_img = img_bgr
            ok1, b1 = cv2.imencode(".jpg", t_img, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            if ok1:
                t1 = p1.with_suffix(".part")
                t1.write_bytes(b1.tobytes())
                t1.replace(p1)
            th, tw = t_img.shape[:2]
            if max(th, tw) > SMALL_SIZE:
                sc2 = SMALL_SIZE / max(th, tw)
                s_img = cv2.resize(t_img, (max(1, int(tw * sc2)), max(1, int(th * sc2))), interpolation=cv2.INTER_AREA)
            else:
                s_img = t_img
            ok2, b2 = cv2.imencode(".jpg", s_img, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
            if ok2:
                t2 = p2.with_suffix(".part")
                t2.write_bytes(b2.tobytes())
                t2.replace(p2)

        if upright_bgr is not None and cv2 is not None:
            _write_cv_thumbs(upright_bgr)
            uh, uw = upright_bgr.shape[:2]
            return int(uw), int(uh)

        rot = int(rotate_degree) % 360
        # Fast DCT-reduced decode for large DSLR JPEGs (>= 2400px long edge -> 1/4 res in libjpeg)
        if isinstance(source, (bytes, bytearray)) and cv2 is not None and hasattr(cv2, "IMREAD_REDUCED_COLOR_4"):
            try:
                import numpy as np
                with Image.open(io.BytesIO(source)) as probe:
                    pw, ph = probe.size
                if max(pw, ph) >= 2400:
                    dec = cv2.imdecode(np.frombuffer(source, dtype=np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
                    if dec is not None:
                        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
                        work = cv2.rotate(dec, fwd[rot]) if rot in fwd else dec
                        _write_cv_thumbs(work)
                        return (ph, pw) if (rot % 180) != 0 else (pw, ph)
            except Exception:
                pass

        src_obj = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
        with Image.open(src_obj) as im:
            pw, ph = im.size
            im.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
            im = im.convert("RGB")
            if rotate_degree:
                im = im.rotate(-rotate_degree, expand=True)  # PIL turns counter-clockwise
            im.thumbnail((THUMB_SIZE, THUMB_SIZE))
            t1 = p1.with_suffix(".part")
            im.save(t1, "JPEG", quality=80)
            t1.replace(p1)
            im.thumbnail((SMALL_SIZE, SMALL_SIZE))
            t2 = p2.with_suffix(".part")
            im.save(t2, "JPEG", quality=75)
            t2.replace(p2)
            return (ph, pw) if (rot % 180) != 0 else (pw, ph)

    def _write_thumbs(self, identifier: str, leaf_number: int, rotate_degree: int) -> None:
        """Upright preview (900 px) and list thumbnail (240 px) from the camera JPEG."""
        cap = self._capture_path(identifier, leaf_number)
        src = cap if cap.exists() else self._raw_path(identifier, leaf_number)
        self._write_thumbs_from_source(src, identifier, leaf_number, rotate_degree)

    @staticmethod
    def _upright_dims_bytes(jpeg: bytes, rotate_degree: int) -> tuple[int, int]:
        with Image.open(io.BytesIO(jpeg)) as im:
            w, h = im.size
        return (h, w) if (int(rotate_degree) % 180) != 0 else (w, h)

    def _process_on_capture_img(
        self,
        jpeg: bytes,
        rotate_degree: int,
        page_type: str,
        *,
        fixed_box: list[float] | None = None,
    ) -> tuple[bytes, list[str], list[float] | None, object | None, float | None]:
        """Optionally straighten & trim unwanted edges on the fly while keeping upright work array in memory."""
        import numpy as np
        cv2 = processor.cv2
        rot = int(rotate_degree) % 360
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        inv = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}
        img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return jpeg, [], None, None, None
        work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
        if page_type == "Color Card" or not (self.s.auto_deskew_on_capture or self.s.auto_crop_on_capture or fixed_box):
            return jpeg, [], None, work, None
        before_h, before_w = work.shape[:2]
        changed = False
        notes: list[str] = []
        detected_norm: list[float] | None = None
        known_skew: float | None = None
        if self.s.auto_deskew_on_capture:
            deg = self._detect_skew(work)
            if abs(deg) > 0.15:
                work = processor.rotate_image(work, deg)
                changed = True
                notes.append(f"straightened {deg:+.2f}°")
                known_skew = 0.0
            else:
                known_skew = round(float(deg), 2)
        if self.s.auto_crop_on_capture or fixed_box:
            box = None
            from_locked = False
            if fixed_box and len(fixed_box) == 4:
                x0, y0, x1, y1 = [float(v) for v in fixed_box]
                if 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0:
                    box = [int(round(x0 * before_w)), int(round(y0 * before_h)),
                           int(round(x1 * before_w)), int(round(y1 * before_h))]
                    detected_norm = [round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4)]
                    from_locked = True
            if box is None:
                lg = self.s.laser_guide or {}
                box = self._detect_laser_box(work, color=lg.get("color", "red")) if (lg.get("enabled") and lg.get("auto_crop")) else None
                if box is None:
                    box = self._detect_crop(work)
                if box is not None and before_w > 0 and before_h > 0:
                    detected_norm = [
                        round(box[0] / before_w, 4), round(box[1] / before_h, 4),
                        round(box[2] / before_w, 4), round(box[3] / before_h, 4),
                    ]
            if box is not None:
                if from_locked:
                    box = self._shift_fixed_box_for_movement(work, box)
                    if before_w > 0 and before_h > 0:
                        detected_norm = [
                            round(box[0] / before_w, 4), round(box[1] / before_h, 4),
                            round(box[2] / before_w, 4), round(box[3] / before_h, 4),
                        ]
                cropped = processor.crop_image(work, box)
                if cropped.shape[:2] != work.shape[:2]:
                    work = cropped
                    changed = True
                    prefix = "laser-cropped" if from_locked else "cropped"
                    notes.append(f"{prefix} {before_w}×{before_h} → {cropped.shape[1]}×{cropped.shape[0]}")
        if not changed:
            return jpeg, [], detected_norm, work, known_skew
        out_raw = cv2.rotate(work, inv[rot]) if rot in inv else work
        ok, buf = cv2.imencode(".jpg", out_raw, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        return (buf.tobytes(), notes, detected_norm, work, known_skew) if ok else (jpeg, [], detected_norm, work, known_skew)

    def _process_on_capture(
        self,
        jpeg: bytes,
        rotate_degree: int,
        page_type: str,
        *,
        fixed_box: list[float] | None = None,
    ) -> tuple[bytes, list[str], list[float] | None]:
        """Optionally straighten & trim unwanted edges on the fly while preserving raw bytes."""
        proc_jpeg, notes, detected_norm, _, _ = self._process_on_capture_img(
            jpeg, rotate_degree, page_type, fixed_box=fixed_box
        )
        return proc_jpeg, notes, detected_norm

    @staticmethod
    def _detect_color_card(bgr) -> tuple[bool, dict]:
        """Verify that an image contains multi-patch chromatic Color Card regions (not just a text page or plain cover)."""
        import numpy as np
        cv2 = processor.cv2
        h, w = bgr.shape[:2]
        scale = min(1.0, 480.0 / max(1, h, w))
        small = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1 else bgr
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        mask = (sat >= 75) & (val >= 65) & (val <= 245)
        total = max(1, small.shape[0] * small.shape[1])
        sat_frac = float(mask.sum()) / total
        if sat_frac < 0.01:
            return False, {"hue_bins": 0, "sat_frac": round(sat_frac, 4)}
        bins = np.bincount((hue[mask] // 15).ravel(), minlength=12)
        min_px = max(12, int(total * 0.0012))
        active_bins = int((bins >= min_px).sum())
        return (active_bins >= 4), {"hue_bins": active_bins, "sat_frac": round(sat_frac, 4)}

    def _evaluate_leaf_qa_img(self, work, rotate_degree: int, page_type: str, blur_score: float,
                              auto_actions: list[str] | None = None,
                              *, known_skew: float | None = None,
                              check_border: bool = True,
                              small_bgr=None) -> tuple[list[dict], float, float]:
        """Run automated on-the-fly QA checks on an already-upright BGR NumPy array (resizing once)."""
        import numpy as np
        cv2 = processor.cv2
        if work is None:
            return [], -1.0, 0.0
        h, w = work.shape[:2]
        if small_bgr is None:
            scale = min(1.0, 960.0 / max(1, h, w))
            small_bgr = cv2.resize(work, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1 else work
        sh, sw = small_bgr.shape[:2]
        small_gray = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY)
        mean_luma = round(float(np.mean(small_gray)), 1)
        std_luma = round(float(np.std(small_gray)), 1)
        skew_angle = 0.0
        if page_type in ("Normal", "Title", "Technical", "Index", "Cover"):
            if known_skew is not None:
                skew_angle = known_skew
            else:
                try:
                    skew_angle = round(float(self._detect_skew(small_bgr)), 2)
                except Exception:
                    skew_angle = 0.0
        notes: list[dict] = []
        now = round(time.time(), 2)
        if auto_actions:
            notes.append({"code": "auto_processed", "severity": "info", "source": "system",
                          "note": "On-the-fly: " + ", ".join(auto_actions), "ts": now})
        if page_type == "Color Card":
            has_card, _ = self._detect_color_card(small_bgr)
            if not has_card:
                notes.append({
                    "code": "missing_color_card",
                    "severity": "error",
                    "source": "system",
                    "note": "No Color Card detected in image — a Color Card leaf must show the physical color card, not a page or cover image.",
                    "ts": now,
                })
        if not self.s.auto_qa:
            return notes, mean_luma, skew_angle
        if page_type != "Color Card" and std_luma < 8.0:
            notes.append({"code": "blank_frame", "severity": "warn", "source": "system",
                          "note": f"Low contrast / possible blank frame (σ={std_luma:.1f}) — verify page", "ts": now})
        if page_type != "Cover" and mean_luma < 45.0:
            notes.append({"code": "underexposed", "severity": "warn", "source": "system",
                          "note": f"Underexposed / dark page (brightness {mean_luma:.0f}/255 — increase lamp power or exposure)", "ts": now})
        clipped_white = float((small_gray >= 250).mean())
        if page_type in ("Normal", "Title", "Technical", "Index") and clipped_white > 0.28:
            notes.append({"code": "overexposed", "severity": "warn", "source": "system",
                          "note": f"Overexposed / blown highlights ({int(clipped_white * 100)}% clipped white — lower exposure or dim lamps)", "ts": now})
        # Light-source uniformity & specular hotspot checks on the actual page area (cache crop detect once)
        light_gray = small_gray
        cached_box: list[int] | None = None
        box_computed = False
        already_cropped = any("cropped" in a for a in (auto_actions or []))
        p20_img = float(np.percentile(small_gray, 20))
        if page_type != "Color Card" and p20_img <= 60.0 and not already_cropped:
            s_box = self._detect_crop(small_bgr)
            box_computed = True
            if s_box is not None:
                cached_box = [
                    int(round(s_box[0] * (w / max(1, sw)))), int(round(s_box[1] * (h / max(1, sh)))),
                    int(round(s_box[2] * (w / max(1, sw)))), int(round(s_box[3] * (h / max(1, sh)))),
                ]
                px0, py0, px1, py1 = s_box
                if px1 - px0 >= 40 and py1 - py0 >= 40:
                    light_gray = small_gray[py0:py1, px0:px1]
        mean_luma = round(float(np.mean(light_gray)), 1)
        lsh, lsw = light_gray.shape
        iy0, iy1 = int(lsh * 0.12), int(lsh * 0.88)
        ix0, ix1 = int(lsw * 0.12), int(lsw * 0.88)
        core = light_gray[iy0:iy1, ix0:ix1] if (iy1 > iy0 + 20 and ix1 > ix0 + 20) else light_gray
        ch, cw = core.shape
        if page_type in ("Normal", "Title", "Technical", "Index", "Cover") and ch >= 20 and cw >= 20 and std_luma >= 8.0:
            core_mean = float(np.mean(core))
            # If borders are mostly dark cradle cloth around a smaller page, compare lit page regions (>= 45)
            def _half_mean(arr):
                lit = arr[arr >= 45]
                return float(np.mean(lit)) if lit.size >= max(25, arr.size // 6) else float(np.mean(arr))
            lr_diff = abs(_half_mean(core[:, :cw // 2]) - _half_mean(core[:, cw // 2:]))
            tb_diff = abs(_half_mean(core[:ch // 2, :]) - _half_mean(core[ch // 2:, :]))
            if core_mean >= 40.0 and (lr_diff >= 34.0 or tb_diff >= 38.0):
                notes.append({
                    "code": "uneven_lighting",
                    "severity": "warn",
                    "source": "system",
                    "note": f"Uneven light source across page (L/R Δ{lr_diff:.0f}, T/B Δ{tb_diff:.0f}) — check cradle lamps",
                    "ts": now,
                })
            quads = [core[:ch // 2, :cw // 2], core[:ch // 2, cw // 2:], core[ch // 2:, :cw // 2], core[ch // 2:, cw // 2:]]
            max_q_glare = max(float((q >= 252).mean()) for q in quads)
            if core_mean < 210.0 and max_q_glare >= 0.12 and clipped_white <= 0.28:
                notes.append({
                    "code": "glare_hotspot",
                    "severity": "warn",
                    "source": "system",
                    "note": f"Lamp hotspot / specular glare detected ({int(max_q_glare * 100)}% in quadrant) — adjust light or glass angle",
                    "ts": now,
                })
        if self.s.blur_threshold > 0 and 0 <= blur_score < self.s.blur_threshold:
            notes.append({"code": "blurry", "severity": "warn", "source": "system",
                          "note": f"Blurry image (sharpness {blur_score} < {int(self.s.blur_threshold)}) — retake recommended", "ts": now})
        if page_type in ("Normal", "Title", "Technical", "Index", "Cover"):
            if abs(skew_angle) > 2.0:
                notes.append({"code": "skewed", "severity": "warn", "source": "system",
                              "note": f"Page skewed {skew_angle:+.1f}° — straighten recommended", "ts": now})
        if check_border and page_type != "Color Card" and not already_cropped:
            if not box_computed:
                s_box = self._detect_crop(small_bgr)
                if s_box is not None:
                    cached_box = [
                        int(round(s_box[0] * (w / max(1, sw)))), int(round(s_box[1] * (h / max(1, sh)))),
                        int(round(s_box[2] * (w / max(1, sw)))), int(round(s_box[3] * (h / max(1, sh)))),
                    ]
            if cached_box is not None:
                kept = ((cached_box[2] - cached_box[0]) * (cached_box[3] - cached_box[1])) / max(1, w * h)
                trimmed_pct = round((1.0 - kept) * 100)
                if trimmed_pct >= 6:
                    notes.append({"code": "unwanted_border", "severity": "info", "source": "system",
                                  "note": f"Unwanted outer margin (~{trimmed_pct}% border) — Auto crop available", "ts": now})
        return notes, mean_luma, skew_angle

    def _evaluate_leaf_qa(self, path: Path, rotate_degree: int, page_type: str, blur_score: float,
                          auto_actions: list[str] | None = None) -> tuple[list[dict], float, float]:
        """Run automated on-the-fly QA checks from an on-disk leaf image path."""
        cv2 = processor.cv2
        img = cv2.imread(str(path))
        if img is None:
            return [], -1.0, 0.0
        rot = int(rotate_degree) % 360
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
        return self._evaluate_leaf_qa_img(work, rotate_degree, page_type, blur_score, auto_actions=auto_actions)

    def _save_shot(self, identifier: str, leaf_number: int, jpeg: bytes, rotate_degree: int,
                   page_type: str = "Normal", *, is_raw: bool = True,
                   existing_notes: list[dict] | None = None,
                   fixed_box: list[float] | None = None,
                   side: str = "left",
                   defer_process: bool = False) -> tuple[float, int, int, float, float, list[dict]]:
        path = self._capture_path(identifier, leaf_number)
        path.parent.mkdir(parents=True, exist_ok=True)
        auto_actions: list[str] = []
        detected_norm: list[float] | None = None
        proc_jpeg = jpeg
        work_bgr = None
        if is_raw:
            raw_path = self._raw_path(identifier, leaf_number)
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            rtmp = raw_path.with_suffix(".part")
            rtmp.write_bytes(jpeg)
            rtmp.replace(raw_path)
            if defer_process:
                for uf in (self.item_dir(identifier) / "upright").glob(f"{leaf_number:04d}_*.jpg"):
                    uf.unlink(missing_ok=True)
                dims = self._write_thumbs_from_source(jpeg, identifier, leaf_number, rotate_degree)
                w, h = dims if dims else self._upright_dims_bytes(jpeg, rotate_degree)
                op_notes = [n for n in (existing_notes or []) if n.get("source") == "operator"]
                proc_note = {"code": "processing", "severity": "info", "source": "system",
                             "note": "Auto-deskew & crop running in background…", "ts": round(time.time(), 2)}
                return -1.0, w, h, -1.0, 0.0, [proc_note] + op_notes
            proc_jpeg, auto_actions, detected_norm, work_bgr, known_skew = self._process_on_capture_img(
                jpeg, rotate_degree, page_type, fixed_box=fixed_box
            )
            if auto_actions:
                self._hardlink_or_copy(raw_path, self.item_dir(identifier) / "originals" / f"{leaf_number:04d}.jpg")
        elif fixed_box is not None:
            proc_jpeg, auto_actions, detected_norm, work_bgr, known_skew = self._process_on_capture_img(
                jpeg, rotate_degree, page_type, fixed_box=fixed_box
            )
            if auto_actions:
                raw_path = self._raw_path(identifier, leaf_number)
                orig = self.item_dir(identifier) / "originals" / f"{leaf_number:04d}.jpg"
                if raw_path.exists() and not orig.exists():
                    self._hardlink_or_copy(raw_path, orig)
        else:
            known_skew = None
        tmp = path.with_suffix(".part")
        tmp.write_bytes(proc_jpeg)
        tmp.replace(path)
        for uf in (self.item_dir(identifier) / "upright").glob(f"{leaf_number:04d}_*.jpg"):
            uf.unlink(missing_ok=True)
        self._write_thumbs_from_source(proc_jpeg, identifier, leaf_number, rotate_degree, upright_bgr=work_bgr)
        if work_bgr is not None:
            h, w = int(work_bgr.shape[0]), int(work_bgr.shape[1])
        else:
            w, h = self._upright_dims_bytes(proc_jpeg, rotate_degree)
        op_notes = [n for n in (existing_notes or []) if n.get("source") == "operator"]
        if fixed_box is None:
            self._record_draft_laser_box(identifier, leaf_number, side, page_type, detected_norm)
        self._queue_jp2(identifier, leaf_number)
        if page_type != "Color Card":
            self._queue_ocr(identifier, leaf_number, rotate_degree, force=(page_type in ("Title", "Technical", "Index")))
        if work_bgr is not None:
            cv2 = processor.cv2
            bh, bw = work_bgr.shape[:2]
            bscale = min(1.0, 900.0 / max(1, bh, bw))
            small_bgr = cv2.resize(work_bgr, (max(1, int(bw * bscale)), max(1, int(bh * bscale))), interpolation=cv2.INTER_AREA) if bscale < 1 else work_bgr
            blur = self.compute_blur_score(small_bgr)
            sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa_img(
                work_bgr, rotate_degree, page_type, blur, auto_actions=auto_actions,
                known_skew=known_skew, check_border=(fixed_box is None), small_bgr=small_bgr,
            )
        else:
            blur = self.compute_blur_score(path)
            sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa(path, rotate_degree, page_type, blur, auto_actions=auto_actions)
        return blur, w, h, mean_luma, skew_angle, sys_notes + op_notes

    def _record_draft_laser_box(self, identifier: str, leaf_number: int, side: str,
                                page_type: str, detected_norm: list[float] | None) -> None:
        """Seed per-book laser crop outline on the first inside spread (Spread 1) before operator locks it."""
        if page_type in ("Color Card", "Cover"):
            return
        with self._jobs_lock:
            cur_item = self.store.get_item_by_id(identifier) if self._UUID_RE.match(str(identifier or "")) else None
            if cur_item is None:
                cur_item = self.store.get_item(identifier)
            if not cur_item:
                return
            lc = self._decode_json_field(cur_item.get("laser_crops"), {})
            if not isinstance(lc, dict):
                lc = {}
            if lc.get("locked"):
                return
            lg = self.s.laser_guide or {}
            fallback = [
                round(float(lg.get("left_x", 0.08)), 4),
                round(float(lg.get("top_y", 0.06)), 4),
                round(float(lg.get("right_x", 0.92)), 4),
                round(float(lg.get("bottom_y", 0.94)), 4),
            ]
            box = detected_norm if (detected_norm and len(detected_norm) == 4) else fallback
            spread1 = list(lc.get("spread1_leaves") or [])
            if not spread1 or leaf_number in spread1 or len(spread1) < 2:
                lc[side] = box
                if leaf_number not in spread1 and len(spread1) < 2:
                    spread1.append(leaf_number)
                    spread1.sort()
                lc["spread1_leaves"] = spread1
                if lc.get("left") and lc.get("right"):
                    lc["left"], lc["right"] = self._equalize_spread_boxes(lc["left"], lc["right"])
                lc.setdefault("color", lg.get("color", "red"))
                self.store.set_laser_crops(cur_item["id"], json.dumps(lc))

    def _fixed_crop_for_side(self, item: dict, side: str) -> list[float] | None:
        lc = self._decode_json_field(item.get("laser_crops"), {})
        if isinstance(lc, dict) and lc.get("locked"):
            box = lc.get(side)
            if isinstance(box, list) and len(box) == 4:
                return [float(v) for v in box]
        return None

    def _finish_leaf_background(self, identifier: str, leaf_number: int, side: str, page_type: str,
                                rotation: int, jpeg: bytes, existing_notes: list[dict] | None = None,
                                fixed_box: list[float] | None = None, actor: dict | None = None) -> None:
        """Worker job: deskew, laser/contour crop, update thumbs & QA notes, then chain JP2/OCR/pagination."""
        try:
            cur_item = self.store.get_item_by_id(identifier) if self._UUID_RE.match(str(identifier or "")) else None
            if cur_item is None:
                cur_item = self.store.get_item(identifier)
            if not cur_item:
                return
            uid = cur_item["id"]
            use_fixed = fixed_box or self._fixed_crop_for_side(cur_item, side)
            proc_jpeg, auto_actions, detected_norm, work_bgr, known_skew = self._process_on_capture_img(
                jpeg, rotation, page_type, fixed_box=use_fixed
            )
            cur_leaf = self.store.get_leaf(uid, leaf_number)
            if not cur_leaf:
                return
            path = self._capture_path(uid, leaf_number)
            path.parent.mkdir(parents=True, exist_ok=True)
            if auto_actions:
                raw_path = self._raw_path(uid, leaf_number)
                if raw_path.exists():
                    self._hardlink_or_copy(raw_path, self.item_dir(uid) / "originals" / f"{leaf_number:04d}.jpg")
            tmp = path.with_suffix(".part")
            tmp.write_bytes(proc_jpeg)
            tmp.replace(path)
            if auto_actions:
                for uf in (self.item_dir(uid) / "upright").glob(f"{leaf_number:04d}_*.jpg"):
                    uf.unlink(missing_ok=True)
                self._write_thumbs_from_source(proc_jpeg, uid, leaf_number, rotation, upright_bgr=work_bgr)
            cached_rw, cached_rh = int(cur_leaf.get("raw_width") or 0), int(cur_leaf.get("raw_height") or 0)
            if work_bgr is not None:
                cv2 = processor.cv2
                h, w = int(work_bgr.shape[0]), int(work_bgr.shape[1])
                raw_w, raw_h = (cached_rw, cached_rh) if (cached_rw > 0 and cached_rh > 0) else self._upright_dims_bytes(jpeg, rotation)
                bscale = min(1.0, 900.0 / max(1, h, w))
                small_bgr = cv2.resize(work_bgr, (max(1, int(w * bscale)), max(1, int(h * bscale))), interpolation=cv2.INTER_AREA) if bscale < 1 else work_bgr
                blur = self.compute_blur_score(small_bgr)
                sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa_img(
                    work_bgr, rotation, page_type, blur, auto_actions=auto_actions,
                    known_skew=known_skew, check_border=(use_fixed is None), small_bgr=small_bgr,
                )
            else:
                w, h = self._upright_dims_bytes(proc_jpeg, rotation)
                raw_w, raw_h = (cached_rw, cached_rh) if (cached_rw > 0 and cached_rh > 0) else self._upright_dims_bytes(jpeg, rotation)
                blur = self.compute_blur_score(path)
                sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa(
                    path, rotation, page_type, blur, auto_actions=auto_actions
                )
            # Re-read latest operator notes in case operator added a note while background job ran
            latest_leaf = self.store.get_leaf(uid, leaf_number) or cur_leaf
            cur_notes = self._decode_json_field(latest_leaf.get("qa_notes"), [])
            op_notes = [n for n in (cur_notes or existing_notes or []) if n.get("source") == "operator"]
            has_orig = 1 if (self.item_dir(uid) / "originals" / f"{leaf_number:04d}.jpg").exists() else 0
            self.store.update_leaf(
                uid, leaf_number,
                blur_score=blur, mean_luma=mean_luma, skew_angle=skew_angle,
                qa_notes=json.dumps(sys_notes + op_notes), width=w, height=h,
                raw_width=raw_w, raw_height=raw_h, raw_bytes=len(jpeg),
                cap_bytes=len(proc_jpeg), has_original=has_orig,
            )
            if use_fixed is None:
                self._record_draft_laser_box(uid, leaf_number, side, page_type, detected_norm)
            self._queue_jp2(uid, leaf_number)
            if page_type != "Color Card":
                self._queue_ocr(uid, leaf_number, rotation, force=(page_type in ("Title", "Technical", "Index")))
            self._queue_pagination_check(uid, leaf_number, rotation, page_type)
            if side in SPREAD_SIDES and page_type not in ("Color Card", "Cover"):
                leaves_now = self.store.list_leaves(uid)
                pair = self._spread_numbers(leaves_now, leaf_number)
                if len(pair) == 2:
                    l_a = next((x for x in leaves_now if x["leaf_number"] == pair[0]), None)
                    l_b = next((x for x in leaves_now if x["leaf_number"] == pair[1]), None)
                    if l_a and l_b and l_a.get("mean_luma", -1) >= 0 and l_b.get("mean_luma", -1) >= 0:
                        l_a["qa_notes"] = self._decode_json_field(l_a.get("qa_notes"), [])
                        l_b["qa_notes"] = self._decode_json_field(l_b.get("qa_notes"), [])
                        self._check_spread_lamp_balance(cur_item, l_a, l_b)
            # Only auto-detect book size on initial spreads or while book size isn't computed yet
            if page_type != "Color Card" and (float(cur_item.get("book_width_mm") or 0) <= 0 or leaf_number <= 3):
                self._maybe_auto_size(uid, actor=actor, _wait_proc=False)
        except Exception as exc:
            logging.getLogger("openscribe.service").warning(
                "Background leaf processing failed for %s leaf %s: %s", identifier, leaf_number, exc
            )
            try:
                cur_item = self.store.get_item_by_id(identifier) if self._UUID_RE.match(str(identifier or "")) else None
                if cur_item is None:
                    cur_item = self.store.get_item(identifier)
                if cur_item:
                    cur_leaf = self.store.get_leaf(cur_item["id"], leaf_number)
                    if cur_leaf:
                        notes = [n for n in self._decode_json_field(cur_leaf.get("qa_notes"), []) if n.get("code") != "processing"]
                        self.store.update_leaf(cur_item["id"], leaf_number, qa_notes=json.dumps(notes))
            except Exception:
                pass

    def _queue_capture_proc(self, identifier: str, leaf_number: int, side: str, page_type: str,
                            rotation: int, jpeg: bytes, existing_notes: list[dict] | None = None,
                            fixed_box: list[float] | None = None, actor: dict | None = None) -> None:
        key = self._job_key(identifier)
        with self._jobs_lock:
            self._proc_jobs[(key, leaf_number)] = self._proc_pool.submit(
                self._finish_leaf_background, key, leaf_number, side, page_type,
                rotation, jpeg, existing_notes, fixed_box, actor,
            )

    def _wait_processing(self, identifier: str) -> None:
        key = self._job_key(identifier)
        with self._jobs_lock:
            pending = [f for (ident, _), f in self._proc_jobs.items() if ident == key]
        for future in pending:
            try:
                future.result()
            except Exception:
                pass
        with self._jobs_lock:
            for k in [k for k in self._proc_jobs if k[0] == key]:
                del self._proc_jobs[k]

    def proc_progress(self, identifier: str) -> dict:
        item = self._item(identifier)
        key = item["id"]
        leaves = self.store.list_leaves(key)
        with self._jobs_lock:
            pending = sum(1 for (ident, _), fut in self._proc_jobs.items() if ident == key and not fut.done())
        total = len(leaves)
        return {"pending": pending, "ready": max(0, total - pending), "total": total, "background": bool(self.s.background_process)}

    @staticmethod
    def _upright_dims(path: Path, rotate_degree: int) -> tuple[int, int]:
        with Image.open(path) as im:
            w, h = im.size
        return (h, w) if (int(rotate_degree) % 180) != 0 else (w, h)

    @staticmethod
    def _scan_jpeg_sizes(directory: Path) -> dict[str, int]:
        """Return {filename: size_bytes} via a single os.scandir pass (avoids N individual stat() calls)."""
        out: dict[str, int] = {}
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    if entry.name.endswith(".jpg") and entry.is_file():
                        try:
                            out[entry.name] = entry.stat().st_size
                        except OSError:
                            pass
        except OSError:
            pass
        return out

    def _attach_raw_info(
        self,
        identifier: str,
        leaf: dict,
        *,
        raw_sizes: dict[str, int] | None = None,
        cap_sizes: dict[str, int] | None = None,
        orig_sizes: dict[str, int] | None = None,
        pending_db_updates: dict | None = None,
        allow_dim_probe: bool = True,
    ) -> dict:
        """Populate raw/original flags, upright raw dimensions, and byte sizes using DB + single-scandir caches."""
        cached_rw = int(leaf.get("raw_width") or 0)
        cached_rh = int(leaf.get("raw_height") or 0)
        cached_rb = int(leaf.get("raw_bytes") or 0)
        if cached_rb > 0 and cached_rw > 0 and cached_rh > 0:
            leaf["has_raw"] = True
            leaf["has_original"] = bool(leaf.get("has_original"))
            return leaf

        n = leaf["leaf_number"]
        fname = f"{n:04d}.jpg"
        raw_p = self._raw_path(identifier, n)
        cap_p = self._capture_path(identifier, n)

        if raw_sizes is not None:
            rb_disk = raw_sizes.get(fname, 0)
            has_raw = fname in raw_sizes
        else:
            has_raw = raw_p.exists()
            rb_disk = raw_p.stat().st_size if has_raw else 0

        if orig_sizes is not None:
            has_orig = fname in orig_sizes
        else:
            has_orig = (self.item_dir(identifier) / "originals" / fname).exists()

        leaf["has_raw"] = has_raw
        leaf["has_original"] = has_orig

        diff: dict = {}
        if bool(leaf.get("has_original")) != has_orig:
            diff["has_original"] = 1 if has_orig else 0

        if int(leaf.get("cap_bytes") or 0) <= 0:
            cb = cap_sizes.get(fname, 0) if cap_sizes is not None else (cap_p.stat().st_size if cap_p.exists() else 0)
            if cb > 0:
                leaf["cap_bytes"] = cb
                diff["cap_bytes"] = cb

        if has_raw and (cached_rb != rb_disk or cached_rw <= 0 or cached_rh <= 0):
            leaf["raw_bytes"] = rb_disk
            if rb_disk != cached_rb:
                diff["raw_bytes"] = rb_disk
            if allow_dim_probe and (cached_rw <= 0 or cached_rh <= 0):
                try:
                    rw, rh = self._upright_dims(raw_p, leaf["rotate_degree"])
                    leaf["raw_width"], leaf["raw_height"] = rw, rh
                    diff["raw_width"] = rw
                    diff["raw_height"] = rh
                except Exception:
                    pass

        if diff:
            if pending_db_updates is not None:
                pending_db_updates.update(diff)
            elif leaf.get("item_id"):
                try:
                    self.store.update_leaf(leaf["item_id"], n, **diff)
                except Exception:
                    pass
        return leaf

    @staticmethod
    def compute_blur_score(source) -> float:
        """Laplacian variance sharpness score on a <=900px normalized grayscale copy."""
        cv2 = processor.cv2
        if isinstance(source, (str, Path)):
            img = cv2.imread(str(source))
        else:
            img = source
        if img is None:
            return -1.0
        h, w = img.shape[:2]
        scale = min(1.0, 900.0 / max(h, w))
        if scale < 1.0:
            img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        return round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1)

    @staticmethod
    def _scene(page_type: str) -> str | None:
        return {"Color Card": "color_card", "Cover": "cover", "Title": "title", "Technical": "technical", "Index": "index"}.get(page_type)

    def _add_leaf(self, item: dict, number: int, side: str, shot, page_type: str, actor: dict | None = None) -> dict:
        rotation = self.book_rotation(item, side)
        bg = bool(self.s.background_process)
        fixed_box = None if bg else self._fixed_crop_for_side(item, side)
        blur_score, width, height, mean_luma, skew_angle, qa_notes = self._save_shot(
            item["identifier"], number, shot.jpeg, rotation, page_type=page_type, is_raw=True,
            fixed_box=fixed_box, side=side, defer_process=bg,
        )
        raw_w, raw_h = (width, height) if bg else self._upright_dims_bytes(shot.jpeg, rotation)
        if bg:
            cap_bytes = len(shot.jpeg)
            has_orig = 0
        else:
            cap_p = self._capture_path(item["identifier"], number)
            cap_bytes = cap_p.stat().st_size if cap_p.exists() else len(shot.jpeg)
            has_orig = 1 if (self.item_dir(item["identifier"]) / "originals" / f"{number:04d}.jpg").exists() else 0
        added = self.store.add_leaf(
            item["id"], leaf_number=number, side=side, page_type=page_type,
            rotate_degree=rotation, camera_time=shot.camera_time,
            orig_file_name=f"{number:04d}.jpg", camera_file=shot.camera_file,
            captured_by=actor["username"] if actor else "", blur_score=blur_score,
            mean_luma=mean_luma, skew_angle=skew_angle, qa_notes=json.dumps(qa_notes),
            width=width, height=height,
            raw_width=raw_w, raw_height=raw_h, raw_bytes=len(shot.jpeg),
            cap_bytes=cap_bytes, has_original=has_orig)
        added["qa_notes"] = qa_notes
        if page_type in ("Title", "Technical"):
            self._queue_metadata_extract(item["identifier"])
        if bg:
            added["processing"] = True
            added["has_raw"] = True
            added["has_original"] = False
            added["blurry"] = False
            self._queue_capture_proc(item["identifier"], number, side, page_type, rotation, shot.jpeg, actor=actor)
            return added
        self._queue_pagination_check(item["identifier"], number, rotation, page_type)
        return self._attach_raw_info(item["identifier"], added)

    # ---- background JP2 conversion ----------------------------------------
    def _queue_jp2(self, identifier: str, leaf_number: int) -> None:
        if not self.s.background_jp2:
            return
        key = self._job_key(identifier)
        src, dst = self._capture_path(key, leaf_number), self._jp2_path(key, leaf_number)
        ratio = self.s.jp2_ratio

        def job() -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            convert_to_jp2(src, dst, ratio, threads=1)  # 1 thread per pool worker avoids oversubscribing capture/proc CPUs

        with self._jobs_lock:
            self._jobs[(key, leaf_number)] = self._pool.submit(job)

    def _wait_jp2(self, identifier: str) -> None:
        key = self._job_key(identifier)
        self._wait_processing(key)
        with self._jobs_lock:
            pending = [f for (ident, _), f in self._jobs.items() if ident == key]
        for future in pending:
            try:
                future.result()
            except Exception:  # packaging converts this leaf again and reports a real failure
                pass
        with self._jobs_lock:
            for k in [k for k in self._jobs if k[0] == key]:
                del self._jobs[k]

    def jp2_progress(self, identifier: str) -> dict:
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        folder = self.item_dir(identifier)
        cap_dir, jp2_dir = folder / "capture", folder / "jp2"
        if not leaves or not jp2_dir.exists() or not cap_dir.exists():
            return {"ready": 0, "total": len(leaves), "background": self.s.background_jp2}
        cap_mtimes: dict[str, int] = {}
        try:
            with os.scandir(cap_dir) as it:
                for ent in it:
                    if ent.is_file():
                        cap_mtimes[ent.name] = ent.stat().st_mtime_ns
        except OSError:
            pass
        jp2_mtimes: dict[str, int] = {}
        try:
            with os.scandir(jp2_dir) as it:
                for ent in it:
                    if ent.is_file():
                        jp2_mtimes[ent.name] = ent.stat().st_mtime_ns
        except OSError:
            pass
        ready = 0
        for l in leaves:
            n = l["leaf_number"]
            cm = cap_mtimes.get(f"{n:04d}.jpg")
            jm = jp2_mtimes.get(f"{n:04d}.jp2")
            if cm is not None and jm is not None and jm >= cm:
                ready += 1
        return {"ready": ready, "total": len(leaves), "background": self.s.background_jp2}

    def _queue_ocr(self, identifier: str, leaf_number: int, rotate_degree: int = 0, *, force: bool = False) -> None:
        if not force and not (self.s.generate_pdf_ocr and self.s.background_ocr):
            return
        from .ocr_pdf import ocr_capabilities
        if not ocr_capabilities().get("tesseract_available"):
            return
        key = self._job_key(identifier)
        src = self._capture_path(key, leaf_number)
        ocr_dir = self.item_dir(key) / "ocr"
        lang = self.s.ocr_language or "eng"
        ppi = int(self.s.ppi)

        def job() -> None:
            from .metadata_extract import ocr_leaf_text
            ocr_leaf_text(src, rotate_degree, ocr_dir, leaf_number, lang=lang, dpi=ppi)

        with self._jobs_lock:
            self._ocr_jobs[(key, leaf_number)] = self._ocr_pool.submit(job)

    def _wait_meta(self, identifier: str) -> None:
        key = self._job_key(identifier)
        with self._jobs_lock:
            fut = self._meta_jobs.get(key)
        if fut is not None:
            try:
                fut.result()
            except Exception:
                pass
            with self._jobs_lock:
                self._meta_jobs.pop(key, None)

    def _queue_metadata_extract(self, identifier: str) -> None:
        key = self._job_key(identifier)

        def job() -> None:
            try:
                self.extract_metadata(key, lookup_isbn=True, quiet_if_empty=True)
            except Exception as exc:
                logging.getLogger("openscribe.service").debug("Background metadata extract skipped for %s: %s", identifier, exc)

        with self._jobs_lock:
            self._meta_jobs[key] = self._pool.submit(job)

    def _wait_ocr(self, identifier: str) -> None:
        key = self._job_key(identifier)
        self._wait_processing(key)
        with self._jobs_lock:
            pending = [f for (ident, _), f in self._ocr_jobs.items() if ident == key]
        for future in pending:
            try:
                future.result()
            except Exception:
                pass
        with self._jobs_lock:
            for k in [k for k in self._ocr_jobs if k[0] == key]:
                del self._ocr_jobs[k]
        self._wait_page_jobs(key)

    def _wait_page_jobs(self, identifier: str) -> None:
        key = self._job_key(identifier)
        with self._jobs_lock:
            pending = [f for (ident, _), f in self._page_jobs.items() if ident == key]
        for future in pending:
            try:
                future.result()
            except Exception:
                pass
        with self._jobs_lock:
            for k in [k for k in self._page_jobs if k[0] == key]:
                del self._page_jobs[k]

    def _queue_pagination_check(self, identifier: str, leaf_number: int, rotate_degree: int = 0, page_type: str = "Normal") -> None:
        if page_type not in ("Normal", "Index") or not self.s.auto_qa:
            return
        from .ocr_pdf import ocr_capabilities
        key = self._job_key(identifier)
        ocr_txt = self.item_dir(key) / "ocr" / f"{leaf_number:04d}.txt"
        if self._page_num_reader is None and not ocr_txt.exists() and not ocr_capabilities().get("tesseract_available"):
            return
        src = self._capture_path(key, leaf_number)
        lang = self.s.ocr_language or "eng"
        reader = self._page_num_reader

        def job() -> None:
            try:
                res = extract_printed_page_number(
                    src, rotate_degree, ocr_txt_path=ocr_txt, lang=lang, custom_reader=reader,
                )
                pn = res.get("printed_page")
                if pn is None:
                    return
                item = self.store.get_item_by_id(key) if self._UUID_RE.match(key) else self.store.get_item(key)
                if not item:
                    return
                leaf = self.store.get_leaf(item["id"], leaf_number)
                if leaf and leaf.get("printed_page") is None:
                    self.store.update_leaf(item["id"], leaf_number, printed_page=int(pn))
            except Exception as exc:
                logging.getLogger("openscribe.service").debug("Background page-number check failed for %s leaf %s: %s", identifier, leaf_number, exc)

        with self._jobs_lock:
            self._page_jobs[(key, leaf_number)] = self._ocr_pool.submit(job)

    def check_pagination(
        self,
        identifier: str,
        leaf_numbers: list[int] | None = None,
        *,
        quiet: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Observe printed page numbers across Normal/Index leaves and detect missing in-between pages."""
        item = self._item(identifier)
        self._wait_page_jobs(identifier)
        leaves = self.store.list_leaves(item["id"])
        target_set = set(leaf_numbers) if leaf_numbers is not None else None
        lang = self.s.ocr_language or "eng"
        ocr_dir = self.item_dir(identifier) / "ocr"
        for leaf in leaves:
            if leaf.get("page_type") not in ("Normal", "Index"):
                continue
            n = int(leaf["leaf_number"])
            if target_set is not None and n not in target_set:
                continue
            if leaf.get("printed_page") is not None and target_set is None:
                continue
            src = self._capture_path(identifier, n)
            if not src.exists():
                continue
            res = extract_printed_page_number(
                src,
                leaf.get("rotate_degree", 0),
                ocr_txt_path=ocr_dir / f"{n:04d}.txt",
                lang=lang,
                custom_reader=self._page_num_reader,
            )
            pn = res.get("printed_page")
            if pn is not None:
                self.store.update_leaf(item["id"], n, printed_page=int(pn))
                leaf["printed_page"] = int(pn)
        seq = analyze_page_sequence(leaves, item.get("page_progression") or "lr")
        if not quiet:
            self._event(item, f"pagination_checked ({seq['status']}, {len(seq['gaps'])} gap(s))", actor)
        return seq

    @staticmethod
    def _alignment_summary(leaves: list[dict], threshold: float = 2.0) -> dict:
        """Summarize book alignment/straightness from leaf skew angles without blocking capture."""
        doc_types = ("Normal", "Title", "Technical", "Index", "Cover")
        doc_leaves = [l for l in leaves if l.get("page_type") in doc_types]
        if not doc_leaves:
            return {
                "status": "idle",
                "threshold": threshold,
                "max_abs_skew": 0.0,
                "latest_skew": 0.0,
                "latest_by_side": {},
                "tilted_leaves": [],
                "tilted_count": 0,
                "streak": 0,
                "direction": "straight",
                "hint": "No document spreads captured yet",
            }
        # Group recent captures into spreads (pair L+R, or standalone leaf/insert/folio)
        spreads: list[list[dict]] = []
        i = 0
        while i < len(leaves):
            cur = leaves[i]
            if cur.get("side") == "left" and i + 1 < len(leaves) and leaves[i + 1].get("side") == "right":
                spreads.append([cur, leaves[i + 1]])
                i += 2
            else:
                spreads.append([cur])
                i += 1
        latest_group = [l for l in spreads[-1] if l.get("page_type") in doc_types] or [doc_leaves[-1]]
        latest_by_side: dict[str, float] = {}
        tilted_latest: list[dict] = []
        worst_leaf = latest_group[0]
        worst_abs = -1.0
        for leaf in latest_group:
            sk = round(float(leaf.get("skew_angle") or 0.0), 2)
            latest_by_side[str(leaf.get("side") or "page")] = sk
            if abs(sk) > worst_abs:
                worst_abs = abs(sk)
                worst_leaf = leaf
            if abs(sk) > threshold:
                tilted_latest.append({
                    "leaf_number": leaf["leaf_number"],
                    "side": leaf["side"],
                    "skew_angle": sk,
                })
        streak = 0
        for grp in reversed(spreads):
            grp_docs = [l for l in grp if l.get("page_type") in doc_types]
            if not grp_docs:
                continue
            if any(abs(float(l.get("skew_angle") or 0.0)) > threshold for l in grp_docs):
                streak += 1
            else:
                break
        all_tilted = [
            {"leaf_number": l["leaf_number"], "side": l["side"], "skew_angle": round(float(l.get("skew_angle") or 0.0), 2)}
            for l in doc_leaves
            if abs(float(l.get("skew_angle") or 0.0)) > threshold
        ]
        worst_skew = round(float(worst_leaf.get("skew_angle") or 0.0), 2)
        if tilted_latest:
            nudge = "counter-clockwise" if worst_skew > 0 else "clockwise"
            hint = (
                f"Book tilted: Leaf {worst_leaf['leaf_number']} ({worst_leaf['side']}) "
                f"{worst_skew:+.1f}° — nudge slightly {nudge}"
            )
            if streak >= 2:
                hint += f" ({streak} spreads in a row)"
            status = "tilted"
            direction = "clockwise" if worst_skew > 0 else "counter-clockwise"
        else:
            status = "straight"
            direction = "straight"
            hint = f"Book aligned (max {abs(worst_skew):.1f}°)"
        return {
            "status": status,
            "threshold": threshold,
            "max_abs_skew": round(max(0.0, worst_abs), 2),
            "latest_skew": worst_skew,
            "latest_by_side": latest_by_side,
            "tilted_leaves": tilted_latest,
            "tilted_count": len(all_tilted),
            "streak": streak,
            "direction": direction,
            "hint": hint,
        }

    # ---- books -----------------------------------------------------------
    def _check_book_fields(self, fields: dict, *, actor: dict | None = None, current_collection_set: str = "") -> dict:
        clean = {}
        allowed_sets = self.allowed_collection_sets()
        for key, value in fields.items():
            if key not in BOOK_FIELDS:
                raise WorkflowError(f"Not a book field: {key}", 422)
            if key == "ppi":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise WorkflowError("ppi must be a whole number", 422) from None
                if not 72 <= value <= 1200:
                    raise WorkflowError("ppi must be between 72 and 1200", 422)
            elif key in ("rights_noindex", "rights_printdisabled"):
                value = 1 if bool(value) and str(value).lower() not in ("0", "false", "no") else 0
            else:
                value = str(value or "").strip()
            if key == "identifier":
                if not IDENTIFIER_RE.match(value):
                    raise WorkflowError(IDENTIFIER_ERR, 422)
            if key == "title" and not value:
                raise WorkflowError("Title is required", 422)
            if key == "collection_set":
                if value not in self.collection_sets:
                    raise WorkflowError(f"Unknown collection set: {value}", 422)
                if value not in allowed_sets and value != current_collection_set:
                    raise WorkflowError(f"Collection set {value} is not allowed on this station", 422)
            if key == "page_progression" and value not in PAGE_PROGRESSIONS:
                raise WorkflowError("Page progression must be lr or rl", 422)
            if key == "language" and not value:
                value = "Eng"
            if key == "scan_mode" and value and value not in SCAN_MODES:
                raise WorkflowError(f"scan_mode must be one of {', '.join(SCAN_MODES)}", 422)
            if key == "destination":
                dest_aliases = {
                    "repub": "repub", "research_desk": "repub", "research desk": "repub",
                    "ia": "ia", "internet_archive": "ia", "internet archive": "ia",
                }
                value = dest_aliases.get((value or "repub").lower(), (value or "repub").lower())
                if value not in DESTINATIONS:
                    raise WorkflowError("Destination must be repub or ia", 422)
            if key == "rights_status" and value not in RIGHTS_STATUSES:
                raise WorkflowError(f"rights_status must be one of {', '.join(r or 'unset' for r in RIGHTS_STATUSES)}", 422)
            if key == "license_url" and value and not value.startswith(("http://", "https://")):
                raise WorkflowError("License URL must start with http:// or https://", 422)
            clean[key] = value
        if clean.get("rights_status") in ("in_copyright", "unsure"):
            clean["rights_noindex"] = 1
            clean["rights_printdisabled"] = 1
        elif clean.get("rights_status") in ("public_domain", "permission"):
            clean.setdefault("rights_noindex", 0)
            clean.setdefault("rights_printdisabled", 0)
        return clean

    def suggest_identifier(self, title: str = "", prefix: str = "") -> dict:
        """Generate a unique, Internet-Archive-valid identifier from title + optional prefix (transliterating Unicode)."""
        clean_p = clean_prefix(prefix)
        translit = transliterate_text(title)
        cand = ""
        for attempt in range(16):
            uid_len = 4 if attempt < 12 else 6
            trial = compose_identifier(title, prefix, uid=random_uid(uid_len))
            if not self.store.get_item(trial):
                cand = trial
                break
        if not cand:
            cand = compose_identifier(title, prefix, uid=f"{int(time.time()) % 100000:05d}")
        return {
            "identifier": cand,
            "prefix": clean_p,
            "transliterated_title": translit,
            "non_ascii_input": any(ord(c) > 127 for c in f"{title}{prefix}"),
            "length": len(cand),
            "max_length": IDENTIFIER_MAX,
        }

    def create_item(self, *, identifier: str = "", title: str, identifier_prefix: str = "", actor: dict | None = None, **fields) -> dict:
        if not str(title or "").strip():
            raise WorkflowError("Title is required", 422)
        identifier = str(identifier or "").strip()
        if not identifier:
            identifier = self.suggest_identifier(title=title, prefix=identifier_prefix)["identifier"]
        if not IDENTIFIER_RE.match(identifier):
            raise WorkflowError(IDENTIFIER_ERR, 422)
        if self.store.get_item(identifier):
            raise WorkflowError(f"Identifier {identifier} already exists")
        defaults = {k: v for k, v in self.s.book_defaults.items() if k in BOOK_FIELDS and k != "identifier"}
        given = {k: v for k, v in fields.items() if v not in (None, "")}
        if actor:  # the signed-in agent is the book's operator
            given["operator"] = actor["username"]
        values = self._check_book_fields({**defaults, **given, "title": title})
        uid = str(uuid.uuid4())
        self.item_dir(uid).mkdir(parents=True, exist_ok=True)
        item = self.store.create_item(id=uid, identifier=identifier, state="identifier_assigned", **values)
        self._write_item_manifest(item, self.item_dir(uid))
        eff_mode = values.get("scan_mode") or self.s.scan_mode
        profile = "folio" if eff_mode == "folio" else "book"
        cal = (self.s.calibration or {}).get(profile)
        if cal:
            rot_kw = {k: cal[k] for k in ("rot_left", "rot_right", "rot_insert") if k in cal}
            if rot_kw:
                self.store.set_book_rotations(item["id"], **rot_kw)
            if cal.get("scale_ppi") or cal.get("scale_unit"):
                self.store.set_scale(
                    item["id"],
                    scale_ppi=cal.get("scale_ppi"),
                    scale_unit=cal.get("scale_unit"),
                    scale_source=cal.get("scale_source"),
                )
            item = self._item(identifier)
        if getattr(self.s, "auto_apply_laser_preset", True):
            preset = self._load_laser_preset(eff_mode)
            if preset:
                lc = {r: [round(float(v), 4) for v in preset[r]]
                      for r in ROLES if isinstance(preset.get(r), list) and len(preset[r]) == 4}
                if lc:
                    if preset.get("color") in ("red", "green"):
                        lc["color"] = preset["color"]
                    lc["locked"] = True
                    lc["auto_preset"] = True
                    lc["preset_from"] = str(preset.get("saved_from") or "")
                    lc["locked_at"] = round(time.time(), 2)
                    self.store.set_laser_crops(item["id"], json.dumps(lc))
                    item = self._item(identifier)
        self._event(item, "uuid_assigned", actor)
        self._event(item, "identifier_assigned", actor)
        return self.get_item(identifier)

    def _validate_rename_identifier(self, old_id: str, new_id: str) -> None:
        if new_id == old_id:
            return
        if self.store.get_item(new_id):
            raise WorkflowError(f"Identifier {new_id} already exists")
        item = self._item(old_id)
        if self._is_packaging_active(item):
            raise WorkflowError("Cannot rename identifier while packaging is queued or running", 409)

    def _apply_rename_identifier_fs(self, old_id: str, new_id: str) -> None:
        """Clear stale package outputs and migrate external staged artifacts (keep UUID item workspace fixed)."""
        if new_id == old_id:
            return
        uid = self._job_key(old_id)
        self._wait_meta(uid)
        work_dir = self.item_dir(uid)
        work_dir.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(work_dir / "package", ignore_errors=True)
        old_local = self.local_books_dir() / old_id
        new_local = self.local_books_dir() / new_id
        if old_local.exists():
            if new_local.exists():
                shutil.rmtree(new_local, ignore_errors=True)
            new_local.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old_local), str(new_local))
            for suf in ("_jp2.zip", "_orig_jp2.tar", "_preimage.zip", "_cropped.zip", "_orig_raw.zip", "_meta.xml", "_checksums.json", "_corrections.zip",
                        ".pdf", "_hocr.html", "_hocr.html.gz", "_djvu.txt"):
                (new_local / f"{old_id}{suf}").unlink(missing_ok=True)
        outbox = getattr(self.repub, "outbox", None)
        if outbox:
            old_out = Path(outbox) / old_id
            new_out = Path(outbox) / new_id
            if old_out.exists():
                if new_out.exists():
                    shutil.rmtree(new_out, ignore_errors=True)
                new_out.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old_out), str(new_out))
        with self._jobs_lock:
            self._pkg_jobs.pop(old_id, None)
            self._pkg_jobs.pop(uid, None)
        presets_path = self._laser_presets_path()
        if presets_path.exists():
            try:
                pdata = json.loads(presets_path.read_text())
                changed_p = False
                for mdata in (pdata or {}).values():
                    if isinstance(mdata, dict) and mdata.get("saved_from") == old_id:
                        mdata["saved_from"] = new_id
                        changed_p = True
                if changed_p:
                    presets_path.write_text(json.dumps(pdata, indent=2))
            except Exception:
                pass

    def update_book(self, identifier: str, fields: dict, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        if self._is_packaging_active(item):
            raise WorkflowError("Cannot edit book details while packaging is queued or running", 409)
        if "operator" in fields and actor and actor["role"] != "admin":
            raise WorkflowError("Only an admin can change a book's operator", 403)
        if item["state"] not in REVIEWING:
            if set(fields.keys()) <= {"destination"} and item["state"] in ("packaging_completed", "under_correction"):
                pass
            else:
                raise WorkflowError("Book details are locked once the book is packaged. Reopen the book to edit them.")
        clean = self._check_book_fields(fields, current_collection_set=item.get("collection_set", ""))
        if not clean:
            raise WorkflowError("Nothing to change", 422)
        old_id = item["identifier"]
        new_id = clean.get("identifier", old_id)
        renamed = new_id != old_id
        if renamed:
            self._validate_rename_identifier(old_id, new_id)
        else:
            clean.pop("identifier", None)
        self._push_undo(item, "Edit book details", leaf_numbers=[])
        if renamed:
            self._apply_rename_identifier_fs(old_id, new_id)
        self.store.update_item(item["id"], **clean)
        if "rights_status" in clean and clean["rights_status"]:
            with self.store.conn() as c:
                c.execute("UPDATE items SET rights_decided_by = ?, rights_decided_at = ? WHERE id = ?",
                          (actor["username"] if actor else "", round(time.time(), 2), item["id"]))
        if renamed:
            item["identifier"] = new_id
            self._event(item, f"identifier_renamed ({old_id} -> {new_id})", actor)
        updated = self.store.get_item_by_id(item["id"])
        if updated:
            self._write_item_manifest(updated)
        if getattr(self, "portal", None):
            self.portal.request_sync()
        self._notify_mantapa(item["id"], immediate=True)
        return self.get_item(new_id)

    def delete_item(self, identifier: str, actor: dict | None = None) -> dict:
        """Remove a book (e.g., test/aborted item) from the station queue and delete its local files."""
        item = self._item(identifier)
        uid = item["id"]
        if self._is_packaging_active(item):
            raise WorkflowError("Cannot remove a book while packaging is queued or running", 409)
        self._wait_jp2(uid)
        self._wait_ocr(uid)
        self._wait_meta(uid)
        work_dir = self.item_dir(uid)
        self.store.delete_item(uid)
        with self._jobs_lock:
            self._pkg_jobs.pop(uid, None)
            self._pkg_jobs.pop(identifier, None)
        shutil.rmtree(work_dir, ignore_errors=True)
        shutil.rmtree(self.root / "items" / identifier, ignore_errors=True)
        shutil.rmtree(self.local_books_dir() / identifier, ignore_errors=True)
        shutil.rmtree(self.root / "scribe_books" / identifier, ignore_errors=True)
        logging.getLogger("openscribe.service").info(
            "Book %s (%s) removed from queue by %s",
            identifier,
            item["state"],
            actor["username"] if actor else "system",
        )
        if getattr(self, "portal", None):
            self.portal.record_deleted_book(uid, identifier)
            self.portal.request_sync()
        return {"deleted": identifier, "title": item.get("title") or ""}

    # ---- undo stack per book (surgical last-5 actions; cleared on finalize) ---
    _UNDO_LIMIT = 5

    @staticmethod
    def _link_or_copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    def _clear_undo(self, identifier: str) -> None:
        """Remove all temporary .undo snapshots for an item (e.g. once finalized/packaged)."""
        shutil.rmtree(self.item_dir(identifier) / ".undo", ignore_errors=True)

    def _clear_transient_dirs(self, identifier: str, *names: str) -> None:
        """Delete temporary UI/retake working directories once their stage is done."""
        folder = self.item_dir(identifier)
        for name in names:
            shutil.rmtree(folder / name, ignore_errors=True)

    @staticmethod
    def _trim_dir_files(directory: Path, *, max_files: int, pattern: str = "*.jpg",
                        exclude_substr: str = "") -> None:
        """Keep at most `max_files` newest matching files in `directory`, removing older cache entries."""
        if max_files < 0 or not directory.is_dir():
            return
        files = [
            p for p in directory.glob(pattern)
            if p.is_file() and (not exclude_substr or exclude_substr not in p.name)
        ]
        if len(files) <= max_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for old in files[: len(files) - max_files]:
            old.unlink(missing_ok=True)

    @staticmethod
    def _compact_retake_image(path: Path, *, max_edge: int = 1600, quality: int = 75) -> None:
        """Shrink superseded retake JPEGs so active retake history stays tiny (~150 KB/shot instead of 6 MB+)."""
        try:
            if not path.is_file() or path.stat().st_size <= 250_000:
                return
            cv2 = processor.cv2
            if cv2 is not None:
                img = cv2.imread(str(path))
                if img is not None:
                    h, w = img.shape[:2]
                    if max(h, w) > max_edge:
                        sc = max_edge / max(h, w)
                        img = cv2.resize(img, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
                    tmp = path.with_suffix(".part")
                    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
                    if ok:
                        tmp.write_bytes(buf.tobytes())
                        tmp.replace(path)
                        return
            with Image.open(path) as im:
                rgb = im.convert("RGB")
                rgb.thumbnail((max_edge, max_edge))
                tmp = path.with_suffix(".part")
                rgb.save(tmp, "JPEG", quality=int(quality))
                tmp.replace(path)
        except Exception:
            path.with_suffix(".part").unlink(missing_ok=True)

    def _clear_finalized_undo_dirs(self) -> None:
        """Reclaim temporary .undo, upright/, and retakes/ directories on startup and compact legacy retake caches."""
        for it in self.store.list_items():
            uid = it["id"]
            st = it.get("state")
            folder = self.item_dir(uid)
            if st in ("ready_for_packaging", "packaging_completed", "upload_queued"):
                for sub in (".undo", "upright", "retakes"):
                    target = folder / sub
                    if target.exists():
                        shutil.rmtree(target, ignore_errors=True)
            elif st in ("scribing", "under_correction"):
                self._trim_undo(uid)
                rdir = folder / "retakes"
                if rdir.is_dir():
                    self._trim_dir_files(rdir, max_files=1)
                    for rf in rdir.glob("*.jpg"):
                        self._compact_retake_image(rf)

    @staticmethod
    def _dir_size_and_count(directory: Path) -> tuple[int, int]:
        if not directory.is_dir():
            return 0, 0
        total_b = 0
        total_n = 0
        for p in directory.rglob("*"):
            if p.is_file():
                try:
                    total_b += int(p.stat().st_size)
                    total_n += 1
                except OSError:
                    pass
        return total_b, total_n

    def audit_redundant_copies(self) -> dict:
        """Identify unwanted multiple retake copies, high-retake leaves (>=2x), and stale .undo/upright caches."""
        books: list[dict] = []
        total_retake_files = 0
        total_retake_bytes = 0
        total_undo_bytes = 0
        total_upright_bytes = 0
        total_reclaim_bytes = 0
        books_with_high_retakes = 0

        items = self.store.list_items()
        for it in items:
            uid = it["id"]
            ident = it["identifier"]
            st = str(it.get("state") or "")
            folder = self.item_dir(uid)
            leaves = self.store.list_leaves(uid)

            high_leaves = [
                {
                    "leaf_number": int(l["leaf_number"]),
                    "retakes": int(l.get("retakes") or 0),
                    "page_type": str(l.get("page_type") or "Normal"),
                }
                for l in leaves
                if int(l.get("retakes") or 0) >= 2
            ]
            max_retakes = max((int(l.get("retakes") or 0) for l in leaves), default=0)
            sum_retakes = sum(int(l.get("retakes") or 0) for l in leaves)

            retake_b, retake_n = self._dir_size_and_count(folder / "retakes")
            undo_b, undo_n = self._dir_size_and_count(folder / ".undo")
            upright_b, upright_n = self._dir_size_and_count(folder / "upright")

            is_scribing = st in ("scribing", "under_correction")
            if is_scribing:
                # Reclaim all retakes/ and upright/, plus any older image-bearing .undo snapshots beyond the newest 1
                reclaim_b = retake_b + upright_b
                undo_steps = self._undo_steps(uid)
                img_steps = [s for s in undo_steps if any((s / sub).is_dir() for sub in ("capture", "raw", "originals"))]
                for old_img in img_steps[:-1]:
                    b, _ = self._dir_size_and_count(old_img)
                    reclaim_b += b
                rem_steps = [s for s in undo_steps if s not in set(img_steps[:-1])]
                if len(rem_steps) > self._UNDO_LIMIT:
                    for old_step in rem_steps[:-self._UNDO_LIMIT]:
                        b, _ = self._dir_size_and_count(old_step)
                        reclaim_b += b
            else:
                reclaim_b = retake_b + undo_b + upright_b

            total_retake_files += retake_n
            total_retake_bytes += retake_b
            total_undo_bytes += undo_b
            total_upright_bytes += upright_b
            total_reclaim_bytes += reclaim_b
            if high_leaves:
                books_with_high_retakes += 1

            if reclaim_b > 0 or retake_n > 0 or high_leaves:
                books.append({
                    "id": uid,
                    "identifier": ident,
                    "title": it.get("title") or ident,
                    "state": st,
                    "retake_files": retake_n,
                    "retake_bytes": retake_b,
                    "undo_files": undo_n,
                    "undo_bytes": undo_b,
                    "upright_files": upright_n,
                    "upright_bytes": upright_b,
                    "reclaimable_bytes": reclaim_b,
                    "max_retakes": max_retakes,
                    "total_retakes": sum_retakes,
                    "high_retake_leaves": high_leaves[:25],
                })

        books.sort(key=lambda b: (b["reclaimable_bytes"], b["max_retakes"], b["total_retakes"]), reverse=True)
        return {
            "books_scanned": len(items),
            "books_flagged": len(books),
            "books_with_high_retakes": books_with_high_retakes,
            "total_retake_files": total_retake_files,
            "total_retake_bytes": total_retake_bytes,
            "total_undo_bytes": total_undo_bytes,
            "total_upright_bytes": total_upright_bytes,
            "total_reclaimable_bytes": total_reclaim_bytes,
            "books": books,
        }

    def clean_redundant_copies(self, *, actor: dict | None = None) -> dict:
        """Delete unwanted retake caches and stale .undo/upright folders without touching raw/capture/jp2/package."""
        books_cleaned = 0
        files_removed = 0
        bytes_freed = 0
        items = self.store.list_items()
        for it in items:
            uid = it["id"]
            if self._is_packaging_active(it):
                continue
            st = str(it.get("state") or "")
            folder = self.item_dir(uid)
            book_files = 0
            book_bytes = 0

            # Active .undo step is preserved for active editing; retakes/ and upright/ are safely disposable everywhere.
            for sub in ("retakes", "upright"):
                target = folder / sub
                if target.exists():
                    b, n = self._dir_size_and_count(target)
                    shutil.rmtree(target, ignore_errors=True)
                    book_files += n
                    book_bytes += b

            if st in ("scribing", "under_correction"):
                undo_steps = self._undo_steps(uid)
                img_steps = [s for s in undo_steps if any((s / sub).is_dir() for sub in ("capture", "raw", "originals"))]
                for old_img in img_steps[:-1]:
                    b, n = self._dir_size_and_count(old_img)
                    shutil.rmtree(old_img, ignore_errors=True)
                    book_files += n
                    book_bytes += b
                rem_steps = self._undo_steps(uid)
                if len(rem_steps) > self._UNDO_LIMIT:
                    for old_step in rem_steps[:-self._UNDO_LIMIT]:
                        b, n = self._dir_size_and_count(old_step)
                        shutil.rmtree(old_step, ignore_errors=True)
                        book_files += n
                        book_bytes += b
            else:
                undo_dir = folder / ".undo"
                if undo_dir.exists():
                    b, n = self._dir_size_and_count(undo_dir)
                    shutil.rmtree(undo_dir, ignore_errors=True)
                    book_files += n
                    book_bytes += b

            if book_files > 0 or book_bytes > 0:
                books_cleaned += 1
                files_removed += book_files
                bytes_freed += book_bytes
                self._event(it, f"redundant_copies_cleaned ({book_files} files, {book_bytes} bytes)", actor)

        return {
            "ok": True,
            "books_scanned": len(items),
            "books_cleaned": books_cleaned,
            "files_removed": files_removed,
            "bytes_freed": bytes_freed,
            "audit": self.audit_redundant_copies(),
        }

    def _undo_steps(self, identifier: str) -> list[Path]:
        root = self.item_dir(identifier) / ".undo"
        if not root.exists():
            return []
        return sorted(p for p in root.iterdir() if p.is_dir() and (p / "meta.json").exists())

    def _peek_undo(self, identifier: str) -> str:
        steps = self._undo_steps(identifier)
        if not steps:
            return ""
        try:
            return str(json.loads((steps[-1] / "meta.json").read_text()).get("label") or "")
        except Exception:
            return ""

    def _new_undo_dir(self, identifier: str) -> Path:
        root = self.item_dir(identifier) / ".undo"
        root.mkdir(parents=True, exist_ok=True)
        seq = getattr(self, "_undo_seq", 0) + 1
        self._undo_seq = seq
        step_dir = root / f"{int(time.time() * 1000):016d}_{seq:04d}"
        step_dir.mkdir(parents=True, exist_ok=True)
        return step_dir

    def _trim_undo(self, identifier: str) -> None:
        """Keep at most 1 image-bearing undo snapshot (previous retake/edit copies are removed); keep lightweight append/meta up to _UNDO_LIMIT."""
        all_steps = self._undo_steps(identifier)
        img_steps = [s for s in all_steps if any((s / sub).is_dir() for sub in ("capture", "raw", "originals"))]
        for old_img in img_steps[:-1]:
            shutil.rmtree(old_img, ignore_errors=True)
        all_steps = self._undo_steps(identifier)
        while len(all_steps) > self._UNDO_LIMIT:
            old = all_steps.pop(0)
            shutil.rmtree(old, ignore_errors=True)

    def _push_undo_append(self, item: dict, label: str, start_leaf: int) -> None:
        """O(1) undo record for forward append captures — no file cloning needed."""
        identifier = item["identifier"]
        step_dir = self._new_undo_dir(identifier)
        meta = {"kind": "append", "label": label, "start_leaf": int(start_leaf), "state": item["state"]}
        (step_dir / "meta.json").write_text(json.dumps(meta))
        self._trim_undo(identifier)

    def _push_undo(
        self,
        item: dict,
        label: str,
        *,
        leaf_numbers: list[int] | None = None,
        kind: str | None = None,
        extra: dict | None = None,
    ) -> None:
        """Store a surgical undo checkpoint keeping ONLY the affected working leaf files (never the whole book)."""
        identifier = item["identifier"]
        folder = self.item_dir(identifier)
        step_dir = self._new_undo_dir(identifier)
        leaves = self.store.list_leaves(item["id"])
        nums = sorted({int(n) for n in leaf_numbers}) if leaf_numbers is not None else []
        eff_kind = kind or ("meta" if leaf_numbers is not None and not nums else ("partial" if nums else "snapshot"))
        if eff_kind in ("partial", "delete"):
            for n in nums:
                for sub in ("capture", "raw", "originals"):
                    f = folder / sub / f"{n:04d}.jpg"
                    if f.exists():
                        self._link_or_copy(f, step_dir / sub / f.name)
        elif eff_kind == "snapshot":
            for sub in ("capture", "raw", "originals"):
                sdir = folder / sub
                if sdir.exists():
                    for f in sdir.glob("*.jpg"):
                        self._link_or_copy(f, step_dir / sub / f.name)
        meta = {
            "kind": eff_kind,
            "label": label,
            "item": dict(item),
            "leaves": leaves,
            **({"affected_leaves": nums} if nums else {}),
            **(extra or {}),
        }
        (step_dir / "meta.json").write_text(json.dumps(meta))
        self._trim_undo(identifier)

    def _remove_leaf_work_files(self, folder: Path, leaf_number: int) -> None:
        n = int(leaf_number)
        for rel in (f"capture/{n:04d}.jpg", f"raw/{n:04d}.jpg", f"originals/{n:04d}.jpg",
                    f"thumbs/{n:04d}.jpg", f"thumbs/small/{n:04d}.jpg", f"jp2/{n:04d}.jp2",
                    f"ocr/{n:04d}.pdf", f"ocr/{n:04d}.hocr", f"ocr/{n:04d}.txt"):
            (folder / rel).unlink(missing_ok=True)
        for uf in (folder / "upright").glob(f"{n:04d}_*.jpg"):
            uf.unlink(missing_ok=True)

    def undo(self, identifier: str, actor: dict | None = None) -> dict:
        """Undo the most recent capture, insert, retake, delete, crop/skew, or edit on this book."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "undo")
        steps = self._undo_steps(identifier)
        if not steps:
            raise WorkflowError("Nothing to undo", 404)
        step_dir = steps[-1]
        meta = json.loads((step_dir / "meta.json").read_text())
        label = str(meta.get("label") or "last action")
        kind = str(meta.get("kind") or "snapshot")

        self._wait_processing(identifier)
        self._wait_jp2(identifier)
        self._wait_ocr(identifier)
        self._wait_meta(identifier)
        uid = item["id"]
        folder = self.item_dir(uid)

        if kind == "append":
            start_leaf = int(meta.get("start_leaf", 0))
            for lf in self.store.list_leaves(uid):
                n = int(lf["leaf_number"])
                if n >= start_leaf:
                    self._remove_leaf_work_files(folder, n)
            self.store.delete_leaves_from(uid, start_leaf)
            target_state = meta.get("state") or ("identifier_assigned" if start_leaf == 0 else "scribing")
            self.store.set_state(uid, target_state)
            shutil.rmtree(step_dir, ignore_errors=True)
            self._event(item, f"undo ({label})", actor)
            self._notify_mantapa(uid, immediate=False)
            return {"undone": label, "item": self.get_item(uid)}

        if kind == "meta":
            old_rot = {int(lf["leaf_number"]): int(lf.get("rotate_degree") or 0) for lf in (meta.get("leaves") or [])}
            cur_rot = {int(lf["leaf_number"]): int(lf.get("rotate_degree") or 0) for lf in self.store.list_leaves(uid)}
            self.store.restore_book_snapshot(uid, meta["item"], meta["leaves"])
            for n, rot in old_rot.items():
                if cur_rot.get(n) != rot and (self._capture_path(uid, n).exists() or self._raw_path(uid, n).exists()):
                    self._write_thumbs(uid, n, rot)
            shutil.rmtree(step_dir, ignore_errors=True)
            restored = self.store.get_item_by_id(uid) or item
            self._write_item_manifest(restored, folder)
            self._event(restored, f"undo ({label})", actor)
            self._notify_mantapa(uid, immediate=False)
            return {"undone": label, "item": self.get_item(uid)}

        if kind == "insert":
            insert_at = int(meta.get("insert_at", 0))
            count = max(1, int(meta.get("count", 1)))
            for n in range(insert_at, insert_at + count):
                self._remove_leaf_work_files(folder, n)
            cur_leaves = self.store.list_leaves(uid)
            shift_down = sorted(
                [(int(lf["leaf_number"]), int(lf["leaf_number"]) - count) for lf in cur_leaves if int(lf["leaf_number"]) >= insert_at + count],
                key=lambda x: x[0],
            )
            if shift_down:
                self._rename_leaf_files(uid, shift_down)
            self.store.restore_book_snapshot(uid, meta["item"], meta["leaves"])
            shutil.rmtree(step_dir, ignore_errors=True)
            restored = self.store.get_item_by_id(uid) or item
            self._write_item_manifest(restored, folder)
            self._event(restored, f"undo ({label})", actor)
            self._notify_mantapa(uid, immediate=False)
            return {"undone": label, "item": self.get_item(uid)}

        if kind == "delete":
            deleted = sorted(int(n) for n in (meta.get("deleted_leaves") or meta.get("affected_leaves") or []))
            deleted_set = set(deleted)
            orig_leaves = meta.get("leaves") or []
            surviving_orig = [int(lf["leaf_number"]) for lf in orig_leaves if int(lf["leaf_number"]) not in deleted_set]
            cur_leaves = self.store.list_leaves(uid)
            shift_up = sorted(
                [(int(cur["leaf_number"]), orig_n) for cur, orig_n in zip(cur_leaves, surviving_orig) if int(cur["leaf_number"]) != orig_n],
                key=lambda x: x[0],
                reverse=True,
            )
            if shift_up:
                self._rename_leaf_files(uid, shift_up)
            for n in deleted:
                for sub in ("capture", "raw", "originals"):
                    src_f = step_dir / sub / f"{n:04d}.jpg"
                    if src_f.exists():
                        dst_f = folder / sub / src_f.name
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_f, dst_f)
            self.store.restore_book_snapshot(uid, meta["item"], orig_leaves)
            orig_by_num = {int(lf["leaf_number"]): lf for lf in orig_leaves}
            for n in deleted:
                if self._capture_path(uid, n).exists() or self._raw_path(uid, n).exists():
                    rot = int((orig_by_num.get(n) or {}).get("rotate_degree") or 0)
                    self._write_thumbs(uid, n, rot)
                    self._queue_jp2(uid, n)
            shutil.rmtree(step_dir, ignore_errors=True)
            restored = self.store.get_item_by_id(uid) or item
            self._write_item_manifest(restored, folder)
            self._event(restored, f"undo ({label})", actor)
            self._notify_mantapa(uid, immediate=False)
            return {"undone": label, "item": self.get_item(uid)}

        if kind == "partial":
            affected = sorted(int(n) for n in (meta.get("affected_leaves") or []))
            orig_leaves = meta.get("leaves") or []
            orig_by_num = {int(lf["leaf_number"]): lf for lf in orig_leaves}
            cur_by_num = {int(lf["leaf_number"]): lf for lf in self.store.list_leaves(uid)}
            for n in affected:
                self._remove_leaf_work_files(folder, n)
                old_retakes = int((orig_by_num.get(n) or {}).get("retakes") or 0)
                cur_retakes = int((cur_by_num.get(n) or {}).get("retakes") or 0)
                for r in range(old_retakes + 1, cur_retakes + 1):
                    (folder / "retakes" / f"{n:04d}_r{r}.jpg").unlink(missing_ok=True)
                for sub in ("capture", "raw", "originals"):
                    src_f = step_dir / sub / f"{n:04d}.jpg"
                    if src_f.exists():
                        dst_f = folder / sub / src_f.name
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src_f, dst_f)
            self.store.restore_book_snapshot(uid, meta["item"], orig_leaves)
            for n in affected:
                if self._capture_path(uid, n).exists() or self._raw_path(uid, n).exists():
                    rot = int((orig_by_num.get(n) or {}).get("rotate_degree") or 0)
                    self._write_thumbs(uid, n, rot)
                    self._queue_jp2(uid, n)
            shutil.rmtree(step_dir, ignore_errors=True)
            restored = self.store.get_item_by_id(uid) or item
            self._write_item_manifest(restored, folder)
            self._event(restored, f"undo ({label})", actor)
            self._notify_mantapa(uid, immediate=False)
            return {"undone": label, "item": self.get_item(uid)}

        # Legacy full snapshot fallback
        for sub in ("capture", "raw", "originals", "thumbs", "upright", "jp2", "ocr"):
            target = folder / sub
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
        for sub in ("capture", "raw", "originals"):
            src_sub = step_dir / sub
            if src_sub.exists():
                dst_sub = folder / sub
                dst_sub.mkdir(parents=True, exist_ok=True)
                for f in src_sub.glob("*.jpg"):
                    shutil.copy2(f, dst_sub / f.name)

        self.store.restore_book_snapshot(uid, meta["item"], meta["leaves"])
        for leaf in self.store.list_leaves(uid):
            n = leaf["leaf_number"]
            if self._capture_path(uid, n).exists() or self._raw_path(uid, n).exists():
                self._write_thumbs(uid, n, leaf["rotate_degree"])
                self._queue_jp2(uid, n)
        shutil.rmtree(step_dir, ignore_errors=True)
        restored = self.store.get_item_by_id(uid) or item
        self._write_item_manifest(restored, folder)
        self._event(restored, f"undo ({label})", actor)
        self._notify_mantapa(uid, immediate=False)
        return {"undone": label, "item": self.get_item(uid)}

    @staticmethod
    def _decode_json_field(raw, default):
        if isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(raw) if raw else default
        except (TypeError, ValueError):
            return default

    @staticmethod
    def compute_scan_timing(
        timestamps: list[float],
        page_count: int = 0,
        leaf_count: int | None = None,
        *,
        break_gap_s: float = 600.0,
    ) -> dict:
        """Compute active scanning duration (excluding >10m idle breaks), total span, and pages/min."""
        clean = sorted(float(t) for t in timestamps if t is not None and float(t) > 0)
        lcnt = int(leaf_count if leaf_count is not None else len(clean))
        if not clean:
            return {
                "leaf_count": lcnt,
                "first_captured_at": None,
                "last_captured_at": None,
                "scan_seconds": None,
                "span_seconds": None,
                "breaks": 0,
                "pages_per_min": None,
            }
        first_ts, last_ts = clean[0], clean[-1]
        span_s = max(0.0, last_ts - first_ts)
        active_s = 0.0
        breaks = 0
        for a, b in zip(clean, clean[1:]):
            gap = b - a
            if gap <= 0:
                continue
            if gap <= break_gap_s:
                active_s += gap
            else:
                breaks += 1
        ppm = round(page_count / (active_s / 60.0), 1) if (page_count >= 2 and active_s >= 15.0) else None
        return {
            "leaf_count": lcnt,
            "first_captured_at": round(first_ts, 2),
            "last_captured_at": round(last_ts, 2),
            "scan_seconds": round(active_s, 1),
            "span_seconds": round(span_s, 1),
            "breaks": breaks,
            "pages_per_min": ppm,
        }

    def get_item(self, identifier: str) -> dict:
        item = self._reconcile_missing_package(
            self._reconcile_interrupted_packaging(self._item(identifier))
        )
        item["correction_notes"] = self._decode_json_field(item.get("correction_notes"), {})
        item["corrected_leaves"] = self._decode_json_field(item.get("corrected_leaves"), [])
        item_dir = self.item_dir(identifier)
        cap_sizes = self._scan_jpeg_sizes(item_dir / "capture")
        raw_sizes = self._scan_jpeg_sizes(item_dir / "raw")
        orig_sizes = self._scan_jpeg_sizes(item_dir / "originals")
        leaves = self.store.list_leaves(item["id"])
        threshold = float(self.s.blur_threshold or 0)
        with self._jobs_lock:
            proc_pending = {n for (ident, n), fut in self._proc_jobs.items() if ident == item["id"] and not fut.done()}
        bulk_updates: list[tuple[int, dict]] = []
        inline_blur_left = 12
        inline_dim_left = 40
        for leaf in leaves:
            n = leaf["leaf_number"]
            fname = f"{n:04d}.jpg"
            cap = self._capture_path(identifier, n)
            cap_exists = fname in cap_sizes
            updates = {}
            is_proc = n in proc_pending
            leaf["processing"] = is_proc
            if not is_proc and leaf.get("blur_score", -1) < 0 and cap_exists and inline_blur_left > 0:
                inline_blur_left -= 1
                score = self.compute_blur_score(cap)
                if score >= 0:
                    updates["blur_score"] = score
                    leaf["blur_score"] = score
            if not is_proc and (not leaf.get("width") or not leaf.get("height")) and cap_exists and inline_dim_left > 0:
                inline_dim_left -= 1
                uw, uh = self._upright_dims(cap, leaf["rotate_degree"])
                updates["width"] = uw
                updates["height"] = uh
                leaf["width"] = uw
                leaf["height"] = uh
            allow_raw_probe = inline_dim_left > 0 and int(leaf.get("raw_width") or 0) <= 0 and fname in raw_sizes
            if allow_raw_probe:
                inline_dim_left -= 1
            self._attach_raw_info(
                identifier, leaf,
                raw_sizes=raw_sizes, cap_sizes=cap_sizes, orig_sizes=orig_sizes,
                pending_db_updates=updates, allow_dim_probe=allow_raw_probe,
            )
            if updates:
                bulk_updates.append((n, updates))
            leaf["qa_notes"] = self._decode_json_field(leaf.get("qa_notes"), [])
            leaf["blurry"] = bool(threshold > 0 and 0 <= leaf.get("blur_score", -1) < threshold)
        if bulk_updates:
            self.store.bulk_update_leaf_fields(item["id"], bulk_updates)
        item["leaves"] = leaves
        item["page_count"] = sum(1 for l in leaves if l.get("page_type") != "Color Card")
        timing = self.compute_scan_timing(
            [l.get("captured_at") for l in leaves],
            page_count=item["page_count"],
            leaf_count=len(leaves),
        )
        item["scan_timing"] = timing
        item["scan_seconds"] = timing["scan_seconds"]
        item["scan_span_seconds"] = timing["span_seconds"]
        item["effective_scan_mode"] = self._item_scan_mode(item)
        item["effective_rotations"] = {r: self.book_rotation(item, r) for r in ROLES}
        item["book_size"] = self.format_book_size(
            item.get("book_width_mm", 0), item.get("book_height_mm", 0), item.get("book_size_source", "")
        )
        item["jp2"] = self.jp2_progress(identifier)
        item["proc"] = self.proc_progress(identifier)
        lc = self._decode_json_field(item.get("laser_crops"), {})
        item["laser_crops"] = lc if isinstance(lc, dict) else {}
        item["laser_workflow"] = self._laser_workflow_info(item, leaves)
        item["qc"] = self.qc(identifier, leaves=leaves) if item["leaves"] else {"errors": [], "warnings": [], "pagination_check": analyze_page_sequence([], item.get("page_progression") or "lr"), "alignment": self._alignment_summary([])}
        item["alignment"] = item["qc"].get("alignment") or self._alignment_summary(leaves)
        item["pagination_check"] = item["qc"].get("pagination_check") or analyze_page_sequence(leaves, item.get("page_progression") or "lr")
        item["undo_label"] = self._peek_undo(identifier) if item["state"] in LEAF_EDITABLE else ""
        ms = self._decode_json_field(item.get("metadata_suggestion"), {})
        item["metadata_suggestion"] = ms
        with self._jobs_lock:
            uid = item["id"]
            mfut = self._meta_jobs.get(uid) or self._meta_jobs.get(identifier)
            item["metadata_extracting"] = bool(mfut and not mfut.done())
            item["package_job"] = dict(self._pkg_jobs.get(uid) or self._pkg_jobs.get(identifier) or {})
        meta_sig = suggestion_signature(leaves, item.get("isbn") or "")
        has_title_tech = any(l["page_type"] in ("Title", "Technical") for l in leaves)
        item["metadata_needs_extract"] = bool(has_title_tech and (not ms or ms.get("signature") != meta_sig))
        item["technical_leaves"] = [l["leaf_number"] for l in leaves if l["page_type"] == "Technical"]
        item["index_leaves"] = [l["leaf_number"] for l in leaves if l["page_type"] == "Index"]
        item["effective_rights"] = self.effective_rights(item)
        self._attach_online_state(item)
        return item

    def _decode_pending_online(self, item: dict) -> list[dict]:
        raw = self._decode_json_field(item.get("pending_online"), [])
        if not isinstance(raw, list):
            return []
        return [dict(x) for x in raw if isinstance(x, dict) and x.get("type")]

    def _is_local_staged(self, identifier: str) -> bool:
        for base in (self.local_books_dir(), self.root / "scribe_books"):
            p = base / identifier
            try:
                if p.exists() and any(p.iterdir()):
                    return True
            except OSError:
                pass
        return False

    def _attach_online_state(self, item: dict) -> dict:
        if "archive" not in item:
            item["archive"] = {
                "sync_state": item.get("archive_sync_state") or "",
                "verified_at": item.get("archive_verified_at"),
                "backups_count": int(item.get("archive_backups_count") or 0),
                "last_error": item.get("archive_last_error") or "",
                "raw_pruned_at": item.get("raw_pruned_at"),
                "local_pruned_at": item.get("local_pruned_at"),
                "files": self._decode_json_field(item.get("archive_files_json"), {}),
            }
        pending = self._decode_pending_online(item)
        local_staged = self._is_local_staged(item["identifier"])
        books_through = float((self.portal.state or {}).get("books_through") or 0) if getattr(self, "portal", None) and self.portal.enrolled else 0.0
        unsynced = bool(getattr(self, "portal", None) and self.portal.enrolled and float(item.get("updated_at") or 0) > books_through)
        item["pending_online"] = pending
        item["local_staged"] = local_staged
        item["unsynced_to_portal"] = unsynced
        item["kept_open"] = bool(pending or item.get("repub_state") == "local_queued")
        item["destination"] = str(item.get("destination") or "repub").strip().lower() or "repub"
        stage_code, stage_label = MantapaLink.stage_for_item(item)
        item["sok_sync"] = {
            "enabled": bool(getattr(self, "mantapa", None) and self.mantapa.enabled),
            "book_id": str(item.get("sok_book_id") or ""),
            "manual_id": str(item.get("sok_manual_id") or ""),
            "project_id": str(item.get("sok_project_id") or ""),
            "destination": item["destination"],
            "scan_stage": stage_code,
            "scan_stage_label": stage_label,
            "synced_stage": str(item.get("sok_synced_stage") or ""),
            "synced_pages": int(item.get("sok_synced_pages") or 0),
            "synced_at": item.get("sok_synced_at"),
            "repub_pushed": bool(item.get("sok_repub_pushed")),
            "ia_pushed": bool(item.get("sok_ia_pushed")),
            "dirty": bool(item.get("sok_dirty")),
            "last_error": str(item.get("sok_last_error") or ""),
        }
        return item

    def _reconcile_interrupted_packaging(self, item: dict) -> dict:
        """Reset an orphaned 'packaging' item back to 'ready_for_packaging' when no packaging worker owns it."""
        if not item or item.get("state") != "packaging":
            return item
        uid = item["id"]
        with self._jobs_lock:
            job = self._pkg_jobs.get(uid) or self._pkg_jobs.get(item.get("identifier", ""))
            active = bool(job and job.get("state") in ("queued", "running"))
        if active:
            return item
        self.store.set_state(uid, "ready_for_packaging")
        self._event(item, "packaging_interrupted_reset")
        item["state"] = "ready_for_packaging"
        return item

    def _has_main_package_anywhere(self, item: dict) -> bool:
        """Return True when either <id>_jp2.zip or <id>_preimage.zip exists in package/ or any staged dir."""
        ident = item["identifier"]
        targets = (f"{ident}_jp2.zip", f"{ident}_preimage.zip")
        for d in self._package_candidate_dirs(item, staged_first=False):
            if any((d / nm).is_file() for nm in targets):
                return True
        return False

    def _has_repackage_sources(self, item_id: str) -> bool:
        """Return True when capture/, originals/, or raw/ has at least one leaf image for re-packaging."""
        folder = self.item_dir(item_id)
        for sub in ("capture", "originals", "raw"):
            d = folder / sub
            try:
                if d.is_dir() and any(p.is_file() and not p.name.startswith(".") for p in d.iterdir()):
                    return True
            except OSError:
                pass
        return False

    def _reconcile_missing_package(self, item: dict) -> dict:
        """When local package ZIPs are missing (and not full_local pruned), reset to ready_for_packaging & clear false server-sync status."""
        if not item or item.get("state") not in ("packaging_completed", "upload_queued"):
            return item
        if item.get("local_pruned_at") or item.get("repub_job_id"):
            return item
        uid = item["id"]
        with self._jobs_lock:
            job = self._pkg_jobs.get(uid) or self._pkg_jobs.get(item.get("identifier", ""))
            if job and job.get("state") in ("queued", "running"):
                return item
        if self._has_main_package_anywhere(item):
            return item

        changed_sync = bool(
            item.get("archive_sync_state")
            or item.get("archive_verified_at")
            or int(item.get("archive_backups_count") or 0)
            or item.get("archive_last_error")
        )
        if changed_sync:
            self.store.set_archive_sync(
                uid,
                archive_sync_state="",
                archive_files_json="{}",
                archive_verified_at=None,
                archive_backups_count=0,
                archive_last_error="",
            )
            item["archive_sync_state"] = ""
            item["archive_files_json"] = "{}"
            item["archive_verified_at"] = None
            item["archive_backups_count"] = 0
            item["archive_last_error"] = ""

        if self._has_repackage_sources(uid):
            self.store.set_state(uid, "ready_for_packaging")
            item["state"] = "ready_for_packaging"
            if str(item.get("repub_state") or "") in ("local_queued", "ia_staged"):
                self.store.set_repub_status(uid, repub_state="")
                item["repub_state"] = ""
            pending = self._decode_pending_online(item)
            if any(t.get("type") == "repub_upload" for t in pending):
                kept = [t for t in pending if t.get("type") != "repub_upload"]
                self.store.set_pending_online(uid, json.dumps(kept))
                item["pending_online"] = json.dumps(kept)
            self._event(item, "package_missing_reset")
            self._notify_mantapa(uid, immediate=False)
        return item

    def _recover_interrupted_packaging(self) -> int:
        """On startup, recover any books left mid-'packaging' or missing their unpruned local package."""
        recovered = 0
        for row in self.store.list_items():
            if row.get("state") == "packaging":
                self._reconcile_interrupted_packaging(row)
                recovered += 1
            elif row.get("state") in ("packaging_completed", "upload_queued"):
                prev = row.get("state")
                self._reconcile_missing_package(row)
                if row.get("state") != prev:
                    recovered += 1
        return recovered

    def _renumber_pkg_queue_locked(self) -> None:
        queued = sorted(
            (v for v in self._pkg_jobs.values() if v.get("state") == "queued"),
            key=lambda v: float(v.get("queued_at") or 0.0),
        )
        running_cnt = sum(1 for v in self._pkg_jobs.values() if v.get("state") == "running")
        for idx, job in enumerate(queued, 1):
            pos = idx + running_cnt
            job["queue_position"] = pos
            job["detail"] = f"Queued for packaging (#{pos} in queue)…"

    def list_items(self) -> list[dict]:
        rows = self.store.list_items()
        ts_map = self.store.list_leaf_timestamps()
        with self._jobs_lock:
            jobs = {k: dict(v) for k, v in self._pkg_jobs.items()}
        for row in rows:
            row["effective_rights"] = self.effective_rights(row)
            row["package_job"] = jobs.get(row["id"]) or jobs.get(row["identifier"]) or {}
            if row.get("state") == "packaging" and (row["package_job"] or {}).get("state") not in ("queued", "running"):
                self._reconcile_interrupted_packaging(row)
            elif row.get("state") in ("packaging_completed", "upload_queued"):
                self._reconcile_missing_package(row)
            timing = self.compute_scan_timing(
                ts_map.get(row["id"], []),
                page_count=row.get("page_count", row.get("leaf_count", 0)),
                leaf_count=row.get("leaf_count", 0),
            )
            row["scan_timing"] = timing
            row["scan_seconds"] = timing["scan_seconds"]
            row["scan_span_seconds"] = timing["span_seconds"]
            self._attach_online_state(row)
        return rows

    def item_progress(self, identifier: str) -> dict:
        """Lightweight incremental status snapshot without recomputing QC/pagination rules."""
        item = self._item(identifier)
        uid = item["id"]
        leaves = self.store.list_leaves(uid)
        with self._jobs_lock:
            proc_pending = sum(1 for (ident, _), fut in self._proc_jobs.items() if ident == uid and not fut.done())
            proc_keys = {n for (ident, n), fut in self._proc_jobs.items() if ident == uid and not fut.done()}
            mfut = self._meta_jobs.get(uid) or self._meta_jobs.get(identifier)
            meta_extracting = bool(mfut and not mfut.done())
            pkg_job = dict(self._pkg_jobs.get(uid) or self._pkg_jobs.get(identifier) or {})
        compact_leaves = []
        for l in leaves:
            notes = self._decode_json_field(l.get("qa_notes"), [])
            blur = float(l.get("blur_score") or -1.0)
            is_proc = l["leaf_number"] in proc_keys or any(n.get("code") == "processing" for n in notes)
            compact_leaves.append({
                "leaf_number": l["leaf_number"],
                "page_type": l["page_type"],
                "rotate_degree": l["rotate_degree"],
                "blur_score": blur,
                "blurry": self.s.blur_threshold > 0 and 0 <= blur < self.s.blur_threshold,
                "mean_luma": float(l.get("mean_luma") or -1.0),
                "skew_angle": float(l.get("skew_angle") or 0.0),
                "width": int(l.get("width") or 0),
                "height": int(l.get("height") or 0),
                "raw_width": int(l.get("raw_width") or 0),
                "raw_height": int(l.get("raw_height") or 0),
                "raw_bytes": int(l.get("raw_bytes") or 0),
                "cap_bytes": int(l.get("cap_bytes") or 0),
                "has_original": bool(l.get("has_original")),
                "printed_page": l.get("printed_page"),
                "processing": is_proc,
                "qa_notes": notes,
            })
        return {
            "identifier": identifier,
            "state": item["state"],
            "leaf_count": len(leaves),
            "page_count": sum(1 for l in leaves if l.get("page_type") != "Color Card"),
            "updated_at": item.get("updated_at"),
            "repub_job_id": item.get("repub_job_id", ""),
            "repub_state": item.get("repub_state", ""),
            "jp2": self.jp2_progress(identifier),
            "proc": {
                "pending": proc_pending,
                "ready": max(0, len(leaves) - proc_pending),
                "total": len(leaves),
                "background": bool(self.s.background_process),
            },
            "pagination_check": analyze_page_sequence(leaves, item.get("page_progression") or "lr"),
            "metadata_extracting": meta_extracting,
            "package_job": pkg_job,
            "leaves": compact_leaves,
        }

    def _upsert_pending_online(
        self,
        item: dict,
        task_type: str,
        *,
        label: str,
        reason: str = "",
        isbn: str = "",
        error: str = "",
        extra: dict | None = None,
    ) -> list[dict]:
        tasks = self._decode_pending_online(item)
        now = round(time.time(), 2)
        prev = next((t for t in tasks if t.get("type") == task_type), None)
        attempts = int((prev or {}).get("attempts") or 0) + 1
        entry = {
            "type": task_type,
            "label": label,
            "reason": reason or label,
            "isbn": isbn or (prev or {}).get("isbn", ""),
            "queued_at": (prev or {}).get("queued_at") or now,
            "last_attempt_at": now,
            "attempts": attempts,
            "last_error": str(error or "")[:240],
        }
        if extra:
            entry.update(extra)
        new_tasks = [t for t in tasks if t.get("type") != task_type] + [entry]
        self.store.set_pending_online(item["id"], json.dumps(new_tasks))
        item["pending_online"] = json.dumps(new_tasks)
        return new_tasks

    def _clear_pending_online(self, item: dict, task_type: str) -> list[dict]:
        tasks = self._decode_pending_online(item)
        if not any(t.get("type") == task_type for t in tasks):
            return tasks
        new_tasks = [t for t in tasks if t.get("type") != task_type]
        self.store.set_pending_online(item["id"], json.dumps(new_tasks))
        item["pending_online"] = json.dumps(new_tasks)
        return new_tasks

    def effective_rights(self, item: dict) -> dict:
        """Compute resolved copyright/publishing posture and noindex/printdisabled flags for one book."""
        cset = self.collection_sets.get(item.get("collection_set", ""), {})
        r_status = str(item.get("rights_status") or "").strip()
        labels = {
            "public_domain": "Public Domain",
            "permission": "Permission Granted",
            "in_copyright": "In Copyright",
            "unsure": "Not Sure (noindex & printdisabled)",
        }
        if r_status in ("in_copyright", "unsure"):
            noindex, printdis = True, True
        elif r_status in ("public_domain", "permission"):
            noindex = bool(item.get("rights_noindex"))
            printdis = bool(item.get("rights_printdisabled"))
        else:
            noindex = bool(cset.get("never_index")) or bool(item.get("rights_noindex"))
            printdis = ("printdisabled" in (cset.get("collections") or [])) or bool(item.get("rights_printdisabled"))
        lic_url = str(item.get("license_url") or "").strip()
        r_stmt = str(item.get("rights_statement") or "").strip()
        return {
            "status": r_status,
            "label": labels.get(r_status, "Not reviewed yet (uses collection set default)"),
            "decided": bool(r_status),
            "noindex": noindex,
            "printdisabled": printdis,
            "note": str(item.get("rights_note") or ""),
            "license_url": lic_url,
            "license_label": LICENSE_URL_LABELS.get(lic_url, lic_url or "None selected"),
            "rights_statement": r_stmt,
            "decided_by": str(item.get("rights_decided_by") or ""),
            "decided_at": item.get("rights_decided_at"),
        }

    @staticmethod
    def format_book_size(width_mm: float, height_mm: float, source: str = "") -> dict | None:
        return classify_book_size(width_mm, height_mm, source)

    def _item_scan_mode(self, item: dict) -> str:
        m = str(item.get("scan_mode") or "").strip()
        return m if m in SCAN_MODES else self.s.scan_mode

    def book_rotation(self, item: dict, role: str) -> int:
        val = item.get(f"rot_{role}")
        return int(val) if val is not None else self.s.default_rotation(role)

    # ---- capture ---------------------------------------------------------
    def _begin_scribing(self, item: dict, actor: dict | None = None) -> None:
        if item["state"] == "identifier_assigned":
            self.store.set_state(item["id"], "scribing")
            self._event(item, "scribing", actor)

    def _rename_leaf_files(self, identifier: str, mapping: list[tuple[int, int]]) -> None:
        folder = self.item_dir(identifier)
        shutil.rmtree(folder / "upright", ignore_errors=True)
        for old_n, new_n in mapping:
            if old_n == new_n:
                continue
            for sub, ext in (
                ("capture", "jpg"), ("raw", "jpg"), ("thumbs", "jpg"), ("thumbs/small", "jpg"),
                ("originals", "jpg"), ("jp2", "jp2"), ("ocr", "pdf"), ("ocr", "hocr"), ("ocr", "txt"),
            ):
                src = folder / sub / f"{old_n:04d}.{ext}"
                if src.exists():
                    dst = folder / sub / f"{new_n:04d}.{ext}"
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    src.replace(dst)

    def _check_spread_lamp_balance(self, item: dict, left_leaf: dict, right_leaf: dict) -> None:
        ll, rl = float(left_leaf.get("mean_luma", -1)), float(right_leaf.get("mean_luma", -1))
        if ll >= 0 and rl >= 0 and abs(ll - rl) >= 40.0:
            target = left_leaf if ll < rl else right_leaf
            note = {
                "code": "lamp_imbalance",
                "severity": "warn",
                "source": "system",
                "note": f"Light source mismatch across spread (Left brightness {ll:.0f} vs Right {rl:.0f}) — balance cradle lamps",
                "ts": round(time.time(), 2),
            }
            notes = [n for n in (target.get("qa_notes") or []) if n.get("code") != "lamp_imbalance"] + [note]
            target["qa_notes"] = notes
            self.store.update_leaf(item["id"], target["leaf_number"], qa_notes=json.dumps(notes))

    def shoot_spread(self, identifier: str, actor: dict | None = None, *, after_leaf: int | None = None) -> list[dict]:
        self._require_not_maintenance("shoot pages")
        item = self._item(identifier)
        self._require_state(item, CAPTURING, "shoot")
        if self._item_scan_mode(item) == "folio":
            raise WorkflowError("This book is in Folio (1-camera) mode — use Shoot folio instead", 409)
        leaves = self.store.list_leaves(item["id"])
        next_num = self.store.next_leaf_number(item["id"])
        insert_at = next_num
        if after_leaf is not None and leaves:
            if not any(l["leaf_number"] == after_leaf for l in leaves):
                raise WorkflowError(f"No leaf {after_leaf}", 404)
            pair = self._spread_numbers(leaves, after_leaf)
            insert_at = (max(pair) + 1) if pair else (after_leaf + 1)
        inserting = insert_at < next_num
        first = (not inserting) and insert_at == 0
        if inserting:
            self._wait_processing(identifier)
            self._wait_jp2(identifier)
            self._wait_ocr(identifier)
        with self._capture_guard():
            shots = self.rig.shoot(list(SPREAD_SIDES), {"left": "color_card", "right": "cover"} if first else None)
            if inserting:
                self._push_undo(item, "Insert spread", kind="insert", extra={"insert_at": insert_at, "count": 2})
                mapping = self.store.shift_leaves_from(item["id"], insert_at, 2)
                self._rename_leaf_files(identifier, mapping)
            else:
                self._push_undo_append(item, "Shoot spread", insert_at)
            self._begin_scribing(item, actor)
            types = {"left": "Color Card", "right": "Cover"} if first else {}
            if self.s.background_process and not inserting:
                # Write raw JPEGs + quick thumbs on the dedicated capture pool (never behind JP2/OCR)
                futs = [
                    self._capture_pool.submit(self._add_leaf, item, insert_at + i, role, shots[role], types.get(role, "Normal"), actor)
                    for i, role in enumerate(SPREAD_SIDES)
                ]
                added = [f.result() for f in futs]
            else:
                added = [self._add_leaf(item, insert_at + i, role, shots[role], types.get(role, "Normal"), actor)
                         for i, role in enumerate(SPREAD_SIDES)]
        if inserting:
            self._event(item, f"spread_inserted_at_{insert_at}", actor)
        if not self.s.background_process:
            if len(added) == 2 and not first:
                self._check_spread_lamp_balance(item, added[0], added[1])
            self._maybe_auto_size(identifier, actor=actor)
        self._notify_mantapa(item["id"], immediate=False)
        return added

    def shoot_insert(self, identifier: str, actor: dict | None = None, *, after_leaf: int | None = None) -> dict:
        self._require_not_maintenance("shoot an insert")
        item = self._item(identifier)
        self._require_state(item, CAPTURING, "shoot")
        mode = self._item_scan_mode(item)
        if mode == "book":
            raise WorkflowError("This book is in Book (2-camera) mode — switch scanning type to Book + Folio or Folio alone", 409)
        leaves = self.store.list_leaves(item["id"])
        next_num = self.store.next_leaf_number(item["id"])
        if mode != "folio" and next_num < 2:
            raise WorkflowError("Shoot the first spread before an insert")
        insert_at = next_num
        if after_leaf is not None and leaves:
            if not any(l["leaf_number"] == after_leaf for l in leaves):
                raise WorkflowError(f"No leaf {after_leaf}", 404)
            if mode == "folio":
                insert_at = after_leaf + 1
            else:
                pair = self._spread_numbers(leaves, after_leaf)
                insert_at = (max(pair) + 1) if pair else (after_leaf + 1)
        inserting = insert_at < next_num
        first_card = (not inserting) and mode == "folio" and insert_at == 0 and self.s.auto_assert_first
        if inserting:
            self._wait_processing(identifier)
            self._wait_jp2(identifier)
            self._wait_ocr(identifier)
        with self._capture_guard():
            shot = self.rig.shoot(["insert"], {"insert": "color_card"} if first_card else None)["insert"]
            if inserting:
                self._push_undo(item, "Insert leaf", kind="insert", extra={"insert_at": insert_at, "count": 1})
                mapping = self.store.shift_leaves_from(item["id"], insert_at, 1)
                self._rename_leaf_files(identifier, mapping)
            else:
                self._push_undo_append(item, "Shoot folio", insert_at)
            self._begin_scribing(item, actor)
            added = self._add_leaf(item, insert_at, "insert", shot, "Color Card" if first_card else "Normal", actor)
        if inserting:
            self._event(item, f"insert_inserted_at_{insert_at}", actor)
        if not self.s.background_process and added.get("page_type") != "Color Card":
            self._maybe_auto_size(identifier, actor=actor)
        self._notify_mantapa(item["id"], immediate=False)
        return added

    def insert_capture(
        self,
        identifier: str,
        *,
        kind: str = "page",
        side: str | None = None,
        page_type: str | None = None,
        after_leaf: int | None = None,
        actor: dict | None = None,
    ) -> list[dict]:
        """Insert a new page, 2-page spread, or Color Card at start (-1), after a leaf, or at end (None)."""
        kind = str(kind or "page").strip().lower()
        if kind not in ("page", "spread", "color_card"):
            raise WorkflowError("insert kind must be page, spread, or color_card", 422)
        self._require_not_maintenance("insert captures")
        item = self._item(identifier)
        self._require_state(item, CAPTURING, "insert")
        mode = self._item_scan_mode(item)
        if kind == "spread":
            if mode == "folio":
                raise WorkflowError("Cannot insert a 2-page spread in Folio (1-camera) mode", 409)
            leaves = self.store.list_leaves(item["id"])
            next_num = self.store.next_leaf_number(item["id"])
            if after_leaf == -1:
                insert_at = 0
            elif after_leaf is not None and leaves:
                if not any(l["leaf_number"] == after_leaf for l in leaves):
                    raise WorkflowError(f"No leaf {after_leaf}", 404)
                pair = self._spread_numbers(leaves, after_leaf)
                insert_at = (max(pair) + 1) if pair else (after_leaf + 1)
            else:
                insert_at = next_num
            inserting = insert_at < next_num
            if inserting:
                self._wait_jp2(identifier)
                self._wait_ocr(identifier)
            pt = page_type if (page_type and page_type in PAGE_TYPES) else "Normal"
            scene = self._scene(pt)
            shots = self.rig.shoot(list(SPREAD_SIDES), {r: scene for r in SPREAD_SIDES} if scene else None)
            self._push_undo(item, "Insert spread", kind="insert", extra={"insert_at": insert_at, "count": 2})
            if inserting:
                mapping = self.store.shift_leaves_from(item["id"], insert_at, 2)
                self._rename_leaf_files(identifier, mapping)
            self._begin_scribing(item, actor)
            added = [self._add_leaf(item, insert_at + i, role, shots[role], pt, actor)
                     for i, role in enumerate(SPREAD_SIDES)]
            if not self.s.background_process:
                self._check_spread_lamp_balance(item, added[0], added[1])
            self._event(item, f"spread_inserted_at_{insert_at}", actor)
            self._notify_mantapa(item["id"], immediate=False)
            return added

        allowed_sides = list(self.s.active_roles(mode))
        chosen_side = str(side or "").strip().lower()
        if not chosen_side:
            chosen_side = "insert" if mode == "folio" else ("left" if kind == "color_card" or mode == "book" else "insert")
        if chosen_side not in allowed_sides:
            raise WorkflowError(f"Side '{chosen_side}' is not active in {mode} mode (choose from {allowed_sides})", 422)

        pt = "Color Card" if kind == "color_card" else str(page_type or "Normal").strip()
        if pt not in PAGE_TYPES:
            raise WorkflowError(f"Unknown page type: {pt}", 422)

        leaves = self.store.list_leaves(item["id"])
        next_num = self.store.next_leaf_number(item["id"])
        if after_leaf == -1:
            insert_at = 0
        elif after_leaf is not None and leaves:
            if not any(l["leaf_number"] == after_leaf for l in leaves):
                raise WorkflowError(f"No leaf {after_leaf}", 404)
            insert_at = after_leaf + 1
        else:
            insert_at = next_num
        inserting = insert_at < next_num
        if inserting:
            self._wait_jp2(identifier)
            self._wait_ocr(identifier)
        scene = "color_card" if kind == "color_card" else self._scene(pt)
        shot = self.rig.shoot([chosen_side], {chosen_side: scene} if scene else None)[chosen_side]
        self._push_undo(
            item,
            "Insert Color Card" if kind == "color_card" else "Insert page",
            kind="insert",
            extra={"insert_at": insert_at, "count": 1},
        )
        if inserting:
            mapping = self.store.shift_leaves_from(item["id"], insert_at, 1)
            self._rename_leaf_files(identifier, mapping)
        self._begin_scribing(item, actor)
        added = self._add_leaf(item, insert_at, chosen_side, shot, pt, actor)
        self._event(item, f"{kind}_inserted_at_{insert_at}", actor)
        self._notify_mantapa(item["id"], immediate=False)
        return [added]

    def _retake_one_leaf(self, item: dict, leaf: dict, shot, actor: dict | None = None) -> dict:
        identifier = item["identifier"]
        leaf_number = leaf["leaf_number"]
        folder = self.item_dir(identifier)
        cap_old = self._capture_path(identifier, leaf_number)
        if cap_old.exists():
            retakes_dir = folder / "retakes"
            retakes_dir.mkdir(exist_ok=True)
            for prev_retake in retakes_dir.glob(f"{leaf_number:04d}_r*.jpg"):
                prev_retake.unlink(missing_ok=True)
            retake_dst = retakes_dir / f"{leaf_number:04d}_r{leaf['retakes'] + 1}.jpg"
            cap_old.rename(retake_dst)
            self._compact_retake_image(retake_dst)
            self._trim_dir_files(retakes_dir, max_files=1)
        (folder / "originals" / f"{leaf_number:04d}.jpg").unlink(missing_ok=True)
        self._jp2_path(identifier, leaf_number).unlink(missing_ok=True)
        for ext in ("pdf", "hocr", "txt"):
            (folder / "ocr" / f"{leaf_number:04d}.{ext}").unlink(missing_ok=True)
        bg = bool(self.s.background_process)
        fixed_box = None if bg else self._fixed_crop_for_side(item, leaf["side"])
        blur_score, width, height, mean_luma, skew_angle, qa_notes = self._save_shot(
            identifier, leaf_number, shot.jpeg, leaf["rotate_degree"],
            page_type=leaf["page_type"], is_raw=True,
            fixed_box=fixed_box, side=leaf["side"], defer_process=bg,
        )
        raw_w, raw_h = self._upright_dims_bytes(shot.jpeg, leaf["rotate_degree"])
        cap_p = self._capture_path(identifier, leaf_number)
        cap_bytes = cap_p.stat().st_size if cap_p.exists() else len(shot.jpeg)
        has_orig = 1 if (not bg and (folder / "originals" / f"{leaf_number:04d}.jpg").exists()) else 0
        updated = self.store.update_leaf(item["id"], leaf_number, camera_time=shot.camera_time,
                                         camera_file=shot.camera_file, retakes=leaf["retakes"] + 1,
                                         captured_at=time.time(), captured_by=actor["username"] if actor else "",
                                         blur_score=blur_score, mean_luma=mean_luma, skew_angle=skew_angle,
                                         printed_page=None,
                                         qa_notes=json.dumps(qa_notes), width=width, height=height,
                                         raw_width=raw_w, raw_height=raw_h, raw_bytes=len(shot.jpeg),
                                         cap_bytes=cap_bytes, has_original=has_orig)
        updated["qa_notes"] = qa_notes
        self._attach_raw_info(identifier, updated)
        if item["state"] == "under_correction":
            corrected = sorted(set(self._decode_json_field(item.get("corrected_leaves"), [])) | {leaf_number})
            self.store.set_repub_status(item["id"], corrected_leaves=json.dumps(corrected))
        if leaf["page_type"] in ("Title", "Technical"):
            self._queue_metadata_extract(identifier)
        if bg:
            updated["processing"] = True
            self._queue_capture_proc(identifier, leaf_number, leaf["side"], leaf["page_type"], leaf["rotate_degree"], shot.jpeg, actor=actor)
        else:
            self._queue_pagination_check(identifier, leaf_number, leaf["rotate_degree"], leaf["page_type"])
        return updated

    def retake(self, identifier: str, leaf_number: int, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "retake")
        self._wait_processing(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        role = leaf["side"]
        shot = self.rig.shoot([role], {role: self._scene(leaf["page_type"])})[role]
        self._push_undo(item, f"Retake leaf {leaf_number}", leaf_numbers=[leaf_number])
        out_leaf = self._retake_one_leaf(item, leaf, shot, actor)
        self._notify_mantapa(item["id"], immediate=False)
        return out_leaf

    def retake_spread(self, identifier: str, leaf_number: int, actor: dict | None = None) -> list[dict]:
        """Recapture an entire spread (or standalone leaf/folio) in place."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "retake spread")
        self._wait_processing(identifier)
        leaves = self.store.list_leaves(item["id"])
        if not any(l["leaf_number"] == leaf_number for l in leaves):
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        pair_nums = self._spread_numbers(leaves, leaf_number)
        targets = [l for l in leaves if l["leaf_number"] in pair_nums]
        roles = [t["side"] for t in targets]
        scenes = {t["side"]: self._scene(t["page_type"]) for t in targets if self._scene(t["page_type"])}
        shots = self.rig.shoot(roles, scenes or None)
        self._push_undo(item, f"Retake spread {pair_nums[0]}–{pair_nums[-1]}", leaf_numbers=pair_nums)
        out = [self._retake_one_leaf(item, t, shots[t["side"]], actor) for t in targets]
        if not self.s.background_process and len(out) == 2 and out[0]["leaf_number"] > 0:
            self._check_spread_lamp_balance(item, out[0], out[1])
        self._event(item, f"spread_retaken_{pair_nums[0]}", actor)
        self._notify_mantapa(item["id"], immediate=False)
        return out

    def update_leaf(self, identifier: str, leaf_number: int, page_type: str | None = None,
                    rotate_degree: int | None = None, printed_page: int | None = None,
                    clear_printed_page: bool = False,
                    propagate_forward: bool | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "edit leaves")
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        fields = {}
        if page_type is not None:
            if page_type not in PAGE_TYPES:
                raise WorkflowError(f"Unknown page type: {page_type}", 422)
            fields["page_type"] = page_type
            if page_type in ("Color Card", "Delete") and printed_page is None:
                fields["printed_page"] = None
        if rotate_degree is not None:
            if rotate_degree not in ROTATIONS:
                raise WorkflowError(f"Rotation must be one of {ROTATIONS}", 422)
            self._wait_processing(identifier)
            fields["rotate_degree"] = rotate_degree
            cap = self._capture_path(identifier, leaf_number)
            if cap.exists():
                fields["width"], fields["height"] = self._upright_dims(cap, rotate_degree)
            raw_p = self._raw_path(identifier, leaf_number)
            if raw_p.exists():
                fields["raw_width"], fields["raw_height"] = self._upright_dims(raw_p, rotate_degree)
        if clear_printed_page:
            fields["printed_page"] = None
        elif printed_page is not None:
            try:
                pn = int(printed_page)
            except (TypeError, ValueError):
                raise WorkflowError("printed_page must be an integer", 422) from None
            if not 1 <= pn <= 9999:
                raise WorkflowError("printed_page must be between 1 and 9999", 422)
            fields["printed_page"] = pn
        if not fields:
            raise WorkflowError("Nothing to change", 422)
        self._push_undo(item, f"Edit leaf {leaf_number}", leaf_numbers=[])
        cap = self._capture_path(identifier, leaf_number)
        if cap.exists() and (page_type is not None or rotate_degree is not None):
            eff_type = fields.get("page_type", leaf["page_type"])
            eff_rot = fields.get("rotate_degree", leaf["rotate_degree"])
            blur = float(leaf.get("blur_score", -1))
            old_notes = self._decode_json_field(leaf.get("qa_notes"), [])
            keep_notes = [n for n in old_notes if n.get("source") == "operator" or n.get("code") == "auto_processed"]
            sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa(cap, eff_rot, eff_type, blur)
            fields["qa_notes"] = json.dumps(sys_notes + keep_notes)
            fields["skew_angle"] = skew_angle
            if mean_luma >= 0:
                fields["mean_luma"] = mean_luma
        updated = self.store.update_leaf(item["id"], leaf_number, **fields)
        updated["qa_notes"] = self._decode_json_field(updated.get("qa_notes"), [])
        self._attach_raw_info(identifier, updated)
        if "rotate_degree" in fields:  # the JP2 stays unrotated; only the previews change
            self._write_thumbs(identifier, leaf_number, fields["rotate_degree"])
            for ext in ("pdf", "hocr", "txt"):
                (self.item_dir(identifier) / "ocr" / f"{leaf_number:04d}.{ext}").unlink(missing_ok=True)
        eff_type = updated["page_type"]
        eff_rot = updated["rotate_degree"]
        if eff_type in ("Title", "Technical", "Index"):
            self._queue_ocr(identifier, leaf_number, eff_rot, force=True)
        if eff_type in ("Title", "Technical"):
            self._queue_metadata_extract(identifier)
        if eff_type in ("Normal", "Index") and updated.get("printed_page") is None and (page_type is not None or rotate_degree is not None):
            self._queue_pagination_check(identifier, leaf_number, eff_rot, eff_type)
        # Auto-number following pages when explicit propagate requested OR when 2 consecutive pages match (e.g. p.1, p.2)
        auto_numbered = 0
        if not clear_printed_page and printed_page is not None and updated.get("printed_page") is not None:
            pn_val = int(updated["printed_page"])
            should_prop = bool(propagate_forward) if propagate_forward is not None else False
            if propagate_forward is None:
                all_leaves = sorted(self.store.list_leaves(item["id"]), key=lambda x: int(x["leaf_number"]))
                prev_cands = [
                    x for x in all_leaves
                    if int(x["leaf_number"]) < leaf_number and x.get("page_type") not in ("Color Card", "Delete")
                ]
                if prev_cands and prev_cands[-1].get("printed_page") == pn_val - 1:
                    should_prop = True
            if should_prop:
                auto_numbered = self._apply_page_number_propagation(
                    item["id"], leaf_number, pn_val, overwrite=True,
                )
        updated["auto_numbered_count"] = auto_numbered
        if page_type is not None:
            self._notify_mantapa(item["id"], immediate=False)
        return updated

    def _apply_page_number_propagation(
        self, item_id: str, anchor_leaf_number: int, start_page: int, *, overwrite: bool = True,
    ) -> int:
        leaves = self.store.list_leaves(item_id)
        pairs = propagate_page_numbers(leaves, anchor_leaf_number, start_page, overwrite=overwrite)
        return self.store.bulk_update_printed_pages(item_id, pairs)

    def resolve_page_numbers(
        self,
        identifier: str,
        *,
        anchor_leaf: int | None = None,
        start_page: int | None = None,
        fallback_start_first: bool = False,
        include_packaged: bool = False,
        strong_only: bool = False,
        quiet: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Resolve noisy or missing printed page numbers on an already-scanned book."""
        item = self._item(identifier)
        allowed = LEAF_EDITABLE + (("packaging_completed", "upload_queued", "uploaded") if include_packaged else ())
        self._require_state(item, allowed, "resolve page numbers")
        leaves = self.store.list_leaves(item["id"])
        seq_before = analyze_page_sequence(leaves, item.get("page_progression") or "lr")
        plan = infer_page_number_plan(
            leaves,
            anchor_leaf=anchor_leaf,
            start_page=start_page,
            fallback_start_first=fallback_start_first,
            strong_only=strong_only,
        )
        if not plan:
            return {
                "ok": True,
                "repaired": False,
                "reason": "no_consensus",
                "anchor_leaf": None,
                "start_page": None,
                "updated_count": 0,
                "gaps_before": len(seq_before.get("gaps") or []),
                "gaps_after": len(seq_before.get("gaps") or []),
                "item": self.get_item(identifier) if not quiet else None,
            }
        updates = plan["updates"]
        updated_count = self.store.bulk_update_printed_pages(item["id"], updates)
        leaves_after = self.store.list_leaves(item["id"])
        seq_after = analyze_page_sequence(leaves_after, item.get("page_progression") or "lr")
        if updated_count and not quiet:
            self._event(
                item,
                f"pages_resolved ({plan['reason']} from L{plan['anchor_leaf']}=p.{plan['start_page']}, {updated_count} updated, {len(seq_after.get('gaps') or [])} gap(s))",
                actor,
            )
        return {
            "ok": True,
            "repaired": updated_count > 0 or len(seq_after.get("gaps") or []) < len(seq_before.get("gaps") or []),
            "reason": plan["reason"],
            "anchor_leaf": plan["anchor_leaf"],
            "start_page": plan["start_page"],
            "updated_count": updated_count,
            "gaps_before": len(seq_before.get("gaps") or []),
            "gaps_after": len(seq_after.get("gaps") or []),
            "item": self.get_item(identifier) if not quiet else None,
        }

    def resolve_all_existing_page_numbers(
        self,
        *,
        only_with_issues: bool = True,
        fallback_start_first: bool = False,
        include_packaged: bool = True,
        strong_only: bool = False,
        quiet: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Scan already-scanned books on this station and fix OCR/missing page-number sequences."""
        rows = self.store.list_items()
        scanned_books = 0
        repaired_books = 0
        updated_leaves_total = 0
        details: list[dict] = []
        allowed = set(LEAF_EDITABLE + (("packaging_completed", "upload_queued", "uploaded") if include_packaged else ()))
        for row in rows:
            if row.get("state") not in allowed:
                continue
            leaves = self.store.list_leaves(row["id"])
            if not leaves:
                continue
            scanned_books += 1
            seq = analyze_page_sequence(leaves, row.get("page_progression") or "lr")
            has_gaps = bool(seq.get("gaps") or seq.get("outliers"))
            obs_cnt = int(seq.get("observed_count") or 0)
            tot_body = int(seq.get("total_body_leaves") or 0)
            missing_body = obs_cnt < tot_body
            if only_with_issues and not has_gaps and not (obs_cnt >= 2 and missing_body) and not (fallback_start_first and missing_body):
                continue
            res = self.resolve_page_numbers(
                row["identifier"],
                fallback_start_first=fallback_start_first,
                include_packaged=include_packaged,
                strong_only=strong_only,
                quiet=quiet,
                actor=actor,
            )
            if res.get("repaired"):
                repaired_books += 1
                updated_leaves_total += int(res.get("updated_count") or 0)
                details.append({
                    "identifier": row["identifier"],
                    "title": row.get("title") or row["identifier"],
                    "anchor_leaf": res.get("anchor_leaf"),
                    "start_page": res.get("start_page"),
                    "updated_count": res.get("updated_count", 0),
                    "gaps_before": res.get("gaps_before", 0),
                    "gaps_after": res.get("gaps_after", 0),
                })
        return {
            "ok": True,
            "scanned_books": scanned_books,
            "repaired_books": repaired_books,
            "skipped_books": max(0, scanned_books - repaired_books),
            "updated_leaves": updated_leaves_total,
            "details": details,
        }

    def auto_number_pages(
        self,
        identifier: str,
        anchor_leaf_number: int,
        start_page: int,
        *,
        overwrite: bool = True,
        actor: dict | None = None,
    ) -> dict:
        """Assign printed page number at anchor leaf and sequentially fill remaining pages."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "edit leaves")
        updated = self.update_leaf(
            identifier, anchor_leaf_number, printed_page=int(start_page), propagate_forward=False,
        )
        cnt = self._apply_page_number_propagation(
            item["id"], int(anchor_leaf_number), int(updated["printed_page"]), overwrite=overwrite,
        )
        self._event(item, f"pages_auto_numbered (from L{anchor_leaf_number}=p.{updated['printed_page']}, +{cnt})", actor)
        return {
            "ok": True,
            "anchor_leaf": int(anchor_leaf_number),
            "start_page": int(updated["printed_page"]),
            "updated_following": cnt,
            "item": self.get_item(identifier),
        }

    @staticmethod
    def _spread_numbers(leaves: list[dict], leaf_number: int) -> list[int]:
        by_num = {l["leaf_number"]: l for l in leaves}
        cur = by_num.get(leaf_number)
        if not cur:
            return []
        if cur["side"] == "left":
            nxt = by_num.get(leaf_number + 1)
            if nxt and nxt["side"] == "right":
                return [leaf_number, leaf_number + 1]
        elif cur["side"] == "right":
            prev = by_num.get(leaf_number - 1)
            if prev and prev["side"] == "left":
                return [leaf_number - 1, leaf_number]
        return [leaf_number]

    def _delete_leaf_numbers(self, item: dict, remove_nums: list[int], *, event_name: str | None = None,
                             actor: dict | None = None) -> dict:
        identifier = item["identifier"]
        remove_nums = sorted({int(n) for n in remove_nums})
        self._wait_processing(identifier)
        self._push_undo(
            item,
            "Delete spread" if len(remove_nums) == 2 and event_name == "spread_deleted" else (f"Delete {len(remove_nums)} leaves" if len(remove_nums) > 1 else f"Delete leaf {remove_nums[0]}"),
            leaf_numbers=remove_nums,
            kind="delete",
            extra={"deleted_leaves": remove_nums},
        )
        self._wait_jp2(identifier)
        self._wait_ocr(identifier)
        self._wait_meta(identifier)
        folder = self.item_dir(identifier)
        for n in remove_nums:
            self._capture_path(identifier, n).unlink(missing_ok=True)
            self._raw_path(identifier, n).unlink(missing_ok=True)
            (folder / "thumbs" / f"{n:04d}.jpg").unlink(missing_ok=True)
            (folder / "thumbs/small" / f"{n:04d}.jpg").unlink(missing_ok=True)
            (folder / "originals" / f"{n:04d}.jpg").unlink(missing_ok=True)
            self._jp2_path(identifier, n).unlink(missing_ok=True)
            for ext in ("pdf", "hocr", "txt"):
                (folder / "ocr" / f"{n:04d}.{ext}").unlink(missing_ok=True)

        mapping = self.store.delete_leaves_and_renumber(item["id"], remove_nums)
        self._rename_leaf_files(identifier, mapping)

        remaining = self.store.list_leaves(item["id"])
        remaining_spreads = [l for l in remaining if l["side"] in SPREAD_SIDES]
        mode = self._item_scan_mode(item)
        if not remaining and item["state"] != "identifier_assigned":
            self.store.set_state(item["id"], "identifier_assigned")
        elif item["state"] == "ready_for_packaging" and ((mode == "folio" and len(remaining) < 2) or (mode != "folio" and len(remaining_spreads) < 4)):
            self.store.set_state(item["id"], "scribing")
        evt = event_name or ("spread_deleted" if len(remove_nums) > 1 else "leaf_deleted")
        self._event(item, evt, actor)
        self._notify_mantapa(item["id"], immediate=False)
        return {"deleted": remove_nums, "item": self.get_item(identifier)}

    def delete_leaves(self, identifier: str, leaf_number: int, spread: bool = True, actor: dict | None = None) -> dict:
        """Delete a spread (left+right pair) or single leaf and renumber remaining leaves 0..N-1."""
        item = self._item(identifier)
        self._require_state(item, REVIEWING, "delete pages")
        leaves = self.store.list_leaves(item["id"])
        if not any(l["leaf_number"] == leaf_number for l in leaves):
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        remove_nums = self._spread_numbers(leaves, leaf_number) if spread else [leaf_number]
        return self._delete_leaf_numbers(
            item, remove_nums,
            event_name="spread_deleted" if len(remove_nums) > 1 else "leaf_deleted",
            actor=actor,
        )

    def delete_leaf_batch(self, identifier: str, leaf_numbers: list[int], actor: dict | None = None) -> dict:
        """Delete one or more specific leaves/inserts by leaf number and renumber remaining leaves 0..N-1."""
        item = self._item(identifier)
        self._require_state(item, REVIEWING, "delete pages")
        unique_nums = sorted({int(n) for n in (leaf_numbers or [])})
        if not unique_nums:
            raise WorkflowError("Select at least one leaf to delete", 422)
        existing = {l["leaf_number"] for l in self.store.list_leaves(item["id"])}
        missing = [n for n in unique_nums if n not in existing]
        if missing:
            raise WorkflowError(f"No leaf {missing[0]}", 404)
        return self._delete_leaf_numbers(
            item, unique_nums,
            event_name="leaves_deleted" if len(unique_nums) > 1 else "leaf_deleted",
            actor=actor,
        )

    def _upright_rotated_image(self, src: Path, out: Path, rotation: int) -> Path:
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            out.parent.mkdir(exist_ok=True)
            cv2 = processor.cv2
            rot = int(rotation) % 360
            wrote = False
            if cv2 is not None and rot in (90, 180, 270):
                img = cv2.imread(str(src))
                if img is not None:
                    fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
                    rotated = cv2.rotate(img, fwd[rot])
                    tmp = out.with_suffix(".part")
                    ok, buf = cv2.imencode(".jpg", rotated, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
                    if ok:
                        tmp.write_bytes(buf.tobytes())
                        tmp.replace(out)
                        wrote = True
            if not wrote:
                turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}[rot]
                with Image.open(src) as im:
                    tmp = out.with_suffix(".part")
                    im.convert("RGB").transpose(turn).save(tmp, "JPEG", quality=85)
                    tmp.replace(out)
            self._trim_dir_files(out.parent, max_files=16, exclude_substr="_raw_p")
        return out

    def upright_image(self, identifier: str, leaf_number: int) -> Path:
        """Full-resolution image turned upright, for the magnifier. Cached per rotation."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._capture_path(identifier, leaf_number)
        if not src.exists():
            src = self._raw_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No image for that leaf", 404)
        rotation = leaf["rotate_degree"] % 360
        if rotation == 0:
            return src
        out = self.item_dir(identifier) / "upright" / f"{leaf_number:04d}_r{rotation}.jpg"
        return self._upright_rotated_image(src, out, rotation)

    def raw_image(self, identifier: str, leaf_number: int) -> Path:
        """Untouched raw camera image turned upright, for raw vs processed inspection."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._raw_path(identifier, leaf_number)
        if not src.exists():
            src = self._capture_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No raw image for that leaf", 404)
        rotation = leaf["rotate_degree"] % 360
        if rotation == 0:
            return src
        out = self.item_dir(identifier) / "upright" / f"{leaf_number:04d}_raw_r{rotation}.jpg"
        return self._upright_rotated_image(src, out, rotation)

    def raw_preview_image(self, identifier: str, leaf_number: int) -> Path:
        """Lightweight <=900px upright raw camera preview (for fast laser setup & raw comparison)."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._raw_path(identifier, leaf_number)
        if not src.exists():
            src = self._capture_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No raw image for that leaf", 404)
        rot = leaf["rotate_degree"] % 360
        out = self.item_dir(identifier) / "upright" / f"{leaf_number:04d}_raw_p{rot}.jpg"
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            out.parent.mkdir(parents=True, exist_ok=True)
            cv2 = processor.cv2
            raw_bytes = src.read_bytes()
            wrote = False
            if cv2 is not None and hasattr(cv2, "IMREAD_REDUCED_COLOR_4"):
                try:
                    import numpy as np
                    with Image.open(io.BytesIO(raw_bytes)) as probe:
                        pw, ph = probe.size
                    if max(pw, ph) >= 2400:
                        dec = cv2.imdecode(np.frombuffer(raw_bytes, dtype=np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
                        if dec is not None:
                            fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
                            work = cv2.rotate(dec, fwd[rot]) if rot in fwd else dec
                            h, w = work.shape[:2]
                            if max(h, w) > THUMB_SIZE:
                                sc = THUMB_SIZE / max(h, w)
                                work = cv2.resize(work, (max(1, int(w * sc)), max(1, int(h * sc))), interpolation=cv2.INTER_AREA)
                            ok, b = cv2.imencode(".jpg", work, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
                            if ok:
                                tmp = out.with_suffix(".part")
                                tmp.write_bytes(b.tobytes())
                                tmp.replace(out)
                                wrote = True
                except Exception:
                    wrote = False
            if not wrote:
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    im.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
                    im = im.convert("RGB")
                    if rot:
                        im = im.rotate(-rot, expand=True)
                    im.thumbnail((THUMB_SIZE, THUMB_SIZE))
                    tmp = out.with_suffix(".part")
                    im.save(tmp, "JPEG", quality=82)
                    tmp.replace(out)
        return out

    def _process_leaf_one(
        self,
        item: dict,
        leaf_number: int,
        action: str,
        *,
        angle: float | None = None,
        crop_box: list[float] | None = None,
        rotate_type: str = "vertical",
        push_undo: bool = True,
        refresh_size: bool = True,
        clear_upright: bool = True,
        from_raw: bool = False,
        actor: dict | None = None,
    ) -> tuple[bool, float, str]:
        identifier = item["identifier"]
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._capture_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No image for that leaf", 404)
        folder = self.item_dir(identifier)
        orig = folder / "originals" / f"{leaf_number:04d}.jpg"
        raw_p = self._raw_path(identifier, leaf_number)
        existing_notes = self._decode_json_field(leaf.get("qa_notes"), [])

        if action == "reset":
            restore_src = orig if orig.exists() else (raw_p if raw_p.exists() else None)
            if not restore_src:
                raise WorkflowError("No original capture saved to reset", 404)
            if push_undo:
                self._push_undo(item, f"Restore raw leaf {leaf_number}", leaf_numbers=[leaf_number])
            self._wait_jp2(identifier)
            self._jp2_path(identifier, leaf_number).unlink(missing_ok=True)
            if clear_upright:
                shutil.rmtree(folder / "upright", ignore_errors=True)
            shutil.copy2(restore_src, src)
            orig.unlink(missing_ok=True)
            self._write_thumbs(identifier, leaf_number, leaf["rotate_degree"])
            self._queue_jp2(identifier, leaf_number)
            rw, rh = self._upright_dims(src, leaf["rotate_degree"])
            rblur = self.compute_blur_score(src)
            sys_notes, mean_luma, skew_angle = self._evaluate_leaf_qa(src, leaf["rotate_degree"], leaf["page_type"], rblur)
            op_notes = [n for n in existing_notes if n.get("source") == "operator"]
            self.store.update_leaf(item["id"], leaf_number, captured_at=time.time(),
                                   blur_score=rblur, mean_luma=mean_luma, skew_angle=skew_angle,
                                   qa_notes=json.dumps(sys_notes + op_notes), width=rw, height=rh,
                                   cap_bytes=src.stat().st_size, has_original=0)
            self._event(item, "leaf_reset", actor)
            return True, 0.0, f"Leaf {leaf_number} restored to original capture"

        if action not in ("auto_deskew", "auto_crop", "auto_crop_laser", "auto_all", "skew", "crop", "dewarp"):
            raise WorkflowError(f"Unknown process action: {action}", 422)
        if rotate_type not in ("vertical", "horizontal", "overall"):
            raise WorkflowError("rotate_type must be vertical, horizontal, or overall", 422)

        cv2 = processor.cv2
        use_raw_source = from_raw or action in ("crop", "auto_crop", "auto_all", "auto_crop_laser")
        work_src = (orig if orig.exists() else src) if use_raw_source else src
        img = cv2.imread(str(work_src))
        if img is None and work_src != src:
            work_src = src
            img = cv2.imread(str(src))
        if img is None:
            raise WorkflowError("Could not read leaf image", 500)

        rot = leaf["rotate_degree"] % 360
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        inv = {90: cv2.ROTATE_90_COUNTERCLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_CLOCKWISE}
        work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
        h, w = work.shape[:2]
        changed = False
        rebased = work_src != src
        detail_parts = []
        applied_angle = 0.0

        if action in ("auto_deskew", "auto_all"):
            deg = self._detect_skew(work)
            if abs(deg) > 0.15:
                work = processor.rotate_image(work, deg)
                applied_angle = deg
                changed = True
                detail_parts.append(f"straightened {applied_angle:+.2f}°")

        if action in ("auto_crop", "auto_all"):
            box = self._detect_crop(work)
            if box is not None:
                cropped = processor.crop_image(work, box)
                if cropped.shape[:2] != work.shape[:2]:
                    work = cropped
                    changed = True
                    detail_parts.append(f"auto-cropped to {cropped.shape[1]}×{cropped.shape[0]}")

        if action == "auto_crop_laser":
            color = (self.s.laser_guide or {}).get("color", "red")
            box = self._detect_laser_box(work, color=color)
            if box is not None:
                cropped = processor.crop_image(work, box)
                if cropped.shape[:2] != work.shape[:2]:
                    work = cropped
                    changed = True
                    detail_parts.append(f"laser-cropped ({color}) to {cropped.shape[1]}×{cropped.shape[0]}")

        if action == "skew":
            if angle is None or not (-15.0 <= angle <= 15.0):
                raise WorkflowError("Skew angle must be between -15 and +15 degrees", 422)
            if abs(angle) > 0.01:
                work = processor.rotate_image(work, -float(angle))
                applied_angle = round(float(angle), 2)
                changed = True
                detail_parts.append(f"skewed {applied_angle:+.2f}°")

        if action == "crop":
            if not crop_box or len(crop_box) != 4:
                raise WorkflowError("crop_box must have 4 coordinates [x0, y0, x1, y1]", 422)
            x0, y0, x1, y1 = [float(v) for v in crop_box]
            if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                raise WorkflowError("Invalid normalized crop coordinates", 422)
            px = [int(round(x0 * w)), int(round(y0 * h)), int(round(x1 * w)), int(round(y1 * h))]
            cropped = processor.crop_image(work, px)
            if cropped.shape[:2] != work.shape[:2]:
                work = cropped
                changed = True
                detail_parts.append(f"cropped to {cropped.shape[1]}×{cropped.shape[0]}")

        if action == "dewarp":
            dewarped = processor.dewarp_image(work)
            if dewarped is None:
                raise WorkflowError("Dewarp is unavailable (page_dewarp not installed or could not fit lines)", 422)
            work = dewarped
            changed = True
            detail_parts.append("dewarped")

        if not changed and rebased:
            # Re-running auto-crop/auto-all on an already-cropped leaf that now detects no tighter frame restores full raw
            changed = True
            detail_parts.append("re-checked full uncropped frame")
        if not changed:
            msg = ("Already straight." if action == "auto_deskew"
                   else f"No {(self.s.laser_guide or {}).get('color', 'red')} laser beam lines detected on edges — adjust laser guides and click Crop." if action == "auto_crop_laser"
                   else "No automatic boundary change detected — use Crop box or Skew controls.")
            return False, 0.0, msg

        if push_undo:
            self._push_undo(item, f"{action.replace('_', ' ')} leaf {leaf_number}", leaf_numbers=[leaf_number])
        self._wait_jp2(identifier)
        if not raw_p.exists():
            self._hardlink_or_copy(src, raw_p)
        if not orig.exists():
            self._hardlink_or_copy(src, orig)
        self._jp2_path(identifier, leaf_number).unlink(missing_ok=True)
        if clear_upright:
            shutil.rmtree(folder / "upright", ignore_errors=True)

        out_raw = cv2.rotate(work, inv[rot]) if rot in inv else work
        ok, buf = cv2.imencode(".jpg", out_raw, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
        if not ok:
            raise WorkflowError("Failed to encode adjusted image", 500)
        out_bytes = buf.tobytes()
        blur_score, width, height, mean_luma, skew_angle, qa_notes = self._save_shot(
            identifier, leaf_number, out_bytes, leaf["rotate_degree"],
            page_type=leaf["page_type"], is_raw=False, existing_notes=existing_notes,
        )
        rw, rh = self._upright_dims(raw_p, leaf["rotate_degree"])
        self.store.update_leaf(item["id"], leaf_number, captured_at=time.time(), blur_score=blur_score,
                               mean_luma=mean_luma, skew_angle=skew_angle,
                               qa_notes=json.dumps(qa_notes), width=width, height=height,
                               raw_width=rw, raw_height=rh, raw_bytes=raw_p.stat().st_size,
                               cap_bytes=len(out_bytes), has_original=1)
        self._event(item, f"leaf_{action}", actor)
        if refresh_size and action in ("auto_crop", "auto_all", "auto_crop_laser", "crop"):
            self._maybe_auto_size(identifier, actor=actor)
        return True, applied_angle, f"Leaf {leaf_number}: " + ", ".join(detail_parts)

    def process_leaf(
        self,
        identifier: str,
        leaf_number: int,
        action: str,
        *,
        angle: float | None = None,
        crop_box: list[float] | None = None,
        rotate_type: str = "vertical",
        actor: dict | None = None,
    ) -> dict:
        """Apply straighten (deskew), crop, skew, dewarp, or reset to original on a leaf."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "adjust pages")
        self._wait_processing(identifier)
        changed, applied_angle, detail = self._process_leaf_one(
            item, leaf_number, action, angle=angle, crop_box=crop_box,
            rotate_type=rotate_type, push_undo=True, refresh_size=True, actor=actor,
        )
        return {"changed": changed, "angle_applied": applied_angle, "detail": detail, "item": self.get_item(identifier)}

    @staticmethod
    def _equalize_spread_boxes(
        left_box: list[float] | None,
        right_box: list[float] | None,
    ) -> tuple[list[float] | None, list[float] | None]:
        """Match paired Left/Right normalized crop boxes to the exact same width & height without clipping either page."""
        if not (isinstance(left_box, (list, tuple)) and len(left_box) == 4
                and isinstance(right_box, (list, tuple)) and len(right_box) == 4):
            return left_box, right_box

        lx0, ly0, lx1, ly1 = [float(v) for v in left_box]
        rx0, ry0, rx1, ry1 = [float(v) for v in right_box]
        lw, lh = max(0.05, lx1 - lx0), max(0.05, ly1 - ly0)
        rw, rh = max(0.05, rx1 - rx0), max(0.05, ry1 - ry0)
        tw = min(1.0, round(max(lw, rw), 4))
        th = min(1.0, round(max(lh, rh), 4))

        def _fit(box_vals: tuple[float, float, float, float], w_t: float, h_t: float) -> list[float]:
            x0, y0, x1, y1 = box_vals
            cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            nx0 = max(0.0, min(1.0 - w_t, cx - w_t * 0.5))
            ny0 = max(0.0, min(1.0 - h_t, cy - h_t * 0.5))
            return [round(nx0, 4), round(ny0, 4), round(nx0 + w_t, 4), round(ny0 + h_t, 4)]

        return _fit((lx0, ly0, lx1, ly1), tw, th), _fit((rx0, ry0, rx1, ry1), tw, th)

    def process_leaves_batch(
        self,
        identifier: str,
        leaf_numbers: list[int],
        action: str,
        *,
        angle: float | None = None,
        crop_box: list[float] | None = None,
        rotate_type: str = "vertical",
        lock_laser: bool = True,
        actor: dict | None = None,
    ) -> dict:
        """Apply a spread-level action across multiple leaves in one undoable operation."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "adjust pages")
        self._wait_processing(identifier)
        ordered = sorted({int(n) for n in (leaf_numbers or [])})
        all_by_num = {l["leaf_number"]: l for l in self.store.list_leaves(item["id"])}
        targets = [all_by_num[n] for n in ordered if n in all_by_num]
        if not targets:
            raise WorkflowError("No valid target leaves specified", 422)
        if action in ("auto_crop", "auto_deskew", "auto_all", "auto_crop_laser"):
            non_card = [lf for lf in targets if lf["page_type"] != "Color Card"]
            if non_card:
                targets = non_card
        folder = self.item_dir(identifier)
        if action == "reset":
            resettable = [
                lf for lf in targets
                if (folder / "originals" / f"{lf['leaf_number']:04d}.jpg").exists()
                or self._raw_path(identifier, lf["leaf_number"]).exists()
            ]
            if not resettable:
                raise WorkflowError("No original capture saved to reset", 404)
            targets = resettable
        target_nums = [lf["leaf_number"] for lf in targets]
        self._push_undo(item, f"{action.replace('_', ' ')} leaves {', '.join(map(str, target_nums))}", leaf_numbers=target_nums)
        self._wait_jp2(identifier)
        shutil.rmtree(folder / "upright", ignore_errors=True)
        any_changed = False
        details: list[str] = []
        last_angle = 0.0

        # Group contiguous Left/Right spread pairs when re-running auto_crop or auto_all across spreads or batches
        if action in ("auto_crop", "auto_all"):
            all_leaves_seq = self.store.list_leaves(item["id"])
            spread_pairs: list[tuple[dict, dict]] = []
            idx_seq = 0
            target_set = set(target_nums)
            handled_nums: set[int] = set()
            while idx_seq < len(all_leaves_seq):
                cur_l = all_leaves_seq[idx_seq]
                nxt_l = all_leaves_seq[idx_seq + 1] if idx_seq + 1 < len(all_leaves_seq) else None
                if (
                    nxt_l
                    and cur_l.get("side") == "left"
                    and nxt_l.get("side") == "right"
                ):
                    if cur_l["leaf_number"] in target_set and nxt_l["leaf_number"] in target_set:
                        spread_pairs.append((cur_l, nxt_l))
                        handled_nums.add(cur_l["leaf_number"])
                        handled_nums.add(nxt_l["leaf_number"])
                    idx_seq += 2
                    continue
                idx_seq += 1

            cv2 = processor.cv2
            fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
            for lf_l, lf_r in spread_pairs:
                per_side_box: dict[str, list[float]] = {}
                per_side_deg: dict[str, float] = {}
                for lf in (lf_l, lf_r):
                    n = lf["leaf_number"]
                    role = lf["side"]
                    orig_p = folder / "originals" / f"{n:04d}.jpg"
                    src_p = orig_p if orig_p.exists() else self._capture_path(identifier, n)
                    img = cv2.imread(str(src_p)) if src_p.exists() else None
                    if img is None:
                        continue
                    rot = int(lf.get("rotate_degree") or 0) % 360
                    work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
                    if action == "auto_all":
                        deg = self._detect_skew(work)
                        per_side_deg[role] = deg
                        if abs(deg) > 0.15:
                            work = processor.rotate_image(work, deg)
                    box = self._detect_crop(work)
                    if box is not None and work.shape[1] > 0 and work.shape[0] > 0:
                        per_side_box[role] = [
                            round(box[0] / work.shape[1], 4), round(box[1] / work.shape[0], 4),
                            round(box[2] / work.shape[1], 4), round(box[3] / work.shape[0], 4),
                        ]
                if per_side_box.get("left") and per_side_box.get("right"):
                    lb, rb = self._equalize_spread_boxes(per_side_box["left"], per_side_box["right"])
                    per_side_box["left"], per_side_box["right"] = lb, rb
                    for lf in (lf_l, lf_r):
                        n = lf["leaf_number"]
                        role = lf["side"]
                        skewed_from_raw = False
                        if action == "auto_all" and abs(per_side_deg.get(role, 0.0)) > 0.15:
                            ch_s, ang_s, det_s = self._process_leaf_one(
                                item, n, "skew", angle=-per_side_deg[role],
                                push_undo=False, refresh_size=False, clear_upright=False,
                                from_raw=True, actor=actor,
                            )
                            if ch_s:
                                any_changed = True
                                skewed_from_raw = True
                                last_angle = ang_s
                                details.append(det_s)
                        ch_c, _, det_c = self._process_leaf_one(
                            item, n, "crop", crop_box=per_side_box[role],
                            push_undo=False, refresh_size=False, clear_upright=False,
                            from_raw=(not skewed_from_raw), actor=actor,
                        )
                        if ch_c:
                            any_changed = True
                            details.append(det_c)
                    if lock_laser and len(targets) == 2 and item["state"] in CAPTURING:
                        lc = self._decode_json_field(item.get("laser_crops"), {})
                        if not isinstance(lc, dict):
                            lc = {}
                        if not lc.get("locked"):
                            lc["left"] = per_side_box["left"]
                            lc["right"] = per_side_box["right"]
                            lc["auto_detected"] = True
                            lc["locked"] = True
                            lc["locked_at"] = round(time.time(), 2)
                            lc.setdefault("color", (self.s.laser_guide or {}).get("color", "red"))
                            self.store.set_laser_crops(item["id"], json.dumps(lc))
                            self._save_laser_preset(self._item_scan_mode(item), lc, identifier)
                else:
                    handled_nums.discard(lf_l["leaf_number"])
                    handled_nums.discard(lf_r["leaf_number"])

            for n in [num for num in target_nums if num not in handled_nums]:
                ch, ang, det = self._process_leaf_one(
                    item, n, action, angle=angle, crop_box=crop_box,
                    rotate_type=rotate_type, push_undo=False, refresh_size=False,
                    clear_upright=False, actor=actor,
                )
                if ch:
                    any_changed = True
                    last_angle = ang
                    details.append(det)
            if any_changed:
                self._maybe_auto_size(identifier, actor=actor)
            summary = " · ".join(details[:8]) + (f" (+{len(details) - 8} more)" if len(details) > 8 else "") if details else "Spread edges matched."
            return {"changed": any_changed, "angle_applied": last_angle, "detail": summary, "item": self.get_item(identifier)}

        for n in target_nums:
            ch, ang, det = self._process_leaf_one(
                item, n, action, angle=angle, crop_box=crop_box,
                rotate_type=rotate_type, push_undo=False, refresh_size=False,
                clear_upright=False, actor=actor,
            )
            if ch:
                any_changed = True
                last_angle = ang
                details.append(det)
        if any_changed and action in ("auto_crop", "auto_all", "auto_crop_laser", "crop"):
            self._maybe_auto_size(identifier, actor=actor)
        summary = " · ".join(details) if details else (details[0] if details else "No boundary or alignment change needed.")
        return {"changed": any_changed, "angle_applied": last_angle, "detail": summary, "item": self.get_item(identifier)}

    def add_qa_note(self, identifier: str, leaf_number: int, note: str, severity: str = "warn",
                    code: str = "manual", actor: dict | None = None) -> dict:
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        text = str(note or "").strip()
        if not text:
            raise WorkflowError("QA note text is required", 422)
        if severity not in ("info", "warn", "error"):
            raise WorkflowError("severity must be info, warn, or error", 422)
        safe_code = re.sub(r"[^a-z0-9_]+", "_", str(code or "manual").strip().lower()).strip("_") or "manual"
        notes = self._decode_json_field(leaf.get("qa_notes"), [])
        notes.append({
            "code": safe_code,
            "severity": severity,
            "source": "operator",
            "author": actor["username"] if actor else "",
            "note": text,
            "ts": round(time.time(), 2),
        })
        self.store.update_leaf(item["id"], leaf_number, qa_notes=json.dumps(notes))
        self._event(item, f"scan_note (leaf {leaf_number}: {safe_code} - {text[:80]})", actor)
        return self.get_item(identifier)

    def clear_qa_notes(self, identifier: str, leaf_number: int, code: str | None = None) -> dict:
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        notes = self._decode_json_field(leaf.get("qa_notes"), [])
        if code:
            notes = [n for n in notes if n.get("code") != code]
        else:
            notes = []
        self.store.update_leaf(item["id"], leaf_number, qa_notes=json.dumps(notes))
        return self.get_item(identifier)

    def update_capture_pipeline(self, updates: dict) -> dict:
        allowed: dict = {k: bool(v) for k, v in updates.items()
                         if k in ("auto_crop_on_capture", "auto_deskew_on_capture", "auto_qa", "background_process") and v is not None}
        if updates.get("scan_mode") is not None:
            allowed["scan_mode"] = str(updates["scan_mode"]).strip()
        if not allowed:
            raise WorkflowError("Nothing to update", 422)
        try:
            self.s.apply(allowed)
        except SettingsError as exc:
            raise WorkflowError(str(exc), 422) from exc
        self.s.save()
        return {k: getattr(self.s, k) for k in ("auto_crop_on_capture", "auto_deskew_on_capture", "auto_qa", "background_process", "scan_mode")}

    def _laser_presets_path(self) -> Path:
        return self.root / "last_laser_crops.json"

    def _load_laser_preset(self, mode: str) -> dict | None:
        p = self._laser_presets_path()
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            entry = data.get(mode) if isinstance(data, dict) else None
            if isinstance(entry, dict) and any(isinstance(entry.get(r), list) and len(entry[r]) == 4 for r in ROLES):
                return entry
        except (OSError, ValueError):
            pass
        return None

    def _save_laser_preset(self, mode: str, cur: dict, source_id: str) -> None:
        boxes = {r: list(cur[r]) for r in ROLES if isinstance(cur.get(r), list) and len(cur[r]) == 4}
        if not boxes:
            return
        p = self._laser_presets_path()
        try:
            data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data[mode] = {**boxes, "color": cur.get("color", "red"), "saved_from": source_id, "saved_at": round(time.time(), 2)}
        try:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def _laser_workflow_info(self, item: dict, leaves: list[dict]) -> dict:
        lc = self._decode_json_field(item.get("laser_crops"), {})
        if not isinstance(lc, dict):
            lc = {}
        mode = self._item_scan_mode(item)
        inside = [l for l in leaves if l["page_type"] not in ("Color Card", "Cover")]
        setup_leaves = self._spread_numbers(leaves, inside[0]["leaf_number"]) if inside else []
        preset = self._load_laser_preset(mode)
        if lc.get("locked"):
            stage = "locked"
            if lc.get("auto_preset") and lc.get("preset_from"):
                message = f"Auto-locked from laser preset ({lc['preset_from']}) — spreads crop & straighten automatically in the background."
            else:
                message = "Laser crop outline locked — Spread 2+ crops & straightens automatically in the background."
        elif not leaves:
            stage = "prep"
            message = (
                "Step 1 · Book Prep: Capture Color Card / Cover first, then shoot the first inside page to fix the laser crop outline."
                if mode == "folio" else
                "Step 1 · Book Prep: Shoot Spread 0 (Color Card + Cover). You'll fix the laser crop outline on the next spread."
            )
        elif not inside:
            stage = "awaiting_spread1"
            message = "Book prep captured — open the book to Spread 1 and press Space (`Shoot spread`) to confirm the laser crop outline."
        else:
            stage = "setup_spread1"
            message = "Step 2 · Confirm Laser Outline on Spread 1 — drag red laser lines if needed, then click Apply & Lock. Remaining spreads crop automatically."
        return {"stage": stage, "locked": bool(lc.get("locked")), "setup_leaves": setup_leaves,
                "preset": preset, "message": message}

    def set_book_laser_crops(self, identifier: str, payload: dict, actor: dict | None = None) -> dict:
        """Save per-book laser crop bounds (left/right/insert normalized boxes), lock/unlock auto-crop, and apply to target leaves."""
        item = self._item(identifier)
        self._require_state(item, LEAF_EDITABLE, "set laser crop outline")
        self._wait_processing(identifier)
        cur = self._decode_json_field(item.get("laser_crops"), {})
        if not isinstance(cur, dict):
            cur = {}

        if payload.get("use_preset"):
            preset = self._load_laser_preset(self._item_scan_mode(item))
            if not preset:
                raise WorkflowError("No saved laser crop preset yet for this scanning mode", 404)
            for role in ROLES:
                if isinstance(preset.get(role), list) and len(preset[role]) == 4:
                    cur[role] = [round(float(v), 4) for v in preset[role]]
            if preset.get("color") in ("red", "green"):
                cur["color"] = preset["color"]
            cur["auto_preset"] = True
            cur["preset_from"] = str(preset.get("saved_from") or "")
            if payload.get("locked") is None:
                cur["locked"] = True
                cur["locked_at"] = round(time.time(), 2)

        detected_sides: list[str] = []
        if payload.get("auto_detect"):
            all_leaves = self.store.list_leaves(item["id"])
            pick_nums = payload.get("detect_leaves") or payload.get("apply_leaves")
            by_num = {l["leaf_number"]: l for l in all_leaves}
            if pick_nums:
                cand_leaves = [by_num[int(n)] for n in pick_nums if int(n) in by_num and by_num[int(n)]["page_type"] != "Color Card"]
            else:
                inside = [l for l in all_leaves if l["page_type"] not in ("Color Card", "Cover")]
                cand_leaves = [by_num[n] for n in self._spread_numbers(all_leaves, inside[0]["leaf_number"])] if inside else [
                    l for l in all_leaves if l["page_type"] != "Color Card"
                ]
            # Prefer one leaf per active side (left/right/insert)
            per_side: dict[str, dict] = {}
            for lf in cand_leaves:
                if lf.get("side") in ROLES and lf["side"] not in per_side:
                    per_side[lf["side"]] = lf
            for lf in reversed(all_leaves):
                if lf.get("page_type") != "Color Card" and lf.get("side") in ROLES and lf["side"] not in per_side:
                    per_side[lf["side"]] = lf
            cv2 = processor.cv2
            fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
            for role, lf in per_side.items():
                raw_p = self._raw_path(identifier, lf["leaf_number"])
                cap_p = self._capture_path(identifier, lf["leaf_number"])
                src_p = raw_p if raw_p.exists() else cap_p
                if not src_p.exists():
                    continue
                img = cv2.imread(str(src_p))
                if img is None:
                    continue
                rot = int(lf.get("rotate_degree") or 0) % 360
                work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
                box = self._detect_crop(work)
                if box is not None and work.shape[1] > 0 and work.shape[0] > 0:
                    cur[role] = [
                        round(box[0] / work.shape[1], 4), round(box[1] / work.shape[0], 4),
                        round(box[2] / work.shape[1], 4), round(box[3] / work.shape[0], 4),
                    ]
                    detected_sides.append(role)
            cur.pop("auto_preset", None)
            cur.pop("preset_from", None)
            cur["auto_detected"] = True
            if payload.get("locked") is None:
                cur["locked"] = True
                cur["locked_at"] = round(time.time(), 2)

        boxes_in = payload.get("boxes") if isinstance(payload.get("boxes"), dict) else {}
        for role in ROLES:
            raw_box = boxes_in.get(role) or payload.get(role)
            if raw_box is None:
                continue
            if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
                raise WorkflowError(f"Laser crop for {role} must be [x0, y0, x1, y1]", 422)
            try:
                x0, y0, x1, y1 = [round(float(v), 4) for v in raw_box]
            except (TypeError, ValueError):
                raise WorkflowError(f"Invalid coordinates for {role}", 422) from None
            if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0) or (x1 - x0) < 0.05 or (y1 - y0) < 0.05:
                raise WorkflowError(f"Laser crop for {role} must span at least 5% of frame within [0..1]", 422)
            cur[role] = [x0, y0, x1, y1]

        # When auto-detecting (or explicitly requested), ensure Left & Right cradle sides share equal crop width & height
        if payload.get("equalize", bool(payload.get("auto_detect"))) and cur.get("left") and cur.get("right"):
            cur["left"], cur["right"] = self._equalize_spread_boxes(cur["left"], cur["right"])

        if payload.get("color") in ("red", "green"):
            cur["color"] = payload["color"]
        if payload.get("locked") is not None:
            cur["locked"] = bool(payload["locked"])
            if cur["locked"]:
                cur["locked_at"] = round(time.time(), 2)

        if cur.get("locked"):
            self._save_laser_preset(self._item_scan_mode(item), cur, identifier)
        self.store.set_laser_crops(item["id"], json.dumps(cur))

        apply_leaves = payload.get("apply_leaves")
        if apply_leaves is None and cur.get("locked") and payload.get("apply", True):
            all_leaves = self.store.list_leaves(item["id"])
            inside = [l for l in all_leaves if l["page_type"] not in ("Color Card", "Cover")]
            if inside:
                apply_leaves = self._spread_numbers(all_leaves, inside[0]["leaf_number"])

        if apply_leaves:
            all_by_num = {l["leaf_number"]: l for l in self.store.list_leaves(item["id"])}
            targets = [all_by_num[int(n)] for n in apply_leaves if int(n) in all_by_num]
            targets = [lf for lf in targets if lf["page_type"] != "Color Card" and cur.get(lf["side"])]
            if targets:
                if not payload.get("skip_undo") and len(targets) <= 25:
                    self._push_undo(item, "Apply locked laser crop", leaf_numbers=[lf["leaf_number"] for lf in targets])

                def _apply_one_laser(lf: dict):
                    n = lf["leaf_number"]
                    role = lf["side"]
                    box = cur[role]
                    raw_p = self._raw_path(identifier, n)
                    cap_p = self._capture_path(identifier, n)
                    src_p = raw_p if raw_p.exists() else cap_p
                    if not src_p.exists():
                        return None
                    src_bytes = src_p.read_bytes()
                    if not raw_p.exists():
                        raw_p.parent.mkdir(parents=True, exist_ok=True)
                        raw_p.write_bytes(src_bytes)
                    existing_notes = self._decode_json_field(lf.get("qa_notes"), [])
                    self._jp2_path(identifier, n).unlink(missing_ok=True)
                    blur, w, h, mluma, skew_a, notes = self._save_shot(
                        identifier, n, src_bytes, lf["rotate_degree"],
                        page_type=lf["page_type"], is_raw=False,
                        existing_notes=existing_notes, fixed_box=box, side=role,
                    )
                    return (n, blur, w, h, mluma, skew_a, notes)

                if len(targets) > 1:
                    results = [fut.result() for fut in [self._proc_pool.submit(_apply_one_laser, lf) for lf in targets]]
                else:
                    results = [_apply_one_laser(targets[0])]
                for res_row in results:
                    if res_row is None:
                        continue
                    n, blur, w, h, mluma, skew_a, notes = res_row
                    self.store.update_leaf(
                        item["id"], n, blur_score=blur, mean_luma=mluma, skew_angle=skew_a,
                        qa_notes=json.dumps(notes), width=w, height=h,
                    )

        ev_name = "laser_outline_locked" if cur.get("locked") else "laser_outline_updated"
        prev_evs = self.store.events(item["id"])
        if not prev_evs or prev_evs[-1].get("event") != ev_name:
            self._event(item, ev_name, actor)
        if cur.get("locked") and item.get("book_size_source") != "manual":
            self._maybe_auto_size(identifier, actor=actor, _wait_proc=False)
        return {"laser_crops": cur, "detected_sides": detected_sides, "item": self.get_item(identifier)}

    @staticmethod
    def _detect_skew(work) -> float:
        """Detect page skew angle (degrees CCW needed to straighten) via Canny + Hough lines."""
        import numpy as np
        cv2 = processor.cv2
        h, w = work.shape[:2]
        scale = min(1.0, 1000.0 / max(1, h, w))
        small_bgr = cv2.resize(work, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA) if scale < 1 else work
        small = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(cv2.GaussianBlur(small, (5, 5), 0), 50, 150)
        min_len = max(30, int(min(small.shape[:2]) * 0.12))
        lines = cv2.HoughLinesP(edges, 1, math.pi / 1800, threshold=60, minLineLength=min_len, maxLineGap=20)
        if lines is None:
            return 0.0
        arr_lines = np.asarray(lines)
        if arr_lines.size < 4:
            return 0.0
        angles = []
        for line in arr_lines.reshape(-1, 4):
            dx, dy = float(line[2] - line[0]), float(line[3] - line[1])
            ang = math.degrees(math.atan2(dy, dx))
            for ref in (0.0, 90.0, -90.0, 180.0, -180.0):
                diff = ang - ref
                if -15.0 <= diff <= 15.0:
                    angles.append(diff)
                    break
        return round(float(statistics.median(angles)), 2) if len(angles) >= 3 else 0.0

    @staticmethod
    def _detect_crop(work) -> list[int] | None:
        """Detect page content box [minx, miny, maxx, maxy] via multi-cue brightness + Canny edge contours."""
        import numpy as np
        cv2 = processor.cv2
        full_h, full_w = work.shape[:2]
        if full_h < 40 or full_w < 40:
            return None

        # Downscale large images (~960px long edge) for 20x-40x faster border & gradient analysis
        scale = min(1.0, 960.0 / float(max(full_h, full_w)))
        small = cv2.resize(work, (max(1, int(round(full_w * scale))), max(1, int(round(full_h * scale)))),
                           interpolation=cv2.INTER_AREA) if scale < 1.0 else work
        sh, sw = small.shape[:2]
        gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)

        p20, p88 = float(np.percentile(gray, 20)), float(np.percentile(gray, 88))
        center = gray[sh // 4 : (3 * sh) // 4, sw // 4 : (3 * sw) // 4]
        center_med = float(np.median(center))
        strip_y, strip_x = max(2, sh // 40), max(2, sw // 40)
        border = np.concatenate([
            gray[:strip_y, :].ravel(),
            gray[-strip_y:, :].ravel(),
            gray[:, :strip_x].ravel(),
            gray[:, -strip_x:].ravel(),
        ])
        edge_med = float(np.median(border))

        if p20 <= 60.0 and (p88 - p20) >= 35.0:
            # Bright/cream page over dark cradle platen: never invert to grab dark velvet, even if shifted off-center.
            otsu_t, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            thresh = min(float(otsu_t), max(p20 + 24.0, p20 + 0.42 * (p88 - p20)))
            mask = (gray >= thresh).astype(np.uint8) * 255
        elif edge_med >= 150.0 and center_med <= edge_med - 20.0:
            # Dark book cover centered on a bright surface.
            thresh = max(center_med + 14.0, edge_med - 0.42 * (edge_med - center_med))
            mask = (gray <= thresh).astype(np.uint8) * 255
        elif abs(center_med - edge_med) >= 18.0:
            if center_med > edge_med:
                thresh = min(center_med - 14.0, edge_med + 0.42 * (center_med - edge_med))
                mask = (gray >= thresh).astype(np.uint8) * 255
            else:
                thresh = max(center_med + 14.0, edge_med - 0.42 * (edge_med - center_med))
                mask = (gray <= thresh).astype(np.uint8) * 255
        else:
            _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            if float(np.mean(mask[sh // 4 : (3 * sh) // 4, sw // 4 : (3 * sw) // 4])) < 127.0:
                mask = cv2.bitwise_not(mask)

        k_open = max(3, min(sw, sh) // 120) | 1
        k_close = max(5, min(sw, sh) // 45) | 1
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((k_open, k_open), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k_close, k_close), np.uint8))

        def _pick_contour_box(bin_img, min_frac: float = 0.04, min_solid: float = 0.38):
            contours, _ = cv2.findContours(bin_img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            best_score = -1.0
            best_rect = None
            for c in contours:
                area = float(cv2.contourArea(c))
                if not (min_frac * sw * sh <= area <= 0.99 * sw * sh):
                    continue
                x, y, bw, bh = cv2.boundingRect(c)
                if bw < 20 or bh < 20:
                    continue
                # Ignore narrow bright cradle rails hugging only the outer top/bottom/side edges
                if (bw > 0.85 * sw and bh < 0.16 * sh) or (bh > 0.85 * sh and bw < 0.12 * sw):
                    continue
                solidity = area / max(1.0, float(bw * bh))
                if solidity < min_solid:
                    continue
                cx, cy = x + bw * 0.5, y + bh * 0.5
                edge_hug = (cy < 0.08 * sh or cy > 0.92 * sh)
                score = area * (0.5 + 0.5 * solidity) * (0.35 if edge_hug else 1.0)
                if score > best_score:
                    best_score = score
                    best_rect = (x, y, bw, bh)
            return best_rect

        best_rect = _pick_contour_box(mask)
        box = None
        if best_rect is not None:
            x, y, bw, bh = best_rect
            sub = (mask[y : y + bh, x : x + bw] > 0)
            row_cov = np.atleast_1d(sub.mean(axis=1))
            col_cov = np.atleast_1d(sub.mean(axis=0))
            ys = np.where(row_cov >= 0.42)[0]
            xs = np.where(col_cov >= 0.42)[0]
            if len(xs) and len(ys):
                minx, maxx = x + int(xs[0]), x + int(xs[-1]) + 1
                miny, maxy = y + int(ys[0]), y + int(ys[-1]) + 1
                inset = min(3, max(1, int(min(sw, sh) * 0.002)))
                minx, miny = min(sw - 1, minx + inset), min(sh - 1, miny + inset)
                maxx, maxy = max(minx + 1, maxx - inset), max(miny + 1, maxy - inset)
                box = [minx, miny, maxx, maxy]

        # Contiguous inward peel for any dark/black cradle velvet borders around bright page paper
        if box is not None and edge_med <= 95.0 and center_med >= edge_med + 22.0:
            bx0, by0, bx1, by1 = box
            bw_b, bh_b = bx1 - bx0, by1 - by0
            if bw_b >= 40 and bh_b >= 40:
                sub_g = gray[by0:by1, bx0:bx1]
                dark_cut = min(center_med - 24.0, max(32.0, edge_med + 18.0))
                rp85 = np.atleast_1d(np.percentile(sub_g, 85, axis=1))
                cp85 = np.atleast_1d(np.percentile(sub_g, 85, axis=0))
                top_trim = 0
                while top_trim < len(rp85) // 3 and rp85[top_trim] < dark_cut:
                    top_trim += 1
                bot_trim = len(rp85)
                while bot_trim > len(rp85) - len(rp85) // 3 and bot_trim > top_trim + 20 and rp85[bot_trim - 1] < dark_cut:
                    bot_trim -= 1
                left_trim = 0
                while left_trim < len(cp85) // 3 and cp85[left_trim] < dark_cut:
                    left_trim += 1
                right_trim = len(cp85)
                while right_trim > len(cp85) - len(cp85) // 3 and right_trim > left_trim + 20 and cp85[right_trim - 1] < dark_cut:
                    right_trim -= 1
                if (right_trim - left_trim) >= 0.55 * bw_b and (bot_trim - top_trim) >= 0.55 * bh_b:
                    box = [bx0 + left_trim, by0 + top_trim, bx0 + right_trim, by0 + bot_trim]

        # Also trim any dark near-black borders (e.g. uneven lighting or unlit desk edge)
        if box is None:
            row_p75 = np.atleast_1d(np.percentile(gray, 75, axis=1))
            col_p75 = np.atleast_1d(np.percentile(gray, 75, axis=0))
            dark_cut = max(28.0, min(65.0, center_med * 0.35))
            ys = np.where(row_p75 >= dark_cut)[0]
            xs = np.where(col_p75 >= dark_cut)[0]
            if len(xs) and len(ys):
                box = [int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1]

        # Cue 2: Gradient/Canny edge boundary fallback for faint cream pages on grey/wood/lit platens
        min_trim_s = max(2, int(min(sw, sh) * 0.004))
        full_box = box and (box[0] < min_trim_s and box[1] < min_trim_s and (sw - box[2]) < min_trim_s and (sh - box[3]) < min_trim_s)
        if box is None or full_box:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            enh = cv2.GaussianBlur(clahe.apply(gray), (5, 5), 0)
            edges = cv2.Canny(enh, 35, 110)
            k_h = cv2.getStructuringElement(cv2.MORPH_RECT, (13, 3))
            k_v = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 13))
            edge_closed = cv2.bitwise_or(cv2.morphologyEx(edges, cv2.MORPH_CLOSE, k_h),
                                         cv2.morphologyEx(edges, cv2.MORPH_CLOSE, k_v))
            edge_closed = cv2.dilate(edge_closed, np.ones((3, 3), np.uint8), iterations=1)
            erect = _pick_contour_box(edge_closed, min_frac=0.14, min_solid=0.35)
            if erect is not None:
                ex, ey, ebw, ebh = erect
                if not (ebw > 0.96 * sw and ebh > 0.96 * sh):
                    inset = min(3, max(1, int(min(sw, sh) * 0.002)))
                    box = [min(sw - 1, ex + inset), min(sh - 1, ey + inset),
                           max(ex + 2, ex + ebw - inset), max(ey + 2, ey + ebh - inset)]

        if not box:
            return None
        s_minx, s_miny, s_maxx, s_maxy = box
        minx = max(0, int(round(s_minx / scale)))
        miny = max(0, int(round(s_miny / scale)))
        maxx = min(full_w, int(round(s_maxx / scale)))
        maxy = min(full_h, int(round(s_maxy / scale)))
        if maxx - minx < int(full_w * 0.15) or maxy - miny < int(full_h * 0.15):
            return None
        min_trim = max(4, int(min(full_w, full_h) * 0.004))
        if minx < min_trim and miny < min_trim and (full_w - maxx) < min_trim and (full_h - maxy) < min_trim:
            return None
        return [minx, miny, maxx, maxy]

    def _shift_fixed_box_for_movement(self, work, box: list[int]) -> list[int]:
        """Nudge locked (bw x bh) crop window up to +/-8% via fast 1D edge profiles without calling _detect_crop."""
        import numpy as np
        cv2 = processor.cv2
        h, w = work.shape[:2]
        x0, y0, x1, y1 = [int(v) for v in box]
        bw, bh = max(1, x1 - x0), max(1, y1 - y0)
        if w <= 32 or h <= 32 or (bw >= w - 4 and bh >= h - 4):
            return box
        step = max(1, min(12, min(w, h) // 120))
        small = cv2.cvtColor(work[::step, ::step], cv2.COLOR_BGR2GRAY)
        sh, sw = small.shape[:2]
        sx0, sy0 = x0 // step, y0 // step
        sx1, sy1 = max(sx0 + 1, x1 // step), max(sy0 + 1, y1 // step)
        sbw, sbh = sx1 - sx0, sy1 - sy0
        if sbw < 8 or sbh < 8:
            return box
        vy0, vy1 = sy0 + sbh // 6, sy1 - sbh // 6
        vx0, vx1 = sx0 + sbw // 6, sx1 - sbw // 6
        if vy1 <= vy0 or vx1 <= vx0:
            return box
        interior = small[vy0:vy1, vx0:vx1]
        if interior.size == 0:
            return box
        page_luma = float(np.percentile(interior, 60))
        bg_thresh = page_luma - 35.0
        if bg_thresh < 40.0:
            return box
        col_prof = np.percentile(small[vy0:vy1, :], 70, axis=0)
        row_prof = np.percentile(small[:, vx0:vx1], 70, axis=1)
        pad_x = max(2, int(round(0.08 * sw)))
        pad_y = max(2, int(round(0.08 * sh)))
        wx0, wx1 = max(0, sx0 - pad_x), min(sw, sx1 + pad_x)
        wy0, wy1 = max(0, sy0 - pad_y), min(sh, sy1 + pad_y)
        bx_rel = np.where(col_prof[wx0:wx1] >= bg_thresh)[0]
        by_rel = np.where(row_prof[wy0:wy1] >= bg_thresh)[0]
        if bx_rel.size < 4 or by_rel.size < 4:
            return box
        dx0, dx1 = wx0 + int(bx_rel[0]), wx0 + int(bx_rel[-1]) + 1
        dy0, dy1 = wy0 + int(by_rel[0]), wy0 + int(by_rel[-1]) + 1
        dw, dh = max(1, dx1 - dx0), max(1, dy1 - dy0)
        if not (0.75 * sbw <= dw <= 1.25 * sbw and 0.75 * sbh <= dh <= 1.25 * sbh):
            return box
        shift_x = ((dx0 + dx1) * 0.5 - (sx0 + sx1) * 0.5) * step
        shift_y = ((dy0 + dy1) * 0.5 - (sy0 + sy1) * 0.5) * step
        if (abs(shift_x) <= 0.008 * w and abs(shift_y) <= 0.008 * h) or abs(shift_x) > 0.08 * w or abs(shift_y) > 0.08 * h:
            return box
        nx0 = max(0, min(w - bw, x0 + round(shift_x)))
        ny0 = max(0, min(h - bh, y0 + round(shift_y)))
        return [nx0, ny0, nx0 + bw, ny0 + bh]

    def suggest_crop(self, identifier: str, leaf_number: int) -> dict:
        """Return normalized [x0, y0, x1, y1] page crop box trimming unwanted borders."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        orig = self.item_dir(identifier) / "originals" / f"{leaf_number:04d}.jpg"
        cap = self._capture_path(identifier, leaf_number)
        using_raw = orig.exists()
        src = orig if using_raw else cap
        if not leaf or not src.exists():
            raise WorkflowError("No image for that leaf", 404)
        cv2 = processor.cv2
        img = cv2.imread(str(src))
        if img is None and using_raw and cap.exists():
            using_raw = False
            img = cv2.imread(str(cap))
        if img is None:
            raise WorkflowError("Could not read leaf image", 500)
        rot = leaf["rotate_degree"] % 360
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
        h, w = work.shape[:2]
        box = self._detect_crop(work)
        if not box:
            return {"detected": False, "using_raw": using_raw, "crop_box": [0.04, 0.04, 0.96, 0.96]}
        return {
            "detected": True,
            "using_raw": using_raw,
            "crop_box": [
                round(box[0] / w, 4),
                round(box[1] / h, 4),
                round(box[2] / w, 4),
                round(box[3] / h, 4),
            ],
        }

    @staticmethod
    def _detect_laser_box(work, color: str = "red") -> list[int] | None:
        """Detect projected red/green laser alignment beam lines near image edges."""
        cv2 = processor.cv2
        import numpy as np
        h, w = work.shape[:2]
        hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
        if color == "green":
            mask = cv2.inRange(hsv, np.array([36, 90, 120]), np.array([90, 255, 255]))
        else:
            m1 = cv2.inRange(hsv, np.array([0, 110, 130]), np.array([12, 255, 255]))
            m2 = cv2.inRange(hsv, np.array([168, 110, 130]), np.array([180, 255, 255]))
            mask = cv2.bitwise_or(m1, m2)

        row_cov = (mask > 0).mean(axis=1)
        col_cov = (mask > 0).mean(axis=0)
        ys = [int(i) for i, v in enumerate(row_cov) if v >= 0.12]
        xs = [int(i) for i, v in enumerate(col_cov) if v >= 0.12]
        top_cand = [y for y in ys if y < int(h * 0.4)]
        bot_cand = [y for y in ys if y > int(h * 0.6)]
        left_cand = [x for x in xs if x < int(w * 0.4)]
        right_cand = [x for x in xs if x > int(w * 0.6)]
        if not (top_cand or bot_cand or left_cand or right_cand):
            return None
        miny = max(top_cand) + 2 if top_cand else 0
        maxy = min(bot_cand) - 2 if bot_cand else h
        minx = max(left_cand) + 2 if left_cand else 0
        maxx = min(right_cand) - 2 if right_cand else w
        if maxx - minx < int(w * 0.15) or maxy - miny < int(h * 0.15):
            return None
        return [minx, miny, maxx, maxy]

    def update_laser_guide(self, updates: dict, actor: dict | None = None) -> dict:
        """Update laser guide alignment/color/enable settings and trigger optional hardware hook."""
        clean = {k: v for k, v in updates.items() if v is not None}
        if "hardware_cmd" in clean and actor and actor.get("role") != "admin":
            clean.pop("hardware_cmd")
        prev_enabled = bool((self.s.laser_guide or {}).get("enabled"))
        self.s.apply({"laser_guide": clean})
        self.s.save()
        lg = dict(self.s.laser_guide)
        if clean.get("enabled") is not None and bool(lg["enabled"]) != prev_enabled and lg.get("hardware_cmd"):
            cmd = lg["hardware_cmd"]
            state_str = "on" if lg["enabled"] else "off"
            try:
                if cmd.startswith(("http://", "https://")):
                    req = urllib.request.Request(cmd.replace("{state}", state_str), method="POST")
                    urllib.request.urlopen(req, timeout=3)
                else:
                    env = {**os.environ, "OPENSCRIBE_LASER": "1" if lg["enabled"] else "0"}
                    subprocess.Popen(cmd.replace("{state}", state_str), shell=True, env=env)
            except Exception as exc:
                logging.getLogger("openscribe.service").warning("Laser hardware trigger failed: %s", exc)
        return lg

    @staticmethod
    def _exif_float(val) -> float | None:
        if val is None:
            return None
        try:
            if isinstance(val, (tuple, list)) and len(val) == 2:
                num, den = float(val[0]), float(val[1])
                return (num / den) if den else None
            num = float(val)
            return num if math.isfinite(num) and num > 0 else None
        except (TypeError, ValueError, ZeroDivisionError):
            return None

    @staticmethod
    def _infer_sensor_width_mm(model: str, long_px: int, fp_x: float | None, fp_unit: int | None,
                               focal_mm: float | None, focal_35mm: float | None) -> float | None:
        if fp_x and fp_unit in (2, 3, 4) and long_px > 0:
            unit_mm = {2: 25.4, 3: 10.0, 4: 1.0}[fp_unit]
            px_per_mm = fp_x / unit_mm
            if px_per_mm > 0:
                w_mm = long_px / px_per_mm
                if 3.0 <= w_mm <= 65.0:
                    return round(w_mm, 2)
        if focal_mm and focal_35mm and focal_35mm > 0:
            w_mm = 36.0 * (focal_mm / focal_35mm)
            if 3.0 <= w_mm <= 65.0:
                return round(w_mm, 2)
        m = (model or "").upper()
        for pat, sw in (
            (("ILCE-7", "A7R", "A7 ", "EOS R5", "EOS R6", "EOS 5D", "EOS 6D", "Z 7", "Z7", "Z 6", "Z6", "D850"), 35.7),
            (("M50", "EOS R7", "EOS R10", "EOS R50", "REBEL", "80D", "90D", "200D", "M6", "M200"), 22.3),
            (("ILCE-6", "A6000", "A6400", "A6700", "FX30", "X-T", "Z50", "D7500", "D500"), 23.5),
        ):
            if any(token in m for token in pat):
                return sw
        return None

    @staticmethod
    def compute_optical_scale(image_long_px: int, sensor_width_mm: float,
                              focal_length_mm: float, working_distance_mm: float) -> dict:
        if image_long_px <= 0:
            raise WorkflowError("Image pixel dimensions unavailable for scale measurement", 422)
        if sensor_width_mm <= 0 or focal_length_mm <= 0 or working_distance_mm <= focal_length_mm:
            raise WorkflowError("Working distance must exceed focal length (both > 0 mm)", 422)
        fov_long_mm = sensor_width_mm * ((working_distance_mm - focal_length_mm) / focal_length_mm)
        px_per_mm = image_long_px / fov_long_mm
        ppi = round(px_per_mm * 25.4, 2)
        if not 10.0 <= ppi <= 4800.0:
            raise WorkflowError(f"Measured scale {ppi:.1f} PPI is outside archival bounds (10–4800)", 422)
        return {"ppi": ppi, "px_per_mm": round(px_per_mm, 4), "fov_long_mm": round(fov_long_mm, 2)}

    def read_leaf_optics(self, identifier: str, leaf_number: int) -> dict:
        """Inspect JPEG EXIF + station camera config to estimate artifact physical scale."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._capture_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No image for that leaf", 404)
        cam_cfg = self.s.cameras.get(leaf["side"]) or self.s.cameras["left"]
        exif_model = ""
        exif_focal = None
        exif_sensor = None
        with Image.open(src) as im:
            raw_w, raw_h = im.size
            exif = im.getexif()
            sub = exif.get_ifd(0x8769) if hasattr(exif, "get_ifd") else {}
            make = str(exif.get(271) or "").strip()
            model = str(exif.get(272) or "").strip()
            exif_model = " ".join(p for p in (make, model) if p and p not in (model if p == make else ""))
            exif_focal = self._exif_float(sub.get(37386) or exif.get(37386))
            focal_35 = self._exif_float(sub.get(41989) or exif.get(41989))
            fp_x = self._exif_float(sub.get(41486) or exif.get(41486))
            fp_unit = sub.get(41488) or exif.get(41488)
            exif_sensor = self._infer_sensor_width_mm(
                model, max(raw_w, raw_h), fp_x, int(fp_unit) if fp_unit else None, exif_focal, focal_35
            )
        uw, uh = self._upright_dims(src, leaf["rotate_degree"])
        sensor_mm = exif_sensor or float(cam_cfg.sensor_width_mm)
        focal_mm = exif_focal or float(cam_cfg.focal_length_mm)
        dist_mm = float(cam_cfg.working_distance_mm)
        est = self.compute_optical_scale(max(uw, uh), sensor_mm, focal_mm, dist_mm)
        return {
            "leaf_number": leaf_number,
            "role": leaf["side"],
            "width": uw,
            "height": uh,
            "exif_model": exif_model,
            "exif_focal_length_mm": round(exif_focal, 2) if exif_focal else None,
            "exif_sensor_width_mm": exif_sensor,
            "camera_sensor_width_mm": float(cam_cfg.sensor_width_mm),
            "camera_focal_length_mm": float(cam_cfg.focal_length_mm),
            "camera_working_distance_mm": dist_mm,
            "sensor_width_mm": sensor_mm,
            "focal_length_mm": round(focal_mm, 2),
            "working_distance_mm": dist_mm,
            "estimated": est,
        }

    def calibrate_scale(self, identifier: str, payload: dict, actor: dict | None = None) -> dict:
        """Measure or adjust physical artifact scale (px/mm & PPI) on a book."""
        item = self._item(identifier)
        mode = str(payload.get("mode") or "").strip().lower()
        unit = payload.get("scale_unit")
        if unit is not None:
            unit = str(unit).strip().lower()
            if unit not in ("cm", "in"):
                raise WorkflowError("scale_unit must be 'cm' or 'in'", 422)

        measured_ppi: float | None = None
        source = item.get("scale_source") or "ppi"
        measurement: dict = {}

        if mode == "camera":
            role = str(payload.get("role") or "left")
            if role not in self.s.cameras:
                raise WorkflowError(f"Unknown camera role: {role}", 422)
            cam_cfg = self.s.cameras[role]
            sensor_mm = float(payload.get("sensor_width_mm") or cam_cfg.sensor_width_mm)
            focal_mm = float(payload.get("focal_length_mm") or cam_cfg.focal_length_mm)
            dist_mm = float(payload.get("working_distance_mm") or cam_cfg.working_distance_mm)
            long_px = int(payload.get("image_long_px") or 0)
            if long_px <= 0:
                leaf_num = payload.get("leaf_number")
                leaves = self.store.list_leaves(item["id"])
                pick = next((l for l in leaves if l["leaf_number"] == leaf_num), None) or (leaves[0] if leaves else None)
                if pick:
                    cap = self._capture_path(identifier, pick["leaf_number"])
                    if cap.exists():
                        with Image.open(cap) as im:
                            long_px = max(im.size)
            if long_px <= 0:
                long_px = max(int(v) for v in self.s.sim_size)
            measurement = self.compute_optical_scale(long_px, sensor_mm, focal_mm, dist_mm)
            measured_ppi = measurement["ppi"]
            source = "camera"
            if payload.get("save_to_camera") and (not actor or actor.get("role") == "admin"):
                try:
                    self.update_station({"cameras": {role: {
                        "sensor_width_mm": sensor_mm,
                        "focal_length_mm": focal_mm,
                        "working_distance_mm": dist_mm,
                    }}})
                except WorkflowError:
                    pass
        elif mode == "reference":
            px_dist = float(payload.get("pixel_distance") or 0)
            real_mm = float(payload.get("real_mm") or 0)
            if real_mm <= 0 and payload.get("real_length") is not None:
                len_val = float(payload.get("real_length") or 0)
                lu = str(payload.get("length_unit") or "mm").strip().lower()
                mult = {"mm": 1.0, "cm": 10.0, "in": 25.4}.get(lu)
                if not mult:
                    raise WorkflowError("length_unit must be mm, cm, or in", 422)
                real_mm = len_val * mult
            if px_dist <= 0 or real_mm <= 0:
                raise WorkflowError("pixel_distance and real_mm must both be positive", 422)
            px_per_mm = px_dist / real_mm
            measured_ppi = round(px_per_mm * 25.4, 2)
            if not 10.0 <= measured_ppi <= 4800.0:
                raise WorkflowError(f"Measured scale {measured_ppi:.1f} PPI is outside archival bounds (10–4800)", 422)
            source = "card"
            measurement = {"ppi": measured_ppi, "px_per_mm": round(px_per_mm, 4)}
        elif mode == "book_size":
            size_unit = str(payload.get("size_unit") or "mm").strip().lower()
            mult = {"mm": 1.0, "cm": 10.0, "in": 25.4}.get(size_unit)
            if not mult:
                raise WorkflowError("size_unit must be mm, cm, or in", 422)
            bw = float(payload.get("width_mm") or (float(payload.get("width") or 0) * mult))
            bh = float(payload.get("height_mm") or (float(payload.get("height") or 0) * mult))
            if not (10.0 <= bw <= 2000.0 and 10.0 <= bh <= 2000.0):
                raise WorkflowError("Book dimensions must be between 10 and 2000 mm", 422)
            leaves = self.store.list_leaves(item["id"])
            leaf_num = payload.get("leaf_number")
            pick = next((l for l in leaves if l["leaf_number"] == leaf_num), None)
            if pick is None:
                cropped_normal = [
                    l for l in leaves
                    if l["page_type"] != "Color Card"
                    and (self.item_dir(identifier) / "originals" / f"{l['leaf_number']:04d}.jpg").exists()
                ]
                pick = (cropped_normal[-1] if cropped_normal
                        else next((l for l in reversed(leaves) if l["page_type"] != "Color Card"), None)
                        or (leaves[-1] if leaves else None))
            if not pick:
                raise WorkflowError("Shoot at least one page before calibrating from book dimensions", 422)
            cap = self._capture_path(identifier, pick["leaf_number"])
            if not cap.exists():
                raise WorkflowError(f"No capture image for leaf {pick['leaf_number']}", 404)
            cv2 = processor.cv2
            img = cv2.imread(str(cap))
            if img is None:
                raise WorkflowError("Could not read leaf image", 500)
            rot = int(pick["rotate_degree"]) % 360
            fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
            work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
            ih, iw = work.shape[:2]
            already_cropped = (self.item_dir(identifier) / "originals" / f"{pick['leaf_number']:04d}.jpg").exists()
            box = None
            if not already_cropped:
                lg = self.s.laser_guide or {}
                if lg.get("enabled") and lg.get("auto_crop"):
                    box = self._detect_laser_box(work, color=lg.get("color", "red"))
                if box is None:
                    box = self._detect_crop(work)
            pw, ph = (float(box[2] - box[0]), float(box[3] - box[1])) if box is not None else (float(iw), float(ih))
            short_px, long_px = min(pw, ph), max(pw, ph)
            short_mm, long_mm = min(bw, bh), max(bw, bh)
            px_per_mm = ((short_px / short_mm) + (long_px / long_mm)) / 2.0
            measured_ppi = round(px_per_mm * 25.4, 2)
            if not 10.0 <= measured_ppi <= 4800.0:
                raise WorkflowError(f"Measured scale {measured_ppi:.1f} PPI is outside archival bounds (10–4800)", 422)
            source = "reference"
            self.store.set_book_size(item["id"], round(bw, 1), round(bh, 1), source="manual")
            measurement = {
                "ppi": measured_ppi,
                "px_per_mm": round(px_per_mm, 4),
                "leaf_number": pick["leaf_number"],
                "page_px": [int(round(pw)), int(round(ph))],
            }
        elif mode == "manual":
            if payload.get("scale_ppi") is not None:
                val = float(payload["scale_ppi"])
                if not 10.0 <= val <= 4800.0:
                    raise WorkflowError("scale_ppi must be between 10 and 4800", 422)
                measured_ppi = round(val, 2)
                source = "manual"
                measurement = {"ppi": measured_ppi, "px_per_mm": round(measured_ppi / 25.4, 4)}
        elif mode == "unit":
            if unit is None:
                raise WorkflowError("scale_unit is required for mode='unit'", 422)
        elif mode == "orientation":
            pass
        elif mode == "reset":
            measured_ppi = 0.0
            source = "ppi"
        else:
            raise WorkflowError(f"Unknown calibration mode: {mode}", 422)

        rot_updates: dict[str, int] = {}
        for r in ROLES:
            key = f"rot_{r}"
            if payload.get(key) is not None:
                deg = int(payload[key])
                if deg not in ROTATIONS:
                    raise WorkflowError(f"Rotation for {r} must be one of {ROTATIONS}", 422)
                rot_updates[key] = deg
        if mode == "orientation" and not rot_updates:
            raise WorkflowError("Provide at least one camera orientation (rot_left, rot_right, rot_insert)", 422)

        if rot_updates:
            self.store.set_book_rotations(item["id"], **rot_updates)
            if payload.get("apply_to_existing", True) and item["state"] in LEAF_EDITABLE:
                folder = self.item_dir(identifier)
                shutil.rmtree(folder / "upright", ignore_errors=True)
                for leaf in self.store.list_leaves(item["id"]):
                    rk = f"rot_{leaf['side']}"
                    if rk in rot_updates and leaf["rotate_degree"] != rot_updates[rk]:
                        deg = rot_updates[rk]
                        n = leaf["leaf_number"]
                        self._write_thumbs(identifier, n, deg)
                        cap = self._capture_path(identifier, n)
                        uw, uh = self._upright_dims(cap, deg) if cap.exists() else (leaf.get("width", 0), leaf.get("height", 0))
                        self.store.update_leaf(item["id"], n, rotate_degree=deg, width=uw, height=uh)
            if payload.get("save_to_camera") and (not actor or actor.get("role") == "admin"):
                cam_rot_patch = {r: {"rotation": rot_updates[f"rot_{r}"]} for r in ROLES if f"rot_{r}" in rot_updates}
                if cam_rot_patch:
                    try:
                        self.update_station({"cameras": cam_rot_patch})
                    except WorkflowError:
                        pass

        self.store.set_scale(item["id"], scale_ppi=measured_ppi, scale_unit=unit, scale_source=source)
        if payload.get("apply_to_book_ppi") and measured_ppi and measured_ppi > 0:
            if item["state"] not in REVIEWING:
                raise WorkflowError("Book PPI is locked once packaged; reopen the book to update book PPI.")
            book_ppi = max(72, min(1200, int(round(measured_ppi))))
            self.store.update_item(item["id"], ppi=book_ppi)
        if mode != "unit":
            if mode == "book_size":
                bsize = self.format_book_size(
                    float(self._item(identifier).get("book_width_mm") or 0),
                    float(self._item(identifier).get("book_height_mm") or 0),
                    "manual",
                )
                self._event(item, f"book_size_recorded ({bsize['label']})" if bsize else "scale_book_size", actor)
            else:
                self._event(item, f"scale_{mode}", actor)
        if mode in ("camera", "reference", "manual") and item.get("book_size_source") != "manual":
            try:
                self.detect_book_size(identifier, _silent=True, actor=actor)
            except WorkflowError:
                pass
        updated = self.get_item(identifier)
        if payload.get("save_to_station"):
            prof = "folio" if self._item_scan_mode(updated) == "folio" else "book"
            entry = dict((self.s.calibration or {}).get(prof) or {})
            entry.update({
                "scale_ppi": float(updated.get("scale_ppi") or 0),
                "scale_unit": updated.get("scale_unit") or "cm",
                "scale_source": updated.get("scale_source") or "ppi",
                "rot_left": updated["effective_rotations"]["left"],
                "rot_right": updated["effective_rotations"]["right"],
                "rot_insert": updated["effective_rotations"]["insert"],
                "calibrated_at": round(time.time(), 2),
            })
            cal_patch = {**(self.s.calibration or {}), prof: entry}
            cam_patch = {
                r: {"rotation": entry[f"rot_{r}"]}
                for r in (("insert",) if prof == "folio" else ROLES)
            }
            self.s.apply({"calibration": cal_patch, "cameras": cam_patch}, central=True)
            self.s.save()
        return {"item": updated, "measurement": measurement, "calibration": self.s.calibration}

    def calibrate_station(self, payload: dict, actor: dict | None = None) -> dict:
        """Calibrate the station rig once for 'book' or 'folio' scanning setup (applied to all future books)."""
        scan_mode = str(payload.get("scan_mode") or self.s.scan_mode).strip()
        if scan_mode not in SCAN_MODES:
            raise WorkflowError(f"scan_mode must be one of {SCAN_MODES}", 422)
        prof = "folio" if scan_mode == "folio" else "book"
        mode = str(payload.get("mode") or "orientation").strip().lower()
        cal_all = dict(self.s.calibration or {})
        if mode == "reset":
            cal_all.pop(prof, None)
            self.s.apply({"calibration": cal_all}, central=True)
            self.s.save()
            return {"calibration": self.s.calibration, "profile": prof, "measurement": {}}

        entry = dict(cal_all.get(prof) or {})
        measurement: dict = {}
        cam_patch: dict = {}
        if mode == "camera":
            role = str(payload.get("role") or ("insert" if prof == "folio" else "left"))
            if role not in ROLES:
                raise WorkflowError(f"Unknown camera role: {role}", 422)
            cam_cfg = self.s.cameras[role]
            sensor_mm = float(payload.get("sensor_width_mm") or cam_cfg.sensor_width_mm)
            focal_mm = float(payload.get("focal_length_mm") or cam_cfg.focal_length_mm)
            dist_mm = float(payload.get("working_distance_mm") or cam_cfg.working_distance_mm)
            long_px = int(payload.get("image_long_px") or max(int(v) for v in self.s.sim_size))
            measurement = self.compute_optical_scale(long_px, sensor_mm, focal_mm, dist_mm)
            entry["scale_ppi"] = measurement["ppi"]
            entry["scale_source"] = "camera"
            cam_patch[role] = {
                "sensor_width_mm": sensor_mm,
                "focal_length_mm": focal_mm,
                "working_distance_mm": dist_mm,
            }
        elif mode == "manual":
            if payload.get("scale_ppi") is not None:
                val = float(payload["scale_ppi"])
                if not 10.0 <= val <= 4800.0:
                    raise WorkflowError("scale_ppi must be between 10 and 4800", 422)
                entry["scale_ppi"] = round(val, 2)
                entry["scale_source"] = "manual"
                measurement = {"ppi": entry["scale_ppi"], "px_per_mm": round(val / 25.4, 4)}
        elif mode != "orientation":
            raise WorkflowError(f"Unknown station calibration mode: {mode}", 422)

        unit = payload.get("scale_unit")
        if unit is not None:
            unit = str(unit).strip().lower()
            if unit not in ("cm", "in"):
                raise WorkflowError("scale_unit must be 'cm' or 'in'", 422)
            entry["scale_unit"] = unit

        for r in ROLES:
            rk = f"rot_{r}"
            if payload.get(rk) is not None:
                deg = int(payload[rk])
                if deg not in ROTATIONS:
                    raise WorkflowError(f"Rotation for {r} must be one of {ROTATIONS}", 422)
                entry[rk] = deg
                if prof != "folio" or r == "insert":
                    cam_patch.setdefault(r, {})["rotation"] = deg
        entry["calibrated_at"] = round(time.time(), 2)
        cal_all[prof] = entry
        patch: dict = {"calibration": cal_all}
        if cam_patch:
            patch["cameras"] = cam_patch
        self.s.apply(patch, central=True)
        self.s.save()
        return {"calibration": self.s.calibration, "profile": prof, "measurement": measurement}

    def optimize_book_cameras(self, identifier: str, *, apply: bool = False,
                              roles: list[str] | None = None,
                              overrides: dict | None = None,
                              sync_to_left: bool = False,
                              actor: dict | None = None) -> dict:
        """Analyze and optionally apply archival camera settings during book calibration."""
        from .diagnostics import optimize_camera_settings
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        active_roles = roles or list(self.s.active_roles(self._item_scan_mode(item)))
        res = optimize_camera_settings(
            self, roles=active_roles, overrides=overrides,
            apply=apply, sync_to_left=sync_to_left, leaves=leaves,
        )
        if apply and res.get("changes"):
            self._event(item, "cameras_optimized", actor)
        return res

    def _maybe_auto_size(self, identifier: str, *, actor: dict | None = None, _wait_proc: bool = True) -> None:
        """Auto-detect physical book dimensions from captured pages unless manually overridden."""
        try:
            cur = self._item(identifier)
            if cur.get("book_size_source") == "manual":
                return
            self.detect_book_size(identifier, _silent=True, min_mm=50.0, actor=actor, _wait_proc=_wait_proc)
        except Exception:
            pass

    def detect_book_size(self, identifier: str, *, width_mm: float | None = None,
                         height_mm: float | None = None, _silent: bool = False,
                         min_mm: float = 0.0, actor: dict | None = None, _wait_proc: bool = True) -> dict:
        """Detect physical book dimensions (mm / cm / in) using calibrated PPI and page edges, or save manual override."""
        item = self._item(identifier)
        if width_mm is not None or height_mm is not None:
            bw, bh = float(width_mm or 0), float(height_mm or 0)
            if not (10.0 <= bw <= 2000.0 and 10.0 <= bh <= 2000.0):
                raise WorkflowError("Book dimensions must be between 10 and 2000 mm", 422)
            self.store.set_book_size(item["id"], round(bw, 1), round(bh, 1), source="manual")
            updated = self.get_item(identifier)
            bs = updated.get("book_size")
            self._event(item, f"book_size_recorded ({bs['label']})" if bs else "book_size_recorded", actor)
            return {"item": updated, "size": updated["book_size"]}

        leaves = self.store.list_leaves(item["id"])
        candidates = [l for l in leaves if l["page_type"] == "Normal"] or [
            l for l in leaves if l["page_type"] != "Color Card"
        ]
        if not candidates:
            raise WorkflowError("Capture at least one page before detecting book size", 422)
        if _wait_proc:
            self._wait_processing(identifier)

        eff_ppi = float(item.get("scale_ppi") or 0) or float(item.get("ppi") or self.s.ppi)
        px_per_mm = eff_ppi / 25.4
        step = max(1, len(candidates) // 8)
        sample = candidates[::step][:8]
        cv2 = processor.cv2
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        lg = self.s.laser_guide or {}
        lc = self._decode_json_field(item.get("laser_crops"), {})
        if not isinstance(lc, dict):
            lc = {}
        ws_mm: list[float] = []
        hs_mm: list[float] = []

        for leaf in sample:
            n = leaf["leaf_number"]
            side = leaf.get("side") or ""
            rot = leaf["rotate_degree"] % 360
            cap = self._capture_path(identifier, n)
            raw_p = self._raw_path(identifier, n)
            already_cropped = (self.item_dir(identifier) / "originals" / f"{n:04d}.jpg").exists()
            box_norm = (
                lc.get(side)
                if lc.get("locked") and isinstance(lc.get(side), list) and len(lc.get(side)) == 4
                else None
            )

            pw = ph = 0.0
            if box_norm is not None:
                rw, rh = int(leaf.get("raw_width") or 0), int(leaf.get("raw_height") or 0)
                if (rw <= 0 or rh <= 0) and not already_cropped:
                    rw, rh = int(leaf.get("width") or 0), int(leaf.get("height") or 0)
                if rw <= 0 or rh <= 0:
                    dim_p = raw_p if raw_p.exists() else (cap if (not already_cropped and cap.exists()) else None)
                    if dim_p is not None:
                        rw, rh = self._upright_dims(dim_p, rot)
                if rw > 0 and rh > 0:
                    pw = float(rw) * float(box_norm[2] - box_norm[0])
                    ph = float(rh) * float(box_norm[3] - box_norm[1])

            if (pw <= 0 or ph <= 0) and already_cropped:
                cw, ch = int(leaf.get("width") or 0), int(leaf.get("height") or 0)
                if (cw <= 0 or ch <= 0) and cap.exists():
                    cw, ch = self._upright_dims(cap, rot)
                if cw > 0 and ch > 0:
                    pw, ph = float(cw), float(ch)

            if pw <= 0 or ph <= 0:
                if not cap.exists():
                    continue
                img = cv2.imread(str(cap))
                if img is None:
                    continue
                work = cv2.rotate(img, fwd[rot]) if rot in fwd else img
                h, w = work.shape[:2]
                box = None
                if not already_cropped:
                    if lg.get("enabled") and lg.get("auto_crop"):
                        box = self._detect_laser_box(work, color=lg.get("color", "red"))
                    if box is None:
                        box = self._detect_crop(work)
                if box is not None:
                    pw, ph = float(box[2] - box[0]), float(box[3] - box[1])
                else:
                    pw, ph = float(w), float(h)

            if pw > 0 and ph > 0:
                ws_mm.append(pw / px_per_mm)
                hs_mm.append(ph / px_per_mm)

        if not ws_mm or not hs_mm:
            raise WorkflowError("Could not read page images to detect book size", 422)

        med_w = round(float(statistics.median(ws_mm)), 1)
        med_h = round(float(statistics.median(hs_mm)), 1)
        if min_mm > 0 and (med_w < min_mm or med_h < min_mm):
            return {"item": item, "size": None}
        src_kind = "calibrated" if float(item.get("scale_ppi") or 0) > 0 else "ppi"
        self.store.set_book_size(item["id"], med_w, med_h, source=src_kind)
        updated = self.get_item(identifier)
        if not _silent:
            bs = updated.get("book_size")
            self._event(item, f"book_size_detected ({bs['label']})" if bs else "book_size_detected", actor)
        return {"item": updated, "size": updated["book_size"]}

    # ---- finish and QC ---------------------------------------------------
    def qc(self, identifier: str, *, leaves: list[dict] | None = None) -> dict:
        item = self._item(identifier)
        if leaves is None:
            leaves = self.store.list_leaves(item["id"])
        errors, warnings = [], []
        mode = self._item_scan_mode(item)
        spreads = [l for l in leaves if l["side"] in SPREAD_SIDES]
        if mode == "folio":
            if len(leaves) < 2:
                errors.append("Capture at least two leaves (Color Card and folio)")
            if [l["leaf_number"] for l in leaves] != list(range(len(leaves))):
                errors.append("Leaf numbers have gaps")
            if leaves and leaves[0]["page_type"] != "Color Card":
                errors.append("Leaf 0 must be a Color Card")
            if len(leaves) >= 2 and leaves[-1]["page_type"] != "Color Card":
                errors.append("The last leaf needs a Color Card")
            ends = {0, leaves[-1]["leaf_number"]} if leaves else {0}
        else:
            if len(spreads) < 4:
                errors.append("Capture at least two spreads")
            if [l["leaf_number"] for l in leaves] != list(range(len(leaves))):
                errors.append("Leaf numbers have gaps")
            if leaves and (leaves[0]["side"] != "left" or leaves[0]["page_type"] != "Color Card"):
                errors.append("Leaf 0 on the left side must be a Color Card to start a book")
            if len(leaves) > 1 and leaves[1]["side"] != "right":
                errors.append("Leaf 1 must be on the right side (Cover)")
            elif len(leaves) > 1 and leaves[1]["page_type"] != "Cover":
                errors.append("Leaf 1 on the right side must be typed Cover")
            if len(spreads) >= 4 and not any(l["page_type"] == "Color Card" for l in spreads[-2:]):
                errors.append("The last spread needs a Color Card")
            ends = {0} | {l["leaf_number"] for l in spreads[-2:]}  # where color cards belong
        middle_cards = [l["leaf_number"] for l in leaves if l["page_type"] == "Color Card" and l["leaf_number"] not in ends]
        if middle_cards:
            warnings.append("Color Card in the middle of the book at leaf " + ", ".join(map(str, middle_cards))
                            + " (after reopening, retype the old closing spread)")
        if self.s.blur_threshold > 0:
            blurry = [l["leaf_number"] for l in leaves
                      if 0 <= l.get("blur_score", -1) < self.s.blur_threshold]
            if blurry:
                warnings.append("Blurry image on leaf " + ", ".join(map(str, blurry))
                                + f" (sharpness below {int(self.s.blur_threshold)}; check sharpness and retake)")

        qa_by_leaf: dict[str, list[dict]] = {}
        qa_warn_codes = ("blank_frame", "underexposed", "overexposed", "uneven_lighting",
                         "glare_hotspot", "lamp_imbalance", "skewed", "manual")
        qa_warn_count = 0
        for leaf in leaves:
            notes = self._decode_json_field(leaf.get("qa_notes"), [])
            if notes:
                qa_by_leaf[str(leaf["leaf_number"])] = notes
            for n in notes:
                if n.get("code") == "missing_color_card" and leaf["page_type"] == "Color Card":
                    qa_warn_count += 1
                    is_sim = str(leaf.get("camera_file") or "").startswith("SIM")
                    if (not is_sim) or leaf["leaf_number"] == 0:
                        errors.append(f"Leaf {leaf['leaf_number']} ({leaf['side']}): {n.get('note')}")
                    else:
                        warnings.append(f"Leaf {leaf['leaf_number']}: {n.get('note')}")
                elif n.get("severity") in ("warn", "error") and n.get("code") in qa_warn_codes:
                    qa_warn_count += 1
                    if n.get("code") != "blurry":
                        warnings.append(f"Leaf {leaf['leaf_number']}: {n.get('note')}")

        if self.s.require_same_camera_config and mode != "folio":
            from .diagnostics import check_camera_parity
            parity = check_camera_parity(self)
            warnings.extend(parity.get("mismatches", []))
            left_spread = [l for l in leaves if l["side"] == "left"]
            right_spread = [l for l in leaves if l["side"] == "right"]
            if left_spread and right_spread:
                ll_leaf, rl_leaf = left_spread[-1], right_spread[-1]
                lw, lh = int(ll_leaf.get("raw_width") or 0), int(ll_leaf.get("raw_height") or 0)
                rw, rh = int(rl_leaf.get("raw_width") or 0), int(rl_leaf.get("raw_height") or 0)
                if lw > 0 and lh > 0 and rw > 0 and rh > 0:
                    ls, rs = (lw, lh), (rw, rh)
                else:
                    ln, rn = ll_leaf["leaf_number"], rl_leaf["leaf_number"]
                    lp = self._raw_path(identifier, ln) if self._raw_path(identifier, ln).exists() else self._capture_path(identifier, ln)
                    rp = self._raw_path(identifier, rn) if self._raw_path(identifier, rn).exists() else self._capture_path(identifier, rn)
                    ls = rs = None
                    if lp.exists() and rp.exists():
                        with Image.open(lp) as li, Image.open(rp) as ri:
                            ls, rs = li.size, ri.size
                if ls and rs and ls != rs and (ls[1], ls[0]) != rs:
                    warnings.append(f"Left ({ls[0]}×{ls[1]}) and Right ({rs[0]}×{rs[1]}) camera image sizes differ")
                ll, rl = left_spread[-1].get("mean_luma", -1), right_spread[-1].get("mean_luma", -1)
                if ll >= 0 and rl >= 0 and abs(ll - rl) >= 45.0:
                    warnings.append(f"Exposure differs between Left ({ll:.0f}) and Right ({rl:.0f}) pages — check lamps")
        if any(l["page_type"] == "Technical" for l in leaves) and not str(item.get("rights_status") or "").strip():
            warnings.append("Technical page captured — review & choose Copyright / Public Domain / Permission status (or mark Not Sure for noindex & printdisabled)")
        seq = analyze_page_sequence(leaves, item.get("page_progression") or "lr")
        for gap in seq.get("gaps", []):
            warnings.append(gap["message"])
        return {"errors": errors, "warnings": warnings,
                "qa_notes": qa_by_leaf, "qa_flagged_count": qa_warn_count,
                "pagination_check": seq, "alignment": self._alignment_summary(leaves)}

    def finish(self, identifier: str, actor: dict | None = None) -> dict:
        self._require_not_maintenance("finish capture")
        item = self._item(identifier)
        self._require_state(item, ("scribing",), "finish capture")
        self._wait_processing(identifier)
        leaves = self.store.list_leaves(item["id"])
        mode = self._item_scan_mode(item)
        spreads = [l for l in leaves if l["side"] in SPREAD_SIDES]
        if self.s.auto_assert_last:
            if mode == "folio" and len(leaves) >= 2 and leaves[-1]["page_type"] == "Normal":
                self.store.update_leaf(item["id"], leaves[-1]["leaf_number"], page_type="Color Card")
            elif mode != "folio" and len(spreads) >= 4:
                left, right = spreads[-2], spreads[-1]
                if left["page_type"] == "Normal":
                    self.store.update_leaf(item["id"], left["leaf_number"], page_type="Cover")
                if right["page_type"] == "Normal":
                    self.store.update_leaf(item["id"], right["leaf_number"], page_type="Color Card")
        report = self.qc(identifier)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        if float(item.get("scale_ppi") or 0) > 0 and float(item.get("book_width_mm") or 0) <= 0:
            try:
                self.detect_book_size(identifier, _silent=True, actor=actor)
            except WorkflowError:
                pass
        self.store.set_state(item["id"], "ready_for_packaging")
        self._clear_undo(item["id"])
        self._clear_transient_dirs(item["id"], "upright", "retakes")
        self._event(item, "ready_for_packaging", actor)
        self._notify_mantapa(item["id"], immediate=True)
        if self.s.auto_package_on_finish:
            try:
                pkg_res = self.package_async(item["id"], send_to_repub=False, actor=actor)
                report["auto_packaged"] = True
                report["package_job"] = pkg_res.get("package_job")
            except Exception as exc:
                report["auto_packaged"] = False
                report["auto_package_error"] = str(exc)
        return report

    def reopen(self, identifier: str, actor: dict | None = None) -> dict:
        """Back to scribing, to shoot more pages, retake, delete, or edit book details.
        Allows reopening from ready_for_packaging, packaging_completed, locally-queued
        upload_queued (no remote repub_job_id), or an interrupted packaging state.
        Any package/staged copy built earlier is discarded because it no longer matches the book."""
        item = self._item(identifier)
        uid = item["id"]
        ident = item["identifier"]
        if self._is_packaging_active(item):
            raise WorkflowError("Cannot reopen while packaging is queued or running", 409)
        self._require_state(item, REOPENABLE, "reopen")
        if item["state"] == "upload_queued" and item.get("repub_job_id"):
            raise WorkflowError(f"Cannot reopen once submitted to Repub (job {item['repub_job_id']})")
        self._wait_processing(uid)
        shutil.rmtree(self.item_dir(uid) / "package", ignore_errors=True)
        shutil.rmtree(self.root / "items" / ident / "package", ignore_errors=True)
        shutil.rmtree(self.local_books_dir() / ident, ignore_errors=True)
        shutil.rmtree(self.root / "scribe_books" / ident, ignore_errors=True)
        outbox = getattr(self.repub, "outbox", None)
        if outbox:
            shutil.rmtree(Path(outbox) / ident, ignore_errors=True)
        if item.get("repub_state") or item.get("repub_job_id"):
            self.store.set_repub_status(uid, repub_job_id="", repub_state="")
        self._clear_pending_online(item, "repub_upload")
        self._clear_pending_online(item, "repub_corrections")
        self.store.set_archive_sync(
            uid, archive_sync_state="", archive_files_json="{}", archive_verified_at=None,
            archive_backups_count=0, archive_last_error="", raw_pruned_at=None, local_pruned_at=None,
        )
        self.store.set_state(uid, "scribing")
        self._event(item, "capture_resumed", actor)
        for leaf in self.store.list_leaves(uid):  # JP2s were cleaned after packaging
            if not self._jp2_path(uid, leaf["leaf_number"]).exists():
                self._queue_jp2(uid, leaf["leaf_number"])
        return self.get_item(uid)

    # ---- package and queue -----------------------------------------------
    def package(self, identifier: str, actor: dict | None = None) -> dict:
        self._require_not_maintenance("package a book")
        item = self._reconcile_missing_package(
            self._reconcile_interrupted_packaging(self._item(identifier))
        )
        uid = item["id"]
        self._require_state(item, ("ready_for_packaging",), "package")
        self._wait_processing(uid)
        report = self.qc(uid)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        with self._jobs_lock:
            existing = self._pkg_jobs.get(uid) or self._pkg_jobs.get(item["identifier"])
            if existing and existing.get("state") in ("queued", "running"):
                raise WorkflowError("Packaging is already queued or running for this book", 409)
            self._pkg_jobs[uid] = {
                "identifier": item["identifier"],
                "state": "running",
                "phase": "packaging",
                "send_to_repub": False,
                "destination": str(item.get("destination") or "repub").strip().lower() or "repub",
                "queued_at": time.time(),
                "started_at": time.time(),
                "finished_at": None,
                "queue_position": 0,
                "error": "",
                "detail": "Packaging in progress…",
            }
        self.store.set_state(uid, "packaging")
        self._event(item, "packaging_started", actor)
        self._wait_jp2(uid)
        if self.s.generate_pdf_ocr:
            self._wait_ocr(uid)
        leaves_list = self.store.list_leaves(uid)
        try:
            summary = build_package(
                item=item, leaves=leaves_list,
                cset=self.collection_sets[item["collection_set"]], settings=self.s,
                item_dir=self.item_dir(uid), camera=self._camera_model(),
                log=lambda event: self._event(item, event, actor))
            if self.s.generate_pdf_ocr:
                with self._jobs_lock:
                    if uid in self._pkg_jobs:
                        self._pkg_jobs[uid].update({"phase": "ocr_pdf", "detail": "Building Searchable PDF & OCR…"})
                from .ocr_pdf import assemble_book_ocr_pdf
                ocr_summary = assemble_book_ocr_pdf(
                    identifier=item["identifier"],
                    item=item,
                    leaves=leaves_list,
                    item_dir=self.item_dir(uid),
                    dest_dirs=[self.item_dir(uid) / "package"],
                    lang=self.s.ocr_language or "eng",
                    workers=self.s.worker_count(),
                    qr_enabled=bool(self.s.pdf_identifier_qr),
                    qr_url_prefix=str(self.s.pdf_qr_url_prefix or ""),
                )
                summary["ocr_pdf"] = ocr_summary
        except Exception as exc:
            self.store.set_state(uid, "ready_for_packaging")
            self._event(item, "packaging_failed", actor)
            with self._jobs_lock:
                if uid in self._pkg_jobs:
                    self._pkg_jobs[uid].update({
                        "state": "error", "phase": "error", "finished_at": time.time(),
                        "error": str(exc), "detail": f"Packaging failed: {exc}",
                    })
            raise
        self._event(item, "packaging_completed", actor)
        self.store.set_state(uid, "packaging_completed")
        self._clear_undo(uid)
        self._clear_transient_dirs(uid, "upright", "retakes")
        self._notify_mantapa(uid, immediate=True)
        if self.s.archive_sync_enabled and self.portal.enrolled:
            self.store.set_archive_sync(
                uid, archive_sync_state="pending", archive_last_error="",
                archive_verified_at=None, archive_backups_count=0, raw_pruned_at=None, local_pruned_at=None,
            )
            self.archive_sync.wake()
        else:
            self.store.set_archive_sync(
                uid, archive_sync_state="", archive_last_error="",
                archive_verified_at=None, archive_backups_count=0, raw_pruned_at=None, local_pruned_at=None,
            )
        with self._jobs_lock:
            if uid in self._pkg_jobs:
                self._pkg_jobs[uid].update({
                    "state": "done", "phase": "done", "finished_at": time.time(),
                    "summary": summary, "detail": f"Packaged {summary['zip_files']} files in {summary['seconds']} s",
                })
        return summary

    def _effective_pipeline_concurrency(self) -> int:
        val = self._pkg_concurrency_override if self._pkg_concurrency_override is not None else getattr(self.s, "archive_pipeline_concurrency", 1)
        return max(1, min(10, int(val or 1)))

    def package_async(
        self,
        identifier: str,
        *,
        send_to_repub: bool = False,
        destination: str | None = None,
        sync_to_server: bool | None = None,
        actor: dict | None = None,
    ) -> dict:
        """Enqueue packaging -> server sync -> verified cleanup (1 book at a time by default; admin-configurable concurrency)."""
        self._require_not_maintenance("package a book")
        item = self._reconcile_missing_package(
            self._reconcile_interrupted_packaging(self._item(identifier))
        )
        uid = item["id"]
        already_job = None
        with self._jobs_lock:
            existing = self._pkg_jobs.get(uid) or self._pkg_jobs.get(identifier)
            if existing and existing.get("state") in ("queued", "running"):
                already_job = dict(existing)
        if already_job is not None:
            return {"queued": True, "already_running": True, "package_job": already_job, "item": self.get_item(uid)}
        self._require_state(item, ("ready_for_packaging",), "package")
        self._wait_processing(uid)
        if destination not in (None, ""):
            dest = self._check_book_fields({"destination": destination})["destination"]
            if dest != (item.get("destination") or "repub"):
                self.store.update_item(uid, destination=dest)
                item = self._item(uid)
        dest_eff = str(item.get("destination") or "repub").strip().lower() or "repub"
        report = self.qc(uid)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        do_server_sync = bool(self.s.archive_sync_enabled and self.portal.enrolled) if sync_to_server is None else bool(sync_to_server)
        now = time.time()
        with self._jobs_lock:
            existing = self._pkg_jobs.get(uid) or self._pkg_jobs.get(identifier)
            if existing and existing.get("state") in ("queued", "running"):
                already_job = dict(existing)
            else:
                job = {
                    "identifier": item["identifier"],
                    "state": "queued",
                    "phase": "queued",
                    "send_to_repub": bool(send_to_repub),
                    "destination": dest_eff,
                    "queued_at": now,
                    "started_at": None,
                    "finished_at": None,
                    "error": "",
                    "detail": "Queued for sequential packaging & sync…",
                }
                self._pkg_jobs[uid] = job
                self._renumber_pkg_queue_locked()
                snap_job = dict(job)
        if already_job is not None:
            return {"queued": True, "already_running": True, "package_job": already_job, "item": self.get_item(uid)}

        def _worker() -> None:
            acquired = False
            try:
                with self._pkg_cond:
                    while not self._pkg_closing and self._pkg_active >= self._effective_pipeline_concurrency():
                        self._pkg_cond.wait(timeout=0.5)
                    if self._pkg_closing:
                        self._pkg_jobs.pop(uid, None)
                        self._renumber_pkg_queue_locked()
                        return
                    self._pkg_active += 1
                    acquired = True

                cur = self._item(uid)
                if cur.get("state") != "ready_for_packaging":
                    with self._jobs_lock:
                        self._pkg_jobs.pop(uid, None)
                        self._renumber_pkg_queue_locked()
                    return
                with self._jobs_lock:
                    self._pkg_jobs[uid].update({
                        "state": "running",
                        "phase": "packaging",
                        "started_at": time.time(),
                        "queue_position": 0,
                        "detail": "Packaging in background…",
                    })
                    self._renumber_pkg_queue_locked()
                self.store.set_state(uid, "packaging")
                self._event(cur, "packaging_started", actor)
                self._notify_mantapa(uid, immediate=True)
                cur = self._item(uid)
                cur_ident = cur["identifier"]
                self._wait_jp2(uid)
                if self.s.generate_pdf_ocr:
                    self._wait_ocr(uid)
                leaves_list = self.store.list_leaves(uid)
                active_scribing = any(
                    it["id"] != uid and it.get("state") == "scribing"
                    for it in self.store.list_items()
                )
                pkg_workers = max(1, min(2, self.s.worker_count() // 2)) if (active_scribing or self.is_capturing()) else None
                summary = build_package(
                    item=cur, leaves=leaves_list,
                    cset=self.collection_sets[cur["collection_set"]], settings=self.s,
                    item_dir=self.item_dir(uid), camera=self._camera_model(),
                    log=lambda event: self._event(cur, event, actor),
                    max_workers=pkg_workers,
                    yield_fn=self._bg_yield_if_capturing,
                )
                if self.s.generate_pdf_ocr:
                    with self._jobs_lock:
                        self._pkg_jobs[uid]["phase"] = "ocr_pdf"
                        self._pkg_jobs[uid]["detail"] = "Building Searchable PDF & OCR…"
                    from .ocr_pdf import assemble_book_ocr_pdf
                    summary["ocr_pdf"] = assemble_book_ocr_pdf(
                        identifier=cur_ident, item=cur, leaves=leaves_list,
                        item_dir=self.item_dir(uid),
                        dest_dirs=[self.item_dir(uid) / "package"],
                        lang=self.s.ocr_language or "eng", workers=self.s.worker_count(),
                        qr_enabled=bool(self.s.pdf_identifier_qr), qr_url_prefix=str(self.s.pdf_qr_url_prefix or ""),
                    )
                self._event(cur, "packaging_completed", actor)
                self.store.set_state(uid, "packaging_completed")
                self._clear_undo(uid)
                self._clear_transient_dirs(uid, "upright", "retakes")
                if self.s.archive_sync_enabled and self.portal.enrolled:
                    self.store.set_archive_sync(
                        uid, archive_sync_state="pending", archive_last_error="",
                        archive_verified_at=None, archive_backups_count=0, raw_pruned_at=None, local_pruned_at=None,
                    )
                else:
                    self.store.set_archive_sync(
                        uid, archive_sync_state="", archive_last_error="",
                        archive_verified_at=None, archive_backups_count=0, raw_pruned_at=None, local_pruned_at=None,
                    )
                upload_res = None
                if send_to_repub:
                    with self._jobs_lock:
                        self._pkg_jobs[uid]["phase"] = "pushing"
                        self._pkg_jobs[uid]["detail"] = (
                            "Staging package for Internet Archive…" if dest_eff == "ia"
                            else "Sending to Repub / staging locally…"
                        )
                    upload_res = self.queue_upload(cur_ident, actor, _from_package_worker=True)
                else:
                    self._notify_mantapa(uid, immediate=True)

                sync_res = None
                sync_note = ""
                if do_server_sync and self.s.archive_sync_enabled and self.portal.enrolled and not self._pkg_closing:
                    with self._jobs_lock:
                        self._pkg_jobs[uid]["phase"] = "syncing"
                        self._pkg_jobs[uid]["detail"] = "Syncing to Portal & verifying SHA-256…"
                    try:
                        sync_res = self.archive_sync.sync_item(uid)
                        pr_info = sync_res.get("auto_pruned") or {}
                        if pr_info.get("deleted_files"):
                            sync_note = f"Synced to Portal & pruned {pr_info['deleted_files']} local file(s) ({pr_info.get('mode')})"
                        elif sync_res.get("state") == "verified":
                            sync_note = "Packaged & verified on Portal ✓"
                    except Exception as sync_exc:
                        sync_note = f"Packaged (Portal sync deferred: {sync_exc})"

                detail_msg = (
                    sync_note
                    or (upload_res.get("detail") if isinstance(upload_res, dict) and upload_res.get("detail") else "")
                    or f"Packaged {summary['zip_files']} files in {summary['seconds']} s"
                )
                with self._jobs_lock:
                    self._pkg_jobs[uid].update({
                        "identifier": cur_ident,
                        "state": "done",
                        "phase": "done",
                        "finished_at": time.time(),
                        "summary": summary,
                        "upload": upload_res,
                        "sync": sync_res,
                        "detail": detail_msg,
                    })
            except Exception as exc:
                try:
                    cur = self.store.get_item_by_id(uid)
                    if cur and cur["state"] == "packaging":
                        self.store.set_state(uid, "ready_for_packaging")
                        self._event(cur, "packaging_failed", actor)
                except Exception:
                    pass
                with self._jobs_lock:
                    self._pkg_jobs[uid].update({
                        "state": "error", "phase": "error", "finished_at": time.time(),
                        "error": str(exc), "detail": f"Background packaging failed: {exc}",
                    })
                    self._renumber_pkg_queue_locked()
            finally:
                if acquired:
                    with self._pkg_cond:
                        self._pkg_active = max(0, self._pkg_active - 1)
                        if self._pkg_active == 0 and not any(
                            v.get("state") in ("queued", "running") for v in self._pkg_jobs.values()
                        ):
                            self._pkg_concurrency_override = None
                        self._pkg_cond.notify_all()

        self._pkg_pool.submit(_worker)
        return {"queued": True, "package_job": snap_job, "item": self.get_item(uid)}

    def process_ready_pipeline(
        self,
        *,
        concurrency: int | None = None,
        send_to_repub: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Process ready_for_packaging books sequentially (1 at a time by default, or higher concurrency for admin)."""
        self._require_not_maintenance("run the packaging & sync pipeline")
        if concurrency is not None:
            conc_i = int(concurrency)
            if not 1 <= conc_i <= 10:
                raise WorkflowError("Pipeline concurrency must be between 1 and 10", 422)
            if conc_i > 1 and str((actor or {}).get("role") or "") != "admin":
                raise WorkflowError("Only admins can run more than 1 book at a time in the package & sync pipeline.", 403)
            with self._pkg_cond:
                self._pkg_concurrency_override = conc_i
                self._pkg_cond.notify_all()

        if self.s.archive_sync_enabled and self.portal.enrolled:
            self.archive_sync.wake()

        queued_ids: list[str] = []
        skipped: list[dict] = []
        ready_items = sorted(
            (it for it in self.store.list_items() if self._reconcile_missing_package(it).get("state") == "ready_for_packaging"),
            key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0.0),
        )
        for it in ready_items:
            ident = it["identifier"]
            try:
                res = self.package_async(it["id"], send_to_repub=send_to_repub, sync_to_server=True, actor=actor)
                if not res.get("already_running"):
                    queued_ids.append(ident)
            except Exception as exc:
                skipped.append({"identifier": ident, "error": str(exc)})

        return {
            "ok": len(skipped) == 0,
            "queued": len(queued_ids),
            "identifiers": queued_ids,
            "skipped": skipped,
            "concurrency": self._effective_pipeline_concurrency(),
        }

    def package_job_status(self, identifier: str) -> dict:
        key = self._job_key(identifier)
        with self._jobs_lock:
            return dict(self._pkg_jobs.get(key) or self._pkg_jobs.get(identifier) or {})

    def package_jobs_summary(self) -> dict:
        """Return active, queued, and recently completed background packaging jobs across the station."""
        now = time.time()
        items_by_id = {r["id"]: r["identifier"] for r in self.store.list_items()}
        with self._jobs_lock:
            entries = [{"identifier": items_by_id.get(k) or v.get("identifier") or k, **v} for k, v in self._pkg_jobs.items()]
        running = [e for e in entries if e.get("state") == "running"]
        queued = [e for e in entries if e.get("state") == "queued"]
        recent = [
            e for e in entries
            if e.get("state") in ("done", "error") and (now - float(e.get("finished_at") or now)) <= 600.0
        ]
        running.sort(key=lambda e: float(e.get("started_at") or 0.0), reverse=True)
        queued.sort(key=lambda e: float(e.get("queued_at") or 0.0))
        recent.sort(key=lambda e: float(e.get("finished_at") or 0.0), reverse=True)
        return {"running": running, "queued": queued, "recent": recent[:5]}

    def generate_book_ocr_pdf(self, identifier: str, *, lang: str | None = None,
                              actor: dict | None = None) -> dict:
        """Generate searchable PDF + Internet Archive hOCR / djvu.txt deliverables on demand."""
        from .ocr_pdf import assemble_book_ocr_pdf
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        if not leaves:
            raise WorkflowError("Shoot at least one page before generating PDF & OCR.")
        self._wait_processing(identifier)
        self._wait_ocr(identifier)
        pkg_dir, staged_dir = self._package_locations(identifier)
        dest_dirs = [pkg_dir]
        if staged_dir.exists():
            dest_dirs.append(staged_dir)
        use_lang = (lang or self.s.ocr_language or "eng").strip() or "eng"
        try:
            res = assemble_book_ocr_pdf(
                identifier=identifier,
                item=item,
                leaves=leaves,
                item_dir=self.item_dir(identifier),
                dest_dirs=dest_dirs,
                lang=use_lang,
                workers=self.s.worker_count(),
                qr_enabled=bool(self.s.pdf_identifier_qr),
                qr_url_prefix=str(self.s.pdf_qr_url_prefix or ""),
            )
        except RuntimeError as exc:
            raise WorkflowError(str(exc), 422) from exc
        self._event(item, f"ocr_pdf_generated ({use_lang})", actor)
        return res

    def extract_metadata(
        self,
        identifier: str,
        *,
        lookup_isbn: bool = True,
        isbn_override: str = "",
        lang: str | None = None,
        leaf_numbers: list[int] | None = None,
        run_ocr: bool = True,
        quiet_if_empty: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Run OCR on Title/Technical pages, parse bibliographic data, and pull external ISBN records."""
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        has_targets = bool(
            leaf_numbers
            or any(l["page_type"] in ("Title", "Technical") for l in leaves)
            or str(isbn_override or item.get("isbn") or "").strip()
        )
        if not has_targets:
            if quiet_if_empty:
                return {"suggestion": {}, "item": self.get_item(identifier)}
            raise WorkflowError("Mark at least one Title or Technical page (or enter an ISBN) first.", 422)

        self._wait_ocr(identifier)
        use_lang = (lang or self.s.ocr_language or "eng").strip() or "eng"
        suggestion = build_metadata_suggestion(
            item=item,
            leaves=leaves,
            item_dir=self.item_dir(identifier),
            lang=use_lang,
            lookup_isbn=lookup_isbn,
            isbn_override=isbn_override,
            leaf_numbers=leaf_numbers,
            run_ocr=run_ocr,
            fetcher=self._isbn_fetcher,
        )
        prev = self._decode_json_field(item.get("metadata_suggestion"), {})
        if (quiet_if_empty
                and prev.get("signature") == suggestion.get("signature")
                and prev.get("status") in ("confirmed", "dismissed")):
            suggestion["status"] = prev["status"]
        ext_sources = suggestion.get("external_sources") or {}
        if lookup_isbn and suggestion.get("chosen_isbn"):
            has_found = any(isinstance(v, dict) and v.get("status") == "found" for v in ext_sources.values())
            err_msgs = [f"{k}: {v.get('detail') or 'unreachable'}"
                        for k, v in ext_sources.items() if isinstance(v, dict) and v.get("status") == "error"]
            if err_msgs and not has_found:
                suggestion["online_pending"] = True
                self._upsert_pending_online(
                    item,
                    "isbn_lookup",
                    label="External ISBN catalog lookup",
                    reason=f"ISBN {suggestion['chosen_isbn']} queued — Open Library / Google Books offline",
                    isbn=suggestion["chosen_isbn"],
                    error="; ".join(err_msgs),
                )
                self._event(item, f"online_task_queued (isbn_lookup {suggestion['chosen_isbn']})", actor)
            elif ext_sources:
                suggestion["online_pending"] = False
                self._clear_pending_online(item, "isbn_lookup")
        self.store.set_metadata_suggestion(item["id"], json.dumps(suggestion))
        if not quiet_if_empty:
            isbn_note = f" (ISBN {suggestion['chosen_isbn']})" if suggestion.get("chosen_isbn") else ""
            self._event(item, f"metadata_extracted ({len(suggestion.get('proposals') or {})} fields{isbn_note})", actor)
        return {"suggestion": suggestion, "item": self.get_item(identifier)}

    def confirm_metadata(
        self,
        identifier: str,
        *,
        fields: dict | None = None,
        rights_status: str | None = None,
        rights_noindex: bool | None = None,
        rights_printdisabled: bool | None = None,
        rights_note: str | None = None,
        license_url: str | None = None,
        rights_statement: str | None = None,
        dismiss: bool = False,
        actor: dict | None = None,
    ) -> dict:
        """Apply staff-confirmed metadata and/or publishing/copyright rights from Technical/Title review."""
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        suggestion = self._decode_json_field(item.get("metadata_suggestion"), {})
        if dismiss:
            if not suggestion.get("signature"):
                suggestion["signature"] = suggestion_signature(leaves, item.get("isbn") or "")
            suggestion["status"] = "dismissed"
            suggestion["dismissed_at"] = round(time.time(), 2)
            self.store.set_metadata_suggestion(item["id"], json.dumps(suggestion))
            self._clear_pending_online(item, "isbn_lookup")
            self._event(item, "metadata_suggestion_dismissed", actor)
            return self.get_item(identifier)

        if item["state"] not in REVIEWING:
            raise WorkflowError("Book details are locked once the book is packaged. Reopen the book to edit them.")
        allowed = {"identifier", "title", "creator", "language", "publisher", "date", "volume", "isbn", "notes", "page_progression"}
        incoming = {k: v for k, v in (fields or {}).items() if k in allowed}
        if rights_status is not None:
            incoming["rights_status"] = rights_status
        if rights_noindex is not None:
            incoming["rights_noindex"] = rights_noindex
        if rights_printdisabled is not None:
            incoming["rights_printdisabled"] = rights_printdisabled
        if rights_note is not None:
            incoming["rights_note"] = rights_note
        if license_url is not None:
            incoming["license_url"] = license_url
        if rights_statement is not None:
            incoming["rights_statement"] = rights_statement

        clean = self._check_book_fields(incoming, current_collection_set=item.get("collection_set", "")) if incoming else {}
        if not clean:
            raise WorkflowError("Select metadata fields or a publishing rights option to confirm.", 422)
        old_id = item["identifier"]
        new_id = clean.get("identifier", old_id)
        renamed = new_id != old_id
        if renamed:
            self._validate_rename_identifier(old_id, new_id)
        else:
            clean.pop("identifier", None)

        self._push_undo(item, "Confirm metadata & rights" if "rights_status" in clean else "Confirm extracted metadata", leaf_numbers=[])
        if renamed:
            self._apply_rename_identifier_fs(old_id, new_id)
        if fields or "rights_status" in clean:
            suggestion["status"] = "confirmed"
            suggestion["confirmed_by"] = actor["username"] if actor else ""
            suggestion["confirmed_at"] = round(time.time(), 2)
            suggestion["applied_fields"] = sorted(clean.keys())
            eff_isbn = clean.get("isbn", item.get("isbn") or "")
            suggestion["signature"] = suggestion_signature(leaves, eff_isbn)
            for k, val in clean.items():
                if k in suggestion.get("proposals", {}):
                    suggestion["proposals"][k]["current"] = str(val)
                    suggestion["proposals"][k]["different"] = (str(val) != str(suggestion["proposals"][k].get("proposed") or ""))
                    suggestion["proposals"][k]["recommended"] = False
        if "rights_status" in clean and clean["rights_status"]:
            with self.store.conn() as c:
                c.execute("UPDATE items SET rights_decided_by = ?, rights_decided_at = ? WHERE id = ?",
                          (actor["username"] if actor else "", round(time.time(), 2), item["id"]))
        self.store.update_item(item["id"], **clean)
        self.store.set_metadata_suggestion(item["id"], json.dumps(suggestion))
        if renamed:
            item["identifier"] = new_id
            self._event(item, f"identifier_renamed ({old_id} -> {new_id})", actor)
        evt_parts = sorted(clean.keys())
        self._event(item, f"metadata_confirmed ({', '.join(evt_parts)})", actor)
        if "rights_status" in clean and clean["rights_status"]:
            self._event(item, f"rights_decided ({clean['rights_status']})", actor)
        updated = self.store.get_item_by_id(item["id"])
        if updated:
            self._write_item_manifest(updated)
        if getattr(self, "portal", None):
            self.portal.request_sync()
        self._notify_mantapa(item["id"], immediate=True)
        return self.get_item(new_id)

    def _camera_model(self) -> str:
        models = {c["model"] for c in self.rig.status() if c.get("model")}
        return ", ".join(sorted(models)) or "USB PTP Class Camera"

    def _stage_local_book(self, identifier: str) -> Path:
        item = self._item(identifier)
        ident = item["identifier"]
        item_dir = self.item_dir(item["id"])
        pkg_dir = self._resolve_package_dir(item, staged_first=False)
        target = self.local_books_dir() / ident
        try:
            same = pkg_dir.resolve() == target.resolve()
        except OSError:
            same = pkg_dir == target
        if not same:
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(pkg_dir, target)
        raw_dir = item_dir / "raw"
        if not (raw_dir.exists() and any(raw_dir.iterdir())):
            legacy_raw = self.root / "items" / ident / "raw"
            if legacy_raw.exists() and any(legacy_raw.iterdir()):
                raw_dir = legacy_raw
        if raw_dir.exists() and any(raw_dir.iterdir()) and not (target / "raw").exists():
            shutil.copytree(raw_dir, target / "raw")
        return target

    def queue_upload(self, identifier: str, actor: dict | None = None, *, destination: str | None = None, _from_package_worker: bool = False) -> dict:
        self._require_not_maintenance("queue or push an upload")
        item = self._item(identifier)
        ident = item["identifier"]
        if _from_package_worker:
            if item["state"] != "packaging_completed":
                raise WorkflowError(f"Cannot queue the upload while the book is {item['state'].replace('_', ' ')}")
        else:
            self._require_state(item, ("packaging_completed",), "queue the upload")
        if destination not in (None, ""):
            dest = self._check_book_fields({"destination": destination})["destination"]
            if dest != (item.get("destination") or "repub"):
                self.store.update_item(item["id"], destination=dest)
                item = self._item(item["id"])
        dest = str(item.get("destination") or "repub").strip().lower() or "repub"
        if dest == "ia":
            target = self._stage_local_book(ident)
            self.store.set_repub_status(item["id"], repub_job_id="", repub_state="ia_staged")
            self._clear_pending_online(item, "repub_upload")
            self._event(item, "ia_staged", actor)
            self._event(item, "upload_queued", actor)
            self.store.set_state(item["id"], "upload_queued")
            self._clear_transient_dirs(item["id"], "upright", "retakes")
            self._notify_mantapa(item["id"], immediate=True)
            return {
                "submitted": True, "destination": "ia", "job_id": "", "repub_state": "ia_staged",
                "staged_locally": True, "local_path": str(target), "kept_open": False,
                "detail": f"Packaged for Internet Archive — ready in {target}.",
            }
        pkg_dir = self._resolve_package_dir(item, staged_first=False)
        try:
            result = self.repub.submit(ident, pkg_dir, title=item["title"], language=item["language"])
        except RepubError as exc:
            if exc.status < 500:
                raise WorkflowError(str(exc), exc.status) from exc
            target = self._stage_local_book(ident)
            self.store.set_repub_status(item["id"], repub_job_id="", repub_state="local_queued")
            self._upsert_pending_online(
                item,
                "repub_upload",
                label="Repub upload",
                reason=f"Staged in {target} — waiting for Repub connection",
                error=str(exc),
            )
            self._event(item, "staged_locally", actor)
            self._event(item, "online_task_queued (repub_upload)", actor)
            self._event(item, "upload_queued", actor)
            self.store.set_state(item["id"], "upload_queued")
            self._clear_transient_dirs(item["id"], "upright", "retakes")
            self._notify_mantapa(item["id"], immediate=True)
            return {
                "submitted": False, "destination": "repub", "job_id": "", "repub_state": "local_queued",
                "staged_locally": True, "local_path": str(target), "kept_open": True,
                "detail": f"Repub unreachable ({exc}) — saved locally in {target} and kept open until connection is restored.",
            }
        if result.get("staged_locally") and result.get("local_path"):
            raw_dir = self.item_dir(item["id"]) / "raw"
            if raw_dir.exists() and any(raw_dir.iterdir()):
                dst_raw = Path(result["local_path"]) / "raw"
                if dst_raw.exists():
                    shutil.rmtree(dst_raw)
                shutil.copytree(raw_dir, dst_raw)
        repub_job_id = str(result.get("job_id") or "")
        repub_state = str(result.get("repub_state") or ("pending" if result.get("submitted") else ""))
        self.store.set_repub_status(item["id"], repub_job_id=repub_job_id, repub_state=repub_state)
        if result.get("submitted"):
            self._clear_pending_online(item, "repub_upload")
        elif repub_state == "local_queued" and (self.s.repub_url or "").strip():
            self._upsert_pending_online(
                item, "repub_upload", label="Repub upload",
                reason="Staged locally — waiting for Repub connection",
            )
        self._event(item, "upload_queued", actor)
        self.store.set_state(item["id"], "upload_queued")
        self._clear_transient_dirs(item["id"], "upright", "retakes")
        self._notify_mantapa(item["id"], immediate=True)
        return {**result, "destination": "repub"}

    def _package_candidate_dirs(self, item_or_ident: dict | str, *, staged_first: bool = False) -> list[Path]:
        """Return deduplicated package/staging directories for a book in lookup priority order."""
        item = item_or_ident if isinstance(item_or_ident, dict) else self._item(item_or_ident)
        uid = item["id"]
        ident = item["identifier"]
        item_pkg = self.item_dir(uid) / "package"
        staged_primary = self.local_books_dir() / ident
        staged_data = self.root / "scribe_books" / ident
        outbox = getattr(self.repub, "outbox", None)
        outbox_dir = (Path(outbox) / ident) if outbox else None
        legacy_pkg = self.root / "items" / ident / "package"
        orphan_pkgs = sorted((self.root / "orphan_items").glob(f"{ident}_*/package")) if (self.root / "orphan_items").exists() else []
        ordered = (
            [staged_primary, staged_data, outbox_dir, item_pkg, legacy_pkg, *orphan_pkgs]
            if staged_first
            else [item_pkg, staged_primary, staged_data, outbox_dir, legacy_pkg, *orphan_pkgs]
        )
        out: list[Path] = []
        seen: set[Path] = set()
        for d in ordered:
            if d is None:
                continue
            try:
                key = d.resolve()
            except OSError:
                key = d
            if key not in seen:
                seen.add(key)
                out.append(d)
        return out

    def _archive_format(self) -> str:
        fmt = str(getattr(self.s, "archive_format", "ia_jp2") or "ia_jp2").strip().lower()
        return fmt if fmt in ("ia_jp2", "legacy_zip") else "ia_jp2"

    def _main_archive_names(self, ident: str) -> tuple[str, ...]:
        return (f"{ident}_jp2.zip", f"{ident}_preimage.zip") if self._archive_format() == "ia_jp2" else (f"{ident}_preimage.zip", f"{ident}_jp2.zip")

    def _find_main_archive(self, d: Path, ident: str) -> Path:
        names = self._main_archive_names(ident)
        for nm in names:
            p = d / nm
            if p.exists():
                return p
        return d / names[0]

    def _resolve_package_dir(self, item_or_ident: dict | str, *, filename: str | None = None, staged_first: bool = False) -> Path:
        """Pick the package/staged directory that actually holds the deliverable zip (never an empty/stale dir)."""
        item = item_or_ident if isinstance(item_or_ident, dict) else self._item(item_or_ident)
        ident = item["identifier"]
        targets = (filename,) if filename else self._main_archive_names(ident)
        cands = self._package_candidate_dirs(item, staged_first=staged_first)
        for cand in cands:
            if any((cand / nm).exists() for nm in targets):
                return cand
        return self.item_dir(item["id"]) / "package"

    def _package_locations(self, identifier: str) -> tuple[Path, Path]:
        item = self._item(identifier)
        pkg_dir = self._resolve_package_dir(item, staged_first=False)
        staged_dir = self.local_books_dir() / item["identifier"]
        ident = item["identifier"]
        names = self._main_archive_names(ident)
        if not any((staged_dir / nm).exists() for nm in names):
            alt = self.root / "scribe_books" / ident
            if any((alt / nm).exists() for nm in names):
                staged_dir = alt
        return pkg_dir, staged_dir

    def inspect_output(self, identifier: str) -> dict:
        """Inspect final packaged deliverables (or live preimage preview before packaging)."""
        item = self._reconcile_missing_package(
            self._reconcile_interrupted_packaging(self._item(identifier))
        )
        ident = item["identifier"]
        leaves = self.store.list_leaves(item["id"])
        cset = self.collection_sets.get(item["collection_set"]) or next(iter(self.collection_sets.values()))
        ppi = int(item.get("ppi") or self.s.ppi)
        pkg_dir, staged_dir = self._package_locations(item["id"])
        cands = self._package_candidate_dirs(item, staged_first=False)
        active_dir = pkg_dir

        def _find_out(*fnames: str) -> Path:
            for nm in fnames:
                for d in cands:
                    p = d / nm
                    if p.exists():
                        return p
            return active_dir / fnames[0]

        zip_path = _find_out(*self._main_archive_names(ident))
        orig_jp2_tar_path = _find_out(f"{ident}_orig_jp2.tar")
        cropped_zip_path = _find_out(f"{ident}_cropped.zip")
        orig_raw_zip_path = _find_out(f"{ident}_orig_raw.zip")
        meta_path = _find_out(f"{ident}_meta.xml")
        chk_path = _find_out(f"{ident}_checksums.json")
        pdf_path = _find_out(f"{ident}.pdf")
        hocr_path = _find_out(f"{ident}_hocr.html")
        hocr_gz_path = _find_out(f"{ident}_hocr.html.gz")
        txt_path = _find_out(f"{ident}_djvu.txt")
        packaged = zip_path.exists()

        files: list[dict] = []
        for kind, p in (
            ("zip", zip_path), ("orig_jp2_tar", orig_jp2_tar_path), ("meta", meta_path), ("checksums", chk_path),
            ("pdf", pdf_path), ("hocr_gz", hocr_gz_path), ("hocr", hocr_path), ("txt", txt_path),
        ):
            if p.exists():
                files.append({"kind": kind, "name": p.name, "size": p.stat().st_size, "path": str(p)})

        djvu_txt_preview = ""
        if txt_path.exists():
            try:
                djvu_txt_preview = txt_path.read_text(encoding="utf-8", errors="replace")[:20000]
            except OSError:
                pass

        raw_dir = staged_dir / "raw" if (staged_dir / "raw").exists() else (self.item_dir(item["id"]) / "raw")
        if not raw_dir.exists():
            alt_raw = self.root / "items" / identifier / "raw"
            if alt_raw.exists():
                raw_dir = alt_raw
        raw_files = sorted(raw_dir.glob("*.jpg")) if raw_dir.exists() else []
        raw_bytes = sum(f.stat().st_size for f in raw_files)

        zip_members: list[dict] = []
        scandata_obj: dict | None = None
        if packaged:
            try:
                with zipfile.ZipFile(zip_path, "r") as zf:
                    for info in zf.infolist():
                        zip_members.append({"name": info.filename, "size": info.file_size, "compressed": info.compress_size})
                    for nm in zf.namelist():
                        if nm.endswith("scandata.json"):
                            scandata_obj = json.loads(zf.read(nm).decode("utf-8"))
                            break
            except (OSError, zipfile.BadZipFile, ValueError):
                pass
        scandata_is_preview = scandata_obj is None
        if scandata_obj is None:
            scandata_obj = build_scandata(leaves, ppi, self.s.omit_orig_name_on_first_leaf, item=item)

        meta_is_preview = not meta_path.exists()
        meta_xml = meta_path.read_text(encoding="utf-8") if not meta_is_preview else build_meta_xml(
            item, cset, self.s, len(leaves), self._camera_model()
        ).decode("utf-8")

        checksums_obj = None
        if chk_path.exists():
            try:
                checksums_obj = json.loads(chk_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                checksums_obj = None

        return {
            "identifier": ident,
            "state": item["state"],
            "archive_format": (
                "ia_jp2" if zip_path.name.endswith("_jp2.zip")
                else ("legacy_zip" if packaged else self._archive_format())
            ),
            "packaged": packaged,
            "staged_locally": any((staged_dir / nm).exists() for nm in self._main_archive_names(ident)),
            "package_dir": str(pkg_dir) if pkg_dir.exists() else "",
            "local_books_path": str(staged_dir) if staged_dir.exists() else "",
            "files": files,
            "raw_dir": str(raw_dir) if raw_files else "",
            "raw_count": len(raw_files),
            "raw_bytes": raw_bytes,
            "orig_jp2_tar": (
                {
                    "kind": "orig_jp2_tar",
                    "name": orig_jp2_tar_path.name,
                    "size": orig_jp2_tar_path.stat().st_size,
                    "path": str(orig_jp2_tar_path),
                }
                if orig_jp2_tar_path.is_file()
                else None
            ),
            "cropped_zip": (
                {
                    "kind": "cropped_zip",
                    "name": cropped_zip_path.name,
                    "size": cropped_zip_path.stat().st_size,
                    "path": str(cropped_zip_path),
                }
                if cropped_zip_path.is_file()
                else None
            ),
            "orig_raw_zip": (
                {
                    "kind": "orig_raw_zip",
                    "name": orig_raw_zip_path.name,
                    "size": orig_raw_zip_path.stat().st_size,
                    "path": str(orig_raw_zip_path),
                }
                if orig_raw_zip_path.is_file()
                else None
            ),
            "zip_members": zip_members,
            "meta_xml": meta_xml,
            "meta_is_preview": meta_is_preview,
            "scandata": scandata_obj,
            "scandata_is_preview": scandata_is_preview,
            "checksums": checksums_obj,
            "djvu_txt_preview": djvu_txt_preview,
            "archive": {
                "sync_state": item.get("archive_sync_state") or "",
                "verified_at": item.get("archive_verified_at"),
                "backups_count": int(item.get("archive_backups_count") or 0),
                "last_error": item.get("archive_last_error") or "",
                "raw_pruned_at": item.get("raw_pruned_at"),
                "local_pruned_at": item.get("local_pruned_at"),
            },
        }

    def sync_archive(self, identifier: str, actor: dict | None = None) -> dict:
        self._require_not_maintenance("sync archives to Portal")
        item = self._item(identifier)
        res = self.archive_sync.sync_item(item["id"])
        self._event(item, f"archive_synced ({res.get('files', 0)} files)", actor)
        return res

    def verify_archive(self, identifier: str) -> dict:
        self._require_not_maintenance("verify archives on Portal")
        item = self._item(identifier)
        uid = item["id"]
        deliverables = self.archive_sync.collect_deliverables(item, refresh_history=False)
        expected = {
            f["filename"]: f["sha256"]
            for f in deliverables
            if not f["filename"].endswith("_status_history.log")
        }
        res = self.archive_sync.verify_remote(item, expected_files=expected, verify_hashes=True)
        summary = res.get("book_archive") or {}
        tiers_ok = sum(1 for k in ("primary_ok", "secondary_ok", "tertiary_ok") if summary.get(k))
        if res.get("safe_to_delete"):
            state = "verified"
        elif summary.get("primary_ok"):
            state = "synced_unverified"
        elif res.get("errors") or item.get("archive_sync_state") or item.get("archive_backups_count"):
            state = "error"
        else:
            state = ""
        self.store.set_archive_sync(
            uid,
            archive_sync_state=state,
            archive_verified_at=res.get("verified_at") or time.time(),
            archive_backups_count=tiers_ok,
            archive_last_error="; ".join(res.get("errors") or [])[:400],
        )
        self.store.add_archive_log(
            item_id=uid,
            identifier=item["identifier"],
            action="manual_verify",
            status="ok" if res.get("safe_to_delete") else "warn",
            detail={"safe_to_delete": res.get("safe_to_delete"), "errors": res.get("errors", []), "summary": summary},
        )
        return res

    def prune_verified_local(self, identifier: str, *, mode: str = "raw_only", actor: dict | None = None) -> dict:
        """Delete local raw/work files ONLY after live verification of local checksums AND Portal + all backup folders."""
        self._require_not_maintenance("prune local files")
        if mode not in ("raw_only", "full_local"):
            raise WorkflowError("Prune mode must be 'raw_only' or 'full_local'", 422)
        item = self._item(identifier)
        uid = item["id"]
        ident = item["identifier"]
        item_dir = self.item_dir(uid)
        pkg_dir, staged_dir = self._package_locations(ident)

        # Ensure background processing or packaging is not running right now
        self._wait_processing(uid)
        with self._jobs_lock:
            pjob = self._pkg_jobs.get(uid) or {}
            if pjob.get("state") == "running" and pjob.get("phase") not in ("syncing", "done"):
                raise WorkflowError("Packaging is currently running; wait until it finishes and syncs.", 409)

        pre_zip = self._find_main_archive(pkg_dir, ident)
        chk_path = pkg_dir / f"{ident}_checksums.json"
        if not (pre_zip.is_file() and chk_path.is_file()):
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="prune_blocked", status="error",
                detail={"mode": mode, "reason": "Local package (_jp2.zip/_preimage.zip + _checksums.json) missing"},
            )
            raise WorkflowError("Cannot prune local files: packaged deliverables are missing.", 409)

        raw_dir = item_dir / "raw"
        orig_dir = item_dir / "originals"
        cap_dir = item_dir / "capture"
        has_local_raw = (raw_dir.is_dir() and any(p.is_file() for p in raw_dir.iterdir())) or (
            orig_dir.is_dir() and any(p.is_file() for p in orig_dir.iterdir())
        )
        has_local_cropped = cap_dir.is_dir() and any(p.is_file() and p.suffix.lower() == ".jpg" for p in cap_dir.iterdir())
        is_ia_pkg = pre_zip.name.endswith("_jp2.zip")
        orig_tar = pkg_dir / f"{ident}_orig_jp2.tar"
        orig_zip = pkg_dir / f"{ident}_orig_raw.zip"
        orig_archive = orig_tar if orig_tar.is_file() else orig_zip
        expected_orig_name = f"{ident}_orig_jp2.tar" if is_ia_pkg else f"{ident}_orig_raw.zip"
        cropped_zip = pkg_dir / f"{ident}_cropped.zip"
        if has_local_raw and self.s.include_orig_raw_zip and not orig_archive.is_file():
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="prune_blocked", status="error",
                detail={"mode": mode, "reason": f"{expected_orig_name} missing while untouched raw files exist"},
            )
            raise WorkflowError(f"Cannot delete raw files before {expected_orig_name} is packaged and archived.", 409)
        if (mode == "full_local" and not is_ia_pkg and has_local_cropped
                and getattr(self.s, "include_cropped_zip", True) and not cropped_zip.is_file()):
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="prune_blocked", status="error",
                detail={"mode": mode, "reason": f"{cropped_zip.name} missing while cropped working images exist"},
            )
            raise WorkflowError(f"Cannot delete working captures before {cropped_zip.name} is packaged and archived.", 409)

        # Verify local package SHA-256 matches recorded checksums before comparing with Portal
        try:
            chk_data = json.loads(chk_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkflowError(f"Corrupt local checksums manifest: {exc}", 409) from exc
        recorded_files = chk_data.get("files") or {}
        for fname in (
            pre_zip.name,
            f"{ident}_meta.xml",
            orig_archive.name if orig_archive.is_file() else "",
            cropped_zip.name if cropped_zip.is_file() else "",
        ):
            if not fname:
                continue
            p = pkg_dir / fname
            if not p.is_file():
                raise WorkflowError(f"Missing local archive deliverable: {fname}", 409)
            rec = recorded_files.get(fname) or {}
            exp_sha = str(rec.get("sha256") or "").lower()
            actual_sha = sha256_file(p)
            if exp_sha and actual_sha != exp_sha:
                self.store.add_archive_log(
                    item_id=uid, identifier=ident, action="prune_blocked", status="error", filename=fname,
                    detail={"mode": mode, "reason": "Local SHA-256 mismatch against checksums.json"},
                )
                raise WorkflowError(f"Local archive checksum mismatch on {fname}; refusing to delete.", 409)

        deliverables = self.archive_sync.collect_deliverables(item, refresh_history=False)
        expected = {
            f["filename"]: f["sha256"]
            for f in deliverables
            if not f["filename"].endswith("_status_history.log")
        }
        try:
            verify = self.archive_sync.verify_remote(item, expected_files=expected, verify_hashes=True)
        except Exception as exc:
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="prune_blocked", status="error",
                detail={"mode": mode, "reason": f"Portal verification unavailable: {exc}"},
            )
            raise WorkflowError(f"Cannot delete local files until Portal archive is reachable and verified: {exc}", 409) from exc

        if not verify.get("safe_to_delete"):
            errs = "; ".join(verify.get("errors") or []) or "Primary or required backup folder is not verified"
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="prune_blocked", status="error",
                detail={"mode": mode, "reason": errs, "verify": verify},
            )
            raise WorkflowError(f"Refusing delete — archive verification failed: {errs}", 409)

        targets: list[Path] = []
        if mode == "raw_only":
            targets.extend([
                item_dir / "raw", item_dir / "originals", item_dir / "jp2",
                item_dir / "upright", item_dir / "retakes", item_dir / ".undo", staged_dir / "raw",
            ])
        else:
            targets.extend([
                item_dir / "raw", item_dir / "originals", item_dir / "jp2",
                item_dir / "capture", item_dir / "thumbs", item_dir / "retakes",
                item_dir / "upright", item_dir / "ocr", item_dir / ".undo",
                item_dir / "package", staged_dir,
            ])

        deleted_paths: list[str] = []
        deleted_files = 0
        freed_bytes = 0
        for t in targets:
            if not t.exists():
                continue
            for root, _dirs, fnames in os.walk(t):
                for fn in fnames:
                    fp = Path(root) / fn
                    try:
                        freed_bytes += fp.stat().st_size
                        deleted_files += 1
                        deleted_paths.append(str(fp))
                    except OSError:
                        pass
            shutil.rmtree(t, ignore_errors=True)

        now = time.time()
        updates = {
            "archive_verified_at": verify.get("verified_at") or now,
            "raw_pruned_at": now,
        }
        if mode == "full_local":
            updates["local_pruned_at"] = now
        self.store.set_archive_sync(uid, **updates)

        op_name = (actor or {}).get("username") or (actor or {}).get("name") or ""
        report_payload = {
            "identifier": ident,
            "item_uuid": uid,
            "mode": mode,
            "operator": op_name,
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "deleted_paths": deleted_paths,
            "verified_tiers": verify.get("book_archive") or {},
            "status": "ok",
        }
        self.store.add_archive_log(
            item_id=uid,
            identifier=ident,
            action=f"prune_{mode}",
            status="ok",
            bytes_count=freed_bytes,
            detail=report_payload,
        )
        self._event(item, f"local_pruned ({mode}: {deleted_files} files, {freed_bytes} B verified safe)", actor)
        try:
            self.archive_sync.report_prune(item, report_payload)
        except Exception:
            pass
        return {
            "ok": True,
            "mode": mode,
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "verified_tiers": verify.get("book_archive") or {},
            "item": self.get_item(uid),
        }

    def archive_logs(self, identifier: str = "", limit: int = 100) -> list[dict]:
        iid = ""
        if identifier:
            iid = self._item(identifier)["id"]
        return self.store.list_archive_logs(item_id=iid, limit=limit)

    def _legacy_package_dirs_for(self, item: dict) -> list[Path]:
        """Return candidate package/staged dirs for `item` containing legacy 3-ZIP files."""
        ident = item["identifier"]
        suffixes = (f"{ident}_preimage.zip", f"{ident}_cropped.zip", f"{ident}_orig_raw.zip")
        found: list[Path] = []
        for d in self._package_candidate_dirs(item, staged_first=False):
            if d.is_dir() and any((d / nm).is_file() for nm in suffixes):
                found.append(d)
        return found

    def convert_legacy_package(self, identifier: str, *, delete_legacy: bool = True, actor: dict | None = None) -> dict:
        """Convert one existing packaged book from Legacy 3-ZIPs to IA Standard (_jp2.zip + _orig_jp2.tar)."""
        item = self._item(identifier)
        uid = item["id"]
        ident = item["identifier"]
        if item["state"] == "packaging":
            raise WorkflowError("Book is currently packaging; wait until it completes.", 409)
        self._wait_processing(uid)
        with self._jobs_lock:
            pjob = self._pkg_jobs.get(uid) or {}
            if pjob.get("state") == "running":
                raise WorkflowError("Background packaging is running for this book.", 409)

        pkg_dirs = self._legacy_package_dirs_for(item)
        if not pkg_dirs:
            return {"ok": True, "converted": False, "skipped": True, "identifier": ident,
                    "bytes_before": 0, "bytes_after": 0, "bytes_saved": 0}

        item_dir = self.item_dir(uid)
        total_before = 0
        total_after = 0
        converted_any = False
        removed: list[str] = []

        # Convert primary package dir first, then any duplicate staged dir (e.g. scribe_books/<id>)
        primary_pkg = pkg_dirs[0]
        raw_fallbacks = (item_dir / "originals", item_dir / "raw")
        res = convert_legacy_package_dir(
            pkg_dir=primary_pkg,
            identifier=ident,
            jp2_ratio=float(self.s.jp2_ratio),
            delete_legacy=delete_legacy,
            max_workers=self.s.worker_count(),
            raw_dirs=raw_fallbacks,
        )
        total_before += int(res.get("bytes_before") or 0)
        total_after += int(res.get("bytes_after") or 0)
        converted_any = converted_any or bool(res.get("converted"))
        removed.extend(res.get("removed_files") or [])

        # Propagate new IA JP2 deliverables to secondary local dir (e.g. scribe_books) and clean legacy ZIPs there too
        for sec_dir in pkg_dirs[1:]:
            sec_legacy = [
                p for p in (
                    sec_dir / f"{ident}_preimage.zip",
                    sec_dir / f"{ident}_cropped.zip",
                    sec_dir / f"{ident}_orig_raw.zip",
                ) if p.is_file()
            ]
            sec_before = sum(p.stat().st_size for p in sec_legacy)
            total_before += sec_before
            for nm in (f"{ident}_jp2.zip", f"{ident}_orig_jp2.tar", f"{ident}_checksums.json"):
                src_p = primary_pkg / nm
                dst_p = sec_dir / nm
                if src_p.is_file():
                    if not dst_p.is_file() or dst_p.stat().st_size != src_p.stat().st_size:
                        tmp_d = sec_dir / f".{nm}.tmp"
                        shutil.copy2(src_p, tmp_d)
                        os.replace(tmp_d, dst_p)
                    if nm != f"{ident}_checksums.json":
                        total_after += dst_p.stat().st_size
            if delete_legacy and sec_legacy and (sec_dir / f"{ident}_jp2.zip").is_file():
                for lp in sec_legacy:
                    lp.unlink(missing_ok=True)
                    removed.append(f"{sec_dir.name}/{lp.name}")
            converted_any = True

        self._clear_transient_dirs(uid, "upright", "retakes")
        if item.get("state") in ("packaging_completed", "upload_queued"):
            self._clear_undo(uid)

        saved = max(0, total_before - total_after)
        if converted_any:
            self._event(item, f"legacy_converted_ia_jp2 (saved {saved} B)", actor)
            self.store.add_archive_log(
                item_id=uid, identifier=ident, action="legacy_converted_ia_jp2", status="ok",
                bytes_count=saved, detail={"bytes_before": total_before, "bytes_after": total_after, "removed": removed},
            )
            if self.s.archive_sync_enabled and self.portal.enrolled:
                self.store.set_archive_sync(uid, archive_sync_state="pending", archive_last_error="", archive_verified_at=None)
                self.archive_sync.wake()

        return {
            "ok": True,
            "converted": converted_any,
            "identifier": ident,
            "bytes_before": total_before,
            "bytes_after": total_after,
            "bytes_saved": saved,
            "removed_files": removed,
            "item": self.get_item(uid),
        }

    def convert_all_legacy_packages(self, *, dry_run: bool = False, delete_legacy: bool = True, actor: dict | None = None) -> dict:
        """Scan all station books and convert any legacy 3-ZIP packages to IA Standard (_jp2.zip + _orig_jp2.tar)."""
        items = self.store.list_items()
        candidates: list[dict] = []
        total_legacy_bytes = 0
        for it in items:
            dirs = self._legacy_package_dirs_for(it)
            if not dirs:
                continue
            ident = it["identifier"]
            b_bytes = 0
            b_files: list[str] = []
            for d in dirs:
                for nm in (f"{ident}_preimage.zip", f"{ident}_cropped.zip", f"{ident}_orig_raw.zip"):
                    p = d / nm
                    if p.is_file():
                        b_bytes += p.stat().st_size
                        b_files.append(str(p))
            total_legacy_bytes += b_bytes
            candidates.append({"identifier": ident, "state": it.get("state"), "bytes": b_bytes, "files": b_files})

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "books_found": len(candidates),
                "bytes_legacy": total_legacy_bytes,
                "books": candidates,
            }

        converted_books = 0
        total_before = 0
        total_after = 0
        errors: list[str] = []
        details: list[dict] = []
        for cand in candidates:
            ident = cand["identifier"]
            try:
                res = self.convert_legacy_package(ident, delete_legacy=delete_legacy, actor=actor)
                if res.get("converted"):
                    converted_books += 1
                    total_before += int(res.get("bytes_before") or 0)
                    total_after += int(res.get("bytes_after") or 0)
                    details.append({"identifier": ident, "bytes_saved": res.get("bytes_saved", 0)})
            except Exception as exc:
                errors.append(f"{ident}: {exc}")

        return {
            "ok": len(errors) == 0,
            "dry_run": False,
            "books_found": len(candidates),
            "converted_books": converted_books,
            "bytes_before": total_before,
            "bytes_after": total_after,
            "bytes_saved": max(0, total_before - total_after),
            "details": details,
            "errors": errors,
        }
        if identifier:
            iid = self._item(identifier)["id"]
        return self.store.list_archive_logs(item_id=iid, limit=limit)

    def output_download(self, identifier: str, kind: str) -> tuple[bytes | None, Path | None, str, str]:
        """Return packaged file (Path) or generated preview bytes for archival derivatives."""
        if kind not in ("zip", "orig_jp2_tar", "cropped_zip", "orig_raw_zip", "meta", "checksums", "scandata", "pdf", "hocr", "hocr_gz", "txt"):
            raise WorkflowError(f"Unknown output kind: {kind}", 404)
        info = self.inspect_output(identifier)
        ident = info["identifier"]
        candidates = [d for d in self._package_candidate_dirs(identifier, staged_first=False) if d.exists()]
        if kind == "zip":
            for nm in (f"{ident}_jp2.zip", f"{ident}_preimage.zip"):
                for d in candidates:
                    p = d / nm
                    if p.exists():
                        return None, p, p.name, "application/zip"
            raise WorkflowError("Book is not packaged yet — finish capture and click Package first.", 404)
        if kind == "orig_jp2_tar":
            for d in candidates:
                p = d / f"{ident}_orig_jp2.tar"
                if p.exists():
                    return None, p, p.name, "application/x-tar"
            raise WorkflowError("Original uncropped JP2 archive (_orig_jp2.tar) has not been generated for this book.", 404)
        if kind == "cropped_zip":
            for d in candidates:
                p = d / f"{ident}_cropped.zip"
                if p.exists():
                    return None, p, p.name, "application/zip"
            raise WorkflowError("Cropped images archive (_cropped.zip) has not been generated for this book.", 404)
        if kind == "orig_raw_zip":
            for d in candidates:
                p = d / f"{ident}_orig_raw.zip"
                if p.exists():
                    return None, p, p.name, "application/zip"
            raise WorkflowError("Untouched raw master archive (_orig_raw.zip) has not been generated for this book.", 404)
        if kind == "meta":
            for d in candidates:
                p = d / f"{ident}_meta.xml"
                if p.exists():
                    return None, p, p.name, "application/xml"
            return info["meta_xml"].encode("utf-8"), None, f"{ident}_meta.xml", "application/xml"
        if kind == "checksums":
            for d in candidates:
                p = d / f"{ident}_checksums.json"
                if p.exists():
                    return None, p, p.name, "application/json"
            raise WorkflowError("Checksums are generated once the book is packaged.", 404)
        if kind == "pdf":
            for d in candidates:
                p = d / f"{ident}.pdf"
                if p.exists():
                    return None, p, p.name, "application/pdf"
            raise WorkflowError("Searchable PDF has not been generated yet.", 404)
        if kind == "hocr":
            for d in candidates:
                p = d / f"{ident}_hocr.html"
                if p.exists():
                    return None, p, p.name, "application/xhtml+xml"
            raise WorkflowError("hOCR file has not been generated yet.", 404)
        if kind == "hocr_gz":
            for d in candidates:
                p = d / f"{ident}_hocr.html.gz"
                if p.exists():
                    return None, p, p.name, "application/gzip"
            raise WorkflowError("Gzipped hOCR file has not been generated yet.", 404)
        if kind == "txt":
            for d in candidates:
                p = d / f"{ident}_djvu.txt"
                if p.exists():
                    return None, p, p.name, "text/plain; charset=utf-8"
            raise WorkflowError("OCR text (_djvu.txt) has not been generated yet.", 404)
        # scandata
        return json.dumps(info["scandata"], indent=1).encode("utf-8"), None, "scandata.json", "application/json"

    def retry_upload(self, identifier: str, actor: dict | None = None) -> dict:
        """Retry sending a packaged/locally-staged book to Repub (or re-stage for Internet Archive)."""
        item = self._item(identifier)
        ident = item["identifier"]
        self._require_state(item, ("upload_queued",), "retry upload")
        if str(item.get("destination") or "repub").strip().lower() == "ia":
            target = self._stage_local_book(ident)
            self.store.set_repub_status(item["id"], repub_job_id="", repub_state="ia_staged")
            self._notify_mantapa(item["id"], immediate=True)
            return {
                "submitted": True, "destination": "ia", "job_id": "", "repub_state": "ia_staged",
                "staged_locally": True, "local_path": str(target), "kept_open": False,
                "detail": f"Packaged for Internet Archive — ready in {target}.",
            }
        if item.get("repub_job_id"):
            return self.sync_repub_status(ident, actor)
        pkg_dir = self._resolve_package_dir(item, staged_first=True)
        preimage = self._find_main_archive(pkg_dir, ident)
        if not preimage.exists():
            item_pkg = self.item_dir(item["id"]) / "package"
            staged = self.local_books_dir() / ident
            raise WorkflowError(
                f"Preimage package {preimage.name} not found in {item_pkg} or {staged}. Package the book again before retrying.",
                404,
            )
        try:
            result = self.repub.submit(ident, pkg_dir, title=item["title"], language=item["language"])
        except RepubError as exc:
            raise WorkflowError(str(exc), exc.status) from exc
        if result.get("staged_locally") and result.get("local_path"):
            raw_dir = self.item_dir(item["id"]) / "raw"
            if raw_dir.exists() and any(raw_dir.iterdir()):
                dst_raw = Path(result["local_path"]) / "raw"
                try:
                    same_raw = raw_dir.resolve() == dst_raw.resolve()
                except OSError:
                    same_raw = raw_dir == dst_raw
                if not same_raw:
                    if dst_raw.exists():
                        shutil.rmtree(dst_raw)
                    shutil.copytree(raw_dir, dst_raw)
        repub_job_id = str(result.get("job_id") or "")
        repub_state = str(result.get("repub_state") or ("pending" if result.get("submitted") else "local_queued"))
        self.store.set_repub_status(item["id"], repub_job_id=repub_job_id, repub_state=repub_state)
        if result.get("submitted"):
            self._clear_pending_online(item, "repub_upload")
            self._event(item, "repub_submitted", actor)
        self._notify_mantapa(item["id"], immediate=True)
        return result

    def sync_repub_status(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("upload_queued", "under_correction"), "check Repub status")
        try:
            status = self.repub.status(identifier, job_id=item.get("repub_job_id") or None)
        except RepubError as exc:
            raise WorkflowError(str(exc), exc.status) from exc
        repub_state = status.get("repub_state") or ""
        job_id = str(status.get("job_id") or item.get("repub_job_id") or "")
        if repub_state == "under_correction":
            notes = {}
            try:
                jobs = self.repub.list_corrections(identifier)
                if jobs:
                    notes = {str(k): str(v) for k, v in (jobs[0].get("correction_notes") or {}).items()}
                    if not job_id and jobs[0].get("job_id"):
                        job_id = str(jobs[0]["job_id"])
            except RepubError as exc:
                raise WorkflowError(str(exc), exc.status) from exc
            self.store.set_repub_status(item["id"], repub_job_id=job_id, repub_state="under_correction",
                                        correction_notes=json.dumps(notes))
            if item["state"] != "under_correction":
                self.store.set_repub_status(item["id"], corrected_leaves="[]")
                self.store.set_state(item["id"], "under_correction")
                self._event(item, "corrections_requested", actor)
                self._notify_mantapa(item["id"], immediate=True)
        elif repub_state:
            self.store.set_repub_status(item["id"], repub_job_id=job_id, repub_state=repub_state)
            if item["state"] == "under_correction":
                self.store.set_repub_status(item["id"], correction_notes="{}", corrected_leaves="[]")
                self.store.set_state(item["id"], "upload_queued")
                self._notify_mantapa(item["id"], immediate=True)
            if repub_state != item.get("repub_state"):
                self._event(item, f"repub_{repub_state}", actor)
                self._notify_mantapa(item["id"], immediate=True)
        return self.get_item(identifier)

    def submit_corrections(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("under_correction",), "submit corrections")
        corrected = sorted(set(int(n) for n in self._decode_json_field(item.get("corrected_leaves"), [])))
        if not corrected:
            raise WorkflowError("Retake at least one leaf before submitting corrections")
        self._wait_jp2(identifier)
        pkg_dir = self.item_dir(identifier) / "package"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        corr_zip = pkg_dir / f"{identifier}_corrections.zip"
        with zipfile.ZipFile(corr_zip, "w", zipfile.ZIP_STORED) as zf:
            for leaf_number in corrected:
                src = self._capture_path(identifier, leaf_number)
                jp2 = self._jp2_path(identifier, leaf_number)
                if not jp2_is_fresh(src, jp2):
                    jp2.parent.mkdir(parents=True, exist_ok=True)
                    convert_to_jp2(src, jp2, self.s.jp2_ratio)
                zf.write(jp2, arcname=f"{leaf_number:04d}.jp2")
        try:
            res = self.repub.submit_corrections(identifier, corr_zip)
        except RepubError as exc:
            if exc.status < 500:
                raise WorkflowError(str(exc), exc.status) from exc
            local_dir = self.local_books_dir() / identifier
            local_dir.mkdir(parents=True, exist_ok=True)
            dest = local_dir / corr_zip.name
            shutil.copy2(corr_zip, dest)
            self._upsert_pending_online(
                item,
                "repub_corrections",
                label="Repub corrections upload",
                reason=f"Corrections staged at {dest} — waiting for Repub connection",
                error=str(exc),
                extra={"leaves": corrected},
            )
            self._event(item, "online_task_queued (repub_corrections)", actor)
            return {
                "submitted": False, "repub_state": "local_queued", "staged_locally": True,
                "local_path": str(dest), "leaves": corrected, "kept_open": True,
                "detail": f"Repub unreachable ({exc}) — corrections saved locally and kept open until connection returns.",
            }
        repub_job_id = str(res.get("job_id") or item.get("repub_job_id") or "")
        repub_state = str(res.get("repub_state") or ("pending" if res.get("submitted") else ""))
        self.store.set_repub_status(item["id"], repub_job_id=repub_job_id, repub_state=repub_state,
                                    correction_notes="{}", corrected_leaves="[]")
        self._clear_pending_online(item, "repub_corrections")
        self.store.set_state(item["id"], "upload_queued")
        self._event(item, "corrections_submitted", actor)
        self._clear_transient_dirs(item["id"], "upright", "retakes")
        self._notify_mantapa(item["id"], immediate=True)
        return {**res, "leaves": corrected}

    def process_pending_online(self, identifier: str | None = None, *, actor: dict | None = None) -> dict:
        """Retry internet-dependent tasks on open items once connection is available."""
        if identifier:
            rows = [self._item(identifier)]
        else:
            rows = self.store.items_with_pending_online()
        checked = 0
        resolved: list[dict] = []
        still_open: list[dict] = []
        for item in rows:
            ident = item["identifier"]
            tasks = self._decode_pending_online(item)
            if not tasks and item.get("repub_state") == "local_queued" and isinstance(self.repub, RepubApiClient):
                tasks = [{"type": "repub_upload", "label": "Repub upload", "isbn": ""}]
            if not tasks:
                continue
            checked += 1
            for task in tasks:
                ttype = task.get("type")
                if ttype == "isbn_lookup":
                    try:
                        res = self.extract_metadata(
                            ident,
                            lookup_isbn=True,
                            isbn_override=task.get("isbn") or item.get("isbn") or "",
                            run_ocr=False,
                            quiet_if_empty=True,
                            actor=actor,
                        )
                        still = any(t.get("type") == "isbn_lookup" for t in res["item"].get("pending_online", []))
                        if not still:
                            resolved.append({"identifier": ident, "task": "isbn_lookup",
                                             "chosen_isbn": res["suggestion"].get("chosen_isbn", "")})
                            self._event(item, "isbn_lookup_completed", actor)
                        else:
                            still_open.append({"identifier": ident, "task": "isbn_lookup"})
                    except Exception as exc:
                        still_open.append({"identifier": ident, "task": "isbn_lookup", "error": str(exc)})
                elif ttype == "repub_upload":
                    if not isinstance(self.repub, RepubApiClient) or item.get("repub_job_id"):
                        if not isinstance(self.repub, RepubApiClient):
                            still_open.append({"identifier": ident, "task": "repub_upload", "error": "Repub URL not configured"})
                        continue
                    try:
                        up = self.retry_upload(ident, actor)
                        if up.get("submitted"):
                            resolved.append({"identifier": ident, "task": "repub_upload", "job_id": up.get("job_id", "")})
                        else:
                            still_open.append({"identifier": ident, "task": "repub_upload"})
                    except WorkflowError as exc:
                        self._upsert_pending_online(
                            self._item(ident), "repub_upload", label="Repub upload",
                            reason="Still waiting for Repub connection", error=str(exc),
                        )
                        still_open.append({"identifier": ident, "task": "repub_upload", "error": str(exc)})
                elif ttype == "repub_corrections":
                    if not isinstance(self.repub, RepubApiClient):
                        still_open.append({"identifier": ident, "task": "repub_corrections", "error": "Repub URL not configured"})
                        continue
                    corr_dir = self._resolve_package_dir(item, filename=f"{ident}_corrections.zip", staged_first=True)
                    corr_zip = corr_dir / f"{ident}_corrections.zip"
                    if not corr_zip.exists():
                        self._clear_pending_online(item, "repub_corrections")
                        continue
                    try:
                        res = self.repub.submit_corrections(ident, corr_zip)
                        repub_job_id = str(res.get("job_id") or item.get("repub_job_id") or "")
                        repub_state = str(res.get("repub_state") or ("pending" if res.get("submitted") else ""))
                        self.store.set_repub_status(item["id"], repub_job_id=repub_job_id, repub_state=repub_state,
                                                    correction_notes="{}", corrected_leaves="[]")
                        self._clear_pending_online(item, "repub_corrections")
                        self.store.set_state(item["id"], "upload_queued")
                        self._event(item, "corrections_submitted", actor)
                        resolved.append({"identifier": ident, "task": "repub_corrections", "job_id": repub_job_id})
                    except RepubError as exc:
                        self._upsert_pending_online(
                            self._item(ident), "repub_corrections", label="Repub corrections upload",
                            reason="Still waiting for Repub connection", error=str(exc),
                        )
                        still_open.append({"identifier": ident, "task": "repub_corrections", "error": str(exc)})
        if resolved:
            for entry in resolved:
                if entry.get("identifier"):
                    self._notify_mantapa(entry["identifier"], immediate=True)
        return {"checked": checked, "resolved": resolved, "still_open": still_open}

    def history(self, identifier: str) -> list[dict]:
        return self.store.events(self._item(identifier)["id"])

    # ---- scan agents --------------------------------------------------------
    def setup_needed(self) -> bool:
        """A new standalone station: not connected to a portal, not locked to approved auth, and no agents yet."""
        if getattr(self.s, "require_approved_auth", False):
            return False
        return not self.portal.enrolled and self.store.count_operators() == 0

    def enroll_allowed(self) -> bool:
        """Whether first-run Portal enrollment is open (also allowed when require_approved_auth blocks local setup)."""
        return not self.portal.enrolled and self.store.count_operators() == 0

    def _managed_agents(self) -> None:
        if self.portal.enrolled:
            raise AuthError("Agents are managed in the central portal", 409)

    # ---- central portal ---------------------------------------------------------
    def portal_enroll(self, url: str, code: str) -> dict:
        try:
            return self.portal.enroll(url, code)
        except PortalError as exc:
            raise WorkflowError(str(exc), 422 if exc.status in (403, 422) else 502) from exc

    def portal_sync(self) -> dict:
        try:
            return self.portal.sync_now()
        except PortalError as exc:
            raise WorkflowError(str(exc), 409 if exc.status == 409 else 502) from exc

    def portal_disconnect(self) -> None:
        if not self.portal.enrolled:
            raise WorkflowError("This station is not connected to a portal")
        self.portal.disconnect()

    def setup_admin(self, username: str, name: str, password: str) -> tuple[dict, str]:
        """Create the first admin on a new station and sign them in. Refused once any agent exists,
        once the station is connected to a portal, or when require_approved_auth is enabled."""
        if getattr(self.s, "require_approved_auth", False):
            raise AuthError(
                "This station requires an approved SOK Mantapa account or OpenScribe Portal enrollment code.",
                403,
            )
        if not self.setup_needed():
            raise AuthError("This station is already set up. Sign in instead.", 409)
        op = self._new_agent(username, name, "admin", password)
        return op, self._start_session(op)

    def login(self, username: str, password: str, *, provider: str = "auto") -> tuple[dict, str]:
        username = (username or "").strip().lower()
        provider = str(provider or "auto").strip().lower()
        self.throttle.check(username)
        mantapa_enabled = bool(getattr(self, "mantapa", None) and self.mantapa.enabled)
        op = self.store.get_operator_by_username(username)
        op_allowed = bool(op and (
            (op["source"] == "sok_mantapa" and mantapa_enabled)
            or (self.portal.enrolled and op["source"] == "portal")
            or (not self.portal.enrolled)
        ))
        use_mantapa = mantapa_enabled and (
            provider == "sok_mantapa"
            or (provider == "auto" and ("@" in username) and not (op_allowed and op and op["source"] != "sok_mantapa"))
            or (provider == "auto" and (not op_allowed or (op and op["source"] == "sok_mantapa")))
        )
        if use_mantapa:
            try:
                mop = self.mantapa.authenticate_and_sync_operator(username, password or "", auth_mod=auth)
                self.throttle.succeeded(username)
                return mop, self._start_session(mop)
            except MantapaError as exc:
                if exc.status in (401, 403):
                    self.throttle.failed(username)
                    raise AuthError(str(exc), exc.status) from exc
                # Network/server unreachable: allow offline login from cached SOK Mantapa credentials
                if op and op.get("source") == "sok_mantapa" and op.get("active") and auth.verify_password(password or "", op["password_hash"]):
                    self.throttle.succeeded(username)
                    return op, self._start_session(op)
                raise AuthError(str(exc), 502) from exc
        if not op_allowed:
            op = None
        if not op or not auth.verify_password(password or "", op["password_hash"]):
            self.throttle.failed(username)
            raise AuthError("Wrong username or password")
        if not op["active"]:
            raise AuthError("This agent is deactivated. Ask a station admin.", 403)
        self.throttle.succeeded(username)
        return op, self._start_session(op)

    def _start_session(self, op: dict) -> str:
        token = auth.new_token()
        self.store.create_session(auth.token_hash(token), op["id"], self.s.session_hours)
        self.store.update_operator(op["id"], last_login=time.time())
        return token

    def session_agent(self, token: str | None) -> dict | None:
        return self.store.session_operator(auth.token_hash(token)) if token else None

    def logout(self, token: str | None) -> None:
        if token:
            self.store.delete_session(auth.token_hash(token))

    def list_agents(self) -> list[dict]:
        ops = self.store.list_operators()
        if self.portal.enrolled:
            ops = [op for op in ops if op["source"] == "portal"]
        return [{**auth.public(op), "source": op["source"]} for op in ops]

    def _new_agent(self, username: str, name: str, role: str, password: str) -> dict:
        username = auth.check_username(username)
        name = (name or "").strip()
        if not name:
            raise AuthError("Name is required", 422)
        if role not in auth.ROLES:
            raise AuthError(f"Role must be one of {', '.join(auth.ROLES)}", 422)
        auth.check_password_rules(password)
        if self.store.get_operator_by_username(username):
            raise AuthError(f"Username {username} is taken", 409)
        return self.store.create_operator(username=username, name=name, role=role,
                                          password_hash=auth.hash_password(password))

    def add_agent(self, username: str, name: str, role: str, password: str) -> dict:
        self._managed_agents()
        return auth.public(self._new_agent(username, name, role, password))

    def update_agent(self, op_id: int, fields: dict, actor: dict) -> dict:
        self._managed_agents()
        op = self.store.get_operator(op_id)
        if not op:
            raise AuthError("No such agent", 404)
        changes = {}
        if "name" in fields:
            if not str(fields["name"]).strip():
                raise AuthError("Name is required", 422)
            changes["name"] = str(fields["name"]).strip()
        if "role" in fields:
            if fields["role"] not in auth.ROLES:
                raise AuthError(f"Role must be one of {', '.join(auth.ROLES)}", 422)
            changes["role"] = fields["role"]
        if "active" in fields:
            changes["active"] = 1 if fields["active"] else 0
        if "password" in fields:
            auth.check_password_rules(fields["password"])
            changes["password_hash"] = auth.hash_password(fields["password"])
        if not changes:
            raise AuthError("Nothing to change", 422)
        loses_admin = op["role"] == "admin" and op["active"] and (
            changes.get("role", "admin") != "admin" or changes.get("active", 1) == 0)
        if loses_admin and self.store.count_operators(role="admin", active_only=True) <= 1:
            raise AuthError("A station needs at least one active admin", 409)
        if op["id"] == actor["id"] and changes.get("active") == 0:
            raise AuthError("You cannot deactivate yourself", 409)
        updated = self.store.update_operator(op_id, **changes)
        if changes.get("active") == 0 or "password_hash" in changes or "role" in changes:
            self.store.delete_operator_sessions(op_id)  # sign them out everywhere
        return auth.public(updated)

    def change_own_password(self, actor: dict, current: str, new: str, token: str) -> None:
        op = self.store.get_operator(actor["id"])
        if not auth.verify_password(current or "", op["password_hash"]):
            raise AuthError("Current password is wrong", 403)
        auth.check_password_rules(new)
        if op["source"] == "portal" and self.portal.enrolled:
            try:  # the portal holds the password; change it there so every station gets it
                new_hash = self.portal.change_password(op["username"], current, new)
            except PortalError as exc:
                raise AuthError("Change your password when the station can reach the portal "
                                f"({exc})" if exc.status >= 500 else str(exc), 503 if exc.status >= 500 else 403) from exc
            self.store.update_operator(op["id"], password_hash=new_hash)
        else:
            self.store.update_operator(op["id"], password_hash=auth.hash_password(new))
        self.store.delete_operator_sessions(op["id"], keep=auth.token_hash(token))  # other devices sign in again
