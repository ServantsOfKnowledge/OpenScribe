"""The station connected to a real portal, in one process.

Needs the portal code: the openscribe-portal repo cloned next to this one, or its path in
OPENSCRIBE_PORTAL_SRC. Skipped otherwise, so this repo's tests still run on their own.
"""
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
PORTAL_SRC = Path(os.environ["OPENSCRIBE_PORTAL_SRC"]) if os.environ.get("OPENSCRIBE_PORTAL_SRC") else next(
    (p for p in (ROOT / "openscribe-portal", ROOT / "OpenScribe-Portal") if p.exists()),
    ROOT / "openscribe-portal",
)
if PORTAL_SRC.exists():
    sys.path.insert(0, str(PORTAL_SRC))
portal_app = pytest.importorskip("portal.app", reason="openscribe-portal not found next to this repo")

from openscribe.app import create_app  # noqa: E402
from openscribe.config import Settings, SettingsError  # noqa: E402
from openscribe.service import Station  # noqa: E402

H = {"X-OpenScribe": "1"}
PORTAL_ADMIN = {"username": "om@sok.in", "name": "Om", "password": "portal-pass-1", "center_code": "tt_sok", "center_name": "SoK Bengaluru"}
URL = "http://testserver"


class Down:
    """A network that is down."""
    def post(self, *a, **k):
        raise ConnectionError("network unreachable")


@pytest.fixture
def portal(tmp_path):
    c = TestClient(portal_app.create_app(data_dir=str(tmp_path / "portal")), headers=H)
    assert c.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    return c


def portal_station(portal, name="ttscribe13.sok.archive.org"):
    cid = portal.get("/api/centers").json()[0]["id"]
    return portal.post("/api/stations", json={"name": name, "center_id": cid}).json()


def station_app(tmp_path, http, name="station"):
    settings = Settings(data_dir=tmp_path / name, sim_size=(300, 200), jp2_ratio=10.0, jp2_workers=2, portal_sync_seconds=0)
    st = Station(settings, portal_http=http)
    return TestClient(create_app(settings, st), headers=H), st


def connect(portal, tmp_path, name="station"):
    """A new station enrolled from its first-run screen, with the portal admin signed in."""
    ps = portal_station(portal)
    client, st = station_app(tmp_path, portal, name)
    r = client.post("/api/auth/enroll", json={"url": URL, "code": ps["enroll_code"]})
    assert r.status_code == 200, r.text
    assert client.post("/api/auth/login", json={"username": PORTAL_ADMIN["username"], "password": PORTAL_ADMIN["password"]}).status_code == 200
    return client, st, ps


