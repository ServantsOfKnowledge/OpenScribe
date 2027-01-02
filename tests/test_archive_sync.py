"""End-to-end tests for impromptu auto-packaging, _orig_raw.zip, Portal multi-tier sync & verified safe cleanup."""

import json
import os
import sys
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
PORTAL_SRC = Path(os.environ["OPENSCRIBE_PORTAL_SRC"]) if os.environ.get("OPENSCRIBE_PORTAL_SRC") else next(
    (p for p in (ROOT / "openscribe-portal", ROOT / "OpenScribe-Portal") if p.exists()),
    ROOT / "openscribe-portal",
)
if PORTAL_SRC.exists() and str(PORTAL_SRC) not in sys.path:
    sys.path.append(str(PORTAL_SRC))
portal_app = pytest.importorskip("portal.app", reason="openscribe-portal not found next to this repo")

from openscribe.app import create_app  # noqa: E402
from openscribe.config import Settings  # noqa: E402
from openscribe.service import Station, WorkflowError  # noqa: E402

H = {"X-OpenScribe": "1"}
URL = "http://testserver"
PORTAL_ADMIN = {
    "username": "om@sok.in",
    "name": "Om",
    "password": "portal-pass-1",
    "center_code": "tt_sok",
    "center_name": "SoK Bengaluru",
}


def _wait_package_done(st: Station, identifier: str, timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = st.package_job_status(identifier)
        if job.get("state") in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"Background packaging timed out for {identifier}: {st.package_job_status(identifier)}")


def test_auto_package_orig_raw_sync_and_verified_prune(tmp_path):
    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200

    # Configure Primary + Secondary + Tertiary archive folders on Portal
    primary = tmp_path / "srv_primary"
    secondary = tmp_path / "srv_secondary"
    tertiary = tmp_path / "srv_tertiary"
    cfg_res = portal.put("/api/archive/settings", json={
        "primary_dir": str(primary),
        "secondary_dir": str(secondary),
        "tertiary_dir": str(tertiary),
        "require_all_backups_before_delete": True,
    })
    assert cfg_res.status_code == 200, cfg_res.text

    # Add station + enroll code, enable auto_package_on_finish centrally on Portal
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "arch-scribe1.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={
        "archive_format": "legacy_zip",
        "auto_package_on_finish": True,
        "include_orig_raw_zip": True,
        "archive_sync_enabled": True,
        "archive_auto_prune": "off",
    }).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station",
        archive_format="legacy_zip",
        sim_size=(400, 300),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
        auto_crop_on_capture=True,
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        assert station.s.auto_package_on_finish is True
        assert station.s.include_orig_raw_zip is True
        assert station.s.archive_sync_enabled is True

        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="arch_sync_test_book",
            title="Archive Sync Test Book",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]

        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)

        # Ensure raw/ untouched camera JPEGs exist for every leaf
        raw_dir = station.item_dir(uid) / "raw"
        raw_files = sorted(raw_dir.glob("*.jpg"))
        assert len(raw_files) == 4
        raw_first_bytes = raw_files[0].read_bytes()

        # Finish triggers background auto-packaging immediately without blocking operator
        fin = station.finish(uid, actor=actor)
        assert fin.get("auto_packaged") is True
        assert fin.get("package_job", {}).get("state") in ("queued", "running", "done")

        job = _wait_package_done(station, uid)
        assert job["state"] == "done", job
        assert station._item(uid)["state"] == "packaging_completed"

        pkg_dir = station.item_dir(uid) / "package"
        pre_zip = pkg_dir / "arch_sync_test_book_preimage.zip"
        orig_zip = pkg_dir / "arch_sync_test_book_orig_raw.zip"
        chk_json = pkg_dir / "arch_sync_test_book_checksums.json"
        assert pre_zip.is_file()
        assert orig_zip.is_file()
        assert chk_json.is_file()

        with zipfile.ZipFile(orig_zip, "r") as zf:
            names = sorted(zf.namelist())
            assert len(names) == 4
            assert zf.read(names[0]) == raw_first_bytes
        chk_data = json.loads(chk_json.read_text(encoding="utf-8"))
        assert orig_zip.name in chk_data["files"]
        assert "orig_raw_members" in chk_data and len(chk_data["orig_raw_members"]) == 4

        # Sync packaged archive + _orig_raw.zip to Portal Primary + Secondary + Tertiary
        sync_res = station.sync_archive(uid, actor=actor)
        assert sync_res["ok"] is True and sync_res["state"] == "verified"
        rel = f"tt_sok/arch-scribe1.local/{uid}"
        for tier_dir in (primary, secondary, tertiary):
            assert (tier_dir / rel / orig_zip.name).is_file()
            assert (tier_dir / rel / pre_zip.name).is_file()
            assert (tier_dir / rel / ".archive_manifest.json").is_file()

        # Corrupt one server backup copy -> prune MUST refuse and preserve local files
        sec_orig = secondary / rel / orig_zip.name
        sec_orig.write_bytes(b"corrupted-backup")
        with pytest.raises(WorkflowError, match="Refusing delete"):
            station.prune_verified_local(uid, mode="raw_only", actor=actor)
        assert len(list(raw_dir.glob("*.jpg"))) == 4

        # Replicate backup from Primary on Portal -> prune raw_only succeeds cleanly
        rep = portal.post("/api/archive/replicate", json={"identifier": "arch_sync_test_book"}).json()
        assert rep["ok"] is True and rep["replicated"] >= 1

        pr_raw = station.prune_verified_local(uid, mode="raw_only", actor=actor)
        assert pr_raw["ok"] is True and pr_raw["deleted_files"] >= 4
        assert not raw_dir.exists()
        assert pre_zip.is_file() and orig_zip.is_file()

        # Full local prune removes package/capture dirs while keeping audit logs on both station & Portal
        pr_full = station.prune_verified_local(uid, mode="full_local", actor=actor)
        assert pr_full["ok"] is True
        assert not pkg_dir.exists()

        st_logs = station.archive_logs("arch_sync_test_book")
        assert {l["action"] for l in st_logs} >= {"sync_verified", "prune_blocked", "prune_raw_only", "prune_full_local"}
        p_logs = portal.get("/api/archive/logs?identifier=arch_sync_test_book").json()
        assert {l["action"] for l in p_logs} >= {"upload_committed", "verify_book", "backup_replicated", "station_prune"}

        # Station UI /output reflects _orig_raw.zip + pruned state safely via app client
        app_cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert app_cli.post("/api/auth/login", json={"username": "om@sok.in", "password": "portal-pass-1"}).status_code == 200
        out_data = app_cli.get(f"/api/items/{uid}/output").json()
        assert out_data["archive"]["local_pruned_at"] is not None
    finally:
        station.close()


