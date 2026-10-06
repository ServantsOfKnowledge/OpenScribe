# OpenScribe POC

Book capture station for Servants of Knowledge. Shoot, review, package, and send to Repub.

**Quick start:**
```bash
pip install -r requirements.txt
python -m openscribe   # http://127.0.0.1:8000
```

**Docker:**
```bash
docker compose up --build -d
```

**Real cameras:** Install `gphoto2`, run `gphoto2 --auto-detect`, update `openscribe.json` with USB ports, then select "gphoto2" in the UI header.

Full documentation: [docs/README.md](docs/README.md)