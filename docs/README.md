# OpenScribe

See also the full **[SOK OpenScribe Handbook (Complete Book)](openscribe_handbook.md)** (live at `/handbook`, 5.5 × 8.5 in PDF at [SOK_OpenScribe_Handbook.pdf](SOK_OpenScribe_Handbook.pdf), EPUB 3 at [SOK_OpenScribe_Handbook.epub](SOK_OpenScribe_Handbook.epub)), **[Product & System Architecture Guide](product_overview.md)** (`/guide#arch`), **[Product Marketing Brochure](product_brochure.md)** (`/guide#brochure`), and **[Market & Competitive Comparison Study](market_comparison.md)** (`/guide#compare`).

A capture station: describe a book, shoot left and right pages and inserts, review and retake,
build the `<identifier>_preimage.zip` package (plus optional searchable PDF, `_hocr.html.gz`, and `_djvu.txt`),
and hand it to Repub or stage locally in `scribe_books/<identifier>/`.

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
| `OPENSCRIBE_REPUB_URL` / `OPENSCRIBE_REPUB_TOKEN` | unset | Optional Repub server URL and DRF token override |

Tests: `pip install -r requirements-dev.txt && pytest`. `tests/test_portal_link.py` runs the station against the
real portal when the `openscribe-portal` repo is cloned next to this one (or `OPENSCRIBE_PORTAL_SRC` points at
it); otherwise it is skipped.

## Sign-in and scan agents

Each station has its own agents, kept in its database. Nothing on the station works until an
agent signs in.

- **First start:** the station asks for the first admin account. Once one agent exists, this
  setup screen is gone for good.
- **Admins** change Station settings, bind cameras and manage agents on **Station → Agents** (add,
  change role, reset password, deactivate). Admins can also scan.
- **Agents** create books, shoot, review, package and send to Repub. They do not see the Station page.
- **Switch agent** (header) signs the current agent out so the next one can sign in. A sign-in
  lasts a shift (**Station → Identity → Sign-in length**, 12 hours by default).
- Each agent can change their own password from their name in the header; other devices they
  are signed in on are signed out.
- **Who did what** is recorded: a new book's operator is the agent who created it (only an admin
  can reassign it), each leaf records who shot it, and each status event records who triggered it.
  The book's **Details** tab shows these. The scribe-format `status_history.log` stays `epoch,event`.
- Deactivating an agent, resetting their password or changing their role signs them out everywhere.
  A station always keeps at least one active admin, and admins cannot deactivate themselves.
- Five wrong passwords for one username within five minutes lock that username for a minute.
- Passwords are stored as PBKDF2-SHA256 hashes; the session cookie is HttpOnly and SameSite=Strict
  and only its SHA-256 is stored. Changing requests must carry the header `X-OpenScribe: 1`, which a
  page on another site cannot add.
- **Locked out?** From a shell on the station (same `OPENSCRIBE_DATA`):

  ```bash
  python -m openscribe reset-password USERNAME   # new password, reactivates, signs out everywhere
  python -m openscribe add-admin USERNAME        # add another admin
  ```

The app serves plain HTTP. On a station that is reached over the network (for example the Docker
setup, which listens on 0.0.0.0), put it behind HTTPS so passwords and cookies are not sent in
the clear.

## Central portal (optional)

