# Changelog

All notable changes to ANNEX.cs. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html). Newest release first;
dates are ISO-8601.

## How versions are numbered

**`MAJOR.MINOR.PATCH`**, starting at `0.1.0` because the game was already playable when the repository
began. Everything is pre-1.0 for now, so internals may change freely between releases — but the number
still tells a teacher how much care an update needs.

| Bump | When | Example from this history |
| --- | --- | --- |
| **PATCH** `0.3.0 → 0.3.1` | A fix or polish pass: no new rules, no schema change, no new configuration | 0.3.1 capitals no longer spawn side by side |
| **MINOR** `0.3.1 → 0.4.0` | Something a teacher or student can see or use, or an automatic in-place schema bump | 0.3.0 standings dock and six palettes |
| **MAJOR** `0.4.0 → 1.0.0` | A change the teacher has to act on, or the first release trusted for a whole term | a migration that cannot run automatically, a removed environment variable, a change that breaks browser tabs left open over lunch |

Rules that keep the numbers meaningful:

- **Bump once per release, not per commit.** Several commits can ship as one version; the changelog is the
  record, the version is the label. Do not invent a release for a one-line fix nobody needs to know about —
  either fold it into the next release or skip it.
- **Write under `[Unreleased]`, stamp the number when cutting the release.** Land entries as work happens;
  move them under a new heading with a date only when the build is worth deploying.
- **Tag the shipped commit** so the number points at real code: `git tag -a v0.4.0 -m "0.4.0"`. The
  number and the tag must agree, and an entry's date is the date of the shipped commit — a tag created a
  day later is still the same release. `v0.4.0` and `v0.5.0` are tagged; 0.1.0–0.3.1 are not, and can be
  tagged later if the history is worth replaying.
- **A released version is immutable.** A mistake in an entry is corrected in the next release's entry, not
  by rewriting history.
- **Describe what changes for a teacher or student first.** Mention internals only when they change how the
  game is run: database schema, files on disk, environment variables.
- **The database has its own version.** `classroom.py` keeps `SCHEMA_VERSION` (currently **5**), independent
  of the app version. Any release that alters the schema bumps it, adds one `migrate()` step, and says so
  in its entry — every teacher keeps `annex.sqlite3` across upgrades, so schema bumps deserve a sentence.
- **Pre-releases** may carry a suffix when a build is tried in a real lesson before it becomes the release:
  `v0.5.0-rc.1`. A pre-release is not the release; renumber nothing, just drop the suffix.
- **1.0.0 criterion:** a full term of lessons without data loss, which roughly means the reliability work in
  ROADMAP Phase 1 is done. Until then, treat each 0.x as a trial.

What 1.0.0 does *not* require: tests, a spectator view or any ROADMAP item — only that the classroom
experience is trustworthy.

---

## [0.7.0] — 2026-11-30

Trace tables now reach the players: the question bank used to drop a trace question's table on the
way into SQLite, so the grid arrived empty. Schema 5 stores the table with the question and repairs
existing banks on first start, and the seed bank gains five more trace samples. Everything upgrades
in place; no teacher action is needed.

### Added

- **Five trace-table samples** in `questions.json` (84 → 89 questions, 9 trace tables): repeated
  division converting denary to binary, a LOAD/ADD/STORE register trace, protocol encapsulation down
  the layers, an accumulator loop in Python and Java, and a WHERE-clause filter. Each ships a full
  table, accepted spellings per blank and an explanation.
- **README authoring guide** — "Trace-table questions in detail": the `columns`/`rows` rules, how
  `null` cells become blanks in reading order, one accepted answer (or alternative list) per blank,
  case-sensitivity, and the dashboard editor's `|` syntax for alternatives.

### Fixed

- **Trace questions are playable from the database** — `question_versions` has a `table_json` column
  (schema **5**); `insert_question()` stores the table and `bank()` returns it, so drawing, serving
  and editing a trace question keeps its grid. Existing databases get their tables back from the
  seed bank by matching prompt on first start. Trace questions written in the dashboard before this
  release had no stored table, so they need their table re-entered once; edits made after the
  upgrade keep it.
- **Tests** — `tests/test_bank.py` pins the seed → database round trip, the version-4 → 5 migration
  backfill, and that every shipped trace question has exactly one accepted answer per blank.

## [0.6.0] — 2026-11-30

Connection hardening: per-socket rate limits, an `Origin` gate on the WebSocket upgrade and the admin
API, and tests that pin both. This completes Phase 1 of ROADMAP.md. No schema change, and nothing a
teacher must do differently.

