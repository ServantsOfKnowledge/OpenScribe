# SOK OpenScribe — Packaging, Distribution & Access Control Reference

**Audience:** System Administrators, Fleet Leads, and Maintainers deploying **SOK OpenScribe** to approved remote digitization centers across Linux, macOS, and Windows.

---

## 1. Distribution Artifacts Built by `scripts/build-dist.sh`

OpenScribe uses standard Python packaging ([pyproject.toml](../pyproject.toml)) with all frontend assets, collection sets, and documentation bundled as package data:

| Artifact | Built By | Target Use Case | Contents |
| --- | --- | --- | --- |
| `openscribe-0.3.0-py3-none-any.whl` | `pip wheel --no-deps` | Cross-platform install via `pip` / `install.sh` / `install.ps1` | `openscribe/` Python modules, `collection_sets.json`, `static/` HTML/JS/assets, console entry point `openscribe = openscribe.__main__:main` |
| `openscribe-0.3.0-bundle.tar.gz` | `build-dist.sh` | Offline / air-gapped remote installations | `pyproject.toml`, `requirements.txt`, `openscribe/`, `scripts/install.sh`, `scripts/install.ps1` |
| `openscribe_0.3.0_all.deb` | `dpkg-deb` | Turnkey Ubuntu / Debian stations (`apt install ./openscribe_0.3.0_all.deb`) | Wheel + venv bootstrap in `/opt/openscribe`, Debian `Depends:` (`gphoto2`, `tesseract-ocr`, `libopenjp2-tools`, `v4l-utils`, `openssl`), USB `udev` power-on rules, `openscribe.service` unit, `/usr/local/bin/openscribe-station` wrapper |
| `SOK-OpenScribe-0.3.0-macOS-<arch>.dmg` | `build-desktop.sh` (`PyInstaller` + `hdiutil`) | Double-click macOS desktop app | Signed/ad-hoc `SOK OpenScribe.app` (bundled FastAPI, Uvicorn, OpenCV, PyMuPDF, static UI) writing data to `~/Library/Application Support/SOK OpenScribe/data` |
| `SOK-OpenScribe-0.3.0-Windows-x64.exe` | `build-desktop.ps1` (`PyInstaller`) | Double-click Windows desktop app | Standalone `.exe` launching OpenScribe server (`:8001` & `:8443`), Mobile Phone LAN Camera + Webcams, writing data to `%LOCALAPPDATA%\SOK OpenScribe\data` |
| `install.sh` & `install.ps1` | Authored scripts | Zero-clone 1-command bootstrapper on any Linux, macOS, or Windows box | Fetches `.whl`/bundle, installs OS packages (`apt` / `brew` / `winget`), sets up `.venv`, service (`systemd` / `LaunchAgent` / Windows Shortcut), desktop tray, and auto-enrolls with Portal |
| `SHA256SUMS.txt` | `shasum -a 256` | Package integrity verification | Checksums for all release artifacts |

### Automated GitHub Actions Release Pipeline & Live Portal Sync

1. Pushing any tag `v*` (or triggering `.github/workflows/release.yml` manually via **Run workflow**) runs `pytest -q` and builds **Ubuntu (`.deb`, `.whl`, `.tar.gz`), macOS (`.dmg`), Windows (`.exe`)**, plus `SHA256SUMS.txt` in one GitHub Release.
2. On your Portal host, sync all published release assets straight into live `<portal-data>/packages/` (without rebuilding Docker):
   ```bash
   ./scripts/sync-release-packages.sh --release v0.3.0
   # or from a local build checkout:
   ./scripts/sync-release-packages.sh --from-dist ../OpenScribe/dist
   ```

### Building & Syncing Packages into OpenScribe-Portal

```bash
cd /path/to/OpenScribe
./scripts/build-dist.sh --sync-portal ../OpenScribe-Portal/portal/static/packages
```

This builds everything cleanly into `dist/` and copies the verified artifacts directly into `OpenScribe-Portal/portal/static/packages/` (where `Dockerfile` includes `COPY portal/ ./portal/` so both native and Docker Portal deployments serve fresh packages immediately).

---

## 2. How Approved-User Access Control Works

To guarantee that **only approved users & centers** can download packages and operate stations (without needing GitHub accounts on every workstation):

