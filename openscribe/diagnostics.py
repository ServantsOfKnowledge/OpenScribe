"""Station self-service diagnostics: environment, disk, camera hints, and recent warnings/errors."""
from __future__ import annotations

import importlib.util
import logging
import platform
import shutil
import subprocess
import threading
import time
from collections import deque

from .cameras.base import CameraError
from .cameras.gphoto2_driver import (detect_cameras as detect_usb, read_camera_config,
                                      release_macos_ptp, write_camera_config)
from .cameras.ptp_camera import detect_ptp_cameras, detect_video_cameras
from .config import ROLES

_GPHOTO2_VERSION: str | None = None


class StationLogBuffer(logging.Handler):
    """Thread-safe ring buffer of recent WARNING/ERROR log records for station & portal debugging."""

    def __init__(self, maxlen: int = 40):
        super().__init__(level=logging.WARNING)
        self._entries: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record) if self.formatter else record.getMessage()
            entry = {"ts": record.created, "level": record.levelname, "logger": record.name, "message": msg[:400]}
            with self._lock:
                self._entries.append(entry)
        except Exception:
            pass

    def recent(self, limit: int = 25) -> list[dict]:
        with self._lock:
            return list(self._entries)[-limit:]


def gphoto2_version() -> str:
    global _GPHOTO2_VERSION
    if _GPHOTO2_VERSION is not None:
        return _GPHOTO2_VERSION
    try:
        out = subprocess.run(["gphoto2", "--version"], capture_output=True, text=True, timeout=5)
        first = (out.stdout or "").strip().splitlines()[:1]
        _GPHOTO2_VERSION = first[0] if out.returncode == 0 and first else "unavailable"
    except FileNotFoundError:
        _GPHOTO2_VERSION = "not installed"
    except Exception as exc:
        _GPHOTO2_VERSION = f"error: {exc}"
    return _GPHOTO2_VERSION


def camera_troubleshoot_hint(backend: str, detail: str, os_name: str | None = None) -> str:
    os_name = os_name or platform.system()
    low = (detail or "").lower()
    if not detail:
        return ""
    if "could not claim the usb device" in low or "-53" in low:
        if os_name == "Darwin":
            return "macOS ptpcamerad/mscamerad-xpc is holding the USB device. Close Photos/Image Capture and retry Test shot or Release USB."
        return "Another process is claiming the USB camera. Close desktop photo importers and check USB permissions."
    if "unknown port" in low or "-5" in low:
        return "USB port changed or device is PTP-import only (like an iPhone). Re-run Detect cameras, or use Mobile phone (browser) for phones."
    if "no camera on" in low:
        return "Camera not found at that USB port (ports change on replug/power cycle). Power on camera and run Detect cameras."
    if "gphoto2 is not installed" in low:
        return "Install the gphoto2 CLI package on the station host."
    if backend == "mobile" and "not connected" in low:
        return "Open the /camera pairing link on the phone browser and tap Start camera."
    if backend == "v4l2" and "not found" in low:
        return "Check /dev/videoN on Linux or numeric index (0, 1) on macOS."
    if backend == "http":
        return "Verify the phone/IP camera snapshot URL is reachable on the same network and returns a JPEG."
    return ""


def detect_all_cameras(station, release_ptp: bool = False) -> dict:
    """Run all local camera discovery backends and cache the snapshot on ``station``."""
    if release_ptp:
        release_macos_ptp()
    found, problems = [], []
    try:
        for model, port in detect_usb(fresh=True):
            if "iphone" in model.lower() or "ipad" in model.lower():
                found.append({"model": model, "port": port, "backend": "gphoto2", "unsupported": True,
                              "note": "Phones cannot capture via gphoto2; choose Mobile phone (browser) instead"})
            else:
                found.append({"model": model, "port": port, "backend": "gphoto2"})
    except Exception as exc:
        problems.append(str(exc))
    found += [{"model": model, "port": port, "backend": "ptp", "ptp_ip": True}
              for model, port in detect_ptp_cameras() if not port.startswith("usb:")]
    found += [{"model": model, "port": port, "backend": "v4l2"} for model, port in detect_video_cameras()]
    found += [{"model": c["label"], "port": c["channel"], "backend": "mobile"}
              for c in station.mobile_hub.connected_channels()]
    snapshot = {"cameras": found, "problems": problems, "checked_at": time.time()}
    station.last_detected = snapshot
    return snapshot


