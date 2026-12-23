"""gphoto2 backend. Calls the gphoto2 command line tool, one process per shot.

NOT YET TESTED ON HARDWARE. Scribe3 drives Sony A6000/A6300/A7R II, Nikon J3-5 and
Canon EOS 5D Mark II through gphoto2 2.5.10 / libgphoto2 0.12.0; use those versions
as the baseline when validating a body here.

Cameras are bound to roles by USB port (for example usb:001,008). Ports can change
when a cable is replugged, so the Settings page should always show the bound ports.
"""
from __future__ import annotations

import os
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .base import Camera, CameraError, Shot


def release_linux_gvfs() -> bool:
    """On Linux desktops, gvfs-gphoto2 monitors can grab USB DSLRs and cause Error -53."""
    if not sys.platform.startswith("linux"):
        return False
    killed = False
    for proc in ("gvfs-gphoto2-volume-monitor", "gvfsd-gphoto2", "gvfs-mtp-volume-monitor"):
        try:
            res = subprocess.run(["pkill", "-9", "-f", proc], capture_output=True)
            if res.returncode == 0:
                killed = True
        except FileNotFoundError:
            break
    if killed:
        time.sleep(0.08)
    return killed


def release_macos_ptp() -> None:
    """On macOS, launchd spawns ptpcamerad / mscamerad-xpc which claim USB PTP devices (-53)."""
    if sys.platform != "darwin":
        return
    killed = False
    for proc in ("ptpcamerad", "mscamerad-xpc"):
        res = subprocess.run(["pkill", "-9", "-x", proc], capture_output=True)
        if res.returncode == 0:
            killed = True
    if killed:
        time.sleep(0.06)
        for proc in ("ptpcamerad", "mscamerad-xpc"):
            subprocess.run(["pkill", "-9", "-x", proc], capture_output=True)


def release_host_usb() -> None:
    """Clear OS desktop daemons (macOS ptpcamerad or Linux gvfs-gphoto2) holding USB cameras."""
    release_macos_ptp()
    release_linux_gvfs()


_SUMMARY_KEYS = ("cameramodel", "manufacturer", "serialnumber", "deviceversion", "batterylevel")
_CONTROL_KEYS = ("imageformat", "iso", "shutterspeed", "aperture", "f-number", "whitebalance",
                 "focusmode", "exposurecompensation", "drivemode", "capturetarget", "artist", "copyright")


def parse_gphoto2_config(text: str) -> list[dict]:
    """Parse ``gphoto2 --list-all-config`` output into widget dicts."""
    widgets: list[dict] = []
    cur: dict | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "END":
            if cur:
                widgets.append(cur)
                cur = None
            continue
        if line.startswith("/"):
            if cur:
                widgets.append(cur)
            cur = {"path": line, "key": line.rsplit("/", 1)[-1].lower(),
                   "label": line.rsplit("/", 1)[-1], "type": "TEXT",
                   "readonly": False, "current": "", "choices": []}
            continue
        if not cur:
            continue
        if line.startswith("Label:"):
            cur["label"] = line[6:].strip()
        elif line.startswith("Readonly:"):
            cur["readonly"] = line[9:].strip() == "1"
        elif line.startswith("Type:"):
            cur["type"] = line[5:].strip()
        elif line.startswith("Current:"):
            cur["current"] = line[8:].strip()
        elif line.startswith("Choice:"):
            parts = line[7:].strip().split(" ", 1)
            cur["choices"].append(parts[1] if len(parts) > 1 else parts[0])
    if cur:
        widgets.append(cur)
    return widgets


def _port_arg(port: str, ptp_ip: bool = False) -> str:
    return f"ptpip:{port}" if ptp_ip and not port.startswith("ptpip:") else port


