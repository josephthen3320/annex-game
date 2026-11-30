# ANNEX.cs

A multiplayer territory-conquest quiz game for the classroom. Students earn land by answering
computer-science questions correctly, fight over borders in real time, and race each other to
defend what they hold. A game master runs the session from a live admin dashboard.

It has no dependencies at all — the web server, the WebSocket implementation and the game logic
all run on the Python standard library.

```
python3 server.py
```

Open the printed dashboard address, share the LAN address with the class, and press **Start**
when everybody is in.

---

## Features

- **Zero install** — Python 3.9+ and nothing else. No pip, no database server, no build step.
- **Live multiplayer** over a hand-rolled WebSocket server; every board change is broadcast.
- **Two modes** — free-for-all *individual* play, or *team* play with a class roster and fixed seats.
- **Admin dashboard** at `/admin` — session clock, live event log, broadcasts, question bank editor,
  category filter, roster management, class reports and CSV export.
- **End-of-lesson recap** — after Stop, each student sees their own accuracy by topic, mean answer
  time, best capture, and the questions they missed with the correct answer and its explanation.
- **Persistent question bank** in SQLite with versioned, non-destructive edits.
- **Seven self-grading question formats**, including fill-in-the-blanks, trace tables and one-line code.

---

## Quick start

```bash
# 1. Run the server (defaults to port 80)
python3 server.py

# 2. Preferred: pin the admin token yourself
ADMIN_TOKEN=mysecret python3 server.py
```

On boot the server prints:

- the dashboard URL: `http://localhost:80/admin`
- a one-click login link when the token was auto-generated
- **the address students should type** (`http://192.168.x.x:80`), picked from the adapter that owns
  the default route, with every other adapter listed as a fallback

Then:

1. Sign in to `/admin` with the token.
2. Optionally narrow the question bank under **Categories in play**.
3. Let students join — by name, or by claiming their seat from the roster in team mode.
4. Press **Start**. Play begins; the board is locked until then.
5. Press **Pause** for a discussion, **Resume** to continue, **Stop** to end the session.
6. Download the class report as CSV when the lesson is over.

> Port 80 needs elevation on macOS/Linux. Either run with `sudo`, or pick another port:
> `PORT=8000 python3 server.py`. On Windows the default works without elevation.
> If students cannot connect, allow Python through the firewall on the private network.

---

## How to play

Every territory on the map has a **name** and a **land value** of 1,500–4,000 points. Value follows
the ground, not chance: hubs that touch many borders are worth more, as are chokepoints, corridor
territories, the staging grounds beside the ★ objectives, ferry gateways, and the largest citadels.
Remote outposts are worth least.

### Orders

Select an outlined territory and issue an order. Each order asks one question.

| Action | When | Effect |
| --- | --- | --- |
| **Capture** | Target is neutral | Takes the territory |
| **Breach** | Target has walls | Removes one wall layer |
| **Siege** | Target is a rival capital | Pays the bounty, capital holds |
| **Fortify** | Target is your own | Adds a wall layer |

- A capture pays **1 supply**, or **2** for an answer inside the fast-answer window (4 s).
- Walls cost 1 supply for the first layer and 2 for the second; each layer is worth 100 points and
  absorbs one successful attack.
- You may run **one conquest at a time** — finish it by win, loss or time-out.
- If the target changes hands while your battle is open, the order is void and you pick a new one.

### Capitals

Your **first territory is your capital** (♛). It doubles its land value, can never be captured, and
always asks the hardest (tier III) questions when sieged. A correct siege still pays
**5,000 points and 2 supply** as a bounty, and knocks down a wall layer. In team mode a team holds
exactly one capital — its national capital, founded by the first member to join. Extra teammates
add no land at all.

### Defense

When someone attacks land you hold, **you receive the same question**. Whoever answers correctly
first wins the exchange:

- **Correct** — the attack is repelled and you earn supply.
- **Wrong** — the attack continues; you get no second try.
- **Ignored** — the timer decides. If the attacker answered correctly the territory falls; anything
  else leaves it safe.

Defending never blocks your own conquest, and any number of players may attack you at once.
In team mode every online teammate receives the question with **one attempt each**; a wrong answer
spends only that member's attempt, and the solution stays hidden until the battle is settled.

### Scoring

Your score is the total value of the land you hold, plus walls, plus any bounties:

