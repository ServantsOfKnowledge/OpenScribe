"""Tests for SOK Mantapa (sok-remaster) authentication and live scan-activity sync."""
from __future__ import annotations

import json
import time
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from openscribe.app import create_app
from openscribe.config import CENTRAL_KEYS, DEFAULT_MANTAPA_URL, Settings, load_settings
from openscribe.repub import RepubApiClient
from openscribe.service import Station
from tests.test_repub import fake_repub_app

H = {"X-OpenScribe": "1"}
MANTAPA_URL = "http://mantapa.test"


class SwitchableHttp:
    """Delegate HTTP calls to a swappable TestClient/Down backend."""

    def __init__(self, target):
        self.target = target

    def get(self, *args, **kwargs):
        return self.target.get(*args, **kwargs)

    def post(self, *args, **kwargs):
        return self.target.post(*args, **kwargs)

    def put(self, *args, **kwargs):
        return self.target.put(*args, **kwargs)


class DownHttp:
    """Simulates Mantapa server unreachable."""

    def get(self, *args, **kwargs):
        raise ConnectionError("network unreachable")

    def post(self, *args, **kwargs):
        raise ConnectionError("network unreachable")

    def put(self, *args, **kwargs):
        raise ConnectionError("network unreachable")


def make_mantapa_backend():
    """Create an in-memory FastAPI app mirroring ServantsOfKnowledge/sok-remaster."""
    state = {
        "users": {
            "op1@sok.org": {
                "id": "user-op-1",
                "email": "op1@sok.org",
                "password": "mantapa-pass-1",
                "name": "Asha Operator",
                "role": "user",
                "status": "active",
                "centre_id": "centre-blr",
                "centre_name": "SOK Bengaluru",
                "staff_id": "staff-101",
                "staff_name": "Asha Operator",
            },
            "lead@sok.org": {
                "id": "user-lead-1",
                "email": "lead@sok.org",
                "password": "mantapa-lead-1",
                "name": "Ravi Lead",
                "role": "manager",
                "status": "active",
                "centre_id": "centre-blr",
                "centre_name": "SOK Bengaluru",
                "staff_id": "staff-201",
                "staff_name": "Ravi Lead",
            },
            "suspended@sok.org": {
                "id": "user-susp-1",
                "email": "suspended@sok.org",
                "password": "mantapa-susp-1",
                "name": "Suspended Staff",
                "role": "user",
                "status": "suspended",
                "centre_id": "centre-blr",
                "centre_name": "SOK Bengaluru",
                "staff_id": "staff-301",
                "staff_name": "Suspended Staff",
            },
        },
        "tokens": {},
        "stations": [
            {
                "id": "st-1",
                "name": "ttscribe13.sok.archive.org",
                "station_type": "scribe",
                "centre_id": "centre-blr",
                "centre_name": "SOK Bengaluru",
            },
            {
                "id": "st-2",
                "name": "ttscribe99.sok.archive.org",
                "station_type": "scribe",
                "centre_id": "centre-blr",
                "centre_name": "SOK Bengaluru",
            },
        ],
        "projects": [
            {
                "id": "proj-1",
                "name": "Kannada Literature Archive",
                "code": "KLA",
                "centre_id": "centre-blr",
                "partner_name": "Public Library",
            },
            {
                "id": "proj-2",
                "name": "Gazetteers Digitization",
                "code": "GAZ",
                "centre_id": "centre-blr",
                "partner_name": "State Archive",
            },
        ],
        "user_station_sessions": {},
        "books": {},
        "login_events": [],
        "create_calls": 0,
        "update_calls": 0,
        "pushed_calls": [],
    }

    api = FastAPI()

    def current_user(authorization: str | None = Header(default=None)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Not authenticated")
        token = authorization.split(" ", 1)[1].strip()
        email = state["tokens"].get(token)
        if not email:
            raise HTTPException(status_code=401, detail="Invalid token")
        user = state["users"][email]
        return {k: v for k, v in user.items() if k != "password"}

    @api.post("/api/auth/login")
    def login(body: dict):
        email = (body.get("email") or "").strip().lower()
        password = body.get("password") or ""
        user = state["users"].get(email)
        if not user or user["password"] != password:
            raise HTTPException(status_code=401, detail="Incorrect email or password")
        if user.get("status") != "active":
            raise HTTPException(status_code=403, detail=f"Account is {user.get('status')}")
        token = f"tok-{user['id']}-{uuid.uuid4().hex[:8]}"
        state["tokens"][token] = email
        state["login_events"].append(email)
        public_user = {k: v for k, v in user.items() if k != "password"}
        return {"access_token": token, "token_type": "bearer", "user": public_user}

    @api.get("/api/auth/me")
    def me(user: dict = Depends(current_user)):
        return user

    @api.get("/api/scan-stations")
    def list_stations(user: dict = Depends(current_user)):
        return state["stations"]

    @api.post("/api/user-station/select")
    def select_station(body: dict, user: dict = Depends(current_user)):
        sid = body.get("station_id")
        st = next((s for s in state["stations"] if s["id"] == sid), None)
        if not st:
            raise HTTPException(status_code=404, detail="Scan station not found")
        session = {
            "user_id": user["id"],
            "station_id": st["id"],
            "station_name": st["name"],
            "centre_id": st.get("centre_id"),
            "centre_name": st.get("centre_name"),
        }
        state["user_station_sessions"][user["id"]] = session
        return session

    @api.get("/api/projects")
    def list_projects(user: dict = Depends(current_user)):
        return state["projects"]

    @api.get("/api/scanned-books/by-identifier/{identifier}")
    def get_by_identifier(identifier: str, user: dict = Depends(current_user)):
        for doc in state["books"].values():
            if doc["identifier"] == identifier:
                return doc
        raise HTTPException(status_code=404, detail="Scanned book not found")

    @api.get("/api/scanned-books/search")
    def search_books(q: str = "", field: str = "", exact: str = "", limit: int = 20, user: dict = Depends(current_user)):
        term = (q or "").strip().lower()
        docs = list(state["books"].values())
        if not term:
            return {"results": docs[:limit], "total_count": len(docs)}
        hits = []
        for doc in docs:
            if field == "identifier":
                val = str(doc.get("identifier") or "").lower()
                ok = (val == term) if exact.lower() == "true" else val.startswith(term)
            else:
                hay = " ".join(str(doc.get(k) or "") for k in ("book_name", "title", "identifier", "author")).lower()
                ok = term in hay
            if ok:
                hits.append(doc)
        return {"results": hits[:limit], "total_count": len(hits)}

    @api.post("/api/scanned-books")
    def create_book(body: dict, user: dict = Depends(current_user)):
        state["create_calls"] += 1
        for field in ("book_name", "pages_scanned", "identifier"):
            if not body.get(field):
                raise HTTPException(status_code=400, detail=f"{field} is required")
        if any(b["identifier"] == body["identifier"] for b in state["books"].values()):
            raise HTTPException(
                status_code=400,
                detail="A book with this identifier already exists. Please use a unique identifier.",
            )
        sess = state["user_station_sessions"].get(user["id"]) or {}
        project = next((p for p in state["projects"] if p["id"] == body.get("project_id")), None)
        book_id = f"mb-{len(state['books']) + 1}"
        doc = {
            "id": book_id,
            "book_name": body["book_name"],
            "pages_scanned": int(body["pages_scanned"]),
            "identifier": body["identifier"],
            "author": body.get("author"),
            "publisher": body.get("publisher"),
            "published_year": body.get("published_year"),
            "isbn": body.get("isbn"),
            "language": body.get("language"),
            "notes": body.get("notes"),
            "project_id": body.get("project_id"),
            "project_name": project["name"] if project else body.get("project_name"),
            "station_id": body.get("station_id") or sess.get("station_id"),
            "station_name": body.get("station_name") or sess.get("station_name"),
            "destination": body.get("destination") or "repub",
            "scribe_state": body.get("scribe_state") or "",
            "scan_stage": body.get("scan_stage") or "",
            "scan_stage_label": body.get("scan_stage_label") or "",
            "scanned_by_user_id": user["id"],
            "scanned_by_staff_id": user.get("staff_id"),
            "centre_id": user.get("centre_id"),
            "repub_pushed": False,
            "ia_pushed": False,
        }
        state["books"][book_id] = doc
        return doc

    @api.put("/api/scanned-books/{book_id}")
    def update_book(book_id: str, body: dict, user: dict = Depends(current_user)):
        state["update_calls"] += 1
        doc = state["books"].get(book_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Book not found")
        if user["role"] not in ("admin", "manager") and doc["scanned_by_user_id"] != user["id"]:
            raise HTTPException(status_code=403, detail="Not authorized to update this book")
        new_ident = body.get("identifier")
        if new_ident and new_ident != doc["identifier"]:
            if any(b["identifier"] == new_ident and b["id"] != book_id for b in state["books"].values()):
                raise HTTPException(status_code=400, detail="Identifier already exists")
        for key, value in body.items():
            if value is not None:
                doc[key] = value
        if body.get("project_id"):
            project = next((p for p in state["projects"] if p["id"] == body["project_id"]), None)
            if project:
                doc["project_name"] = project["name"]
        return doc

    @api.post("/api/scanned-books/{book_id}/pushed")
    def mark_pushed(book_id: str, body: dict, user: dict = Depends(current_user)):
        doc = state["books"].get(book_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Book not found")
        target = body.get("target")
        pushed = bool(body.get("pushed", True))
        if target == "repub":
            doc["repub_pushed"] = pushed
        elif target == "ia":
            doc["ia_pushed"] = pushed
        state["pushed_calls"].append({"book_id": book_id, "target": target, "pushed": pushed})
        return doc

    return TestClient(api), state


def make_station(tmp_path, mantapa_http, *, portal_http=None, repub_http=None, name="station"):
    repub_url = "http://repub.test" if repub_http else ""
    repub_token = "repub-secret-token" if repub_http else ""
    settings = Settings(
        data_dir=tmp_path / name,
        sim_size=(300, 200),
        jp2_ratio=10.0,
        jp2_workers=2,
        portal_sync_seconds=0,
        scanner="ttscribe13.sok.archive.org",
        repub_url=repub_url,
        repub_token=repub_token,
    )
    repub = RepubApiClient(repub_url, repub_token, http=repub_http) if repub_http else None
    st = Station(settings, portal_http=portal_http, mantapa_http=mantapa_http, repub=repub)
    client = TestClient(create_app(settings, st), headers=H)
    r = client.post("/api/auth/setup", json={"username": "admin", "name": "Station Admin", "password": "local-admin-pass"})
    assert r.status_code == 200, r.text
    return client, st


def enable_mantapa(client, url=MANTAPA_URL, *, station_id="", station_name="", project_id="", project_name=""):
    r = client.put(
        "/api/station",
        json={
            "sok_portal_enabled": True,
            "sok_portal_url": url,
            "sok_portal_station_id": station_id,
            "sok_portal_station_name": station_name,
            "sok_portal_project_id": project_id,
            "sok_portal_project_name": project_name,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_mantapa_ui_and_unauth_auth_status(tmp_path, monkeypatch):
    assert DEFAULT_MANTAPA_URL == "https://mantapa.servantsofknowledge.in"
    assert Settings().sok_portal_url == DEFAULT_MANTAPA_URL
    assert Settings().sok_portal_enabled is False

    monkeypatch.setenv("OPENSCRIBE_SOK_PORTAL_ENABLED", "1")
    env_cfg = load_settings(tmp_path / "env_only")
    assert env_cfg.sok_portal_enabled is True
    assert env_cfg.sok_portal_url == DEFAULT_MANTAPA_URL
    monkeypatch.delenv("OPENSCRIBE_SOK_PORTAL_ENABLED", raising=False)

    mantapa_client, _ = make_mantapa_backend()
    client, _ = make_station(tmp_path, mantapa_client)
    # Bare hostname normalizes cleanly with https:// and strips trailing /api
    bare = enable_mantapa(client, url="mantapa.servantsofknowledge.in/api/")
    assert bare["settings"]["sok_portal_url"] == "https://mantapa.servantsofknowledge.in"
    enable_mantapa(client)

    html = client.get("/").text
    for marker in ("SOK Mantapa", "m-enabled", "m-url", "m-station", "m-project", "syncMantapaBookBtn"):
        assert marker in html

    client.cookies.clear()
    status = client.get("/api/auth/status").json()
    assert status["setup_needed"] is False
    assert status["agent"] is None
    assert status["sok_portal"]["enabled"] is True
    assert status["sok_portal"]["url"] == MANTAPA_URL


def test_mantapa_login_station_bind_role_map_and_secret_hygiene(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    client, st = make_station(tmp_path, mantapa_client)
    enable_mantapa(client)

    client.cookies.clear()
    # Wrong password rejected with 401
    bad = client.post(
        "/api/auth/login",
        json={"username": "op1@sok.org", "password": "wrong", "provider": "sok_mantapa"},
    )
    assert bad.status_code == 401

    # Suspended user rejected cleanly
    susp = client.post(
        "/api/auth/login",
        json={"username": "suspended@sok.org", "password": "mantapa-susp-1", "provider": "sok_mantapa"},
    )
    assert susp.status_code == 403
    assert "suspended" in susp.json()["detail"].lower()

    # Valid operator login via "auto" falls through local to SOK Mantapa, records attendance & auto-matches station st-1
    ok = client.post(
        "/api/auth/login",
        json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "auto"},
    )
    assert ok.status_code == 200, ok.text
    agent = ok.json()["agent"]
    assert agent["username"] == "op1@sok.org"
    assert agent["role"] == "agent"
    assert agent["source"] == "sok_mantapa"
    assert agent["sok_staff_id"] == "staff-101"
    assert agent["sok_station_id"] == "st-1"
    assert agent["sok_station_name"] == "ttscribe13.sok.archive.org"
    assert mstate["login_events"] == ["op1@sok.org"]
    assert mstate["user_station_sessions"]["user-op-1"]["station_id"] == "st-1"

    # Non-secret hygiene: sok_token must NEVER appear in API JSON responses
    for ep in ("/api/auth/status", "/api/station"):
        dumped = json.dumps(client.get(ep).json())
        assert "tok-" not in dumped
        assert "sok_token" not in dumped

    # Load station/project options for the signed-in Mantapa operator
    opts = client.get("/api/mantapa/options").json()
    assert [s["id"] for s in opts["stations"]] == ["st-1", "st-2"]
    assert [p["id"] for p in opts["projects"]] == ["proj-1", "proj-2"]
    assert opts["auto_matched_station"]["id"] == "st-1"

    # Manager maps to admin role
    client.cookies.clear()
    lead = client.post(
        "/api/auth/login",
        json={"username": "lead@sok.org", "password": "mantapa-lead-1", "provider": "sok_mantapa"},
    )
    assert lead.status_code == 200
    assert lead.json()["agent"]["role"] == "admin"
    assert [a["username"] for a in client.get("/api/agents").json()]
    agents_dump = json.dumps(client.get("/api/agents").json())
    assert "tok-" not in agents_dump and "sok_token" not in agents_dump


def test_mantapa_live_scan_lifecycle_update_rename_and_repub(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    repub_app, repub_state = fake_repub_app()
    client, st = make_station(tmp_path, mantapa_client, repub_http=TestClient(repub_app))
    enable_mantapa(client, project_id="proj-1", project_name="Kannada Literature Archive")

    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )

    # 1. Create book with 0 pages -> syncing right away skips cleanly without failing pages_scanned validation
    created = client.post(
        "/api/items",
        json={
            "identifier": "sok.vayu.initial",
            "title": "Vayu Purana",
            "creator": "Vyasa",
            "publisher": "SOK Press",
            "date": "1954",
            "isbn": "9780000000001",
            "language": "kan",
            "sok_project_id": "proj-2",
        },
    )
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    st.mantapa.sync_pending()
    assert mstate["books"] == {}
    assert mstate["create_calls"] == 0

    # 2. Shoot spreads while scribing -> automatically syncs initial scan record to Mantapa
    shoot1 = client.post("/api/items/sok.vayu.initial/shoot")
    assert shoot1.status_code == 200, shoot1.text
    st.mantapa.sync_pending()
    assert len(mstate["books"]) == 1
    assert mstate["create_calls"] == 1
    mbook_live = next(iter(mstate["books"].values()))
    assert mbook_live["identifier"] == "sok.vayu.initial"
    assert mbook_live["scribe_state"] == "scribing"
    assert mbook_live["scan_stage"] == "scribing"
    assert mbook_live["pages_scanned"] >= 1

    # Additional spread capture while scribing -> updates the existing record cleanly
    assert client.post("/api/items/sok.vayu.initial/shoot").status_code == 200
    st.mantapa.sync_pending()
    assert len(mstate["books"]) == 1
    assert mstate["create_calls"] == 1

    # 3. Finish capture -> updates Mantapa with final total pages, scan timing & review stage
    assert client.post("/api/items/sok.vayu.initial/finish").status_code == 200
    st.mantapa.sync_pending()
    assert len(mstate["books"]) == 1
    assert mstate["create_calls"] == 1
    assert mstate["update_calls"] >= 1
    mbook = next(iter(mstate["books"].values()))
    assert mbook["identifier"] == "sok.vayu.initial"
    assert mbook["book_name"] == "Vayu Purana"
    assert mbook["pages_scanned"] == 2
    assert mbook["leaf_count"] == 4
    assert mbook["scan_seconds"] is not None
    assert mbook["scribe_state"] == "ready_for_packaging"
    assert mbook["scan_stage"] == "review"
    assert mbook["author"] == "Vyasa"
    assert mbook["publisher"] == "SOK Press"
    assert mbook["published_year"] == "1954"
    assert mbook["isbn"] == "9780000000001"
    assert mbook["language"] == "kan"
    assert mbook["project_id"] == "proj-2"
    assert mbook["project_name"] == "Gazetteers Digitization"
    assert mbook["station_id"] == "st-1"
    assert mbook["scanned_by_staff_id"] == "staff-101"

    # 4. Post-finish edit metadata + rename identifier -> updates the SAME Mantapa record via PUT
    patch_meta = client.patch(
        "/api/items/sok.vayu.initial",
        json={
            "identifier": "sok.vayu.revised",
            "title": "Vayu Purana Vol 1",
            "creator": "Maharshi Vyasa",
            "sok_project_id": "proj-1",
        },
    )
    assert patch_meta.status_code == 200, patch_meta.text
    st.mantapa.sync_pending()

    assert len(mstate["books"]) == 1
    assert mstate["create_calls"] == 1
    assert mstate["update_calls"] >= 1
    mbook = mstate["books"][mbook["id"]]
    assert mbook["identifier"] == "sok.vayu.revised"
    assert mbook["book_name"] == "Vayu Purana Vol 1"
    assert mbook["pages_scanned"] == 2
    assert mbook["author"] == "Maharshi Vyasa"
    assert mbook["project_id"] == "proj-1"
    assert mbook["project_name"] == "Kannada Literature Archive"

    # Item payload exposes safe sok_sync status without leaking token
    item_data = client.get("/api/items/sok.vayu.revised").json()
    assert item_data["id"] == uid
    assert item_data["sok_sync"]["book_id"] == mbook["id"]
    assert item_data["sok_sync"]["synced_pages"] == 2
    assert item_data["sok_sync"]["dirty"] is False
    assert "sok_token" not in json.dumps(item_data)

    # 5. Confirm metadata -> package -> push upload (repub) triggers POST /pushed
    assert (
        client.post(
            "/api/items/sok.vayu.revised/confirm-metadata",
            json={"rights_status": "public_domain", "rights_note": "Public domain"},
        ).status_code
        == 200
    )
    assert client.post("/api/items/sok.vayu.revised/package").status_code == 200
    r_upload = client.post("/api/items/sok.vayu.revised/push")
    assert r_upload.status_code == 200, r_upload.text
    st.mantapa.sync_pending()
    assert repub_state["jobs"]
    assert mbook["repub_pushed"] is True
    assert any(c["book_id"] == mbook["id"] and c["target"] == "repub" and c["pushed"] is True for c in mstate["pushed_calls"])


def test_mantapa_duplicate_identifier_recovery(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    # Pre-seed an existing book in Mantapa with the same identifier (e.g. from earlier manual entry)
    mstate["books"]["mb-existing"] = {
        "id": "mb-existing",
        "book_name": "Old Title",
        "pages_scanned": 1,
        "identifier": "sok.preexisting.book",
        "scanned_by_user_id": "user-op-1",
        "scanned_by_staff_id": "staff-101",
        "repub_pushed": False,
        "ia_pushed": False,
    }
    client, st = make_station(tmp_path, mantapa_client)
    enable_mantapa(client)
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "op1@sok.org", "password": "mantapa-pass-1"}).status_code == 200

    assert client.post("/api/items", json={"identifier": "sok.preexisting.book", "title": "Updated Book Title"}).status_code == 201
    assert client.post("/api/items/sok.preexisting.book/shoot").status_code == 200
    res = client.post("/api/items/sok.preexisting.book/mantapa-sync")
    assert res.status_code == 200, res.text
    assert res.json()["synced"] is True
    assert res.json()["sok_book_id"] == "mb-existing"
    assert mstate["books"]["mb-existing"]["book_name"] == "Updated Book Title"
    assert mstate["books"]["mb-existing"]["pages_scanned"] == 1


def test_mantapa_offline_cached_login_and_catchup_sync(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    net = SwitchableHttp(mantapa_client)
    client, st = make_station(tmp_path, net)
    enable_mantapa(client)

    # First login while online caches password hash + sok_user_id + station
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "op1@sok.org", "password": "mantapa-pass-1"}).status_code == 200

    # Take Mantapa offline
    net.target = DownHttp()
    client.cookies.clear()
    offline_login = client.post("/api/auth/login", json={"username": "op1@sok.org", "password": "mantapa-pass-1"})
    assert offline_login.status_code == 200, offline_login.text
    assert offline_login.json()["agent"]["source"] == "sok_mantapa"

    # Scan & finish while offline -> succeeds immediately; finished book queued dirty locally
    assert client.post("/api/items", json={"identifier": "sok.offline.book", "title": "Offline Book"}).status_code == 201
    assert client.post("/api/items/sok.offline.book/shoot").status_code == 200
    assert client.post("/api/items/sok.offline.book/shoot").status_code == 200
    assert client.post("/api/items/sok.offline.book/finish").status_code == 200
    st.mantapa.sync_pending()
    item_offline = client.get("/api/items/sok.offline.book").json()
    assert item_offline["sok_sync"]["dirty"] is True
    assert item_offline["sok_sync"]["last_error"]
    assert mstate["books"] == {}

    # Restore Mantapa and run catch-up sync
    net.target = mantapa_client
    catchup = client.post("/api/mantapa/sync").json()
    assert catchup["synced"] >= 1
    assert catchup["pending"] == 0
    assert "sok.offline.book" in {b["identifier"] for b in mstate["books"].values()}


def test_mantapa_background_worker_syncs_on_finish_and_edits(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    client, st = make_station(tmp_path, mantapa_client)
    enable_mantapa(client)
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"username": "op1@sok.org", "password": "mantapa-pass-1"}).status_code == 200

    st.mantapa.start()
    try:
        assert client.post("/api/items", json={"identifier": "sok.bg.book", "title": "BG Coalesce"}).status_code == 201
        # Mid-scan shots stay local and do NOT hit Mantapa yet
        assert client.post("/api/items/sok.bg.book/shoot").status_code == 200
        assert client.post("/api/items/sok.bg.book/shoot").status_code == 200
        time.sleep(0.25)
        assert mstate["books"] == {}

        # Finishing capture triggers immediate background worker sync
        assert client.post("/api/items/sok.bg.book/finish").status_code == 200
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if any(b["identifier"] == "sok.bg.book" and b["pages_scanned"] == 2 for b in mstate["books"].values()):
                break
            time.sleep(0.1)

        assert any(b["identifier"] == "sok.bg.book" and b["pages_scanned"] == 2 for b in mstate["books"].values())
    finally:
        st.mantapa.stop()


def test_mantapa_operator_survives_portal_agent_sync_pruning(tmp_path):
    mantapa_client, _ = make_mantapa_backend()
    client, st = make_station(tmp_path, mantapa_client)
    enable_mantapa(client)

    # Create a portal-sourced agent and a Mantapa-sourced operator
    st.store.create_operator(
        username="portal.agent@sok.org",
        name="Portal Agent",
        role="agent",
        password_hash="x",
        source="portal",
        active=True,
    )
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )

    # Run PortalLink._sync_agents with empty roster -> prunes portal-sourced agents, keeps sok_mantapa
    st.portal._sync_agents([])

    portal_op = st.store.get_operator_by_username("portal.agent@sok.org")
    mantapa_op = st.store.get_operator_by_username("op1@sok.org")
    assert portal_op is not None and portal_op["active"] == 0
    assert mantapa_op is not None and mantapa_op["active"] == 1 and mantapa_op["source"] == "sok_mantapa"

    # Mantapa settings remain station-local (not overwritten or locked by portal CENTRAL_KEYS)
    assert not any(k.startswith("sok_portal_") for k in CENTRAL_KEYS)
    assert st.s.sok_portal_enabled is True
    assert st.s.sok_portal_url == MANTAPA_URL


def test_mantapa_never_backfills_old_local_books_or_steals_operator_credit(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    client, st = make_station(tmp_path, mantapa_client)

    # Local admin creates and shoots an old pre-Mantapa book before Mantapa is even enabled
    assert client.post("/api/items", json={"identifier": "sok.old.local", "title": "Old Local Book"}).status_code == 201
    assert client.post("/api/items/sok.old.local/shoot").status_code == 200

    # Also pre-create a Portal/pre-Mantapa book under the SAME email op1@sok.org before Mantapa is enabled
    st.store.create_operator(
        username="op1@sok.org",
        name="Asha Operator",
        role="agent",
        password_hash="x",
        source="portal",
        active=True,
    )
    old_same_user = st.create_item(
        identifier="sok.old.sameuser",
        title="Old Same-Operator Book",
        actor={"username": "op1@sok.org"},
    )
    assert old_same_user["operator"] == "op1@sok.org"
    st.shoot_spread("sok.old.sameuser", {"username": "op1@sok.org"})

    # Enable Mantapa and sign in as op1@sok.org
    time.sleep(0.02)
    enable_mantapa(client)
    assert st.mantapa.enabled_since > float(old_same_user["created_at"])
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )

    # Touching/finishing the old pre-Mantapa book (even by its own operator) must NOT auto-sync it
    assert client.post("/api/items/sok.old.sameuser/shoot").status_code == 200
    assert client.patch("/api/items/sok.old.sameuser", json={"publisher": "Legacy Press"}).status_code == 200
    assert client.post("/api/items/sok.old.sameuser/finish").status_code == 200
    assert client.get("/api/items/sok.old.sameuser").json()["sok_sync"]["dirty"] is False

    # Creating, shooting & finishing a NEW book after Mantapa is enabled DOES queue & sync automatically
    assert client.post("/api/items", json={"identifier": "sok.new.after", "title": "New Post-Mantapa Book"}).status_code == 201
    assert client.post("/api/items/sok.new.after/shoot").status_code == 200
    assert client.post("/api/items/sok.new.after/shoot").status_code == 200
    assert client.post("/api/items/sok.new.after/finish").status_code == 200

    # Sync pending must ONLY sync the new book (neither sok.old.local nor sok.old.sameuser)
    bulk = client.post("/api/mantapa/sync").json()
    assert bulk["synced"] == 1
    assert bulk["pending"] == 0
    assert list(b["identifier"] for b in mstate["books"].values()) == ["sok.new.after"]
    # Clean up the new book from mock check before testing manual claim below
    new_id = next(iter(mstate["books"]))
    mstate["books"].pop(new_id)

    # Single-book sync without claim asks for confirmation on local-owner books instead of pushing silently
    unclaimed = client.post("/api/items/sok.old.local/mantapa-sync").json()
    assert unclaimed["skipped"] is True
    assert unclaimed["requires_claim"] is True
    assert mstate["books"] == {}

    # Explicit single-book claim pushes only that chosen legacy book
    claimed = client.post("/api/items/sok.old.local/mantapa-sync", json={"claim": True}).json()
    assert claimed["synced"] is True
    assert mstate["books"][claimed["sok_book_id"]]["scanned_by_user_id"] == "user-op-1"

    # Now create & finish a book as op1@sok.org whose Mantapa token is cleared before sync executes
    assert client.post("/api/items", json={"identifier": "sok.op1.pending", "title": "Op1 Book"}).status_code == 201
    assert client.post("/api/items/sok.op1.pending/shoot").status_code == 200
    assert client.post("/api/items/sok.op1.pending/shoot").status_code == 200
    assert client.post("/api/items/sok.op1.pending/finish").status_code == 200
    op1_row = st.store.get_operator_by_username("op1@sok.org")
    st.store.update_operator_sok(op1_row["id"], sok_token="")

    # Another Mantapa user (lead@sok.org) signs in and runs sync -> must NOT create op1's book under lead!
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "lead@sok.org", "password": "mantapa-lead-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )
    res_bulk2 = client.post("/api/mantapa/sync").json()
    assert res_bulk2["synced"] == 0
    assert res_bulk2["failed"] == 1
    assert "op1@sok.org" in res_bulk2["errors"][0]
    assert not any(b["identifier"] == "sok.op1.pending" for b in mstate["books"].values())

    # Even explicit claim=True cannot steal creation credit from another Mantapa operator
    steal_attempt = client.post("/api/items/sok.op1.pending/mantapa-sync", json={"claim": True}).json()
    assert steal_attempt["synced"] is False
    assert steal_attempt["status"] == 409

    # When op1 signs back in, sync succeeds cleanly under op1's own account!
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )
    res_op1 = client.post("/api/mantapa/sync").json()
    assert res_op1["synced"] == 1
    created_op1 = next(b for b in mstate["books"].values() if b["identifier"] == "sok.op1.pending")
    assert created_op1["scanned_by_user_id"] == "user-op-1"


