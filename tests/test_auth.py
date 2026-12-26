"""Scan-agent sign-in: setup, sessions, roles, lockout, and who did what."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from openscribe import auth
from openscribe.app import create_app
from openscribe.config import Settings
from conftest import ADMIN, signed_in_client

AGENT = {"username": "ravi", "name": "Ravi", "password": "agent-pass-123", "role": "agent"}
BOOK = {"identifier": "sok.auth.book0001", "title": "Auth Book"}
H = {"X-OpenScribe": "1"}


def fresh(tmp_path, **kw):
    return TestClient(create_app(Settings(data_dir=tmp_path, sim_size=(300, 200), **kw)), headers=H)


def sign_in(client, who):
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"username": who["username"], "password": who["password"]})
    assert r.status_code == 200, r.text
    return r.json()["agent"]


def test_new_station_needs_setup_once(tmp_path):
    c = fresh(tmp_path)
    status = c.get("/api/auth/status").json()
    assert status["setup_needed"] is True and status["agent"] is None
    assert c.get("/api/items").status_code == 401  # nothing works before sign-in
    me = c.post("/api/auth/setup", json=ADMIN).json()["agent"]
    assert me["role"] == "admin" and me["username"] == ADMIN["username"] and "password_hash" not in me
    assert c.get("/api/items").status_code == 200  # setup signs the admin in
    c.cookies.clear()
    again = c.post("/api/auth/setup", json={**ADMIN, "username": "intruder"})
    assert again.status_code == 409  # a second "first admin" is refused
    assert c.get("/api/auth/status").json()["setup_needed"] is False


def test_every_api_route_needs_sign_in(client):
    client.post("/api/items", json=BOOK)
    client.cookies.clear()
    base = f"/api/items/{BOOK['identifier']}"
    for method, url in [("GET", "/api/config"), ("GET", "/api/items"), ("GET", base), ("GET", f"{base}/history"),
                        ("GET", f"{base}/leaves/0/thumb"), ("GET", f"{base}/leaves/0/image"),
                        ("POST", f"{base}/shoot"), ("PATCH", base), ("GET", "/api/station"),
                        ("PUT", "/api/station"), ("GET", "/api/agents"), ("GET", "/api/cameras")]:
        assert client.request(method, url, json={}).status_code == 401, (method, url)
    assert client.get("/").status_code == 200  # the page itself loads, to show the sign-in screen


def test_changing_requests_need_the_station_header(client):
    r = client.post("/api/items", json=BOOK, headers={"X-OpenScribe": ""})
    assert r.status_code == 403
    no_header = TestClient(client.app)
    no_header.cookies = client.cookies
    assert no_header.post("/api/auth/login", json=ADMIN).status_code == 403
    assert no_header.get("/api/items").status_code == 200  # reads are fine


def test_session_cookie_is_httponly_and_strict(tmp_path):
    c = fresh(tmp_path)
    r = c.post("/api/auth/setup", json=ADMIN)
    cookie = r.headers["set-cookie"].lower()
    assert auth.COOKIE in cookie and "httponly" in cookie and "samesite=strict" in cookie


def test_wrong_password_and_lockout(client):
    client.post("/api/agents", json=AGENT)
    client.cookies.clear()
    for _ in range(4):
        assert client.post("/api/auth/login", json={**AGENT, "password": "nope-nope"}).status_code == 401
    assert client.post("/api/auth/login", json={**AGENT, "password": "nope-nope"}).status_code == 401
    locked = client.post("/api/auth/login", json=AGENT)  # even the right password waits out the lock
    assert locked.status_code == 429 and "Try again" in locked.json()["detail"]
    assert client.post("/api/auth/login", json={"username": "nobody", "password": "whatever1"}).status_code == 401


def test_agent_cannot_change_station_or_agents(client):
    client.post("/api/agents", json=AGENT)
    sign_in(client, AGENT)
    assert client.get("/api/station").status_code == 403
    assert client.put("/api/station", json={"scanner": "x.sok.archive.org"}).status_code == 403
    assert client.get("/api/agents").status_code == 403
    assert client.post("/api/agents", json={**AGENT, "username": "sneaky"}).status_code == 403
    assert client.post("/api/station/cameras/test", json={"config": {"backend": "simulated"}}).status_code == 403
    assert client.post("/api/cameras/right/preview").status_code == 200
    assert client.get("/api/config").status_code == 200 and client.get("/api/cameras").status_code == 200


def test_agent_records_who_did_what(client):
    client.post("/api/agents", json=AGENT)
    sign_in(client, AGENT)
    made = client.post("/api/items", json={**BOOK, "operator": "someone-else"}).json()
    assert made["operator"] == "ravi"  # the signed-in agent, not whatever the form said
    base = f"/api/items/{BOOK['identifier']}"
    client.post(f"{base}/shoot")
    sign_in(client, ADMIN)
    client.post(f"{base}/shoot")
    client.post(f"{base}/leaves/1/retake")
    leaves = client.get(base).json()["leaves"]
    assert [l["captured_by"] for l in leaves] == ["ravi", ADMIN["username"], ADMIN["username"], ADMIN["username"]]
    client.post(f"{base}/finish")
    events = client.get(f"{base}/history").json()
    who = {e["event"]: e["operator"] for e in events}
    assert who["identifier_assigned"] == "ravi" and who["scribing"] == "ravi"
    assert who["ready_for_packaging"] == ADMIN["username"]
    # the scribe-format log stays epoch,event
    log = (client.app.state.station.item_dir(BOOK["identifier"]) / "status_history.log").read_text().splitlines()
    assert all(len(line.split(",")) == 2 for line in log)


def test_only_admin_reassigns_a_books_operator(client):
    client.post("/api/agents", json=AGENT)
    client.post("/api/items", json=BOOK)
    base = f"/api/items/{BOOK['identifier']}"
    sign_in(client, AGENT)
    assert client.patch(base, json={"operator": "ravi"}).status_code == 403
    assert client.patch(base, json={"publisher": "OUP"}).status_code == 200
    sign_in(client, ADMIN)
    assert client.patch(base, json={"operator": "ravi"}).json()["operator"] == "ravi"


def test_admin_manages_agents(client):
    made = client.post("/api/agents", json=AGENT).json()
    assert made["role"] == "agent" and made["active"] == 1
    assert client.post("/api/agents", json=AGENT).status_code == 409  # username taken
    assert client.post("/api/agents", json={**AGENT, "username": "x y"}).status_code == 422
    assert client.post("/api/agents", json={**AGENT, "username": "short", "password": "1234"}).status_code == 422
    assert client.post("/api/agents", json={**AGENT, "username": "boss", "role": "owner"}).status_code == 422
    names = [a["username"] for a in client.get("/api/agents").json()]
    assert set(names) == {ADMIN["username"], "ravi"}
    renamed = client.patch(f"/api/agents/{made['id']}", json={"name": "Ravi K"}).json()
    assert renamed["name"] == "Ravi K"


def test_deactivating_or_resetting_signs_the_agent_out(tmp_path):
    admin = signed_in_client(tmp_path)
    agent_id = admin.post("/api/agents", json=AGENT).json()["id"]
    agent = TestClient(admin.app, headers=H)
    sign_in(agent, AGENT)
    assert agent.get("/api/items").status_code == 200
    admin.patch(f"/api/agents/{agent_id}", json={"password": "new-pass-456"})
    assert agent.get("/api/items").status_code == 401  # reset password ends the old session
    sign_in(agent, {**AGENT, "password": "new-pass-456"})
    admin.patch(f"/api/agents/{agent_id}", json={"active": False})
    assert agent.get("/api/items").status_code == 401
    blocked = agent.post("/api/auth/login", json={**AGENT, "password": "new-pass-456"})
    assert blocked.status_code == 403 and "deactivated" in blocked.json()["detail"]


def test_station_keeps_an_active_admin(client):
    me = client.get("/api/auth/status").json()["agent"]
    assert client.patch(f"/api/agents/{me['id']}", json={"role": "agent"}).status_code == 409
    assert client.patch(f"/api/agents/{me['id']}", json={"active": False}).status_code == 409
    second = client.post("/api/agents", json={**AGENT, "username": "deputy", "role": "admin"}).json()
    assert client.patch(f"/api/agents/{me['id']}", json={"active": False}).status_code == 409  # not yourself
    assert client.patch(f"/api/agents/{second['id']}", json={"role": "agent"}).status_code == 200


def test_change_own_password_keeps_this_session(tmp_path):
    a = signed_in_client(tmp_path)
    other = TestClient(a.app, headers=H)
    sign_in(other, ADMIN)
    assert a.post("/api/auth/password", json={"current": "wrong-one", "new": "fresh-pass-789"}).status_code == 403
    assert a.post("/api/auth/password", json={"current": ADMIN["password"], "new": "short"}).status_code == 422
    assert a.post("/api/auth/password", json={"current": ADMIN["password"], "new": "fresh-pass-789"}).status_code == 200
    assert a.get("/api/items").status_code == 200       # this device stays signed in
    assert other.get("/api/items").status_code == 401   # other devices sign in again
    sign_in(other, {**ADMIN, "password": "fresh-pass-789"})


def test_logout_and_session_expiry(tmp_path):
    c = signed_in_client(tmp_path, session_hours=1)
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/items").status_code == 401
    sign_in(c, ADMIN)
    db = sqlite3.connect(tmp_path / "station.db")
    db.execute("UPDATE sessions SET expires_at = ?", (time.time() - 1,)); db.commit(); db.close()
    assert c.get("/api/items").status_code == 401


def test_passwords_and_tokens_are_not_stored_in_clear(client):
    db = sqlite3.connect(client.app.state.station.store.db_path)
    stored = db.execute("SELECT password_hash FROM operators").fetchone()[0]
    token_row = db.execute("SELECT token_hash FROM sessions").fetchone()[0]
    db.close()
    assert ADMIN["password"] not in stored and stored.startswith("pbkdf2_sha256$")
    assert client.cookies.get(auth.COOKIE) != token_row and len(token_row) == 64


def test_session_length_is_a_station_setting(client):
    assert client.put("/api/station", json={"session_hours": 0}).status_code == 422
    assert client.put("/api/station", json={"session_hours": 8}).json()["settings"]["session_hours"] == 8


def test_command_line_recovery(tmp_path, monkeypatch, capsys):
    """A forgotten admin password is fixed from a shell on the station."""
    import openscribe.__main__ as cli
    signed_in_client(tmp_path).close()
    monkeypatch.setenv("OPENSCRIBE_DATA", str(tmp_path))
    monkeypatch.setenv("OPENSCRIBE_CONFIG", str(tmp_path / "none.json"))
    answers = iter(["recovered-pass-1", "recovered-pass-1"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    cli.main(["reset-password", ADMIN["username"]])
    assert "reset" in capsys.readouterr().out
    c = fresh(tmp_path)
    sign_in(c, {**ADMIN, "password": "recovered-pass-1"})
    answers = iter(["deputy-pass-1", "deputy-pass-1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": "Deputy")
    cli.main(["add-admin", "deputy"])
    sign_in(c, {"username": "deputy", "password": "deputy-pass-1"})
    assert c.get("/api/auth/status").json()["agent"]["role"] == "admin"
    with pytest.raises(SystemExit):
        cli.main(["reset-password", "nobody"])


def test_operator_scribe_check_allows_agents_without_admin_secrets(client):
    assert client.post("/api/agents", json={"name": "Meera", "username": "meera", "password": "meera-pass-1"}).status_code == 201
    c = fresh(client.app.state.station.root)
    sign_in(c, {"username": "meera", "password": "meera-pass-1"})
    # Operator can read live station check for inbuilt Scribe Guide, but not full admin diagnostics
    assert c.get("/api/station/diagnostics").status_code == 403
    chk = c.get("/api/station/scribe-check")
    assert chk.status_code == 200
    body = chk.json()
    assert len(body["cameras"]) >= 2
    assert "camera_parity" in body and "tools" in body and "pipeline" in body
    assert "logs" not in body and "repub_url" not in body


def test_require_approved_auth_blocks_open_local_setup(tmp_path):
    """Approved remote builds disable open first-run local admin setup while preserving enrollment."""
    c = fresh(tmp_path, require_approved_auth=True)
    st = c.get("/api/auth/status").json()
    assert st["setup_needed"] is False
    assert st["enroll_needed"] is True
    assert st["require_approved_auth"] is True
    r = c.post("/api/auth/setup", json=ADMIN)
    assert r.status_code == 403
    assert c.app.state.station.store.count_operators() == 0
    assert c.app.state.station.enroll_allowed() is True

