"""Audit complete repair runs. Compare outcomes on matching cases and rounds."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
from statistics import median


def read_runs(paths):
    for path in paths:
        with path.open() as src:
            for n, line in enumerate(src, 1):
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError(f"{path.name}:{n} is not a result")
                if "case" in row:
                    yield row
                elif "fixture" in row:
                    if (row.get("negative") not in (True, "failed") or
                            row.get("reference") not in (True, "passed")):
                        raise ValueError(f"Failed control {row['fixture']}")
                elif "summary" not in row:
                    raise ValueError(f"Unrecognized row at {path.name}:{n}")


def index(rows, expected, arms=None):
    """Reject dropped cases, duplicate results and mismatched chunk inputs."""
    groups = {}
    for row in rows:
        arm = row["harness"]
        key = (row.get("suite", ""), row["case"], row.get("round", 1))
        group = groups.setdefault(arm, {})
        if key in group:
            raise ValueError(f"Duplicate case {key} for {arm}")
        if (type(row["passed"]) is not bool or type(row["seconds"]) not in (int, float)
                or not math.isfinite(row["seconds"]) or row["seconds"] < 0):
            raise ValueError(f"Invalid result for {arm} {key}")
        group[key] = row
    if arms and set(groups) != set(arms):
        raise ValueError(f"Expected {sorted(arms)}, got {sorted(groups)}")
    if not groups or expected < 1:
        raise ValueError("Specify a nonempty run")
    first = next(iter(groups.values()))
    for arm, group in groups.items():
        if len(group) != expected or group.keys() != first.keys():
            raise ValueError(f"Expected {expected} matching cases per arm, check {arm}")
        if len({v.get("model") for v in group.values()}) != 1:
            raise ValueError(f"Mixed models for {arm}")
        if len({v.get("context") for v in group.values()}) != 1:
            raise ValueError(f"Mixed context settings for {arm}")
        if any(first[key].get("index") != row.get("index") for key, row in group.items()):
            raise ValueError(f"Case indices do not match for {arm}")
        for key, row in group.items():
            if any(k in row or k in first[key] for k in ("extra_inputs", "extra_sha256", "extended_passed")):
                count = row.get("extra_inputs")
                tag = row.get("extra_sha256")
                extra = row.get("extended_passed")
                if (type(count) is not int or count < 1 or not isinstance(tag, str)
                        or not re.fullmatch(r"[a-f0-9]{64}", tag)
                        or type(extra) is not bool or (extra and not row["passed"])
                        or count != first[key].get("extra_inputs") or tag != first[key].get("extra_sha256")):
                    raise ValueError(f"Bad or mismatched extra checks for {arm} {key}")
        for field in ("calls", "attempts", "prompt_bytes"):
            if any(field in row for row in group.values()):
                if any(type(row.get(field)) is not int or row[field] < 0 for row in group.values()):
                    raise ValueError(f"Inconsistent {field} for {arm}")
    return groups


def mid(numbers):
    return round(median(numbers), 4) if numbers else None


def summary(group):
    rows = list(group.values())
    passed = [r["seconds"] for r in rows if r["passed"]]
    result = dict(total=len(rows), passed=len(passed),
                  median_seconds=mid([r["seconds"] for r in rows]),
                  median_pass_seconds=mid(passed),
                  failures=Counter(r.get("error", "other") for r in rows if not r["passed"]))
    if rows[0].get("model"):
        result["model"] = rows[0]["model"]
    extended = [row for row in rows if "extended_passed" in row]
    if extended:
        result["extended"] = dict(total=len(extended), inputs=sum(r["extra_inputs"] for r in extended),
                                  passed_base=sum(r["passed"] for r in extended),
                                  passed_both=sum(r["extended_passed"] for r in extended))
    for field in ("calls", "attempts", "prompt_bytes"):
        if field in rows[0]:
            result[field] = sum(r[field] for r in rows)
    return result


def pair(candidate, control):
    """Only time pairs where both answers passed the independent grader."""
    a = {key for key, row in candidate.items() if row["passed"]}
    b = {key for key, row in control.items() if row["passed"]}
    shared = a & b
    times = [(candidate[k]["seconds"], control[k]["seconds"]) for k in shared]
    return dict(both_pass=len(shared), candidate_only=len(a - b), control_only=len(b - a),
                both_fail=len(candidate) - len(a | b),
                candidate_median_seconds=mid([x for x, _ in times]),
                control_median_seconds=mid([y for _, y in times]),
                median_paired_seconds_saved=mid([y - x for x, y in times]),
                candidate_faster=sum(x < y for x, y in times),
                time_ties=sum(x == y for x, y in times))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("paths", type=Path, nargs="+", help="JSONL from the same experiment")
    p.add_argument("--expected", required=True, type=int, help="Case-round pairs per workflow")
    p.add_argument("--arms", nargs="+", help="Require exactly these arms")
    p.add_argument("--pair", nargs=2, action="append", default=[], metavar=("CANDIDATE", "CONTROL"))
    args = p.parse_args()
    try:
        groups = index(read_runs(args.paths), args.expected, args.arms)
        data = {"workflows": {name: summary(group) for name, group in groups.items()},
                "pairs": [dict(candidate=a, control=b, **pair(groups[a], groups[b]))
                          for a, b in args.pair]}
    except (KeyError, TypeError, ValueError, OSError) as err:
        p.error(str(err))
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
