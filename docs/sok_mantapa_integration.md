# SOK Mantapa (`sok-remaster`) Integration Guide & Multi-User Evaluation

OpenScribe can authenticate operators directly against **SOK Mantapa** ([ServantsOfKnowledge/sok-remaster](https://github.com/ServantsOfKnowledge/sok-remaster), live by default at `https://mantapa.servantsofknowledge.in`) and synchronize completed scans in the background—eliminating duplicate manual entry in Mantapa without slowing camera capture.

> **Companion Operational & Rollout Document:** See **[SOK OpenScribe × SOK Mantapa — Need, Design & Rollout Implementation Document](mantapa_implementation_plan.md)** ([Printable PDF](SOK_OpenScribe_Mantapa_Implementation.pdf)) for the executive problem statement, safeguards, shared-cradle SOP, and center rollout checklist.

---

## 1. Where SOK Mantapa Fits (OpenScribe vs. OpenScribe Portal vs. Mantapa)

Each system has a distinct responsibility and can run independently or together:

| System | Responsibility | Config Lock Scope |
| --- | --- | --- |
| **OpenScribe Station** (local workstation) | Camera capture (`gphoto2` / `ptp` / `mobile` / `simulated`), CV crop/deskew, QA, JP2/PDF packaging, Repub upload | `<data>/station.json` + `<data>/station.db` |
| **OpenScribe Portal** (`OpenScribe-Portal`, optional) | Fleet management across scanning centers: station enrollment, central `CENTRAL_KEYS` defaults, allowed collections, software updates | `CENTRAL_KEYS` locked when enrolled |
| **SOK Mantapa** (`sok-remaster`, optional) | Staff accounts, daily IST attendance, projects, scan station sessions, daily `scanned_books` reporting & QA status | **Local per-station** (not in `CENTRAL_KEYS`) |

Keeping `sok_portal_*` keys out of `CENTRAL_KEYS` ([openscribe/config.py](../openscribe/config.py)) ensures Mantapa integration works whether a station is **standalone** or **enrolled in OpenScribe Portal**.

---

## 2. Configuration & Endpoints

### Station Settings & Environment Variables

Defined in [openscribe/config.py](../openscribe/config.py):

- `DEFAULT_MANTAPA_URL = "https://mantapa.servantsofknowledge.in"`
- Editable `Settings` keys (saved locally in `<data>/station.json`):
  - `sok_portal_enabled` (`bool`, default `False`)
  - `sok_portal_url` (`str`, default `"https://mantapa.servantsofknowledge.in"`)
  - `sok_portal_station_id`, `sok_portal_station_name` (optional explicit Mantapa station override; blank = auto-match by `Settings.scanner`)
  - `sok_portal_project_id`, `sok_portal_project_name` (optional station default Mantapa project)
- Environment overrides (`load_settings()`):
  - `OPENSCRIBE_SOK_PORTAL_URL`: sets `sok_portal_url` (normalized via `clean_mantapa_url()`, which prepends `https://` if bare host and strips trailing `/` and `/api`) and enables integration unless `OPENSCRIBE_SOK_PORTAL_ENABLED=0`.
  - `OPENSCRIBE_SOK_PORTAL_ENABLED`: explicitly toggles `sok_portal_enabled` (works with the default URL even if `OPENSCRIBE_SOK_PORTAL_URL` is unset).

### UI Configuration

In **Station → Portal & Mantapa** (`#st-mantapa` in [openscribe/static/index.html](../openscribe/static/index.html)):
1. Check **Enable SOK Mantapa staff login & live scan-activity sync**.
2. Confirm **SOK Mantapa server URL** (prefilled with `https://mantapa.servantsofknowledge.in`).
3. Click **Load stations & projects** (requires signing in with a Mantapa email first) to choose a specific Mantapa scan station or leave **Auto-match by scanner name** active, and optionally pick a default project.
4. Click **Save** (`PUT /api/station`).

### Station REST Endpoints (`openscribe/app.py`)

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `GET /api/auth/status` | Public | Exposes `sok_portal` summary (`enabled`, `url`, station/project config) so the sign-in screen shows the **SOK Mantapa** switcher |
| `POST /api/auth/login` | Public | Accepts `{"username", "password", "provider": "auto" \| "sok_mantapa" \| "local"}` |
| `GET /api/mantapa/status` | Any signed-in agent | Returns `sok_portal` config, `pending_books` count, signed-in Mantapa operator session status |
| `GET /api/mantapa/options` | Any signed-in agent | Calls Mantapa `/api/scan-stations` + `/api/projects`, computes `auto_matched_station` |
| `POST /api/mantapa/sync` | Any signed-in agent | Runs `MantapaLink.sync_pending()` for dirty new works |
| `POST /api/mantapa/earlier-books` | Any signed-in agent | Audits pre-Mantapa books against Mantapa first (`check_only`), skipping any already entered manually (by identifier or title) and syncing only missing ones |
| `POST /api/items/{identifier}/mantapa-sync` | Any signed-in agent | Syncs a single book (`{"claim": true}` checks Mantapa for duplicates first before pushing a pre-Mantapa book) |

---

## 3. How Authentication, Attendance & Station Binding Work

Implemented in `Station.login()` ([openscribe/service.py](../openscribe/service.py)) and `MantapaLink.authenticate_and_sync_operator()` ([openscribe/mantapa_link.py](../openscribe/mantapa_link.py)):

```mermaid
flowchart TD
    A["POST /api/auth/login (email, password, provider)"] --> B{"mantapa.enabled &<br/>use_mantapa?"}
    B -- No --> L["Local / OpenScribe-Portal<br/>PBKDF2 verification"]
    B -- Yes --> C["POST mantapa/api/auth/login<br/>(marks attendance in IST)"]
    C -- "200 OK + JWT" --> D["Upsert local operators row<br/>(source='sok_mantapa', cached PBKDF2 hash)"]
    D --> E["GET /api/scan-stations -> match_mantapa_station()<br/>POST /api/user-station/select"]
    E --> F["Store sok_token + sok_user_id + sok_staff_id + station<br/>in SQLite operators & create HttpOnly cookie session"]
    F --> G["Re-queue any dirty items owned by this operator"]
    C -- "401 / 403" --> H["Record LoginThrottle failure<br/>Reject login"]
    C -- "Network error (502)" --> I{"Cached local<br/>sok_mantapa user &<br/>password matches?"}
    I -- Yes --> J["Offline sign-in from cached hash"]
    I -- No --> K["Reject login (502)"]
```

### Key Auth Details
- **Provider selection (`provider="auto"`)**:
  - Choosing **SOK Mantapa** on the sign-in screen sends `provider="sok_mantapa"`.
  - Leaving `provider="auto"` uses Mantapa when `mantapa.enabled` is true and either the username contains `@` (and isn't already a distinct non-Mantapa local/Portal operator) or no active local/Portal operator matches.
  - Choosing **Station / Portal account** sends `provider="local"` to bypass Mantapa and sign in with local or Portal credentials.
- **Role mapping**: Mantapa `admin` and `manager` roles map to OpenScribe `admin` (allowing access to **Station** settings); all other Mantapa roles (`user`, `qa`, etc.) map to OpenScribe `agent`.
- **Station matching (`match_mantapa_station`)**:
  1. Explicit `sok_portal_station_id` if configured and active on Mantapa.
  2. Exact normalized match (`re.sub(r"[^a-z0-9]", "", name.lower())`) against OpenScribe's `Settings.scanner` or its short hostname before the first dot (`ttscribe13.sok.archive.org` → `ttscribe13`).
  3. Substring match on normalized names.
  4. Once matched, calls `POST /api/user-station/select` (`{"station_id": ...}`) on Mantapa.
- **Credential & token hygiene**:
  - `operators.password_hash` stores a PBKDF2-SHA256 hash only for offline fallback.
  - `operators.sok_token` stores the Mantapa Bearer JWT in `station.db` and is explicitly excluded from `auth.public()` ([openscribe/auth.py](../openscribe/auth.py)) so it is never leaked via `/api/auth/status`, `/api/agents`, `/api/items`, or `/api/station`.

---

## 4. How Live Scan-Activity Synchronization Works

### Local State Stored per Book (`openscribe/store.py`)

Added via `ITEM_MIGRATIONS` on `items`:
- `sok_book_id`: Mantapa UUID returned by `POST /api/scanned-books` (or recovered via `GET /api/scanned-books/by-identifier/{identifier}`).
- `sok_project_id`: Per-book Mantapa project override (`BOOK_FIELDS`, editable on New Book & Details).
- `sok_synced_pages`, `sok_synced_identifier`, `sok_synced_at`, `sok_repub_pushed`, `sok_ia_pushed`, `sok_synced_stage`, `sok_dirty`, `sok_last_error`.
- `destination`: `"repub"` (Repub / Research Desk, default) or `"ia"` (Internet Archive). Switchable at creation, during **2 Review** (`ready_for_packaging`), and after **3 Package** (`packaging_completed`) right before handoff.
- Returned cleanly in API responses as `item["sok_sync"]` (including `scan_stage`, `scan_stage_label`, `destination`, `repub_pushed`, `ia_pushed`) and shown as pills on the **Books** list & **Details** view (`Mantapa ✓`, `Mantapa …` pending, `Mantapa !` error + **Sync to Mantapa** button).
- **Strict owner & cutover isolation (new works only, no historical backfill)**: When SOK Mantapa is enabled on a station, OpenScribe records `enabled_since` in `<data>/mantapa.json`. Books created **before** `enabled_since` (without an existing `sok_book_id`) **never** auto-queue or auto-sync when operators log in, touch, edit, or click **Sync pending books now**—only **new works** created from `enabled_since` onward (plus already-linked Mantapa books) sync automatically. Pre-Mantapa or local-account books can still be pushed individually only if an operator clicks **Sync to Mantapa** and confirms claiming that single book (`{"claim": true}`). Books owned by a Mantapa operator whose session expired never fall back to another user's `POST /api/scanned-books` token.

### Trigger Points & Non-Blocking Background Queue

A single daemon worker thread (`mantapa-sync` inside `MantapaLink`) drains `_pending_due` timestamps in the background, starting right when the operator captures the first spread (`scribing` with leaves captured) and updating with full page counts and scan duration when capture finishes:

| OpenScribe Action / Lifecycle State | Sync Trigger | `scan_stage` Sent to Mantapa |
| --- | --- | --- |
| Book created with 0 leaves (`identifier_assigned`) | None | Skipped until scanning starts (`pages_scanned >= 1`) |
| Scanning started (`scribing` with `leaf_count >= 1`, ongoing shots) | Background (`1.5s` initial / `4s` debounced) | `scribing` (`Scribing`) — creates the book on Mantapa automatically when capture begins |
| `Finish capture` (`finish` → `ready_for_packaging`, **2 Review**) | Immediate (`delay_s = 0`) | `review` (`In Review · Ready to package`) + total pages, `leaf_count`, `scan_seconds`, `scan_span_seconds`, `scan_minutes`, `pages_per_minute`, & bibliographic metadata |
| Review edits (`update_book`, `confirm_metadata`, retake/delete/retype, switching `destination`) | Immediate / Debounced | Keeps `pages_scanned`, timing, `destination`, and metadata current on existing `sok_book_id` |
| Packaging (`package` / `package_async` → `packaging` → `packaging_completed`, **3 Package**) | Immediate (`delay_s = 0`) | `packaging` → `packaged` (`Packaged · Ready for Repub` or `Packaged · Ready for IA`) |
| Handoff to **Repub / Research Desk** (`queue_upload`, `retry_upload`, `process_pending_online`) | Immediate (`delay_s = 0`) | `staged_repub` if offline/local, or `sent_repub` + `POST .../pushed` `{"target":"repub","pushed":true}` |
| Handoff to **Internet Archive** (`queue_upload` with `destination="ia"`) | Immediate (`delay_s = 0`) | Stages locally in `scribe_books/`, skips Repub, sends `sent_ia` + `POST .../pushed` `{"target":"ia","pushed":true}` |
| Repub QA / Retakes (`sync_repub_status` → `under_correction`, `submit_corrections`) | Immediate (`delay_s = 0`) | `under_correction` while retaking flagged leaves; returns to `sent_repub` after submission |

### Sync Execution (`MantapaLink.sync_book`)

1. **Zero-page guard**: If both `page_count < 1` and `leaf_count < 1` (book created before shooting pages), Mantapa sync skips without marking an error because `sok-remaster` rejects `pages_scanned = 0` with HTTP `400`.
2. **Payload**: Maps OpenScribe fields to Mantapa fields (`title → book_name`, `page_count → pages_scanned`, `leaf_count`, `identifier`, `creator → author`, `publisher`, `date → published_year`, `isbn`, `language`, `notes`, `ppi`, `scan_mode`, `book_width_mm`/`book_height_mm`, `scan_seconds`, `scan_span_seconds`, `scan_minutes`, `pages_per_minute`, `scan_started_at`, `scan_finished_at`, `project_id`, `station_id`, `station_name`, `material_type="book"`, `destination="repub"|"ia"`, `scribe_state`, `scan_stage`, `scan_stage_label`). *(Note: `sok-remaster`'s `PUT /api/scanned-books/{book_id}` ignores unknown keys gracefully today; persisting timing / `scan_stage` fields in Mantapa's UI requires matching columns/fields on `sok-remaster`.)*
3. **Create vs. Update & Rename safety**:
   - If `sok_book_id` is already saved, sends `PUT /api/scanned-books/{sok_book_id}` so shooting more pages or renaming an identifier updates the **existing** Mantapa row instead of creating duplicates. If Mantapa returns `404` (deleted on server), clears `sok_book_id` and re-creates.
   - If `sok_book_id` is empty, calls `POST /api/scanned-books`. On HTTP `400` (`"already exists"`), fetches the existing doc via `GET /api/scanned-books/by-identifier/{identifier}` (or `sok_synced_identifier`), binds `sok_book_id`, and `PUT`s the update.
4. **Destination handoff (`/pushed`)**:
   - When `destination == "repub"` and the book has a remote `repub_job_id` (or remote `repub_state` other than `local_queued`/`ia_staged`) and `sok_repub_pushed == 0`, calls `POST /api/scanned-books/{sok_book_id}/pushed` with `{"target": "repub", "pushed": True}`.
   - When `destination == "ia"` and `state == "upload_queued"` and `sok_ia_pushed == 0`, calls `POST /api/scanned-books/{sok_book_id}/pushed` with `{"target": "ia", "pushed": True}`.
5. **Failure & offline recovery**: Any `MantapaError` sets `sok_dirty = 1` and records `sok_last_error`. An HTTP `401` also clears the expired `sok_token` for that operator so stale tokens aren't retried blindly.

---

## 5. Multi-User & Shared-Station Evaluation

Because a physical Scribe cradle is frequently shared across shifts, reliefs, and supervisors, below is an exact evaluation of how OpenScribe + `sok-remaster` handle multiple Mantapa users on one station—and the edge cases to watch for.

### How Identity & State Are Scoped Today

- **Operator records**: Keyed by Mantapa email in `station.db.operators`; each operator has an independent `password_hash`, `sok_user_id`, `sok_staff_id`, `sok_token`, and `sok_station_id`.
- **Browser sessions**: Keyed by cookie hash in `sessions` (`SESSION_HOURS`, default 12h). Using **Switch agent** (or logging out) ends *only* the browser session (`auth.logout`), preserving `operators.sok_token` in SQLite so unattended background sync can still flush pending books.
- **Book ownership**: `create_item()` records `items.operator = actor["username"]`. Each leaf records its own `leaves.operator`, while `MantapaLink.sync_book()` selects `item["operator"]`'s cached `sok_token`—and **never** substitutes another user's token when creating a brand-new Mantapa record (`POST /api/scanned-books`), preventing wrong attribution (`scanned_by_user_id` & `scan_date`). (Only `PUT` updates/Repub handoffs on an already-created `sok_book_id` may use a `manager`/`admin` actor's token if the original owner's token expired, because Mantapa preserves the original owner and `scan_date` on `PUT`.)

### Evaluated Multi-User Issues & Constraints

#### 1. Mid-Book Handover Between Two Operators (Owner Attribution & Mantapa `403` / Block)
- **What happens**: Suppose Operator A (`role: user`) creates Book X and scans pages 1–50. Operator B (`role: user`) uses **Switch agent**, finishes pages 51–200 on Book X, edits metadata, and pushes to Repub.
- **Observed behavior**:
  - `items.operator` stays Operator A (shooting spreads adds leaves under `leaves.operator = B`, without changing `items.operator`).
  - While A's cached `sok_token` is still valid in SQLite, `sync_book()` sends updates using **A's token**, so **Mantapa credits 100% of Book X's pages to A**.
  - If A's `sok_token` expired (`401` cleared it) or A created the book without an active token:
    - If Book X was **not yet created** on Mantapa (`sok_book_id == ""`), OpenScribe refuses to create it under Operator B (`synced: False`, waiting for A to sign in) rather than wrongly crediting B.
    - If Book X **already has** `sok_book_id` and Operator B only has `user` role, `sync_book()` won't cross-post as B because `sok-remaster`'s `PUT /api/scanned-books/{book_id}` returns `403` unless the updater is the original owner or has `admin`/`manager` role. A supervisor with `manager`/`admin` role *can* `PUT`-update the existing `sok_book_id` while preserving A's credit.
- **Contrast with `/pushed`**: `sok-remaster`'s `POST /api/scanned-books/{id}/pushed` permits any user in the **same centre**, so Operator B pushing A's book to Repub works cleanly as long as the `PUT` metadata/page sync succeeded.

#### 2. Operator Moving Across Physical Scribe Stations (`user_station_sessions` Quirk)
- **What happens**: In `sok-remaster`, `POST /api/user-station/select` keeps **one active `user_station_sessions` document per `user_id`**, and `POST /api/scanned-books` reads `station_id` / `station_name` exclusively from `db.user_station_sessions` (ignoring `station_id`/`station_name` in the `POST` body!).
- **Risk**: If Operator A works offline on Station 1, walks over to Station 2 and logs in there before Station 1 regains internet and syncs A's queued book, Mantapa switches A's active station session to Station 2—so when Station 1 later runs `POST /api/scanned-books`, Mantapa stamps the new record with **Station 2**.
- **Workaround / Mitigation**: Avoid leaving uncreated (`sok_book_id == ""`) dirty books offline before moving to another station; subsequent `PUT /api/scanned-books/{id}` calls *do* write Station 1's `station_id`/`station_name` into Mantapa (`PUT` honors body `station_id`), or an admin can click **Sync to Mantapa** once online. *(Wait: two different operators alternating on **one** station do NOT collide here because `user_station_sessions` is per `user_id`.)*

#### 3. Shared Browser Without Clicking **Switch agent**
- **What happens**: OpenScribe keeps a single signed-in cookie per browser (`12h` default). If Operator A leaves the station and Operator B starts scanning a new book without clicking **Switch agent**, OpenScribe creates the book under A's username, skips B's Mantapa attendance login, and attributes all pages to A in Mantapa.
- **Operational Practice**: Always click **Switch agent** (header) at shift handoff; optionally lower **Sign-in length (`session_hours`)** on shared stations.

#### 4. Token Lifetime, Logout Retention, and Offline Suspension Edge Cases
- **Logout leaves `sok_token` cached**: `POST /api/auth/logout` clears the browser cookie session, not `operators.sok_token`. That enables background retries right after a user signs out, but also means another local user or admin updating A's book reuses A's cached Mantapa JWT until it expires.
- **Token expiry recovery scope**: When Operator A signs back in (`authenticate_and_sync_operator`), OpenScribe automatically re-queues dirty items where `item["operator"] == A` (when the background worker is active). Dirty books belonging to *other* offline operators wait for those operators to log in or for a `manager`/`admin` to trigger **Sync pending** (`POST /api/mantapa/sync`).
- **Offline suspension / password rotation**: While a station has no internet access, cached PBKDF2 `password_hash` allows previously logged-in Mantapa staff to unlock the station offline. Revocation or password change takes effect immediately once Mantapa is reachable (`401`/`403` rejects login).

#### 5. Coexistence with `OpenScribe-Portal`
- **Hidden in `Station → Agents`**: While `portal.enrolled` is `True`, `Station.list_agents()` filters to `op["source"] == "portal"`, so Mantapa users can sign in and scan normally but won't appear in the Portal-managed Agents list.
- **Agent pruning safety**: `PortalLink._sync_agents()` only deactivates stale `source == "portal"` rows, never `source == "sok_mantapa"`.
- **Same email in both OpenScribe-Portal and SOK Mantapa**: `provider="auto"` prefers the existing Portal row unless the operator picks **SOK Mantapa** on the login switcher. Explicitly signing in via Mantapa flips that row's `source` to `"sok_mantapa"` (and subsequent Portal sync flips `source` back to `"portal"` while retaining `sok_*` columns). Best practice is to pick one primary login source per station if both use the exact same emails.

### Recommended Practices & Candidate Future Enhancements

- **Current best practices for multi-operator centers**:
  1. Treat **Switch agent** as part of shift handoff (and use `session_hours` matching shift length, e.g. `8` hours).
  2. Have supervisors hold `manager` or `admin` role in Mantapa so **Sync pending** / **Sync to Mantapa** never hits `403` when finishing or cleaning up another operator's unfinished book.
  3. On `Switch agent`, prefer completing/closing the previous book first (`Finish capture`) rather than splitting a single book across two non-manager `user` logins.
- **Potential future enhancements** (if multi-operator handoffs on one book become common):
  1. In `MantapaLink.sync_book()`, follow up a newly created `POST /api/scanned-books` with an immediate `PUT` whenever `station_id` from `_bind_station` disagrees with `user_station_sessions` (e.g., cached offline backlog synced after moving stations).
  2. Track active Mantapa station attribution or allow a station admin to reassign `items.operator` (`POST /api/items/{id}/reassign-operator`) before syncing to Mantapa, or maintain a dedicated station-level `manager` sync token in Mantapa for cross-operator updates.
  3. Auto-clear stale `sok_token` on `logout` once all books owned by that operator have `sok_dirty == 0`.

---

## 6. Testing Locally

### Option A: Isolated Live Test Against `https://mantapa.servantsofknowledge.in` (Simulated Cameras)

```bash
cd /Users/omshivaprakash/Claude/Projects/OpenScribe
OPENSCRIBE_DATA=/tmp/openscribe-mantapa-test \
OPENSCRIBE_PORT=8090 \
OPENSCRIBE_SOK_PORTAL_ENABLED=1 \
python3 -m openscribe
```

Open `http://127.0.0.1:8090`, create the initial local admin under **Run on its own**, then sign out and use **SOK Mantapa** on the sign-in screen. Remove `/tmp/openscribe-mantapa-test` when done.

### Option B: Offline Simulated Test Suite (No Production Writes)

```bash
cd /Users/omshivaprakash/Claude/Projects/OpenScribe
python3 -m pytest -v tests/test_mantapa_link.py
```

Covers UI toggles, URL/env normalization, role mapping, attendance + station bind, live create/update/rename/Repub-push lifecycle, duplicate-identifier recovery, offline fallback + catch-up sync, background debounced coalescing, token hygiene, and coexistence with `OpenScribe-Portal` agent pruning using an in-process mock `sok-remaster` backend.
