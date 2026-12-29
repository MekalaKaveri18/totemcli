"""Print a scoped TotemCLI connection after checking its stdio handshake.

Run from the project root. This helper never writes client settings, runs
tests or prompts a model. Only use a trusted TotemCLI executable.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess


CLIENTS = ("codex", "claude", "gemini", "mcp", "opencode", "vscode", "zed", "zed-acp")


def launch(cli, root, scope, model=None):
    # Clients don't all inherit the project cwd. No shell interpolation.
    mode = ["--acp", "--model", model] if model else ["--mcp"]
    command = ["/usr/bin/env", "-C", str(root), str(cli), *mode, *scope]
    if any(not arg.isprintable() or any(c in arg for c in "{}$") for arg in command):
        raise ValueError("Use printable paths without client variable substitutions")
    return command


def handshake(command, root, acp):
    calls = [(1, "initialize", {"protocolVersion": 1 if acp else "2025-11-25",
                                "clientInfo": {"name": "totem-config", "version": "1"},
                                "clientCapabilities" if acp else "capabilities": {}})]
    if acp:
        calls.append((2, "session/new", {"cwd": str(root), "mcpServers": []}))
    else:
        calls.extend([(None, "notifications/initialized", {}), (2, "tools/list", {})])
    lines = []
    for ident, method, params in calls:
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        if ident is not None:
            frame["id"] = ident
        lines.append(json.dumps(frame) + "\n")
    result = subprocess.run(command, input="".join(lines), text=True, capture_output=True,
                            cwd="/", timeout=15)
    if result.returncode:
        raise ValueError("Connection failed. Check the selected files, CLI version and /usr/bin/env -C.")
    replies = {v["id"]: v["result"] for v in map(json.loads, result.stdout.splitlines())
               if isinstance(v, dict) and "id" in v and "result" in v}
    if replies.keys() == {1, 2}:
        if acp and replies[1].get("protocolVersion") == 1 and replies[2].get("sessionId"):
            return
        if not acp:
            tools = {t["name"] for t in replies[2].get("tools", [])}
            needed = {"totem_context", "totem_preview"}
            if "--test" in command:
                needed.add("totem_check")
            if needed <= tools:
                return
    raise ValueError("Could not confirm the requested TotemCLI interface")


def render(client, command):
    service = {"command": command[0], "args": command[1:]}
    if client == "codex":
        # JSON's escapes for these printable strings are valid TOML too.
        return "[mcp_servers.totem]\n" + "\n".join(
            f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in service.items())
    if client == "opencode":
        config = {"mcp": {"totem": {"type": "local", "command": command, "enabled": True}}}
    elif client == "vscode":
        config = {"servers": {"totem": {"type": "stdio", **service}}}
    elif client == "zed":
        config = {"context_servers": {"totem": service}}
    elif client == "zed-acp":
        config = {"agent_servers": {"totem": {"type": "custom", **service}}}
    else:
        config = {"mcpServers": {"totem": service}}
    return json.dumps(config, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("client", choices=CLIENTS)
    parser.add_argument("--cli", default="totemcli", help="Trusted executable name or path")
    parser.add_argument("--file", required=True, help="Project-relative implementation file")
    parser.add_argument("--add", action="append", default=[])
    parser.add_argument("--test")
    parser.add_argument("--with", dest="helpers", action="append", default=[])
    parser.add_argument("--guard", action="append", default=[])
    parser.add_argument("--model", choices=["codex", "cli:claude", "cli:pi", "cli:pi-bolt"],
                        help="Select a worker explicitly for zed-acp only")
    args = parser.parse_args()
    if bool(args.model) != (args.client == "zed-acp"):
        parser.error("Specify --model only for zed-acp, where a worker is required")
    if (args.guard or args.helpers) and not args.test:
        parser.error("Include --test for helpers or guards")
    executable = shutil.which(args.cli)
    if not executable:
        parser.error("Specify --cli with the path to a trusted build")
    scope = ["--file", args.file]
    if args.test:
        scope += ["--test", args.test]
    for flag, paths in (("--add", args.add), ("--with", args.helpers), ("--guard", args.guard)):
        for path in paths:
            scope += [flag, path]
    if any(path.startswith("-") for path in scope[1::2]):
        parser.error("Use project-relative paths that do not start with a dash")
    try:
        root = Path.cwd()
        command = launch(Path(executable).resolve(strict=True), root, scope, args.model)
        handshake(command, root, args.client == "zed-acp")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))
    print(render(args.client, command))


if __name__ == "__main__":
    main()
