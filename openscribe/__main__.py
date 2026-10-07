"""Start the station, or recover access to it.

    python -m openscribe                          start on http://127.0.0.1:8000
    python -m openscribe add-admin USERNAME       add an admin (asks for name and password)
    python -m openscribe reset-password USERNAME  set a new password and reactivate the agent

The two recovery commands need shell access to the station, so a forgotten admin
password never locks a station out. They use the same data folder as the app
(OPENSCRIBE_DATA, default ./data). OPENSCRIBE_HOST and OPENSCRIBE_PORT change where the
app listens (Docker sets the host to 0.0.0.0).
"""
from __future__ import annotations

import getpass
import os
import sys


def _ask_password() -> str:
    first = getpass.getpass("New password (at least 8 characters): ")
    if first != getpass.getpass("Repeat it: "):
        sys.exit("The passwords do not match.")
    return first


def main(argv: list[str]) -> None:
    if not argv:
        import uvicorn
        from .app import create_app
        uvicorn.run(create_app(), host=os.environ.get("OPENSCRIBE_HOST", "127.0.0.1"),
                    port=int(os.environ.get("OPENSCRIBE_PORT", "8000")))
        return

    from . import auth
    from .config import load_settings
    from .store import Store

    command, rest = argv[0], argv[1:]
    if command not in ("add-admin", "reset-password") or len(rest) != 1:
        sys.exit(__doc__)
    settings = load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(settings.data_dir / "station.db")
    try:
        username = auth.check_username(rest[0])
        if command == "add-admin":
            if store.get_operator_by_username(username):
                sys.exit(f"{username} already exists; use reset-password.")
            name = input("Name: ").strip() or username
            password = _ask_password()
            auth.check_password_rules(password)
            store.create_operator(username=username, name=name, role="admin", password_hash=auth.hash_password(password))
            print(f"Admin {username} added to {settings.data_dir / 'station.db'}.")
        else:
            op = store.get_operator_by_username(username)
            if not op:
                sys.exit(f"No agent {username} on this station.")
            password = _ask_password()
            auth.check_password_rules(password)
            store.update_operator(op["id"], password_hash=auth.hash_password(password), active=1)
            store.delete_operator_sessions(op["id"])
            print(f"Password for {username} reset; the agent is active and signed out everywhere.")
    except auth.AuthError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main(sys.argv[1:])
