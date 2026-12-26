#!/usr/bin/env bash
# Build fresh distributable packages for SOK OpenScribe:
#   - dist/openscribe-<ver>-py3-none-any.whl
#   - dist/openscribe-<ver>-bundle.tar.gz (install.sh + install.ps1 + source)
#   - dist/openscribe_<ver>_all.deb (when dpkg-deb is available)
#   - dist/install.sh, dist/install.ps1
#
# Usage:
#   ./scripts/build-dist.sh
#   ./scripts/build-dist.sh --sync-portal ../OpenScribe-Portal/portal/static/packages

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
DIST_DIR="${REPO_DIR}/dist"
PORTAL_PKG_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --sync-portal) PORTAL_PKG_DIR="${2:-}"; shift 2 ;;
    -h|--help) echo "Usage: $0 [--sync-portal <portal-packages-dir>]"; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

cd "${REPO_DIR}"
VER="$(python3 -c 'import re; print(re.search(r"APP_VERSION\s*=\s*\"([^\"]+)\"", open("openscribe/config.py").read()).group(1))')"

rm -rf "${DIST_DIR}"
mkdir -p "${DIST_DIR}"

echo "Building SOK OpenScribe v${VER} distribution artifacts..."

# 1. Pure-Python wheel
python3 -m pip wheel --no-deps --no-build-isolation -w "${DIST_DIR}" "${REPO_DIR}"
WHL_PATH="$(ls -1 "${DIST_DIR}"/openscribe-"${VER}"-*.whl | head -n1)"

# 2. Standalone portable source bundle + quick installers
cp "${REPO_DIR}/scripts/install.sh" "${DIST_DIR}/install.sh"
cp "${REPO_DIR}/scripts/install.ps1" "${DIST_DIR}/install.ps1"
chmod +x "${DIST_DIR}/install.sh"

BUNDLE_STAGE="$(mktemp -d)"
mkdir -p "${BUNDLE_STAGE}/openscribe-${VER}/scripts"
cp "${REPO_DIR}/pyproject.toml" "${REPO_DIR}/requirements.txt" "${REPO_DIR}/README.md" "${REPO_DIR}/openscribe.example.json" "${BUNDLE_STAGE}/openscribe-${VER}/"
cp "${REPO_DIR}/scripts/install.sh" "${REPO_DIR}/scripts/install.ps1" "${BUNDLE_STAGE}/openscribe-${VER}/scripts/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' "${REPO_DIR}/openscribe/" "${BUNDLE_STAGE}/openscribe-${VER}/openscribe/"
tar -czf "${DIST_DIR}/openscribe-${VER}-bundle.tar.gz" -C "${BUNDLE_STAGE}" "openscribe-${VER}"
rm -rf "${BUNDLE_STAGE}"

# 3. Debian/Ubuntu .deb package (when dpkg-deb is installed)
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB_ROOT="$(mktemp -d)"
  PKG_ROOT="${DEB_ROOT}/openscribe_${VER}_all"
  mkdir -p "${PKG_ROOT}/DEBIAN" "${PKG_ROOT}/opt/openscribe/dist" "${PKG_ROOT}/usr/local/bin" "${PKG_ROOT}/lib/udev/rules.d" "${PKG_ROOT}/lib/systemd/system"

  cp "${WHL_PATH}" "${PKG_ROOT}/opt/openscribe/dist/"
  cp "${REPO_DIR}/requirements.txt" "${REPO_DIR}/openscribe.example.json" "${PKG_ROOT}/opt/openscribe/"

  cat > "${PKG_ROOT}/DEBIAN/control" <<EOF
Package: openscribe
Version: ${VER}
Section: graphics
Priority: optional
Architecture: all
Maintainer: Servants of Knowledge <tech@servantsofknowledge.in>
Depends: python3 (>= 3.11), python3-venv, python3-pip, gphoto2, tesseract-ocr, tesseract-ocr-eng, libopenjp2-7, libopenjp2-tools, v4l-utils, openssl, usbutils, curl
Description: SOK OpenScribe archival book capture station
 Standalone capture, Self-QA, JP2/PDF packaging, and Portal/Mantapa sync
 supporting USB DSLRs (gphoto2), webcams (v4l2), HTTP/PTP cameras, and phone cameras.
