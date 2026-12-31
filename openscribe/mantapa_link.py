"""SOK Mantapa (`sok-remaster`) staff authentication and live scanning-activity sync.

Lets station operators sign in directly with their SOK Mantapa accounts (which also
marks their daily attendance and binds their scan-station session on Mantapa), and
continuously pushes/updates scanned book records in the background as pages are shot,
metadata/identifiers are edited, or packages are handed off to Repub.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode

from .config import clean_mantapa_url as normalize_mantapa_url

log = logging.getLogger("openscribe.mantapa")


class MantapaError(RuntimeError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _norm_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _norm_title(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(value or "").lower())).strip()


def match_mantapa_station(
    stations: list[dict],
    scanner_name: str,
    configured_id: str = "",
) -> dict | None:
    """Pick the best matching Mantapa scan station for this OpenScribe station."""
    if not stations:
        return None
    if configured_id:
        for st in stations:
            if str(st.get("id") or "") == str(configured_id):
                return st
    raw = str(scanner_name or "").strip().lower()
    short = raw.split(".", 1)[0] if raw else ""
    raw_n = _norm_name(raw)
    short_n = _norm_name(short)
    # 1. Exact lowercase name match
    for st in stations:
        sname = str(st.get("name") or "").strip().lower()
        if sname and (sname == raw or (short and sname == short)):
            return st
    # 2. Normalized alphanumeric match (e.g. ttscribe13 <-> TTScribe-13)
    if short_n or raw_n:
        for st in stations:
            sn = _norm_name(st.get("name") or "")
            if sn and sn in (raw_n, short_n):
                return st
    # 3. Substring fallback when unambiguous
    if short_n and len(short_n) >= 4:
        hits = [st for st in stations if short_n in _norm_name(st.get("name") or "") or _norm_name(st.get("name") or "") in short_n]
        if len(hits) == 1:
            return hits[0]
    return None


class MantapaClient:
    """HTTP wrapper around the sok-remaster FastAPI endpoints."""

    def __init__(self, base_url: str, *, http=None, timeout: float = 12.0):
        self.base_url = normalize_mantapa_url(base_url)
        self._http = http
        self._timeout = timeout

    def _client(self):
        if self._http is None:
            import httpx
            self._http = httpx.Client(timeout=self._timeout, follow_redirects=False)
        return self._http

    def _request(self, method: str, path: str, *, token: str | None = None, json_body: dict | None = None):
        if not self.base_url:
            raise MantapaError("SOK Mantapa URL is not configured", 409)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        url = f"{self.base_url}{path}"
        try:
            client = self._client()
            fn = getattr(client, method.lower())
            kwargs = {"headers": headers}
            if json_body is not None:
                kwargs["json"] = json_body
            resp = fn(url, **kwargs)
        except Exception as exc:
            raise MantapaError(f"Cannot reach SOK Mantapa at {self.base_url}: {exc.__class__.__name__}", 502) from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400:
            detail = data.get("detail") if isinstance(data, dict) else None
            raise MantapaError(str(detail or f"SOK Mantapa answered {resp.status_code}"), resp.status_code)
        return data

    def authenticate(self, email: str, password: str) -> dict:
        return self._request("POST", "/api/auth/login", json_body={"email": email, "password": password})

    def me(self, token: str) -> dict:
        return self._request("GET", "/api/auth/me", token=token)

    def list_scan_stations(self, token: str) -> list[dict]:
        data = self._request("GET", "/api/scan-stations", token=token)
        return data if isinstance(data, list) else []

    def select_station(self, token: str, station_id: str) -> dict:
        return self._request("POST", "/api/user-station/select", token=token, json_body={"station_id": station_id})

    def list_projects(self, token: str) -> list[dict]:
        data = self._request("GET", "/api/projects", token=token)
        return data if isinstance(data, list) else []

    def get_book_by_identifier(self, token: str, identifier: str) -> dict | None:
        try:
            return self._request("GET", f"/api/scanned-books/by-identifier/{quote(identifier, safe='')}", token=token)
        except MantapaError as exc:
            if exc.status == 404:
                return None
            raise

    def search_books(self, token: str, q: str, *, field: str = "", exact: bool = False, limit: int = 20) -> list[dict]:
        query_str = str(q or "").strip()
        if not query_str:
            return []
        params: dict[str, str] = {"q": query_str, "limit": str(limit)}
        if field:
            params["field"] = field
        if exact:
            params["exact"] = "true"
        data = self._request("GET", f"/api/scanned-books/search?{urlencode(params)}", token=token)
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return data["results"]
        return data if isinstance(data, list) else []

    def create_scanned_book(self, token: str, payload: dict) -> dict:
        return self._request("POST", "/api/scanned-books", token=token, json_body=payload)

    def update_scanned_book(self, token: str, book_id: str, payload: dict) -> dict:
        return self._request("PUT", f"/api/scanned-books/{quote(book_id, safe='')}", token=token, json_body=payload)

    def mark_pushed(self, token: str, book_id: str, target: str = "repub", pushed: bool = True) -> dict:
        return self._request(
            "POST",
            f"/api/scanned-books/{quote(book_id, safe='')}/pushed",
            token=token,
            json_body={"target": target, "pushed": bool(pushed)},
        )


class MantapaLink:
    """Asynchronous debounced synchronization controller between a Station and SOK Mantapa."""

    def __init__(self, station, http=None):
        self.station = station
        self._http = http
        self._lock = threading.RLock()
        self._cond = threading.Condition()
        self._pending_due: dict[str, float] = {}
        self._stop = False
        self._thread: threading.Thread | None = None
        self._client_url = ""
        self._client_obj: MantapaClient | None = None
        self._options_cache: dict = {}
        self.state_file = Path(self.station.root) / "mantapa.json"
        self._since = self._load_since()
        self.refresh_config()

    def _load_since(self) -> float:
        if not self.state_file.exists():
            return 0.0
        try:
            data = json.loads(self.state_file.read_text())
            return max(0.0, float(data.get("enabled_since") or 0.0))
        except Exception:
            return 0.0

    def _save_since(self, since: float) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        if since <= 0:
            self.state_file.unlink(missing_ok=True)
            return
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled_since": round(float(since), 6)}, indent=2))
        tmp.replace(self.state_file)

    def refresh_config(self) -> None:
        """Reset cached options and maintain the Mantapa activation timestamp."""
        self._options_cache = {}
        if not self.enabled:
            if self._since or self.state_file.exists():
                self._since = 0.0
                self._save_since(0.0)
            return
        if self._since <= 0:
            self._since = self._load_since()
        if self._since <= 0:
            self._since = time.time()
            self._save_since(self._since)

    @property
    def enabled_since(self) -> float:
        if not self.enabled:
            return 0.0
        if self._since <= 0:
            self.refresh_config()
        return self._since

    def _is_pre_mantapa(self, item: dict) -> bool:
        if item.get("sok_book_id") or item.get("sok_manual_id"):
            return False
        since = self.enabled_since
        if since <= 0:
            return False
        created_at = float(item.get("created_at") or 0.0)
        return created_at < since

    def _find_existing_book(self, client: MantapaClient, token: str, item: dict) -> tuple[dict | None, str]:
        """Check whether an item was already entered manually in SOK Mantapa (by identifier or title)."""
        ident = str(item.get("identifier") or "").strip()
        if ident:
            hit = client.get_book_by_identifier(token, ident)
            if hit and hit.get("id"):
                return hit, "identifier"
            old_ident = str(item.get("sok_synced_identifier") or "").strip()
            if old_ident and old_ident != ident:
                hit = client.get_book_by_identifier(token, old_ident)
                if hit and hit.get("id"):
                    return hit, "identifier"
            for row in client.search_books(token, ident, field="identifier", exact=True, limit=5):
                if row.get("id") and str(row.get("identifier") or "").strip().lower() == ident.lower():
                    return row, "identifier"
        title = str(item.get("title") or "").strip()
        norm_t = _norm_title(title)
        if len(norm_t) >= 5:
            norm_auth = _norm_title(item.get("creator") or "")
            matches = [
                row for row in client.search_books(token, title, limit=20)
                if row.get("id") and _norm_title(row.get("book_name") or row.get("title") or "") == norm_t
            ]
            if norm_auth and len(matches) > 1:
                auth_hits = [r for r in matches if _norm_title(r.get("author") or "") == norm_auth]
                if auth_hits:
                    matches = auth_hits
            if len(matches) == 1:
                return matches[0], "title"
            if len(matches) > 1 and not norm_auth:
                return matches[0], "title"
        return None, ""

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.station.s, "sok_portal_enabled", False) and normalize_mantapa_url(getattr(self.station.s, "sok_portal_url", "")))

    @property
    def base_url(self) -> str:
        return normalize_mantapa_url(getattr(self.station.s, "sok_portal_url", ""))

    def client(self) -> MantapaClient:
        url = self.base_url
        with self._lock:
            if self._client_obj is None or self._client_url != url:
                self._client_url = url
                self._client_obj = MantapaClient(url, http=self._http)
            return self._client_obj

    def public_config(self) -> dict:
        return {
            "enabled": self.enabled,
            "url": self.base_url,
            "station_id": str(getattr(self.station.s, "sok_portal_station_id", "") or ""),
            "station_name": str(getattr(self.station.s, "sok_portal_station_name", "") or ""),
            "project_id": str(getattr(self.station.s, "sok_portal_project_id", "") or ""),
            "project_name": str(getattr(self.station.s, "sok_portal_project_name", "") or ""),
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop = False

        def worker():
            while True:
                due_uids: list[str] = []
                with self._cond:
                    while not self._stop:
                        now = time.monotonic()
                        ready = [uid for uid, ts in self._pending_due.items() if ts <= now]
                        if ready:
                            for uid in ready:
                                del self._pending_due[uid]
                            due_uids = ready
                            break
                        if self._pending_due:
                            wait_s = max(0.05, min(self._pending_due.values()) - now)
                            self._cond.wait(timeout=wait_s)
                        else:
                            self._cond.wait(timeout=30.0)
                    if self._stop:
                        return
                for uid in due_uids:
                    if not self.enabled:
                        continue
                    try:
                        self.sync_book(uid)
                    except Exception as exc:
                        log.debug("Background Mantapa sync skipped for %s: %s", uid, exc)

        self._thread = threading.Thread(target=worker, name="mantapa-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()

    def request_book_sync(self, uid: str, *, immediate: bool = False, delay_s: float = 1.5) -> None:
        if not self.enabled or not uid:
            return
        store = self.station.store
        item = store.get_item_by_id(uid)
        if not item or item.get("state") == "identifier_assigned":
            return
        page_count = int(item.get("page_count") or 0)
        leaf_count = int(item.get("leaf_count") or 0)
        if page_count < 1 and leaf_count < 1:
            return
        if not item.get("sok_book_id"):
            if self._is_pre_mantapa(item):
                return
            op_user = str(item.get("operator") or "").strip().lower()
            owner_op = store.get_operator_by_username(op_user) if op_user else None
            if not owner_op or owner_op.get("source") != "sok_mantapa":
                return
        store.mark_sok_dirty(uid, True)
        if not (self._thread and self._thread.is_alive()):
            return
        eff_delay = float(delay_s)
        if not immediate and item.get("state") == "scribing" and item.get("sok_book_id"):
            eff_delay = max(eff_delay, 4.0)
        target_ts = time.monotonic() if immediate else (time.monotonic() + max(0.1, eff_delay))
        with self._cond:
            prev = self._pending_due.get(uid)
            if prev is None or target_ts < prev:
                self._pending_due[uid] = target_ts
            self._cond.notify_all()

    # ---- Auth & Station binding -----------------------------------------------
    def authenticate_and_sync_operator(self, email: str, password: str, *, auth_mod) -> dict:
        """Verify credentials against SOK Mantapa, cache operator locally for offline resilience, and select scan station."""
        clean_email = (email or "").strip().lower()
        if not clean_email or not password:
            raise MantapaError("Email and password are required", 401)
        ans = self.client().authenticate(clean_email, password)
        token = str(ans.get("access_token") or "")
        user = ans.get("user") or {}
        if not token or not user.get("email"):
            raise MantapaError("Invalid authentication response from SOK Mantapa", 502)
        uname = auth_mod.check_username(user["email"].strip().lower())
        role = "admin" if str(user.get("role") or "").lower() in ("admin", "manager") else "agent"
        joined_fl = " ".join(p for p in (str(user.get("first_name") or "").strip(), str(user.get("last_name") or "").strip()) if p)
        name = str(user.get("name") or user.get("full_name") or joined_fl or uname).strip() or uname
        pwhash = auth_mod.hash_password(password)
        store = self.station.store
        existing = store.get_operator_by_username(uname)
        if not existing:
            op = store.create_operator(
                username=uname, name=name, role=role, password_hash=pwhash,
                source="sok_mantapa", active=True,
            )
        else:
            store.update_operator(
                existing["id"], name=name, role=role, password_hash=pwhash,
                source="sok_mantapa", active=1,
            )
            op = store.get_operator(existing["id"])
        station_info = self._bind_station(token)
        store.update_operator_sok(
            op["id"],
            sok_user_id=str(user.get("id") or ""),
            sok_staff_id=str(user.get("staff_id") or ""),
            sok_centre_id=str(user.get("centre_id") or ""),
            sok_centre_name=str(user.get("centre_name") or ""),
            sok_token=token,
            sok_station_id=str((station_info or {}).get("id") or ""),
            sok_station_name=str((station_info or {}).get("name") or ""),
        )
        self._options_cache = {}
        # Queue any offline-accumulated dirty items owned by this operator when live worker is active
        if self._thread and self._thread.is_alive():
            for row in store.items_sok_dirty(limit=200):
                if (row.get("operator") or "").strip().lower() == uname:
                    self.request_book_sync(row["id"], immediate=True)
        return store.get_operator(op["id"])

    def _bind_station(self, token: str) -> dict | None:
        cfg_id = str(getattr(self.station.s, "sok_portal_station_id", "") or "").strip()
        try:
            stations = self.client().list_scan_stations(token)
            chosen = match_mantapa_station(stations, self.station.s.scanner, configured_id=cfg_id)
            if chosen and chosen.get("id"):
                self.client().select_station(token, chosen["id"])
                return chosen
        except Exception as exc:
            log.debug("Could not bind Mantapa scan station: %s", exc)
        return None

    def options_for_operator(self, op: dict | None) -> dict:
        """Fetch available scan stations and projects from SOK Mantapa for UI dropdowns."""
        cfg = self.public_config()
        if not self.enabled:
            return {**cfg, "stations": [], "projects": [], "signed_in": False, "error": "Not enabled"}
        token = str((op or {}).get("sok_token") or "")
        if not token:
            return {**cfg, "stations": [], "projects": [], "signed_in": False,
                    "error": "Sign in with a SOK Mantapa account to load stations & projects."}
        try:
            stations = self.client().list_scan_stations(token)
            projects = self.client().list_projects(token)
            matched = match_mantapa_station(stations, self.station.s.scanner, configured_id=cfg["station_id"])
            out = {
                **cfg,
                "signed_in": True,
                "stations": [{"id": s.get("id", ""), "name": s.get("name", ""), "centre_name": s.get("centre_name", "")} for s in stations if s.get("id")],
                "projects": [{"id": p.get("id", ""), "name": p.get("name", ""), "code": p.get("code", "")} for p in projects if p.get("id")],
                "auto_matched_station": {"id": matched.get("id", ""), "name": matched.get("name", "")} if matched else None,
                "error": "",
            }
            self._options_cache = out
            return out
        except MantapaError as exc:
            if exc.status == 401 and op and op.get("id"):
                self.station.store.update_operator_sok(op["id"], sok_token="")
            return {**cfg, "stations": [], "projects": [], "signed_in": exc.status != 401, "error": str(exc)}

    # ---- Book scanning activity sync -----------------------------------------
    @staticmethod
    def stage_for_item(item: dict) -> tuple[str, str]:
        """Map OpenScribe lifecycle state + destination to Mantapa scan stage code & label."""
        state = str(item.get("state") or "").strip()
        dest = str(item.get("destination") or "repub").strip().lower() or "repub"
        repub_state = str(item.get("repub_state") or "").strip().lower()
        if state == "ready_for_packaging":
            return ("review", "In Review · Ready to package")
        if state == "packaging":
            return ("packaging", "Packaging")
        if state == "packaging_completed":
            return ("packaged", "Packaged · Ready for IA" if dest == "ia" else "Packaged · Ready for Repub")
        if state == "under_correction":
            return ("under_correction", "Under correction")
        if state == "upload_queued":
            if dest == "ia" or repub_state == "ia_staged":
                return ("sent_ia", "Ready for Internet Archive")
            if repub_state == "local_queued" or not item.get("repub_job_id"):
                return ("staged_repub", "Staged locally · Repub / Research Desk")
            return ("sent_repub", "Sent to Repub / Research Desk")
        return (state or "scribing", "Scribing")

    def _book_payload(self, item: dict, op: dict | None) -> dict:
        page_count = int(item.get("page_count") or 0)
        leaf_count = int(item.get("leaf_count") or 0)
        pages = page_count if page_count > 0 else leaf_count
        dest = str(item.get("destination") or "repub").strip().lower()
        if dest not in ("repub", "ia"):
            dest = "repub"
        stage_code, stage_label = self.stage_for_item(item)
        proj_id = str(item.get("sok_project_id") or getattr(self.station.s, "sok_portal_project_id", "") or "").strip()
        station_id = str(
            (op or {}).get("sok_station_id")
            or getattr(self.station.s, "sok_portal_station_id", "")
            or ""
        ).strip()
        station_name = str(
            (op or {}).get("sok_station_name")
            or getattr(self.station.s, "sok_portal_station_name", "")
            or self.station.s.scanner
            or ""
        ).strip()
        leaves = self.station.store.list_leaves(item["id"])
        timing = self.station.compute_scan_timing(
            [lf.get("captured_at") for lf in leaves],
            page_count=pages,
            leaf_count=leaf_count or len(leaves),
        )
        payload = {
            "book_name": str(item.get("title") or item["identifier"]),
            "pages_scanned": max(1, pages),
            "leaf_count": leaf_count,
            "identifier": str(item["identifier"]),
            "material_type": "book",
            "scan_mode": self.station._item_scan_mode(item),
            "destination": dest,
            "scribe_state": str(item.get("state") or ""),
            "scan_stage": stage_code,
            "scan_stage_label": stage_label,
        }
        if item.get("ppi"):
            payload["ppi"] = int(item["ppi"])
        if float(item.get("book_width_mm") or 0) > 0 and float(item.get("book_height_mm") or 0) > 0:
            payload["book_width_mm"] = round(float(item["book_width_mm"]), 1)
            payload["book_height_mm"] = round(float(item["book_height_mm"]), 1)
        if timing["scan_seconds"] is not None:
            payload["scan_seconds"] = timing["scan_seconds"]
            payload["scan_span_seconds"] = timing["span_seconds"]
            payload["scan_minutes"] = round(timing["scan_seconds"] / 60.0, 1)
        if timing["pages_per_min"] is not None:
            payload["pages_per_minute"] = timing["pages_per_min"]
        if timing["first_captured_at"] is not None:
            payload["scan_started_at"] = timing["first_captured_at"]
        if timing["last_captured_at"] is not None and item.get("state") != "scribing":
            payload["scan_finished_at"] = timing["last_captured_at"]
        for src_k, dst_k in (
            ("creator", "author"),
            ("publisher", "publisher"),
            ("date", "published_year"),
            ("isbn", "isbn"),
            ("language", "language"),
            ("notes", "notes"),
        ):
            val = str(item.get(src_k) or "").strip()
            if val:
                payload[dst_k] = val
        if proj_id:
            payload["project_id"] = proj_id
        if station_id:
            payload["station_id"] = station_id
        if station_name:
            payload["station_name"] = station_name
        return payload

    def sync_book(self, uid_or_ident: str, *, actor: dict | None = None, allow_claim: bool = False) -> dict:
        """Create or update one book's live scan activity in SOK Mantapa."""
        if not self.enabled:
            return {"skipped": True, "reason": "disabled"}
        store = self.station.store
        item = store.get_item_by_id(uid_or_ident) or store.get_item(uid_or_ident)
        if not item:
            return {"skipped": True, "reason": "missing"}
        uid = item["id"]
        page_count = int(item.get("page_count") or 0)
        leaf_count = int(item.get("leaf_count") or 0)
        if page_count < 1 and leaf_count < 1:
            store.mark_sok_dirty(uid, False)
            return {"skipped": True, "reason": "no_pages_yet"}

        op_user = str(item.get("operator") or "").strip().lower()
        owner_op = store.get_operator_by_username(op_user) if op_user else None
        actor_user = str((actor or {}).get("username") or "").strip().lower()
        sok_book_id = str(item.get("sok_book_id") or "").strip()
        sok_manual_id = str(item.get("sok_manual_id") or "").strip()

        if sok_manual_id and not sok_book_id:
            store.set_sok_sync(uid, sok_dirty=0, sok_last_error="")
            return {
                "skipped": True,
                "reason": "already_on_mantapa",
                "matched_by": "cached",
                "existing": {"id": sok_manual_id, "identifier": item.get("sok_synced_identifier") or item["identifier"]},
            }

        if not sok_book_id and not allow_claim and self._is_pre_mantapa(item):
            store.set_sok_sync(uid, sok_dirty=0, sok_last_error="")
            return {
                "skipped": True,
                "reason": "predates_mantapa",
                "requires_claim": True,
                "owner": op_user,
                "error": "Book was created before SOK Mantapa was enabled — confirm manual sync to push it now.",
            }

        op = None
        is_foreign_actor = False
        if owner_op and owner_op.get("sok_token"):
            op = owner_op
        elif sok_book_id and actor and actor.get("sok_token") and (actor.get("role") == "admin" or actor_user == op_user):
            # Updating an existing Mantapa record preserves original scanned_by & scan_date server-side
            op = actor
            is_foreign_actor = bool(op_user and actor_user != op_user)
        elif not sok_book_id and allow_claim and actor and actor.get("sok_token"):
            # Manual single-book claim is permitted only for legacy non-Mantapa / unowned books
            if owner_op and owner_op.get("source") == "sok_mantapa" and op_user != actor_user:
                msg = f"Book belongs to {op_user} — only {op_user} can create it on SOK Mantapa."
                store.set_sok_sync(uid, sok_dirty=1, sok_last_error=msg)
                return {"synced": False, "error": msg, "status": 409}
            op = actor
        else:
            if not owner_op or owner_op.get("source") != "sok_mantapa":
                # Pre-Mantapa or local-account books are never auto-attributed to whichever Mantapa user is signed in
                store.set_sok_sync(uid, sok_dirty=0, sok_last_error="")
                return {
                    "skipped": True,
                    "reason": "local_owner",
                    "requires_claim": True,
                    "owner": op_user,
                    "error": f"Book belongs to local account '{op_user or 'unknown'}' — confirm claim to push under your Mantapa account.",
                }
            msg = f"Operator {op_user or 'unknown'} has no active SOK Mantapa session — sign in as {op_user or 'owner'} with SOK Mantapa to sync."
            store.set_sok_sync(uid, sok_dirty=1, sok_last_error=msg)
            return {"synced": False, "error": msg}

        token = str(op["sok_token"])
        if not op.get("sok_station_id"):
            st_info = self._bind_station(token)
            if st_info and st_info.get("id"):
                store.update_operator_sok(
                    op["id"],
                    sok_station_id=str(st_info["id"]),
                    sok_station_name=str(st_info.get("name") or ""),
                )
                op = store.get_operator(op["id"]) or op

        payload = self._book_payload(item, op)
        try:
            client = self.client()
            if not sok_book_id and allow_claim:
                existing, matched_by = self._find_existing_book(client, token, item)
                if existing and existing.get("id"):
                    store.set_sok_sync(
                        uid,
                        sok_manual_id=str(existing["id"]),
                        sok_synced_pages=int(existing.get("pages_scanned") or payload["pages_scanned"]),
                        sok_synced_identifier=str(existing.get("identifier") or item["identifier"]),
                        sok_synced_at=time.time(),
                        sok_dirty=0,
                        sok_last_error="",
                    )
                    return {
                        "skipped": True,
                        "reason": "already_on_mantapa",
                        "matched_by": matched_by,
                        "existing": {
                            "id": str(existing["id"]),
                            "identifier": str(existing.get("identifier") or ""),
                            "book_name": str(existing.get("book_name") or existing.get("title") or ""),
                            "pages_scanned": existing.get("pages_scanned"),
                            "scan_date": existing.get("scan_date") or "",
                            "scanned_by_name": existing.get("scanned_by_name") or "",
                        },
                    }
            if sok_book_id:
                try:
                    client.update_scanned_book(token, sok_book_id, payload)
                except MantapaError as exc:
                    if exc.status == 404 and not is_foreign_actor:
                        sok_book_id = ""
                    else:
                        raise
            if not sok_book_id:
                try:
                    created = client.create_scanned_book(token, payload)
                    sok_book_id = str(created.get("id") or "")
                except MantapaError as exc:
                    if exc.status == 400 and "already exists" in str(exc).lower():
                        prev = (
                            client.get_book_by_identifier(token, item["identifier"])
                            or (
                                client.get_book_by_identifier(token, item["sok_synced_identifier"])
                                if item.get("sok_synced_identifier") else None
                            )
                        )
                        if prev and prev.get("id"):
                            sok_book_id = str(prev["id"])
                            client.update_scanned_book(token, sok_book_id, payload)
                        else:
                            raise
                    else:
                        raise

            dest = payload["destination"]
            repub_pushed = int(item.get("sok_repub_pushed") or 0)
            ia_pushed = int(item.get("sok_ia_pushed") or 0)
            is_pushed_repub = bool(
                dest == "repub"
                and (
                    item.get("repub_job_id")
                    or (item.get("state") == "upload_queued" and item.get("repub_state") not in ("", "local_queued", "ia_staged"))
                )
            )
            is_pushed_ia = bool(
                dest == "ia"
                and item.get("state") == "upload_queued"
            )
            if sok_book_id and is_pushed_repub and not repub_pushed:
                try:
                    client.mark_pushed(token, sok_book_id, target="repub", pushed=True)
                    repub_pushed = 1
                except MantapaError as exc:
                    log.debug("Mantapa mark_pushed(repub) skipped for %s: %s", item["identifier"], exc)
            if sok_book_id and is_pushed_ia and not ia_pushed:
                try:
                    client.mark_pushed(token, sok_book_id, target="ia", pushed=True)
                    ia_pushed = 1
                except MantapaError as exc:
                    log.debug("Mantapa mark_pushed(ia) skipped for %s: %s", item["identifier"], exc)

            now = time.time()
            store.set_sok_sync(
                uid,
                sok_book_id=sok_book_id,
                sok_synced_pages=payload["pages_scanned"],
                sok_synced_identifier=item["identifier"],
                sok_synced_at=now,
                sok_repub_pushed=repub_pushed,
                sok_ia_pushed=ia_pushed,
                sok_synced_stage=payload["scan_stage"],
                sok_dirty=0,
                sok_last_error="",
            )
            return {
                "synced": True,
                "sok_book_id": sok_book_id,
                "pages_scanned": payload["pages_scanned"],
                "destination": dest,
                "scan_stage": payload["scan_stage"],
            }
        except MantapaError as exc:
            if exc.status == 401 and op.get("id"):
                store.update_operator_sok(op["id"], sok_token="")
            store.set_sok_sync(uid, sok_dirty=1, sok_last_error=str(exc)[:240])
            return {"synced": False, "error": str(exc), "status": exc.status}

    def sync_pending(self, *, actor: dict | None = None) -> dict:
        """Retry only books marked dirty during Mantapa-enabled scanning (never backfill pre-Mantapa history)."""
        if not self.enabled:
            return {"enabled": False, "synced": 0, "failed": 0, "pending": 0}
        store = self.station.store
        dirty_rows = store.items_sok_dirty(limit=200)
        synced = 0
        failed = 0
        skipped = 0
        errors: list[str] = []
        for row in dirty_rows:
            res = self.sync_book(row["id"], actor=actor, allow_claim=False)
            if res.get("synced"):
                synced += 1
            elif res.get("skipped"):
                skipped += 1
            else:
                failed += 1
                if res.get("error"):
                    errors.append(f"{row['identifier']}: {res['error']}")
        remaining = len(store.items_sok_dirty(limit=500))
        return {"enabled": True, "synced": synced, "failed": failed, "skipped": skipped, "pending": remaining, "errors": errors[:10]}

    def sync_earlier_books(
        self,
        *,
        actor: dict | None = None,
        date_from: str = "",
        date_to: str = "",
        check_only: bool = True,
    ) -> dict:
        """Check pre-Mantapa books against Mantapa first; skip any already entered manually and sync only missing ones."""
        if not self.enabled:
            return {"enabled": False, "checked": 0, "already_on_mantapa": [], "to_sync": [], "synced": [], "skipped_other_owner": [], "failed": []}
        if not actor or not actor.get("sok_token"):
            raise MantapaError("Sign in with a SOK Mantapa account before checking or syncing earlier books.", 401)
        token = str(actor["sok_token"])
        actor_user = str(actor.get("username") or "").strip().lower()
        d_from = str(date_from or "").strip()
        d_to = str(date_to or "").strip()
        store = self.station.store
        client = self.client()

        since = self.enabled_since
        candidates = []
        for row in store.list_items():
            if row.get("sok_book_id") or int(row.get("page_count") or 0) < 1:
                continue
            created_ts = float(row.get("created_at") or 0.0)
            if since > 0 and created_ts >= since and not row.get("sok_manual_id"):
                continue
            day_str = datetime.fromtimestamp(created_ts).strftime("%Y-%m-%d") if created_ts else ""
            if d_from and day_str and day_str < d_from:
                continue
            if d_to and day_str and day_str > d_to:
                continue
            candidates.append(row)

        already: list[dict] = []
        to_sync: list[dict] = []
        synced: list[dict] = []
        skipped_owner: list[dict] = []
        failed: list[dict] = []

        for row in candidates:
            entry_base = {
                "id": row["id"],
                "identifier": row["identifier"],
                "title": row["title"],
                "pages": int(row.get("page_count") or 0),
                "operator": row.get("operator") or "",
                "created_date": datetime.fromtimestamp(float(row.get("created_at") or 0)).strftime("%Y-%m-%d") if row.get("created_at") else "",
            }
            if row.get("sok_manual_id"):
                already.append({
                    **entry_base,
                    "matched_by": "cached",
                    "existing_id": row["sok_manual_id"],
                    "existing_identifier": row.get("sok_synced_identifier") or row["identifier"],
                })
                continue
            try:
                existing, matched_by = self._find_existing_book(client, token, row)
            except MantapaError as exc:
                failed.append({**entry_base, "error": str(exc)})
                continue
            if existing and existing.get("id"):
                store.set_sok_sync(
                    row["id"],
                    sok_manual_id=str(existing["id"]),
                    sok_synced_pages=int(existing.get("pages_scanned") or entry_base["pages"]),
                    sok_synced_identifier=str(existing.get("identifier") or row["identifier"]),
                    sok_synced_at=time.time(),
                    sok_dirty=0,
                    sok_last_error="",
                )
                already.append({
                    **entry_base,
                    "matched_by": matched_by,
                    "existing_id": str(existing["id"]),
                    "existing_identifier": str(existing.get("identifier") or ""),
                    "existing_scan_date": str(existing.get("scan_date") or ""),
                    "existing_scanned_by": str(existing.get("scanned_by_name") or ""),
                })
                continue

            op_user = str(row.get("operator") or "").strip().lower()
            owner_op = store.get_operator_by_username(op_user) if op_user else None
            if owner_op and owner_op.get("source") == "sok_mantapa" and op_user != actor_user and not owner_op.get("sok_token"):
                skipped_owner.append({**entry_base, "reason": f"Owned by {op_user}"})
                continue

            if check_only:
                to_sync.append(entry_base)
            else:
                res = self.sync_book(row["id"], actor=actor, allow_claim=True)
                if res.get("synced"):
                    synced.append({**entry_base, "sok_book_id": res.get("sok_book_id", "")})
                elif res.get("reason") == "already_on_mantapa":
                    already.append({**entry_base, "matched_by": res.get("matched_by", "identifier")})
                elif res.get("status") == 409:
                    skipped_owner.append({**entry_base, "reason": res.get("error", "")})
                else:
                    failed.append({**entry_base, "error": res.get("error") or res.get("reason") or "Sync failed"})

        return {
            "enabled": True,
            "check_only": bool(check_only),
            "checked": len(candidates),
            "already_on_mantapa": already,
            "to_sync": to_sync,
            "synced": synced,
            "skipped_other_owner": skipped_owner,
            "failed": failed,
        }

    def status(self, op: dict | None = None) -> dict:
        cfg = self.public_config()
        dirty = len(self.station.store.items_sok_dirty(limit=500)) if self.enabled else 0
        return {
            **cfg,
            "pending_books": dirty,
            "operator_signed_in": bool(op and op.get("source") == "sok_mantapa" and op.get("sok_token")),
            "operator_centre": str((op or {}).get("sok_centre_name") or ""),
            "operator_station": str((op or {}).get("sok_station_name") or ""),
        }
