#!/usr/bin/env python3
# -----------------------------------------------------------------------------
# ANNEX.cs — territory conquest quiz with an admin dashboard.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License — see LICENSE.
# -----------------------------------------------------------------------------
"""
ANNEX.cs — territory conquest quiz with an admin dashboard at /admin.

Territories trade for points, not for question difficulty:
  • every territory is dealt a place name and a strategic land value (1.5k–4k)
  • the first territory a player takes is their capital: it cannot be captured,
    it doubles its land value, and sacking someone else's capital pays a bounty
  • questions are drawn from shuffled per-difficulty buckets limited to the
    categories the game master enables, MCQ options are reshuffled per order,
    and seven auto-graded formats are supported
    (single choice, select all, short answer, fill in the blanks, trace table,
    one-line code, order the steps)

    python3 server.py
    ADMIN_TOKEN=mysecret python3 server.py
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import ipaddress
import json
import os
import random
import secrets
import socket
import struct
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

from classroom import (Classroom, UNFILED_TOPIC, answer_text, blanks_in, code_match,
                       csv_bytes, fold_text, slot_matches, timestamp)

# Windows consoles may not encode the banner's punctuation; never crash on output.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, OSError, ValueError):
        pass

# ============================== config ==============================
def _env_int(name, default):
    """Read an integer setting; a malformed value fails loudly at boot."""
    return int(os.environ.get(name, default))


def _env_float(name, default):
    """Read a float setting; a malformed value fails loudly at boot."""
    return float(os.environ.get(name, default))


PORT = _env_int("PORT", 80)
HOST = os.environ.get("HOST", "0.0.0.0")

GRID_W = _env_int("GRID_W", 20)
GRID_H = _env_int("GRID_H", 15)

SHAPE = os.environ.get("SHAPE", "blob").lower()
SHAPE_SEED = os.environ.get("SHAPE_SEED")
BLOB_FILL = _env_float("BLOB_FILL", 0.55)

ISLAND_COUNT     = _env_int("ISLAND_COUNT", 2)
ISLAND_MIN_CELLS = _env_int("ISLAND_MIN_CELLS", 3)
ISLAND_MAX_CELLS = _env_int("ISLAND_MAX_CELLS", 7)

QUESTION_TIME_MS     = _env_int("QUESTION_TIME_MS", 12000)
FAST_ANSWER_MS       = _env_int("FAST_ANSWER_MS", 4000)
OBJECTIVE_COUNT      = _env_int("OBJECTIVE_COUNT", 4)
OBJECTIVE_MULTIPLIER = _env_int("OBJECTIVE_MULTIPLIER", 3)

CAPITAL_MULTIPLIER   = _env_int("CAPITAL_MULTIPLIER", 2)
CAPITAL_BOUNTY       = _env_int("CAPITAL_BOUNTY", 5000)
CAPITAL_SUPPLY       = _env_int("CAPITAL_SUPPLY", 2)

WALL_SCORE           = _env_int("WALL_SCORE", 100)

DEFENSE_BONUS        = _env_int("DEFENSE_BONUS", 1)

# Individual mode: a dropped browser keeps its land for this long before the
# player is retired, so a reload or a WiFi blip does not erase an empire.
DISCONNECT_GRACE_SEC = _env_int("DISCONNECT_GRACE_SEC", 120)

# Connection hygiene: every socket is pinged on this cadence, and one silent
# past the timeout is shut down so its reader thread unwinds into the normal
# disconnect path instead of sitting in the lobby as "online" forever.
PING_INTERVAL_SEC = _env_float("PING_INTERVAL_SEC", 3.0)
PONG_TIMEOUT_SEC = _env_float("PONG_TIMEOUT_SEC", 15.0)

# Per-socket token buckets: (burst, tokens per second). A student clicking
# through a lesson never comes close; a script hammering the socket is stopped
# before its messages reach the board or the database.
RATE_LIMITS = {
    "join": (6, 0.1),
    "reserve": (10, 0.5),
    "order": (4, 0.34),
}
RATE_LIMIT_MESSAGE = "Slow down — too many actions at once. Try again in a moment."

ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN")
ADMIN_TOKEN_GENERATED = not ADMIN_TOKEN
if not ADMIN_TOKEN:
    ADMIN_TOKEN = secrets.token_urlsafe(24)
ADMIN_COOKIE = "tq_admin"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QUESTION_FILE = os.path.join(BASE_DIR, os.environ.get("QUESTIONS_FILE", "questions.json"))
TERRITORY_FILE = os.path.join(BASE_DIR, os.environ.get("TERRITORIES_FILE", "territories.json"))
TEAM_FILE = os.path.join(BASE_DIR, os.environ.get("TEAMS_FILE", "teams.json"))

# Team mode: the game master builds teams and the exact names (seats) students
# may take. Claims are deliberately in memory — a fresh server run starts a
# fresh class, while the roster itself survives in the settings table.
MODE_SETTING = "game_mode"
ROSTER_SETTING = "roster"
MAX_SEATS_PER_TEAM = 8
SEAT_RESERVE_SECONDS = 60

PUBLIC_FILES = {"/", "/index.html", "/admin", "/admin.html"}


# ============================== join address ==============================
# The admin dashboard shows the address students type into their browser. The
# interface that owns the default route is the one other machines reach, so it
# is probed first; Windows also reports every adapter (Wi-Fi, Ethernet, VPN,
# Hyper-V), which are kept as fallbacks in case the default route is not the
# classroom network.
WILDCARD_BINDS = {"", "0.0.0.0", "::", "[::]"}
LOOPBACK_BINDS = {"localhost", "127.0.0.1", "::1", "[::1]"}
ADDRESS_TTL = 30.0
_address_lock = threading.Lock()
_address_cache = {"at": 0.0, "items": []}


def _detect_lan_addresses():
    """IPv4 addresses this machine can be reached on, default route first."""
    found = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # A UDP connect sends nothing; it only asks the routing table
            # which interface would carry traffic off this machine.
            probe.connect(("8.8.8.8", 80))
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    try:
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass

    primary = found[0] if found else None
    ranked = []
    for ip in dict.fromkeys(found):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.version != 4 or addr.is_loopback or addr.is_unspecified or addr.is_multicast:
            continue
        if ip == primary:
            order = 0
        elif addr.is_private:
            order = 1
        elif addr.is_link_local:
            # 169.254.x still works when both machines share a bare switch.
            order = 3
        else:
            order = 2
        ranked.append((order, ip))
    ranked.sort(key=lambda item: item[0])
    return [ip for _, ip in ranked]


def lan_addresses():
    """Addresses students can use, best first; empty when only loopback is bound."""
    now = time.time()
    with _address_lock:
        if now - _address_cache["at"] < ADDRESS_TTL:
            return list(_address_cache["items"])
    if HOST in LOOPBACK_BINDS:
        found = []  # Clients on other machines cannot reach this server.
    elif HOST in WILDCARD_BINDS:
        found = _detect_lan_addresses()
    elif ":" in HOST:
        found = []  # IPv6 literals are not offered; this shares IPv4 URLs.
    else:
        found = [HOST]  # Pinned to one interface — share exactly that address.
    with _address_lock:
        _address_cache["at"] = now
        _address_cache["items"] = found
    return list(found)


COLORS = [
    "#38bdf8", "#f472b6", "#facc15", "#4ade80",
    "#a78bfa", "#fb923c", "#22d3ee", "#f87171",
    "#a3e635", "#e879f9", "#2dd4bf", "#94a3b8",
]

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x2, 0x8, 0x9, 0xA

# The game master owns the session clock: lobby → running ⇄ paused → stopped.
# Orders are accepted only while the phase is "running"; joining is always
# allowed so players can wait in the lobby.
phase = "lobby"
paused = False  # kept in sync with phase for older payloads

# Session mode and team roster. Individual mode keeps the original rules; in
# team mode a tile is owned by a team id instead of a player id.
MODE = "individual"
TEAMS = {}       # team id -> {id, name, color}
SEATS = {}       # seat id -> {id, name, team}
CLAIMS = {}      # seat id -> {player: player id, token: claim token}
RESERVATIONS = {}  # seat id -> {token, conn, until, timer}
TEAM_CAPITALS = {}  # team id -> capital territory root

PHASE_LOCKED = {
    "lobby": "The session has not started yet — wait for the game master to start it.",
    "paused": "The session is paused — wait for the game master to resume it.",
    "stopped": "This session has ended — wait for the game master to start a new one.",
}


def refuse(conn, message):
    """Tell a client why an action is not allowed; never raises."""
    conn.send_json({"type": "error", "message": message})


def require_running(player):
    """Guard a player action behind the session clock; True while play is open."""
    if phase == "running":
        return True
    refuse(player.conn, PHASE_LOCKED.get(phase, "The session is not running."))
    return False


started_at = time.time()


# ============================== event log ==============================
EVENT_LOG_MAX = 500
_event_lock = threading.Lock()
_next_event_id = 1
event_log = collections.deque(maxlen=EVENT_LOG_MAX)


def log_event(kind, message, color=None):
    """Append an RPG-style entry to the in-memory battle log."""
    global _next_event_id
    with _event_lock:
        eid = _next_event_id
        _next_event_id += 1
        event_log.append({
            "id": eid,
            "ts": time.time(),
            "kind": kind,
            "message": message,
            "color": color,
        })
    return eid


# ============================== map shape ==============================
def _grid_neighbors(i, w, h):
    x, y = i % w, i // w
    out = []
    if x > 0: out.append(i - 1)
    if x < w - 1: out.append(i + 1)
    if y > 0: out.append(i - w)
    if y < h - 1: out.append(i + w)
    return out


def _place_islands(w, h, rng):
    """Carve small islands in the coastal band; they keep a moat of open water."""
    islands = set()
    placed = 0
    for _ in range(60):
        if placed >= ISLAND_COUNT:
            break
        spots = []
        for y in range(1, h - 1):
            for x in range(1, w - 1):
                if min(x, y, w - 1 - x, h - 1 - y) > 2:
                    continue  # coastal band only
                i = y * w + x
                if i in islands or any(n in islands for n in _grid_neighbors(i, w, h)):
                    continue
                spots.append(i)
        if not spots:
            break
        rng.shuffle(spots)
        for start in spots:
            target = rng.randint(ISLAND_MIN_CELLS, ISLAND_MAX_CELLS)
            isle = {start}
            frontier = _grid_neighbors(start, w, h)
            while len(isle) < target and frontier:
                cand = frontier.pop(rng.randrange(len(frontier)))
                x, y = cand % w, cand // w
                if x == 0 or y == 0 or x == w - 1 or y == h - 1:
                    continue
                if min(x, y, w - 1 - x, h - 1 - y) > 2:
                    continue  # islands stay hugging the coast
                if any(n in islands for n in _grid_neighbors(cand, w, h)):
                    continue
                isle.add(cand)
                frontier.extend(n for n in _grid_neighbors(cand, w, h)
                                if n not in isle and n not in frontier)
            if len(isle) >= ISLAND_MIN_CELLS:
                islands |= isle
                placed += 1
                break
        else:
            break
    return islands


def make_mask(shape, w, h, seed=None, fill=0.62):
    mask = [False] * (w * h)
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0
    if shape == "rectangle":
        return [True] * (w * h)
    if shape == "diamond":
        rx, ry = w / 2.0, h / 2.0
        for y in range(h):
            for x in range(w):
                if abs(x - cx) / rx + abs(y - cy) / ry <= 1.0 + 1e-9:
                    mask[y * w + x] = True
        return mask
    if shape == "hexagon":
        r = min(w, h) / 2.0
        for y in range(h):
            for x in range(w):
                dx, dy = x - cx, y - cy
                if max(abs(dx), abs(dy), abs(dx + dy)) <= r + 1e-9:
                    mask[y * w + x] = True
        return mask
    if shape == "cross":
        t = max(1, int(round(min(w, h) * 0.18)))
        for y in range(h):
            for x in range(w):
                if abs(x - cx) <= t or abs(y - cy) <= t:
                    mask[y * w + x] = True
        return mask
    if shape == "blob":
        rng = random.Random(seed) if seed is not None else random.Random()
        islands = _place_islands(w, h, rng)
        target = max(1, int(w * h * fill))
        # Start the blob as close to the centre as possible without touching
        # an island, so every island keeps its moat of open water.
        centre_cells = sorted(
            (i for i in range(w * h)),
            key=lambda i: (i % w - cx) ** 2 + (i // w - cy) ** 2,
        )
        start = next(
            (i for i in centre_cells
             if not any(n in islands for n in _grid_neighbors(i, w, h))),
            int(cy) * w + int(cx),
        )
        mask[start] = True
        count = 1
        frontier = set()

        def add_nb(i):
            for n in _grid_neighbors(i, w, h):
                if mask[n]:
                    continue
                if any(m in islands for m in _grid_neighbors(n, w, h)):
                    continue  # keep a moat of open water around every island
                frontier.add(n)

        add_nb(start)
        while count < target and frontier:
            cand = rng.choice(tuple(frontier))
            frontier.discard(cand)
            if mask[cand]:
                continue
            mask[cand] = True
            count += 1
            add_nb(cand)
        for i in islands:
            mask[i] = True
        return mask
    raise ValueError(f"Unknown SHAPE {shape!r}")


MASK = make_mask(SHAPE, GRID_W, GRID_H, seed=SHAPE_SEED, fill=BLOB_FILL)


def _generate_objectives(mask, w, h, count, seed=None):
    playable = [i for i, m in enumerate(mask) if m]
    if not playable or count <= 0:
        return []
    cx, cy = (w - 1) / 2.0, (h - 1) / 2.0

    def d2(i):
        x, y = i % w, i // w
        return (x - cx) ** 2 + (y - cy) ** 2

    ranked = sorted(playable, key=d2)
    pool = ranked[: max(1, int(len(ranked) * 0.7))]
    rng = random.Random(seed) if seed is not None else random.Random()
    rng.shuffle(pool)
    chosen = []
    for i in pool:
        if len(chosen) >= count:
            break
        x, y = i % w, i // w
        if any(abs(x - (o % w)) + abs(y - (o // w)) < 2 for o in chosen):
            continue
        chosen.append(i)
    if len(chosen) < count:
        for i in ranked:
            if i not in chosen:
                chosen.append(i)
                if len(chosen) >= count:
                    break
    return chosen


OBJECTIVES = _generate_objectives(MASK, GRID_W, GRID_H, OBJECTIVE_COUNT)
OBJECTIVE_SET = frozenset(OBJECTIVES)


# ============================== questions ==============================
questions = []
BUCKETS = {1: [], 2: [], 3: []}
store = Classroom(os.path.join(BASE_DIR, os.environ.get("ANNEX_DB", "annex.sqlite3")))
game_id = None

# The game master picks which question categories are in play. An empty set
# means "every category"; a saved selection survives restarts in the settings
# table so a class can resume the same narrowed bank.
TOPIC_SETTING = "active_topics"
active_topics = set()


def question_slots(index, raw_answer):
    """Normalise blank answers to a list of accepted spellings per blank."""
    slots = raw_answer if isinstance(raw_answer, list) else [raw_answer]
    if not slots:
        raise ValueError(f"Question {index}: supply at least one blank answer")
    out = []
    for slot in slots:
        variants = slot if isinstance(slot, list) else [slot]
        cleaned = [str(value).strip() for value in variants if str(value).strip()]
        if not cleaned:
            raise ValueError(f"Question {index}: every blank needs an accepted answer")
        out.append(cleaned)
    return out


def question_table(index, raw_table, slots):
    """Validate a trace table; empty cells are the blanks, in reading order."""
    if not isinstance(raw_table, dict):
        raise ValueError(f"Question {index}: a trace table needs columns and rows")
    columns, rows = raw_table.get("columns"), raw_table.get("rows")
    if not isinstance(columns, list) or not columns or not all(
            isinstance(column, str) and column.strip() for column in columns):
        raise ValueError(f"Question {index}: table needs column headings")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"Question {index}: table needs rows")
    blanks = 0
    clean_rows = []
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError(f"Question {index}: every row needs {len(columns)} cells")
        clean = []
        for cell in row:
            if cell is None or (isinstance(cell, str) and not cell.strip()):
                clean.append(None)
                blanks += 1
            else:
                clean.append(str(cell).strip())
        clean_rows.append(clean)
    if blanks != len(slots):
        raise ValueError(f"Question {index}: {blanks} empty cells but {len(slots)} answers")
    return {"columns": [column.strip() for column in columns], "rows": clean_rows}


def validate_questions(raw_list):
    if not isinstance(raw_list, list):
        raise ValueError("Question bank must be a JSON array")
    out = []
    for i, raw in enumerate(raw_list):
        if not isinstance(raw, dict):
            raise ValueError(f"Question {i}: must be an object")
        prompt = raw.get("q")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f'Question {i}: "q" must be a non-empty string')
        prompt = prompt.strip()
        kind = raw.get("type", "choice")
        tier = raw.get("tier", 1)
        if type(tier) is not int or tier not in (1, 2, 3):
            raise ValueError(f"Question {i}: tier must be 1, 2 or 3")
        options = raw.get("options", [])
        answer = raw.get("answer")
        table = raw.get("table")
        if kind in ("choice", "multi", "order"):
            if not isinstance(options, list) or len(options) < 2 or not all(
                    isinstance(o, str) and o.strip() for o in options):
                raise ValueError(f"Question {i}: supply at least two nonempty options")
            options = [o.strip() for o in options]
        else:
            options = []
        if kind == "text":
            if not isinstance(answer, str) or not answer.strip():
                raise ValueError(f"Question {i}: a short answer needs text")
            answer = answer.strip()
        elif kind == "choice":
            if type(answer) is not int or not 0 <= answer < len(options):
                raise ValueError(f"Question {i}: answer must be one option number")
        elif kind == "multi":
            if (not isinstance(answer, list) or not answer
                    or not all(type(n) is int and 0 <= n < len(options) for n in answer)
                    or len(set(answer)) != len(answer)):
                raise ValueError(f"Question {i}: answer must list distinct option numbers")
        elif kind == "order":
            # Options are stored in the correct order and reordered for each player.
            answer = list(range(len(options)))
        elif kind == "code":
            accepted = answer if isinstance(answer, list) else [answer]
            if not accepted or not all(isinstance(a, str) and a.strip() for a in accepted):
                raise ValueError(f"Question {i}: supply one or more accepted code lines")
            answer = [a.strip() for a in accepted]
        elif kind in ("fill", "trace"):
            answer = question_slots(i, answer)
            if kind == "fill":
                blanks = blanks_in(prompt)
                if blanks != list(range(1, len(blanks) + 1)):
                    raise ValueError(f"Question {i}: number the blanks [1], [2], … in order")
                if len(blanks) != len(answer):
                    raise ValueError(f"Question {i}: {len(blanks)} blanks but {len(answer)} answers")
            else:
                table = question_table(i, table, answer)
        else:
            raise ValueError(f"Question {i}: unknown question type {kind!r}")
        out.append({"q": prompt, "type": kind, "tier": tier, "options": options,
                    "answer": answer, "table": table,
                    "topic": str(raw.get("topic") or "").strip() or UNFILED_TOPIC,
                    "explanation": str(raw.get("explanation") or "")})
    return out


def seed_questions():
    if not os.path.exists(QUESTION_FILE):
        return []
    with open(QUESTION_FILE, encoding="utf-8-sig") as source:
        return validate_questions(json.load(source))


def refresh_bank():
    global questions, BUCKETS
    questions = store.bank()
    buckets = {1: [], 2: [], 3: []}
    for q in questions:
        if active_topics and q["topic"] not in active_topics:
            continue
        buckets[q["tier"]].append(q)
    BUCKETS = buckets
    reset_decks()


def topic_summary():
    """Every category in the bank with its question count, A→Z."""
    counts = collections.Counter(q["topic"] for q in questions)
    return [{"name": name, "count": counts[name]}
            for name in sorted(counts, key=str.casefold)]


def active_topic_names():
    """The categories in play; the whole bank until the game master picks."""
    known = [t["name"] for t in topic_summary()]
    if not active_topics:
        return known
    return [name for name in known if name in active_topics]


def playable_question_count():
    return sum(len(bucket) for bucket in BUCKETS.values())


def load_active_topics():
    """Restore the saved category selection at boot."""
    global active_topics
    try:
        stored = json.loads(store.setting(TOPIC_SETTING, "[]") or "[]")
    except (TypeError, ValueError):
        stored = []
    active_topics = ({str(name).strip() for name in stored if str(name).strip()}
                     if isinstance(stored, list) else set())


def set_active_topics(raw_names):
    """Save which categories are drawn; returns the cleaned selection."""
    global active_topics
    if not isinstance(raw_names, list):
        raise ValueError("Send a list of categories")
    known = {t["name"] for t in topic_summary()}
    chosen = {str(name).strip() for name in raw_names if str(name).strip()} & known
    if not chosen:
        raise ValueError("Select at least one category that has questions")
    active_topics = chosen
    store.set_setting(TOPIC_SETTING, json.dumps(sorted(chosen)))
    refresh_bank()
    return sorted(chosen)


def reset_active_topics():
    """Return to the whole bank after it has been replaced wholesale."""
    global active_topics
    active_topics = set()
    store.set_setting(TOPIC_SETTING, "[]")


def bucket_for(root):
    """Enemy capitals always ask from the hardest bucket."""
    owner = tiles[root]
    if owner and capital_owner(root) == owner:
        return 3
    return min(3, region_tier(root) + walls[root])


def draw_question(player, tier):
    """Shuffle-bag draw: no repetition until the bucket is exhausted."""
    for bucket in sorted(BUCKETS, key=lambda b: (abs(b - tier), b)):
        if BUCKETS[bucket]:
            break
    else:
        return None
    deck = player.deck.setdefault(bucket, [])
    if not deck:
        deck = list(BUCKETS[bucket])
        random.shuffle(deck)
        last = player.last_question.get(bucket)
        if last is not None and len(deck) > 1 and deck[-1]["id"] == last:
            deck.insert(0, deck.pop())
        player.deck[bucket] = deck
    q = deck.pop()
    player.last_question[bucket] = q["id"]
    return q


def served_question(q):
    """Shuffle option order per order and remap the answer key with it."""
    if q["type"] not in ("choice", "multi", "order"):
        return q
    order = list(range(len(q["options"])))
    random.shuffle(order)
    position = {old: new for new, old in enumerate(order)}
    options = [q["options"][i] for i in order]
    if q["type"] == "choice":
        answer = position[q["answer"]]
    elif q["type"] == "multi":
        answer = sorted(position[i] for i in q["answer"])
    else:
        answer = [position[i] for i in q["answer"]]
    return {**q, "options": options, "answer": answer}


def record_participant(db, p):
    team = p.team if MODE == "team" else None
    team_name = team_label(team)
    owner = team if team else p.id
    db.execute("""INSERT INTO participants(game,player,name,joined,score,cells,supply,team,team_name)
        VALUES(?,?,?,?,?,?,?,?,?)""",
               (game_id, p.id, p.name, timestamp(), score_of(p.id),
                tile_count_of(owner), p.supply, team, team_name))


# ============================== game state ==============================
state_lock = threading.RLock()
players = {}
tiles = [None] * (GRID_W * GRID_H)
BATTLES = {}  # token -> battle record for every active order

# Points-over-time tracker: one sample per score change (rapid changes inside
# SCORE_SAMPLE_GAP collapse into the last point) so the chart follows every
# swing without flooding clients with points.
SCORE_SAMPLE_GAP = 2.0
SCORE_HISTORY_MAX = 600
score_history = collections.deque(maxlen=SCORE_HISTORY_MAX)
_score_clock = time.monotonic()   # t=0 of the current board
_score_sampled_at = _score_clock
_score_seq = 0


def reset_score_history():
    """Start a fresh timeline when a new board is dealt."""
    global score_history, _score_clock, _score_sampled_at, _score_seq
    score_history = collections.deque(maxlen=SCORE_HISTORY_MAX)
    _score_clock = time.monotonic()
    _score_sampled_at = _score_clock
    _score_seq = 0


def record_scores():
    """Append every faction's points; rapid changes collapse into the last point."""
    global _score_sampled_at, _score_seq
    if not players:
        return
    if MODE == "team":
        scores = {team_id: team_score(team_id) for team_id in TEAMS
                  if faction_members(team_id) or faction_has_land(team_id)}
    else:
        scores = {p.id: score_of(p.id) for p in players.values()}
    if not scores:
        return
    now = time.monotonic()
    if score_history and score_history[-1]["scores"] == scores:
        return
    if score_history and now - _score_sampled_at < SCORE_SAMPLE_GAP:
        # Same point, fresher numbers: keep its sequence so clients replace it.
        score_history[-1] = {"seq": _score_seq, "t": round(now - _score_clock, 1),
                             "scores": scores}
        return
    _score_seq += 1
    score_history.append({"seq": _score_seq, "t": round(now - _score_clock, 1),
                          "scores": scores})
    _score_sampled_at = now