def test_station_maintenance_pause_and_resume(tmp_path):
    portal = TestClient(portal_app.create_app(data_dir=str(tmp_path / "portal")), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "maint-scribe.local", "center_id": cid}).json()

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(400, 300),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="maint_book_station",
            title="Maintenance Book",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)

        # Admin enables maintenance mode on Portal
        assert portal.put("/api/maintenance", json={"enabled": True, "reason": "Upgrade Portal storage"}).status_code == 200
        station.portal.sync_now()
        assert station.is_maintenance_paused() is True
        assert station.maintenance_status()["reason"] == "Upgrade Portal storage"

        # Station pauses shooting, finishing, packaging, and archive sync cleanly (503)
        with pytest.raises(WorkflowError, match="Portal maintenance") as exc_info:
            station.shoot_spread(uid, actor=actor)
        assert exc_info.value.status == 503
        with pytest.raises(WorkflowError, match="Portal maintenance"):
            station.finish(uid, actor=actor)
        assert station.archive_sync.sync_pending().get("paused_maintenance") is True

        # Portal reflects that station acknowledged maintenance pause
        m_info = portal.get("/api/maintenance").json()
        assert m_info["stations_paused"] >= 1

        # Admin clears maintenance -> next sync unpauses station immediately
        assert portal.put("/api/maintenance", json={"enabled": False}).status_code == 200
        station.portal.sync_now()
        assert station.is_maintenance_paused() is False

        added = station.shoot_spread(uid, actor=actor)
        assert len(added) == 2
    finally:
        station.close()


def test_archive_auto_prune_after_verified_sync(tmp_path):
    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200

    primary = tmp_path / "srv_primary"
    secondary = tmp_path / "srv_secondary"
    assert portal.put("/api/archive/settings", json={
        "primary_dir": str(primary),
        "secondary_dir": str(secondary),
        "require_all_backups_before_delete": True,
    }).status_code == 200

    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "auto-cleanup.local", "center_id": cid}).json()
    assert pst["settings"]["archive_auto_prune"] == "full_local"

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(400, 300),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        assert station.s.archive_auto_prune == "full_local"
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}

        # 1. Book synced cleanly to verified Primary + Secondary -> auto-prunes full_local immediately
        item = station.create_item(
            identifier="auto_prune_book_1",
            title="Auto Prune Book",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)
        station.finish(uid, actor=actor)
        station.package(uid, actor=actor)

        pkg_dir = station.item_dir(uid) / "package"
        raw_dir = station.item_dir(uid) / "raw"
        assert pkg_dir.is_dir() and raw_dir.is_dir()

        # Active camera capture yields immediately instead of pruning/uploading mid-shot
        station._capture_inflight = 1
        busy_res = station.archive_sync.sync_pending()
        assert busy_res.get("deferred_capture") is True and pkg_dir.is_dir()

        station._capture_inflight = 0
        station._last_capture_at = 0.0
        pend_res = station.archive_sync.sync_pending()
        assert pend_res["synced"] >= 1 and pend_res["pruned"] >= 1
        assert not raw_dir.exists() and not pkg_dir.exists()
        assert station._item(uid)["local_pruned_at"] is not None
        assert (primary / f"tt_sok/auto-cleanup.local/{uid}/auto_prune_book_1_jp2.zip").is_file()
        assert (secondary / f"tt_sok/auto-cleanup.local/{uid}/auto_prune_book_1_orig_jp2.tar").is_file()

        # 2. When Repub is configured & book is waiting for Repub push, auto-prune deletes raw_only first,
        #    keeps package/ intact until state='uploaded', then removes package/ automatically on next sync_pending
        assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"repub_url": "https://repub.example.org"}).status_code == 200
        station.portal.sync_now()
        item2 = station.create_item(
            identifier="auto_prune_repub_2",
            title="Auto Prune Repub Defer",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid2 = item2["id"]
        station.shoot_spread(uid2, actor=actor)
        station.shoot_spread(uid2, actor=actor)
        station.finish(uid2, actor=actor)
        station.package(uid2, actor=actor)

        station._last_capture_at = 0.0
        r2 = station.archive_sync.sync_pending()
        assert r2["synced"] >= 1
        assert not (station.item_dir(uid2) / "raw").exists()
        assert (station.item_dir(uid2) / "package" / "auto_prune_repub_2_jp2.zip").is_file()
        assert station._item(uid2)["raw_pruned_at"] is not None
        assert station._item(uid2)["local_pruned_at"] is None

        station.store.set_state(uid2, "uploaded")
        station.store.set_repub_status(uid2, repub_job_id="job-123", repub_state="DONE")
        r2_done = station.archive_sync.sync_pending()
        assert r2_done["pruned"] >= 1
        assert not (station.item_dir(uid2) / "package").exists()
        assert station._item(uid2)["local_pruned_at"] is not None
    finally:
        station.close()


def test_archive_sync_skips_reupload_when_already_on_portal(tmp_path, monkeypatch):
    """Books already copied/synced to Portal storage are verified via SHA-256 without re-uploading chunks."""
    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "preexist.local", "center_id": cid}).json()

    settings = Settings(
        data_dir=tmp_path / "station", sim_size=(400, 300), jp2_workers=2,
        portal_sync_seconds=0, background_jp2=True, background_process=False,
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="preexisting_server_book",
            title="Already Pushed Book",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)
        station.finish(uid, actor=actor)
        station.package(uid, actor=actor)

        # Simulate deliverables already sitting on Portal Primary disk (e.g. rsynced / prior server push)
        import shutil
        station.archive_sync.collect_deliverables(station._item(uid), refresh_history=True)
        srv_book_dir = primary / f"tt_sok/preexist.local/{uid}"
        srv_book_dir.mkdir(parents=True, exist_ok=True)
        for p in (station.item_dir(uid) / "package").iterdir():
            if p.is_file():
                shutil.copy2(p, srv_book_dir / p.name)

        # Ensure upload_file is NOT called when Portal already has matching files
        uploaded_files = []
        monkeypatch.setattr(station.archive_sync, "upload_file", lambda *a, **k: uploaded_files.append(a))
        station._last_capture_at = 0.0
        res = station.archive_sync.sync_item(uid)
        assert res["ok"] is True and res["already_on_server"] is True
        assert uploaded_files == []

        listed = [it for it in station.list_items() if it["id"] == uid][0]
        assert listed["archive"]["sync_state"] == "verified"
        assert listed["archive"]["local_pruned_at"] is not None
    finally:
        station.close()


