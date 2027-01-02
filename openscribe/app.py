"""Local web app for the capture station.

Run: python -m openscribe   or   uvicorn openscribe.app:create_app --factory --port 8000

Every /api route except /api/auth/* needs a signed-in scan agent (session cookie).
Changing requests must also carry the header "X-OpenScribe: 1"; a page on another site
cannot add it, so it cannot drive the station through an agent's browser.
Station settings, cameras and agents need the admin role.

Routes follow the settings scopes:
  /api/station            station settings (global: identity, cameras, packaging, rules, new-book defaults)
  /api/items/{id}         one book (details, capture actions, packaging)
  /api/items/{id}/leaves  one leaf (page type, rotation, retake, images)
"""
from __future__ import annotations

import base64
import logging
import secrets
from contextlib import asynccontextmanager

from fastapi import Body, Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path

from . import auth, processor, updater
from .archive_sync import ArchiveSyncError
from .auth import AuthError
from .cameras import CameraError
from .config import (APP_VERSION, CAMERA_BACKENDS, CENTRAL_KEYS, DESTINATIONS, LICENSE_PRESETS, PAGE_PROGRESSIONS, PAGE_TYPES, RELEASE_CODENAME, RELEASE_LABEL,
                     RIGHTS_STATUSES, ROLES, ROTATIONS, SCAN_MODES, CameraConfig, Settings, load_settings, resource_root)
from .portal_link import PortalError
from .service import Station, WorkflowError

STATIC = resource_root() / "static"


class NewItem(BaseModel):
    identifier: str = ""
    identifier_prefix: str = ""
    title: str
    creator: str = ""
    language: str = ""
    collection_set: str = ""
    page_progression: str = ""
    scan_mode: str = ""
    destination: str = ""
    operator: str = ""
    ppi: int | None = None
    publisher: str = ""
    date: str = ""
    volume: str = ""
    isbn: str = ""
    notes: str = ""
    sok_project_id: str = ""
    license_url: str = ""
    rights_statement: str = ""


class LeafEdit(BaseModel):
    page_type: str | None = None
    rotate_degree: int | None = None
    printed_page: int | None = None
    clear_printed_page: bool = False
    propagate_forward: bool | None = None


class AutoNumberPagesIn(BaseModel):
    anchor_leaf: int
    start_page: int
    overwrite: bool = True


class ResolvePageNumbersIn(BaseModel):
    anchor_leaf: int | None = None
    start_page: int | None = None
    fallback_start_first: bool = False
    include_packaged: bool = False


class ResolveAllPageNumbersIn(BaseModel):
    fallback_start_first: bool = False
    include_packaged: bool = True


class LeafProcess(BaseModel):
    action: str
    angle: float | None = None
    crop_box: list[float] | None = None
    rotate_type: str = "vertical"


class BatchLeafProcess(LeafProcess):
    leaves: list[int]


class Credentials(BaseModel):
    username: str
    password: str
    provider: str = "auto"


class Setup(BaseModel):
    username: str
    password: str
    name: str


class NewAgent(Setup):
    role: str = "agent"


class PasswordChange(BaseModel):
    current: str
    new: str


class Enrollment(BaseModel):
    url: str
    code: str


class CameraTest(BaseModel):
    role: str = "test"
    config: dict


class CameraConfigSet(CameraTest):
    path: str
    value: str


class SyncCameraConfig(BaseModel):
    source_role: str = "left"
    target_roles: list[str] | None = None


class DeleteLeavesIn(BaseModel):
    leaves: list[int]


class OptimizeCamerasIn(BaseModel):
    apply: bool = False
    roles: list[str] | None = None
    overrides: dict[str, dict[str, str]] | None = None
    sync_to_left: bool = False


class LaserUpdate(BaseModel):
    enabled: bool | None = None
    color: str | None = None
    left_x: float | None = None
    right_x: float | None = None
    top_y: float | None = None
    bottom_y: float | None = None
    auto_crop: bool | None = None
    hardware_cmd: str | None = None


class ExtractMetadataIn(BaseModel):
    lookup_isbn: bool = True
    isbn: str = ""
    language: str = ""
    leaf_numbers: list[int] | None = None


class ConfirmMetadataIn(BaseModel):
    fields: dict | None = None
    rights_status: str | None = None
    rights_noindex: bool | None = None
    rights_printdisabled: bool | None = None
    rights_note: str | None = None
    license_url: str | None = None
    rights_statement: str | None = None
    dismiss: bool = False


def _model_dict(model: BaseModel) -> dict:
    """Serialize Pydantic v2 (.model_dump) or v1 (.dict) request models uniformly."""
    return model.model_dump() if hasattr(model, "model_dump") else model.dict()