def _run_gphoto2(args: list[str], ptp_ip: bool = False, timeout: int = 20) -> subprocess.CompletedProcess:
    release_shell_sessions()
    cmd = ["gphoto2", "--quiet", *args]
    run = None
    for attempt in range(3):
        if not ptp_ip:
            release_macos_ptp()
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise CameraError(f"gphoto2 failed: {exc}") from exc
        if run.returncode == 0:
            return run
        err = run.stderr or run.stdout
        if attempt < 2 and not ptp_ip and sys.platform == "darwin" and "Could not claim the USB device" in err:
            continue
        detail = err.strip().splitlines()[-1:] or ["gphoto2 error"]
        raise CameraError(detail[0])
    return run


_SHELL_LOCK = threading.Lock()
_SHELL_SESSIONS: dict[str, "_GphotoShellSession"] = {}
_KEEPALIVE_THREAD: threading.Thread | None = None


def _keepalive_loop() -> None:
    """Periodically ping idle camera shells so DSLRs do not enter USB standby mid-book."""
    while True:
        try:
            interval = max(5.0, float(os.environ.get("OPENSCRIBE_GPHOTO2_KEEPALIVE_INTERVAL", "35")))
        except ValueError:
            interval = 35.0
        time.sleep(min(15.0, max(1.0, interval / 2.0)))
        if os.environ.get("OPENSCRIBE_GPHOTO2_KEEPALIVE", "1") == "0":
            continue
        with _SHELL_LOCK:
            sessions = list(_SHELL_SESSIONS.values())
        for sess in sessions:
            if not sess._retired:
                sess.keepalive_if_idle(idle_s=interval)


def _ensure_keepalive_thread() -> None:
    global _KEEPALIVE_THREAD
    if os.environ.get("OPENSCRIBE_GPHOTO2_KEEPALIVE", "1") == "0":
        return
    if _KEEPALIVE_THREAD is None or not _KEEPALIVE_THREAD.is_alive():
        _KEEPALIVE_THREAD = threading.Thread(target=_keepalive_loop, daemon=True, name="gphoto2-keepalive")
        _KEEPALIVE_THREAD.start()


class _ShellCaptureError(RuntimeError):
    pass


