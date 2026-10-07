# Autopilot state: OpenScribe

## Last run
- 2026-10-07, third pass: central portal. Om: the Scribe3 screenshots call for a central admin portal for
  many users and stations, with the station as the client doing cameras and scanning. Decisions (Om, via
  questions): stations work offline; stations send packages to Repub and the portal tracks status; the
  portal controls collection sets, identity and rules, and packaging (cameras stay local); the portal
  lives in a separate repo (`openscribe-portal`, built locally because this session cannot create repos).

## Second pass
- 2026-10-07: scan-agent sign-in. Om's direction: work on what this app
  uses first, then integrate with Repub; keep processor.py; add a login for each station with
  different scan agents.

## Earlier runs
- 2026-10-07, first run. Triggered by Om: retest the POC, apply the roadmap, place station vs book
  settings properly, rework the flow.

## Project conventions
- Type: Python FastAPI app + single-file HTML/JS UI (no build step), SQLite store.
- Test: `pip install -r requirements.txt -r requirements-dev.txt && pytest` (27 tests).
- Browser check: drive the UI with Playwright against `uvicorn openscribe.app:create_app --factory`
  with `OPENSCRIBE_DATA` pointing at a scratch folder and `OPENSCRIBE_CONFIG=/nonexistent.json`.
- Commits are authored as Omshivaprakash <omshivaprakash@gmail.com>, with no
  assistant or tool attribution lines (Om's instruction, 2026-10-07).
- UI style follows research.servantsofknowledge.in (white, Inter, #171717, 8 px radius, SOK logo).
- Package layout must keep matching the sample preimage (JP2s + scandata.json at the zip root).

## Do not touch
- `openscribe/processor.py`: keep it (Om, 2026-10-07: "might be needed"), even though nothing calls it yet.

## Direction from Om
- Order of work: finish what the station app itself needs, then integrate with Repub.
- Architecture: central portal (separate repo) + station client. Portal: centers, stations, people,
  collection sets, central settings, book tracking. Station: cameras, scanning, offline-capable.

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

## Changed in the second pass (sign-in)
- `openscribe/auth.py` (new): PBKDF2-SHA256 password hashes, hashed session tokens, username and
  password rules, login throttle (5 failures in 5 min lock a username for 60 s).
- `openscribe/store.py`: `operators` and `sessions` tables; `leaves.captured_by`,
  `status_history.operator` with migrations.
- `openscribe/service.py`: first-admin setup (only while no agents exist), login/logout, sessions,
  agent add/update with last-active-admin and no-self-deactivate rules, own password change; every
  action records the agent; only admins reassign a book's operator.
- `openscribe/app.py`: all /api routes need a session except /api/auth/*; station, cameras and
  agents need admin; changing requests need `X-OpenScribe: 1`; cookie HttpOnly, SameSite=Strict.
- `openscribe/config.py`: `session_hours` station setting (1 to 72, default 12).
- `openscribe/__main__.py`: `add-admin` and `reset-password` recovery commands.
- UI: setup and sign-in screens, agent chip with Switch agent, account page, Station → Agents,
  Station hidden from agents, "By" column and Shot by / history with operators on the book.
- Tests: `tests/conftest.py` (signed-in fixture), `tests/test_auth.py` (16 tests). 43 pass.
- Browser drive: setup, add agent, switch agent, wrong password, agent kept off Station, full
  capture flow as the agent, own password change, ended sign-in: all pass.
- Bugs found and fixed while testing: the agent role selects matched the camera cards' data-role
  attribute, so camera changes fired PATCH /api/agents/NaN; an ended sign-in showed the sign-in
  screen and then the route's error handler overwrote it.

## Changed in the third pass (central portal)
- New repo `openscribe-portal` (local, not yet on GitHub): FastAPI + SQLite; centers, people with roles
  admin / center_admin / agent and per-station limits, stations with one-time enrollment codes and
  hashed station tokens, central settings per station, collection sets (seeded from the station's list),
  books and events from stations, overview, audit log, portal sign-in, `python -m portal reset-password`.
  16 tests.
- Station: `openscribe/portal_link.py` (enroll, 30 s sync loop, cached answer for offline start,
  acknowledged cursors, agent sync with sign-outs, password change via the portal, disconnect).
  `Settings.managed` locks the central keys; station.json keeps only local keys while managed;
  operators get `source` (local/portal); only portal agents sign in when connected; leaf adds bump the
  book's updated_at so leaf counts sync. First-run choice (connect or run on its own), header Portal
  indicator, Station → Central portal, read-only central fields and agents.
- `tests/test_portal_link.py` (11 tests) runs the station against the real portal in-process; skipped
  when the portal repo is not next to this one. Station total 54.
- End-to-end with both servers over HTTP in a browser: portal setup, add agent and station, station
  enrolls from first run, central settings lock, agent scans and sends, portal shows the book, its
  history and the station's cameras, a portal setting reaches the station, portal down and the agent
  still signs in: 17 of 17 pass.
- Fixed while testing: the first-run "run on its own" form reused the sign-in form's id; after Switch
  agent the next agent landed inside the previous agent's book.

## Open proposals: needs your call (Tier B)
1. (Decided 2026-10-07: keep `processor.py`.) Wire it into the station when station-side
   processing is specified; it will need opencv-python-headless and page-dewarp in the image.
2. RAW+JPEG cameras: gphoto2 `--filename shot.jpg` would put both files on one name. Either
   require JPEG-only (current docs) or capture to a folder and pick the JPEG.
3. (Done 2026-10-07: per-station agent sign-in.) Remaining: the app serves plain HTTP. Where a
   station is reached over the network, put it behind HTTPS (a reverse proxy) and then mark the
   cookie Secure.
4. Repub client: replace `OutboxClient`; need the submit call, payload and status mapping
   (repub_state values) from the Repub repo or Om.
5. Collection sets are edited in a JSON file; consider an editor on the Station page, and add
   `vijaya-evening-college` once its collection string is known.
6. Page type list is provisional; replace with Scribe3's full menu when Om sends it.
7. `upright/` magnifier cache is never cleaned; delete it after upload_queued.
8. Corrections round trip from Repub (REPLACE leaves) is not built yet.
9. (Done 2026-10-07: central portal with one agent list.) Sign-in with archive.org accounts is still open.
11. Portal on SQLite: fine for one host and dozens of stations; move to Postgres if it grows.
12. Repub status should flow back to the portal (and the corrections round trip to the station) once the
    Repub client exists.
13. Push the portal repo: create ServantsOfKnowledge/openscribe-portal on GitHub and push the bundle.
10. `_meta.xml` writes the operator's username; Scribe3 wrote the operator's email. Use email
    addresses as usernames if Repub or IA expects that.

## Flags (Tier C)
- Pushing to GitHub is refused from this session: the Claude GitHub App is not installed for
  ServantsOfKnowledge. Commits are local until Om pushes or installs the app.

## Summary
Third pass: a central portal (new repo) manages centers, stations, people, collection sets and station
settings, and shows every station's books; stations connect with a one-time code, sync every 30 s and keep
scanning offline. 54 station tests, 16 portal tests and a two-server browser run pass.

Second pass: every station now needs a signed-in scan agent. Admins manage settings and agents;
agents scan. Books, leaves and status events record who did them, and a shell command recovers a
locked-out station. 43 tests and a full browser drive pass. processor.py is kept by decision.

First run: main was broken (every shot crashed) and Docker could not build. Fixed both, split
settings into station (Station page, `station.json`) and book (Details tab, database), replaced raw
state buttons with Finish, Reopen, Package and Send actions, and added background JP2 conversion.
27 tests and a full browser drive pass. Docker build and real cameras are still unverified.