def read_config_for(role: str, cfg, station) -> dict:
    """Pull live hardware configuration for one camera binding."""
    if cfg.backend in ("gphoto2", "ptp") and cfg.port:
        data = read_camera_config(cfg.port, ptp_ip=bool(cfg.ptp_ip and cfg.backend == "ptp"))
        return {"role": role, "backend": cfg.backend, **data}
    if cfg.backend == "mobile":
        ch = cfg.port or role
        online, label = station.mobile_hub.is_online(ch)
        return {"role": role, "backend": "mobile", "port": ch,
                "summary": [{"key": "status", "label": "Status", "value": label if online else "Not connected"}],
                "controls": [], "total": 0}
    if cfg.backend == "v4l2" and cfg.port:
        return {"role": role, "backend": "v4l2", "port": cfg.port,
                "summary": [{"key": "device", "label": "Video device", "value": cfg.port}],
                "controls": [], "total": 0}
    if cfg.backend == "http" and cfg.port:
        return {"role": role, "backend": "http", "port": cfg.port,
                "summary": [{"key": "url", "label": "Snapshot URL", "value": cfg.port}],
                "controls": [], "total": 0}
    return {"role": role, "backend": "simulated", "port": "sim",
            "summary": [{"key": "size", "label": "Simulated size", "value": f"{station.s.sim_size[0]} x {station.s.sim_size[1]}"}],
            "controls": [], "total": 0}


def pull_all_camera_configs(station) -> dict:
    """Pull live config from each configured camera and cache on ``station``."""
    configs: dict[str, dict] = {}
    for role, cfg in station.s.cameras.items():
        try:
            configs[role] = read_config_for(role, cfg, station)
        except Exception as exc:
            configs[role] = {"role": role, "backend": cfg.backend, "port": cfg.port or "", "error": str(exc),
                             "summary": [], "controls": []}
    snapshot = {"cameras": configs, "checked_at": time.time()}
    station.last_camera_configs = snapshot
    return snapshot


_PARITY_KEYS = ("imageformat", "iso", "shutterspeed", "aperture", "f-number",
                "whitebalance", "focusmode", "exposurecompensation", "meteringmode")


