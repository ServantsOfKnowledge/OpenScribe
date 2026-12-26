#!/usr/bin/env bash
# Deploy an SOK OpenScribe capture station (Docker preferred on Linux; Ubuntu dependency check + hosts entry).
# Usage:
#   ./scripts/install-station.sh --station-name ttscribe01.local --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM
#   ./scripts/install-station.sh --check-deps
#   ./scripts/install-station.sh --mode native --station-name scribe01.local

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

MODE="auto"            # auto | docker | native
USB_PASSTHROUGH="auto" # auto | 1 | 0
PORT=""
HTTPS_PORT=""
DATA_DIR=""
BOOKS_DIR=""
STATION_NAME=""
HOSTS_FILE="/etc/hosts"
ADD_HOSTS=1
PORTAL_URL=""
ENROLL_CODE=""
CHECK_DEPS_ONLY=0
SKIP_APT=0
SKIP_DOCKER_INSTALL=0
NO_START=0
CONVERT_FROM_DOCKER=0
INSTALL_SYSTEMD="auto" # auto | 1 | 0
RUN_USER=""
ENABLE_MANTAPA=0
MANTAPA_URL=""
REQUIRE_APPROVED_AUTH=0

usage() {
  cat <<'EOF'
SOK OpenScribe Station Installer

Options:
  --station-name <host>        Local station hostname (adds 127.0.0.1 entry in /etc/hosts & sets OPENSCRIBE_SCANNER)
  --hosts-file <path>          Hosts file path (default: /etc/hosts)
  --no-hosts                   Do not modify /etc/hosts
  --mode <auto|docker|native>  Deployment mode (default: auto; prefers Docker on Linux, warns on macOS USB DSLRs)
  --to-native                  Convert an existing Docker station to a native Python + systemd install (keeps all data)
  --user <username>            Desktop/service user for systemd, launcher, and tray autostart (essential when run as root)
  --systemd                    Install & enable /etc/systemd/system/openscribe.service in native mode on Linux (default in native mode)
  --no-systemd                 Run native mode in the foreground instead of installing a systemd boot service
  --portal <url>               Central OpenScribe-Portal URL (optional auto-enroll on first run)
  --code <enroll-code>         One-time enrollment code from Portal (requires --portal)
  --mantapa                    Enable SOK Mantapa staff sign-in & live scan-activity sync
  --mantapa-url <url>          Override SOK Mantapa server URL (default: https://mantapa.servantsofknowledge.in)
  --require-approved-auth      Disable open first-run local admin setup (require Mantapa or Portal enrollment)
  --port <port>                HTTP station UI port (default: 8001)
  --https-port <port>          LAN HTTPS port for mobile phone cameras (default: 8443)
  --data-dir <path>            Persistent station data folder (default: ./data)
  --books-dir <path>           Offline fallback scribe_books folder (default: ./scribe_books)
  --usb / --no-usb             Force USB DSLR passthrough on/off in Docker (default: auto-detect Linux /dev/bus/usb)
  --check-deps                 Detect OS/Ubuntu system & Python dependencies and exit without modifying anything
  --skip-apt                   Do not auto-install missing Ubuntu apt packages
  --skip-docker-install        Do not attempt to install Docker automatically if missing
  --no-start                   Write configuration + hosts entry and exit without launching the station
  -h, --help                   Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --station-name) STATION_NAME="${2:-}"; shift 2 ;;
    --hosts-file) HOSTS_FILE="${2:-/etc/hosts}"; shift 2 ;;
    --no-hosts) ADD_HOSTS=0; shift ;;
    --mode) MODE="${2:-auto}"; shift 2 ;;
    --to-native|--convert-to-native) MODE="native"; CONVERT_FROM_DOCKER=1; INSTALL_SYSTEMD=1; shift ;;
    --user) RUN_USER="${2:-}"; shift 2 ;;
    --systemd) INSTALL_SYSTEMD=1; shift ;;
    --no-systemd) INSTALL_SYSTEMD=0; shift ;;
    --portal) PORTAL_URL="${2:-}"; shift 2 ;;
    --code) ENROLL_CODE="${2:-}"; shift 2 ;;
    --mantapa) ENABLE_MANTAPA=1; shift ;;
    --mantapa-url) ENABLE_MANTAPA=1; MANTAPA_URL="${2:-}"; shift 2 ;;
    --require-approved-auth) REQUIRE_APPROVED_AUTH=1; shift ;;
    --port) PORT="${2:-8001}"; shift 2 ;;
    --https-port) HTTPS_PORT="${2:-8443}"; shift 2 ;;
    --data-dir) DATA_DIR="${2:-./data}"; shift 2 ;;
    --books-dir) BOOKS_DIR="${2:-./scribe_books}"; shift 2 ;;
    --usb) USB_PASSTHROUGH=1; shift ;;
    --no-usb) USB_PASSTHROUGH=0; shift ;;
    --check-deps) CHECK_DEPS_ONLY=1; shift ;;
    --skip-apt) SKIP_APT=1; shift ;;
    --skip-docker-install) SKIP_DOCKER_INSTALL=1; shift ;;
    --no-start) NO_START=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

