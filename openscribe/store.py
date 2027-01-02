"""SQLite store: items, leaves and the status history. Kept small on purpose."""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    identifier TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    creator TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'Eng',
    collection_set TEXT NOT NULL,
    page_progression TEXT NOT NULL DEFAULT 'lr',
    operator TEXT NOT NULL DEFAULT '',
    ppi INTEGER NOT NULL DEFAULT 360,
    scan_mode TEXT NOT NULL DEFAULT '',
    publisher TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL DEFAULT '',
    volume TEXT NOT NULL DEFAULT '',
    isbn TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    repub_job_id TEXT NOT NULL DEFAULT '',
    repub_state TEXT NOT NULL DEFAULT '',
    correction_notes TEXT NOT NULL DEFAULT '{}',
    corrected_leaves TEXT NOT NULL DEFAULT '[]',
    metadata_suggestion TEXT NOT NULL DEFAULT '{}',
    pending_online TEXT NOT NULL DEFAULT '[]',
    rights_status TEXT NOT NULL DEFAULT '',
    rights_noindex INTEGER NOT NULL DEFAULT 0,
    rights_printdisabled INTEGER NOT NULL DEFAULT 0,
    rights_note TEXT NOT NULL DEFAULT '',
    license_url TEXT NOT NULL DEFAULT '',
    rights_statement TEXT NOT NULL DEFAULT '',
    rights_decided_by TEXT NOT NULL DEFAULT '',
    rights_decided_at REAL,
    scale_ppi REAL NOT NULL DEFAULT 0,
    scale_unit TEXT NOT NULL DEFAULT 'cm',
    scale_source TEXT NOT NULL DEFAULT 'ppi',
    book_width_mm REAL NOT NULL DEFAULT 0,
    book_height_mm REAL NOT NULL DEFAULT 0,
    book_size_source TEXT NOT NULL DEFAULT '',
    rot_left INTEGER,
    rot_right INTEGER,
    rot_insert INTEGER,
    laser_crops TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS leaves (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL REFERENCES items(id),
    leaf_number INTEGER NOT NULL,
    side TEXT NOT NULL,
    page_type TEXT NOT NULL DEFAULT 'Normal',
    rotate_degree INTEGER NOT NULL,
    camera_time REAL NOT NULL,
    orig_file_name TEXT,
    camera_file TEXT NOT NULL DEFAULT '',
    retakes INTEGER NOT NULL DEFAULT 0,
    captured_at REAL NOT NULL,
    blur_score REAL NOT NULL DEFAULT -1,
    mean_luma REAL NOT NULL DEFAULT -1,
    skew_angle REAL,
    printed_page INTEGER,
    qa_notes TEXT NOT NULL DEFAULT '[]',
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    raw_width INTEGER NOT NULL DEFAULT 0,
    raw_height INTEGER NOT NULL DEFAULT 0,
    raw_bytes INTEGER NOT NULL DEFAULT 0,
    cap_bytes INTEGER NOT NULL DEFAULT 0,
    has_original INTEGER NOT NULL DEFAULT 0,
    UNIQUE (item_id, leaf_number)
);
CREATE TABLE IF NOT EXISTS operators (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    last_login REAL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    operator_id INTEGER NOT NULL REFERENCES operators(id),
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL REFERENCES items(id),
    ts REAL NOT NULL,
    event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS archive_sync_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL DEFAULT '',
    identifier TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    filename TEXT NOT NULL DEFAULT '',
    bytes INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '{}'
);
"""

# Columns added after the first release; existing station databases get them on start-up.
ITEM_MIGRATIONS = {
    "ppi": "INTEGER NOT NULL DEFAULT 360",
    "scan_mode": "TEXT NOT NULL DEFAULT ''",
    "publisher": "TEXT NOT NULL DEFAULT ''",
    "date": "TEXT NOT NULL DEFAULT ''",
    "volume": "TEXT NOT NULL DEFAULT ''",
    "isbn": "TEXT NOT NULL DEFAULT ''",
    "notes": "TEXT NOT NULL DEFAULT ''",
    "repub_job_id": "TEXT NOT NULL DEFAULT ''",
    "repub_state": "TEXT NOT NULL DEFAULT ''",
    "correction_notes": "TEXT NOT NULL DEFAULT '{}'",
    "corrected_leaves": "TEXT NOT NULL DEFAULT '[]'",
    "metadata_suggestion": "TEXT NOT NULL DEFAULT '{}'",
    "pending_online": "TEXT NOT NULL DEFAULT '[]'",
    "rights_status": "TEXT NOT NULL DEFAULT ''",
    "rights_noindex": "INTEGER NOT NULL DEFAULT 0",
    "rights_printdisabled": "INTEGER NOT NULL DEFAULT 0",
    "rights_note": "TEXT NOT NULL DEFAULT ''",
    "license_url": "TEXT NOT NULL DEFAULT ''",
    "rights_statement": "TEXT NOT NULL DEFAULT ''",
    "rights_decided_by": "TEXT NOT NULL DEFAULT ''",
    "rights_decided_at": "REAL",
    "scale_ppi": "REAL NOT NULL DEFAULT 0",
    "scale_unit": "TEXT NOT NULL DEFAULT 'cm'",
    "scale_source": "TEXT NOT NULL DEFAULT 'ppi'",
    "book_width_mm": "REAL NOT NULL DEFAULT 0",
    "book_height_mm": "REAL NOT NULL DEFAULT 0",
    "book_size_source": "TEXT NOT NULL DEFAULT ''",
    "rot_left": "INTEGER",
    "rot_right": "INTEGER",
    "rot_insert": "INTEGER",
    "laser_crops": "TEXT NOT NULL DEFAULT '{}'",
    "sok_book_id": "TEXT NOT NULL DEFAULT ''",
    "sok_project_id": "TEXT NOT NULL DEFAULT ''",
    "sok_synced_pages": "INTEGER NOT NULL DEFAULT 0",
    "sok_synced_identifier": "TEXT NOT NULL DEFAULT ''",
    "sok_synced_at": "REAL",
    "sok_repub_pushed": "INTEGER NOT NULL DEFAULT 0",
    "sok_ia_pushed": "INTEGER NOT NULL DEFAULT 0",
    "sok_synced_stage": "TEXT NOT NULL DEFAULT ''",
    "sok_manual_id": "TEXT NOT NULL DEFAULT ''",
    "sok_dirty": "INTEGER NOT NULL DEFAULT 0",
    "sok_last_error": "TEXT NOT NULL DEFAULT ''",
    "destination": "TEXT NOT NULL DEFAULT 'repub'",
    "archive_sync_state": "TEXT NOT NULL DEFAULT ''",
    "archive_files_json": "TEXT NOT NULL DEFAULT '{}'",
    "archive_verified_at": "REAL",
    "archive_backups_count": "INTEGER NOT NULL DEFAULT 0",
    "archive_last_error": "TEXT NOT NULL DEFAULT ''",
    "raw_pruned_at": "REAL",
    "local_pruned_at": "REAL",
}
LEAF_MIGRATIONS = {
    "captured_by": "TEXT NOT NULL DEFAULT ''",
    "blur_score": "REAL NOT NULL DEFAULT -1",
    "mean_luma": "REAL NOT NULL DEFAULT -1",
    "skew_angle": "REAL",
    "printed_page": "INTEGER",
    "qa_notes": "TEXT NOT NULL DEFAULT '[]'",
    "width": "INTEGER NOT NULL DEFAULT 0",
    "height": "INTEGER NOT NULL DEFAULT 0",
    "raw_width": "INTEGER NOT NULL DEFAULT 0",
    "raw_height": "INTEGER NOT NULL DEFAULT 0",
    "raw_bytes": "INTEGER NOT NULL DEFAULT 0",
    "cap_bytes": "INTEGER NOT NULL DEFAULT 0",
    "has_original": "INTEGER NOT NULL DEFAULT 0",
}
OPERATOR_MIGRATIONS = {
    "source": "TEXT NOT NULL DEFAULT 'local'",  # local, portal (synced), or sok_mantapa
    "sok_user_id": "TEXT NOT NULL DEFAULT ''",
    "sok_staff_id": "TEXT NOT NULL DEFAULT ''",
    "sok_centre_id": "TEXT NOT NULL DEFAULT ''",
    "sok_centre_name": "TEXT NOT NULL DEFAULT ''",
    "sok_token": "TEXT NOT NULL DEFAULT ''",
    "sok_station_id": "TEXT NOT NULL DEFAULT ''",
    "sok_station_name": "TEXT NOT NULL DEFAULT ''",
}
EVENT_MIGRATIONS = {"operator": "TEXT NOT NULL DEFAULT ''"}
BOOK_FIELDS = ("identifier", "title", "creator", "language", "collection_set", "page_progression", "operator",
               "ppi", "scan_mode", "destination", "publisher", "date", "volume", "isbn", "notes", "sok_project_id",
               "rights_status", "rights_noindex", "rights_printdisabled", "rights_note",
               "license_url", "rights_statement")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        with self.conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=10000")
            c.executescript(SCHEMA)
            for table, columns in (("items", ITEM_MIGRATIONS), ("leaves", LEAF_MIGRATIONS),
                                   ("status_history", EVENT_MIGRATIONS), ("operators", OPERATOR_MIGRATIONS)):
                have = {row["name"] for row in c.execute(f"PRAGMA table_info({table})")}
                for column, decl in columns.items():
                    if column not in have:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    @contextmanager
    def conn(self):
        with self._lock:
            c = sqlite3.connect(self.db_path, timeout=30.0)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=10000")
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()

    # items
    def create_item(self, *, id: str | None = None, **fields) -> dict:
        now = time.time()
        row = {"id": str(id or uuid.uuid4()), "created_at": now, "updated_at": now, **fields}
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.conn() as c:
            c.execute(f"INSERT INTO items ({cols}) VALUES ({marks})", list(row.values()))
        return self.get_item(fields["identifier"])

    def get_item(self, identifier: str) -> dict | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count "
                "FROM items i WHERE identifier = ?", (identifier,)).fetchone()
        return dict(row) if row else None

    def get_item_by_id(self, item_id: str) -> dict | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count "
                "FROM items i WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def ensure_item_uuids(self) -> int:
        """Backfill valid UUID primary keys for any legacy items lacking a UUID."""
        fixed = 0
        with self._lock:
            c = sqlite3.connect(self.db_path, timeout=30.0)
            c.row_factory = sqlite3.Row
            try:
                rows = c.execute("SELECT id, identifier FROM items").fetchall()
                for r in rows:
                    cur_id = str(r["id"] or "").strip()
                    is_uuid = False
                    if cur_id:
                        try:
                            uuid.UUID(cur_id)
                            is_uuid = True
                        except ValueError:
                            is_uuid = False
                    if not is_uuid:
                        new_uid = str(uuid.uuid4())
                        c.execute("UPDATE leaves SET item_id = ? WHERE item_id = ?", (new_uid, r["id"]))
                        c.execute("UPDATE status_history SET item_id = ? WHERE item_id = ?", (new_uid, r["id"]))
                        c.execute("UPDATE items SET id = ? WHERE identifier = ?", (new_uid, r["identifier"]))
                        fixed += 1
                c.commit()
            finally:
                c.close()
        return fixed

    def bump_updated_at(self, item_id: str) -> None:
        with self.conn() as c:
            row = c.execute("SELECT updated_at FROM items WHERE id = ?", (item_id,)).fetchone()
            cur = float(row["updated_at"] or 0) if row else 0.0
            c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (max(time.time(), cur + 0.01), item_id))

    def list_items(self) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count "
                "FROM items i ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def update_item(self, item_id: str, **fields) -> None:
        bad = set(fields) - set(BOOK_FIELDS)
        if bad:
            raise ValueError(f"Not a book field: {', '.join(sorted(bad))}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(
                f"UPDATE items SET {sets}, updated_at = MAX(?, COALESCE(updated_at, 0) + 0.001) WHERE id = ?",
                [*fields.values(), time.time(), item_id],
            )

    def delete_item(self, item_id: str) -> None:
        """Delete an item and its leaf/status rows atomically."""
        with self.conn() as c:
            c.execute("DELETE FROM status_history WHERE item_id = ?", (item_id,))
            c.execute("DELETE FROM leaves WHERE item_id = ?", (item_id,))
            c.execute("DELETE FROM items WHERE id = ?", (item_id,))

    def set_state(self, item_id: str, state: str) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE items SET state = ?, updated_at = MAX(?, COALESCE(updated_at, 0) + 0.001) WHERE id = ?",
                (state, time.time(), item_id),
            )

    def set_repub_status(self, item_id: str, *, repub_job_id: str | None = None, repub_state: str | None = None,
                         correction_notes: str | None = None, corrected_leaves: str | None = None) -> None:
        fields = {}
        if repub_job_id is not None:
            fields["repub_job_id"] = repub_job_id
        if repub_state is not None:
            fields["repub_state"] = repub_state
        if correction_notes is not None:
            fields["correction_notes"] = correction_notes
        if corrected_leaves is not None:
            fields["corrected_leaves"] = corrected_leaves
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(
                f"UPDATE items SET {sets}, updated_at = MAX(?, COALESCE(updated_at, 0) + 0.001) WHERE id = ?",
                [*fields.values(), time.time(), item_id],
            )

    def set_scale(self, item_id: str, *, scale_ppi: float | None = None, scale_unit: str | None = None,
                  scale_source: str | None = None) -> None:
        fields = {}
        if scale_ppi is not None:
            fields["scale_ppi"] = float(scale_ppi)
        if scale_unit is not None:
            fields["scale_unit"] = scale_unit
        if scale_source is not None:
            fields["scale_source"] = scale_source
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(
                f"UPDATE items SET {sets}, updated_at = MAX(?, COALESCE(updated_at, 0) + 0.001) WHERE id = ?",
                [*fields.values(), time.time(), item_id],
            )

    def set_book_size(self, item_id: str, width_mm: float, height_mm: float, source: str = "detected") -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE items SET book_width_mm = ?, book_height_mm = ?, book_size_source = ?, updated_at = ? WHERE id = ?",
                (float(width_mm), float(height_mm), source, time.time(), item_id),
            )

    def set_metadata_suggestion(self, item_id: str, suggestion_json: str) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE items SET metadata_suggestion = ?, updated_at = ? WHERE id = ?",
                (suggestion_json, time.time(), item_id),
            )

    def set_pending_online(self, item_id: str, pending_json: str) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE items SET pending_online = ?, updated_at = ? WHERE id = ?",
                (pending_json, time.time(), item_id),
            )

    def items_with_pending_online(self) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count FROM items i "
                "WHERE (i.pending_online != '[]' AND i.pending_online != '') OR i.repub_state = 'local_queued' "
                "ORDER BY i.updated_at"
            ).fetchall()
        return [dict(r) for r in rows]

    def set_book_rotations(self, item_id: str, **rots: int | None) -> None:
        fields = {k: v for k, v in rots.items() if k in ("rot_left", "rot_right", "rot_insert")}
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(
                f"UPDATE items SET {sets}, updated_at = MAX(?, COALESCE(updated_at, 0) + 0.001) WHERE id = ?",
                [*fields.values(), time.time(), item_id],
            )

    def set_laser_crops(self, item_id: str, laser_crops_json: str) -> None:
        with self.conn() as c:
            c.execute("UPDATE items SET laser_crops = ?, updated_at = ? WHERE id = ?",
                      (laser_crops_json, time.time(), item_id))

    # leaves
    def next_leaf_number(self, item_id: str) -> int:
        with self.conn() as c:
            row = c.execute("SELECT COALESCE(MAX(leaf_number) + 1, 0) AS n FROM leaves WHERE item_id = ?", (item_id,)).fetchone()
        return row["n"]

    def add_leaf(self, item_id: str, **fields) -> dict:
        row = {"item_id": item_id, "captured_at": time.time(), **fields}
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.conn() as c:
            c.execute(f"INSERT INTO leaves ({cols}) VALUES ({marks})", list(row.values()))
            c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (time.time(), item_id))  # leaf count changed
        return self.get_leaf(item_id, fields["leaf_number"])

    def get_leaf(self, item_id: str, leaf_number: int) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM leaves WHERE item_id = ? AND leaf_number = ?", (item_id, leaf_number)).fetchone()
        return dict(row) if row else None

    def list_leaves(self, item_id: str) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM leaves WHERE item_id = ? ORDER BY leaf_number", (item_id,)).fetchall()
        return [dict(r) for r in rows]

    def list_leaf_timestamps(self, item_id: str | None = None) -> dict[str, list[float]]:
        """Return ordered captured_at timestamps keyed by item_id."""
        with self.conn() as c:
            if item_id:
                rows = c.execute(
                    "SELECT item_id, captured_at FROM leaves WHERE item_id = ? ORDER BY captured_at", (item_id,)
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT item_id, captured_at FROM leaves ORDER BY item_id, captured_at"
                ).fetchall()
        out: dict[str, list[float]] = {}
        for r in rows:
            out.setdefault(r["item_id"], []).append(float(r["captured_at"]))
        return out

    def update_leaf(self, item_id: str, leaf_number: int, **fields) -> dict:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE leaves SET {sets} WHERE item_id = ? AND leaf_number = ?",
                      [*fields.values(), item_id, leaf_number])
        return self.get_leaf(item_id, leaf_number)

    def bulk_update_printed_pages(self, item_id: str, updates: list[tuple[int, int | None]]) -> int:
        """Update printed_page across many leaves of an item in one transaction."""
        if not updates:
            return 0
        with self.conn() as c:
            c.executemany(
                "UPDATE leaves SET printed_page = ? WHERE item_id = ? AND leaf_number = ?",
                [(int(pg) if pg is not None else None, item_id, int(ln)) for ln, pg in updates],
            )
        return len(updates)

    def bulk_update_leaf_fields(self, item_id: str, updates: list[tuple[int, dict]]) -> int:
        """Apply heterogeneous column updates across leaves in a single SQLite transaction."""
        if not updates:
            return 0
        with self.conn() as c:
            for ln, fields in updates:
                if not fields:
                    continue
                sets = ", ".join(f"{k} = ?" for k in fields)
                c.execute(
                    f"UPDATE leaves SET {sets} WHERE item_id = ? AND leaf_number = ?",
                    [*fields.values(), item_id, int(ln)],
                )
        return len(updates)

    def delete_leaves_and_renumber(self, item_id: str, remove_numbers: list[int]) -> list[tuple[int, int]]:
        """Delete the specified leaves and renumber remaining leaves contiguously 0..N-1.
        Returns a list of (old_leaf_number, new_leaf_number) pairs for the surviving leaves."""
        if not remove_numbers:
            return []
        marks = ", ".join("?" for _ in remove_numbers)
        with self.conn() as c:
            c.execute(f"DELETE FROM leaves WHERE item_id = ? AND leaf_number IN ({marks})",
                      [item_id, *remove_numbers])
            rows = c.execute("SELECT id, leaf_number FROM leaves WHERE item_id = ? ORDER BY leaf_number",
                             (item_id,)).fetchall()
            mapping = [(row["leaf_number"], idx, row["id"]) for idx, row in enumerate(rows)]
            for _, idx, row_id in mapping:
                c.execute("UPDATE leaves SET leaf_number = ? WHERE id = ?", (-1 - idx, row_id))
            for _, idx, row_id in mapping:
                c.execute("UPDATE leaves SET leaf_number = ?, orig_file_name = ? WHERE id = ?",
                          (idx, f"{idx:04d}.jpg", row_id))
            c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (time.time(), item_id))
        return [(old, new) for old, new, _ in mapping]

    def delete_leaves_from(self, item_id: str, start_number: int) -> None:
        """Delete leaves with leaf_number >= start_number (O(1) undo for forward capture)."""
        with self.conn() as c:
            c.execute("DELETE FROM leaves WHERE item_id = ? AND leaf_number >= ?", (item_id, start_number))
            c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (time.time(), item_id))

    def shift_leaves_from(self, item_id: str, start_number: int, delta: int) -> list[tuple[int, int]]:
        """Shift leaf_number >= start_number upward by `delta` cleanly; returns (old, new) sorted descending."""
        if delta <= 0:
            return []
        with self.conn() as c:
            rows = c.execute(
                "SELECT id, leaf_number FROM leaves WHERE item_id = ? AND leaf_number >= ? ORDER BY leaf_number DESC",
                (item_id, start_number),
            ).fetchall()
            if not rows:
                return []
            mapping = [(row["leaf_number"], row["leaf_number"] + delta, row["id"]) for row in rows]
            for _, new_n, row_id in mapping:
                c.execute("UPDATE leaves SET leaf_number = ? WHERE id = ?", (-1 - new_n, row_id))
            for _, new_n, row_id in mapping:
                c.execute("UPDATE leaves SET leaf_number = ?, orig_file_name = ? WHERE id = ?",
                          (new_n, f"{new_n:04d}.jpg", row_id))
            c.execute("UPDATE items SET updated_at = ? WHERE id = ?", (time.time(), item_id))
        return [(old, new) for old, new, _ in mapping]

    def restore_book_snapshot(self, item_id: str, item_fields: dict, leaves_rows: list[dict]) -> None:
        """Atomically restore item metadata/state and exact leaves table rows from an undo snapshot."""
        allowed_item_cols = {
            "state", "title", "creator", "language", "collection_set", "page_progression",
            "publisher", "date", "volume", "isbn", "operator", "ppi", "notes", "scan_mode",
            "rot_left", "rot_right", "rot_insert", "scale_ppi", "scale_unit", "scale_source",
            "book_width_mm", "book_height_mm", "book_size_source", "corrected_leaves", "metadata_suggestion", "pending_online", "laser_crops",
            "rights_status", "rights_noindex", "rights_printdisabled", "rights_note", "license_url", "rights_statement", "rights_decided_by", "rights_decided_at",
        }
        clean_item = {k: v for k, v in item_fields.items() if k in allowed_item_cols}
        clean_item["updated_at"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in clean_item)
        with self.conn() as c:
            c.execute(f"UPDATE items SET {sets} WHERE id = ?", [*clean_item.values(), item_id])
            c.execute("DELETE FROM leaves WHERE item_id = ?", (item_id,))
            for r in leaves_rows:
                row = {k: v for k, v in r.items() if k != "id"}
                row["item_id"] = item_id
                cols = ", ".join(row)
                marks = ", ".join("?" for _ in row)
                c.execute(f"INSERT INTO leaves ({cols}) VALUES ({marks})", list(row.values()))

    # status history
    def add_event(self, item_id: str, event: str, ts: float | None = None, operator: str = "") -> float:
        ts = ts or time.time()
        with self.conn() as c:
            c.execute("INSERT INTO status_history (item_id, ts, event, operator) VALUES (?, ?, ?, ?)",
                      (item_id, ts, event, operator))
        return ts

    def events_since(self, after_id: int, limit: int = 2000) -> list[dict]:
        """Status events newer than a sync cursor, with the book's identifier."""
        with self.conn() as c:
            rows = c.execute("SELECT h.id AS local_id, i.identifier, h.ts, h.event, h.operator FROM status_history h "
                             "JOIN items i ON i.id = h.item_id WHERE h.id > ? ORDER BY h.id LIMIT ?", (after_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def rename_events(self, limit: int = 500) -> list[dict]:
        """All recorded identifier_renamed transitions for active items, in chronological order."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.id AS item_uuid, i.identifier AS current_identifier, h.ts, h.event "
                "FROM status_history h JOIN items i ON i.id = h.item_id "
                "WHERE h.event LIKE 'identifier_renamed (% -> %)' "
                "ORDER BY h.ts ASC, h.id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        out = []
        for r in rows:
            ev = str(r["event"] or "")
            if not (ev.startswith("identifier_renamed (") and " -> " in ev and ev.endswith(")")):
                continue
            inner = ev[len("identifier_renamed ("):-1]
            old_ident, new_ident = [part.strip() for part in inner.split(" -> ", 1)]
            if old_ident and new_ident and old_ident != new_ident:
                out.append({
                    "item_uuid": str(r["item_uuid"] or ""),
                    "old_identifier": old_ident,
                    "new_identifier": new_ident,
                    "current_identifier": str(r["current_identifier"] or ""),
                    "ts": float(r["ts"] or 0),
                })
        return out

    def items_updated_since(self, after: float, limit: int = 500) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count FROM items i "
                "WHERE i.updated_at > ? ORDER BY i.updated_at LIMIT ?", (after, limit)
            ).fetchall()
        return [dict(r) for r in rows]

    def items_sok_dirty(self, limit: int = 200) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count, "
                "(SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id AND l.page_type != 'Color Card') AS page_count FROM items i "
                "WHERE i.sok_dirty = 1 ORDER BY i.updated_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_sok_dirty(self, item_id: str, dirty: bool = True) -> None:
        with self.conn() as c:
            c.execute("UPDATE items SET sok_dirty = ? WHERE id = ?", (1 if dirty else 0, item_id))

    def set_sok_sync(self, item_id: str, **fields) -> None:
        allowed = {"sok_book_id", "sok_project_id", "sok_synced_pages", "sok_synced_identifier",
                   "sok_synced_at", "sok_repub_pushed", "sok_ia_pushed", "sok_synced_stage",
                   "sok_manual_id", "sok_dirty", "sok_last_error"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        sets = ", ".join(f"{k} = ?" for k in clean)
        with self.conn() as c:
            c.execute(f"UPDATE items SET {sets} WHERE id = ?", [*clean.values(), item_id])

    def update_operator_sok(self, op_id: int, **fields) -> None:
        allowed = {"sok_user_id", "sok_staff_id", "sok_centre_id", "sok_centre_name",
                   "sok_token", "sok_station_id", "sok_station_name"}
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        sets = ", ".join(f"{k} = ?" for k in clean)
        with self.conn() as c:
            c.execute(f"UPDATE operators SET {sets} WHERE id = ?", [*clean.values(), op_id])

    def events(self, item_id: str) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT ts, event, operator FROM status_history WHERE item_id = ? ORDER BY id", (item_id,)).fetchall()
        return [dict(r) for r in rows]

    # agents
    def count_operators(self, role: str | None = None, active_only: bool = False) -> int:
        sql, args = "SELECT COUNT(*) AS n FROM operators WHERE 1=1", []
        if role:
            sql += " AND role = ?"; args.append(role)
        if active_only:
            sql += " AND active = 1"
        with self.conn() as c:
            return c.execute(sql, args).fetchone()["n"]

    def create_operator(self, *, username: str, name: str, role: str, password_hash: str,
                        source: str = "local", active: bool = True) -> dict:
        with self.conn() as c:
            cur = c.execute("INSERT INTO operators (username, name, role, password_hash, active, created_at, source) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)", (username, name, role, password_hash, 1 if active else 0, time.time(), source))
            op_id = cur.lastrowid
        return self.get_operator(op_id)

    def get_operator(self, op_id: int) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM operators WHERE id = ?", (op_id,)).fetchone()
        return dict(row) if row else None

    def get_operator_by_username(self, username: str) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM operators WHERE username = ?", (username,)).fetchone()
        return dict(row) if row else None

    def list_operators(self) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM operators ORDER BY active DESC, name").fetchall()
        return [dict(r) for r in rows]

    def update_operator(self, op_id: int, **fields) -> dict:
        allowed = {"name", "role", "active", "password_hash", "last_login", "source"}
        if set(fields) - allowed:
            raise ValueError(f"Not an agent field: {', '.join(sorted(set(fields) - allowed))}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE operators SET {sets} WHERE id = ?", [*fields.values(), op_id])
        return self.get_operator(op_id)

    # sessions
    def create_session(self, token_hash: str, operator_id: int, hours: float) -> None:
        now = time.time()
        with self.conn() as c:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            c.execute("INSERT INTO sessions (token_hash, operator_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                      (token_hash, operator_id, now, now + hours * 3600))

    def session_operator(self, token_hash: str) -> dict | None:
        """The active agent for a live session, or None."""
        with self.conn() as c:
            row = c.execute("SELECT o.* FROM sessions s JOIN operators o ON o.id = s.operator_id "
                            "WHERE s.token_hash = ? AND s.expires_at > ? AND o.active = 1",
                            (token_hash, time.time())).fetchone()
        return dict(row) if row else None

    def delete_session(self, token_hash: str) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def delete_operator_sessions(self, operator_id: int, keep: str | None = None) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM sessions WHERE operator_id = ? AND token_hash != ?", (operator_id, keep or ""))

    # archive sync & verified cleanup audit logs
    def set_archive_sync(self, item_id: str, **fields) -> None:
        allowed = {
            "archive_sync_state", "archive_files_json", "archive_verified_at",
            "archive_backups_count", "archive_last_error", "raw_pruned_at", "local_pruned_at",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return
        sets = ", ".join(f"{k} = ?" for k in clean)
        with self.conn() as c:
            c.execute(f"UPDATE items SET {sets} WHERE id = ?", [*clean.values(), item_id])

    def add_archive_log(self, *, item_id: str = "", identifier: str = "", action: str,
                        status: str = "ok", filename: str = "", bytes_count: int = 0,
                        detail: dict | str | None = None) -> int:
        import json
        payload = detail if isinstance(detail, str) else json.dumps(detail or {})
        with self.conn() as c:
            cur = c.execute(
                "INSERT INTO archive_sync_log (item_id, identifier, ts, action, status, filename, bytes, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id or "", identifier or "", time.time(), action, status,
                 filename or "", int(bytes_count or 0), payload),
            )
            return cur.lastrowid

    def list_archive_logs(self, item_id: str = "", identifier: str = "", limit: int = 100) -> list[dict]:
        import json
        lim = max(1, min(int(limit or 100), 500))
        sql = "SELECT * FROM archive_sync_log WHERE 1=1"
        args: list = []
        if item_id:
            sql += " AND item_id = ?"
            args.append(item_id)
        if identifier:
            sql += " AND identifier = ?"
            args.append(identifier)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(lim)
        with self.conn() as c:
            rows = [dict(r) for r in c.execute(sql, args).fetchall()]
        for r in rows:
            try:
                r["detail"] = json.loads(r.get("detail") or "{}")
            except ValueError:
                r["detail"] = {}
        return rows

    def items_archive_pending(self) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM items WHERE state IN ('packaging_completed', 'upload_queued', 'uploaded') "
                "AND (local_pruned_at IS NULL) "
                "AND archive_sync_state IN ('', 'pending', 'syncing', 'error', 'paused_maintenance') "
                "ORDER BY updated_at ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def items_archive_unpruned(self) -> list[dict]:
        """Verified Portal-synced items whose local files still need automatic cleanup."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM items WHERE state IN ('packaging_completed', 'upload_queued', 'uploaded') "
                "AND (local_pruned_at IS NULL) "
                "AND archive_sync_state = 'verified' "
                "ORDER BY updated_at ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def items_archive_recheck(self) -> list[dict]:
        """Already-synced items still present locally so manual/Portal sync can re-verify and repair missing server copies."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM items WHERE state IN ('packaging_completed', 'upload_queued', 'uploaded') "
                "AND (local_pruned_at IS NULL) "
                "AND archive_sync_state IN ('verified', 'synced_unverified') "
                "ORDER BY updated_at ASC"
            ).fetchall()
        return [dict(r) for r in rows]
