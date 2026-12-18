"""Built-in mobile phone camera backend driven through OpenScribe's /camera page.

A phone (iPhone or Android) opens ``/camera?id=<channel>&token=<camera_token>`` in its
browser, activates the rear camera, and waits on a long-poll endpoint. When OpenScribe
captures (Test shot, Shoot spread, Shoot insert, or Retake), the hub wakes the phone,
which takes the highest-resolution frame available and POSTs the JPEG back.
"""
from __future__ import annotations

import threading
import time
import uuid

from .base import Camera, CameraError, Shot

ONLINE_WITHIN = 35.0


class MobileCameraHub:
    """Thread-safe coordinator between camera capture calls and connected phone browsers."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._channels: dict[str, dict] = {}
        self._pending: dict[str, list[str]] = {}
        self._requests: dict[str, dict] = {}

    def register_poll(self, channel: str, label: str = "", timeout: float = 25.0) -> str | None:
        """Keep a phone connection open until a capture is triggered or ``timeout`` elapses."""
        deadline = time.monotonic() + timeout
        with self._cond:
            self._channels[channel] = {"last_seen": time.time(), "label": label or "Phone browser", "polling": True}
            try:
                while True:
                    self._channels[channel]["last_seen"] = time.time()
                    queue = self._pending.get(channel)
                    if queue:
                        return queue.pop(0)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    self._cond.wait(timeout=remaining)
            finally:
                if channel in self._channels:
                    self._channels[channel]["polling"] = False
                    self._channels[channel]["last_seen"] = time.time()

    def submit_shot(self, channel: str, capture_id: str, jpeg: bytes) -> None:
        """Deliver a captured JPEG from a phone browser to the waiting capture call."""
        if not jpeg or len(jpeg) < 4:
            raise CameraError("Empty image uploaded from mobile camera")
        with self._cond:
            req = self._requests.get(capture_id)
            if not req or req["channel"] != channel:
                raise CameraError("Capture request expired or unknown")
            req["jpeg"] = jpeg
            req["done"] = True
            self._channels[channel] = {"last_seen": time.time(),
                                       "label": self._channels.get(channel, {}).get("label", "Phone browser"),
                                       "polling": self._channels.get(channel, {}).get("polling", False)}
            self._cond.notify_all()

    def is_online(self, channel: str) -> tuple[bool, str]:
        with self._cond:
            info = self._channels.get(channel)
            if not info:
                return False, "Open /camera on phone"
            online = bool(info.get("polling")) or (time.time() - info["last_seen"] < ONLINE_WITHIN)
            return online, info.get("label", "Phone browser") if online else "Phone disconnected"

    def connected_channels(self) -> list[dict]:
        now = time.time()
        with self._cond:
            return [
                {"channel": ch, "label": info.get("label", "Phone browser")}
                for ch, info in sorted(self._channels.items())
                if info.get("polling") or (now - info["last_seen"] < ONLINE_WITHIN)
            ]

    def trigger(self, channel: str, timeout: float = 20.0) -> bytes:
        """Ask the phone on ``channel`` to snap a photo and wait for the JPEG bytes."""
        online, detail = self.is_online(channel)
        if not online:
            raise CameraError(f"Mobile camera '{channel}' is not connected ({detail})")
        capture_id = uuid.uuid4().hex
        deadline = time.monotonic() + timeout
        with self._cond:
            self._requests[capture_id] = {"channel": channel, "done": False, "jpeg": None}
            self._pending.setdefault(channel, []).append(capture_id)
            self._cond.notify_all()
            try:
                while not self._requests[capture_id]["done"]:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CameraError(f"Mobile camera '{channel}' timed out waiting for photo")
                    self._cond.wait(timeout=remaining)
                return self._requests[capture_id]["jpeg"]
            finally:
                self._requests.pop(capture_id, None)
                queue = self._pending.get(channel)
                if queue and capture_id in queue:
                    queue.remove(capture_id)


class MobileCamera(Camera):
    """Camera driver backed by a phone browser connected to ``/camera``."""

    def __init__(self, role: str, channel: str, hub: MobileCameraHub):
        super().__init__(role)
        self.channel = (channel or role).strip()
        self.hub = hub

    def status(self) -> dict:
        online, detail = self.hub.is_online(self.channel)
        return {
            "role": self.role,
            "model": detail if online else "",
            "port": self.channel,
            "ok": online,
            "detail": f"Mobile ({self.channel})" if online else detail,
        }

    def capture(self, scene: str | None = None) -> Shot:
        start = time.perf_counter()
        jpeg = self.hub.trigger(self.channel)
        elapsed = time.perf_counter() - start
        return Shot(self.role, jpeg, elapsed, f"{self.role}-{int(start)}.JPG")
