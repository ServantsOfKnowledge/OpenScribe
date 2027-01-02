# SOK OpenScribe — Sync to Server, Final QA, Repub Workflow & File Inventory

**Publisher:** Servants of Knowledge (`servantsofknowledge.in`) · **Release:** `v0.4.3 · Takshashila`

This document describes how books move from **OpenScribe Capture Stations** to **OpenScribe-Portal** and **Repub**, how **IA Standard (`_jp2.zip` + `_orig_jp2.tar`)**, **Portal Final QA**, **Correction Workflows**, and **Portal External Repub Source / Derived Catalog Conversion** operate end to end, and gives the complete inventory of files exchanged between Stations and Portal.

---

## 1. End-to-End Lifecycle Overview (3 Repub & Archival Paths)

```text
+----------------------------------------------------------------------+
| 1. CAPTURE & STAGE 1/2 QA (OpenScribe Station)                       |
|    New Book (<item_uuid>) -> Shoot Spreads -> Auto Crop/Deskew/Blur  |
|    -> Fix Page #s -> Review / Retake (capped 1x) -> Finish Capture   |
+----------------------------------+-----------------------------------+
                                   | Sequential Queue (concurrency = 1 default)
                                   v
+----------------------------------------------------------------------+
| 2. PACKAGING (<data>/items/<item_uuid>/package/)                     |
|    IA Standard (default): _jp2.zip · _orig_jp2.tar · _meta.xml · JSON|
|    Legacy 3-ZIP (optional): _preimage.zip · _cropped.zip · _orig_raw |
+----------+-----------------------------------------------+-----------+
           | ArchiveSyncWorker (4 MiB chunks + ?async=1)   | Optional Direct Repub
           v                                               v
+------------------------------------------+   +-----------------------+
| 3. PORTAL SERVER INGEST & BACKUP TIERS   |   | 3B. REPUB / Scribe    |
|    SHA-256 verify -> Primary -> 2nd/3rd  |   |   POST /submit/ or    |
|    -> Live verify -> Safe Station Prune  |   |   scribe_books/<id>/  |
+----------+-------------------+-----------+   +-----------+-----------+
           | Verified Archive  | Needs Fix                 | under_correction
           v                   v                           v
+--------------------------+  +----------------------------------------+
| 4A. PORTAL FINAL QA      |  | 4B. CORRECTION WORKFLOWS               |
| • Inspect sampled leaves |  | • Path A (Portal QA): Reopen -> Retake |
| • Build PDF + hOCR + txt |  |   -> Re-package -> Async Server Sync   |
| • Verdict: Released      |  | • Path B (Repub QA): Pull leaf notes   |
|   (ia / repub / portal)  |  |   -> Upload _corrections.zip to Repub  |
+--------------------------+  +----------------------------------------+
           ^
           | External Catalog Ingestion (Portal #/system -> Repub Converter)
+----------------------------------------------------------------------+
| 5. EXTERNAL REPUB SOURCE / DERIVED / LEGACY CATALOG (portal/catalog) |
|    Scan external Repub source, derived, or legacy 3-ZIP folders ->   |
|    Duplicate check vs Portal & siblings -> Convert to IA JP2 / Delete|
+----------------------------------------------------------------------+
```

---

## 2. Sync to Server Workflow (Station → Portal)

Every enrolled station runs **two distinct background sync channels** to OpenScribe-Portal:

### Channel A: Control, Book Status & Operator Heartbeat (`PortalLink`)
- **Frequency:** Every **30 seconds** (`portal_sync_seconds`), on demand via **Sync now**, or immediately when book state changes.
- **Endpoint:** `POST /api/station/sync` (authenticated with Station Bearer token in `portal.json`).
- **Direction:** Bidirectional JSON exchange:
  - **Station sends:** software version & build commit, camera status, JP2 queue depth, changed books (`items_updated_since` + `pending_online` + `resync_uuids`), book status events, `book_index` (`item_uuid` <-> `identifier` map), identifier rename history, deleted-book tombstones, Mantapa/local operator display names (`operator_names`), scan duration metrics (`scan_seconds`, `scan_span_seconds`), and diagnostics.
  - **Portal returns:** central station configuration (`CENTRAL_KEYS`, including `archive_format`, `archive_pipeline_concurrency`, `archive_auto_prune`), live `server_archive_books` identifiers (after pruning dead `archive_files` rows), synced IA/Portal collection sets, authorized user credentials (`PBKDF2-SHA256` hashes & roles), pending station commands (`release_usb`, `detect_cameras`, `pull_camera_config`, `self_update`, `restart_service`), fleet `target_release`, and **Fleet Maintenance Pause** state.
