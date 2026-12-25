![Servants of Knowledge](../openscribe/static/assets/sok-logo.png)

# SOK OpenScribe
## Archival-Grade Book & Manuscript Digitization Without Hardware Lock-In

**Turn standard cameras and V-cradles into a self-auditing, measurable, offline-resilient archival production studio.**  
*Publisher & Developed by [Servants of Knowledge (servantsofknowledge.in)](https://servantsofknowledge.in) · Built for Libraries, Archives, Museums, Monasteries & Digitization Centers*

---

> *"Digitization software should never dictate which camera you can afford, let a blurry or unevenly lit page slip past unnoticed, discard your raw masters, or stall an entire center when the internet drops."*

![SOK OpenScribe V-Cradle Digitization Station](../openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)
*Isometric V-cradle workstation: crossed Left/Right mirrorless cameras beneath Front & Rear 45° linear LED bars, glass platen, laser crop guides, and 24-patch ColorChecker card.*

---

## Why Institutions Choose SOK OpenScribe

- **Bring Any Camera & Switch Modes Cleanly**: Drive paired DSLRs/mirrorless rigs (`gphoto2` / PTP with macOS USB-claim recovery), flat copy-stand folio cameras, webcams, or LAN mobile cameras. Run **Book (2-cam crossed V-cradle: Left shoots Right page, Right shoots Left page, lit by Front & Back LEDs)**, **Folio Alone (1-cam)** on a **separate flat capture surface** (not on the V-cradle), or **Book + Folio (2+1)** where the separate flat-surface Folio live preview appears **only** inside **Insert folio** and auto-hides when advancing to the next normal spread.
- **Live Calibration Sample Previews, Rotated Test Shots & DSLR Optimization**: Preview Left/Right/Folio live camera frames with `TOP ↑` & `↻ 90°` controls right inside **Calibrate** before shooting spread 0, test rotated shots in Settings, lock base ISO/f/8/WB/JPEG, and configure **Default scanning type**, **Allowed collections**, and **Default collection** cleanly per station.
- **Automated Self-QA & Visual Color Card Guardrails**: Every book starts cleanly with **Left = Color Card** and **Right = Cover**. Visual HSV checks verify the physical Color Card is present, while real-time Self-QA catches **blur**, **overexposure**, **underexposure**, **uneven lamp illumination**, **specular glare hotspots**, **Left/Right lamp mismatch**, and **skew**.
- **100% Preserved Resolution (0% DPI Loss Cropping + Raw Masters)**: On-the-fly border trimming slices unwanted dark margins 1:1 without resampling, keeping raw masters beside working deliveries.
- **On-Station Searchable PDF & Internet Archive OCR**: Delegate OCR to Repub / IA centrally when online, **or** enable local background `tesseract` + `pymupdf` generation of multi-page searchable `<id>.pdf`, `<id>_hocr.html.gz`, and `<id>_djvu.txt`.

---

## Built for Real Scanning Room Speed

| Stage | What Happens Automatically | Operator Control |
| :--- | :--- | :--- |
| **1. Setup & Rig Calibration** | Startup calibration badge checks active **Book** or **Folio** rig profile; **Optimize cameras** locks exposure & WB; dual `cm/mm` + `in` rulers calibrate from **Book Size**, **Color Card**, or **Camera EXIF** | < 15 s once at shift start |
| **2. Guarded Full-Screen Capture** | Streamlined **New book (`N`)** (`Publisher`, `Date`, `ISBN`, allowed collections, automatic station `PPI`/`Scanning type`); **Prep → Spread 1 Laser Lock (1-click Reuse last preset) → Auto Spread 2+**; pre-warmed `gphoto2 --shell` + idle keep-alive, `F13` USB foot-pedal capture, single-decode in-memory CV pipeline + 1/4 DCT previews + `/progress` delta polling (~14.4 s/spread software wait saved on 24 MP spreads); **Metadata & Rights (`M`)** | Full-screen workspace (`E`) |
| **3. Non-Destructive Review** | Interactive 4-stage workflow bar visible in full screen; compact `Finish capture` below pages auto-opens **Pages**; embedded hands-free scroll-zoom magnifier (`10%–400%`, click to pin), full view (`F`), **Raw vs. Cropped** compare, single/spread/batch delete, `O(1)` 10-step Undo (`Ctrl/⌘+Z`) | Zero-fear error recovery |
| **4. Async Packaging & Repub Sync** | Fast `opj_compress` JP2 + background worker pool, `scandata.json`, `_meta.xml`, parallel checksums; **Package & Next book** queues packaging + searchable `<id>.pdf` (Color Cards excluded, Spread 2 QR stamped) + Repub upload while you shoot the next volume; Portal fleet tracking & remote auto-updates | One click / `Shift+Enter` |

---

## Archival Standards & Fleet Governance

- **FADGI / Metamorfoze / IA Alignment**: Spatial resolution $\ge 300\text{–}360\text{ PPI}$, dual `cm` + `in` metrology, 24-patch ColorChecker + tone wedge reference, bibliographic format metadata, and full cryptographic fixity digests.
- **OpenScribe-Portal & SOK Mantapa Integration ([servantsofknowledge.in](https://servantsofknowledge.in))**: One-code station enrollment pushes central policies, diagnostics, and software updates with instant `item_uuid` rename/delete sync, while optional **SOK Mantapa (`mantapa.servantsofknowledge.in`)** sign-in marks daily IST attendance and updates scanned-book logs automatically upon **Finish capture** without overwriting pre-existing manual entries.
- **Automated Quality Gate & Market Positioning**: Verified by **136 passing automated tests** in `OpenScribe` and **29** in `OpenScribe-Portal` (`v0.3.0 · Nalanda`). See the [Market & Feature Comparison Study](market_comparison.md) (`/guide#compare`) comparing OpenScribe against Atiz BookDrive Capture, IA Scribe3, ScanTailor, and enterprise suites.