def check_camera_parity(station, snapshot: dict | None = None, force: bool = False) -> dict:
    """Compare configuration across active paired cameras (left/right/insert)."""
    enforced = bool(getattr(station.s, "require_same_camera_config", True))
    snap = snapshot if snapshot is not None else getattr(station, "last_camera_configs", None)
    if not enforced and not force:
        return {
            "ok": True,
            "enforced": False,
            "checked": False,
            "checked_at": (snap or {}).get("checked_at", 0),
            "mismatches": [],
            "warnings": [],
            "hint": "",
        }
    cams = station.s.cameras
    active_roles = station.s.active_roles()
    mismatches: list[str] = []
    warnings: list[str] = []
    hint = ""

    if "left" in active_roles and "right" in active_roles and cams["left"].backend != cams["right"].backend:
        mismatches.append(f"Backends differ: Left is {cams['left'].backend}, Right is {cams['right'].backend}")
        hint = (
            "Paired spread cameras normally share the same backend and camera settings (e.g. both gphoto2). "
            "If you are intentionally pairing mixed cameras for testing (such as gphoto2 + v4l2), you can allow mixed cameras."
        )

    cam_map = (snap or {}).get("cameras") or {}
    # Compare hardware settings across active roles that share gphoto2/ptp and have pulled controls
    roles_with_ctrls = [
        r for r in active_roles
        if cams[r].backend in ("gphoto2", "ptp") and r in cam_map and not cam_map[r].get("error") and cam_map[r].get("controls")
    ]
    if len(roles_with_ctrls) >= 2:
        by_role = {r: {c["key"]: c for c in cam_map[r]["controls"]} for r in roles_with_ctrls}
        for key in _PARITY_KEYS:
            vals = {}
            label = key
            for r in roles_with_ctrls:
                ctrl = by_role[r].get(key)
                if ctrl:
                    label = ctrl.get("label") or label
                    vals[r] = ctrl.get("current", "")
            if len(vals) >= 2:
                distinct = set(vals.values())
                if len(distinct) > 1:
                    detail = ", ".join(f"{r.capitalize()}={v}" for r, v in vals.items())
                    mismatches.append(f"{label} differs: {detail}")
                else:
                    sole = next(iter(distinct))
                    if key in ("whitebalance", "iso", "focusmode") and "auto" in sole.lower():
                        warnings.append(f"{label} is set to {sole} across cameras (lock manually for consistent books)")

    return {
        "ok": len(mismatches) == 0,
        "enforced": enforced,
        "checked": bool(len(roles_with_ctrls) >= 2),
        "checked_at": (snap or {}).get("checked_at", 0),
        "mismatches": mismatches,
        "warnings": warnings,
        "hint": hint,
    }


def sync_camera_configs(station, source_role: str = "left", target_roles: list[str] | None = None) -> dict:
    """Copy key camera configuration settings from ``source_role`` to other active gphoto2/PTP cameras."""
    if source_role not in ROLES:
        raise ValueError(f"Unknown camera role: {source_role}")
    src_cfg = station.s.cameras[source_role]
    if src_cfg.backend not in ("gphoto2", "ptp") or not src_cfg.port:
        raise RuntimeError(f"{source_role.capitalize()} camera must be gphoto2 or PTP with a port configured")
    src_data = read_config_for(source_role, src_cfg, station)
    src_by_key = {c["key"]: c for c in src_data.get("controls", [])}

    targets = target_roles or [
        r for r in ROLES
        if r != source_role and station.s.cameras[r].backend in ("gphoto2", "ptp") and station.s.cameras[r].port
    ]
    synced: dict[str, list[dict]] = {}
    skipped: dict[str, list[str]] = {}
    for role in targets:
        tgt_cfg = station.s.cameras[role]
        tgt_data = read_config_for(role, tgt_cfg, station)
        tgt_by_key = {c["key"]: c for c in tgt_data.get("controls", [])}
        synced[role] = []
        skipped[role] = []
        ptp_ip = bool(tgt_cfg.ptp_ip and tgt_cfg.backend == "ptp")
        for key in _PARITY_KEYS:
            sc = src_by_key.get(key)
            tc = tgt_by_key.get(key)
            if not sc or not tc:
                continue
            val = sc.get("current", "")
            if tc.get("readonly"):
                skipped[role].append(f"{tc.get('label', key)} (read-only)")
                continue
            if tc.get("current") == val:
                continue
            choices = tc.get("choices") or []
            if choices and val not in choices:
                skipped[role].append(f"{tc.get('label', key)}={val} unsupported on {role}")
                continue
            write_camera_config(tgt_cfg.port, tc["path"], val, ptp_ip=ptp_ip)
            synced[role].append({"key": key, "label": tc.get("label", key), "value": val})

    snapshot = pull_all_camera_configs(station)
    parity = check_camera_parity(station, snapshot)
    return {"ok": parity["ok"], "source": source_role, "synced": synced, "skipped": skipped,
            "parity": parity, "cameras": snapshot["cameras"]}


