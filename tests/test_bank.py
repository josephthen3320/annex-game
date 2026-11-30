# -----------------------------------------------------------------------------
# ANNEX.cs — tests for the question bank: trace tables, seeds and migrations.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""A trace question is unplayable without its table, so the bank must keep it.

`questions.json` carries every table; the database used to drop it on the way
in, so players were dealt an empty grid. Schema 5 added `table_json`. These
tests pin the round trip, the v4→v5 backfill, and the shape of the seed bank.
"""
import json
import os
import sqlite3
import tempfile
import unittest

from classroom import SCHEMA_VERSION, Classroom
import server

# The question bank as it looked before schema 5: no `table_json` column.
V4_SCHEMA = """CREATE TABLE question_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, question_id TEXT NOT NULL,
    revision INTEGER NOT NULL, active INTEGER NOT NULL, prompt TEXT NOT NULL,
    format TEXT NOT NULL, tier INTEGER NOT NULL, topic TEXT NOT NULL,
    options TEXT NOT NULL, answer TEXT NOT NULL, explanation TEXT NOT NULL,
    UNIQUE(question_id, revision)
);
"""


def blanks(table):
    """Count the cells a player must fill in, reading row by row."""
    return sum(1 for row in table["rows"] for cell in row if cell is None or cell == "")


class BankTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="annex-bank-")
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "annex.sqlite3")
        self.store = Classroom(self.path)


class SeedBankTest(BankTestCase):
    def test_the_seed_bank_reaches_the_database_with_its_tables(self):
        self.store.initialize(server.seed_questions)
        seed = server.seed_questions()
        bank = self.store.bank()
        self.assertEqual(sorted(q["q"] for q in bank), sorted(q["q"] for q in seed))
        self.assertEqual({q["q"]: q["table"] for q in bank if q["table"]},
                         {q["q"]: q["table"] for q in seed if q["table"]})

    def test_each_trace_question_has_one_accepted_answer_per_blank(self):
        for q in server.seed_questions():
            if q["type"] != "trace":
                continue
            with self.subTest(question=q["q"]):
                self.assertTrue(q["table"]["columns"])
                self.assertEqual(len(q["answer"]), blanks(q["table"]))
                for accepted in q["answer"]:
                    self.assertTrue(accepted)

    def test_only_trace_questions_carry_a_table(self):
        self.store.initialize(server.seed_questions)
        for q in self.store.bank():
            if q["type"] != "trace":
                self.assertIsNone(q["table"], q["q"])


class TableRoundTripTest(BankTestCase):
    def test_an_edited_trace_question_keeps_its_table(self):
        self.store.initialize(server.seed_questions)
        q = {"q": "Trace the loop.", "type": "trace", "tier": 2, "options": [],
             "answer": [["1"], ["3"]], "topic": "Programming",
             "table": {"columns": ["i", "total"], "rows": [[1, None], [2, None]]},
             "explanation": "The total grows by i."}
        version = self.store.change_question(q)
        edited = {**q, "explanation": "Edited."}
        self.store.change_question(edited, version)
        banked = next(r for r in self.store.bank() if r["q"] == q["q"])
        self.assertEqual(banked["table"], q["table"])
        self.assertEqual(banked["explanation"], "Edited.")


class MigrationTest(BankTestCase):
    def test_a_version_4_database_regains_its_trace_tables(self):
        lost = next(q for q in server.seed_questions() if q["type"] == "trace")
        db = sqlite3.connect(self.path)
        try:
            db.executescript(V4_SCHEMA)
            db.execute("""INSERT INTO question_versions
                (question_id, revision, active, prompt, format, tier, topic, options,
                 answer, explanation) VALUES ('old', 1, 1, ?, ?, ?, ?, ?, ?, ?)""",
                       (lost["q"], lost["type"], lost["tier"], lost["topic"],
                        json.dumps(lost["options"]), json.dumps(lost["answer"]),
                        lost["explanation"]))
            db.execute("PRAGMA user_version=4")
            db.commit()
        finally:
            db.close()

        self.store.initialize(server.seed_questions)

        banked = next(q for q in self.store.bank() if q["q"] == lost["q"])
        self.assertEqual(banked["table"], lost["table"])
        with self.store.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],
                             SCHEMA_VERSION)


if __name__ == "__main__":
    unittest.main()