- **Offline safety:** Last Portal configuration, collection sets, and agent hashes are cached in `portal_config.json` and `collection_sets.json`; incremental cursors (`books_through`, `events_through`) advance only when Portal confirms `acks`.

### Channel B: Packaged Deliverable & Master Binary Sync (`ArchiveSyncWorker`)
- **Sequential queue (`archive_pipeline_concurrency`, default `1`):** Packaging, upload sync, verification, and auto-prune process **1 book at a time by default** (configurable centrally by admins) so low-disk stations never choke on simultaneous multi-GB archives. Missing local packages on unpruned books automatically reset state to `ready_for_packaging` and clear stale synced flags.
- **Triggers:**
  1. Automatically when background/manual packaging completes (`archive_sync_enabled = true`).
  2. Background sweep **every ~120 seconds** for any packaged book whose `archive_sync_state` is not `verified`, plus startup verification to catch server-missing copies.
  3. Manually from **Book → Output → Sync archive to Portal** (`POST /api/items/{id}/archive-sync`) or **Books → Sync archives**.
- **Capture-priority protection:** Yields cleanly whenever a camera shot is active (`Station.is_capturing()`) so server uploads never slow down operator shooting on Book B while Book A uploads.
- **Step-by-step file transfer protocol:**
  1. **Deliverable discovery & digest lookup:** `collect_deliverables()` refreshes `<identifier>_status_history.log` and collects files in priority order (`_meta.xml`, `_checksums.json`, `_jp2.zip` + `_orig_jp2.tar` or legacy 3-ZIPs), reusing verified SHA-256 digests from `<identifier>_checksums.json` when byte sizes match.
  2. **Pre-upload async check (`POST /api/station/archive/verify?async=1`):** Polls job status until server confirms whether files with identical SHA-256 hashes already exist across active Portal storage tiers (eliminating reverse-proxy timeouts on slow NAS volumes):
     - If **all files match across required tiers** (`safe_to_delete = true`; note Secondary is optional when `require_all_backups_before_delete` allows Primary-verified cleanup), uploads are skipped and the station immediately marks `archive_sync_state = "verified"`.
     - If a file already matches on **Primary**, that individual file is skipped.
  3. **Resumable chunk initialization (`POST /api/station/archive/init`):** Sends `{identifier, item_uuid, filename, size, sha256}`. If a partial upload matches in Portal `archive_staging/<upload_id>/part.bin`, Portal returns the exact byte `offset` to resume from instead of restarting from `0`.
  4. **Chunk streaming (`PUT /api/station/archive/chunk/{upload_id}?offset=...`):** Streams **4 MiB chunks** sequentially.
  5. **Async server commit & replication (`POST /api/station/archive/commit/{upload_id}?async=1`):** Returns `202 Accepted` (`job_id`) polled via `GET /api/station/archive/jobs/{job_id}` so multi-GB tar/zip hashing & tier replication never time out behind Nginx/Caddy:
     - Verifies full SHA-256 of staged `part.bin` on server.
     - Atomically replaces target file in **Primary Archive Folder** (`fsync` + `os.replace`).
     - Replicates & re-hashes into **Secondary Backup** and **Tertiary Backup** folders (when configured), generating `<tier>/<center>/<station>/<item_uuid>/.archive_manifest.json`.
  6. **Final live async verification (`POST /api/station/archive/verify?async=1`):** Confirms active tiers currently hold matching files on disk. Records result (`verified` or `synced_unverified`) and audit log entry.
  7. **Safe auto-prune (`archive_auto_prune`, optional):** Runs only after `safe_to_delete == true` and when not actively capturing:
     - `off`: keep everything locally.
     - `raw_only`: remove station `raw/`, `originals/`, and `jp2/` while keeping `package/` deliverables.
     - `full_local`: remove all local image and package folders for the book while preserving its SQLite record & audit trail (`archive_sync_log`).
  - **Maintenance Pause Guard (`503`):** If Portal **Maintenance Pause** is active, uploads and verifications halt cleanly (`archive_sync_state = "paused_maintenance"`) leaving staged bytes intact in `archive_staging/` until Portal resumes.

