# -----------------------------------------------------------------------------
# ANNEX.cs — unit tests for the lenient grading helpers and question validation.
# Copyright (c) 2026 Joseph Then. Licensed under the MIT License - see LICENSE.
# -----------------------------------------------------------------------------
"""Every answer the game grades, and every question the bank accepts.

`classroom.py` owns the text-matching helpers; `server.py` owns `grade()` and
`validate_questions()`. The cases below pin the grading contract for all seven
question formats, including the deliberately lenient parts.
"""
import csv
import io
import unittest

from classroom import (UNFILED_TOPIC, answer_text, blanks_in, code_equal, code_match,
                       csv_bytes, fold_text, slot_matches)
import server


class TextHelpersTest(unittest.TestCase):
    def test_fold_text_ignores_case_and_whitespace(self):
        self.assertEqual(fold_text("  Random   Access\tMemory "), "random access memory")
        self.assertEqual(fold_text(None), "")
        self.assertEqual(fold_text(42), "42")

    def test_code_equal_ignores_whitespace_runs_semicolons_and_quotes(self):
        self.assertTrue(code_equal("x  =  1", "x = 1"))
        self.assertTrue(code_equal("print('a');", 'print("a")'))
        self.assertFalse(code_equal("x = 1", "x=1"))  # only code_match glues punctuation
        self.assertFalse(code_equal("x = 1", "x = 2"))
        self.assertFalse(code_equal(None, None))

    def test_code_match_glues_punctuation_but_not_tokens(self):
        self.assertTrue(code_match('print( "hello" )', 'print("hello")'))
        self.assertTrue(code_match("total = total + 1;", "total=total+1"))
        self.assertTrue(code_match("print('hi')", 'print("hi")'))
        self.assertFalse(code_match('print("hi")', "print('bye')"))
        self.assertFalse(code_match("x = 1", "x = 2"))
        self.assertFalse(code_match("", ""))

    def test_slot_matches_any_accepted_spelling(self):
        accepted = ["primary key", "primary"]
        # Layout is lenient; the spelling itself must match one of the variants.
        self.assertTrue(slot_matches("  primary   key ", accepted))
        self.assertTrue(slot_matches("primary;", accepted))
        self.assertFalse(slot_matches("foreign", accepted))
        self.assertFalse(slot_matches("", accepted))

    def test_blanks_in_lists_distinct_markers_in_order(self):
        self.assertEqual(blanks_in("A [2] and [1], then [2] again"), [2, 1])
        self.assertEqual(blanks_in("nothing to fill"), [])
        self.assertEqual(blanks_in(None), [])


class AnswerTextTest(unittest.TestCase):
    def test_choice_reads_the_option_and_keeps_stray_values_readable(self):
        q = {"type": "choice", "options": ["one", "two", "three"]}
        self.assertEqual(answer_text(q, 1), "two")
        self.assertEqual(answer_text(q, 9), "9")
        self.assertEqual(answer_text(q, None), "")

    def test_multi_and_order_join_option_texts(self):
        multi = {"type": "multi", "options": ["a", "b", "c"]}
        self.assertEqual(answer_text(multi, [2, 0]), "c | a")
        order = {"type": "order", "options": ["a", "b", "c"]}
        self.assertEqual(answer_text(order, [1, 2, 0]), "b → c → a")

    def test_fill_trace_and_code_join_nested_lists(self):
        fill = {"type": "fill", "options": []}
        self.assertEqual(answer_text(fill, [["x", "y"], "z"]), "x / y | z")
        trace = {"type": "trace", "options": []}
        self.assertEqual(answer_text(trace, ["1", ["2", "two"]]), "1 | 2 / two")
        code = {"type": "code", "options": []}
        self.assertEqual(answer_text(code, ["a = 1", "b = 2"]), "a = 1 / b = 2")

    def test_text_passes_through(self):
        self.assertEqual(answer_text({"type": "text", "options": []}, "hi"), "hi")


