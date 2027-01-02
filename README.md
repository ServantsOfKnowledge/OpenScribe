# SOK OpenScribe

**Release:** `v0.4.3 · Takshashila` · Documentation synced with `v0.4.3` ([CHANGELOG](CHANGELOG.md))

Archival book capture station — developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) (Publisher: Servants of Knowledge; Lead Architect & Maintainer: Omshivaprakash). Drive paired DSLRs via pre-warmed persistent `gphoto2 --shell` sessions with background keep-alive (`Book`, `Folio alone`, or `Book + Folio` with insert-only folio preview), shoot continuously with **`Space` or `F13` USB foot pedal** in a **Minimal / Full-Screen Scribing Workspace (`E`)**, use a **single-decode 24 MP in-memory CV pipeline, isolated capture/processing pools, 1/4 DCT preview thumbnails with immutable HTTP caching, zero-copy hardlinks, single-leaf surgical `.undo/` & capped retakes**, focus **Title** first in **New book** to auto-generate unique **Unicode-transliterated IA identifiers (`5–80` chars)** locked until **Edit**, detect & repair pagination errors from the beginning (**Start p. 1 from beginning**), package sequentially (`archive_pipeline_concurrency=1`) into **IA Standard (`<id>_jp2.zip` + `<id>_orig_jp2.tar`)** or Legacy 3-ZIPs, stream resumable async chunked uploads (`?async=1`) with SHA-256 verification to [OpenScribe-Portal](https://github.com/ServantsOfKnowledge/OpenScribe-Portal) (where **Final QA**, server PDF/OCR builds, and the **Repub Source/Derived Catalog Converter** run) or directly to **Repub / `scribe_books/`**, inspect OCR + ISBN metadata with **Metadata & Rights (`M`)**, launch from a **Desktop Tray Applet** (`install-desktop --tray --autostart`), trigger **Restart service** locally or remotely, and navigate cleanly on mobile or desktop via the responsive popover menu.

## Architecture: Local Station + Central Portal

- **OpenScribe (this repo)** **must run on the station machine connected to the cameras** (installed natively or via Docker on Linux) because cameras attach via local USB (`gphoto2` / `v4l2` / `ptp`), images/JP2s are processed locally at high bandwidth, and offline scanning keeps working seamlessly when internet drops.
- **OpenScribe-Portal** runs on your **main server** at a remote HTTPS domain (`./scripts/install-portal.sh --domain portal.servantsofknowledge.in`), tracks outdated stations, and pushes 1-click or automatic software updates.

## Quick Deploy, Distributable Installers & Auto-Updater

### Turnkey Quick Installer (Zero Git Clone — Linux, macOS, Windows)
Approved remote digitization centers can install OpenScribe in one command (using DSLRs, USB webcams, HTTP IP cameras, or Smartphone LAN cameras):

```bash
# Linux / macOS (fetches package from your Portal using an issued one-time code, installs deps + service + tray):
curl -fsSL "https://portal.servantsofknowledge.in/packages/install.sh?code=ABCD-EFGH-JKLM" | \
  bash -s -- --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM --station-name mycenter01.local --require-approved-auth

# Debian / Ubuntu .deb workstation package:
sudo apt update && sudo apt install -y ./openscribe_0.3.0_all.deb

# Build Ubuntu .deb + .whl + bundle, OR build standalone desktop .dmg / .exe:
./scripts/build-dist.sh --sync-portal ../OpenScribe-Portal/portal/static/packages
./scripts/build-desktop.sh   # macOS .app + .dmg (CI workflow .github/workflows/release.yml builds Linux/macOS/Windows)
```

Guides: **[Remote Center Quick Start (For Anyone)](docs/remote_station_quick_start.md)** ([PDF](docs/SOK_OpenScribe_Remote_Quick_Start.pdf)) · **[Packaging & Access Control Reference](docs/packaging_and_distribution.md)** · Windows PowerShell installer: [scripts/install.ps1](scripts/install.ps1)

### Git Station Deployment & Docker-to-Native Conversion

```bash
# Linux workstation with USB DSLRs (auto-detects Ubuntu deps, adds local /etc/hosts entry, passes /dev/bus/usb):
./scripts/install-station.sh --station-name ttscribe01.local --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM

# Check Ubuntu/macOS dependencies only:
./scripts/install-station.sh --check-deps

# Install desktop launcher + system tray applet (HTTPS camera status & quick launch):
python3 -m openscribe install-desktop --tray --autostart --url https://127.0.0.1:8443

# Convert an existing Docker station to a native Python + systemd install for desktop user `scribe`:
sudo ./scripts/install-station.sh --to-native --user scribe

# Install/repair desktop launcher + system tray autostart for a specific user when running as root:
/opt/OpenScribe/.venv/bin/python -m openscribe install-desktop --user scribe --autostart --url http://127.0.0.1:8001
/opt/OpenScribe/.venv/bin/python -m openscribe install-desktop --user scribe --tray --autostart --url http://127.0.0.1:8001

# Manage native systemd service (auto-starts on machine boot):
sudo systemctl status openscribe     # or start / stop / restart
sudo journalctl -u openscribe -f     # live logs

# Enable host auto-updater watcher (processes Portal & UI "Update now" triggers for Docker or systemd):
./scripts/update-station.sh --install-cron

# Or pull & update manually (or check CLI release status):
./scripts/update-station.sh --check
./scripts/update-station.sh
```

Once running, inspect all CLI tools (`gphoto2`, `tesseract`, `OpenCV`, `PyMuPDF`, `Pillow JP2`, `OpenSSL`, `v4l2-ctl`), `/etc/hosts` resolution, running commit/release status, background workers, and trigger **Restart service** (`POST /api/station/restart` or remote Portal command) under **Station → System info** (`#/station/system`).

Manual run:
```bash
pip install -r requirements.txt
python -m openscribe          # http://127.0.0.1:8000 (or set OPENSCRIBE_PORT=8001 OPENSCRIBE_HTTPS_PORT=8443)
python -m openscribe update   # check/pull fast-forward updates on native git checkouts
pytest                        # 165 passing automated tests (after: pip install -r requirements-dev.txt)
```

## Docker Bottlenecks & Notes

- **macOS Docker USB Limit:** Docker Desktop for macOS runs inside a Linux VM that cannot pass USB DSLRs (`gphoto2`) into containers. Use `./scripts/install-station.sh --mode native` (or `python -m openscribe app`) for USB DSLRs on macOS, or `--mode docker` for Mobile Phone LAN Cameras (`https://<ip>:8443/camera`) and Simulator testing.
- **Linux USB Drops / Port Shifts (`Error -53` / Changing `usb:BUS,DEV`):** Desktop `gvfs-gphoto2-volume-monitor` and Linux USB autosuspend can drop or re-number cameras across sessions. OpenScribe now binds cameras by **hardware serial number** (`serial`), auto-reattaches moved USB ports on detection/capture/reconnect (`POST /api/cameras/reconnect`), disables camera USB autosuspend via udev rules + mounts `/run/udev` in `docker-compose.usb.yml`, or lets you switch cleanly from Docker to native Linux + `systemd` with `sudo ./scripts/install-station.sh --to-native`.
- **Offline Remote Stations:** External ISBN lookups and Repub uploads stay flagged **Open · awaiting internet**, stage cleanly in `./scribe_books/`, and sync/catch up automatically when the Portal returns.

Full documentation: [docs/README.md](docs/README.md) · Handbook: [docs/openscribe_handbook.md](docs/openscribe_handbook.md) · Feature Handout (PDF): [docs/SOK_OpenScribe_Handout.pdf](docs/SOK_OpenScribe_Handout.pdf) · SOK Mantapa Implementation ([Doc](docs/mantapa_implementation_plan.md) · [PDF](docs/SOK_OpenScribe_Mantapa_Implementation.pdf) · [Tech Ref](docs/sok_mantapa_integration.md))

![SOK OpenScribe V-Cradle Station Setup](openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)

## Hardware & Procurement Guides (India & Archival Standards)

- **[Archival LED Lighting Procurement Guide](docs/led_procurement_guide.md)** ([PDF](docs/SOK_OpenScribe_LED_Procurement_Guide.pdf)) — CRI ≥ 95 (`R9 ≥ 85`), 5000K–5600K flicker-free DC bar / studio panel specs, upright V-cradle `45°` diagram, and Indian BOM.
- **[Camera Alternatives vs. APS-C Baseline](docs/camera_comparison_aps_c.md)** ([PDF](docs/SOK_OpenScribe_Camera_Comparison.pdf)) — Side-by-side optical & PPI audit of Sony A6000–A6400 / Canon M50 II vs RPi Cam 3/HQ/AI, Radxa, and OBSBOT webcams/PTZ.
- **[USB Shutter Buttons & Foot Pedals Guide](docs/usb_shutter_and_foot_pedals.md)** ([PDF](docs/SOK_OpenScribe_USB_Triggers_Guide.pdf)) — `F13` zero-typing foot pedals and DIY cradle dome switch triggers with Indian supplier links.

## Documentation by Release

Station and Portal documentation tracks each release (`vX.Y.Z · Codename` pill in the top bar; full notes in [CHANGELOG.md](CHANGELOG.md)):

- **`v0.4.3 · Takshashila`** — Sequential 1-at-a-time Package/Sync/Prune queue, packaging revisit guard & missing-package reset, async `?async=1` commit/verify polling, Portal live archive reconciliation, Repub Source/Derived Catalog Converter (`Portal #/system`), fast paginated `Pages` + thumbnail caching, 1-retake cap & redundant copy cleanup, beginning-first pagination repair, responsive mobile popover menu, and updated Repub/Archive workflow docs.
- **`v0.4.2 · Takshashila`** — IA Standard `<id>_jp2.zip` + `<id>_orig_jp2.tar` format (~70% space savings), Station & Portal Legacy 3-ZIP → IA JP2 converters, Portal Final QA & server PDF/OCR builds, surgical undo / capped upright / retake compaction, minimal full-screen Scan UI, and parallel chunked spread edge cropping.
- **`v0.4.1 · Takshashila`** — Quiesced updates/restarts (pausing capture & archive transfers cleanly before restart), tag-safe updater (`--force --tags`), and SemVer `bump-version.py`.
- **`v0.4.0 · Takshashila`** — Auto-package on Finish, resumable 4 MiB chunked server archive sync, multi-tier server storage + verified safe local prune, and Fleet Maintenance Pause.
- **`v0.3.0 · Nalanda`** — UUID item folders (`items/<uuid>/`), Title-first transliterated identifiers, SOK Mantapa auth/sync, turnkey `.deb`/`.dmg`/`.exe`/`.whl` installers, and Handbook/Guides PDF bundle.
