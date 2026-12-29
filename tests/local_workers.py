"""Compare tool-free generation and verified workflows against the same local engine."""
import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import threading
import time

import mbpp
import extra_inputs
from compare import CASES, CLI, call
from harness import MODEL, configure
from validation_cases import VALIDATION


class Engine(BaseHTTPRequestHandler):
    """Normalize sampling on loopback without forwarding client credentials."""
    def log_message(self, *_):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if self.path != "/v1/chat/completions" or not 0 < size <= 512000:
            return self.send_error(400)
        req = json.loads(self.rfile.read(size))
        if (req.get("model") != MODEL or req.get("tools") or not req.get("messages")
                or len(self.server.calls) >= 2):
            return self.send_error(400)
        body = dict(model=self.server.opts.model, messages=req["messages"],
                    stream=bool(req.get("stream")), temperature=0, seed=43, max_tokens=2048)
        self.server.calls.append(len(json.dumps(req["messages"], ensure_ascii=False).encode()))
        upstream = http.client.HTTPConnection("127.0.0.1", self.server.opts.port, timeout=90)
        try:
            upstream.request("POST", self.path, body=json.dumps(body).encode(),
                             headers={"Content-Type": "application/json"})
            res = upstream.getresponse()
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            self.end_headers()
            while chunk := res.read1(32768):
                self.wfile.write(chunk)
        finally:
            upstream.close()


def setup(root, args, label, port):
    if label == "aider":
        import aider_worker
        return aider_worker.setup(root, args.aider, port, MODEL)
    executable = {"pi": args.pi, "pi-bolt": args.pi_bolt, "dsh": args.dsh}
    runner = label.removeprefix("via-")
    binary = args.baseline if runner.startswith("baseline") else executable.get(runner, args.cli)
    cmd, env, work = configure(root, runner, binary, port)
    if label.startswith("via-"):
        # Pi and Pi-Bolt often both ship as "pi". Give each a distinct,
        # disposable executable name without touching the caller's PATH.
        tools = root / "bin"
        tools.mkdir()
        (tools / runner).symlink_to(executable[runner].absolute())
        env.update(PATH=str(tools) + os.pathsep + env["PATH"], TOTEMCLI_NO_UPDATE_CHECK="1")
        cmd = [args.cli, "--model", f"cli:{runner}:localbench/{MODEL}"]
    return cmd, env, work


def code_only(text):
    raw = text.strip()
    blocks = re.findall(r"(?mi)^\x60{3}(?:py|python)?[ \t]*\n([\s\S]*?)^\x60{3}[ \t]*$", raw)
    return (blocks[0] if len(blocks) == 1 else raw).rstrip() + "\n", len(blocks)


def grade(cli, source, tests, flags, reference=None):
    # The selected verifier runs every answer in a separate, clean directory.
    with tempfile.TemporaryDirectory() as grading:
        root = Path(grading)
        (root / "solution.py").write_text(source)
        (root / "checks.py").write_text(tests)
        if reference is not None:
            (root / "reference_impl.py").write_text(reference)
            flags = [*flags, "--with", "reference_impl.py"]
        return call([cli, "--check", *flags], root,
                    dict(PATH=os.environ["PATH"], HOME=grading, TOTEMCLI_NO_UPDATE_CHECK="1"))


