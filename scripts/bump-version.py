#!/usr/bin/env python3
"""Bump OpenScribe & OpenScribe-Portal version numbers cleanly (supports patch e.g. 0.4.1, minor, or major).

Usage:
  python3 scripts/bump-version.py 0.4.1
  python3 scripts/bump-version.py --patch
  python3 scripts/bump-version.py 0.5.0 --codename Ashoka
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

STATION_ROOT = Path(__file__).resolve().parent.parent
PORTAL_ROOT = STATION_ROOT.parent / "OpenScribe-Portal"


def _read_current(cfg_path: Path) -> tuple[str, str]:
    txt = cfg_path.read_text(encoding="utf-8")
    vm = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', txt)
    cm = re.search(r'RELEASE_CODENAME\s*=\s*"([^"]+)"', txt)
    return (vm.group(1) if vm else "0.4.0"), (cm.group(1) if cm else "Takshashila")


def _next_semver(cur: str, part: str) -> str:
    nums = [int(x) for x in cur.lstrip("v").split(".")]
    while len(nums) < 3:
        nums.append(0)
    if part == "major":
        return f"{nums[0] + 1}.0.0"
    if part == "minor":
        return f"{nums[0]}.{nums[1] + 1}.0"
    return f"{nums[0]}.{nums[1]}.{nums[2] + 1}"


def _sub_file(path: Path, replacements: list[tuple[str, str]]) -> bool:
    if not path.is_file():
        return False
    orig = path.read_text(encoding="utf-8")
    txt = orig
    for pat, repl in replacements:
        txt = re.sub(pat, repl, txt, flags=re.MULTILINE)
    if txt != orig:
        path.write_text(txt, encoding="utf-8")
        return True
    return False


def main() -> None:
    p = argparse.ArgumentParser(description="Bump SemVer (patch/minor/major) across OpenScribe & OpenScribe-Portal")
    p.add_argument("version", nargs="?", default="", help="Explicit SemVer e.g. 0.4.1")
    p.add_argument("--patch", action="store_true", help="Increment patch segment (X.Y.Z+1)")
    p.add_argument("--minor", action="store_true", help="Increment minor segment (X.Y+1.0)")
    p.add_argument("--major", action="store_true", help="Increment major segment (X+1.0.0)")
    p.add_argument("--codename", default="", help="Optional new codename (keeps current codename for patch releases)")
    args = p.parse_args()

    cur_ver, cur_code = _read_current(STATION_ROOT / "openscribe" / "config.py")
    if args.version:
        new_ver = args.version.strip().lstrip("v")
    elif args.major:
        new_ver = _next_semver(cur_ver, "major")
    elif args.minor:
        new_ver = _next_semver(cur_ver, "minor")
    else:
        new_ver = _next_semver(cur_ver, "patch")
    if not re.match(r"^\d+\.\d+\.\d+$", new_ver):
        raise SystemExit(f"Expected X.Y.Z SemVer, got {new_ver!r}")

    new_code = args.codename.strip() or cur_code
    new_label = f"v{new_ver} · {new_code}"
    old_label_re = r"v\d+\.\d+\.\d+\s*·\s*[^\"'\n]+"

    changed = []
    targets: list[tuple[Path, list[tuple[str, str]]]] = [
        (STATION_ROOT / "openscribe" / "config.py", [
            (r'(APP_VERSION\s*=\s*")[^"]+(")', rf"\g<1>{new_ver}\g<2>"),
            (r'(RELEASE_CODENAME\s*=\s*")[^"]+(")', rf"\g<1>{new_code}\g<2>"),
        ]),
        (STATION_ROOT / "pyproject.toml", [
            (r'^(version\s*=\s*")[^"]+(")', rf"\g<1>{new_ver}\g<2>"),
        ]),
        (STATION_ROOT / "scripts" / "install.sh", [
            (r'^(APP_VERSION=")[^"]+(")', rf"\g<1>{new_ver}\g<2>"),
        ]),
        (STATION_ROOT / "scripts" / "install.ps1", [
            (r'^(\$AppVersion\s*=\s*")[^"]+(")', rf"\g<1>{new_ver}\g<2>"),
        ]),
        (STATION_ROOT / "openscribe" / "updater.py", [
            (rf'(fallback_version:\s*str\s*=\s*"){old_label_re}(")', rf"\g<1>{new_label}\g<2>"),
        ]),
        (STATION_ROOT / "openscribe" / "static" / "index.html", [
            (rf"(\|\|\s*'){old_label_re}(';\s*$)", rf"\g<1>{new_label}\g<2>"),
        ]),
    ]
    if PORTAL_ROOT.is_dir():
        targets.extend([
            (PORTAL_ROOT / "portal" / "app.py", [
                (r'^(RELEASE_VERSION\s*=\s*")[^"]+(")', rf"\g<1>{new_ver}\g<2>"),
                (r'^(RELEASE_CODENAME\s*=\s*")[^"]+(")', rf"\g<1>{new_code}\g<2>"),
            ]),
            (PORTAL_ROOT / "portal" / "updater.py", [
                (rf'(fallback_version:\s*str\s*=\s*"){old_label_re}(")', rf"\g<1>{new_label}\g<2>"),
            ]),
            (PORTAL_ROOT / "portal" / "service.py", [
                (rf'(version\s+or\s+"){old_label_re}(")', rf"\g<1>{new_label}\g<2>"),
            ]),
        ])

    for path, reps in targets:
        if _sub_file(path, reps):
            changed.append(str(path))
    print(f"Bumped {cur_ver} · {cur_code} -> {new_label}")
    for c in changed:
        print(f"  updated {c}")


if __name__ == "__main__":
    main()
