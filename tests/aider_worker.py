"""One disposable Aider edit using only a loopback completion endpoint."""
import os
from pathlib import Path
import sys


def setup(root, binary, port, model):
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists():
        raise ValueError("The optional Aider editor benchmark requires macOS sandbox-exec")
    home = (root / "editor").resolve()
    work = home / "work"
    work.mkdir(parents=True)
    cache = os.environ.get("TIKTOKEN_CACHE_DIR")
    if not cache or not Path(cache).is_absolute() or not Path(cache).is_dir():
        raise ValueError("Set TIKTOKEN_CACHE_DIR to an existing, preloaded tokenizer directory")
    env = dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=str(home), TERM="dumb",
               LANG="en_US.UTF-8", OPENAI_API_BASE=f"http://127.0.0.1:{port}/v1",
               OPENAI_API_KEY="fixture", TIKTOKEN_CACHE_DIR=cache, OPENBLAS_NUM_THREADS="1",
               PYTHONDONTWRITEBYTECODE="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
               AIDER_ANALYTICS="false", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    # Only the temporary home is writable. The model relay is on one local port.
    # Aider does not run generated code. All grading happens in a fresh copy.
    policy = f"""(version 1)
(allow default)
(deny network*)
(allow network-outbound (remote tcp "localhost:{port}"))
(deny file-write*)
(allow file-write* (subpath (param "WORK")) (literal "/dev/null"))
"""
    cmd = ["/usr/bin/sandbox-exec", "-D", "WORK=" + str(home), "-p", policy, str(binary.absolute()),
           "--model", "openai/" + model, "--edit-format", "whole", "--map-tokens", "0",
           "--no-git", "--no-auto-commits", "--no-auto-lint", "--no-auto-test", "--no-stream",
           "--no-suggest-shell-commands", "--no-analytics", "--no-check-update", "--no-pretty",
           "--no-show-release-notes",
           "--no-fancy-input", "--no-detect-urls", "--no-show-model-warnings",
           "--read", "checks.py", "solution.py", "--message"]
    return cmd, env, work
