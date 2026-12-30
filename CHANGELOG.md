# OpenScribe Changelog

## v0.4.0 · Takshashila
- **Impromptu Auto-Packaging (`auto_package_on_finish`)**: Immediately builds `_preimage.zip` and `<id>_orig_raw.zip` (`ZIP_STORED` untouched raw JPEGs) in the background on Finish so operators can immediately start scanning the next book.
- **Capture-Priority Concurrency Optimization**: Isolated capture/preview pools, adaptive packaging worker throttling while scribing, and chunk-level yielding in `ArchiveSyncWorker`.
- **Resumable Portal Archive Sync & Verified Safe Cleanup**: Chunked 4 MiB resumable HTTP uploads to Portal (`openscribe/archive_sync.py`), strict local + live server SHA-256 verification before `raw_only` or `full_local` local cleanup (`POST /api/items/{id}/prune`), and `archive_sync_log` auditing.
- **Fleet Maintenance Pause Compliance**: Stations receive Portal Maintenance Pause notifications on sync, acknowledge `maintenance_paused` immediately, block conflicting capture/package/sync/prune calls cleanly (`503`), and resume partial uploads from exact byte offset once maintenance lifts.
- **Clear Current vs. Upcoming Version Tracking**: `updater.py` reads release labels (`vX.Y.Z · Codename`) and commits-ahead counts from both local source and remote git/GitHub branches.
- **Documentation**: Added [Server Archive & Maintenance Admin Guide](docs/server_archive_admin_guide.md) and [SOK_OpenScribe_Server_Archive_Admin_Guide.pdf](docs/SOK_OpenScribe_Server_Archive_Admin_Guide.pdf).

## v0.3.0 · Nalanda
- UUID item workspace layout & migration, Title-first Unicode transliterated IA identifiers, continuous scanning background pipeline, SOK Mantapa authentication & live stage sync, USB camera serial rebinding, turnkey `.deb` / `.dmg` / `.exe` / wheel installers, and PDF guides bundle.
