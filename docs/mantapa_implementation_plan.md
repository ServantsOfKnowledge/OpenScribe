# SOK OpenScribe × SOK Mantapa — Need, Design & Center Rollout Implementation Document

**Publisher:** Servants of Knowledge ([servantsofknowledge.in](https://servantsofknowledge.in))  
**Release Baseline:** OpenScribe Station `v0.3.0 · Nalanda` · SOK Mantapa (`https://mantapa.servantsofknowledge.in`)  
**Companion Technical Reference:** [SOK Mantapa Integration Technical Guide](sok_mantapa_integration.md)  
**Printable PDF:** [SOK_OpenScribe_Mantapa_Implementation.pdf](SOK_OpenScribe_Mantapa_Implementation.pdf)

---

## 1. Executive Summary & The Need

Digitization centers run two complementary daily workflows:

1. **Physical Book Capture on the Cradle (`OpenScribe`)** — operators calibrate optics/laser edges, capture raw/cropped spreads, run Self-QA, extract bibliographic OCR/ISBN metadata, and package/push volumes to Repub.
2. **Center Staff Operations & Reporting (`SOK Mantapa` / `sok-remaster`)** — staff sign in for daily IST attendance, bind themselves to a physical scan station, assign books to institutional projects, and maintain the master ledger of digitized titles and page counts.

### Problems Without Direct Integration
- **Duplicate manual data entry**: After finishing every book on OpenScribe, operators had to switch to Mantapa and re-type the exact same `book_name`, `identifier`, `author`, `publisher`, `published_year`, `isbn`, `language`, `project`, and `pages_scanned`.
- **Attendance & station-session drift**: Operators scanning offline or rushing between shifts skipped selecting their active scan station in Mantapa, breaking center-level productivity attribution.
- **Metadata & identifier divergence**: Renaming an IA identifier or updating bibliographic details in OpenScribe left stale entries behind in Mantapa unless updated manually a second time.
- **Risk of historical / wrong-operator pollution**: Naive bulk-sync approaches create silent failures: dumping historical pre-integration station archives under whichever operator clicks sync, stamping old books with today's date, overwriting manually curated Mantapa entries, or slowing live camera capture with synchronous web calls.

### Integration Outcome
One operator sign-in in OpenScribe handles **everything automatically**: signing in with a Mantapa email marks attendance and binds the scan station, mid-book photography stays 100% dedicated to local capture speed, and clicking **Finish capture** automatically records the completed work in Mantapa—with subsequent review edits and Repub handoffs keeping that single Mantapa entry accurate end to end.

---

## 2. Three-System Boundary (Why Responsibilities Stay Separated)

| System | Primary Role | What Stays Local / Owned Here |
| --- | --- | --- |
| **OpenScribe Station** *(cradle workstation)* | High-speed USB camera capture, CV crop/deskew, Self-QA, JP2/PDF packaging, Repub upload | `raw/` camera masters, `items/<uuid>/` workspace, cached shift tokens, `mantapa.json` (`enabled_since`) |
| **OpenScribe Portal** *(optional fleet server)* | Center & station fleet governance, central `CENTRAL_KEYS` defaults, release rollouts | Station enrollment, allowed collection sets, hardware diagnostics, software versions |
| **SOK Mantapa** (`mantapa.servantsofknowledge.in`) | Staff HR/attendance, project catalog, daily scanned-books tracking & reporting | Authoritative staff roster, IST attendance, project definitions, `scanned_books` reporting ledger |

Because Mantapa settings (`sok_portal_*`) are stored per station **outside Portal `CENTRAL_KEYS`**, the Mantapa workflow operates uniformly on both standalone stations and OpenScribe-Portal–managed fleets.

---

## 3. End-to-End Operational Lifecycle

![SOK OpenScribe V-Cradle Digitization Station](../openscribe/static/assets/handbook/10-scribe-vcradle-setup.png)
*Each physical SOK OpenScribe V-cradle station binds automatically to its corresponding scan station session in SOK Mantapa upon operator login.*

```mermaid
flowchart LR
    S1["1. Operator Login\n(SOK Mantapa toggle)"] -->|"Marks IST attendance\n& binds scan station"| S2["2. Book Prep & Capture\n(Space / F13 pedal)"]
    S2 -->|"Zero network chatter\nwhile scribing"| S3["3. Finish Capture\n(Shift+Enter)"]
    S3 -->|"New work >= enabled_since\nPOST /api/scanned-books"| M1[("SOK Mantapa\nscanned_books")]
    S3 --> S4["4. Review, Metadata (M)\n& Target (Repub vs IA)"]
    S4 -->|"PUT same sok_book_id\n(scan_stage + destination)"| M1
    S4 --> S5["5. Package & Send to Repub or IA"]
    S5 -->|"POST /pushed\n{target: repub|ia, pushed: true}"| M1
```

### Step-by-Step Behavior
1. **Sign-In (`SOK Mantapa` or `auto`)**: Operator signs in with their `@servantsofknowledge` / Mantapa email & password. OpenScribe authenticates against `https://mantapa.servantsofknowledge.in`, marks IST attendance, matches the physical cradle to Mantapa's scan stations (`sok_portal_station_id` or `scanner` hostname), calls `/api/user-station/select`, and caches a PBKDF2 hash locally for mid-shift offline unlock resilience.
2. **Continuous Capture (Silent Locally)**: While `state` is `identifier_assigned` or `scribing`, zero Mantapa API calls occur—so shutter speed is never affected and abandoned drafts never pollute Mantapa.
3. **Finish Capture (Automatic Sync)**: Transitioning to `ready_for_packaging` (**2 Review**) triggers an immediate background sync via the daemon `mantapa-sync` worker, creating the Mantapa `scanned_books` entry (or updating `sok_book_id` if reopened and re-finished) with `scan_stage="review"`, exact post–Color-Card `pages_scanned`, and bibliographic metadata.
4. **Post-Finish Review, Packaging & Destination Handoff**: Operators can switch destination (**Repub / Research Desk** vs **Internet Archive**) during **2 Review** or **3 Packaged**. Packaging (`packaging` → `packaging_completed`) syncs `scan_stage="packaged"`; pushing to Repub or staging for IA marks `{"target": "repub" | "ia", "pushed": true}` via `/pushed` (IA books skip Repub upload and stage cleanly in `scribe_books/`). Any Repub correction request syncs `scan_stage="under_correction"`.

---

## 4. Built-In Safeguards & Design Decisions

1. **Finish-Only Sync**: Incomplete scans remain strictly local until **Finish capture**; only completed volumes enter center daily production counts.
2. **New-Works Cutover (`enabled_since` in `<data>/mantapa.json`)**: Turning on Mantapa stamps a persistent cutover timestamp. Historical pre-Mantapa books sitting on the station **never** auto-queue or auto-sync—even if reopened or edited by an operator with a matching email.
3. **Pre-Sync Manual-Entry Check (`POST /api/mantapa/earlier-books`)**: When centers explicitly audit earlier books by date range, OpenScribe checks Mantapa **first** by exact identifier (`by-identifier` + `search`) and normalized title:
   - **Already entered manually on Mantapa**: Marked `Mantapa · manual ✓` locally and **never overwritten** (`POST`/`PUT` skipped).
   - **Missing from Mantapa**: Synced only after explicit check/confirmation.
4. **Strict Owner Isolation (No Cross-Operator Attribution)**: OpenScribe refuses to create a new Mantapa record (`POST`) using another operator's token. Legacy non-Mantapa local items require explicit per-book confirmation (`claim: true`), while another Mantapa user's uncreated book waits for that owner to sign in (`409` guard).
5. **Non-Secret Token Isolation**: `sok_token` and `password_hash` remain server-side in SQLite (`operators`) and are stripped by `auth.public()` from all API responses.

---

## 5. Multi-User Shared-Station Operating Rules

| Scenario | How OpenScribe + Mantapa Handle It | Center SOP / Requirement |
| --- | --- | --- |
| **Shift changes on one station** | Each operator has an isolated `operators` row + `sok_token`; cookie sessions clear cleanly via **Switch agent** while background retries finish pending syncs | Always click **Switch agent** at shift end/handoff |
| **Mid-book handover (`user` A → `user` B)** | `create_item()` retains A as owner; `sok-remaster` restricts `PUT /api/scanned-books/{id}` to owner or `admin`/`manager` | Finish & sync Book A before switching, or have a `manager`-role lead sync handoffs |
| **Operator moves from Station 1 → Station 2** | Mantapa keeps one active `user_station_sessions` row per user and stamps new `POST`s with the active session station | Ensure finished new books sync online before switching physical stations |
| **Station offline mid-shift** | Cached PBKDF2 unlock works offline; finished books queue with `Mantapa …` and flush via **Sync pending books now** or next online login | Keep operators signed in online at start of day at least once per station |

---

## 6. Center Implementation & Rollout Checklist

1. **Upgrade Station Software**: Pull release `v0.3.0 · Nalanda` (`git pull` / `./scripts/update-station.sh` + restart service).
2. **Verify Mantapa Master Data**: Confirm every operator has an active email login on `https://mantapa.servantsofknowledge.in`, scan station names match station hostnames (`Settings.scanner`), and floor leads/supervisors hold `manager` or `admin` role.
3. **Enable on Station**: Sign in as a station admin, open **Station → Portal & Mantapa**, enable **SOK Mantapa staff login**, confirm URL `https://mantapa.servantsofknowledge.in`, and save.
4. **Bind Station & Default Project**: Sign out (**Switch agent**), sign back in via the **SOK Mantapa** toggle, open **Station → Portal & Mantapa → Load stations & projects**, verify auto-matched station + optional default project, and save again.
5. **Run Pilot Verification**: Create one test book (pick a project if applicable), capture 2 spreads (Color Card + Cover + closing Cover + Color Card), press **Finish capture**, confirm `Mantapa ✓` appears on the Books row, and verify the record on `mantapa.servantsofknowledge.in` (delete the pilot test row afterward if testing in production).
6. **Optional Earlier-Days Audit**: Use **Check & sync earlier pre-Mantapa books → Check Mantapa first** to identify any unlogged earlier-day scans without touching manually entered Mantapa records.

---

## 7. Next Phase Roadmap

- **QA & Correction Sync**: Surface Mantapa QA status (`qa_completed`, `correction_notes`, `needs_correction`) back into OpenScribe's Review queue alongside Repub status.
- **Multi-Operator Split / Reassignment**: Allow station admins to reassign book ownership before `Finish capture` or credit multi-operator spread contributions on long volumes.
- **Station Enforcement After Offline `POST`**: Follow offline `POST /api/scanned-books` creation with an automatic `PUT` whenever `sok_portal_station_id` differs from the user's later `user_station_sessions` station.