def trial(case, arm, server, entry="solve", probe=None):
    args = server.opts
    name, goal, original, visible, hidden = case
    tests = f"from solution import {entry}\n" + visible + "\n"
    flags = ["--file", "solution.py", "--test", "checks.py"]
    broken = grade(args.cli, original, tests, flags)
    if not broken.returncode or "Failed checks.py" not in broken.stderr:
        raise RuntimeError(f"Expected a runnable, failing regression for {name}")
    verified = arm.endswith("-solve") or arm.startswith("via-")
    row = dict(case=name, harness=arm, verified_workflow=verified, passed=False, model=args.model)
    if probe:
        row.update(probe.record(), extended_passed=False)
    with tempfile.TemporaryDirectory() as folder:
        cmd, env, work = setup(Path(folder), args, arm, server.server_port)
        base = "Fix solution.py. " + goal
        if verified or arm == "aider":
            (work / "solution.py").write_text(original)
            (work / "checks.py").write_text(tests)
            if arm == "aider":
                row["edit_format"] = "whole"
                cmd += [base + " Keep the function signature. Use only the standard library. "
                        "Edit only solution.py. The visible checks in checks.py currently fail."]
            else:
                cmd += ["--solve", *flags, base]
        else:
            cmd += [base + "\nReturn only the corrected complete Python file. No prose or markdown. "
                    "Keep the function signature. Use only the standard library. "
                    "No tools.\nExisting solution.py:\n" + original + "\nVisible checks:\n" + tests]
        server.calls = []
        start = time.perf_counter()
        try:
            reply = call(cmd, work, env, limit=120)
            if reply.returncode or not 1 <= len(server.calls) <= (2 if verified or arm == "aider" else 1):
                row["error"] = ("no accepted repair" if verified and server.calls
                                else "client or request failed")
                return row
            if arm == "aider":
                file = work / "solution.py"
                check = work / "checks.py"
                if (any(f.is_symlink() or not f.is_file() or f.stat().st_size > 131072
                        for f in (file, check)) or check.read_text() != tests):
                    row["error"] = "invalid edit"
                    return row
                source = file.read_text()
            elif verified:
                if ((work / "solution.py").read_text() != original or
                        (work / "checks.py").read_text() != tests):
                    raise RuntimeError("Original input changed")
                applied = call(["git", "apply", "-"], work, env, reply.stdout, limit=30)
                if applied.returncode:
                    row["error"] = "patch failed"
                    return row
                source = (work / "solution.py").read_text()
            else:
                source, row["code_blocks"] = code_only(reply.stdout)
        except subprocess.TimeoutExpired:
            row["error"] = "timeout"
            return row
        finally:
            row.update(seconds=round(time.perf_counter() - start, 4), calls=len(server.calls),
                       prompt_bytes=sum(server.calls))
        if len(source.encode()) > 131072 or source == original:
            row["error"] = "invalid source"
            return row
        # No generated code runs in this Python process. Grading starts in a new
        # directory after the client exits. Only the implementation is copied.
        row["passed"] = grade(args.cli, source, tests + hidden + "\n", flags).returncode == 0
        if row["passed"] and probe:
            # Same answer, separate temporary copy. Neither the reference nor
            # the extra inputs were present during generation or timed work.
            row["extended_passed"] = probe.check(grade, args.cli, source).returncode == 0
        if not row["passed"]:
            visible_only = grade(args.cli, source, tests, flags)
            if visible_only.returncode == 0:
                row["error"] = "hidden checks"
            elif not re.search(r"(?m)^def " + re.escape(entry) + r"\s*\(", source):
                row["error"] = "missing entry function"
            elif "Failed checks.py" not in visible_only.stderr:
                row["error"] = "invalid or unsupported answer"
            else:
                row["error"] = "visible checks"
    return row


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cli", type=Path, default=CLI)
    p.add_argument("--baseline", type=Path, help="Additional TotemCLI for the baseline arms")
    for flag in ("pi", "pi-bolt", "dsh", "aider"):
        p.add_argument("--" + flag, type=Path)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--model", required=True)
    arms = ["totem", "pi", "pi-bolt", "dsh", "totem-solve", "via-pi", "via-pi-bolt"]
    p.add_argument("--arms", nargs="+", choices=arms + ["baseline", "baseline-solve", "aider"], default=arms)
    p.add_argument("--suite", choices=["original", "validation", "both", "mbpp"], default="original")
    p.add_argument("--case")
    p.add_argument("--dataset", type=Path, help="Pinned sanitized MBPP JSON for --suite mbpp")
    p.add_argument("--extra-inputs", type=Path, nargs=2, metavar=("ARCHIVE", "CONTROLS"),
                   help="Also grade eligible test answers using tests/extra_inputs.py preflight results")
    p.add_argument("--split", choices=mbpp.SPLITS, default="test")
    p.add_argument("--start", type=int, default=1, help="First 1-based problem to run")
    p.add_argument("--stop", type=int, help="Last 1-based problem to run, inclusive")
    args = p.parse_args()
    if args.extra_inputs and (args.suite != "mbpp" or args.split != "test"):
        p.error("Use --extra-inputs with --suite mbpp --split test")
    entries = {}
    if args.suite == "mbpp":
        if not args.dataset:
            p.error("Use --dataset PATH after validating the dataset with tests/mbpp.py")
        problems = mbpp.load(args.dataset, args.split)
        cases = [problem.case for problem in problems]
        entries = {problem.case[0]: problem.entry for problem in problems}
    else:
        if args.dataset or args.split != "test":
            p.error("Use MBPP options with --suite mbpp")
        cases = {"original": CASES, "validation": VALIDATION, "both": CASES + VALIDATION}[args.suite]
    if args.stop is None:
        args.stop = len(cases)
    if not 1 <= args.start <= args.stop <= len(cases):
        p.error("Invalid problem range")
    if args.case and not any(c[0] == args.case for c in cases[args.start-1:args.stop]):
        p.error("Choose a case from the selected suite")
    args.cli = args.cli.resolve(strict=True)
    if any(a.startswith("baseline") for a in args.arms):
        if args.baseline is None or not args.baseline.is_file():
            p.error("Specify --baseline for the baseline workflows")
        args.baseline = args.baseline.resolve()
        if args.baseline == args.cli:
            p.error("Choose distinct binaries")
    if not 0 < args.port < 65536 or not args.model or len(set(args.arms)) != len(args.arms):
        p.error("Provide a loopback port, local model ID and distinct arms")
    for arm in args.arms:
        client = arm.removeprefix("via-")
        if client in ("pi", "pi-bolt", "dsh", "aider"):
            exe = getattr(args, client.replace("-", "_"))
            if not exe or not exe.is_file():
                p.error(f"Missing --{client} path")
    probes = extra_inputs.selected(problems, *args.extra_inputs) if args.extra_inputs else {}
    rows = {a: [] for a in args.arms}
    with ThreadingHTTPServer(("127.0.0.1", 0), Engine) as server:
        server.opts = args
        server.calls = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            for i, case in enumerate(cases):
                if not args.start <= i + 1 <= args.stop or args.case and case[0] != args.case:
                    continue
                n = i % len(args.arms)
                for arm in args.arms[n:] + args.arms[:n]:
                    row = trial(case, arm, server, entries.get(case[0], "solve"), probes.get(case[0]))
                    row["index"] = i + 1
                    row["suite"] = ("mbpp-" + args.split if args.suite == "mbpp" else
                                    "validation" if case in VALIDATION else "original")
                    rows[arm].append(row)
                    print(json.dumps(row), flush=True)
        finally:
            server.shutdown()
    for key, group in rows.items():
        print(json.dumps(dict(summary=key, passed=sum(row["passed"] for row in group),
                              total=len(group), calls=sum(row["calls"] for row in group),
                              median_seconds=round(statistics.median(row["seconds"] for row in group), 4))))


if __name__ == "__main__":
    main()