### Added

- **Per-socket rate limits** — `RateLimiter`, a token bucket created per socket and action. `join`
  allows a burst of 6 and then one every 10 s; `reserve` 10 at 0.5/s; `order` 4 at about one every 3 s.
  A refused message gets a "Slow down" notice and never reaches the board, the database or the timers.
  There is no configuration: the limits sit far above anything a lesson produces.
- **`Origin` gate** — a request from a browser is accepted only when its `Origin` names the same host
  and port as the `Host` it is calling. The gate covers the WebSocket upgrade and every
  `/api/admin/*` route, including login, so another website cannot drive a student's or the teacher's
  session through their browser. Clients that send no `Origin` (curl, scripts, the tests) are
  unaffected.
- **Tests** — `tests/test_security.py` covers the origin parser (same site, other site, other port,
  `null`, malformed, IPv6, default ports) and the token bucket (burst, refill, capacity, a clock that
  goes backwards); the smoke test adds a mismatched-`Origin` 403 on both the upgrade and the admin API,
  and a join flood that ends in the rate-limit notice.

### Changed

- ROADMAP Phase 1 is complete (0.6.0); only the optional session snapshot (item 7) remains.

## [0.5.0] — 2026-11-30

Reconnection, a disconnect grace period, a student recap, and a test suite that now ends with a
connection watchdog and an end-to-end round over the real server. (`5758b85`, `c7db0ac`, `03c2be8`,
`db11f26`, `d07743f`)

### Added

- **Individual-mode reconnection** — every join mints a claim token that the browser remembers, so a
  reload or a dropped socket puts the same student back on the same land; a second device is refused
  with the message team mode already uses.
- `DISCONNECT_GRACE_SEC` (default 120) — how long an individual player's land is held while they are
  offline before the player is retired and the land freed.
- `tools/check_clients.py` — a zero-dependency static check for both single-file clients: HTML tag
  balance, CSS brace depth and `node --check` on every inline script (that step is skipped when Node
  is not installed).
- **Student recap** — after Stop, each student gets a personal lesson review in the final standings
  panel: accuracy by topic, mean answer time, best capture, and every missed question with the
  accepted answer and its explanation. Requested over the existing socket, so answers stay hidden
  until the session ends and no new HTTP route or token exists.
- **Unit tests** — `python -m unittest` runs a standard-library suite in `tests/`: the lenient
  grading helpers, `grade()` for all seven question formats, `validate_questions()` rejections, the
  CSV export guard, and the map invariants (exact land partition, symmetric adjacency, single-region
  islands reached by ferry, bounded map recipes). It also covers the connection watchdog: silence
  accounting, socket shutdown, and selective eviction.
- **HTTP/WebSocket smoke test** — `tests/test_smoke.py` boots the real server on an ephemeral port
  with a temp database and question bank, joins two students over a hand-rolled RFC 6455 client,
  starts the session through the admin API (401 without the token, 200 with it), issues an order,
  answers the question and asserts the capture in the state both students receive. A second scenario
  leaves one client silent and watches the watchdog reap it while the client that keeps answering
  pings stays connected.
- **Connection watchdog** — every WebSocket client is pinged every `PING_INTERVAL_SEC` (default 3 s);
  a socket silent for `PONG_TIMEOUT_SEC` (default 15 s) is shut down, so a closed laptop no longer
  sits in the lobby as "online". The socket is detached and closed by descriptor, which also wakes a
  reader blocked on Windows, and the student follows the ordinary disconnect path (grace period
  included); each eviction is noted in the event log.
- `PING_INTERVAL_SEC` (default 3) and `PONG_TIMEOUT_SEC` (default 15) — the watchdog's cadence and the
  silence limit before a socket is dropped.

### Changed

- An individual disconnect no longer frees every tile immediately: the player is marked offline, keeps
  their land for the grace window, and shows as offline (💤) in the standings until they return.

### Fixed

- Kicking an offline player no longer fails on a missing connection.

## [0.4.0] — 2026-11-29

Admin console rework, a richer map render, and per-session map settings. (`6e02cca`)

### Added

- **Per-session map settings** — shape, grid size and seed can be chosen when starting a new session
  instead of only at boot from the environment.
- Map summary moved to a bottom-left overlay on the board, so the rail keeps its full height.
- Chart-style sea: vignette, hatch and graticule, a shallow-water rim, and ferry routes drawn beneath the
  land instead of over it.
