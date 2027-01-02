# OpenScribe

**Release:** `v0.4.3 · Takshashila` · Documentation updated for `v0.4.3` ([CHANGELOG](../CHANGELOG.md))

See also the full **[SOK OpenScribe Handbook (Complete Book)](openscribe_handbook.md)** (live at `/handbook`, 5.5 × 8.5 in PDF at [SOK_OpenScribe_Handbook.pdf](SOK_OpenScribe_Handbook.pdf), EPUB 3 at [SOK_OpenScribe_Handbook.epub](SOK_OpenScribe_Handbook.epub)), **[Sync to Server, Final QA & Correction Workflow](sync_qa_and_correction_workflow.md)** ([PDF](SOK_OpenScribe_Sync_QA_Correction_Guide.pdf)), **[Server Archive & Maintenance Admin Guide](server_archive_admin_guide.md)** ([PDF](SOK_OpenScribe_Server_Archive_Admin_Guide.pdf)), **[Server Archive Sync & Multi-Tier Backups](server_archive_sync.md)**, **[Remote Center Quick Start (For Anyone)](remote_station_quick_start.md)** ([PDF](SOK_OpenScribe_Remote_Quick_Start.pdf)), **[Packaging, Distribution & Access Control](packaging_and_distribution.md)**, **[OpenScribe Station Feature Handout (PDF)](SOK_OpenScribe_Handout.pdf)** (live at `/handout`), **[Archival LED Lighting Procurement Guide](led_procurement_guide.md)** ([PDF](SOK_OpenScribe_LED_Procurement_Guide.pdf)), **[Camera Comparison vs. APS-C Baseline](camera_comparison_aps_c.md)** ([PDF](SOK_OpenScribe_Camera_Comparison.pdf)), **[USB Shutter & Foot Pedals Guide](usb_shutter_and_foot_pedals.md)** ([PDF](SOK_OpenScribe_USB_Triggers_Guide.pdf)), **[Product & System Architecture Guide](product_overview.md)** (`/guide#arch`), **[Product Marketing Brochure](product_brochure.md)** (`/guide#brochure`), and **[Market & Competitive Comparison Study](market_comparison.md)** (`/guide#compare`).

A capture station: describe a book, shoot left and right pages and inserts, review and retake,
package sequentially into **IA Standard (`<id>_jp2.zip` + `<id>_orig_jp2.tar`)** or Legacy 3-ZIPs (`_preimage.zip` + `_cropped.zip` + `_orig_raw.zip`) with optional searchable PDF, `_hocr.html.gz`, and `_djvu.txt`,
and either **sync to OpenScribe-Portal Server Archive** (for **Final QA**, backup replication, verified station disk cleanup & Repub catalog conversion) or **hand off to Repub** / stage locally in `scribe_books/<identifier>/`.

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
- Packages can go either **direct from station to Repub** (or `scribe_books/<id>/`) **and/or via OpenScribe-Portal Server Archive (`ia_jp2`)** where **Final QA**, backup replication, server PDF/OCR builds, and **Repub Source / Derived Catalog Conversion (`#/system`)** take place.

Files in the data folder: `portal.json` (address, station token, sync cursors), `portal_config.json` (last
answer), `collection_sets.json` (sets from the portal).

## SOK Mantapa integration (`sok-remaster`, optional)

OpenScribe can also sign staff in directly via **SOK Mantapa** (`https://mantapa.servantsofknowledge.in`) to record IST attendance, bind their scan-station session, and sync finished books, metadata edits, identifier renames, and Repub handoffs automatically in the background. See:
- **[SOK Mantapa Need, Design & Rollout Implementation Document](mantapa_implementation_plan.md)** ([PDF](SOK_OpenScribe_Mantapa_Implementation.pdf)) — executive need, system boundaries, non-blocking lifecycle, built-in safeguards, shared-station SOPs, and rollout checklist.
- **[SOK Mantapa Technical Reference & Multi-User Evaluation](sok_mantapa_integration.md)** — REST endpoints, SQLite columns, cutover rules, code paths, and local testing.

## Where each setting lives

| Scope | Edited on | Stored in | Examples |
| --- | --- | --- | --- |
| Station: applies to every book (admin) | **Station** page (header), or the portal when connected | `<data>/station.json` (local rig/camera & pipeline keys stay local) | Scanner name, scanning center, sign-in length, camera per role and default rotation, default scanning type (`book` / `folio` / `book_folio`), allowed collections (`allowed_collection_sets`), JP2 compression and workers, PDF identifier QR, page-type rules, new-book defaults |
| Agents: who may use the station (admin) | **Station → Agents**, or the portal's People page when connected | `station.db` | Name, username, role, password, active |
| Book: one book | **New book** form (`Identifier`, `Title`, `Creator`, `Publisher`, `Date`, `ISBN`, `Language`, allowed `Collection set`, `Page progression`, `Scanning type`; `PPI` inherited from station), then **Details** / **Metadata & Rights (`M`)** | `station.db` | Bibliographic fields, `rights_status` (`noindex` / `printdisabled`), IA `licenseurl`, `<rights>`, inferred book size |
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

