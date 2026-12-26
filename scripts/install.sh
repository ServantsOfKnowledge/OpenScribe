#!/usr/bin/env bash
# SOK OpenScribe Universal Quick Installer (Linux Ubuntu/Debian & macOS)
# Works standalone on any machine without cloning the repository first.
#
# Examples:
#   # 1. Approved remote center using OpenScribe-Portal enrollment code:
#   curl -fsSL "https://portal.example.com/packages/install.sh?code=ABCD-EFGH-JKLM" | \
#     bash -s -- --portal https://portal.example.com --code ABCD-EFGH-JKLM --station-name mycenter01.local
#
#   # 2. Approved center locked to SOK Mantapa (all cameras: DSLR, webcam, HTTP, mobile phone):
#   bash install.sh --bundle ./openscribe-0.3.0-bundle.tar.gz --mantapa --require-approved-auth
#
#   # 3. Local standalone station install from a wheel or source directory:
#   bash install.sh --wheel ./openscribe-0.3.0-py3-none-any.whl --station-name local01.local

set -euo pipefail

APP_VERSION="0.3.0"
PORTAL_URL=""
ENROLL_CODE=""
WHEEL_SRC=""
BUNDLE_SRC=""
REPO_URL=""
INSTALL_DIR=""
DATA_DIR=""
BOOKS_DIR=""
STATION_NAME=""
PORT="8001"
HTTPS_PORT="8443"
RUN_USER=""
ENABLE_MANTAPA=0
MANTAPA_URL=""
REQUIRE_APPROVED_AUTH=0
NO_START=0
SKIP_SYS_DEPS=0
UNATTENDED=0

usage() {
  cat <<'EOF'
SOK OpenScribe Quick Installer (Linux & macOS)

Options:
  --portal <url>             OpenScribe-Portal URL (downloads package & auto-enrolls station)
  --code <enroll-code>       One-time station enrollment code (ABCD-EFGH-JKLM)
  --wheel <path|url>         Install directly from an openscribe .whl file
  --bundle <path|url>        Install from an openscribe portable bundle .tar.gz
  --repo <git-url>           Install directly from a git repository URL
  --install-dir <path>       App environment path (default: /opt/openscribe as root, else ~/.local/share/openscribe)
  --data-dir <path>          Persistent data folder (default: <install-dir>/data)
  --books-dir <path>         Offline local archive folder (default: <install-dir>/scribe_books)
  --station-name <host>      Station scanner name (default: <hostname>.local)
  --port <port>              HTTP web UI port (default: 8001)
  --https-port <port>        LAN HTTPS port for mobile phone cameras (default: 8443)
  --user <username>          Desktop user for service, launcher & tray autostart
  --mantapa                  Enable SOK Mantapa authentication & live scan-activity sync
  --mantapa-url <url>        Override SOK Mantapa URL (default: https://mantapa.servantsofknowledge.in)
  --require-approved-auth    Disable open first-run local admin setup (require Mantapa or Portal enroll)
  --skip-sys-deps            Do not auto-install apt / Homebrew camera & OCR packages
  --no-start                 Install and configure without starting background services
  -h, --help                 Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --portal) PORTAL_URL="${2:-}"; PORTAL_URL="${PORTAL_URL%/}"; shift 2 ;;
    --code) ENROLL_CODE="${2:-}"; shift 2 ;;
    --wheel) WHEEL_SRC="${2:-}"; shift 2 ;;
    --bundle) BUNDLE_SRC="${2:-}"; shift 2 ;;
    --repo) REPO_URL="${2:-}"; shift 2 ;;
    --install-dir) INSTALL_DIR="${2:-}"; shift 2 ;;
    --data-dir) DATA_DIR="${2:-}"; shift 2 ;;
    --books-dir) BOOKS_DIR="${2:-}"; shift 2 ;;
    --station-name) STATION_NAME="${2:-}"; shift 2 ;;
    --port) PORT="${2:-8001}"; shift 2 ;;
    --https-port) HTTPS_PORT="${2:-8443}"; shift 2 ;;
    --user) RUN_USER="${2:-}"; shift 2 ;;
    --mantapa) ENABLE_MANTAPA=1; shift ;;
    --mantapa-url) ENABLE_MANTAPA=1; MANTAPA_URL="${2:-}"; shift 2 ;;
    --require-approved-auth) REQUIRE_APPROVED_AUTH=1; shift ;;
    --skip-sys-deps) SKIP_SYS_DEPS=1; shift ;;
    --no-start) NO_START=1; shift ;;
    -y|--yes) UNATTENDED=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

