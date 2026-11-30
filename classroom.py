# -----------------------------------------------------------------------------
# ANNEX.cs — classroom records: question bank, answer grading and reports.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License — see LICENSE.
# -----------------------------------------------------------------------------
"""ANNEX.cs — SQLite question bank, lenient answer grading and classroom reports.

The schema is versioned through PRAGMA user_version; every bump is a forward
migration, so an existing annex.sqlite3 keeps its bank and its history.
"""
import csv
import io
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

BLANK_RE = re.compile(r"\[(\d+)\]")

# Every question belongs to a category, so the game can be narrowed to a
# subset of the bank. Questions saved without one land in this bucket.
UNFILED_TOPIC = "Uncategorised"


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def fold_text(value):
    """Case- and whitespace-insensitive form used for typed answers."""
    return " ".join(str(value if value is not None else "").split()).casefold()


def code_equal(answer, expected):
    """Compare one-line code leniently: ignore spacing, trailing ; and quote style."""
    def trim(value):
        return " ".join(str(value or "").split()).rstrip(";").strip()
    left, right = trim(answer), trim(expected)
    if not left or not right:
        return False
    if left == right:
        return True
    return left.replace("'", '"') == right.replace("'", '"')


# Code questions are typed freely by students who may have chosen Python or
# Java, so spacing around punctuation must not decide the mark. Strings are
# compared exactly apart from quote style.
CODE_GLUE_RE = re.compile(r"\s*([()\[\]{},;:=+\-*/<>!&|%.])\s*")
CODE_STRING_RE = re.compile(r"(\"[^\"]*\"|'[^']*')")


def code_match(answer, expected):
    """Compare typed one-line code, ignoring layout but not the tokens."""
    def trim(value):
        text = " ".join(str(value or "").split())
        parts = CODE_STRING_RE.split(text)
        glued = [part if part[:1] in ('"', "'") else CODE_GLUE_RE.sub(r"\1", part)
                 for part in parts]
        return "".join(glued).rstrip(";").replace("'", '"')
    left, right = trim(answer), trim(expected)
    return bool(left) and left == right


def slot_matches(value, accepted):
    """A blank is correct when it matches any of its accepted spellings."""
    return any(code_equal(value, option) for option in accepted)


def blanks_in(prompt):
    """Distinct [n] markers in a prompt, in order of appearance."""
    seen = []
    for marker in BLANK_RE.findall(str(prompt or "")):
        if int(marker) not in seen:
            seen.append(int(marker))
    return seen


def answer_text(question, answer):
    if answer is None:
        return ""
    options = question["options"]
    kind = question["type"]
    if kind == "choice" and type(answer) is int and 0 <= answer < len(options):
        return options[answer]
    if kind == "multi" and isinstance(answer, list):
        return " | ".join(options[i] if type(i) is int and 0 <= i < len(options)
                          else str(i) for i in answer)
    if kind == "order" and isinstance(answer, list):
        return " → ".join(options[i] if type(i) is int and 0 <= i < len(options)
                              else str(i) for i in answer)
    if kind in ("fill", "trace") and isinstance(answer, list):
        return " | ".join(" / ".join(str(part) for part in slot) if isinstance(slot, list)
                          else str(slot) for slot in answer)
    if kind == "code" and isinstance(answer, list):
        return " / ".join(str(part) for part in answer)
    return str(answer)


def csv_bytes(columns, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in rows:
        fields = []
        for key in columns:
            value = row[key]
            if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@"))
                                            or value.startswith(("\r", "\n", "\t"))):
                value = "'" + value
            fields.append(value)
        writer.writerow(fields)
    return output.getvalue().encode("utf-8-sig")


