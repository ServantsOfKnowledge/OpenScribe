"""Local web app for the capture station.

Run: python -m openscribe   or   uvicorn openscribe.app:create_app --factory --port 8000

Routes follow the settings scopes:
  /api/station            station settings (global: identity, cameras, packaging, rules, new-book defaults)
  /api/items/{id}         one book (details, capture actions, packaging)
  /api/items/{id}/leaves  one leaf (page type, rotation, retake, images)
"""
from __future__ import annotations

import base64
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pathlib import Path

from .cameras import CameraError
from .config import CAMERA_BACKENDS, PAGE_PROGRESSIONS, PAGE_TYPES, ROLES, ROTATIONS, CameraConfig, Settings, load_settings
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


class CameraTest(BaseModel):
    role: str = "test"
    config: dict


def create_app(settings: Settings | None = None, station: Station | None = None) -> FastAPI:
    settings = settings or load_settings()
    station = station or Station(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        station.close()  # let background JP2 conversions finish

    app = FastAPI(title="OpenScribe capture station", lifespan=lifespan)
    app.state.station = station
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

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
    def config():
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
        }

    # ---- station settings ---------------------------------------------------
    @app.get("/api/station")
    def get_station():
        return {"settings": station.station_settings(), "cameras": station.rig.status(),
                "saved_to": str(station.s.station_file)}

    @app.put("/api/station")
    def put_station(body: dict):
        saved = station.update_station(body)
        return {"settings": saved, "cameras": station.rig.status(), "saved_to": str(station.s.station_file)}

    @app.get("/api/cameras")
    def cameras():
        return station.rig.status()

    @app.get("/api/station/cameras/detect")
    def detect_cameras():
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
    def test_camera(body: CameraTest):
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
    def items():
        return station.store.list_items()

    @app.post("/api/items", status_code=201)
    def create_item(body: NewItem):
        data = body.model_dump()
        return station.create_item(identifier=data.pop("identifier"), title=data.pop("title"), **data)

    @app.get("/api/items/{identifier}")
    def item(identifier: str):
        return station.get_item(identifier)

    @app.patch("/api/items/{identifier}")
    def edit_book(identifier: str, body: dict):
        return station.update_book(identifier, body)

    @app.post("/api/items/{identifier}/shoot")
    def shoot(identifier: str):
        return station.shoot_spread(identifier)

    @app.post("/api/items/{identifier}/shoot-insert")
    def shoot_insert(identifier: str):
        return station.shoot_insert(identifier)

    @app.get("/api/items/{identifier}/qc")
    def qc(identifier: str):
        return station.qc(identifier)

    @app.post("/api/items/{identifier}/finish")
    def finish(identifier: str):
        return station.finish(identifier)

    @app.post("/api/items/{identifier}/reopen")
    def reopen(identifier: str):
        return station.reopen(identifier)

    @app.post("/api/items/{identifier}/package")
    def package(identifier: str):
        return station.package(identifier)

    @app.post("/api/items/{identifier}/push")
    def push(identifier: str):
        return station.queue_upload(identifier)

    @app.get("/api/items/{identifier}/history")
    def history(identifier: str):
        return station.history(identifier)

    # ---- leaves ---------------------------------------------------------------
    @app.post("/api/items/{identifier}/leaves/{leaf}/retake")
    def retake(identifier: str, leaf: int):
        return station.retake(identifier, leaf)

    @app.patch("/api/items/{identifier}/leaves/{leaf}")
    def edit_leaf(identifier: str, leaf: int, body: LeafEdit):
        return station.update_leaf(identifier, leaf, body.page_type, body.rotate_degree)

    @app.get("/api/items/{identifier}/leaves/{leaf}/thumb")
    def thumb(identifier: str, leaf: int, size: str = "preview"):
        folder = station.item_dir(identifier) / "thumbs"
        path = (folder / "small" if size == "small" else folder) / f"{leaf:04d}.jpg"
        if not path.exists():
            raise WorkflowError("No image for that leaf", 404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/items/{identifier}/leaves/{leaf}/image")
    def full_image(identifier: str, leaf: int):
        """Full-resolution image turned upright by the leaf's rotation, for the magnifier."""
        return FileResponse(station.upright_image(identifier, leaf), media_type="image/jpeg",
                            headers={"Cache-Control": "no-cache"})

    return app
