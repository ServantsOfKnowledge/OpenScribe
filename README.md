# SOK OpenScribe

Archival book capture station — developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) (Publisher: Servants of Knowledge; Lead Architect & Maintainer: Omshivaprakash). Drive paired DSLRs via pre-warmed persistent `gphoto2 --shell` sessions with background keep-alive (`Book`, `Folio alone`, or `Book + Folio` with insert-only folio preview), shoot with **`Space` or `F13` USB foot pedal** in a **Full-Screen Scribing Workspace (`E`)** using a **single-decode 24 MP in-memory CV pipeline, 1/4 DCT preview thumbnails, zero-copy hardlinks & `O(1)` undo** (~14.4 s/spread wait saved on 24 MP spreads), follow the guided **Book Prep → Auto-Applied Laser Preset & 1-Click Auto-Detect Page Edges → Automatic Spread 2+** workflow, count book pages from **`0` starting at Cover** (excluding opening/closing Color Cards from deliverable PDFs while stamping a transparent identifier QR code on page 1 of Spread 2), run **Package & Next book** asynchronously (`opj_compress` CLI fast path + parallel checksums) with header status tracking, inspect OCR + ISBN metadata with **Metadata & Rights (`M`)**, launch from a **Desktop Tray Applet** (`install-desktop --tray --autostart`), and sync releases & fleet updates from [OpenScribe-Portal](https://github.com/ServantsOfKnowledge/OpenScribe-Portal).

## Architecture: Local Station + Central Portal

- **OpenScribe (this repo)** **must run on the station machine connected to the cameras** (installed natively or via Docker on Linux) because cameras attach via local USB (`gphoto2` / `v4l2` / `ptp`), images/JP2s are processed locally at high bandwidth, and offline scanning keeps working seamlessly when internet drops.
- **OpenScribe-Portal** runs on your **main server** at a remote HTTPS domain (`./scripts/install-portal.sh --domain portal.servantsofknowledge.in`), tracks outdated stations, and pushes 1-click or automatic software updates.

## Quick Deploy, Tray Launcher & Auto-Updater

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

Once running, inspect all CLI tools (`gphoto2`, `tesseract`, `OpenCV`, `PyMuPDF`, `Pillow JP2`, `OpenSSL`, `v4l2-ctl`), `/etc/hosts` resolution, running commit/release status, and background workers under **Station → System info** (`#/station/system`).

Manual run:
```bash
pip install -r requirements.txt
python -m openscribe          # http://127.0.0.1:8000 (or set OPENSCRIBE_PORT=8001 OPENSCRIBE_HTTPS_PORT=8443)
python -m openscribe update   # check/pull fast-forward updates on native git checkouts
pytest                        # 112 passing automated tests (after: pip install -r requirements-dev.txt)
```

## Docker Bottlenecks & Notes

- **macOS Docker USB Limit:** Docker Desktop for macOS runs inside a Linux VM that cannot pass USB DSLRs (`gphoto2`) into containers. Use `./scripts/install-station.sh --mode native` (or `python -m openscribe app`) for USB DSLRs on macOS, or `--mode docker` for Mobile Phone LAN Cameras (`https://<ip>:8443/camera`) and Simulator testing.
- **Linux USB Drops / Port Shifts (`Error -53` / Changing `usb:BUS,DEV`):** Desktop `gvfs-gphoto2-volume-monitor` and Linux USB autosuspend can drop or re-number cameras across sessions. OpenScribe now binds cameras by **hardware serial number** (`serial`), auto-reattaches moved USB ports on detection/capture/reconnect (`POST /api/cameras/reconnect`), disables camera USB autosuspend via udev rules + mounts `/run/udev` in `docker-compose.usb.yml`, or lets you switch cleanly from Docker to native Linux + `systemd` with `sudo ./scripts/install-station.sh --to-native`.
- **Offline Remote Stations:** External ISBN lookups and Repub uploads stay flagged **Open · awaiting internet**, stage cleanly in `./scribe_books/`, and sync/catch up automatically when the Portal returns.

Full documentation: [docs/README.md](docs/README.md) · Handbook: [docs/openscribe_handbook.md](docs/openscribe_handbook.md) · Station Feature Handout (PDF): [docs/SOK_OpenScribe_Handout.pdf](docs/SOK_OpenScribe_Handout.pdf)
