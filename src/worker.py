"""One local, context-only Codex worker for Antigravity."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

MODEL = "gpt-6.3-astra"
TOOL = {
    "name": "ask_astra",
    "description": "Delegate one self-contained task to GPT-6.3 Astra xhigh via the local ChatGPT login. Supply all relevant context. No secrets or credentials. Returns text only.",
    "inputSchema": {
        "type": "object",
        "properties": {"task": {"type": "string", "minLength": 1, "maxLength": 64000}},
        "required": ["task"],
        "additionalProperties": False,
    },
}


def answer(task):
    env = {
        "HOME": str(Path.home()),
        "USER": os.environ.get("USER", ""),
        "PATH": os.pathsep.join(
            [*(str(Path(p).parent) for p in sys.argv[1:]), os.defpath]
        ),
    }
    with tempfile.TemporaryDirectory() as work:
        codex = [sys.argv[1], "-c", 'cli_auth_credentials_store="file"']
        login = subprocess.run(
            codex + ["login", "status"],
            cwd=work,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=12,
        )
        if (
            login.returncode
            or "Logged in using ChatGPT"
            not in (login.stdout + login.stderr).splitlines()
        ):
            raise RuntimeError("A ChatGPT subscription login is required.")
        output = Path(work) / "answer"
        cmd = codex + [
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--disable",
            "view_image",
            "--disable",
            "image_generation",
            "--disable",
            "multi_agent_v2",
            "-s",
            "read-only",
            "-m",
            MODEL,
            "-c",
            'model_reasoning_effort="xhigh"',
            "-c",
            'web_search="disabled"',
            "--disable",
            "shell_tool",
            "--disable",
            "apps",
            "--disable",
            "hooks",
            "--disable",
            "multi_agent",
            "-o",
            str(output),
            "-",
        ]
        run = subprocess.run(
            cmd,
            input="You are a context-only specialist for Neon. Use no tools, files, web, or delegation. Return your answer to Neon.\n"
            + task,
            cwd=work,
            env=env,
            capture_output=True,
            check=False,
            text=True,
            timeout=240,
        )
        header = run.stderr.split("--------", 2)[1:2]
        info = "\n".join(header).splitlines()
        if run.returncode or not output.is_file():
            raise RuntimeError("Codex failed. Check local ChatGPT login and limits.")
        if not {
            "model: " + MODEL,
            "reasoning effort: xhigh",
            "provider: openai",
        }.issubset(info):
            raise RuntimeError(
                "Could not verify Codex model, provider and reasoning effort."
            )
        result = output.read_text().strip()
        if not result:
            raise RuntimeError("Codex returned no answer.")
        return result


def handle(req):
    method = req.get("method")
    params = req.get("params") or {}
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-03-26"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "ocx-astra", "version": "1.0.0"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method != "tools/call":
        return None
    args = params.get("arguments") or {}
    task = args.get("task") if isinstance(args, dict) else None
    try:
        if (
            params.get("name") != TOOL["name"]
            or not isinstance(task, str)
            or not task.strip()
            or len(task) > 64000
            or set(args) != {"task"}
        ):
            raise RuntimeError("Expected one task string of 1 to 64000 characters.")
        return {"content": [{"type": "text", "text": answer(task)}]}
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        return {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": str(exc)
                    if isinstance(exc, RuntimeError)
                    else "Local Codex unavailable or timed out.",
                }
            ],
        }


for line in sys.stdin:
    reply = {"jsonrpc": "2.0", "id": None}
    try:
        request = json.loads(line)
        if "id" not in request:
            continue
        reply["id"] = request["id"]
        result = handle(request)
        if result is None:
            reply["error"] = {"code": -32601, "message": "Unknown method"}
        else:
            reply["result"] = result
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OSError,
        RuntimeError,
    ):
        reply["error"] = {"code": -32603, "message": "Local request failed"}
    print(json.dumps(reply), flush=True)
