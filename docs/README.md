# OpenScribe POC - Detailed Documentation

A small capture station: describe an item, shoot left and right pages and inserts,
review and retake, build the `<identifier>_preimage.zip` package. Repub hand-off is a
stub (copies the package to an outbox) until the Repub client is connected.

## Run it (simulated cameras, no hardware)

```bash
pip install -r requirements.txt
python -m openscribe                       # http://127.0.0.1:8000
# or: uvicorn openscribe.app:create_app --factory --port 8000
```

Data goes to `./data` (override with `OPENSCRIBE_DATA`). Tests: `pip install -r requirements-dev.txt && pytest`.

## Real cameras (not yet tested on hardware)

```bash
sudo apt install gphoto2
gphoto2 --auto-detect                      # note each camera's usb:BUS,DEV port
cp openscribe.example.json openscribe.json # set camera_ports, scanner name, data_dir
```

Cameras are bound to roles by USB port. Set them to JPEG only. Scribe3 runs the Sony
A6300 on gphoto2 2.5.10 / libgphoto2 0.12.0; use those versions as the baseline.

## Workflow

1. New item: identifier, title, creator, language, collection set, page progression.
2. Shoot spread (Space): left and right fire together. The first spread is typed Color Card
   (left) and Cover (right). Shoot insert (I) fires the insert camera and takes the next leaf number.
3. Review: select a leaf to retype it (keys 1 to 8), rotate it, or retake it (R). Unselected leaves stay Normal.
   The Capture tab shows only the latest shots (hide them with the toggle); inserts appear there only when shot,
   and are ordinary pages in the strip. The Pages tab lists every page with a small preview, page type, rotation
   and retake. Hover any shot for the magnifier: it loads the untouched camera JPEG and shows it at 100% or 200%
   (key Z switches) so sharpness and text can be checked.
4. Finish capture: the last spread is typed Cover (left) and Color Card (right), then QC runs
   (leaf 0 is a Color Card, no gaps, the last spread has a Color Card).
5. Package: JPEG to JP2, `scandata.json`, `_meta.xml`, checksums, zip.
6. Queue for Repub: copies the package to `data/outbox/<identifier>/` (stub).

Defaults: ppi 360, rotation -90 left, 90 right, 90 insert (changeable per leaf).

## Package (matches the sample preimage)

```
<identifier>_preimage.zip   0000.jp2 ... NNNN.jp2 (unrotated) + scandata.json at the root
<identifier>_meta.xml       item metadata from the form and the collection set
<identifier>_checksums.json md5, sha1, crc32, sha256 for the zip, the xml and every zip member
```

`scandata.json`: `bookData.ppi` and one entry per leaf (`pageType`, `ppi`, `rotateDegree`,
`origFileName`, `cameraTime`); leaf 0 has no `origFileName`, as in the sample.
Status events are written to `data/items/<identifier>/status_history.log` as `epoch,event`
using the scribe's event names. Camera originals stay in `capture/`, retakes in `retakes/`.

## Look and feel

The UI follows the SOK Research Desk (research.servantsofknowledge.in): white page, Inter, near-black
primary (#171717), #ededed borders, 8 px radius, the SOK logo, highlight yellow for the selected row.
The logo and the Inter font ship in `openscribe/static/assets/` so stations work offline. The Pages list
turns each thumbnail by the leaf's rotation so pages read upright; the Capture view and the preview pane show
the camera's raw (sideways) frame so the magnifier stays exact.

## Known gaps

- JP2 conversion is slow: about 15 s per 24 MP page on one CPU, so a 200-page book is
  roughly 50 minutes on one core and about 6 minutes on eight. Next step: convert each
  leaf in the background right after it is shot, so packaging only zips.
- Page type list is provisional (Normal, Cover, Title, Index, Color Card, Foldout, Map, Insert).
- Collection sets are copied from the Scribe3 screenshot; `vijaya-evening-college` is missing
  because its collection string was not visible. Edit `openscribe/collection_sets.json`.
- `_meta.xml` omits `rcs_key` and `repub_state`; the Repub client will decide what it needs.
- Auto-asserting the last spread assumes it is on, as at ttscribe13.

## Next: Repub integration

Replace `OutboxClient` in `openscribe/repub.py` with a client built on the Repub repository's
client and API. It needs two methods, `submit(identifier, package_dir)` and `status(identifier)`.

---

## Development Notes

### Architecture
- **FastAPI** backend with SQLite store
- **Simulated/gphoto2** camera backends
- **Single-page HTML/JS** frontend (no build step)
- **Docker** support for containerized deployment

### Image Processing Pipeline
- `openscribe/processor.py`: crop, deskew, dewarp (vendored from servantsofknowledge/repub)
- Thumbnails generated with rotation applied for upright preview
- Magnifier shows rotated full-res image for sharpness checking

### State Machine
```
identifier_assigned → scribing → ready_for_packaging → packaging → packaging_completed → upload_queued
                    ↑              ↓                    ↓
                    └──────────────┴────────────────────┘
                    resume_capture (POST /api/items/{id}/state)
```

### API Endpoints
- `GET /api/config` - page types, rotations, camera status
- `POST /api/config/camera-backend` - switch simulated/gphoto2
- `POST /api/items` - create new item
- `POST /api/items/{id}/shoot` - shoot spread
- `POST /api/items/{id}/shoot-insert` - shoot insert
- `POST /api/items/{id}/leaves/{leaf}/retake` - retake leaf
- `PATCH /api/items/{id}/leaves/{leaf}` - edit page_type/rotate_degree
- `POST /api/items/{id}/finish` - QC and finish capture
- `POST /api/items/{id}/package` - build preimage package
- `POST /api/items/{id}/push` - queue for Repub
- `POST /api/items/{id}/state` - change state (with validation)

### Docker
```bash
docker compose up --build -d
# App at http://localhost:8000
```