---

## 3. Quality Assurance (QA) Workflow (3 Stages)

OpenScribe splits QA into **fast on-station operator checks** (catching bad shots immediately before the book leaves the cradle) and **server-side final review** on Portal:

### Stage 1: Live Capture Auto-QA (Station — During Shooting)
- Untouched camera frames are saved into `raw/<leaf>.jpg`, while cropped/deskewed derivatives go into `capture/<leaf>.jpg`.
- Background checks immediately flag per-leaf warnings on the capture strip (`qa_notes`):
  - **Blur detection:** Laplacian variance below `blur_threshold` (default `60.0`, highlighted red).
  - **Skew / tilt:** detected page skew above threshold.
  - **Lamp / illumination imbalance** & glare warnings.
  - **Page number / pagination jumps:** missed leaf / mismatched sequence check against detected OCR page numbers.
  - **Color Card / Cover rules:** verifies first/last spreads match `auto_assert_first` and `auto_assert_last`.

### Stage 2: Operator Review, Re-Process & Finish (Station — `ready_for_packaging`)
- Operator reviews the book spread-by-spread:
  - Can retake bad spreads, insert missed pages, adjust crop rectangles symmetrically across L/R pages, or re-run auto-crop/deskew/QA across single spreads or all leaves in Review stage.
- Clicking **Finish Book** validates QA assertions:
  - With `auto_package_on_finish = true`, packaging begins immediately in a background thread (`package_async`) and `ArchiveSyncWorker` queues the finished bundle to Portal automatically.

### Stage 3: Portal Final QA & Release Sign-Off (OpenScribe-Portal — `#/books`)
Once **IA Standard** (`<identifier>_jp2.zip` + `<identifier>_orig_jp2.tar`) or **Legacy 3-ZIP** (`_preimage.zip`, `_cropped.zip`, `_orig_raw.zip`) + `_meta.xml` are verified on Portal storage:

1. **Queue:** The Portal **Overview** tile (`Awaiting Final QA`) and **Books** filter (**`All QA states` → `Needs Final QA`**, `qa_status=pending`) list every book with `archive_primary_ok = 1` and `qa_status IN ('', 'pending')`.
2. **Sample Inspection (`GET /api/stations/{id}/books/{identifier}/qa-samples`):**
   - Opening a book shows **Final QA & Release Review** at the top-left (with Book Facts and compact, collapsible **Status history** on the right).
   - Portal inspects `scandata.json`, `_meta.xml`, `_jp2.zip` / `_orig_jp2.tar` (or legacy `_cropped.zip`, `_preimage.zip`, `_orig_raw.zip`) using a unified archive reader without pulling full archives to the reviewer browser.
   - Selects up to **14 representative leaves**: always includes structural leaves (`Color Card`, `Cover`, `Title`, `Copyright`, `Contents`) plus evenly distributed body spreads from start to finish.
   - Reviewer clicks any sample card to open a **full-resolution lightbox preview** (`GET /qa-image/{leaf_num}`, served directly from `_jp2.zip` / `_cropped.zip` first, falling back to `_orig_jp2.tar` / `_preimage.zip` / `_orig_raw.zip`, auto-rotated per `rotateDegree`).
3. **Server-Side PDF & OCR Extractions (`POST /api/stations/{id}/books/{identifier}/build-pdf`):**
   - Because `generate_pdf_ocr = false` by default on capture stations to keep operator throughput fast, a Portal Admin / Center Admin clicks **`Build PDF & OCR Extractions`**.
   - Portal reads clean cropped frames from `_jp2.zip` / `_cropped.zip` (falling back to originals) and, when Tesseract + PyMuPDF are installed on the Portal host, builds all four reader/extraction deliverables in one pass: **`<identifier>.pdf`** (searchable OCR text layer), **`<identifier>_hocr.html`**, **`<identifier>_hocr.html.gz`**, and **`<identifier>_djvu.txt`** (falling back cleanly to image-only PDF if Tesseract is unavailable).
   - All generated files are written atomically to Primary, replicated & SHA-256 verified to Secondary/Tertiary backups, and registered in `.archive_manifest.json` + `archive_files`.
   - Archived deliverables (`Download PDF`, `hOCR`, `OCR Text`, `JP2 ZIP`, `Orig JP2 TAR` / legacy ZIPs, `_meta.xml`) can be downloaded directly from the top-right buttons (`GET /api/stations/{id}/books/{identifier}/deliverable/{filename}`).
