# ANNEX.cs — Roadmap and Next Phases

> A working list of possible improvements, not a commitment. Effort: **S** ≈ an
> afternoon, **M** ≈ a few evenings, **L** ≈ a week or more. Each item names the
> part of the codebase it touches so it can be picked up cold.

---

## Where the project stands

A short review of the code as it is today, so the phases below make sense.

**Shape of the codebase**

| File | Lines | Role |
| --- | --- | --- |
| `server.py` | ~3.8k | Config, map generation, rules, battles, roster, hand-rolled WebSocket + HTTP |
| `classroom.py` | ~370 | SQLite schema/migrations, lenient grading, reports |
| `tests/` | ~1.2k | unittest suite: grading, question validation, question bank, map invariants, connections, security |
| `admin.html` | ~3.4k | Game master console (dashboard, questions, results, players/teams overlays) |
| `index.html` | ~2.7k | Student client (map, orders, defense races, standings, recap) |
| `questions.json` | 89 questions | 7 topics: Programming, Databases, Computer architecture, Networking, Data structures, Number systems, Search and sort; nine trace tables |

**What is already strong**

- Genuinely zero dependencies: stdlib HTTP, stdlib WebSocket framing, stdlib SQLite.
- Clean seam between records (`classroom.py`) and the live game (`server.py`).
- Versioned question bank with non-destructive edits; every attempt points at the
  exact question version that was asked, so historical reports stay truthful.
- Seven auto-graded formats with purposefully lenient matching (`code_match`,
  `slot_matches`) — quoting and spacing do not decide marks.
- Defensive details that are easy to miss: `hmac.compare_digest` for the admin
  token, login token in the URL fragment, CSV formula-injection guard, BOM for
  Excel, escaped names, non-destructive schema migrations.
- The interface is already classroom-first: six themes, reserved panel columns so
  neither board can be covered, reduced-motion support, bottom-sheet on phones.

**Observations and risks**

1. **Individual-mode disconnects (resolved).** `remove_player()` used to free every tile the moment
   the socket closed, so a page reload or a WiFi blip erased a student's empire mid-lesson. Every
   join now mints a claim token and a dropped socket only starts a `DISCONNECT_GRACE_SEC` (120 s)
   window, after which a sweeper retires the player and frees the land. A server restart still
   loses the board (risk 3).
2. **Automated tests just started.** `tests/` covers grading for all seven
   formats, `validate_questions`, the CSV export guard, the map invariants and the
   connection watchdog; a smoke test boots the real server and plays a round over
   HTTP and WebSocket. Roster and reports still rely on manual passes and the
   static client checker in `tools/`.
3. **Live state is memory-only.** Documented and deliberate, but a server restart
   mid-lesson loses board, claims, phase and score history; only the bank, roster
   and settings survive.
4. **Full-state broadcasts.** Every order sends tiles, players, seats, battles,
   names and values to every client (`build_state()`). Fine at 20×15 with ~30
   players; larger maps or classes would want deltas.
5. **Hardening gaps (resolved).** Per-socket rate limits and the `Origin` gate shipped in 0.6.0;
   stale-connection reaping in 0.5.0. Neither adds configuration: the limits sit above anything a
   lesson produces, and non-browser clients that send no `Origin` are unaffected.
6. **Authoring gaps.** No duplicate detection, no question CSV round-trip, no
   images/diagrams in prompts, and `code` questions are one line only.
7. **Reports stop at one game.** Strong per-game tables (students, per-question
   accuracy, attack/defense split), and the student recap now gives each student
   their own topic breakdown after the session — but there is still no term-long view.
8. **Accessibility / projection.** Ownership is colour-only (a deliberate
   convention), tier text is ~7 px at projector distance, and focus states on
   map tiles have not been audited.

---

## Phase 1 — Foundations and reliability

Goal: make the existing game bulletproof. Almost none of this is visible to
students, which is exactly why it comes first.

### 1. Reconnection in individual mode — **M / high** — **done**
Mint a claim token on every `join_player()` the way team mode does in
`join_team_player()`, store it in `localStorage`, and reuse `reclaim_player()` on
load. Extend `reclaim_player()` to accept individual players (it currently returns
early when `MODE != "team"`). This alone removes the most common classroom
disaster: refreshing the page.