def test_mantapa_earlier_books_check_skips_manual_and_syncs_missing(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    # Two books were already entered manually in Mantapa before integration:
    mstate["books"]["mb-manual-id"] = {
        "id": "mb-manual-id",
        "book_name": "Early Manual By ID",
        "pages_scanned": 120,
        "identifier": "sok.early.manual.id",
        "scan_date": "2026-12-10",
        "scanned_by_user_id": "manual-staff",
        "scanned_by_name": "Manual Staff",
        "repub_pushed": False,
        "ia_pushed": False,
    }
    mstate["books"]["mb-manual-title"] = {
        "id": "mb-manual-title",
        "book_name": "Mysore Gazetteer Vol 3",
        "pages_scanned": 250,
        "identifier": "manual.mysore.gaz.v3",
        "scan_date": "2026-12-11",
        "scanned_by_user_id": "manual-staff",
        "scanned_by_name": "Manual Staff",
        "repub_pushed": False,
        "ia_pushed": False,
    }

    client, _ = make_station(tmp_path, mantapa_client)
    for ident, title in (
        ("sok.early.manual.id", "Early Manual By ID"),
        ("sok.early.manual.title", "Mysore Gazetteer Vol 3"),
        ("sok.early.missing", "Missing Historical Book"),
    ):
        assert client.post("/api/items", json={"identifier": ident, "title": title}).status_code == 201
        assert client.post(f"/api/items/{ident}/shoot").status_code == 200

    time.sleep(0.02)
    enable_mantapa(client)
    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )

    # 1. Dry check: identifies both manually entered books (by identifier & title) and only 1 missing book
    preview = client.post("/api/mantapa/earlier-books", json={"check_only": True}).json()
    assert preview["checked"] == 3
    already_ids = {x["identifier"] for x in preview["already_on_mantapa"]}
    assert already_ids == {"sok.early.manual.id", "sok.early.manual.title"}
    assert [x["identifier"] for x in preview["to_sync"]] == ["sok.early.missing"]
    assert mstate["create_calls"] == 0 and mstate["update_calls"] == 0

    # 2. Explicit single-book claim on manual title match still refuses to overwrite/duplicate
    single = client.post("/api/items/sok.early.manual.title/mantapa-sync", json={"claim": True}).json()
    assert single["skipped"] is True
    assert single["reason"] == "already_on_mantapa"
    assert mstate["create_calls"] == 0 and mstate["update_calls"] == 0

    # 3. Sync missing earlier books -> creates ONLY sok.early.missing; manual records remain untouched!
    applied = client.post("/api/mantapa/earlier-books", json={"check_only": False}).json()
    assert [x["identifier"] for x in applied["synced"]] == ["sok.early.missing"]
    assert mstate["create_calls"] == 1
    assert mstate["update_calls"] == 0
    assert mstate["books"]["mb-manual-id"]["pages_scanned"] == 120
    assert mstate["books"]["mb-manual-id"]["scan_date"] == "2026-12-10"
    assert mstate["books"]["mb-manual-title"]["pages_scanned"] == 250
    assert mstate["books"]["mb-manual-title"]["identifier"] == "manual.mysore.gaz.v3"
    assert "sok.early.missing" in {b["identifier"] for b in mstate["books"].values()}

    manual_item = client.get("/api/items/sok.early.manual.id").json()
    assert manual_item["sok_sync"]["manual_id"] == "mb-manual-id"
    assert manual_item["sok_sync"]["book_id"] == ""