def test_package_builds_cropped_zip_and_originals_fallback_sync(tmp_path):
    """Packaging creates _cropped.zip (capture/*.jpg + scandata.json), falls back to originals/ for _orig_raw.zip, and syncs all archives."""
    import json
    import shutil
    import zipfile

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    secondary = tmp_path / "srv_secondary"
    assert portal.put("/api/archive/settings", json={
        "primary_dir": str(primary),
        "secondary_dir": str(secondary),
    }).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "bundle.local", "center_id": cid}).json()

    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"archive_format": "legacy_zip", "archive_auto_prune": "off"}).status_code == 200
    settings = Settings(
        data_dir=tmp_path / "station", sim_size=(400, 300), jp2_workers=2,
        portal_sync_seconds=0, background_jp2=True, background_process=False,
        archive_format="legacy_zip", include_orig_raw_zip=True, include_cropped_zip=True, archive_auto_prune="off",
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="cropped_and_raw_bundle",
            title="Cropped + Raw Bundle",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)

        # Simulate one leaf whose untouched master sits in originals/ rather than raw/
        idir = station.item_dir(uid)
        raw0 = idir / "raw" / "0000.jpg"
        orig0 = idir / "originals" / "0000.jpg"
        orig0.parent.mkdir(parents=True, exist_ok=True)
        if raw0.is_file() and not orig0.is_file():
            shutil.move(str(raw0), str(orig0))
        else:
            orig0.write_bytes(b"\xff\xd8\xff\xe0synthetic-original-leaf-0")

        station.finish(uid, actor=actor)
        summary = station.package(uid, actor=actor)
        pkg_dir = idir / "package"

        cropped_zip = pkg_dir / "cropped_and_raw_bundle_cropped.zip"
        orig_zip = pkg_dir / "cropped_and_raw_bundle_orig_raw.zip"
        pre_zip = pkg_dir / "cropped_and_raw_bundle_preimage.zip"
        assert cropped_zip.is_file() and summary.get("cropped_zip") == str(cropped_zip)
        assert orig_zip.is_file() and summary.get("orig_raw_zip") == str(orig_zip)
        assert pre_zip.is_file()

        with zipfile.ZipFile(cropped_zip, "r") as zf:
            names = set(zf.namelist())
            assert "scandata.json" in names
            assert {"0000.jpg", "0001.jpg", "0002.jpg", "0003.jpg"}.issubset(names)

        with zipfile.ZipFile(orig_zip, "r") as zf:
            assert "0000.jpg" in zf.namelist()

        chk = json.loads((pkg_dir / "cropped_and_raw_bundle_checksums.json").read_text())
        assert "cropped_and_raw_bundle_cropped.zip" in chk["files"]
        assert "0000.jpg" in chk["cropped_members"]

        out = station.inspect_output(uid)
        assert out["cropped_zip"]["name"] == "cropped_and_raw_bundle_cropped.zip"
        _, dl_path, dl_name, _ = station.output_download(uid, "cropped_zip")
        assert dl_name == "cropped_and_raw_bundle_cropped.zip" and dl_path == cropped_zip

        res = station.archive_sync.sync_item(uid)
        assert res["ok"] is True
        srv_files = {p.name for p in (primary / f"tt_sok/bundle.local/{uid}").iterdir()}
        assert "cropped_and_raw_bundle_cropped.zip" in srv_files
        assert "cropped_and_raw_bundle_orig_raw.zip" in srv_files
        assert "cropped_and_raw_bundle_preimage.zip" in srv_files
        sec_files = {p.name for p in (secondary / f"tt_sok/bundle.local/{uid}").iterdir()}
        assert "cropped_and_raw_bundle_cropped.zip" in sec_files
    finally:
        station.close()


