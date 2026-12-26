"""PyInstaller desktop entry point for SOK OpenScribe."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from openscribe.__main__ import main
from openscribe.config import default_user_data_dir


def _load_user_env() -> None:
    if os.environ.get("OPENSCRIBE_ENV_FILE"):
        env_path = Path(os.environ["OPENSCRIBE_ENV_FILE"])
    else:
        env_path = default_user_data_dir().parent / "openscribe.env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, val = raw.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip())


if __name__ == "__main__":
    _load_user_env()
    main(sys.argv[1:])
