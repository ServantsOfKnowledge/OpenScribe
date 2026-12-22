<p align="left">
  <img src="../openscribe/static/assets/sok-logo.png" alt="Servants of Knowledge" width="72" />
</p>

# Camera Hardware Comparison vs. 24 MP APS-C Baseline

**Prepared for:** Servants of Knowledge (`servantsofknowledge.in`) · SOK OpenScribe Stations  
**Baseline Reference:** Sony α6000–α6400 variants & Canon EOS M50 Mark II (24 MP APS-C Mirrorless)  
**Date:** December 2026

---

## Executive Summary

**None** of the evaluated SBC modules, webcams, or PTZ cameras—**Raspberry Pi Camera Module 3, RPi HQ Camera, RPi AI Camera, Radxa 4K / 12M 577, OBSBOT Tiny 2, or OBSBOT Tail 2**—can replace Sony α6000–α6400 or Canon EOS M50 Mark II cameras at equal or better archival quality.

Every candidate falls short on at least one critical requirement:
1. **Usable Effective PPI & Resolution Ceiling** on A4 (`8.5×11"`) and Folio (`11×15"`) books
2. **Sensor Area (~5× to ~18× smaller than APS-C)** affecting noise, dynamic range, and tonal fidelity
3. **Optical Sharpness & Flat-Field Corner Fidelity** across small/Indic scripts
4. **Rigid Mechanical Repeatability** required for locked laser borders and calibrated scale PPI
5. **Reliable Open Tethering (`gphoto2` USB PTP)** vs. capped UVC streams or proprietary SDKs

---

## 1. Side-by-Side Comparison vs. APS-C Baseline

*Effective PPI assumes typical portrait cradle framing with ~10–15% platen border margin.*

| Camera | Sensor Size & Type | Max Still Resolution (Output Over Cable) | Approx. Usable A4 (`8.5×11"`) / Folio (`11×15"`) PPI | Optics & Mechanical Stability | OpenScribe Integration | Replace α6000 / M50 II? |
|---|---|---|---|---|---|---|
| **Sony α6000–α6400 / Canon M50 II** *(Baseline)* | **APS-C CMOS** (`23.5×15.6 mm` Sony / `22.3×14.9 mm` Canon) | **24.1–24.3 MP** (`6000 × 4000`, 3:2) | **~470 PPI** (A4) / **~350 PPI** (Folio) | Locked prime/kit lens at f/5.6–f/8, flat corner sharpness, manual focus lock | Native **`gphoto2 --shell` USB PTP** | **Reference standard** |
| **RPi Camera Module 3** *(IMX708)* | `1/2.43"` (7.4 mm diag.) | **11.9 MP** (`4608 × 2592`, 16:9 widescreen) | ~260 PPI (A4 width-limited) / ~190 PPI (Folio) | Tiny VCM AF lens; corners noticeably softer than APS-C | MIPI-CSI ribbon only (needs Pi SBC + LAN bridge) | **No** *(wrong aspect ratio, <300 PPI, soft corners)* |
| **RPi HQ Camera** *(IMX477)* | `1/2.3"` (~7.9 mm diag., ~12× smaller area) | **12.3 MP** (`4056 × 3040`, 4:3) | **~320 PPI** (A4) / **~240 PPI** (Folio) | Good C/CS-mount manual lenses possible, but 1/2 resolution + smaller dynamic range | MIPI-CSI ribbon only (needs Pi SBC or dual-CSI Pi 5) | **No** *(usable only for small A5/Digest budget rigs)* |
| **RPi AI Camera** *(IMX500)* | `1/2.3"` (7.857 mm diag.) | **12.3 MP** (`4056 × 3040`, 4:3) | ~320 PPI (A4) / ~240 PPI (Folio) | Fixed miniature lens; extra cost goes to on-chip NPU (unused in OpenScribe) | MIPI-CSI ribbon only | **No** *(strictly worse optics than RPi HQ)* |
| **Radxa Camera 4K / 12M 577** *(IMX415 / IMX577)* | `1/2.8"` (`IMX415`) / `1/2.3"` (`IMX577`) | `IMX415`: **8.3 MP** (`3840×2160`)<br>`IMX577`: **12.3 MP** (`4056×3040`) | `IMX415`: **~210 PPI** (A4)<br>`IMX577`: ~320 PPI (A4) / ~240 PPI (Folio) | M12 board lenses; same physical ceiling as RPi HQ (`IMX577`) | MIPI-CSI only; kernel/driver support varies per Radxa image | **No** *(`IMX415` too low; `IMX577` = RPi HQ ceiling)* |
| **OBSBOT Tiny 2** *(Webcam)* | `1/1.5"` 50 MP Quad-Bayer sensor *(capped at 4K UVC)* | **8.3 MP over USB** (`3840 × 2160` max UVC stream) | **~180 PPI** (A4 portrait width) | Wide-angle webcam optics, AF hunting, **2-axis gimbal drift** shifts laser/ROI alignment | Standard `v4l2`/UVC only (8.3 MP video frame grab) | **No** *(UVC resolution cap + gimbal drift)* |
| **OBSBOT Tail 2** *(Standalone PTZR)* | `1/1.5"` CMOS (~69 mm² area, ~5× smaller than APS-C) | **4K (`3840×2160`)** over NDI/RTSP/HDMI/UVC; **50 MP (`8192×6144`)** Quad-Bayer on local snapshot/SD | Stream: ~180 PPI<br>50 MP Quad-Bayer still ≠ true 24 MP APS-C edge MTF | **5× motorized PTZ zoom + 3-axis gimbal**: lens focus/zoom & homing shift calibrated scale/laser boxes | **No `gphoto2`**; proprietary vendor SDK needed to trigger & pull local snapshots | **No** *(Quad-Bayer interpolation + gimbal drift + no open PTP)* |

