# OpenScribe Changelog

## v0.4.3 · Takshashila
- **Sequential Package / Sync / Prune Pipeline (`archive_pipeline_concurrency`)**: Packages, uploads, verifies, and safely prunes **1 book at a time by default** (configurable centrally/locally by admins) so low-disk stations never stall or run out of space.
- **Packaging State Guard & Missing-Package Recovery**: Revisiting a packaging book preserves active `package_job` status and locks conflicting edits; removing unpruned local ZIPs cleanly resets `ready_for_packaging` and clears false server-sync state.
- **Async `?async=1` Archive Commit/Verify Polling & Live Server Reconciliation**: Multi-GB uploads poll background commit/verify jobs instead of timing out reverse proxies, while station boot and `POST /api/station/sync` reconcile live `server_archive_books` counts.
- **Fast `Pages` View, Thumbnail Caching & Retakes Cap**: Single-pass `get_item` metadata refresh, batched leaf queries, immutable `Cache-Control` thumbnails, paginated `Pages` table rendering, Station **Retakes & Redundant Copies Cleanup**, and 1-retake cap per leaf.
- **Beginning-First Page-Number Repair**: Consensus pagination repair prioritizes low beginning offsets (`page 1` near start of book instead of stray mid-book hits) with 1-click **Start p. 1 from beginning** in Capture & Review.
- **Responsive Popover Header & Mobile Layout**: `ResizeObserver`-driven popover **Menu** drawer (`#stationNavMenu`) and overflow-safe layouts across mobile and desktop viewports (`360px`+).
- **Repub & Release Documentation Sync**: Updated [Sync/QA/Correction Workflow](docs/sync_qa_and_correction_workflow.md), [Server Archive Admin Guide](docs/server_archive_admin_guide.md), [Handbook](docs/openscribe_handbook.md), `/guide`, and `/handbook` for `v0.4.3 · Takshashila`.

## v0.4.2 · Takshashila
- **Internet Archive Standard Archive Format (`<id>_orig_jp2.tar` + `<id>_jp2.zip`)**: Switched default packaging to `<id>_jp2.zip` (`<id>_jp2/0000.jp2`… + `scandata.json`) and `<id>_orig_jp2.tar` (`<id>_orig_jp2/<id>_orig_NNNN.jp2`), saving ~70% station disk and upload bandwidth (with Legacy 3-ZIP option still available).
- **Convert Existing Legacy Packages to IA JP2**: Added station-wide (`POST /api/archive/convert-legacy`) and per-book (`POST /api/items/{id}/convert-ia-jp2`) converters plus UI buttons to convert existing legacy 3-ZIP books to IA JP2 and free station disk safely.
- **Station Disk & Undo Optimizations**: Surgical leaf `.undo/` checkpoints cleared on Finish/Package, capped quality-85 `upright/` cache cleared on Finish/Package/Prune, and compacted `<=1600px` `retakes/` history removed on Package/Push/Prune and startup sweeps.
- **Minimal Scan & QA UI + Parallel Crop + Page-Number Repair**: Compact 1-line Capture header, auto OS fullscreen, QA thumbnail strip, parallel chunked edge detection & laser crop with live leaf/page progress + Stop button, Cover p.1 numbering, and 1-click existing-book pagination repair.

## v0.4.1 · Takshashila
- **Pause & Quiesce Before Update/Restart**: Stations automatically pause new captures, packaging, and uploads and wait for active camera shots, processing/JP2/packaging tasks, and chunked archive uploads to drain before pulling updates or restarting.
- **Tag-Safe Updater & Clean Restarts**: Force-syncs moved upstream release tags (`--force --tags`, pull `--no-tags`) so re-tagged releases never fail with `would clobber existing tag`, fixes standalone package update errors, and reconciles stale `update_state.json` on boot.
- **CI Packaging & SemVer Bump Tooling**: Added `python-multipart` and `pythonpath` test config so cross-platform builds stay green, plus `scripts/bump-version.py` for clean patch/minor/major releases (`0.4.1`, `0.4.2`, ...).

## v0.4.0 · Takshashila
- **Impromptu Auto-Packaging (`auto_package_on_finish`)**: Immediately builds `_preimage.zip` and `<id>_orig_raw.zip` (`ZIP_STORED` untouched raw JPEGs) in the background on Finish so operators can immediately start scanning the next book.
- **Capture-Priority Concurrency Optimization**: Isolated capture/preview pools, adaptive packaging worker throttling while scribing, and chunk-level yielding in `ArchiveSyncWorker`.
- **Resumable Portal Archive Sync & Verified Safe Cleanup**: Chunked 4 MiB resumable HTTP uploads to Portal (`openscribe/archive_sync.py`), strict local + live server SHA-256 verification before `raw_only` or `full_local` local cleanup (`POST /api/items/{id}/prune`), and `archive_sync_log` auditing.
- **Fleet Maintenance Pause Compliance**: Stations receive Portal Maintenance Pause notifications on sync, acknowledge `maintenance_paused` immediately, block conflicting capture/package/sync/prune calls cleanly (`503`), and resume partial uploads from exact byte offset once maintenance lifts.
- **Clear Current vs. Upcoming Version Tracking**: `updater.py` reads release labels (`vX.Y.Z · Codename`) and commits-ahead counts from both local source and remote git/GitHub branches.
- **Documentation**: Added [Server Archive & Maintenance Admin Guide](docs/server_archive_admin_guide.md) and [SOK_OpenScribe_Server_Archive_Admin_Guide.pdf](docs/SOK_OpenScribe_Server_Archive_Admin_Guide.pdf).

## v0.3.0 · Nalanda
- UUID item workspace layout & migration, Title-first Unicode transliterated IA identifiers, continuous scanning background pipeline, SOK Mantapa authentication & live stage sync, USB camera serial rebinding, turnkey `.deb` / `.dmg` / `.exe` / wheel installers, and PDF guides bundle.
