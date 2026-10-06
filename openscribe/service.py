"""The capture workflow. Framework independent, so the CLI, tests and web app share it."""
from __future__ import annotations

import io
import re
import time
from pathlib import Path

from PIL import Image

from .cameras import CameraRig, build_rig
from .config import PAGE_TYPES, ROTATIONS, Settings
from .packager import build_package
from .repub import OutboxClient, RepubClient
from .store import Store

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,100}$")
EDITABLE = ("identifier_assigned", "scribing")  # capture allowed
REVIEWABLE = EDITABLE + ("ready_for_packaging",)  # edits to leaves allowed
SPREAD_SIDES = ("left", "right")
THUMB_SIZE = 900
SMALL_SIZE = 240

# Valid state transitions with required conditions
STATE_TRANSITIONS = {
    "identifier_assigned": {
        "scribing": lambda s, i: True,  # start capture
    },
    "scribing": {
        "ready_for_packaging": lambda s, i: True,  # finish (validated in finish())
        "identifier_assigned": lambda s, i: True,  # abort/reset
    },
    "ready_for_packaging": {
        "scribing": lambda s, i: True,  # resume capture
        "packaging": lambda s, i: True,  # package
        "identifier_assigned": lambda s, i: True,  # abort
    },
    "packaging": {
        "ready_for_packaging": lambda s, i: True,  # retry on failure
        "packaging_completed": lambda s, i: True,  # success (handled in package())
    },
    "packaging_completed": {
        "scribing": lambda s, i: True,  # resume capture (re-opens for retakes)
        "upload_queued": lambda s, i: True,  # queue upload
        "ready_for_packaging": lambda s, i: True,  # re-package
    },
    "upload_queued": {
        "packaging_completed": lambda s, i: True,  # re-queue
    },
}