def _parse_shutter_seconds(val: str) -> float | None:
    s = (val or "").strip().lower().rstrip("s")
    if not s or s in ("auto", "bulb"):
        return None
    try:
        if "/" in s:
            num, den = s.split("/", 1)
            return float(num) / float(den)
        return float(s)
    except (ValueError, ZeroDivisionError):
        return None


def _choose_archival_option(key: str, current: str, choices: list[str]) -> tuple[str | None, str]:
    """Select an archival-optimal setting from supported camera choices without guessing unsupported values."""
    if not choices:
        return None, ""
    cur_low = (current or "").strip().lower()

    if key == "imageformat":
        if "fine" in cur_low and ("large" in cur_low or "l" in cur_low.split()) and "raw" not in cur_low:
            return current, "Highest-resolution archival JPEG"
        scored: list[tuple[int, str]] = []
        for c in choices:
            cl = c.lower()
            if "raw" in cl or "craw" in cl or "nef" in cl or "arw" in cl or "dng" in cl:
                continue
            pts = 0
            if "large" in cl or cl.startswith("l ") or "l+" in cl or cl == "l":
                pts += 50
            if "extra fine" in cl or "x.fine" in cl:
                pts += 45
            elif "fine" in cl:
                pts += 40
            elif "normal" in cl or "std" in cl:
                pts += 15
            if "small" in cl or "medium" in cl or "s1" in cl or "s2" in cl:
                pts -= 40
            if pts > 0:
                scored.append((pts, c))
        if scored:
            scored.sort(key=lambda x: x[0], reverse=True)
            return scored[0][1], "Maximum resolution Fine JPEG without RAW bloat"

    elif key == "iso":
        numeric = []
        for c in choices:
            if c.strip().isdigit():
                v = int(c.strip())
                if 50 <= v <= 800:
                    numeric.append((v, c))
        if numeric:
            cur_num = int(current.strip()) if (current or "").strip().isdigit() else None
            if cur_num is not None and 50 <= cur_num <= 200:
                return current, "Locked low noise-free base ISO"
            base = [pair for pair in numeric if pair[0] >= 100] or numeric
            best = min(base, key=lambda pair: pair[0])
            return best[1], "Lock low base ISO (avoid Auto ISO grain & flicker)"

    elif key in ("aperture", "f-number"):
        numeric = []
        for c in choices:
            s = c.strip().lower().lstrip("f/")
            try:
                v = float(s)
                if 4.0 <= v <= 16.0:
                    numeric.append((v, c))
            except ValueError:
                pass
        if numeric:
            best = min(numeric, key=lambda pair: abs(pair[0] - 8.0))
            return best[1], "Optimal cradle depth-of-field (~f/8) across page curvature"

    elif key == "whitebalance":
        if "auto" not in cur_low and cur_low:
            return current, "Locked consistent white balance"
        for pref in ("daylight", "manual", "color temp", "custom", "tungsten", "fluorescent"):
            hit = next((c for c in choices if pref in c.lower()), None)
            if hit:
                return hit, "Lock white balance so page tone never shifts across spreads"

    elif key == "shutterspeed":
        cur_sec = _parse_shutter_seconds(current)
        if cur_sec is not None and (1 / 400.0) <= cur_sec <= (1 / 50.0):
            return current, "Crisp anti-blur copy-stand shutter speed"
        numeric = []
        for c in choices:
            sec = _parse_shutter_seconds(c)
            if sec is not None and (1 / 400.0) <= sec <= (1 / 40.0):
                numeric.append((sec, c))
        if numeric:
            best = min(numeric, key=lambda pair: abs(pair[0] - 0.01))  # target ~1/100s
            return best[1], "Crisp speed (~1/100s) prevents cradle vibration blur"

    elif key == "focusmode":
        if any(k in cur_low for k in ("continuous", "servo", "af-c", "afc")):
            for pref in ("one shot", "single", "af-s", "afs", "manual"):
                hit = next((c for c in choices if pref in c.lower()), None)
                if hit:
                    return hit, "Lock single-shot/manual focus so focus does not hunt mid-book"

    elif key == "drivemode":
        if any(k in cur_low for k in ("continuous", "timer", "burst")):
            hit = next((c for c in choices if "single" in c.lower()), None)
            if hit:
                return hit, "Single-frame trigger for predictable spread capture"

    elif key == "capturetarget":
        if "memory" in cur_low or "card" in cur_low:
            hit = next((c for c in choices if any(k in c.lower() for k in ("internal", "sdram", "ram"))), None)
            if hit:
                return hit, "Fast direct USB transfer without filling SD cards"

    elif key == "exposurecompensation":
        try:
            if abs(float(current or 0)) > 0.05:
                hit = next((c for c in choices if c.strip() in ("0", "0.0", "+0")), None)
                if hit:
                    return hit, "Neutral exposure compensation"
        except ValueError:
            pass

    return None, ""