def test_archive_sync_endpoints_accept_both_sync_paths(tmp_path):
    from tests.test_flow import signed_in_client

    c = signed_in_client(tmp_path)
    for path in ("/api/archive/sync", "/api/archive/sync-pending"):
        r = c.post(path)
        assert r.status_code == 200 and r.json()["synced"] == 0


def test_recheck_verified_reuploads_files_missing_from_portal_disk(tmp_path):
    import shutil

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "repair.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"archive_auto_prune": "off"}).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station", sim_size=(400, 300), jp2_workers=2,
        portal_sync_seconds=0, background_jp2=True, background_process=False, archive_auto_prune="off",
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="lost_overlay_book", title="Lost Overlay Book",
            collection_set="ServantsOfKnowledge-Print", actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)
        station.finish(uid, actor=actor)
        station.package(uid, actor=actor)

        first = station.archive_sync.sync_item(uid)
        assert first["ok"] is True and first["state"] == "verified"

        # Simulate container overlay wipe losing server Primary folder even though station still thinks it's verified
        srv_book_dir = primary / f"tt_sok/repair.local/{uid}"
        assert srv_book_dir.is_dir()
        shutil.rmtree(srv_book_dir)

        # Background poll without recheck doesn't touch verified items; explicit recheck repairs & re-uploads cleanly
        station._last_capture_at = 0.0
        recheck = station.archive_sync.sync_pending(recheck_verified=True)
        assert recheck["errors"] == [], recheck
        assert recheck["synced"] == 1, recheck
        assert (srv_book_dir / "lost_overlay_book_jp2.zip").is_file()
    finally:
        station.close()


def test_ia_jp2_packaging_tar_zip_sync_and_verified_prune(tmp_path):
    """Default IA Standard format packs <id>_jp2.zip + <id>_orig_jp2.tar (skipping _cropped.zip/_orig_raw.zip) and syncs/prunes safely."""
    import io
    import tarfile
    from PIL import Image

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    secondary = tmp_path / "srv_secondary"
    assert portal.put("/api/archive/settings", json={
        "primary_dir": str(primary),
        "secondary_dir": str(secondary),
    }).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "ia-jp2.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"archive_auto_prune": "off"}).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station", sim_size=(400, 300), jp2_workers=2,
        portal_sync_seconds=0, background_jp2=True, background_process=False,
        archive_auto_prune="off",
    )
    assert settings.archive_format == "ia_jp2"
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        actor = {"id": 1, "username": "om@sok.in", "name": "Om", "role": "admin"}
        item = station.create_item(
            identifier="ia_std_test_book",
            title="IA Standard Book",
            collection_set="ServantsOfKnowledge-Print",
            actor=actor,
        )
        uid = item["id"]
        station.shoot_spread(uid, actor=actor)
        station.shoot_spread(uid, actor=actor)
        station.finish(uid, actor=actor)
        summary = station.package(uid, actor=actor)
        assert summary["archive_format"] == "ia_jp2"

        pkg_dir = station.item_dir(uid) / "package"
        jp2_zip = pkg_dir / "ia_std_test_book_jp2.zip"
        orig_tar = pkg_dir / "ia_std_test_book_orig_jp2.tar"
        assert jp2_zip.is_file() and orig_tar.is_file()
        assert not (pkg_dir / "ia_std_test_book_preimage.zip").exists()
        assert not (pkg_dir / "ia_std_test_book_cropped.zip").exists()
        assert not (pkg_dir / "ia_std_test_book_orig_raw.zip").exists()

        with zipfile.ZipFile(jp2_zip, "r") as zf:
            znames = set(zf.namelist())
            assert "scandata.json" in znames
            assert "ia_std_test_book_jp2/0000.jp2" in znames
            assert "ia_std_test_book_jp2/0003.jp2" in znames

        with tarfile.open(orig_tar, "r") as tf:
            tnames = sorted(m.name for m in tf.getmembers() if m.isfile())
            assert len(tnames) == 4
            assert tnames[0] == "ia_std_test_book_orig_jp2/ia_std_test_book_orig_0000.jp2"
            first_jp2 = tf.extractfile(tnames[0]).read()
            assert first_jp2[:12].endswith(b"jP  \r\n\x87\n")
            with Image.open(io.BytesIO(first_jp2)) as im:
                assert im.format == "JPEG2000"

        chk = json.loads((pkg_dir / "ia_std_test_book_checksums.json").read_text())
        assert chk["archive_format"] == "ia_jp2"
        assert "ia_std_test_book_jp2.zip" in chk["files"]
        assert "ia_std_test_book_orig_jp2.tar" in chk["files"]
        assert "ia_std_test_book_orig_jp2/ia_std_test_book_orig_0000.jp2" in chk["orig_jp2_members"]

        out = station.inspect_output(uid)
        assert out["archive_format"] == "ia_jp2"
        assert out["orig_jp2_tar"]["name"] == "ia_std_test_book_orig_jp2.tar"
        _, dl_zip, dl_zip_name, _ = station.output_download(uid, "zip")
        assert dl_zip_name == "ia_std_test_book_jp2.zip" and dl_zip == jp2_zip
        _, dl_tar, dl_tar_name, _ = station.output_download(uid, "orig_jp2_tar")
        assert dl_tar_name == "ia_std_test_book_orig_jp2.tar" and dl_tar == orig_tar

        sync_res = station.sync_archive(uid, actor=actor)
        assert sync_res["ok"] is True and sync_res["state"] == "verified"
        rel = f"tt_sok/ia-jp2.local/{uid}"
        assert (primary / rel / "ia_std_test_book_jp2.zip").is_file()
        assert (secondary / rel / "ia_std_test_book_orig_jp2.tar").is_file()

        pr_raw = station.prune_verified_local(uid, mode="raw_only", actor=actor)
        assert pr_raw["ok"] is True and not (station.item_dir(uid) / "raw").exists()
        pr_full = station.prune_verified_local(uid, mode="full_local", actor=actor)
        assert pr_full["ok"] is True and not pkg_dir.exists()
    finally:
        station.close()


