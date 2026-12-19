#!/usr/bin/env bash
# Deploy an SOK OpenScribe capture station (Docker preferred on Linux; auto-warns on macOS USB bottleneck).
# Usage:
#   ./scripts/install-station.sh --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM
#   ./scripts/install-station.sh --mode native      # recommended on macOS for USB DSLRs
#   ./scripts/install-station.sh --mode docker --usb

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

MODE="auto"          # auto | docker | native
USB_PASSTHROUGH="auto" # auto | 1 | 0
PORT=8001
HTTPS_PORT=8443
DATA_DIR="./data"
BOOKS_DIR="./scribe_books"
PORTAL_URL=""
ENROLL_CODE=""
SKIP_DOCKER_INSTALL=0
NO_START=0

usage() {
  cat <<'EOF'
SOK OpenScribe Station Installer

Options:
  --mode <auto|docker|native>  Deployment mode (default: auto; prefers Docker on Linux, warns on macOS USB DSLRs)
  --portal <url>               Central OpenScribe-Portal URL (optional auto-enroll on first run)
  --code <enroll-code>         One-time enrollment code from Portal (requires --portal)
  --port <port>                HTTP station UI port (default: 8001)
  --https-port <port>          LAN HTTPS port for mobile phone cameras (default: 8443)
  --data-dir <path>            Persistent station data folder (default: ./data)
  --books-dir <path>           Offline fallback scribe_books folder (default: ./scribe_books)
  --usb / --no-usb             Force USB DSLR passthrough on/off in Docker (default: auto-detect Linux /dev/bus/usb)
  --skip-docker-install        Do not attempt to install Docker automatically if missing
  --no-start                   Write configuration and exit without launching the station
  -h, --help                   Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode) MODE="${2:-auto}"; shift 2 ;;
    --portal) PORTAL_URL="${2:-}"; shift 2 ;;
    --code) ENROLL_CODE="${2:-}"; shift 2 ;;
    --port) PORT="${2:-8001}"; shift 2 ;;
    --https-port) HTTPS_PORT="${2:-8443}"; shift 2 ;;
    --data-dir) DATA_DIR="${2:-./data}"; shift 2 ;;
    --books-dir) BOOKS_DIR="${2:-./scribe_books}"; shift 2 ;;
    --usb) USB_PASSTHROUGH=1; shift ;;
    --no-usb) USB_PASSTHROUGH=0; shift ;;
    --skip-docker-install) SKIP_DOCKER_INSTALL=1; shift ;;
    --no-start) NO_START=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

cd "${REPO_DIR}"
OS="$(uname -s)"

if [[ "${OS}" == "Darwin" && "${MODE}" == "docker" ]]; then
  echo "Warning [macOS Docker Bottleneck]: Docker Desktop for macOS runs inside a VM and cannot pass USB DSLRs (gphoto2) into containers." >&2
  echo "  -> Use '--mode native' for Sony/Canon USB DSLRs on macOS, or keep '--mode docker' for Mobile Phone IP Cameras / Simulator." >&2
fi

if [[ "${MODE}" == "auto" ]]; then
  MODE="docker"
  if [[ "${OS}" == "Darwin" ]]; then
    echo "Notice: macOS detected. Defaulting to '--mode docker' (mobile IP/HTTP cameras work; for USB DSLRs re-run with '--mode native')."
  fi
fi

ensure_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    return 0
  fi
  if [[ "${SKIP_DOCKER_INSTALL}" -eq 1 ]]; then
    echo "Docker and Docker Compose v2 are required (--skip-docker-install set)." >&2
    exit 1
  fi
  if [[ "${OS}" == "Linux" ]] && command -v curl >/dev/null 2>&1; then
    echo "Installing Docker Engine + Compose plugin..."
    curl -fsSL https://get.docker.com | sh
    if [[ "$(id -u)" -ne 0 ]] && command -v usermod >/dev/null 2>&1; then
      sudo usermod -aG docker "${USER}" || true
    fi
  else
    echo "Please install Docker Desktop / Docker Engine with Compose v2 and re-run (or use --mode native)." >&2
    exit 1
  fi
}

mkdir -p "${DATA_DIR}" "${BOOKS_DIR}"

if [[ "${MODE}" == "native" ]]; then
  cat > .env <<EOF
