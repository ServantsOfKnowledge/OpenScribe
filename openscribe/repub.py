"""Hand-off to Repub (github.com/ServantsOfKnowledge/repub).

When ``repub_url`` is configured, ``RepubApiClient`` submits preimage packages to
Repub's REST endpoints, tracks job status, fetches ``under_correction`` notes, and
submits corrected leaf zips. When ``repub_url`` is blank, ``OutboxClient`` copies
packages to ``<data_dir>/outbox/<identifier>/`` for offline or local testing.
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Protocol


class RepubError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class RepubClient(Protocol):
    def submit(self, identifier: str, package_dir: Path, *, title: str = "", language: str = "eng") -> dict:
        """Send the package and return {"submitted": bool, "detail": str, ...}."""

    def status(self, identifier: str, job_id: str | None = None) -> dict:
        """Return Repub's view of the item, for example {"repub_state": "completed"}."""

    def list_corrections(self, identifier: str | None = None) -> list[dict]:
        """Return Repub jobs currently in under_correction."""

    def submit_corrections(self, identifier: str, zip_path: Path) -> dict:
        """Submit a corrections zip for an item under correction."""


class OutboxClient:
    def __init__(self, outbox: Path):
        self.outbox = Path(outbox)

    def submit(self, identifier: str, package_dir: Path, **_) -> dict:
        src = Path(package_dir)
        target = self.outbox / identifier
        try:
            same = src.resolve() == target.resolve()
        except OSError:
            same = src == target
        if not same:
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(src, target)
        return {"submitted": False, "job_id": "", "repub_state": "local_queued",
                "staged_locally": True, "local_path": str(target),
                "detail": f"Stored locally in {target} (Repub offline/unconfigured)."}

    def status(self, identifier: str, job_id: str | None = None) -> dict:
        return {"repub_state": "local_queued", "job_id": job_id or "", "detail": f"Stored locally under {self.outbox / identifier}."}

    def list_corrections(self, identifier: str | None = None) -> list[dict]:
        return []

    def submit_corrections(self, identifier: str, zip_path: Path) -> dict:
        src = Path(zip_path)
        target = self.outbox / identifier
        target.mkdir(parents=True, exist_ok=True)
        dest = target / src.name
        try:
            same = src.resolve() == dest.resolve()
        except OSError:
            same = src == dest
        if not same:
            shutil.copy2(src, dest)
        return {"submitted": False, "job_id": "", "repub_state": "local_queued",
                "staged_locally": True, "local_path": str(dest),
                "detail": f"Stored corrections locally at {dest}."}


