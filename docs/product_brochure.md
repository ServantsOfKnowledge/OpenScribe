![Servants of Knowledge](../openscribe/static/assets/sok-logo.png)

# SOK OpenScribe
## Archival-Grade Book & Manuscript Digitization Without Hardware Lock-In

**Turn standard cameras and V-cradles into a self-auditing, measurable, offline-resilient archival production studio.**  
*Publisher & Developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) · Built for Libraries, Archives, Museums, Monasteries & Digitization Centers*

---

> *"Digitization software should never dictate which camera you can afford, let a blurry or unevenly lit page slip past unnoticed, discard your raw masters, or stall an entire center when the internet drops."*

---

## Why Institutions Choose SOK OpenScribe

- **Bring Any Camera & Switch Modes Cleanly**: Drive paired DSLRs/mirrorless rigs (`gphoto2` / PTP with macOS USB-claim recovery), overhead folio stands, webcams, or LAN mobile cameras. Run **Book (2-cam)**, **Folio Alone (1-cam)** with strict single-page capture, or **Book + Folio (2+1)** where the Folio live preview appears **only** inside **Insert folio** and auto-hides when advancing to the next normal spread.
- **Live Calibration Sample Previews, Rotated Test Shots & DSLR Optimization**: Preview Left/Right/Folio live camera frames with `TOP ↑` & `↻ 90°` controls right inside **Calibrate** before shooting spread 0, test rotated shots in Settings, lock base ISO/f/8/WB/JPEG, and configure **Default scanning type**, **Allowed collections**, and **Default collection** cleanly per station.
- **Automated Self-QA & Visual Color Card Guardrails**: Every book starts cleanly with **Left = Color Card** and **Right = Cover**. Visual HSV checks verify the physical Color Card is present, while real-time Self-QA catches **blur**, **overexposure**, **underexposure**, **uneven lamp illumination**, **specular glare hotspots**, **Left/Right lamp mismatch**, and **skew**.
- **100% Preserved Resolution (0% DPI Loss Cropping + Raw Masters)**: On-the-fly border trimming slices unwanted dark margins 1:1 without resampling, keeping raw masters beside working deliveries.
- **On-Station Searchable PDF & Internet Archive OCR**: Delegate OCR to Repub / IA centrally when online, **or** enable local background `tesseract` + `pymupdf` generation of multi-page searchable `<id>.pdf`, `<id>_hocr.html.gz`, and `<id>_djvu.txt`.

---

## Built for Real Scanning Room Speed

| Stage | What Happens Automatically | Operator Control |
| :--- | :--- | :--- |
| **1. Setup & Rig Calibration** | Startup calibration badge checks active **Book** or **Folio** rig profile; **Optimize cameras** locks exposure & WB; dual `cm/mm` + `in` rulers calibrate from **Book Size**, **Color Card**, or **Camera EXIF** | < 15 s once at shift start |
| **2. Guarded Capture** | Streamlined **New book (`N`)** with direct `Publisher`, `Date`, `ISBN`, station-restricted collections (operator can override), and automatic station `PPI`/`Scanning type`; keyboard-driven capture (`Space` spread/folio, `I` Insert folio with live Folio preview); always-visible **Metadata & Rights (`M`)** + `Title`/`Technical`/`Index` OCR & ISBN lookup; edge QA popups | Full-screen, edge-popup UI |
| **3. Non-Destructive Review** | Clickable 4-step workflow bar (auto-opens **Pages** after `Finish capture`, actionable **Send to Repub**); optical zoom (`10%–200%`), full view (`F`), **Raw vs. Cropped** compare, spread/leaf **Attention** banners, single/spread/batch delete, 10-step Undo (`Ctrl/⌘+Z`) | Zero-fear error recovery |
| **4. Archival Packaging** | Background JP2 conversion, `scandata.json`, `_meta.xml`, MD5/SHA1/SHA256/CRC32 digests; searchable `<id>.pdf` (omits Color Cards from PDF while preserving them in `raw/`/JP2 ZIP, adds compact page-2 identifier QR code) + OCR pushed to Repub or staged in `scribe_books/` | One click / `Shift+Enter` |

---

## Archival Standards & Fleet Governance

- **FADGI / Metamorfoze / IA Alignment**: Spatial resolution $\ge 300\text{–}360\text{ PPI}$, dual `cm` + `in` metrology, 24-patch ColorChecker + tone wedge reference, bibliographic format metadata, and full cryptographic fixity digests.
- **OpenScribe-Portal Integration ([servantsofknowledge.in](https://servantsofknowledge.in))**: One-code station enrollment pushes shared agents, collection policies, and central governance while syncing diagnostics and book ledgers over 30 s heartbeats.
- **Automated Quality Gate & Market Positioning**: Verified by **92 passing automated tests** in `OpenScribe` and **21** in `OpenScribe-Portal`. See the [Market & Feature Comparison Study](market_comparison.md) (`/guide#compare`) comparing OpenScribe against Atiz BookDrive Capture, IA Scribe3, ScanTailor, and enterprise suites.
