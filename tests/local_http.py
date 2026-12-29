"""Opt-in smoke tests against one local model serving all three API formats."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=Path("target/release/totemcli"))
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not args.model.strip():
        parser.error("Supply a loopback port and a local model ID")
    cli = args.cli.resolve(strict=True)
    success = True
    for protocol in ["chat-completions", "responses", "messages"]:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            env = dict(PATH=os.environ["PATH"], HOME=folder, NO_COLOR="1",
                       TOTEMCLI_BASE_URL=f"http://127.0.0.1:{args.port}/v1",
                       TOTEMCLI_NO_UPDATE_CHECK="1", TOTEMCLI_PERMISSIONS="ask")
            source = "def solve(a, b):\n    return a - b\n"
            (root / "solution.py").write_text(source)
            (root / "checks.py").write_text("from solution import solve\nassert solve(3,2)==5\n")
            model = protocol + ":" + args.model
            for mode, flags in [
                ("stream", ["Answer with just the word READY."]),
                ("repair", ["--solve", "--file", "solution.py", "--test", "checks.py",
                            "Fix solve(a, b) to return the sum of a and b."]),
            ]:
                start = time.perf_counter()
                proc = subprocess.run([cli, "--model", model, *flags], cwd=root, env=env,
                                      text=True, capture_output=True, timeout=90)
                seconds = time.perf_counter() - start
                ok = proc.returncode == 0 and (root / "solution.py").read_text() == source
                if mode == "stream":
                    ok = ok and proc.stdout.strip() == "READY"
                elif ok:
                    subprocess.run(["git", "apply", "-"], input=proc.stdout, cwd=root, env=env,
                                   text=True, check=True, timeout=30)
                    (root / "hidden.py").write_text(
                        "from solution import solve\nassert solve(-7,2)==-5\n"
                        "assert solve(3.5,-1.5)==2\nassert solve(0, 2)==2\n")
                    grade = subprocess.run([cli, "--check", "--file", "solution.py",
                                            "--test", "hidden.py"], cwd=root, env=env,
                                           capture_output=True, timeout=60)
                    ok = grade.returncode == 0
                success &= ok
                print(json.dumps(dict(protocol=protocol, task=mode, model=args.model, passed=ok,
                                      exit=proc.returncode, seconds=round(seconds, 4),
                                      attempts=proc.stderr.count(" · attempt "))), flush=True)
    raise SystemExit(0 if success else 1)


if __name__ == "__main__":
    main()