OPENSCRIBE_PORT=${PORT}
OPENSCRIBE_HTTPS_PORT=${HTTPS_PORT}
OPENSCRIBE_DATA_DIR=${DATA_DIR}
OPENSCRIBE_BOOKS_DIR=${BOOKS_DIR}
EOF
  if [[ "${NO_START}" -eq 1 ]]; then
    echo "--no-start set; native configuration prepared."
    exit 0
  fi
  VENV_DIR="${REPO_DIR}/.venv"
  if [[ ! -d "${VENV_DIR}" ]]; then
    echo "Creating Python virtualenv in ${VENV_DIR}..."
    python3 -m venv "${VENV_DIR}"
  fi
  "${VENV_DIR}/bin/pip" install -q -r requirements.txt
  echo "Installing SOK OpenScribe desktop launcher..."
  "${VENV_DIR}/bin/python" -m openscribe install-desktop || true
  echo "Starting OpenScribe natively on http://127.0.0.1:${PORT} ..."
  exec env OPENSCRIBE_DATA="${DATA_DIR}" OPENSCRIBE_LOCAL_BOOKS="${BOOKS_DIR}" \
    OPENSCRIBE_HOST=0.0.0.0 OPENSCRIBE_PORT="${PORT}" OPENSCRIBE_HTTPS_PORT="${HTTPS_PORT}" \
    "${VENV_DIR}/bin/python" -m openscribe
fi

# Docker mode
if [[ "${USB_PASSTHROUGH}" == "auto" ]]; then
  if [[ "${OS}" == "Linux" && -d /dev/bus/usb ]]; then
    USB_PASSTHROUGH=1
  else
    USB_PASSTHROUGH=0
  fi
fi

# Check Linux gvfs-gphoto2 USB lock conflict
if [[ "${OS}" == "Linux" && "${USB_PASSTHROUGH}" -eq 1 ]]; then
  if pgrep -f gvfs-gphoto2-volume-monitor >/dev/null 2>&1; then
    echo "Notice [USB Claim Bottleneck]: gvfs-gphoto2-volume-monitor is running on the Linux host and may block DSLR capture (-53)." >&2
    echo "  -> Stopping/masking user gvfs-gphoto2-volume-monitor if permitted..." >&2
    pkill -f gvfs-gphoto2-volume-monitor >/dev/null 2>&1 || true
    systemctl --user mask gvfs-gphoto2-volume-monitor.service >/dev/null 2>&1 || true
  fi
fi

cat > .env <<EOF
OPENSCRIBE_PORT=${PORT}
OPENSCRIBE_HTTPS_PORT=${HTTPS_PORT}
OPENSCRIBE_DATA_DIR=${DATA_DIR}
OPENSCRIBE_BOOKS_DIR=${BOOKS_DIR}
EOF

COMPOSE_FILES=(-f docker-compose.yml)
if [[ "${USB_PASSTHROUGH}" -eq 1 ]]; then
  COMPOSE_FILES+=(-f docker-compose.usb.yml)
fi

echo "Configured OpenScribe station (.env):"
echo "  Mode         : Docker (USB passthrough: $([[ "${USB_PASSTHROUGH}" -eq 1 ]] && echo "enabled (/dev/bus/usb)" || echo "disabled"))"
echo "  HTTP UI Port : ${PORT}"
echo "  HTTPS Cam    : ${HTTPS_PORT}"
echo "  Data dir     : ${DATA_DIR}"
echo "  Books dir    : ${BOOKS_DIR}"

if [[ "${NO_START}" -eq 1 ]]; then
  echo "--no-start set; skipping Docker build/up."
  exit 0
fi

ensure_docker

echo "Building and starting OpenScribe station container..."
docker compose "${COMPOSE_FILES[@]}" up -d --build

echo "Waiting for station readiness on http://127.0.0.1:${PORT}/api/auth/status ..."
READY=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [[ "${READY}" -ne 1 ]]; then
  echo "Station container did not respond within 30s. Check: docker compose logs -f openscribe" >&2
  exit 1
fi

if [[ -n "${PORTAL_URL}" && -n "${ENROLL_CODE}" ]]; then
  echo "Attempting first-run enrollment with Portal ${PORTAL_URL} ..."
  curl -fsS -X POST "http://127.0.0.1:${PORT}/api/auth/enroll" \
    -H "Content-Type: application/json" -H "X-OpenScribe: 1" \
    -d "{\"url\":\"${PORTAL_URL}\",\"code\":\"${ENROLL_CODE}\"}" \
    && echo "" && echo "Enrolled with portal successfully!" \
    || echo "Note: Auto-enroll skipped (station may already be set up or code expired). Connect in Station -> Central portal." >&2
fi

echo ""
echo "SOK OpenScribe Station is running!"
echo "  Station Web UI       : http://127.0.0.1:${PORT}"
echo "  Mobile Camera HTTPS  : https://127.0.0.1:${HTTPS_PORT}/camera (use station LAN IP on phones)"
echo "  Emergency Admin Reset: docker compose exec openscribe python -m openscribe reset-password <username>"
