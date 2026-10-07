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
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path

from . import auth
from .auth import AuthError
from .cameras import CameraError
from .config import (CAMERA_BACKENDS, CENTRAL_KEYS, PAGE_PROGRESSIONS, PAGE_TYPES, ROLES, ROTATIONS, CameraConfig,
                     Settings, load_settings)
from .portal_link import PortalError
from .service import Station, WorkflowError

STATIC = Path(__file__).with_name("static")


class NewItem(BaseModel):
    identifier: str
    title: str
    creator: str = ""
    language: str = ""
    collection_set: str = ""
    page_progression: str = ""
    operator: str = ""
    ppi: int | None = None
    publisher: str = ""
    date: str = ""
    volume: str = ""
    isbn: str = ""
    notes: str = ""


class LeafEdit(BaseModel):
    page_type: str | None = None
    rotate_degree: int | None = None


class Credentials(BaseModel):
    username: str
    password: str


class Setup(Credentials):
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


def create_app(settings: Settings | None = None, station: Station | None = None) -> FastAPI:
    settings = settings or load_settings()
    station = station or Station(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        station.portal.start(station.s.portal_sync_seconds)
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

    @app.get("/api/auth/status")
    def auth_status(request: Request):
        op = station.session_agent(request.cookies.get(auth.COOKIE))
        p = station.portal.status()
        return {"setup_needed": station.setup_needed(), "agent": auth.public(op),
                "station": {"scanner": station.s.scanner, "scanning_center": station.s.scanning_center},
                "portal": {"enrolled": p["enrolled"], "url": p["url"], "online": p["online"]}}

    @app.post("/api/auth/enroll")
    def auth_enroll(body: Enrollment):
        """First run: connect a new station to a portal. Refused once the station has agents or a portal."""
        if not station.setup_needed():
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

    @app.post("/api/auth/setup")
    def auth_setup(body: Setup, response: Response):
        op, token = station.setup_admin(body.username, body.name, body.password)
        set_cookie(response, token)
        return {"agent": auth.public(op)}

    @app.post("/api/auth/login")
    def auth_login(body: Credentials, response: Response):
        op, token = station.login(body.username, body.password)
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
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.exception_handler(CameraError)
    async def camera_error(_: Request, exc: CameraError):
        return JSONResponse({"detail": f"Camera problem: {exc}"}, status_code=502)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    # ---- reference data for the UI -------------------------------------------
    @app.get("/api/config")
    def config(op: dict = Depends(current_agent)):
        s = station.s
        return {
            "page_types": PAGE_TYPES,
            "rotations": ROTATIONS,
            "roles": ROLES,
            "camera_backends": CAMERA_BACKENDS,
            "page_progressions": PAGE_PROGRESSIONS,
            "collection_sets": list(station.collection_sets.values()),
            "station": {"scanner": s.scanner, "scanning_center": s.scanning_center, "software": s.software},
            "book_defaults": s.book_defaults,
            "cameras": station.rig.status(),
            "portal": station.portal.status(),
        }

    # ---- station settings ---------------------------------------------------
    @app.get("/api/station")
    def get_station(op: dict = Depends(admin)):
        return {"settings": station.station_settings(), "cameras": station.rig.status(),
                "saved_to": str(station.s.station_file), "managed": station.s.managed,
                "central_keys": list(CENTRAL_KEYS), "portal": station.portal.status()}

    @app.put("/api/station")
    def put_station(body: dict, op: dict = Depends(admin)):
        if station.s.managed:  # the page sends every field; drop the ones the portal owns
            body = {k: v for k, v in body.items() if k not in CENTRAL_KEYS}
        saved = station.update_station(body)
        return {"settings": saved, "cameras": station.rig.status(), "saved_to": str(station.s.station_file),
                "managed": station.s.managed, "central_keys": list(CENTRAL_KEYS), "portal": station.portal.status()}

    @app.get("/api/cameras")
    def cameras(op: dict = Depends(current_agent)):
        return station.rig.status()

    @app.get("/api/station/cameras/detect")
    def detect_cameras(op: dict = Depends(admin)):
        from .cameras.gphoto2_driver import detect_cameras as detect_usb
        from .cameras.ptp_camera import detect_ptp_cameras
        found, problems = [], []
        try:
            found += [{"model": m, "port": p, "backend": "gphoto2"} for m, p in detect_usb(fresh=True)]
        except CameraError as exc:
            problems.append(str(exc))
        found += [{"model": m, "port": p, "backend": "ptp", "ptp_ip": True}
                  for m, p in detect_ptp_cameras() if not p.startswith("usb:")]
        return {"cameras": found, "problems": problems}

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
        shot = camera_for(role, cfg, station.s.sim_size).capture()
        return {"ok": True, "jpeg_base64": base64.b64encode(shot.jpeg).decode(), "time": round(shot.camera_time, 2)}

    # ---- books ----------------------------------------------------------------
    @app.get("/api/items")
    def items(op: dict = Depends(current_agent)):
        return station.store.list_items()

    @app.post("/api/items", status_code=201)
    def create_item(body: NewItem, op: dict = Depends(current_agent)):
        data = body.model_dump()
        data.pop("operator", None)  # the signed-in agent is the operator
        return station.create_item(identifier=data.pop("identifier"), title=data.pop("title"), actor=op, **data)

    @app.get("/api/items/{identifier}")
    def item(identifier: str, op: dict = Depends(current_agent)):
        return station.get_item(identifier)

    @app.patch("/api/items/{identifier}")
    def edit_book(identifier: str, body: dict, op: dict = Depends(current_agent)):
        return station.update_book(identifier, body, op)

    @app.post("/api/items/{identifier}/shoot")
    def shoot(identifier: str, op: dict = Depends(current_agent)):
        return station.shoot_spread(identifier, op)

    @app.post("/api/items/{identifier}/shoot-insert")
    def shoot_insert(identifier: str, op: dict = Depends(current_agent)):
        return station.shoot_insert(identifier, op)

    @app.get("/api/items/{identifier}/qc")
    def qc(identifier: str, op: dict = Depends(current_agent)):
        return station.qc(identifier)

    @app.post("/api/items/{identifier}/finish")
    def finish(identifier: str, op: dict = Depends(current_agent)):
        return station.finish(identifier, op)

    @app.post("/api/items/{identifier}/reopen")
    def reopen(identifier: str, op: dict = Depends(current_agent)):
        return station.reopen(identifier, op)

    @app.post("/api/items/{identifier}/package")
    def package(identifier: str, op: dict = Depends(current_agent)):
        return station.package(identifier, op)

    @app.post("/api/items/{identifier}/push")
    def push(identifier: str, op: dict = Depends(current_agent)):
        return station.queue_upload(identifier, op)

    @app.get("/api/items/{identifier}/history")
    def history(identifier: str, op: dict = Depends(current_agent)):
        return station.history(identifier)

    # ---- leaves ---------------------------------------------------------------
    @app.post("/api/items/{identifier}/leaves/{leaf}/retake")
    def retake(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        return station.retake(identifier, leaf, op)

    @app.patch("/api/items/{identifier}/leaves/{leaf}")
    def edit_leaf(identifier: str, leaf: int, body: LeafEdit, op: dict = Depends(current_agent)):
        return station.update_leaf(identifier, leaf, body.page_type, body.rotate_degree)

    @app.get("/api/items/{identifier}/leaves/{leaf}/thumb")
    def thumb(identifier: str, leaf: int, size: str = "preview", op: dict = Depends(current_agent)):
        folder = station.item_dir(identifier) / "thumbs"
        path = (folder / "small" if size == "small" else folder) / f"{leaf:04d}.jpg"
        if not path.exists():
            raise WorkflowError("No image for that leaf", 404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/items/{identifier}/leaves/{leaf}/image")
    def full_image(identifier: str, leaf: int, op: dict = Depends(current_agent)):
        """Full-resolution image turned upright by the leaf's rotation, for the magnifier."""
        return FileResponse(station.upright_image(identifier, leaf), media_type="image/jpeg",
                            headers={"Cache-Control": "no-cache"})

    return app
