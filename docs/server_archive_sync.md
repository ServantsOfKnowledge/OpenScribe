# Server Archive Sync, Auto-Packaging & Multi-Tier Backups

OpenScribe supports automated background packaging on book completion, archival preservation of untouched raw masters (`<identifier>_orig_raw.zip`), resumable chunked synchronization from capture stations to **OpenScribe-Portal**, multi-tier server storage replication (**Primary**, **Secondary**, **Tertiary**), and **verified safe local cleanup** with end-to-end audit logging.

---

## 1. End-to-End Preservation Flow

1. **Continuous Capture (`OpenScribe` station)**
   - Operators capture spreads normally; untouched camera files live under `data/items/<item_uuid>/raw/`, cropped derivatives in `capture/`, and background JP2s in `jp2/`.
2. **Impromptu Background Packaging (`auto_package_on_finish`)**
   - When enabled (**Station → Packaging & Repub** or centrally in **Portal → Station → Settings**), clicking **Finish** checks QC and immediately starts background packaging (`package_async`) so the operator can begin the next book without waiting.
   - `build_package()` produces:
     - `<identifier>_preimage.zip` (`ZIP_STORED` of `0000.jp2`… + `scandata.json`)
     - `<identifier>_orig_raw.zip` (`ZIP_STORED` of untouched `raw/` camera masters when `include_orig_raw_zip = true`)
     - `<identifier>_meta.xml`
     - `<identifier>_checksums.json` (MD5 / SHA-1 / SHA-256 / CRC32 for deliverables, ZIP members, and untouched raw members)
     - `<identifier>_status_history.log` + optional `<identifier>.pdf`, `_hocr.html.gz`, `_djvu.txt`
3. **Resumable Chunked Sync to Portal (`ArchiveSyncWorker`)**
   - Stations enrolled with OpenScribe-Portal upload each deliverable in **4 MiB resumable chunks** authenticated by the station Bearer token:
     - `POST /api/station/archive/init` (checks already-synced hash or returns byte `offset` to resume an interrupted upload)
     - `PUT /api/station/archive/chunk/{upload_id}?offset=...`
     - `POST /api/station/archive/commit/{upload_id}` (verifies SHA-256 on server, writes atomically via temp file + `fsync` + `os.replace`, re-hashes written files across all configured server storage folders, and updates `.archive_manifest.json`)
4. **Portal Server Multi-Tier Storage (`Admin → System & Settings`)**
   - Admins configure up to three distinct storage paths:
     - **Primary Archive Folder** (`primary_dir`) — active fast NAS/RAID volume (`<folder>/<center>/<station>/<item_uuid>/`)
     - **Secondary Backup Folder** (`secondary_dir`, optional) — local secondary RAID / USB bay / backup mount
     - **Tertiary Backup Folder** (`tertiary_dir`, optional) — offsite / cold-storage mount
   - Portal verifies writability and reports free space per folder.
   - Adding a new backup drive later? Click **Replicate missing backups** (`POST /api/archive/replicate`) to backfill missing or stale copies from Primary with full SHA-256 verification.
5. **Verified Safe Cleanup / Delete on Station (`POST /api/items/{id}/prune`)**
   - From **Book → Output → Portal Archive Sync & Verified Cleanup**:
     - **Prune raw masters (`raw_only`)**: deletes only `raw/`, `originals/`, and `jp2/` while keeping `package/` deliverables intact.
     - **Clean all local files (`full_local`)**: frees all image & package directories while keeping the SQLite metadata record and audit logs.
   - **Zero-Data-Loss Guardrails:** Cleanup is strictly **blocked (`409`)** unless:
     1. Local `_preimage.zip`, `_meta.xml`, `_checksums.json`, and (when raw exists) `_orig_raw.zip` exist and pass local SHA-256 verification.
     2. A **live** Portal verification call (`POST /api/station/archive/verify`) proves that Primary **and all configured Secondary/Tertiary backup folders** currently contain matching files with intact SHA-256 digests on disk.
     3. Every blocked attempt, verification result, and deletion is recorded permanently in both Station `archive_sync_log` and Portal `archive_sync_logs` (`#/system` and `#/books/...`).
