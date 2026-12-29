"""An optional second grader for the adapted MBPP test split.

This is a bounded differential probe, not the official MBPP+ benchmark.
Require agreement between the Google and EvalPlus references on the
selected inputs before running a single generated answer on those inputs.
"""
import argparse
import ast
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
from pathlib import Path
import warnings

import mbpp
from compare import CLI


URL = "https://github.com/evalplus/mbppplus_release/releases/download/v0.2.0/MbppPlus.jsonl.gz"
SHA256 = "af43697e8791c4c149bdfd6b489d8b5412507551ac20e28a439f650b8225db63"
# Cases using special equivalence rules in EvalPlus, or ambiguous ordering.
SPECIAL = {111, 140, 164, 232, 249, 295}
FLAGS = ["--file", "solution.py", "--test", "checks.py"]


@dataclass(frozen=True)
class Probe:
    count: int
    script: str
    reference: str

    def record(self):
        content = self.script + "\0" + self.reference
        return {"extra_inputs": self.count,
                "extra_sha256": hashlib.sha256(content.encode()).hexdigest()}

    def check(self, grade, cli, source):
        return grade(cli, source, self.script, FLAGS, reference=self.reference)


def read(path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError(f"Expected the pinned MBPP+ v0.2.0 archive from {URL}")
    rows = [json.loads(line) for line in gzip.decompress(raw).splitlines()]
    by_id = {int(r["task_id"].removeprefix("Mbpp/")): r for r in rows}
    if len(rows) != 378 or len(by_id) != len(rows):
        raise ValueError("Unexpected MBPP+ tasks")
    return by_id


def simple(value):
    # No task-specific decoding. Exclude tuples, sets, maps, huge inputs and
    # non-literal arguments instead of guessing a Python type from JSON.
    if type(value) is list:
        return len(value) <= 64 and all(simple(v) for v in value)
    if type(value) in (int, float):
        return math.isfinite(value) and abs(value) <= 10000
    return type(value) in (bool, str)


def examples(problem):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse("\n".join(problem.case[3:]))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Name) and node.func.id == problem.entry]
    if not calls or any(node.keywords for node in calls):
        return []
    try:
        return [[ast.literal_eval(arg) for arg in node.args] for node in calls]
    except (TypeError, ValueError):
        return []


def build(problem, row):
    if row is None or problem.entry != row["entry_point"]:
        return None, "no matching entry"
    if problem.task_id in SPECIAL or problem.entry in {"check_str", "text_match_three", "text_starta_endb"}:
        return None, "special comparison"
    base = examples(problem)
    if not base or not simple(base) or not all(values in row["base_input"] for values in base):
        return None, "different or complex examples"
    # Give short inputs deterministic coverage, independent of answer quality.
    selected = []
    for values in row["plus_input"]:
        if (type(values) is list and len(values) == len(base[0]) and simple(values)
                and len(repr(values)) <= 320 and values not in row["base_input"]
                and values not in selected):
            selected.append(values)
            if len(selected) == 32:
                break
    if len(selected) < 8:
        return None, "too few extra inputs"
    script = f"""
from reference_impl import {problem.entry} as _reference_answer
from solution import {problem.entry} as _actual_answer
from copy import deepcopy as _fresh
from math import isclose as _close

def _matches(got, expected):
    if got == expected:
        return True
    if isinstance(expected, float) and type(got) in (int, float):
        return _close(got, expected, rel_tol=1e-7, abs_tol={row["atol"] or 1e-6!r})
    if type(got) == type(expected) and type(got) in (tuple, list):
        return len(got) == len(expected) and all(_matches(g, e) for g, e in zip(got, expected))
    return False

for _args in {selected!r}:
    _expected = _reference_answer(*_fresh(_args))
    assert _matches(_actual_answer(*_fresh(_args)), _expected)
"""
    return Probe(len(selected), script, problem.reference), None


def control(cli, problem, rows, grade):
    row = rows.get(problem.task_id)
    info = {"fixture": problem.case[0]}
    probe, reason = build(problem, row)
    if not probe:
        return None, dict(info, reason=reason)
    # Only the isolated verifier executes reference and candidate code.
    positive = probe.check(grade, cli, row["canonical_solution"])
    if positive.returncode:
        if "Failed checks.py" not in positive.stderr and "Test exceeded" not in positive.stderr:
            raise RuntimeError(f"Verifier unavailable for {info['fixture']}")
        return None, dict(info, reason="reference comparison failed")
    negative = probe.check(grade, cli, problem.case[2])
    if not negative.returncode or "Failed checks.py" not in negative.stderr:
        raise RuntimeError(f"Invalid negative control for {info['fixture']}")
    return probe, dict(info, negative=True, reference=True, **probe.record())


def selected(problems, archive, controls):
    """Use the same prevalidated subset for all clients, including chunked runs."""
    rows = read(archive)
    records = [json.loads(line) for line in controls.read_text().splitlines()]
    if len(records) != len(problems):
        raise ValueError("Preflight every MBPP test task before extended grading")
    result = {}
    for problem, record in zip(problems, records):
        key = problem.case[0]
        probe, reason = build(problem, rows.get(problem.task_id))
        if record.get("fixture") != key:
            raise ValueError(f"Expected control for {key}")
        if not probe:
            valid = record == dict(fixture=key, reason=reason)
        elif record.get("reason") == "reference comparison failed":
            valid = record == dict(fixture=key, reason="reference comparison failed")
        else:
            valid = record == dict(fixture=key, negative=True, reference=True, **probe.record())
            result[key] = probe
        if not valid:
            raise ValueError(f"Control does not match the current inputs for {key}")
    if not result:
        raise ValueError("No validated differential checks")
    return result


def main():
    from local_workers import grade
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cli", type=Path, default=CLI)
    p.add_argument("--dataset", type=Path, required=True)
    p.add_argument("--extra-inputs", type=Path, required=True)
    args = p.parse_args()
    cli = args.cli.resolve(strict=True)
    rows = read(args.extra_inputs)
    for problem in mbpp.load(args.dataset, "test"):
        _, info = control(cli, problem, rows, grade)
        print(json.dumps(info), flush=True)


if __name__ == "__main__":
    main()
