# SOK OpenScribe — Sync to Server, Final QA, Correction Workflow & File Inventory

**Publisher:** Servants of Knowledge (`servantsofknowledge.in`) · **Release:** v0.4.1 · Takshashila

This document describes how books move from **OpenScribe Capture Stations** to **OpenScribe-Portal**, how multi-tier backups, **Portal Final QA**, and **Correction Workflows** operate end to end, and gives the complete inventory of files exchanged between Stations and Portal.

---

## 1. End-to-End Lifecycle Overview

```text
+----------------------------------------------------------------------+
| 1. CAPTURE & STAGE 1/2 QA (OpenScribe Station)                       |
|    New Book (<item_uuid>) -> Shoot Spreads -> Auto Crop/Deskew/Blur  |
|    -> Review / Manual Retake -> Destination (Repub / IA) -> Finish   |
+----------------------------------+-----------------------------------+
                                   | Auto-package on Finish (background)
                                   v
+----------------------------------------------------------------------+
| 2. PACKAGING (<data>/items/<item_uuid>/package/)                     |
|    _preimage.zip · _cropped.zip · _orig_raw.zip · _meta.xml · JSON   |
+----------------------------------+-----------------------------------+
                                   | ArchiveSyncWorker (4 MiB chunks)
                                   v
+----------------------------------------------------------------------+
| 3. PORTAL SERVER INGEST & MULTI-TIER STORAGE                         |
|    SHA-256 verify -> Atomic write Primary -> Replicate 2nd & 3rd     |
|    -> .archive_manifest.json -> Live verify -> Optional Station Prune|
+-----------------+----------------------------------+-----------------+
                  | Validated Archive                | QA Rejection
                  v                                  v
+---------------------------------+  +---------------------------------+
| 4A. PORTAL FINAL QA (#/books)   |  | 4B. CORRECTION WORKFLOWS        |
| • Inspect sampled leaves (cover,|  | • Path A (Portal QA): Operator  |
|   title, evenly spaced spreads) |  |   clicks Reopen on Station ->   |
| • Build PDF + hOCR + djvu.txt   |  |   Retakes -> Re-package -> Sync |
| • Verdict: Approved / Released  |  | • Path B (Repub QA): Station    |
|   (ia / repub / portal_archive) |  |   pulls under_correction notes  |
+---------------------------------+  |   -> Uploads _corrections.zip   |
                                     +---------------------------------+
```

---

## 2. Sync to Server Workflow (Station → Portal)

Every enrolled station runs **two distinct background sync channels** to OpenScribe-Portal:

### Channel A: Control, Book Status & Operator Heartbeat (`PortalLink`)
- **Frequency:** Every **30 seconds** (`portal_sync_seconds`), on demand via **Sync now**, or immediately when book state changes.
- **Endpoint:** `POST /api/station/sync` (authenticated with Station Bearer token in `portal.json`).
- **Direction:** Bidirectional JSON exchange:
  - **Station sends:** software version & build commit, camera status, JP2 queue depth, changed books (`items_updated_since` + `pending_online` + `resync_uuids`), book status events, `book_index` (`item_uuid` <-> `identifier` map), identifier rename history, deleted-book tombstones, Mantapa/local operator display names (`operator_names`), scan duration metrics (`scan_seconds`, `scan_span_seconds`), and diagnostics.
  - **Portal returns:** central station configuration (`CENTRAL_KEYS`), synced IA/Portal collection sets, authorized user credentials (`PBKDF2-SHA256` hashes & roles), pending station commands (`release_usb`, `detect_cameras`, `pull_camera_config`, `self_update`, `restart_service`), fleet `target_release`, and **Fleet Maintenance Pause** state.
- **Offline safety:** Last Portal configuration, collection sets, and agent hashes are cached in `portal_config.json` and `collection_sets.json`; incremental cursors (`books_through`, `events_through`) advance only when Portal confirms `acks`.

### Channel B: Packaged Deliverable & Master Binary Sync (`ArchiveSyncWorker`)
- **Triggers:**
  1. Automatically when background/manual packaging completes (`archive_sync_enabled = true`).
  2. Background sweep **every ~120 seconds** for any packaged book whose `archive_sync_state` is not `verified`.
  3. Manually from **Book → Output → Sync to Portal now** (`POST /api/items/{id}/archive-sync`).
- **Capture-priority protection:** Yields cleanly whenever a camera shot is active (`Station.is_capturing()`) so server uploads never slow down operator shooting on Book B while Book A uploads.
- **Step-by-step file transfer protocol:**
  1. **Deliverable discovery & digest lookup:** `collect_deliverables()` refreshes `<identifier>_status_history.log` and collects files in priority order, reusing verified SHA-256 digests from `<identifier>_checksums.json` when byte sizes match.
  2. **Pre-upload server check (`POST /api/station/archive/verify`):** Checks whether files with identical SHA-256 hashes already exist across all active Portal storage tiers:
     - If **all files match across all required tiers** (`safe_to_delete = true`), uploads are skipped and the station immediately marks `archive_sync_state = "verified"`.
     - If a file already matches on **Primary**, that individual file is skipped.
  3. **Resumable chunk initialization (`POST /api/station/archive/init`):** Sends `{identifier, item_uuid, filename, size, sha256}`. If a partial upload matches in Portal `archive_staging/<upload_id>/part.bin`, Portal returns the exact byte `offset` to resume from instead of restarting from `0`.
  4. **Chunk streaming (`PUT /api/station/archive/chunk/{upload_id}?offset=...`):** Streams **4 MiB chunks** sequentially.
  5. **Atomic server commit & replication (`POST /api/station/archive/commit/{upload_id}`):**
     - Verifies full SHA-256 of staged `part.bin` on server.
     - Atomically replaces target file in **Primary Archive Folder** (`fsync` + `os.replace`).
     - Replicates & re-hashes into **Secondary Backup** and **Tertiary Backup** folders (when configured), generating `<tier>/<center>/<station>/<item_uuid>/.archive_manifest.json`.
  6. **Final live verification (`POST /api/station/archive/verify`):** Confirms every tier configured under **System & Settings** currently holds matching files on disk. Records result (`verified` or `synced_unverified`) and audit log entry.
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
Once `<identifier>_preimage.zip`, `<identifier>_cropped.zip`, `<identifier>_orig_raw.zip`, and `_meta.xml` are verified on Portal storage:

