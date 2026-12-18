![Servants of Knowledge](../openscribe/static/assets/sok-logo.png)

# The SOK OpenScribe Handbook

### *Archival Book & Manuscript Digitization — Architecture, Standards, Installation, Lighting, Camera Optics & Fleet Operations*

**Edition:** OpenScribe Station v0.2 · OpenScribe-Portal v0.2  
**Developed for:** [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in)  
**Target Readers:** Scribe Operators, Reading-Room Supervisors, Shift Managers, Hardware Engineers, and System Administrators  

---

## Table of Contents

- **Preface — Why OpenScribe Exists**
- **Part I — Foundations, Standards & Architecture**
  - Chapter 1: System Philosophy & Dual-Service Design
  - Chapter 2: Archival Standards to Be Met (FADGI, Metamorfoze & Internet Archive)
  - Chapter 3: Standards, Protocols & Technology Stack
  - Chapter 4: Architecture, Security & Data Storage Layout
- **Part II — Installation, Deployment & Initial Setup**
  - Chapter 5: Station & Portal Installation Guide (Linux, macOS, Desktop App & Docker)
- **Part III — Cameras, Optics, Light Sources & Diagnostics**
  - Chapter 6: Camera Recommendations, Backends & Rig Modes
  - Chapter 7: Camera Handling, Archival Optimization & Hardware Diagnostics
  - Chapter 8: Expected Light Sources & Illumination Engineering
- **Part IV — Role-Based Operations Manuals**
  - Chapter 9: Scribe Operator's Complete Field Guide
  - Chapter 10: Shift Manager & Reading-Room Supervisor Playbook
  - Chapter 11: System Administrator & Maintenance Manual
- **Appendices**
  - Appendix A: Station REST API Reference
  - Appendix B: Quick-Reference Troubleshooting Matrix

---

# Preface — Why OpenScribe Exists

Physical books, periodicals, palm-leaf manuscripts, rare pamphlets, and vernacular holdings live on institutional shelves far faster than centralized scanners can safely transport or ingest them. Traditional proprietary digitization suites create four recurring bottlenecks for cultural-heritage centers:

1. **Hardware Lock-In**: Tight binding to single-vendor USB or FireWire cameras blocks libraries from pairing modern mirrorless bodies, existing DSLRs, overhead folio cameras, UVC capture devices, or mobile phones.
2. **Silent Quality Failures**: Blur, blown paper highlights, asymmetric cradle lamps, skewed placement, or missing Color Cards often go undetected until weeks later when a downstream ingest queue rejects an uploaded batch.
3. **Destructive Editing**: Overwriting the raw camera image during crop or rotation makes recovery impossible if an automatic border cut clips a marginalia note or colophon.
4. **Network Fragility**: Requiring constant upstream cloud connectivity halts physical scanning crews whenever campus Wi-Fi, VPNs, or external archive endpoints drop.

