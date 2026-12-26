# SOK OpenScribe — Quick Start Guide for Remote Digitization Centers

**Audience:** Anyone setting up an **approved remote scanning station** (operators, center coordinators, volunteers, librarians) on Linux, macOS, or Windows using **any camera**: DSLR/mirrorless cameras, USB webcams, IP cameras, or ordinary smartphones.

**Printable PDF:** [SOK_OpenScribe_Remote_Quick_Start.pdf](SOK_OpenScribe_Remote_Quick_Start.pdf)

---

## 1. What You Need Before Starting

1. **A computer** running Ubuntu/Debian Linux, macOS, or Windows 10/11 (8 GB RAM recommended; USB 3.0 if using DSLRs or webcams).
2. **An approval from a Servants of Knowledge Admin** — one of:
   - A **1-command install link + one-time Portal Enrollment Code** (`ABCD-EFGH-JKLM`) issued from **OpenScribe-Portal**, **OR**
   - An active **SOK Mantapa** staff email login (`https://mantapa.servantsofknowledge.in`) + a package bundle/installer provided by an admin.
3. **One or more cameras** of *any* type you already have:
   - **Mobile Phones (Easiest zero-cable option):** 1, 2, or 3 Android/iOS smartphones over Wi-Fi.
   - **USB Webcams / Document Cameras:** Plugged into USB (UVC / `v4l2` on Linux, built-in/USB on macOS & Windows).
   - **DSLR / Mirrorless Cameras (Best archival quality):** Two Sony Alpha / Canon cameras plugged via USB (best on Ubuntu Linux or macOS).
   - **Network HTTP / IP Cameras:** Any camera exposing a snapshot JPEG URL on your LAN.

---

## 2. One-Step Installation (Pick Your Computer)

### Option A — Ubuntu / Debian Linux *(Recommended for Cradle Stations & USB DSLRs)*

If an admin gave you a Portal setup command, paste it straight into **Terminal**:

```bash
curl -fsSL "https://PORTAL_HOST/packages/install.sh?code=YOUR-CODE" | \
  bash -s -- --portal https://PORTAL_HOST --code YOUR-CODE --station-name mycenter01.local --require-approved-auth
```

Or if you downloaded the **`.deb` package** (`openscribe_0.3.0_all.deb`) from an admin:

```bash
sudo apt update && sudo apt install -y ./openscribe_0.3.0_all.deb
```

Both methods automatically install `gphoto2`, `tesseract-ocr`, OpenJPEG (`JP2`), USB camera power-stability rules, the background startup service (`systemd`), and the **SOK OpenScribe** Desktop & System Tray launcher.

---

### Option B — macOS *(Double-Click `.dmg` App OR 1-Command Terminal)*

- **Easiest (Webcams & Mobile Phone Cameras):** Download **`SOK-OpenScribe-0.3.0-macOS-arm64.dmg`** (or `-x64.dmg` for Intel) from Portal **Guides**, drag **SOK OpenScribe.app** to Applications, and double-click it.
- **Full DSLR + LaunchAgent Background Service (Terminal):** Paste the Portal install command (requires Python 3.11+ or Homebrew):

```bash
curl -fsSL "https://PORTAL_HOST/packages/install.sh?code=YOUR-CODE" | \
  bash -s -- --portal https://PORTAL_HOST --code YOUR-CODE --station-name macstation01.local --require-approved-auth
```

