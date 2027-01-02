"""Repub client, corrections round-trip, upright cache cleanup, and standalone collection sets."""
import io
import json
import zipfile
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.testclient import TestClient

from openscribe.app import create_app
from openscribe.config import Settings
from openscribe.repub import RepubApiClient
from openscribe.service import Station

H = {"X-OpenScribe": "1"}
ADMIN = {"username": "om", "name": "Om", "password": "admin-pass-1"}


def fake_repub_app(expected_token: str = "repub-secret-token"):
    """Minimal in-process Repub server matching ServantsOfKnowledge/repub endpoints."""
    app = FastAPI()
    state = {"jobs": {}, "submitted_zips": {}, "correction_zips": {}}

    def check_auth(request: Request):
        if request.headers.get("authorization") != f"Token {expected_token}":
            return JSONResponse({"detail": "Invalid token"}, status_code=401)
        return None

    @app.get("/api/check-identifier/")
    def check_identifier(identifier: str, request: Request):
        err = check_auth(request)
        if err:
            return err
        exists = any(j["identifier"] == identifier for j in state["jobs"].values())
        return {"success": True, "exists": exists, "identifier": identifier}

    @app.post("/submit/")
    async def submit_job(request: Request, input_file: UploadFile = File(...), title: str = Form(""),
                         input_type: str = Form("images"), language: str = Form("eng")):
        err = check_auth(request)
        if err:
            return err
        raw = await input_file.read()
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            identifier = zf.read("identifier.txt").decode().strip() if "identifier.txt" in names else ""
            meta = zf.read("metadata.xml").decode() if "metadata.xml" in names else ""
        job_id = f"job-{len(state['jobs']) + 1:04d}"
        state["jobs"][job_id] = {"job_id": job_id, "identifier": identifier, "title": title,
                                 "language": language, "input_type": input_type, "status": "pending",
                                 "needs_review": False, "correction_notes": {}, "meta": meta}
        state["submitted_zips"][job_id] = sorted(names)
        return RedirectResponse(url=f"/job/{job_id}/", status_code=302)

    @app.get("/job/{job_id}/status/")
    def job_status(job_id: str, request: Request):
        err = check_auth(request)
        if err:
            return err
        job = state["jobs"].get(job_id)
        if not job:
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return {"success": True, "job_id": job_id, "status": job["status"],
                "needs_review": job["needs_review"], "title": job["title"]}

    @app.get("/api/corrections/")
    def list_corrections(request: Request, identifier: str | None = None):
        err = check_auth(request)
        if err:
            return err
        jobs = [j for j in state["jobs"].values()
                if j["status"] == "under_correction" and (not identifier or j["identifier"] == identifier)]
        return {"success": True, "count": len(jobs), "jobs": [
            {"job_id": j["job_id"], "identifier": j["identifier"], "title": j["title"],
             "correction_notes": j["correction_notes"], "has_corrections_folder": True}
            for j in jobs
        ]}

    @app.post("/api/job/identifier/{identifier}/submit-correction-zip/")
    async def submit_correction_zip(identifier: str, request: Request, correction_zip: UploadFile = File(...)):
        err = check_auth(request)
        if err:
            return err
        job = next((j for j in state["jobs"].values() if j["identifier"] == identifier), None)
        if not job:
            return JSONResponse({"success": False, "error": "Not found"}, status_code=404)
        if job["status"] != "under_correction":
            return JSONResponse({"success": False, "error": f"Job is {job['status']}"}, status_code=400)
        raw = await correction_zip.read()
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            state["correction_zips"][identifier] = sorted(zf.namelist())
        job["status"] = "pending"
        job["correction_notes"] = {}
        return {"success": True, "job_id": job["job_id"], "identifier": identifier,
                "status": "pending", "message": "Corrections uploaded."}

    return app, state


def make_station(tmp_path: Path, repub_http=None, repub_url: str = "", repub_token: str = ""):
    settings = Settings(data_dir=tmp_path / "station", sim_size=(300, 200), jp2_ratio=10.0,
                        jp2_workers=2, portal_sync_seconds=0, repub_url=repub_url, repub_token=repub_token)
    repub = RepubApiClient(repub_url, repub_token, http=repub_http) if repub_http and repub_url else None
    station = Station(settings, repub=repub)
    client = TestClient(create_app(settings, station), headers=H)
    assert client.post("/api/auth/setup", json=ADMIN).status_code == 200
    return client, station


def capture_and_package(client: TestClient, identifier: str = "sok.repub.0001"):
    assert client.post("/api/items", json={"identifier": identifier, "title": "Repub Test Book", "language": "Kan"}).status_code == 201
    base = f"/api/items/{identifier}"
    assert client.post(f"{base}/shoot").status_code == 200
    assert client.post(f"{base}/shoot").status_code == 200
    # Generate an upright magnifier image to verify queue_upload cleans upright/
    assert client.get(f"{base}/leaves/1/image").status_code == 200
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200
    return base