class CsvExportTest(unittest.TestCase):
    COLUMNS = ["name", "note", "score"]

    def parse(self, blob):
        self.assertTrue(blob.startswith(b"\xef\xbb\xbf"), "Excel needs a UTF-8 BOM")
        return list(csv.reader(io.StringIO(blob.decode("utf-8-sig"))))

    def test_header_first_then_columns_in_order(self):
        rows = [{"score": 3, "name": "Ada", "note": "ok"}]
        self.assertEqual(self.parse(csv_bytes(self.COLUMNS, rows)),
                         [["name", "note", "score"], ["Ada", "ok", "3"]])

    def test_formula_cells_are_neutralised(self):
        rows = [{"name": "=1+1", "note": " +SUM(A1)", "score": "@cmd"},
                {"name": "-3+2", "note": "\tx", "score": "plain"}]
        body = self.parse(csv_bytes(self.COLUMNS, rows))[1:]
        self.assertEqual(body[0], ["'=1+1", "' +SUM(A1)", "'@cmd"])
        self.assertEqual(body[1], ["'-3+2", "'\tx", "plain"])


def question(kind, answer, options=None):
    return {"type": kind, "answer": answer, "options": options or []}


class GradeTest(unittest.TestCase):
    def test_text_is_case_and_whitespace_insensitive(self):
        q = question("text", "random access memory")
        self.assertTrue(server.grade(q, "  Random   Access\tMemory "))
        self.assertFalse(server.grade(q, "random access"))
        self.assertFalse(server.grade(q, None))
        self.assertFalse(server.grade(q, 5))

    def test_choice_accepts_only_an_integer_index(self):
        q = question("choice", 2, ["a", "b", "c"])
        self.assertTrue(server.grade(q, 2))
        self.assertFalse(server.grade(q, 1))
        self.assertFalse(server.grade(q, True))   # bool is not a choice index
        self.assertFalse(server.grade(q, "2"))
        self.assertFalse(server.grade(q, 2.0))

    def test_multi_is_set_equality_over_integers(self):
        q = question("multi", [0, 2], ["a", "b", "c"])
        self.assertTrue(server.grade(q, [2, 0]))
        self.assertFalse(server.grade(q, [0]))
        self.assertFalse(server.grade(q, [0, 2, 1]))
        self.assertFalse(server.grade(q, [0, 0, 2]))
        self.assertFalse(server.grade(q, [False, 2]))

    def test_order_is_the_exact_sequence(self):
        q = question("order", [1, 2, 0], ["a", "b", "c"])
        self.assertTrue(server.grade(q, [1, 2, 0]))
        self.assertFalse(server.grade(q, [0, 1, 2]))
        self.assertFalse(server.grade(q, [1, 2]))
        self.assertFalse(server.grade(q, [True, 2, 0]))

    def test_code_accepts_any_listed_line_leniently(self):
        q = question("code", ["print('hi')", 'print("hello")'])
        self.assertTrue(server.grade(q, 'print( "hi" );'))
        self.assertTrue(server.grade(q, 'print("hello")'))
        self.assertFalse(server.grade(q, 'print("bye")'))
        self.assertFalse(server.grade(q, ["print('hi')"]))  # one typed line, not a list

    def test_fill_matches_every_blank_against_its_spellings(self):
        q = question("fill", [["primary", "primary key"], ["foreign"]])
        self.assertTrue(server.grade(q, ["  primary   key ", "foreign"]))
        self.assertFalse(server.grade(q, ["primary", "foreign", "extra"]))
        self.assertFalse(server.grade(q, ["primary", "secondary"]))
        self.assertFalse(server.grade(q, "primary"))

    def test_trace_grades_like_fill_in_reading_order(self):
        q = question("trace", [["1"], ["6"]])
        self.assertTrue(server.grade(q, ["1", "6"]))
        self.assertFalse(server.grade(q, ["6", "1"]))
        self.assertFalse(server.grade(q, ["1"]))


