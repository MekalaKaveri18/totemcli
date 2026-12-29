// Optional interoperability check. Keep npm packages outside the Rust checkout.
// See docs/integrations.md for the exact SDK versions and an isolated invocation.
import { strict as assert } from "node:assert";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { Readable, Writable } from "node:stream";
import { pathToFileURL } from "node:url";
import { Client } from "@modelcontextprotocol/client";
import { StdioClientTransport } from "@modelcontextprotocol/client/stdio";
import * as acp from "@agentclientprotocol/sdk";

const [, , path, opt, worker] = process.argv;
assert(path && (!opt || (opt === "--live" && worker)), "clients.mjs PATH [--live MODEL]");
const binary = resolve(path);
const root = mkdtempSync(join(tmpdir(), "totem-sdk-"));
const original = "def add(x,y): return x - y\n";
const flags = ["--file", "maths.py", "--test", "test_maths.py", "--guard", "guard.py"];
const source = join(root, "maths.py");
const assertPrivate = (value) => assert.doesNotMatch(JSON.stringify(value), /444|guard\.py/);

const server = createServer(async (req, res) => {
  let body = "";
  for await (const part of req) body += part;
  assertPrivate(body);
  res.setHeader("Content-Type", "application/json");
  const reply = JSON.stringify({ before: "x - y", after: "x + y" });
  res.end(JSON.stringify({ choices: [{ message: { content: reply }, finish_reason: "stop" }] }));
});

async function testMcp(env) {
  const mcp = new Client({ name: "totem-local-check", version: "1.0" });
  const transport = new StdioClientTransport({ command: binary, args: ["--mcp", ...flags], env, cwd: root });
  try {
    await mcp.connect(transport);
    const names = (await mcp.listTools()).tools.map((tool) => tool.name);
    assert.deepEqual(names, ["totem_context", "totem_preview", "totem_check"]);
    assertPrivate(await mcp.callTool({ name: "totem_context", arguments: {} }));
    const broken = await mcp.callTool({ name: "totem_check", arguments: {} });
    assert.equal(broken.isError, true);
    const change = await mcp.callTool({
      name: "totem_preview",
      arguments: { edits: [{ file: 1, before: "x - y", after: "x + y" }] },
    });
    assertPrivate(change);
    const proposed = JSON.parse(change.content[0].text);
    assert.deepEqual(change.structuredContent, proposed);
    assert.equal(proposed.verified, true);
    assert.match(proposed.diff, /\+def add\(x,y\): return x \+ y/);
    assert.equal(readFileSync(source, "utf8"), original);
    console.log(JSON.stringify({ protocol: "MCP", names, failedBaseline: true,
      passed: true, originalUnchanged: true }));
  } finally {
    await mcp.close();
  }
}

async function testAcp(env) {
  // Native CLIs may need the OS login context. Keep provider tokens and
  // unrelated parent configuration out of the integration test.
  const launch = { ...env };
  if (worker) {
    for (const key of ["HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "TERM", "SHELL", "__CF_USER_TEXT_ENCODING"]) {
      if (process.env[key]) launch[key] = process.env[key];
    }
  }
  const child = spawn(binary, ["--acp", "--model", worker || "fixture", ...flags], {
    cwd: root, env: launch,
    stdio: ["pipe", "pipe", "inherit"],
  });
  const closed = once(child, "exit");
  const timeout = setTimeout(() => child.kill(), worker ? 180_000 : 30_000);
  try {
    let text = "";
    const app = acp.client().onNotification("session/update", ({ params }) => {
      if (params.update.sessionUpdate === "agent_message_chunk") text += params.update.content.text;
    });
    const stream = acp.ndJsonStream(Writable.toWeb(child.stdin), Readable.toWeb(child.stdout));
    const { agent } = app.connect(stream);
    const init = await agent.request("initialize", { protocolVersion: 1, clientCapabilities: {} });
    assert.equal(init.protocolVersion, 1);
    const { sessionId } = await agent.request("session/new", { cwd: root, mcpServers: [] });
    const reply = await agent.request("session/prompt", {
      sessionId, prompt: [
        { type: "resource_link", name: "maths.py", uri: pathToFileURL(source).href },
        { type: "text", text: "/solve Correct addition in maths.py to return x plus y." },
      ],
    });
    assert.equal(reply.stopReason, "end_turn");
    assert(text.includes("+++ b/maths.py") && text.includes("checks passed"));
    assertPrivate(text);
    assert.equal(readFileSync(source, "utf8"), original);
    await agent.request("session/close", { sessionId });
    child.stdin.end();
    const [code] = await closed;
    assert.equal(code, 0);
    console.log(JSON.stringify({ protocol: "ACP", version: init.protocolVersion,
      worker: worker || "loopback", stop: reply.stopReason, verifiedDiff: true,
      originalUnchanged: true, exit: code }));
  } finally {
    clearTimeout(timeout);
    if (child.exitCode === null && !child.killed) child.kill();
    await closed;
  }
}

try {
  writeFileSync(source, original);
  writeFileSync(join(root, "test_maths.py"), "from maths import add\nassert add(2,3)==5\n");
  writeFileSync(join(root, "guard.py"), "from maths import add\nassert add(444,5)==449\n");
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const env = {
    HOME: root,
    PATH: process.env.PATH,
    TOTEMCLI_BASE_URL: "http://127.0.0.1:" + server.address().port + "/v1",
    TOTEMCLI_NO_UPDATE_CHECK: "1",
  };
  await testMcp(env);
  await testAcp(env);
} finally {
  server.close();
  rmSync(root, { recursive: true, force: true });
}