def test_submit_to_repub_and_corrections_round_trip(tmp_path):
    repub_app, repub_state = fake_repub_app()
    repub_client = TestClient(repub_app)
    client, station = make_station(tmp_path, repub_http=repub_client,
                                   repub_url="http://repub.local", repub_token="repub-secret-token")

    ident = "sok.repub.0001"
    base = capture_and_package(client, ident)
    # Packaging immediately reclaims the upright cache
    assert not (station.item_dir(ident) / "upright").exists()

    # Re-opening a preview before push recreates only that leaf, and push cleans it again
    assert client.get(f"{base}/leaves/1/image").status_code == 200
    assert (station.item_dir(ident) / "upright").exists()

    pushed = client.post(f"{base}/push")
    assert pushed.status_code == 200, pushed.text
    body = pushed.json()
    assert body["submitted"] is True and body["job_id"] == "job-0001" and body["repub_state"] == "pending"
    assert not (station.item_dir(ident) / "upright").exists()  # cleaned after upload_queued

    # Repub zip contains preimage members + identifier.txt + metadata.xml while on-disk preimage stays pure
    assert {"0000.jp2", "0001.jp2", "0002.jp2", "0003.jp2", "scandata.json", "identifier.txt", "metadata.xml"} == set(
        repub_state["submitted_zips"]["job-0001"]
    )
    assert repub_state["jobs"]["job-0001"]["language"] == "kan"
    assert "<identifier>sok.repub.0001</identifier>" in repub_state["jobs"]["job-0001"]["meta"]

    # Repub marks the job under_correction for leaf 2
    repub_state["jobs"]["job-0001"]["status"] = "under_correction"
    repub_state["jobs"]["job-0001"]["correction_notes"] = {"2": "Blurry text"}
    synced = client.post(f"{base}/repub-status").json()
    assert synced["state"] == "under_correction"
    assert synced["repub_state"] == "under_correction"
    assert synced["correction_notes"] == {"2": "Blurry text"}

    # Cannot submit corrections before retaking a leaf
    assert client.post(f"{base}/submit-corrections").status_code == 409

    # Retake leaf 2 and submit corrections
    assert client.post(f"{base}/leaves/2/retake").status_code == 200
    assert client.get(base).json()["corrected_leaves"] == [2]
    res = client.post(f"{base}/submit-corrections")
    assert res.status_code == 200, res.text
    assert res.json()["leaves"] == [2] and res.json()["repub_state"] == "pending"
    assert repub_state["correction_zips"][ident] == ["0002.jp2"]

    after = client.get(base).json()
    assert after["state"] == "upload_queued" and after["repub_state"] == "pending"
    assert after["correction_notes"] == {} and after["corrected_leaves"] == []


def test_repub_settings_validation_and_standalone_collection_sets(tmp_path):
    client, station = make_station(tmp_path)
    assert client.put("/api/station", json={"repub_url": "ftp://bad"}).status_code == 422
    ok = client.put("/api/station", json={"repub_url": "https://repub.sok.in/", "repub_token": "tok-1"})
    assert ok.status_code == 200
    assert ok.json()["settings"]["repub_url"] == "https://repub.sok.in"
    assert isinstance(station.repub, RepubApiClient)

    # Standalone collection set creation and editing
    added = client.post("/api/collection-sets", json={
        "name": "vijaya-evening-college",
        "collections": "vijaya-evening-college; JaiGyan",
        "contributor": "Servants of Knowledge",
    })
    assert added.status_code == 201, added.text
    assert (tmp_path / "station" / "collection_sets.json").exists()
    assert client.post("/api/items", json={
        "identifier": "sok.vec.0001", "title": "VEC Book", "collection_set": "vijaya-evening-college"
    }).status_code == 201
    edited = client.patch("/api/collection-sets/vijaya-evening-college", json={"sponsor": "Test Sponsor"})
    assert edited.status_code == 200 and edited.json()["sponsor"] == "Test Sponsor"