- Terrain shading that survives ownership paint, theme-aware coastline seams, and per-theme label ink so
  names, values and tiers stay legible on every palette.
- Player client reserves a right-hand column for the command post and the standings dock, so panels never
  cover land, and refits the board automatically through a `ResizeObserver`.

### Changed

- Admin: tabs folded into a single 34 px header row; the rail toggle is gone and the board rail is always
  visible; tabs, mode badge and join link stay hidden until sign-in; login branding and the responsive
  rules were tightened.

## [0.3.1] — 2026-11-29

### Fixed

- **Newly founded capitals are no longer neighbours.** Capital placement now treats a shared border or a
  ferry route as adjacency and skips every site touching an existing capital, falling back only when no
  spaced site remains; the per-player site choice applies the spacing rule before the mainland and
  objective preferences, then still picks the site farthest from the other capitals. A simulation over
  random boards found side-by-side capitals in every 20-player run under the old rule — up to 10 pairs —
  and none under the new one. (`383d732`)

## [0.3.0] — 2026-11-29

### Added

- **Standings dock**, collapsed bottom-right and aligned with the command post: rebuilt from every state
  so joins, leaves and reorders are never stale; team rows list member names with offline marks; the panel
  opens with the final results at stop; the player's rank badge stays visible in the header.
- **Six palettes** — Forest, Ocean and Ember (dark) plus Parchment, Daylight and Mint (light) — picked from
  the header, persisted in `localStorage` and applied before the first paint.

### Changed

- The map is blurred until the player has joined, in both modes; team mode now shows only the name picker,
  without instructional copy. (`5ae11d9`)

## [0.2.0] — 2026-11-29

Foundations: documentation, a versioned database schema, and a server reorganisation with no behaviour
change. (`a8f4eae`, `bae54d3`)

### Added

- README covering the rules, the seven question formats, configuration and architecture.
- MIT licence headers naming the author in `server.py`, `classroom.py`, `index.html` and `admin.html`.
- **Versioned database schema**: `SCHEMA_VERSION` (4) with one documented `migrate()` step per release, an
  idempotent `_add_columns()` helper and a topic backfill, so an existing `annex.sqlite3` upgrades in
  place instead of being rebuilt.
- `.gitignore` for runtime artefacts.

### Changed

- Server internals reorganised around named helpers (`refuse`, `require_running`, `withdraw_orders`,
  `team_label`, `battle_payload`, `defense_notice`, `_env_int`/`_env_float`); battle settlement split into
  `_apply_correct_order()` and `_defender_outcome()`; outcomes now travel as a result kind instead of being
  recovered from display strings; admin routing rewritten as path-to-handler dispatch tables with the
  existing aliases preserved; dead code removed.

### Removed

- `annex.sqlite3` from version control — a fresh clone creates and seeds its own bank on first run.

## [0.1.0] — 2026-11-29

Initial import of the game as it stood before the repository history began (`ee6ec05`, with the MIT
LICENSE from `cab1bb5` folded in).

### Added

- Zero-dependency Python server: standard-library HTTP, a hand-rolled RFC 6455 WebSocket implementation,
  and all game rules in one process.
- Two modes — individual play with instant joins and one starting capital, or team play with roster seats,
  claim tokens and a single national capital per team.
- Seed map generation: blob, rectangle, diamond, hexagon and cross shapes, offshore islands joined by ferry
  routes, organic territories, and land values derived from the territory graph (hubs, chokepoints,
  corridors, objective adjacency, island status).
- Seven self-grading question formats — `choice`, `multi`, `text`, `fill`, `trace`, `code`, `order` — with
  an 84-question, seven-topic seed bank.
- Battles with defense races, walls, capital bounties, supply and the fast-answer bonus; every order is
  recorded as an attempt against the exact question version that was asked.
- Admin dashboard: session clock, event log, broadcasts, question bank editor, category filter, roster,
  class reports and CSV export.
- SQLite bank with non-destructive question versions, graded leniently, plus `annex.sqlite3` committed
  alongside the sources (removed again in 0.2.0).

---

## Release checklist

1. Move the `[Unreleased]` entries under a new `## [x.y.z] — YYYY-MM-DD` heading.
2. Pick the bump from the table above — default to MINOR for features and PATCH for fixes.
3. Bump `SCHEMA_VERSION` in `classroom.py` only if the database changed, and say so in the entry.
4. Commit the release, then tag that commit: `git tag -a vX.Y.Z -m "X.Y.Z"`.
5. Deploy, and note anything a teacher must do differently in the entry itself.