class WorkflowError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class Station:
    def __init__(self, settings: Settings, rig: CameraRig | None = None,
                 store: Store | None = None, repub: RepubClient | None = None):
        self.s = settings
        self.root = Path(settings.data_dir)
        (self.root / "items").mkdir(parents=True, exist_ok=True)
        self.store = store or Store(self.root / "station.db")
        self.rig = rig or build_rig(settings)
        self.repub = repub or OutboxClient(self.root / "outbox")
        self.collection_sets = settings.collection_sets()

    # ---- helpers ---------------------------------------------------------
    def item_dir(self, identifier: str) -> Path:
        return self.root / "items" / identifier

    def _item(self, identifier: str) -> dict:
        item = self.store.get_item(identifier)
        if not item:
            raise WorkflowError(f"No item {identifier}", 404)
        return item

    def _event(self, item: dict, event: str) -> None:
        ts = self.store.add_event(item["id"], event)
        with open(self.item_dir(item["identifier"]) / "status_history.log", "a") as fh:
            fh.write(f"{ts:.7f},{event}\n")

    def _require_state(self, item: dict, allowed: tuple[str, ...], action: str) -> None:
        if item["state"] not in allowed:
            raise WorkflowError(f"Cannot {action} while the item is {item['state'].replace('_', ' ')}")

    def _save_shot(self, item: dict, leaf_number: int, jpeg: bytes, rotate_degree: int = 0) -> None:
        folder = self.item_dir(item["identifier"])
        (folder / "capture").mkdir(exist_ok=True)
        (folder / "thumbs").mkdir(exist_ok=True)
        (folder / "capture" / f"{leaf_number:04d}.jpg").write_bytes(jpeg)
        with Image.open(io.BytesIO(jpeg)) as im:
            im.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
            im = im.convert("RGB")
            # Apply inverse rotation to make thumbnail upright (PIL rotate is CCW positive)
            if rotate_degree:
                im = im.rotate(-rotate_degree, expand=True)
            im.thumbnail((THUMB_SIZE, THUMB_SIZE))
            im.save(folder / "thumbs" / f"{leaf_number:04d}.jpg", quality=80)
            (folder / "thumbs" / "small").mkdir(exist_ok=True)
            im.thumbnail((SMALL_SIZE, SMALL_SIZE))
            im.save(folder / "thumbs" / "small" / f"{leaf_number:04d}.jpg", quality=75)

    @staticmethod
    def _scene(page_type: str) -> str | None:
        return {"Color Card": "color_card", "Cover": "cover"}.get(page_type)

    def _add_leaf(self, item: dict, number: int, side: str, shot, page_type: str) -> dict:
        rotate_deg = self.s.default_rotation[side]
        self._save_shot(item, number, shot.jpeg, rotate_deg)
        return self.store.add_leaf(
            item["id"], leaf_number=number, side=side, page_type=page_type,
            rotate_degree=rotate_deg, camera_time=shot.camera_time,
            orig_file_name=f"{number:04d}.jpg", camera_file=shot.camera_file)

    # ---- items -----------------------------------------------------------
    def create_item(self, *, identifier: str, title: str, creator: str = "", language: str = "Eng",
                    collection_set: str, page_progression: str = "lr", operator: str = "") -> dict:
        if not IDENTIFIER_RE.match(identifier):
            raise WorkflowError("Identifier needs 3 to 101 letters, digits, dots, dashes or underscores", 422)
        if not title.strip():
            raise WorkflowError("Title is required", 422)
        if collection_set not in self.collection_sets:
            raise WorkflowError(f"Unknown collection set: {collection_set}", 422)
        if page_progression not in ("lr", "rl"):
            raise WorkflowError("Page progression must be lr or rl", 422)
        if self.store.get_item(identifier):
            raise WorkflowError(f"Identifier {identifier} already exists")
        item = self.store.create_item(
            identifier=identifier, title=title.strip(), creator=creator.strip(), language=language.strip() or "Eng",
            collection_set=collection_set, page_progression=page_progression, operator=operator.strip(),
            state="identifier_assigned")
        self.item_dir(identifier).mkdir(parents=True, exist_ok=True)
        self._event(item, "uuid_assigned")
        self._event(item, "identifier_assigned")
        return item

    def get_item(self, identifier: str) -> dict:
        item = self._item(identifier)
        item["leaves"] = self.store.list_leaves(item["id"])
        return item

    # ---- capture ---------------------------------------------------------
    def _begin_scribing(self, item: dict) -> None:
        if item["state"] == "identifier_assigned":
            self.store.set_state(item["id"], "scribing")
            self._event(item, "scribing")

    def shoot_spread(self, identifier: str) -> list[dict]:
        item = self._item(identifier)
        self._require_state(item, EDITABLE, "shoot")
        number = self.store.next_leaf_number(item["id"])
        first = number == 0 and self.s.auto_assert_first
        scenes = {"left": "color_card", "right": "cover"} if first else None
        shots = self.rig.shoot(["left", "right"], scenes)
        self._begin_scribing(item)
        types = {"left": "Color Card", "right": "Cover"} if first else {}
        return [self._add_leaf(item, number + i, role, shots[role], types.get(role, "Normal"))
                for i, role in enumerate(SPREAD_SIDES)]

    def shoot_insert(self, identifier: str) -> dict:
        item = self._item(identifier)
        self._require_state(item, EDITABLE, "shoot")
        number = self.store.next_leaf_number(item["id"])
        if number < 2:
            raise WorkflowError("Shoot the first spread before an insert")
        shot = self.rig.shoot(["insert"])["insert"]
        return self._add_leaf(item, number, "insert", shot, "Normal")

    def retake(self, identifier: str, leaf_number: int) -> dict:
        item = self._item(identifier)
        self._require_state(item, REVIEWABLE, "retake")
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
            raise WorkflowError(f"No leaf {leaf_number}", 404)
        role = leaf["side"]
        rotate_deg = self.s.default_rotation[role]
        shot = self.rig.shoot([role], {role: self._scene(leaf["page_type"])})[role]
        folder = self.item_dir(identifier)
        (folder / "retakes").mkdir(exist_ok=True)
        current = folder / "capture" / f"{leaf_number:04d}.jpg"
        current.rename(folder / "retakes" / f"{leaf_number:04d}_r{leaf['retakes'] + 1}.jpg")
        self._save_shot(item, leaf_number, shot.jpeg, rotate_deg)
        return self.store.update_leaf(item["id"], leaf_number, camera_time=shot.camera_time,
                                      camera_file=shot.camera_file, retakes=leaf["retakes"] + 1,
                                      captured_at=time.time())

    def update_leaf(self, identifier: str, leaf_number: int, page_type: str | None = None,
                    rotate_degree: int | None = None) -> dict:
        item = self._item(identifier)
        self._require_state(item, REVIEWABLE, "edit leaves")
        leaf = self.store.get_leaf(item["id"], leaf_number)
        if not leaf:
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
        # Regenerate thumbnail if rotation changed
        if "rotate_degree" in fields:
            self._regenerate_thumb(item, leaf_number, fields["rotate_degree"])
        return updated

    def _regenerate_thumb(self, item: dict, leaf_number: int, rotate_degree: int) -> None:
        """Regenerate thumbnail with new rotation from the captured JPEG."""
        folder = self.item_dir(item["identifier"])
        capture_path = folder / "capture" / f"{leaf_number:04d}.jpg"
        if not capture_path.exists():
            return
        with Image.open(capture_path) as im:
            im.draft("RGB", (THUMB_SIZE, THUMB_SIZE))
            im = im.convert("RGB")
            # Apply inverse rotation to make thumbnail upright
            if rotate_degree:
                im = im.rotate(-rotate_degree, expand=True)
            im.thumbnail((THUMB_SIZE, THUMB_SIZE))
            (folder / "thumbs").mkdir(exist_ok=True)
            im.save(folder / "thumbs" / f"{leaf_number:04d}.jpg", quality=80)
            (folder / "thumbs" / "small").mkdir(exist_ok=True)
            im.thumbnail((SMALL_SIZE, SMALL_SIZE))
            im.save(folder / "thumbs" / "small" / f"{leaf_number:04d}.jpg", quality=75)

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
        return {"errors": errors, "warnings": warnings}

    def finish(self, identifier: str) -> dict:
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
        self._event(item, "ready_for_packaging")
        return report

    def resume_capture(self, identifier: str) -> dict:
        """Return item to scribing state to capture more pages or retake existing ones."""
        item = self._item(identifier)
        self._require_state(item, ("ready_for_packaging", "packaging_completed"), "resume capture")
        self.store.set_state(item["id"], "scribing")
        self._event(item, "capture_resumed")
        return self.get_item(identifier)

    def transition_state(self, identifier: str, new_state: str) -> dict:
        """Change item state with validation. Allowed transitions defined in STATE_TRANSITIONS."""
        item = self._item(identifier)
        current = item["state"]
        if current == new_state:
            return {"state": current, "message": f"Already in state '{current}'"}
        allowed = STATE_TRANSITIONS.get(current, {})
        if new_state not in allowed:
            raise WorkflowError(f"Cannot transition from '{current}' to '{new_state}'. Allowed: {list(allowed.keys())}")
        # Run condition check
        if not allowed[new_state](self, item):
            raise WorkflowError(f"Conditions not met for '{current}' -> '{new_state}'")
        # Special handling for certain transitions
        if current == "scribing" and new_state == "ready_for_packaging":
            # This should go through finish() for QC
            raise WorkflowError("Use 'finish' endpoint to complete capture")
        if current == "ready_for_packaging" and new_state == "packaging":
            # This should go through package()
            raise WorkflowError("Use 'package' endpoint to create package")
        if current == "packaging_completed" and new_state == "upload_queued":
            # This should go through queue_upload()
            raise WorkflowError("Use 'push' endpoint to queue for Repub")
        if current == "packaging" and new_state == "packaging_completed":
            raise WorkflowError("Packaging completes automatically via 'package' endpoint")
        self.store.set_state(item["id"], new_state)
        self._event(item, f"state_changed_{current}_to_{new_state}")
        return self.get_item(identifier)

    # ---- package and queue -----------------------------------------------
    def package(self, identifier: str) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("ready_for_packaging", "packaging_completed"), "package")
        report = self.qc(identifier)
        if report["errors"]:
            raise WorkflowError("; ".join(report["errors"]))
        self.store.set_state(item["id"], "packaging")
        self._event(item, "packaging_started")
        try:
            summary = build_package(
                item=item, leaves=self.store.list_leaves(item["id"]), cset=self.collection_sets[item["collection_set"]],
                settings=self.s, item_dir=self.item_dir(identifier),
                camera=self.rig.status()[0]["model"] or "USB PTP Class Camera",
                log=lambda event: self._event(item, event))
        except Exception:
            self.store.set_state(item["id"], "ready_for_packaging")
            raise
        self._event(item, "packaging_completed")
        self.store.set_state(item["id"], "packaging_completed")
        return summary

    def queue_upload(self, identifier: str) -> dict:
        item = self._item(identifier)
        self._require_state(item, ("packaging_completed",), "queue the upload")
        self._event(item, "upload_queued")
        result = self.repub.submit(identifier, self.item_dir(identifier) / "package")
        self.store.set_state(item["id"], "upload_queued")
        return result

    def history(self, identifier: str) -> list[dict]:
        return self.store.events(self._item(identifier)["id"])