class Player:
    def __init__(self, pid, name, color, conn):
        self.id = pid
        self.name = name
        self.color = color
        self.conn = conn
        self.state = "idle"
        self.deck = {1: [], 2: [], 3: []}
        self.last_question = {}
        self.orders = {}
        self.streak = 0
        self.supply = 2
        self.capital = None
        self.bonus = 0
        # Team mode: the seat the player claimed and its reconnect secret.
        self.team = None
        self.seat = None
        self.claim_token = None
        self.online = True
        self.offline_since = None


def neighbors(idx):
    x, y = idx % GRID_W, idx // GRID_W
    out = []
    if x > 0: out.append(idx - 1)
    if x < GRID_W - 1: out.append(idx + 1)
    if y > 0: out.append(idx - GRID_W)
    if y < GRID_H - 1: out.append(idx + GRID_W)
    return out


def mask_components(mask):
    """Connected land masses of playable cells, biggest first."""
    seen = set()
    out = []
    for i, land in enumerate(mask):
        if not land or i in seen:
            continue
        comp = []
        stack = [i]
        seen.add(i)
        while stack:
            c = stack.pop()
            comp.append(c)
            for n in neighbors(c):
                if mask[n] and n not in seen:
                    seen.add(n)
                    stack.append(n)
        out.append(comp)
    out.sort(key=len, reverse=True)
    return out


COMPONENTS = mask_components(MASK)
MAINLAND = set(COMPONENTS[0]) if COMPONENTS else set()


MIN_REGION_CELLS = 2