4. **QA Decision (`POST /api/stations/{id}/books/{identifier}/qa`):**
   - Required roles: **`admin`** or **`center_admin`**.
   - Requires `archive_primary_ok = 1` before setting `approved` or `released` (`409` otherwise).
   - **QA Verdict** & **Release Destination**:
     - **`Needs Final QA`** (`pending`): Awaiting final review.
     - **`Approved for Release`** (`approved`): Sample QA & deliverables verified; cleared for release.
     - **`Needs Correction`** (`needs_correction`): Rejected in Portal QA with **Reviewer Notes** (`qa_notes`) explaining which pages/crops/metadata need fixes.
     - **`Final Released ✓`** (`released`, via **`Save QA verdict`** or one-click **`Approve & Mark Final Released`**): Marked published/released (`released_at` timestamped) to one of three release destinations: **`Internet Archive`** (`ia`), **`Repub / Research Desk`** (`repub`), or **`Portal Archive Only`** (`portal_archive`).
   - Every QA decision is recorded permanently in Portal `audit` and `archive_sync_logs` (`qa_<status>`).

---

## 4. Correction Workflows (Two Paths)

Depending on whether the book was flagged during **Portal Final QA** or rejected downstream by **Repub**, two distinct correction paths exist:

### Path A: Corrections from Portal Final QA (`qa_status = "needs_correction"`)
> **Operational Note:** Portal records `qa_status` (`needs_correction`) and reviewer `qa_notes` on the Portal Book Detail page (`#/books?qa_status=needs_correction`). At present, `POST /api/station/sync` does **not** automatically push Portal `qa_notes` into the station UI banner — the QA reviewer shares the identifier and `qa_notes` with the station operator (or the operator checks Portal Books).

1. **Restore files if already pruned on station (only needed when `archive_auto_prune = full_local` or `raw_only`):**
   - If the station cleaned local files after verification, download `<identifier>_orig_raw.zip` (and/or `_preimage.zip`) from **Portal → Book Detail → Deliverables** back to the station before re-opening or re-packaging.
2. **Reopen on Station (`POST /api/items/{id}/reopen`):**
   - Available on states `ready_for_packaging`, `packaging_completed`, locally-queued `upload_queued` (no remote `repub_job_id`), or interrupted `packaging`.
   - Reopening deletes the old stale `package/` and `scribe_books/<id>/` copies, clears `repub_state` / `repub_job_id`, returns the book to `scribing`, and queues JP2 regeneration for existing `capture/` leaves.
3. **Fix & Rescan:**
   - Operator retakes blurred/missing spreads, re-crops/deskews, updates metadata if needed, reviews, and clicks **Finish** again.
4. **Re-Package & Re-Sync to Portal:**
   - Station generates fresh `_preimage.zip`, `_orig_raw.zip`, `_meta.xml`, and `_checksums.json` (new SHA-256 hashes).
   - `ArchiveSyncWorker` detects the updated digests vs. Portal's stored hashes, uploads the changed files, replicates to Secondary & Tertiary backups, and verifies again.
5. **Re-Review & Approve on Portal:**
   - Portal reviewer re-opens `#/books`, verifies updated `qa-samples` (or rebuilds server `<identifier>.pdf`), and changes `qa_status` from `needs_correction` → `approved` / `released`.

### Path B: Downstream Repub Leaf Corrections (`state = "under_correction"`)
Used when a book has already been submitted to an external **Repub** server (`repub_job_id` present) and Repub requests specific page retakes:

1. **Sync Repub Status (`POST /api/items/{id}/sync-repub`):**
   - Station queries Repub status (`repub.status` & `list_corrections`).
   - If Repub reports `under_correction`, station pulls leaf-indexed `correction_notes` JSON, clears `corrected_leaves`, and transitions item state to **`under_correction`**.
