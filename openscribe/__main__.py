"""Start the station, launch standalone app mode, or recover access to it.

    python -m openscribe                          start on http://127.0.0.1:8000
    python -m openscribe app [--url URL]          open standalone desktop window (starts local server unless --url)
    python -m openscribe tray [--url URL]         start desktop system-tray applet
    python -m openscribe update [--check]         check for or apply latest station release
    python -m openscribe install-desktop [options]
        [dir]                                     target Applications directory
        --url URL                                 open a running Docker station or Portal URL
        --name TITLE                              launcher name (default: SOK OpenScribe)
        --tray                                    install a SOK OpenScribe Tray launcher
        --autostart                               also add Linux ~/.config/autostart or macOS LaunchAgent entry
        --user USERNAME                           install launcher & autostart into USERNAME's home (e.g. when running as root)
    python -m openscribe add-admin USERNAME       add an admin (asks for name and password)
    python -m openscribe reset-password USERNAME  set a new password and reactivate the agent
    python -m openscribe migrate-uuid-dirs [--dry-run]
                                                  migrate legacy item/<identifier> dirs to item/<uuid> and quarantine stray dirs
"""
from __future__ import annotations

import getpass
import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path


def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _ensure_self_signed_cert(ssl_dir: Path, lan_ip: str) -> tuple[str, str]:
    ssl_dir.mkdir(parents=True, exist_ok=True)
    cert, key = ssl_dir / "cert.pem", ssl_dir / "key.pem"
    ip_file = ssl_dir / "ip.txt"
    if cert.exists() and key.exists() and ip_file.exists() and ip_file.read_text().strip() == lan_ip:
        return str(cert), str(key)
    san = f"DNS:localhost,IP:127.0.0.1,IP:{lan_ip}" if lan_ip != "127.0.0.1" else "DNS:localhost,IP:127.0.0.1"
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", str(key), "-out", str(cert), "-days", "365",
        "-subj", "/CN=openscribe.local", "-addext", f"subjectAltName={san}",
    ], check=True, capture_output=True)
    ip_file.write_text(lan_ip)
    return str(cert), str(key)


def _ask_password() -> str:
    first = getpass.getpass("New password (at least 8 characters): ")
    if first != getpass.getpass("Repeat it: "):
        sys.exit("The passwords do not match.")
    return first


def _wait_ready(host: str, port: int, timeout: float = 15.0) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((check_host, port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.15)
    return False


def _find_chromium_app_browser() -> str | None:
    candidates = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "google-chrome", "chromium", "chromium-browser", "microsoft-edge",
    ]
    for cand in candidates:
        if os.path.sep in cand:
            if os.path.exists(cand):
                return cand
        else:
            hit = shutil.which(cand)
            if hit:
                return hit
    return None


def _run_server_and_config() -> tuple:
    import uvicorn
    from .app import create_app
    app = create_app()
    host = os.environ.get("OPENSCRIBE_HOST", "127.0.0.1")
    port = int(os.environ.get("OPENSCRIBE_PORT", "8000"))
    https_port = os.environ.get("OPENSCRIBE_HTTPS_PORT", "").strip()
    kwargs = {}
    cert, key = os.environ.get("OPENSCRIBE_SSL_CERT"), os.environ.get("OPENSCRIBE_SSL_KEY")
    if cert and key:
        kwargs.update(ssl_certfile=cert, ssl_keyfile=key)
    elif https_port:
        lan_ip = _lan_ip()
        c_path, k_path = _ensure_self_signed_cert(app.state.station.root / "ssl", lan_ip)
        app.state.mobile_base_url = f"https://{lan_ip}:{int(https_port)}"
        cfg = uvicorn.Config(app, host="0.0.0.0", port=int(https_port),
                             ssl_certfile=c_path, ssl_keyfile=k_path, lifespan="off")
        threading.Thread(target=uvicorn.Server(cfg).run, name="openscribe-https", daemon=True).start()
    return uvicorn, app, host, port, kwargs


