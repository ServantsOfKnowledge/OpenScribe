"""Release detection, version reporting, and safe self-update for OpenScribe stations."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_GITHUB_REPO = "ServantsOfKnowledge/OpenScribe"
DEFAULT_BRANCH = "main"


def _run_git(repo_dir: Path, args: list[str], timeout: float = 15.0) -> str | None:
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return None


def _deploy_mode(repo_dir: Path) -> str:
    if Path("/.dockerenv").exists():
        return "docker"
    if (repo_dir / ".git").exists():
        return "git"
    return "package"


def current_build_info(
    repo_dir: Path,
    data_dir: Path,
    *,
    fallback_version: str = "openscribe-0.2",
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
    else:
        for cand in (repo_dir / "BUILD_INFO.json", data_dir / "build_info.json"):
            if cand.exists():
                try:
                    info = json.loads(cand.read_text(encoding="utf-8"))
                    commit = commit or str(info.get("commit") or "")
                    full_commit = full_commit or str(info.get("full_commit") or "")
                    committed_at = committed_at or str(info.get("committed_at") or "")
                    tag = tag or str(info.get("tag") or "")
                    branch = str(info.get("branch") or branch)
                except Exception:
                    pass

    if not commit and full_commit:
        commit = full_commit[:7]

    # Check if host updater completed a Docker rebuild cleanly
    res_file = data_dir / "update-result.json"
    if res_file.exists():
        try:
            rinfo = json.loads(res_file.read_text(encoding="utf-8"))
            if rinfo.get("commit") and not has_git and not commit:
                commit = str(rinfo["commit"])[:12]
        except Exception:
            pass

    return {
        "version": tag or fallback_version,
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
        "pending_request": req_p.exists(),
    }
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                base.update(loaded)
        except Exception:
            pass
    base["pending_request"] = req_p.exists()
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
    source = ""
    err = ""

    if (repo_dir / ".git").exists():
        head_out = _run_git(repo_dir, ["ls-remote", "origin", f"refs/heads/{branch}"], timeout=15.0)
        if head_out:
            latest_full = head_out.split()[0].strip()
            latest_short = latest_full[:7]
            source = "git"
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
    if latest_full:
        avail = bool(cur_full and not _commits_match(cur_full, latest_full))
        state_name = "update_available" if avail else "up_to_date"
        msg = (
            f"Update available: {latest_tag or latest_short} (current {current.get('commit') or current.get('version')})"
            if avail
            else f"Up to date at {current.get('commit') or current.get('version')}"
        )
    else:
        avail = False
        state_name = "error" if err else "idle"
        msg = err or "Unable to reach release source"

    out = {
        **(load_update_state(data_dir) if data_dir else {}),
        "state": state_name,
        "latest_version": latest_tag or latest_short or current.get("version", ""),
        "latest_commit": latest_short,
        "latest_full_commit": latest_full,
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
    fallback_version: str = "openscribe-0.2",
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
        ["git", "-C", str(repo_dir), "fetch", "origin", "--tags"],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if fetch.returncode != 0:
        msg = (fetch.stderr or fetch.stdout).strip() or "git fetch failed"
        st.update({"state": "error", "message": msg})
        save_update_state(data_dir, st)
        return {"ok": False, "changed": False, "error": msg, "build": cur, "update_state": st}

    pull = subprocess.run(
        ["git", "-C", str(repo_dir), "pull", "--ff-only", "origin", branch],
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
    if changed and req_txt.exists():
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
        "message": (
            f"Updated {prev_commit or 'local'} → {new_build.get('commit')}. Restart process to load new code."
            if changed else f"Already up to date at {new_build.get('commit')}"
        ),
    }
    save_update_state(data_dir, st)

    if changed and restart:
        restart_cmd = os.environ.get(f"{env_prefix}_RESTART_CMD", "").strip()
        if restart_cmd:
            subprocess.Popen(restart_cmd, shell=True)
    return {"ok": True, "changed": changed, "previous_commit": prev_commit, "build": new_build, "update_state": st}
