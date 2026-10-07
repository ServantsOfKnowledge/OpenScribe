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
    publisher TEXT NOT NULL DEFAULT '',
    date TEXT NOT NULL DEFAULT '',
    volume TEXT NOT NULL DEFAULT '',
    isbn TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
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
    UNIQUE (item_id, leaf_number)
);
CREATE TABLE IF NOT EXISTS status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL REFERENCES items(id),
    ts REAL NOT NULL,
    event TEXT NOT NULL
);
"""

# Columns added after the first release; existing station databases get them on start-up.
ITEM_MIGRATIONS = {
    "ppi": "INTEGER NOT NULL DEFAULT 360",
    "publisher": "TEXT NOT NULL DEFAULT ''",
    "date": "TEXT NOT NULL DEFAULT ''",
    "volume": "TEXT NOT NULL DEFAULT ''",
    "isbn": "TEXT NOT NULL DEFAULT ''",
    "notes": "TEXT NOT NULL DEFAULT ''",
}
BOOK_FIELDS = ("title", "creator", "language", "collection_set", "page_progression", "operator",
               "ppi", "publisher", "date", "volume", "isbn", "notes")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        with self.conn() as c:
            c.executescript(SCHEMA)
            have = {row["name"] for row in c.execute("PRAGMA table_info(items)")}
            for column, decl in ITEM_MIGRATIONS.items():
                if column not in have:
                    c.execute(f"ALTER TABLE items ADD COLUMN {column} {decl}")

    @contextmanager
    def conn(self):
        with self._lock:
            c = sqlite3.connect(self.db_path)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys=ON")
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()

    # items
    def create_item(self, **fields) -> dict:
        now = time.time()
        row = {"id": str(uuid.uuid4()), "created_at": now, "updated_at": now, **fields}
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self.conn() as c:
            c.execute(f"INSERT INTO items ({cols}) VALUES ({marks})", list(row.values()))
        return self.get_item(fields["identifier"])

    def get_item(self, identifier: str) -> dict | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count "
                "FROM items i WHERE identifier = ?", (identifier,)).fetchone()
        return dict(row) if row else None

    def list_items(self) -> list[dict]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count "
                "FROM items i ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def update_item(self, item_id: str, **fields) -> None:
        bad = set(fields) - set(BOOK_FIELDS)
        if bad:
            raise ValueError(f"Not a book field: {', '.join(sorted(bad))}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE items SET {sets}, updated_at = ? WHERE id = ?", [*fields.values(), time.time(), item_id])

    def set_state(self, item_id: str, state: str) -> None:
        with self.conn() as c:
            c.execute("UPDATE items SET state = ?, updated_at = ? WHERE id = ?", (state, time.time(), item_id))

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
        return self.get_leaf(item_id, fields["leaf_number"])

    def get_leaf(self, item_id: str, leaf_number: int) -> dict | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM leaves WHERE item_id = ? AND leaf_number = ?", (item_id, leaf_number)).fetchone()
        return dict(row) if row else None

    def list_leaves(self, item_id: str) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM leaves WHERE item_id = ? ORDER BY leaf_number", (item_id,)).fetchall()
        return [dict(r) for r in rows]

    def update_leaf(self, item_id: str, leaf_number: int, **fields) -> dict:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE leaves SET {sets} WHERE item_id = ? AND leaf_number = ?",
                      [*fields.values(), item_id, leaf_number])
        return self.get_leaf(item_id, leaf_number)

    # status history
    def add_event(self, item_id: str, event: str, ts: float | None = None) -> float:
        ts = ts or time.time()
        with self.conn() as c:
            c.execute("INSERT INTO status_history (item_id, ts, event) VALUES (?, ?, ?)", (item_id, ts, event))
        return ts

    def events(self, item_id: str) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT ts, event FROM status_history WHERE item_id = ? ORDER BY id", (item_id,)).fetchall()
        return [dict(r) for r in rows]