```
score = Σ land value            (× 3 on a ★ objective, × 2 on a capital)
      + walls × 100
      + capital bounty bonuses
```

A territory's **tier** sets question difficulty and the clock — it follows the territory's size:

| Tier | Size | Name | Time limit |
| --- | --- | --- | --- |
| I | 2 cells | Outpost | 12 s (choice) / 24 s (other formats) |
| II | 3–4 cells | Depot | 24 s |
| III | 5+ cells | Citadel | 36 s |

Captured lands can be fortified up to two wall layers, each absorbing one attack.

---

## Question formats

Questions are drawn from shuffled per-difficulty decks — no repetition until a bucket is exhausted —
and MCQ options are reshuffled for every order, so neighbouring screens never show the same layout.
Answers are graded automatically:

| `type` | Answer format | Grading |
| --- | --- | --- |
| `choice` | `answer`: index of the correct option | Exact match |
| `multi` | `answer`: list of correct option indices | Set equality |
| `text` | `answer`: accepted string | Case- and whitespace-insensitive |
| `fill` | `"q"` with `[1]`, `[2]` … markers; `answer`: one entry per blank, each a string or a list of accepted spellings | Every blank must match one accepted spelling |
| `trace` | `table`: `{columns, rows}`; `null` (or blank) cells are the blanks, asked in reading order; `answer`: one entry per blank, each a string or a list of accepted spellings | Every blank must match one accepted spelling |
| `code` | `answer`: one or more accepted lines | Layout-insensitive; quotes, spacing and a trailing `;` do not decide the mark |
| `order` | `options` in the correct order; `answer` is derived | Exact sequence |

Every question may carry a `topic` (defaults to *Uncategorised*) and an `explanation`, which is
revealed with the solution once a battle is settled.

### Writing questions

`questions.json` is the seed bank: it is imported the first time a database is created, and can be
re-imported or replaced from the dashboard at any time. A minimal bank:

```json
[
  {
    "type": "choice",
    "tier": 1,
    "topic": "Number systems",
    "q": "How many different values can a single bit represent?",
    "options": ["1", "2", "4", "8"],
    "answer": 1,
    "explanation": "A bit is either 0 or 1, so it holds two different values."
  },
  {
    "type": "fill",
    "tier": 2,
    "topic": "Databases",
    "q": "A [1] key uniquely identifies a row; a [2] key points at a row in another table.",
    "answer": [["primary", "primary key"], ["foreign", "foreign key"]]
  },
  {
    "type": "trace",
    "tier": 3,
    "topic": "Programming",
    "q": "Complete the trace table for the loop.",
    "table": {
      "columns": ["i", "total"],
      "rows": [[1, null], [2, 3], [3, null]]
    },
    "answer": ["1", "6"]
  }
]
```

Questions are validated on import: look-alike mistakes (a `choice` answer pointing past the end of
`options`, a fill answer whose count does not match the `[n]` markers, a trace table with the wrong
number of empty cells) are rejected with a message naming the offending question.

### Trace-table questions in detail

A `trace` question hands the player a table with a few cells missing and asks them to type those
cells in order — the classic pen-and-paper trace exercise, marked automatically. Two extra fields
carry the grid:

- `table.columns` — the headings: a non-empty array of non-empty strings.
- `table.rows` — the body: a non-empty array of rows; every row has exactly one cell per column.
- A cell is a **blank** when it is `null` (or an empty/whitespace-only string). Blank cells become
  the boxes the player types into; every other cell is fixed context, displayed but never edited.
- `answer` — one entry per blank, in **reading order**: left to right, then row by row. Each entry
  is one accepted string or an array of alternative spellings. Import fails when the count does not
  match, e.g. *"4 empty cells but 3 answers"*.

Blank matching follows the `fill` rules: repeated whitespace is ignored, a trailing `;` is optional
and `'`/`"` are interchangeable. **Capitalisation still counts**, so list every spelling the class
may reasonably type:

```json
{
  "type": "trace",
  "tier": 3,
  "topic": "Programming",
  "q": "Trace the accumulator loop and complete the table.",
  "table": {
    "columns": ["i", "i < 4?", "total"],
    "rows": [
      [1, "yes", null],
      [2, "yes", null],
      [3, "yes", null],
      [4, "no", null]
    ]
  },
  "answer": ["1", "3", "6", "6"],
  "explanation": "The body runs for i = 1, 2 and 3, adding 1, then 2, then 3 to total; when i becomes 4 the test fails and total stays 6."
}
```

