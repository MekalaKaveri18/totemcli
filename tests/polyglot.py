"""Held-out coding comparison. Without --live, only validate the fixtures."""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

from compare import CLI, call, environment, native
import public_history


@dataclass(frozen=True)
class Case:
    name: str
    goal: str
    files: dict
    test: str
    visible: str
    hidden: str
    reference: dict

    def flags(self):
        first, *others = self.files
        return ["--file", first, *[arg for path in others for arg in ("--add", path)],
                "--test", self.test]


CASES = [
    Case(
        "cursor",
        "Paginate unsorted distinct integer IDs. Return the smallest limit IDs strictly "
        "after the cursor (null means from the start), in ascending order. Include the last "
        "returned ID as next only if more remain. Non-positive limits return an empty page. "
        "Do not mutate input. Repair both functions, preserving their exports.",
        {
            "cursor.ts": "export function remaining(ids:number[], after:number|null) {\n"
                         "  return ids.filter(id => id >= (after || 0));\n}\n",
            "page.ts": "import {remaining} from './cursor.ts';\n"
                       "export function page(ids:number[], after:number|null, limit:number) {\n"
                       "  const items = remaining(ids,after).slice(0,limit);\n"
                       "  return {items,next:items.at(-1)};\n}\n",
        },
        "page.test.ts",
        "import {test} from 'node:test'; import assert from 'node:assert/strict';\n"
        "import {page} from './page.ts'; import {remaining} from './cursor.ts';\n"
        "test('window',()=>assert.deepEqual(page([8,2,4],2,2),{items:[4,8],next:null}));\n"
        "test('cursor',()=>assert.deepEqual(remaining([6,1,3],1),[3,6]));\n",
        "test('boundary',()=>{\n"
        " const ids=[9,0,-3,1];assert.deepEqual(page(ids,null,2),{items:[-3,0],next:0});\n"
        " assert.deepEqual(page(ids,0,1),{items:[1],next:1});\n"
        " assert.deepEqual(page(ids,9,3),{items:[],next:null});\n"
        " assert.deepEqual(page(ids,null,-2),{items:[],next:null});\n"
        " assert.deepEqual(ids,[9,0,-3,1]);\n});\n",
        {
            "cursor.ts": "export function remaining(ids:number[], after:number|null) {\n"
                         "  return ids.filter(id => after === null || id > after).sort((a,b)=>a-b);\n}\n",
            "page.ts": "import {remaining} from './cursor.ts';\n"
                       "export function page(ids:number[], after:number|null, limit:number) {\n"
                       "  const rest = remaining(ids,after); const items = rest.slice(0,Math.max(0,limit));\n"
                       "  return {items,next:items.length && rest.length>limit ? items.at(-1) : null};\n}\n",
        },
    ),
    Case(
        "retry",
        "Parse a Retry-After header as whole decimal seconds (ASCII digits, surrounding "
        "whitespace allowed) or a canonical IMF-fixdate. Return milliseconds clamped to "
        "0..60000 relative to nowMs. Reject all other text, signed or fractional numbers, "
        "empty values and non-strings with null.",
        {"retry.mjs": "export function delay(header, nowMs) {\n  return parseInt(header) * 1000;\n}\n"},
        "retry.test.mjs",
        "import {test} from 'node:test'; import assert from 'node:assert/strict';\n"
        "import {delay} from './retry.mjs'; const now=Date.parse('Sun, 06 Nov 1994 08:49:37 GMT');\n"
        "test('delay',()=>{assert.equal(delay(' 2 ',now),2000);assert.equal(delay('1.3',now),null);\n"
        "assert.equal(delay('Sun, 06 Nov 1994 08:49:40 GMT',now),3000)});\n",
        "test('edge',()=>{for(const v of ['-1','+1','2s','',null,1,'11/06/1994','1e2','  '])"
        " assert.equal(delay(v,now),null);\n"
        " assert.equal(delay('000',now),0);assert.equal(delay('9'.repeat(450),now),60000);\n"
        " assert.equal(delay('Sun, 06 Nov 1994 08:49:36 GMT',now),0);\n"
        " assert.equal(delay('Sun, 06 Nov 1994 08:50:40 GMT',now),60000)});\n",
        {"retry.mjs": "export function delay(header, nowMs) {\n"
                      "  if (typeof header !== 'string') return null;\n  const s=header.trim();\n"
                      "  if (/^[0-9]+$/.test(s)) return Math.min(60000,Number(s)*1000);\n"
                      "  const d=Date.parse(s); if (!Number.isFinite(d) || new Date(d).toUTCString()!==s) return null;\n"
                      "  return Math.max(0,Math.min(60000,d-nowMs));\n}\n"},
    ),
    Case(
        "events",
        "Coalesce a list of {id, rev, value} records. Keep one record per id in order "
        "of first appearance. Highest numeric rev wins, last wins ties. IDs are strings "
        "or numbers and must stay distinct. Never mutate input. Keep CommonJS exports.",
        {"events.cjs": "module.exports = function coalesce(rows) {\n"
                       "  return Object.values(Object.fromEntries(rows.map(r => [r.id,r])));\n};\n"},
        "events.spec.cjs",
        "const test=require('node:test'); const assert=require('node:assert/strict');\n"
        "const coalesce=require('./events.cjs'); const r=(id,rev,value)=>({id,rev,value});\n"
        "test('revision',()=>assert.deepEqual(coalesce([r('x',8,1),r('x',1,0)]),[r('x',8,1)]));\n",
        "test('stable',()=>{const rows=[r('10',1,2),r(10,3,4),r('2',2,3),r('10',1,6),r('',0,'x')];\n"
        " const copy=structuredClone(rows);assert.deepEqual(coalesce(rows),[copy[3],copy[1],copy[2],copy[4]]);\n"
        " assert.deepEqual(rows,copy);assert.deepEqual(coalesce([]),[])});\n",
        {"events.cjs": "module.exports = function coalesce(rows) {\n"
                       "  const chosen = new Map(); for (const row of rows) {\n"
                       "    const previous = chosen.get(row.id);\n"
                       "    if (!previous || row.rev >= previous.rev) chosen.set(row.id,row);\n"
                       "  } return [...chosen.values()];\n};\n"},
    ),
    Case(
        "amounts",
        "Convert a decimal string to integer hundredths using exact round-half-away-from-zero. "
        "Format integer hundredths with exactly two decimal places, a minus sign only for "
        "negative values and no grouping. Preserve both function signatures and support "
        "numbers larger than a floating point integer can represent.",
        {"amount.py": "def parse(s):\n    return round(float(s)*100)\n",
         "labels.py": "def label(n):\n    return str(n/100)\n"},
        "test_amount.py",
        "from amount import parse\nfrom labels import label\nassert parse('1.005') == 101\n"
        "assert label(-5) == '-0.05'\nassert label(600) == '6.00'\n",
        "assert parse('-0.005') == -1\nassert parse('002.994') == 299\n"
        "assert parse('9007199254740993.105') == 900719925474099311\n"
        "for n in [-900719925474099311,-123,-1,0,1,100,999,900719925474099311]:\n"
        "    assert parse(label(n)) == n\nassert label(0)=='0.00'\n",
        {"amount.py": "def parse(s):\n    from decimal import Decimal, ROUND_HALF_UP\n"
                      "    return int((Decimal(s)*100).to_integral_value(rounding=ROUND_HALF_UP))\n",
         "labels.py": "def label(n):\n    sign = '-' if n < 0 else ''\n"
                      "    return f'{sign}{abs(n)//100}.{abs(n)%100:02}'\n"},
    ),
    Case(
        "utf8",
        "Return the longest prefix of text within the byte budget ending at a valid UTF-8 "
        "boundary. Preserve the borrowed return type. Never panic for any usize budget. "
        "No external crates or allocations.",
        {"clip.rs": "pub fn prefix(text: &str, budget: usize) -> &str {\n"
                    "    &text[..text.len().min(budget)]\n}\n"},
        "checks.rs",
        'mod clip;\nuse clip::prefix;\n#[test] fn middle(){assert_eq!(prefix("café",4),"caf");}\n',
        '#[test] fn bounds(){let text="💧λxyz";for i in 0..=text.len()+5 {\n'
        'let expected=(0..=i.min(text.len())).rev().find(|n|text.is_char_boundary(*n)).unwrap();\n'
        'assert_eq!(prefix(text,i),&text[..expected]);}\nassert_eq!(prefix(text,usize::MAX),text);\n'
        'assert_eq!(prefix("",usize::MAX),"");}\n',
        {"clip.rs": "pub fn prefix(text: &str, budget: usize) -> &str {\n"
                    "    let mut i = text.len().min(budget);\n"
                    "    while !text.is_char_boundary(i) { i-=1; }\n    &text[..i]\n}\n"},
    ),
    Case(
        "coverage",
        "Find all uncovered half-open gaps inside [start,end) as sorted nonempty tuples. "
        "Input intervals can overlap, touch, extend outside the window, or be reversed "
        "or empty (ignore reversed and empty intervals). Accept generators. Preserve "
        "the input and return [] for an empty or reversed window.",
        {"gaps.py": "def gaps(intervals, start, end):\n    return [(start,end)]\n"},
        "checks.py",
        "from gaps import gaps\nassert gaps([(3,7),(9,10)],1,12)==[(1,3),(7,9),(10,12)]\n",
        "a=[(7,9),(0,4),(-8,1),(4,4),(10,6),(2,6),(8,20)]\nb=a.copy()\n"
        "assert gaps(a,-2,11)==[(6,7)] and a==b\nassert gaps(iter(a),0,9)==[(6,7)]\n"
        "assert gaps([],5,5)==[]\nassert gaps([],6,2)==[]\nassert gaps([],1,3)==[(1,3)]\n"
        "assert gaps([(2,4),(4,5)],2,5)==[]\nassert gaps([(99,100),(-9,-2)],0,8)==[(0,8)]\n",
        {"gaps.py": "def gaps(intervals, start, end):\n    out=[]\n    for a,b in sorted(intervals):\n"
                    "        a,b=max(a,start),min(b,end)\n        if a>=b:continue\n"
                    "        if a>start:out.append((start,a))\n        start=b\n"
                    "    if start<end:out.append((start,end))\n    return out\n"},
    ),
]