class RepubApiClient:
    """HTTP client talking to Repub UI's token-authenticated endpoints."""

    def __init__(self, base_url: str, token: str = "", http=None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._http = http

    def _client(self):
        if self._http is None:
            import httpx
            self._http = httpx.Client(timeout=120, follow_redirects=False)
        return self._http

    def _headers(self) -> dict[str, str]:
        headers = {"User-Agent": "OpenScribe-Repub-Client/1.0"}
        if self.token:
            headers["Authorization"] = f"Token {self.token}"
        return headers

    def _request(self, method: str, path: str, **kwargs):
        url = self.base_url + path
        headers = {**self._headers(), **kwargs.pop("headers", {})}
        try:
            return getattr(self._client(), method)(url, headers=headers, **kwargs)
        except Exception as exc:
            raise RepubError(f"Cannot reach Repub at {self.base_url}: {exc.__class__.__name__}") from exc

    @staticmethod
    def _error_detail(resp) -> str:
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if isinstance(data, dict):
            if data.get("errors"):
                return "; ".join(str(e) for e in data["errors"])
            for key in ("error", "detail", "message"):
                if data.get(key):
                    return str(data[key])
        return f"Repub answered {resp.status_code}"

    def check_identifier(self, identifier: str) -> dict:
        resp = self._request("get", "/api/check-identifier/", params={"identifier": identifier})
        if resp.status_code >= 400:
            raise RepubError(self._error_detail(resp), resp.status_code)
        return resp.json()

    @staticmethod
    def _build_repub_zip(identifier: str, package_dir: Path) -> Path:
        """Repub's Scandir expects identifier.txt and metadata.xml inside the uploaded zip.
        Build a temporary zip from <identifier>_jp2.zip or <identifier>_preimage.zip so the
        on-disk archive layout stays unchanged."""
        preimage = package_dir / f"{identifier}_jp2.zip"
        if not preimage.exists():
            preimage = package_dir / f"{identifier}_preimage.zip"
        if not preimage.exists():
            raise RepubError(f"Preimage package not found in {package_dir}", 404)
        meta = package_dir / f"{identifier}_meta.xml"
        fd, tmp_name = tempfile.mkstemp(prefix=f"{identifier}_repub_", suffix=".zip")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(preimage, "r") as src_zf, zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_STORED) as dst_zf:
                names = set()
                jp2_prefix = f"{identifier}_jp2/"
                for info in src_zf.infolist():
                    arc = info.filename
                    if arc.startswith(jp2_prefix):
                        arc = arc[len(jp2_prefix):]
                    if not arc or arc.endswith("/"):
                        continue
                    names.add(arc)
                    dst_zf.writestr(arc, src_zf.read(info.filename))
                if "identifier.txt" not in names:
                    dst_zf.writestr("identifier.txt", identifier.encode("utf-8"))
                if meta.exists() and "metadata.xml" not in names:
                    dst_zf.writestr("metadata.xml", meta.read_bytes())
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
        return tmp_path

    def submit(self, identifier: str, package_dir: Path, *, title: str = "", language: str = "eng",
               crop: bool = True, deskew: bool = True, ocr: bool = False, dewarp: bool = False) -> dict:
        lang = (language or "eng").strip().lower() or "eng"
        upload_zip = self._build_repub_zip(identifier, Path(package_dir))
        data = {
            "title": title or identifier,
            "input_type": "images",
            "language": lang,
            "rotate_type": "vertical",
            "reduce_factor": "0.2",
            "xmaximum": "30",
            "ymax": "60",
            "maxcontours": "5",
            "mingray": "100",
        }
        if crop:
            data["crop"] = "on"
        if deskew:
            data["deskew"] = "on"
        if ocr:
            data["ocr"] = "on"
        if dewarp:
            data["dewarp"] = "on"
        try:
            with open(upload_zip, "rb") as fh:
                files = {"input_file": (f"{identifier}_preimage.zip", fh, "application/zip")}
                try:
                    resp = self._request("post", "/submit/", data=data, files=files, follow_redirects=False)
                except TypeError:
                    fh.seek(0)
                    resp = self._request("post", "/submit/", data=data, files=files)
        finally:
            upload_zip.unlink(missing_ok=True)

        if resp.status_code in (301, 302, 303):
            location = resp.headers.get("location", "")
            match = re.search(r"/job/([^/]+)/", location)
            if match:
                job_id = match.group(1)
                return {"submitted": True, "job_id": job_id, "repub_state": "pending",
                        "detail": f"Submitted to Repub (job {job_id})."}
        if 200 <= resp.status_code < 300:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            job_id = body.get("job_id", "")
            if job_id:
                return {"submitted": True, "job_id": str(job_id), "repub_state": body.get("status", "pending"),
                        "detail": f"Submitted to Repub (job {job_id})."}
        raise RepubError(self._error_detail(resp), resp.status_code if resp.status_code >= 400 else 502)

    def status(self, identifier: str, job_id: str | None = None) -> dict:
        if job_id:
            resp = self._request("get", f"/job/{job_id}/status/")
            if resp.status_code >= 400:
                raise RepubError(self._error_detail(resp), resp.status_code)
            body = resp.json()
            if body.get("success") is False:
                raise RepubError(body.get("message") or "Repub status check failed", 502)
            state = body.get("status")
            return {"repub_state": state, "job_id": str(body.get("job_id") or job_id),
                    "needs_review": bool(body.get("needs_review")),
                    "detail": f"Repub status: {state}"}
        jobs = self.list_corrections(identifier)
        if jobs:
            job = jobs[0]
            return {"repub_state": "under_correction", "job_id": str(job.get("job_id", "")),
                    "needs_review": True, "detail": "Repub status: under_correction"}
        return {"repub_state": None, "job_id": "", "detail": "No Repub job ID recorded for this item."}

    def list_corrections(self, identifier: str | None = None) -> list[dict]:
        params = {"identifier": identifier} if identifier else {}
        resp = self._request("get", "/api/corrections/", params=params)
        if resp.status_code >= 400:
            raise RepubError(self._error_detail(resp), resp.status_code)
        body = resp.json()
        return list(body.get("jobs") or [])

    def download_corrections(self, identifier: str) -> bytes:
        resp = self._request("get", f"/api/job/identifier/{identifier}/download-corrections/")
        if resp.status_code >= 400:
            raise RepubError(self._error_detail(resp), resp.status_code)
        return resp.content

    def submit_corrections(self, identifier: str, zip_path: Path) -> dict:
        zip_path = Path(zip_path)
        if not zip_path.exists():
            raise RepubError(f"Corrections zip not found: {zip_path}", 404)
        with open(zip_path, "rb") as fh:
            files = {"correction_zip": (zip_path.name, fh, "application/zip")}
            resp = self._request("post", f"/api/job/identifier/{identifier}/submit-correction-zip/", files=files)
        if resp.status_code >= 400:
            raise RepubError(self._error_detail(resp), resp.status_code)
        body = resp.json()
        if not body.get("success", True):
            raise RepubError(body.get("error") or body.get("message") or "Repub rejected corrections", 400)
        return {"submitted": True, "job_id": str(body.get("job_id", "")),
                "repub_state": body.get("status", "pending"),
                "detail": body.get("message") or "Corrections submitted to Repub."}


def build_repub_client(settings, outbox: Path, http=None) -> RepubClient:
    if getattr(settings, "repub_url", ""):
        return RepubApiClient(settings.repub_url, getattr(settings, "repub_token", ""), http=http)
    return OutboxClient(outbox)