1. **Queue:** The Portal **Overview** tile (`Awaiting Final QA`) and **Books** filter (**`All QA states` → `Needs Final QA`**, `qa_status=pending`) list every book with `archive_primary_ok = 1` and `qa_status IN ('', 'pending')`.
2. **Sample Inspection (`GET /api/stations/{id}/books/{identifier}/qa-samples`):**
   - Opening a book shows **Final QA & Release Review** at the top-left (with Book Facts and compact, collapsible **Status history** on the right).
   - Portal inspects `scandata.json`, `_meta.xml`, `_cropped.zip`, `_preimage.zip`, and `_orig_raw.zip` without pulling full archives to the reviewer browser.
   - Selects up to **14 representative leaves**: always includes structural leaves (`Color Card`, `Cover`, `Title`, `Copyright`, `Contents`) plus evenly distributed body spreads from start to finish.
   - Reviewer clicks any sample card to open a **full-resolution lightbox preview** (`GET /qa-image/{leaf_num}`, served directly from `_cropped.zip` first, falling back to `_preimage.zip` JP2 or `_orig_raw.zip`, auto-rotated per `rotateDegree`).
3. **Server-Side PDF & OCR Extractions (`POST /api/stations/{id}/books/{identifier}/build-pdf`):**
   - Because `generate_pdf_ocr = false` by default on capture stations to keep operator throughput fast, a Portal Admin / Center Admin clicks **`Build PDF & OCR Extractions`**.
   - Portal prefers clean cropped JPEGs from `_cropped.zip` (falling back to `_preimage.zip` or `_orig_raw.zip`) and, when Tesseract + PyMuPDF are installed on the Portal host, builds all four reader/extraction deliverables in one pass: **`<identifier>.pdf`** (searchable OCR text layer), **`<identifier>_hocr.html`**, **`<identifier>_hocr.html.gz`**, and **`<identifier>_djvu.txt`** (falling back cleanly to image-only PDF if Tesseract is unavailable).
   - All generated files are written atomically to Primary, replicated & SHA-256 verified to Secondary/Tertiary backups, and registered in `.archive_manifest.json` + `archive_files`.
   - Archived deliverables (`Download PDF`, `hOCR`, `OCR Text`, `Cropped ZIP`, `Preimage ZIP`, `Orig Raw ZIP`, `_meta.xml`) can be downloaded directly from the top-right buttons (`GET /api/stations/{id}/books/{identifier}/deliverable/{filename}`).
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
Uploaded via `POST /api/station/archive/{init, chunk, commit}` in priority order and stored under `<primary|secondary|tertiary>/<center_code>/<station_name>/<item_uuid>/`:

| Priority | Filename | Required? | Format / Contents | Destination Storage |
| --- | --- | --- | --- | --- |
| 1 | `<identifier>_meta.xml` | Always | IA-compatible Dublin Core / SOK XML metadata (title, creator, collections, rights, scanner, operator, PPI, dates) | Portal Primary + Secondary + Tertiary |
| 2 | `<identifier>_checksums.json` | Always | JSON manifest with MD5, SHA-1, SHA-256, CRC32 & byte sizes for deliverable files, `zip_members` (`_preimage.zip`), `cropped_members` (`_cropped.zip`), and `orig_raw_members` (`_orig_raw.zip`) | Portal Primary + Secondary + Tertiary |
| 3 | `<identifier>_preimage.zip` | Always | `ZIP_STORED` archive containing processed `0000.jp2`…`NNNN.jp2` + `scandata.json` (`bookData` + per-leaf `pageData`, `rotateDegree`, `pageType`, `handSide`, `pageNumber`) | Portal Primary + Secondary + Tertiary |
| 4 | `<identifier>_cropped.zip` | Default On (`include_cropped_zip`) | `ZIP_STORED` archive of cropped & straightened working JPEGs (`capture/0000.jpg`…) + `scandata.json` for fast server OCR/PDF build & sample QA | Portal Primary + Secondary + Tertiary |
| 5 | `<identifier>_orig_raw.zip` | Default On (`include_orig_raw_zip`) | `ZIP_STORED` archive of untouched camera JPEGs (`0000.jpg`…) copied verbatim from `raw/` (with per-leaf fallback to `originals/`) | Portal Primary + Secondary + Tertiary |
| 6 | `<identifier>.pdf` | Server-built or Station OCR | Searchable PDF (built on Portal via **Build PDF & OCR Extractions** using Tesseract + PyMuPDF, or built on Station when `generate_pdf_ocr=true`) | Portal Primary + Secondary + Tertiary |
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
