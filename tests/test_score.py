"""Offline checks for paired coding reports."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from score import index, pair, read_runs, summary


def row(case, arm, seconds, passed=True):
    return dict(case=case, harness=arm, seconds=seconds, passed=passed, model="fixture", calls=1)


class Scores(unittest.TestCase):
    def setUp(self):
        self.rows = [row("first", "a", 1), row("second", "a", 10, False),
                     row("second", "b", 20), row("first", "b", 5)]

    def test_match_by_id_and_time_only_mutual_successes(self):
        g = index(self.rows, 2, ["a", "b"])
        stats = pair(g["a"], g["b"])
        self.assertEqual((stats["both_pass"], stats["control_only"]), (1, 1))
        self.assertEqual(stats["median_paired_seconds_saved"], 4)
        self.assertEqual(summary(g["a"])["calls"], 2)
        self.assertEqual(summary(g["a"])["median_pass_seconds"], 1)
        self.rows[0]["passed"] = False
        self.assertIsNone(pair(g["a"], g["b"])["candidate_median_seconds"])

    def test_malformed_partial_or_repeated_data(self):
        for rows in [self.rows[:-1], self.rows * 2, self.rows[2:],
                     [*self.rows[1:], dict(self.rows[0], case="other")],
                     [*self.rows[1:], dict(self.rows[0], model="other")],
                     [*self.rows[1:], dict(self.rows[0], seconds=float("nan"))],
                     [*self.rows[1:], dict(self.rows[0], passed="true")]]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                index(rows, 2, ["a", "b"])

    def test_control_failure_and_precomputed_summary(self):
        with TemporaryDirectory() as folder:
            file = Path(folder) / "chunk.jsonl"
            file.write_text(json.dumps({"summary": "a", "passed": 999}) + "\n"
                            + json.dumps(self.rows[0]) + "\n")
            self.assertEqual(list(read_runs([file])), self.rows[:1])
            file.write_text(json.dumps(dict(fixture="a", negative="failed", reference="failed")))
            with self.assertRaises(ValueError):
                list(read_runs([file]))

    def test_optional_stronger_grading_keeps_same_cases_and_answers(self):
        rows = [dict(row("one", arm, 3), extra_inputs=20, extra_sha256="a"*64,
                     extended_passed=arm == "b") for arm in ("a", "b")]
        groups = index(rows, 1, ["a", "b"])
        self.assertEqual(summary(groups["a"])["extended"],
                         dict(total=1, inputs=20, passed_base=1, passed_both=0))
        self.assertEqual(summary(groups["b"])["extended"]["passed_both"], 1)
        for change in [dict(extra_inputs=10), dict(extra_sha256="b"*64), dict(passed=False),
                       dict(extended_passed=1), dict(extra_inputs=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                index([rows[0], dict(rows[1], **change)], 1)
        with self.assertRaises(ValueError):
            index([rows[0], row("one", "b", 3)], 1)


if __name__ == "__main__":
    unittest.main()
