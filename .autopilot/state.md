# Autopilot state: OpenScribe

## Last run
- 2026-10-07, first run. Triggered by Om: retest the POC, apply the roadmap, place station vs book
  settings properly, rework the flow.

## Project conventions
- Type: Python FastAPI app + single-file HTML/JS UI (no build step), SQLite store.
- Test: `pip install -r requirements.txt -r requirements-dev.txt && pytest` (27 tests).
- Browser check: drive the UI with Playwright against `uvicorn openscribe.app:create_app --factory`
  with `OPENSCRIBE_DATA` pointing at a scratch folder and `OPENSCRIBE_CONFIG=/nonexistent.json`.
- Commits are authored as Omshivaprakash <omshivaprakash@users.noreply.github.com>, with no
  assistant or tool attribution lines (Om's instruction, 2026-10-07).
- UI style follows research.servantsofknowledge.in (white, Inter, #171717, 8 px radius, SOK logo).
- Package layout must keep matching the sample preimage (JP2s + scandata.json at the zip root).

## Do not touch
- (none set yet)

## Baseline found this run
- All 5 tests failed on main (5fefd5c): `Station._add_leaf` indexed `settings.default_rotation`,
  which had become a method. Every Shoot press crashed.
- "Station Settings" was a tab inside each book and threw a ReferenceError (`stationSettingsTab`
  undefined). Settings were written to `./openscribe.json` in the current working directory.
- Raw state-change buttons let a book jump to packaging or back to identifier_assigned with no
  checks; their handler overwrote the UI config with the item.
- UI called `/api/config/camera-backend` (does not exist) and sent `{ports}` to an endpoint that
  expects `{cameras}`.
- PTP driver fell back to `gphoto2 --get-all-files` into one filename after a failed capture, which
  could save an old photo from the card as the page.
- Docker could not build: `.dockerignore` excluded `*.py` and `requirements*.txt`;
  `libgl1-mesa-glx` is gone from current Debian; the gphoto2 CLI was not installed; and
  `python -m openscribe` bound 127.0.0.1, so the container was unreachable from the host.
- `__pycache__` and `.DS_Store` files were committed.
- `openscribe/processor.py` has no callers.

## Changed this run
- `openscribe/config.py`: settings split by scope. Station settings validated, saved atomically to
  `<data>/station.json`, partial updates roll back on error, legacy seed files migrate.
  `book_defaults` holds what a new book starts from.
- `openscribe/store.py`: book columns ppi, publisher, date, volume, isbn, notes, with a migration for
  existing databases; `update_item`.
- `openscribe/service.py`: rotation from the station camera binding; `update_book` (locked after
  packaging); `reopen` replaces free-form state changes; background JP2 conversion after each shot
  and retake; cached upright full-resolution image for the magnifier; QC warning for a Color Card
  mid-book.
- `openscribe/packager.py`: reuses fresh background JP2s, converts only missing or stale ones;
  atomic JP2 writes; book ppi in scandata and `_meta.xml`; publisher, date, volume, isbn in `_meta.xml`.
- `openscribe/app.py`: routes grouped by scope (`/api/station`, `/api/items/{id}`, leaves);
  `PATCH /api/items/{id}`, `/reopen`; `/state` removed.
- `openscribe/cameras/`: `camera_for` shared by the rig and the test shot; PTP fallback removed;
  HTTP camera on urllib (requests was not a dependency); gphoto2 auto-detect cached 5 s.
- `openscribe/static/index.html`: rewritten. Header nav Books | Station; Station page with
  Identity, Cameras (per-role binding, detect, test shot), Packaging, Page-type rules, New book
  defaults, Collection sets; book page with step bar, QC notices, Capture | Pages | Details tabs.
- Docker: `.dockerignore`, `Dockerfile`, `docker-compose.yml` fixed; `OPENSCRIBE_HOST`/`PORT`.
- `tests/test_settings.py` added (22 tests); `tests/test_flow.py` updated.
- Docs: `README.md`, `docs/README.md` rewritten.

## Verified
- 27 tests pass. Headless-browser drive of station page, new book, shoot, insert, magnifier,
  keyboard retype and retake, Pages, Details, finish, package, reopen, repackage, send: all pass,
  no console errors except the deliberate refused save.
- NOT verified: Docker image build (no Docker daemon in this environment); real cameras.

## Open proposals: needs your call (Tier B)
1. Remove `openscribe/processor.py`. It is unused; Repub does crop, deskew and dewarp.
2. RAW+JPEG cameras: gphoto2 `--filename shot.jpg` would put both files on one name. Either
   require JPEG-only (current docs) or capture to a folder and pick the JPEG.
3. No authentication. Fine on 127.0.0.1, but the Docker setup listens on 0.0.0.0, so anyone on
   the LAN could change station settings. Add a station PIN or keep it LAN-isolated.
4. Repub client: replace `OutboxClient`; need the submit call, payload and status mapping
   (repub_state values) from the Repub repo or Om.
5. Collection sets are edited in a JSON file; consider an editor on the Station page, and add
   `vijaya-evening-college` once its collection string is known.
6. Page type list is provisional; replace with Scribe3's full menu when Om sends it.
7. `upright/` magnifier cache is never cleaned; delete it after upload_queued.
8. Corrections round trip from Repub (REPLACE leaves) is not built yet.

## Flags (Tier C)
- Pushing to GitHub is refused from this session: the Claude GitHub App is not installed for
  ServantsOfKnowledge. Commits are local until Om pushes or installs the app.

## Summary
First run. Main was broken (every shot crashed) and Docker could not build. Fixed both, split
settings into station (Station page, `station.json`) and book (Details tab, database), replaced raw
state buttons with Finish, Reopen, Package and Send actions, and added background JP2 conversion.
27 tests and a full browser drive pass. Docker build and real cameras are still unverified.