---

## 2. Viable Replacements & Station Costs (INR & USD)

*2-Camera Station totals reflect Book (2-cam) rigs. Mirrorless bodies additionally need ~₹1,500–₹2,500 per camera for continuous AC dummy battery adapters.*

### A. Archival APS-C Mirrorless Replacements (Same 24 MP Class, `gphoto2`-Ready)

| Camera (with Kit Lens) | Per Camera (INR) | Per Camera (USD) | 2-Camera Station (INR) | Fit for OpenScribe |
|---|---:|---:|---:|---|
| **Canon EOS R100 + RF-S 18–45mm** | **₹36,000 – ₹48,000** | ~$400 – $500 | **₹72,000 – ₹96,000** | **Best budget APS-C drop-in.** 24.1 MP Canon APS-C; supported by modern `libgphoto2` (disable camera Wi-Fi/Bluetooth for reliable USB PTP). |
| **Canon EOS R50 + RF-S 18–45mm** | **₹64,000 – ₹76,000** | ~$680 – $800 | **₹1,28,000 – ₹1,52,000** | Newer processor & vari-angle touchscreen; same 24.2 MP APS-C output. |
| **Sony α6100 + E 16–50mm** | **₹62,490 – ₹75,990** | ~$700 – $850 | **₹1,25,000 – ₹1,52,000** | Direct Sony E-mount successor to α6000; 24.2 MP APS-C, reuses Sony E lenses/mounts. |
| **Sony ZV-E10 + E 16–50mm** | **₹63,990 – ₹69,990** | ~$650 – $750 | **₹1,28,000 – ₹1,40,000** | Same 24.2 MP APS-C sensor as α6100/α6400 without EVF. |
| **Sony α6400 + E 16–50mm** | **~₹90,990** | ~$900 – $1,000 | **~₹1,82,000** | Weather-sealed magnesium alloy baseline. |

### B. Zero-Shutter-Wear 1" Industrial USB 3.0 Alternatives (20 MP C-Mount)

| Model | Sensor / Resolution | Per Camera (INR) | Per Camera (USD) | 2-Camera Station (INR) | Notes |
|---|---|---:|---:|---:|---|
| **Arducam B0477** *(with 16mm C-mount lens)* | 1" **20 MP** Sony IMX283 (`5472×3648` UVC) | **₹26,500 – ₹31,000** | ~$290 – $340 | **₹53,000 – ₹62,000** | Full 20 MP UVC over USB 3.0, zero shutter wear, USB bus-powered; test working distance & corner sharpness first. |
| **Daheng MER2-2000-19U3C** *(body only)* | 1" **20 MP** Sony IMX183 (`5472×3648`) | **₹30,000 – ₹50,000** | ~$300 – $450 | **₹60,000 – ₹1,00,000** *(+ C-mount lenses)* | Requires ~₹8k–₹18k per 25mm/35mm 1" C-mount lens + small Daheng/GenICam OpenScribe driver. |
| **Hikrobot MV-CS200-10UC** *(body only)* | 1" **20 MP** Sony IMX183 (`5472×3648`) | **₹65,000 – ₹75,000** | ~$240 – $400 *(global)* | **₹1,30,000 – ₹1,50,000** *(+ C-mount lenses)* | High India distributor markup vs Canon EOS R100. |

### C. Cost Reality Check vs. Non-APS-C Hardware

| Evaluated Hardware | Per Unit (INR) | 2-Camera Station (INR) | Value Assessment |
|---|---:|---:|---|
| **OBSBOT Tail 2** | **₹1,10,000 – ₹1,35,000** | **₹2,20,000 – ₹2,70,000** | Costs **2×–3× more than Canon R100** while delivering inferior corner sharpness, gimbal drift, and no `gphoto2` support. |
| **RPi HQ Camera (IMX477)** | **₹6,400 – ₹7,900** *(board only)* | ~**₹35,000 – ₹50,000** *(+ 2× C-mount lenses + Pi 5 + mounts)* | Viable only for low-cost **A5/Digest (~12 MP)** kiosks; falls below 300 PPI on larger Folios. |

---

## Recommendation Summary

- **Best Price/Performance Replacement:** **Canon EOS R100 Kit (`₹72k–₹96k` / 2-cam pair)** — preserves full 24.1 MP APS-C archival output and `gphoto2` workflow at less than half the cost of OBSBOT Tail 2.
- **Best Sony E-Mount Drop-in:** **Sony α6100 Kit (`₹1.25L–₹1.52L` / pair)** — preserves existing Sony prime lenses, cradle mounts, and dummy batteries.
- **Experimental No-Shutter Pilot:** Test **1 pair of Arducam B0477 (`₹53k–₹62k`)** for stations plagued by high-volume shutter fatigue before scaling.

---
*Servants of Knowledge · [servantsofknowledge.in](https://servantsofknowledge.in) · SOK OpenScribe*
