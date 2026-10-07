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
LEAF_MIGRATIONS = {"captured_by": "TEXT NOT NULL DEFAULT ''"}
OPERATOR_MIGRATIONS = {"source": "TEXT NOT NULL DEFAULT 'local'"}  # local, or portal (synced)
EVENT_MIGRATIONS = {"operator": "TEXT NOT NULL DEFAULT ''"}
BOOK_FIELDS = ("title", "creator", "language", "collection_set", "page_progression", "operator",
               "ppi", "publisher", "date", "volume", "isbn", "notes")


class Store:
    def __init__(self, db_path: Path):
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        with self.conn() as c:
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

    def update_leaf(self, item_id: str, leaf_number: int, **fields) -> dict:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self.conn() as c:
            c.execute(f"UPDATE leaves SET {sets} WHERE item_id = ? AND leaf_number = ?",
                      [*fields.values(), item_id, leaf_number])
        return self.get_leaf(item_id, leaf_number)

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

    def items_updated_since(self, after: float, limit: int = 500) -> list[dict]:
        with self.conn() as c:
            rows = c.execute("SELECT i.*, (SELECT COUNT(*) FROM leaves l WHERE l.item_id = i.id) AS leaf_count FROM items i "
                             "WHERE i.updated_at > ? ORDER BY i.updated_at LIMIT ?", (after, limit)).fetchall()
        return [dict(r) for r in rows]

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