class _GphotoShellSession:
    """Persistent `gphoto2 --shell` process per port so shots skip USB/PTP cold-start."""

    def __init__(self, port_arg: str, ptp_ip: bool = False, popen_fn=None):
        self.port_arg = port_arg
        self.ptp_ip = ptp_ip
        self._popen = popen_fn or subprocess.Popen
        self._proc: subprocess.Popen | None = None
        self._tmpdir: tempfile.TemporaryDirectory | None = None
        self._lock = threading.RLock()
        self._last_used = 0.0
        self._retired = False

    def _read_until_sentinel(self, sentinel: bytes, timeout: float) -> bytes:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while True:
            if sentinel in buf:
                return bytes(buf)
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise _ShellCaptureError("gphoto2 shell timed out waiting for camera response")
            rlist, _, _ = select.select([fd], [], [], min(0.5, rem))
            if rlist:
                chunk = os.read(fd, 4096)
                if not chunk:
                    raise _ShellCaptureError(
                        buf.decode("utf-8", errors="replace").strip() or "gphoto2 shell exited unexpectedly"
                    )
                buf.extend(chunk)
            elif self._proc.poll() is not None:
                raise _ShellCaptureError(
                    buf.decode("utf-8", errors="replace").strip() or "gphoto2 shell exited"
                )

    def _ensure_started(self, timeout: float = 15.0) -> Path:
        if self._retired:
            raise _ShellCaptureError("gphoto2 shell session was closed")
        if self._proc is not None and self._proc.poll() is None and self._tmpdir is not None:
            return Path(self._tmpdir.name)
        self.close()
        if not self.ptp_ip:
            release_macos_ptp()
        self._tmpdir = tempfile.TemporaryDirectory()
        wdir = Path(self._tmpdir.name)
        env = {**os.environ, "LANG": "C", "LC_ALL": "C", "TERM": "dumb"}
        try:
            if self._retired:
                raise _ShellCaptureError("gphoto2 shell session was closed")
            self._proc = self._popen(
                ["gphoto2", "--quiet", "--port", self.port_arg,
                 "--filename", "shot_%Y%m%d%H%M%S_%n.jpg", "--force-overwrite", "--shell"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=str(wdir),
                bufsize=0,
                env=env,
            )
        except FileNotFoundError as exc:
            self.close()
            raise CameraError("gphoto2 is not installed (sudo apt install gphoto2)") from exc
        assert self._proc.stdin is not None
        try:
            self._proc.stdin.write(f"lcd {wdir}\n".encode("utf-8"))
            self._proc.stdin.flush()
            out = self._read_until_sentinel(b"Local directory now", timeout)
            if b"*** Error" in out:
                raise _ShellCaptureError(out.decode("utf-8", errors="replace"))
        except Exception as exc:
            self.close()
            raise _ShellCaptureError(str(exc)) from exc
        return wdir

    def capture(self, role: str, timeout: float = 25.0) -> Shot:
        with self._lock:
            wdir = self._ensure_started()
            for leftover in wdir.iterdir():
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)
            assert self._proc is not None and self._proc.stdin is not None
            start = time.perf_counter()
            try:
                self._proc.stdin.write(b"capture-image-and-download\nlcd .\n")
                self._proc.stdin.flush()
                out_bytes = self._read_until_sentinel(b"Local directory now", timeout)
            except Exception as exc:
                self.close()
                raise _ShellCaptureError(str(exc)) from exc
            text = out_bytes.decode("utf-8", errors="replace")
            if "*** Error" in text:
                self.close()
                raise _ShellCaptureError(text.strip())
            # Prefer explicit "Saving file as ..." path; fallback to newest JPEG in wdir
            saved_path: Path | None = None
            m = re.search(r"Saving file as\s+(.+)", text)
            if m:
                cand = Path(m.group(1).strip().strip("'\""))
                if not cand.is_absolute():
                    cand = wdir / cand
                if cand.exists():
                    saved_path = cand
            if saved_path is None:
                files = sorted((p for p in wdir.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime)
                if files:
                    saved_path = files[-1]
            if saved_path is None or not saved_path.exists():
                self.close()
                raise _ShellCaptureError("gphoto2 shell produced no downloaded image")
            jpeg = saved_path.read_bytes()
            saved_path.unlink(missing_ok=True)
            elapsed = time.perf_counter() - start
            self._last_used = time.monotonic()
            return Shot(role, jpeg, elapsed, f"{role}-{int(start)}.JPG")

    def prewarm(self, keepalive_idle_s: float = 45.0, timeout: float = 12.0, *, claim_usb: bool = False) -> bool:
        """Start persistent shell ahead of first shot, optionally claiming USB so ptpcamerad cannot hijack it."""
        with self._lock:
            already_up = self._proc is not None and self._proc.poll() is None and self._tmpdir is not None
            self._ensure_started(timeout=timeout)
            if claim_usb or (already_up and (time.monotonic() - self._last_used) >= keepalive_idle_s):
                assert self._proc is not None and self._proc.stdin is not None
                cmd = b"get-config /main/status/cameramodel\nlcd .\n" if claim_usb else b"lcd .\n"
                self._proc.stdin.write(cmd)
                self._proc.stdin.flush()
                out_bytes = self._read_until_sentinel(b"Local directory now", timeout)
                if b"*** Error" in out_bytes:
                    self.close()
                    if not self.ptp_ip:
                        release_macos_ptp()
                    self._ensure_started(timeout=timeout)
                    assert self._proc is not None and self._proc.stdin is not None
                    self._proc.stdin.write(cmd)
                    self._proc.stdin.flush()
                    retry_bytes = self._read_until_sentinel(b"Local directory now", timeout)
                    if b"*** Error" in retry_bytes:
                        self.close()
                        return False
            self._last_used = time.monotonic()
            return True

    def keepalive_if_idle(self, idle_s: float = 35.0, timeout: float = 6.0) -> bool:
        """Issue a lightweight PTP query when idle so DSLR stays awake without blocking capture()."""
        if self._retired or self._proc is None or self._proc.poll() is not None or self._tmpdir is None:
            return False
        if (time.monotonic() - self._last_used) < idle_s:
            return False
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._retired or self._proc is None or self._proc.poll() is not None or self._tmpdir is None:
                return False
            if (time.monotonic() - self._last_used) < idle_s:
                return False
            assert self._proc.stdin is not None
            self._proc.stdin.write(b"get-config /main/status/cameramodel\nlcd .\n")
            self._proc.stdin.flush()
            out_bytes = self._read_until_sentinel(b"Local directory now", timeout)
            if b"*** Error" in out_bytes:
                self.close()
                return False
            self._last_used = time.monotonic()
            return True
        except Exception:
            self.close()
            return False
        finally:
            self._lock.release()

    def close(self) -> None:
        with self._lock:
            proc, tmpdir = self._proc, self._tmpdir
            self._proc = None
            self._tmpdir = None
            if proc is not None:
                try:
                    if proc.poll() is None and proc.stdin is not None:
                        proc.stdin.write(b"quit\n")
                        proc.stdin.flush()
                        proc.wait(timeout=1.5)
                except Exception:
                    pass
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                for s in (proc.stdin, proc.stdout):
                    if s is not None:
                        try:
                            s.close()
                        except Exception:
                            pass
            if tmpdir is not None:
                try:
                    tmpdir.cleanup()
                except Exception:
                    pass


def _get_shell_session(port_arg: str, ptp_ip: bool = False) -> _GphotoShellSession:
    with _SHELL_LOCK:
        _ensure_keepalive_thread()
        sess = _SHELL_SESSIONS.get(port_arg)
        if sess is None or sess._retired:
            sess = _GphotoShellSession(port_arg, ptp_ip=ptp_ip)
            _SHELL_SESSIONS[port_arg] = sess
        return sess


def has_live_shell(port: str, ptp_ip: bool = False) -> bool:
    """True when a persistent gphoto2 shell process is currently open and alive for `port`."""
    if not port or os.environ.get("OPENSCRIBE_GPHOTO2_PERSISTENT", "1") == "0":
        return False
    parg = _port_arg(port, ptp_ip)
    with _SHELL_LOCK:
        sess = _SHELL_SESSIONS.get(parg)
        return bool(sess is not None and not sess._retired and sess._proc is not None and sess._proc.poll() is None)


def release_shell_sessions(port_arg: str | None = None) -> None:
    """Close persistent gphoto2 shells so detect, config reads, or shutdown can claim USB."""
    with _SHELL_LOCK:
        if port_arg is None:
            targets = list(_SHELL_SESSIONS.values())
            _SHELL_SESSIONS.clear()
        else:
            s = _SHELL_SESSIONS.pop(port_arg, None)
            targets = [s] if s is not None else []
        for sess in targets:
            sess._retired = True
    for sess in targets:
        sess.close()


def capture_via_gphoto2(port: str, role: str, *, ptp_ip: bool = False, timeout: int = 30) -> Shot:
    """Capture using persistent gphoto2 shell first, falling back to one-shot gphoto2 CLI on error."""
    parg = _port_arg(port, ptp_ip)
    if os.environ.get("OPENSCRIBE_GPHOTO2_PERSISTENT", "1") != "0":
        for _ in range(2):
            try:
                return _get_shell_session(parg, ptp_ip=ptp_ip).capture(role, timeout=float(timeout))
            except CameraError:
                raise
            except Exception:
                release_shell_sessions(parg)
                if not ptp_ip:
                    release_macos_ptp()

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "shot.jpg"
        start = time.perf_counter()
        cmd = ["gphoto2", "--quiet", "--port", parg, "--capture-image-and-download",
               "--filename", str(target), "--force-overwrite"]
        run = None
        for attempt in range(3):
            if not ptp_ip:
                release_macos_ptp()
            try:
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
                raise CameraError(f"{role} camera: {exc}") from exc
            if run.returncode == 0 and target.exists():
                break
            err_text = (run.stderr or run.stdout)
            if attempt < 2 and not ptp_ip and sys.platform == "darwin" and "Could not claim the USB device" in err_text:
                continue
            detail = err_text.strip().splitlines()[-1:] or ["no output"]
            raise CameraError(f"{role} camera on {port} failed: {detail[0]}")
        elapsed = time.perf_counter() - start
        return Shot(role, target.read_bytes(), elapsed, f"{role}-{int(start)}.JPG")


def read_camera_config(port: str, ptp_ip: bool = False) -> dict:
    """Pull live configuration widgets from a connected gphoto2/PTP camera."""
    run = _run_gphoto2(["--port", _port_arg(port, ptp_ip), "--list-all-config"], ptp_ip=ptp_ip, timeout=25)
    widgets = parse_gphoto2_config(run.stdout)
    summary = []
    controls = []
    seen_summary = set()
    for w in widgets:
        if w["key"] in _SUMMARY_KEYS and w["key"] not in seen_summary:
            seen_summary.add(w["key"])
            summary.append({"key": w["key"], "label": w["label"], "value": w["current"]})
        elif (w["path"].startswith(("/main/imgsettings/", "/main/capturesettings/"))
              or w["key"] in _CONTROL_KEYS) and w["type"] in ("RADIO", "MENU", "TEXT", "TOGGLE"):
            controls.append({
                "path": w["path"], "key": w["key"], "label": w["label"],
                "type": w["type"], "readonly": w["readonly"],
                "current": w["current"], "choices": w["choices"],
            })
    # Sort preferred capture/image controls first
    order = {k: i for i, k in enumerate(_CONTROL_KEYS)}
    controls.sort(key=lambda c: (order.get(c["key"], 999), c["label"]))
    return {"port": port, "summary": summary, "controls": controls, "total": len(widgets)}


def write_camera_config(port: str, path: str, value: str, ptp_ip: bool = False) -> None:
    """Set one gphoto2 configuration widget on a connected camera."""
    if not path.startswith("/main/"):
        raise CameraError("Invalid camera config path")
    _run_gphoto2(["--port", _port_arg(port, ptp_ip), "--set-config", f"{path}={value}"], ptp_ip=ptp_ip, timeout=20)


_USB_ERR_HINTS = (
    "could not find the requested device",
    "unknown port",
    "ptp i/o error",
    "io-library",
    "could not claim the usb device",
    "error (-53",
    "error (-52",
    "error (-6",
)


def _is_usb_reconnect_error(text: str) -> bool:
    low = (text or "").lower()
    return any(h in low for h in _USB_ERR_HINTS)


def read_camera_serial(port: str, ptp_ip: bool = False, timeout: float = 8.0) -> str:
    """Query hardware serial number for a camera so role bindings survive USB number shifts."""
    if not port or ptp_ip or not str(port).startswith("usb:"):
        return ""
    parg = _port_arg(port, False)
    for key in ("/main/status/serialnumber", "/main/status/eosserialnumber"):
        try:
            run = _run_gphoto2(["--port", parg, "--get-config", key], ptp_ip=False, timeout=int(timeout))
            for line in run.stdout.splitlines():
                if line.startswith("Current:"):
                    val = line.split(":", 1)[1].strip()
                    if val and val.lower() not in ("unknown", "none", "(null)"):
                        return val
        except CameraError:
            continue
    return ""


_DETECT_CACHE: tuple[float, list] = (0.0, [])
_DETECT_INFO_CACHE: tuple[float, list[dict]] = (0.0, [])
_DETECT_TTL = 5.0  # seconds; status checks for three cameras share one auto-detect


def detect_cameras(fresh: bool = False) -> list[tuple[str, str]]:
    """Return [(model, port)] from `gphoto2 --auto-detect`."""
    global _DETECT_CACHE, _DETECT_INFO_CACHE
    if not fresh and time.monotonic() - _DETECT_CACHE[0] < _DETECT_TTL:
        return _DETECT_CACHE[1]
    if fresh:
        release_shell_sessions()
        release_host_usb()
    try:
        out = subprocess.run(["gphoto2", "--auto-detect"], capture_output=True, text=True, timeout=15)
    except FileNotFoundError as exc:
        raise CameraError("gphoto2 is not installed (sudo apt install gphoto2)") from exc
    except subprocess.TimeoutExpired as exc:
        raise CameraError("gphoto2 --auto-detect timed out; check the USB connections") from exc
    found = []
    for line in out.stdout.splitlines()[2:]:
        m = re.match(r"^(.*?)\s{2,}(usb:\d+,\d+)\s*$", line.strip())
        if m:
            found.append((m.group(1).strip(), m.group(2)))
    _DETECT_CACHE = (time.monotonic(), found)
    _DETECT_INFO_CACHE = (0.0, [])
    return found


def detect_cameras_info(fresh: bool = False, include_serial: bool = True) -> list[dict]:
    """Return [{"model": ..., "port": ..., "serial": ...}] for connected USB cameras."""
    global _DETECT_INFO_CACHE
    if not fresh and _DETECT_INFO_CACHE[1] and (time.monotonic() - _DETECT_INFO_CACHE[0] < _DETECT_TTL):
        return _DETECT_INFO_CACHE[1]
    pairs = detect_cameras(fresh=fresh)
    if not pairs:
        _DETECT_INFO_CACHE = (time.monotonic(), [])
        return []
    serials: dict[str, str] = {}
    if include_serial:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(4, len(pairs))) as pool:
            futs = {port: pool.submit(read_camera_serial, port) for model, port in pairs
                    if "iphone" not in model.lower() and "ipad" not in model.lower()}
            for port, fut in futs.items():
                try:
                    serials[port] = fut.result() or ""
                except Exception:
                    serials[port] = ""
    info = [{"model": model, "port": port, "serial": serials.get(port, "")} for model, port in pairs]
    _DETECT_INFO_CACHE = (time.monotonic(), info)
    return info