SCHEMA = """
CREATE TABLE IF NOT EXISTS question_versions (
    id INTEGER PRIMARY KEY, question_id TEXT NOT NULL, revision INTEGER NOT NULL,
    active INTEGER NOT NULL, prompt TEXT NOT NULL, format TEXT NOT NULL, tier INTEGER NOT NULL,
    topic TEXT NOT NULL, options TEXT NOT NULL, answer TEXT NOT NULL, explanation TEXT NOT NULL,
    table_json TEXT,
    UNIQUE(question_id, revision)
);
CREATE UNIQUE INDEX IF NOT EXISTS current_question ON question_versions(question_id) WHERE active=1;
CREATE TABLE IF NOT EXISTS games (
    id INTEGER PRIMARY KEY, label TEXT NOT NULL DEFAULT '', started TEXT NOT NULL, ended TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
    game INTEGER NOT NULL REFERENCES games, player TEXT NOT NULL, name TEXT NOT NULL,
    joined TEXT NOT NULL, score INTEGER NOT NULL, cells INTEGER NOT NULL, supply INTEGER NOT NULL,
    team TEXT, team_name TEXT,
    PRIMARY KEY(game, player)
);
CREATE TABLE IF NOT EXISTS attempts (
    id TEXT PRIMARY KEY, game INTEGER NOT NULL, player TEXT NOT NULL,
    version INTEGER NOT NULL REFERENCES question_versions(id), started TEXT NOT NULL,
    action TEXT NOT NULL, territory INTEGER NOT NULL, territory_name TEXT NOT NULL DEFAULT '',
    territory_tier INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', response TEXT, elapsed_ms INTEGER,
    limit_ms INTEGER NOT NULL, outcome TEXT,
    role TEXT NOT NULL DEFAULT 'attack', team TEXT,
    FOREIGN KEY(game,player) REFERENCES participants(game,player)
);
CREATE INDEX IF NOT EXISTS attempts_by_player ON attempts(game,player);
"""

SCHEMA_VERSION = 5


def migrate(db, version, seed):
    """Bring an existing database up to SCHEMA_VERSION, one step per release."""
    if version < 2:
        _add_columns(db, "attempts", {"territory_name": "TEXT NOT NULL DEFAULT ''"})
    if version < 3:
        # Questions banked before categories existed pick their topic up from
        # the matching seed question; hand-edited topics stay put.
        _backfill_topics(db, seed)
    if version < 4:
        # Team sessions: a participant belongs to a team and a defense answer
        # is recorded as an attempt of its own.
        _add_columns(db, "participants", {"team": "TEXT", "team_name": "TEXT"})
        _add_columns(db, "attempts", {"role": "TEXT NOT NULL DEFAULT 'attack'",
                                      "team": "TEXT"})
    if version < 5:
        # Trace questions kept their table only in questions.json, so players
        # were dealt an empty grid. Store the table with the question and give
        # banked trace questions their table back from the seed file.
        _add_columns(db, "question_versions", {"table_json": "TEXT"})
        _backfill_tables(db, seed)


def _add_columns(db, table, columns):
    """Add each missing column; columns that already exist are left alone."""
    existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def _backfill_topics(db, seed):
    """Give pre-category questions the topic of their matching seed question."""
    try:
        for q in seed():
            db.execute("UPDATE question_versions SET topic=? "
                       "WHERE prompt=? AND trim(topic)=''", (q["topic"], q["q"]))
    except (OSError, ValueError):
        pass


def _backfill_tables(db, seed):
    """Give banked trace questions the table of their matching seed question."""
    try:
        for q in seed():
            if not q.get("table"):
                continue
            db.execute("UPDATE question_versions SET table_json=? "
                       "WHERE prompt=? AND (table_json IS NULL OR trim(table_json)='')",
                       (json.dumps(q["table"]), q["q"]))
    except (OSError, ValueError):
        pass