That question has four blanks — the `total` column, top to bottom — and four answers in the same
order. Cells may be JSON numbers or strings; both are shown as text, so `1` and `"1"` look the same
to the player. Where a blank needs alternatives, use the array form: `["segment", "TCP segment"]`
accepts either spelling.

The table travels with the question: it is stored in SQLite alongside the answer key, survives
restarts and dashboard edits, and databases created before this column get their tables back from
the seed bank on first start. In the dashboard editor, pick **Trace table**, paste the
`{columns, rows}` JSON into the table box, then fill one answer line per blank — alternatives on one
line separated by `|`, e.g. `segment | TCP segment`.

---

## The admin dashboard

`/admin` is the game master's console:

- **Session clock** — lobby → running ⇄ paused → stopped, plus *Restart* (same map) and
  *New session* (redraws every border and deals new names).
- **Game log** — an RPG-style feed of joins, captures, defenses, sacks and admin actions.
- **Broadcast** — a toast to everyone, one team, or one player. Mark it urgent to make it stand out.
- **Categories in play** — deal only the topics being taught. The selection persists across restarts;
  an empty set means the whole bank.
- **Question bank** — browse, edit, and archive questions. Edits create a new version so historical
  reports still point at the version that was actually asked.
- **Class results** — per-student summary (points, cells, supply, accuracy, mean answer time),
  worst-first per-question accuracy, and an attack/defense breakdown, all exportable as CSV.
- **Players & roster** — kick a player, reset a streak, release claimed names, edit teams and seats.
- **Network panel** — per-client ping, throughput and message counters, measured by a ping every 3 s.

### Individual vs team mode

In **individual** mode students type any name and join instantly; each is their own faction with one
starting territory crowned as a capital. A reload or a dropped connection reattaches the same player to
the same land with a claim token the browser keeps, for up to `DISCONNECT_GRACE_SEC` (120 s by default);
after that the player is retired and the land freed.

In **team** mode the game master builds teams and the exact **seat names** students may take
(at most 8 seats per team). A student picks a name, confirms it, and that browser holds the claim —
reloading puts them back in the same seat. The first member founds the team's capital; the team holds
that one territory until it captures more. Names are released only by the game master. A session
needs at least two teams with a claimed name before it can start.

---

## Files

| File | Purpose |
| --- | --- |
| `server.py` | HTTP + WebSocket server, game rules, admin API |
| `classroom.py` | SQLite question bank, grading helpers, reports |
| `index.html` | Student client (map, order, question, defense, standings) |
| `admin.html` | Game master dashboard |
| `questions.json` | Seed question bank |
| `territories.json` | Territory name pool |
| `teams.json` | Team name pool |
| `annex.sqlite3` | Created on first run: question bank, games, attempts, participants, settings |

Players, claims and the live board are held **in memory** — restarting the server starts a fresh class.
The bank, the roster and the settings survive in SQLite.

---

## Configuration

