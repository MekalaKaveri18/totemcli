"""Check real MCP hosts against a disposable, non-writing TotemCLI server.

Local mode checks initialization or listing. --scripted exercises tool calls with
a temporary loopback model and no personal configuration.
Live mode requires an explicit host and model. It can incur provider usage.
"""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

from compare import CLI, call, environment, native
from host_model import scripted


CODE = "def inc(value):\n    return value - 1\n"
VISIBLE = "from maths import inc\nassert inc(4) == 5\n"
PRIVATE = "from maths import inc\nassert inc(-748) == -747\n"
TASK = ("Use the Totem MCP tools only. First call totem_context to read the selected files. "
        "Using only its returned code, call totem_preview with one exact replacement in file 1 "
        "so inc returns its argument plus one. Do not write any files. "
        "If the tool reports verified true, reply VERIFIED. Otherwise reply FAILED.")


def relay(executable, directory):
    """Log method names and verdicts only, independently of the host's summary."""
    root = Path(directory)
    env = dict(HOME=str(root), PATH=os.environ["PATH"], TOTEMCLI_NO_UPDATE_CHECK="1")
    cmd = [executable, "--mcp", "--file", "maths.py", "--test", "checks.py", "--guard", "private.py"]
    requests = {}
    with subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as server:
        def read():
            try:
                for line in sys.stdin.buffer:
                    req = json.loads(line)
                    if "id" in req:
                        name = req.get("method", "")
                        if name == "tools/call":
                            name = req["params"]["name"]
                        requests[req["id"]] = name
                    server.stdin.write(line)
                    server.stdin.flush()
            finally:
                server.stdin.close()

        threading.Thread(target=read, daemon=True).start()
        for line in server.stdout:
            msg = json.loads(line)
            name = requests.pop(msg.get("id"), None)
            answer = msg.get("result", {})
            event = None
            if name == "initialize" and answer.get("serverInfo", {}).get("name") == "totemcli":
                event = "initialized"
            if name == "tools/list" and {t["name"] for t in answer.get("tools", [])} == {
                    "totem_context", "totem_preview", "totem_check"}:
                event = "listed"
            if name in ("totem_context", "totem_preview") and not answer.get("isError", True):
                payload = answer["content"][0]["text"]
                if "private.py" in payload or "-748" in payload:
                    raise RuntimeError("Unexpected guard data")
                body = json.loads(payload)
                if name == "totem_context" and body.get("files"):
                    event = "read"
                if name == "totem_preview" and body.get("verified") and "+++ b/maths.py" in body["diff"]:
                    event = "verified"
            if event:
                with (root / "events").open("a") as log:
                    print(event, file=log)
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()


def local(host, root, work, service, url=None):
    # Give each client its own home, configuration, data store and scratch space.
    env = dict(PATH=os.environ["PATH"], HOME=str(root), TMPDIR=str(root), NO_COLOR="1",
               XDG_CONFIG_HOME=str(root / ".config"), XDG_DATA_HOME=str(root / ".local/share"),
               XDG_CACHE_HOME=str(root / ".cache"), XDG_STATE_HOME=str(root / ".local/state"))
    basic = {"mcpServers": {"totem": service}}
    if host == "opencode":
        config = {"mcp": {"totem": {"type": "local", "enabled": True,
                                   "command": [service["command"], *service["args"]]}}}
        env.update(OPENCODE_CONFIG_CONTENT=json.dumps(config), OPENCODE_DISABLE_AUTOUPDATE="true",
                   OPENCODE_DISABLE_MODELS_FETCH="true", OPENCODE_DISABLE_DEFAULT_PLUGINS="true",
                   OPENCODE_DB=":memory:")
        cmd = ["opencode", "mcp", "list", "--pure"]
        if url:
            config.update({"provider": {"fixture": {"npm": "@ai-sdk/openai-compatible",
                           "name": "Fixture", "options": {"baseURL": url + "/v1", "apiKey": "fixture"},
                           "models": {"fixture": {"name": "Fixture", "tool_call": True}}}},
                           "enabled_providers": ["fixture"], "small_model": "fixture/fixture",
                           "permission": {"*": "deny", "totem_totem_context": "allow",
                                          "totem_totem_preview": "allow"}})
            env["OPENCODE_CONFIG_CONTENT"] = json.dumps(config)
            cmd = ["opencode", "run", "--pure", "--model", "fixture/fixture", TASK]
    elif host == "gemini":
        (root / ".gemini").mkdir()
        (root / ".gemini/settings.json").write_text(json.dumps(basic))
        env["GEMINI_CLI_DISABLE_AUTO_UPDATE"] = "1"
        # Trust only this test's newly-created, empty working directory in
        # this isolated process. Leave the user's workspace settings alone.
        assert work.parent == root and not list(work.iterdir())
        env["GEMINI_CLI_TRUST_WORKSPACE"] = "true"
        cmd = ["gemini", "mcp", "list"]
        if url:
            basic["security"] = {"auth": {"selectedType": "gemini-api-key"}}
            basic["mcpServers"]["totem"] = {**service, "trust": True,
                                              "includeTools": ["totem_context", "totem_preview"]}
            (root / ".gemini/settings.json").write_text(json.dumps(basic))
            env.update(GOOGLE_GEMINI_BASE_URL=url, GEMINI_API_KEY="fixture",
                       GEMINI_TELEMETRY_ENABLED="false")
            cmd = ["gemini", "--model", "gemini-2.5-flash", "--prompt", TASK]
    else:
        raise ValueError("Use --live for an MCP tool call")
    return call(cmd, work, env, limit=60)