The interactive 4-step bar on each book tracks the active stage (`1 Capture` → `2 Review` → `3 Package` → `4 Send to Repub`) and triggers each transition on click.

1. **Calibrate & Configure Station.** Set **Default scanning type** (`Book`, `Folio alone`, or `Book + Folio`) in **Station → Settings** or **Cameras** (saved immediately on click), restrict **Allowed collections** & pick a **Default collection** under **Station → Collection sets** (or in OpenScribe-Portal), and test/rotate **Test shot** previews. In **Calibrate**, live camera sample previews (`POST /api/cameras/{role}/preview`) rotate visually (`↻ 90°`) with a `TOP ↑` guide and an **embedded hands-free scroll-zoom magnifier** (`10%–400%`, click to pin) before shooting.
2. **Capture (Title-First Unicode IDs, Continuous Shooting & Spread Controls).** Press **`N`** to start a book—cursor starts in **Title**, typing in English or any Unicode script transliterates cleanly on the fly into a unique Internet Archive identifier (`5–80` chars) with a remembered station prefix (`id_prefix`), and the identifier stays **locked until `Edit` is clicked** across New Book, **Details**, and **Metadata & Rights (`M`)**. Fill `Creator`, `Publisher`, `Date`, `ISBN`, and allowed `Collection set` (`PPI` & `Scanning type` inherit automatically). Opening Capture pre-warms persistent `gphoto2 --shell` sessions (with automatic idle keep-alive and macOS USB claim protection). **Capture** & **Pages** open in **Full-Screen Scribing Mode (`E`)** while retaining the compact 4-step pipeline bar. Shoot via **`Space` or `F13` USB foot pedal**: opening spread shoots Left `Color Card` (leaf 0) + Right `Cover` (leaf 1, **Book Page Count** starts at `0` for Cover), new books inherit the previous **laser preset** (and automatically infer **physical book size** from detected/locked laser borders), locked lasers skip redundant per-spread edge detection while isolated capture/processing pools enable uninterrupted continuous shooting, and `←`/`→` arrows step cleanly by **spread** while **Auto-crop (`K`)** & **Auto-deskew (`W`)** operate on the full spread in 1 click unless one leaf is selected. Every leaf preview keeps the **embedded hands-free scroll-zoom corner magnifier** visible (`click to pin · scroll to zoom`) without holding the mouse. On the **Books** queue page, trace work using **Date created** and **Last modified** columns, clickable column sort headers, date-range filters, and **Remove from queue** (`Trash` button) for cleaning up test items.
3. **Review.** **Finish capture** automatically transitions to **Pages** (which stays full screen `E`). Tag key pages (`3` Title, `4` Technical, `5` Index), use **Metadata & Rights (`M`)** to confirm OCR + ISBN lookups and copyright/IA license settings (identifier remains locked unless **Edit** is clicked), apply non-destructive 1:1 spread or single-leaf crop/deskew/skew, or inspect via the pinned scroll-zoom magnifier and full-res view (`F`).
4. **Package, Sequential Queue (`Package & Next book`) & Sync to Server / Repub.** Uses `opj_compress` (when installed, falling back to Pillow OpenJPEG) + parallel `ThreadPoolExecutor` checksums to build **IA Standard (`<id>_jp2.zip` + `<id>_orig_jp2.tar`)** (or Legacy 3-ZIPs), `scandata.json`, `_meta.xml`, and cryptographic digests **one book at a time (`archive_pipeline_concurrency=1` default)** so low-disk stations never choke, or queue **Package & Next book** in the background while immediately shooting the next book. Revisiting a packaging book keeps its live progress and blocks edits; missing unpruned packages reset cleanly to `ready_for_packaging`. When deliverable PDF + OCR generation is enabled, opening and closing **Color Card** pages remain in `<id>_jp2.zip` and `<id>_orig_jp2.tar` while being excluded from `<id>.pdf`, and Spread 2 Page 1 (leaf 2, right after Cover) embeds a **transparent** book identifier QR badge (`pdf_identifier_qr` + `pdf_qr_url_prefix`). `ArchiveSyncWorker` uploads via async chunked transfers (`?async=1` commit/verify polling) to Portal Primary/Backup storage (and safely prunes local raw/book files once verified), while **4 Send to Repub** (or `Shift+Enter`) submits directly to Repub or stages in `scribe_books/<identifier>/`.

QC blocks packaging when leaf 0 is not a Color Card, the last spread has no Color Card, leaf
numbers have gaps, or there are fewer than two spreads. It warns when leaf 1 is not a Cover or a
Color Card sits mid-book (the usual sign of a reopened book whose old last spread was not retyped).

