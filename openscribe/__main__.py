"""python -m openscribe  ->  start the station on http://127.0.0.1:8000

OPENSCRIBE_HOST and OPENSCRIBE_PORT change where it listens (Docker sets the host to 0.0.0.0).
"""
import os

import uvicorn

from .app import create_app

if __name__ == "__main__":
    uvicorn.run(create_app(), host=os.environ.get("OPENSCRIBE_HOST", "127.0.0.1"),
                port=int(os.environ.get("OPENSCRIBE_PORT", "8000")))