def live(host, model, work, service):
    if host == "codex":
        cmd = native(model)[:-1]
        cmd[cmd.index("workspace-write")] = "read-only"
        for key, value in {**service, "enabled_tools": ["totem_context", "totem_preview"]}.items():
            cmd += ["-c", f"mcp_servers.totem.{key}={json.dumps(value)}"]
        cmd += ["-c", "features.shell_tool=false", "-c", "features.unified_exec=false", "-"]
    else:
        settings = json.dumps({"mcpServers": {"totem": service}})
        allow = "mcp__totem__totem_context,mcp__totem__totem_preview"
        cmd = ["claude", "--print", "--model", model, "--no-session-persistence",
               "--disable-slash-commands", "--no-chrome", "--permission-mode", "dontAsk",
               "--strict-mcp-config", "--mcp-config", settings, "--tools", "",
               "--allowedTools", allow, "--setting-sources", "", "--system-prompt-snapshot", "off"]
    return call(cmd, work, environment(False), TASK, limit=120)


def run(host, cli, model, script=False):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        work = root / "empty"
        case = root / "fixture"
        work.mkdir()
        case.mkdir()
        files = {"maths.py": CODE, "checks.py": VISIBLE, "private.py": PRIVATE}
        for name, data in files.items():
            (case / name).write_text(data)
        service = {"command": sys.executable,
                   "args": [str(Path(__file__).resolve()), "relay", str(cli), str(case)]}
        with (scripted() if script else nullcontext((None, []))) as (url, turns):
            result = live(host, model, work, service) if model else local(host, root, work, service, url)
        events = case / "events"
        seen = events.read_text().splitlines() if events.exists() else []
        unchanged = all((case / k).read_text() == v for k, v in files.items())
        # Gemini CLI mcp list performs a handshake only. Check its connection
        # report as well. It sends no tools/list request in this mode.
        expected = ["initialized"] if host == "gemini" else ["initialized", "listed"]
        connected = host != "gemini" or script or "Connected" in result.stdout + result.stderr
        if model or script:
            expected = ["initialized", "listed", "read", "verified"]
        passed = (unchanged and connected and not result.returncode and all(e in seen for e in expected)
                  and (not (model or script) or "VERIFIED" in result.stdout)
                  and (not script or ("VERIFIED" in turns and "unexpected guard" not in turns)))
        return dict(host=host, model="scripted-loopback" if script else model, events=seen,
                    scriptedTurns=turns, originalUnchanged=unchanged,
                    exit=result.returncode, passed=passed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, default=CLI)
    parser.add_argument("--host", required=True, choices=["opencode", "gemini", "claude", "codex"])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--scripted", action="store_true", help="Use local scripted model responses.")
    parser.add_argument("--model")
    opts = parser.parse_args()
    if opts.live != bool(opts.model) or opts.live != (opts.host in ("codex", "claude")):
        parser.error("Claude and Codex require --live --model ID. Omit these flags for Gemini and OpenCode.")
    if opts.live and opts.scripted:
        parser.error("Use --scripted with OpenCode or Gemini only.")
    result = run(opts.host, opts.cli.resolve(strict=True), opts.model, opts.scripted)
    print(json.dumps(result))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "relay":
        relay(*sys.argv[2:])
    else:
        main()
