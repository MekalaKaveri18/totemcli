"""Round-trip real Git diffs through offline preview and grade the returned patch."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from polyglot import CLI, CASES, Case, public_history, stage


def replay(cli, case):
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        root = home / "project"
        root.mkdir()
        env = dict(PATH=os.environ["PATH"], HOME=folder, GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL="/dev/null", TOTEMCLI_NO_UPDATE_CHECK="1")
        if case.test.endswith(".rs"):
            # Resolve the configured compiler before isolating HOME from rustup.
            sysroot = subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
            env["PATH"] = str(Path(sysroot) / "bin") + os.pathsep + env["PATH"]

        def run(*cmd, data=None):
            return subprocess.run(cmd, cwd=root, env=env, input=data, capture_output=True,
                                  timeout=90, check=True).stdout

        stage(root, case, case.files)
        guard = "guard_" + case.test
        (root / guard).write_text(case.visible + case.hidden)
        run("git", "init", "-q")
        run("git", "add", "--", *case.files)
        stage(root, case, case.reference)
        diff = run("git", "diff", "--no-ext-diff", "--no-color", "--", *case.files)
        stage(root, case, case.files)
        before = {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}
        flags = [*case.flags(), "--guard", guard]
        result = json.loads(run(cli, "--json", "--preview", *flags, data=diff))
        assert result["verified"] and result["ok"] and not result["applied"]
        assert {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()} == before
        patch = result["diff"].encode()
        run("git", "apply", "--check", "-", data=patch)
        run("git", "apply", "-", data=patch)
        assert all((root / name).read_bytes() == code.encode() for name, code in case.reference.items())
        assert json.loads(run(cli, "--json", "--check", *flags))["verified"]
        return dict(case=case.name, files=len(case.reference), inputHunks=diff.count(b"\n@@ -"),
                    matchesReference=True, verified=True, originalUnchangedBeforeApply=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=CLI)
    parser.add_argument("--public-source", type=Path, help="Previously fetched public fixture directory")
    opts = parser.parse_args()
    cases = list(CASES)
    if opts.public_source:
        cases += public_history.load(Case, opts.public_source)
    for case in cases:
        print(json.dumps(replay(opts.cli.resolve(strict=True), case)), flush=True)


if __name__ == "__main__":
    main()