cd "${REPO_DIR}"
OS="$(uname -s)"

# Preserve existing .env values when upgrading or converting Docker -> native
if [[ -f "${REPO_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_DIR}/.env" || true
  set +a
fi
PORT="${PORT:-${OPENSCRIBE_PORT:-8001}}"
HTTPS_PORT="${HTTPS_PORT:-${OPENSCRIBE_HTTPS_PORT:-8443}}"
DATA_DIR="${DATA_DIR:-${OPENSCRIBE_DATA_DIR:-./data}}"
BOOKS_DIR="${BOOKS_DIR:-${OPENSCRIBE_BOOKS_DIR:-./scribe_books}}"
[[ -z "${STATION_NAME}" && -n "${OPENSCRIBE_SCANNER:-}" ]] && STATION_NAME="${OPENSCRIBE_SCANNER}"
RUN_USER="${RUN_USER:-${OPENSCRIBE_RUN_USER:-${SUDO_USER:-}}}"

resolve_target_user() {
  if [[ -n "${RUN_USER}" ]]; then
    echo "${RUN_USER}"
    return 0
  fi
  if [[ "$(id -u)" -ne 0 ]]; then
    id -un
    return 0
  fi
  local cand
  cand="$(python3 -c '
import pathlib, pwd
cands = [p.pw_name for p in pwd.getpwall()
         if 1000 <= p.pw_uid < 65000 and p.pw_name != "nobody"
         and pathlib.Path(p.pw_dir).is_dir()
         and not p.pw_shell.endswith(("nologin", "false"))]
print(cands[0] if len(cands) == 1 else "")
' 2>/dev/null || true)"
  if [[ -t 0 ]]; then
    read -r -p "Desktop/service user for OpenScribe (launcher, tray & systemd) [${cand:-root}]: " INPUT_USER
    INPUT_USER="${INPUT_USER//[[:space:]]/}"
    echo "${INPUT_USER:-${cand:-root}}"
  else
    echo "${cand:-root}"
  fi
}

detect_default_station_name() {
  python3 -c '
import json, pathlib, socket
for p in [pathlib.Path("data/station.json"), pathlib.Path("openscribe.json")]:
    if p.exists():
        try:
            d = json.loads(p.read_text())
            if d.get("scanner"):
                print(d["scanner"].strip())
                raise SystemExit(0)
        except Exception:
            pass
h = socket.gethostname().split(".")[0] or "scribe"
print(f"{h}.local")
' 2>/dev/null || echo "scribe.local"
}

detect_dependencies() {
  echo "=== OpenScribe System & Ubuntu Dependency Check (${OS}) ==="
  local missing_apt=()
  if [[ "${OS}" == "Linux" ]] && command -v dpkg-query >/dev/null 2>&1; then
    local pkgs=(python3 python3-venv python3-pip gphoto2 libgphoto2-dev tesseract-ocr tesseract-ocr-eng libopenjp2-7 libopenjp2-tools openssl usbutils v4l-utils libgl1 libglib2.0-0 curl)
    for pkg in "${pkgs[@]}"; do
      if dpkg-query -W -f='${Status}' "${pkg}" 2>/dev/null | grep -q "install ok installed"; then
        printf "  [OK]      apt:%s\n" "${pkg}"
      else
        printf "  [MISSING] apt:%s\n" "${pkg}"
        missing_apt+=("${pkg}")
      fi
    done
  else
    for bin in python3 gphoto2 tesseract openssl curl; do
      if command -v "${bin}" >/dev/null 2>&1; then
        printf "  [OK]      bin:%s (%s)\n" "${bin}" "$(command -v "${bin}")"
      else
        printf "  [MISSING] bin:%s\n" "${bin}"
      fi
    done
  fi

  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    printf "  [OK]      docker + compose (%s)\n" "$(docker --version | head -n1)"
  else
    printf "  [MISSING] docker / docker compose v2\n"
  fi

  if [[ "${OS}" == "Linux" ]]; then
    if [[ -d /dev/bus/usb ]]; then
      printf "  [OK]      /dev/bus/usb present\n"
    else
      printf "  [WARN]    /dev/bus/usb not found\n"
    fi
    if pgrep -f gvfs-gphoto2-volume-monitor >/dev/null 2>&1; then
      printf "  [WARN]    gvfs-gphoto2-volume-monitor active (may steal USB DSLRs -> Error -53)\n"
    else
      printf "  [OK]      no gvfs-gphoto2 USB conflict detected\n"
    fi
    local grps
    grps="$(id -Gn 2>/dev/null || true)"
    for grp in video plugdev; do
      if echo " ${grps} " | grep -q " ${grp} "; then
        printf "  [OK]      user in group '%s'\n" "${grp}"
      else
        printf "  [INFO]    user not in group '%s' (needed only for rootless USB/webcam access)\n" "${grp}"
      fi
    done
  fi

  if [[ "${#missing_apt[@]}" -gt 0 ]]; then
    echo "MISSING_APT=${missing_apt[*]}"
  fi
}

install_ubuntu_apt_deps() {
  local mode="$1"
  [[ "${OS}" == "Linux" ]] || return 0
  command -v apt-get >/dev/null 2>&1 || return 0
  [[ "${SKIP_APT}" -eq 0 ]] || return 0

  local wanted=()
  if [[ "${mode}" == "native" ]]; then
    wanted=(python3 python3-venv python3-pip gphoto2 libgphoto2-dev tesseract-ocr tesseract-ocr-eng libopenjp2-7 libopenjp2-tools openssl usbutils v4l-utils libgl1 libglib2.0-0 curl)
  else
    # Even in Docker mode, usbutils + curl help inspect host USB ports and healthchecks cleanly.
    wanted=(usbutils curl)
  fi

  local need=()
  for pkg in "${wanted[@]}"; do
    if ! dpkg-query -W -f='${Status}' "${pkg}" 2>/dev/null | grep -q "install ok installed"; then
      need+=("${pkg}")
    fi
  done
  if [[ "${#need[@]}" -gt 0 ]]; then
    echo "Installing missing Ubuntu packages: ${need[*]}"
    local prefix=""
    [[ "$(id -u)" -ne 0 ]] && prefix="sudo"
    ${prefix} apt-get update -qq
    DEBIAN_FRONTEND=noninteractive ${prefix} apt-get install -y --no-install-recommends "${need[@]}"
  fi
}

update_hosts_entry() {
  local host="$1"
  local file="$2"
  [[ -n "${host}" && "${ADD_HOSTS}" -eq 1 ]] || return 0
  if [[ "${host}" == "localhost" || "${host}" == "127.0.0.1" || "${host}" == "::1" ]]; then
    return 0
  fi
  if ! [[ "${host}" =~ ^[A-Za-z0-9._-]+$ ]]; then
    echo "Warning: skipping invalid hostname '${host}' for hosts entry." >&2
    return 0
  fi
  local line="127.0.0.1 ${host} # OpenScribe station"
  local prefix=""
  if [[ ! -w "${file}" && ! -w "$(dirname "${file}")" ]] && [[ "$(id -u)" -ne 0 ]]; then
    prefix="sudo"
  fi
  if [[ -f "${file}" ]] && grep -Eq "^127\.0\.0\.1[[:space:]]+${host}([[:space:]]|$)" "${file}"; then
    echo "Host entry already present in ${file}: 127.0.0.1 ${host}"
    return 0
  fi
  echo "Adding local host entry to ${file}: ${line}"
  if [[ -n "${prefix}" ]]; then
    printf "%s\n" "${line}" | ${prefix} tee -a "${file}" >/dev/null || echo "Warning: could not update ${file} (continuing)." >&2
  else
    mkdir -p "$(dirname "${file}")"
    printf "%s\n" "${line}" >> "${file}"
  fi
}

if [[ "${CHECK_DEPS_ONLY}" -eq 1 ]]; then
  detect_dependencies
  exit 0
fi

if [[ -z "${STATION_NAME}" ]]; then
  STATION_NAME="$(detect_default_station_name)"
  if [[ -t 0 ]]; then
    read -r -p "Local scribe hostname for /etc/hosts & UI [${STATION_NAME}]: " INPUT_NAME
    INPUT_NAME="${INPUT_NAME//[[:space:]]/}"
    [[ -n "${INPUT_NAME}" ]] && STATION_NAME="${INPUT_NAME}"
  fi
fi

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
detect_dependencies
update_hosts_entry "${STATION_NAME}" "${HOSTS_FILE}"

if [[ "${USB_PASSTHROUGH}" == "auto" ]]; then
  if [[ "${MODE}" != "native" && "${OS}" == "Linux" && -d /dev/bus/usb ]]; then
    USB_PASSTHROUGH=1
  else
    USB_PASSTHROUGH=0
  fi
fi

COMPOSE_FILE_LIST="docker-compose.yml"
if [[ "${USB_PASSTHROUGH}" -eq 1 ]]; then
  COMPOSE_FILE_LIST="docker-compose.yml:docker-compose.usb.yml"
fi

BUILD_SHA=""
BUILD_FULL_SHA=""
BUILD_DATE=""
if [[ -d "${REPO_DIR}/.git" ]] && command -v git >/dev/null 2>&1; then
  BUILD_SHA="$(git -c safe.directory=* -C "${REPO_DIR}" rev-parse --short HEAD 2>/dev/null || true)"
  BUILD_FULL_SHA="$(git -c safe.directory=* -C "${REPO_DIR}" rev-parse HEAD 2>/dev/null || true)"
  BUILD_DATE="$(git -c safe.directory=* -C "${REPO_DIR}" log -1 --format=%cI 2>/dev/null || true)"
fi
if [[ -n "${BUILD_SHA}" ]]; then
  python3 - "${DATA_DIR}/build_info.json" "${BUILD_SHA}" "${BUILD_FULL_SHA}" "${BUILD_DATE}" <<'PY' || true
import json, sys
from pathlib import Path
p, sha, full_sha, dt = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps({"commit": sha, "full_commit": full_sha or sha, "committed_at": dt, "branch": "main", "source": "install"}, indent=2) + "\n", encoding="utf-8")
PY
fi

configure_linux_usb_rules() {
  [[ "${OS}" == "Linux" ]] || return 0
  # Stop & mask desktop GVFS camera monitors so neither host nor Docker loses USB access (-53)
  if pgrep -f "gvfs-gphoto2-volume-monitor|gvfsd-gphoto2|gvfs-mtp-volume-monitor" >/dev/null 2>&1; then
    echo "Stopping Linux gvfs camera/MTP monitors (prevents Error -53 USB theft)..."
    pkill -9 -f "gvfs-gphoto2-volume-monitor|gvfsd-gphoto2|gvfs-mtp-volume-monitor" >/dev/null 2>&1 || true
  fi
  local u_systemctl=""
  if [[ -n "${SUDO_USER:-}" ]]; then
    sudo -u "${SUDO_USER}" systemctl --user mask gvfs-gphoto2-volume-monitor.service gvfs-mtp-volume-monitor.service >/dev/null 2>&1 || true
  else
    systemctl --user mask gvfs-gphoto2-volume-monitor.service gvfs-mtp-volume-monitor.service >/dev/null 2>&1 || true
  fi
  # Disable USB autosuspend for Canon/Sony/Nikon/Fujifilm/Olympus/Panasonic cameras so USB port numbers don't reset
  local rule_file="/etc/udev/rules.d/99-openscribe-usb-camera.rules"
  local rule_body='# OpenScribe DSLR / PTP stability rules (disable USB autosuspend, allow plugdev access)
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04a9", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="054c", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04b0", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04cb", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="07b4", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04da", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
'
  local prefix=""
  [[ "$(id -u)" -ne 0 ]] && prefix="sudo"
  if [[ -d /etc/udev/rules.d ]] && { [[ "$(id -u)" -eq 0 ]] || command -v sudo >/dev/null 2>&1; }; then
    printf "%s" "${rule_body}" | ${prefix} tee "${rule_file}" >/dev/null 2>&1 || true
    ${prefix} udevadm control --reload-rules >/dev/null 2>&1 || true
    ${prefix} udevadm trigger --subsystem-match=usb >/dev/null 2>&1 || true
    echo "Configured Linux USB power-on udev rules (${rule_file})."
  fi
}

TARGET_USER="$(resolve_target_user)"
TARGET_GROUP="$(id -gn "${TARGET_USER}" 2>/dev/null || id -gn)"
TARGET_HOME="$(python3 -c "import pwd,sys; print(pwd.getpwnam(sys.argv[1]).pw_dir)" "${TARGET_USER}" 2>/dev/null || echo "${HOME}")"

cat > .env <<EOF
COMPOSE_FILE=${COMPOSE_FILE_LIST}
OPENSCRIBE_DEPLOY_MODE=${MODE}
OPENSCRIBE_RUN_USER=${TARGET_USER}
OPENSCRIBE_PORT=${PORT}
OPENSCRIBE_HTTPS_PORT=${HTTPS_PORT}
OPENSCRIBE_DATA_DIR=${DATA_DIR}
OPENSCRIBE_BOOKS_DIR=${BOOKS_DIR}
OPENSCRIBE_SCANNER=${STATION_NAME}
OPENSCRIBE_BUILD_SHA=${BUILD_SHA}
OPENSCRIBE_BUILD_DATE=${BUILD_DATE}
OPENSCRIBE_SOK_PORTAL_ENABLED=${ENABLE_MANTAPA}
OPENSCRIBE_SOK_PORTAL_URL=${MANTAPA_URL}
OPENSCRIBE_REQUIRE_APPROVED_AUTH=${REQUIRE_APPROVED_AUTH}
EOF

if [[ "${MODE}" == "native" ]]; then
  if [[ "${INSTALL_SYSTEMD}" == "auto" ]]; then
    if [[ "${OS}" == "Linux" ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
      INSTALL_SYSTEMD=1
    else
      INSTALL_SYSTEMD=0
    fi
  fi
  DATA_ABS="${DATA_DIR}"
  [[ "${DATA_ABS}" = /* ]] || DATA_ABS="${REPO_DIR}/${DATA_ABS#./}"
  BOOKS_ABS="${BOOKS_DIR}"
  [[ "${BOOKS_ABS}" = /* ]] || BOOKS_ABS="${REPO_DIR}/${BOOKS_ABS#./}"

  if [[ "${CONVERT_FROM_DOCKER}" -eq 1 ]] || (command -v docker >/dev/null 2>&1 && docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx 'openscribe-station'); then
    if command -v docker >/dev/null 2>&1; then
      echo "Stopping OpenScribe Docker container (keeping all data in ${DATA_DIR} and ${BOOKS_DIR})..."
      docker compose down 2>/dev/null || docker stop openscribe-station 2>/dev/null || true
    fi
  fi

  if [[ "${NO_START}" -eq 1 ]]; then
    echo "--no-start set; native configuration written to .env (scanner=${STATION_NAME})."
    exit 0
  fi

  install_ubuntu_apt_deps "native"
  configure_linux_usb_rules
  VENV_DIR="${REPO_DIR}/.venv"
  if [[ ! -d "${VENV_DIR}" ]]; then
    echo "Creating Python virtualenv in ${VENV_DIR}..."
    python3 -m venv "${VENV_DIR}"
  fi
  "${VENV_DIR}/bin/pip" install -q -r requirements.txt

  # Docker containers run as root and leave root-owned files in ./data and ./scribe_books
  chmod -R a+rX "${REPO_DIR}" 2>/dev/null || true
  if [[ "$(id -u)" -eq 0 ]] && [[ -n "${TARGET_USER}" ]] && [[ "${TARGET_USER}" != "root" ]]; then
    chown -R "${TARGET_USER}:${TARGET_GROUP}" "${DATA_ABS}" "${BOOKS_ABS}" "${VENV_DIR}" "${REPO_DIR}/.env" || true
  elif [[ -n "${SUDO_USER:-}" || "$(stat -c '%u' "${DATA_ABS}" 2>/dev/null || echo 0)" -ne "$(id -u)" ]]; then
    sudo chown -R "${TARGET_USER}:${TARGET_GROUP}" "${DATA_ABS}" "${BOOKS_ABS}" "${VENV_DIR}" 2>/dev/null || true
  fi

  echo "Installing SOK OpenScribe desktop & login autostart launchers (user=${TARGET_USER})..."
  "${VENV_DIR}/bin/python" -m openscribe install-desktop --user "${TARGET_USER}" --autostart --url "http://${STATION_NAME}:${PORT}" || true
  "${VENV_DIR}/bin/python" -m openscribe install-desktop --user "${TARGET_USER}" --tray --autostart --url "http://127.0.0.1:${PORT}" || true

  if [[ "${OS}" == "Linux" ]] && [[ "${INSTALL_SYSTEMD}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    echo "Installing native systemd service openscribe.service (user=${TARGET_USER})..."
    SVC_FILE="/etc/systemd/system/openscribe.service"
    SVC_BODY="[Unit]
Description=SOK OpenScribe Capture Station
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${TARGET_USER}
Group=${TARGET_GROUP}
WorkingDirectory=${REPO_DIR}
Environment=OPENSCRIBE_DEPLOY_MODE=native
Environment=OPENSCRIBE_DATA=${DATA_ABS}
Environment=OPENSCRIBE_LOCAL_BOOKS=${BOOKS_ABS}
Environment=OPENSCRIBE_SCANNER=${STATION_NAME}
Environment=OPENSCRIBE_HOST=0.0.0.0
Environment=OPENSCRIBE_PORT=${PORT}
Environment=OPENSCRIBE_HTTPS_PORT=${HTTPS_PORT}
Environment=OPENSCRIBE_SOK_PORTAL_ENABLED=${ENABLE_MANTAPA}
Environment=OPENSCRIBE_SOK_PORTAL_URL=${MANTAPA_URL}
Environment=OPENSCRIBE_REQUIRE_APPROVED_AUTH=${REQUIRE_APPROVED_AUTH}
ExecStart=${VENV_DIR}/bin/python -m openscribe
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"
    prefix=""
    [[ "$(id -u)" -ne 0 ]] && prefix="sudo"
    printf "%s" "${SVC_BODY}" | ${prefix} tee "${SVC_FILE}" >/dev/null
    ${prefix} systemctl daemon-reload
    ${prefix} systemctl enable --now openscribe.service
    ${prefix} systemctl restart openscribe.service
    echo "Waiting for native station readiness on http://127.0.0.1:${PORT}/api/auth/status ..."
    READY=0
    for _ in $(seq 1 30); do
      if curl -fsS "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1; then
        READY=1
        break
      fi
      sleep 1
    done
    if [[ "${READY}" -ne 1 ]]; then
      echo "Native service did not respond within 30s. Check: sudo journalctl -u openscribe -n 50" >&2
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
    echo "SOK OpenScribe Station ready in native systemd mode!"
    echo "  Systemd service  : systemctl status openscribe"
    echo "  Logs             : journalctl -u openscribe -f"
    echo "  Local Station URL: http://${STATION_NAME}:${PORT} (or http://127.0.0.1:${PORT})"
    echo "  Data preserved   : ${DATA_ABS} & ${BOOKS_ABS}"
    exit 0
  fi

  echo "Starting OpenScribe natively on http://${STATION_NAME}:${PORT} ..."
  exec env OPENSCRIBE_DATA="${DATA_ABS}" OPENSCRIBE_LOCAL_BOOKS="${BOOKS_ABS}" \
    OPENSCRIBE_SCANNER="${STATION_NAME}" \
    OPENSCRIBE_HOST=0.0.0.0 OPENSCRIBE_PORT="${PORT}" OPENSCRIBE_HTTPS_PORT="${HTTPS_PORT}" \
    OPENSCRIBE_SOK_PORTAL_ENABLED="${ENABLE_MANTAPA}" \
    OPENSCRIBE_SOK_PORTAL_URL="${MANTAPA_URL}" \
    OPENSCRIBE_REQUIRE_APPROVED_AUTH="${REQUIRE_APPROVED_AUTH}" \
    "${VENV_DIR}/bin/python" -m openscribe
fi

# Apply Linux USB camera stability & gvfs suppression for Docker USB passthrough too
if [[ "${OS}" == "Linux" && "${USB_PASSTHROUGH}" -eq 1 ]]; then
  configure_linux_usb_rules
fi

COMPOSE_FILES=(-f docker-compose.yml)
if [[ "${USB_PASSTHROUGH}" -eq 1 ]]; then
  COMPOSE_FILES+=(-f docker-compose.usb.yml)
fi

echo "Configured OpenScribe station (.env):"
echo "  Station Name : ${STATION_NAME}"
echo "  Mode         : Docker (USB passthrough: $([[ "${USB_PASSTHROUGH}" -eq 1 ]] && echo "enabled (/dev/bus/usb)" || echo "disabled"))"
echo "  HTTP UI Port : ${PORT}"
echo "  HTTPS Cam    : ${HTTPS_PORT}"
echo "  Data dir     : ${DATA_DIR}"
echo "  Books dir    : ${BOOKS_DIR}"

if [[ "${NO_START}" -eq 1 ]]; then
  echo "--no-start set; skipping Docker build/up."
  exit 0
fi

install_ubuntu_apt_deps "docker"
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

if { [[ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" || "${OS}" == "Darwin" ]] || [[ "${TARGET_USER}" != "root" ]]; } && command -v python3 >/dev/null 2>&1; then
  chmod -R a+rX "${REPO_DIR}" 2>/dev/null || true
  python3 -m openscribe install-desktop --user "${TARGET_USER}" --autostart --url "http://${STATION_NAME}:${PORT}" >/dev/null 2>&1 || true
  python3 -m openscribe install-desktop --user "${TARGET_USER}" --tray --autostart --url "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true
  if [[ -n "${PORTAL_URL}" ]]; then
    python3 -m openscribe install-desktop --user "${TARGET_USER}" --url "${PORTAL_URL}" --name "SOK OpenScribe Portal" >/dev/null 2>&1 || true
  fi
fi

echo ""
echo "SOK OpenScribe Station is running!"
echo "  Local Station URL    : http://${STATION_NAME}:${PORT} (or http://127.0.0.1:${PORT})"
echo "  Mobile Camera HTTPS  : https://${STATION_NAME}:${HTTPS_PORT}/camera (use station LAN IP on phones)"
echo "  Desktop Tray Applet  : python3 -m openscribe tray --url http://127.0.0.1:${PORT}"
echo "  Auto-Update Watcher  : ./scripts/update-station.sh --install-cron"
echo "  Manual Update        : ./scripts/update-station.sh"
echo "  Emergency Admin Reset: docker compose exec openscribe python -m openscribe reset-password <username>"
