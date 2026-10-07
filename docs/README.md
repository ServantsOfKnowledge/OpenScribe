# OpenScribe

A capture station: describe a book, shoot left and right pages and inserts, review and retake,
build the `<identifier>_preimage.zip` package and hand it to Repub. The Repub hand-off is a stub
(it copies the package to an outbox folder) until the Repub client is connected.

## Run it

```bash
pip install -r requirements.txt
python -m openscribe                       # http://127.0.0.1:8000
# or: uvicorn openscribe.app:create_app --factory --port 8000
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `OPENSCRIBE_DATA` | `./data` | Station database, `station.json` and every book's files |
| `OPENSCRIBE_CONFIG` | `./openscribe.json` if present | Seed settings for a new station (see `openscribe.example.json`) |
| `OPENSCRIBE_HOST` / `OPENSCRIBE_PORT` | `127.0.0.1` / `8000` | Where `python -m openscribe` listens |

Tests: `pip install -r requirements-dev.txt && pytest`.

## Where each setting lives

| Scope | Edited on | Stored in | Examples |
| --- | --- | --- | --- |
| Station: applies to every book | **Station** page (header) | `<data>/station.json` | Scanner name, scanning center, camera per role and its default rotation, JP2 compression and workers, background conversion, page-type rules, new-book defaults |
| Book: one book | **New book** form, then the book's **Details** tab | `station.db` | Identifier, title, creator, language, collection set, page progression, operator, ppi, publisher, date, volume, ISBN, notes |
| Leaf: one page image | Book's **Capture** and **Pages** tabs | `station.db` | Page type, rotation, retake |

- A new book copies the station's **New book defaults**. Changing the defaults later does not touch
  books already created.
- Book details can be edited until the book is packaged, then they lock. Reopen capture to edit.
- Scanner, scanning center and software come from the station at the time of packaging and are
  shown read-only on the book's Details tab.
- Settings files are read in this order, later ones winning: built-in defaults, the seed file
  (`OPENSCRIBE_CONFIG` or `./openscribe.json`), then `<data>/station.json`. The Station page writes
  only `station.json`. Older seed files with `camera_backend` + `camera_ports` and a top-level `ppi`
  still load.
- Collection sets come from `openscribe/collection_sets.json` (edit it and restart).

## Workflow

The step bar on each book shows where it is and offers the next action.

1. **Capture.** **Shoot spread** (Space) fires the left and right cameras together. The first spread
   is typed Color Card (left) and Cover (right). **Shoot insert** (I) fires only the insert camera;
   the insert takes the next leaf number and is an ordinary page.
2. **Review.** Select a leaf to retype it (keys 1 to 8), rotate it, or retake it (R). Unselected
   leaves stay Normal. The **Pages** tab lists every page with a preview. Hover any shot for the
   magnifier: it loads the full-resolution image and shows it at 100% or 200% (Z switches).
   **Finish capture** types the last spread Cover (left) and Color Card (right) and runs QC.
3. **Package.** Converts to JP2, writes `scandata.json`, `_meta.xml` and checksums, and zips.
   With background conversion on, each leaf is already converted right after it was shot, so
   packaging mostly zips. **Reopen capture** returns the book to Capture and discards the package.
4. **Send to Repub.** Copies the package to `<data>/outbox/<identifier>/` (stub).

QC blocks packaging when leaf 0 is not a Color Card, the last spread has no Color Card, leaf
numbers have gaps, or there are fewer than two spreads. It warns when leaf 1 is not a Cover or a
Color Card sits mid-book (the usual sign of a reopened book whose old last spread was not retyped).

Book states use the scribe's event names:
`identifier_assigned → scribing → ready_for_packaging → packaging → packaging_completed → upload_queued`.
Reopen goes back to `scribing` from `ready_for_packaging` or `packaging_completed`. There is no
free-form state change.

## Package (matches the sample preimage)

```
<identifier>_preimage.zip    0000.jp2 ... NNNN.jp2 (unrotated) + scandata.json at the root
<identifier>_meta.xml        book fields, collection set, station identity, ppi, image count
<identifier>_checksums.json  md5, sha1, crc32, sha256 for the zip, the xml and every zip member
```

`scandata.json`: `bookData.ppi` and one entry per leaf (`pageType`, `ppi`, `rotateDegree`,
`origFileName`, `cameraTime`), using the book's ppi; leaf 0 has no `origFileName`, as in the sample.
Status events go to `<data>/items/<identifier>/status_history.log` as `epoch,event`. Camera JPEGs
stay in `capture/`, retaken ones in `retakes/`.

## Cameras

Bound per role (left, right, insert) on **Station → Cameras**:

| Connection | Port or address |
| --- | --- |
| Simulated | none; draws pages for testing |
| gphoto2 over USB | `usb:BUS,DEV` from **Detect cameras** |
| PTP | `usb:BUS,DEV`, or `host:port` with "PTP over the network" |
| HTTP snapshot URL | `http://camera/snapshot.jpg`, optional user and password |
| Video device (v4l2) | `/dev/video0`; needs `opencv-python-headless` |

USB ports can change when a cable is replugged; detect again after moving cables. Set cameras to
JPEG only. Scribe3 runs the Sony A6300 on gphoto2 2.5.10 / libgphoto2 0.12.0; use that as the
baseline. The real-camera backends are not yet tested on hardware.

## API

| Method and path | Purpose |
| --- | --- |
| `GET /api/config` | Page types, rotations, collection sets, new-book defaults, camera status |
| `GET` / `PUT /api/station` | Station settings (PUT takes a partial update, validates, saves, rebinds cameras) |
| `GET /api/station/cameras/detect` | Cameras found by gphoto2 and PTP/IP |
| `POST /api/station/cameras/test` | One test shot with an unsaved camera binding |
| `GET` / `POST /api/items` | List books / create a book |
| `GET` / `PATCH /api/items/{id}` | One book with leaves, QC and JP2 progress / edit book details |
| `POST /api/items/{id}/shoot`, `/shoot-insert` | Capture |
| `POST /api/items/{id}/finish`, `/reopen`, `/package`, `/push` | Workflow actions |
| `GET /api/items/{id}/qc`, `/history` | Checks and status history |
| `PATCH /api/items/{id}/leaves/{n}` | Page type or rotation |
| `POST /api/items/{id}/leaves/{n}/retake` | Retake one leaf |
| `GET /api/items/{id}/leaves/{n}/thumb`, `/image` | Upright preview, upright full resolution |

## Look and feel

Follows the SOK Research Desk (research.servantsofknowledge.in): white page, Inter, near-black
primary, light borders, 8 px radius, the SOK logo, highlight yellow for the current step and the
selected leaf. The logo and the Inter font ship in `openscribe/static/assets/` so stations work offline.

## Known gaps

- Real-camera backends are untested on hardware.
- JP2 conversion costs about 15 s of CPU per 24 MP page; background conversion spreads it over
  the capture session but a slow station can still fall behind on a fast operator.
- The page type list is provisional (Normal, Cover, Title, Index, Color Card, Foldout, Map, Insert).
- `vijaya-evening-college` is missing from the collection sets: its collection string was not
  visible in the Scribe3 screenshot.
- `_meta.xml` omits `rcs_key` and `repub_state`; the Repub client will decide what it needs.
- `openscribe/processor.py` (crop, deskew, dewarp vendored from Repub) is not used by the station.

## Next: Repub integration

Replace `OutboxClient` in `openscribe/repub.py` with a client built on the Repub repository's
client and API. It needs two methods, `submit(identifier, package_dir)` and `status(identifier)`.