**SOK OpenScribe** eliminates all four failure modes. It pairs an **offline-resilient local capture workstation** (`OpenScribe`) with a **lightweight fleet governance portal** (`OpenScribe-Portal` at [servantsofknowledge.in](https://servantsofknowledge.in)), enforces automated archival Self-QA on every shutter release, preserves untouched raw camera masters beside 1:1 cropped working frames, extracts bibliographic metadata directly from scanned Title and Technical pages, and stages complete archival bundles locally in `scribe_books/` whenever Repub is offline.

---

# Part I — Foundations, Standards & Architecture

---

## Chapter 1: System Philosophy & Dual-Service Design

OpenScribe separates **heavy image I/O** from **fleet governance**:

| Layer | Software | Responsibility | Bandwidth / Connectivity |
| :--- | :--- | :--- | :--- |
| **Capture Station** | `openscribe` (`http://127.0.0.1:8001` / `https://...:8443`) | Drives cameras, captures raw JPEGs, runs Self-QA, performs 1:1 crop & deskew, encodes JP2s, runs optional Tesseract OCR/PDF & ISBN lookup, maintains 10-step `.undo/`, packages deliverables, and pushes to Repub or `scribe_books/` | High local USB/disk bandwidth; operates **100% offline** |
| **Central Fleet Portal** | `openscribe-portal` (`https://portal.servantsofknowledge.in` / `:8100`) | Manages scanning centers, station enrollments, collection sets, central settings locks (`CENTRAL_KEYS`), operator accounts, hardware diagnostics telemetry, and cross-station book tracking | Lightweight JSON heartbeat every **30 seconds**; never touches raw image pixels |
| **Downstream Archive** | `Repub` / Internet Archive or `scribe_books/` local folder | Receives `<id>_preimage.zip`, `_meta.xml`, `_checksums.json`, and optional PDF/OCR derivatives; initiates correction round-trips (`under_correction`) | Online async submission or offline external-drive handoff |

### Core Design Guarantees
- **No Unrecoverable Edits**: Camera JPEGs are written atomically (`.part` -> rename) into `raw/` first; `capture/` holds processed working images; `originals/` keeps pre-crop resets; `retakes/` archives overwritten frames.
- **No Silent Unverified Metadata Overwrites**: OCR extracted from `Title`/`Technical` pages and catalog records pulled from **Open Library** / **Google Books** via ISBN are staged as proposals for explicit **staff confirmation**.
- **Cross-Shift Consistency**: Station rig calibrations are stored separately for **Book (2-camera)** and **Folio (1-camera)** profiles (`calibration` in `station.json`) so new books inherit verified rotations and optical scales automatically.

---

## Chapter 2: Archival Standards to Be Met

Preservation digitization aims to produce a **surrogate faithful enough to survive obsolescence of both source paper and viewing software**. OpenScribe aligns with three benchmark specifications: **FADGI** (Federal Agencies Digital Guidelines Initiative — Still Image Working Group), **Metamorfoze**, and **Internet Archive / Repub Scribe Spec**.

### 2.1 Archival Standards Pillars & Quantitative Targets

| Pillar | What the Standard Requires | OpenScribe Mechanism & Exact Metric |
| :--- | :--- | :--- |
| **1. Spatial Resolution (Sampling Frequency)** | Target **300–400+ PPI** at 1:1 scale on the object plane (FADGI 3-Star to 4-Star bound-volume range; IA Scribe standard **300–360 PPI**). Never inflate low-res images by software upsampling. | Default `book_defaults.ppi = 360` (configurable `72–1200`). Live scale calibration computes true physical PPI from sensor/lens optics, physical Color Card width (`280 mm`), or known book dimensions. **`crop_image()` slices NumPy arrays strictly 1:1 with zero resampling — 0% PPI loss**. |
| **2. Tone, Color & Opening Reference** | Every volume must include an objective physical color and tonal reference target shot under identical cradle lighting at the start and close of capture. | `auto_assert_first` enforces **Leaf 0 Left = `Color Card`** and **Leaf 1 Right = `Cover`** (`auto_assert_last` enforces closing **Cover** + **Color Card**). Visual HSV verification (`_detect_color_card()`) requires saturated chromatic patches (`sat >= 75`, `val in 65..245`, `>= 4` distinct 30° hue bins) to reject pages/covers mis-tagged as Color Card. |
| **3. Exposure & Highlight Clipping** | Paper white must retain texture/fiber detail; ink blacks must not crush; no clipped specular zones. | Automated Self-QA (`_evaluate_leaf_qa()`): **`underexposed`** triggers if `mean_luma < 45` (non-Cover); **`overexposed`** triggers if clipped white pixels (`>= 250`) exceed **`28%`**; **`blank_frame`** triggers if contrast `std_luma < 8.0`. |
| **4. Illumination Evenness & Specular Glare** | FADGI recommends `< 10–15%` illumination falloff across the capture plane and zero specular lamp glare on glass platens or ink. | Self-QA divides the inner 70% page region into quadrants & halves: **`uneven_lighting`** warns when Left/Right delta `>= 34` or Top/Bottom delta `>= 38` luma; **`lamp_imbalance`** compares Left vs Right capture brightness across spreads (`Δ >= 40` luma); **`glare_hotspot`** warns when `>= 12%` of any inner quadrant hits `>= 252` on non-blown pages. |
| **5. Focus & Geometric Alignment** | Crisp readable serifs across gutter & fore-edge; minimal skew (`<= 2°` raw, deskewed cleanly without excessive border dark halo). | OpenCV Laplacian variance checks blur against `blur_threshold` (default **`60.0`**); **`skewed`** flags `abs(angle) > 2.0°` with 1-click Auto-Deskew (`minAreaRect`) and optional `page_dewarp`. |
| **6. Physical Metrology & Format Class** | Recorded physical object dimensions alongside calibrated pixel density. | Dual `cm/mm` + `in` canvas scales (`0 mm/in` top-left origin) and 17 standard bibliographic presets (`A6`, `Pocket Octavo`, `Half-Letter / Digest 5.5×8.5 in`, `A5`, `6×9 Octavo`, `Royal Octavo`, `US Letter`, `A4`, `Quarto`, `A3`, `Folio`) written to `scandata.json` and `_meta.xml`. |
| **7. Open Preservation Formats & Fixity** | Self-describing open container, standard XML descriptive metadata, and cryptographic fixity digests verified at handoff. | **Untouched raw JPEGs** (`raw/`) + **JPEG 2000** (`0000.jp2..NNNN.jp2`, 8-bit sRGB, unrotated, `jp2_ratio = 30.0`, irreversible Part 1) + **IA `scandata.json`** + **Dublin Core `<id>_meta.xml`** + **`<id>_checksums.json` (`md5`, `sha1`, `crc32`, `sha256`)** + **`status_history.log`** + optional **`<id>.pdf`**, **`_hocr.html[.gz]`**, **`_djvu.txt`**. |

### 2.2 Optical PPI Formula Used by OpenScribe

During camera calibration (`calibrate_scale`), OpenScribe calculates true object-plane resolution from sensor width $S_{\text{mm}}$, lens focal length $f_{\text{mm}}$, lens-to-book working distance $D_{\text{mm}}$, and upright long-edge pixel count $W_{\text{px}}$:

$$\text{FOV}_{\text{long}} = S_{\text{mm}} \times \frac{D_{\text{mm}} - f_{\text{mm}}}{f_{\text{mm}}}, \qquad \text{PPI} = \frac{25.4 \times W_{\text{px}}}{\text{FOV}_{\text{long}}}$$

> **Important Rule of Thumb**: Cropping never lowers PPI — it only reduces pixel canvas dimensions while keeping pixels-per-inch constant. However, if a small paperback covers only 50% of a low-megapixel frame, its effective PPI may fall below 300 PPI. Always bring the camera closer or choose a longer lens (`50–85 mm`) so the page fills `~80–90%` of the frame before shooting.

---

## Chapter 3: Standards, Protocols & Technology Stack

### 3.1 Software & Image Processing Stack
- **Backend Web & API**: Python 3.12+ / 3.14, **FastAPI**, **Uvicorn**, **Pydantic v2**, **SQLite3** (per-station `station.db` with serialized lock & automatic column migrations `ITEM_MIGRATIONS`, `LEAF_MIGRATIONS`, `OPERATOR_MIGRATIONS`, `EVENT_MIGRATIONS`).
- **Frontend UI / Client**: Zero-bundler single-file vanilla HTML5/CSS3/JS PWA (`openscribe/static/index.html`, `manifest.webmanifest`, `sw.js` offline cache) with local self-hosted `InterVariable.woff2` font (works with zero external CDNs).
- **Imaging & Vision**: **Pillow** (JPEG/JPEG 2000 Part 1 encoding, EXIF inspection, thumbnails), **OpenCV (`opencv-python-headless`)** + **NumPy** (Laplacian blur detection, HSV color card & laser detection, contour border detection, `minAreaRect` skew estimation, affine deskew, 1:1 crop slicing), optional **`page_dewarp`** (book curvature flattening).
- **OCR & Searchable PDF**: **Tesseract OCR CLI** + **PyMuPDF (`pymupdf`)** generating single-pass multi-page searchable `<id>.pdf`, IA `<id>_hocr.html` / `.gz` (hOCR 1.2 XHTML), and form-feed delimited `<id>_djvu.txt`.

### 3.2 Hardware, Catalog & Network Protocols
- **Camera Protocols**: `libgphoto2` / `gphoto2` CLI over USB, PTP/IP (`ptpip:`), UVC/V4L2/AVFoundation video capture, HTTP snapshot pull, and LAN HTTPS WebRTC/MediaDevices (`mobile` via `/camera` & QR/token pairing).
- **Bibliographic & Identifiers**:
  - **ISBN-10** (Modulus 11 weighted checksum validation) & **ISBN-13** (`978`/`979` Modulus 10 validation) + **ISSN**.
  - **Open Library Books API** (`openlibrary.org/api/books?bibkeys=ISBN:...&jscmd=data`) and **Google Books Volumes API** (`googleapis.com/books/v1/volumes?q=isbn:...`).
  - **IA Language Codes**: 3-letter capitalized ISO 639-2 style (`Eng`, `Kan`, `Hin`, `Tam`, `Tel`, `Mal`, `Mar`, `San`, `Ben`, `Fre`, `Ger`, etc.).
- **Packaging & Ingest**: Internet Archive `scandata.json`, Dublin Core `_meta.xml`, Repub `/submit/` multipart zip ingest (`identifier.txt`, `metadata.xml`, `<id>_preimage.zip`, `<id>_corrections.zip`), cryptographic checksum manifests.

---

## Chapter 4: Architecture, Security & Data Layout

### 4.1 System Component Flow

```text
+--------------------------+        +---------------------------------------------------+        +-----------------------------+
|     Capture Hardware     |        |       OpenScribe Station (:8001 / :8443)          |        |  Central & Downstream       |
|                          |        |                                                   |        |                             |
|  Left Cam   (gphoto2/PTP)|------->|  CameraRig & macOS USB Claim Recovery             |        |  OpenScribe-Portal (:8100)  |
|  Right Cam  (gphoto2/PTP)|------->|  On-the-Fly 1:1 Crop, Deskew & Self-QA Engine     |<------>|  - Centers, Agents, Policies|
|  Insert Cam (v4l2/Mobile)|------->|  OCR/ISBN Extractor + Confirmation Staging        |  30s   |  - Live Camera Diagnostics  |
|  Laser Guide Hook        |<-------|  ThreadPools: JP2 Encoder & Tesseract OCR         |        |  - Cross-Station Ledger     |
|                          |        |  SQLite station.db + 10-Step .undo/ Snapshots     |        |                             |
+--------------------------+        |  Packager -> ZIP, meta.xml, scandata, PDF/OCR     |------->|  Repub Server /submit/      |
                                    +---------------------------------------------------+   or   |  Offline: scribe_books/<id>/|
                                                                                          fallback+-----------------------------+
```

### 4.2 Book Lifecycle State Machine

```text
identifier_assigned  ──(shoot first spread / folio)──>  scribing
       ^                                                    │
       │ (undo all / delete all)                            │ (finish capture + QC pass)
       └────────────────────────────────────────────  ready_for_packaging
                                                            │
                                                            │ (package: JP2 + scandata + meta + zip)
                                                            v
   scribing <──(reopen)────────────────────────────  packaging_completed
                                                            │
                                                            │ (push to Repub or stage locally)
                                                            v
                                                      upload_queued  ──(flagged)──> under_correction
                                                            ^                              │
                                                            └────(retake + submit)─────────┘
```

> Transitions happen exclusively through validated workflow methods (`shoot`, `shoot_insert`, `insert_capture`, `finish`, `reopen`, `package`, `queue_upload`, `sync_repub_status`, `submit_corrections`, `undo`). Direct arbitrary status writes are blocked.

### 4.3 Per-Book Disk Layout (`<data_dir>/items/<identifier>/`)

```text
<data_dir>/
├── station.json                 # Local station identity, cameras, pipeline toggles, calibration
├── station.db                   # SQLite ledger (items, leaves, operators, sessions, status_history)
├── portal.json / portal_config.json / collection_sets.json
├── camera_token                 # Shared pairing secret for /camera mobile browsers
├── ssl/                         # Self-signed SAN cert/key for HTTPS mobile camera streaming
├── scribe_books/<identifier>/   # Complete offline/local archive output + raw/ mirror
├── outbox/<identifier>/         # Local Repub staging folder when repub_url is unset
└── items/<identifier>/
    ├── raw/       0000.jpg ...  # Untouched camera originals (preserved permanently)
    ├── originals/ 0000.jpg ...  # Pre-crop/skew reset copy (for "Restore Raw")
    ├── capture/   0000.jpg ...  # Active working images used for preview, OCR & JP2
    ├── thumbs/    0000.jpg      # 900px preview & small/ 240px thumbnails
    ├── retakes/   0003_r1.jpg   # Replaced shots retained for audit
    ├── .undo/     <ts>_<seq>/   # Bounded 10-step hardlinked snapshots (meta.json + jpgs)
    ├── jp2/       0000.jp2 ...  # Background-encoded JPEG 2000s
    ├── ocr/       0000.{pdf,hocr,txt} # Cached per-leaf Tesseract outputs
    ├── status_history.log       # Scribe epoch,event audit trail
    └── package/
        ├── <id>_preimage.zip    # 0000.jp2..NNNN.jp2 (unrotated) + scandata.json
        ├── <id>_meta.xml        # Archival Dublin Core & physical size metadata
        ├── <id>_checksums.json  # MD5, SHA1, CRC32, SHA256 digests for zip, xml & members
        └── [optional] <id>.pdf, <id>_hocr.html, <id>_hocr.html.gz, <id>_djvu.txt
```

### 4.4 Security Architecture
- **Password Storage**: Per-user salted **PBKDF2-SHA256** password hashes; plaintexts and session tokens are never stored.
- **Session Cookies**: `HttpOnly`, `SameSite=Strict`, SHA-256 hashed in `sessions` table (`session_hours` default `12 h`).
- **CSRF Guard**: Every mutating `/api/*` request requires header `X-OpenScribe: 1` (unreachable by cross-site form submits).
- **Brute-Force Lockout**: 5 failed logins within 5 minutes temporarily locks that username for 1 minute.
- **Role Separation**: `agent` (scan, QA, package, extract/confirm metadata) vs `admin` (Station configuration, camera bindings, collection sets, operator management).

---

# Part II — Installation, Deployment & Initial Setup

---

## Chapter 5: Station & Portal Installation Guide

### 5.1 System & OS Prerequisites

| Platform | Required System Packages | Purpose |
| :--- | :--- | :--- |
| **Linux (Ubuntu / Debian)** | `sudo apt update && sudo apt install -y python3 python3-venv python3-pip gphoto2 libgphoto2-dev tesseract-ocr tesseract-ocr-kan tesseract-ocr-hin openssl` | Station runtime, DSLR USB control, OCR languages, LAN SSL certs |
| **macOS (Apple Silicon / Intel)** | `brew install python gphoto2 tesseract tesseract-lang openssl` | Station runtime, USB DSLR control, multi-script OCR, LAN SSL certs |
| **Python Packages (Core)** | `pip install -r requirements.txt` (`fastapi`, `uvicorn`, `pillow`, `httpx`) | Web server, JP2 conversion, Portal sync |
| **Recommended Extras** | `pip install opencv-python-headless numpy pymupdf` (plus optional `page-dewarp`) | Blur detection, Self-QA lighting checks, auto-crop/deskew, searchable PDF |

### 5.2 Installing & Launching OpenScribe Station

1. **Clone & install dependencies**:
   ```bash
   git clone https://github.com/ServantsOfKnowledge/OpenScribe.git
   cd OpenScribe
   python3 -m venv .venv && source .venv/bin/activate
   pip install -r requirements.txt
   pip install opencv-python-headless numpy pymupdf
   ```
2. **Start in standard server mode**:
   ```bash
   python -m openscribe
   # Listens on http://127.0.0.1:8000 (or set OPENSCRIBE_PORT=8001)
   ```
3. **Start with HTTPS + LAN Mobile Camera Support + Standalone App Window**:
   ```bash
   OPENSCRIBE_HOST=0.0.0.0 OPENSCRIBE_PORT=8001 OPENSCRIBE_HTTPS_PORT=8443 python -m openscribe app
   ```
   OpenScribe generates a self-signed SAN certificate in `data/ssl/` covering the host's LAN IP so mobile phones can grant browser camera permissions over HTTPS.
4. **Install One-Click OS Desktop Launcher** (macOS `/Applications/SOK OpenScribe.app` or Linux `~/.local/share/applications/sok-openscribe.desktop`):
   ```bash
   python -m openscribe install-desktop
   ```

### 5.3 Docker Deployment
For Linux scanning stations or headless servers:
```bash
docker compose up --build -d
```
- Mount `./data:/app/data` so `station.json`, `station.db`, and captured books survive container rebuilds.
- For physical USB DSLRs inside Docker on Linux, uncomment in `docker-compose.yml`:
  ```yaml
  devices:
    - /dev/bus/usb:/dev/bus/usb
  privileged: true
  ```

### 5.4 Installing & Enrolling OpenScribe-Portal (Optional Central Fleet Server)
```bash
git clone https://github.com/ServantsOfKnowledge/OpenScribe-Portal.git
cd OpenScribe-Portal
pip install -r requirements.txt
python -m portal   # Listens on http://127.0.0.1:8100, stores portal-data/
```
1. Open the Portal web UI, create the first global Admin and Scanning Center.
2. Add a Station (`Stations -> Add station`) and copy its one-time enrollment code (e.g., `ABCD-EFGH-JKLM`).
3. On a new or standalone OpenScribe station (**First-start screen** or **Station -> Central portal**), enter the portal URL (`https://portal.servantsofknowledge.in` or LAN URL) and the enrollment code.
4. Once enrolled, `CENTRAL_KEYS` (`scanner`, `scanning_center`, `jp2_ratio`, `jp2_workers`, `background_jp2`, `auto_assert_first`, `auto_assert_last`, `book_defaults`, `session_hours`, `repub_url`, `repub_token`), collection sets, and operators synchronize automatically from the Portal while cameras remain configured locally on each station.

### 5.5 Environment Variables & Seed Configuration Reference

| Variable / File | Default | Description |
| :--- | :--- | :--- |
| `OPENSCRIBE_DATA` | `./data` | Directory holding `station.db`, `station.json`, `scribe_books/`, `items/` |
| `OPENSCRIBE_CONFIG` | `./openscribe.json` | Optional bootstrap seed loaded when `station.json` doesn't exist yet |
| `OPENSCRIBE_HOST` / `OPENSCRIBE_PORT` | `127.0.0.1` / `8000` | HTTP bind host and port |
| `OPENSCRIBE_HTTPS_PORT` | *(unset)* | Optional HTTPS port for LAN mobile camera streaming |
| `OPENSCRIBE_SSL_CERT` / `KEY` | *(unset)* | Custom TLS cert/key paths (overrides auto self-signed LAN cert) |
| `OPENSCRIBE_REPUB_URL` / `TOKEN` | *(unset)* | Override Repub submission target and DRF auth token |

---

# Part III — Cameras, Optics, Light Sources & Diagnostics

---

## Chapter 6: Camera Recommendations, Backends & Rig Modes

### 6.1 Choosing a Scanning Mode
OpenScribe supports three rig topologies (**Station -> Capture** or per-book override in **Book Details -> Scanning type**):

| Mode | Active Cameras | Typical Physical Hardware | Book Start Rule |
| :--- | :--- | :--- | :--- |
| **`book`** | `left` + `right` | V-cradle or flat copy stand with paired cameras | Leaf 0 Left = `Color Card`, Leaf 1 Right = `Cover` |
| **`folio`** | `insert` only | Overhead copystand/arm for single loose sheets, maps, posters, broadsides, or fragile 1-side volumes | Leaf 0 = `Color Card` |
| **`book_folio`** *(default)* | `left` + `right` + `insert` | Two paired cradle cameras plus a dedicated overhead 3rd camera for foldouts/inserts | Leaf 0 Left = `Color Card`, Leaf 1 Right = `Cover`; Insert (`I`) adds standalone sheets |

### 6.2 Recommended Camera Hardware Tiers

| Tier | Camera Type & Examples | Backend | Optical & Archival Notes |
| :--- | :--- | :--- | :--- |
| **Tier 1: Archival Production** *(Recommended)* | **Paired APS-C / Full-Frame Mirrorless or DSLRs**: Sony Alpha A7R II–A7R V (42–61 MP), Sony A6000/A6400/A6700 (24 MP), Canon EOS M50 II / R10 / 5D Mk II+, Nikon Z50 / D5600+ | `gphoto2` (USB) or `ptp` (USB / PTP-IP) | Pair identical bodies + prime lenses (`50 mm` APS-C, `85 mm` Full-Frame) to minimize distortion (`<1%`) and achieve **360–600 PPI** across A4/Royal Octavo spreads. Always power via AC dummy-battery couplers. |
| **Tier 2: Overhead Document / HDMI Capture** | High-res USB document cameras (`>= 12–20 MP`) or DSLR clean HDMI output into USB UVC 4K capture dongle | `v4l2` (`/dev/video0` Linux; numeric index `0`, `1` macOS) | Great for Folio stands or when USB PTP tethering is unavailable on an older body. Check sensor resolution (`>= 3000 px` long edge needed for 300 PPI at 10 in height!). |
| **Tier 3: Portable / Pop-Up / Phone** | **Smartphones / Tablets** (iOS Safari, Android Chrome) or Android/IP Webcam apps | `mobile` (HTTPS `/camera`) or `http` snapshot URL | Ideal for field pop-up archiving where no DSLR cradle is available. Remember: iPhones/iPads **cannot** shoot via `gphoto2` over USB (`Error -5` / import-only); always use **`Mobile phone (browser)`** over HTTPS LAN! |
| **Tier 4: Training / CI** | Software `SimulatedCamera` | `simulated` | Generates realistic color cards (`280 mm` scale), felt spreads, covers, and OCR-legible Title / Technical / Index samples for operator training. |

### 6.3 Camera Pairing & Config Parity (`require_same_camera_config`)
In 2-camera **Book** mode, differing Left vs Right camera settings ruin spread consistency. OpenScribe enforces parity across:
- **Backend match** (unless mixed-testing intentionally disabled)
- **9 critical camera parameters**: `imageformat`, `iso`, `shutterspeed`, `aperture` / `f-number`, `whitebalance`, `focusmode`, `exposurecompensation`, `meteringmode`.
- If cameras drift, click **`Pull config`** -> **`Check parity`** -> **`Sync Left → Right`** on **Station -> Cameras**.

---

## Chapter 7: Camera Handling, Archival Optimization & Hardware Diagnostics

### 7.1 Automated Archival Camera Optimization (`Optimize cameras`)
Instead of scrolling hundreds of menu items on tiny LCD screens, OpenScribe inspects each connected `gphoto2` / `ptp` camera's live widget tree (`--list-all-config`) and applies an archival copy-stand preset (without guessing unsupported options):

| Control Key | Target Setting Applied | Why This Matters for Archival Books |
| :--- | :--- | :--- |
| **`imageformat`** | Highest-resolution **Fine / Extra-Fine Large JPEG** (excludes RAW bloat) | Delivers full sensor pixel count ready for 1:1 crop & fast JP2 conversion without saturating USB 2.0/3.0 buses |
| **`iso`** | Locked base **`ISO 100`** (or lowest `50–200`, never `Auto`) | Eliminates shadow chroma noise and frame-to-frame brightness flicker |
| **`aperture` / `f-number`** | Nearest supported value to **`f/8`** (`f/7.1`–`f/9`) | Maximizes corner-to-corner lens MTF sharpness while keeping deep enough DOF to hold curved page gutters in crisp focus |
| **`shutterspeed`** | Nearest supported crisp speed near **`~1/100 s`** (`1/50 s`–`1/400 s`) | Freezes operator hand vibration and floor tremor on copy-stand columns |
| **`whitebalance`** | Locked non-Auto preset (**`Daylight`**, `Manual`, or `Custom`) | Prevents page cream tone from shifting warm/cool when illustrations or black bindings appear in a spread |
| **`focusmode`** | **`One Shot` / `AF-S` / `Manual`** (never `Continuous` / `Servo` / `AF-C`) | Stops focus from hunting off the glass platen onto fingers or book cradles mid-turn |
| **`drivemode`** | **`Single`** | Predictable 1-shot shutter timing per `Space` trigger |
| **`capturetarget`** | **`Internal RAM` / `SDRAM`** | Streams directly over USB without filling or wearing out SD cards |
| **`exposurecompensation`** | **`0` / `0.0`** | Neutral baseline for consistent ColorChecker tone steps |

### 7.2 Brand-Specific Hardware Handling Notes
- **Sony Alpha Series (e.g., A7R II, A7R V, A6000–A6700)**:
  - Menu -> Network/USB -> **USB Connection** MUST be set to **`PC Remote`** (not *MTP* or *Mass Storage*).
  - **USB LUN Setting**: **`Single`**. **PC Remote Settings**: **`PC+Camera`** or **`PC Only`**; **Still Img. Save Dest**: `PC Only` to avoid card bottlenecks.
  - Disable **Auto Power Off** or set power-save temp to `High` for multi-hour shifts.
- **Canon EOS / EOS M / EOS R (e.g., M50 Mk II, 5D Mk II+)**:
  - Turn **Wi-Fi / Bluetooth** OFF when capturing via USB (`gphoto2` often loses control if EOS Utility/mobile Wi-Fi stays active).
  - Set mode dial to **`M` (Manual)** so `iso`, `shutterspeed`, and `aperture` widgets become writable over USB.
  - Set **Auto Power Off** to `Disable`.

### 7.3 Hardware Diagnostics & USB Troubleshooting Playbook

| Error Message / Code | Root Cause | Solution in OpenScribe |
| :--- | :--- | :--- |
| **`Error (-53: 'Could not claim the USB device')`** | On macOS, `ptpcamerad` or `mscamerad-xpc` (Photos / Image Capture background daemons) automatically grabs USB PTP cameras on plug-in; on Linux, `gvfs-gphoto2-volume-monitor` does the same. | OpenScribe automatically calls `pkill -9 -x ptpcamerad mscamerad-xpc` before USB `gphoto2` commands and retries once. On **Station -> Cameras**, click **`Release USB lock (macOS PTP)`**, quit Photos/Image Capture/Finder import windows, and retry `Test shot`. |
| **`Error (-5: 'Unknown port')`** on iPhone / iPad | Apple iOS exposes PTP **read/import only** (viewing photos); iOS blocks external shutter trigger over USB. | Use **`Mobile phone (browser)`** backend: launch OpenScribe with HTTPS (`OPENSCRIBE_HTTPS_PORT=8443`), open `/camera` on the phone browser, scan/enter token, and keep phone plugged into AC charger. |
| **`No camera on usb:BUS,DEV`** | USB bus/device IDs renumber whenever a camera power-cycles or a USB hub resets. | Click **`Detect cameras (D)`** on **Station -> Cameras**; reassign Left/Right ports (`Detect` -> bind) and save. Connect DSLRs through a **powered USB 3.0 hub** (never unpowered passive hubs that brown out during shutter/lens commands). |
| **Blurry / Low-Contrast Frames Despite Lock** | Lens bumped slightly, camera cradle shifted, or focus hunted onto glass dust. | Check sharpness score in telemetry; unlock glass/confirm working distance matches `calibrated_at`; inspect lens AF/MF switch. |

---

## Chapter 8: Expected Light Sources & Illumination Engineering

Light quality determines archival fidelity even before pixels reach the sensor. Poor lighting creates irreversible glare, color cast, moiré flicker bands, and unequal gutter shadows that software cannot honestly reconstruct.

### 8.1 Recommended Archival V-Cradle & Copy-Stand Lighting Geometry

```text
          LEFT LAMP (5000K-5600K)                      RIGHT LAMP (5000K-5600K)
            [ Softbox / Diffuser ]                      [ Softbox / Diffuser ]
                      \                                        /
                       \  45 deg incident                     /  45 deg incident
                        \  (Zero glare angle)                /
                         v                                  v
            LEFT CAM  --------------------------------------------  RIGHT CAM
           (axis perp.          [ V-Cradle / Glass Platen ]         (axis perp.
            to R page)         \                           /         to L page)
                                \   Right Page   Left Page/
                                 \_______________________/
                                       Cradle Spine
```

*Notice the critical optical law of copy lighting*: Place lamps at roughly **45° to the book page surface (away from the camera optical axis)** so specular reflections from glass platens and glossy coated pages bounce away from the opposing lens rather than directly into it.

### 8.2 Light Source Recommendations by Material Type

| Source Type | Specification Target | Recommended Use Case | Warnings / What to Avoid |
| :--- | :--- | :--- | :--- |
| **Archival Constant-Current LED Panels / Linear Bars** *(Standard Recommendation)* | **CRI $\ge 95$**, **TLCI $\ge 95$**, **$R_9 \ge 80$** (deep reds for rubrication/seals), **5000K–5600K** daylight, **flicker-free CC driver** | 95% of general printed books, newspapers, bindings, and daily V-cradle production | **AVOID PWM-dimmed cheap shop LEDs**! At `1/100 s` or `1/200 s` shutters, PWM dimmers cause dark horizontal banding across scans. Keep dimmers at 100% or buy true constant-current studio LEDs. |
| **Large Diffused Softbox / Scrim Pair** | Broad aperture diffusion `>= 30 × 45 cm` positioned symmetrically Left & Right | Modern coated magazine paper, calendered textbook pages, semi-gloss illustrations | Position lamps slightly farther away or feathered to keep center-to-corner falloff uniform (`L/R Δ < 34`, `T/B Δ < 38` luma in Self-QA). |
| **Cross-Polarized Lighting Setup** | Linear polarizing gel over LED faces + Circular Polarizer (CPL) filter rotated 90° on each camera lens | Highly glossy plates, laminated archival maps, varnish bindings, humid glass-platen reflections | Cuts exposure by `~1.5–2 stops` — compensate with slower `1/60 s` shutter on rigid cradle or double LED wattage rather than raising ISO above 200. |
| **Conservation Cold UV-Free Narrowband LED** | `< 10 µW/lm` UV radiation, `< 1500 lux` gentle intensity at page plane | Pre-1850 rare books, palm-leaf (`Tala`) manuscripts, watercolor miniatures, fading aniline inks | Keep heat output low; minimize continuous lamp dwell time when pausing between turns. |
| **Sources Never to Use** | Ambient overhead ceiling tubes, mixed tungsten+daylight windows, direct on-camera flash | **None** | Sunlight drifts cloud-by-cloud; mixed room lighting confuses color calibration cards; direct flash creates central hot-spot glare (`glare_hotspot`) and deep gutter shadows. |

### 8.3 Using OpenScribe Self-QA to Tune Cradle Lighting Before Every Shift
Before scanning a full shelf, shoot 1 test spread on plain printed text (Leaves 2–3) and let OpenScribe's corner **Edge Check** popup inspect it:
1. **`lamp_imbalance` ("Left brightness X vs Right Y")**: Move the dimmer lamp closer by 5–10 cm or match dimmer dials until Left and Right `mean_luma` sit within `10–15` units of each other (`140–185/255` ideal for natural off-white paper).
2. **`uneven_lighting` ("L/R Δ" or "T/B Δ")**: Pull lamps back slightly so inverse-square falloff flattens across top-to-bottom of the page.
3. **`glare_hotspot`**: Angle lamps slightly steeper or shallower away from the platen reflection angle until specular quadrant hotspots vanish.
4. **`overexposed` (`> 28%` white clipped)**: Stop aperture down 1/3–1 full stop, speed up shutter slightly (`1/125 s`), or dim both lamps evenly so paper fibers stay intact.

---

# Part IV — Role-Based Operations Manuals

---

## Chapter 9: Scribe Operator's Complete Field Guide

### 9.1 Shift Startup Sequence (3 Minutes)
1. **Sign In**: Open `http://127.0.0.1:8001` (or SOK OpenScribe desktop icon) and sign in with your operator username/password.
2. **Verify Header Dots**: Confirm all required camera indicators (**Left**, **Right**, **Insert**) and **Portal** (if connected) show green.
3. **One-Time Rig Calibration**: Look at the header calibration pill (**Book calibrated** / **Folio calibrated**). If calibrating at shift start or switching from Book to Folio mode:
   - Click **Calibrate**, shoot a test spread or Color Card, check **Left / Right / Insert rotation**, run **Optimize cameras** (checks focus/exposure/sharpness), and set physical scale (prefer **Standard Book Size** or **2-point Color Card 280 mm ruler pick**).

### 9.2 Capturing a Book — Step by Step
1. **Start Book (`N`)**: On the **Books** home screen, press `N` or click **New book**, enter the Archive Identifier (`rkas.1265...`) and tentative Title, choose Language / Page Progression (`lr`/`rl`) / Scanning Type, and click **Start capturing**.
2. **Spread 1 — Opening Guardrails (`Space`)**:
   - Place the physical **Color Card** cleanly on the **Left** cradle side and the closed/front **Cover** on the **Right**.
   - Press **`Space`** to shoot. OpenScribe automatically labels **Leaf 0 Left = `Color Card`** and **Leaf 1 Right = `Cover`**. Visual HSV QA immediately verifies the Color Card target is actually in Leaf 0!
3. **Body Captures (`Space`) & Mid-Book Controls**:
   - Turn pages and press **`Space`** to capture Left + Right spreads simultaneously.
   - Use **Auto-crop** (`On-the-fly`) & **Auto-deskew** toolbar buttons when aligned cradle borders make live trimming reliable — OpenScribe keeps untouched masters in `raw/` so cropping is completely safe and shows **`0% DPI loss · 360+ PPI`** live in the **Crop Activity** strip.
   - If you navigate back to an earlier spread in the filmstrip and press **`Space`**, OpenScribe asks you to choose:
     - **Recapture Spread in place** (replaces defective pages without shifting numbering)
     - **Insert new spread after Spread X** (automatically shifts subsequent pages `N -> N+2`)
     - **Append at end of book**
   - Press **`I`** to insert a standalone **Page**, **Spread**, or **Color Card** at start, after the current leaf, or at the end (or fire the Insert/Folio overhead camera for oversized maps/foldouts).
4. **Marking Title, Technical & Index Pages + Automated Metadata Extraction**:
   - When you capture the **Title page**, press **`3`** (or click the **`Title`** pill in the inspector).
   - When you capture the **Technical / Copyright verso page**, press **`4`** (or click **`Tech`**).
   - When you capture an **Index**, press **`5`** (or click **`Index`**).
   - OpenScribe automatically runs local Tesseract OCR on `Title` and `Technical` leaves and, if an ISBN is found, queries **Open Library** and **Google Books**. A corner toast prompts **`Review & confirm`** (or press **`M`** anytime, or click **`Pull ISBN`** on **Details**): verify OCR text, adjust any field or pick between catalog/OCR variants, and click **Confirm & Update Book** (book metadata never updates without staff approval).
5. **Fixing Mistakes Immediately (QA & Undo)**:
   - Watch the bottom-right **Edge Check Popup** and red **Attention** banners under frames for instant alerts (`blurry`, `overexposed`, `uneven_lighting`, `glare_hotspot`, `lamp_imbalance`, `skewed`, `missing_color_card`).
   - Click 1-click **`Retake Lx`**, **`Retake Spread`**, **`Deskew` (`W`)**, **`Crop` (`X`)**, **`Delete` (`Del` -> single page vs entire spread)**, or **`Ctrl/⌘+Z` (10-step Undo)** to revert any mistake cleanly.
6. **Finishing & Packaging (`⇧↵`)**:
   - Ensure the closing spread ends with **Cover** + **Color Card** (or finish after body + closing target and let **Finish capture** assert them).
   - Press **`Shift+Enter`** (**Finish capture**). Fix any blockers listed in the edge popup.
   - Click **Package** (**`Shift+Enter`**). If unconfirmed `Title` / `Technical` / ISBN updates exist, OpenScribe extracts & asks for final confirmation (**Confirm Metadata & Package** or **Skip & Package As-Is**), then builds `<id>_preimage.zip`, `_meta.xml`, `_checksums.json`, and optional Searchable PDF / OCR files.
   - Verify the deliverables on the **Output** tab (`scandata.json`, `meta.xml`, checksums, page table) and click **Send to Repub** (or confirm it staged cleanly in `scribe_books/<identifier>/` when offline).

### 9.3 Essential Keyboard Shortcuts

| Context | Key | Action | Context | Key | Action |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Books** | `N` / `/` | New book / Filter | **Capture/Pages** | `W` / `K` / `X` | Auto-deskew / Auto-crop / Crop box |
| **Book** | `Space` | Shoot spread or folio | **Capture/Pages** | `Z` / `F` | Cycle 10%–200% zoom / Full View |
| **Book** | `I` | Insert Page / Spread / Color Card | **Capture/Pages** | `L` / `S` | Toggle Laser edges / Show-hide preview |
| **Book** | `1`–`9` | Set type (`3` Title, `4` Tech, `5` Index, `6` Color Card) | **Book** | `Del` / `⇧Del` | Delete leaf (options) / Delete spread |
| **Book** | `R` / `V` | Retake / Rotate +90° | **Book** | `Ctrl/⌘+Z` | 10-step Book Undo |
| **Book** | `M` | Extract & confirm OCR + ISBN metadata | **Workflow** | `⇧Enter` / `O` | Finish, Package, Send / Reopen capture |

---

## Chapter 10: Shift Manager & Reading-Room Supervisor Playbook

### 10.1 Daily Pre-Shift Inspection (5 Minutes)
1. **Hardware Parity Check**: On **Station -> Cameras**, verify Left & Right use the same camera backend and locked manual settings (`Check parity` green, no `Auto WB`/`Auto ISO`).
2. **Physical Platen & Lamp Check**: Wipe glass V-platen clean of fingerprints/dust; confirm both lamps are symmetrical, flicker-free, and free of specular hotspots on a test capture.
3. **Storage Headroom**: On **Station -> Diagnostics**, inspect disk free space (reserve at least **2 GB per 100-page RAW+JP2+PDF volume**).

### 10.2 Supervising Offline Centers & Local Archives
- If a scanning center has intermittent or no internet, configure **`Local archive folder`** (`scribe_books`, default `<data_dir>/scribe_books`) and leave **`Repub URL`** blank (or rely on automatic fallback when Repub is unreachable).
- When staff click **Send to Repub**, OpenScribe creates `<data_dir>/scribe_books/<identifier>/` containing:
  - `_preimage.zip`, `_meta.xml`, `_checksums.json`, plus any generated `<id>.pdf`, `_hocr.html.gz`, `_djvu.txt`, AND a copy of `raw/` untouched master JPEGs.
- Supervisors can batch-transfer `scribe_books/` on encrypted external SSDs to an online workstation for ingest.

### 10.3 Handling Difficult Books & Correction Round-Trips
- **Tightly bound / fragile spine < 90° opening**: Switch the book's **Scanning type** to **`Folio alone (1 camera)`** in Book Details and shoot recto/verso gently one side at a time without cracking the spine.
- **Unconfirmed OCR vs Rare Script**: If a regional-language or handwritten manuscript doesn't OCR cleanly with `eng`, install the matching Tesseract pack (`tesseract-ocr-kan`, etc.), set **`OCR Language`** on **Station -> Packaging** (e.g., `eng+kan`), or pull external ISBN data from **Open Library** directly in **Details**.
- **Repub `under_correction` Returns**: Click **Check Repub (`C`)** -> flagged leaves highlight in red in the filmstrip and under **Pages -> Attention / Flagged** with Repub's exact operator notes -> retake only those leaves -> click **Submit corrections (`⇧↵`)**.

---

## Chapter 11: System Administrator & Maintenance Manual

### 11.1 Station Governance & Portal Synchronization
- **Connecting & Central Locks**: Enrolling into `OpenScribe-Portal` makes `CENTRAL_KEYS` (`scanner`, `scanning_center`, `jp2_ratio`, `jp2_workers`, `background_jp2`, `auto_assert_first`, `auto_assert_last`, `book_defaults`, `session_hours`, `repub_url`, `repub_token`) centrally managed and read-only on individual stations.
- **Collection Policy Rules**: Ensure `"printdisabled"` collections automatically carry `<access-restricted-item>true</access-restricted-item>` in `_meta.xml`, and `"never_index"` collections emit `<noindex>true</noindex>`.
- **Diagnostics Telemetry**: Stations push camera health, parity errors, disk usage, and the latest `StationLogBuffer` warning/error ring buffer to Portal on every 30 s sync, allowing central admins to diagnose USB claim issues or mismatched apertures remotely.

### 11.2 Backup, Maintenance & Storage Hygiene

| Cadence | Maintenance Task | Exact Target / Command |
| :--- | :--- | :--- |
| **Daily / Shift End** | Sync / back up SQLite DB & `station.json` | Copy `data/station.db` (while idle or via `sqlite3 data/station.db ".backup ..."`), `data/station.json`, `data/collection_sets.json` |
| **Weekly** | Verify optical calibration & camera firmware battery/coupler health | Confirm `rotation`, `sensor_width_mm`, `focal_length_mm`, `working_distance_mm` match physical rig marks; inspect cable strain relief |
| **Post-Ingest Cleanup** | Reclaim space after upstream archive checksum confirmation | Per-book `.undo/` (`items/<id>/.undo/`), `jp2/`, and `retakes/` can be pruned cleanly **only after** Repub / IA ingest verification; **retain `raw/` and `_checksums.json` according to institutional master retention policy** |
| **Account Recovery** | Emergency admin creation or forgotten password recovery | Stop or SSH into station host and run:<br>`python -m openscribe add-admin USERNAME`<br>`python -m openscribe reset-password USERNAME` |

### 11.3 Production HTTPS Reverse Proxy Note
Because OpenScribe serves workstation HTTP cleanly on LAN or `127.0.0.1`, any multi-machine deployment over untrusted LANs should run behind **Nginx** or **Caddy** TLS termination (or set `OPENSCRIBE_SSL_CERT` / `OPENSCRIBE_SSL_KEY` directly on Uvicorn) so agent passwords and session cookies stay encrypted in transit.

---

# Appendices

---

## Appendix A: Station REST API Summary

All endpoints except `/api/auth/*`, `/camera`, `/guide`, `/handbook`, `/assets/*`, and `/manifest.webmanifest` require an authenticated session cookie; mutating requests require header `X-OpenScribe: 1`.

| Area | Endpoint | Purpose |
| :--- | :--- | :--- |
| **Auth & Portal** | `POST /api/auth/setup`, `login`, `logout`, `password`, `enroll` | Station bootstrap, shift sign-in, portal enrollment |
| **Station & Hardware** | `GET /api/config`, `PATCH /api/station`, `POST /api/station/calibrate` | Config retrieval, station settings, Book/Folio rig baseline save |
| **Camera Diagnostics** | `GET /api/station/cameras/detect`, `POST /api/station/release-usb`, `test`, `config`, `config/set`, `check-parity`, `sync-config`, `optimize` | USB discovery, macOS `ptpcamerad` release, live widget pull/write, parity & archival optimize |
| **Books & Capture** | `POST /api/items`, `PATCH /api/items/{id}`, `shoot`, `shoot-insert`, `insert`, `undo` | Create/edit book, capture spread/folio/custom insert, 10-step undo |
| **Metadata & OCR** | `POST /api/items/{id}/extract-metadata`, `confirm-metadata`, `ocr-pdf` | Run Title/Technical OCR + ISBN lookup, staff confirm/dismiss, generate searchable PDF & IA OCR |
| **Leaves & Image QA** | `PATCH /api/items/{id}/leaves/{leaf}`, `retake`, `retake-spread`, `process`, `DELETE .../leaves/{leaf}`, `leaves/delete`, `qa-notes` | Retype (`1–9`), rotate, retake single/spread, crop/deskew/skew/dewarp/reset, delete, QA notes |
| **Scale & Size** | `POST /api/items/{id}/calibrate-scale`, `detect-size` | Book size / Color Card / EXIF / manual 2-point scale calibration |
| **Package & Handoff** | `POST /api/items/{id}/finish`, `reopen`, `package`, `push`, `retry-push`, `repub-status`, `submit-corrections`, `GET .../output` | QC gate, JP2+scandata+meta ZIP build, live output inspection/download, Repub sync |

---

## Appendix B: Quick-Reference Troubleshooting Matrix

| Symptom | Likely Cause | Immediate Fix |
| :--- | :--- | :--- |
| **`Error (-53: Could not claim the USB device)`** | `ptpcamerad` / `mscamerad-xpc` or Image Capture holding camera | Click **Release USB lock** in Diagnostics -> retry `Test shot` |
| **`No Color Card detected` on Leaf 0** | Captured blank wall, felt, or book text on Left side at book start | Place physical 24-patch ColorChecker cleanly on **Left**, retake Leaf 0 (`R`) |
| **Crop seems to shrink megapixels** | Outer dark border margins trimmed 1:1 (`0%` pixel downsampling) | Inspect **Crop Activity** strip & **Pages -> Resolution & Quality** (`page PPI >= target PPI`) or **Compare Raw** |
| **Horizontal banding bands across captures** | Fluorescent / cheap PWM LED light flickering at fast shutter (`1/100 s+`) | Switch to constant-current CRI 95+ LEDs, or set shutter slightly slower (`1/50 s`) on rigid tripod |
| **OCR missed ISBN or author** | Skewed Title/Technical page, glare, or small non-English script | Click **Deskew** (`W`) first, re-run **Extract OCR & ISBN**, or type ISBN directly in **Review & Confirm** -> **Pull Open Library & Google Books** |
| **Portal badge shows `offline`** | Campus internet or Portal host temporarily unreachable | Keep scanning normally! Station caches logins & stages packages in `scribe_books/`; it auto-syncs once Portal returns |
| **Book details grayed out** | Book is already packaged (`packaging_completed`) | Click **Reopen (`O`)** to unlock edits and rebuild package afterwards |