OS="$(uname -s)"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || pwd)"

if [[ -z "${STATION_NAME}" ]]; then
  STATION_NAME="$(hostname -s 2>/dev/null || hostname | cut -d. -f1).local"
fi

if [[ -z "${RUN_USER}" ]]; then
  if [[ -n "${SUDO_USER:-}" ]]; then
    RUN_USER="${SUDO_USER}"
  else
    RUN_USER="$(id -un)"
  fi
fi

if [[ -z "${INSTALL_DIR}" ]]; then
  if [[ "${OS}" == "Linux" && "$(id -u)" -eq 0 ]]; then
    INSTALL_DIR="/opt/openscribe"
  else
    INSTALL_DIR="${HOME}/.local/share/openscribe"
  fi
fi
DATA_DIR="${DATA_DIR:-${INSTALL_DIR}/data}"
BOOKS_DIR="${BOOKS_DIR:-${INSTALL_DIR}/scribe_books}"

SUDO=""
if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
fi

install_system_deps() {
  [[ "${SKIP_SYS_DEPS}" -eq 1 ]] && return 0
  if [[ "${OS}" == "Linux" ]] && command -v apt-get >/dev/null 2>&1; then
    echo "Installing Linux camera, OCR, JP2, and SSL runtime packages..."
    ${SUDO} apt-get update -qq || true
    ${SUDO} apt-get install -y --no-install-recommends \
      python3 python3-venv python3-pip gphoto2 tesseract-ocr tesseract-ocr-eng \
      libopenjp2-7 libopenjp2-tools v4l-utils openssl usbutils curl ca-certificates || true
    if [[ -d /etc/udev/rules.d ]] && { [[ "$(id -u)" -eq 0 ]] || command -v sudo >/dev/null 2>&1; }; then
      cat <<'RULES' | ${SUDO} tee /etc/udev/rules.d/99-openscribe-cameras.rules >/dev/null || true
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="054c", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04b0", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04cb", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="07b4", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04da", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
RULES
      ${SUDO} udevadm control --reload-rules >/dev/null 2>&1 || true
    fi
  elif [[ "${OS}" == "Darwin" ]] && command -v brew >/dev/null 2>&1; then
    echo "Checking macOS dependencies via Homebrew (gphoto2, tesseract, openjpeg, openssl)..."
    brew install python@3.12 gphoto2 tesseract openjpeg openssl >/dev/null 2>&1 || true
  fi
}

pick_python() {
  for cand in python3.13 python3.12 python3.11 python3; do
    if command -v "${cand}" >/dev/null 2>&1; then
      if "${cand}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
        command -v "${cand}"
        return 0
      fi
    fi
  done
  return 1
}

download_file() {
  local url="$1" dest="$2"
  curl -fsSL -o "${dest}" "${url}"
}

