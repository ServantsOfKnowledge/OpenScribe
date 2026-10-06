"""Local web app for the capture station. Run: uvicorn openscribe.app:create_app --factory --port 8000"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .cameras import CameraError
from .config import PAGE_TYPES, ROTATIONS, Settings, load_settings
from .service import Station, WorkflowError

STATIC = Path(__file__).with_name("static")


class NewItem(BaseModel):
    identifier: str
    title: str
    creator: str = ""
    language: str = "Eng"
    collection_set: str
    page_progression: str = "lr"
    operator: str = ""


class LeafEdit(BaseModel):
    page_type: str | None = None
    rotate_degree: int | None = None


def create_app(settings: Settings | None = None, station: Station | None = None) -> FastAPI:
    settings = settings or load_settings()
    station = station or Station(settings)
    app = FastAPI(title="OpenScribe capture station")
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

    @app.get("/api/config")
    def config():
        return {
            "page_types": PAGE_TYPES,
            "rotations": ROTATIONS,
            "collection_sets": [{"name": n, "collections": c["collections"], "contributor": c["contributor"]}
                                for n, c in station.collection_sets.items()],
            "cameras": station.rig.status(),
            "backend": settings.camera_backend,
            "scanner": settings.scanner,
            "default_rotation": settings.default_rotation,
        }

    @app.post("/api/config/camera-backend")
    def set_camera_backend(body: dict):
        backend = body.get("backend")
        if backend not in ("simulated", "gphoto2"):
            raise WorkflowError("Backend must be 'simulated' or 'gphoto2'", 422)
        settings.camera_backend = backend
        from .cameras import build_rig
        station.rig = build_rig(settings)
        return {"backend": backend, "cameras": station.rig.status()}

    @app.get("/api/cameras/detect")
    def detect_cameras():
        """Auto-detect connected cameras via gphoto2."""
        from .cameras.gphoto2_driver import detect_cameras as detect
        try:
            cameras = detect()
            return {"cameras": [{"model": m, "port": p} for m, p in cameras]}
        except CameraError as e:
            raise WorkflowError(str(e), 502)

    @app.post("/api/cameras/test")
    def test_camera(body: dict):
        """Test capture from a specific camera port."""
        port = body.get("port")
        if not port:
            raise WorkflowError("Missing 'port'", 422)
        from .cameras.gphoto2_driver import Gphoto2Camera
        cam = Gphoto2Camera("test", port)
        try:
            shot = cam.capture()
            import base64
            return {"ok": True, "jpeg_base64": base64.b64encode(shot.jpeg).decode(), "time": shot.camera_time}
        except CameraError as e:
            raise WorkflowError(str(e), 502)

    @app.post("/api/cameras/configure")
    def configure_cameras(body: dict):
        """Save camera port assignments for left/right/insert roles."""
        ports = body.get("ports", {})
        required = ("left", "right", "insert")
        for r in required:
            if r not in ports or not ports[r]:
                raise WorkflowError(f"Missing port for {r}", 422)
        settings.camera_ports = ports
        settings.camera_backend = "gphoto2"
        from .cameras import build_rig
        station.rig = build_rig(settings)
        return {"ok": True, "cameras": station.rig.status(), "ports": settings.camera_ports}

    @app.get("/api/cameras")
    def cameras():
        return station.rig.status()

    @app.get("/api/items")
    def items():
        return station.store.list_items()

    @app.post("/api/items", status_code=201)
    def create_item(body: NewItem):
        return station.create_item(**body.model_dump())

    @app.get("/api/items/{identifier}")
    def item(identifier: str):
        return station.get_item(identifier)

    @app.post("/api/items/{identifier}/shoot")
    def shoot(identifier: str):
        return station.shoot_spread(identifier)

    @app.post("/api/items/{identifier}/shoot-insert")
    def shoot_insert(identifier: str):
        return station.shoot_insert(identifier)

    @app.post("/api/items/{identifier}/leaves/{leaf}/retake")
    def retake(identifier: str, leaf: int):
        return station.retake(identifier, leaf)

    @app.patch("/api/items/{identifier}/leaves/{leaf}")
    def edit_leaf(identifier: str, leaf: int, body: LeafEdit):
        return station.update_leaf(identifier, leaf, body.page_type, body.rotate_degree)

    @app.get("/api/items/{identifier}/qc")
    def qc(identifier: str):
        return station.qc(identifier)

    @app.post("/api/items/{identifier}/finish")
    def finish(identifier: str):
        return station.finish(identifier)

    @app.post("/api/items/{identifier}/package")
    def package(identifier: str):
        return station.package(identifier)

    @app.post("/api/items/{identifier}/push")
    def push(identifier: str):
        return station.queue_upload(identifier)

    @app.post("/api/items/{identifier}/state")
    def change_state(identifier: str, body: dict):
        new_state = body.get("state")
        if not new_state:
            raise WorkflowError("Missing 'state' in request body", 422)
        return station.transition_state(identifier, new_state)

    @app.get("/api/items/{identifier}/history")
    def history(identifier: str):
        return station.history(identifier)

    @app.get("/api/items/{identifier}/leaves/{leaf}/thumb")
    def thumb(identifier: str, leaf: int, size: str = "preview"):
        folder = station.item_dir(identifier) / "thumbs"
        path = (folder / "small" if size == "small" else folder) / f"{leaf:04d}.jpg"
        if not path.exists():
            raise WorkflowError("No image for that leaf", 404)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/items/{identifier}/leaves/{leaf}/image")
    def full_image(identifier: str, leaf: int, rotate: int = 0):
        """Full-resolution camera JPEG. If rotate is provided, returns rotated image."""
        from fastapi import Response
        path = station.item_dir(identifier) / "capture" / f"{leaf:04d}.jpg"
        if not path.exists():
            raise WorkflowError("No image for that leaf", 404)
        if rotate:
            from PIL import Image
            import io
            with Image.open(path) as im:
                im = im.convert("RGB")
                im = im.rotate(-rotate, expand=True)
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=90)
                return Response(content=buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=3600"})

    return app
