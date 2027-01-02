# SOK OpenScribe Server Archive, Multi-Tier Backups & Maintenance Admin Guide

**Publisher:** Servants of Knowledge (`servantsofknowledge.in`) · **Release:** `v0.4.3 · Takshashila`

This administrator manual covers storage architecture (`_jp2.zip` + `_orig_jp2.tar` IA Standard vs legacy), configuring **Primary / Secondary / Tertiary** archive folders on OpenScribe-Portal, sequential background packaging (`archive_pipeline_concurrency`), async commit/verify polling, converting legacy 3-ZIP and external **Repub Source/Derived** catalogs on Portal (`#/system`), monitoring active backend work, pausing the fleet in **Maintenance Mode**, and running pre-production stress tests.

---

## 1. Storage Architecture & Folder Hierarchy

OpenScribe separates fast local station capture from durable multi-tier server preservation:

| Location | Contents | Purpose |
| --- | --- | --- |
| Station `<data>/items/<item_uuid>/raw/` | Untouched camera JPEGs | Masters packaged into `<id>_orig_jp2.tar` (default `ia_jp2`) or `<id>_orig_raw.zip` (`legacy_3zip`) |
| Station `<data>/items/<item_uuid>/package/` | `<id>_jp2.zip`, `<id>_orig_jp2.tar` (or legacy 3-ZIPs), `_meta.xml`, `_checksums.json`, optional PDF/hOCR | Archival deliverable bundle queued sequentially (`archive_pipeline_concurrency=1`) for Portal sync |
| Portal **Primary Folder** | `<primary>/<center>/<station>/<item_uuid>/` | Active NAS / RAID volume holding verified deliverables + `.archive_manifest.json` |
| Portal **Secondary Backup** | `<secondary>/<center>/<station>/<item_uuid>/` | Local independent backup array / hot-swap enclosure (optional before station prune) |
| Portal **Tertiary Backup** | `<tertiary>/<center>/<station>/<item_uuid>/` | Offsite / cold-storage mount |

### Configuring Storage Folders on Portal (`#/system`)
1. Sign in to OpenScribe-Portal as an **Admin** and open **System & Settings (`#/system`)**.
2. Under **Archive Storage & Backup Folders**, enter absolute paths for:
   - **Primary Archive Folder** (required — defaults to `<portal-data>/archive`)
   - **Secondary Backup Folder** (optional, e.g. `/mnt/backup1/openscribe`)
   - **Tertiary Backup Folder** (optional, e.g. `/mnt/offsite/openscribe`)
3. Keep **Require Primary AND all configured Backup folders verified with matching SHA-256 before a station may prune local files** checked.
4. Click **Save storage folders**. Portal tests creation + write permissions on each mount and displays free disk capacity.
5. Whenever you attach a new backup drive later, click **Replicate missing backups** (`POST /api/archive/replicate`) to backfill missing or stale files from Primary with full SHA-256 verification.

---

## 2. Station Performance QA & Capture-Priority Optimization

When **Auto-package on Finish** (`auto_package_on_finish`), **`_orig_raw.zip`** (`include_orig_raw_zip`), and **Auto-sync to Portal** (`archive_sync_enabled`) are enabled, an operator finishes Book A and immediately starts shooting Book B while Book A packages and uploads in the background.

### Measured Capture Latency Under Heavy Background Load
Benchmarked across 3000×2000 28-leaf simulated high-res spreads with concurrent un-cached JP2 conversion, `ZIP_STORED` assembly (`_preimage.zip` + `_orig_raw.zip`), SHA-256 hashing, and chunked Portal upload:
- **Solo Capture (idle background):** `p50 = 167 ms`, `p95 = 224 ms`
- **With Heavy Contended Background Package + Sync:** `p50 = 187 ms`, `p95 = 271 ms` (`0` errors)
- **Normal Production (`background_jp2 = true`):** per-leaf JP2s convert during capture pauses, keeping `p50` under `~105–170 ms`.

### Built-In Station Protections (Zero-Degradation Design)
1. **Isolated Pools:** Foreground captures execute on `_capture_pool` (2 workers) and crops/thumbnails on `_proc_pool`, never queuing behind JP2, OCR, or packaging pools.
2. **Active-Capture Priority Yielding:** `Station.is_capturing()` signals both `build_package()` (during ZIP assembly / JP2 jobs) and `ArchiveSyncWorker` (between 4 MiB upload chunks) to yield cleanly whenever a camera shot is in flight or just completed.
3. **Adaptive Packaging Threads:** When another book is actively in `scribing` state, background `package_async()` caps its worker threads (`max(1, min(2, workers // 2))`) so active crop/capture threads never starve on 4-core capture PCs.
4. **Immutable Digest Reuse:** `ArchiveSyncWorker` reuses verified hashes already written into `_checksums.json`, avoiding redundant full-file re-reads before upload.

