"""Hand-off to Repub.

The POC only copies the finished package to an outbox folder. The real client comes
next, built on the Repub repository (github.com/ServantsOfKnowledge/repub): its web
app has REST APIs and a client that submits jobs. Replace OutboxClient with a client
that implements the same two methods.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Protocol


class RepubClient(Protocol):
    def submit(self, identifier: str, package_dir: Path) -> dict:
        """Send the package and return {"submitted": bool, "detail": str}."""

    def status(self, identifier: str) -> dict:
        """Return Repub's view of the item, for example {"repub_state": 12}."""


class OutboxClient:
    def __init__(self, outbox: Path):
        self.outbox = outbox

    def submit(self, identifier: str, package_dir: Path) -> dict:
        target = self.outbox / identifier
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(package_dir, target)
        return {"submitted": False, "detail": f"Copied to {target}. Repub client not connected yet."}

    def status(self, identifier: str) -> dict:
        return {"repub_state": None, "detail": "Repub client not connected yet."}
