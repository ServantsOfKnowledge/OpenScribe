#!/usr/bin/env bash
set -euo pipefail

# Host-side updater for SOK OpenScribe Station (Docker Compose & bare-metal).
# Usage:
#   ./scripts/update-station.sh                 # check remote + pull & rebuild/restart if newer
#   ./scripts/update-station.sh --check         # check remote commit only
#   ./scripts/update-station.sh --if-requested  # run only when data/update-request.json exists (for Portal/UI triggers)
#   ./scripts/update-station.sh --install-cron  # install a 2-minute cron watcher for Portal-triggered Docker rebuilds

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_DIR}"

BRANCH="${OPENSCRIBE_UPDATE_BRANCH:-main}"
MODE="apply"

case "${1:-}" in
  --check) MODE="check" ;;
  --if-requested) MODE="if_requested" ;;
  --install-cron) MODE="install_cron" ;;
  ""|--apply) MODE="apply" ;;
  -h|--help)
    sed -n '3,10p' "$0"
    exit 0
    ;;
  *)
    echo "Unknown option: $1" >&2
    exit 1
    ;;
esac

DATA_DIR="./data"
if [[ -f "${REPO_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_DIR}/.env"
  set +a
  DATA_DIR="${OPENSCRIBE_DATA_DIR:-./data}"
fi
[[ "${DATA_DIR}" = /* ]] || DATA_DIR="${REPO_DIR}/${DATA_DIR#./}"
REQ_FILE="${DATA_DIR}/update-request.json"
RES_FILE="${DATA_DIR}/update-result.json"

if [[ "${MODE}" == "install_cron" ]]; then
  LINE="*/2 * * * * ${REPO_DIR}/scripts/update-station.sh --if-requested >> ${DATA_DIR}/updater.log 2>&1"
  mkdir -p "${DATA_DIR}"
  (crontab -l 2>/dev/null | grep -v "update-station.sh --if-requested"; echo "${LINE}") | crontab -
  echo "Installed 2-minute watcher cron entry for OpenScribe Station:"
  echo "  ${LINE}"
  exit 0
fi

if [[ "${MODE}" == "if_requested" ]]; then
  if [[ ! -f "${REQ_FILE}" ]]; then
    exit 0
  fi
fi

if [[ ! -d "${REPO_DIR}/.git" ]]; then
  echo "Error: ${REPO_DIR} is not a git checkout." >&2
  exit 1
fi

LOCAL_SHA="$(git -c safe.directory=* rev-parse HEAD)"
git -c safe.directory=* fetch -q --force --tags origin "${BRANCH}"
REMOTE_SHA="$(git -c safe.directory=* rev-parse "origin/${BRANCH}")"
LOCAL_SHORT="$(git -c safe.directory=* rev-parse --short HEAD)"
REMOTE_SHORT="$(git -c safe.directory=* rev-parse --short "origin/${BRANCH}")"

echo "OpenScribe Station (${REPO_DIR})"
echo "  Local : ${LOCAL_SHORT} (${LOCAL_SHA})"
echo "  Remote: ${REMOTE_SHORT} (${REMOTE_SHA})"

if [[ "${MODE}" == "check" ]]; then
  if [[ "${LOCAL_SHA}" == "${REMOTE_SHA}" ]]; then
    echo "Status: up to date"
    exit 0
  fi
  echo "Status: update available (${LOCAL_SHORT} -> ${REMOTE_SHORT})"
  exit 0
fi

if [[ "${LOCAL_SHA}" != "${REMOTE_SHA}" ]]; then
  echo "Pulling fast-forward update from origin/${BRANCH}..."
  git -c safe.directory=* pull --ff-only --no-tags origin "${BRANCH}"
fi

NEW_SHA="$(git -c safe.directory=* rev-parse HEAD)"
NEW_SHORT="$(git -c safe.directory=* rev-parse --short HEAD)"
NEW_DATE="$(git -c safe.directory=* log -1 --format=%cI)"

# Persist data/build_info.json + .env build metadata so containers and native processes report exact commit
python3 - "${DATA_DIR}/build_info.json" "${NEW_SHORT}" "${NEW_SHA}" "${NEW_DATE}" "${BRANCH}" <<'PY'
import json, sys
from pathlib import Path
p, sha, full_sha, dt, br = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps({"commit": sha, "full_commit": full_sha, "committed_at": dt, "branch": br, "source": "updater"}, indent=2) + "\n", encoding="utf-8")
PY

# Refresh .env build metadata so Docker containers report exact running commit
if [[ -f "${REPO_DIR}/.env" ]]; then
  python3 - "${REPO_DIR}/.env" "${NEW_SHORT}" "${NEW_DATE}" <<'PY'
import sys
from pathlib import Path
env_path, sha, dt = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
lines = [l for l in env_path.read_text(encoding="utf-8").splitlines()
         if not l.startswith("OPENSCRIBE_BUILD_SHA=") and not l.startswith("OPENSCRIBE_BUILD_DATE=")]
lines.append(f"OPENSCRIBE_BUILD_SHA={sha}")
lines.append(f"OPENSCRIBE_BUILD_DATE={dt}")
env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
fi

# Restart systemd service in native mode, otherwise rebuild Docker container
if [[ "${OPENSCRIBE_DEPLOY_MODE:-}" == "native" ]] || (command -v systemctl >/dev/null 2>&1 && systemctl is-enabled openscribe.service >/dev/null 2>&1); then
  if [[ -x "${REPO_DIR}/.venv/bin/pip" ]] && git -c safe.directory=* diff --name-only "${LOCAL_SHA}" "${NEW_SHA}" 2>/dev/null | grep -Eq '^(requirements\.txt|pyproject\.toml)$'; then
    "${REPO_DIR}/.venv/bin/pip" install -q -r "${REPO_DIR}/requirements.txt" || true
  fi
  echo "Restarting native OpenScribe service at ${NEW_SHORT}..."
  if [[ "$(id -u)" -eq 0 ]]; then
    systemctl restart openscribe.service
  else
    sudo systemctl restart openscribe.service
  fi
elif command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1 && [[ -f "${REPO_DIR}/.env" ]]; then
  echo "Rebuilding and restarting OpenScribe container at ${NEW_SHORT}..."
  docker compose up -d --build
elif [[ -n "${OPENSCRIBE_RESTART_CMD:-}" ]]; then
  eval "${OPENSCRIBE_RESTART_CMD}"
fi

rm -f "${REQ_FILE}"
mkdir -p "${DATA_DIR}"
python3 - "${RES_FILE}" "${NEW_SHORT}" "${NEW_SHA}" "${NEW_DATE}" <<'PY'
import json, sys, time
from pathlib import Path
out = {
    "ok": True,
    "commit": sys.argv[2],
    "full_commit": sys.argv[3],
    "committed_at": sys.argv[4],
    "updated_at": time.time(),
    "completed_at": time.time(),
    "message": f"Updated station to {sys.argv[2]}",
}
Path(sys.argv[1]).write_text(json.dumps(out, indent=2), encoding="utf-8")
PY

echo "OpenScribe Station updated to ${NEW_SHORT}."