2. **Retake Flagged Leaves:**
   - Station operator opens the flagged book, inspects leaf-specific `correction_notes`, and retakes only the requested spreads/leaves (tracked in `corrected_leaves`).
3. **Submit Incremental Corrections (`POST /api/items/{id}/corrections`):**
   - Station converts retaken leaves to JP2 (if not already fresh), writes **`<identifier>_corrections.zip`** containing **only** the corrected `<leaf:04d>.jp2` files inside `package/`, and uploads `submit_corrections()` to Repub.
   - If Repub is offline/unreachable (`5xx`), `<identifier>_corrections.zip` is staged locally in `<local_books_dir>/<identifier>/` and queued under `pending_online` (`repub_corrections`) for automatic retry on `PortalLink` heartbeat / manual retry.
4. **Completion:**
   - Once submitted, `correction_notes` / `corrected_leaves` clear and book returns to `upload_queued`. (Re-package & Portal sync if you also want the Portal Primary/Backup `_preimage.zip` updated to reflect the retaken leaves.)

---

## 5. Complete Inventory of Files Moving Between Portal & Stations

### 5.1 Station → Portal: Packaged Archive Deliverables (`ArchiveSyncWorker`)
Uploaded via `POST /api/station/archive/{init, chunk, commit}` (with `?async=1` job polling) in priority order and stored under `<primary|secondary|tertiary>/<center_code>/<station_name>/<item_uuid>/`:

| Priority | Filename | Required? | Format / Contents | Destination Storage |
| --- | --- | --- | --- | --- |
| 1 | `<identifier>_meta.xml` | Always | IA-compatible Dublin Core / SOK XML metadata (title, creator, collections, rights, scanner, operator, PPI, dates) | Portal Primary + Secondary + Tertiary |
| 2 | `<identifier>_checksums.json` | Always | JSON manifest with MD5, SHA-1, SHA-256, CRC32 & byte sizes for deliverable files and zip/tar members | Portal Primary + Secondary + Tertiary |
| 3 | `<identifier>_jp2.zip` | Default (`archive_format=ia_jp2`) | `ZIP_STORED` IA archive containing `<identifier>_jp2/0000.jp2`…`NNNN.jp2` + `scandata.json` | Portal Primary + Secondary + Tertiary |
| 4 | `<identifier>_orig_jp2.tar` | Default (`archive_format=ia_jp2`) | POSIX `.tar` archive containing `<identifier>_orig_jp2/<identifier>_orig_0000.jp2`… uncropped JP2 originals (~70% smaller than raw JPEG ZIP) | Portal Primary + Secondary + Tertiary |
| 3b | `<identifier>_preimage.zip` | Legacy (`legacy_3zip` only) | `ZIP_STORED` archive containing `0000.jp2`… + `scandata.json` | Portal Primary + Secondary + Tertiary |
| 4b | `<identifier>_cropped.zip` | Optional / Legacy (`include_cropped_zip`) | `ZIP_STORED` archive of cropped working JPEGs + `scandata.json` | Portal Primary + Secondary + Tertiary |
| 5 | `<identifier>_orig_raw.zip` | Optional / Legacy (`include_orig_raw_zip`) | `ZIP_STORED` archive of untouched camera JPEGs (`0000.jpg`…) copied verbatim from `raw/` | Portal Primary + Secondary + Tertiary |
| 6 | `<identifier>.pdf` | Server-built or Station OCR | Searchable PDF (built on Portal via **Build PDF & OCR Extractions** or on Station when `generate_pdf_ocr=true`) | Portal Primary + Secondary + Tertiary |
| 7 | `<identifier>_hocr.html.gz` / `_hocr.html` | Server-built or Station OCR | Compressed & plain Tesseract hOCR word/box XHTML extractions | Portal Primary + Secondary + Tertiary |
| 8 | `<identifier>_djvu.txt` | Server-built or Station OCR | Plain extracted UTF-8 page text (`\f`-separated) | Portal Primary + Secondary + Tertiary |
| 9 | `<identifier>_status_history.log` | Always | Epoch-timestamped lifecycle audit log copied & refreshed from `status_history.log` | Portal Primary + Secondary + Tertiary |
| — | Any extra non-dot file in `package/` | Automatic | Any remaining deliverable in `<item_uuid>/package/` (excluding hidden `.` files) | Portal Primary + Secondary + Tertiary |