def create_app(settings: Settings | None = None, station: Station | None = None) -> FastAPI:
    settings = settings or load_settings()
    station = station or Station(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        station.portal.start(station.s.portal_sync_seconds)
        station.archive_sync.start()
        station.mantapa.start()
        yield
        station.close()  # stop syncing, let background JP2 conversions finish

    app = FastAPI(title="OpenScribe capture station", lifespan=lifespan)
    app.state.station = station
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    # ---- sign-in -------------------------------------------------------------
    def current_agent(request: Request) -> dict:
        op = station.session_agent(request.cookies.get(auth.COOKIE))
        if not op:
            raise AuthError("Sign in to use this station")
        return op

    def admin(op: dict = Depends(current_agent)) -> dict:
        if op["role"] != "admin":
            raise AuthError("Only a station admin can do this", 403)
        return op

    def set_cookie(response: Response, token: str) -> None:
        response.set_cookie(auth.COOKIE, token, max_age=int(station.s.session_hours * 3600),
                            httponly=True, samesite="strict", path="/")

    @app.middleware("http")
    async def same_site_only(request: Request, call_next):
        if request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE") \
                and request.headers.get("x-openscribe") != "1":
            return JSONResponse({"detail": "Missing X-OpenScribe header"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(AuthError)
    async def auth_error(_: Request, exc: AuthError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(PortalError)
    async def portal_error(_: Request, exc: PortalError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status if exc.status < 500 else 502)

    @app.exception_handler(ArchiveSyncError)
    async def archive_sync_error(_: Request, exc: ArchiveSyncError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status if exc.status < 500 else 502)

    @app.get("/api/auth/status")
    def auth_status(request: Request):
        op = station.session_agent(request.cookies.get(auth.COOKIE))
        p = station.portal.status()
        return {"setup_needed": station.setup_needed(),
                "enroll_needed": station.enroll_allowed(),
                "require_approved_auth": bool(getattr(station.s, "require_approved_auth", False)),
                "agent": auth.public(op),
                "station": {"scanner": station.s.scanner, "scanning_center": station.s.scanning_center, "software": f"openscribe-{APP_VERSION}", "release": RELEASE_LABEL, "codename": RELEASE_CODENAME, "update": updater.public_update_summary(station.root)},
                "portal": {"enrolled": p["enrolled"], "url": p["url"], "online": p["online"]},
                "maintenance": station.maintenance_status(),
                "disk": __import__("openscribe.diagnostics", fromlist=["collect_disk_status"]).collect_disk_status(station.root),
                "sok_portal": station.mantapa.public_config()}

    @app.post("/api/auth/enroll")
    def auth_enroll(body: Enrollment):
        """First run: connect a new station to a portal. Refused once the station has agents or a portal."""
        if not station.enroll_allowed():
            raise AuthError("This station is already set up. Sign in as a station admin to change its portal.", 409)
        return station.portal_enroll(body.url, body.code)

    # ---- central portal (admin) ------------------------------------------------
    @app.get("/api/portal")
    def portal_status(op: dict = Depends(admin)):
        return station.portal.status()

    @app.post("/api/portal/enroll")
    def portal_enroll(body: Enrollment, op: dict = Depends(admin)):
        if station.portal.enrolled:
            raise WorkflowError("Already connected. Disconnect first to connect to another portal.")
        return station.portal_enroll(body.url, body.code)

    @app.post("/api/portal/sync")
    def portal_sync(op: dict = Depends(admin)):
        return station.portal_sync()

    @app.post("/api/portal/disconnect")
    def portal_disconnect(op: dict = Depends(admin)):
        station.portal_disconnect()
        return station.portal.status()

    # ---- SOK Mantapa (sok-remaster) staff portal & live scan sync ------------
    @app.get("/api/mantapa/status")
    def mantapa_status(op: dict = Depends(current_agent)):
        return station.mantapa.status(op)

    @app.get("/api/mantapa/options")
    def mantapa_options(op: dict = Depends(current_agent)):
        return station.mantapa.options_for_operator(op)

    @app.post("/api/mantapa/sync")
    def mantapa_sync_all(op: dict = Depends(current_agent)):
        return station.mantapa.sync_pending(actor=op)

    @app.post("/api/mantapa/earlier-books")
    def mantapa_earlier_books(body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body if isinstance(body, dict) else {}
        return station.mantapa.sync_earlier_books(
            actor=op,
            date_from=str(b.get("date_from") or ""),
            date_to=str(b.get("date_to") or ""),
            check_only=bool(b.get("check_only", True)),
        )

    @app.post("/api/items/{identifier}/mantapa-sync")
    def mantapa_sync_book(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        allow_claim = bool(isinstance(body, dict) and body.get("claim"))
        return station.mantapa.sync_book(identifier, actor=op, allow_claim=allow_claim)

    @app.post("/api/auth/setup")
    def auth_setup(body: Setup, response: Response):
        op, token = station.setup_admin(body.username, body.name, body.password)
        set_cookie(response, token)
        return {"agent": auth.public(op)}

    @app.post("/api/auth/login")
    def auth_login(body: Credentials, response: Response):
        op, token = station.login(body.username, body.password, provider=body.provider)
        set_cookie(response, token)
        return {"agent": auth.public(op)}

    @app.post("/api/auth/logout")
    def auth_logout(request: Request, response: Response):
        station.logout(request.cookies.get(auth.COOKIE))
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    @app.post("/api/auth/password")
    def auth_password(body: PasswordChange, request: Request, op: dict = Depends(current_agent)):
        station.change_own_password(op, body.current, body.new, request.cookies.get(auth.COOKIE))
        return {"ok": True}

    # ---- agents (admin) -------------------------------------------------------
    @app.get("/api/agents")
    def agents(op: dict = Depends(admin)):
        return station.list_agents()

    @app.post("/api/agents", status_code=201)
    def add_agent(body: NewAgent, op: dict = Depends(admin)):
        return station.add_agent(body.username, body.name, body.role, body.password)

    @app.patch("/api/agents/{agent_id}")
    def edit_agent(agent_id: int, body: dict, op: dict = Depends(admin)):
        return station.update_agent(agent_id, body, op)

    @app.exception_handler(WorkflowError)
    async def workflow_error(_: Request, exc: WorkflowError):
        if exc.status >= 500:
            logging.getLogger("openscribe.app").warning("Workflow error (%s): %s", exc.status, exc)
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(CameraError)
    async def camera_error(_: Request, exc: CameraError):
        logging.getLogger("openscribe.app").warning("Camera problem: %s", exc)
        return JSONResponse({"detail": f"Camera problem: {exc}"}, status_code=502)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        import traceback
        logging.getLogger("openscribe.app").exception("Unhandled server error on %s %s", request.method, request.url.path)
        tb = traceback.extract_tb(exc.__traceback__)
        loc = f" at {Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else ""
        return JSONResponse({"detail": f"Server error ({exc.__class__.__name__}{loc}): {exc}"}, status_code=500)

    @app.get("/")
    def index():
        return FileResponse(
            STATIC / "index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
        )

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-store"})

    @app.get("/camera")
    def camera_page():
        return FileResponse(STATIC / "camera.html")

    @app.get("/guide")
    def guide_page():
        return FileResponse(STATIC / "guide.html")

    @app.get("/handbook")
    def handbook_page():
        return FileResponse(STATIC / "handbook.html")

    @app.get("/handout")
    def handout_page():
        return FileResponse(STATIC / "handout.html")

    # ---- reference data for the UI -------------------------------------------
    @app.get("/api/config")
    def config(op: dict = Depends(current_agent)):
        s = station.s
        return {
            "page_types": PAGE_TYPES,
            "rights_statuses": RIGHTS_STATUSES,
            "license_presets": LICENSE_PRESETS,
            "rotations": ROTATIONS,
            "roles": ROLES,
            "scan_mode": s.scan_mode,
            "scan_modes": SCAN_MODES,
            "destinations": DESTINATIONS,
            "active_roles": list(s.active_roles()),
            "camera_backends": CAMERA_BACKENDS,
            "page_progressions": PAGE_PROGRESSIONS,
            "collection_sets": list(station.allowed_collection_sets().values()),
            "all_collection_sets": list(station.collection_sets.values()),
            "allowed_collection_sets": list(station.s.allowed_collection_sets),
            "dewarp_available": processor.PAGE_DEWARP_AVAILABLE,
            "jp2_ratio": s.jp2_ratio,
            "blur_threshold": s.blur_threshold,
            "auto_crop_on_capture": s.auto_crop_on_capture,
            "auto_deskew_on_capture": s.auto_deskew_on_capture,
            "auto_qa": s.auto_qa,
            "background_process": s.background_process,
            "require_same_camera_config": s.require_same_camera_config,
            "laser_guide": s.laser_guide,
            "calibration": s.calibration,
            "generate_pdf_ocr": s.generate_pdf_ocr,
            "background_ocr": s.background_ocr,
            "ocr_language": s.ocr_language,
            "ocr": __import__("openscribe.ocr_pdf", fromlist=["ocr_capabilities"]).ocr_capabilities(),
            "camera_optics": {
                r: {
                    "sensor_width_mm": c.sensor_width_mm,
                    "focal_length_mm": c.focal_length_mm,
                    "working_distance_mm": c.working_distance_mm,
                }
                for r, c in s.cameras.items()
            },
            "camera_parity": __import__("openscribe.diagnostics", fromlist=["check_camera_parity"]).check_camera_parity(station),
            "station": {"scanner": s.scanner, "scanning_center": s.scanning_center, "software": s.software, "release": RELEASE_LABEL, "codename": RELEASE_CODENAME, "update": updater.public_update_summary(station.root), "local_books_dir": s.local_books_dir},
            "book_defaults": s.book_defaults,
            "cameras": station.rig.status(),
            "package_jobs": station.package_jobs_summary(),
            "portal": station.portal.status(),
            "disk": __import__("openscribe.diagnostics", fromlist=["collect_disk_status"]).collect_disk_status(station.root),
            "sok_portal": station.mantapa.status(op),
        }

    # ---- station settings ---------------------------------------------------
    @app.get("/api/station")
    def get_station(op: dict = Depends(admin)):
        from .diagnostics import check_camera_parity
        return {"settings": station.station_settings(), "cameras": station.rig.status(),
                "camera_parity": check_camera_parity(station),
                "saved_to": str(station.s.station_file), "managed": station.s.managed,
                "central_keys": list(CENTRAL_KEYS), "portal": station.portal.status(),
                "camera_token": station.camera_token,
                "mobile_base_url": getattr(app.state, "mobile_base_url", "")}

    @app.put("/api/station")
    def put_station(body: dict, op: dict = Depends(admin)):
        if station.s.managed:  # the page sends every field; drop the ones the portal owns
            body = {k: v for k, v in body.items() if k not in CENTRAL_KEYS}
        saved = station.update_station(body)
        return {"settings": saved, "cameras": station.rig.status(), "saved_to": str(station.s.station_file),
                "managed": station.s.managed, "central_keys": list(CENTRAL_KEYS), "portal": station.portal.status(),
                "camera_token": station.camera_token,
                "mobile_base_url": getattr(app.state, "mobile_base_url", "")}

    @app.post("/api/collection-sets", status_code=201)
    def add_collection_set(body: dict, op: dict = Depends(admin)):
        return station.save_collection_set(body)

    @app.patch("/api/collection-sets/{name}")
    def edit_collection_set(name: str, body: dict, op: dict = Depends(admin)):
        return station.save_collection_set(body, existing_name=name)

    @app.get("/api/cameras")
    def cameras(op: dict = Depends(current_agent)):
        return station.rig.status()

    @app.get("/api/station/cameras/detect")
    def detect_cameras(op: dict = Depends(admin)):
        from .diagnostics import detect_all_cameras
        snap = detect_all_cameras(station, release_ptp=True)
        return {"cameras": snap["cameras"], "problems": snap["problems"]}

    @app.get("/api/station/diagnostics")
    def station_diagnostics(op: dict = Depends(admin)):
        from .diagnostics import collect_diagnostics
        return collect_diagnostics(station)

    @app.get("/api/station/system-info")
    def station_system_info(op: dict = Depends(admin)):
        from .diagnostics import collect_system_info
        return collect_system_info(station)

    @app.get("/api/station/redundant-copies")
    def station_redundant_copies(op: dict = Depends(current_agent)):
        return station.audit_redundant_copies()

    @app.post("/api/station/clean-redundant")
    def station_clean_redundant(op: dict = Depends(current_agent)):
        return station.clean_redundant_copies(actor=op)

    @app.get("/api/station/updates")
    def station_updates_status(op: dict = Depends(admin)):
        from . import updater
        repo_dir = Path(__file__).resolve().parent.parent
        return {
            "build": updater.current_build_info(repo_dir, station.root, fallback_version=station.s.software),
            "update_state": updater.load_update_state(station.root),
            "auto_update": bool(station.s.auto_update),
        }

    @app.post("/api/station/updates/check")
    def station_updates_check(op: dict = Depends(admin)):
        from . import updater
        repo_dir = Path(__file__).resolve().parent.parent
        build = updater.current_build_info(repo_dir, station.root, fallback_version=station.s.software)
        ust = updater.check_remote_release(repo_dir, build, data_dir=station.root)
        return {"build": build, "update_state": ust, "auto_update": bool(station.s.auto_update)}

    @app.post("/api/station/updates/apply")
    def station_updates_apply(body: dict | None = Body(default=None), op: dict = Depends(admin)):
        from . import updater
        repo_dir = Path(__file__).resolve().parent.parent
        b = body or {}
        res = updater.apply_update(
            repo_dir, station.root,
            trigger="manual",
            requested_by=op.get("username", ""),
            target_commit=str(b.get("target_commit") or ""),
            fallback_version=station.s.software,
            restart=bool(b.get("restart", True)),
        )
        if not res.get("ok"):
            raise WorkflowError(res.get("error") or "Update failed", 500)
        return res

    @app.post("/api/station/restart")
    def station_service_restart(op: dict = Depends(admin)):
        from . import updater
        repo_dir = Path(__file__).resolve().parent.parent
        return updater.schedule_service_restart(
            station.root,
            repo_dir=repo_dir,
            trigger="manual",
            requested_by=op.get("username", ""),
            delay_s=0.8,
        )

    @app.get("/api/station/scribe-check")
    def scribe_check(op: dict = Depends(current_agent)):
        """Operator-safe live readiness, camera diagnosis, and tool status for the inbuilt Scribe Guide."""
        from .diagnostics import check_camera_parity, collect_diagnostics
        diag = collect_diagnostics(station)
        parity = check_camera_parity(station)
        p = station.portal.status()
        cal = station.s.calibration or {}
        return {
            "scanner": station.s.scanner,
            "scanning_center": station.s.scanning_center,
            "scan_mode": station.s.scan_mode,
            "os": diag["os"],
            "distro": diag["distro"],
            "cameras": diag["cameras"],
            "camera_parity": parity,
            "calibration": {"book": bool(cal.get("book")), "folio": bool(cal.get("folio"))},
            "tools": diag["tools"],
            "disk_free_gb": diag["disk_free_gb"],
            "disk_total_gb": diag["disk_total_gb"],
            "disk_used_pct": diag["disk_used_pct"],
            "disk_high": diag["disk_high"],
            "disk": __import__("openscribe.diagnostics", fromlist=["collect_disk_status"]).collect_disk_status(station.root),
            "outbox_count": diag["outbox_count"],
            "repub_configured": diag["repub_configured"],
            "portal": {"enrolled": p["enrolled"], "online": p["online"], "last_error": p.get("last_error", "")},
            "pipeline": {
                "auto_crop_on_capture": bool(station.s.auto_crop_on_capture),
                "auto_deskew_on_capture": bool(station.s.auto_deskew_on_capture),
                "auto_qa": bool(station.s.auto_qa),
                "blur_threshold": station.s.blur_threshold,
                "target_ppi": station.s.ppi,
                "generate_pdf_ocr": bool(station.s.generate_pdf_ocr),
            },
        }

    @app.post("/api/station/release-usb")
    def release_usb(op: dict = Depends(admin)):
        from .cameras.gphoto2_driver import release_host_usb, release_shell_sessions
        release_shell_sessions()
        release_host_usb()
        rebound = station.rebind_usb_cameras(force=True)
        return {"ok": True, "rebound": rebound, "cameras": station.rig.status()}

    @app.post("/api/cameras/reconnect")
    def reconnect_cameras(op: dict = Depends(current_agent)):
        """Operator-accessible USB camera reset + serial-based port re-attachment."""
        from .cameras.gphoto2_driver import release_host_usb, release_shell_sessions
        release_shell_sessions()
        release_host_usb()
        rebound = station.rebind_usb_cameras(force=True)
        return {"ok": True, "rebound": rebound, "cameras": station.rig.status()}

    @app.post("/api/station/cameras/test")
    def test_camera(body: CameraTest, op: dict = Depends(admin)):
        """Fire one camera with a configuration that is not saved yet, and return the shot."""
        from .cameras import camera_for
        role = body.role if body.role in ROLES else "left"
        cfg = CameraConfig.from_dict(body.config, role)
        try:
            cfg.validate(role)
        except ValueError as exc:
            raise WorkflowError(str(exc), 422) from exc
        shot = camera_for(role, cfg, station.s.sim_size, mobile_hub=station.mobile_hub).capture()
        import numpy as np
        cv2 = processor.cv2
        arr = cv2.imdecode(np.frombuffer(shot.jpeg, np.uint8), cv2.IMREAD_COLOR)
        blur_score = station.compute_blur_score(arr)
        rot = int(cfg.rotation) % 360
        fwd = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
        out_arr = cv2.rotate(arr, fwd[rot]) if (arr is not None and rot in fwd) else arr
        jpeg_bytes = shot.jpeg
        if out_arr is not arr and out_arr is not None:
            ok_enc, enc = cv2.imencode(".jpg", out_arr, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
            if ok_enc:
                jpeg_bytes = enc.tobytes()
        h, w = (int(out_arr.shape[0]), int(out_arr.shape[1])) if out_arr is not None else (0, 0)
        return {
            "ok": True,
            "jpeg_base64": base64.b64encode(jpeg_bytes).decode(),
            "rotation": cfg.rotation,
            "width": w,
            "height": h,
            "time": round(shot.camera_time, 2),
            "blur_score": blur_score,
        }

    @app.post("/api/cameras/prewarm")
    def prewarm_cameras(body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        roles = (body or {}).get("roles") if isinstance(body, dict) else None
        station._capture_pool.submit(station.prewarm_cameras, roles)
        return {"ok": True, "queued": True}

    @app.post("/api/cameras/{role}/preview")
    def preview_camera_role(role: str, op: dict = Depends(current_agent)):
        """Shoot one live sample frame from an active station camera role for calibration preview."""
        if role not in ROLES:
            raise WorkflowError(f"Unknown camera role: {role}", 422)
        try:
            shot = station.rig.shoot([role])[role]
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc
        import numpy as np
        arr = processor.cv2.imdecode(np.frombuffer(shot.jpeg, np.uint8), processor.cv2.IMREAD_COLOR)
        h, w = (int(arr.shape[0]), int(arr.shape[1])) if arr is not None else (0, 0)
        blur_score = station.compute_blur_score(arr)
        cam_info = next((c for c in station.rig.status() if c.get("role") == role), {})
        cfg_role = station.s.cameras.get(role)
        return {
            "ok": True,
            "role": role,
            "model": cam_info.get("model") or (cfg_role.model if cfg_role else "") or "",
            "backend": cam_info.get("backend") or (cfg_role.backend if cfg_role else "") or "",
            "width": w,
            "height": h,
            "time": round(shot.camera_time, 2),
            "blur_score": blur_score,
            "jpeg_base64": base64.b64encode(shot.jpeg).decode(),
        }

    @app.post("/api/station/cameras/config")
    def pull_camera_config(body: CameraTest, op: dict = Depends(admin)):
        from .diagnostics import read_config_for
        role = body.role if body.role in ROLES else "left"
        cfg = CameraConfig.from_dict(body.config, role)
        try:
            cfg.validate(role)
        except ValueError as exc:
            raise WorkflowError(str(exc), 422) from exc
        try:
            data = read_config_for(role, cfg, station)
            station.last_camera_configs = station.last_camera_configs or {"cameras": {}, "checked_at": 0}
            station.last_camera_configs["cameras"][role] = data
            return data
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/station/cameras/config/set")
    def set_camera_config(body: CameraConfigSet, op: dict = Depends(admin)):
        from .cameras.gphoto2_driver import write_camera_config
        from .diagnostics import read_config_for
        role = body.role if body.role in ROLES else "left"
        cfg = CameraConfig.from_dict(body.config, role)
        try:
            cfg.validate(role)
        except ValueError as exc:
            raise WorkflowError(str(exc), 422) from exc
        if cfg.backend not in ("gphoto2", "ptp") or not cfg.port:
            raise WorkflowError("Writing camera settings requires a gphoto2 or PTP camera", 422)
        try:
            write_camera_config(cfg.port, body.path, body.value, ptp_ip=bool(cfg.ptp_ip and cfg.backend == "ptp"))
            data = read_config_for(role, cfg, station)
            station.last_camera_configs = station.last_camera_configs or {"cameras": {}, "checked_at": 0}
            station.last_camera_configs["cameras"][role] = data
            return data
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/station/cameras/check-parity")
    def check_parity(op: dict = Depends(admin)):
        from .diagnostics import check_camera_parity, pull_all_camera_configs
        try:
            snap = pull_all_camera_configs(station)
            parity = check_camera_parity(station, snap, force=True)
            return {**parity, "cameras": snap["cameras"]}
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/station/cameras/sync-config")
    def sync_cameras(body: SyncCameraConfig, op: dict = Depends(admin)):
        from .diagnostics import sync_camera_configs
        try:
            return sync_camera_configs(station, body.source_role, body.target_roles)
        except ValueError as exc:
            raise WorkflowError(str(exc), 422) from exc
        except (CameraError, RuntimeError) as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/station/cameras/optimize")
    def optimize_station_cameras(body: OptimizeCamerasIn, op: dict = Depends(current_agent)):
        from .diagnostics import optimize_camera_settings
        try:
            return optimize_camera_settings(
                station, roles=body.roles, overrides=body.overrides,
                apply=body.apply, sync_to_left=body.sync_to_left,
            )
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/station/laser")
    def set_laser(body: LaserUpdate, op: dict = Depends(current_agent)):
        try:
            return {"laser_guide": station.update_laser_guide(_model_dict(body), actor=op)}
        except ValueError as exc:
            raise WorkflowError(str(exc), 422) from exc

    @app.post("/api/station/capture-pipeline")
    def set_capture_pipeline(body: dict, op: dict = Depends(current_agent)):
        return station.update_capture_pipeline(body)

    @app.post("/api/station/calibrate")
    def calibrate_station(body: dict, op: dict = Depends(current_agent)):
        return station.calibrate_station(body, actor=op)

    # ---- mobile browser camera pairing ----------------------------------------
    def camera_auth(request: Request, token: str = "") -> None:
        supplied = token or request.headers.get("x-camera-token", "")
        if supplied and secrets.compare_digest(supplied, station.camera_token):
            return
        if station.session_agent(request.cookies.get(auth.COOKIE)):
            return
        raise AuthError("Invalid or missing camera token")

    @app.get("/api/mobile-camera/{channel}/wait")
    def mobile_wait(channel: str, request: Request, token: str = "", label: str = "", timeout: float = 25.0):
        camera_auth(request, token)
        capture_id = station.mobile_hub.register_poll(channel, label=label, timeout=max(1.0, min(timeout, 25.0)))
        return {"capture_id": capture_id}

    @app.post("/api/mobile-camera/{channel}/shot/{capture_id}")
    async def mobile_shot(channel: str, capture_id: str, request: Request, token: str = ""):
        camera_auth(request, token)
        raw = await request.body()
        try:
            station.mobile_hub.submit_shot(channel, capture_id, raw)
        except CameraError as exc:
            raise WorkflowError(str(exc), 409) from exc
        return {"ok": True}

    # ---- books ----------------------------------------------------------------
    @app.get("/api/items")
    def items(op: dict = Depends(current_agent)):
        return station.list_items()

    @app.post("/api/station/retry-online")
    def station_retry_online(op: dict = Depends(current_agent)):
        res = station.process_pending_online(actor=op)
        if station.portal.enrolled:
            try:
                station.portal.sync_now()
            except PortalError:
                pass
        return {**res, "portal": station.portal.status()}

    @app.get("/api/items/suggest-identifier")
    def suggest_identifier(title: str = "", prefix: str = "", op: dict = Depends(current_agent)):
        return station.suggest_identifier(title=title, prefix=prefix)

    @app.post("/api/items", status_code=201)
    def create_item(body: NewItem, op: dict = Depends(current_agent)):
        data = _model_dict(body)
        data.pop("operator", None)  # the signed-in agent is the operator
        return station.create_item(
            identifier=data.pop("identifier", ""),
            title=data.pop("title"),
            identifier_prefix=data.pop("identifier_prefix", ""),
            actor=op,
            **data,
        )

    @app.get("/api/items/{identifier}")
    def item(identifier: str, op: dict = Depends(current_agent)):
        return station.get_item(identifier)

    @app.patch("/api/items/{identifier}")
    def edit_book(identifier: str, body: dict, op: dict = Depends(current_agent)):
        return station.update_book(identifier, body, op)

    @app.delete("/api/items/{identifier}")
    def remove_book(identifier: str, op: dict = Depends(current_agent)):
        return station.delete_item(identifier, op)

    @app.post("/api/items/{identifier}/shoot")
    def shoot(identifier: str, after_leaf: int | None = None, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        target = after_leaf if after_leaf is not None else ((body or {}).get("after_leaf") if isinstance(body, dict) else None)
        return station.shoot_spread(identifier, op, after_leaf=int(target) if target is not None else None)

    @app.post("/api/items/{identifier}/shoot-insert")
    def shoot_insert(identifier: str, after_leaf: int | None = None, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        target = after_leaf if after_leaf is not None else ((body or {}).get("after_leaf") if isinstance(body, dict) else None)
        return station.shoot_insert(identifier, op, after_leaf=int(target) if target is not None else None)

    @app.post("/api/items/{identifier}/insert")
    def insert_capture(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        after = b.get("after_leaf")
        return station.insert_capture(
            identifier,
            kind=str(b.get("kind") or "page"),
            side=b.get("side"),
            page_type=b.get("page_type"),
            after_leaf=int(after) if after is not None else None,
            actor=op,
        )

    @app.get("/api/items/{identifier}/progress")
    def item_progress(identifier: str, op: dict = Depends(current_agent)):
        return station.item_progress(identifier)

    @app.get("/api/items/{identifier}/qc")
    def qc(identifier: str, op: dict = Depends(current_agent)):
        return station.qc(identifier)

    @app.post("/api/items/{identifier}/undo")
    def undo(identifier: str, op: dict = Depends(current_agent)):
        return station.undo(identifier, op)

    @app.post("/api/items/{identifier}/finish")
    def finish(identifier: str, op: dict = Depends(current_agent)):
        return station.finish(identifier, op)

    @app.post("/api/items/{identifier}/reopen")
    def reopen(identifier: str, op: dict = Depends(current_agent)):
        return station.reopen(identifier, op)

    @app.post("/api/items/{identifier}/package")
    def package(identifier: str, op: dict = Depends(current_agent)):
        return station.package(identifier, op)

    @app.post("/api/items/{identifier}/package-async")
    def package_async(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        return station.package_async(
            identifier,
            send_to_repub=bool(b.get("send_to_repub", False)),
            destination=b.get("destination"),
            actor=op,
        )

    @app.get("/api/items/{identifier}/package-status")
    def package_status(identifier: str, op: dict = Depends(current_agent)):
        return station.package_job_status(identifier)

    @app.get("/api/package-jobs")
    def package_jobs(op: dict = Depends(current_agent)):
        return station.package_jobs_summary()

    @app.post("/api/items/resolve-page-numbers")
    def resolve_all_item_page_numbers(
        body: ResolveAllPageNumbersIn | None = Body(default=None),
        op: dict = Depends(current_agent),
    ):
        b = body or ResolveAllPageNumbersIn()
        return station.resolve_all_existing_page_numbers(
            fallback_start_first=b.fallback_start_first,
            include_packaged=b.include_packaged,
            actor=op,
        )

    @app.get("/api/items/{identifier}/output")
    def inspect_output(identifier: str, op: dict = Depends(current_agent)):
        return station.inspect_output(identifier)

    @app.post("/api/items/{identifier}/archive-sync")
    def archive_sync_item(identifier: str, op: dict = Depends(current_agent)):
        return station.sync_archive(identifier, actor=op)

    @app.post("/api/items/{identifier}/archive-verify")
    def archive_verify_item(identifier: str, op: dict = Depends(current_agent)):
        return station.verify_archive(identifier)

    @app.post("/api/items/{identifier}/prune")
    def prune_item_local(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        return station.prune_verified_local(
            identifier,
            mode=str(b.get("mode") or "raw_only"),
            actor=op,
        )

    @app.post("/api/items/{identifier}/convert-ia-jp2")
    def convert_item_ia_jp2(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        return station.convert_legacy_package(
            identifier,
            delete_legacy=bool(b.get("delete_legacy", True)),
            actor=op,
        )

    @app.post("/api/archive/convert-legacy")
    def convert_all_legacy_ia_jp2(body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        return station.convert_all_legacy_packages(
            dry_run=bool(b.get("dry_run", False)),
            delete_legacy=bool(b.get("delete_legacy", True)),
            actor=op,
        )

    @app.post("/api/archive/process-pipeline")
    def process_archive_pipeline(body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body or {}
        conc = b.get("concurrency")
        return station.process_ready_pipeline(
            concurrency=int(conc) if conc not in (None, "") else None,
            send_to_repub=bool(b.get("send_to_repub", False)),
            actor=op,
        )

    @app.get("/api/archive/logs")
    def list_archive_logs(identifier: str = "", limit: int = 100, op: dict = Depends(current_agent)):
        return station.archive_logs(identifier=identifier, limit=limit)

    @app.post("/api/archive/sync")
    @app.post("/api/archive/sync-pending")
    def sync_pending_archives(op: dict = Depends(current_agent)):
        if getattr(station, "portal", None) and station.portal.enrolled:
            try:
                station.portal.sync_now(_run_commands=False)
            except Exception:
                pass
        return station.archive_sync.sync_pending(recheck_verified=True)

    @app.post("/api/items/{identifier}/ocr-pdf")
    def generate_ocr_pdf(identifier: str, body: dict | None = None, op: dict = Depends(current_agent)):
        lang = (body or {}).get("language") if isinstance(body, dict) else None
        return station.generate_book_ocr_pdf(identifier, lang=lang, actor=op)

    @app.post("/api/items/{identifier}/extract-metadata")
    def extract_metadata(identifier: str, body: ExtractMetadataIn | None = None,
                         op: dict = Depends(current_agent)):
        b = body or ExtractMetadataIn()
        return station.extract_metadata(
            identifier,
            lookup_isbn=b.lookup_isbn,
            isbn_override=b.isbn,
            lang=b.language or None,
            leaf_numbers=b.leaf_numbers,
            actor=op,
        )

    @app.post("/api/items/{identifier}/confirm-metadata")
    def confirm_metadata(identifier: str, body: ConfirmMetadataIn,
                         op: dict = Depends(current_agent)):
        return station.confirm_metadata(
            identifier,
            fields=body.fields,
            rights_status=body.rights_status,
            rights_noindex=body.rights_noindex,
            rights_printdisabled=body.rights_printdisabled,
            rights_note=body.rights_note,
            license_url=body.license_url,
            rights_statement=body.rights_statement,
            dismiss=body.dismiss,
            actor=op,
        )

    @app.post("/api/items/{identifier}/laser-crop")
    def set_book_laser_crop(identifier: str, body: dict, op: dict = Depends(current_agent)):
        return station.set_book_laser_crops(identifier, body, actor=op)

    @app.get("/api/items/{identifier}/output/download/{kind}")
    def download_output(identifier: str, kind: str, op: dict = Depends(current_agent)):
        raw_bytes, path, filename, media = station.output_download(identifier, kind)
        headers = {"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-cache"}
        if path is not None:
            return FileResponse(path, media_type=media, filename=filename, headers=headers)
        return Response(content=raw_bytes or b"", media_type=media, headers=headers)

    @app.post("/api/items/{identifier}/push")
    def push(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        b = body if isinstance(body, dict) else {}
        return station.queue_upload(identifier, op, destination=b.get("destination"))

    @app.post("/api/items/{identifier}/retry-push")
    def retry_push(identifier: str, op: dict = Depends(current_agent)):
        return station.retry_upload(identifier, op)

    @app.post("/api/items/{identifier}/retry-online")
    def retry_item_online(identifier: str, op: dict = Depends(current_agent)):
        res = station.process_pending_online(identifier, actor=op)
        if station.portal.enrolled:
            try:
                station.portal.sync_now()
            except PortalError:
                pass
        return {**res, "item": station.get_item(identifier)}

    @app.post("/api/items/{identifier}/repub-status")
    def repub_status(identifier: str, op: dict = Depends(current_agent)):
        return station.sync_repub_status(identifier, op)

    @app.post("/api/items/{identifier}/submit-corrections")
    def submit_corrections(identifier: str, op: dict = Depends(current_agent)):
        return station.submit_corrections(identifier, op)

    @app.get("/api/items/{identifier}/history")
    def history(identifier: str, op: dict = Depends(current_agent)):
        return station.history(identifier)

    @app.post("/api/items/{identifier}/calibrate-scale")
    def calibrate_scale(identifier: str, body: dict, op: dict = Depends(current_agent)):
        return station.calibrate_scale(identifier, body, actor=op)

    @app.post("/api/items/{identifier}/optimize-cameras")
    def optimize_item_cameras(identifier: str, body: OptimizeCamerasIn, op: dict = Depends(current_agent)):
        try:
            return station.optimize_book_cameras(
                identifier, apply=body.apply, roles=body.roles,
                overrides=body.overrides, sync_to_left=body.sync_to_left, actor=op,
            )
        except CameraError as exc:
            raise WorkflowError(str(exc), 502) from exc

    @app.post("/api/items/{identifier}/detect-size")
    def detect_size(identifier: str, body: dict | None = None, op: dict = Depends(current_agent)):
        data = body or {}
        return station.detect_book_size(
            identifier,
            width_mm=data.get("width_mm"),
            height_mm=data.get("height_mm"),
            actor=op,
        )

    @app.get("/api/items/{identifier}/leaves/{leaf}/optics")
    def leaf_optics(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        return station.read_leaf_optics(identifier, leaf)

    @app.get("/api/items/{identifier}/leaves/{leaf}/suggest-crop")
    def suggest_crop(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        return station.suggest_crop(identifier, leaf)

    # ---- leaves ---------------------------------------------------------------
    @app.post("/api/items/{identifier}/leaves/{leaf}/retake")
    def retake(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        return station.retake(identifier, leaf, op)

    @app.post("/api/items/{identifier}/leaves/{leaf}/retake-spread")
    def retake_spread(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        return station.retake_spread(identifier, leaf, op)

    @app.patch("/api/items/{identifier}/leaves/{leaf}")
    def edit_leaf(identifier: str, leaf: int, body: LeafEdit, op: dict = Depends(current_agent)):
        return station.update_leaf(
            identifier, leaf, body.page_type, body.rotate_degree,
            printed_page=body.printed_page, clear_printed_page=body.clear_printed_page,
            propagate_forward=body.propagate_forward,
        )

    @app.post("/api/items/{identifier}/auto-number-pages")
    def auto_number_item_pages(identifier: str, body: AutoNumberPagesIn, op: dict = Depends(current_agent)):
        return station.auto_number_pages(
            identifier, body.anchor_leaf, body.start_page, overwrite=body.overwrite, actor=op,
        )

    @app.post("/api/items/{identifier}/resolve-page-numbers")
    def resolve_item_page_numbers(
        identifier: str,
        body: ResolvePageNumbersIn | None = Body(default=None),
        op: dict = Depends(current_agent),
    ):
        b = body or ResolvePageNumbersIn()
        return station.resolve_page_numbers(
            identifier,
            anchor_leaf=b.anchor_leaf,
            start_page=b.start_page,
            fallback_start_first=b.fallback_start_first,
            include_packaged=b.include_packaged,
            actor=op,
        )

    @app.delete("/api/items/{identifier}/leaves/{leaf}")
    def delete_leaf(identifier: str, leaf: int, spread: bool = True, op: dict = Depends(current_agent)):
        return station.delete_leaves(identifier, leaf, spread=spread, actor=op)

    @app.post("/api/items/{identifier}/leaves/delete")
    def delete_leaf_batch(identifier: str, body: DeleteLeavesIn, op: dict = Depends(current_agent)):
        return station.delete_leaf_batch(identifier, body.leaves, actor=op)

    @app.post("/api/items/{identifier}/leaves/process")
    def process_leaf_batch(identifier: str, body: BatchLeafProcess, op: dict = Depends(current_agent)):
        return station.process_leaves_batch(
            identifier, body.leaves, body.action,
            angle=body.angle, crop_box=body.crop_box, rotate_type=body.rotate_type, actor=op,
        )

    @app.post("/api/items/{identifier}/leaves/{leaf}/process")
    def process_leaf(identifier: str, leaf: int, body: LeafProcess, op: dict = Depends(current_agent)):
        return station.process_leaf(
            identifier, leaf, body.action,
            angle=body.angle, crop_box=body.crop_box, rotate_type=body.rotate_type, actor=op,
        )

    def _img_cache_headers(request: Request) -> dict[str, str]:
        return {"Cache-Control": "private, max-age=86400, immutable"} if request.query_params.get("v") else {"Cache-Control": "no-cache"}

    @app.get("/api/items/{identifier}/leaves/{leaf}/thumb")
    def thumb(identifier: str, leaf: int, request: Request, size: str = "preview", op: dict = Depends(current_agent)):
        folder = station.item_dir(identifier) / "thumbs"
        path = (folder / "small" if size == "small" else folder) / f"{leaf:04d}.jpg"
        if not path.exists() and size == "small":
            path = folder / f"{leaf:04d}.jpg"
        if not path.exists():
            raise WorkflowError("No image for that leaf", 404)
        return FileResponse(path, headers=_img_cache_headers(request))

    @app.get("/api/items/{identifier}/leaves/{leaf}/image")
    def full_image(identifier: str, leaf: int, request: Request, op: dict = Depends(current_agent)):
        """Full-resolution image turned upright by the leaf's rotation, for the magnifier."""
        return FileResponse(station.upright_image(identifier, leaf), media_type="image/jpeg",
                            headers=_img_cache_headers(request))

    @app.get("/api/items/{identifier}/leaves/{leaf}/raw")
    def raw_image(identifier: str, leaf: int, request: Request, size: str = "full", op: dict = Depends(current_agent)):
        """Untouched raw camera image turned upright (full res for magnifier, or 900px preview)."""
        path = station.raw_preview_image(identifier, leaf) if size == "preview" else station.raw_image(identifier, leaf)
        return FileResponse(path, media_type="image/jpeg", headers=_img_cache_headers(request))

    @app.post("/api/items/{identifier}/check-pagination")
    def check_pagination(identifier: str, body: dict | None = Body(default=None), op: dict = Depends(current_agent)):
        leaves = body.get("leaves") if isinstance(body, dict) else None
        seq = station.check_pagination(identifier, leaf_numbers=leaves, quiet=False, actor=op)
        return {"pagination_check": seq, "item": station.get_item(identifier)}

    @app.post("/api/items/{identifier}/leaves/{leaf}/qa-notes")
    def add_qa_note(identifier: str, leaf: int, body: dict, op: dict = Depends(current_agent)):
        return station.add_qa_note(
            identifier, leaf, body.get("note", ""), body.get("severity", "warn"),
            code=body.get("code", "manual"), actor=op,
        )

    @app.delete("/api/items/{identifier}/leaves/{leaf}/qa-notes")
    def clear_qa_notes(identifier: str, leaf: int, code: str | None = None, op: dict = Depends(current_agent)):
        return station.clear_qa_notes(identifier, leaf, code=code)

    return app