def make_regions(salt=None):
    """Partition the land into organic territories (seeded Voronoi + Lloyd)."""
    rng = random.Random(SHAPE_SEED if salt is None else f"{SHAPE_SEED}:{salt}")
    mainland = COMPONENTS[0] if COMPONENTS else []
    islands = COMPONENTS[1:]
    target = max(6, len(mainland) // 4) if mainland else 0

    playable = list(mainland)
    rng.shuffle(playable)
    seeds = []
    for i in playable:
        if len(seeds) >= target:
            break
        x, y = i % GRID_W, i // GRID_W
        if all((x - s % GRID_W) ** 2 + (y - s // GRID_W) ** 2 >= 4 for s in seeds):
            seeds.append(i)
    for i in playable:
        if len(seeds) >= target:
            break
        if i not in seeds:
            seeds.append(i)

    # One seed per island, so each island stays a single territory.
    for comp in islands:
        cx = sum(c % GRID_W for c in comp) / len(comp)
        cy = sum(c // GRID_W for c in comp) / len(comp)
        seeds.append(min(comp, key=lambda c: (c % GRID_W - cx) ** 2 + (c // GRID_W - cy) ** 2))

    def partition():
        clusters = {}
        for comp in COMPONENTS:
            comp_seeds = [s for s in seeds if s in comp]
            for s in comp_seeds:
                clusters[s] = []
            for c in comp:
                x, y = c % GRID_W, c // GRID_W
                best = min(comp_seeds, key=lambda s: (x - s % GRID_W) ** 2 + (y - s // GRID_W) ** 2)
                clusters[best].append(c)
        return clusters

    # Lloyd relaxation: move each seed to its cluster centre a few times.
    for _ in range(3):
        clusters = partition()
        seeds = []
        for s, cells in clusters.items():
            if not cells:
                seeds.append(s)
                continue
            cx = sum(c % GRID_W for c in cells) / len(cells)
            cy = sum(c // GRID_W for c in cells) / len(cells)
            seeds.append(min(cells, key=lambda c: (c % GRID_W - cx) ** 2 + (c // GRID_W - cy) ** 2))
        seeds = list(dict.fromkeys(seeds))
        for i in playable:
            if len(seeds) >= target + len(islands):
                break
            if i not in seeds:
                seeds.append(i)

    regions = {s: cells for s, cells in partition().items() if cells}

    # Absorb any sliver left below the minimum size.
    while True:
        root_map = {c: r for r, cells in regions.items() for c in cells}
        small = sorted((r for r, cells in regions.items() if len(cells) < MIN_REGION_CELLS),
                       key=lambda r: len(regions[r]))
        if not small:
            break
        merged = False
        for r in small:
            if r not in regions:
                continue
            links = {}
            for c in regions[r]:
                for n in neighbors(c):
                    other = root_map.get(n)
                    if other is not None and other != r:
                        links[other] = links.get(other, 0) + 1
            if not links:
                continue
            best = max(links, key=lambda o: (links[o], -len(regions[o])))
            regions[best] = sorted(regions[best] + regions.pop(r))
            merged = True
            break
        if not merged:
            break

    return {min(cells): sorted(cells) for cells in regions.values()}


def derive_adjacency(regions):
    """Borders and ferry routes for a partition, against the current mainland.

    Islands never touch the mainland, so they join the war by ferry: the
    nearest coastal territories become sea-linked neighbours (drawn as
    dashed routes).
    """
    root = {cell: r for r, cells in regions.items() for cell in cells}
    adjacent = {r: {root[n] for cell in cells for n in neighbors(cell)
                    if n in root and root[n] != r} for r, cells in regions.items()}
    links = set()
    for r, cells in regions.items():
        if MAINLAND.intersection(cells):
            continue
        distances = {}
        for other, other_cells in regions.items():
            if not MAINLAND.intersection(other_cells):
                continue
            distances[other] = min(abs(c % GRID_W - o % GRID_W) + abs(c // GRID_W - o // GRID_W)
                                   for c in cells for o in other_cells)
        ranked = sorted(distances, key=lambda other: (distances[other], other))
        for other in ranked[:2 if len(cells) >= 4 else 1]:
            links.add(frozenset((r, other)))
            adjacent[r].add(other)
            adjacent[other].add(r)
    return root, adjacent, links


REGIONS = make_regions()
ROOT, ADJACENT, SEA_LINKS = derive_adjacency(REGIONS)

walls = dict.fromkeys(REGIONS, 0)
revisions = dict.fromkeys(REGIONS, 0)


# ============================== geography ==============================
FALLBACK_NAMES = [
    "Ashford", "Brindlewood", "Caelum", "Dunmere", "Eastwatch", "Fairhaven",
    "Greystone", "Hollowmere", "Ironbridge", "Jadeport", "Kestrel Point",
    "Larkspur", "Moorvale", "Northgate", "Oakhaven", "Pinecrest", "Quarry Hill",
    "Ravenswood", "Saltmarsh", "Thornbury", "Umberdale", "Vale End", "Westreach",
    "Yarrowfield", "Zephyr Bay", "Amberfall", "Blackwater", "Copperfield",
    "Dragon's Rest", "Emberlyn", "Frosthold", "Glasswind", "Havenrock", "Ivyhollow",
]
NAME_SUFFIXES = ["II", "III", "IV", "V", "VI", "VII"]

# Strategic land values are computed from each territory's position on the
# board and quantised to VALUE_STEP so the numbers stay readable.
VALUE_MIN = 1500
VALUE_MAX = 4000
VALUE_STEP = 100

# Names are dealt per game so a board reset reads as a new map; values are
# derived from the map's strategic shape and stay true to the ground.
NAMES = {}
VALUES = {}
_generation = 0


def load_name_pool():
    try:
        with open(TERRITORY_FILE, encoding="utf-8-sig") as source:
            raw = json.load(source)
    except (OSError, json.JSONDecodeError):
        return list(FALLBACK_NAMES)
    names = raw.get("names") if isinstance(raw, dict) else raw
    if not isinstance(names, list):
        return list(FALLBACK_NAMES)
    cleaned = [" ".join(str(name).split()) for name in names if str(name).strip()]
    return cleaned or list(FALLBACK_NAMES)


NAME_POOL = load_name_pool()


def territory_components(removed=None):
    """Connected components of the territory graph, optionally without one root."""
    remaining = {r for r in REGIONS if r != removed}
    count = 0
    while remaining:
        count += 1
        stack = [remaining.pop()]
        while stack:
            for nxt in ADJACENT[stack.pop()]:
                if nxt in remaining:
                    remaining.remove(nxt)
                    stack.append(nxt)
    return count


def neighbour_splits(root):
    """Clusters among a territory's neighbours once that territory is crossed."""
    nearby = set(ADJACENT[root])
    groups = 0
    while nearby:
        groups += 1
        stack = [nearby.pop()]
        while stack:
            for nxt in ADJACENT[stack.pop()]:
                if nxt in nearby:
                    nearby.remove(nxt)
                    stack.append(nxt)
    return max(0, groups - 1)


def strategic_values():
    """Land value from map position instead of chance.

    Hubs touch many borders and strike anywhere; a chokepoint splits the map
    when held, and a corridor funnels several approaches through one border;
    objective neighbours are the staging ground for the triple-value stars;
    islands are safe bolt-holes behind their ferries; larger territories ask
    harder questions, so they pay a little more.
    """
    roots = sorted(REGIONS)
    if not roots:
        return {}
    base_components = territory_components()
    max_degree = max(len(ADJACENT[r]) for r in roots) or 1
    max_cells = max(len(REGIONS[r]) for r in roots)
    sea_pairs = {frozenset(pair) for pair in SEA_LINKS}
    scores = {}
    for root in roots:
        cells = REGIONS[root]
        score = 1.4 * len(ADJACENT[root]) / max_degree
        if territory_components(root) > base_components:
            score += 0.9
        else:
            score += 0.45 * min(2, neighbour_splits(root))
        staging = sum(1 for n in ADJACENT[root]
                      if OBJECTIVE_SET.intersection(REGIONS.get(n, ())))
        score += 0.45 * min(2, staging)
        if not MAINLAND.intersection(cells):
            score += 0.7
        elif any(frozenset((root, n)) in sea_pairs for n in ADJACENT[root]):
            score += 0.35
        if max_cells > MIN_REGION_CELLS:
            score += 0.5 * (len(cells) - MIN_REGION_CELLS) / (max_cells - MIN_REGION_CELLS)
        scores[root] = score
    top = max(scores.values()) or 1.0
    span = VALUE_MAX - VALUE_MIN
    return {root: VALUE_MIN + round(scores[root] / top * span / VALUE_STEP) * VALUE_STEP
            for root in roots}


def assign_geography():
    """Deal a unique name and a land value to every territory on the board."""
    global _generation, NAMES, VALUES
    _generation += 1
    rng = random.Random(f"{SHAPE_SEED}:geo:{_generation}") if SHAPE_SEED else random.Random()
    roots = sorted(REGIONS)
    pool = list(NAME_POOL)
    rng.shuffle(pool)
    extra = 0
    while len(pool) < len(roots):
        suffix = NAME_SUFFIXES[min(extra // len(NAME_POOL), len(NAME_SUFFIXES) - 1)]
        pool.append(f"{NAME_POOL[extra % len(NAME_POOL)]} {suffix}")
        extra += 1
    NAMES = {root: pool[index] for index, root in enumerate(roots)}
    VALUES = strategic_values()


assign_geography()


def capital_owner(root):
    """Player id whose capital sits on this territory (individual mode)."""
    for player in players.values():
        if player.capital == root:
            return player.id
    return None


def capital_owner_faction(root):
    """Faction id whose capital sits here: a team id or a player id."""
    if MODE == "team":
        for team_id, capital in TEAM_CAPITALS.items():
            if capital == root:
                return team_id
        return None
    return capital_owner(root)


def faction_of(player):
    """Team id in team mode, player id in individual mode."""
    if player is None:
        return None
    return player.team if MODE == "team" else player.id


def faction_name(fid):
    if fid is None:
        return ""
    if MODE == "team":
        return TEAMS.get(fid, {}).get("name", "a rival team")
    player = players.get(fid)
    return player.name if player is not None else "a rival"


def team_label(team_id):
    """Name of a team, or an empty string outside team play."""
    return TEAMS.get(team_id, {}).get("name", "") if team_id else ""


def faction_color(fid):
    if MODE == "team":
        return TEAMS.get(fid, {}).get("color", COLORS[0])
    player = players.get(fid)
    return player.color if player is not None else COLORS[0]


def faction_members(fid):
    if MODE == "team":
        return [p for p in players.values() if p.team == fid]
    player = players.get(fid)
    return [player] if player is not None else []


def faction_online(fid):
    return [p for p in faction_members(fid) if p.online and p.conn is not None]


def faction_has_land(fid):
    return any(tiles[r] == fid for r in REGIONS)


def land_value(root):
    return VALUES.get(root, VALUE_MIN)


def set_owner(root, owner):
    for cell in REGIONS[root]:
        tiles[cell] = owner
    walls[root] = 0
    revisions[root] += 1


def region_distance(a, b):
    """Shortest grid distance between two territories."""
    return min(abs(c % GRID_W - o % GRID_W) + abs(c // GRID_W - o // GRID_W)
               for c in REGIONS[a] for o in REGIONS[b])


def capital_sites():
    """Every capital already on the board, whichever path founded it."""
    sites = set(TEAM_CAPITALS.values())
    sites.update(p.capital for p in players.values() if p.capital is not None)
    return sites


def next_to_capital(root, capitals):
    """True when this territory shares a border or a ferry route with a capital."""
    return bool(ADJACENT[root] & capitals)


def choose_capital_site():
    """A free territory, as far as possible from existing capitals.

    Sites touching a capital (shared border or ferry route) are only used
    once no spaced site is left, so capitals never start side by side while
    the board still offers room.
    """
    free = [r for r in REGIONS if tiles[r] is None]
    if not free:
        return None
    capitals = capital_sites()
    if capitals:
        spaced = [r for r in free if not next_to_capital(r, capitals)]
        if spaced:
            free = spaced
    ordinary = [r for r in free if not OBJECTIVE_SET.intersection(REGIONS[r])]
    mainland = [r for r in ordinary if MAINLAND.intersection(REGIONS[r])]
    pool = mainland or ordinary or free
    if not capitals:
        return random.choice(pool)
    return max(pool, key=lambda r: min(region_distance(r, cap) for cap in capitals))


def spawn(player, make_capital=False):
    """Place a player on the cheapest free territory and optionally crown it.

    A newly founded capital avoids territories touching an existing capital,
    so capitals stay apart while the board leaves any choice.
    """
    free = [r for r in REGIONS if tiles[r] is None]
    if not free:
        return False
    if make_capital:
        capitals = capital_sites()
        spaced = [r for r in free if not next_to_capital(r, capitals)]
        if spaced:
            free = spaced
    smallest = min(len(REGIONS[r]) for r in free)
    pool = [r for r in free if len(REGIONS[r]) == smallest]
    ordinary = [r for r in pool if not OBJECTIVE_SET.intersection(REGIONS[r])]
    root = random.choice(ordinary or pool)
    set_owner(root, player.id)
    if make_capital:
        player.capital = root
    return True


def found_team_capital(team):
    """Give a team its one starting territory: the national capital.

    The team's first member founds it; later members add no land at all, so
    every further territory must be captured. Called again by a session
    reset. Returns the root, or None when no free site is left.
    """
    if team in TEAM_CAPITALS:
        return TEAM_CAPITALS[team]
    root = choose_capital_site()
    if root is None:
        return None
    set_owner(root, team)
    TEAM_CAPITALS[team] = root
    return root


def ensure_territory(pid):
    """Guard against a player being left without land."""
    player = players.get(pid)
    if player is None or any(tiles[r] == pid for r in REGIONS):
        return
    spawn(player, make_capital=player.capital is None)


def ensure_faction_territory(fid):
    """Guard against a faction being left without land."""
    if fid is None or faction_has_land(fid):
        return
    if MODE != "team":
        ensure_territory(fid)
        return
    capital = TEAM_CAPITALS.get(fid)
    if capital is not None:
        set_owner(capital, fid)
        return
    root = choose_capital_site()
    if root is not None:
        set_owner(root, fid)
        TEAM_CAPITALS[fid] = root


TIERS = {root: min(3, max(1, (len(cells) + 1) // 2)) for root, cells in REGIONS.items()}


_map_salt = 0


def rebuild_map():
    """Draw a fresh territory partition and reset all map-derived state.

    Used by the game master's "new session" action: the land mask stays the
    same but the borders move, so every client is sent the new geometry.
    """
    global REGIONS, ROOT, ADJACENT, SEA_LINKS, TIERS, walls, revisions, _map_salt
    _map_salt += 1
    regions = make_regions(_map_salt)
    REGIONS = regions
    ROOT, ADJACENT, SEA_LINKS = derive_adjacency(regions)
    TIERS = {r: min(3, max(1, (len(cells) + 1) // 2)) for r, cells in regions.items()}
    walls = dict.fromkeys(REGIONS, 0)
    revisions = dict.fromkeys(REGIONS, 0)


# ============================== map recipes ==============================
# The Create session dialog hands the server a recipe; these bounds keep a
# stray value from producing a board nobody can play (or draw).
MAP_SHAPES = ("blob", "rectangle", "diamond", "hexagon", "cross")
MAP_SIDE_RANGE = (8, 40)
MAP_ISLANDS_RANGE = (0, 12)
MAP_FILL_RANGE = (0.30, 0.95)
MAP_OBJECTIVES_RANGE = (0, 12)


def map_settings():
    """The map recipe in play, ready for the dashboard dialog and summary."""
    return {"shape": SHAPE, "width": GRID_W, "height": GRID_H,
            "islands": ISLAND_COUNT, "fill": round(BLOB_FILL, 2),
            "objectives": OBJECTIVE_COUNT, "seed": SHAPE_SEED or ""}


def clean_map_settings(raw):
    """Validate a map recipe from the dashboard; raises ValueError.

    Missing fields fall back to the recipe already in play, so a partial
    request still redraws a sane board.
    """
    if not isinstance(raw, dict):
        raise ValueError("Map settings must be an object")
    shape = str(raw.get("shape") or SHAPE).lower()
    if shape not in MAP_SHAPES:
        raise ValueError("Shape must be one of " + ", ".join(MAP_SHAPES))
    seed = raw.get("seed")
    if seed is not None:
        seed = str(seed).strip()[:40] or None

    def number(key, label, default, bounds, whole=True):
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} must be a number")
        if whole and int(value) != value:
            raise ValueError(f"{label} must be a whole number")
        low, high = bounds
        if not low <= value <= high:
            raise ValueError(f"{label} must be between {low} and {high}")
        return int(value) if whole else round(float(value), 2)

    return {
        "shape": shape,
        "width": number("width", "Width", GRID_W, MAP_SIDE_RANGE),
        "height": number("height", "Height", GRID_H, MAP_SIDE_RANGE),
        "islands": number("islands", "Islands", ISLAND_COUNT, MAP_ISLANDS_RANGE),
        "fill": number("fill", "Land fill", round(BLOB_FILL, 2), MAP_FILL_RANGE, whole=False),
        "objectives": number("objectives", "Objectives", OBJECTIVE_COUNT, MAP_OBJECTIVES_RANGE),
        "seed": seed,
    }


def configure_map(raw):
    """Redraw the whole board from a map recipe.

    Every map-derived global is swapped for the new board before play
    resumes; a failure restores the previous globals, so a bad recipe never
    leaves the server half-way between two maps.
    """
    global GRID_W, GRID_H, SHAPE, SHAPE_SEED, BLOB_FILL, ISLAND_COUNT, OBJECTIVE_COUNT
    global MASK, COMPONENTS, MAINLAND, OBJECTIVES, OBJECTIVE_SET
    global REGIONS, ROOT, ADJACENT, SEA_LINKS, TIERS, walls, revisions, tiles, _map_salt
    settings = clean_map_settings(raw)
    keys = ("GRID_W", "GRID_H", "SHAPE", "SHAPE_SEED", "BLOB_FILL", "ISLAND_COUNT",
            "OBJECTIVE_COUNT", "MASK", "COMPONENTS", "MAINLAND", "OBJECTIVES",
            "OBJECTIVE_SET", "REGIONS", "ROOT", "ADJACENT", "SEA_LINKS", "TIERS",
            "walls", "revisions", "tiles", "_map_salt")
    snapshot = {key: globals()[key] for key in keys}
    try:
        GRID_W, GRID_H = settings["width"], settings["height"]
        SHAPE, BLOB_FILL = settings["shape"], settings["fill"]
        ISLAND_COUNT, OBJECTIVE_COUNT = settings["islands"], settings["objectives"]
        SHAPE_SEED = settings["seed"]
        seed = SHAPE_SEED or secrets.token_hex(4)
        MASK = make_mask(SHAPE, GRID_W, GRID_H, seed=seed, fill=BLOB_FILL)
        COMPONENTS = mask_components(MASK)
        if not COMPONENTS:
            raise ValueError("That recipe leaves no land on the board")
        MAINLAND = set(COMPONENTS[0])
        OBJECTIVES = _generate_objectives(MASK, GRID_W, GRID_H, OBJECTIVE_COUNT, seed=seed)
        OBJECTIVE_SET = frozenset(OBJECTIVES)
        REGIONS = make_regions()
        ROOT, ADJACENT, SEA_LINKS = derive_adjacency(REGIONS)
        TIERS = {r: min(3, max(1, (len(cells) + 1) // 2)) for r, cells in REGIONS.items()}
        walls = dict.fromkeys(REGIONS, 0)
        revisions = dict.fromkeys(REGIONS, 0)
        tiles = [None] * (GRID_W * GRID_H)
        _map_salt = 0
    except Exception:
        globals().update(snapshot)
        raise


def region_tier(root):
    """Territory size class: 2 cells = Outpost, 3-4 = Depot, 5+ = Citadel."""
    return TIERS.get(root, 1)


def targets(pid):
    """Every reachable territory not already under the faction's active orders."""
    player = players.get(pid)
    if player is None:
        return []
    fid = faction_of(player)
    own = {r for r in REGIONS if tiles[r] == fid}
    if not own:
        return sorted(REGIONS)
    busy = {b["root"] for b in BATTLES.values()
            if b["status"] == "pending" and b["attacker"] in players
            and faction_of(players[b["attacker"]]) == fid}
    frontier = {n for r in own for n in ADJACENT[r]
                if tiles[n] != fid and n not in busy}
    upgrades = {r for r in own
                if walls[r] < 2 and player.supply > walls[r] and r not in busy}
    return sorted(frontier | upgrades)


def target_still_valid(fid, root):
    """Is this order still legal for the faction? Active-order locks ignored."""
    if tiles[root] == fid:
        return True
    if not faction_has_land(fid):
        return True  # a landless faction may strike anywhere to found its capital
    return any(tiles[n] == fid for n in ADJACENT[root])


def territory_count_of(fid):
    return sum(1 for r in REGIONS if tiles[r] == fid)


def land_score(fid):
    """Land value of everything a faction owns, plus its walls."""
    total = 0
    for root, cells in REGIONS.items():
        if tiles[root] != fid:
            continue
        value = land_value(root)
        if OBJECTIVE_SET.intersection(cells):
            total += value * OBJECTIVE_MULTIPLIER
        elif capital_owner_faction(root) == fid:
            total += value * CAPITAL_MULTIPLIER
        else:
            total += value
        total += walls[root] * WALL_SCORE
    return total


def team_score(team_id):
    return land_score(team_id) + sum(p.bonus for p in faction_members(team_id))


def score_of(pid):
    """Land value of everything owned, plus walls and capital bounties."""
    player = players.get(pid)
    if player is None:
        return 0
    if MODE == "team":
        return team_score(player.team)
    return land_score(pid) + player.bonus


def tile_count_of(fid):
    return sum(1 for t in tiles if t == fid)


def objective_count_of(fid):
    return sum(1 for i, t in enumerate(tiles) if t == fid and i in OBJECTIVE_SET)


def players_list():
    return [{
        "id": p.id, "name": p.name, "color": p.color,
        "score": score_of(p.id),
        "tiles": tile_count_of(faction_of(p)),
        "supply": p.supply, "targets": targets(p.id),
        "objectives": objective_count_of(faction_of(p)),
        "streak": p.streak, "capital": p.capital, "bonus": p.bonus,
        "orders": len(p.orders),
        "team": p.team, "online": bool(p.online and p.conn is not None),
        "seat": p.seat,
    } for p in players.values()]


def teams_list():
    if MODE != "team":
        return []
    out = []
    for team in TEAMS.values():
        members = faction_members(team["id"])
        out.append({
            "id": team["id"], "name": team["name"], "color": team["color"],
            "score": team_score(team["id"]),
            "tiles": tile_count_of(team["id"]),
            "objectives": objective_count_of(team["id"]),
            "online": sum(1 for p in members if p.online and p.conn is not None),
            "members": len(members),
            "capital": TEAM_CAPITALS.get(team["id"]),
        })
    return out


def admin_players_list():
    return [{
        "id": p.id, "name": p.name, "color": p.color,
        "score": score_of(p.id),
        "tiles": tile_count_of(faction_of(p)),
        "objectives": objective_count_of(faction_of(p)),
        "streak": p.streak,
        "state": p.state if p.conn is not None else "offline",
        "capital": NAMES.get(p.capital, "") if p.capital is not None else "",
        "bonus": p.bonus,
        "team": p.team,
        "teamName": team_label(p.team),
        "seat": p.seat,
        "online": bool(p.online and p.conn is not None),
    } for p in players.values()]


def capital_payload():
    """Capitals keyed by faction id: a team id in team mode, a player id otherwise."""
    if MODE == "team":
        return dict(TEAM_CAPITALS)
    return {p.id: p.capital for p in players.values() if p.capital is not None}


def build_state():
    with state_lock:
        record_scores()
        return {"type": "state", "tiles": list(tiles), "players": players_list(),
                "walls": walls.copy(), "paused": paused, "phase": phase,
                "names": NAMES.copy(), "values": VALUES.copy(),
                "capitals": capital_payload(),
                "mode": MODE, "teams": teams_list(), "seats": seats_payload(),
                "battles": battles_list(),
                "sample": score_history[-1] if score_history else None}


def broadcast_map():
    """Resend the full board after a redraw or a mode change."""
    payload = {
        "type": "newMap",
        "grid": {"w": GRID_W, "h": GRID_H},
        "mask": list(MASK), "regions": REGIONS, "tiers": TIERS,
        "seaLinks": [sorted(pair) for pair in SEA_LINKS],
        "objectives": list(OBJECTIVES),
        "capitalBounty": CAPITAL_BOUNTY,
        "capitalSupply": CAPITAL_SUPPLY,
        "history": list(score_history),
    }
    payload.update({k: v for k, v in build_state().items() if k != "type"})
    broadcast(payload)


def pick_color():
    counts = {c: 0 for c in COLORS}
    for p in players.values():
        counts[p.color] = counts.get(p.color, 0) + 1
    return min(COLORS, key=lambda c: (counts[c], COLORS.index(c)))


def sanitize_name(raw):
    text = "".join(ch for ch in str(raw or "") if ch.isprintable())
    return " ".join(text.split())[:20]


# ============================== teams / roster ==============================
FALLBACK_TEAM_NAMES = [
    "Aurelia", "Brenmark", "Calderon", "Dravonia", "Eldmere", "Ferrun",
    "Galeon", "Havrane", "Ilyria", "Jorvale", "Kestrel", "Lumeria",
    "Mordane", "Norvale", "Ostrava", "Pellara", "Quillon", "Ravenshold",
    "Sylvania", "Tarnwick", "Umbria", "Valdoria", "Wexford", "Ysolde",
    "Zephyria", "Aldermoor", "Brannoch", "Cindral", "Dunhollow", "Emberfall",
]


def load_team_name_pool():
    try:
        with open(TEAM_FILE, encoding="utf-8-sig") as source:
            raw = json.load(source)
    except (OSError, json.JSONDecodeError):
        return list(FALLBACK_TEAM_NAMES)
    names = raw.get("names") if isinstance(raw, dict) else raw
    if not isinstance(names, list):
        return list(FALLBACK_TEAM_NAMES)
    cleaned = [" ".join(str(name).split())[:24] for name in names if str(name).strip()]
    return cleaned or list(FALLBACK_TEAM_NAMES)


TEAM_NAME_POOL = load_team_name_pool()


def new_team_id():
    return "t_" + uuid.uuid4().hex[:8]


def new_seat_id():
    return "s_" + uuid.uuid4().hex[:8]


def pick_team_color():
    used = {team["color"] for team in TEAMS.values()}
    for color in COLORS:
        if color not in used:
            return color
    return COLORS[len(TEAMS) % len(COLORS)]


def unique_team_name(extra=()):
    used = {team["name"].casefold() for team in TEAMS.values()}
    used.update(str(name).casefold() for name in extra)
    pool = [name for name in TEAM_NAME_POOL if name.casefold() not in used]
    if pool:
        return random.choice(pool)
    base = random.choice(TEAM_NAME_POOL)
    suffix = 2
    while f"{base} {suffix}".casefold() in used:
        suffix += 1
    return f"{base} {suffix}"


def seed_roster(count=4):
    for _ in range(count):
        team_id = new_team_id()
        TEAMS[team_id] = {"id": team_id, "name": unique_team_name(),
                          "color": pick_team_color()}


def load_roster():
    """Restore the saved mode and roster at boot; seed teams for a new class."""
    global MODE, TEAMS, SEATS
    stored_mode = store.setting(MODE_SETTING, "individual")
    MODE = stored_mode if stored_mode in ("individual", "team") else "individual"
    TEAMS, SEATS = {}, {}
    try:
        data = json.loads(store.setting(ROSTER_SETTING, "{}") or "{}")
    except (TypeError, ValueError):
        data = {}
    teams = data.get("teams") if isinstance(data, dict) else None
    seats = data.get("seats") if isinstance(data, dict) else None
    for item in teams if isinstance(teams, list) else []:
        if not isinstance(item, dict):
            continue
        team_id = str(item.get("id") or "").strip() or new_team_id()
        name = " ".join(str(item.get("name") or "").split())[:24]
        if (not name or team_id in TEAMS
                or any(t["name"].casefold() == name.casefold() for t in TEAMS.values())):
            continue
        color = item.get("color")
        if color not in COLORS:
            color = pick_team_color()
        TEAMS[team_id] = {"id": team_id, "name": name, "color": color}
    seat_names = set()
    for item in seats if isinstance(seats, list) else []:
        if not isinstance(item, dict):
            continue
        seat_id = str(item.get("id") or "").strip() or new_seat_id()
        name = " ".join(str(item.get("name") or "").split())[:20]
        team_id = str(item.get("team") or "").strip()
        if (not name or seat_id in SEATS or team_id not in TEAMS
                or name.casefold() in seat_names):
            continue
        if sum(1 for s in SEATS.values() if s["team"] == team_id) >= MAX_SEATS_PER_TEAM:
            continue
        SEATS[seat_id] = {"id": seat_id, "name": name, "team": team_id}
        seat_names.add(name.casefold())
    if MODE == "team" and not TEAMS:
        seed_roster()
        save_roster()


def save_roster():
    data = {
        "version": 1,
        "teams": [{"id": t["id"], "name": t["name"], "color": t["color"]}
                  for t in TEAMS.values()],
        "seats": [{"id": s["id"], "name": s["name"], "team": s["team"]}
                  for s in SEATS.values()],
    }
    store.set_setting(ROSTER_SETTING, json.dumps(data))


def seat_state(seat_id):
    claim = CLAIMS.get(seat_id)
    if claim is not None:
        player = players.get(claim.get("player"))
        if player is not None and player.online and player.conn is not None:
            return "online"
        return "claimed"
    if seat_id in RESERVATIONS:
        return "reserved"
    return "free"


def seats_payload():
    now = time.time()
    out = []
    for seat in SEATS.values():
        state = seat_state(seat["id"])
        row = {"id": seat["id"], "name": seat["name"], "team": seat["team"],
               "state": state, "online": state == "online"}
        reservation = RESERVATIONS.get(seat["id"])
        if reservation is not None:
            row["reservedMs"] = max(0, round((reservation["until"] - now) * 1000))
        out.append(row)
    return out


def admin_roster_payload():
    teams = []
    for team in TEAMS.values():
        seats = [s for s in SEATS.values() if s["team"] == team["id"]]
        teams.append({
            "id": team["id"], "name": team["name"], "color": team["color"],
            "score": team_score(team["id"]) if MODE == "team" else 0,
            "seats": len(seats),
            "claimed": sum(1 for s in seats if s["id"] in CLAIMS),
            "online": sum(1 for s in seats
                          if seat_state(s["id"]) == "online"),
        })
    return {"mode": MODE, "teams": teams, "seats": seats_payload(),
            "claims": len(CLAIMS)}


def apply_roster(data):
    """Replace the whole roster atomically after validating every name."""
    if not isinstance(data, dict):
        raise ValueError("Send teams and seats")
    raw_teams = data.get("teams")
    raw_seats = data.get("seats")
    if not isinstance(raw_teams, list) or not isinstance(raw_seats, list):
        raise ValueError("Send a list of teams and a list of seats")

    teams = {}
    team_names = set()
    for item in raw_teams:
        if not isinstance(item, dict):
            raise ValueError("Every team must be an object")
        team_id = str(item.get("id") or "").strip() or new_team_id()
        if team_id in teams:
            raise ValueError("Two teams share an id")
        name = " ".join(str(item.get("name") or "").split())[:24]
        if not name:
            raise ValueError("Every team needs a name")
        if name.casefold() in team_names:
            raise ValueError(f"Two teams cannot both be called {name}")
        team_names.add(name.casefold())
        color = item.get("color")
        if color not in COLORS:
            color = COLORS[len(teams) % len(COLORS)]
        teams[team_id] = {"id": team_id, "name": name, "color": color}

    seats = {}
    seat_names = set()
    per_team = collections.Counter()
    for item in raw_seats:
        if not isinstance(item, dict):
            raise ValueError("Every seat must be an object")
        seat_id = str(item.get("id") or "").strip() or new_seat_id()
        if seat_id in seats:
            raise ValueError("Two seats share an id")
        name = " ".join(str(item.get("name") or "").split())[:20]
        if not name:
            raise ValueError("Every seat needs a name")
        if name.casefold() in seat_names:
            raise ValueError(f"{name} is listed twice")
        team_id = str(item.get("team") or "").strip()
        if team_id not in teams:
            raise ValueError(f"{name} needs a team")
        per_team[team_id] += 1
        if per_team[team_id] > MAX_SEATS_PER_TEAM:
            raise ValueError(f"At most {MAX_SEATS_PER_TEAM} seats per team")
        seats[seat_id] = {"id": seat_id, "name": name, "team": team_id}
        seat_names.add(name.casefold())

    for seat_id in CLAIMS:
        old = SEATS.get(seat_id)
        new = seats.get(seat_id)
        if old is None or new is None:
            raise RuntimeError("Release claimed names before removing them")
        if new["name"] != old["name"] or new["team"] != old["team"]:
            raise RuntimeError("Release claimed names before renaming or moving them")

    for seat_id in list(RESERVATIONS):
        if seat_id not in seats:
            _drop_reservation(seat_id)

    TEAMS.clear()
    TEAMS.update(teams)
    SEATS.clear()
    SEATS.update(seats)
    for player in players.values():
        team = TEAMS.get(player.team)
        if team is not None:
            player.color = team["color"]
    save_roster()


def reroll_team(team_id):
    if team_id not in TEAMS:
        raise LookupError("Team not found")
    if phase in ("running", "paused"):
        raise RuntimeError("Stop the session before rerolling team names")
    if any(CLAIMS.get(seat["id"]) for seat in SEATS.values() if seat["team"] == team_id):
        raise RuntimeError("Release that team's claimed names first")
    TEAMS[team_id]["name"] = unique_team_name()
    save_roster()


def reset_mode_board():
    """Clear the board when switching modes; the mode owns the tile id space."""
    global game_id, phase, paused
    with state_lock:
        for player in players.values():
            clear_order(player)
        for root in REGIONS:
            set_owner(root, None)
        TEAM_CAPITALS.clear()
        for player in players.values():
            player.bonus = 0
            player.supply = 2
            player.streak = 0
            player.capital = None
        assign_geography()
        reset_score_history()
        phase, paused = "lobby", False
        with store.transaction() as db:
            game_id = store.new_game(db)


def set_mode(raw_mode):
    """Switch individual/team sessions; only an empty, unclaimed board may move."""
    global MODE
    mode = str(raw_mode or "").strip().lower()
    if mode not in ("individual", "team"):
        raise ValueError("Mode must be individual or team")
    if CLAIMS:
        raise RuntimeError("Release every claimed name before changing the mode")
    if any(p.online for p in players.values()):
        raise RuntimeError("All students must disconnect before changing the mode")
    with state_lock:
        for seat_id in list(RESERVATIONS):
            _drop_reservation(seat_id)
    if mode == MODE:
        if mode == "team" and not TEAMS:
            seed_roster()
            save_roster()
        return MODE
    MODE = mode
    # Any player still held by the individual grace window is offline and
    # cannot follow the switch, so the new session starts from an empty room.
    for pid in [p.id for p in players.values()]:
        retire_player(pid)
    if mode == "team" and not TEAMS:
        seed_roster()
    save_roster()
    store.set_setting(MODE_SETTING, MODE)
    reset_mode_board()
    return MODE


# ============================== seat claims ==============================
def _reservation_timer(seat_id, token):
    """Free a seat automatically when the confirmation dialog is abandoned."""
    def expire():
        with state_lock:
            reservation = RESERVATIONS.get(seat_id)
            if reservation is None or reservation["token"] != token:
                return
            RESERVATIONS.pop(seat_id, None)
        broadcast(build_state())

    timer = threading.Timer(SEAT_RESERVE_SECONDS, expire)
    timer.daemon = True
    timer.start()
    return timer


def _drop_reservation(seat_id):
    reservation = RESERVATIONS.pop(seat_id, None)
    if reservation is None:
        return
    timer = reservation.get("timer")
    if timer is not None:
        timer.cancel()


def reserve_seat(conn, seat_id):
    """Hold a name for this connection while the student reads the prompt."""
    if MODE != "team":
        refuse(conn, "This session uses individual names.")
        return
    with state_lock:
        seat = SEATS.get(seat_id)
        if seat is None:
            refuse(conn, "That name is no longer on the roster.")
            return
        claim = CLAIMS.get(seat_id)
        if claim is not None:
            player = players.get(claim.get("player"))
            if player is not None and player.online and player.conn is not None:
                message = "This name is already in play on another device."
            else:
                message = "This name is claimed — reconnect from the same browser or ask the host to release it."
            refuse(conn, message)
            return
        current = RESERVATIONS.get(seat_id)
        if current is not None and current["conn"] is not conn and current["until"] > time.time():
            refuse(conn, "Someone else is choosing this name right now.")
            return
        _drop_reservation(seat_id)
        token = secrets.token_hex(8)
        RESERVATIONS[seat_id] = {"token": token, "conn": conn,
                                 "until": time.time() + SEAT_RESERVE_SECONDS}
        RESERVATIONS[seat_id]["timer"] = _reservation_timer(seat_id, token)
        conn.send_json({"type": "reserved", "seat": seat_id, "name": seat["name"],
                        "team": seat["team"],
                        "reservedMs": SEAT_RESERVE_SECONDS * 1000})
    broadcast(build_state())


def release_reservation(conn, seat_id):
    with state_lock:
        reservation = RESERVATIONS.get(seat_id)
        if reservation is None or reservation["conn"] is not conn:
            return
        _drop_reservation(seat_id)
    broadcast(build_state())


def drop_claim(seat_id, reason=None):
    """Free a seat and detach its player while the team keeps the land."""
    claim = CLAIMS.pop(seat_id, None)
    _drop_reservation(seat_id)
    if claim is None:
        return None
    player = players.pop(claim.get("player"), None)
    if player is None:
        return None
    conn = player.conn
    withdraw_orders(player)
    player.online = False
    player.conn = None
    if conn is not None:
        conn.player_id = None
        if reason:
            try:
                conn.send_json({"type": "notice", "message": reason})
                conn._send_frame(b"", OP_CLOSE)
            except Exception:
                pass
    return player


def release_seat(seat_id, reason="Your name was released by the game master."):
    with state_lock:
        player = drop_claim(seat_id, reason)
        if player is not None:
            log_event("admin", f"🔓 {player.name} is released from their seat",
                      color=player.color)
    broadcast(build_state())
    return player is not None


def release_all_seats(reason="Every name was released by the game master."):
    with state_lock:
        released = 0
        for seat_id in list(CLAIMS):
            if drop_claim(seat_id, reason) is not None:
                released += 1
    if released:
        log_event("admin", f"🔓 {released} seat(s) released")
    broadcast(build_state())
    return released


def send_welcome(conn, p):
    """Full board snapshot for a fresh join or a reconnecting claim."""
    conn.send_json({
        "type": "welcome",
        "mode": MODE,
        "you": {"id": p.id, "name": p.name, "color": p.color,
                "team": p.team, "seat": p.seat, "claimToken": p.claim_token},
        "teams": teams_list(),
        "seats": seats_payload(),
        "grid": {"w": GRID_W, "h": GRID_H},
        "mask": list(MASK), "regions": REGIONS,
        "tiers": TIERS, "seaLinks": [sorted(pair) for pair in SEA_LINKS],
        "objectives": list(OBJECTIVES),
        "tiles": list(tiles),
        "players": players_list(),
        "paused": paused, "phase": phase, "walls": walls.copy(),
        "names": NAMES, "values": VALUES,
        "capitals": capital_payload(),
        "capitalBounty": CAPITAL_BOUNTY, "capitalSupply": CAPITAL_SUPPLY,
        "battles": battles_list(),
        "history": list(score_history),
    })


def reconnect_player(conn, player):
    """Reattach an offline player to a new connection; refuse a second device."""
    if player is None:
        return None
    if player.online or player.conn is not None:
        conn.send_json({"type": "error",
                        "message": "This name is already in play on another device."})
        return None
    player.conn = conn
    player.online = True
    player.offline_since = None
    player.state = "idle"
    conn.player_id = player.id
    lobby_connections.discard(conn)
    where = f" to {faction_name(player.team)}" if MODE == "team" else ""
    log_event("info", f"🔌 {player.name} reconnects{where}",
              color=player.color)
    send_welcome(conn, player)
    return player


def join_team_player(conn, seat_id, token=None):
    with state_lock:
        seat = SEATS.get(seat_id)
        if seat is None:
            refuse(conn, "Choose a name from the roster.")
            return None
        claim = CLAIMS.get(seat_id)
        if claim is not None:
            if token and claim.get("token") == token:
                player = reconnect_player(conn, players.get(claim.get("player")))
                if player is not None:
                    broadcast(build_state(), except_id=player.id)
                return player
            other = players.get(claim.get("player"))
            if other is not None and other.online and other.conn is not None:
                message = "This name is already in play on another device."
            else:
                message = "That name is claimed on another device — ask the host to release it."
            refuse(conn, message)
            return None
        reservation = RESERVATIONS.get(seat_id)
        if reservation is not None and reservation["conn"] is not conn and reservation["until"] > time.time():
            refuse(conn, "Someone else is choosing this name right now.")
            return None
        pid = str(uuid.uuid4())
        player = Player(pid, seat["name"], faction_color(seat["team"]), conn)
        player.team = seat["team"]
        player.seat = seat_id
        player.claim_token = secrets.token_hex(16)
        _drop_reservation(seat_id)
        players[pid] = player
        CLAIMS[seat_id] = {"player": pid, "token": player.claim_token}
        with store.transaction() as db:
            record_participant(db, player)
        lobby_connections.discard(conn)
        conn.player_id = pid
        record_scores()
        log_event("info", f"⚔️ {player.name} joins {faction_name(player.team)}",
                  color=player.color)
        # One land per team: the first member founds the capital territory,
        # every later member adds nothing to the team's land.
        founding = player.team not in TEAM_CAPITALS
        capital = found_team_capital(player.team)
        send_welcome(conn, player)
        if founding and capital is not None:
            note = (f"You found {faction_name(player.team)}'s capital at "
                    f"{NAMES.get(capital, 'a free territory')}. The team holds this "
                    f"one territory — every other gain must be captured.")
        elif capital is not None:
            note = (f"You join {faction_name(player.team)} with no land of your own — "
                    f"expand from the team's territory.")
        else:
            note = (f"{faction_name(player.team)} holds no land yet — capture any "
                    f"territory to found its capital.")
        conn.send_json({"type": "notice", "message": note})
        if founding and capital is not None:
            log_event("objective", f"🏛 {faction_name(player.team)} founds its capital at "
                                   f"{NAMES.get(capital, 'a free territory')}",
                      color=player.color)
    broadcast(build_state(), except_id=pid)
    broadcast({"type": "notice",
               "message": f"{player.name} joined {faction_name(player.team)}."}, except_id=pid)
    return player


def reclaim_player(conn, token):
    """Browser-side claim token: reattach after a reload or a dropped socket."""
    if not isinstance(token, str) or not token:
        return None
    with state_lock:
        if MODE == "team":
            for seat_id, claim in list(CLAIMS.items()):
                if claim.get("token") != token:
                    continue
                if SEATS.get(seat_id) is None:
                    return None
                player = reconnect_player(conn, players.get(claim.get("player")))
                if player is not None:
                    broadcast(build_state(), except_id=player.id)
                return player
            refuse(conn, "That saved name is no longer claimed — pick your name from the roster.")
            return None
        # Individual mode: the token belongs to the player, not to a seat.
        for player in players.values():
            if not player.claim_token or player.claim_token != token:
                continue
            restored = reconnect_player(conn, player)
            if restored is not None:
                broadcast(build_state(), except_id=restored.id)
            return restored
        conn.send_json({"type": "error", "code": "claimExpired",
                        "message": "That saved game is no longer on the board — join again."})
    return None


def detach_player(conn):
    """Socket closed: keep the seat and the land while the browser may return.

    Team mode reattaches through the seat claim at any time; individual mode
    keeps the player for DISCONNECT_GRACE_SEC before the sweeper retires them.
    """
    pid = conn.player_id
    if not pid:
        return
    with state_lock:
        player = players.get(pid)
        if player is None or player.conn is not conn:
            return
        withdraw_orders(player)
        conn.player_id = None
        player.conn = None
        player.online = False
        player.offline_since = time.monotonic()
        player.state = "offline"
    if MODE == "team":
        log_event("info", f"💤 {player.name} disconnects — the land stays",
                  color=player.color)
    else:
        log_event("info", f"💤 {player.name} disconnects — the land stays "
                          f"for {DISCONNECT_GRACE_SEC} s", color=player.color)
    broadcast(build_state())


def reset_decks():
    with state_lock:
        for p in players.values():
            p.deck = {1: [], 2: [], 3: []}
            p.last_question = {}


# ============================== broadcasts ==============================
lobby_connections = set()


def broadcast(payload, except_id=None):
    with state_lock:
        conns = [p.conn for p in players.values()
                 if p.id != except_id and p.conn is not None]
        if payload["type"] in ("state", "newMap"):
            conns.extend(lobby_connections)
    text = json.dumps(payload)
    for conn in conns:
        conn.send_text(text)


# ============================== battles ==============================
def cancel_timer(battle):
    t = battle.get("timer")
    if t is not None:
        t.cancel()
        battle["timer"] = None


def defender_members(battle):
    """Connected players who may still answer this battle's defense."""
    if MODE == "team":
        return faction_online(battle.get("defender_team"))
    defender = players.get(battle.get("defender"))
    if defender is None or not defender.online or defender.conn is None:
        return []
    return [defender]


def battles_list():
    now = time.monotonic()
    return [{
        "token": b["token"], "attacker": b["attacker"], "attackerName": b["attacker_name"],
        "attackerTeam": b.get("attacker_team"),
        "defender": b["defender"], "defenderTeam": b.get("defender_team"),
        "defenderOnline": bool(defender_members(b)),
        "root": b["root"], "action": b["action"],
        "remainingMs": max(0, round((b["deadline"] - now) * 1000)),
        "defended": b["defended"],
        "attempts": dict(b.get("attempts") or {}),
        "defendedBy": b.get("defended_by"),
    } for b in BATTLES.values() if b["status"] == "pending"]


def close_battle(battle, status):
    cancel_timer(battle)
    battle["status"] = status
    with store.transaction() as db:
        db.execute("UPDATE attempts SET status=? WHERE id=?", (status, battle["token"]))
    attacker = players.get(battle["attacker"])
    if attacker is not None:
        attacker.orders.pop(battle["token"], None)
        if not attacker.orders:
            attacker.state = "idle"
    BATTLES.pop(battle["token"], None)


def send_battle_over(pid, battle, status, outcome):
    player = players.get(pid)
    if player is None or player.conn is None:
        return
    player.conn.send_json({"type": "battleOver", "order": battle["token"],
                           "tile": battle["root"], "status": status, "outcome": outcome})


def notify_defenders(battle, status, outcome):
    """Tell every connected member of the defending side the battle is over."""
    for defender in defender_members(battle):
        send_battle_over(defender.id, battle, status, outcome)


def withdraw_orders(player):
    """Close every open order a leaving player holds; defenders are told."""
    for battle in list(player.orders.values()):
        close_battle(battle, "interrupted")
        notify_defenders(battle, "interrupted",
                         f"{player.name} withdrew — the attack on "
                         f"{NAMES.get(battle['root'], 'the territory')} is over.")


def supersede(root, winner_token, outcome):
    """Close every other pending battle on a territory someone just captured."""
    for token, battle in list(BATTLES.items()):
        if token == winner_token or battle["root"] != root or battle["status"] != "pending":
            continue
        close_battle(battle, "superseded")
        send_battle_over(battle["attacker"], battle, "superseded", outcome)
        notify_defenders(battle, "superseded", outcome)


def battle_payload(kind, battle, q, limit, capital_target):
    """The question a battle shows, minus the fields only one side receives."""
    payload = {"type": kind, "order": battle["token"], "tile": battle["root"],
               "action": battle["action"], "q": q["q"], "format": q["type"],
               "options": q["options"], "topic": q["topic"],
               "timeLimitMs": limit, "remainingMs": limit,
               "capital": capital_target, "value": land_value(battle["root"])}
    if q.get("table"):
        payload["table"] = q["table"]
    return payload


def defense_notice(attacker, root):
    """The urgent line the defending side receives with the question."""
    place = NAMES.get(root, "your territory")
    if MODE == "team":
        return (f"⚔ {attacker.name} of {faction_name(attacker.team)} is attacking "
                f"{place}! One correct answer from your team repels it — "
                f"each of you gets one try.")
    return (f"⚔ {attacker.name} is attacking {place}! Answer correctly first to "
            f"repel them — or let it go and the timer decides.")


def start_order(p, root):
    with state_lock:
        if not require_running(p):
            return
        if (players.get(p.id) is not p or type(root) is not int
                or root not in targets(p.id)):
            refuse(p.conn, "Order unavailable. Check the map.")
            return
        if p.orders:
            refuse(p.conn, "You are already in a battle — finish it "
                           "(win, lose, or time-out) before issuing another order.")
            return
        if not playable_question_count():
            p.conn.send_json({"type": "noQuestions",
                              "message": "No questions are in play — ask the host to enable a category."})
            return
        fid = faction_of(p)
        own = tiles[root] == fid
        capital_target = not own and capital_owner_faction(root) is not None
        banked = draw_question(p, bucket_for(root))
        if banked is None:
            p.conn.send_json({"type": "noQuestions"})
            return
        q = served_question(banked)
        token = uuid.uuid4().hex
        limit = QUESTION_TIME_MS * max(q["tier"], 2 if q["type"] != "choice" else 1)
        deadline = time.monotonic() + limit / 1000
        action = "Fortify" if own else "Siege" if capital_target else "Breach" if walls[root] else "Capture"
        previous = tiles[root]
        defender_team = previous if MODE == "team" and not own else None
        defender_id = previous if MODE != "team" and not own else None
        battle = {"token": token, "attacker": p.id, "attacker_name": p.name,
                  "attacker_team": p.team if MODE == "team" else None,
                  "defender": defender_id,
                  "defender_team": defender_team,
                  "root": root, "action": action,
                  "expected_owner": previous, "q": q, "deadline": deadline,
                  "limit": limit, "status": "pending", "defended": False,
                  "attempts": {}, "defended_by": None, "timer": None}
        with store.transaction() as db:
            db.execute("""INSERT INTO attempts(id,game,player,version,started,action,territory,
                territory_name,territory_tier,limit_ms,role,team)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (token, game_id, p.id, q["id"], timestamp(), action, root,
                 NAMES.get(root, ""), region_tier(root), limit, "attack",
                 p.team if MODE == "team" else None))
        BATTLES[token] = battle
        p.orders[token] = battle
        p.state = "answering"
        p.conn.send_json(battle_payload("question", battle, q, limit, capital_target))
        battle["timer"] = threading.Timer(limit / 1000, battle_timeout, (token,))
        battle["timer"].daemon = True
        battle["timer"].start()
        defenders = defender_members(battle)
        if defenders:
            defense = battle_payload("defense", battle, q, limit, capital_target)
            defense.update(attacker=p.name, attackerColor=p.color,
                           attackerTeam=battle["attacker_team"],
                           defenderTeam=battle["defender_team"])
            notice = defense_notice(p, root)
            for defender in defenders:
                defender.conn.send_json(defense)
                defender.conn.send_json({"type": "notice", "urgent": True,
                                         "message": notice})
        broadcast(build_state())


def grade(q, answer):
    kind = q["type"]
    if kind == "text":
        return isinstance(answer, str) and fold_text(answer) == fold_text(q["answer"])
    if kind == "code":
        return isinstance(answer, str) and any(code_match(answer, option)
                                               for option in q["answer"])
    if kind in ("fill", "trace"):
        return (isinstance(answer, list) and len(answer) == len(q["answer"])
                and all(slot_matches(value, accepted)
                        for value, accepted in zip(answer, q["answer"])))
    if kind == "order":
        return (isinstance(answer, list) and all(type(i) is int for i in answer)
                and answer == q["answer"])
    if kind == "multi":
        return (isinstance(answer, list) and all(type(i) is int for i in answer)
                and sorted(answer) == sorted(q["answer"]))
    return type(answer) is int and answer == q["answer"]


def clear_order(p, interrupted=True):
    for battle in list(p.orders.values()):
        close_battle(battle, "interrupted" if interrupted else "timeout")


def participant_ids_for(fids):
    ids = set()
    for fid in fids:
        if fid is None:
            continue
        ids.update(p.id for p in faction_members(fid))
    return {pid for pid in ids if pid in players}


def sync_participants(db, pids):
    """Keep the report rows in step with shared team scores and personal supply."""
    for pid in pids:
        player = players.get(pid)
        if player is None:
            continue
        team = player.team if MODE == "team" else None
        team_name = team_label(team)
        db.execute("""UPDATE participants SET score=?, cells=?, supply=?, team=?, team_name=?
            WHERE game=? AND player=?""",
                   (score_of(pid), tile_count_of(faction_of(player)), player.supply,
                    team, team_name, game_id, pid))


def record_defense_attempt(p, battle, answer, correct):
    """Store a team defense answer so reports show who raced for the save."""
    q = battle["q"]
    root = battle["root"]
    now = time.monotonic()
    elapsed = max(0, min(battle["limit"],
                         round(battle["limit"] - (battle["deadline"] - now) * 1000)))
    with store.transaction() as db:
        db.execute("""INSERT INTO attempts(id,game,player,version,started,action,territory,
            territory_name,territory_tier,status,response,elapsed_ms,limit_ms,outcome,role,team)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, game_id, p.id, q["id"], timestamp(), "Defend", root,
             NAMES.get(root, ""), region_tier(root),
             "correct" if correct else "incorrect", answer_text(q, answer), elapsed,
             battle["limit"],
             "Answered first — the attack is repelled." if correct
             else "Wrong answer — attempt spent.", "defense",
             p.team if MODE == "team" else None))


def defend(p, token, answer):
    with state_lock:
        if not require_running(p):
            return
        battle = BATTLES.get(token)
        if battle is None or battle["status"] != "pending":
            refuse(p.conn, "Too late — that battle is already over.")
            return
        if MODE == "team":
            if p.team is None or battle.get("defender_team") != p.team:
                refuse(p.conn, "You are not defending that territory.")
                return
            if p.id in battle["attempts"]:
                refuse(p.conn, "You already used your attempt — "
                               "a teammate can still repel it.")
                return
        else:
            if battle["defender"] != p.id:
                refuse(p.conn, "You are not defending that territory.")
                return
            if battle["defended"]:
                refuse(p.conn, "You already answered this defense.")
                return
        q = battle["q"]
        root = battle["root"]
        if not grade(q, answer):
            if MODE == "team":
                # A wrong answer spends this member's attempt only: the team is
                # never locked, and the solution stays hidden until settlement.
                battle["attempts"][p.id] = "wrong"
                p.streak = 0
                record_defense_attempt(p, battle, answer, False)
                p.conn.send_json({"type": "defenseResult", "order": token, "tile": root,
                                  "correct": False, "attemptSpent": True, "final": False,
                                  "outcome": "Wrong answer — your attempt is spent. "
                                             "A teammate can still repel the attack."})
                broadcast(build_state())
                return
            battle["defended"] = True
            p.streak = 0
            p.conn.send_json({"type": "defenseResult", "order": token, "tile": root,
                              "correct": False,
                              "outcome": "Wrong answer — the attack continues. You get no second try.",
                              "solution": answer_text(q, q["answer"]),
                              "explanation": q["explanation"]})
            broadcast(build_state())
            return
        # Correct — the first right answer by arrival repels the attack.
        p.streak += 1
        p.supply += DEFENSE_BONUS
        if MODE == "team":
            battle["attempts"][p.id] = "correct"
            battle["defended_by"] = p.id
            record_defense_attempt(p, battle, answer, True)
        close_battle(battle, "defended")
        solution = answer_text(q, q["answer"])
        if MODE == "team":
            outcome = (f"Defense successful! {p.name} answered first — "
                       f"{NAMES.get(root, 'your territory')} holds. "
                       f"+{DEFENSE_BONUS} supply for {p.name}.")
            settlement = {"type": "defenseResult", "order": token, "tile": root,
                          "correct": True, "attemptSpent": True, "final": True,
                          "defendedBy": p.id, "defendedByName": p.name,
                          "outcome": outcome, "solution": solution,
                          "explanation": q["explanation"]}
            for mate in faction_online(p.team):
                if mate.conn is not None:
                    mate.conn.send_json(settlement)
        else:
            outcome = f"Defense successful! {NAMES.get(root, 'Your territory')} holds. +{DEFENSE_BONUS} supply."
            p.conn.send_json({"type": "defenseResult", "order": token, "tile": root,
                              "correct": True, "final": True, "outcome": outcome,
                              "solution": solution, "explanation": q["explanation"]})
        send_battle_over(battle["attacker"], battle, "defended",
                         f"{p.name} answered first — your attack on "
                         f"{NAMES.get(root, 'their territory')} was repelled.")
        with store.transaction() as db:
            db.execute("UPDATE attempts SET response=?,outcome=? WHERE id=?",
                       (answer_text(q, answer), outcome, token))
            sync_participants(db, participant_ids_for(
                {battle.get("attacker_team") or battle["attacker"],
                 battle.get("defender_team") or p.id}))
        log_event("defense", f"🛡 {p.name} repels {battle['attacker_name']} at "
                             f"{NAMES.get(root, 'a territory')}", color=p.color)
        broadcast(build_state())


def battle_timeout(token):
    with state_lock:
        battle = BATTLES.get(token)
        if battle is None or battle["status"] != "pending":
            return
        resolve_battle(battle, None)


def finish_order(p, token, answer):
    with state_lock:
        if players.get(p.id) is not p:
            return
        battle = p.orders.get(token)
        if battle is None or battle["status"] != "pending":
            return
        resolve_battle(battle, answer)


def _apply_correct_order(attacker, battle, previous, now):
    """Settle a correct attacking answer on the board.

    Returns the kind of result — "changed", "fortify", "sack", "breach" or
    "capture" — and the sentence shown to the attacker.
    """
    root = battle["root"]
    fid = faction_of(attacker)
    if battle["expected_owner"] != previous or not target_still_valid(fid, root):
        return "changed", "Correct. The target changed during your order. Choose a new target."
    if previous == fid:
        attacker.supply -= walls[root] + 1
        walls[root] += 1
        revisions[root] += 1
        return "fortify", f"Fortified to wall level {walls[root]}."
    owner = capital_owner_faction(root)
    if owner is not None and owner != fid:
        # Capitals change hands never — but sacking one pays a bounty.
        attacker.bonus += CAPITAL_BOUNTY
        attacker.supply += CAPITAL_SUPPLY
        if walls[root]:
            walls[root] -= 1
            revisions[root] += 1
        for mate in faction_online(owner):
            if mate.conn is not None:
                mate.conn.send_json({"type": "notice", "urgent": True,
                    "message": f"{attacker.name} sacked your capital for {CAPITAL_BOUNTY} points."})
        return "sack", (f"Capital sacked! +{CAPITAL_BOUNTY} points and +{CAPITAL_SUPPLY} supply. "
                        f"{NAMES.get(root, 'The capital')} holds.")
    if walls[root]:
        walls[root] -= 1
        revisions[root] += 1
        return "breach", "Breach successful. One wall layer removed."
    set_owner(root, fid)
    # A faction still without a capital crowns this first capture.
    if MODE == "team":
        crowned = fid not in TEAM_CAPITALS
        TEAM_CAPITALS.setdefault(fid, root)
    else:
        crowned = attacker.capital is None
        if crowned:
            attacker.capital = root
    fast = battle["limit"] - (battle["deadline"] - now) * 1000 <= FAST_ANSWER_MS
    earned = 2 if fast else 1
    attacker.supply += earned
    ensure_faction_territory(previous)
    for mate in faction_online(previous):
        if mate.conn is not None:
            mate.conn.send_json({"type": "notice", "urgent": True,
                "message": f"{attacker.name} captured {NAMES.get(root, 'your territory')}."})
    prefix = ("Territory captured — capital founded here. +" if crowned
              else "Territory captured. +")
    return "capture", f"{prefix}{earned} supply."


def _defender_outcome(battle, kind, timed_out):
    """What the defending side is told once the battle settles."""
    place = NAMES.get(battle["root"], "your territory")
    attacker = battle["attacker_name"]
    if kind == "capture":
        return f"Too late — {attacker} captured {place}."
    if kind == "breach":
        return f"{attacker} breached a wall at {place}."
    if kind == "sack":
        return f"{attacker} sacked your capital."
    if kind == "changed":
        return f"The battle for {place} is over."
    if timed_out:
        return f"The timer ran out — {place} holds, but the answer was revealed."
    return f"The attack on {place} failed — it is safe."


def resolve_battle(battle, answer):
    with state_lock:
        if battle["status"] != "pending":
            return
        token = battle["token"]
        root = battle["root"]
        attacker_id = battle["attacker"]
        q = battle["q"]
        deadline = battle["deadline"]
        limit = battle["limit"]
        now = time.monotonic()
        timed_out = now >= deadline or answer is None
        correct = not timed_out and grade(q, answer)
        attacker = players.get(attacker_id)
        if attacker is None:
            close_battle(battle, "interrupted")
            notify_defenders(battle, "interrupted",
                             f"The attack on {NAMES.get(root, 'your territory')} is over.")
            return
        attacker.streak = attacker.streak + 1 if correct else 0
        attacker.orders.pop(token, None)
        if not attacker.orders:
            attacker.state = "idle"
        previous = tiles[root]
        kind = None
        if correct:
            kind, outcome = _apply_correct_order(attacker, battle, previous, now)
            if kind == "capture":
                supersede(root, token,
                         f"{attacker.name} captured {NAMES.get(root, 'the territory')}.")
        else:
            outcome = "Time expired." if timed_out else "Order failed."
        if timed_out:
            status = "timeout"
        elif not correct:
            status = "incorrect"
        elif kind == "changed":
            status = "targetChanged"
        else:
            status = "correct"
        close_battle(battle, status)
        solution = answer_text(q, q["answer"])
        with store.transaction() as db:
            db.execute("""UPDATE attempts SET status=?,response=?,elapsed_ms=?,outcome=? WHERE id=?""",
                       (status, answer_text(q, answer),
                        max(0, min(limit, round(limit-(deadline-now)*1000))),
                        outcome, token))
            sync_participants(db, participant_ids_for({faction_of(attacker), previous}))
        attacker.conn.send_json({"type": "answerResult", "correct": correct,
                                 "outcome": outcome, "solution": solution,
                                 "explanation": q["explanation"], "tile": root,
                                 "order": token})
        over = _defender_outcome(battle, kind if correct else None, timed_out)
        notify_defenders(battle, status, over)
        if MODE == "team" and battle.get("defender_team") is not None:
            # Settlement reveals the solution to the whole defending team.
            for mate in faction_online(battle["defender_team"]):
                if mate.conn is None:
                    continue
                mate.conn.send_json({"type": "defenseResult", "order": token,
                                     "tile": root, "correct": False, "final": True,
                                     "attemptSpent": mate.id in battle["attempts"],
                                     "outcome": over, "solution": solution,
                                     "explanation": q["explanation"]})
        log_event("objective" if kind == "sack" else
                  "capture" if correct else "combat", f"{attacker.name}: {outcome}",
                  color=attacker.color)
        broadcast(build_state())


# ============================== join / leave ==============================
def join_player(conn, raw_name):
    if MODE == "team":
        refuse(conn, "Pick your name from the class roster.")
        return None
    name = sanitize_name(raw_name)
    if not name:
        refuse(conn, "Please enter a name.")
        return None

    with state_lock:
        pid = str(uuid.uuid4())
        p = Player(pid, name, pick_color(), conn)
        p.claim_token = secrets.token_hex(16)
        players[pid] = p
        with store.transaction() as db:
            record_participant(db, p)
        lobby_connections.discard(conn)
        conn.player_id = pid
        log_event("info", f"⚔️ {name} enters the continent", color=p.color)
        record_scores()
        # Individual mode: every player is their own faction and joins with
        # one territory, crowned as their capital.
        crowned = spawn(p, make_capital=True)
        send_welcome(conn, p)
        if crowned:
            conn.send_json({"type": "notice",
                            "message": f"Your capital is founded at "
                                       f"{NAMES.get(p.capital, 'a free territory')}."})
        else:
            conn.send_json({"type": "notice",
                            "message": "The continent is full — capture any territory "
                                       "to found your capital."})

    broadcast(build_state(), except_id=pid)
    broadcast({"type": "notice", "message": f"{name} joined."}, except_id=pid)
    return p


def retire_player(pid, only_if_offline=False):
    """Free a departed player's land and drop them from play.

    The admin kick retires immediately; the grace sweeper retires only a player
    who is still offline, so a reclaim that arrives mid-sweep is never cut off.
    """
    with state_lock:
        p = players.get(pid)
        if p is None or (only_if_offline and p.online):
            return None
        players.pop(pid, None)
        withdraw_orders(p)
        # Battles aimed at a defender who left keep running against the land itself.
        for battle in list(BATTLES.values()):
            if battle["status"] == "pending" and battle["defender"] == pid:
                battle["expected_owner"] = None
        for root in REGIONS:
            if tiles[root] == pid:
                set_owner(root, None)
        if p.conn is not None:
            p.conn.player_id = None
    broadcast({"type": "notice", "message": f"{p.name} left."})
    broadcast(build_state())
    return p


def expire_offline_players():
    """Individual mode: retire players who did not reconnect within the grace."""
    while True:
        time.sleep(5)
        if MODE == "team":
            continue
        now = time.monotonic()
        with state_lock:
            due = [p for p in players.values()
                   if not p.online and p.offline_since is not None
                   and now - p.offline_since >= DISCONNECT_GRACE_SEC]
        for p in due:
            departed = retire_player(p.id, only_if_offline=True)
            if departed is not None:
                log_event("info", f"⏳ {departed.name} did not return — "
                                  f"the land is free again", color=departed.color)


# ============================== WebSocket ==============================
class RateLimiter:
    """A token bucket: a burst allowance that refills at a steady rate.

    One instance per socket and action. `now` exists so tests can advance the
    clock instead of sleeping; the server always uses the monotonic default.
    """

    def __init__(self, capacity, per_second):
        self.capacity = float(capacity)
        self.per_second = float(per_second)
        self.tokens = float(capacity)
        self.updated = time.monotonic()

    def allow(self, now=None):
        """Spend one token; False while the bucket is empty."""
        now = time.monotonic() if now is None else now
        self.tokens = min(self.capacity,
                          self.tokens + max(0.0, now - self.updated) * self.per_second)
        self.updated = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class Connection:
    def __init__(self, rfile, wfile, sock=None):
        self.rfile = rfile
        self.wfile = wfile
        # The raw socket, kept so the watchdog can shut it down from its thread.
        self.sock = sock
        self.lock = threading.Lock()
        self.closed = False
        self.player_id = None
        self.remote = ""
        self.connected_at = time.time()
        # Network monitoring: traffic counters plus the round-trip time of the
        # server-initiated ping frames (browsers answer pings automatically).
        self.bytes_in = 0
        self.bytes_out = 0
        self.msgs_in = 0
        self.msgs_out = 0
        self.ping_ms = None
        self.ping_avg_ms = None
        self.ping_count = 0
        self.last_pong = None
        # One token bucket per rate-limited message type, created on first use.
        self.buckets = {}

    def allow(self, action):
        """Rate-limit one client message; True when it may proceed."""
        spec = RATE_LIMITS.get(action)
        if spec is None:
            return True
        bucket = self.buckets.get(action)
        if bucket is None:
            bucket = self.buckets[action] = RateLimiter(*spec)
        return bucket.allow()

    def send_json(self, obj):
        self.send_text(json.dumps(obj))

    def send_text(self, text):
        self._send_frame(text.encode("utf-8"), OP_TEXT)

    def _send_frame(self, payload, opcode):
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + struct.pack("!H", n)
        else:
            head += bytes([127]) + struct.pack("!Q", n)
        with self.lock:
            if self.closed:
                return
            try:
                self.wfile.write(head + payload)
                self.bytes_out += len(head) + n
                self.msgs_out += 1
            except OSError:
                self.closed = True

    def ping(self):
        self._send_frame(struct.pack("!d", time.monotonic()), OP_PING)

    def note_pong(self, payload):
        if len(payload) != 8:
            return
        sent = struct.unpack("!d", payload)[0]
        rtt = max(0.0, (time.monotonic() - sent) * 1000)
        self.ping_ms = round(rtt, 1)
        self.ping_avg_ms = round(rtt if self.ping_avg_ms is None
                                 else self.ping_avg_ms * 0.7 + rtt * 0.3, 1)
        self.ping_count += 1
        self.last_pong = time.time()

    def mark_closed(self):
        with self.lock:
            self.closed = True

    def silence(self, now=None):
        """Seconds since the last sign of life: a pong, or the upgrade itself."""
        now = time.time() if now is None else now
        return now - (self.last_pong if self.last_pong is not None else self.connected_at)

    def kill(self):
        """Shut the socket down from another thread.

        A reader blocked in `recv_frame()` wakes up with EOF or an OSError, so
        the handler unwinds through its normal teardown. `shutdown()` alone
        wakes a POSIX reader; Windows keeps a pending `recv` parked, and
        `socket.close()` there does nothing while the handler's `makefile()`
        readers hold the descriptor (`_io_refs`) — so the socket is detached
        and closed by descriptor as well. The lock is not taken: the watchdog
        must never queue behind a writer stuck in `sendall`.
        """
        self.closed = True
        sock = self.sock
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already shut down, or never connected
        try:
            fd = sock.detach()
        except OSError:
            return  # already closed by the handler
        try:
            socket.close(fd)
        except OSError:
            pass


ws_connections = set()


def reap_dead_connections(now=None):
    """Shut down sockets that stopped answering pings or already failed to write.

    Returns how many were shut down. Removing the connection from the sets and
    detaching the player is the handler thread's job, so this path ends in the
    ordinary disconnect (grace period included) rather than a special case.
    """
    now = time.time() if now is None else now
    with state_lock:
        targets = [(conn, players.get(conn.player_id) if conn.player_id else None)
                   for conn in ws_connections]
    reaped = 0
    for conn, player in targets:
        silence = conn.silence(now)
        if not conn.closed and silence <= PONG_TIMEOUT_SEC:
            continue
        was_open = not conn.closed
        conn.kill()
        reaped += 1
        if was_open and silence > PONG_TIMEOUT_SEC:
            name = player.name if player is not None else "A spectator"
            log_event("admin", f"✂️ {name} stopped answering — connection closed",
                      color=player.color if player is not None else None)
    return reaped


def ping_clients():
    """Measure client latency, then drop the sockets that stopped answering."""
    while True:
        time.sleep(PING_INTERVAL_SEC)
        with state_lock:
            conns = list(ws_connections)
        for conn in conns:
            if not conn.closed:
                conn.ping()
        reap_dead_connections()


def network_snapshot():
    """Per-client connectivity: ping RTT, traffic counters, time connected."""
    now = time.time()
    with state_lock:
        conns = list(ws_connections)
        rows = []
        for conn in conns:
            player = players.get(conn.player_id) if conn.player_id else None
            rows.append({
                "id": conn.player_id,
                "name": player.name if player is not None else "Spectator",
                "role": "player" if player is not None else "spectator",
                "remote": conn.remote or "—",
                "connected": round(now - conn.connected_at),
                "pingMs": conn.ping_ms,
                "avgMs": conn.ping_avg_ms,
                "pongs": conn.ping_count,
                "lastPongAge": round(now - conn.last_pong) if conn.last_pong else None,
                "msgsIn": conn.msgs_in,
                "msgsOut": conn.msgs_out,
                "bytesIn": conn.bytes_in,
                "bytesOut": conn.bytes_out,
                "state": player.state if player is not None else "lobby",
            })
    rows.sort(key=lambda r: (r["role"] != "player", r["name"].lower()))
    return rows


def read_exact(rfile, n):
    if n == 0:
        return b""
    data = rfile.read(n)
    if not data or len(data) < n:
        raise ConnectionError("socket closed")
    return data


def recv_frame(rfile):
    b1, b2 = read_exact(rfile, 2)
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(rfile, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(rfile, 8))[0]
    if length > 4 * 1024 * 1024:
        raise ConnectionError("frame too large")
    mask = read_exact(rfile, 4) if masked else None
    payload = read_exact(rfile, length)
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload, fin


def send_recap(conn, p):
    """After Stop, hand a student their own lesson recap.

    The socket already identifies the student, so no token travels; answers and
    explanations are withheld until the session is over.
    """
    if phase != "stopped" or game_id is None:
        conn.send_json({"type": "notice",
                        "message": "Your lesson recap appears when the session ends."})
        return
    try:
        recap = store.player_recap(game_id, p.id)
    except Exception as exc:  # a report hiccup must not drop the socket
        log_event("info", f"Recap unavailable for {p.name}: {exc}", color=p.color)
        conn.send_json({"type": "error", "code": "recapUnavailable",
                        "message": "The recap is unavailable — the report database "
                                   "did not answer."})
        return
    conn.send_json({"type": "recap", "game": game_id, "name": p.name, **recap})


def handle_client_message(conn, text):
    try:
        msg = json.loads(text)
    except json.JSONDecodeError:
        refuse(conn, "Invalid JSON message.")
        return
    if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
        return
    if not conn.allow(msg["type"]):
        refuse(conn, RATE_LIMIT_MESSAGE)
        return

    if msg["type"] == "join":
        if conn.player_id:
            refuse(conn, "Already joined.")
            return
        if MODE == "team":
            join_team_player(conn, msg.get("seat"), msg.get("token"))
        else:
            join_player(conn, msg.get("name"))
        return

    if msg["type"] == "reserve":
        reserve_seat(conn, msg.get("seat"))
        return

    if msg["type"] == "release":
        release_reservation(conn, msg.get("seat"))
        return

    if msg["type"] == "reclaim":
        if conn.player_id:
            refuse(conn, "Already joined.")
            return
        reclaim_player(conn, msg.get("token"))
        return

    p = players.get(conn.player_id) if conn.player_id else None
    if p is None:
        hint = ("Pick your name from the class roster first." if MODE == "team"
                else 'Send {"type":"join","name":"..."} first.')
        refuse(conn, hint)
        return

    if msg["type"] == "answer":
        finish_order(p, msg.get("order"), msg.get("answer"))
    elif msg["type"] == "order":
        start_order(p, msg.get("tile"))
    elif msg["type"] == "defend":
        defend(p, msg.get("order"), msg.get("answer"))
    elif msg["type"] == "recap":
        send_recap(conn, p)
    else:
        refuse(conn, f"Unknown message type: {msg['type']}")


def ws_loop(conn):
    fragments = b""
    frag_opcode = None
    while True:
        try:
            opcode, payload, fin = recv_frame(conn.rfile)
        except (ConnectionError, OSError):
            break
        if opcode == OP_CLOSE:
            conn._send_frame(b"", OP_CLOSE)
            break
        if opcode == OP_PING:
            conn._send_frame(payload, OP_PONG)
            continue
        if opcode == OP_PONG:
            conn.note_pong(payload)
            continue
        if opcode in (OP_TEXT, OP_BIN, 0x0):
            conn.bytes_in += len(payload)
            if opcode in (OP_TEXT, OP_BIN):
                conn.msgs_in += 1
            if opcode != 0x0:
                frag_opcode = opcode
                fragments = b""
            fragments += payload
            if not fin:
                continue
            text = fragments.decode("utf-8", "replace")
            op = frag_opcode
            fragments, frag_opcode = b"", None
            if op == OP_TEXT:
                handle_client_message(conn, text)
    conn.mark_closed()


# ============================== auth ==============================
def _host_target(value):
    """(host, port) from a Host header value, or None when unparseable."""
    try:
        parsed = urlsplit("//" + value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not host:
        return None
    return host.lower(), port or 80


def _origin_target(value):
    """(host, port) from an http(s) Origin, or None when opaque ('null')."""
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not host:
        return None
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    return host.lower(), port


def cross_origin(handler):
    """True when a browser request names another site in its Origin header.

    Browsers send Origin on WebSocket handshakes and admin POSTs; it must match
    the Host the page is calling, or another website could drive the game
    through a student's or the teacher's open session. Clients that send no
    Origin (curl, scripts, the tests) are not browsers and pass.
    """
    origin = handler.headers.get("Origin")
    if not origin:
        return False
    return _origin_target(origin) != _host_target(handler.headers.get("Host", ""))


def check_admin(handler):
    cookie = handler.headers.get("Cookie", "")
    for part in cookie.split(";"):
        name, _, value = part.strip().partition("=")
        if name == ADMIN_COOKIE:
            if hmac.compare_digest(unquote(value), ADMIN_TOKEN):
                return True
    header_token = handler.headers.get("X-Admin-Token", "")
    return bool(header_token) and hmac.compare_digest(header_token, ADMIN_TOKEN)


def require_admin(handler):
    if check_admin(handler):
        return True
    handler.send_json(401, {"error": "Admin authentication required"})
    return False


# ============================== HTTP ==============================
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ANNEX.cs/1.3"

    def log_message(self, fmt, *args):
        if not os.environ.get("QUIET"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, code, obj):
        body = json.dumps(obj, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def send_json_with_cookie(self, code, obj, cookie):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def read_body(self, limit=4 * 1024 * 1024):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return ""
        if length > limit:
            raise ValueError("Request body too large")
        return self.rfile.read(length).decode("utf-8", "replace")

    def read_json(self):
        try:
            return json.loads(self.read_body() or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON: {exc}")

    def serve_static(self, path):
        if path not in PUBLIC_FILES:
            self.send_json(404, {"error": "Not found"})
            return
        if path == "/":
            rel = "index.html"
        elif path == "/admin":
            rel = "admin.html"
        else:
            rel = path.lstrip("/")
        try:
            with open(os.path.join(BASE_DIR, rel), "rb") as fh:
                body = fh.read()
        except OSError:
            self.send_json(404, {"error": f"{rel} not found next to server.py"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    # ---------- GET ----------
    def do_GET(self):
        path = urlparse(self.path).path
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.handle_websocket()
        if path.startswith("/api/admin/") and cross_origin(self):
            return self.send_json(403, {"error": "Cross-origin request refused"})
        if path == "/api/admin/me":
            return self.send_json(200, {"authed": check_admin(self)})
        if path.startswith("/api/admin/"):
            if not require_admin(self):
                return
            admin_get = {
                "/api/admin/games": self.admin_games,
                "/api/admin/report": lambda: self.admin_report(exporting=False),
                "/api/admin/export": lambda: self.admin_report(exporting=True),
                "/api/admin/events": self.admin_events,
                "/api/admin/stats": self.admin_stats,
                "/api/admin/network": self.admin_network,
                "/api/admin/questions": self.admin_questions_get,
                "/api/admin/roster": self.admin_roster_get,
            }.get(path)
            if admin_get is None:
                return self.send_json(404, {"error": "Unknown admin route"})
            return admin_get()
        if path.startswith("/api/"):
            return self.send_json(404, {"error": "Unknown API route"})
        return self.serve_static(path)

    # ---------- POST ----------
    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/api/admin/") and cross_origin(self):
            return self.send_json(403, {"error": "Cross-origin request refused"})
        if path == "/api/admin/login":
            return self.admin_login()
        if not path.startswith("/api/admin/"):
            return self.send_json(404, {"error": "Not found"})
        if not require_admin(self):
            return
        admin_post = {
            "/api/admin/logout": self.admin_logout,
            "/api/admin/players/kick": self.admin_kick_player,
            "/api/admin/players/reset-streak": self.admin_reset_streak,
            "/api/admin/broadcast": self.admin_broadcast,
            "/api/admin/game/start": self.admin_game_start,
            "/api/admin/game/pause": self.admin_pause,
            "/api/admin/game/resume": self.admin_resume,
            "/api/admin/game/stop": self.admin_game_stop,
            "/api/admin/game/restart": self.admin_restart,
            "/api/admin/game/reset-board": self.admin_restart,
            "/api/admin/game/new-session": self.admin_new_session,
            "/api/admin/questions/save": lambda: self.admin_edit_question(archive=False),
            "/api/admin/questions/archive": lambda: self.admin_edit_question(archive=True),
            "/api/admin/questions/topics": self.admin_question_topics,
            "/api/admin/questions/import": self.admin_questions_import,
            "/api/admin/questions/reload": self.admin_questions_reload,
            "/api/admin/questions/seed": self.admin_questions_seed,
            "/api/admin/games/rename": self.admin_rename_game,
            "/api/admin/mode": self.admin_set_mode,
            "/api/admin/roster": self.admin_roster_save,
            "/api/admin/roster/reroll": self.admin_roster_reroll,
            "/api/admin/roster/release": self.admin_roster_release,
            "/api/admin/roster/release-all": self.admin_roster_release_all,
        }.get(path)
        if admin_post is None:
            return self.send_json(404, {"error": "Unknown admin route"})
        return admin_post()

    # ---------- admin handlers ----------
    def admin_login(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not hmac.compare_digest(token, ADMIN_TOKEN):
            return self.send_json(401, {"error": "Invalid token"})
        cookie = (f"{ADMIN_COOKIE}={quote(ADMIN_TOKEN, safe='')}; "
                  f"HttpOnly; SameSite=Strict; Path=/; Max-Age=604800")
        return self.send_json_with_cookie(200, {"ok": True}, cookie)

    def admin_logout(self):
        cookie = f"{ADMIN_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        return self.send_json_with_cookie(200, {"ok": True}, cookie)

    def admin_games(self):
        return self.send_json(200, {"games": store.games()})

    def admin_rename_game(self):
        """Give a past game a human-readable class label."""
        try:
            data = self.read_json()
            if not isinstance(data, dict) or type(data.get("game")) is not int:
                raise ValueError("Select a game")
            label = data.get("label")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
                raise ValueError("Enter a class label of 1 to 100 characters")
            with store.transaction() as db:
                changed = db.execute("UPDATE games SET label=? WHERE id=?",
                                     (label.strip(), data["game"]))
                if not changed.rowcount:
                    raise ValueError("Game not found")
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        return self.send_json(200, {"ok": True})

    def admin_stats(self):
        with state_lock:
            pl = admin_players_list()
            claimed = sum(1 for t in tiles if t)
            free = sum(1 for i, t in enumerate(tiles) if MASK[i] and t is None)
        playable = sum(1 for m in MASK if m)
        return self.send_json(200, {
            "authed": True,
            "uptime": time.time() - started_at,
            "server": {"addresses": lan_addresses(), "port": PORT},
            "paused": paused,
            "phase": phase,
            "mode": MODE,
            "shape": SHAPE,
            "grid": {"w": GRID_W, "h": GRID_H},
            "map": map_settings(),
            "playable": playable,
            "claimed": claimed,
            "free": free,
            "objectives": list(OBJECTIVES),
            "questionCount": len(questions),
            "players": pl,
            "teams": admin_roster_payload()["teams"],
            "seats": seats_payload(),
            "claims": len(CLAIMS),
            "config": {
                "QUESTION_TIME_MS": QUESTION_TIME_MS,
                "FAST_ANSWER_MS": FAST_ANSWER_MS,
                "OBJECTIVE_COUNT": OBJECTIVE_COUNT,
                "OBJECTIVE_MULTIPLIER": OBJECTIVE_MULTIPLIER,
                "CAPITAL_MULTIPLIER": CAPITAL_MULTIPLIER,
                "CAPITAL_BOUNTY": CAPITAL_BOUNTY,
                "CAPITAL_SUPPLY": CAPITAL_SUPPLY,
            },
            "capitals": capital_payload(),
        })

    def admin_events(self):
        q = parse_qs(urlparse(self.path).query)
        since_str = q.get("since", ["0"])[0]
        try:
            since = int(since_str)
        except ValueError:
            return self.send_json(400, {"error": "Invalid since"})

        with _event_lock:
            snapshot = list(event_log)

        latest = snapshot[-1]["id"] if snapshot else 0
        restart = False

        if since > latest and latest > 0:
            # Server restarted (id counter reset) — resend the whole buffer.
            events = list(snapshot)
            dropped = 0
            restart = True
        elif since <= 0:
            events = snapshot[-100:] if len(snapshot) > 100 else list(snapshot)
            dropped = 0
        else:
            events = [e for e in snapshot if e["id"] > since]
            oldest = snapshot[0]["id"] if snapshot else 0
            dropped = max(0, oldest - (since + 1))

        next_since = events[-1]["id"] if events else since
        return self.send_json(200, {
            "events": events,
            "next_since": next_since,
            "dropped": dropped,
            "restart": restart,
        })


    def admin_questions_get(self):
        return self.send_json(200, {"count": len(questions), "questions": questions,
                                    "topics": topic_summary(),
                                    "active": active_topic_names(),
                                    "playable": playable_question_count()})

    def admin_question_topics(self):
        """Choose which question categories are dealt; saved across restarts."""
        try:
            body = self.read_json()
            names = body.get("topics") if isinstance(body, dict) else body
            with state_lock:
                active = set_active_topics(names)
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        log_event("admin", "🗂 Question categories: " + (", ".join(active) if active else "all"))
        return self.send_json(200, {"ok": True, "active": active,
                                    "playable": playable_question_count()})

    def admin_edit_question(self, archive):
        try:
            data = self.read_json()
            if not isinstance(data, dict):
                raise ValueError("Invalid question")
            version = data.get("id")
            if (archive or version is not None) and type(version) is not int:
                raise ValueError("Select a saved question")
            q = None if archive else validate_questions([data])[0]
            with state_lock:
                saved = store.change_question(q, version)
                refresh_bank()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        except LookupError as exc:
            return self.send_json(409, {"error": str(exc)})
        return self.send_json(200, {"ok": True, "id": saved})

    def admin_report(self, exporting):
        query = parse_qs(urlparse(self.path).query)
        try:
            game = int(query.get("game", [game_id])[0])
            kind = query.get("kind", ["students"])[0]
            if kind not in ("students","attempts"):
                raise ValueError("Unknown export format")
            if exporting and kind == "attempts":
                columns, rows = store.report(game, detail=True)
            else:
                columns, rows, items = store.report(game)
                if not exporting:
                    return self.send_json(200, {"students": rows, "questions": items,
                                                "roles": store.role_report(game)})
        except (ValueError, LookupError, OverflowError) as exc:
            return self.send_json(400, {"error": str(exc)})
        body = csv_bytes(columns, rows)
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="annex-game-{game}-{kind}.csv"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def admin_questions_import(self):
        try:
            body = self.read_json()
            bank = validate_questions(body.get("questions") if isinstance(body, dict) else body)
            with state_lock:
                with store.transaction() as db:
                    db.execute("UPDATE question_versions SET active=0 WHERE active=1")
                    for q in bank:
                        store.insert_question(db, q)
                # The saved category names belonged to the old bank.
                reset_active_topics()
                refresh_bank()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        return self.send_json(200, {"ok": True, "count": len(bank)})

    def admin_questions_reload(self):
        with state_lock:
            refresh_bank()
        return self.send_json(200, {"ok": True, "count": len(questions)})

    def admin_questions_seed(self):
        """Add seed questions from questions.json, or replace the whole bank with it."""
        try:
            fresh = seed_questions()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        if not fresh:
            return self.send_json(400, {"error": "questions.json holds no questions"})
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        replace = bool(body.get("replace")) if isinstance(body, dict) else False
        added = 0
        with state_lock:
            known = {q["q"] for q in questions}
            with store.transaction() as db:
                if replace:
                    db.execute("UPDATE question_versions SET active=0 WHERE active=1")
                for question in fresh:
                    if not replace and question["q"] in known:
                        continue
                    store.insert_question(db, question)
                    added += 1
            if replace:
                # The saved category names belonged to the old bank.
                reset_active_topics()
            refresh_bank()
        return self.send_json(200, {"ok": True, "added": added, "count": len(questions),
                                    "replaced": replace})

    def admin_roster_get(self):
        with state_lock:
            return self.send_json(200, admin_roster_payload())

    def admin_set_mode(self):
        try:
            body = self.read_json()
            mode = body.get("mode") if isinstance(body, dict) else body
            with state_lock:
                set_mode(mode)
                broadcast_map()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self.send_json(409, {"error": str(exc)})
        log_event("admin", f"🎛 Session mode: {'teams' if MODE == 'team' else 'individual'}")
        return self.send_json(200, {"ok": True, "mode": MODE,
                                    "roster": admin_roster_payload()})

    def admin_roster_save(self):
        try:
            body = self.read_json()
            with state_lock:
                apply_roster(body)
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            return self.send_json(409, {"error": str(exc)})
        log_event("admin", "🗂 The game master updates the team roster")
        broadcast(build_state())
        return self.send_json(200, {"ok": True, "roster": admin_roster_payload()})

    def admin_roster_reroll(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        team_id = body.get("team") if isinstance(body, dict) else None
        try:
            with state_lock:
                reroll_team(team_id)
                roster = admin_roster_payload()
        except LookupError as exc:
            return self.send_json(404, {"error": str(exc)})
        except RuntimeError as exc:
            return self.send_json(409, {"error": str(exc)})
        broadcast(build_state())
        return self.send_json(200, {"ok": True, "roster": roster})

    def admin_roster_release(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        seat_id = body.get("seat") if isinstance(body, dict) else None
        if not isinstance(seat_id, str) or seat_id not in SEATS:
            return self.send_json(404, {"error": "Seat not found"})
        release_seat(seat_id)
        return self.send_json(200, {"ok": True, "roster": admin_roster_payload()})

    def admin_roster_release_all(self):
        released = release_all_seats()
        return self.send_json(200, {"ok": True, "released": released,
                                    "roster": admin_roster_payload()})

    def admin_kick_player(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        pid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(pid, str):
            return self.send_json(400, {"error": "Missing id"})
        p = players.get(pid)
        if not p:
            return self.send_json(404, {"error": "Player not found"})
        log_event("admin", f"👢 {p.name} is banished by the gods", color=p.color)
        if MODE == "team":
            # The seat is released but the team keeps the land and the capital.
            if p.seat and p.seat in CLAIMS:
                release_seat(p.seat, "You were removed by admin — your name is free again.")
            else:
                with state_lock:
                    players.pop(pid, None)
                broadcast(build_state())
            return self.send_json(200, {"ok": True})
        if p.conn is not None:
            try:
                p.conn.send_json({"type": "notice",
                                  "message": "You were removed by admin."})
                p.conn._send_frame(b"", OP_CLOSE)
            except Exception:
                pass
        retire_player(pid)
        return self.send_json(200, {"ok": True})

    def admin_reset_streak(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        pid = body.get("id") if isinstance(body, dict) else None
        p = players.get(pid) if isinstance(pid, str) else None
        if not p:
            return self.send_json(404, {"error": "Player not found"})
        with state_lock:
            p.streak = 0
        broadcast(build_state())
        return self.send_json(200, {"ok": True})

    def admin_broadcast(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        message = body.get("message") if isinstance(body, dict) else None
        if not isinstance(message, str) or not message.strip():
            return self.send_json(400, {"error": "Message required"})
        urgent = bool(body.get("urgent"))
        target = body.get("target")
        payload = {"type": "notice", "message": message.strip(), "urgent": urgent}
        if isinstance(target, str) and target.startswith("team:"):
            team_id = target[len("team:"):]
            if team_id not in TEAMS:
                return self.send_json(404, {"error": "Team not found"})
            for mate in faction_online(team_id):
                if mate.conn is not None:
                    mate.conn.send_json(payload)
            log_event("admin", f"📢 → {TEAMS[team_id]['name']}: {message.strip()}")
        elif target:
            p = players.get(target)
            if not p:
                return self.send_json(404, {"error": "Target player not found"})
            if p.conn is not None:
                p.conn.send_json(payload)
            log_event("admin", f"📢 → {p.name}: {message.strip()}")
        else:
            broadcast(payload)
            log_event("admin", f"📢 {message.strip()}")
        return self.send_json(200, {"ok": True})

    def admin_pause(self):
        global phase, paused
        with state_lock:
            if phase != "running":
                return self.send_json(409, {"error": "Only a running session can be paused"})
            phase, paused = "paused", True
            for p in players.values():
                clear_order(p)
            broadcast(build_state())
        log_event("admin", "⏸️ Time freezes across the realm")
        broadcast({"type": "paused", "paused": True})
        broadcast({"type": "notice", "message": "⏸ Game paused by the game master."})
        return self.send_json(200, {"ok": True, "phase": phase})

    def admin_resume(self):
        global phase, paused
        with state_lock:
            if phase != "paused":
                return self.send_json(409, {"error": "The session is not paused"})
            phase, paused = "running", False
            broadcast(build_state())
        log_event("admin", "▶️ The battle resumes")
        broadcast({"type": "paused", "paused": False})
        broadcast({"type": "notice", "message": "▶ Game resumed."})
        return self.send_json(200, {"ok": True, "phase": phase})

    def admin_game_start(self):
        global phase, paused
        with state_lock:
            if phase != "lobby":
                return self.send_json(409, {"error": "Start is only available before the session begins — use Restart or New session"})
            if MODE == "team":
                ready = [team_id for team_id in TEAMS
                         if any(CLAIMS.get(seat["id"]) for seat in SEATS.values()
                                if seat["team"] == team_id)]
                if len(ready) < 2:
                    return self.send_json(409, {"error": "Team mode needs at least two teams "
                                                         "with a claimed name before the session can start"})
            phase, paused = "running", False
            broadcast(build_state())
        log_event("admin", "▶️ The game master starts the session")
        broadcast({"type": "notice",
                   "message": "▶ Game started by the game master — issue your orders."})
        return self.send_json(200, {"ok": True, "phase": phase})

    def admin_game_stop(self):
        global phase, paused
        with state_lock:
            if phase not in ("running", "paused"):
                return self.send_json(409, {"error": "Only a running or paused session can be stopped"})
            phase, paused = "stopped", False
            for p in players.values():
                clear_order(p)
            with store.transaction() as db:
                db.execute("UPDATE games SET ended=? WHERE id=?", (timestamp(), game_id))
        log_event("admin", "⏹️ The game master ends the session")
        broadcast(build_state())
        broadcast({"type": "clearQuestion"})
        broadcast({"type": "notice", "message": "⏹ Session ended by the game master."})
        return self.send_json(200, {"ok": True, "phase": phase})

    def admin_restart(self):
        return self.reset_session(new_map=False)

    def admin_new_session(self):
        try:
            body = self.read_json()
        except ValueError as exc:
            return self.send_json(400, {"error": str(exc)})
        settings = body.get("map") if isinstance(body, dict) else None
        return self.reset_session(new_map=True, settings=settings)

    def reset_session(self, new_map, settings=None):
        """Restart the board (same map) or redraw it, then wait in the lobby.

        A map recipe from the Create session dialog rebuilds the board first;
        an invalid recipe is refused before any player state changes.
        """
        global game_id, phase, paused
        with state_lock:
            if settings:
                try:
                    configure_map(settings)
                except ValueError as exc:
                    return self.send_json(400, {"error": str(exc)})
            elif new_map:
                rebuild_map()
            for p in players.values():
                clear_order(p)
            for r in REGIONS:
                set_owner(r, None)
            assign_geography()
            TEAM_CAPITALS.clear()
            for p in players.values():
                p.bonus = 0
                p.supply = 2
                p.streak = 0
                p.capital = None
            if MODE == "team":
                # Claims survive the reset: each team in play is re-founded
                # with exactly one territory, its capital.
                for team_id in sorted({p.team for p in players.values()
                                       if p.team is not None}):
                    found_team_capital(team_id)
            else:
                for p in players.values():
                    spawn(p, make_capital=True)
            reset_score_history()
            phase, paused = "lobby", False
            with store.transaction() as db:
                game_id = store.new_game(db)
                for p in players.values():
                    record_participant(db, p)
            broadcast_map()
        if settings:
            log_event("admin", f"🗺 The game master draws a new {SHAPE} map ({GRID_W}×{GRID_H})")
        elif new_map:
            log_event("admin", "🗺 The game master draws a new map")
        else:
            log_event("admin", "🔄 The game master restarts the session")
        broadcast({"type": "clearQuestion"})
        broadcast({"type": "notice",
                   "message": "🗺 New map drawn. Waiting for the game master to start." if new_map
                   else "🔄 Session restarted. Waiting for the game master to start."})
        return self.send_json(200, {"ok": True, "phase": phase, "map": new_map,
                                    "settings": map_settings()})

    def admin_network(self):
        return self.send_json(200, {"connections": network_snapshot(), "now": time.time()})

    # ---------- WebSocket upgrade ----------
    def handle_websocket(self):
        if cross_origin(self):
            return self.send_json(403, {"error": "Cross-origin WebSocket refused"})
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            return self.send_json(400, {"error": "Missing Sec-WebSocket-Key"})
        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        try:
            self.wfile.flush()
        except OSError:
            return
        self.close_connection = True
        conn = Connection(self.rfile, self.wfile, self.connection)
        conn.remote = self.client_address[0] if self.client_address else ""
        with state_lock:
            ws_connections.add(conn)
            record_scores()
        conn.send_json({
            "type": "hello",
            "mode": MODE,
            "teams": teams_list(),
            "seats": seats_payload(),
            "grid": {"w": GRID_W, "h": GRID_H},
            "mask": list(MASK), "regions": REGIONS,
            "tiers": TIERS, "seaLinks": [sorted(pair) for pair in SEA_LINKS],
            "objectives": list(OBJECTIVES),
            "names": NAMES, "values": VALUES, "capitals": capital_payload(),
            "capitalBounty": CAPITAL_BOUNTY, "capitalSupply": CAPITAL_SUPPLY,
            "questionCount": len(questions),
            "timeLimitMs": QUESTION_TIME_MS,
            "phase": phase,
            "history": list(score_history),
        })
        try:
            with state_lock:
                lobby_connections.add(conn)
                conn.send_json(build_state())
            ws_loop(conn)
        finally:
            with state_lock:
                lobby_connections.discard(conn)
                ws_connections.discard(conn)
            conn.mark_closed()
            detach_player(conn)


# ============================== boot ==============================
def main():
    global game_id
    playable = sum(1 for m in MASK if m)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    game_id = store.initialize(seed_questions)
    load_roster()
    load_active_topics()
    refresh_bank()
    server.daemon_threads = True
    threading.Thread(target=ping_clients, daemon=True).start()
    threading.Thread(target=expire_offline_players, daemon=True).start()
    print(f"ANNEX.cs: http://localhost:{PORT}")
    print(f"Map: {SHAPE} {GRID_W}x{GRID_H} ({playable} playable cells, {len(REGIONS)} territories, "
          f"{len(COMPONENTS) - 1} islands, {len(SEA_LINKS)} ferry routes)")
    print(f"{len(OBJECTIVES)} objectives | Questions: {len(questions)} "
          f"({playable_question_count()} in play, {len(topic_summary())} categories)")
    print(f"Strategic land value 1.5k-4k, objectives x{OBJECTIVE_MULTIPLIER}, walls {WALL_SCORE} pts, "
          f"capital bounty {CAPITAL_BOUNTY} pts / {CAPITAL_SUPPLY} supply, capitals ask tier 3")
    print("=" * 64)
    if ADMIN_TOKEN_GENERATED:
        print(f"ADMIN TOKEN (generated, save this): {ADMIN_TOKEN}")
        # A fragment link keeps the secret out of request logs while still
        # signing the game master in with one click.
        print(f"Admin one-click login: http://localhost:{PORT}/admin#token={ADMIN_TOKEN}")
    else:
        print("Admin token: loaded from ADMIN_TOKEN env var")
    print(f"Admin dashboard: http://localhost:{PORT}/admin")
    lan = lan_addresses()
    if lan:
        print(f"Students join at: http://{lan[0]}:{PORT}")
    print("Session starts in the lobby — press Start in the admin dashboard to open play.")
    print("=" * 64)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        server.server_close()
        with state_lock, store.transaction() as db:
            for p in players.values():
                clear_order(p)
            db.execute("UPDATE attempts SET status='interrupted' WHERE game=? AND status='pending'",
                       (game_id,))
            db.execute("UPDATE games SET ended=? WHERE id=?", (timestamp(), game_id))


if __name__ == "__main__":
    main()
