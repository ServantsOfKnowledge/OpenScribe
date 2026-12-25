![Servants of Knowledge](../openscribe/static/assets/sok-logo.png)

# The SOK OpenScribe Handbook

### *Archival Book & Manuscript Digitization — Architecture & System Guide, Archival Standards & Best Practices, Installation, Camera Optics, Light Sources & Fleet Operations*

**Publisher & Developed By:** [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in)  
**Architecture & Author:** Omshivaprakash

---

## Technical Page, Edition & Licensing

| Attribute | Details |
| :--- | :--- |
| **Title** | *The SOK OpenScribe Handbook* — Archival Book & Manuscript Digitization Operations Manual |
| **Software Edition** | OpenScribe Station `v0.3.0 · Nalanda` · OpenScribe-Portal `v0.3.0 · Nalanda` |
| **Publication Date** | December 2026 |
| **Print & Digital Formats** | 5.5 × 8.5 in (139.7 × 215.9 mm) Digest Handbook (PDF); Reflowable EPUB 3 (MathML, TOC depth 2); Station Web Edition (`/handbook`) |
| **Publisher & Developed By** | [Servants of Knowledge](https://servantsofknowledge.in) (`servantsofknowledge.in`) |
| **Architecture & Author** | Omshivaprakash (Lead Architect & Maintainer) |
| **Source Repositories** | `github.com/ServantsOfKnowledge/OpenScribe` · `github.com/ServantsOfKnowledge/OpenScribe-Portal` |
| **Automated Verification** | 165 passing automated tests (136 OpenScribe Station + 29 OpenScribe-Portal) |
| **Target Audience** | Scribe Operators, Reading-Room Supervisors, Shift Managers, Hardware Engineers, and System Administrators |

### Intellectual Property & Licensing

- **Handbook & Documentation License — CC BY-SA 4.0:**  
  Copyright © 2026 Servants of Knowledge (`servantsofknowledge.in`).  
  This handbook and its diagrams are licensed under the **Creative Commons Attribution-ShareAlike 4.0 International License (CC BY-SA 4.0)** (`https://creativecommons.org/licenses/by-sa/4.0/`). You are free to copy, redistribute, translate, print, and adapt this manual for any purpose (including institutional training and commercial support), provided appropriate attribution is given to **Servants of Knowledge** and **Omshivaprakash**, changes are indicated, and derivative manuals are distributed under the same license.
- **Software Source Code License — MIT License:**  
  Copyright © 2026 ServantsOfKnowledge (`OpenScribe` & `OpenScribe-Portal` `LICENSE`).  
  All source code in the OpenScribe repositories is free and open-source software licensed under the **MIT License** (`https://opensource.org/license/mit`), permitting unrestricted use, modification, distribution, and institutional deployment with copyright notice preservation.
- **Archival Distribution Notice:**  
  Authorized for open institutional hosting and preservation ingestion (e.g., Internet Archive `licenseurl`: `https://creativecommons.org/licenses/by-sa/4.0/`).

---

## Table of Contents

- **Technical Page, Edition & Licensing**
- **Preface — Why OpenScribe Exists**
- **Part I — Foundations, Archival Standards & System Architecture**
  - Chapter 1: System Philosophy & Dual-Service Design
  - Chapter 2: Archival Standards & Best Practices (FADGI, Metamorfoze & Internet Archive)
  - Chapter 3: Standards, Protocols & Technology Stack
  - Chapter 4: Architecture & System Guide (Modules, Lifecycle, Data Layout & Security)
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
- **Index**

---

# Preface — Why OpenScribe Exists

Physical books, periodicals, palm-leaf manuscripts, rare pamphlets, and vernacular holdings sit on institutional shelves far faster than centralized labs can safely transport or ingest them. Traditional proprietary digitization suites create four recurring bottlenecks for cultural-heritage centers:

1. **Hardware Lock-In**: Tight binding to single-vendor USB cameras blocks libraries from pairing modern mirrorless bodies, existing DSLRs, overhead folio stands, UVC capture devices, or mobile phones.
2. **Silent Quality Failures**: Blur, blown paper highlights, asymmetric cradle lamps, skewed placement, or missing Color Cards often go undetected until weeks later when a downstream ingest queue rejects a batch.
3. **Destructive Editing**: Overwriting raw camera JPEGs during border cropping or straightening destroys recovery options if an automated trim clips marginalia or colophons.
4. **Network Fragility**: Requiring constant upstream cloud connectivity halts physical scanning crews whenever campus Wi-Fi, VPNs, or upstream archive servers drop.

**SOK OpenScribe** eliminates all four failure modes. It pairs an **offline-resilient local capture workstation** (`OpenScribe`) with a **lightweight central fleet portal** (`OpenScribe-Portal` at [servantsofknowledge.in](https://servantsofknowledge.in)), enforces automated archival Self-QA on every shutter release, preserves untouched raw camera masters beside 1:1 cropped working frames, extracts bibliographic metadata directly from scanned Title and Technical pages, and stages complete archival bundles locally in `scribe_books/` whenever Repub is offline.

---

# Part I — Foundations, Archival Standards & System Architecture

---

## Chapter 1: System Philosophy & Dual-Service Design

OpenScribe separates **high-bandwidth pixel I/O** from **lightweight fleet governance** across three coordinated tiers:

| Layer | Software | Responsibility | Bandwidth / Connectivity |
| :--- | :--- | :--- | :--- |
| **Capture Station** | `openscribe` (`http://127.0.0.1:8001` / `https://...:8443`) | Drives cameras, captures raw JPEGs, runs Self-QA, performs 1:1 crop & deskew, encodes JP2s, runs optional Tesseract OCR/PDF & ISBN lookup, maintains 10-step `.undo/`, packages deliverables, and pushes to Repub or `scribe_books/` | High local USB/disk bandwidth; operates **100% offline** |
| **Central Fleet Portal** | `openscribe-portal` (`https://portal.servantsofknowledge.in` / `:8100`) | Manages scanning centers, station enrollments, collection sets, central settings locks (`CENTRAL_KEYS`), operator accounts, hardware diagnostics telemetry, and cross-station book tracking | Lightweight JSON heartbeat every **30 seconds**; never touches raw image pixels |
| **Downstream Archive** | `Repub` / Internet Archive or `scribe_books/` local folder | Receives `<id>_preimage.zip`, `_meta.xml`, `_checksums.json`, and optional PDF/OCR derivatives; initiates correction round-trips (`under_correction`) | Online async submission or offline external-drive handoff |

### 1.2 Market Comparison & Institutional Positioning

| Solution | Strengths | Where OpenScribe Differs / Complements |
| :--- | :--- | :--- |
| **Atiz BookDrive Capture** (~$2.4k–$3.4k or annual subscription, Windows) | Mature Canon/Sony dual-DSLR V-cradle capture with hardware switch trigger | **OpenScribe** is free/open-source, Linux/macOS native, supports USB/PTP-IP/phone cameras, runs automated Self-QA/alignment/pagination checks, and includes fleet governance via OpenScribe-Portal. |
| **IA Scribe / Scribe3** | Industrial capture wired directly into Internet Archive | **OpenScribe** runs standalone offline (`scribe_books/`), includes on-station Searchable PDF + IA OCR + ISBN lookup + inbuilt Scribe Guide (`#/guide`), and manages centers independently. |
| **DIY Rig + ScanTailor** | Strong post-capture mesh spine dewarping, bleed-through cleanup & bitonal whitening | **OpenScribe** prevents blur/glare/missing-page errors live *during* capture with 1:1 raw+cropped masters; ScanTailor remains useful post-export on platenless curved pages. |
| **Zeutschel OmniScan / i2S LIMB / Treventus ScanGate** | Turnkey hardware integration, factory FADGI/ISO-19264 ICC target grading, automated finger masking, robotic turning (`ScanRobot`) | Enterprise suites require proprietary scanner hardware and high capex; **OpenScribe** delivers zero-lock-in archival QA, metrology, and preimage packaging on commodity cameras. |

*(Full feature matrix available in [Market Comparison Study](market_comparison.md) and `/guide#compare`.)*

---

## Chapter 2: Archival Standards & Best Practices

Preservation digitization creates a **surrogate faithful enough to outlive both deteriorating paper and software obsolescence**. OpenScribe embeds measurable rules aligned with three international specifications: **FADGI** (Federal Agencies Digital Guidelines Initiative — Still Image Working Group), **Metamorfoze**, and the **Internet Archive Scribe / Repub Specification**.

### 2.1 Archival Framework Comparison

| Standard Body | Bound Volume Scope | What OpenScribe Directly Enforces |
| :--- | :--- | :--- |
| **FADGI (2–4 Star)** | Cultural-heritage spatial resolution (`>= 300–400 PPI`), tone/color fidelity, uniform cradle illumination (`< 10–15%` falloff), zero clipping | Default **360 PPI** baseline; optical/target metrology; 24-patch ColorChecker verification; automated quadrant light uniformity & specular glare QA |
| **Metamorfoze** | Complete tonal scale targets, uncompressed or lossless-to-object master integrity, geometric straightness (`<= 1–2°`), complete provenance metadata | Untouched `raw/` master retention alongside 1:1 crop (`0%` downsampling); Color Card target at opening & close; `<id>_checksums.json` fixity manifests; `status_history.log` |
| **Internet Archive / Repub** | Scribe naming (`0000.jp2..NNNN.jp2` unrotated inside `_preimage.zip`), `scandata.json`, Dublin Core `_meta.xml`, Left=Color Card / Right=Cover book framing, optional `hOCR` / `djvu.txt` / Searchable PDF | Exact Scribe package structure, 8-bit sRGB JP2 (`jp2_ratio = 30.0`), standard bibliographic dimensions, local single-pass `.pdf` + `_hocr.html.gz` + `_djvu.txt`, Repub `/submit/` & `under_correction` round-trips |

### 2.2 OpenScribe Automated QA Thresholds & Requirements

| Standard Pillar | Requirement | OpenScribe Mechanism & Exact Threshold |
| :--- | :--- | :--- |
| **1. Spatial Resolution** | **300–400+ PPI** true object-plane resolution without software upsampling | `book_defaults.ppi = 360`. **`crop_image()` slices NumPy arrays strictly 1:1 (0% DPI loss)**. Live calibration computes true PPI from lens optics, 280 mm Color Card, or known physical book size. |
| **2. Opening & Closing Reference** | Physical color target shot under identical cradle lighting at start and close | `auto_assert_first` forces **Leaf 0 Left = `Color Card`** & **Leaf 1 Right = `Cover`** (`auto_assert_last` closes with Cover + Color Card). HSV checker (`sat >= 75`, `val in 65..245`, `>= 4` hue bins) blocks mis-typed targets. |
| **3. Exposure & Dynamic Range** | Paper texture retained in highlights; blacks not crushed | `_evaluate_leaf_qa()` warns on **`underexposed`** (`mean_luma < 45`), **`overexposed`** (`> 28%` pixels `>= 250`), and **`blank_frame`** (`std_luma < 8.0`). |
| **4. Lighting Falloff & Glare** | Balanced edge-to-edge lighting; no glass glare hotspots | Checks central 70% page quadrants: **`uneven_lighting`** (`L/R Δ >= 34` or `T/B Δ >= 38`), **`lamp_imbalance`** across spread (`Δ >= 40`), **`glare_hotspot`** (`>= 12%` quadrant `>= 252`). |
| **5. Focus & Geometry** | Sharp letter serifs and flat/straight text baselines | OpenCV Laplacian variance vs `blur_threshold` (default **`60.0`**); **`skewed`** warns at `|angle| > 2.0°` with 1-click Auto-Deskew (`minAreaRect`) and optional `page_dewarp`. |
| **6. Physical Metrology** | True metric/imperial dimensions documented alongside PPI | Dual `cm/mm` + `in` canvas scales (`0` at top-left) and 17 standard bibliographic presets (`Half-Letter 5.5×8.5 in`, `A5`, `6×9 Octavo`, `A4`, `Folio`) written into `scandata.json` & `_meta.xml`. |
| **7. Open Containers & Fixity** | Open preservation files & end-to-end cryptographic digests | Untouched `raw/` JPEGs + JPEG 2000 Part 1 (`_preimage.zip`) + Dublin Core `_meta.xml` + MD5/SHA1/SHA256/CRC32 `_checksums.json` + optional `.pdf`, `_hocr.html[.gz]`, `_djvu.txt`. |

### 2.3 Optical PPI Formula Used by OpenScribe

During scale calibration (`calibrate_scale`), OpenScribe calculates true object-plane resolution from sensor width $S_{\text{mm}}$, lens focal length $f_{\text{mm}}$, working distance $D_{\text{mm}}$, and upright long-edge pixel count $W_{\text{px}}$:

$$\text{FOV}_{\text{long}} = S_{\text{mm}} \times \frac{D_{\text{mm}} - f_{\text{mm}}}{f_{\text{mm}}}, \qquad \text{PPI} = \frac{25.4 \times W_{\text{px}}}{\text{FOV}_{\text{long}}}$$

![Output Deliverables Package](../openscribe/static/assets/handbook/06-output-package.png)
*Figure 1: Live Output screen displaying `<id>_preimage.zip`, Dublin Core `<id>_meta.xml`, `scandata.json`, cryptographic checksums, structural Title/Technical/Index mapping, and raw master counts.*

### 2.4 Archival Best Practices Checklist for Scanning Centers
1. **Frame Tightly Before Shooting (Fill 80–90% of Sensor)**: Cropping never lowers PPI, because OpenScribe slices 1:1. However, shooting a pocket book from 1.2 meters wastes 60% of your sensor pixels on dark cradle felt — move cameras closer or mount a longer `50–85 mm` lens so the page itself exceeds `300–360 PPI`.
2. **Never Leave Camera Settings on `Auto`**: Lock manual ISO (`100–200`), aperture (`~f/8`), shutter (`~1/100 s`), Daylight/Manual White Balance, and `AF-S`/Manual Focus across both cameras before touching Leaf 0.
3. **Reshoot Color Cards Whenever Cradle Distance or Lamps Change**: Leaf 0's Color Card is only valid for volumes captured under that exact illumination and geometry.
4. **Use Folio (1-Cam) Mode for Fragile Spines & Tight Gutters**: Never force an 18th-century tight sewn binding onto a 180° flat platen or crisp V-cradle glass if hinges creak. Switch Book Details to **Folio alone (1 camera)** and cradle the open book gently on foam wedges.
5. **Confirm Structural Pages & Metadata Provenance**: Always tag **Title (`3`)**, **Technical (`4`)**, and **Index (`5`)** during capture so OpenScribe OCR + Open Library/Google Books lookup stage clean Dublin Core fields for operator confirmation rather than relying on hurried typos.
6. **Verify Dual-Master Continuity**: Retain `raw/` and `_checksums.json` until downstream Repub / Internet Archive verification completes; never manually delete files inside `items/<id>/capture/`.

---

## Chapter 3: Standards, Protocols & Technology Stack

### 3.1 Software & Image Processing Stack
- **Backend Web & API**: Python 3.12+ / 3.14, **FastAPI**, **Uvicorn**, **Pydantic v2**, **SQLite3** (per-station `station.db` with serialized locking & automatic migrations `ITEM_MIGRATIONS`, `LEAF_MIGRATIONS`, `OPERATOR_MIGRATIONS`, `EVENT_MIGRATIONS`).
- **Frontend UI / PWA**: Zero-bundler single-file vanilla HTML5/CSS3/JS PWA (`openscribe/static/index.html`, `manifest.webmanifest`, `sw.js`) with local self-hosted `InterVariable.woff2` font (works with zero external CDNs).
- **Imaging & Vision**: **Pillow** (JPEG/JPEG 2000 Part 1 encoding, EXIF inspection, thumbnails), **OpenCV (`opencv-python-headless`)** + **NumPy** (Laplacian blur, HSV Color Card & laser detection, contour border detection, `minAreaRect` skew estimation, affine deskew, 1:1 crop), optional **`page_dewarp`** (page curl flattening).
- **OCR & PDF Generation**: **Tesseract OCR CLI** + **PyMuPDF (`pymupdf`)** producing single-pass searchable `<id>.pdf`, IA `<id>_hocr.html` / `.gz` (hOCR 1.2 XHTML), and form-feed delimited `<id>_djvu.txt`.

### 3.2 Hardware, Catalog & Packaging Protocols
- **Camera Drivers**: `libgphoto2` / `gphoto2` CLI over USB PTP, PTP/IP (`ptpip:`), UVC/V4L2/AVFoundation video capture, HTTP JPEG snapshot pull, and LAN HTTPS WebRTC/MediaDevices (`mobile` via `/camera`).
- **Catalog & Identifiers**: Checksum-validated **ISBN-10** (Modulus 11), **ISBN-13** (Modulus 10), and **ISSN**; **Open Library Books API** and **Google Books Volumes API**; 3-letter ISO 639-2 style language codes (`Eng`, `Kan`, `Hin`, `Tam`, `Tel`, `Mal`, `Mar`, `San`, `Ben`, `Fre`, `Ger`).
- **Packaging**: Internet Archive `scandata.json`, Dublin Core `_meta.xml`, Repub `/submit/` zip ingest (`identifier.txt`, `metadata.xml`, `_preimage.zip`, `_corrections.zip`), MD5/SHA1/SHA256/CRC32 manifests.

---

## Chapter 4: Architecture & System Guide

### 4.1 End-to-End Architecture

```text
+--------------------------+        +---------------------------------------------------+        +-----------------------------+
|     Capture Hardware     |        |       OpenScribe Station (:8001 / :8443)          |        |  Central & Downstream       |
|                          |        |                                                   |        |                             |
|  Left Cam   (gphoto2/PTP)|------->|  CameraRig & macOS USB Claim Recovery             |        |  OpenScribe-Portal (:8100)  |
|  Right Cam  (gphoto2/PTP)|------->|  On-the-Fly 1:1 Crop, Deskew & Self-QA Engine     |<------>|  - Centers, Agents, Policies|
|  Insert Cam (v4l2/Mobile)|------->|  OCR/ISBN Extractor + Confirmation Staging        |  30s   |  - Live Camera Diagnostics  |
|  Laser Guide Hook        |<-------|  ThreadPools: JP2 Encoder & Tesseract OCR         |        |  - Cross-Station Ledger     |
+--------------------------+        |  SQLite station.db + 10-Step .undo/ Snapshots     |        +-----------------------------+
                                    |  Packager -> ZIP, meta.xml, scandata, PDF/OCR     |------->|  Repub Server /submit/      |
                                    +---------------------------------------------------+   or   |  Offline: scribe_books/<id>/|
                                                                                          fallback+-----------------------------+
```

### 4.2 Core Repository Modules

| Component | Module | Architecture & Responsibility |
| :--- | :--- | :--- |
| **CLI, App & Launchers** | `openscribe/__main__.py` | HTTP/HTTPS Uvicorn startup, Chromium/WebView `app` window, desktop launcher & tray applet (`install-desktop --tray --autostart --user <user>`), CLI `update [--check]`, `migrate-uuid-dirs`, `add-admin` / `reset-password` |
| **Station Web & API** | `openscribe/app.py` | FastAPI routes, cookie auth, `X-OpenScribe: 1` CSRF middleware, mobile pairing, mid-book insert/recapture, undo, OCR/PDF & metadata extraction, `/api/mantapa/*`, `/api/station/updates*`, `/guide` & `/handbook` |
| **Workflow Engine** | `openscribe/service.py` | Book lifecycle state machine (permanent `items/<uuid>/` workspaces), Book/Folio calibration, 0-based page count (Cover = 0), Prep → Spread 1 Laser Lock (plus shift-tolerant zero-retake adjust) → single-decode 24 MP CV pipeline + lazy magnifier/raw previews + cached live-shell status + `/progress` polling, scan duration/pace tracking, `reopen` for `local_queued` books, finish-time Mantapa sync |
| **Image Processing** | `openscribe/processor.py` | Lossless 1:1 pixel slicing (`crop_image`), grayscale contour & dark-edge border detection, `minAreaRect` skew measurement, affine deskew, optional `page_dewarp` |
| **Metadata & ISBN** | `openscribe/metadata_extract.py` | Runs/reuses Tesseract OCR on `Title` and `Technical` pages, parses bibliographic fields & checksum-verified ISBNs, pulls Open Library & Google Books, builds staff confirmation proposals |
| **On-Station OCR & PDF** | `openscribe/ocr_pdf.py` | Single-pass per-leaf Tesseract (`pdf`, `hocr`, `txt`) + PyMuPDF multi-page PDF merger (excludes Color Cards from PDF, stamps transparent identifier QR on Spread 2 Page 1) |
| **Camera Drivers** | `openscribe/cameras/__init__.py` | Unified `CameraRig` coordinating pre-warmed persistent `gphoto2 --shell` sessions (`_GphotoShellSession`) with idle PTP keep-alive, macOS `ptpcamerad` USB claim recovery, `ptp`, `v4l2`, `http`, HTTPS `mobile`, and `simulated` drivers |
| **Auto-Updater & Fleet Sync** | `openscribe/updater.py`, `scripts/update-station.sh` | Build SHA tracking, git fast-forward pulls, safe host Docker rebuild triggers (`update-request.json` + `--install-cron`), and Portal-driven `auto_update` / `self_update` |
| **Packager & Fixity** | `openscribe/packager.py` | Archival JPEG 2000 Part 1 encoding (`opj_compress` CLI fast path + Pillow fallback), `scandata.json` (calibrated PPI & bibliographic dimensions), Dublin Core `*_meta.xml`, `*_preimage.zip`, parallel `ThreadPoolExecutor` MD5/SHA1/SHA256/CRC32 digests |
| **Repub & Outbox** | `openscribe/repub.py` | `RepubApiClient` submission/polling, `under_correction` retake ZIP upload, and `OutboxClient` / `scribe_books/` offline staging |
| **Diagnostics & Parity** | `openscribe/diagnostics.py` | Multi-bus camera discovery, live widget pull/write, automated archival optimization (ISO/f/8/WB/shutter/JPEG), cross-camera parity check & sync, log ring buffer |
| **Portal & Mantapa Sync** | `openscribe/portal_link.py`, `openscribe/mantapa_link.py` | `PortalLink`: 30 s delta sync + instant `item_uuid` rename/delete sync; `MantapaLink`: direct `mantapa.servantsofknowledge.in` staff auth (IST attendance + station bind), automatic finish-time sync for new works, and pre-sync earlier-books check |
| **Persistence & Config** | `openscribe/store.py`, `config.py` | Serialized SQLite store (contiguous 0..N−1 renumber, mid-book shift, atomic snapshot restore) and layered `station.json` / `openscribe.json` configuration |
| **Station UI / PWA** | `openscribe/static/index.html`, `camera.html`, `sw.js` | Single-screen workstation + Service Worker offline cache, floating edge QA stack, `Insert...`/`Confirm Metadata`/`Calibrate` dialogs, dual `cm`/`in` canvas rulers, 10–200% lens |
| **Central Fleet Portal** | `OpenScribe-Portal/portal/*` | [servantsofknowledge.in](https://servantsofknowledge.in) central portal server managing scanning centers, enrollment, agents, policy locks, remote hardware diagnostics, and fleet ledger |

### 4.3 Book Lifecycle State Machine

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

### 4.4 Per-Book Disk Layout (`<data_dir>/`)

```text
<data_dir>/
├── station.json & openscribe.json   # Local station settings & bootstrap seed
├── station.db                       # SQLite ledger (items, leaves, operators, sessions, status_history)
├── portal.json / portal_config.json / mantapa.json / collection_sets.json
├── camera_token & ssl/              # Mobile /camera pairing secret + self-signed SAN cert/key
├── scribe_books/<identifier>/       # Complete offline/local deliverables + raw/ master mirror
├── outbox/<identifier>/             # Local Repub staging folder when repub_url is blank
└── items/<uuid>/                    # Permanent UUID workspace (unchanged on identifier rename)
    ├── raw/       0000.jpg ...      # Untouched camera masters (preserved permanently)
    ├── originals/ 0000.jpg ...      # Pre-crop/skew reset copy (for "Restore Raw")
    ├── capture/   0000.jpg ...      # Active working images used for preview, OCR & JP2
    ├── thumbs/    0000.jpg          # 900px preview & small/ 240px thumbnails
    ├── retakes/   0003_r1.jpg       # Overwritten captures retained for audit
    ├── .undo/     <ts>_<seq>/       # Bounded 10-step hardlinked snapshots (meta.json + jpgs)
    ├── jp2/       0000.jp2 ...      # Background-encoded JPEG 2000 cache
    ├── ocr/       0000.{pdf,hocr,txt} # Cached per-leaf Tesseract outputs
    ├── status_history.log           # Scribe epoch,event audit trail
    └── package/
        ├── <id>_preimage.zip        # 0000.jp2..NNNN.jp2 (unrotated) + scandata.json
        ├── <id>_meta.xml            # Archival Dublin Core & physical size metadata
        ├── <id>_checksums.json      # MD5, SHA1, CRC32, SHA256 digests
        └── [optional] <id>.pdf, <id>_hocr.html[.gz], <id>_djvu.txt
```

### 4.5 Security Architecture
- **Credentials**: Per-user salted **PBKDF2-SHA256** password hashes; plaintexts and bearer tokens are never stored unhashed.
- **Sessions & CSRF**: `HttpOnly; SameSite=Strict` SHA-256 session cookies (`session_hours = 12 h`) paired with mandatory `X-OpenScribe: 1` header on all state-changing `/api/*` calls.
- **Brute-Force Guard & Roles**: 5 failed logins within 5 minutes trigger a 1-minute lockout; strict `agent` vs `admin` privilege boundary.

---

# Part II — Installation, Deployment & Initial Setup

---

## Chapter 5: Station & Portal Installation Guide

### 5.1 System & OS Prerequisites

| Platform | Required System Packages | Purpose |
| :--- | :--- | :--- |
| **Linux (Ubuntu / Debian)** | `sudo apt update && sudo apt install -y python3 python3-venv python3-pip gphoto2 libgphoto2-dev tesseract-ocr tesseract-ocr-kan tesseract-ocr-hin openssl` | Station runtime, DSLR USB control, multi-script OCR, LAN SSL certs |
| **macOS (Apple Silicon / Intel)** | `brew install python gphoto2 tesseract tesseract-lang openssl` | Station runtime, USB DSLR control, 100+ OCR scripts, LAN SSL certs |
| **Python Packages** | `pip install -r requirements.txt opencv-python-headless numpy pymupdf` | Web server, JP2 conversion, Self-QA vision, Searchable PDF |

### 5.2 Installing & Launching OpenScribe Station
```bash
git clone https://github.com/ServantsOfKnowledge/OpenScribe.git
cd OpenScribe
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt opencv-python-headless numpy pymupdf

# Run HTTP + HTTPS (for mobile phone cameras) + standalone Desktop Window:
OPENSCRIBE_HOST=0.0.0.0 OPENSCRIBE_PORT=8001 OPENSCRIBE_HTTPS_PORT=8443 python -m openscribe app

# Install one-click OS application launcher + system tray applet (macOS .app / Linux .desktop):
python -m openscribe install-desktop --tray --autostart --url https://127.0.0.1:8443

# Enable Docker host auto-updater watcher & trigger manual checks:
./scripts/update-station.sh --install-cron
./scripts/update-station.sh --check
```

![First Run Station Setup](../openscribe/static/assets/handbook/01-first-run-setup.png)
*Figure 2: First-start screen offering either one-code Central Portal enrollment (`portal.servantsofknowledge.in`) or standalone single-station admin bootstrap.*

### 5.3 Containerized Deployment (Docker & One-Command Installers)
- **Central Portal on Main Server (Domain + Automatic HTTPS via Caddy)**:
  ```bash
  git clone https://github.com/ServantsOfKnowledge/OpenScribe-Portal.git
  cd OpenScribe-Portal
  ./scripts/install-portal.sh --domain portal.servantsofknowledge.in
  ```
  Prompts for or takes `--domain`, installs Docker if missing, puts **Caddy** in front of the single-worker Portal container for automatic Let's Encrypt TLS on `:443`, mounts `./portal-data` persistently, and exposes `docker compose exec portal python -m portal reset-password <username>` for admin recovery.
- **Capture Station at the Cradle (Ubuntu Dependency Check + `/etc/hosts` + Docker / Native)**:
  ```bash
  git clone https://github.com/ServantsOfKnowledge/OpenScribe.git
  cd OpenScribe
  ./scripts/install-station.sh --station-name ttscribe01.local --portal https://portal.servantsofknowledge.in --code ABCD-EFGH-JKLM
  ```
  Detects Ubuntu `apt` dependencies (`gphoto2`, `libgphoto2-dev`, `tesseract-ocr`, `usbutils`, `v4l-utils`, `libgl1`, `openssl`) and installs missing packages, adds an idempotent `127.0.0.1 <station-name>` entry to `/etc/hosts` for easy browser access (`http://ttscribe01.local:8001`), mounts `./data` and `./scribe_books`, exposes `:8001` (HTTP UI) + `:8443` (LAN HTTPS), masks host `gvfs-gphoto2` conflicts, and auto-enables `/dev/bus/usb` via `docker-compose.usb.yml`. Inspect live status of all underlying tools, services, and synced fleet tool versions anytime on **Station → System info** (`#/station/system`) and Portal **System & Settings** (`#/system`).

- **Convert Existing Docker Station to Native + `systemd` (Ubuntu/Debian)**:
  ```bash
  sudo ./scripts/install-station.sh --to-native --user scribe
  ```
  Preserves your existing `.env`, `./data`, `./scribe_books`, agents, and Portal enrollment, stops Docker Compose safely, fixes host ownership on `./data` & `./scribe_books`, installs `udev` USB power-on rules + `libopenjp2-tools`, configures `gvfs-gphoto2` masking, writes desktop & tray autostart entries into the target user's home (even when installed as `root`), and launches a native `openscribe.service` (`sudo systemctl status openscribe` / `restart` / `journalctl -u openscribe -f`). To create launchers separately for another user later, run:
  ```bash
  /opt/OpenScribe/.venv/bin/python -m openscribe install-desktop --user scribe --autostart --url http://127.0.0.1:8001
  /opt/OpenScribe/.venv/bin/python -m openscribe install-desktop --user scribe --tray --autostart --url http://127.0.0.1:8001
  ```

### 5.4 Docker Architecture Bottlenecks & Where Each Component Must Run
| Component | Where It Runs | Real Bottleneck / Constraint & Mitigation |
| :--- | :--- | :--- |
| **OpenScribe-Portal** | Main cloud/HQ server behind Caddy HTTPS | SQLite WAL expects **single-writer (`--workers 1`)**. Handles ~100–150 stations (~3 syncs/s); migrate to PostgreSQL beyond that fleet size. Portal stores metadata/events/rights only (~5–20 KB per sync), **never** raw page images. |
| **OpenScribe Station (Linux)** | Cradle PC / mini-PC | `docker-compose.usb.yml` mounts `/dev/bus/usb` + `/run/udev:ro`, `install-station.sh` disables USB autosuspend via udev rules & masks `gvfs-gphoto2`, and **serial-based auto-rebind** recovers shifted `usb:BUS,DEV` numbers automatically. For maximum USB stability, convert anytime with `sudo ./scripts/install-station.sh --to-native`. |
| **OpenScribe Station (macOS)** | Cradle Mac | **Docker Desktop VM on macOS cannot pass USB DSLRs (`gphoto2`) into containers.** Use `./scripts/install-station.sh --mode native` (or `python -m openscribe app`) for USB DSLRs on macOS, and Docker for Mobile Phone / HTTP / simulator rigs. |
| **Offline Remote Stations** | Station w/ flaky or no internet | Capture, QA, OCR, Technical-page rights, and `scribe_books/` packaging work 100% offline. Books needing internet (`isbn_lookup`, `repub_upload`, `repub_corrections`) stay **Open · awaiting internet**, sync in full once the Portal returns, and auto-catch up in the background. |

### 5.5 Password & Licensing Quick Reference
- **Internet Archive Licensing (`<licenseurl>` & `<rights>`)**: Under **Book → Details** and **Step 3** of the Technical Review modal, choose any standard Creative Commons / Public Domain Mark (`PDM 1.0`, `CC0 1.0`, `CC BY 4.0`, `CC BY-SA 4.0`, `CC BY-ND 4.0`, `CC BY-NC*`) or a custom URL alongside copyright posture (`noindex` + `printdisabled`).
- **Portal Password Management & Admin Reset**: Signed-in users change passwords under **Account**; admins & center admins can click **Reset password** next to any person (including another admin) in **People** to generate a one-time temporary password or set a custom password requiring change on next sign-in. For container emergency recovery, run `docker compose exec portal python -m portal reset-password <username>`.

### 5.5 Environment Variables Reference

| Variable | Default | Meaning |
| :--- | :--- | :--- |
| `OPENSCRIBE_DATA` | `./data` | Data directory holding `station.db`, `station.json`, `scribe_books/`, `items/` |
| `OPENSCRIBE_CONFIG` | `./openscribe.json` | Optional bootstrap seed loaded when `station.json` does not yet exist |
| `OPENSCRIBE_HOST` / `OPENSCRIBE_PORT` | `127.0.0.1` / `8000` | Station HTTP bind host & port |
| `OPENSCRIBE_HTTPS_PORT` | *(unset)* | Optional HTTPS port enabling browser camera permissions on LAN phones |
| `OPENSCRIBE_SSL_CERT` / `KEY` | *(unset)* | Custom TLS cert/key paths (overrides auto self-signed SAN LAN cert) |
| `OPENSCRIBE_REPUB_URL` / `TOKEN` | *(unset)* | Override Repub upload URL and DRF authentication token |
| `OPENSCRIBE_SOK_PORTAL_URL` / `ENABLED` | `https://mantapa.servantsofknowledge.in` / `0` | Configure and enable optional SOK Mantapa (`sok-remaster`) staff sign-in & finish sync |

---

# Part III — Cameras, Optics, Light Sources & Diagnostics

---

## Chapter 6: Camera Recommendations, Backends & Rig Modes

![SOK OpenScribe V-Cradle Digitization Station Illustration](../openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)
*Figure 2B: Isometric hardware view of an OpenScribe V-Cradle Station — upright glass V-cradle, paired Left/Right mirrorless cameras aiming across opposite pages, Front/Rear 45° linear diffused LED bars perpendicular to the camera axis, laser crop rectangle guides, and 24-patch ColorChecker card.*

### 6.1 Choosing a Scanning Mode
Configure your default rig topology on **Station -> Cameras** or **Station -> Settings -> Default scanning type** (saved immediately across the station, with optional per-book override under **New book** or **Book Details -> Scanning type**):

| Mode | Active Cameras | Physical Hardware & Capture Behavior | Book Start Rule |
| :--- | :--- | :--- | :--- |
| **`book`** | `left` + `right` | Dual crossed-camera V-cradle (**Left** cam captures **Right page**, **Right** cam captures **Left page**; cameras stay Left &amp; Right while **45° LED bars sit Front &amp; Back**) | Leaf 0 Left = `Color Card`, Leaf 1 Right = `Cover` |
| **`folio`** | `insert` only | Single overhead camera mounted above a **separate flat platen surface** (**not on the V-cradle**); **strict 1-page capture layout** (and 1-camera calibration card) for loose sheets, maps &amp; fragile spines | Leaf 0 = `Color Card` |
| **`book_folio`** *(default)* | `left` + `right` + `insert` | Twin crossed V-cradle cameras (`Left`→Right page, `Right`→Left page) + a 3rd Folio camera on a **separate flat capture surface** (**insert-only Folio preview** appears only inside **Insert folio (`I`)** and hides on normal spreads) | Leaf 0 Left = `Color Card`, Leaf 1 Right = `Cover`; **Insert (`I`)** shows live flat-surface Folio preview |

### 6.2 Recommended Camera Hardware Tiers

| Tier | Recommended Hardware | Backend | Optical & Operational Notes |
| :--- | :--- | :--- | :--- |
| **Tier 1 · Production Archival** *(Best)* | Paired mirrorless/DSLRs: Sony Alpha (A7R II–V, A6000–A6700), Canon EOS (M50 II, R10, 5D II+), Nikon Z/D series | `gphoto2` USB or `ptp` | Pair identical bodies + `50 mm` (APS-C) / `85 mm` (Full-Frame) primes to achieve **360–600 PPI** with low geometric distortion. Power via AC dummy-battery couplers. |
| **Tier 2 · Overhead / HDMI UVC** | Document cameras (`>= 12–20 MP`) or clean DSLR HDMI feed -> USB UVC 4K capture dongle | `v4l2` (`/dev/videoN` Linux; index `0`, `1` macOS) | Ideal when PTP USB tethering is blocked on a body or for single-camera Folio stands. Verify long edge `>= 3000 px`. |
| **Tier 3 · Portable Phone / Tablet** | iOS Safari / Android Chrome browsers or HTTP IP-cam apps | `mobile` (HTTPS `/camera`) or `http` | Built for pop-up field scanning without DSLRs. Note: iPhones **cannot** shoot via USB `gphoto2` (`Error -5`) — always pair over HTTPS LAN (`/camera`). |

![Station Cameras and Parity](../openscribe/static/assets/handbook/07-station-cameras.png)
*Figure 3: Station Cameras & Scanning Type panel showing 3-role hardware bindings, optical scale settings, parity check, Left-to-Right config sync, and one-click archival camera optimization.*

---

## Chapter 7: Camera Handling, Archival Optimization & Diagnostics

### 7.1 Automated Archival Camera Optimization (`Optimize cameras`)
Instead of hunting through camera menus, OpenScribe reads live `gphoto2` / `ptp` control widgets (`--list-all-config`) and configures safe copy-stand defaults without guessing unsupported modes:

| Parameter | Target Setting Applied | Archival Benefit |
| :--- | :--- | :--- |
| **`imageformat`** | Maximum resolution **Fine / Extra-Fine Large JPEG** | Full sensor detail for 1:1 crop & fast JP2 conversion without RAW bus congestion |
| **`iso`** | Locked low base **`ISO 100`** (or lowest `50–200`, never `Auto`) | Eliminates shadow chroma noise and shot-to-shot brightness drift |
| **`aperture` / `f-number`** | Nearest to **`f/8`** | Maximizes lens MTF sharpness while preserving spine-to-fore-edge depth of field |
| **`shutterspeed`** | Nearest crisp speed around **`~1/100 s`** (`1/50–1/400 s`) | Prevents micro-vibration blur during rapid page turns |
| **`whitebalance`** | Locked **`Daylight` / `Manual` / `Custom`** | Keeps page cream tone identical across text, plates, and covers |
| **`focusmode`** | **`One Shot` / `AF-S` / `Manual`** (never `AF-C` / `Servo`) | Stops focus from hunting off platen glass onto hands |
| **`capturetarget` & `drivemode`** | **`Internal RAM` / `SDRAM`** + **`Single`** | Direct USB transfer without wearing out SD cards |

### 7.2 Brand Checklists & USB Recovery Playbook
- **Sony Alpha (`A7R V`, `A7R II`, `A6000`+)**: Set `USB Connection = PC Remote`, `USB LUN = Single`, disable *Control w/ Smartphone*, disable *Auto Power Off*.
- **Canon EOS (`M50 Mk II`, `5D Mk II`, `EOS R`)**: Disable Wi-Fi/Bluetooth when using USB `gphoto2`, turn Mode Dial to **`M`** (unlocks writable shutter/ISO/aperture widgets), disable *Auto Power Off*.
- **macOS `Error (-53: 'Could not claim the USB device')`**: macOS launches `ptpcamerad` / `mscamerad-xpc` whenever a camera connects. OpenScribe automatically issues `pkill -9 -x ptpcamerad mscamerad-xpc` and retries once; admins can also click **`Release USB claim (Mac)`** on **Station -> Cameras** and close Photos/Image Capture.
- **USB Port Shifts (`No camera on usb:BUS,DEV`)**: Power-cycling cameras reassigns OS USB bus/device IDs. Click **`Detect cameras (D)`** to rebind; use a **powered USB 3.0 hub** (never unpowered passive hubs).

---

## Chapter 8: Expected Light Sources & Illumination Engineering

Light quality governs tonal accuracy before a single pixel hits the sensor. Poor illumination causes glare hotspots, horizontal PWM flicker bands, color shifts, and uneven gutter exposure.

### 8.1 Recommended Front &amp; Behind Camera-Rail 45° Lighting Geometry

![Scribe Cradle Front & Behind Camera Rail Lighting Geometry](../openscribe/static/assets/handbook/09-cradle-lighting.png)

Mount the **Front LED Bar** (operator side) and **Rear LED Bar** (behind the scanner) on **alternate front/rear sides of the overhead camera crossbar**, angled at **`45°`** down onto the open pages and powered off a **single shared `24V DC` Mean Well PSU**:

- **Zero Lens Reflections:** Because the cameras look Left↔Right across the V-cradle while illumination enters Front↔Rear, any specular glare from coated paper or V-glass bounces forward/backward completely clear of both camera lenses.
- **Balanced Left/Right &amp; Top/Bottom Exposure:** Spanning the cradle symmetrically from Front and Back keeps both pages balanced (`|L - R| < 40`, `L/R Δ < 34`, `T/B Δ < 38` in OpenScribe QA).

*See the full [Archival LED Lighting Procurement & Selection Guide](led_procurement_guide.md) ([PDF](SOK_OpenScribe_LED_Procurement_Guide.pdf)) for `CRI >= 95` (`R9 >= 85`) specs, `24V` DC linear bar vs studio panel BOMs, and OpenScribe acceptance testing.*

### 8.2 Light Source Selection Matrix

| Source Type | Specification Target | Best Used For | Avoid / Caution |
| :--- | :--- | :--- | :--- |
| **Constant-Current Archival LED Panels / Bars** *(Standard)* | **CRI >= 95**, **TLCI >= 95**, **$R_9 >= 80$**, **5000K–5600K**, flicker-free CC driver | General printed books, newspapers, bound volumes | **Never use cheap PWM-dimmed shop LEDs** — they cause horizontal flicker banding at `1/100 s` shutters. |
| **Large Diffused Softboxes** | Diffused face `>= 30 × 45 cm` placed symmetrically **Front &amp; Back** (V-cradle) or **Left &amp; Right** (flat Folio copy stand) | Semi-gloss textbooks, calendered paper, flat maps &amp; folios | Pull lamps slightly further back to flatten top-to-bottom inverse-square falloff (`T/B Δ < 38`). |
| **Cross-Polarized LED + Lens CPL** | Linear polarizing film on lamps + circular polarizer on lenses rotated 90° | Glossy art plates, varnish bindings, humid glass platens | Costs ~1.5–2 stops of light; lengthen shutter slightly (`1/60 s`) rather than pushing ISO past 200. |
| **Conservation UV-Free Cold LEDs** | `< 10 µW/lm` UV radiation, `< 1500 lux` gentle intensity | Pre-1850 rare books, palm-leaf (`Tala`) manuscripts, iron-gall / fugitive inks | Switch off or dim during prolonged cataloging pauses. |
| **Ambient / Flash / Sunlight** | Office ceiling tubes, windows, on-camera strobe | **Never recommended** | Triggers continuous WB drift, mixed color casts, deep gutter shadows, and central `glare_hotspot` failures. |

---

# Part IV — Role-Based Operations Manuals

---

## Chapter 9: Scribe Operator's Complete Field Guide

### 9.1 Startup, Station Policies & Live Camera Calibration
1. **Sign In & Verify Station Defaults**: Confirm green header dots (**Left**, **Right**, **Insert**, and **Portal** if connected). Under **Station -> Collection sets**, administrators can restrict **Allowed collections** (`allowed_collection_sets`) so only authorized collections appear on that station, pick the **Default collection**, and set the **Default scanning type** (`Book`, `Folio`, or `Book + Folio`) under **Station -> Settings**.
2. **Live Orientation Calibration & Test Shots**: Click the header **`Calibrate Book rig`** / **`Calibrate Folio rig`** pill once at shift start (or **`Calibrate`** inside a book). OpenScribe automatically shoots live sample previews (`POST /api/cameras/{role}/preview`) with a **`TOP ↑`** indicator and **`↻ 90°`** quick-rotate control so you visually orient Left (`-90°`), Right (`90°`), and Folio (`90°`) cameras *before* shooting spread 0. In **Station -> Cameras**, **Test shot** also rotates previews to match **Default rotation** cleanly.

![Books Home Screen](../openscribe/static/assets/handbook/02-books-home.png)
*Figure 4: Books home view showing the live Book/Folio rig calibration banner, search filter (`/`), New book shortcut (`N`), and volume state chips.*

### 9.2 Capture, Tagging & Metadata Confirmation Workflow
1. **Books Queue Traceability, Duration & Cleanup**: The Books home screen displays **Date created**, **Last modified**, and active **Scan time / pace** (excluding idle breaks >10 minutes), clickable column sorting, **Modified / Created date** range filters, and **Remove from queue** (`Trash`) for cleaning up test items cleanly. Because items are stored in permanent UUID directories (`items/<uuid>/`), renaming an identifier never collides with directories and syncs cleanly to Portal.
2. **Start Book (`N`) — Title-First Focus, Unicode Transliteration & Identifier Lock**: Cursor opens directly in **Title**; typing in Latin/English or any non-Latin Unicode script transliterates cleanly on the fly into a unique Internet Archive identifier (`5–80` characters) using a remembered station prefix (`id_prefix`). Fill `Creator`, `Publisher`, `Date`, `ISBN`, and optional **SOK Mantapa Project** directly in the popup (`PPI` & `Scanning type` inherit automatically). Once created, **Identifier** stays **locked (`readonly`) until `Edit` is clicked** across New Book, **Book Details**, and **Metadata & Rights (`M`)**.
3. **Opening Spread (`Space` / `F13`), Full-Screen Workspace (`E`), Continuous Shooting & Zero-Retake Laser Shift**: Opening Capture pre-warms persistent `gphoto2 --shell` sessions (using cached live-shell health + idle keep-alive so USB polling never stalls). **Capture** and **Pages** open directly in **Full-Screen Scribing Mode** (`E` toggles normal view) while keeping the 4-stage pipeline bar visible and placing the compact **`Finish capture` (`⇧↵`)** button below the pages. Place **Color Card on Left** and **Cover on Right**, then press **`Space`** (or **`F13` USB foot pedal**). On **Spread 1**, lock the laser border outline (or click **Reuse last laser preset**), which automatically detects **physical book size**; if the volume shifts slightly mid-book, **adjust the laser border outline directly on future spreads instead of retaking captures**. Single-pass QA/OCR, isolated pools, and lazy 24 MP magnifier/raw views keep continuous spread shooting responsive while **`←` / `→`** steps by **spread** and **Auto-crop (`K`)** / **Auto-deskew (`W`)** process both spread leaves in 1 click.

![Capture Workspace](../openscribe/static/assets/handbook/03-capture-view.png)
*Figure 5: Live Capture workspace with Left Color Card + Right Cover, dual cm/in rulers, 24-patch reference bar, `0% DPI loss · 360 PPI` Crop Activity indicator, quick Title/Tech/Index tags, and floating bottom-right lighting check alert.*

3. **Always-Visible `Metadata & Rights (M)`, Title (`3`), Technical (`4`) & Index (`5`)**:
   - Press **`3`** (`Title`), **`4`** (`Technical`), or **`5`** (`Index`) or click the quick-tag pills during capture, or click the header **`Metadata & Rights (M)`** button anytime to edit bibliographic metadata, trigger OCR / **Open Library & Google Books** ISBN lookup, and confirm publishing rights:
     - **Step 1 — Technical Page Review First**: inspect scanned Technical leaf thumbnails & OCR notice text side by side (`©`, publisher, year, permission notice).
     - **Step 2 — Metadata Confirmation**: edit/verify fields directly or compare OCR vs external ISBN catalog fields and click **Confirm & Save**.
     - **Step 3 — Copyright & Publishing Status**: choose **Public Domain**, **Permission to Publish**, **In Copyright**, or **Not Sure** (auto-sets `noindex` + `printdisabled` for In Copyright / Not Sure) plus Internet Archive `<licenseurl>`.

![Confirm Extracted Book Metadata](../openscribe/static/assets/handbook/04-metadata-confirm.png)
*Figure 6: Confirm Extracted Book Metadata modal reconciling local Title/Technical OCR with Open Library & Google Books ISBN lookups and one-click alternative selection.*

4. **Mid-Book Edits, Real-Time Scanning Assistance & 10-Step Undo**:
   - **Uninterrupted Book Straightness Hint**: Capture displays a non-blocking **Alignment HUD** showing current spread `skew_angle` (e.g. `Aligned · max 0.4°` vs `Book tilted · +3.4°`) and tilt streaks across spreads, plus an **Align grid** baseline overlay and optional **Tone** chime — never interrupting `Space` shutter flow.
   - **Torn-Page & Physical Condition Notes to Scan Log (`T`)**: Press **`T`** (or click **`+ Torn page`**, **`+ Tight gutter`**, **`+ Ink/Stain`**, **`+ Damaged`**, or **`+ Scan note…`**) to flag physical damage without blocking packaging. Notes append directly to the book's **Scan Log** drawer (`status_history`), leaf `qa_notes`, and `scandata.json` (`bookData.conditionNotes` and per-leaf `qaNotes`).
   - **Continuous Page-Number & `Missed Pages` Guard**: Top/bottom margin OCR continuously observes printed page numbers (`p. N` chips on leaves and tiles), highlights missing or out-of-order pages under the **`Missed Pages`** QA filter & `Missing/out-of-order` strip, and offers 1-click **Insert spread after Leaf X**.
   - **Mid-Book Capture & 10-Step Undo**: Pressing **`Space`** while viewing an earlier spread opens a confirmation prompt: **Recapture in place**, **Insert new spread after Spread X**, or **Append at end**. Press **`I`** to insert a standalone **Page**, **Spread**, or **Color Card** anywhere.
   - In **Pages** (or Capture), use the **embedded hands-free scroll-zoom corner magnifier** (`10%–400%`, stays visible without holding the mouse; click any word to lock 📌 `pin` and scroll to inspect sharp serif text — also embedded directly on **Rig Calibration** previews with live rotation!), Full View (`F`), Auto-Deskew (`W`), Auto-Crop (`K`), Manual Crop (`X`), **Restore Raw**, single/spread/batch Delete (`Del` / `⇧Del` — available in Capture too!), or **`U` / `Ctrl/⌘+Z`** (10-step per-book Undo).

![Pages Review Workspace](../openscribe/static/assets/handbook/05-pages-review.png)
*Figure 7: Pages Review tab displaying Color Card, Cover, Title, Technical, and Index tags, quick-tag pills, manual/auto crop & deskew actions, Resolution & Quality verification (`360 PPI vs 360 target ✓`), and 10-step Undo (`Ctrl/⌘+Z`).*

5. **Interactive 4-Step Pipeline (`Capture` → `Review` → `Package` → `Send to Repub`) (`⇧↵`)**:
   - **Step 1 -> Step 2 (Finish Capture)**: Close with Cover + Color Card and click the compact **Finish capture (`Shift+Enter`)** button below the pages; OpenScribe validates QC and opens **2 Review** (**Pages** tab) automatically.
   - **Step 3 (Package / Async `Package & Next book`) & Searchable PDF**: Builds `<id>_preimage.zip` (via `opj_compress` fast path when installed + parallel `ThreadPoolExecutor` checksums), `_meta.xml`, `_checksums.json`, and optional Searchable PDF / OCR files (Figure 1). Click **Package & Next book** to queue packaging, PDF/OCR, and Repub upload in the background (monitored via the top **Bg Packaging** pill) while immediately pressing **`N`** to shoot the next volume. Deliverable `<id>.pdf` excludes opening and closing **Color Card** pages (while keeping them in `raw/` and `<id>_preimage.zip`) and stamps a **transparent** book identifier QR code on Spread 2 Page 1 (after Cover, configurable with `pdf_qr_url_prefix`).
   - **Step 4 (Send to Repub & Local Reopen)**: Click **`4 Send to Repub`** (highlighted active step) to push directly to Repub or stage locally in `scribe_books/<identifier>/`. Locally-queued books (`local_queued` without a remote Repub `job_id`) can also be **Reopened** cleanly to insert pages, re-crop, or fix counts.

### 9.3 SOK Mantapa Staff Login & Automatic Scan Tracking (`mantapa.servantsofknowledge.in`)
1. **Direct Sign-In & Attendance**: When enabled under **Station → Portal & Mantapa**, operators sign in using the **SOK Mantapa** login toggle with their Mantapa email & password—automatically marking IST attendance and binding their active scan-station session on Mantapa (with offline cached password fallback).
2. **Finish-Triggered Sync (New Works Only)**: Mid-scan shutter captures stay silent so incomplete scans never clutter Mantapa. Clicking **`Finish capture`** (`ready_for_packaging`) immediately creates/updates the Mantapa record with final page counts and metadata; post-finish metadata edits, identifier renames, and Repub handoffs update the same record (`Mantapa ✓` badge). Only works created after `enabled_since` (`mantapa.json`) auto-sync; pre-Mantapa works stay untouched unless audited via **Check & sync earlier pre-Mantapa books**, which skips any record already entered manually in Mantapa by identifier or title. See [docs/sok_mantapa_integration.md](sok_mantapa_integration.md) for multi-user station guidelines.

### 9.4 Complete Operator Keyboard Shortcuts

| Context | Key | Action | Context | Key | Action |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Books** | `N` / `/` | New book (Title-first) / Filter books | **Capture/Pages** | `←` / `→` | Previous / Next spread (or leaf if selected) |
| **Book** | `Space` / `F13` | Shoot spread or folio / USB foot pedal | **Capture/Pages** | `W` / `K` / `X` | Auto-deskew / Auto-crop (spread or 1 leaf) / Crop box |
| **Book** | `I` | Insert Page / Spread / Color Card | **Capture/Pages** | `Z` / `F` / `E` | Cycle zoom / Full View / Full-screen scribing |
| **Book** | `1`–`9` | Set type (`3` Title, `4` Tech, `5` Index, `6` Color Card) | **Capture/Pages** | `L` / `S` | Toggle Laser edges / Show-hide preview |
| **Book** | `R` / `⇧R` / `V` | Retake leaf / Retake spread / Rotate +90° | **Book** | `Del` / `⇧Del` | Delete leaf or spread (Capture & Review) |
| **Book** | `M` | Extract & confirm OCR + ISBN metadata | **Book** | `T` / `U` / `Ctrl/⌘+Z` | Torn-page Scan Log note / 10-step Undo |
| **Workflow** | `⇧Enter` / `O` | Finish, Package, Send / Reopen capture | | | |

---

## Chapter 10: Shift Manager & Reading-Room Supervisor Playbook

1. **5-Minute Shift Opening Check**: Confirm **Check parity** is green on **Station -> Cameras** (no Auto ISO/WB), clean glass platens, shoot a 1-spread lighting test for zero `lamp_imbalance` / `glare_hotspot` alerts, and check **Station -> Diagnostics** for free disk (`>= 2 GB` per 100-page volume).
2. **Offline Production (`scribe_books/`)**: When upstream Repub is unreachable or unconfigured, OpenScribe stages full deliverables + `raw/` masters cleanly inside `<data_dir>/scribe_books/<identifier>/` so physical crews never stop scanning.
3. **Fragile Volumes & Multi-Script OCR**: Switch tight bindings to **Folio alone (1-camera)** in **Details**, set multi-script Tesseract specs (`eng+kan`, `eng+hin`) in **Station -> Packaging**, and supervise **Repub `under_correction`** round-trips (`Check Repub (C)` -> **Pages -> Flagged** -> **Submit corrections**).

---

## Chapter 11: System Administrator & Maintenance Manual

1. **Central Governance & Fleet Releases via OpenScribe-Portal**: Connect stations via one-time enrollment codes to enforce `CENTRAL_KEYS`, manage centers, operators, collection policy tags (`printdisabled`, `noindex`), inspect remote station parity/log diagnostics, and monitor outdated vs up-to-date station commits with 1-click **Sync updates to outdated stations** or `auto_update` toggles (`./scripts/update-portal.sh --install-cron` + `./scripts/update-station.sh --install-cron`).

![OpenScribe Portal Fleet Overview](../openscribe/static/assets/handbook/08-portal-fleet.png)
*Figure 8: OpenScribe-Portal Overview tracking registered scanning centers, station health, active books, packaged leaves, and recent activity across stations.*

2. **Backup, Storage Lifecycle & CLI Recovery**:

| Task | Cadence | Target / Exact Command |
| :--- | :--- | :--- |
| **Database & Config Backup** | Daily / Shift End | Back up `data/station.db`, `data/station.json`, and `data/collection_sets.json` |
| **Cache Pruning** | After Confirmed Ingest Only | Prune `items/<id>/.undo/`, `jp2/`, and `retakes/` after verified archive ingestion; retain `raw/` and `_checksums.json` per master policy |
| **Admin / Password Recovery** | Emergency | `python -m openscribe add-admin USERNAME` / `python -m openscribe reset-password USERNAME` |
| **TLS Termination** | Multi-User LAN | Terminate HTTPS via Nginx/Caddy or set `OPENSCRIBE_SSL_CERT` & `OPENSCRIBE_SSL_KEY` |

---

# Appendices

---

## Appendix A: Station REST API Reference

Authenticated endpoints require a session cookie; mutating requests require header `X-OpenScribe: 1`.

| Area | Endpoints | Purpose |
| :--- | :--- | :--- |
| **Auth, Portal & Mantapa** | `GET /api/auth/status`, `POST /api/auth/{setup,login,logout,password,enroll}`, `POST /api/portal/{enroll,sync,disconnect}`, `GET/POST /api/mantapa/{status,options,sync,earlier-books}`, `POST /api/items/{id}/mantapa-sync` | Setup, local/Portal/Mantapa login, portal sync, finish-sync & earlier-books check |
| **Station & Hardware** | `GET /api/config`, `GET/PATCH /api/station`, `POST /api/station/{calibrate,laser,capture-pipeline,release-usb,restart}`, `GET/POST /api/station/updates{,/check,/apply}` | Config, Book/Folio calibration, laser, USB lock release, graceful service restart, release auto-updater |
| **Camera Diagnostics & Previews** | `GET /api/station/cameras/detect`, `GET /api/station/diagnostics`, `POST /api/station/cameras/{test,config,config/set,check-parity,sync-config,optimize}`, `POST /api/cameras/{role}/preview` | Camera discovery, rotated test shots, calibration sample previews, widget parity, archival optimization |
| **Books & Capture** | `GET/POST/DELETE /api/items{,/suggest-identifier}`, `GET /api/items/{id}/progress`, `POST /api/items/{id}/{shoot,shoot-insert,insert,undo,finish,reopen,package,package-async}`, `GET /api/package-jobs` | Book CRUD, transliterated ID suggestions, queue cleanup, `/progress` delta polling, capture, 10-step undo, async Package + Repub queue |
| **Metadata & OCR** | `POST /api/items/{id}/extract-metadata`, `POST /api/items/{id}/confirm-metadata`, `POST /api/items/{id}/ocr-pdf` | Title/Technical OCR + ISBN lookup, staff confirmation, Searchable PDF & IA OCR |
| **Leaves & QA** | `PATCH/DELETE /api/items/{id}/leaves/{leaf}`, `POST /api/items/{id}/leaves/{leaf}/{retake,retake-spread,process,qa-notes}`, `POST /api/items/{id}/leaves/delete` | Retype (`1–9`), rotate, retake single/spread, 1:1 crop/deskew/skew/dewarp/reset, batch delete, QA notes |
| **Scale & Packaging** | `POST /api/items/{id}/{calibrate-scale,detect-size,package,push,retry-push,repub-status,submit-corrections}`, `GET /api/items/{id}/{output,history,output/download/{kind}}` | Metrology calibration, JP2+scandata+meta packaging, downloads, Repub sync |

---

## Appendix B: Quick-Reference Troubleshooting Matrix

| Symptom | Root Cause | Immediate Fix |
| :--- | :--- | :--- |
| **`Error (-53: Could not claim the USB device)`** | macOS `ptpcamerad` / `mscamerad-xpc` or Linux GVFS holding USB interface | Click **Release USB claim (Mac)**, quit Photos/Image Capture, retry `Test shot` |
| **`Error (-5: Unknown port)` on Phone** | iPhone/iPad USB PTP only supports photo import, not shooting | Switch camera backend to **Mobile phone (browser)** (`https://...:8443/camera`) |
| **`No Color Card detected` on Leaf 0** | Shot felt, blank cover, or page on Left side at start | Place physical 24-patch ColorChecker on Left cradle side & retake Leaf 0 (`R`) |
| **Crop lowers image pixel dimensions** | Outer dark borders sliced **1:1** (0% pixel downsampling) | Verify `page PPI >= target PPI` in **Crop Activity** strip & **Pages -> Resolution & Quality** |
| **Horizontal flicker bands in captures** | PWM-dimmed shop LEDs or fluorescent lights vs fast shutter | Switch to constant-current CRI 95+ LEDs or run dimmer at 100% |
| **OCR missed ISBN or author** | Skewed Title/Technical page, glare, or non-English script | Click **Deskew (`W`)** first, or type ISBN directly in **Review & confirm** -> **Pull Open Library & Google Books** |
| **Header shows `Portal offline`** | Central Portal unreachable temporarily | Continue capturing normally; cached logins work offline and packages stage in `scribe_books/` |

---

# Index

| Term / Topic | Reference Section |
| :--- | :--- |
| **1:1 Lossless Crop (`crop_image`)** | Ch. 2.2 · Ch. 4 · Ch. 9.2 · App. B |
| **Alignment HUD & Align Grid (`skew_angle`)** | Ch. 2.2 · Ch. 9.2 |
| **Architecture & Dual-Service Tiers** | Ch. 1 · Ch. 4 |
| **Archival Standards (FADGI / Metamorfoze / IA)** | Ch. 2 |
| **Authentication, RBAC & CLI Password Recovery** | Ch. 4 · Ch. 11 |
| **Backends (`gphoto2`, `ptp`, `v4l2`, `http`, `mobile`, `simulated`)** | Ch. 6 · Ch. 7 · App. B |
| **Blur Threshold & Laplacian Sharpness** | Ch. 2.2 · Ch. 9 |
| **Book Size Detection (`classify_book_size`)** | Ch. 2.2 · Ch. 9.1 |
| **Allowed Collections & Station Default (`allowed_collection_sets`)** | Ch. 6.1 · Ch. 9.1 · Ch. 11 |
| **Calibration (Book 2-cam vs Folio 1-cam, Live Previews & Optics)** | Ch. 6 · Ch. 9.1 |
| **Camera Parity & Auto-Optimization** | Ch. 7 · Ch. 10 |
| **Colophon, Technical Page & Licensing (CC BY-SA 4.0 / MIT)** | Technical Page |
| **Color Card Validation (HSV Chromatic Check & Closing Rule)** | Ch. 2.2 · Ch. 9.1 · App. B |
| **Condition Scan Log (`T`, Torn Page, Tight Gutter, Ink/Stain)** | Ch. 9.2 |
| **Copyright, `noindex`, `printdisabled` & IA Licenses** | Ch. 9.2 |
| **Desktop App (`app`, `.app`, `.desktop`, PWA)** | Ch. 5 |
| **Docker & Caddy Deployment (`install-station.sh`, `install-portal.sh`)** | Ch. 5 |
| **Error `-5` (Unknown Port) & Error `-53` (USB Claim)** | Ch. 7 · App. B |
| **Full View (`F`), Zoom Lens (`10%–200%`) & Dual Scales (`cm`/`in`)** | Ch. 9.2 |
| **Inbuilt Scribe Guide (`#/guide`, shortcut `H`)** | Ch. 9.3 · App. A |
| **Internet Archive Packaging (`_preimage.zip`, `scandata.json`, `_meta.xml`)** | Ch. 2.1 · Ch. 4 |
| **JPEG 2000 Background Conversion & Fixity (`_checksums.json`)** | Ch. 1 · Ch. 2.2 · Ch. 4 |
| **Keyboard Shortcuts Reference** | Ch. 9.3 |
| **Laser Book-Edge Guides (`L`)** | Ch. 9.2 · App. A |
| **Light Sources, 45° Cradle Illumination, Flicker & Glare QA** | Ch. 2.2 · Ch. 8 · App. B |
| **Market Comparison (BookDrive, IA Scribe, ScanTailor, OmniScan, LIMB)** | Ch. 1.2 |
| **Metadata OCR & Open Library / Google Books ISBN Lookup (`M`)** | Ch. 9.2 · App. A |
| **Mid-Book Capture, Insert Modal (`I`) & Recapture Spread** | Ch. 9.2 |
| **Mobile Phone Browser Camera (`/camera`)** | Ch. 6 · App. B |
| **Offline Mode (`scribe_books/`, `pending_online`, Cached Auth)** | Preface · Ch. 1 · Ch. 10 |
| **On-Station Searchable PDF (Color Cards Excluded, Page-2 Identifier QR), `hOCR` & `djvu.txt`** | Ch. 3 · Ch. 4 · Ch. 9.2 |
| **OpenScribe-Portal (`item_uuid`) & SOK Mantapa (`mantapa.servantsofknowledge.in`)** | Ch. 1 · Ch. 5 · Ch. 9.3 · Ch. 11 |
| **Page Sequence, `Missed Pages` & Zero-Retake Laser Shift** | Ch. 9.2 |
| **Raw Master Preservation (`raw/`, `originals/`, Restore Raw)** | Ch. 2.2 · Ch. 4 · Ch. 9.2 |
| **Repub Submission, `local_queued` Reopen & `under_correction`** | Ch. 1 · Ch. 9.2 · Ch. 10 |
| **REST API Endpoints** | App. A |
| **Undo Stack (10-Step `.undo/`, `Ctrl/⌘+Z`)** | Ch. 4 · Ch. 9.2 |
