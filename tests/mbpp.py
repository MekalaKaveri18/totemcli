"""Prepare an adapted one-example repair task for every sanitized MBPP test problem.

Based on Austin et al., 2021, Program Synthesis with Large Language Models.
See https://github.com/google-research/google-research/tree/master/mbpp.
No upstream code is executed in this interpreter. A local TotemCLI verifier
checks the broken stub and reference independently of live worker runs.
"""
import argparse
import ast
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import warnings
from urllib.request import urlopen

from compare import CLI

REV = "f46ca8374b4cddef97ca4208ad986049d74d296a"
URL = f"https://raw.githubusercontent.com/google-research/google-research/{REV}/mbpp/sanitized-mbpp.json"
SHA256 = "ca95deaa9a01ef0a6f439f88bcf0dd3db3563d22f22aad6cae04ebb9a8d8c8e9"
SPLITS = {"test": (11, 510, 257), "validation": (511, 600, 43)}


@dataclass(frozen=True)
class Problem:
    task_id: int
    entry: str
    case: tuple
    reference: str


def load(dataset, split, fetch=False):
    if fetch and not dataset.exists():
        with urlopen(URL, timeout=30) as response:
            data = response.read(512000)
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise ValueError("Unexpected dataset bytes")
        with dataset.open("xb") as f:
            f.write(data)
    data = dataset.read_bytes()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Expected the pinned sanitized MBPP data")
    low, high, count = SPLITS[split]
    problems = []
    for row in json.loads(data):
        number = row["task_id"]
        if not low <= number <= high:
            continue
        first, *rest = row["test_list"]
        # Extract the public function declaration only. No implementation,
        # helper names, held-out tests or reference imports go to a worker.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            module = ast.parse(row["code"])
            example = ast.parse(first)
            calls = {expr.func.id for expr in ast.walk(example)
                     if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)}
        methods = [node for node in module.body if isinstance(node, ast.FunctionDef) and node.name in calls]
        if len(methods) != 1 or not rest:
            raise ValueError(f"Cannot identify one public entry point for task {number}")
        fn = methods[0]
        if fn.decorator_list or fn.args.defaults or fn.args.kwonlyargs or fn.args.vararg or fn.args.kwarg:
            raise ValueError(f"Unexpected function signature in task {number}")
        body = f"def {fn.name}({ast.unparse(fn.args)}):\n    raise NotImplementedError\n"
        imports = list(row["test_imports"])
        # Some MBPP checks rely on an import that originally came from
        # running the solution in the same namespace (validation task 596).
        # Derive this solely from the visible check, keeping grading isolated.
        if any(isinstance(node, ast.Name) and node.id == "sys" for node in ast.walk(example)):
            imports.append("import sys")
        public = "\n".join([*imports, first])
        case = ("mbpp-" + str(number), row["prompt"], body, public, "\n".join(rest))
        problems.append(Problem(number, fn.name, case, row["code"]))
    if len(problems) != count or len({p.task_id for p in problems}) != count:
        raise ValueError("Unexpected problem count")
    return sorted(problems, key=lambda problem: problem.task_id)


def validate(cli, problem):
    from local_workers import grade
    flags = ["--file", "solution.py", "--test", "checks.py"]
    _, _, stub, visible, hidden = problem.case
    checks = f"from solution import {problem.entry}\n{visible}\n"
    bad = grade(cli, stub, checks, flags)
    good = grade(cli, problem.reference, checks + hidden + "\n", flags)
    return {"fixture": problem.case[0], "negative": bool(bad.returncode and "Failed checks.py" in bad.stderr),
            "reference": good.returncode == 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=CLI)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--split", choices=SPLITS, default="test")
    parser.add_argument("--fetch", action="store_true", help="Download the pinned public data if absent.")
    opts = parser.parse_args()
    cli = opts.cli.resolve(strict=True)
    failures = []
    for problem in load(opts.dataset, opts.split, opts.fetch):
        row = validate(cli, problem)
        print(json.dumps(row), flush=True)
        if not (row["negative"] and row["reference"]):
            failures.append(row["fixture"])
    if failures:
        raise SystemExit("Invalid controls for " + ", ".join(failures))


if __name__ == "__main__":
    main()