def test_mantapa_stage_updates_and_destination_choice_ia_vs_repub(tmp_path):
    mantapa_client, mstate = make_mantapa_backend()
    repub_app, repub_state = fake_repub_app()
    client, st = make_station(tmp_path, mantapa_client, repub_http=TestClient(repub_app))
    enable_mantapa(client)

    client.cookies.clear()
    assert (
        client.post(
            "/api/auth/login",
            json={"username": "op1@sok.org", "password": "mantapa-pass-1", "provider": "sok_mantapa"},
        ).status_code
        == 200
    )

    # 1. Book routed to Internet Archive instead of Repub:
    ident_ia = "sok.ia.lifecycle.1"
    assert client.post("/api/items", json={"identifier": ident_ia, "title": "IA Stage Book"}).status_code == 201
    assert client.post(f"/api/items/{ident_ia}/shoot").status_code == 200
    assert client.post(f"/api/items/{ident_ia}/shoot").status_code == 200
    assert client.post(f"/api/items/{ident_ia}/finish").status_code == 200
    st.mantapa.sync_pending()

    doc_ia = next(b for b in mstate["books"].values() if b["identifier"] == ident_ia)
    assert doc_ia["destination"] == "repub"
    assert doc_ia["scan_stage"] == "review"
    assert doc_ia["scribe_state"] == "ready_for_packaging"

    # Choose Internet Archive while in review -> updates Mantapa destination
    upd = client.patch(f"/api/items/{ident_ia}", json={"destination": "ia"})
    assert upd.status_code == 200, upd.text
    assert upd.json()["destination"] == "ia"
    st.mantapa.sync_pending()
    assert doc_ia["destination"] == "ia"

    # Package -> updates Mantapa stage to packaged; switching destination back & forth works even when packaged
    pkg = client.post(f"/api/items/{ident_ia}/package")
    assert pkg.status_code == 200, pkg.text
    st.mantapa.sync_pending()
    assert doc_ia["scan_stage"] == "packaged"
    assert doc_ia["scribe_state"] == "packaging_completed"

    # Metadata edits remain locked while packaged, whereas destination switch stays unlocked
    assert client.patch(f"/api/items/{ident_ia}", json={"title": "Blocked Rename"}).status_code == 409
    assert client.patch(f"/api/items/{ident_ia}", json={"destination": "repub"}).json()["destination"] == "repub"
    assert client.patch(f"/api/items/{ident_ia}", json={"destination": "ia"}).json()["destination"] == "ia"

    # Push with destination=ia -> stages locally in scribe_books/, skips Repub upload, marks target="ia" pushed!
    push_ia = client.post(f"/api/items/{ident_ia}/push")
    assert push_ia.status_code == 200, push_ia.text
    pj = push_ia.json()
    assert pj["destination"] == "ia"
    assert pj["repub_state"] == "ia_staged"
    assert pj["staged_locally"] is True
    assert (st.local_books_dir() / ident_ia / f"{ident_ia}_preimage.zip").exists()
    assert len(repub_state["jobs"]) == 0
    st.mantapa.sync_pending()
    assert doc_ia["scan_stage"] == "sent_ia"
    assert doc_ia["ia_pushed"] is True
    assert doc_ia["repub_pushed"] is False
    assert any(p["book_id"] == doc_ia["id"] and p["target"] == "ia" for p in mstate["pushed_calls"])

    # 2. Book routed to Repub / Research Desk + under_correction stage update:
    ident_repub = "sok.repub.lifecycle.1"
    assert client.post("/api/items", json={"identifier": ident_repub, "title": "Repub Stage Book"}).status_code == 201
    assert client.post(f"/api/items/{ident_repub}/shoot").status_code == 200
    assert client.post(f"/api/items/{ident_repub}/shoot").status_code == 200
    assert client.post(f"/api/items/{ident_repub}/finish").status_code == 200
    assert client.post(f"/api/items/{ident_repub}/package").status_code == 200
    push_repub = client.post(f"/api/items/{ident_repub}/push", json={"destination": "repub"})
    assert push_repub.status_code == 200, push_repub.text
    assert push_repub.json()["destination"] == "repub"
    assert len(repub_state["jobs"]) == 1
    st.mantapa.sync_pending()
    doc_repub = next(b for b in mstate["books"].values() if b["identifier"] == ident_repub)
    assert doc_repub["scan_stage"] == "sent_repub"
    assert doc_repub["repub_pushed"] is True
    assert doc_repub["ia_pushed"] is False

    # Flag book under_correction on Repub -> syncs scan_stage="under_correction" to Mantapa
    job_id = push_repub.json()["job_id"]
    repub_state["jobs"][job_id]["status"] = "under_correction"
    repub_state["jobs"][job_id]["correction_notes"] = {"2": "Blurry page"}
    st.sync_repub_status(ident_repub)
    st.mantapa.sync_pending()
    assert doc_repub["scan_stage"] == "under_correction"
    assert doc_repub["scribe_state"] == "under_correction"