### Layer 1: Portal-Gated Installer Downloads (`OpenScribe-Portal`)
- **Routes in [OpenScribe-Portal/portal/app.py](../../OpenScribe-Portal/portal/app.py):**
  - `GET /api/packages`: requires an active Portal `admin` or `center_admin` cookie session.
  - `GET /packages/{filename}`: authorizes **either**:
    1. A signed-in Portal `admin` / `center_admin` session, **or**
    2. An active, unexpired **one-time enrollment code** (`?code=ABCD-EFGH-JKLM` or header `X-OpenScribe-Enroll`) validated via `Portal.valid_enroll_code()` **without consuming the code**.
- **End-to-End 1-Command Handoff:**
  1. A Portal Admin creates a new station in **Stations → Add a station** (or clicks **New code**), generating a 48-hour one-time code (`ABCD-EFGH-JKLM`).
  2. Portal displays ready-to-copy Linux/macOS (`curl ... install.sh?code=...`) and Windows (`irm ... install.ps1?code=...`) setup commands right below the code (`codeCallout()`).
  3. On the remote workstation, `install.sh` / `install.ps1` downloads `openscribe-*.whl` using `?code=...` (rate-limited & validated by `Portal.valid_enroll_code()`), starts the local OpenScribe service, and **immediately consumes** the code via `POST http://127.0.0.1:8001/api/auth/enroll`.
  4. Once enrolled, any retry of the download URL with that old code returns `403` because `enroll_code_hash` has been cleared.

### Layer 2: Station Runtime Auth Gate (`OPENSCRIBE_REQUIRE_APPROVED_AUTH`)
- Defined in [openscribe/config.py](../openscribe/config.py) (`Settings.require_approved_auth`, env var `OPENSCRIBE_REQUIRE_APPROVED_AUTH=1`, installer flag `--require-approved-auth` / `-RequireApprovedAuth`):
  - `Station.setup_needed()` returns `False` so open anonymous "Create first local admin" (`#setupform`) is disabled.
  - `POST /api/auth/setup` returns HTTP `403` (`AuthError`) refusing local unapproved setup.
  - `Station.enroll_allowed()` stays `True` until Portal enrollment succeeds (`POST /api/auth/enroll`).
  - If **SOK Mantapa** (`OPENSCRIBE_SOK_PORTAL_ENABLED=1`) is enabled, approved `@servantsofknowledge` staff sign in directly via `POST /api/auth/login` (`provider="sok_mantapa"`).
  - Leave `OPENSCRIBE_REQUIRE_APPROVED_AUTH=0` (default) for standalone local/developer deployments where the operator creates their own first local admin.

---

## 3. Native Systemd + Portal Auto-Enroll in `scripts/install-station.sh`

For Git-based workstation deployments (`./scripts/install-station.sh --mode native --station-name ... --portal ... --code ...`):
- Persists `OPENSCRIBE_SOK_PORTAL_ENABLED`, `OPENSCRIBE_SOK_PORTAL_URL`, and `OPENSCRIBE_REQUIRE_APPROVED_AUTH` in both `.env` and `/etc/systemd/system/openscribe.service`.
- Wait-polls `http://127.0.0.1:<port>/api/auth/status` after `systemctl restart openscribe.service` and automatically executes `POST /api/auth/enroll` before exiting in native mode (parity with Docker mode).

---

## 4. Packaging Decisions & Platform Notes

- **Why Native Installer + `.deb` > Docker for USB DSLRs:** Docker containers cannot receive USB DSLRs from macOS or Windows hosts, and Linux `gvfs`/autosuspend frequently drops USB claims (`Error -53`). Native `.deb` / `install.sh` + bundled udev rules + serial-number rebinding gives maximum DSLR reliability while keeping Docker available (`docker-compose.yml`) for mobile-only / headless servers.
- **Standalone Tray & Desktop Shortcuts Outside a Git Checkout:** [openscribe/__main__.py](../openscribe/__main__.py) `create_desktop_shortcut()` detects when `openscribe` runs from a wheel (`site-packages`, where no `.git` exists) and sets desktop/LaunchAgent working directories cleanly to `OPENSCRIBE_HOME` (or `~/OpenScribe`) rather than read-only `site-packages`.