A station can run on its own or be connected to an
[OpenScribe portal](https://github.com/ServantsOfKnowledge/openscribe-portal), which manages scanning
centers, stations, people and collection sets in one place and shows every station's books.

- **Connect:** an admin adds the station in the portal and gets a one-time code. On a new station choose
  **Connect to a central portal**; on one already in use, a station admin uses **Station → Central portal**.
  Enter the portal's address and the code.
- **Once connected,** the portal sets the station's identity, packaging, page-type rules, new-book defaults,
  sign-in length, collection sets and agents. Those fields are read-only on the Station page. Cameras stay
  local. Local agents can no longer sign in; the portal's admins (station admins here) and agents can.
- **Sync** runs every 30 seconds (and on **Sync now**): the station sends its camera status, changed books and
  status events, and gets its settings, collection sets and agents back. The header shows **Portal** with a
  green dot when the last sync worked.
- **Offline:** the last answer is cached in `<data>/portal_config.json`. Agents sign in from the synced
  password hashes, books are scanned and packaged as usual, and everything is sent once the portal is back.
  Changing a password needs the portal, so it works at every station.
- **Revoked** in the portal: the station says so on the Station page and keeps working with its cached copy.
- **Disconnect** returns the station to running on its own: it keeps the current settings and turns the
  portal's agents into local agents.
- Packages still go from the station straight to Repub; the portal only tracks their status.

Files in the data folder: `portal.json` (address, station token, sync cursors), `portal_config.json` (last
answer), `collection_sets.json` (sets from the portal).

## Where each setting lives

| Scope | Edited on | Stored in | Examples |
| --- | --- | --- | --- |
| Station: applies to every book (admin) | **Station** page (header), or the portal when connected | `<data>/station.json` (cameras only when connected) | Scanner name, scanning center, sign-in length, camera per role and its default rotation, JP2 compression and workers, background conversion, page-type rules, new-book defaults |
| Agents: who may use the station (admin) | **Station → Agents**, or the portal's People page when connected | `station.db` | Name, username, role, password, active |
| Book: one book | **New book** form, then the book's **Details** tab | `station.db` | Identifier, title, creator, language, collection set, page progression, ppi, publisher, date, volume, ISBN, notes; operator is the signed-in agent |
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
- Collection sets default to `openscribe/collection_sets.json` and can be added in the Station
  UI (stored in `<data>/collection_sets.json` when standalone) or synced from OpenScribe Portal.

## Workflow

The step bar on each book shows where it is and offers the next action.

1. **Capture.** **Shoot spread** (Space) fires the left and right cameras together. The first spread
   is typed Color Card (left) and Cover (right). **Shoot insert** (I) fires only the insert camera;
   the insert takes the next leaf number and is an ordinary page.
2. **Review.** Select a leaf to retype it (keys `1` to `9`, including **Title** `3`, **Technical** `4`, **Index** `5`), rotate it, or retake it (`R`). Marking **Title** or **Technical** pages automatically runs local OCR and optional **Open Library / Google Books** ISBN lookup so staff can confirm bibliographic metadata right away or before packaging (`M`). The **Pages** tab lists every page with a preview. Hover any shot for the
   magnifier: it loads the full-resolution image and shows it at 10%–200% (`Z` switches).
   **Finish capture** types the last spread Cover (left) and Color Card (right) and runs QC.
3. **Package.** Converts to JP2, writes `scandata.json`, `_meta.xml` and checksums, and zips.
   With background conversion on, each leaf is already converted right after it was shot, so
   packaging mostly zips. **Reopen capture** returns the book to Capture and discards the package.
4. **Send to Repub.** Submits `<identifier>_preimage.zip` (with `identifier.txt` and `metadata.xml`
   for Repub's `Scandir`) to Repub (`POST /submit/`) or copies it to `<data>/outbox/<identifier>/`
   if `repub_url` is blank. **Check Repub** refreshes status and pulls `under_correction` leaf notes;
   after retaking flagged leaves, **Submit corrections** uploads `<identifier>_corrections.zip`.

QC blocks packaging when leaf 0 is not a Color Card, the last spread has no Color Card, leaf
numbers have gaps, or there are fewer than two spreads. It warns when leaf 1 is not a Cover or a
Color Card sits mid-book (the usual sign of a reopened book whose old last spread was not retyped).

Book states use the scribe's event names:
`identifier_assigned → scribing → ready_for_packaging → packaging → packaging_completed → upload_queued`
(and `under_correction` when Repub requests leaf replacements).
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

Every route below except `/api/auth/*` needs a signed-in agent; `/api/station*` and
`/api/agents*` need an admin. POST, PUT, PATCH and DELETE need the header `X-OpenScribe: 1`.

| Method and path | Purpose |
| --- | --- |
| `GET /api/auth/status` | Whether the station needs setup, the signed-in agent, the portal connection |
| `POST /api/auth/enroll` | First run only: connect a new station to a portal |
| `GET /api/portal`, `POST /api/portal/enroll`, `/sync`, `/disconnect` | Central portal connection (admin) |
| `POST /api/auth/setup` | Create the first admin (only while the station has no agents) |
| `POST /api/auth/login`, `/logout` | Sign in and out (session cookie) |
| `POST /api/auth/password` | Change your own password |
| `GET` / `POST /api/agents`, `PATCH /api/agents/{id}` | List, add and change agents (admin) |
| `GET /api/config` | Page types, rotations, collection sets, new-book defaults, camera status |
| `GET` / `PUT /api/station` | Station settings (PUT takes a partial update, validates, saves, rebinds cameras) |
| `GET /api/station/cameras/detect` | Cameras found by gphoto2 and PTP/IP |
| `POST /api/station/cameras/test` | One test shot with an unsaved camera binding |
| `GET` / `POST /api/items` | List books / create a book |
| `GET` / `PATCH /api/items/{id}` | One book with leaves, QC and JP2 progress / edit book details |
| `POST /api/items/{id}/shoot`, `/shoot-insert` | Capture |
| `POST /api/items/{id}/finish`, `/reopen`, `/package`, `/push` | Workflow actions |
| `POST /api/items/{id}/repub-status`, `/submit-corrections` | Refresh Repub status / upload retaken leaves |
| `POST /api/collection-sets`, `PATCH /api/collection-sets/{name}` | Standalone collection sets (admin) |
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
- `_meta.xml` omits `rcs_key` and `repub_state` (the station tracks `repub_job_id` and `repub_state`
  in `station.db` and syncs them to the portal).
- `openscribe/processor.py` (crop, deskew, dewarp vendored from Repub) is kept for upcoming station-side
  processing; nothing calls it yet. It needs `opencv-python-headless` (and `page-dewarp` for dewarping).

## Repub integration

Configure `repub_url` and `repub_token` on **Station → Packaging** (or centrally in OpenScribe Portal,
or via `OPENSCRIBE_REPUB_URL` / `OPENSCRIBE_REPUB_TOKEN`). `RepubApiClient` in `openscribe/repub.py`
submits packages, checks job status, and runs the `under_correction` leaf-replacement round-trip.
