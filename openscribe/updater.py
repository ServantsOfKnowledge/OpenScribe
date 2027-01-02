"""Release detection, version reporting, and safe self-update for OpenScribe stations."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

DEFAULT_GITHUB_REPO = "ServantsOfKnowledge/OpenScribe"
DEFAULT_BRANCH = "main"
_PROCESS_BOOT_ID = uuid.uuid4().hex[:12]


def _run_git(repo_dir: Path, args: list[str], timeout: float = 15.0) -> str | None:
    try:
        res = subprocess.run(
            ["git", "-c", "safe.directory=*", "-C", str(repo_dir), *args],
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return None


def _resolve_git_dir(repo_dir: Path) -> Path | None:
    dot_git = repo_dir / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            first = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
            if first.startswith("gitdir:"):
                gd = Path(first[7:].strip())
                return gd if gd.is_absolute() else (repo_dir / gd).resolve()
        except Exception:
            pass
    return None


def _read_git_head(repo_dir: Path) -> dict:
    """Pure-Python `.git/HEAD` & refs reader when git CLI fails (ownership, missing git)."""
    gdir = _resolve_git_dir(repo_dir)
    if not gdir:
        return {}
    head = gdir / "HEAD"
    if not head.exists():
        return {}
    try:
        raw = head.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return {}
    full = ""
    branch = ""
    if raw.startswith("ref:"):
        ref = raw[4:].strip()
        if ref.startswith("refs/heads/"):
            branch = ref[len("refs/heads/"):]
        ref_file = gdir / ref
        if ref_file.is_file():
            try:
                full = ref_file.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                pass
        if not full:
            packed = gdir / "packed-refs"
            if packed.is_file():
                try:
                    for line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
                        if not line or line.startswith(("#", "^")):
                            continue
                        parts = line.split(" ", 1)
                        if len(parts) == 2 and parts[1].strip() == ref:
                            full = parts[0].strip()
                            break
                except Exception:
                    pass
    elif len(raw) >= 7 and all(c in "0123456789abcdefABCDEF" for c in raw):
        full = raw
    return {"commit": full[:7] if full else "", "full_commit": full, "branch": branch}


def _deploy_mode(repo_dir: Path) -> str:
    if Path("/.dockerenv").exists():
        return "docker"
    if (repo_dir / ".git").exists():
        return "git"
    return "package"


def parse_release_label(text: str) -> str:
    """Parse `vX.Y.Z · Codename` from python config/app source text."""
    src = str(text or "")
    vm = re.search(r'(?:APP_VERSION|RELEASE_VERSION)\s*=\s*["\']([^"\']+)["\']', src)
    cm = re.search(r'RELEASE_CODENAME\s*=\s*["\']([^"\']+)["\']', src)
    if not vm:
        return ""
    ver = vm.group(1).strip().lstrip("v")
    code = cm.group(1).strip() if cm else ""
    return f"v{ver} · {code}" if code else f"v{ver}"


def current_build_info(
    repo_dir: Path,
    data_dir: Path,
    *,
    fallback_version: str = "v0.4.1 · Takshashila",
    env_prefix: str = "OPENSCRIBE",
) -> dict:
    """Return current running version, commit SHA, timestamp, and deployment mode."""
    repo_dir = Path(repo_dir)
    data_dir = Path(data_dir)
    mode = _deploy_mode(repo_dir)
    has_git = (repo_dir / ".git").exists()

    commit = os.environ.get(f"{env_prefix}_BUILD_SHA", "").strip()
    full_commit = os.environ.get(f"{env_prefix}_BUILD_FULL_SHA", "").strip()
    committed_at = os.environ.get(f"{env_prefix}_BUILD_DATE", "").strip()
    tag = os.environ.get(f"{env_prefix}_BUILD_TAG", "").strip()
    branch = os.environ.get(f"{env_prefix}_BUILD_BRANCH", "").strip() or DEFAULT_BRANCH

    if has_git:
        g_short = _run_git(repo_dir, ["rev-parse", "--short", "HEAD"])
        g_full = _run_git(repo_dir, ["rev-parse", "HEAD"])
        g_date = _run_git(repo_dir, ["log", "-1", "--format=%cI"])
        g_branch = _run_git(repo_dir, ["rev-parse", "--abbrev-ref", "HEAD"])
        g_tag = _run_git(repo_dir, ["describe", "--tags", "--exact-match", "HEAD"])
        if g_short:
            commit = g_short
        if g_full:
            full_commit = g_full
        if g_date:
            committed_at = g_date
        if g_branch and g_branch != "HEAD":
            branch = g_branch
        if g_tag:
            tag = g_tag
        if not commit:
            parsed = _read_git_head(repo_dir)
            commit = parsed.get("commit") or commit
            full_commit = full_commit or parsed.get("full_commit") or ""
            branch = parsed.get("branch") or branch

    # Baked Docker BUILD_INFO.json from git buildmeta overrides stale .env BUILD_SHA if needed
    baked = repo_dir / "BUILD_INFO.json"
    if baked.exists():
        try:
            binfo = json.loads(baked.read_text(encoding="utf-8"))
            if isinstance(binfo, dict) and binfo.get("commit"):
                if mode == "docker" and binfo.get("source") == "docker-build" and binfo.get("full_commit"):
                    commit = str(binfo["commit"])
                    full_commit = str(binfo["full_commit"])
                else:
                    commit = commit or str(binfo.get("commit") or "")
                    full_commit = full_commit or str(binfo.get("full_commit") or "")
                committed_at = committed_at or str(binfo.get("committed_at") or "")
                tag = tag or str(binfo.get("tag") or "")
                branch = str(binfo.get("branch") or branch)
        except Exception:
            pass

    # Fall back to runtime data build_info.json, update-result.json, or .env on host
    for cand in (data_dir / "build_info.json", data_dir / "update-result.json"):
        if cand.exists():
            try:
                info = json.loads(cand.read_text(encoding="utf-8"))
                if not isinstance(info, dict):
                    continue
                commit = commit or str(info.get("commit") or "")
                full_commit = full_commit or str(info.get("full_commit") or "")
                committed_at = committed_at or str(info.get("committed_at") or "")
                tag = tag or str(info.get("tag") or "")
                branch = str(info.get("branch") or branch)
            except Exception:
                pass

    if not commit:
        env_file = repo_dir / ".env"
        if env_file.is_file():
            try:
                for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith(f"{env_prefix}_BUILD_SHA="):
                        val = line.split("=", 1)[1].strip().strip("\"'")
                        if val:
                            commit = val
                    elif not committed_at and line.startswith(f"{env_prefix}_BUILD_DATE="):
                        committed_at = line.split("=", 1)[1].strip().strip("\"'")
            except Exception:
                pass

    if not commit and full_commit:
        commit = full_commit[:7]

    code_ver = ""
    cfg_py = repo_dir / "openscribe" / "config.py"
    if cfg_py.is_file():
        try:
            code_ver = parse_release_label(cfg_py.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            pass

    return {
        "version": code_ver or tag or fallback_version,
        "commit": commit,
        "full_commit": full_commit or commit,
        "branch": branch,
        "tag": tag,
        "committed_at": committed_at,
        "deploy_mode": mode,
        "can_self_update": has_git or mode == "docker",
        "in_docker": mode == "docker",
    }


def load_update_state(data_dir: Path) -> dict:
    p = Path(data_dir) / "update_state.json"
    req_p = Path(data_dir) / "update-request.json"
    restart_req_p = Path(data_dir) / "restart-request.json"
    res_p = Path(data_dir) / "update-result.json"
    base = {
        "state": "idle",
        "latest_version": "",
        "latest_commit": "",
        "latest_full_commit": "",
        "last_checked": None,
        "last_updated": None,
        "update_available": False,
        "message": "",
        "pending_request": req_p.exists() or restart_req_p.exists(),
    }
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base.update(loaded)
        except Exception:
            pass
    base["pending_request"] = req_p.exists() or restart_req_p.exists()
    repo_dir = Path(__file__).resolve().parent.parent
    try:
        cur_info = current_build_info(repo_dir, data_dir)
    except Exception:
        cur_info = {}
    cur_commit = str(cur_info.get("commit") or "").strip()
    if (
        base.get("state") in ("updated_restart_required", "restarting")
        and base.get("process_boot_id")
        and base.get("process_boot_id") != _PROCESS_BOOT_ID
        and not base["pending_request"]
    ):
        commit = cur_commit or str(base.get("latest_commit") or "").strip()
        base["state"] = "up_to_date"
        base["update_available"] = False
        base["process_boot_id"] = _PROCESS_BOOT_ID
        base["latest_version"] = str(cur_info.get("version") or base.get("latest_version") or "")
        base["latest_commit"] = commit
        base["message"] = f"Service restarted cleanly{f' at {commit}' if commit else ''}."
        try:
            save_update_state(data_dir, base)
        except Exception:
            pass
    elif (
        cur_commit
        and base.get("state") in ("up_to_date", "idle")
        and not base.get("update_available")
        and not base["pending_request"]
        and base.get("latest_commit")
        and not _commits_match(cur_commit, str(base.get("latest_commit") or ""))
        and base.get("process_boot_id") != _PROCESS_BOOT_ID
    ):
        base["state"] = "up_to_date"
        base["latest_version"] = str(cur_info.get("version") or "")
        base["latest_commit"] = cur_commit
        base["latest_full_commit"] = str(cur_info.get("full_commit") or cur_commit)
        base["process_boot_id"] = _PROCESS_BOOT_ID
        base["message"] = f"Up to date: {base['latest_version']} ({cur_commit})"
        try:
            save_update_state(data_dir, base)
        except Exception:
            pass
    if res_p.exists():
        try:
            res = json.loads(res_p.read_text(encoding="utf-8"))
            if isinstance(res, dict):
                base["last_host_result"] = res
                if res.get("updated_at") and (base.get("last_updated") or 0) < float(res["updated_at"]):
                    base["last_updated"] = float(res["updated_at"])
                    if not req_p.exists():
                        base["state"] = "up_to_date" if res.get("ok") else "error"
                        base["update_available"] = False
                        base["message"] = str(res.get("message") or base.get("message") or "")
        except Exception:
            pass
    return base


def public_update_summary(data_dir: Path) -> dict:
    """Return safe update availability status for header indicators across all user roles."""
    st = load_update_state(data_dir)
    state = str(st.get("state") or "idle")
    return {
        "update_available": bool(st.get("update_available")),
        "restart_required": state == "updated_restart_required",
        "pending_request": bool(st.get("pending_request")),
        "state": state,
        "latest_version": str(st.get("latest_version") or ""),
        "latest_commit": str(st.get("latest_commit") or ""),
        "message": str(st.get("message") or ""),
    }


def save_update_state(data_dir: Path, state: dict) -> dict:
    p = Path(data_dir) / "update_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return state


def _commits_match(a: str, b: str) -> bool:
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def check_remote_release(
    repo_dir: Path,
    current: dict,
    *,
    github_repo: str = DEFAULT_GITHUB_REPO,
    branch: str = DEFAULT_BRANCH,
    token: str = "",
    data_dir: Path | None = None,
) -> dict:
    """Inspect origin git refs or GitHub Releases API to detect newer commits/releases."""
    repo_dir = Path(repo_dir)
    now = time.time()
    latest_full = ""
    latest_short = ""
    latest_tag = ""
    remote_code_ver = ""
    commits_ahead = None
    source = ""
    err = ""

    if (repo_dir / ".git").exists():
        head_out = _run_git(repo_dir, ["ls-remote", "origin", f"refs/heads/{branch}"], timeout=15.0)
        if head_out:
            latest_full = head_out.split()[0].strip()
            latest_short = latest_full[:7]
            source = "git"
            _run_git(repo_dir, ["fetch", "--quiet", "--no-tags", "origin", branch], timeout=15.0)
            cfg_txt = _run_git(repo_dir, ["show", f"origin/{branch}:openscribe/config.py"], timeout=10.0)
            if cfg_txt:
                remote_code_ver = parse_release_label(cfg_txt)
            ahead_s = _run_git(repo_dir, ["rev-list", "--count", f"HEAD..origin/{branch}"], timeout=10.0)
            if ahead_s and ahead_s.isdigit():
                commits_ahead = int(ahead_s)
            tags_out = _run_git(repo_dir, ["ls-remote", "--tags", "--sort=-v:refname", "origin"], timeout=15.0)
            if tags_out:
                for line in tags_out.splitlines():
                    parts = line.split("\t")
                    if len(parts) == 2 and not parts[1].endswith("^{}"):
                        latest_tag = parts[1].removeprefix("refs/tags/")
                        break
        else:
            err = "Could not query git origin remote"

    if not latest_full:
        gh_tok = token or os.environ.get("OPENSCRIBE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "OpenScribe-Updater"}
        if gh_tok:
            headers["Authorization"] = f"Bearer {gh_tok}"
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{github_repo}/commits/{branch}",
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                cdata = json.loads(resp.read().decode("utf-8"))
            latest_full = str(cdata.get("sha") or "")
            latest_short = latest_full[:7]
            source = "github"
        except Exception as exc:
            err = err or f"GitHub check skipped/offline ({exc})"

        try:
            req_cfg = urllib.request.Request(
                f"https://api.github.com/repos/{github_repo}/contents/openscribe/config.py?ref={branch}",
                headers={**headers, "Accept": "application/vnd.github.raw+json"},
            )
            with urllib.request.urlopen(req_cfg, timeout=6.0) as resp_c:
                remote_code_ver = parse_release_label(resp_c.read().decode("utf-8", errors="replace"))
        except Exception:
            pass

        try:
            req_r = urllib.request.Request(
                f"https://api.github.com/repos/{github_repo}/releases/latest",
                headers=headers,
            )
            with urllib.request.urlopen(req_r, timeout=6.0) as resp_r:
                rdata = json.loads(resp_r.read().decode("utf-8"))
            latest_tag = str(rdata.get("tag_name") or latest_tag)
        except Exception:
            pass

    cur_full = current.get("full_commit") or current.get("commit") or ""
    up_ver = remote_code_ver or latest_tag or latest_short or current.get("version", "")
    if latest_full:
        avail = bool(cur_full and not _commits_match(cur_full, latest_full))
        state_name = "update_available" if avail else "up_to_date"
        ahead_txt = f", {commits_ahead} commit{'s' if commits_ahead == 1 else 's'} ahead" if commits_ahead else ""
        msg = (
            f"Upcoming update: {up_ver} ({latest_short}{ahead_txt}) · Current: {current.get('version')} ({current.get('commit') or 'local'})"
            if avail
            else f"Up to date: {current.get('version')} ({current.get('commit') or 'local'})"
        )
    else:
        avail = False
        state_name = "error" if err else "idle"
        msg = err or "Unable to reach release source"

    out = {
        **(load_update_state(data_dir) if data_dir else {}),
        "state": state_name,
        "latest_version": up_ver,
        "latest_commit": latest_short,
        "latest_full_commit": latest_full,
        "commits_ahead": commits_ahead,
        "last_checked": now,
        "update_available": avail,
        "source": source,
        "message": msg,
    }
    if data_dir is not None:
        save_update_state(data_dir, out)
    return out


def apply_update(
    repo_dir: Path,
    data_dir: Path,
    *,
    branch: str = DEFAULT_BRANCH,
    trigger: str = "manual",
    requested_by: str = "",
    target_commit: str = "",
    fallback_version: str = "v0.4.1 · Takshashila",
    env_prefix: str = "OPENSCRIBE",
    restart: bool = False,
) -> dict:
    """Apply an update directly in a git checkout, or queue a rebuild request for Docker hosts."""
    repo_dir = Path(repo_dir)
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    cur = current_build_info(repo_dir, data_dir, fallback_version=fallback_version, env_prefix=env_prefix)
    now = time.time()

    if target_commit and _commits_match(cur.get("full_commit") or cur.get("commit", ""), target_commit):
        st = {
            **load_update_state(data_dir),
            "state": "up_to_date",
            "update_available": False,
            "last_checked": now,
            "message": f"Already running target {cur.get('commit')}",
        }
        save_update_state(data_dir, st)
        return {"ok": True, "changed": False, "build": cur, "update_state": st}

    # Inside Docker without .git: write host-watched update-request.json cleanly
    if not (repo_dir / ".git").exists():
        if _deploy_mode(repo_dir) == "package":
            pkg_dir = Path(__file__).resolve().parent
            if os.access(pkg_dir, os.W_OK) and target_commit:
                url = f"https://github.com/{DEFAULT_GITHUB_REPO}/archive/{target_commit}.tar.gz"
                pip_res = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--upgrade", "--no-deps", url],
                    capture_output=True, text=True, timeout=180,
                )
                if pip_res.returncode == 0:
                    st = {
                        **load_update_state(data_dir),
                        "state": "updated_restart_required",
                        "latest_commit": target_commit[:7],
                        "latest_full_commit": target_commit,
                        "last_checked": now,
                        "last_updated": now,
                        "update_available": False,
                        "process_boot_id": _PROCESS_BOOT_ID,
                        "message": f"Updated package to {target_commit[:7]}. Restart station to load new code.",
                    }
                    save_update_state(data_dir, st)
                    if restart:
                        schedule_service_restart(
                            data_dir, repo_dir=repo_dir, env_prefix=env_prefix,
                            requested_by=requested_by, trigger=trigger, delay_s=2.0,
                        )
                        st = load_update_state(data_dir)
                    return {"ok": True, "changed": True, "previous_commit": cur.get("commit", ""), "build": cur, "update_state": st}
            msg = "Standalone package install cannot pull git; upgrade via pip/installer or Portal /packages/."
            st = {**load_update_state(data_dir), "state": "error", "message": msg}
            save_update_state(data_dir, st)
            return {"ok": False, "changed": False, "error": msg, "build": cur, "update_state": st}

        req_file = data_dir / "update-request.json"
        req_payload = {
            "requested_at": now,
            "requested_by": requested_by,
            "trigger": trigger,
            "target_commit": target_commit,
            "branch": branch,
            "current_commit": cur.get("commit", ""),
        }
        tmp = req_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(req_payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(req_file)
        st = {
            **load_update_state(data_dir),
            "state": "queued_host_update",
            "pending_request": True,
            "message": f"Update queued for host Docker updater ({target_commit or branch}).",
        }
        save_update_state(data_dir, st)
        return {"ok": True, "changed": False, "queued_for_host": True, "build": cur, "update_state": st}

    # Direct git checkout update
    prev_commit = cur.get("commit", "")
    st = load_update_state(data_dir)
    st.update({"state": "updating", "message": "Fetching updates from git origin…"})
    save_update_state(data_dir, st)

    fetch = subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "fetch", "--force", "--tags", "origin", branch],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if fetch.returncode != 0:
        msg = (fetch.stderr or fetch.stdout).strip() or "git fetch failed"
        st.update({"state": "error", "message": msg})
        save_update_state(data_dir, st)
        return {"ok": False, "changed": False, "error": msg, "build": cur, "update_state": st}

    pull = subprocess.run(
        ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "pull", "--ff-only", "--no-tags", "origin", branch],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if pull.returncode != 0:
        msg = (pull.stderr or pull.stdout).strip() or "git pull --ff-only failed"
        st.update({"state": "error", "message": msg})
        save_update_state(data_dir, st)
        return {"ok": False, "changed": False, "error": msg, "build": cur, "update_state": st}

    new_build = current_build_info(repo_dir, data_dir, fallback_version=fallback_version, env_prefix=env_prefix)
    changed = bool(new_build.get("commit") and new_build.get("commit") != prev_commit)
    req_txt = repo_dir / "requirements.txt"
    deps_changed = False
    if changed and req_txt.exists():
        if prev_commit:
            diff_res = subprocess.run(
                ["git", "-c", "safe.directory=*", "-C", str(repo_dir), "diff", "--name-only", prev_commit, "HEAD"],
                capture_output=True, text=True, timeout=15,
            )
            if diff_res.returncode == 0:
                changed_files = {ln.strip() for ln in (diff_res.stdout or "").splitlines() if ln.strip()}
                deps_changed = bool({"requirements.txt", "pyproject.toml"} & changed_files)
            else:
                deps_changed = True
        else:
            deps_changed = True
    if deps_changed:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", "-r", str(req_txt)],
            capture_output=True, text=True, timeout=120,
        )

    st = {
        **load_update_state(data_dir),
        "state": "updated_restart_required" if changed else "up_to_date",
        "latest_version": new_build.get("version", ""),
        "latest_commit": new_build.get("commit", ""),
        "latest_full_commit": new_build.get("full_commit", ""),
        "last_checked": now,
        "last_updated": now if changed else st.get("last_updated"),
        "update_available": False,
        "process_boot_id": _PROCESS_BOOT_ID if changed else None,
        "message": (
            f"Updated {prev_commit or 'local'} → {new_build.get('commit')}. Restart process to load new code."
            if changed else f"Already up to date at {new_build.get('commit')}"
        ),
    }
    save_update_state(data_dir, st)

    if changed and restart:
        schedule_service_restart(
            data_dir,
            repo_dir=repo_dir,
            env_prefix=env_prefix,
            requested_by=requested_by,
            trigger=trigger,
            delay_s=2.0,
        )
        st = load_update_state(data_dir)
    return {"ok": True, "changed": changed, "previous_commit": prev_commit, "build": new_build, "update_state": st}


def mark_restarting(data_dir: Path, *, requested_by: str = "", trigger: str = "manual") -> dict:
    """Persist 'restarting' state before syncing or shutting down the process."""
    st = {
        **load_update_state(data_dir),
        "state": "restarting",
        "restart_requested_at": time.time(),
        "restart_requested_by": requested_by,
        "restart_trigger": trigger,
        "process_boot_id": _PROCESS_BOOT_ID,
        "message": "Service restart initiated…",
    }
    return save_update_state(data_dir, st)


def schedule_service_restart(
    data_dir: Path,
    *,
    repo_dir: Path | None = None,
    env_prefix: str = "OPENSCRIBE",
    requested_by: str = "",
    trigger: str = "manual",
    delay_s: float = 1.0,
    _exit_fn=None,
) -> dict:
    """Schedule a graceful non-blocking service restart after returning HTTP/sync responses."""
    data_dir = Path(data_dir)
    repo_dir = Path(repo_dir) if repo_dir else data_dir.parent
    st = mark_restarting(data_dir, requested_by=requested_by, trigger=trigger)
    restart_cmd = os.environ.get(f"{env_prefix}_RESTART_CMD", "").strip()
    disabled = os.environ.get(f"{env_prefix}_DISABLE_SELF_EXIT", "") == "1" or (
        _exit_fn is None and "pytest" in sys.modules
    )

    def _do_restart() -> None:
        if restart_cmd:
            subprocess.Popen(restart_cmd, shell=True)
            return
        if _exit_fn is not None:
            _exit_fn()
            return
        if disabled:
            return
        in_docker = Path("/.dockerenv").exists()
        under_systemd = bool(os.environ.get("INVOCATION_ID") or os.environ.get("NOTIFY_SOCKET"))
        if not in_docker and not under_systemd and sys.argv:
            relaunch = (
                "import os, subprocess, sys, time; "
                "pid = int(sys.argv[1]); cmd = sys.argv[2:]; "
                "deadline = time.time() + 12.0;\n"
                "while time.time() < deadline:\n"
                "    try:\n"
                "        os.kill(pid, 0)\n"
                "    except ProcessLookupError:\n"
                "        break\n"
                "    except Exception:\n"
                "        break\n"
                "    time.sleep(0.2)\n"
                "subprocess.Popen(cmd, start_new_session=True)"
            )
            try:
                subprocess.Popen(
                    [sys.executable, "-c", relaunch, str(os.getpid()), sys.executable, *sys.argv],
                    close_fds=True,
                )
            except Exception:
                pass
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except Exception:
            os._exit(0)

    mode = "command" if restart_cmd else ("test_hook" if _exit_fn is not None else "signal")
    if delay_s <= 0:
        _do_restart()
    else:
        t = threading.Timer(float(delay_s), _do_restart)
        t.daemon = True
        t.start()
    return {"ok": True, "mode": mode, "delay_s": delay_s, "update_state": st}
