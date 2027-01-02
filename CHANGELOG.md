# OpenScribe Changelog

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