> **Server-side Portal files written alongside deliverables (do NOT come from station):**
> - `<tier>/<center>/<station>/<item_uuid>/.archive_manifest.json` — authoritative per-book JSON inventory (sizes, SHA-256s, sync & verify timestamps).
> - `<portal-data>/archive_staging/<upload_id>/meta.json` + `part.bin` — temporary resumable upload staging (deleted immediately after `commit` + atomic tier writes).

---

### 5.2 Station <-> Portal: Control, Metadata, Updates & Installer Payloads

| Payload / File | Direction | Transport / Path | Purpose |
| --- | --- | --- | --- |
| Heartbeat JSON (`books`, `events`, `book_index`, `renames`, `deleted_books`, `cameras`, `operator_names`, `diagnostics`) | **Station → Portal** | `POST /api/station/sync` | Synchronizes book catalog, scan timings, renames, deletions, operator display names, camera hardware health, and software build SHA/update state. |
| Central Policy Response (`settings`, `collection_sets`, `agents`, `commands`, `cameras_update`, `target_release`, `maintenance`) | **Portal → Station** | Response to `POST /api/station/sync` | Enforces central configuration, IA/Portal collection sets, PBKDF2-SHA256 operator credentials & roles, remote maintenance pause flag, remote commands, and target software commit. |
| Cached Control Files (`portal.json`, `portal_config.json`, `collection_sets.json`) | **Stored on Station** | `<OPENSCRIBE_DATA>/` | Written atomically on Station after every successful Portal sync so the Station keeps operating identically when offline. |
| Verification Request / Report | **Station <-> Portal** | `POST /api/station/archive/verify` | Station sends `{identifier, item_uuid, expected_files: {filename: sha256}, verify_hashes}`; Portal verifies disk files across Primary, Secondary, and Tertiary and returns `safe_to_delete` + per-tier match details. |
| Prune Telemetry | **Station → Portal** | `POST /api/station/archive/report-prune` | Reports verified local cleanup (`raw_only` / `full_local`, `deleted_files`, `freed_bytes`) into Portal `archive_sync_logs`. |
| Password Change Relay | **Station → Portal** | `POST /api/station/password` | Allows a portal-managed operator on a station to update their central Portal password hash across all stations. |
| Deliverable Downloads & QA Previews | **Portal → Reviewer / Station** | `GET /api/stations/{id}/books/{id}/qa-samples`, `/qa-image/{leaf}`, `/deliverable/{filename}` | Streams sampled JPEGs rendered on the fly from `_preimage.zip` / `_orig_raw.zip` or serves archived deliverables (including restoring `_orig_raw.zip` to a pruned station). |
| Installer & Offline Update Bundles | **Portal → New / Updating Station** | `GET /packages/install.sh`, `/packages/install.ps1`, `/packages/openscribe-*.whl`, `/packages/openscribe-*-bundle.tar.gz`, `/packages/SHA256SUMS.txt` + GitHub tag/commit fetch | Bootstraps remote capture stations (with optional `--portal` + `--code` auto-enrollment) and delivers fleet software releases. |
| Documentation & Procurement PDFs | **Portal → Admin / Operator** | `GET /guides/<filename>.pdf` (`/api/guides`) | Serves handbook, handout, Mantapa rollout, LED/camera/trigger procurement guides, server admin manual, and this workflow guide. |

---

### 5.3 What Stays Only on Station (Never Synced Directly as Loose Files)

For speed, storage isolation, and capture responsiveness, the following remain strictly on the Station under `<OPENSCRIBE_DATA>/`:

