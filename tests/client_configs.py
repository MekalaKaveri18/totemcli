"""Check generated config shapes and launch each entry outside its workspace.

Python 3.11+ for TOML. Does not install, edit or start an editor.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

from compare import CLI, ROOT


KEYS = {"codex": "mcp_servers", "claude": "mcpServers", "gemini": "mcpServers", "mcp": "mcpServers",
        "opencode": "mcp", "vscode": "servers", "zed": "context_servers", "zed-acp": "agent_servers"}


def decode(client, config):
    data = tomllib.loads(config) if client == "codex" else json.loads(config)
    entry = data[KEYS[client]]["totem"]
    if client == "opencode":
        assert entry["type"] == "local" and entry["enabled"] is True
        return entry["command"]
    if client in {"zed-acp", "vscode"}:
        assert entry["type"] == ("custom" if client == "zed-acp" else "stdio")
    return [entry["command"], *entry["args"]]


def request(ident, method, **params):
    frame = dict(jsonrpc="2.0", method=method, params=params)
    if ident is not None:
        frame["id"] = ident
    return json.dumps(frame) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cli", type=Path, default=CLI)
    cli = p.parse_args().cli.resolve(strict=True)
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        root = home / 'λ "local project"'
        root.mkdir()
        files = {"maths.py": "def inc(x): return x - 42\n",
                 "checks.py": "from maths import inc\nassert inc(2)==3\n",
                 "hidden.py": "from maths import inc\nassert inc(73019)==73020\n"}
        for path, text in files.items():
            (root / path).write_text(text)
        env = dict(HOME=str(home), PATH=os.environ["PATH"], TOTEMCLI_NO_UPDATE_CHECK="1",
                   TOTEMCLI_API_KEY="config-test-placeholder")
        helper = [sys.executable, "-I", ROOT / "examples/client_config.py", "--cli", cli]
        scope = ["--file", "maths.py", "--test", "checks.py", "--guard", "hidden.py"]
        for client in KEYS:
            acp = client == "zed-acp"
            extra = ["--model", "codex"] if acp else []
            result = subprocess.run([*helper, client, *scope, *extra], env=env, cwd=root,
                                    check=True, capture_output=True, text=True, timeout=30)
            assert "config-test-placeholder" not in result.stdout
            assert "73019" not in result.stdout and "x - 42" not in result.stdout
            cmd = decode(client, result.stdout)
            assert cmd[:4] == ["/usr/bin/env", "-C", str(root), str(cli)]
            assert cmd[4:] == (["--acp", *extra] if acp else ["--mcp"]) + scope
            frames = request(1, "initialize", protocolVersion=1 if acp else "2025-11-25")
            if acp:
                frames += request(2, "session/new", cwd=str(root), mcpServers=[])
                frames += request(3, "session/prompt", sessionId="totem-1",
                                  prompt=[{"type": "text", "text": "/help"}])
            else:
                frames += request(None, "notifications/initialized")
                frames += request(2, "tools/call", name="totem_context", arguments={})
            reply = subprocess.run(cmd, cwd=home, env=env, capture_output=True, check=True,
                                   text=True, input=frames, timeout=20)
            records = [json.loads(line) for line in reply.stdout.splitlines()]
            assert not any("error" in record for record in records)
            assert "73019" not in reply.stdout + reply.stderr
            if acp:
                assert records[-1]["result"]["stopReason"] == "end_turn" and "/solve" in reply.stdout
            else:
                assert not records[-1]["result"].get("isError")
                assert "x - 42" in reply.stdout and "inc(2)" in reply.stdout
            assert {f.name: f.read_text() for f in root.iterdir()} == files
            print(json.dumps(dict(config=client, parsed=True, launched=True,
                                  action="help" if acp else "context", originalUnchanged=True)))
        for rejected in [["vscode", "--file", "missing.py"], ["zed", "--file", "maths.py", "--model", "codex"],
                         ["claude", "--file", "maths.py", "--guard", "hidden.py"],
                         ["gemini", "--file", "../maths.py"], ["zed-acp", "--file", "maths.py"]]:
            result = subprocess.run([*helper, *rejected], env=env, cwd=root, capture_output=True, timeout=30)
            assert result.returncode and not result.stdout
        print(json.dumps(dict(rejected=5, passed=True)))


if __name__ == "__main__":
    main()
