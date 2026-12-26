#!/usr/bin/env bash
# Build standalone desktop app bundle for macOS (.app + .dmg) or Linux binary via PyInstaller.
# Usage:
#   ./scripts/build-desktop.sh
#   ./scripts/build-desktop.sh --sync-portal ../OpenScribe-Portal/portal/static/packages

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
OS="$(uname -s)"
ARCH="$(uname -m)"
VER="$(python3 -c 'import re; print(re.search(r"APP_VERSION\s*=\s*\"([^\"]+)\"", open("openscribe/config.py").read()).group(1))')"

PY_BIN=""
for cand in python3.13 python3.12 python3.11 python3; do
  if command -v "${cand}" >/dev/null 2>&1; then
    if "${cand}" -c "import PyInstaller, fastapi, uvicorn, cv2, fitz, PIL, httpx, segno" >/dev/null 2>&1; then
      PY_BIN="$(command -v "${cand}")"
      break
    fi
  fi
done

if [[ -z "${PY_BIN}" ]]; then
  BUILD_VENV="${REPO_DIR}/.venv-build"
  if [[ ! -d "${BUILD_VENV}" ]]; then
    echo "Creating build venv in ${BUILD_VENV} with PyInstaller + OpenScribe runtime deps..."
    python3 -m venv "${BUILD_VENV}"
  fi
  "${BUILD_VENV}/bin/pip" install --upgrade pip wheel >/dev/null
  "${BUILD_VENV}/bin/pip" install -r "${REPO_DIR}/requirements.txt" pyinstaller >/dev/null
  PY_BIN="${BUILD_VENV}/bin/python"
fi

echo "Using build Python: ${PY_BIN}"
mkdir -p "${DIST_DIR}"
LOGO_PNG="${REPO_DIR}/openscribe/static/assets/sok-logo-512.png"

if [[ "${OS}" == "Darwin" && -f "${LOGO_PNG}" ]]; then
  ICONSET="${DIST_DIR}/icon.iconset"
  rm -rf "${ICONSET}"
  mkdir -p "${ICONSET}"
  for sz in 16 32 64 128 256 512; do
    sips -z "${sz}" "${sz}" "${LOGO_PNG}" --out "${ICONSET}/icon_${sz}x${sz}.png" >/dev/null
    if [[ "${sz}" -lt 512 ]]; then
      dbl=$((sz * 2))
      sips -z "${dbl}" "${dbl}" "${LOGO_PNG}" --out "${ICONSET}/icon_${sz}x${sz}@2x.png" >/dev/null
    fi
  done
  iconutil -c icns "${ICONSET}" -o "${DIST_DIR}/icon.icns" || true
  rm -rf "${ICONSET}"
fi

if [[ -f "${LOGO_PNG}" ]]; then
  "${PY_BIN}" -c "from PIL import Image; Image.open('${LOGO_PNG}').save('${DIST_DIR}/icon.ico', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])" 2>/dev/null || true
fi

"${PY_BIN}" -m PyInstaller --noconfirm --clean "${REPO_DIR}/openscribe.spec"

OUT_ARTIFACT=""
if [[ "${OS}" == "Darwin" ]]; then
  APP_BUNDLE="${DIST_DIR}/SOK OpenScribe.app"
  codesign --force --deep --sign - "${APP_BUNDLE}" >/dev/null 2>&1 || true
  DMG_ARCH="$([[ "${ARCH}" == "arm64" ]] && echo "arm64" || echo "x64")"
  DMG_NAME="SOK-OpenScribe-${VER}-macOS-${DMG_ARCH}.dmg"
  DMG_PATH="${DIST_DIR}/${DMG_NAME}"
  DMG_STAGE="$(mktemp -d)"
  cp -R "${APP_BUNDLE}" "${DMG_STAGE}/"
  ln -s /Applications "${DMG_STAGE}/Applications"
  rm -f "${DMG_PATH}"
  hdiutil create -volname "SOK OpenScribe ${VER}" -srcfolder "${DMG_STAGE}" -ov -format UDZO "${DMG_PATH}" >/dev/null
  rm -rf "${DMG_STAGE}"
  OUT_ARTIFACT="${DMG_PATH}"
  echo "Built macOS DMG: ${DMG_PATH}"
elif [[ "${OS}" == "Linux" ]]; then
  BIN_NAME="SOK-OpenScribe-${VER}-Linux-${ARCH}.tar.gz"
  tar -czf "${DIST_DIR}/${BIN_NAME}" -C "${DIST_DIR}" SOK-OpenScribe
  OUT_ARTIFACT="${DIST_DIR}/${BIN_NAME}"
  echo "Built Linux portable bundle: ${OUT_ARTIFACT}"
fi

if [[ -n "${PORTAL_PKG_DIR}" && -n "${OUT_ARTIFACT}" && -f "${OUT_ARTIFACT}" ]]; then
  mkdir -p "${PORTAL_PKG_DIR}"
  cp "${OUT_ARTIFACT}" "${PORTAL_PKG_DIR}/"
  (cd "${PORTAL_PKG_DIR}" && shasum -a 256 * > SHA256SUMS.txt 2>/dev/null || sha256sum * > SHA256SUMS.txt)
  echo "Synced $(basename "${OUT_ARTIFACT}") -> ${PORTAL_PKG_DIR}"
fi