Everything is set through environment variables; the defaults suit a projected classroom game.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PORT` | `80` | HTTP port |
| `HOST` | `0.0.0.0` | Bind address; loopback-only hides the join address |
| `ADMIN_TOKEN` | *generated* | Dashboard password; a random one is printed if unset |
| `GRID_W`, `GRID_H` | `20`, `15` | Board size in cells |
| `SHAPE` | `blob` | `blob`, `rectangle`, `diamond`, `hexagon` or `cross` |
| `SHAPE_SEED` | *random* | Fix it for a reproducible map |
| `BLOB_FILL` | `0.55` | Share of the grid the blob shape fills |
| `ISLAND_COUNT` | `2` | Offshore islands (ferry-linked, never contiguous) |
| `ISLAND_MIN_CELLS`, `ISLAND_MAX_CELLS` | `3`, `7` | Size range of each island |
| `QUESTION_TIME_MS` | `12000` | Base clock; scaled by tier |
| `FAST_ANSWER_MS` | `4000` | Window for the bonus supply |
| `OBJECTIVE_COUNT` | `4` | Number of ★ objectives |
| `OBJECTIVE_MULTIPLIER` | `3` | Objective value multiplier |
| `CAPITAL_MULTIPLIER` | `2` | Capital value multiplier |
| `CAPITAL_BOUNTY` | `5000` | Points for sacking a capital |
| `CAPITAL_SUPPLY` | `2` | Supply for sacking a capital |
| `WALL_SCORE` | `100` | Points per wall layer |
| `DEFENSE_BONUS` | `1` | Supply for a successful defense |
| `DISCONNECT_GRACE_SEC` | `120` | Seconds an individual player's land is held after a disconnect while the browser reconnects |
| `PING_INTERVAL_SEC` | `3` | Seconds between server pings on each socket |
| `PONG_TIMEOUT_SEC` | `15` | Silence after which the watchdog drops a socket |
| `QUESTIONS_FILE` | `questions.json` | Seed bank path |
| `TERRITORIES_FILE` | `territories.json` | Territory name pool path |
| `TEAMS_FILE` | `teams.json` | Team name pool path |
| `ANNEX_DB` | `annex.sqlite3` | SQLite database path |
| `QUIET` | *unset* | Set to silence per-request logging |

---

## How it works

- `http.server.ThreadingHTTPServer` serves just the two public pages (`/` and `/index.html`,
  `/admin` and `/admin.html` are aliases) plus a small JSON admin API; there is no static
  directory to traverse.
- WebSocket framing (RFC 6455) is implemented directly on the handler's socket — text, binary,
  continuation, ping/pong and close frames — because the standard library ships no server.
- The map is generated once at boot: a land mask (blob by seeded random growth, with coastal islands
  and their moats) is partitioned into organic territories by seeded Voronoi plus three rounds of
  Lloyd relaxation, with slivers absorbed into their neighbours. Islands join the war through
  "ferry" sea links to their two nearest coastal territories. *New session* keeps the mask but
  redraws every border.
- Land values are derived from the territory graph: border count, whether crossing the territory
  splits the map, corridor effect, adjacency to objectives, island status, and size.
- A single `RLock` guards the board; battle timers are daemon threads that resolve to a time-out.
- Every order is recorded as a row in `attempts` with its question version, elapsed time, response
  and outcome; defense answers are recorded as their own rows so the report can show who raced
  for the save.
- The admin token is compared with `hmac.compare_digest` against a cookie or an `X-Admin-Token`
  header. The one-click login link carries the token in the URL fragment so it never reaches the
  request log.
- A browser request from another site is refused: the `Origin` header, when present, must name the
  same host and port as the `Host` it is calling. The gate covers the WebSocket upgrade and every
  `/api/admin/*` route, including login; clients that send no `Origin` (curl, scripts, the tests) pass.
- Each socket carries token buckets for `join`, `reserve` and `order`: a burst allowance that refills
  at a steady rate. A scripted flood gets a "Slow down" notice instead of reaching the board or the
  database; the limits sit far above anything a student produces in a lesson.

---

## Checks

`python -m unittest` runs the standard-library suite in `tests/` — no dependencies. It covers the
lenient grading helpers and `grade()` for all seven question formats, `validate_questions()`
rejections, the CSV export guard, and the map invariants: territories partition the land exactly,
adjacency is symmetric, islands stay single regions reached only by ferry, and map recipes stay
within bounds. The last test boots `server.py` itself on an ephemeral port with a temp database:
two students join over a hand-rolled WebSocket client, the game master starts through the admin
API, and one order is answered and captured. A second smoke scenario lets one client go silent:
the server reaps it while the client that keeps answering pings stays connected, and the reaped
socket disappears from the admin network panel. Unit tests also cover the watchdog itself — silence
accounting, socket shutdown, and selective eviction. `tests/test_security.py` pins the `Origin` parser
and the token bucket, and the smoke test proves a mismatched `Origin` gets 403 on both the upgrade and
the admin API while a join flood ends in the rate-limit notice. `tests/test_bank.py` proves the seed
bank reaches SQLite with every trace table intact, that a pre-table database regains its tables on
migration, and that each shipped trace sample declares exactly one accepted answer per blank.

`python tools/check_clients.py` statically checks both single-file clients with no dependencies: HTML
tag balance, CSS brace depth and `node --check` on every inline script (that step is skipped with a
note when Node is not installed). It exits non-zero when anything is wrong, so it fits a pre-commit
hook or a quick pass after editing either client.

---

## Changelog

Release notes and the versioning policy live in [CHANGELOG.md](CHANGELOG.md).

---

## License

MIT © 2026 Joseph Then — see [LICENSE](LICENSE).