def sign_in(client, username, password):
    client.cookies.clear()
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_first_run_connects_and_brings_agents(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    status = client.get("/api/auth/status").json()
    assert status["setup_needed"] is False and status["portal"]["enrolled"] is True and status["portal"]["online"] is True
    assert status["agent"]["role"] == "admin"  # portal admins are station admins
    client.cookies.clear()
    assert client.post("/api/auth/setup", json={"username": "x", "name": "X", "password": "local-pass-1"}).status_code == 409
    assert client.post("/api/auth/enroll", json={"url": URL, "code": "AAAA-BBBB-CCCC"}).status_code == 409
    assert portal.get(f"/api/stations/{ps['id']}").json()["online"] is True


def test_bad_code_and_bad_address(portal, tmp_path):
    client, _ = station_app(tmp_path, portal)
    assert client.post("/api/auth/enroll", json={"url": URL, "code": "WRONG-CODE-1"}).status_code == 422
    assert client.post("/api/auth/enroll", json={"url": "ftp://portal", "code": "x"}).status_code == 422
    down, _ = station_app(tmp_path, Down(), "down")
    r = down.post("/api/auth/enroll", json={"url": URL, "code": "AAAA-BBBB-CCCC"})
    assert r.status_code == 502 and "Cannot reach" in r.json()["detail"]
    assert client.get("/api/auth/status").json()["setup_needed"] is True  # nothing half-done


def test_central_settings_apply_and_lock(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    portal.patch(f"/api/stations/{ps['id']}/settings", json={"jp2_ratio": 22, "scanning_center": "tt_sok_b",
                                                             "book_defaults": {"language": "Kan", "ppi": 400}})
    client.post("/api/portal/sync")
    got = client.get("/api/station").json()
    assert got["managed"] is True and got["settings"]["jp2_ratio"] == 22 and got["settings"]["scanning_center"] == "tt_sok_b"
    assert got["settings"]["scanner"] == "ttscribe13.sok.archive.org"
    # the station page sends everything; central keys are dropped, cameras still save
    put = client.put("/api/station", json={**got["settings"], "jp2_ratio": 99, "cameras": {"insert": {"rotation": 180}}})
    assert put.status_code == 200 and put.json()["settings"]["jp2_ratio"] == 22
    assert put.json()["settings"]["cameras"]["insert"]["rotation"] == 180
    saved = json.loads((tmp_path / "station" / "station.json").read_text())
    assert "jp2_ratio" not in saved and saved["cameras"]["insert"]["rotation"] == 180  # station.json keeps only local settings
    with pytest.raises(SettingsError):
        st.s.apply({"jp2_ratio": 10})
    book = client.post("/api/items", json={"identifier": "sok.central.0001", "title": "Central"}).json()
    assert (book["language"], book["ppi"]) == ("Kan", 400)


def test_collection_sets_come_from_the_portal(portal, tmp_path):
    client, st, _ = connect(portal, tmp_path)
    portal.post("/api/collection-sets", json={"name": "vijaya-evening-college", "collections": ["vijaya-evening-college", "JaiGyan"],
                                              "contributor": "Servants of Knowledge"})
    assert client.post("/api/items", json={"identifier": "sok.cs.0001", "title": "T", "collection_set": "vijaya-evening-college"}).status_code == 422
    client.post("/api/portal/sync")
    assert "vijaya-evening-college" in [c["name"] for c in client.get("/api/config").json()["collection_sets"]]
    assert client.post("/api/items", json={"identifier": "sok.cs.0001", "title": "T", "collection_set": "vijaya-evening-college"}).status_code == 201


def test_agents_follow_the_portal(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    cid = portal.get("/api/centers").json()[0]["id"]
    ravi = portal.post("/api/users", json={"username": "ravi", "name": "Ravi", "password": "agent-pass-1", "role": "agent", "center_id": cid}).json()
    assert sign_in(client, "ravi", "agent-pass-1").status_code == 401  # not synced yet
    sign_in(client, PORTAL_ADMIN["username"], PORTAL_ADMIN["password"]); client.post("/api/portal/sync")
    agent = TestClient(client.app, headers=H)
    assert sign_in(agent, "ravi", "agent-pass-1").status_code == 200
    assert agent.get("/api/station").status_code == 403  # agents are agents here too
    assert client.post("/api/agents", json={"username": "local", "name": "L", "password": "local-pass-1"}).status_code == 409
    assert [a["source"] for a in client.get("/api/agents").json()] == ["portal", "portal"]
    # deactivated in the portal: signed out at the station on the next sync
    portal.patch(f"/api/users/{ravi['id']}", json={"active": False})
    client.post("/api/portal/sync")
    assert agent.get("/api/items").status_code == 401
    assert sign_in(agent, "ravi", "agent-pass-1").status_code == 403
    # limited to another station: removed from this one
    other = portal_station(portal, "ttscribe14.sok.archive.org")
    portal.patch(f"/api/users/{ravi['id']}", json={"active": True, "stations": [other["id"]]})
    client.post("/api/portal/sync")
    assert sign_in(agent, "ravi", "agent-pass-1").status_code == 403


def test_local_agents_cannot_sign_in_once_connected(portal, tmp_path):
    client, st = station_app(tmp_path, portal)
    client.post("/api/auth/setup", json={"username": "local-admin", "name": "Local", "password": "local-pass-1"})
    ps = portal_station(portal)
    assert client.post("/api/portal/enroll", json={"url": URL, "code": ps["enroll_code"]}).status_code == 200
    client.cookies.clear()
    assert sign_in(client, "local-admin", "local-pass-1").status_code == 401
    assert sign_in(client, PORTAL_ADMIN["username"], PORTAL_ADMIN["password"]).status_code == 200


def test_books_and_events_reach_the_portal(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    base = "/api/items/sok.push.0001"
    client.post("/api/items", json={"identifier": "sok.push.0001", "title": "Pushed"})
    for _ in range(2):
        client.post(f"{base}/shoot")
    client.post("/api/portal/sync")
    row = portal.get("/api/books").json()[0]
    assert (row["identifier"], row["state"], row["leaf_count"], row["operator"]) == ("sok.push.0001", "scribing", 4, PORTAL_ADMIN["username"])
    client.post(f"{base}/finish"); client.post(f"{base}/package"); client.post(f"{base}/push")
    client.post("/api/portal/sync")
    detail = portal.get(f"/api/stations/{ps['id']}/books/sok.push.0001").json()
    assert detail["state"] == "upload_queued"
    events = [e["event"] for e in detail["events"]]
    assert events[0] == "uuid_assigned" and events[-1] == "upload_queued" and "packaging_completed" in events
    assert len(events) == len(set((e["event"], e["ts"]) for e in detail["events"]))  # nothing sent twice
    cams = portal.get(f"/api/stations/{ps['id']}").json()["status"]["cameras"]
    assert {c["role"] for c in cams} == {"left", "right", "insert"}


def test_offline_station_keeps_working_and_catches_up(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    cid = portal.get("/api/centers").json()[0]["id"]
    portal.post("/api/users", json={"username": "ravi", "name": "Ravi", "password": "agent-pass-1", "role": "agent", "center_id": cid})
    client.post("/api/portal/sync")
    st.portal._http = Down()  # the network goes down
    r = client.post("/api/portal/sync")
    assert r.status_code == 502 and client.get("/api/portal").json()["online"] is False
    agent = TestClient(client.app, headers=H)
    assert sign_in(agent, "ravi", "agent-pass-1").status_code == 200  # from the synced copy
    agent.post("/api/items", json={"identifier": "sok.offline.0001", "title": "Offline"})
    agent.post("/api/items/sok.offline.0001/shoot")
    pw = agent.post("/api/auth/password", json={"current": "agent-pass-1", "new": "agent-pass-2"})
    assert pw.status_code == 503 and "reach the portal" in pw.json()["detail"]
    # a restart while still offline: settings, sets and agents come from the cache
    client2, st2 = station_app(tmp_path, Down())
    assert st2.s.managed is True and st2.portal.enrolled is True
    assert sign_in(client2, "ravi", "agent-pass-1").status_code == 200
    # back online: what happened offline arrives
    st.portal._http = portal
    client.post("/api/portal/sync")
    row = next(b for b in portal.get("/api/books").json() if b["identifier"] == "sok.offline.0001")
    assert row["leaf_count"] == 2 and row["operator"] == "ravi"


def test_password_change_goes_through_the_portal(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    cid = portal.get("/api/centers").json()[0]["id"]
    portal.post("/api/users", json={"username": "ravi", "name": "Ravi", "password": "agent-pass-1", "role": "agent", "center_id": cid})
    client.post("/api/portal/sync")
    agent = TestClient(client.app, headers=H)
    sign_in(agent, "ravi", "agent-pass-1")
    assert agent.post("/api/auth/password", json={"current": "agent-pass-1", "new": "agent-pass-2"}).status_code == 200
    assert sign_in(agent, "ravi", "agent-pass-2").status_code == 200
    # a second station gets the new password from the portal
    other = portal_station(portal, "ttscribe14.sok.archive.org")
    c2, _ = station_app(tmp_path, portal, "station2")
    c2.post("/api/auth/enroll", json={"url": URL, "code": other["enroll_code"]})
    assert sign_in(c2, "ravi", "agent-pass-2").status_code == 200


def test_revoked_station_says_so(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    portal.post(f"/api/stations/{ps['id']}/revoke")
    r = client.post("/api/portal/sync")
    assert r.status_code == 502 and "revoked" in r.json()["detail"]
    status = client.get("/api/portal").json()
    assert status["revoked"] is True and status["online"] is False and "revoked" in status["last_error"]


def test_disconnect_returns_to_standalone(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    assert client.post("/api/portal/disconnect").status_code == 200
    assert st.s.managed is False
    assert client.put("/api/station", json={"jp2_ratio": 40}).json()["settings"]["jp2_ratio"] == 40
    saved = json.loads((tmp_path / "station" / "station.json").read_text())
    assert saved["scanner"] == "ttscribe13.sok.archive.org"  # central values kept as local ones
    client.cookies.clear()
    assert sign_in(client, PORTAL_ADMIN["username"], PORTAL_ADMIN["password"]).status_code == 200  # now a local agent
    assert client.post("/api/agents", json={"username": "local", "name": "L", "password": "local-pass-1"}).status_code == 201


def test_repub_settings_and_status_sync_with_portal(portal, tmp_path):
    from test_repub import fake_repub_app
    from openscribe.repub import RepubApiClient

    client, st, ps = connect(portal, tmp_path)
    assert client.post("/api/collection-sets", json={"name": "local-set", "collections": ["x"], "contributor": "SoK"}).status_code == 409

    repub_app, repub_state = fake_repub_app("portal-repub-token")
    portal.patch(f"/api/stations/{ps['id']}/settings", json={"repub_url": "http://repub.local", "repub_token": "portal-repub-token"})
    client.post("/api/portal/sync")
    assert st.s.repub_url == "http://repub.local" and st.s.repub_token == "portal-repub-token"
    assert isinstance(st.repub, RepubApiClient)

    st.repub = RepubApiClient("http://repub.local", "portal-repub-token", http=TestClient(repub_app))
    st._custom_repub = True
    base = "/api/items/sok.portalrepub.0001"
    client.post("/api/items", json={"identifier": "sok.portalrepub.0001", "title": "Portal Repub"})
    client.post(f"{base}/shoot"); client.post(f"{base}/shoot")
    client.post(f"{base}/finish"); client.post(f"{base}/package"); client.post(f"{base}/push")
    client.post("/api/portal/sync")
    detail = portal.get(f"/api/stations/{ps['id']}/books/sok.portalrepub.0001").json()
    assert detail["repub_job_id"] == "job-0001" and detail["repub_state"] == "pending"


def test_diagnostics_and_remote_detect_reach_portal(portal, tmp_path):
    client, st, ps = connect(portal, tmp_path)
    local_diag = client.get("/api/station/diagnostics")
    assert local_diag.status_code == 200 and "os" in local_diag.json()

    queued = portal.post(f"/api/stations/{ps['id']}/diagnose", json={"command": "detect_cameras"})
    assert queued.status_code == 200 and queued.json()["pending_commands"] == ["detect_cameras"]

    client.post("/api/portal/sync")
    station_info = portal.get(f"/api/stations/{ps['id']}").json()
    assert station_info["pending_commands"] == []
    diag = station_info["status"]["diagnostics"]
    assert diag["os"] and diag["detected"] and isinstance(diag["detected"]["cameras"], list)

    # Portal can also switch station cameras and pull camera configs remotely
    pushed = portal.post(f"/api/stations/{ps['id']}/cameras", json={"cameras": {
        "left": {"backend": "mobile", "port": "left", "rotation": -90},
        "right": {"backend": "simulated", "rotation": 90},
        "insert": {"backend": "simulated", "rotation": 90},
    }})
    assert pushed.status_code == 200 and pushed.json()["pending_cameras"]["left"]["backend"] == "mobile"
    assert portal.post(f"/api/stations/{ps['id']}/diagnose", json={"command": "pull_camera_config"}).status_code == 200
    client.post("/api/portal/sync")
    assert st.s.camera("left").backend == "mobile"
    after = portal.get(f"/api/stations/{ps['id']}").json()
    assert after["pending_cameras"] is None
    assert after["status"]["diagnostics"]["camera_configs"]["cameras"]["left"]["backend"] == "mobile"


def test_offline_remote_station_keeps_internet_items_open_and_auto_catches_up_to_portal(portal, tmp_path, monkeypatch):
    from fastapi import FastAPI as _FastAPI
    from fastapi.responses import JSONResponse as _JSONResponse
    import openscribe.metadata_extract as me
    from openscribe.repub import RepubApiClient
    from test_repub import fake_repub_app

    client, st, ps = connect(portal, tmp_path)

    # Configure Repub pointing to an unreachable upstream initially
    offline_repub = _FastAPI()
    @offline_repub.post("/submit/")
    def _down_submit():
        return _JSONResponse({"error": "offline"}, status_code=503)

    portal.patch(f"/api/stations/{ps['id']}/settings", json={"repub_url": "http://repub.local", "repub_token": "tok-1"})
    client.post("/api/portal/sync")
    st.repub = RepubApiClient("http://repub.local", "tok-1", http=TestClient(offline_repub))
    st._custom_repub = True

    # Remote station loses internet: Portal unreachable & external ISBN lookup fails
    st.portal._http = Down()
    st._isbn_fetcher = lambda url, timeout=5.0: (_ for _ in ()).throw(OSError("no internet"))
    monkeypatch.setattr(
        me,
        "ocr_leaf_text",
        lambda *a, **kw: {"text": "Remote Heritage Volume\nCopyright 2022\nISBN 978-0-14-032872-1", "engine": "tesseract"},
    )

    ident = "sok.offline.remote.1"
    base = f"/api/items/{ident}"
    assert client.post("/api/items", json={"identifier": ident, "title": "Remote Heritage Volume"}).status_code == 201
    assert client.post(f"{base}/shoot").status_code == 200
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "left", "page_type": "Title"}).status_code == 200
    assert client.post(f"{base}/insert", json={"kind": "page", "side": "right", "page_type": "Technical"}).status_code == 200
    assert client.post(f"{base}/shoot").status_code == 200

    # Offline metadata + ISBN extraction queues isbn_lookup in pending_online
    ext = client.post(f"{base}/extract-metadata", json={"lookup_isbn": True})
    assert ext.status_code == 200
    b_mid = ext.json()["item"]
    assert b_mid["kept_open"] is True
    assert any(t["type"] == "isbn_lookup" and t["isbn"] == "9780140328721" for t in b_mid["pending_online"])

    # Staff confirms Technical rights decision + Internet Archive license while still offline (In Copyright -> noindex & printdisabled)
    assert client.post(
        f"{base}/confirm-metadata",
        json={
            "fields": {"isbn": "9780140328721"},
            "rights_status": "in_copyright",
            "license_url": "https://creativecommons.org/licenses/by-nc-nd/4.0/",
            "rights_statement": "Copyrighted heritage work; printdisabled access only",
        },
    ).status_code == 200
    assert client.post(f"{base}/finish").status_code == 200
    assert client.post(f"{base}/package").status_code == 200

    # Push to Repub fails offline -> staged to scribe_books and kept open with repub_upload too
    pushed = client.post(f"{base}/push")
    assert pushed.status_code == 200 and pushed.json()["repub_state"] == "local_queued" and pushed.json()["kept_open"] is True
    b_offline = client.get(base).json()
    assert {t["type"] for t in b_offline["pending_online"]} == {"isbn_lookup", "repub_upload"}
    assert b_offline["kept_open"] is True and b_offline["local_staged"] is True
    p_stat = client.get("/api/portal").json()
    assert p_stat["pending_online_books"] == 1 and p_stat["unsynced_books"] == 1 and p_stat["local_staged_books"] == 1

    # Stage 1 reconnect: Portal returns while Repub & ISBN API are STILL down -> Portal sees open item + full rights/metadata
    st.portal._http = portal
    assert client.post("/api/portal/sync").status_code == 200
    open_list = portal.get("/api/books?open_only=true").json()
    assert len(open_list) == 1 and open_list[0]["identifier"] == ident
    detail_mid = portal.get(f"/api/stations/{ps['id']}/books/{ident}").json()
    assert detail_mid["kept_open"] is True
    assert detail_mid["local_staged"] is True
    assert detail_mid["isbn"] == "9780140328721"
    assert detail_mid["rights_status"] == "in_copyright"
    assert detail_mid["license_url"] == "https://creativecommons.org/licenses/by-nc-nd/4.0/"
    assert detail_mid["rights_statement"] == "Copyrighted heritage work; printdisabled access only"
    assert detail_mid["rights_noindex"] is True and detail_mid["rights_printdisabled"] is True
    assert {t["type"] for t in detail_mid["pending_online"]} == {"isbn_lookup", "repub_upload"}
    assert portal.get("/api/overview").json()["kept_open_books"] == 1

    # Stage 2 reconnect: Repub & ISBN API come back -> single sync_now auto-resolves pending online tasks and updates Portal
    repub_app, repub_state = fake_repub_app("tok-1")
    st.repub = RepubApiClient("http://repub.local", "tok-1", http=TestClient(repub_app))
    st._isbn_fetcher = lambda url, timeout=5.0: (
        {"ISBN:9780140328721": {"title": "Remote Heritage Volume", "authors": [{"name": "A. Archivist"}], "publishers": [{"name": "SoK Press"}], "publish_date": "2022"}}
        if "openlibrary.org" in url else {}
    )
    assert client.post("/api/portal/sync").status_code == 200

    b_after = client.get(base).json()
    assert b_after["kept_open"] is False and b_after["pending_online"] == []
    assert b_after["repub_job_id"] == "job-0001" and b_after["repub_state"] == "pending"
    assert b_after["metadata_suggestion"]["proposals"]["creator"]["proposed"] == "A. Archivist"

    detail_final = portal.get(f"/api/stations/{ps['id']}/books/{ident}").json()
    assert detail_final["kept_open"] is False
    assert detail_final["pending_online"] == []
    assert detail_final["repub_job_id"] == "job-0001" and detail_final["repub_state"] == "pending"
    assert portal.get("/api/books?open_only=true").json() == []
    assert portal.get("/api/overview").json()["kept_open_books"] == 0


def test_portal_remote_service_restart_and_boot_reconciliation(portal, tmp_path, monkeypatch):
    from openscribe import updater

    client, st, ps = connect(portal, tmp_path)

    # Queue remote restart from Portal (both dedicated endpoint and diagnose endpoint deduplicate cleanly)
    r_q = portal.post(f"/api/stations/{ps['id']}/restart")
    assert r_q.status_code == 200
    st_info = r_q.json()
    assert "restart_service" in st_info["pending_commands"]
    assert st_info["release_status"] == "restarting"

    calls = []
    orig_sched = updater.schedule_service_restart

    def spy_sched(data_dir, **kw):
        # By the time restart is scheduled, Portal must already have consumed restart_service and seen restarting state
        after = portal.get(f"/api/stations/{ps['id']}").json()
        assert after["pending_commands"] == []
        assert after["update_state"]["state"] == "restarting"
        calls.append({"data_dir": str(data_dir), **kw})
        return {"ok": True, "mode": "test_hook", "delay_s": kw.get("delay_s", 0.6)}

    monkeypatch.setattr(updater, "schedule_service_restart", spy_sched)
    assert client.post("/api/portal/sync").status_code == 200
    assert len(calls) == 1 and calls[0]["trigger"] == "restart_service"

    # Simulate updated_restart_required from same process vs after a new process boot
    updater.save_update_state(st.root, {
        "state": "updated_restart_required",
        "latest_commit": "abc1234",
        "process_boot_id": updater._PROCESS_BOOT_ID,
    })
    assert updater.load_update_state(st.root)["state"] == "updated_restart_required"

    updater.save_update_state(st.root, {
        "state": "restarting",
        "latest_commit": "abc1234",
        "process_boot_id": "previousboot1",
    })
    reconciled = updater.load_update_state(st.root)
    assert reconciled["state"] == "up_to_date"
    assert "restarted cleanly" in reconciled["message"].lower()

    # Local admin POST /api/station/restart calls schedule_service_restart safely
    monkeypatch.setattr(updater, "schedule_service_restart", lambda d, **kw: orig_sched(d, **{**kw, "_exit_fn": lambda: None, "delay_s": 0.0}))
    local_r = client.post("/api/station/restart")
    assert local_r.status_code == 200 and local_r.json()["ok"] is True
    assert updater.load_update_state(st.root)["state"] == "restarting"

    # Stale up_to_date state from an older commit reconciles onto current running commit on new boot
    updater.save_update_state(st.root, {
        "state": "up_to_date",
        "latest_version": "0123456",
        "latest_commit": "0123456",
        "update_available": False,
        "process_boot_id": "olderboot99",
    })
    st_reconciled = updater.load_update_state(st.root)
    assert st_reconciled["latest_commit"] != "0123456"
    assert "Takshashila" in st_reconciled["latest_version"]

    # Package deploy mode without writable pip source fails cleanly instead of queuing Docker rebuild
    pkg_dir = tmp_path / "pkg_install_no_git"
    pkg_dir.mkdir()
    monkeypatch.setattr(updater, "_deploy_mode", lambda _rd: "package")
    pkg_res = updater.apply_update(pkg_dir, st.root)
    assert pkg_res["ok"] is False
    assert "Docker" not in pkg_res["error"]


def test_station_identifier_rename_and_delete_propagate_to_portal(portal, tmp_path):
    import threading

    client, st, ps = connect(portal, tmp_path)
    assert client.post("/api/items", json={"identifier": "sok.before.name", "title": "Rename Test"}).status_code == 201
    assert client.post("/api/items/sok.before.name/shoot").status_code == 200
    assert client.post("/api/portal/sync").status_code == 200
    assert [b["identifier"] for b in portal.get("/api/books").json()] == ["sok.before.name"]

    # Rename via PATCH /api/items/{id} and sync -> old identifier must disappear from Portal
    res = client.patch("/api/items/sok.before.name", json={"identifier": "sok.after.name", "title": "Renamed Title"})
    assert res.status_code == 200 and res.json()["identifier"] == "sok.after.name"
    assert client.post("/api/portal/sync").status_code == 200
    books = portal.get("/api/books").json()
    assert [(b["identifier"], b["title"]) for b in books] == [("sok.after.name", "Renamed Title")]
    assert portal.get(f"/api/stations/{ps['id']}/books/sok.before.name").status_code == 404

    # Simulate legacy Portal row + already-advanced cursors on station: next single sync must heal Portal
    portal.app.state.portal.db.run(
        "UPDATE books SET item_uuid = '', identifier = 'sok.before.name', title = 'Stale Old' WHERE station_id = ?",
        (ps["id"],),
    )
    assert client.post("/api/portal/sync").status_code == 200
    healed = portal.get("/api/books").json()
    assert [(b["identifier"], b["title"]) for b in healed] == [("sok.after.name", "Renamed Title")]

    # Test request_sync() wakes background loop immediately rather than waiting full interval
    woke = threading.Event()
    orig_sync = st.portal.sync_now
    def _spy_sync(*a, **k):
        out = orig_sync(*a, **k)
        if any(b["identifier"] == "sok.after.live" for b in portal.get("/api/books").json()):
            woke.set()
        return out
    st.portal.sync_now = _spy_sync
    st.portal.start(every=60)
    try:
        assert client.patch("/api/items/sok.after.name", json={"identifier": "sok.after.live"}).status_code == 200
        assert woke.wait(timeout=3.0)
        assert [b["identifier"] for b in portal.get("/api/books").json()] == ["sok.after.live"]
    finally:
        st.portal.stop()
        st.portal.sync_now = orig_sync

    # Removing book from queue removes it from Portal as well
    assert client.delete("/api/items/sok.after.live").status_code == 200
    assert client.post("/api/portal/sync").status_code == 200
    assert portal.get("/api/books").json() == []


def test_station_auto_update_pauses_captures_and_waits_for_active_jobs(portal, tmp_path, monkeypatch):
    import time
    from openscribe import updater

    client, st, ps = connect(portal, tmp_path)
    applied = []
    monkeypatch.setattr(
        updater,
        "apply_update",
        lambda repo_dir, data_dir, **kw: applied.append(kw) or {
            "ok": True, "changed": True, "queued_for_host": False,
            "update_state": {"state": "updated_restart_required", "message": "Updated"},
        },
    )

    # 1. While packaging/capture is active, _pause_and_apply_update does not run apply_update yet and does NOT lock capture
    with st._jobs_lock:
        st._pkg_jobs["busy-pkg"] = {"status": "running"}
    try:
        res_busy = st.portal._pause_and_apply_update(
            target_commit="abc9999", trigger="auto", requested_by="portal-auto",
            restart=False, quiesce_timeout_s=0.05, _allow_bg_wait=False,
        )
        assert res_busy["deferred_until_idle"] is True
        assert applied == []
        assert updater.load_update_state(st.root)["state"] == "waiting_for_idle"
        assert st.is_maintenance_paused() is False
    finally:
        with st._jobs_lock:
            st._pkg_jobs.pop("busy-pkg", None)

    # 2. Local update pause blocks new capture/sync operations while held, and auto-expires after TTL
    st.set_update_pause(True, "Applying update", ttl_s=5.0)
    try:
        assert st.is_maintenance_paused() is True
        assert client.post("/api/items", json={"identifier": "sok.paused.upd", "title": "Paused Test"}).status_code == 201
        shoot_r = client.post("/api/items/sok.paused.upd/shoot")
        assert shoot_r.status_code == 503
        # Simulate stale pause past TTL -> clears automatically so station never stays trapped
        with st._capture_lock:
            st._update_pause["started_at"] = time.time() - 60.0
        assert st.is_maintenance_paused() is False
    finally:
        st.set_update_pause(False)

    # 3. Once idle, _pause_and_apply_update applies update and holds pause until restart completes
    res_idle = st.portal._pause_and_apply_update(
        target_commit="abc9999", trigger="auto", requested_by="portal-auto",
        restart=False, quiesce_timeout_s=0.05, _allow_bg_wait=False,
    )
    assert res_idle["ok"] is True and res_idle["changed"] is True
    assert len(applied) == 1 and applied[0]["target_commit"] == "abc9999"
    assert st.is_maintenance_paused() is True
    st.set_update_pause(False)

    # 4. Docker host-queued updates do NOT trap station in maintenance mode
    monkeypatch.setattr(
        updater,
        "apply_update",
        lambda repo_dir, data_dir, **kw: {
            "ok": True, "changed": False, "queued_for_host": True,
            "update_state": {"state": "queued_host_update", "pending_request": True},
        },
    )
    res_dock = st.portal._pause_and_apply_update(
        target_commit="abc9999", trigger="auto", requested_by="portal-auto",
        restart=True, quiesce_timeout_s=0.05, _allow_bg_wait=False,
    )
    assert res_dock["queued_for_host"] is True
    assert st.is_maintenance_paused() is False


def test_apply_update_handles_moved_remote_tag(tmp_path):
    """Git apply_update must force-sync moved release tags without 'would clobber existing tag'."""
    import subprocess
    from openscribe import updater

    env = {
        **__import__("os").environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    clone = tmp_path / "clone"
    data = tmp_path / "data"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(remote), str(work)], check=True, capture_output=True)
    (work / "f.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "checkout", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "add", "f.txt"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "c1"], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "tag", "v0.4.0"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "main", "--tags"], check=True, capture_output=True)

    subprocess.run(["git", "clone", "-b", "main", str(remote), str(clone)], check=True, capture_output=True)

    # Move remote tag v0.4.0 onto a newer commit
    (work / "f.txt").write_text("v2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "commit", "-am", "c2"], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "tag", "-f", "v0.4.0"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "origin", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "-f", "origin", "v0.4.0"], check=True, capture_output=True)

    res = updater.apply_update(clone, data, branch="main", restart=False)
    assert res["ok"] is True, res.get("error")
    assert res["changed"] is True
    assert (clone / "f.txt").read_text(encoding="utf-8") == "v2\n"


def test_mantapa_operator_name_syncs_and_backfills_portal(portal, tmp_path):
    from openscribe import auth

    client, st, _ps = connect(portal, tmp_path)
    try:
        # First create an older book attributed to Mantapa email before operator display name was populated
        op = st.store.create_operator(
            username="lakshmi@sok.in",
            name="lakshmi@sok.in",
            role="agent",
            password_hash=auth.hash_password("pass12345"),
            source="sok_mantapa",
            active=True,
        )
        cset = st.s.book_defaults["collection_set"]
        st.create_item(
            identifier="sok.mantapa.name.1",
            title="Name Test",
            collection_set=cset,
            actor={"id": op["id"], "username": "lakshmi@sok.in", "name": "lakshmi@sok.in", "role": "agent"},
        )
        assert client.post("/api/portal/sync").status_code == 200

        # Update operator display name (as happens on Mantapa login) -> next Portal sync backfills existing book
        st.store.update_operator(op["id"], name="Lakshmi Devi")
        assert client.post("/api/portal/sync").status_code == 200
        b = portal.get("/api/books").json()[0]
        assert b["operator"] == "lakshmi@sok.in"
        assert b["operator_name"] == "Lakshmi Devi"
        detail = portal.get(f"/api/stations/{b['station_id']}/books/sok.mantapa.name.1").json()
        assert detail["operator_name"] == "Lakshmi Devi"
        assert any(ev.get("operator_name") == "Lakshmi Devi" for ev in detail["events"])
    finally:
        st.close()


def test_portal_verifies_backup_and_triggers_remote_station_cleanup(portal, tmp_path):
    """Portal verifies Primary + backup copies before queuing remote cleanup; Station prunes safely and reports freed bytes."""
    import shutil

    primary = tmp_path / "srv_primary"
    secondary = tmp_path / "srv_secondary"
    assert portal.put("/api/archive/settings", json={
        "primary_dir": str(primary),
        "secondary_dir": str(secondary),
        "require_all_backups_before_delete": True,
    }).status_code == 200

    client, st, ps = connect(portal, tmp_path)
    try:
        portal.patch(f"/api/stations/{ps['id']}/settings", json={"archive_auto_prune": "off"})
        client.post("/api/portal/sync")

        item = client.post("/api/items", json={"identifier": "remote_clean_1", "title": "Remote Clean Test"}).json()
        uid = item["id"]
        assert client.post(f"/api/items/{uid}/shoot").status_code == 200
        assert client.post(f"/api/items/{uid}/shoot").status_code == 200
        assert client.post(f"/api/items/{uid}/finish").status_code == 200
        assert client.post(f"/api/items/{uid}/package").status_code == 200

        st.archive_sync.sync_item(uid)
        assert client.post("/api/portal/sync").status_code == 200
        assert (st.item_dir(uid) / "package" / "remote_clean_1_preimage.zip").is_file()
        assert (st.item_dir(uid) / "raw" / "0000.jpg").is_file()

        st_info_before = portal.get(f"/api/stations/{ps['id']}").json()
        assert st_info_before["archive_verified_books"] == 1
        assert st_info_before["cleanup_ready_full"] == 1

        # Break secondary copy temporarily -> Portal refuses to queue cleanup (409)
        sec_book = list(secondary.rglob("remote_clean_1_preimage.zip"))[0]
        sec_bak = sec_book.with_suffix(".bak")
        shutil.move(str(sec_book), str(sec_bak))
        fail = portal.post(f"/api/stations/{ps['id']}/cleanup", json={"mode": "full_local"})
        assert fail.status_code == 409

        # Restore secondary copy -> Portal live-verifies & queues verify_and_prune
        shutil.move(str(sec_bak), str(sec_book))
        q = portal.post(f"/api/stations/{ps['id']}/cleanup", json={"mode": "full_local"})
        assert q.status_code == 200, q.text
        qj = q.json()
        assert qj["queued"] is True and qj["verified_count"] == 1
        assert qj["verified_identifiers"] == ["remote_clean_1"]

        # Station sync picks up verify_and_prune command, deletes local files safely, and reports back
        st._last_capture_at = 0.0
        assert client.post("/api/portal/sync").status_code == 200
        assert not (st.item_dir(uid) / "package").exists()
        assert not (st.item_dir(uid) / "raw").exists()
        assert st._item(uid)["local_pruned_at"] is not None

        st_info_after = portal.get(f"/api/stations/{ps['id']}").json()
        assert st_info_after["cleanup_ready_full"] == 0
        assert st_info_after["last_cleanup"]["pruned_books"] == 1
        assert st_info_after["last_cleanup"]["freed_bytes"] > 0
    finally:
        st.close()






