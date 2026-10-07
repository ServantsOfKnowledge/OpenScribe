"""The capture workflow. Framework independent, so the CLI, tests and web app share it.

Book states, using the scribe's event names:

    identifier_assigned -> scribing -> ready_for_packaging -> packaging -> packaging_completed -> upload_queued
                              ^                |                                   |
                              +---- reopen ----+-----------------------------------+

Moves between states happen only through the actions below (shoot, finish, reopen,
package, queue_upload), each with its own checks. There is no free-form state change.
"""
from __future__ import annotations

import re
import shutil
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from PIL import Image

from .cameras import CameraRig, build_rig
from .config import PAGE_PROGRESSIONS, PAGE_TYPES, ROTATIONS, Settings, SettingsError
from . import auth
from .auth import AuthError
from .packager import build_package, convert_to_jp2, jp2_is_fresh
from .portal_link import PortalError, PortalLink
from .repub import OutboxClient, RepubClient
from .store import BOOK_FIELDS, Store

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,100}$")
CAPTURING = ("identifier_assigned", "scribing")                 # shooting allowed
REVIEWING = CAPTURING + ("ready_for_packaging",)                # leaf and book edits allowed
REOPENABLE = ("ready_for_packaging", "packaging_completed")     # back to scribing
SPREAD_SIDES = ("left", "right")
THUMB_SIZE = 900
SMALL_SIZE = 240


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class Station:
    def __init__(self, settings: Settings, rig: CameraRig | None = None,
                 store: Store | None = None, repub: RepubClient | None = None, portal_http=None):
        self.s = settings
        self.root = Path(settings.data_dir)
        (self.root / "items").mkdir(parents=True, exist_ok=True)
        self.store = store or Store(self.root / "station.db")
        self.rig = rig or build_rig(settings)
        self.repub = repub or OutboxClient(self.root / "outbox")
        self.collection_sets = settings.collection_sets()
        self._jobs: dict[tuple[str, int], Future] = {}
        self._jobs_lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=settings.worker_count(), thread_name_prefix="jp2")
        self.throttle = auth.LoginThrottle()
        self.portal = PortalLink(self, http=portal_http)

    def close(self) -> None:
        self.portal.stop()
        self._pool.shutdown(wait=True)

    def resize_pool(self) -> None:
        old, self._pool = self._pool, ThreadPoolExecutor(max_workers=self.s.worker_count(), thread_name_prefix="jp2")
        old.shutdown(wait=False)

    # ---- station settings -------------------------------------------------
    def station_settings(self) -> dict:
        return self.s.to_dict()

    def update_station(self, data: dict) -> dict:
        """Apply station settings, save them to <data_dir>/station.json and rebind cameras."""
        old_workers = self.s.worker_count()
        try:
            self.s.apply(data)
        except SettingsError as exc:
            raise WorkflowError(str(exc), 422) from exc
        self.s.save()
        if "cameras" in data or "sim_size" in data:
            self.rig = build_rig(self.s)
        if self.s.worker_count() != old_workers:
            self.resize_pool()
        return self.station_settings()

    # ---- helpers -------------------------------------------------------
    def item_dir(self, identifier: str) -> Path:
        return self.root / "items" / identifier

    def _item(self, identifier: str) -> dict:
        item = self.store.get_item(identifier)
        if not item:
            raise WorkflowError(f"No item {identifier}", 404)
        return item

    def _event(self, item: dict, event: str, actor: dict | None = None) -> None:
        ts = self.store.add_event(item["id"], event, operator=actor["username"] if actor else "")
        with open(self.item_dir(item["identifier"]) / "status_history.log", "a") as fh:
            fh.write(f"{ts:.7f},{event}\n")

    @staticmethod
    def _require_state(item: dict, allowed: tuple[str, ...], action: str) -> None:
        if item["state"] not in allowed:
            raise WorkflowError(f"Cannot {action} while the book is {item['state'].replace('_', ' ')}")

    def _capture_path(self, identifier: str, leaf_number: int) -> Path:
        return self.item_dir(identifier) / "capture" / f"{leaf_number:04d}.jpg"

    def _jp2_path(self, identifier: str, leaf_number: int) -> Path:
        return self.item_dir(identifier) / "jp2" / f"{leaf_number:04d}.jp2"

    def _write_thumbs(self, identifier: str, leaf_number: int, rotate_degree: int) -> None:
        """Upright preview (900 px) and list thumbnail (240 px) from the camera JPEG."""
        folder = self.item_dir(identifier) / "thumbs"
        (folder / "small").mkdir(parents=True, exist_ok=True)
        with Image.open(self._capture_path(identifier, leaf_number)) as im:
            im.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
            im = im.convert("RGB")
            if rotate_degree:
                im = im.rotate(-rotate_degree, expand=True)  # PIL turns counter-clockwise
            im.thumbnail((THUMB_SIZE, THUMB_SIZE))
            im.save(folder / f"{leaf_number:04d}.jpg", quality=80)
            im.thumbnail((SMALL_SIZE, SMALL_SIZE))
            im.save(folder / "small" / f"{leaf_number:04d}.jpg", quality=75)

    def _save_shot(self, identifier: str, leaf_number: int, jpeg: bytes, rotate_degree: int) -> None:
        path = self._capture_path(identifier, leaf_number)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(jpeg)
        tmp.replace(path)
        self._write_thumbs(identifier, leaf_number, rotate_degree)
        self._queue_jp2(identifier, leaf_number)

    @staticmethod
    def _scene(page_type: str) -> str | None:
        return {"Color Card": "color_card", "Cover": "cover"}.get(page_type)

    def _add_leaf(self, item: dict, number: int, side: str, shot, page_type: str, actor: dict | None = None) -> dict:
        rotation = self.s.default_rotation(side)
        self._save_shot(item["identifier"], number, shot.jpeg, rotation)
        return self.store.add_leaf(
            item["id"], leaf_number=number, side=side, page_type=page_type,
            rotate_degree=rotation, camera_time=shot.camera_time,
            orig_file_name=f"{number:04d}.jpg", camera_file=shot.camera_file,
            captured_by=actor["username"] if actor else "")

    # ---- background JP2 conversion ----------------------------------------
    def _queue_jp2(self, identifier: str, leaf_number: int) -> None:
        if not self.s.background_jp2:
            return
        src, dst = self._capture_path(identifier, leaf_number), self._jp2_path(identifier, leaf_number)
        ratio = self.s.jp2_ratio

        def job() -> None:
            dst.parent.mkdir(parents=True, exist_ok=True)
            convert_to_jp2(src, dst, ratio)  # writes to a temp name, then renames

        with self._jobs_lock:
            self._jobs[(identifier, leaf_number)] = self._pool.submit(job)

    def _wait_jp2(self, identifier: str) -> None:
        with self._jobs_lock:
            pending = [f for (ident, _), f in self._jobs.items() if ident == identifier]
        for future in pending:
            try:
                future.result()
            except Exception:  # packaging converts this leaf again and reports a real failure
                pass
        with self._jobs_lock:
            for key in [k for k in self._jobs if k[0] == identifier]:
                del self._jobs[key]

    def jp2_progress(self, identifier: str) -> dict:
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        ready = sum(1 for l in leaves if jp2_is_fresh(self._capture_path(identifier, l["leaf_number"]),
                                                      self._jp2_path(identifier, l["leaf_number"])))
        return {"ready": ready, "total": len(leaves), "background": self.s.background_jp2}

    # ---- books -----------------------------------------------------------
    def _check_book_fields(self, fields: dict) -> dict:
        clean = {}
        for key, value in fields.items():
            if key not in BOOK_FIELDS:
                raise WorkflowError(f"Not a book field: {key}", 422)
            if key == "ppi":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise WorkflowError("ppi must be a whole number", 422) from None
                if not 72 <= value <= 1200:
                    raise WorkflowError("ppi must be between 72 and 1200", 422)
            else:
                value = str(value or "").strip()
            if key == "title" and not value:
                raise WorkflowError("Title is required", 422)
            if key == "collection_set" and value not in self.collection_sets:
                raise WorkflowError(f"Unknown collection set: {value}", 422)
            if key == "page_progression" and value not in PAGE_PROGRESSIONS:
                raise WorkflowError("Page progression must be lr or rl", 422)
            if key == "language" and not value:
                value = "Eng"
            clean[key] = value
        return clean

    def create_item(self, *, identifier: str, title: str, actor: dict | None = None, **fields) -> dict:
        identifier = identifier.strip()
        if not IDENTIFIER_RE.match(identifier):
            raise WorkflowError("Identifier needs 3 to 101 letters, digits, dots, dashes or underscores", 422)
        if self.store.get_item(identifier):
            raise WorkflowError(f"Identifier {identifier} already exists")
        defaults = {k: v for k, v in self.s.book_defaults.items() if k in BOOK_FIELDS}
        given = {k: v for k, v in fields.items() if v not in (None, "")}
        if actor:  # the signed-in agent is the book's operator
            given["operator"] = actor["username"]
        values = self._check_book_fields({**defaults, **given, "title": title})
        item = self.store.create_item(identifier=identifier, state="identifier_assigned", **values)
        self.item_dir(identifier).mkdir(parents=True, exist_ok=True)
        self._event(item, "uuid_assigned", actor)
        self._event(item, "identifier_assigned", actor)
        return item

    def update_book(self, identifier: str, fields: dict, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        if "operator" in fields and actor and actor["role"] != "admin":
            raise WorkflowError("Only an admin can change a book's operator", 403)
        if item["state"] not in REVIEWING:
            raise WorkflowError("Book details are locked once the book is packaged. Reopen the book to edit them.")
        clean = self._check_book_fields(fields)
        if not clean:
            raise WorkflowError("Nothing to change", 422)
        self.store.update_item(item["id"], **clean)
        return self.get_item(identifier)

    def get_item(self, identifier: str) -> dict:
        item = self._item(identifier)
        item["leaves"] = self.store.list_leaves(item["id"])
        item["jp2"] = self.jp2_progress(identifier)
        item["qc"] = self.qc(identifier) if item["leaves"] else {"errors": [], "warnings": []}
        return item

    # ---- capture ---------------------------------------------------------
    def _begin_scribing(self, item: dict, actor: dict | None = None) -> None:
        if item["state"] == "identifier_assigned":
            self.store.set_state(item["id"], "scribing")
            self._event(item, "scribing", actor)

    def shoot_spread(self, identifier: str, actor: dict | None = None) -> list[dict]:
        item = self._item(identifier)
        self._require_state(item, CAPTURING, "shoot")
        number = self.store.next_leaf_number(item["id"])
        first = number == 0 and self.s.auto_assert_first
        shots = self.rig.shoot(list(SPREAD_SIDES), {"left": "color_card", "right": "cover"} if first else None)
        self._begin_scribing(item, actor)
        types = {"left": "Color Card", "right": "Cover"} if first else {}
        return [self._add_leaf(item, number + i, role, shots[role], types.get(role, "Normal"), actor)
                for i, role in enumerate(SPREAD_SIDES)]

    def shoot_insert(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, CAPTURING, "shoot")
        number = self.store.next_leaf_number(item["id"])
        if number < 2:
            raise WorkflowError("Shoot the first spread before an insert")
        shot = self.rig.shoot(["insert"])["insert"]
        return self._add_leaf(item, number, "insert", shot, "Normal", actor)

    def retake(self, identifier: str, leaf_number: int, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, REVIEWING, "retake")
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        role = leaf["side"]
        shot = self.rig.shoot([role], {role: self._scene(leaf["page_type"])})[role]
        folder = self.item_dir(identifier)
        (folder / "retakes").mkdir(exist_ok=True)
        self._capture_path(identifier, leaf_number).rename(folder / "retakes" / f"{leaf_number:04d}_r{leaf['retakes'] + 1}.jpg")
        self._jp2_path(identifier, leaf_number).unlink(missing_ok=True)
        self._save_shot(identifier, leaf_number, shot.jpeg, leaf["rotate_degree"])
        return self.store.update_leaf(item["id"], leaf_number, camera_time=shot.camera_time,
                                      camera_file=shot.camera_file, retakes=leaf["retakes"] + 1,
                                      captured_at=time.time(), captured_by=actor["username"] if actor else "")

    def update_leaf(self, identifier: str, leaf_number: int, page_type: str | None = None,
                    rotate_degree: int | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, REVIEWING, "edit leaves")
        if not self.store.get_leaf(item["id"], leaf_number):
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        fields = {}
        if page_type is not None:
            if page_type not in PAGE_TYPES:
                raise WorkflowError(f"Unknown page type: {page_type}", 422)
            fields["page_type"] = page_type
        if rotate_degree is not None:
            if rotate_degree not in ROTATIONS:
                raise WorkflowError(f"Rotation must be one of {ROTATIONS}", 422)
            fields["rotate_degree"] = rotate_degree
        if not fields:
            raise WorkflowError("Nothing to change", 422)
        updated = self.store.update_leaf(item["id"], leaf_number, **fields)
        if "rotate_degree" in fields:  # the JP2 stays unrotated; only the previews change
            self._write_thumbs(identifier, leaf_number, fields["rotate_degree"])
        return updated

    def upright_image(self, identifier: str, leaf_number: int) -> Path:
        """Full-resolution image turned upright, for the magnifier. Cached per rotation."""
        item = self._item(identifier)
        leaf = self.store.get_leaf(item["id"], leaf_number)
        src = self._capture_path(identifier, leaf_number)
        if not leaf or not src.exists():
            raise WorkflowError("No image for that leaf", 404)
        rotation = leaf["rotate_degree"] % 360
        if rotation == 0:
            return src
        out = self.item_dir(identifier) / "upright" / f"{leaf_number:04d}_r{rotation}.jpg"
        if not out.exists() or out.stat().st_mtime < src.stat().st_mtime:
            out.parent.mkdir(exist_ok=True)
            turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}[rotation]
            with Image.open(src) as im:
                tmp = out.with_suffix(".part")
                im.convert("RGB").transpose(turn).save(tmp, "JPEG", quality=95)
                tmp.replace(out)
        return out

    # ---- finish and QC ---------------------------------------------------
    def qc(self, identifier: str) -> dict:
        item = self._item(identifier)
        leaves = self.store.list_leaves(item["id"])
        errors, warnings = [], []
        spreads = [l for l in leaves if l["side"] in SPREAD_SIDES]
        if len(spreads) < 4:
            errors.append("Capture at least two spreads")
        if [l["leaf_number"] for l in leaves] != list(range(len(leaves))):
            errors.append("Leaf numbers have gaps")
        if leaves and leaves[0]["page_type"] != "Color Card":
            errors.append("Leaf 0 must be a Color Card")
        if len(leaves) > 1 and leaves[1]["page_type"] != "Cover":
            warnings.append("Leaf 1 is not typed Cover")
        if len(spreads) >= 4 and not any(l["page_type"] == "Color Card" for l in spreads[-2:]):
            errors.append("The last spread needs a Color Card")
        ends = {0} | {l["leaf_number"] for l in spreads[-2:]}  # where color cards belong
        middle_cards = [l["leaf_number"] for l in leaves if l["page_type"] == "Color Card" and l["leaf_number"] not in ends]
        if middle_cards:
            warnings.append("Color Card in the middle of the book at leaf " + ", ".join(map(str, middle_cards))
                            + " (after reopening, retype the old closing spread)")
        return {"errors": errors, "warnings": warnings}

    def finish(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("scribing",), "finish capture")
        leaves = self.store.list_leaves(item["id"])
        spreads = [l for l in leaves if l["side"] in SPREAD_SIDES]
        if self.s.auto_assert_last and len(spreads) >= 4:
            left, right = spreads[-2], spreads[-1]
            if left["page_type"] == "Normal":
                self.store.update_leaf(item["id"], left["leaf_number"], page_type="Cover")
            if right["page_type"] == "Normal":
                self.store.update_leaf(item["id"], right["leaf_number"], page_type="Color Card")
        report = self.qc(identifier)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        self.store.set_state(item["id"], "ready_for_packaging")
        self._event(item, "ready_for_packaging", actor)
        return report

    def reopen(self, identifier: str, actor: dict | None = None) -> dict:
        """Back to scribing, to shoot more pages, retake, or edit book details.
        A package built earlier is discarded because it no longer matches the book."""
        item = self._item(identifier)
        self._require_state(item, REOPENABLE, "reopen")
        shutil.rmtree(self.item_dir(identifier) / "package", ignore_errors=True)
        self.store.set_state(item["id"], "scribing")
        self._event(item, "capture_resumed", actor)
        for leaf in self.store.list_leaves(item["id"]):  # JP2s were cleaned after packaging
            if not self._jp2_path(identifier, leaf["leaf_number"]).exists():
                self._queue_jp2(identifier, leaf["leaf_number"])
        return self.get_item(identifier)

    # ---- package and queue -----------------------------------------------
    def package(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("ready_for_packaging",), "package")
        report = self.qc(identifier)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        self.store.set_state(item["id"], "packaging")
        self._event(item, "packaging_started", actor)
        self._wait_jp2(identifier)
        try:
            summary = build_package(
                item=item, leaves=self.store.list_leaves(item["id"]),
                cset=self.collection_sets[item["collection_set"]], settings=self.s,
                item_dir=self.item_dir(identifier), camera=self._camera_model(),
                log=lambda event: self._event(item, event, actor))
        except Exception:
            self.store.set_state(item["id"], "ready_for_packaging")
            self._event(item, "packaging_failed", actor)
            raise
        self._event(item, "packaging_completed", actor)
        self.store.set_state(item["id"], "packaging_completed")
        return summary

    def _camera_model(self) -> str:
        models = {c["model"] for c in self.rig.status() if c.get("model")}
        return ", ".join(sorted(models)) or "USB PTP Class Camera"

    def queue_upload(self, identifier: str, actor: dict | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("packaging_completed",), "queue the upload")
        result = self.repub.submit(identifier, self.item_dir(identifier) / "package")
        self._event(item, "upload_queued", actor)
        self.store.set_state(item["id"], "upload_queued")
        return result

    def history(self, identifier: str) -> list[dict]:
        return self.store.events(self._item(identifier)["id"])

    # ---- scan agents --------------------------------------------------------
    def setup_needed(self) -> bool:
        """A new station: not connected to a portal and no agents yet."""
        return not self.portal.enrolled and self.store.count_operators() == 0

    def _managed_agents(self) -> None:
        if self.portal.enrolled:
            raise AuthError("Agents are managed in the central portal", 409)

    # ---- central portal ---------------------------------------------------------
    def portal_enroll(self, url: str, code: str) -> dict:
        try:
            return self.portal.enroll(url, code)
        except PortalError as exc:
            raise WorkflowError(str(exc), 422 if exc.status in (403, 422) else 502) from exc

    def portal_sync(self) -> dict:
        try:
            return self.portal.sync_now()
        except PortalError as exc:
            raise WorkflowError(str(exc), 409 if exc.status == 409 else 502) from exc

    def portal_disconnect(self) -> None:
        if not self.portal.enrolled:
            raise WorkflowError("This station is not connected to a portal")
        self.portal.disconnect()

    def setup_admin(self, username: str, name: str, password: str) -> tuple[dict, str]:
        """Create the first admin on a new station and sign them in. Refused once any agent exists
        or once the station is connected to a portal."""
        if not self.setup_needed():
            raise AuthError("This station is already set up. Sign in instead.", 409)
        op = self._new_agent(username, name, "admin", password)
        return op, self._start_session(op)

    def login(self, username: str, password: str) -> tuple[dict, str]:
        username = (username or "").strip().lower()
        self.throttle.check(username)
        op = self.store.get_operator_by_username(username)
        if self.portal.enrolled and op and op["source"] != "portal":
            op = None  # a connected station signs in only the agents the portal allows
        if not op or not auth.verify_password(password or "", op["password_hash"]):
            self.throttle.failed(username)
            raise AuthError("Wrong username or password")
        if not op["active"]:
            raise AuthError("This agent is deactivated. Ask a station admin.", 403)
        self.throttle.succeeded(username)
        return op, self._start_session(op)

    def _start_session(self, op: dict) -> str:
        token = auth.new_token()
        self.store.create_session(auth.token_hash(token), op["id"], self.s.session_hours)
        self.store.update_operator(op["id"], last_login=time.time())
        return token

    def session_agent(self, token: str | None) -> dict | None:
        return self.store.session_operator(auth.token_hash(token)) if token else None

    def logout(self, token: str | None) -> None:
        if token:
            self.store.delete_session(auth.token_hash(token))

    def list_agents(self) -> list[dict]:
        ops = self.store.list_operators()
        if self.portal.enrolled:
            ops = [op for op in ops if op["source"] == "portal"]
        return [{**auth.public(op), "source": op["source"]} for op in ops]

    def _new_agent(self, username: str, name: str, role: str, password: str) -> dict:
        username = auth.check_username(username)
        name = (name or "").strip()
        if not name:
            raise AuthError("Name is required", 422)
        if role not in auth.ROLES:
            raise AuthError(f"Role must be one of {', '.join(auth.ROLES)}", 422)
        auth.check_password_rules(password)
        if self.store.get_operator_by_username(username):
            raise AuthError(f"Username {username} is taken", 409)
        return self.store.create_operator(username=username, name=name, role=role,
                                          password_hash=auth.hash_password(password))

    def add_agent(self, username: str, name: str, role: str, password: str) -> dict:
        self._managed_agents()
        return auth.public(self._new_agent(username, name, role, password))

    def update_agent(self, op_id: int, fields: dict, actor: dict) -> dict:
        self._managed_agents()
        op = self.store.get_operator(op_id)
        if not op:
            raise AuthError("No such agent", 404)
        changes = {}
        if "name" in fields:
            if not str(fields["name"]).strip():
                raise AuthError("Name is required", 422)
            changes["name"] = str(fields["name"]).strip()
        if "role" in fields:
            if fields["role"] not in auth.ROLES:
                raise AuthError(f"Role must be one of {', '.join(auth.ROLES)}", 422)
            changes["role"] = fields["role"]
        if "active" in fields:
            changes["active"] = 1 if fields["active"] else 0
        if "password" in fields:
            auth.check_password_rules(fields["password"])
            changes["password_hash"] = auth.hash_password(fields["password"])
        if not changes:
            raise AuthError("Nothing to change", 422)
        loses_admin = op["role"] == "admin" and op["active"] and (
            changes.get("role", "admin") != "admin" or changes.get("active", 1) == 0)
        if loses_admin and self.store.count_operators(role="admin", active_only=True) <= 1:
            raise AuthError("A station needs at least one active admin", 409)
        if op["id"] == actor["id"] and changes.get("active") == 0:
            raise AuthError("You cannot deactivate yourself", 409)
        updated = self.store.update_operator(op_id, **changes)
        if changes.get("active") == 0 or "password_hash" in changes or "role" in changes:
            self.store.delete_operator_sessions(op_id)  # sign them out everywhere
        return auth.public(updated)

    def change_own_password(self, actor: dict, current: str, new: str, token: str) -> None:
        op = self.store.get_operator(actor["id"])
        if not auth.verify_password(current or "", op["password_hash"]):
            raise AuthError("Current password is wrong", 403)
        auth.check_password_rules(new)
        if op["source"] == "portal" and self.portal.enrolled:
            try:  # the portal holds the password; change it there so every station gets it
                new_hash = self.portal.change_password(op["username"], current, new)
            except PortalError as exc:
                raise AuthError("Change your password when the station can reach the portal "
                                f"({exc})" if exc.status >= 500 else str(exc), 503 if exc.status >= 500 else 403) from exc
            self.store.update_operator(op["id"], password_hash=new_hash)
        else:
            self.store.update_operator(op["id"], password_hash=auth.hash_password(new))
        self.store.delete_operator_sessions(op["id"], keep=auth.token_hash(token))  # other devices sign in again