def test_station_convert_legacy_packages_to_ia_jp2(tmp_path):
    """Existing legacy 3-ZIP packages on station convert safely to IA Standard (_jp2.zip + _orig_jp2.tar) and remove old ZIPs."""
    import tarfile

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "conv-station.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={
        "archive_format": "legacy_zip",
        "include_orig_raw_zip": True,
        "include_cropped_zip": True,
        "archive_auto_prune": "off",
    }).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station",
        archive_format="legacy_zip",
        sim_size=(400, 300),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
        include_orig_raw_zip=True,
        include_cropped_zip=True,
        archive_auto_prune="off",
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert cli.post("/api/auth/login", json={"username": "om@sok.in", "password": "portal-pass-1"}).status_code == 200

        item = cli.post("/api/items", json={"identifier": "legacy_conv_book", "title": "Legacy Book"}).json()
        uid = item["id"]
        assert cli.post(f"/api/items/{uid}/shoot").status_code == 200
        assert cli.post(f"/api/items/{uid}/shoot").status_code == 200
        assert cli.post(f"/api/items/{uid}/finish").status_code == 200
        assert cli.post(f"/api/items/{uid}/package").status_code == 200

        # Stage locally to scribe_books too so both package/ and scribe_books/<id>/ have legacy 3-ZIPs
        station._stage_local_book("legacy_conv_book")
        pkg_dir = station.item_dir(uid) / "package"
        staged_dir = station.local_books_dir() / "legacy_conv_book"
        for d in (pkg_dir, staged_dir):
            assert (d / "legacy_conv_book_preimage.zip").is_file()
            assert (d / "legacy_conv_book_cropped.zip").is_file()
            assert (d / "legacy_conv_book_orig_raw.zip").is_file()

        dry = cli.post("/api/archive/convert-legacy", json={"dry_run": True})
        assert dry.status_code == 200 and dry.json()["books_found"] == 1

        conv = cli.post("/api/archive/convert-legacy", json={"dry_run": False, "delete_legacy": True})
        assert conv.status_code == 200, conv.text
        cj = conv.json()
        assert cj["ok"] is True and cj["converted_books"] == 1

        for d in (pkg_dir, staged_dir):
            assert (d / "legacy_conv_book_jp2.zip").is_file()
            assert (d / "legacy_conv_book_orig_jp2.tar").is_file()
            assert not (d / "legacy_conv_book_preimage.zip").exists()
            assert not (d / "legacy_conv_book_cropped.zip").exists()
            assert not (d / "legacy_conv_book_orig_raw.zip").exists()

        with zipfile.ZipFile(pkg_dir / "legacy_conv_book_jp2.zip", "r") as zf:
            assert {"legacy_conv_book_jp2/0000.jp2", "scandata.json"}.issubset(set(zf.namelist()))
        with tarfile.open(pkg_dir / "legacy_conv_book_orig_jp2.tar", "r") as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
            assert len(names) == 4 and names[0] == "legacy_conv_book_orig_jp2/legacy_conv_book_orig_0000.jp2"

        out = cli.get(f"/api/items/{uid}/output").json()
        assert out["archive_format"] == "ia_jp2"
        assert cli.get(f"/api/items/{uid}/output/download/orig_jp2_tar").status_code == 200

        sres = station.archive_sync.sync_item(uid)
        assert sres["ok"] is True and sres["state"] == "verified"
        assert (primary / f"tt_sok/conv-station.local/{uid}/legacy_conv_book_orig_jp2.tar").is_file()
    finally:
        station.close()


