![Servants of Knowledge](../openscribe/static/assets/sok-logo.png)

# SOK OpenScribe — Product & Architecture Document

**Open-Source Archival Book Digitization Station & Central Fleet Operations Portal**  
**Release:** `v0.4.3 · Takshashila` · *Publisher & Developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) · Architecture & Engineering: Omshivaprakash*

---

## 1. Executive Summary

**SOK OpenScribe** is a two-service archival digitization platform designed for cultural heritage institutions, libraries, and scanning centers:

- **OpenScribe Capture Station (`openscribe`)** — A local-first FastAPI + HTML5/PWA workstation that drives dual Book cradles, single-camera Folio rigs, or combined 2+1 Book+Folio setups. It performs startup & mode-specific calibration, camera hardware optimization & parity checks, non-destructive on-the-fly crop & deskew, automated visual Self-QA (blur, exposure, lamp balance, specular glare, visual Color Card verification), background JPEG 2000 encoding, optional on-station Searchable PDF + Internet Archive OCR generation (`tesseract` + `pymupdf`), multi-step Undo, and archival preimage packaging.
- **OpenScribe Portal (`openscribe-portal` · [servantsofknowledge.in](https://servantsofknowledge.in))** — A lightweight central fleet administration server (`portal.servantsofknowledge.in`) for managing scanning centers, operators, collection sets, central policy locks, live camera diagnostics, and cross-station book tracking without moving heavy image files off the scanning station.

> OpenScribe is built for **offline-resilient archival production**: stations keep capturing, authenticating cached operators, preserving untouched `raw/` camera masters alongside processed working copies, maintaining a bounded 10-step local `.undo/` recovery stack, and staging complete deliverable folders in `scribe_books/<identifier>/` even when the Central Portal or Repub server is unreachable.

---

## 2. System Architecture

OpenScribe separates **high-bandwidth capture & image processing** (kept strictly local on the station), **central governance** (`OpenScribe-Portal`), and **optional downstream ingest** (`Repub` / Internet Archive).

![SOK OpenScribe V-Cradle Digitization Station](../openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)
*V-Cradle hardware layout: Left & Right APS-C mirrorless cameras aiming diagonally across the book spine beneath an inverted-V glass platen, Front & Rear 45° linear diffused LED bars perpendicular to the camera axis, cyan laser border projection, and 24-patch ColorChecker card.*

```mermaid
flowchart LR
    subgraph Hardware["Capture Hardware (USB / LAN / Mobile)"]
        LC["Left Camera (On Left -> Captures Right Page)"]
        RC["Right Camera (On Right -> Captures Left Page)"]
        IC["Folio / Insert Camera (Separate Flat Surface: Maps, Plates)"]
        LASER["Front & Back 45° LEDs + Laser Guide Hook"]
    end

    subgraph Station["OpenScribe Station (:8001 HTTP / :8443 HTTPS)"]
        API["FastAPI App & Auth (Cookie + X-OpenScribe)"]
        CAL["Rig Calibration (Book / Folio Baseline, Optics, Camera Optimize)"]
        RIG["CameraRig Drivers & USB Claim Recovery"]
        PIPE["On-the-Fly Crop, Deskew & Self-QA (Blur, Lighting, Color Card)"]
        UNDO["Bounded 10-Step Snapshot Undo (.undo/)"]
        BG["ThreadPools: Background JP2 & Per-Leaf Tesseract OCR"]
        PKG["Packager & OCR/PDF Merger (ZIP, meta.xml, scandata.json, PDF, hOCR, djvu.txt, Checksums)"]
        DB[("SQLite station.db")]
        DISK[("raw/ + capture/ + ocr/ + package/ + scribe_books/")]
        PORTALLINK["PortalLink Sync (30s Heartbeat)"]
        REPUBC["RepubApiClient / OutboxClient"]
    end

    subgraph Control["Central & Downstream Services"]
        PORTAL["OpenScribe-Portal (:8100)"]
        REPUB["Repub Server (/submit/)"]
    end

    LC & RC & IC --> RIG
    CAL --> RIG
    RIG --> API
    API --> PIPE --> DISK
    PIPE --> UNDO
    PIPE --> BG --> PKG --> DISK
    API <--> DB
    API --> LASER
    PORTALLINK <-->|"Heartbeat, Diagnostics, Agents, Books"| PORTAL
    REPUBC -->|"Preimage ZIP + Metadata + Dimensions"| REPUB
    REPUBC -.->|"Offline / No URL Fallback"| DISK
```

### Core Repository Modules

| Component | Module | Responsibility |
| :--- | :--- | :--- |
| Station CLI & App Mode | `openscribe/__main__.py` | HTTP/HTTPS startup, desktop window (`app`), desktop launcher & tray applet (`install-desktop --tray --autostart --user <user>`), self-updater CLI (`update [--check]`), `migrate-uuid-dirs` storage migration, password/admin recovery |
| Station Web & API | `openscribe/app.py` | FastAPI endpoints, CSRF `X-OpenScribe`, session auth, mobile pairing, live calibration preview (`POST /api/cameras/{role}/preview`), rotated `Test shot`, `allowed_collection_sets` filtering, transliterated ID generator (`/api/items/suggest-identifier`), safe queue removal (`DELETE /api/items/{id}`), mid-book insert/recapture, undo, OCR/PDF generation, SOK Mantapa auth/sync routes (`/api/mantapa/*`), software updates & non-blocking service restart (`/api/station/updates*`, `/api/station/restart`), live `/guide` docs |
| Identifier Engine | `openscribe/identifier_gen.py` | Unicode-to-ASCII transliteration across Indic/Arabic/Latin/CJK scripts + unique IA `5–80` character identifier generation with prefix & collision guards |
| Workflow Engine | `openscribe/service.py` | Book lifecycle state machine (permanent UUID workspaces `items/<uuid>/`), Book/Folio calibration profiles, Left=Color Card / Right=Cover checks (0-based book page count), Prep → Spread 1 Laser Lock (shift-tolerant zero-retake border adjustment & `last_laser_crops.json` preset reuse) → continuous non-blocking shooting with lazy 24 MP magnifier/raw previews, cached live-shell camera status, single-pass QA/OCR, 1/4 DCT previews + hardlink originals, `/progress` delta polling, per-book scan duration & pace, `reopen` for `local_queued` books, finish-time Mantapa sync |
| Image Processing | `openscribe/processor.py` | 1:1 lossless pixel slicing (`crop_image`), rotation, grayscale thresholding, border contour detection, and optional `page_dewarp` |
| On-Station OCR & PDF | `openscribe/ocr_pdf.py` | Single-pass Tesseract OCR per leaf (`pdf` + `hocr` + `txt`), PyMuPDF multi-page searchable `<id>.pdf` (excluding opening/closing Color Cards from PDF deliverables while stamping a transparent identifier QR code on Spread 2 Page 1 after Cover), `<id>_hocr.html[.gz]`, and `<id>_djvu.txt` assembly |
| Metadata & ISBN Extractor | `openscribe/metadata_extract.py` | Extracts Title, Creator, Publisher, Date, Volume, Language & ISBN from `Title` and `Technical` page OCR, pulls Open Library & Google Books metadata, and stages proposals for staff confirmation |
| Camera Abstraction | `openscribe/cameras/__init__.py` | Unified `CameraRig` with pre-warmed persistent `gphoto2 --shell` sessions (`_GphotoShellSession`), background idle PTP keep-alive, macOS `ptpcamerad` USB claim recovery, `ptp`, `http`, `v4l2`, LAN `mobile`, and `simulated` drivers |
| Auto-Updater & Fleet Sync | `openscribe/updater.py`, `scripts/update-station.sh` | Build SHA tracking (`BUILD_SHA`), bare-metal `git pull --ff-only`, safe host Docker rebuilds (`update-request.json` + `--if-requested` cron watcher), Portal-driven `auto_update` / `self_update` / `restart_service` commands, and per-boot process reconciliation |
| Packaging & Checksums | `openscribe/packager.py` | Archival JP2 encoding (`opj_compress` CLI fast path with Pillow fallback), `scandata.json` (calibrated PPI & bibliographic dimensions), `*_meta.xml`, `*_preimage.zip`, parallel `ThreadPoolExecutor` MD5/SHA1/SHA256/CRC32 digests |
| Repub Integration | `openscribe/repub.py` | `RepubApiClient` submission/polling, `under_correction` retake round-trips, and `OutboxClient` offline staging into `scribe_books/` |
| Diagnostics & Parity | `openscribe/diagnostics.py` | Camera discovery, live widget pull/set, automated archival camera optimization (ISO/f/8/WB/JPEG), cross-camera parity check & sync, ring logs, build/updater telemetry |
| Persistence & Config | `openscribe/store.py`, `openscribe/config.py` | Thread-safe SQLite store (cached raw dimensions/byte sizes, contiguous renumber, mid-book shift, snapshot restore) and layered `station.json` config |
| SOK Mantapa Link | `openscribe/mantapa_link.py` | Direct operator login against `sok-remaster` (`https://mantapa.servantsofknowledge.in`) marking IST attendance + station bind, automatic sync on `Finish capture` + Repub push for new works (`enabled_since` cutover in `mantapa.json`), and duplicate-checking `earlier-books` backfill guard |
| Station UI / PWA | `openscribe/static/index.html`, `camera.html`, `guide.html`, `sw.js` | Single-screen workstation + PWA: **Books** queue with **Date created / Last modified** columns, sorting & date filters, scan pace & cleanup; Title-first New Book modal & Edit-locked identifiers; Full-Screen Scribing Mode (`E`), `Space`/`F13` continuous shooting, `←`/`→` spread navigation, zero-retake laser adjust & `Missed Pages` pill, `Package & Next book`, lazy embedded scroll-zoom magnifier, `Metadata & Rights (M)`, SOK Mantapa switcher & status pills, `Station → System info → Restart service` |
| Central Portal | `OpenScribe-Portal/portal/app.py`, `portal/updater.py` | [servantsofknowledge.in](https://servantsofknowledge.in) central portal: center/station/agent/collection governance (`allowed_collection_sets` & PDF QR prefix), Books queue (`item_uuid` instant rename/delete reconciliation), enrollment codes, remote hardware diagnostics, outdated station detection & 1-click/batch fleet update sync, remote **Restart service** / **Restart Portal** triggers, and Portal auto-updater |

---

## 3. Book Lifecycle & Dual-Master Storage

```mermaid
stateDiagram-v2
    [*] --> identifier_assigned: Create Book (Inherits Station Book/Folio Calibration)
    identifier_assigned --> scribing: First Spread (Left Color Card + Right Cover) or Folio
    scribing --> ready_for_packaging: Finish Capture + QC + Visual Color Card + Book Size
    ready_for_packaging --> scribing: Reopen, Undo, or Delete Below Min Leaves
    scribing --> identifier_assigned: Undo All or Delete All Leaves
    ready_for_packaging --> packaging: Start Package
    packaging --> packaging_completed: Preimage ZIP + Meta + Checksums (+ Optional PDF & OCR)
    packaging_completed --> scribing: Reopen
    packaging_completed --> upload_queued: Send to Repub OR Stage in scribe_books
    upload_queued --> under_correction: Repub Flags Leaves
    under_correction --> upload_queued: Retake + Submit Corrections
```

```text
<data_dir>/items/<uuid>/          # Permanent UUID workspace (decoupled from identifier edits)
├── raw/            0000.jpg ... NNNN.jpg   # Untouched camera master JPEGs
├── originals/      0000.jpg ...            # Pre-crop/skew reset backup
├── capture/        0000.jpg ... NNNN.jpg   # Active working images (1:1 crop / deskew)
├── .undo/          <ts>_<seq>/             # Bounded last 10 undo snapshots (hardlinked)
├── jp2/            0000.jp2 ... NNNN.jp2   # Background-encoded JPEG 2000 cache
├── ocr/            0000.{pdf,hocr,txt}     # Background per-leaf Tesseract cache
└── package/        <id>_preimage.zip, <id>_meta.xml, <id>_checksums.json,
                    [optional] <id>.pdf, <id>_hocr.html[.gz], <id>_djvu.txt
```

---

## 4. Archival Standards & Verification

- **Spatial Resolution & Zero-Loss Crop**: Targets $\ge 300\text{–}360\text{ PPI}$ with `crop_image()` performing strict 1:1 NumPy slices (no downsampling) while keeping raw masters intact.
- **Color & Metrology**: Enforces opening Left `Color Card` + Right `Cover`, visual HSV chromatic patch validation, dual `cm/mm` + `in` calibrated canvas scales, and standard bibliographic dimensions in `scandata.json` & `*_meta.xml`.
- **Self-QA & Edge Alerts**: Live checks for blur, under/overexposure, uneven illumination gradients, specular glare hotspots, Left/Right lamp imbalance, skew, and missing Color Cards with per-spread attention banners and floating edge popups.
- **Test Verification & Benchmark Study**: `OpenScribe` (**165 passing automated tests**) + `OpenScribe-Portal` (**53 passing automated tests**). See the [Market & Competitive Feature Comparison Study](market_comparison.md) (`/guide#compare`) and [Sync to Server, Final QA & Repub Workflow](sync_qa_and_correction_workflow.md) for current `v0.4.3 · Takshashila` behavior (IA Standard `_jp2.zip` + `_orig_jp2.tar`, sequential packaging/sync, async Portal upload polling, Final QA, and the Portal Repub Source/Derived Catalog Converter).
