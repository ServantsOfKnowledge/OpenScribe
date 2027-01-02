"""Resumable chunked archive sync worker between OpenScribe station and OpenScribe-Portal.

Uploads packaged book deliverables (_meta.xml, _checksums.json, _preimage.zip, _orig_raw.zip,
optional PDF/OCR, status history) to Portal's multi-tier archive storage, verifies remote SHA-256
across Primary + Backup folders, and logs every action locally.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import threading
import time
from pathlib import Path

log = logging.getLogger("openscribe.archive_sync")
DEFAULT_CHUNK_SIZE = 4 * 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class ArchiveSyncError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class ArchiveSyncWorker:
    """Handles resumable chunked archive uploads & live multi-tier verification against Portal."""

    def __init__(self, station, http=None):
        self.station = station
        self._http = http
        self._lock = threading.Lock()
        self._active_sync = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def is_busy(self) -> bool:
        return bool(self._active_sync or self._lock.locked())

    def _yield_to_capture(self) -> None:
        """Pause briefly between chunks while live camera capture is active so scan latency stays minimal."""
        deadline = time.monotonic() + 2.0
        while not self._stop.is_set() and time.monotonic() < deadline:
            if hasattr(self.station, "is_capturing") and self.station.is_capturing():
                time.sleep(0.08)
            else:
                break
        if hasattr(self.station, "is_maintenance_paused") and self.station.is_maintenance_paused():
            maint = self.station.maintenance_status()
            reason = maint.get("reason") or "Portal maintenance in progress"
            raise ArchiveSyncError(f"Portal maintenance active: {reason}", 503)

    def _portal_creds(self) -> tuple[str, str]:
        p = self.station.portal
        url = (p.state.get("url") or "").strip().rstrip("/")
        tok = (p.state.get("token") or "").strip()
        if not (url and tok):
            raise ArchiveSyncError("Station is not enrolled with an OpenScribe Portal", 409)
        return url, tok

    def _client(self):
        if self._http is not None:
            return self._http
        if getattr(self.station.portal, "_http", None) is not None:
            return self.station.portal._http
        import httpx
        self._http = httpx.Client(
            timeout=httpx.Timeout(connect=30.0, read=300.0, write=120.0, pool=30.0),
            follow_redirects=False,
        )
        return self._http

    def _request_json(self, method: str, path: str, *, json_body: dict | None = None,
                      content: bytes | None = None, params: dict | None = None) -> dict:
        url, tok = self._portal_creds()
        headers = {"Authorization": f"Bearer {tok}"}
        if content is not None:
            headers["Content-Type"] = "application/octet-stream"
        cli = self._client()
        try:
            if method == "GET":
                resp = cli.get(url + path, headers=headers, params=params)
            elif method == "POST":
                resp = cli.post(url + path, json=json_body, headers=headers, params=params)
            elif method == "PUT":
                resp = cli.put(url + path, content=content or b"", headers=headers, params=params)
            else:
                raise ArchiveSyncError(f"Unsupported HTTP method {method}", 500)
        except ArchiveSyncError:
            raise
        except Exception as exc:
            raise ArchiveSyncError(f"Cannot reach portal archive service at {url}: {exc}", 502) from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code >= 400:
            raise ArchiveSyncError(data.get("detail") or f"Portal answered {resp.status_code}", resp.status_code)
        return data

    def collect_deliverables(self, item: dict, *, refresh_history: bool = False) -> list[dict]:
        """Collect packaged files in priority order for syncing to Portal."""
        uid = item["id"]
        ident = item["identifier"]
        item_dir = self.station.item_dir(uid)
        pkg_dir = self.station._resolve_package_dir(item, staged_first=False) if hasattr(self.station, "_resolve_package_dir") else (item_dir / "package")
        if not pkg_dir.is_dir():
            return []

        if refresh_history:
            hist_src = item_dir / "status_history.log"
            hist_pkg = pkg_dir / f"{ident}_status_history.log"
            if hist_src.is_file() and (not hist_pkg.exists() or hist_src.stat().st_mtime > hist_pkg.stat().st_mtime):
                try:
                    shutil.copy2(hist_src, hist_pkg)
                except OSError:
                    pass

        preferred = [
            f"{ident}_meta.xml",
            f"{ident}_checksums.json",
            f"{ident}_jp2.zip",
            f"{ident}_orig_jp2.tar",
            f"{ident}_preimage.zip",
            f"{ident}_cropped.zip",
            f"{ident}_orig_raw.zip",
            f"{ident}.pdf",
            f"{ident}_hocr.html.gz",
            f"{ident}_hocr.html",
            f"{ident}_djvu.txt",
            f"{ident}_status_history.log",
        ]
        files: list[Path] = []
        seen: set[str] = set()
        for name in preferred:
            p = pkg_dir / name
            if p.is_file():
                files.append(p)
                seen.add(name)
        for p in sorted(pkg_dir.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.name not in seen:
                files.append(p)
                seen.add(p.name)

        cached_digests = {}
        chk_file = pkg_dir / f"{ident}_checksums.json"
        if chk_file.is_file():
            try:
                chk_data = json.loads(chk_file.read_text(encoding="utf-8"))
                for fname, info in (chk_data.get("files") or {}).items():
                    if isinstance(info, dict) and info.get("sha256"):
                        cached_digests[fname] = {
                            "sha256": str(info["sha256"]).lower(),
                            "bytes": int(info.get("bytes", -1)),
                        }
            except (OSError, ValueError):
                cached_digests = {}

        out = []
        for p in files:
            sz = p.stat().st_size
            c_info = cached_digests.get(p.name)
            digest = c_info["sha256"] if (c_info and c_info["bytes"] == sz) else sha256_file(p)
            out.append({
                "path": p,
                "filename": p.name,
                "size": sz,
                "sha256": digest,
            })
        return out

    def upload_file(self, item: dict, fmeta: dict) -> dict:
        uid = item["id"]
        ident = item["identifier"]
        path: Path = fmeta["path"]
        size = int(fmeta["size"])
        sha = fmeta["sha256"]

        init = self._request_json(
            "POST",
            "/api/station/archive/init",
            json_body={
                "item_uuid": uid,
                "identifier": ident,
                "filename": fmeta["filename"],
                "size": size,
                "sha256": sha,
            },
        )
        if init.get("status") == "already_synced":
            return {"filename": fmeta["filename"], "size": size, "sha256": sha, "status": "already_synced", "tiers": init.get("tiers", {})}

        upload_id = init["upload_id"]
        offset = int(init.get("offset") or 0)
        chunk_size = int(init.get("chunk_size") or DEFAULT_CHUNK_SIZE)
        if offset > 0:
            self.station.store.add_archive_log(
                item_id=uid, identifier=ident, action="upload_resumed",
                status="ok", filename=fmeta["filename"], bytes_count=offset,
                detail={"upload_id": upload_id, "offset": offset, "size": size},
            )

        with path.open("rb") as fh:
            fh.seek(offset)
            while offset < size or size == 0:
                self._yield_to_capture()
                buf = fh.read(chunk_size) if size > 0 else b""
                if size > 0 and not buf:
                    break
                res = self._request_json(
                    "PUT",
                    f"/api/station/archive/chunk/{upload_id}",
                    content=buf,
                    params={"offset": offset},
                )
                offset = int(res["offset"])
                if size == 0:
                    break

        committed = self._commit_with_polling(upload_id)
        self.station.store.add_archive_log(
            item_id=uid, identifier=ident, action="upload_committed",
            status=committed.get("status", "ok"), filename=fmeta["filename"], bytes_count=size,
            detail={"sha256": sha, "tiers": committed.get("tiers", {}), "tier_errors": committed.get("tier_errors", {})},
        )
        return committed

    def _commit_with_polling(self, upload_id: str) -> dict:
        """Start async commit (?async=1) so slow multi-GB NAS copies/SHA-256 never hit proxy read timeouts."""
        try:
            res = self._request_json(
                "POST",
                f"/api/station/archive/commit/{upload_id}",
                json_body={},
                params={"async": 1},
            )
        except ArchiveSyncError as exc:
            if exc.status not in (502, 504, 524):
                raise
            # Proxy timed out or dropped connection while Portal may already be committing — poll status
            res = {"status": "committing", "upload_id": upload_id}

        if isinstance(res, dict) and res.get("status") != "committing":
            return res

        delay = 0.05
        while not self._stop.is_set():
            time.sleep(delay)
            delay = min(1.5, delay * 2.0)
            self._yield_to_capture()
            try:
                st = self._request_json("GET", f"/api/station/archive/commit/{upload_id}")
            except ArchiveSyncError as exc:
                if exc.status in (502, 504, 524):
                    continue
                raise
            if st.get("status") == "committed" and isinstance(st.get("result"), dict):
                return st["result"]
            if st.get("status") != "committing":
                return st
        raise ArchiveSyncError("Archive commit interrupted by station shutdown", 503)

    def sync_item(self, identifier: str, *, pre_verify_hashes: bool = True) -> dict:
        item = self.station._item(identifier)
        uid = item["id"]
        ident = item["identifier"]
        files = self.collect_deliverables(item, refresh_history=True)
        if not files:
            raise ArchiveSyncError(f"No packaged files ready to archive for {ident}", 409)

        with self._lock:
            self._active_sync = True
            self.station.store.set_archive_sync(uid, archive_sync_state="syncing", archive_last_error="")
            self.station.store.add_archive_log(
                item_id=uid, identifier=ident, action="sync_started",
                status="ok", bytes_count=sum(f["size"] for f in files),
                detail={"file_count": len(files), "files": [f["filename"] for f in files]},
            )
            results = []
            try:
                expected = {f["filename"]: f["sha256"] for f in files}
                skip_files: set[str] = set()
                pre_verify: dict | None = None
                try:
                    pre_verify = self.verify_remote(item, expected_files=expected, verify_hashes=pre_verify_hashes)
                except ArchiveSyncError as exc:
                    if exc.status == 503:
                        raise
                    pre_verify = None
                except Exception:
                    pre_verify = None

                if pre_verify and pre_verify.get("safe_to_delete"):
                    summary = pre_verify.get("book_archive") or {}
                    tiers_ok = sum(1 for t in ("primary_ok", "secondary_ok", "tertiary_ok") if summary.get(t))
                    self.station.store.set_archive_sync(
                        uid,
                        archive_sync_state="verified",
                        archive_files_json=json.dumps(expected),
                        archive_verified_at=pre_verify.get("verified_at") or time.time(),
                        archive_backups_count=tiers_ok,
                        archive_last_error="",
                    )
                    self.station.store.add_archive_log(
                        item_id=uid, identifier=ident, action="sync_verified_existing",
                        status="ok", bytes_count=sum(f["size"] for f in files),
                        detail={"safe_to_delete": True, "summary": summary, "skipped_upload": True},
                    )
                    pruned = self._maybe_auto_prune(self.station._item(uid), verify=pre_verify)
                    return {
                        "ok": True, "state": "verified", "files": len(files),
                        "already_on_server": True, "verify": pre_verify, "auto_pruned": pruned,
                    }
                if pre_verify:
                    for fr in (pre_verify.get("files") or []):
                        fname = fr.get("filename")
                        tiers = fr.get("tiers") or {}
                        if fname and fname in expected and (tiers.get("primary") or {}).get("ok") and fr.get("sha256") == expected[fname]:
                            skip_files.add(fname)

                for f in files:
                    if f["filename"] in skip_files:
                        continue
                    results.append(self.upload_file(item, f))
                verify = self.verify_remote(item, expected_files=expected, verify_hashes=True)
                summary = verify.get("book_archive") or {}
                tiers_ok = sum(
                    1 for t in ("primary_ok", "secondary_ok", "tertiary_ok") if summary.get(t)
                )
                if verify.get("safe_to_delete"):
                    state = "verified"
                elif summary.get("primary_ok"):
                    state = "synced_unverified"
                else:
                    state = "error"
                err_txt = "; ".join(verify.get("errors") or [])[:400]
                self.station.store.set_archive_sync(
                    uid,
                    archive_sync_state=state,
                    archive_files_json=json.dumps({f["filename"]: f["sha256"] for f in files}),
                    archive_verified_at=verify.get("verified_at") or time.time(),
                    archive_backups_count=tiers_ok,
                    archive_last_error=err_txt,
                )
                self.station.store.add_archive_log(
                    item_id=uid, identifier=ident, action="sync_verified",
                    status="ok" if verify.get("safe_to_delete") else "warn",
                    bytes_count=sum(f["size"] for f in files),
                    detail={"safe_to_delete": verify.get("safe_to_delete"), "summary": summary, "errors": verify.get("errors", [])},
                )
                pruned = self._maybe_auto_prune(self.station._item(uid), verify=verify)
                return {"ok": True, "state": state, "files": len(files), "verify": verify, "auto_pruned": pruned}
            except ArchiveSyncError as exc:
                if exc.status == 503:
                    msg = str(exc)[:400]
                    self.station.store.set_archive_sync(uid, archive_sync_state="paused_maintenance", archive_last_error=msg)
                    self.station.store.add_archive_log(
                        item_id=uid, identifier=ident, action="sync_paused_maintenance",
                        status="warn", detail={"error": msg},
                    )
                    raise
                msg = str(exc)[:400]
                self.station.store.set_archive_sync(uid, archive_sync_state="error", archive_last_error=msg)
                self.station.store.add_archive_log(
                    item_id=uid, identifier=ident, action="sync_failed",
                    status="error", detail={"error": msg},
                )
                raise
            except Exception as exc:
                msg = str(exc)[:400]
                self.station.store.set_archive_sync(uid, archive_sync_state="error", archive_last_error=msg)
                self.station.store.add_archive_log(
                    item_id=uid, identifier=ident, action="sync_failed",
                    status="error", detail={"error": msg},
                )
                raise
            finally:
                self._active_sync = False

    def verify_remote(self, item: dict, expected_files: dict[str, str] | None = None, verify_hashes: bool = True) -> dict:
        if expected_files is None:
            expected_files = {f["filename"]: f["sha256"] for f in self.collect_deliverables(item)}
        res = self._request_json(
            "POST",
            "/api/station/archive/verify",
            params={"async": 1},
            json_body={
                "identifier": item["identifier"],
                "item_uuid": item["id"],
                "expected_files": expected_files,
                "verify_hashes": bool(verify_hashes),
            },
        )
        if not isinstance(res, dict) or res.get("status") != "verifying" or not res.get("verify_id"):
            return res
        verify_id = res["verify_id"]
        delay = 0.05
        while not self._stop.is_set():
            time.sleep(delay)
            delay = min(1.5, delay * 2.0)
            self._yield_to_capture()
            try:
                st = self._request_json("GET", f"/api/station/archive/verify/{verify_id}")
            except ArchiveSyncError as exc:
                if exc.status in (502, 504, 524):
                    continue
                raise
            if st.get("status") == "done" and isinstance(st.get("result"), dict):
                return st["result"]
            if st.get("status") != "verifying":
                return st
        raise ArchiveSyncError("Archive verification interrupted by station shutdown", 503)

    def report_prune(self, item: dict, payload: dict) -> dict:
        return self._request_json("POST", "/api/station/archive/report-prune", json_body=payload)

    def _effective_auto_prune_mode(self, item: dict) -> str:
        """Choose safe auto-prune mode ('raw_only' or 'full_local', or '' when disabled/not ready)."""
        cfg_mode = str(getattr(self.station.s, "archive_auto_prune", "off") or "off").strip().lower()
        if cfg_mode not in ("raw_only", "full_local"):
            return ""
        if item.get("local_pruned_at"):
            return ""
        if cfg_mode == "raw_only":
            raw_dir = self.station.item_dir(item["id"]) / "raw"
            if item.get("raw_pruned_at") and not (raw_dir.is_dir() and any(raw_dir.iterdir())):
                return ""
            return "raw_only"
        # full_local: defer package/ deletion until Repub upload finishes when Repub is actively queued
        dest = str(item.get("destination") or "repub").strip().lower() or "repub"
        repub_configured = bool(str(getattr(self.station.s, "repub_url", "") or "").strip())
        waiting_repub = (
            repub_configured
            and dest != "ia"
            and item.get("state") in ("packaging_completed", "upload_queued")
            and not item.get("repub_job_id")
        )
        if waiting_repub:
            raw_dir = self.station.item_dir(item["id"]) / "raw"
            if item.get("raw_pruned_at") and not (raw_dir.is_dir() and any(raw_dir.iterdir())):
                return ""
            return "raw_only"
        return "full_local"

    def _maybe_auto_prune(self, item: dict, *, verify: dict | None = None) -> dict | None:
        """Automatically prune verified local files cleanly without delaying live camera capture."""
        mode = self._effective_auto_prune_mode(item)
        if not mode:
            return None
        if verify is not None and not verify.get("safe_to_delete"):
            return None
        if hasattr(self.station, "is_capturing") and self.station.is_capturing(0.3):
            return None
        try:
            res = self.station.prune_verified_local(
                item["id"], mode=mode, actor={"username": "station-auto"},
            )
            return {
                "mode": mode,
                "deleted_files": int(res.get("deleted_files") or 0),
                "freed_bytes": int(res.get("freed_bytes") or 0),
            }
        except Exception as exc:
            log.debug("Deferred auto-prune (%s) for %s: %s", mode, item.get("identifier"), exc)
            return None

    def sync_pending(self, *, recheck_verified: bool = False, pre_verify_hashes: bool = True) -> dict:
        if not (self.station.s.archive_sync_enabled and self.station.portal.enrolled):
            return {"synced": 0, "errors": []}
        if hasattr(self.station, "is_maintenance_paused") and self.station.is_maintenance_paused():
            return {"synced": 0, "paused_maintenance": True, "errors": []}
        if hasattr(self.station, "is_capturing") and self.station.is_capturing():
            return {"synced": 0, "deferred_capture": True, "errors": []}
        pending = list(self.station.store.items_archive_pending())
        if recheck_verified and hasattr(self.station.store, "items_archive_recheck"):
            seen_ids = {it["id"] for it in pending}
            for it in self.station.store.items_archive_recheck():
                if it["id"] not in seen_ids:
                    pending.append(it)
                    seen_ids.add(it["id"])
        synced = 0
        pruned = 0
        errors = []
        for item in pending:
            if hasattr(self.station, "is_maintenance_paused") and self.station.is_maintenance_paused():
                break
            has_pkg = (
                self.station._has_main_package_anywhere(item)
                if hasattr(self.station, "_has_main_package_anywhere")
                else (
                    (self.station.item_dir(item["id"]) / "package" / f"{item['identifier']}_jp2.zip").is_file()
                    or (self.station.item_dir(item["id"]) / "package" / f"{item['identifier']}_preimage.zip").is_file()
                )
            )
            if not has_pkg:
                continue
            try:
                res = self.sync_item(item["id"], pre_verify_hashes=pre_verify_hashes)
                if not res.get("already_on_server"):
                    synced += 1
                if res.get("auto_pruned"):
                    pruned += 1
            except ArchiveSyncError as exc:
                if exc.status == 503:
                    break
                errors.append(f"{item['identifier']}: {exc}")
            except Exception as exc:
                errors.append(f"{item['identifier']}: {exc}")

        if str(getattr(self.station.s, "archive_auto_prune", "off") or "off").strip().lower() in ("raw_only", "full_local"):
            for item in self.station.store.items_archive_unpruned():
                if hasattr(self.station, "is_maintenance_paused") and self.station.is_maintenance_paused():
                    break
                if hasattr(self.station, "is_capturing") and self.station.is_capturing():
                    break
                if self._maybe_auto_prune(item):
                    pruned += 1
        return {"synced": synced, "pruned": pruned, "errors": errors}

    def start(self) -> None:
        interval = max(10, int(self.station.s.portal_sync_seconds or 30))
        if int(self.station.s.portal_sync_seconds or 0) <= 0:
            return
        if self._thread and self._thread.is_alive():
            return

        def _loop():
            first_pass = True
            while not self._stop.is_set():
                try:
                    self.sync_pending(recheck_verified=first_pass, pre_verify_hashes=not first_pass)
                    first_pass = False
                except Exception:
                    log.debug("Background archive sync cycle failed", exc_info=True)
                self._wake.wait(interval)
                self._wake.clear()

        self._thread = threading.Thread(target=_loop, daemon=True, name="archive-sync")
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