def test_offline_fallback_stages_to_scribe_books_and_retry_push(tmp_path):
    from fastapi import FastAPI as _FastAPI
    offline_app = _FastAPI()
    @offline_app.post("/submit/")
    def _down():
        return JSONResponse({"error": "upstream unavailable"}, status_code=503)

    client, station = make_station(
        tmp_path,
        repub_http=TestClient(offline_app),
        repub_url="http://repub.local",
        repub_token="repub-secret-token",
    )
    # Default local_books_dir is scribe_books inside data_dir
    assert station.local_books_dir() == tmp_path / "station" / "scribe_books"

    # Also verify configuring custom local_books_dir works
    custom_dir = tmp_path / "custom_scribe_books"
    res = client.put("/api/station", json={"local_books_dir": str(custom_dir)})
    assert res.status_code == 200
    assert res.json()["settings"]["local_books_dir"] == str(custom_dir)
    station.repub = RepubApiClient("http://repub.local", "repub-secret-token", http=TestClient(offline_app))

    ident = "sok.offline.0001"
    base = capture_and_package(client, ident)
    pushed = client.post(f"{base}/push")
    assert pushed.status_code == 200, pushed.text
    body = pushed.json()
    assert body["submitted"] is False
    assert body["staged_locally"] is True
    assert body["repub_state"] == "local_queued"
    assert (custom_dir / ident / f"{ident}_jp2.zip").exists()
    item = client.get(base).json()
    assert item["state"] == "upload_queued"
    assert item["repub_state"] == "local_queued"

    # Recover Repub and retry-push from local books folder
    repub_app, repub_state = fake_repub_app()
    station.repub = RepubApiClient("http://repub.local", "repub-secret-token", http=TestClient(repub_app))
    retried = client.post(f"{base}/retry-push")
    assert retried.status_code == 200, retried.text
    rbody = retried.json()
    assert rbody["submitted"] is True
    assert rbody["job_id"] == "job-0001"
    assert rbody["repub_state"] == "pending"
    assert "job-0001" in repub_state["submitted_zips"]
    after = client.get(base).json()
    assert after["repub_job_id"] == "job-0001"
    assert after["repub_state"] == "pending"


def test_retry_upload_and_output_resolve_across_partial_staged_and_migrated_paths(tmp_path):
    import shutil
    from openscribe.config import Settings
    from openscribe.service import Station
    from openscribe.store import Store

    repub_app, repub_state = fake_repub_app("tok-1")
    client, station = make_station(
        tmp_path,
        repub_http=TestClient(repub_app),
        repub_url="http://repub.local",
        repub_token="tok-1",
    )

    # 1. Partial/stale directory in scribe_books/<id> (missing _preimage.zip) must NOT shadow items/<uuid>/package/
    ident = "sok.partial.staged"
    base = capture_and_package(client, ident)
    uid = station.store.get_item(ident)["id"]
    stale_staged = station.local_books_dir() / ident
    (stale_staged / "raw").mkdir(parents=True, exist_ok=True)
    (stale_staged / f"old.name_preimage.zip").write_bytes(b"stale")
    station.store.set_state(uid, "upload_queued")

    retried = client.post(f"{base}/retry-push")
    assert retried.status_code == 200, retried.text
    assert retried.json()["submitted"] is True
    assert retried.json()["job_id"] == "job-0001"

    # 2. retry_upload in OutboxClient (blank repub_url) must never delete staged dir when pkg_dir == outbox/ident
    ident2 = "sok.local.safe"
    base2 = capture_and_package(client, ident2)
    uid2 = station.store.get_item(ident2)["id"]
    staged2 = station.local_books_dir() / ident2
    staged2.mkdir(parents=True, exist_ok=True)
    for f in (station.item_dir(uid2) / "package").iterdir():
        shutil.copy2(f, staged2 / f.name)
    shutil.rmtree(station.item_dir(uid2) / "package")
    station.store.set_state(uid2, "upload_queued")
    assert client.put("/api/station", json={"repub_url": ""}).status_code == 200
    assert (staged2 / f"{ident2}_jp2.zip").exists()
    out_retry = client.post(f"{base2}/retry-push")
    assert out_retry.status_code == 200, out_retry.text
    assert (staged2 / f"{ident2}_jp2.zip").exists()

    # 3. Orphaned old-identifier folder from an interrupted legacy rename is recovered on startup migration
    rec_root = tmp_path / "recover"
    rec_root.mkdir(parents=True)
    st_db = Store(rec_root / "station.db")
    rec_uid = "22222222-3333-4444-8555-666666666666"
    st_db.create_item(
        id=rec_uid, identifier="sok.renamed.final", title="Recovered Book",
        collection_set="ServantsOfKnowledge-Print", operator="op1", state="upload_queued",
    )
    st_db.add_event(rec_uid, "identifier_renamed (sok.old.before -> sok.renamed.final)", operator="op1")
    orphan_pkg = rec_root / "orphan_items" / "sok.old.before_1700000000" / "package"
    orphan_pkg.mkdir(parents=True)
    (orphan_pkg / "sok.renamed.final_preimage.zip").write_bytes(b"ZIPDATA")

    rec_station = Station(Settings(data_dir=str(rec_root), scan_mode="book"))
    assert (rec_root / "items" / rec_uid / "package" / "sok.renamed.final_preimage.zip").read_bytes() == b"ZIPDATA"
    assert not (rec_root / "orphan_items" / "sok.old.before_1700000000").exists()
    assert rec_station.inspect_output("sok.renamed.final")["packaged"] is True