def raw_choice(**overrides):
    raw = {"q": "Pick one", "type": "choice", "tier": 1,
           "options": ["a", "b"], "answer": 1}
    raw.update(overrides)
    return raw


class ValidateQuestionsTest(unittest.TestCase):
    def test_a_bank_with_all_seven_formats_normalises(self):
        bank = server.validate_questions([
            {"q": "  Pick one  ", "type": "choice", "tier": 2,
             "options": [" a ", "b"], "answer": 0},
            {"q": "Text?", "type": "text", "tier": 1, "answer": " 42 "},
            {"q": "Multi?", "type": "multi", "tier": 3,
             "options": ["a", "b"], "answer": [0, 1]},
            {"q": "Order?", "type": "order", "tier": 1, "options": ["a", "b", "c"]},
            {"q": "Fill [1] and [2].", "type": "fill", "tier": 2,
             "answer": [["x", "y"], "z"]},
            {"q": "Trace.", "type": "trace", "tier": 3,
             "table": {"columns": ["i", "total"], "rows": [[1, None], [2, 3]]},
             "answer": ["1"]},
            {"q": "Code?", "type": "code", "tier": 2, "answer": "x = 1"},
        ])
        self.assertEqual([q["type"] for q in bank],
                         ["choice", "text", "multi", "order", "fill", "trace", "code"])
        choice, text, multi, order, fill, trace, code = bank
        self.assertEqual(choice["q"], "Pick one")
        self.assertEqual(choice["options"], ["a", "b"])
        self.assertEqual(choice["topic"], UNFILED_TOPIC)
        self.assertEqual(choice["explanation"], "")
        self.assertEqual(text["answer"], "42")
        self.assertEqual(multi["answer"], [0, 1])
        self.assertEqual(order["answer"], [0, 1, 2])  # derived from option count
        self.assertEqual(fill["answer"], [["x", "y"], ["z"]])
        self.assertEqual(trace["table"]["rows"], [["1", None], ["2", "3"]])
        self.assertEqual(code["answer"], ["x = 1"])

    def test_the_bank_itself_must_be_an_array_of_objects(self):
        for raw in ({"q": "solo"}, "questions", [{"q": "fine"}, "stray"]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                server.validate_questions(raw)

    def test_malformed_questions_are_rejected(self):
        cases = [
            raw_choice(q="   "),
            raw_choice(tier=9),
            raw_choice(tier="2"),
            raw_choice(answer=True),
            raw_choice(answer=2),
            raw_choice(options=["only one"]),
            {"q": "x", "type": "text", "answer": "   "},
            {"q": "x", "type": "multi", "options": ["a", "b"], "answer": []},
            {"q": "x", "type": "multi", "options": ["a", "b"], "answer": [0, 0]},
            {"q": "x", "type": "order", "options": ["a"]},
            {"q": "x", "type": "code", "answer": []},
            {"q": "x", "type": "code", "answer": ["   "]},
            {"q": "no blanks", "type": "fill", "answer": [["a"]]},
            {"q": "x [1] [3]", "type": "fill", "answer": [["a"], ["b"]]},
            {"q": "x [1] [2]", "type": "fill", "answer": [["a"]]},
            {"q": "x", "type": "trace", "answer": ["1"]},
            {"q": "x", "type": "trace",
             "table": {"columns": ["a", "b"], "rows": [[1]]}, "answer": ["1"]},
            {"q": "x", "type": "trace",
             "table": {"columns": ["a"], "rows": [[1]]}, "answer": ["1"]},
            {"q": "x", "type": "interpretive_dance"},
        ]
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                server.validate_questions([raw])

    def test_the_error_names_the_offending_question(self):
        with self.assertRaises(ValueError) as caught:
            server.validate_questions([raw_choice(), raw_choice(q="")])
        self.assertIn("Question 1", str(caught.exception))