_OPT_KEYS = ("imageformat", "iso", "aperture", "f-number", "whitebalance",
             "shutterspeed", "focusmode", "drivemode", "capturetarget", "exposurecompensation")


def optimize_camera_settings(station, *, roles: list[str] | None = None,
                             overrides: dict[str, dict[str, str]] | None = None,
                             apply: bool = False, sync_to_left: bool = False,
                             leaves: list[dict] | None = None) -> dict:
    """Inspect live camera settings & capture telemetry, build archival recommendations, and optionally apply them."""
    active = [r for r in (roles or list(station.s.active_roles())) if r in ROLES]
    latest_by_role: dict[str, dict] = {}
    for lf in (leaves or []):
        latest_by_role[lf["side"]] = lf

    plans: dict[str, dict] = {}
    changes: list[dict] = []
    blur_floor = float(getattr(station.s, "blur_threshold", 60.0) or 60.0)

    for role in active:
        cfg = station.s.cameras[role]
        plan: dict = {"role": role, "backend": cfg.backend, "port": cfg.port or "",
                      "editable": cfg.backend in ("gphoto2", "ptp") and bool(cfg.port),
                      "recommendations": [], "hints": [], "error": ""}
        lf = latest_by_role.get(role)
        if lf:
            plan["telemetry"] = {
                "leaf_number": lf["leaf_number"],
                "width": lf.get("width", 0),
                "height": lf.get("height", 0),
                "blur_score": lf.get("blur_score", -1),
                "mean_luma": lf.get("mean_luma", -1),
            }
            bs = lf.get("blur_score", -1)
            ml = lf.get("mean_luma", -1)
            if 0 <= bs < blur_floor:
                plan["hints"].append(f"Latest leaf blur score {bs} < {int(blur_floor)} — verify focus lock & stop aperture near f/8.")
            if 0 <= ml < 50:
                plan["hints"].append(f"Latest leaf is dark (luma {ml:.0f}/255) — raise cradle lamps, ISO 200, or slower shutter.")
            elif ml > 215:
                plan["hints"].append(f"Latest leaf has bright highlights (luma {ml:.0f}/255) — stop down aperture or use faster shutter.")

        if cfg.backend in ("gphoto2", "ptp") and cfg.port:
            ptp_ip = bool(cfg.ptp_ip and cfg.backend == "ptp")
            try:
                data = read_config_for(role, cfg, station)
            except (CameraError, Exception) as exc:
                plan["error"] = str(exc)
                plans[role] = plan
                continue
            by_key = {c["key"]: c for c in data.get("controls", [])}
            role_over = (overrides or {}).get(role) or {}
            for key in _OPT_KEYS:
                ctrl = by_key.get(key)
                if not ctrl:
                    continue
                current = ctrl.get("current", "")
                choices = ctrl.get("choices") or []
                rec, reason = _choose_archival_option(key, current, choices)
                target = role_over.get(key) if key in role_over else (rec or current)
                if not reason and target == current and key not in role_over:
                    continue
                need_change = bool(target and target != current)
                rec_entry = {
                    "key": key, "path": ctrl["path"], "label": ctrl.get("label", key),
                    "current": current, "recommended": target, "choices": choices,
                    "readonly": bool(ctrl.get("readonly")),
                    "reason": reason or ("Custom selection" if key in role_over else "Already optimal"),
                    "will_change": need_change and not bool(ctrl.get("readonly")),
                }
                if apply and need_change and not ctrl.get("readonly") and (not choices or target in choices):
                    write_camera_config(cfg.port, ctrl["path"], target, ptp_ip=ptp_ip)
                    changes.append({"role": role, "key": key, "label": rec_entry["label"],
                                    "from": current, "to": target})
                    rec_entry["current"] = target
                    rec_entry["will_change"] = False
                plan["recommendations"].append(rec_entry)
        elif cfg.backend == "v4l2":
            plan["hints"].append("USB video / v4l2 camera: lock AE/AF in OS camera utility if flickering; ensure full sensor resolution.")
        elif cfg.backend == "mobile":
            plan["hints"].append("Mobile browser camera: keep bright uniform cradle lighting & lock focus by tapping page center.")
        else:
            plan["hints"].append("Simulated camera active (no hardware settings to write).")
        plans[role] = plan

    parity = None
    if apply:
        if sync_to_left and "left" in active and station.s.cameras["left"].backend in ("gphoto2", "ptp") and station.s.cameras["left"].port:
            try:
                sync_res = sync_camera_configs(station, source_role="left")
                parity = sync_res.get("parity")
                for tgt, items_synced in (sync_res.get("synced") or {}).items():
                    for s_item in items_synced:
                        changes.append({"role": tgt, "key": s_item["key"], "label": s_item["label"],
                                        "from": "mismatch", "to": s_item["value"]})
            except (CameraError, RuntimeError):
                pass
        if parity is None:
            snap = pull_all_camera_configs(station)
            parity = check_camera_parity(station, snap, force=True)
    else:
        parity = check_camera_parity(station, getattr(station, "last_camera_configs", None), force=True)

    return {"ok": True, "applied": apply, "plans": plans, "changes": changes, "parity": parity}