def test_missing_package_resets_to_ready_for_packaging_and_clears_server_sync_status(tmp_path):
    """If package ZIPs are deleted manually on station (not full_local pruned), restore Package action & clear false server-sync status."""
    import shutil

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "manual-rm.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"archive_auto_prune": "off"}).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(400, 300),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
        archive_auto_prune="off",
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert cli.post("/api/auth/login", json={"username": "om@sok.in", "password": "portal-pass-1"}).status_code == 200

        # Book 1: manually deleted package ZIP + simulated stale 'verified' status (never full_local pruned)
        b1 = cli.post("/api/items", json={"identifier": "manual_rm_book1", "title": "Manual RM 1"}).json()
        u1 = b1["id"]
        assert cli.post(f"/api/items/{u1}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u1}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u1}/finish").status_code == 200
        assert cli.post(f"/api/items/{u1}/package").status_code == 200
        station.store.set_archive_sync(
            u1, archive_sync_state="verified", archive_verified_at=12345.0, archive_backups_count=1,
        )
        shutil.rmtree(station.item_dir(u1) / "package")

        # Book 2: pushed to offline local queue then package removed manually from both package/ and scribe_books/
        b2 = cli.post("/api/items", json={"identifier": "manual_rm_book2", "title": "Manual RM 2"}).json()
        u2 = b2["id"]
        assert cli.post(f"/api/items/{u2}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u2}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u2}/finish").status_code == 200
        assert cli.post(f"/api/items/{u2}/package").status_code == 200
        assert cli.post(f"/api/items/{u2}/push").status_code == 200
        shutil.rmtree(station.item_dir(u2) / "package", ignore_errors=True)
        shutil.rmtree(station.local_books_dir() / "manual_rm_book2", ignore_errors=True)

        # Book 3: legitimately synced + full_local pruned -> MUST keep upload_queued / local_pruned_at status
        b3 = cli.post("/api/items", json={"identifier": "legit_pruned_book3", "title": "Legit Pruned 3"}).json()
        u3 = b3["id"]
        assert cli.post(f"/api/items/{u3}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u3}/shoot").status_code == 200
        assert cli.post(f"/api/items/{u3}/finish").status_code == 200
        assert cli.post(f"/api/items/{u3}/package").status_code == 200
        assert station.sync_archive(u3)["state"] == "verified"
        assert station.prune_verified_local(u3, mode="full_local")["ok"] is True

        listed = {x["identifier"]: x for x in cli.get("/api/items").json()}
        assert listed["manual_rm_book1"]["state"] == "ready_for_packaging"
        assert listed["manual_rm_book1"]["archive"]["sync_state"] == ""
        assert listed["manual_rm_book1"]["archive"]["verified_at"] is None

        assert listed["manual_rm_book2"]["state"] == "ready_for_packaging"
        assert listed["manual_rm_book2"]["repub_state"] == ""
        assert listed["manual_rm_book2"]["archive"]["sync_state"] == ""

        assert listed["legit_pruned_book3"]["archive"]["sync_state"] == "verified"
        assert listed["legit_pruned_book3"]["archive"]["local_pruned_at"] is not None

        # Package option works immediately again for manual_rm_book1 & manual_rm_book2
        detail1 = cli.get(f"/api/items/{u1}").json()
        assert detail1["state"] == "ready_for_packaging"
        assert detail1["archive"]["sync_state"] == ""
        out1 = cli.get(f"/api/items/{u1}/output").json()
        assert out1["packaged"] is False
        re_pkg = cli.post(f"/api/items/{u1}/package")
        assert re_pkg.status_code == 200, re_pkg.text
        assert (station.item_dir(u1) / "package" / "manual_rm_book1_jp2.zip").is_file()
    finally:
        station.close()


def test_sequential_pipeline_packages_syncs_and_prunes_one_book_at_a_time_with_admin_override(tmp_path):
    """By default, pipeline runs 1 book at a time (Package -> Sync -> Auto-Prune before next); admins can run >1 concurrently."""
    import threading
    import time

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "seq-pipe.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={
        "archive_sync_enabled": True,
        "archive_auto_prune": "full_local",
        "archive_pipeline_concurrency": 1,
    }).status_code == 200

    # Create a non-admin operator account so we can test admin-only concurrency > 1 guard
    assert portal.post("/api/users", json={
        "name": "Operator", "username": "op@sok.in", "password": "op-password-1", "role": "agent", "center_id": cid,
    }).status_code == 201

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(300, 200),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        assert station.s.archive_pipeline_concurrency == 1

        op_cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert op_cli.post("/api/auth/login", json={"username": "op@sok.in", "password": "op-password-1"}).status_code == 200

        ids = []
        for idx in (1, 2):
            b = op_cli.post("/api/items", json={"identifier": f"seq_pipe_book_{idx}", "title": f"Seq Book {idx}"}).json()
            u = b["id"]
            assert op_cli.post(f"/api/items/{u}/shoot").status_code == 200
            assert op_cli.post(f"/api/items/{u}/shoot").status_code == 200
            assert op_cli.post(f"/api/items/{u}/finish").status_code == 200
            ids.append(u)

        # Operator cannot raise pipeline concurrency > 1
        denied = op_cli.post("/api/archive/process-pipeline", json={"concurrency": 2})
        assert denied.status_code == 403

        # Track strict sequential timeline: Book 1 prune_full_local must finish BEFORE Book 2 package begins
        order_log: list[tuple[str, str]] = []
        orig_sync_item = station.archive_sync.sync_item

        def tracked_sync(ident_or_uid: str, **kw):
            it = station._item(ident_or_uid)
            order_log.append(("sync_start", it["identifier"]))
            res = orig_sync_item(ident_or_uid, **kw)
            order_log.append(("sync_end", it["identifier"]))
            return res

        station.archive_sync.sync_item = tracked_sync

        res = op_cli.post("/api/archive/process-pipeline", json={"concurrency": 1})
        assert res.status_code == 200, res.text
        assert res.json()["queued"] == 2 and res.json()["concurrency"] == 1

        deadline = time.time() + 20.0
        while time.time() < deadline:
            s0 = station._item(ids[0])
            s1 = station._item(ids[1])
            j0 = station.package_job_status(ids[0]).get("state")
            j1 = station.package_job_status(ids[1]).get("state")
            if s0.get("local_pruned_at") and s1.get("local_pruned_at") and j0 == "done" and j1 == "done":
                break
            time.sleep(0.05)

        assert station._item(ids[0])["local_pruned_at"] is not None
        assert station._item(ids[1])["local_pruned_at"] is not None
        assert [e for e in order_log] == [
            ("sync_start", "seq_pipe_book_1"),
            ("sync_end", "seq_pipe_book_1"),
            ("sync_start", "seq_pipe_book_2"),
            ("sync_end", "seq_pipe_book_2"),
        ]

        # Admin CAN raise concurrency > 1 on demand
        admin_cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert admin_cli.post("/api/auth/login", json={"username": "om@sok.in", "password": "portal-pass-1"}).status_code == 200
        b3 = admin_cli.post("/api/items", json={"identifier": "seq_pipe_book_3", "title": "Seq Book 3"}).json()
        assert admin_cli.post(f"/api/items/{b3['id']}/shoot").status_code == 200
        assert admin_cli.post(f"/api/items/{b3['id']}/shoot").status_code == 200
        assert admin_cli.post(f"/api/items/{b3['id']}/finish").status_code == 200
        adm_res = admin_cli.post("/api/archive/process-pipeline", json={"concurrency": 3})
        assert adm_res.status_code == 200 and adm_res.json()["concurrency"] == 3
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if station._item(b3["id"]).get("local_pruned_at"):
                break
            time.sleep(0.05)
        assert station._item(b3["id"])["local_pruned_at"] is not None
    finally:
        station.close()


