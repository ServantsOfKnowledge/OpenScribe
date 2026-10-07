# OpenScribe

Book capture station for Servants of Knowledge. Shoot left and right pages and inserts with
two or three cameras, review, package as a preimage zip, and hand the package to Repub.

```bash
pip install -r requirements.txt
python -m openscribe          # http://127.0.0.1:8000, simulated cameras, data in ./data
pytest                        # after: pip install -r requirements-dev.txt
```

Docker: `docker compose up --build -d`, then open http://localhost:8000. Keep `./data` on a volume.

On first start the station asks for its first admin account; the admin then adds scan agents
on **Station → Agents**. Locked out? `python -m openscribe reset-password USERNAME` from a shell on the station.

Real cameras: install `gphoto2`, open **Station → Cameras**, press **Detect cameras**, bind one
camera to each role, take a test shot, save.

Full documentation: [docs/README.md](docs/README.md)