resolve_install_target() {
  local tmp_dir="$1"
  if [[ -n "${WHEEL_SRC}" ]]; then
    if [[ "${WHEEL_SRC}" == http://* || "${WHEEL_SRC}" == https://* ]]; then
      local out="${tmp_dir}/openscribe.whl"
      download_file "${WHEEL_SRC}" "${out}"
      echo "${out}"
    else
      echo "${WHEEL_SRC}"
    fi
    return 0
  fi
  if [[ -n "${BUNDLE_SRC}" ]]; then
    local tar_path="${BUNDLE_SRC}"
    if [[ "${BUNDLE_SRC}" == http://* || "${BUNDLE_SRC}" == https://* ]]; then
      tar_path="${tmp_dir}/openscribe-bundle.tar.gz"
      download_file "${BUNDLE_SRC}" "${tar_path}"
    fi
    mkdir -p "${tmp_dir}/src"
    tar -xzf "${tar_path}" -C "${tmp_dir}/src"
    if [[ -f "${tmp_dir}/src/pyproject.toml" ]]; then
      echo "${tmp_dir}/src"
    else
      find "${tmp_dir}/src" -maxdepth 2 -name pyproject.toml -exec dirname {} \; | head -n1
    fi
    return 0
  fi
  if [[ -n "${PORTAL_URL}" ]]; then
    local qs=""
    [[ -n "${ENROLL_CODE}" ]] && qs="?code=${ENROLL_CODE}"
    local whl_url="${PORTAL_URL}/packages/openscribe-${APP_VERSION}-py3-none-any.whl${qs}"
    local out="${tmp_dir}/openscribe-${APP_VERSION}-py3-none-any.whl"
    echo "Downloading verified OpenScribe package from Portal (${PORTAL_URL})..." >&2
    if download_file "${whl_url}" "${out}" 2>/dev/null; then
      echo "${out}"
      return 0
    fi
    local bnd_url="${PORTAL_URL}/packages/openscribe-${APP_VERSION}-bundle.tar.gz${qs}"
    local bnd_out="${tmp_dir}/openscribe-bundle.tar.gz"
    if download_file "${bnd_url}" "${bnd_out}" 2>/dev/null; then
      mkdir -p "${tmp_dir}/src"
      tar -xzf "${bnd_out}" -C "${tmp_dir}/src"
      find "${tmp_dir}/src" -maxdepth 2 -name pyproject.toml -exec dirname {} \; | head -n1
      return 0
    fi
    echo "Failed to download OpenScribe package from ${PORTAL_URL}/packages/. Verify enrollment code or admin session." >&2
    return 1
  fi
  if [[ -n "${REPO_URL}" ]]; then
    echo "git+${REPO_URL}"
    return 0
  fi
  # Local directory next to install.sh
  if [[ -f "${SCRIPT_DIR}/../pyproject.toml" ]]; then
    cd "${SCRIPT_DIR}/.." && pwd
    return 0
  fi
  for cand in "${SCRIPT_DIR}/openscribe-"*.whl; do
    if [[ -f "${cand}" ]]; then
      echo "${cand}"
      return 0
    fi
  done
  echo "No install source specified. Pass --portal <url> --code <code>, --wheel <file>, --bundle <tar.gz>, or --repo <url>." >&2
  return 1
}

echo "=== SOK OpenScribe Quick Installer (${OS}) ==="
install_system_deps

PY_BIN="$(pick_python || true)"
if [[ -z "${PY_BIN}" ]]; then
  echo "Python 3.11+ is required. Install Python 3.11+ and re-run." >&2
  exit 1
fi

TMP_WORK="$(mktemp -d)"
trap 'rm -rf "${TMP_WORK}"' EXIT

INSTALL_TARGET="$(resolve_install_target "${TMP_WORK}")"
echo "Install directory : ${INSTALL_DIR}"
echo "Data directory    : ${DATA_DIR}"
echo "Package source    : ${INSTALL_TARGET}"

mkdir -p "${INSTALL_DIR}" "${DATA_DIR}" "${BOOKS_DIR}"
VENV_DIR="${INSTALL_DIR}/.venv"
if [[ ! -d "${VENV_DIR}" ]]; then
  "${PY_BIN}" -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
"${VENV_DIR}/bin/pip" install --upgrade "${INSTALL_TARGET}"

ENV_FILE="${INSTALL_DIR}/openscribe.env"
cat > "${ENV_FILE}" <<EOF
OPENSCRIBE_DATA=${DATA_DIR}
OPENSCRIBE_LOCAL_BOOKS=${BOOKS_DIR}
OPENSCRIBE_SCANNER=${STATION_NAME}
OPENSCRIBE_HOST=0.0.0.0
OPENSCRIBE_PORT=${PORT}
OPENSCRIBE_HTTPS_PORT=${HTTPS_PORT}
OPENSCRIBE_SOK_PORTAL_ENABLED=${ENABLE_MANTAPA}
OPENSCRIBE_SOK_PORTAL_URL=${MANTAPA_URL}
OPENSCRIBE_REQUIRE_APPROVED_AUTH=${REQUIRE_APPROVED_AUTH}
EOF

# Wrapper script so launchers/services always pick up openscribe.env
WRAPPER="${INSTALL_DIR}/run-openscribe.sh"
cat > "${WRAPPER}" <<EOF
#!/usr/bin/env bash
set -a
source "${ENV_FILE}"
set +a
exec "${VENV_DIR}/bin/python" -m openscribe "\$@"
EOF
chmod +x "${WRAPPER}"

if [[ "${OS}" == "Linux" ]] && [[ "$(id -u)" -eq 0 ]] && [[ "${RUN_USER}" != "root" ]] && id "${RUN_USER}" >/dev/null 2>&1; then
  chown -R "${RUN_USER}:$(id -gn "${RUN_USER}")" "${INSTALL_DIR}" "${DATA_DIR}" "${BOOKS_DIR}" || true
fi

# Desktop shortcut & Tray applet
OPENSCRIBE_HOME="${INSTALL_DIR}" "${VENV_DIR}/bin/python" -m openscribe install-desktop --user "${RUN_USER}" --autostart --url "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true
OPENSCRIBE_HOME="${INSTALL_DIR}" "${VENV_DIR}/bin/python" -m openscribe install-desktop --user "${RUN_USER}" --tray --autostart --url "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true

if [[ "${NO_START}" -eq 1 ]]; then
  echo "Installed cleanly (--no-start set). Run: ${WRAPPER}"
  exit 0
fi

# Install OS boot/login service and start OpenScribe
if [[ "${OS}" == "Linux" ]] && command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]] && [[ "$(id -u)" -eq 0 ]]; then
  SVC_FILE="/etc/systemd/system/openscribe.service"
  cat > "${SVC_FILE}" <<EOF
[Unit]
Description=SOK OpenScribe Capture Station
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
Group=$(id -gn "${RUN_USER}")
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${ENV_FILE}
ExecStart=${VENV_DIR}/bin/python -m openscribe
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now openscribe.service
  systemctl restart openscribe.service
elif [[ "${OS}" == "Darwin" ]]; then
  TARGET_HOME="$(eval echo "~${RUN_USER}")"
  LA_DIR="${TARGET_HOME}/Library/LaunchAgents"
  LA_FILE="${LA_DIR}/org.servantsofknowledge.openscribe-server.plist"
  mkdir -p "${LA_DIR}"
  cat > "${LA_FILE}" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.servantsofknowledge.openscribe-server</string>
  <key>ProgramArguments</key><array><string>${WRAPPER}</string></array>
  <key>WorkingDirectory</key><string>${INSTALL_DIR}</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>${DATA_DIR}/openscribe-stdout.log</string>
  <key>StandardErrorPath</key><string>${DATA_DIR}/openscribe-stderr.log</string>
</dict></plist>
EOF
  launchctl bootout "gui/$(id -u "${RUN_USER}")" "${LA_FILE}" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u "${RUN_USER}")" "${LA_FILE}" >/dev/null 2>&1 || launchctl load -w "${LA_FILE}" >/dev/null 2>&1 || true
else
  nohup "${WRAPPER}" >"${DATA_DIR}/openscribe.log" 2>&1 &
fi

echo "Waiting for OpenScribe readiness on http://127.0.0.1:${PORT}/api/auth/status ..."
READY=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done

if [[ "${READY}" -ne 1 ]]; then
  echo "Station did not respond within 30s. Check logs in ${DATA_DIR}." >&2
  exit 1
fi

if [[ -n "${PORTAL_URL}" && -n "${ENROLL_CODE}" ]]; then
  echo "Enrolling station with Portal ${PORTAL_URL} ..."
  curl -fsS -X POST "http://127.0.0.1:${PORT}/api/auth/enroll" \
    -H "Content-Type: application/json" -H "X-OpenScribe: 1" \
    -d "{\"url\":\"${PORTAL_URL}\",\"code\":\"${ENROLL_CODE}\"}" \
    && echo "" && echo "Enrolled with OpenScribe-Portal!" \
    || echo "Note: Auto-enroll skipped (already enrolled or invalid/expired code)." >&2
fi

LAN_IP="$("${VENV_DIR}/bin/python" -c "import socket; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.connect(('8.8.8.8',80)); print(s.getsockname()[0])" 2>/dev/null || echo "127.0.0.1")"

echo ""
echo "=== SOK OpenScribe Installed & Running ==="
echo "  Install folder    : ${INSTALL_DIR}"
echo "  Station URL       : http://127.0.0.1:${PORT}"
echo "  Mobile Camera URL : https://${LAN_IP}:${HTTPS_PORT}/camera  (open on any phone browser)"
echo "  Tray / CLI        : ${WRAPPER} tray --url http://127.0.0.1:${PORT}"
echo "  Stop / Restart    : $([[ "${OS}" == "Linux" ]] && echo "sudo systemctl restart openscribe" || echo "launchctl kickstart -k gui/$(id -u)/org.servantsofknowledge.openscribe-server")"