def test_portal_sync_revokes_false_verified_count_when_server_missing_folders(tmp_path):
    """Station showing 7 on server when Portal only has 5 folders revokes false verified flags and re-queues/resets."""
    import shutil

    p_data = tmp_path / "portal"
    portal = TestClient(portal_app.create_app(data_dir=str(p_data)), headers=H)
    assert portal.post("/api/auth/setup", json=PORTAL_ADMIN).status_code == 200
    primary = tmp_path / "srv_primary"
    assert portal.put("/api/archive/settings", json={"primary_dir": str(primary)}).status_code == 200
    cid = portal.get("/api/centers").json()[0]["id"]
    pst = portal.post("/api/stations", json={"name": "count-mismatch.local", "center_id": cid}).json()
    assert portal.patch(f"/api/stations/{pst['id']}/settings", json={"archive_auto_prune": "off"}).status_code == 200

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(300, 200),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
        archive_auto_prune="off",
    )
    station = Station(settings, portal_http=portal)
    try:
        station.portal.enroll(URL, pst["enroll_code"])
        cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert cli.post("/api/auth/login", json={"username": "om@sok.in", "password": "portal-pass-1"}).status_code == 200

        uids = []
        for idx in (1, 2, 3):
            b = cli.post("/api/items", json={"identifier": f"cnt_book_{idx}", "title": f"Count Book {idx}"}).json()
            u = b["id"]
            assert cli.post(f"/api/items/{u}/shoot").status_code == 200
            assert cli.post(f"/api/items/{u}/shoot").status_code == 200
            assert cli.post(f"/api/items/{u}/finish").status_code == 200
            assert cli.post(f"/api/items/{u}/package").status_code == 200
            assert station.sync_archive(u)["state"] == "verified"
            uids.append(u)

        # Simulate server only actually having 1 folder (cnt_book_1), while station still thinks all 3 are 'verified':
        # - cnt_book_2 deleted on server, ZIP kept on station -> should re-queue & re-upload on Sync archives
        # - cnt_book_3 deleted on BOTH server AND station -> should revoke verified & reset to ready_for_packaging
        shutil.rmtree(primary / f"tt_sok/count-mismatch.local/{uids[1]}")
        shutil.rmtree(primary / f"tt_sok/count-mismatch.local/{uids[2]}")
        shutil.rmtree(station.item_dir(uids[2]) / "package")

        # Portal sync alone revokes false 'verified' count right away (1 verified on station, matching 1 folder on Portal)
        station.portal.sync_now(_run_commands=False)
        items_map = {x["identifier"]: x for x in cli.get("/api/items").json()}
        assert items_map["cnt_book_1"]["archive"]["sync_state"] == "verified"
        assert items_map["cnt_book_2"]["archive"]["sync_state"] == "pending"
        assert items_map["cnt_book_3"]["archive"]["sync_state"] == ""
        assert items_map["cnt_book_3"]["state"] == "ready_for_packaging"

        # Clicking Sync archives pushes cnt_book_2 right back to Portal so server now has 2 folders matching station's 2 verified
        sres = cli.post("/api/archive/sync-pending")
        assert sres.status_code == 200
        assert (primary / f"tt_sok/count-mismatch.local/{uids[1]}/cnt_book_2_jp2.zip").is_file()
        assert cli.get(f"/api/items/{uids[1]}").json()["archive"]["sync_state"] == "verified"

        # If Portal had a missing historical _orig_raw.zip row from an old non-bind-mounted upload,
        # re-syncing cnt_book_1 (which only sends _jp2.zip / _orig_jp2.tar / meta) prunes the dead stale row
        # instead of leaving 'synced_unverified', whereas verify_archive on missing primary marks state='error'.
        # Inject dead row directly in portal DB to simulate container restart losing unmounted primary file
        portal.app.state.portal.archive.db.run(
            """INSERT INTO archive_files (station_id, item_uuid, identifier, filename, rel_dir, size, sha256, primary_path, primary_ok, synced_at)
               VALUES (?, ?, 'cnt_book_1', 'cnt_book_1_orig_raw.zip', ?, 10, ?, '', 1, 1.0)""",
            (pst["id"], uids[0], f"tt_sok/count-mismatch.local/{uids[0]}", "a" * 64),
        )
        res_re = station.sync_archive(uids[0])
        assert res_re["state"] == "verified"
        assert "orig_raw.zip: primary missing" not in (res_re["verify"].get("errors") or [""])[0]

        # When primary file of an active book is missing on Portal, manual verify marks state='error' (not synced_unverified)
        for p in list((primary / f"tt_sok/count-mismatch.local/{uids[0]}").glob("*")):
            p.unlink()
        vres = cli.post(f"/api/items/{uids[0]}/archive-verify")
        assert vres.status_code == 200
        assert vres.json()["safe_to_delete"] is False
        assert cli.get(f"/api/items/{uids[0]}").json()["archive"]["sync_state"] == "error"
    finally:
        station.close()


