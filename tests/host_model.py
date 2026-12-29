"""Script model turns on loopback to exercise real MCP host dispatch, without a provider."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading


def reply(body):
    # Use the names as seen by the model. A client can prefix server names.
    tools = []
    for tool in body.get("tools", []):
        if "function" in tool:
            tools.append(tool["function"])
        tools.extend(tool.get("functionDeclarations", []))
    allowed = {t.get("name", "") for t in tools}
    context = next((n for n in allowed if n.endswith("totem_context")), None)
    preview = next((n for n in allowed if n.endswith("totem_preview")), None)
    messages = body.get("messages") or body.get("contents", [])
    conversation = json.dumps(messages)
    # No function is requested for ancillary title or routing calls.
    if not context or not preview:
        return None, "Fixture session"
    if "+++ b/maths.py" in conversation:
        return None, "VERIFIED"
    if "return value - 1" in conversation:
        return preview, {"edits": [{"file": 1, "before": "value - 1", "after": "value + 1"}]}
    return context, {}


def chat(name, value):
    def chunk(delta, reason=None):
        return {"id": "chatcmpl-fixture", "object": "chat.completion.chunk", "created": 1,
                "model": "fixture", "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

    if name:
        call = {"id": "call_" + name, "index": 0, "type": "function",
                "function": {"name": name, "arguments": json.dumps(value)}}
        delta = {"role": "assistant", "tool_calls": [call]}
    else:
        delta = {"role": "assistant", "content": value}
    return [chunk(delta), chunk({}, "tool_calls" if name else "stop")]


def gemini(name, value):
    part = {"functionCall": {"name": name, "args": value}} if name else {"text": value}
    return {"candidates": [{"content": {"role": "model", "parts": [part]},
                            "finishReason": "STOP", "index": 0}],
            "usageMetadata": {"promptTokenCount": 20, "candidatesTokenCount": 7, "totalTokenCount": 27}}


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 1024 * 1024 or len(self.server.turns) >= 12:
            return self.send_error(400)
        body = json.loads(self.rfile.read(size))
        if "private.py" in str(body) or "-748" in str(body):
            self.server.turns.append("unexpected guard")
            return self.send_error(400)
        name, value = reply(body)
        self.server.turns.append(name or value)
        if self.path.endswith("/chat/completions"):
            frames = chat(name, value)
            if not body.get("stream"):
                message = frames[0]["choices"][0]["delta"]
                response = {"choices": [{"index": 0, "message": message,
                                         "finish_reason": frames[1]["choices"][0]["finish_reason"]}]}
                content = json.dumps(response)
            else:
                content = "".join("data: " + json.dumps(row) + "\n\n" for row in frames) + "data: [DONE]\n\n"
        elif ":streamGenerateContent" in self.path:
            content = "data: " + json.dumps(gemini(name, value)) + "\n\n"
        elif ":generateContent" in self.path:
            content = json.dumps(gemini(name, value))
        else:
            return self.send_error(404)
        data = content.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if content.startswith("data:") else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def scripted():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.turns = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", server.turns
        finally:
            server.shutdown()
            thread.join()