class Classroom:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def initialize(self, seed):
        """Create or upgrade the schema, then open a fresh game row."""
        with self.transaction() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for q in seed():
                    self.insert_question(db, q)
            migrate(db, version, seed)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            return self.new_game(db)

    def setting(self, key, default=None):
        with self.transaction() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key, value):
        with self.transaction() as db:
            db.execute("""INSERT INTO settings(key,value) VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""", (key, value))

    def new_game(self, db):
        now = timestamp()
        db.execute("UPDATE attempts SET status='interrupted' WHERE status='pending'")
        db.execute("UPDATE games SET ended=? WHERE ended IS NULL", (now,))
        return db.execute("INSERT INTO games(started) VALUES(?)", (now,)).lastrowid

    def insert_question(self, db, q, question_id=None, revision=1):
        table = json.dumps(q.get("table")) if q.get("table") else None
        return db.execute("""INSERT INTO question_versions
            (question_id, revision, active, prompt, format, tier, topic, options, answer,
             explanation, table_json)
            VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (question_id or uuid.uuid4().hex, revision, q["q"], q["type"], q["tier"],
             q.get("topic") or UNFILED_TOPIC, json.dumps(q["options"]), json.dumps(q["answer"]),
             q["explanation"], table)).lastrowid

    def change_question(self, q, version=None):
        with self.transaction() as db:
            if version is None:
                return self.insert_question(db, q)
            old = db.execute("UPDATE question_versions SET active=0 WHERE id=? AND active=1",
                             (version,))
            if not old.rowcount:
                raise LookupError("This question has changed. Reload the bank before editing.")
            if q is not None:
                row = db.execute("SELECT question_id,revision FROM question_versions WHERE id=?",
                                 (version,)).fetchone()
                return self.insert_question(db, q, row["question_id"], row["revision"] + 1)

    def bank(self):
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM question_versions WHERE active=1 ORDER BY prompt,id")
            return [dict(id=r["id"], q=r["prompt"], type=r["format"], tier=r["tier"],
                         topic=r["topic"] or UNFILED_TOPIC, options=json.loads(r["options"]),
                         answer=json.loads(r["answer"]), explanation=r["explanation"],
                         table=json.loads(r["table_json"]) if r["table_json"] else None)
                    for r in rows]

    def games(self):
        with self.transaction() as db:
            return [dict(r) for r in db.execute("SELECT * FROM games ORDER BY id DESC")]

    def report(self, game, detail=False):
        with self.transaction() as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM games WHERE id=?", (game,)).fetchone():
                raise LookupError("Game not found")
            if detail:
                rows = db.execute("""SELECT a.game, a.player AS player_id, p.name,
                    p.team AS player_team, p.team_name,
                    a.started AS started_utc,
                    q.question_id,q.revision,q.prompt,q.topic,q.format,q.tier AS question_tier,
                    a.action,a.role,a.team,a.territory,a.territory_name,a.territory_tier,a.status,
                    a.response,q.answer,q.options,
                    a.elapsed_ms,a.limit_ms,a.outcome FROM attempts a
                    JOIN participants p USING(game,player) JOIN question_versions q ON q.id=a.version
                    WHERE a.game=? ORDER BY a.started,a.id""", (game,))
                columns = [d[0] for d in rows.description if d[0] not in ("answer","options")]
                result = []
                for r in rows:
                    row = dict(r)
                    q = {"type":row["format"], "options":json.loads(row.pop("options"))}
                    row["answer_key"] = answer_text(q, json.loads(row.pop("answer")))
                    result.append(row)
                return columns + ["answer_key"], result
            counts = """count(a.id) AS issued,
                count(CASE WHEN a.status='correct' THEN 1 END) AS correct,
                count(CASE WHEN a.status='incorrect' THEN 1 END) AS incorrect,
                count(CASE WHEN a.status='timeout' THEN 1 END) AS timeouts,
                count(CASE WHEN a.status='interrupted' THEN 1 END) AS interrupted,
                count(CASE WHEN a.status='pending' THEN 1 END) AS pending,
                round(100.0 * count(CASE WHEN a.status='correct' THEN 1 END) /
                    nullif(count(CASE WHEN a.status IN ('correct','incorrect') THEN 1 END),0),1) AS accuracy_pct,
                round(avg(CASE WHEN a.status IN ('correct','incorrect') THEN a.elapsed_ms END)) AS mean_answer_ms"""
            students = db.execute(f"""SELECT p.game,p.player AS player_id,p.name,p.team,p.team_name,
                p.score,p.cells,p.supply,
                {counts} FROM participants p LEFT JOIN attempts a USING(game,player)
                WHERE p.game=? GROUP BY p.game,p.player ORDER BY p.name,p.player""",(game,))
            columns = [d[0] for d in students.description]
            result = [dict(r) for r in students]
            items = db.execute(f"""SELECT q.prompt,q.topic,q.revision,q.tier,q.format,{counts}
                FROM attempts a JOIN question_versions q ON q.id=a.version
                WHERE a.game=? GROUP BY q.id ORDER BY accuracy_pct,q.prompt""",(game,))
            return columns, result, [dict(r) for r in items]

    def player_recap(self, game, player):
        """One student's side of the session: topics, timing, best capture, misses.

        Answers and explanations are part of the payload, so callers must only
        fetch a recap once the session has stopped.
        """
        with self.transaction() as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM games WHERE id=?", (game,)).fetchone():
                raise LookupError("Game not found")
            counts = """count(a.id) AS issued,
                count(CASE WHEN a.status='correct' THEN 1 END) AS correct,
                count(CASE WHEN a.status IN ('incorrect','timeout') THEN 1 END) AS missed,
                round(100.0 * count(CASE WHEN a.status='correct' THEN 1 END) /
                    nullif(count(CASE WHEN a.status IN ('correct','incorrect') THEN 1 END),0),1) AS accuracy_pct,
                round(avg(CASE WHEN a.status IN ('correct','incorrect') THEN a.elapsed_ms END)) AS mean_answer_ms"""
            totals = db.execute(f"""SELECT {counts} FROM attempts a
                WHERE a.game=? AND a.player=?""", (game, player)).fetchone()
            topics = db.execute(f"""SELECT q.topic AS topic,{counts}
                FROM attempts a JOIN question_versions q ON q.id=a.version
                WHERE a.game=? AND a.player=?
                GROUP BY q.topic ORDER BY q.topic""", (game, player)).fetchall()
            # The attempt row records the territory's tier but not its land
            # value, so the highest-tier capture is the closest measure of "best".
            best = db.execute("""SELECT a.territory_name, a.territory_tier
                FROM attempts a
                WHERE a.game=? AND a.player=? AND a.status='correct' AND a.action='Capture'
                ORDER BY a.territory_tier DESC, a.started ASC LIMIT 1""",
                (game, player)).fetchone()
            missed = db.execute("""SELECT q.prompt,q.topic,q.format,q.options,q.answer,
                    q.explanation,a.action,a.role,a.territory_name,a.territory_tier,
                    a.status,a.outcome,a.response
                FROM attempts a JOIN question_versions q ON q.id=a.version
                WHERE a.game=? AND a.player=? AND a.status IN ('incorrect','timeout')
                ORDER BY a.started,a.id""", (game, player))
            misses = []
            for row in missed:
                q = {"type": row["format"], "options": json.loads(row["options"] or "[]")}
                misses.append({
                    "prompt": row["prompt"],
                    "topic": row["topic"] or UNFILED_TOPIC,
                    "explanation": row["explanation"] or "",
                    "action": row["action"],
                    "role": row["role"],
                    "territory": row["territory_name"] or "",
                    "tier": row["territory_tier"],
                    "status": row["status"],
                    "outcome": row["outcome"] or "",
                    "response": row["response"] or "",
                    "answer": answer_text(q, json.loads(row["answer"])),
                })
        return {"totals": dict(totals), "topics": [dict(r) for r in topics],
                "best": dict(best) if best is not None else None, "missed": misses}

    def role_report(self, game):
        """Answers split by role and team so a defense race is visible."""
        with self.transaction() as db:
            rows = db.execute("""SELECT a.role AS role, p.team_name AS team_name,
                count(a.id) AS issued,
                count(CASE WHEN a.status='correct' THEN 1 END) AS correct,
                count(CASE WHEN a.status='incorrect' THEN 1 END) AS incorrect,
                count(CASE WHEN a.status='timeout' THEN 1 END) AS timeouts,
                round(100.0 * count(CASE WHEN a.status='correct' THEN 1 END) /
                    nullif(count(CASE WHEN a.status IN ('correct','incorrect') THEN 1 END),0),1) AS accuracy_pct
                FROM attempts a JOIN participants p USING(game,player)
                WHERE a.game=?
                GROUP BY a.role, p.team_name ORDER BY p.team_name, a.role""", (game,))
            return [dict(r) for r in rows]