def test_packaging_preserves_state_on_revisit_and_blocks_concurrent_touches(tmp_path, monkeypatch):
    """Visiting Books or revisiting a book mid-package preserves 'packaging'/'queued' state and blocks re-packaging or edits."""
    import threading
    import openscribe.service as svc_mod

    settings = Settings(
        data_dir=tmp_path / "station",
        sim_size=(300, 200),
        jp2_workers=2,
        portal_sync_seconds=0,
        background_jp2=True,
        background_process=False,
    )
    release = threading.Event()
    station = Station(settings)
    try:
        cli = TestClient(create_app(settings=settings, station=station), headers=H)
        assert cli.post("/api/auth/setup", json={"username": "om@servantsofknowledge.in", "name": "Om", "password": "admin-pass-123"}).status_code == 200

        b1 = cli.post("/api/items", json={"identifier": "revisit_pkg_1", "title": "Revisit Pkg 1"}).json()
        b2 = cli.post("/api/items", json={"identifier": "revisit_pkg_2", "title": "Revisit Pkg 2"}).json()
        for uid in (b1["id"], b2["id"]):
            assert cli.post(f"/api/items/{uid}/shoot").status_code == 200
            assert cli.post(f"/api/items/{uid}/shoot").status_code == 200
            assert cli.post(f"/api/items/{uid}/finish").status_code == 200

        entered = threading.Event()
        orig_build = svc_mod.build_package

        def slow_build(*args, **kwargs):
            entered.set()
            release.wait(timeout=10.0)
            return orig_build(*args, **kwargs)

        monkeypatch.setattr(svc_mod, "build_package", slow_build)

        # 1) Synchronous package() running in backend: call station.package() in worker thread so FastAPI TestClient doesn't contend on main thread
        b0 = cli.post("/api/items", json={"identifier": "revisit_pkg_0", "title": "Revisit Pkg 0"}).json()
        assert cli.post(f"/api/items/{b0['id']}/shoot").status_code == 200
        assert cli.post(f"/api/items/{b0['id']}/shoot").status_code == 200
        assert cli.post(f"/api/items/{b0['id']}/finish").status_code == 200

        pkg_err = []
        def run_sync_pkg():
            try:
                station.package(b0["id"])
            except Exception as exc:
                pkg_err.append(exc)

        t = threading.Thread(target=run_sync_pkg, daemon=True)
        t.start()
        assert entered.wait(timeout=5.0)

        books_rows = {x["identifier"]: x for x in cli.get("/api/items").json()}
        assert books_rows["revisit_pkg_0"]["state"] == "packaging"
        assert books_rows["revisit_pkg_0"]["package_job"]["state"] == "running"

        revisited = cli.get(f"/api/items/{b0['id']}").json()
        assert revisited["state"] == "packaging"
        assert revisited["package_job"]["state"] == "running"
        assert cli.get("/api/package-jobs").json()["running"][0]["identifier"] == "revisit_pkg_0"

        # Trying to package again, reopen, edit leaves, or delete is rejected cleanly
        assert cli.post(f"/api/items/{b0['id']}/package").status_code == 409
        dup_async = cli.post(f"/api/items/{b0['id']}/package-async", json={"send_to_repub": False})
        assert dup_async.status_code == 200 and dup_async.json()["already_running"] is True
        assert cli.post(f"/api/items/{b0['id']}/reopen").status_code == 409
        assert cli.patch(f"/api/items/{b0['id']}/leaves/0", json={"rotate_degree": 0}).status_code == 409
        assert cli.delete(f"/api/items/{b0['id']}").status_code == 409

        release.set()
        t.join(timeout=10.0)
        assert not pkg_err
        assert cli.get(f"/api/items/{b0['id']}").json()["state"] == "packaging_completed"

        # 2) Sequential package_async(): b1 holds the single pipeline worker while b2 is queued -> b2 also blocks edits/reopen/package
        entered.clear()
        release.clear()
        q1 = cli.post(f"/api/items/{b1['id']}/package-async", json={"send_to_repub": False})
        assert q1.status_code == 200 and q1.json()["queued"] is True
        assert entered.wait(timeout=5.0)

        q2 = cli.post(f"/api/items/{b2['id']}/package-async", json={"send_to_repub": False})
        assert q2.status_code == 200 and q2.json()["queued"] is True
        assert q2.json()["package_job"]["state"] == "queued"

        rev2 = cli.get(f"/api/items/{b2['id']}").json()
        assert rev2["package_job"]["state"] == "queued"
        assert cli.post(f"/api/items/{b2['id']}/package").status_code == 409
        assert cli.post(f"/api/items/{b2['id']}/reopen").status_code == 409
        assert cli.patch(f"/api/items/{b2['id']}/leaves/0", json={"rotate_degree": 0}).status_code == 409
        assert cli.delete(f"/api/items/{b2['id']}").status_code == 409

        release.set()
        deadline = time.time() + 10.0
        while time.time() < deadline:
            if cli.get(f"/api/items/{b2['id']}").json()["state"] == "packaging_completed":
                break
            time.sleep(0.05)
        assert cli.get(f"/api/items/{b1['id']}").json()["state"] == "packaging_completed"
        assert cli.get(f"/api/items/{b2['id']}").json()["state"] == "packaging_completed"
    finally:
        release.set()
        station.close()











