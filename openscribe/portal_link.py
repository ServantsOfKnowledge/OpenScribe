"""The station's connection to a central OpenScribe portal.

Connect once with the portal's address and a one-time enrollment code from the portal. After
that, one sync call (every 30 seconds, and after an admin presses Sync now):

  sends    a heartbeat (version, camera status, JP2 queue), the books that changed and the
           status events since the last sync
  gets     the station's central settings (identity, packaging, page-type rules, new-book
           defaults, sign-in length), the active collection sets, and the agents allowed here

The last answer is cached in <data>/portal_config.json, so a station that restarts while the
network is down still has its settings, collection sets and agents, and agents sign in from
those cached password hashes. Books and events that could not be sent wait for the next sync:
the cursors in <data>/portal.json only move when the portal acknowledges them.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from . import auth
from .auth import AuthError
from .cameras.gphoto2_driver import release_macos_ptp
from .diagnostics import collect_diagnostics, detect_all_cameras, pull_all_camera_configs
from .packager import classify_book_size

log = logging.getLogger("openscribe.portal")
STATE_FILE = "portal.json"
CACHE_FILE = "portal_config.json"
SETS_FILE = "collection_sets.json"
ONLINE_WITHIN = 90  # seconds since the last good sync for the station to count as online


class PortalError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class PortalLink:
    def __init__(self, station, http=None):
        self.station = station
        self.root = Path(station.root)
        self._http = http  # anything with .post(url, json=..., headers=...) returning a response; tests pass the portal's TestClient
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._upd_lock = threading.Lock()
        self._upd_waiting = False
        self.state = self._read(STATE_FILE) or {}
        cached = self._read(CACHE_FILE)
        if self.enrolled and cached:
            self._apply(cached, startup=True)  # offline start: last known settings, sets and agents

    # ---- files ----------------------------------------------------------------
    def _read(self, name: str) -> dict | None:
        path = self.root / name
        try:
            return json.loads(path.read_text()) if path.exists() else None
        except (OSError, ValueError):
            log.warning("Could not read %s; ignoring it", path)
            return None

    def _write(self, name: str, data) -> None:
        path = self.root / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)

    def _save_state(self) -> None:
        self._write(STATE_FILE, self.state)

    @property
    def enrolled(self) -> bool:
        return bool(self.state.get("token"))

    def status(self) -> dict:
        last = self.state.get("last_sync")
        store = self.station.store
        open_items = store.items_with_pending_online()
        books_through = float(self.state.get("books_through") or 0)
        unsynced = len(store.items_updated_since(books_through, limit=2000)) if self.enrolled else 0
        staged = sum(1 for b in store.list_items() if self.station._is_local_staged(b["identifier"]))
        return {"enrolled": self.enrolled, "url": self.state.get("url"), "station": self.state.get("station_name"),
                "center": self.state.get("center"), "last_sync": last, "last_error": self.state.get("last_error"),
                "online": bool(self.enrolled and last and time.time() - last < ONLINE_WITHIN and not self.state.get("last_error")),
                "revoked": bool(self.state.get("revoked")),
                "pending_online_books": len(open_items),
                "unsynced_books": unsynced,
                "local_staged_books": staged,
                "maintenance": self.station.maintenance_status()}

    # ---- http -----------------------------------------------------------------
    def _client(self):
        if self._http is None:
            import httpx
            self._http = httpx.Client(timeout=20, follow_redirects=False)
        return self._http

    def _post(self, path: str, body: dict, token: str | None = None, url: str | None = None) -> dict:
        base = (url or self.state.get("url") or "").rstrip("/")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            resp = self._client().post(base + path, json=body, headers=headers)
        except Exception as exc:  # network down, DNS, TLS, timeout
            raise PortalError(f"Cannot reach the portal at {base}: {exc.__class__.__name__}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400:
            raise PortalError(data.get("detail") or f"Portal answered {resp.status_code}", resp.status_code)
        return data

    # ---- connect and disconnect ------------------------------------------------
    def enroll(self, url: str, code: str) -> dict:
        url = (url or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise PortalError("Portal address must start with http:// or https://", 422)
        if not (code or "").strip():
            raise PortalError("Enter the enrollment code from the portal", 422)
        answer = self._post("/api/station/enroll", {"code": code, "client": {"version": self.station.s.software}}, url=url)
        with self._lock:
            self.state = {"url": url, "token": answer["station_token"], "station_id": answer["station"]["id"],
                          "station_name": answer["station"]["name"], "connected_at": time.time(),
                          "events_through": 0, "books_through": 0}
            self._save_state()
        self.sync_now()
        return self.status()

    def disconnect(self) -> None:
        """Run on its own again. Agents from the portal become local agents, so they can still sign in."""
        with self._lock:
            for path in (self.root / STATE_FILE, self.root / CACHE_FILE):
                path.unlink(missing_ok=True)
            self.state = {}
            store = self.station.store
            for op in store.list_operators():
                if op["source"] == "portal":
                    store.update_operator(op["id"], source="local")
            self.station.s.managed = False
            self.station.s.save()  # station.json now carries the central values too

    # ---- sync -----------------------------------------------------------------
    def _serialize_book(self, b: dict, *, op_names: dict[str, str] | None = None) -> dict:
        st, store = self.station, self.station.store
        pending = st._decode_pending_online(b)
        local_staged = st._is_local_staged(b["identifier"])
        ms = st._decode_json_field(b.get("metadata_suggestion"), {})
        book_size = classify_book_size(
            b.get("book_width_mm", 0), b.get("book_height_mm", 0), b.get("book_size_source", "")
        )
        leaves = store.list_leaves(b["id"])
        timing = st.compute_scan_timing(
            [l.get("captured_at") for l in leaves],
            page_count=b.get("page_count", b["leaf_count"]),
            leaf_count=b["leaf_count"],
        )
        threshold = float(st.s.blur_threshold or 0)
        qa_flagged = 0
        for leaf in leaves:
            notes = st._decode_json_field(leaf.get("qa_notes"), [])
            blurry = bool(threshold > 0 and 0 <= float(leaf.get("blur_score", -1)) < threshold)
            if notes or blurry:
                qa_flagged += 1
        return {
            "item_uuid": b["id"],
            "identifier": b["identifier"],
            "title": b["title"],
            "creator": b.get("creator", ""),
            "publisher": b.get("publisher", ""),
            "date": b.get("date", ""),
            "language": b.get("language", ""),
            "volume": b.get("volume", ""),
            "isbn": b.get("isbn", ""),
            "notes": b.get("notes", ""),
            "page_progression": b.get("page_progression", "lr"),
            "collection_set": b["collection_set"],
            "operator": b["operator"],
            "operator_name": (op_names or {}).get(str(b.get("operator") or "").strip().lower(), ""),
            "state": b["state"],
            "leaf_count": b["leaf_count"],
            "page_count": b.get("page_count", b["leaf_count"]),
            "repub_job_id": b.get("repub_job_id", ""),
            "repub_state": b.get("repub_state", ""),
            "rights_status": b.get("rights_status", ""),
            "rights_noindex": bool(b.get("rights_noindex")),
            "rights_printdisabled": bool(b.get("rights_printdisabled")),
            "rights_note": b.get("rights_note", ""),
            "license_url": b.get("license_url", ""),
            "rights_statement": b.get("rights_statement", ""),
            "rights_decided_by": b.get("rights_decided_by", ""),
            "rights_decided_at": b.get("rights_decided_at"),
            "book_size": book_size,
            "ppi": b.get("ppi"),
            "scan_mode": st._item_scan_mode(b),
            "pending_online": pending,
            "kept_open": bool(pending or b.get("repub_state") == "local_queued"),
            "local_staged": local_staged,
            "metadata_status": str(ms.get("status") or ""),
            "qa_flagged_count": qa_flagged,
            "scan_seconds": timing["scan_seconds"],
            "scan_span_seconds": timing["span_seconds"],
            "raw_pruned_at": b.get("raw_pruned_at"),
            "local_pruned_at": b.get("local_pruned_at"),
            "created_at": b["created_at"],
            "updated_at": b["updated_at"],
        }

    def record_deleted_book(self, item_uuid: str, identifier: str) -> None:
        """Queue a deleted-book tombstone so Portal removes deleted/test items on next sync."""
        if not self.enrolled:
            return
        uid = str(item_uuid or "").strip()
        ident = str(identifier or "").strip()
        if not (uid or ident):
            return
        with self._lock:
            pending = [
                d for d in (self.state.get("deleted_books") or [])
                if isinstance(d, dict) and not ((uid and d.get("item_uuid") == uid) or (ident and d.get("identifier") == ident))
            ]
            pending.append({"item_uuid": uid, "identifier": ident, "ts": time.time()})
            self.state["deleted_books"] = pending[-200:]
            self._save_state()

    def request_sync(self) -> None:
        """Wake the background sync thread immediately when live syncing is active."""
        if self.enrolled and self._thread and self._thread.is_alive():
            self._wake.set()

    def _payload(self) -> dict:
        st, store = self.station, self.station.store
        by_id: dict[str, dict] = {}
        all_items = store.list_items()
        for b in store.items_updated_since(self.state.get("books_through", 0)):
            by_id[b["identifier"]] = b
        for b in store.items_with_pending_online():
            by_id.setdefault(b["identifier"], b)
        resync_set = {str(x) for x in (self.state.get("resync_uuids") or []) if x}
        if resync_set:
            for b in all_items:
                if b["id"] in resync_set or b["identifier"] in resync_set:
                    by_id.setdefault(b["identifier"], b)
        op_names = {
            str(o.get("username") or "").strip().lower(): str(o.get("name") or "").strip()
            for o in store.list_operators()
            if o.get("username") and str(o.get("name") or "").strip()
        }
        books = [self._serialize_book(b, op_names=op_names) for b in sorted(by_id.values(), key=lambda x: x["updated_at"])]
        events = store.events_since(self.state.get("events_through", 0))
        book_index = [
            {"item_uuid": str(b.get("id") or ""), "identifier": str(b["identifier"]), "updated_at": float(b.get("updated_at") or 0)}
            for b in all_items
        ]
        renames = store.rename_events()
        deleted_books = [dict(d) for d in (self.state.get("deleted_books") or []) if isinstance(d, dict)]
        try:
            cameras = st.rig.status()
        except Exception as exc:  # a camera check must never stop the sync
            cameras = [{"role": "?", "ok": False, "detail": str(exc)}]
        with st._jobs_lock:
            queued = sum(1 for f in st._jobs.values() if not f.done())
        try:
            diagnostics = collect_diagnostics(st, cameras=cameras)
        except Exception as exc:
            diagnostics = {"error": str(exc)}
        offline_summary = {
            "kept_open_count": len(store.items_with_pending_online()),
            "local_staged_count": sum(1 for b in all_items if st._is_local_staged(b["identifier"])),
            "unsynced_events_count": len(events),
        }
        return {"version": st.s.software, "station_time": time.time(), "cameras": cameras,
                "queue": {"jp2_pending": queued}, "books": books, "events": events,
                "operator_names": op_names,
                "book_index": book_index, "renames": renames, "deleted_books": deleted_books,
                "books_through": self.state.get("books_through", 0), "diagnostics": diagnostics,
                "offline_summary": offline_summary}

    def sync_now(self, _run_commands: bool = True, _allow_resync: bool = True) -> dict:
        if not self.enrolled:
            raise PortalError("This station is not connected to a portal", 409)
        commands = []
        resync_needed = []
        with self._lock:
            payload = self._payload()
            sent_resync = {str(x) for x in (self.state.get("resync_uuids") or []) if x}
            sent_deleted = {
                (str(d.get("item_uuid") or ""), str(d.get("identifier") or ""))
                for d in (payload.get("deleted_books") or [])
            }
            try:
                answer = self._post("/api/station/sync", payload, token=self.state["token"])
            except PortalError as exc:
                self.state["last_error"] = str(exc)
                if exc.status == 401:
                    self.state["revoked"] = True
                self._save_state()
                raise
            acks = answer.get("acks", {})
            self.state["events_through"] = max(self.state.get("events_through", 0), int(acks.get("events_through") or 0))
            self.state["books_through"] = max(self.state.get("books_through", 0), float(acks.get("books_through") or 0))
            if sent_deleted:
                self.state["deleted_books"] = [
                    d for d in (self.state.get("deleted_books") or [])
                    if (str(d.get("item_uuid") or ""), str(d.get("identifier") or "")) not in sent_deleted
                ]
            resync_needed = [str(x) for x in (acks.get("resync_uuids") or []) if x and str(x) not in sent_resync]
            self.state["resync_uuids"] = resync_needed[:200]
            prev_maint = bool((self.state.get("maintenance") or {}).get("enabled"))
            raw_maint = answer.get("maintenance") if isinstance(answer.get("maintenance"), dict) else {}
            maint_clean = {
                "enabled": bool(raw_maint.get("enabled", False)),
                "reason": str(raw_maint.get("reason") or ""),
                "started_at": raw_maint.get("started_at"),
                "started_by": str(raw_maint.get("started_by") or ""),
                "auto_for_update": bool(raw_maint.get("auto_for_update", False)),
                "ttl_s": float(raw_maint.get("ttl_s") or 0.0),
            }
            self.state.update(last_sync=time.time(), last_error=None, revoked=False,
                              station_name=answer["station"]["name"], center=answer["station"].get("center"),
                              maintenance=maint_clean)
            self._write(CACHE_FILE, answer)
            self._apply(answer)
            self._save_state()
            if prev_maint and not maint_clean["enabled"] and hasattr(self.station, "archive_sync"):
                self.station.archive_sync.wake()
            if _run_commands:
                commands = list(answer.get("commands") or [])
        if resync_needed and _allow_resync:
            try:
                self.sync_now(_run_commands=False, _allow_resync=False)
            except Exception as exc:
                log.info("Follow-up portal resync failed: %s", exc)
        if _run_commands:
            ran = bool(maint_clean["enabled"] != prev_maint)
            cameras_update = answer.get("cameras_update")
            if isinstance(cameras_update, dict) and cameras_update:
                try:
                    self.station.update_station({"cameras": cameras_update})
                    ran = True
                except Exception as exc:
                    log.warning("Could not apply portal camera update: %s", exc)
            pending_restart: tuple[str, str] | None = None
            for cmd in commands:
                cmd_name = cmd.get("command") if isinstance(cmd, dict) else str(cmd)
                if cmd_name == "release_usb":
                    release_macos_ptp()
                    ran = True
                elif cmd_name == "detect_cameras":
                    detect_all_cameras(self.station, release_ptp=True)
                    ran = True
                elif cmd_name == "pull_camera_config":
                    pull_all_camera_configs(self.station)
                    ran = True
                elif cmd_name == "self_update":
                    t_commit = str(cmd.get("target_commit") or "") if isinstance(cmd, dict) else ""
                    self._start_bg_update(target_commit=t_commit, trigger="portal", requested_by="portal")
                    ran = True
                elif cmd_name == "restart_service":
                    from . import updater
                    if hasattr(self.station, "set_update_pause"):
                        self.station.set_update_pause(True, "Station restarting by Portal request…", started_by="portal")
                    if hasattr(self.station, "wait_until_idle"):
                        self.station.wait_until_idle(timeout_s=5.0)
                    updater.mark_restarting(self.station.root, requested_by="portal", trigger="portal")
                    pending_restart = ("restart_service", "portal")
                    ran = True
                elif cmd_name == "verify_and_prune":
                    self.station.last_remote_cleanup = self._run_remote_cleanup(
                        cmd if isinstance(cmd, dict) else {"command": "verify_and_prune"}
                    )
                    ran = True
                elif cmd_name == "sync_archives":
                    if hasattr(self.station, "archive_sync"):
                        if hasattr(self.station, "is_capturing") and self.station.is_capturing():
                            self.station.archive_sync.wake()
                        else:
                            self.station.archive_sync.sync_pending(recheck_verified=True)
                    ran = True
            # Track / auto-apply when Portal advertises a target_release
            target_rel = answer.get("target_release")
            if isinstance(target_rel, dict) and target_rel.get("commit"):
                from . import updater
                repo_dir = Path(__file__).resolve().parent.parent
                cur_b = updater.current_build_info(repo_dir, self.station.root, fallback_version=self.station.s.software)
                cur_sha = cur_b.get("full_commit") or cur_b.get("commit") or ""
                tgt_sha = str(target_rel.get("full_commit") or target_rel.get("commit") or "")
                tgt_ver = str(target_rel.get("version") or target_rel.get("commit") or "")
                tgt_short = str(target_rel.get("commit") or tgt_sha[:7])
                ust = updater.load_update_state(self.station.root)
                mismatch = bool(cur_sha and tgt_sha and not updater._commits_match(cur_sha, tgt_sha))
                if self.station.s.auto_update and mismatch and not ust.get("pending_request"):
                    self._start_bg_update(target_commit=tgt_sha, trigger="auto", requested_by="portal-auto")
                elif mismatch and not ust.get("pending_request") and ust.get("state") != "updated_restart_required":
                    if (
                        not ust.get("update_available")
                        or ust.get("latest_full_commit") != tgt_sha
                        or ust.get("latest_version") != tgt_ver
                    ):
                        updater.save_update_state(self.station.root, {
                            **ust,
                            "state": "update_available",
                            "update_available": True,
                            "latest_version": tgt_ver,
                            "latest_commit": tgt_short,
                            "latest_full_commit": tgt_sha,
                            "last_checked": time.time(),
                            "source": "portal",
                            "message": f"Update available from Portal: {tgt_ver or tgt_short}",
                        })
                elif (not mismatch) and ust.get("update_available") and ust.get("source") == "portal":
                    updater.save_update_state(self.station.root, {
                        **ust,
                        "state": "up_to_date",
                        "update_available": False,
                        "latest_version": tgt_ver or ust.get("latest_version", ""),
                        "latest_commit": tgt_short or ust.get("latest_commit", ""),
                        "latest_full_commit": tgt_sha or ust.get("latest_full_commit", ""),
                        "last_checked": time.time(),
                        "message": f"Up to date at {cur_b.get('commit') or cur_b.get('version')}",
                    })
            if ran:
                out = self.sync_now(_run_commands=False)
                if pending_restart:
                    from . import updater
                    repo_dir = Path(__file__).resolve().parent.parent
                    updater.schedule_service_restart(
                        self.station.root, repo_dir=repo_dir,
                        trigger=pending_restart[0], requested_by=pending_restart[1],
                        delay_s=0.6,
                    )
                return out
            # Connection to portal is live: retry any open internet-dependent book tasks (ISBN lookup, Repub push/corrections)
            if self.station.store.items_with_pending_online():
                try:
                    online_res = self.station.process_pending_online()
                    if online_res.get("resolved"):
                        return self.sync_now(_run_commands=False)
                except Exception as exc:
                    log.warning("Pending online catch-up error: %s", exc)
        return self.status()

    def _start_bg_update(self, *, target_commit: str = "", trigger: str = "auto", requested_by: str = "portal-auto") -> bool:
        """Run git pull + quiesce + restart cleanly in the background without blocking Portal sync or captures."""
        with self._upd_lock:
            if self._upd_waiting:
                return False
            self._upd_waiting = True

        def _worker() -> None:
            try:
                self._pause_and_apply_update(
                    target_commit=target_commit,
                    trigger=trigger,
                    requested_by=requested_by,
                    restart=True,
                    quiesce_timeout_s=2.0,
                    _allow_bg_wait=True,
                    _owns_lock=True,
                )
            except Exception as exc:
                log.warning("Background station update failed: %s", exc)
                if hasattr(self.station, "set_update_pause"):
                    self.station.set_update_pause(False)
            finally:
                with self._upd_lock:
                    self._upd_waiting = False

        threading.Thread(target=_worker, daemon=True, name="station-bg-upd").start()
        return True

    def _pause_and_apply_update(
        self,
        *,
        target_commit: str = "",
        trigger: str = "auto",
        requested_by: str = "portal-auto",
        restart: bool = False,
        quiesce_timeout_s: float = 2.0,
        _allow_bg_wait: bool = True,
        _owns_lock: bool = False,
    ) -> dict:
        """Wait for idle without locking out operators, pull update, and only pause right before restarting."""
        from . import updater
        repo_dir = Path(__file__).resolve().parent.parent
        short = target_commit[:7] if target_commit else "latest"
        busy = (
            self.station.wait_until_idle(timeout_s=quiesce_timeout_s)
            if hasattr(self.station, "wait_until_idle")
            else {"active_count": 0, "reasons": []}
        )
        if busy.get("active_count", 0) > 0:
            why = ", ".join(busy.get("reasons") or [f"{busy['active_count']} active task(s)"])
            st = updater.save_update_state(self.station.root, {
                **updater.load_update_state(self.station.root),
                "state": "waiting_for_idle",
                "message": f"Waiting for active work ({why}) before updating to {short} (station remains active).",
            })
            if hasattr(self.station, "set_update_pause"):
                self.station.set_update_pause(False)
            if _allow_bg_wait:
                def _wait_and_apply() -> None:
                    try:
                        if hasattr(self.station, "wait_until_idle"):
                            self.station.wait_until_idle(timeout_s=600.0, poll_s=1.0)
                        self._pause_and_apply_update(
                            target_commit=target_commit, trigger=trigger, requested_by=requested_by,
                            restart=True, quiesce_timeout_s=0.0, _allow_bg_wait=False, _owns_lock=True,
                        )
                    finally:
                        with self._upd_lock:
                            self._upd_waiting = False
                if _owns_lock:
                    _wait_and_apply()
                else:
                    with self._upd_lock:
                        already = self._upd_waiting
                        if not already:
                            self._upd_waiting = True
                    if not already:
                        threading.Thread(target=_wait_and_apply, daemon=True, name="station-quiesce-upd").start()
            return {"ok": True, "changed": False, "deferred_until_idle": True, "busy": busy, "update_state": st}

        # Apply git/pip update first WITHOUT blocking operator captures
        res = updater.apply_update(
            repo_dir, self.station.root,
            trigger=trigger,
            requested_by=requested_by,
            target_commit=target_commit,
            fallback_version=self.station.s.software,
            restart=False,
        )
        will_restart = bool(res.get("ok") and res.get("changed") and not res.get("queued_for_host"))
        if will_restart and hasattr(self.station, "set_update_pause"):
            # Brief 20s self-expiring pause only for the actual restart handoff
            self.station.set_update_pause(
                True,
                f"Applying update & restarting ({short})…",
                started_by=requested_by or trigger,
                ttl_s=20.0,
            )
            if restart:
                updater.schedule_service_restart(
                    self.station.root,
                    repo_dir=repo_dir,
                    requested_by=requested_by,
                    trigger=trigger,
                    delay_s=0.5,
                )
        elif hasattr(self.station, "set_update_pause"):
            self.station.set_update_pause(False)
        return res

    def _run_remote_cleanup(self, cmd: dict) -> dict:
        """Execute a Portal-requested verified cleanup without interrupting active capture."""
        mode = str(cmd.get("mode") or "full_local").strip().lower()
        if mode not in ("raw_only", "full_local"):
            mode = "full_local"
        req_by = str(cmd.get("requested_by") or "portal-admin").strip() or "portal-admin"
        now = time.time()
        if hasattr(self.station, "is_capturing") and self.station.is_capturing():
            return {
                "at": now,
                "mode": mode,
                "requested_by": req_by,
                "deferred": True,
                "pruned_books": 0,
                "deleted_files": 0,
                "freed_bytes": 0,
                "errors": ["Deferred because operator is actively capturing"],
            }
        try:
            self.station.archive_sync.sync_pending()
        except Exception as exc:
            log.info("Pre-cleanup archive sync note: %s", exc)

        target_idents = {str(x) for x in (cmd.get("identifiers") or []) if x}
        target_uuids = {str(x) for x in (cmd.get("item_uuids") or []) if x}
        if target_idents or target_uuids:
            candidates = [
                b for b in self.station.store.list_items()
                if b["id"] in target_uuids or b["identifier"] in target_idents
            ]
        else:
            candidates = self.station.store.items_archive_unpruned()

        pruned_books = 0
        deleted_files = 0
        freed_bytes = 0
        pruned_ids: list[str] = []
        errors: list[str] = []
        actor = {"username": f"portal:{req_by}", "name": req_by, "role": "admin"}
        for bk in candidates:
            if mode == "full_local" and bk.get("local_pruned_at"):
                continue
            if mode == "raw_only" and (bk.get("local_pruned_at") or bk.get("raw_pruned_at")):
                continue
            try:
                res = self.station.prune_verified_local(bk["id"], mode=mode, actor=actor)
                pruned_books += 1
                deleted_files += int(res.get("deleted_files") or 0)
                freed_bytes += int(res.get("freed_bytes") or 0)
                pruned_ids.append(bk["identifier"])
            except Exception as exc:
                errors.append(f"{bk.get('identifier')}: {exc}")

        return {
            "at": time.time(),
            "mode": mode,
            "requested_by": req_by,
            "deferred": False,
            "pruned_books": pruned_books,
            "pruned_identifiers": pruned_ids[:50],
            "deleted_files": deleted_files,
            "freed_bytes": freed_bytes,
            "errors": errors[:10],
        }

    def _apply(self, cfg: dict, startup: bool = False) -> None:
        """Put the portal's answer into effect: collection sets, central settings, agents."""
        st, s = self.station, self.station.s
        self._write(SETS_FILE, cfg["collection_sets"])
        s.collection_sets_file = self.root / SETS_FILE
        st.collection_sets = s.collection_sets()
        s.managed = True
        central = dict(cfg["settings"])
        old_workers = s.worker_count()
        try:
            s.apply(central, central=True)
        except Exception as exc:
            log.error("Portal settings rejected, keeping the current ones: %s", exc)
            if not startup:
                self.state["last_error"] = f"Portal settings rejected: {exc}"
        if s.worker_count() != old_workers:
            st.resize_pool()
        st.refresh_repub_client()
        self._sync_agents(cfg.get("agents", []))
        if not startup and isinstance(cfg.get("server_archive_books"), dict):
            self._reconcile_server_archive_books(cfg["server_archive_books"])

    def _reconcile_server_archive_books(self, server_books: dict) -> None:
        """Revoke stale local 'verified' / 'pruned' status when Portal live disk reports files missing."""
        st = self.station
        store = st.store
        woke_sync = False
        for it in store.list_items():
            cur_state = str(it.get("archive_sync_state") or "")
            has_pruned = bool(it.get("local_pruned_at") or it.get("raw_pruned_at"))
            if cur_state not in ("verified", "synced_unverified") and not has_pruned:
                continue
            uid = it["id"]
            ident = it["identifier"]
            srv = server_books.get(uid) or server_books.get(ident)
            if srv and srv.get("verified"):
                tiers = int(srv.get("tiers") or 1)
                if cur_state == "verified" and tiers != int(it.get("archive_backups_count") or 0):
                    store.set_archive_sync(uid, archive_backups_count=tiers)
                continue
            # Portal does NOT have verified files on disk for this book -> never display false 'On server ✓'
            has_local_pkg = hasattr(st, "_has_main_package_anywhere") and st._has_main_package_anywhere(it)
            if has_local_pkg:
                store.set_archive_sync(
                    uid,
                    archive_sync_state="pending",
                    archive_verified_at=None,
                    archive_backups_count=0,
                    archive_last_error="Not found on Portal server storage — queued to re-sync",
                    raw_pruned_at=None,
                    local_pruned_at=None,
                )
                store.add_archive_log(
                    item_id=uid, identifier=ident, action="server_missing_requeued",
                    status="warn", detail={"reason": "Portal server reported archive files missing; re-queued"},
                )
                woke_sync = True
            else:
                store.set_archive_sync(
                    uid,
                    archive_sync_state="",
                    archive_files_json="{}",
                    archive_verified_at=None,
                    archive_backups_count=0,
                    archive_last_error="Removed or missing on both station and Portal",
                    raw_pruned_at=None,
                    local_pruned_at=None,
                )
                it["archive_sync_state"] = ""
                it["archive_verified_at"] = None
                it["archive_backups_count"] = 0
                it["local_pruned_at"] = None
                it["raw_pruned_at"] = None
                if hasattr(st, "_reconcile_missing_package"):
                    st._reconcile_missing_package(it)
        if woke_sync and hasattr(st, "archive_sync"):
            st.archive_sync.wake()

    def _sync_agents(self, agents: list[dict]) -> None:
        store = self.station.store
        seen = set()
        for a in agents:
            try:
                username = auth.check_username(a["username"])
            except AuthError:
                continue
            seen.add(username)
            role = a["role"] if a.get("role") in auth.ROLES else "agent"
            active = 1 if a.get("active") else 0
            op = store.get_operator_by_username(username)
            if not op:
                store.create_operator(username=username, name=a.get("name") or username, role=role,
                                      password_hash=a["password_hash"], source="portal", active=bool(active))
                continue
            changed = op["password_hash"] != a["password_hash"] or op["role"] != role or op["active"] != active
            store.update_operator(op["id"], name=a.get("name") or username, role=role, active=active,
                                  password_hash=a["password_hash"], source="portal")
            if changed:
                store.delete_operator_sessions(op["id"])  # new password, role or deactivation: sign in again
        for op in store.list_operators():
            if op["source"] == "portal" and op["username"] not in seen and op["active"]:
                store.update_operator(op["id"], active=0)  # no longer allowed on this station
                store.delete_operator_sessions(op["id"])

    def change_password(self, username: str, current: str, new: str) -> str:
        if not self.enrolled:
            raise PortalError("Not connected to a portal", 409)
        answer = self._post("/api/station/password", {"username": username, "current": current, "new": new},
                            token=self.state["token"])
        return answer["password_hash"]

    # ---- background loop ------------------------------------------------------
    def start(self, every: int) -> None:
        if every <= 0 or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._wake.clear()

        def loop():
            while not self._stop.is_set():
                self._wake.wait(every)
                if self._stop.is_set():
                    break
                self._wake.clear()
                if self.enrolled:
                    try:
                        self.sync_now()
                    except Exception as exc:  # logged in state; the loop keeps going
                        log.info("Portal sync failed: %s", exc)

        if self.enrolled:  # first sync right away, in the background
            threading.Thread(target=lambda: self._safe_sync(), daemon=True).start()
        self._thread = threading.Thread(target=loop, name="portal-sync", daemon=True)
        self._thread.start()

    def _safe_sync(self) -> None:
        try:
            self.sync_now()
        except Exception as exc:
            log.info("Portal sync failed: %s", exc)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