class Gphoto2Camera(Camera):
    def __init__(self, role: str, port: str, *, serial: str = "", model: str = "", rebind_fn=None):
        super().__init__(role)
        self.port = port
        self.serial = serial
        self.model = model
        self._rebind_fn = rebind_fn

    def status(self) -> dict:
        if has_live_shell(self.port, ptp_ip=False):
            return {
                "role": self.role,
                "model": self.model or "USB PTP Class Camera",
                "port": self.port,
                "serial": self.serial,
                "ok": True,
                "detail": "",
            }
        try:
            ports = {p: model for model, p in detect_cameras()}
        except CameraError as exc:
            return {"role": self.role, "model": self.model, "port": self.port, "serial": self.serial, "ok": False, "detail": str(exc)}
        ok = self.port in ports
        if not ok and self._rebind_fn is not None:
            new_port = self._rebind_fn(self.role, self.port)
            if new_port:
                self.port = new_port
                try:
                    ports = {p: model for model, p in detect_cameras()}
                except CameraError:
                    ports = {}
                ok = self.port in ports
        return {
            "role": self.role,
            "model": ports.get(self.port, "") or self.model,
            "port": self.port,
            "serial": self.serial,
            "ok": ok,
            "detail": "" if ok else f"No camera on {self.port}",
        }

    def capture(self, scene: str | None = None) -> Shot:
        try:
            return capture_via_gphoto2(self.port, self.role, ptp_ip=False, timeout=30)
        except CameraError as exc:
            if self._rebind_fn is not None and _is_usb_reconnect_error(str(exc)):
                prev_port = self.port
                new_port = self._rebind_fn(self.role, prev_port, force=True)
                if new_port and new_port != prev_port:
                    self.port = new_port
                    return capture_via_gphoto2(self.port, self.role, ptp_ip=False, timeout=30)
            raise

    def close(self) -> None:
        release_shell_sessions(_port_arg(self.port, False))

    def prewarm(self) -> bool:
        if os.environ.get("OPENSCRIBE_GPHOTO2_PERSISTENT", "1") == "0":
            return False
        if self._rebind_fn is not None:
            try:
                ports = {p for _, p in detect_cameras()}
                if self.port not in ports:
                    new_port = self._rebind_fn(self.role, self.port)
                    if new_port:
                        self.port = new_port
            except Exception:
                pass
        return _get_shell_session(_port_arg(self.port, False), ptp_ip=False).prewarm(claim_usb=(sys.platform == "darwin"))