---

## 3. Monitoring Backend Work Before Maintenance

Never unmount disks or restart Portal blindly while stations are committing multi-hundred-MB ZIPs.

1. Open **System & Settings (`#/system`) → Backend Work Monitor & Maintenance Pause**.
2. Inspect the live indicator (auto-refreshes every 3 seconds):
   - **`Idle · Safe for maintenance` (green):** `0` uploads, `0` replications, and `0` verifications running.
   - **`Busy · N active job(s)` (amber):** Shows every active operation (`upload`, `replicate`, `verify`), exact stage (`receiving_chunks`, `verifying_sha256`, `writing_primary`, `writing_secondary`, `writing_tertiary`), station name, book identifier, percentage, and elapsed seconds.

---

## 4. Fleet Maintenance Pause Mode (Server + Stations)

To perform Portal upgrades, database maintenance, or backup disk swaps without corrupting transfers or losing operator scans:

1. In Portal **System & Settings (`#/system`)**, enter a **Maintenance reason** (e.g., `Backup drive replacement — back in 15 min`) and click **Pause stations & backend for maintenance** (`PUT /api/maintenance`).
2. **What happens automatically:**
   - All Portal `/api/station/archive/*` write/commit/verify requests and `/api/archive/replicate` immediately return **`503 Service Unavailable`**. Any interrupted chunked upload preserves its staged bytes on server disk (`archive_staging/`) so zero bandwidth is wasted.
   - Every station receives `"maintenance": {"enabled": true, ...}` on its 30s heartbeat (`POST /api/station/sync`) and reports back `maintenance_paused: true` to Portal (`X / Y online stations paused`).
   - Stations display a prominent amber **Portal Maintenance Pause Active** banner, cleanly pause camera shooting, finishing, packaging, archiving, and pruning until maintenance clears, and hold `archive_sync_state = "paused_maintenance"` without marking books as failed.
3. Wait until **Active Backend Operations = 0** and all online stations show **paused**, then perform your maintenance.
4. Click **Resume fleet (End Maintenance)**. On the next station sync (or immediately when operators click **Check status now**), stations clear the banner, `ArchiveSyncWorker` wakes automatically, and partial chunked uploads **resume from exact byte `offset`**.

---

## 5. Pre-Production Server Stress Test

Before onboarding multiple scanning stations onto a new server or NAS mount, run the bundled concurrency stress harness inside the `OpenScribe-Portal` repository:

```bash
python scripts/stress_test_archive.py \
  --stations 12 \
  --files-per-station 3 \
  --size-mb 4 \
  --chunk-kb 512
```

Verify:
- `"ok": true`
- `"errors": []` and zero SQLite lock failures (Portal enforces Uvicorn `--workers 1` with SQLite WAL + `busy_timeout=10000`)
- `"final_active_ops": 0` and full SHA-256 verification across Primary, Secondary, and Tertiary folders.

---

## 6. Verified Local Cleanup & Audit Trail

- Stations cannot execute **`Prune raw masters` (`raw_only`)** or **`Clean all local files` (`full_local`)** unless local checksums pass **and** a live Portal `POST /api/station/archive/verify` confirms Primary + every enabled Backup folder currently match on disk.
- Every init, resume, commit, replication, blocked prune, and completed prune is permanently recorded in:
  - **Portal:** `archive_sync_logs` (viewable in `#/system` and `#/books/<station>/<identifier>`) and `external_catalog` (Repub Source/Derived audit log under `#/system` → Repub Converter)
  - **Station:** `archive_sync_log` inside `station.db` (viewable on **Book → Output → Audit log**)

---

## 7. Release Documentation Note

- **`v0.4.3 · Takshashila`:** Sequential pipeline (`archive_pipeline_concurrency=1`), async `?async=1` commit/verify polling, live `server_archive_books` sync reconciliation, missing-package reset, and Portal **Repub Source/Derived Catalog Converter** (`#/system`).
- **`v0.4.2 · Takshashila`:** Switched default deliverables to `_jp2.zip` + `_orig_jp2.tar`, added 1-click **Convert Legacy → IA JP2**, per-station storage table & backup calculator, Final QA + server PDF/OCR extraction, and Primary-only station cleanup option.
- **`v0.4.0–0.4.1 · Takshashila`:** Resumable chunked archive sync, multi-tier backup replication, live work monitor, Fleet Maintenance Pause, and stress harness.