def collect_diagnostics(station) -> dict:
    """Gather safe, read-only station diagnostics for local display and portal sync."""
    os_name = platform.system()
    try:
        disk_free_gb = round(shutil.disk_usage(station.root).free / (1024 ** 3), 2)
    except OSError:
        disk_free_gb = None
    books_dir = station.local_books_dir()
    outbox_count = sum(1 for p in books_dir.iterdir() if p.is_dir()) if books_dir.exists() else 0
    cam_statuses = {c["role"]: c for c in station.rig.status()}
    cameras = []
    for role, cfg in station.s.cameras.items():
        st = cam_statuses.get(role, {})
        detail = st.get("detail", "")
        cameras.append({
            "role": role,
            "backend": cfg.backend,
            "port": cfg.port or "",
            "rotation": cfg.rotation,
            "ok": bool(st.get("ok")),
            "model": st.get("model", ""),
            "detail": detail,
            "hint": "" if st.get("ok") else camera_troubleshoot_hint(cfg.backend, detail, os_name),
        })
    return {
        "os": f"{os_name} {platform.release()}",
        "arch": platform.machine(),
        "python": platform.python_version(),
        "gphoto2": gphoto2_version(),
        "opencv": importlib.util.find_spec("cv2") is not None,
        "disk_free_gb": disk_free_gb,
        "outbox_count": outbox_count,
        "repub_configured": bool(station.s.repub_url),
        "repub_url": station.s.repub_url,
        "cameras": cameras,
        "detected": getattr(station, "last_detected", None),
        "camera_configs": getattr(station, "last_camera_configs", None),
        "logs": station.log_buffer.recent() if hasattr(station, "log_buffer") else [],
    }
