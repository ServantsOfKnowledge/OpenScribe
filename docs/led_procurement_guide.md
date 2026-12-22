# SOK OpenScribe — Archival LED Lighting Procurement & Selection Standard

**Organization:** [Servants of Knowledge](https://servantsofknowledge.in)  
**Target System:** OpenScribe Archival Book & Folio Digitization Stations  
**Downloadable PDF:** [SOK_OpenScribe_LED_Procurement_Guide.pdf](SOK_OpenScribe_LED_Procurement_Guide.pdf)

---

## 1. Purpose & Target Standards

Archival digitization demands continuous lighting engineered for **color fidelity, spatial uniformity, zero shutter flicker, and conservation safety**—not general office or consumer photography lighting. Under **OpenScribe**, lighting quality directly determines whether pages pass live Self-QA without retakes and satisfy institutional preservation benchmarks:

| Benchmark | Requirement | How OpenScribe Verifies It |
| --- | --- | --- |
| **FADGI (3–4 Star) / Metamorfoze** | High color fidelity (`CRI >= 95`, high `R9`), < 10–15% corner illumination falloff, zero highlight clipping, zero UV/IR damage | 24-patch ColorChecker opening/closing captures, exposure QA, and quadrant uniformity checks |
| **Minimum Exposure Brightness** | Target `mean_luma >= 120–190` on paper white at **ISO 100–200, f/8, 1/125 s** | Live QA alerts if `mean_luma < 45` (`underexposed / dark page`) |
| **Intra-Page Uniformity** | Smooth top-to-bottom and inner-gutter-to-outer-edge falloff | Live QA warns if Left/Right half `delta >= 34` or Top/Bottom half `delta >= 38` (`uneven_lighting`) |
| **Glare & Clipping Control** | Diffuse incident rays at `~45°` to platen/glass surface | Live QA warns if `>= 12%` of any core quadrant saturates at `luma >= 252` (`glare_hotspot`) |
| **Spread Left/Right Balance** | Matched Front &amp; Rear illuminance and identical CCT bin across cradle | Live QA warns when `|L_luma - R_luma| >= 40` across spread (`lamp_imbalance`) |

---

## 2. Mandatory Technical Specifications (RFQ / Vendor Checklist)

Reject any LED fixture or strip that cannot certify **all seven** baseline specifications below:

1. **Color Rendering Index (`CRI / Ra >= 95`, prefer `>= 96–98`):** Generic `CRI 80` office or shop LEDs spike in blue/yellow and wash out sepia inks, vermilion stamps, pencil annotations, and aged paper tones.
2. **Extended Red Rendering (`R9 >= 85`, target `>= 90`):** Standard `CRI Ra` averages only pastel colors (`R1–R8`). For archival manuscripts, woodcuts, and red rubrication inks, insist on datasheet confirmation of **`R9 >= 85`** and **`TLCI >= 95`**.
3. **Fixed Daylight CCT (`5000K` or `5600K`, tolerance `<= 3 SDCM`):** Buy single-CCT daylight (`5000K` or `5600K`)—or bi-color fixtures locked strictly at `5600K`. **Never mix CCT batches** between the Front and Rear bars of the same cradle (or Left/Right arms of a separate flat Folio stand).
4. **True Flicker-Free Electrical Drive (`DC constant-voltage/current` or PWM `> 25 kHz`):** DSLRs (`Sony A6000–A6400`, `Canon EOS M50 II`) shoot around `1/125 s – 1/250 s`. Standard `100 Hz` mains drivers or low-frequency dimmers cause dark rolling horizontal bands across spreads.
5. **Illuminance at Platen (`1,800 – 2,500 lux` uniform across active page area):** Enough output to keep APS-C cameras at **ISO 100–200, f/8, 1/125 s** with zero motion blur and minimal sensor noise.
6. **Optical Diffusion (`Opal / Frosted Diffuser + Softbox`):** Raw SMD LED chips create dotted specular reflections on coated art paper and V-cradle glass platens. Every emitter must sit behind a high-transmittance **frosted opal polycarbonate diffuser** (`>= 20–30 mm` channel depth or softbox diffuser).
7. **Thermal & Conservation Safety (`Zero UV < 380 nm`, surface `< 45 °C`):** Solid-state white phosphor LEDs emit virtually zero UV/IR, and anodized aluminum extrusions or active-quiet heatsinks keep heat away from brittle bindings.

---

## 3. Recommended LED Architectures & Exact Procurement Options (India)

Choose the architecture matching your station cradle type:

### Option A — Front &amp; Rear Linear Cradle DC Bar Rig *(Recommended for Multi-Station Fleets)*
Instead of bulky stands crowding the operator on the sides, mount **two matched anodized aluminum LED light bars on alternate sides of the camera rail—one in front of the scanner (operator side) and one behind it (rear side)** angled at `45°` to the page planes, both powered from **one shared industrial `24V DC` constant-voltage Mean Well supply**. Because both bars span the Left/Right width symmetrically from front and back, both pages receive **equal Left/Right &amp; Top/Bottom illumination (`L/R Δ < 15`, `T/B Δ < 15`)** with specular reflections bouncing safely clear of the camera lenses and **0% AC flicker**.

| Component | Exact Spec to Order | Est. Unit Cost (INR) | Where to Buy (India) |
| --- | --- | --- | --- |
| **High-CRI 24V Linear LED Strip** *(1 roll = 5 m, serves ~2 stations)* | `2835` SMD, **24V DC**, **180–240 LEDs/m** (high density eliminates hotspot dots), **CRI >= 95**, **5000K or 5600K**, single bin | **₹65 – ₹185 / m** *(~₹1,500 – ₹3,500 per 5 m bin roll)* | **IndiaMART** B2B architectural lighting suppliers (request CRI 95+ spectral report) / industrial LED wholesalers |
| **Deep Anodized Aluminum Channel + Opal Diffuser** *(2 × 0.8–1.0 m per station)* | Deep `20 × 20 mm` or `45°` corner architectural profile with **milky/opal polycarbonate diffuser** | **₹150 – ₹400 / m** | Local architectural LED hardware dealers / **IndiaMART** |
| **Constant-Voltage Flicker-Free PSU** *(1 per station)* | **Mean Well `LPV-60-24`** (`24V 2.5A 60W`) or **`LPV-100-24`** (`24V 4.2A 100W`, IP67 silent fanless) | **₹900 – ₹1,600** | [ElectronicsComp](https://www.electronicscomp.com/) / **IndiaMART** authorized Mean Well distributors |
| **Optional Inline Rotary Dimmer *(>= 25 kHz PWM)*** | `24V DC` high-frequency flicker-free dimmer (`> 20 kHz`) — *avoid cheap 400 Hz dial dimmers* | **₹350 – ₹700** | **IndiaMART** / **Robu** / Architectural lighting suppliers |
| **Total per V-Cradle Station** | **Matched dual-bar DC cradle lighting** | **~₹2,200 – ₹3,800** | *(Lowest cost, longest lifespan, zero flicker)* |

---

### Option B — Plug-and-Play Soft Bi-Color Studio Panels *(Quick Tabletop / Single-Station Deployments)*
Best when you want off-the-shelf CE/factory fixtures with zero soldering, ready to clamp onto cradle uprights or light arms.

| Model | Optical & Power Specs | Est. Cost / Unit (INR) | Total for 2-Lamp Rig | Where to Buy (India) |
| --- | --- | --- | --- | --- |
| **Godox LEDP260C / P260C Pro** | **CRI 95+**, `3300K–5600K`, slim edge-lit soft panel (`30W`, AC/DC battery) | **₹8,000 – ₹10,500** | **₹16,000 – ₹21,000** | [Flipkart](https://www.flipkart.com/), [Amazon India](https://www.amazon.in/), [IMASTUDENT](https://www.imastudent.com/) |
| **Godox Litemons LP600Bi** *(with barndoors)* | **CRI 96+ / TLCI 96+**, `36–60W`, barndoors prevent stray lens flare | **₹11,000 – ₹12,500** | **₹22,000 – ₹25,000** | Authorized photo stores (**Design Info**, **Tanotis**, **Sharp Imaging**, **Pooja Electronics**) |
| **Nanlite Compac Series** *(e.g., Compac 68B / 100B)* | **CRI 95 / TLCI 93+**, broad built-in studio softbox diffuser (`0%–100%` stepped) | **₹18,000 – ₹33,000** | **₹36,000 – ₹66,000** | Pro cine/broadcast dealers (**IndiaMART** / Mumbai & Delhi pro-photo houses) |

> **Deployment Rule for Option B:** Buy **two identical units from the exact same SKU**. Lock both panels to **`5600K`** and identical percentage power (e.g., `80%`) and secure/tape control dials so operators do not accidentally mismatch Front vs Rear (or flat Folio copy-stand) color temperature.

---

### Option C — Bowens COB + Softbox Lights *(Separate Flat Surface Folio / Map Stands)*
Required for wide **`A2`–`A1` separate flat-surface Folio / Map copy stands** (never on the V-cradle) where greater working distance (`80–120 cm`) needs higher concentrated punch behind large `60 × 90 cm` softboxes.

| Model | Optical & Power Specs | Est. Cost / Unit (INR) | Total for 2-Lamp Rig | Where to Buy (India) |
| --- | --- | --- | --- | --- |
| **Godox SL60IID** *(Fixed 5600K)* | `70W`, **5600K fixed daylight**, **CRI 96+ / TLCI 97**, quiet fan | **₹11,500 – ₹13,000** | **₹23,000 – ₹26,000** *(+ ~₹3k softboxes)* | [Flipkart](https://www.flipkart.com/), **Amazon India**, **Fotocentre India**, **Kamal Imaging** |
| **Godox SL60IIBi** *(Bi-Color)* | `75W`, `2800K–6500K`, **CRI 96 / TLCI 97**, lock at `5600K` | **₹17,000 – ₹18,500** | **₹34,000 – ₹37,000** *(+ ~₹3k softboxes)* | **Flipkart**, **Kamal Imaging**, **IMASTUDENT** |

---

## 4. Critical Selection & Geometry Rules

![SOK OpenScribe V-Cradle Lighting & Camera Geometry](../openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)
*Isometric V-Cradle Reference: Left/Right cameras cross-shoot opposite pages while Front & Rear 45° linear diffused LED bars sit perpendicular along the overhead crossbar.*

1. **Front &amp; Behind Camera Rail (`45°` Cross-Axis Rule):** Mount the two LED light bars on **alternate front/rear sides of the overhead camera rail** (one in front of the scanner toward the operator, one behind the scanner at symmetrical `~45°` incidence). Any mirror glare from coated paper or V-glass bounces forward/backward along the Front-to-Rear axis—completely missing the Left and Right camera lenses—while lighting both cradle halves equally.
2. **Symmetric Front/Rear Spacing (`d_Front == d_Rear`):** Keep exact equal height and distance from Front and Rear bars to the cradle center. A `15%` closer bar increases illuminance by **~`38%`** (`1/d²` inverse-square law), triggering `uneven_lighting` (`T/B Δ ≥ 38`) in OpenScribe QA.
3. **Avoid Consumer Smart Bulbs & Household Tube Lights:** Domestic LED battens (`CRI 80`, high blue spike at `450 nm`, poor red `R9`, `100 Hz` ripple) fail archival color accuracy and introduce subtle banding and yellowish/greenish casts that cannot be recovered by white balance alone.
4. **Add Cross-Polarization Only When Needed:** For heavily varnished covers, glossy plates, or V-glass reflections on legacy cradles, place **linear polarizer film** (`0°`) over the LED diffusers and **circular polarizing filters (CPL)** rotated `90°` on the camera lenses (note this costs ~`2–2.5` stops of light, so pair with Option A high-output bars or Option C `70W` COBs).

---

## 5. Receiving & Station Acceptance Test Protocol (In OpenScribe)

Before approving any vendor batch or putting a newly lit station into production:

1. **Spectral & Label Check:** Verify box/reel spec sheet states **`CRI >= 95`**, **`R9 >= 85`**, and matched **CCT (`5000K` or `5600K`)**. Visually confirm both Left and Right strips/panels match exact white tint on raw white archival bond paper (`ΔE` consistent).
2. **Flicker & Banding Stress Test:** Shoot 5 consecutive frames of blank white paper at **`1/125 s`**, **`1/250 s`**, and **`1/500 s`** (`ISO 200`, `f/8`). Inspect full-size in OpenScribe (`F` full view / `200%` scroll zoom): there must be **zero horizontal dark bands or frame-to-frame brightness shifts**.
3. **OpenScribe Self-QA Uniformity Pass:** Shoot **Leaf 0 (`Color Card`) + Leaf 1 (`Cover` / white sheet)**:
   - Run **Station → Cameras → Optimize for books** (locks custom/daylight WB, `f/8`, manual exposure).
   - Confirm **`Color Card` chromatic check passes** cleanly (`>= 4` hue bins detected, neutral gray patches neutral).
   - Confirm **zero** `underexposed`, `uneven_lighting` (`L/R < 34`, `T/B < 38`), `glare_hotspot` (`< 12%` clipped quadrant), and `lamp_imbalance` (`|L - R| < 40`) warnings appear.
4. **2-Hour Thermal Soak:** Run cradle lamps continuously for **2 hours** and verify driver + LED bars stay `< 50 °C` with zero brightness drift.