| Local Station Path | Role | Lifecycle After Sync |
| --- | --- | --- |
| `items/<item_uuid>/raw/` | Untouched full-res camera JPEGs (`0000.jpg`…) | Zipped verbatim into `_orig_raw.zip`; deleted on Station **only** after Portal verification if `raw_only` or `full_local` prune runs. |
| `items/<item_uuid>/capture/` | Cropped / deskewed working JPEGs (`0000.jpg`…) | Retained during scribing & review; cleared on `full_local` prune. |
| `items/<item_uuid>/thumb/` | Fast UI strip & review thumbnails | Local UI cache; cleared on `full_local` prune. |
| `items/<item_uuid>/jp2/` | Pre-converted per-leaf `.jp2` cache | Moved into `imagestack/` -> `_preimage.zip` when packaged, or removed after packaging. |
| `items/<item_uuid>/upright/` | Temporary upright previews for crop/QA | Deleted on packaging / cleanup. |
| `items/<item_uuid>/ocr/` | Per-leaf background OCR text/hOCR cache | Consolidated into `_hocr.html.gz` / `_djvu.txt` / `.pdf` on packaging; cleared on `full_local` prune. |
| `items/<item_uuid>/status_history.log` | Local lifecycle log | Copied as `<identifier>_status_history.log` into `package/` before sync. |
| `scribe_books/<identifier>/` | Local Repub / IA staging directory (`local_books_dir`) | Holds `<identifier>_corrections.zip` when Repub is offline or offline copies when no Repub server URL is configured; removed if `reopen` runs. |
| `station.db` | Local SQLite state (books, leaves, operators, `archive_sync_log`, `events`) | Metadata synced to Portal DB via `/api/station/sync`; **never deleted** by `raw_only` or `full_local` cleanup. |

---

## 6. External Repub Source / Derived Catalog Converter (Portal `#/system`)

For institutions holding legacy **Repub source folders**, **Repub derived exports**, or older **OpenScribe 3-ZIP** directories outside the current Portal archive:

1. Open **Portal → System & Settings (`#/system`) → Repub Converter** (`portal/catalog.py`).
2. **Scan Directories (`POST /api/archive/catalog/scan`):** Classifies each folder into `repub_source`, `repub_derived`, `openscribe_legacy_3zip`, or `ia_jp2`, reads `*_meta.xml`, extracts page counts and byte totals, and persists every entry into Portal's `external_catalog` SQLite table.
3. **Duplicate Detection:** Cross-checks each scanned identifier against **Portal Primary (`books.archive_primary_ok = 1`)** and **sibling copies across other scanned directories** (`is_duplicate`, `sibling_count`, `siblings`).
4. **Admin Actions & Audit Registry:**
   - **Convert → OpenScribe IA (`POST /api/archive/catalog/{id}/convert`):** Converts source/derived inputs cleanly into OpenScribe IA deliverables (`<id>_jp2.zip`, `<id>_orig_jp2.tar`, `_meta.xml`, `_checksums.json`, PDF/hOCR/djvu.txt) inside Primary + Backup tiers and registers the book for Final QA. Optionally sets `delete_source=true` after SHA-256 verification.
   - **Delete Duplicate Source (`POST /api/archive/catalog/{id}/delete-source`):** Safely removes redundant external folders once verified (retaining `deleted_duplicate` metadata, notes, current location, and timestamped action `history` in SQLite permanently).
   - **Keep External / Ignore (`POST /api/archive/catalog/{id}/decision`):** Records administrative decisions and reviewer notes cleanly without touching source disks.

---

## 7. Release Documentation Note (By Release)

| Release | Key Workflow Changes Documented Here |
| --- | --- |
| **`v0.4.3 · Takshashila`** | Sequential `archive_pipeline_concurrency=1` pipeline, async `?async=1` commit/verify polling, live `server_archive_books` reconciliation, missing-package reset, and **Portal Repub Source/Derived Catalog Converter** (`#/system`). |
| **`v0.4.2 · Takshashila`** | Switched default archive format to **IA Standard** (`_jp2.zip` + `_orig_jp2.tar`), added Legacy 3-ZIP → IA JP2 converters, Portal Final QA + server PDF/OCR builds, and retakes/undo/upright cleanup optimizations. |
| **`v0.4.1 · Takshashila`** | Quiesced updates + Fleet Maintenance Pause coordination (`maintenance_paused`), tag-safe updater (`--force --tags`). |
| **`v0.4.0 · Takshashila`** | Resumable 4 MiB chunked archive uploader (`ArchiveSyncWorker`), multi-tier Primary/Secondary/Tertiary replication, live backend work monitor, and SHA-256-verified safe cleanup. |
| **`v0.3.0 · Nalanda`** | UUID item directory layout (`items/<uuid>/`), SOK Mantapa finish-capture sync, and offline `scribe_books/` staging. |
