# Server Archive Sync, Sequential Packaging & Multi-Tier Backups

**Release:** `v0.4.3 · Takshashila` · [Sync/QA/Repub Workflow](sync_qa_and_correction_workflow.md) · [CHANGELOG](../CHANGELOG.md)

OpenScribe supports **IA Standard (`<identifier>_jp2.zip` + `<identifier>_orig_jp2.tar`)** (and optional Legacy 3-ZIP) packaging, sequential 1-book-at-a-time pipeline queueing (`archive_pipeline_concurrency = 1`), async resumable chunked synchronization (`?async=1`) from capture stations to **OpenScribe-Portal**, multi-tier server storage replication (**Primary**, **Secondary**, **Tertiary**), **verified safe local cleanup**, and **Repub Source/Derived Catalog Conversion** (`#/system`).

---

## 1. End-to-End Preservation Flow

1. **Continuous Capture (`OpenScribe` station)**
   - Operators capture spreads normally; untouched camera files live under `data/items/<item_uuid>/raw/`, cropped derivatives in `capture/`, and background JP2s in `jp2/`.
2. **Sequential Packaging (`auto_package_on_finish`, `archive_pipeline_concurrency = 1`)**
   - When enabled (**Station → Packaging & Repub** or centrally in **Portal → Station → Settings**), clicking **Finish** checks QC and queues packaging/sync sequentially (1 book at a time by default so low-disk stations never saturate disk) so the operator can begin the next book without waiting.
   - `build_package()` produces (`ia_jp2` default, ~70% smaller):
     - `<identifier>_jp2.zip` (`ZIP_STORED` of `<id>_jp2/0000.jp2`… + `scandata.json`)
     - `<identifier>_orig_jp2.tar` (`<id>_orig_jp2/<id>_orig_0000.jp2`… uncropped JP2 originals)
     - `<identifier>_meta.xml`, `<identifier>_checksums.json`, `<identifier>_status_history.log` (+ optional `.pdf`, `_hocr.html.gz`, `_djvu.txt`; or legacy `_preimage.zip` + `_cropped.zip` + `_orig_raw.zip` when `archive_format = "legacy_3zip"`).
3. **Async Resumable Chunked Sync to Portal (`ArchiveSyncWorker`)**
   - Stations enrolled with OpenScribe-Portal upload each deliverable in **4 MiB resumable chunks** authenticated by the station Bearer token:
     - `POST /api/station/archive/init` (checks already-synced hash or returns byte `offset` to resume an interrupted upload)
     - `PUT /api/station/archive/chunk/{upload_id}?offset=...`
     - `POST /api/station/archive/commit/{upload_id}?async=1` (`202 Accepted` job polled via `/api/station/archive/jobs/{job_id}` to verify SHA-256 on server, write atomically, replicate across active storage folders, and update `.archive_manifest.json` without reverse-proxy timeouts)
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
     1. Local deliverables (`_jp2.zip` + `_orig_jp2.tar` or legacy `_preimage.zip` + `_orig_raw.zip`), `_meta.xml`, and `_checksums.json` exist and pass local SHA-256 verification.
     2. A **live** Portal verification call (`POST /api/station/archive/verify?async=1`) proves that active required Portal storage tiers (`primary_dir`, and optional backup tiers unless `require_all_backups_before_delete` allows Primary-verified station cleanup) currently hold matching files with intact SHA-256 digests on disk.
     3. Every blocked attempt, verification result, and deletion is recorded permanently in both Station `archive_sync_log` and Portal `archive_sync_logs` (`#/system` and `#/books/...`).

> **Release Note (`v0.4.3 · Takshashila`):** Added sequential pipeline concurrency control (`archive_pipeline_concurrency=1`), async `?async=1` commit/verify job polling, live `server_archive_books` reconciliation on sync, missing-package recovery reset, and Portal's **Repub Source / Derived Catalog Converter (`#/system`)**. See [CHANGELOG.md](../CHANGELOG.md).