### 2. Disconnect grace period — **S–M / high** — **done**
Instead of `remove_player()` immediately, mark the player offline and keep their
land for 60–120 s, then reclaim or retire them. Team mode's `detach_player()`
already shows the pattern. Pair with the item above.

*Items 1 and 2 shipped together in 0.5.0: claim tokens on join,
`DISCONNECT_GRACE_SEC` (120 s) and a sweeper that retires expired players; verified with 13
scripted WebSocket checks.*

### 3. Commit the client checker as `tools/check_clients.py` — **S / medium** — **done**
The ad-hoc checker used during development (HTML tag balance, CSS brace depth,
`node --check` per inline script) is genuinely useful for two single-file clients.
Add it under `tools/` with a one-line usage note in the README.

### 4. Unit tests for grading and map invariants — **M / high** — **done**
`python -m unittest` (no pytest — zero-dependency rule) covering:
- `fold_text`, `code_equal`, `code_match`, `slot_matches`, `blanks_in`;
- movement/grading rules for all seven formats via `grade()`;
- `make_regions()`: regions partition the mask exactly, adjacency is symmetric,
  islands are non-contiguous, every island has ferry links;
- `clean_map_settings()` bounds and `validate_questions()` rejections;
- `csv_bytes()` formula-escaping.

*Shipped in 0.5.0: `tests/test_grading.py` and `tests/test_map.py`, run with
`python -m unittest`; the map recipe is pinned in `tests/__init__.py`, so a failure reproduces from
its message alone.*

### 5. Headless smoke test over HTTP + WS — **M / medium** — **done**
Boot the server on an ephemeral port in a test, join two clients with a tiny
stdlib WebSocket client (reuse the frame code), start the game through the admin
API, issue an order and assert the state. This is the test that would have caught
every join/claim regression so far.

*Shipped in 0.5.0: `tests/test_smoke.py` spawns `server.py` on a free port with a temp
database and a three-question bank, then runs the join → admin start → order → answer → capture round
and checks the capture reaches the other student too. Reading reuses `server.recv_frame()` and
`WS_GUID`, so the frame parser under test is the one that serves the classroom; the client-side
writer is the only new code.*

### 6. Connection hygiene — **S–M / medium** — **done**
Every socket is pinged on `PING_INTERVAL_SEC` (3 s), and one silent past
`PONG_TIMEOUT_SEC` (15 s) is shut down by the watchdog sweep. `kill()` detaches
and closes the socket by descriptor, so the blocked reader wakes even on
Windows, and the handler then runs the ordinary disconnect path (grace period
included).

*Shipped in 0.5.0: `Connection.silence()`, `Connection.kill()` and
`reap_dead_connections()`, covered by `tests/test_connections.py` and a silent
client in the smoke test; each eviction is written to the admin event log.*

### 6b. Rate limiting and Origin checks — **S–M / medium** — **done**
- Token-bucket rate limit on `join`, `reserve` and `order` messages.
- Check the `Origin` header on the WebSocket upgrade and admin API.

*Shipped in 0.6.0: `RateLimiter` with one bucket per socket and action, `cross_origin()` on the
upgrade and every `/api/admin/*` route, unit tests in `tests/test_security.py` and two smoke
scenarios (mismatched `Origin` → 403, join flood → "Slow down"). Phase 1 is complete apart from
the optional snapshot (item 7).*

### 7. Optional: session snapshot and resume — **L / medium** — **deferred**
Persist a minimal board snapshot (owners, walls, capitals, phase, game id) to
SQLite every few seconds and on every capture; offer "Resume last session" at
boot. Conflicts with the documented "in-memory" simplicity, so treat it as a
decision, not a default.

*Decision (2026-12-01): deferred.* The record already survives a crash —
`participants` and `attempts` are written per settlement — so a restart costs
the board and a couple of minutes of re-joining, not the lesson's marks. The job
is also bigger than 12 h. `configure_map()` generates the mask from a throwaway
seed, so the geometry and names must be stored rather than re-derived; a
"Resume" button loses a race against clients that reclaim on connect and forget
their token on `claimExpired`, so resume must run at boot before
`serve_forever()`; battles cannot be restored and must be interrupted; and every
later board mutation would have to join the serializer, where a forgotten field
corrupts a resumed board silently. Revisit when a real lesson loses a board, or
before a term-wide rollout; re-estimated at 14–16 h.

---

## Phase 2 — Classroom workflow