Book states use the scribe's event names:
`identifier_assigned → scribing → ready_for_packaging → packaging → packaging_completed → upload_queued`
(and `under_correction` when Repub requests leaf replacements).
Reopen goes back to `scribing` from `ready_for_packaging`, `packaging_completed`, or `local_queued` (clears stale packages & Repub state). There is no
free-form state change.

## Package Formats (`ia_jp2` default vs Legacy 3-ZIP)

```
IA Standard (default archive_format = "ia_jp2", ~70% smaller):
<identifier>_jp2.zip         <identifier>_jp2/0000.jp2 ... NNNN.jp2 + scandata.json
<identifier>_orig_jp2.tar    <identifier>_orig_jp2/<identifier>_orig_0000.jp2 ... NNNN.jp2
<identifier>_meta.xml        book fields, collection set, station identity, ppi, image count
<identifier>_checksums.json  md5, sha1, crc32, sha256 manifests

Legacy 3-ZIP (optional archive_format = "legacy_3zip"):
<identifier>_preimage.zip + <identifier>_cropped.zip + <identifier>_orig_raw.zip + _meta.xml + _checksums.json
```

See [Sync, Final QA, Corrections & Repub Catalog Workflow](sync_qa_and_correction_workflow.md) and root [README Documentation by Release](../README.md#documentation-by-release) for full release history.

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

USB device numbers (`usb:BUS,DEV`) can change after power-cycles, sleep, or replugging cables. OpenScribe stores each camera's hardware **serial number** alongside its port and automatically re-attaches moved cameras on detection, capture, or **Reconnect USB** (`POST /api/cameras/reconnect`) without losing Left/Right pairing—while `scripts/install-station.sh` installs udev power-on rules and masks Linux `gvfs-gphoto2` monitors (or converts Docker stations cleanly with `--to-native`). Set cameras to
JPEG only. The `gphoto2` backend keeps a persistent `gphoto2 --shell` session open per USB port to skip cold-start PTP initialization between spreads, and is verified on paired Canon EOS M50m2 USB DSLRs alongside Sony A6300 baselines (`gphoto2 2.5.x` / `libgphoto2`).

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
| `GET /api/config` | Page types, rotations, allowed `collection_sets` (plus `all_collection_sets`), scanning type default, new-book defaults, camera status |
| `GET` / `PUT /api/station` | Station settings (PUT takes a partial update including `allowed_collection_sets`, validates, saves, rebinds cameras) |
| `GET /api/station/cameras/detect`, `POST /api/station/release-usb`, `POST /api/cameras/reconnect` | Camera discovery (with hardware serials), host USB lock release, and serial-based USB port re-attachment |
| `POST /api/cameras/prewarm` | Pre-warm persistent `gphoto2 --shell` processes ahead of Spread 0 capture |
| `POST /api/station/cameras/test` | Rotated test shot with unsaved camera config + sharpness (`rotation`, `width`, `height`) |
| `POST /api/cameras/{role}/preview` | Operator-accessible live calibration sample frame (`jpeg_base64`, dimensions, blur score) |
| `POST /api/station/capture-pipeline`, `GET /api/station/system-info`, `/scribe-check` | Pipeline toggles (`background_process`, crop/deskew), `scan_mode`, dependency health matrix, and Scribe Guide live check |
| `GET /api/station/updates`, `POST /api/station/updates/{check,apply}` | Inspect running build/commit SHA, check remote release, and trigger git or host Docker rebuild updates |
| `GET` / `POST /api/items` | List books / create a book |
| `GET /api/items/{id}`, `PATCH /api/items/{id}`, `GET /api/items/{id}/progress` | Full book state / edit book details / incremental delta progress polling |
| `POST /api/items/{id}/shoot`, `/shoot-insert` | Capture |
| `POST /api/items/{id}/finish`, `/reopen`, `/package`, `/package-async`, `/push` | Workflow actions & background Package + Repub queue |
| `GET /api/items/{id}/package-status`, `GET /api/package-jobs` | Per-book and station-wide background packaging queue status |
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

- JP2 conversion costs about 15 s of CPU per 24 MP page on older CPUs; background conversion spreads it over the capture session cleanly on multi-core stations.
- Optional platenless `page_dewarp` requires optional `page-dewarp` dependencies when enabled.
- `_meta.xml` omits `rcs_key` and `repub_state` (the station tracks `repub_job_id` and `repub_state` in `station.db` and syncs them to the portal).

## Repub integration

Configure `repub_url` and `repub_token` on **Station → Packaging** (or centrally in OpenScribe Portal,
or via `OPENSCRIBE_REPUB_URL` / `OPENSCRIBE_REPUB_TOKEN`). `RepubApiClient` in `openscribe/repub.py`
submits packages, checks job status, and runs the `under_correction` leaf-replacement round-trip.