EOF

  cat > "${PKG_ROOT}/lib/udev/rules.d/99-openscribe-cameras.rules" <<'EOF'
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="054c", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04b0", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04cb", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="07b4", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="04da", TEST=="power/control", ATTR{power/control}="on", MODE="0666", GROUP="plugdev"
EOF

  cat > "${PKG_ROOT}/lib/systemd/system/openscribe.service" <<'EOF'
[Unit]
Description=SOK OpenScribe Capture Station
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/openscribe
Environment=OPENSCRIBE_DATA=/var/lib/openscribe/data
Environment=OPENSCRIBE_LOCAL_BOOKS=/var/lib/openscribe/scribe_books
Environment=OPENSCRIBE_HOST=0.0.0.0
Environment=OPENSCRIBE_PORT=8001
Environment=OPENSCRIBE_HTTPS_PORT=8443
EnvironmentFile=-/etc/openscribe/openscribe.env
ExecStart=/opt/openscribe/.venv/bin/python -m openscribe
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

  cat > "${PKG_ROOT}/usr/local/bin/openscribe-station" <<'EOF'
#!/usr/bin/env bash
set -a
[[ -f /etc/openscribe/openscribe.env ]] && source /etc/openscribe/openscribe.env
set +a
exec /opt/openscribe/.venv/bin/python -m openscribe "$@"
EOF
  chmod 0755 "${PKG_ROOT}/usr/local/bin/openscribe-station"

  cat > "${PKG_ROOT}/DEBIAN/postinst" <<'EOF'
#!/usr/bin/env bash
set -e
mkdir -p /var/lib/openscribe/data /var/lib/openscribe/scribe_books /etc/openscribe
if [[ ! -d /opt/openscribe/.venv ]]; then
  python3 -m venv /opt/openscribe/.venv
fi
/opt/openscribe/.venv/bin/pip install --upgrade pip >/dev/null 2>&1 || true
/opt/openscribe/.venv/bin/pip install --upgrade /opt/openscribe/dist/openscribe-*.whl
udevadm control --reload-rules >/dev/null 2>&1 || true
if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
  systemctl daemon-reload
  systemctl enable --now openscribe.service || true
fi
EOF
  chmod 0755 "${PKG_ROOT}/DEBIAN/postinst"

  dpkg-deb --build --root-owner-group "${PKG_ROOT}" "${DIST_DIR}/openscribe_${VER}_all.deb" >/dev/null
  rm -rf "${DEB_ROOT}"
fi

# Generate SHA256SUMS manifest
(cd "${DIST_DIR}" && shasum -a 256 * > SHA256SUMS.txt 2>/dev/null || sha256sum * > SHA256SUMS.txt)

if [[ -n "${PORTAL_PKG_DIR}" ]]; then
  mkdir -p "${PORTAL_PKG_DIR}"
  rm -f "${PORTAL_PKG_DIR}"/openscribe-* "${PORTAL_PKG_DIR}"/openscribe_* "${PORTAL_PKG_DIR}"/install.* "${PORTAL_PKG_DIR}"/SHA256SUMS.txt
  cp "${DIST_DIR}/install.sh" "${DIST_DIR}/install.ps1" "${WHL_PATH}" "${DIST_DIR}/openscribe-${VER}-bundle.tar.gz" "${DIST_DIR}/SHA256SUMS.txt" "${PORTAL_PKG_DIR}/"
  if [[ -f "${DIST_DIR}/openscribe_${VER}_all.deb" ]]; then
    cp "${DIST_DIR}/openscribe_${VER}_all.deb" "${PORTAL_PKG_DIR}/"
  fi
  echo "Synced distribution artifacts -> ${PORTAL_PKG_DIR}"
fi

ls -lh "${DIST_DIR}"