Goal: make the lesson run itself. Everything here builds on data the server
already records in `attempts`.

### 1. Ready check and countdown — **S / medium**
Lobby shows a per-student "I'm ready" state; the dashboard shows *18/24 ready*
and optionally auto-starts after a 10 s countdown.

### 2. Round-based sessions — **M / medium**
Optional rounds (e.g. 10 minutes): the server pauses itself at the round end,
shows a round summary, then resumes. Score history is already sampled
(`record_scores`), so per-round deltas are cheap to derive.

### 3. Live answer feed in the dashboard — **S–M / medium**
A compact card beside "Attacks in progress": who answered what, correct/wrong,
elapsed time. `attempts` rows already carry all of it; the admin polls anyway.

### 4. Student recap and personal history — **M / high** — **done**
After Stop, the client already shows the podium and trend. Add a personal panel:
per-topic accuracy, mean answer time, best capture, the questions you missed
(with explanations). `Classroom.report()` already assembles the underlying data;
it needs a player-scoped payload. Shipped without a new HTTP route: the client
asks over its existing socket and the server answers only once the session has
stopped, so answers cannot leak mid-lesson.

*Shipped in 0.5.0: `Classroom.player_recap()` plus a
`recap` WebSocket message, rendered in the final standings panel; verified with 8
scripted checks (refused in the lobby and while running, aggregates, spectator
refusal).*

### 5. Question-quality flags — **S–M / medium**
In Class results, flag questions with < 40 % accuracy (or > 95 % with a small
sample) as "review before next lesson". The per-question aggregation exists in
`report()`; this is presentation plus a threshold.

### 6. Bank bulk tools — **M / medium**
CSV import/export of questions, near-duplicate detection (normalised prompt
similarity), and category rename/merge. The editor and JSON import exist; these
are the missing bulk operations.

### 7. Gradebook CSV — **S / low–medium**
One sheet: student × topic accuracy plus totals, ready for a spreadsheet mark
book. Same data as the student report, pivoted by topic.

### 8. Join policy — **S / low**
A dashboard toggle to lock joins once the session starts, instead of the current
always-open lobby.

---

## Phase 3 — Gameplay depth

Goal: new reasons to play, without turning a lesson into a different game.

### 1. Supply sinks / power orders — **M / medium**
Supply currently only pays for captures and walls. A small shop of one-use orders
(e.g. *spy*: preview the defender's question; *annex*: capture pays double;
*shield*: gain a free wall layer) gives losing players a comeback path. Balance
carefully — the fast-answer bonus is already the main supply engine.

### 2. Game-master event cards — **S–M / medium**
One click in the dashboard: "gold rush" (+50 % value on a marked territory for
two minutes), "double questions", "storm closes a ferry route". Reuses the
timer/broadcast machinery.

### 3. Solo practice skirmish — **L / medium**
A single-player mode against a simple bot on the same map: draws from the bank,
so revision does not need a whole class. Largest single feature in this document.

### 4. Term leaderboard — **M / low–medium**
Aggregate `participants` across games per class label; show an all-time table in
Class results. The schema already keeps every game.

### 5. Richer question media — **M / medium**
Images/diagrams in prompts (data URIs keep the zero-file-server promise), and
multi-line `code` answers. CS questions lean on diagrams more than most subjects.

### 6. Map recipe sharing — **S / low**
Encode the new-session settings (shape, size, seed, islands) as a short code in
the URL so a teacher can reuse a favourite map or share it with a colleague.

### 7. Team diplomacy — **M / low–medium**
Ceasefires or non-aggression pacts between teams for a fixed window. Needs care
with the defense race, which assumes any attacker is fair game.

---

## Phase 4 — Presentation and platform (optional)

### 1. Installable client — **S–M / low**
A web manifest plus a tiny service worker so tablets can "Add to home screen".
No offline play is implied; it is a shortcut and a full-screen view.

### 2. Projector / spectator view — **M / medium**
A third page: the map, standings and battle ticker, no controls. Useful when the
teacher's laptop is mirrored to the class and the dashboard should stay private.

### 3. Colour-blind-safe ownership — **M / medium**
An optional overlay: territory initials or a per-faction hatch pattern over the
fill, switchable in the header. Keeps colour-only as the default look.

### 4. First-visit theme follows the OS — **S / low**
`prefers-color-scheme` picks the initial palette; the picker still wins and is
persisted in `localStorage`.