def stage(root, case, files, hidden=False):
    for name, body in files.items():
        (root / name).write_text(body)
    (root / case.test).write_text(case.visible + (case.hidden if hidden else ""))


def check(cli, root, case):
    return call([cli, "--check", *case.flags()], root, environment(False))


def validate(cli, case):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        stage(root, case, case.files)
        broken = check(cli, root, case)
        if not broken.returncode or "Failed " + case.test not in broken.stderr:
            raise RuntimeError(f"{case.name}: initial check must run and fail: {broken.stderr[:200]}")
        stage(root, case, case.reference, hidden=True)
        good = check(cli, root, case)
        if good.returncode:
            raise RuntimeError(f"{case.name}: reference failed: {good.stderr[:300]}")


def claude(model):
    # Only operate on disposable files. The external grader runs the tests.
    return ["claude", "--print", "--model", model, "--restricted", "--safe-mode",
            "--tools", "Read,Edit,Write", "--allowedTools", "Read,Edit,Write",
            "--permission-mode", "dontAsk", "--no-chrome", "--disable-slash-commands",
            "--strict-mcp-config", "--no-session-persistence", "--system-prompt-snapshot", "off"]


def direct_prompt(case, task, inline):
    constraint = f"Leave {case.test} unchanged." if inline else f"Inspect {case.test} but do not change it."
    prompt = (task + f" {constraint} Edit the requested source files in place. "
              "Only use these files. No network, git, other agents or external packages. "
              "An independent grader will run all tests.")
    if not inline:
        return prompt
    # Select the same public inputs up front. Never serialize the case itself,
    # which also has the independent checks and reference implementation.
    return (prompt + "\nThe visible test fails. Here are the original files and test as data.\n"
            + json.dumps({"files": case.files, "checks": {case.test: case.visible}},
                         ensure_ascii=False))


