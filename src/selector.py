"""Stateless OpenCodex selector. Only emits a fixed Codex MCP action or a final message.
No model access, subprocesses, prompt persistence, or outbound connections.
"""

import json
import re
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "antigravity-xhigh"
LEGACY = "mcp__neon_agent__delegate"
TOOL = "mcp__neon_agent__neon"
PORT = int(sys.argv[1]) if __name__ == "__main__" else 0
LIMIT = 16 * 1024 * 1024


def action(name, args, update=None):
    return {
        "role": "assistant",
        **({"content": update} if update else {}),
        "tool_calls": [
            {
                "index": 0,
                "type": "function",
                "id": "call_neon_" + uuid.uuid4().hex,
                "function": {
                    "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False),
                },
            }
        ],
    }


def final(text):
    return {"role": "assistant", "content": text}


def select(data):
    messages = data.get("messages", [])
    if not messages or data.get("model") != MODEL:
        raise ValueError()
    tools = {t.get("function", {}).get("name") for t in data.get("tools", [])}
    # Codex may append a clock or policy reminder after a long tool call.
    if messages[-1].get("role") in ("system", "developer"):
        while messages and messages[-1].get("role") in ("system", "developer"):
            messages = messages[:-1]
        if not messages or messages[-1].get("role") != "tool":
            return final("The Neon agent accepts explicit user tasks only.")
    last = messages[-1]
    if last.get("role") == "tool" and len(messages) >= 3:
        parent = messages[-2]
        calls = parent.get("tool_calls", [])
        if (
            parent.get("role") != "assistant"
            or len(calls) != 1
            or last.get("tool_call_id") != calls[0].get("id")
            or not calls[0]["id"].startswith("call_neon_")
        ):
            return final(
                "Start a fresh Neon agent task. Unrelated tool results cannot be forwarded."
            )
        name = calls[0]["function"]["name"]
        if name in (LEGACY, TOOL):
            text = re.sub(
                r"^Wall time: [0-9.]+ seconds\s+Output:\s*",
                "",
                last.get("content", ""),
                count=1,
            )
            if name == TOOL and text.startswith("[Neon progress] "):
                return action(TOOL, {}, text.removeprefix("[Neon progress] "))
            if name == TOOL:
                text = text.removeprefix("[Neon reply] ")
            return final(text or "No agent reply was returned.")
        if name != "tool_search" or TOOL not in tools:
            return final(
                "No task was sent. The current Neon tool is unavailable. "
                "Reopen the project after updating the integration."
            )
        last = messages[-3]
    if last.get("role") != "user":
        return final("The Neon agent accepts explicit user tasks only.")
    task = last.get("content")
    if isinstance(task, list) and len(task) == 1 and task[0].get("type") == "text":
        task = task[0].get("text")
    if not isinstance(task, str) or not task.strip() or len(task) > 64000:
        return final("Send one text task of up to 64,000 characters.")
    if task.lstrip().startswith(
        (
            "<environment_context>",
            "<turn_aborted>",
            "<permissions instructions>",
            "# AGENTS.md instructions",
            "<subagent_notification>",
        )
    ):
        return final("No user task was found.")
    # Resumed chats can advertise the former delegate tool from history.
    # Accept an in-flight reply above, but never start a task through it.
    if TOOL in tools:
        return action(TOOL, {"task": task}, "Starting Neon XHigh…")
    if "tool_search" in tools:
        return action("tool_search", {"query": "neon_agent neon", "limit": 1})
    return final(
        "This entry needs the Codex desktop client and the local Neon MCP tool."
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def do_POST(self):
        if (
            self.path != "/v1/chat/completions"
            or self.headers.get("Host") != f"127.0.0.1:{PORT}"
            or self.headers.get("Origin")
            or self.headers.get("Transfer-Encoding")
            or self.headers.get_content_type() != "application/json"
        ):
            return self.send_error(403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= LIMIT:
                return self.send_error(413)
            data = json.loads(self.rfile.read(n))
            message = select(data)
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            RecursionError,
        ):
            return self.send_error(400)
        finish = "tool_calls" if "tool_calls" in message else "stop"
        common = {
            "id": "chatcmpl-" + uuid.uuid4().hex,
            "model": MODEL,
            "created": int(time.time()),
        }
        if data.get("stream"):
            mime = "text/event-stream"
            body = ""
            parts = [message]
            if message.get("content") and message.get("tool_calls"):
                parts = [
                    {"role": "assistant", "content": message["content"]},
                    {"tool_calls": message["tool_calls"]},
                ]
            for delta in [*parts, {}]:
                reason = None if delta else finish
                chunk = dict(
                    common,
                    object="chat.completion.chunk",
                    choices=[{"index": 0, "delta": delta, "finish_reason": reason}],
                )
                body += "data: " + json.dumps(chunk) + "\n\n"
            body += "data: [DONE]\n\n"
        else:
            mime = "application/json"
            body = json.dumps(
                dict(
                    common,
                    object="chat.completion",
                    choices=[{"index": 0, "message": message, "finish_reason": finish}],
                )
            )
        raw = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)


def serve():
    # launchd owns the loopback socket even while the worker is restarting.
    import ctypes
    import socket

    lib = ctypes.CDLL(None)
    fds = ctypes.POINTER(ctypes.c_int)()
    count = ctypes.c_size_t()
    if (
        lib.launch_activate_socket(b"Selector", ctypes.byref(fds), ctypes.byref(count))
        or count.value != 1
    ):
        raise RuntimeError("Expected one launchd socket")
    sock = socket.socket(fileno=fds[0])
    if sock.getsockname() != ("127.0.0.1", PORT):
        raise RuntimeError("Unexpected bind address")
    with ThreadingHTTPServer(
        ("127.0.0.1", PORT), Handler, bind_and_activate=False
    ) as server:
        server.socket.close()
        server.socket = sock
        server.serve_forever()


if __name__ == "__main__":
    serve()
