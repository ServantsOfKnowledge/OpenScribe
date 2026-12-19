"""Lightweight desktop system-tray applet for SOK OpenScribe stations.

Shows live station / portal status, opens the station or portal in a standalone window,
and starts/stops Docker containers when a docker-compose.yml is present.

Optional dependencies on the desktop host:
  Ubuntu: sudo apt install -y python3-gi gir1.2-ayatanaappindicator3-0.1
          pip install pystray pillow pywebview
  macOS : pip install pystray pillow pyobjc-framework-Cocoa pywebview
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


def fetch_station_status(url: str, timeout: float = 2.5) -> dict:
    """Query ``/api/auth/status`` on a local or Docker OpenScribe station without auth."""
    target = url.rstrip("/") + "/api/auth/status"
    try:
        ctx = None
        if target.startswith("https://127.0.0.1") or target.startswith("https://localhost"):
            ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(target, timeout=timeout, context=ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        st = data.get("station") or {}
        pt = data.get("portal") or {}
        return {
            "online": True,
            "scanner": str(st.get("scanner") or "OpenScribe"),
            "center": str(st.get("scanning_center") or ""),
            "portal_enrolled": bool(pt.get("enrolled")),
            "portal_url": str(pt.get("url") or ""),
            "portal_online": bool(pt.get("online")),
        }
    except Exception as exc:
        return {"online": False, "error": str(exc), "scanner": "OpenScribe",
                "center": "", "portal_enrolled": False, "portal_url": "", "portal_online": False}


def format_status_line(st: dict) -> str:
    """Render a concise 1-line status label for the tray menu."""
    if not st.get("online"):
        return "Status: Station offline"
    parts = [f"Online · {st.get('scanner') or 'OpenScribe'}"]
    if st.get("portal_enrolled"):
        parts.append("Portal ok" if st.get("portal_online") else "Portal offline")
    return " · ".join(parts)


def make_tray_icon(online: bool = True, size: int = 64):
    """Draw a clean monochrome SOK badge with an online/offline indicator dot."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = max(2, size // 16)
    d.ellipse([pad, pad, size - pad, size - pad], fill=(23, 23, 23, 255), outline=(255, 255, 255, 220), width=max(1, size // 32))
    # Stylized open-book spine pages in warm archival white
    mx = size // 2
    by0, by1 = int(size * 0.28), int(size * 0.72)
    bx0, bx1 = int(size * 0.22), int(size * 0.78)
    d.polygon([(bx0, by0 + 2), (mx - 1, by0), (mx - 1, by1), (bx0, by1 - 2)], fill=(250, 248, 240, 255))
    d.polygon([(mx + 1, by0), (bx1, by0 + 2), (bx1, by1 - 2), (mx + 1, by1)], fill=(235, 232, 222, 255))
    dot_r = max(4, size // 8)
    dot_col = (47, 160, 110, 255) if online else (205, 65, 55, 255)
    d.ellipse([size - dot_r * 2 - 2, size - dot_r * 2 - 2, size - 2, size - 2], fill=dot_col, outline=(255, 255, 255, 255), width=max(1, size // 32))
    return im


def _compose_files(repo_dir: Path) -> list[str]:
    files = ["-f", "docker-compose.yml"]
    usb = repo_dir / "docker-compose.usb.yml"
    if sys.platform.startswith("linux") and Path("/dev/bus/usb").is_dir() and usb.exists():
        files.extend(["-f", "docker-compose.usb.yml"])
    return files


def _compose_cmd(repo_dir: Path, *args: str) -> None:
    subprocess.Popen(["docker", "compose", *_compose_files(repo_dir), *args], cwd=str(repo_dir))


def detect_camera_summary(repo_dir: Path | None = None) -> str:
    """Detect attached USB DSLRs natively or inside the running Docker station."""
    import re
    cmd = ["gphoto2", "--auto-detect"]
    cwd = None
    if repo_dir and (repo_dir / "docker-compose.yml").exists() and os.path.exists("/.dockerenv") is False:
        try:
            chk = subprocess.run(
                ["docker", "compose", *_compose_files(repo_dir), "ps", "-q", "openscribe"],
                cwd=str(repo_dir), capture_output=True, text=True, timeout=3,
            )
            if chk.returncode == 0 and chk.stdout.strip():
                cmd = ["docker", "compose", *_compose_files(repo_dir), "exec", "-T", "openscribe", "gphoto2", "--auto-detect"]
                cwd = str(repo_dir)
        except Exception:
            pass
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=8)
        found = [
            line.strip() for line in (out.stdout or "").splitlines()[2:]
            if re.search(r"usb:\d+,\d+", line)
        ]
        return f"Cameras: {len(found)} USB detected" if found else "Cameras: none detected"
    except Exception:
        return "Cameras: check UI"


def run_tray(url: str = "http://127.0.0.1:8001", *, portal_url: str = "") -> None:
    """Launch the persistent desktop system-tray applet."""
    try:
        import pystray
    except ImportError:
        sys.exit(
            "pystray is required for the desktop tray applet.\n"
            "Install on Ubuntu: sudo apt install -y python3-gi gir1.2-ayatanaappindicator3-0.1 && pip install pystray pillow\n"
            "Install on macOS : pip install pystray pillow pyobjc-framework-Cocoa"
        )

    from .__main__ import launch_client_window

    repo_dir = Path(__file__).resolve().parent.parent
    has_docker = (repo_dir / "docker-compose.yml").exists()
    state = {"status": fetch_station_status(url), "cam": "Cameras: click Detect", "stop": threading.Event()}

    def _refresh_now(icon=None, with_cams: bool = False):
        st = fetch_station_status(url)
        changed = st.get("online") != state["status"].get("online") or st.get("portal_online") != state["status"].get("portal_online")
        state["status"] = st
        if with_cams:
            state["cam"] = detect_camera_summary(repo_dir)
        if icon is not None:
            icon.title = f"SOK OpenScribe — {format_status_line(st)}"
            if changed:
                icon.icon = make_tray_icon(bool(st.get("online")))
            icon.update_menu()

    def _open_station(subpath: str = "/"):
        target = url.rstrip("/") + subpath
        threading.Thread(target=lambda: launch_client_window(target, "SOK OpenScribe"), daemon=True).start()

    def _open_portal():
        target = state["status"].get("portal_url") or portal_url
        if target:
            threading.Thread(target=lambda: launch_client_window(target, "SOK OpenScribe Portal"), daemon=True).start()

    def _build_menu():
        items = [
            pystray.MenuItem(lambda _: format_status_line(state["status"]), None, enabled=False),
            pystray.MenuItem(lambda _: state["cam"], None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open SOK OpenScribe", lambda icon, _: _open_station("/"), default=True),
            pystray.MenuItem("Detect Cameras", lambda icon, _: (_refresh_now(icon, with_cams=True), _open_station("/#/station/cameras"))),
        ]
        if portal_url or state["status"].get("portal_url"):
            items.append(pystray.MenuItem("Open Central Portal", lambda icon, _: _open_portal()))
        items.append(pystray.MenuItem("Refresh Status", lambda icon, _: _refresh_now(icon)))
        if has_docker:
            items.extend([
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Start / Restart Docker Station", lambda icon, _: (_compose_cmd(repo_dir, "up", "-d"), time.sleep(2), _refresh_now(icon))),
                pystray.MenuItem("Stop Docker Station", lambda icon, _: (_compose_cmd(repo_dir, "stop"), time.sleep(1), _refresh_now(icon))),
            ])
        items.extend([
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Tray", lambda icon, _: (state["stop"].set(), icon.stop())),
        ])
        return pystray.Menu(*items)

    def _poll_loop(icon):
        icon.visible = True
        while not state["stop"].wait(15):
            _refresh_now(icon)

    icon = pystray.Icon(
        "sok-openscribe",
        make_tray_icon(bool(state["status"].get("online"))),
        f"SOK OpenScribe — {format_status_line(state['status'])}",
        menu=_build_menu(),
    )
    icon.run(setup=_poll_loop)