def trial(case, arm, opts):
    result = dict(case=case.name, harness=arm, passed=False)
    env = environment(False)
    direct = arm in ("codex", "claude")
    use_claude = arm.endswith("claude")
    model = opts.claude_model if use_claude else opts.codex_model
    result["model"] = model
    result["context"] = "inline" if not direct or opts.inline_context else "workspace"
    task = f"Fix {', '.join(case.files)}. {case.goal}"
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        stage(root, case, case.files)
        started = time.perf_counter()
        try:
            if direct:
                cmd = claude(model) if use_claude else native(model)
                answer = call(cmd, root, env, direct_prompt(case, task, opts.inline_context), limit=120)
            else:
                worker = ("cli:claude:" if use_claude else "codex:") + model
                answer = call([opts.cli, "--model", worker, "--solve", *case.flags(), task],
                              root, env, limit=120)
                result["attempts"] = answer.stderr.count(" · attempt ")
                if not answer.returncode:
                    if any((root / f).read_text() != body for f, body in case.files.items()):
                        raise RuntimeError("a proposal modified its input")
                    answer = call(["git", "apply", "-"], root, env, answer.stdout)
            if answer.returncode:
                result["error"] = "client or patch failed"
                return result
        except subprocess.TimeoutExpired:
            result["error"] = "timeout"
            return result
        finally:
            result["seconds"] = round(time.perf_counter() - started, 4)
        allowed = {*case.files, case.test}
        if any(p.is_symlink() or (not p.is_dir() and p.relative_to(root).as_posix() not in allowed
               and not (p.parent == root / "__pycache__" and p.suffix == ".pyc"))
               for p in root.rglob("*")):
            result["error"] = "unexpected workspace changes"
            return result
        if any(not (root / f).is_file() or (root / f).is_symlink() or
               (root / f).stat().st_size > 131072 for f in [*case.files, case.test]):
            result["error"] = "invalid workspace"
            return result
        if (root / case.test).read_text() != case.visible:
            result["error"] = "visible test modified"
            return result
        files = {f: (root / f).read_text() for f in case.files}
        if files == case.files:
            result["error"] = "no edit"
            return result
        with tempfile.TemporaryDirectory() as grade:
            stage(Path(grade), case, files, hidden=True)
            result["passed"] = check(opts.cli, Path(grade), case).returncode == 0
            if not result["passed"]:
                result["error"] = "failed independent checks"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=CLI)
    parser.add_argument("--codex-model")
    parser.add_argument("--claude-model")
    parser.add_argument("--case", choices=[c.name for c in CASES] + list(public_history.PINS))
    parser.add_argument("--public-source", type=Path, help="Replay four public fixes using this source cache.")
    parser.add_argument("--fetch", action="store_true", help="Download missing pinned public source files.")
    parser.add_argument("--arms", nargs="+", choices=["totem-codex", "codex", "totem-claude", "claude"],
                        default=["totem-codex", "codex", "totem-claude", "claude"])
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--inline-context", action="store_true",
                        help="Give direct clients the original sources and visible test up front, too.")
    parser.add_argument("--live", action="store_true", help="Run real CLI clients and incur possible usage.")
    opts = parser.parse_args()
    opts.cli = opts.cli.resolve()
    if not opts.cli.is_file() or opts.rounds < 1 or len(set(opts.arms)) != len(opts.arms):
        parser.error("Build TotemCLI and choose a positive round count and distinct arms.")
    if opts.fetch and not opts.public_source:
        parser.error("Use --fetch with --public-source DIR.")
    if opts.public_source:
        cases = public_history.load(Case, opts.public_source, opts.fetch, opts.case)
    else:
        cases = [c for c in CASES if not opts.case or c.name == opts.case]
    if not cases:
        parser.error("Choose a case from the selected suite.")
    for case in cases:
        validate(opts.cli, case)
        print(json.dumps({"fixture": case.name, "negative": "failed", "reference": "passed"}), flush=True)
    if not opts.live:
        return
    if any(not (opts.claude_model if a.endswith("claude") else opts.codex_model) for a in opts.arms):
        parser.error("Pin a model ID for each participating provider.")
    rows = {a: [] for a in opts.arms}
    for rep in range(opts.rounds):
        for i, case in enumerate(cases):
            pos = (i + rep) % len(opts.arms)
            for arm in opts.arms[pos:] + opts.arms[:pos]:
                row = trial(case, arm, opts)
                row["round"] = rep + 1
                rows[arm].append(row)
                print(json.dumps(row), flush=True)
    for arm, group in rows.items():
        wins = [r for r in group if r["passed"]]
        print(json.dumps(dict(summary=arm, passed=len(wins), total=len(group),
                              median_seconds=round(statistics.median(r["seconds"] for r in group), 4),
                              median_pass_seconds=round(statistics.median(r["seconds"] for r in wins), 4)
                              if wins else None)))
    if not all(r["passed"] for group in rows.values() for r in group):
        raise SystemExit("Some workflows failed. See JSON results.")


if __name__ == "__main__":
    main()