def launch_client_window(url: str, title: str = "SOK OpenScribe") -> None:
    """Open a standalone window for ``url`` (PyWebView, Chromium --app, GNOME Web, or default browser)."""
    try:
        import webview  # optional native WebView window
    except ImportError:
        webview = None

    if webview is not None:
        webview.create_window(title, url, width=1440, height=900)
        webview.start()
        return

    browser = _find_chromium_app_browser()
    if browser:
        subprocess.Popen([browser, f"--app={url}"], start_new_session=True)
        return
    epiphany = shutil.which("epiphany-browser") or shutil.which("epiphany")
    if epiphany:
        subprocess.Popen([epiphany, url], start_new_session=True)
        return
    webbrowser.open(url)


def launch_app_mode(url: str = "", title: str = "SOK OpenScribe") -> None:
    """Open a standalone client window, starting the local OpenScribe server unless ``url`` is given."""
    if url:
        launch_client_window(url, title)
        return

    uvicorn, app, host, port, kwargs = _run_server_and_config()
    url_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    target_url = f"http://{url_host}:{port}/"
    try:
        import webview  # optional native WebView window
    except ImportError:
        webview = None

    if webview is not None:
        cfg = uvicorn.Config(app, host=host, port=port, **kwargs)
        srv = uvicorn.Server(cfg)
        threading.Thread(target=srv.run, name="openscribe-http", daemon=True).start()
        _wait_ready(url_host, port)
        webview.create_window(title, target_url, width=1440, height=900)
        webview.start()
        srv.should_exit = True
        return

    def _open_window() -> None:
        if not _wait_ready(url_host, port):
            return
        launch_client_window(target_url, title)

    threading.Thread(target=_open_window, name="openscribe-browser", daemon=True).start()
    uvicorn.run(app, host=host, port=port, **kwargs)


def _resolve_target_user(user: str | None) -> tuple[Path, object | None]:
    """Resolve target user's home directory and optional pwd entry for chown when run as root."""
    u = (user or "").strip()
    if not u:
        return Path.home(), None
    try:
        import pwd
        pw = pwd.getpwnam(u)
        return Path(pw.pw_dir), pw
    except KeyError:
        sys.exit(f"Unknown user: {u!r}")
    except ImportError:
        return Path.home(), None


def _chown_tree(path: Path, pw, stop_at: Path | None = None) -> None:
    if pw is None or not hasattr(os, "chown"):
        return
    uid, gid = pw.pw_uid, pw.pw_gid
    # Chown newly created parent directories down to home without changing home itself
    cur = path.parent
    parents: list[Path] = []
    while cur != cur.parent and cur != stop_at:
        parents.append(cur)
        cur = cur.parent
    for p in reversed(parents):
        try:
            os.chown(p, uid, gid)
        except OSError:
            pass
    targets = [path] + (list(path.rglob("*")) if path.is_dir() else [])
    for item in targets:
        try:
            os.chown(item, uid, gid)
        except OSError:
            pass