- Installs OpenScribe into `~/.local/share/openscribe/.venv`.
- Installs `gphoto2`, `tesseract`, and `openjpeg` automatically if [Homebrew](https://brew.sh) is installed.
- Adds **SOK OpenScribe.app** and **SOK OpenScribe Tray.app** to `~/Applications` and starts the background service cleanly via `launchd`.

---

### Option C — Windows 10 / 11 *(Double-Click `.exe` OR PowerShell)*

- **Easiest (Webcams & Mobile Phone Cameras):** Download **`SOK-OpenScribe-0.3.0-Windows-x64.exe`** from Portal **Guides** and run it directly — no Python setup needed.
- **Automated Center Setup (PowerShell):** Open PowerShell and run the command copied from your Portal Admin:

```powershell
irm "https://PORTAL_HOST/packages/install.ps1?code=YOUR-CODE" -OutFile install.ps1
powershell -ExecutionPolicy Bypass -File install.ps1 -PortalUrl "https://PORTAL_HOST" -Code "YOUR-CODE" -StationName "winstation01.local" -RequireApprovedAuth
```

- Automatically installs Python 3.12 via `winget` if missing, builds `%LOCALAPPDATA%\OpenScribe\.venv`, creates a **SOK OpenScribe** Desktop shortcut, and opens `http://127.0.0.1:8001` in your browser.

---

### Offline / Air-Gapped USB Pendrive Install (Linux or macOS)

If the remote machine has poor internet, ask an admin for **`openscribe-0.3.0-bundle.tar.gz`** (and **`openscribe-0.3.0-py3-none-any.whl`**):

```bash
tar -xzf openscribe-0.3.0-bundle.tar.gz
cd openscribe-0.3.0
bash scripts/install.sh --bundle ../openscribe-0.3.0-bundle.tar.gz --mantapa --require-approved-auth
```

---

## 3. Signing In as an Approved Operator

Open `http://127.0.0.1:8001` (or click the **SOK OpenScribe** icon):

1. **Portal-Enrolled Stations:** Sign in using the Station/Portal username & password created for you by your Center Admin in OpenScribe-Portal.
2. **SOK Mantapa Stations:** Keep **SOK Mantapa** selected and sign in with your `@servantsofknowledge.in` (or approved center email) and password. Attendance is marked automatically and finished books sync cleanly once online.
3. *(Open standalone setup — only available when the installer was NOT locked with `--require-approved-auth` — lets a single standalone station create a local admin on first boot.)*

---

## 4. Connecting Any Camera (Step-by-Step)

Go to **Station → Cameras** (`#/station/cameras`) and pick your **Scanning Type**:
- **Book (2 cam):** Left + Right pages together (V-cradle or two phones/webcams).
- **Folio alone (1 cam):** Overhead copy stand or single phone/webcam facing down at flat pages/maps.
- **Book + Folio (2 + 1 cam):** Paired book cameras plus an overhead Insert camera.

### How to Configure Each Camera Type

| Camera Type | What to Pick in Station → Cameras | Notes & Tips |
| --- | --- | --- |
| **Smartphone (Android / iOS)** | Backend: **Mobile phone (browser)** · Port: `left`, `right`, or `insert` | Save, then click **Copy phone link** (opens `https://<station-lan-ip>:8443/camera`). Accept the one-time local security warning on the phone browser and tap **Join Role**. Phones work over normal Wi-Fi! |
| **USB Webcam / Visualizer** | Backend: **Video device (v4l2 / Mac)** · Port: click **Detect cameras** (shows `/dev/video0`, `0`, etc.) | Great for quick setups and Folio documents; ensure plenty of even desk light so shutter speed stays crisp. |
| **USB DSLR / Mirrorless** | Backend: **gphoto2 over USB** · Port: click **Detect cameras** | Best used on native Ubuntu Linux or macOS. Put cameras in **JPEG only** (not RAW+JPEG) and **Manual exposure / Manual Focus**. Click **Match cameras to Left** or **Optimize for books**. |
| **HTTP / IP Camera** | Backend: **HTTP snapshot URL** · Port: `http://192.168.1.x/shot.jpg` | Any IP Webcam app or network camera returning a JPEG frame. |

Click **Save cameras**, then open **Rig Calibration** (`#/rig` or **Calibrate rig**) to set page rotation (`-90°` / `+90°` / `0°`) and optional scale PPI.

---

## 5. Scanning Your First Book in 4 Steps

1. Click **New book (`N`)** → Type the **Title** (Unicode scripts auto-transliterate to clean IA IDs; add your center prefix like `sok.` once) → Pick **Collection set** & **Destination** (**Repub / Research Desk** or **Internet Archive**).
2. Place open **Color Card** (left) + **Front Cover** (right) → Press **`Space`** or USB foot pedal **`F13`** to capture! Shoot continuously — OpenScribe checks blur, lamp balance, crop, and deskew in the background.
3. Click **Finish capture (`⇧↵`)** → Review flagged/blurry pages in **Pages**, confirm **Metadata & Rights (`M`)**, and verify your **Target** (**Repub / Research Desk** vs **Internet Archive**).
4. Click **Package (`⇧↵`)** → **Send to Repub** (or **Send to IA**, which stages ready-to-upload archival ZIP + searchable PDF + `_meta.xml` + `scandata.json` directly into your local `scribe_books/` folder).

---

## 6. Quick Troubleshooting Checklist

- **USB DSLR shows `Error -53: Could not claim the USB device` (Linux):** Click **Release & reconnect USB** in the top header or **Station → Cameras**. In terminal you can also run `systemctl --user stop gvfs-gphoto2-volume-monitor`.
- **Phone browser can't reach `https://<ip>:8443/camera`:** Ensure phone and computer are on the **same Wi-Fi / LAN**, and allow TCP port `8443` in the host firewall (`sudo ufw allow 8443/tcp` on Ubuntu, or Windows Defender Firewall prompt on Windows).
- **Manage Background Service:**
  - Ubuntu/Debian: `sudo systemctl status openscribe` / `sudo systemctl restart openscribe`
  - macOS: `launchctl kickstart -k gui/$(id -u)/org.servantsofknowledge.openscribe-server`
  - Logs: Ubuntu `sudo journalctl -u openscribe -f`, macOS `~/.local/share/openscribe/data/openscribe-stderr.log`, Windows `%LOCALAPPDATA%\OpenScribe\data\`.