### 5. Split the client assets? — **L / decision**
The single-file clients are deliberate (the server's `PUBLIC_FILES` whitelist has
four entries). Splitting into `app.css` / `app.js` would make editing easier but
weakens that promise. If ever done, extend the whitelist to exact asset paths,
never a directory.

### 6. Health endpoint and version display — **S / low**
`GET /health` returning version, phase, uptime and question count; show
`server_version` in the dashboard footer for bug reports.

---

## Quick wins (an hour or two each)

- Duplicate-name warning when two students join with the same name.
- "Game master releases a territory" tool for when a student leaves for good.
- Focus-visible rings on map tiles and question options.
- Tier glyph size nudge for projector distance.
- Rename the game during "New session" instead of afterwards in Class results.
- Show the join address in the student recap for next lesson.

---

## Guardrails (deliberate non-goals)

These are load-bearing decisions, not oversights — new work should respect them
unless the project explicitly changes course:

- **Zero dependencies.** Tests use `unittest`; no pytest, no front-end framework,
  no build step.
- **Single-file clients behind the static whitelist.** No static directory.
- **Colour-only ownership on the map.** Any accessibility overlay is optional.
- **No TLS on the classroom LAN.** The admin token stays in a fragment link.
- **Hand-rolled WebSocket.** Fine for one classroom; a real ASGI server would be a
  different project.
- **Live state in memory.** Snapshots are an opt-in decision, not a default;
  item 7 records the current decision (deferred, with its triggers).

---

## Suggested order

Everything still open, in the order it should be attacked, with a rough estimate
in focused working hours. Estimates include tests and the documentation the item
touches; treat them as planning placeholders and re-check the number when the
item starts.

### Shipped so far

- 1.1 + 1.2 — individual-mode reconnection and the grace period.
- 1.3 — `tools/check_clients.py`, noted in the README.
- 1.4 — unit tests for grading and the map invariants.
- 1.5 — the HTTP/WebSocket smoke test in `tests/test_smoke.py`.
- 1.6 — ping/pong eviction and dead-socket cleanup.
- 1.6b — per-socket rate limits and the `Origin` gate (0.6.0) — Phase 1 complete.
- 2.4 — socket-scoped student recap.

### Phase 1 — reliability — complete, except the deferred snapshot

| Item | Hours |
| --- | --- |
| 7. Session snapshot and resume — deferred 2026-12-01, triggers in the item | 14–16 |

### Phase 2 — classroom workflow (19 hours)

| Item | Hours |
| --- | --- |
| 1. Ready check and countdown | 2 |
| 2. Round-based sessions | 4 |
| 3. Live answer feed | 3 |
| 5. Question-quality flags | 2 |
| 6. Bank bulk tools (CSV, near-duplicates, rename/merge) | 5 |
| 7. Gradebook CSV | 2 |
| 8. Join policy toggle | 1 |

### Phase 3 — gameplay depth (43 hours)

| Item | Hours |
| --- | --- |
| 1. Supply sinks / power orders | 6 |
| 2. Game-master event cards | 4 |
| 3. Solo practice skirmish | 16 |
| 4. Term leaderboard | 4 |
| 5. Richer question media | 5 |
| 6. Map recipe sharing | 2 |
| 7. Team diplomacy | 6 |

### Phase 4 — presentation, optional (20.5 hours)

| Item | Hours |
| --- | --- |
| 1. Installable client | 3 |
| 2. Projector / spectator view | 4 |
| 3. Colour-blind-safe ownership | 4 |
| 4. First-visit theme follows the OS | 0.5 |
| 5. Split the client assets? (decision) | 8 |
| 6. Health endpoint and version display | 1 |

Quick wins are six small items, roughly three hours together — see the list at
the end of Phase 4; take one when a lesson leaves an hour spare.

### Order of attack

Roughly 100 hours are open — 86 in Phases 2–4 and the quick wins, plus the
deferred snapshot at 14–16: twelve working days, or a term of Friday
afternoons at this size.

Connections and tests before gameplay: a classroom loses more lessons to a
frozen tab than to a missing feature. Phase 2 before Phase 3 because a ready
check or a round timer changes every lesson, while power orders change one.
Phase 4 last, and only if a projector or a tablet asks for it.

If only a weekend is available now: 2.1 and 4.6 — three hours that make the
lobby self-explaining and the server observable.
