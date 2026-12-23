"""Scan-agent accounts for one station.

Each station keeps its own agents in its database. Two roles:
  admin  manages the station: Station settings, cameras, agents; can also scan.
  agent  scans: creates books, shoots, reviews, packages and sends to Repub.

Passwords are stored as PBKDF2-SHA256 hashes (standard library, no extra dependency).
Sessions are random tokens kept in an HttpOnly cookie; only a SHA-256 of the token is
stored, so a copy of the database does not let anyone log in.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time

ROLES = ("admin", "agent")
PBKDF2_ITERATIONS = 200_000
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{1,99}$")
COOKIE = "openscribe_session"
LOCK_AFTER = 5          # failed logins for one username ...
LOCK_WINDOW = 300.0     # ... within this many seconds ...
LOCK_FOR = 60.0         # ... lock that username for this long


class AuthError(Exception):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(check.hex(), digest)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


def check_password_rules(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise AuthError(f"Password needs at least {MIN_PASSWORD} characters", 422)


def check_username(username: str) -> str:
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise AuthError("Username needs 2 to 100 letters, digits, dots, dashes, underscores, @ or +", 422)
    return username


class LoginThrottle:
    """Slow down password guessing: lock a username after repeated failures."""

    def __init__(self):
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}
        self._lock = threading.Lock()

    def check(self, username: str) -> None:
        with self._lock:
            until = self._locked.get(username, 0)
            if until > time.monotonic():
                raise AuthError(f"Too many failed logins. Try again in {int(until - time.monotonic()) + 1} s.", 429)

    def failed(self, username: str) -> None:
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._fails.get(username, []) if now - t < LOCK_WINDOW] + [now]
            self._fails[username] = recent
            if len(recent) >= LOCK_AFTER:
                self._locked[username] = now + LOCK_FOR
                self._fails[username] = []

    def succeeded(self, username: str) -> None:
        with self._lock:
            self._fails.pop(username, None)
            self._locked.pop(username, None)


def public(op: dict | None) -> dict | None:
    """An agent record without the password hash or upstream tokens."""
    if not op:
        return None
    fields = ("id", "username", "name", "role", "source", "active", "created_at", "last_login",
              "sok_user_id", "sok_staff_id", "sok_centre_id", "sok_centre_name",
              "sok_station_id", "sok_station_name")
    return {k: op[k] for k in fields if k in op}