def create_desktop_shortcut(
    dest: str | Path | None = None,
    platform_name: str | None = None,
    *,
    url: str = "",
    name: str = "",
    tray: bool = False,
    autostart: bool = False,
    user: str = "",
) -> Path:
    """Create a one-click desktop launcher (.app on macOS or .desktop on Linux) for Station, Portal, or Tray."""
    plat = platform_name or sys.platform
    pkg_dir = Path(__file__).resolve().parent
    project_root = pkg_dir.parent
    work_root = project_root if (project_root / ".git").exists() else (home_dir / "OpenScribe")
    icon_src = pkg_dir / "static" / "assets" / "sok-logo-512.png"
    py = shlex.quote(sys.executable)
    wd = shlex.quote(str(work_root))
    home_dir, pw_info = _resolve_target_user(user)

    app_name = name.strip() or ("SOK OpenScribe Tray" if tray else "SOK OpenScribe")
    if tray:
        subcmd = f"tray --url {shlex.quote(url)}" if url else "tray"
    elif url:
        subcmd = f"app --url {shlex.quote(url)} --title {shlex.quote(app_name)}"
    else:
        subcmd = "app"
    slug = "".join(c.lower() if c.isalnum() else "-" for c in app_name).strip("-") or "sok-openscribe"

    if plat == "darwin":
        base_dir = Path(dest) if dest else (home_dir / "Applications")
        app_dir = base_dir / f"{app_name}.app"
        macos_dir = app_dir / "Contents" / "MacOS"
        res_dir = app_dir / "Contents" / "Resources"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)
        if icon_src.exists():
            shutil.copy2(icon_src, res_dir / "sok-logo.png")
        plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict>\n'
            f'  <key>CFBundleName</key><string>{app_name}</string>\n'
            f'  <key>CFBundleDisplayName</key><string>{app_name}</string>\n'
            f'  <key>CFBundleIdentifier</key><string>org.servantsofknowledge.{slug}</string>\n'
            '  <key>CFBundleVersion</key><string>0.2</string>\n'
            '  <key>CFBundlePackageType</key><string>APPL</string>\n'
            '  <key>CFBundleExecutable</key><string>OpenScribe</string>\n'
            '  <key>CFBundleIconFile</key><string>sok-logo.png</string>\n'
            '</dict></plist>\n'
        )
        (app_dir / "Contents" / "Info.plist").write_text(plist)
        launcher = macos_dir / "OpenScribe"
        launcher.write_text(f"#!/bin/zsh\ncd {wd}\nexec {py} -m openscribe {subcmd}\n")
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        _chown_tree(app_dir, pw_info, stop_at=home_dir)
        if autostart and dest is None:
            la_dir = home_dir / "Library" / "LaunchAgents"
            la_dir.mkdir(parents=True, exist_ok=True)
            la_file = la_dir / f"org.servantsofknowledge.{slug}.plist"
            la_plist = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0"><dict>\n'
                f'  <key>Label</key><string>org.servantsofknowledge.{slug}</string>\n'
                '  <key>ProgramArguments</key><array>\n'
                f'    <string>{launcher}</string>\n'
                '  </array>\n'
                '  <key>RunAtLoad</key><true/>\n'
                '</dict></plist>\n'
            )
            la_file.write_text(la_plist)
            _chown_tree(la_file, pw_info, stop_at=home_dir)
        return app_dir

    base_dir = Path(dest) if dest else (home_dir / ".local" / "share" / "applications")
    base_dir.mkdir(parents=True, exist_ok=True)
    desktop = base_dir / f"{slug}.desktop"
    desktop.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={app_name}\n"
        f"Comment={app_name} for Servants of Knowledge\n"
        f"Path={work_root}\n"
        f"Exec={py} -m openscribe {subcmd}\n"
        f"Icon={icon_src}\n"
        "Terminal=false\n"
        "Categories=Graphics;Utility;\n"
    )
    desktop.chmod(desktop.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    _chown_tree(desktop, pw_info, stop_at=home_dir)
    if autostart and dest is None:
        auto_dir = home_dir / ".config" / "autostart"
        auto_dir.mkdir(parents=True, exist_ok=True)
        auto_file = auto_dir / desktop.name
        shutil.copy2(desktop, auto_file)
        _chown_tree(auto_file, pw_info, stop_at=home_dir)
    return desktop


def _parse_flag(args: list[str], flag: str, default: str = "") -> tuple[str, list[str]]:
    out, val, i = [], default, 0
    while i < len(args):
        if args[i] == flag and i + 1 < len(args):
            val = args[i + 1]
            i += 2
        else:
            out.append(args[i])
            i += 1
    return val, out


def main(argv: list[str] | None = None) -> None:
    if argv is None:
        argv = sys.argv[1:]
    if getattr(sys, "frozen", False) and not argv:
        argv = ["app"]
    if not argv:
        uvicorn, app, host, port, kwargs = _run_server_and_config()
        uvicorn.run(app, host=host, port=port, **kwargs)
        return
    if argv[0] == "app":
        url, rest = _parse_flag(argv[1:], "--url")
        title, rest = _parse_flag(rest, "--title", "SOK OpenScribe")
        if rest:
            sys.exit(__doc__)
        if getattr(sys, "frozen", False) and not url:
            os.environ.setdefault("OPENSCRIBE_HOST", "0.0.0.0")
            os.environ.setdefault("OPENSCRIBE_PORT", "8001")
            os.environ.setdefault("OPENSCRIBE_HTTPS_PORT", "8443")
            chk_port = int(os.environ.get("OPENSCRIBE_PORT", "8001"))
            try:
                with socket.create_connection(("127.0.0.1", chk_port), timeout=0.35):
                    launch_client_window(f"http://127.0.0.1:{chk_port}/", title)
                    return
            except OSError:
                pass
        launch_app_mode(url=url, title=title)
        return
    if argv[0] == "tray":
        url, rest = _parse_flag(argv[1:], "--url", "http://127.0.0.1:8001")
        portal_url, rest = _parse_flag(rest, "--portal")
        if rest:
            sys.exit(__doc__)
        from .tray import run_tray
        run_tray(url=url, portal_url=portal_url)
        return
    if argv[0] == "update":
        check_only = "--check" in argv[1:]
        from . import updater
        from .config import load_settings
        settings = load_settings()
        repo_dir = Path(__file__).resolve().parent.parent
        build = updater.current_build_info(repo_dir, settings.data_dir, fallback_version=settings.software)
        if check_only:
            st = updater.check_remote_release(repo_dir, build, data_dir=settings.data_dir)
            print(st.get("message") or json.dumps(st))
            return
        res = updater.apply_update(
            repo_dir, settings.data_dir, trigger="cli", requested_by="cli",
            fallback_version=settings.software, restart=True,
        )
        print((res.get("update_state") or {}).get("message") or res.get("error") or res)
        if not res.get("ok"):
            sys.exit(1)
        return
    if argv[0] == "install-desktop":
        rest = list(argv[1:])
        tray = "--tray" in rest
        autostart = "--autostart" in rest
        rest = [a for a in rest if a not in ("--tray", "--autostart")]
        url, rest = _parse_flag(rest, "--url")
        name, rest = _parse_flag(rest, "--name")
        target_user, rest = _parse_flag(rest, "--user")
        if len(rest) > 1:
            sys.exit(__doc__)
        path = create_desktop_shortcut(
            rest[0] if rest else None, url=url, name=name, tray=tray, autostart=autostart, user=target_user,
        )
        home_dir, _ = _resolve_target_user(target_user)
        print(f"Created desktop launcher: {path}")
        if path.suffix == ".desktop":
            if autostart and not rest:
                print(f"Autostart entry       : {home_dir / '.config' / 'autostart' / path.name}")
            cmd_hint = f"tray --url {url}" if (tray and url) else ("tray" if tray else (f"app --url {url}" if url else "app"))
            print(f"Run from terminal     : python3 -m openscribe {cmd_hint}")
            launcher_label = name.strip() or ("SOK OpenScribe Tray" if tray else "SOK OpenScribe")
            print(f"Launch via desktop    : gtk-launch {path.stem} (or pick '{launcher_label}' in Applications)")
        return

    if argv and argv[0] == "migrate-uuid-dirs":
        from .config import load_settings
        from .service import Station

        dry_run = "--dry-run" in argv[1:]
        unknown = [a for a in argv[1:] if a != "--dry-run"]
        if unknown:
            sys.exit(f"Unknown options for migrate-uuid-dirs: {' '.join(unknown)}")
        settings = load_settings()
        data_root = Path(settings.data_dir)
        data_root.mkdir(parents=True, exist_ok=True)
        station = Station(settings) if not dry_run else None
        if dry_run:
            # Avoid running startup mutation during Station.__init__ by initializing fields directly
            from .store import Store
            raw_station = Station.__new__(Station)
            raw_station.s = settings
            raw_station.root = data_root
            raw_station.store = Store(data_root / "station.db")
            summary = raw_station.migrate_uuid_storage(dry_run=True)
        else:
            summary = station.migrate_uuid_storage(dry_run=False)
        print(json.dumps(summary, indent=2))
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
