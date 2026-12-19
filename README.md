# SOK OpenScribe

Archival book capture station — developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) (Publisher: Servants of Knowledge; Lead Architect & Maintainer: Omshivaprakash). Shoot left/right spreads and single-camera folios (`Book`, `Folio alone`, or `Book + Folio` with insert-only folio preview), preview live calibrated camera angles & rotated test shots, run non-destructive 1:1 crop/deskew and Self-QA, run OCR + ISBN metadata lookup with **Metadata & Rights (`M`)**, enforce station-allowed collections & default scanning type, build archival preimages + deliverable searchable PDFs (with page-2 identifier QR and Color Cards kept archival-only), and sync to [OpenScribe-Portal](https://github.com/ServantsOfKnowledge/OpenScribe-Portal) and Repub.

## Architecture: Local Station + Central Portal

- **OpenScribe (this repo)** **must run on the station machine connected to the cameras** (installed natively or via Docker on Linux) because cameras attach via local USB (`gphoto2` / `v4l2` / `ptp`), images/JP2s are processed locally at high bandwidth, and offline scanning keeps working seamlessly when internet drops.
- **OpenScribe-Portal** runs on your **main server** at a remote HTTPS domain (`./scripts/install-portal.sh --domain portal.servantsofknowledge.in`).

## Quick Deploy (Docker Preferred)

```bash
# Linux workstation with USB DSLRs (auto-detects Ubuntu deps, adds local /etc/hosts entry, passes /dev/bus/usb):
./scripts/install-station.sh --station-name ttscribe01.local --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM

# Check Ubuntu/macOS dependencies only:
./scripts/install-station.sh --check-deps

# macOS workstation with USB DSLRs (native desktop launcher, since Docker VM blocks USB DSLRs):
./scripts/install-station.sh --mode native --station-name ttscribe01.local
```

Once running, inspect all CLI tools (`gphoto2`, `tesseract`, `OpenCV`, `PyMuPDF`, `Pillow JP2`, `OpenSSL`, `v4l2-ctl`), `/etc/hosts` resolution, and background workers under **Station → System info** (`#/station/system`).

Manual run:
```bash
pip install -r requirements.txt
python -m openscribe          # http://127.0.0.1:8000 (or set OPENSCRIBE_PORT=8001 OPENSCRIBE_HTTPS_PORT=8443)
pytest                        # after: pip install -r requirements-dev.txt
```

## Docker Bottlenecks & Notes

- **macOS Docker USB Limit:** Docker Desktop for macOS runs inside a Linux VM that cannot pass USB DSLRs (`gphoto2`) into containers. Use `./scripts/install-station.sh --mode native` (or `python -m openscribe app`) for USB DSLRs on macOS, or `--mode docker` for Mobile Phone LAN Cameras (`https://<ip>:8443/camera`) and Simulator testing.
- **Linux USB Lock (`Error -53`):** Desktop `gvfs-gphoto2-volume-monitor` steals USB DSLRs before containers claim them. `scripts/install-station.sh` stops/masks it automatically and combines `docker-compose.yml` + `docker-compose.usb.yml`.
- **Offline Remote Stations:** External ISBN lookups and Repub uploads stay flagged **Open · awaiting internet**, stage cleanly in `./scribe_books/`, and sync/catch up automatically when the Portal returns.

Full documentation: [docs/README.md](docs/README.md) · Handbook: [docs/openscribe_handbook.md](docs/openscribe_handbook.md) · Station Feature Handout (PDF): [docs/SOK_OpenScribe_Handout.pdf](docs/SOK_OpenScribe_Handout.pdf)
