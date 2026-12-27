"""Codex stdio tool for an explicit task in the user's local Antigravity agent."""

import asyncio
import fcntl
import hashlib
import json
import os
import signal
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "sessions"
# Per-install paths are resolved once by the installer, outside the project.
if __name__ == "__main__":
    settings = json.loads((ROOT / "runtime.json").read_text())
    WORK = Path(settings["workspace"])
    OCX = settings["ocx"]
    AGY = settings["agy"]
NEON = "gemini-4-neon-xhigh"
ROUTE = "neon/antigravity-xhigh"
ENV = {
    k: os.environ[k]
    for k in ("USER", "LANG", "HOME", "TMPDIR", "LOGNAME")
    if k in os.environ
}
if __name__ == "__main__":
    ENV["PATH"] = os.pathsep.join(
        [
            str(Path(AGY).parent),
            str(Path(OCX).parent),
            str(Path(sys.executable).parent),
            os.defpath,
        ]
    )
TOOL = {
    "name": "delegate",
    "description": "Run a complete user-directed task in the local Neon XHigh agent, limited to the authorized project. Only available on the Neon agent selector. Never use as a model API.",
    "inputSchema": {
        "type": "object",
        "properties": {"task": {"type": "string", "minLength": 1, "maxLength": 64000}},
        "required": ["task"],
        "additionalProperties": False,
    },
}


class Refusal(Exception):
    pass


def validate(params):
    meta = params.get("_meta", {})
    turn = meta.get("x-codex-turn-metadata", {})
    if not isinstance(turn, dict) or turn.get("model") != ROUTE:
        raise Refusal("Select Neon XHigh · Antigravity Agent in Codex first.")
    # The app sends explicit origin metadata, while standalone app-server
    # can omit both fields. Only allow top-level chat origins.
    source, trigger = turn.get("thread_source"), turn.get("turn_trigger")
    top_level = turn.get("session_id") == turn.get("thread_id")
    no_origin = "thread_source" not in turn and "turn_trigger" not in turn
    direct = source in ("user", "agent_created_thread") and trigger in {
        "exec",
        "user",
        "user_input",
        "user_turn",
        "user_message",
        "prompt",
        "manual",
        "composer",
        "user_submit",
        "user_prompt",
        "user_initiated",
    }
    # A user can edit a prompt or submit another while a reply is in flight.
    # Never accept app-tool submissions, reconnects or automatic retries.
    if (
        source in ("user", "agent_created_thread")
        and top_level
        and trigger
        in {
            "edit_user_message",
            "composer_queue",
            "composer_queue_run_now",
        }
    ):
        direct = True
    if not (direct or (top_level and no_origin)):
        raise Refusal(
            "Neon did not send this task. Type it in the local project's chat box "
            "and press Send. Automatic and background messages are blocked."
        )
    if "session_id" in turn and not top_level:
        raise Refusal("Neon requires a top-level Codex session.")
    if meta.get("threadId") != turn.get("thread_id"):
        raise Refusal("Codex session mismatch.")
    thread = str(uuid.UUID(turn["thread_id"]))
    tid = str(uuid.UUID(turn["turn_id"]))
    args = params.get("arguments", {})
    task = args.get("task")
    if (
        params.get("name") != "delegate"
        or set(args) != {"task"}
        or not isinstance(task, str)
        or not task.strip()
        or len(task) > 64000
        or "\x00" in task
    ):
        raise Refusal("Expected one text task.")
    return thread, tid, task


def cancel_once(job):
    if job and not job.done() and not job.cancelling():
        job.cancel()


async def stop(proc):
    # Keep the chat lock while cleaning up, even if cancellation arrives
    # after normal cleanup has begun or the MCP connection closes.
    cleanup = asyncio.create_task(stop_group(proc))
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
    cleanup.result()
    if cancelled:
        raise asyncio.CancelledError


async def stop_group(proc):
    # A CLI may exit before its tools. Signal the private process group as a unit.
    for sig, tries in ((signal.SIGTERM, 20), (signal.SIGKILL, 10)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break
        for _ in range(tries):
            await asyncio.sleep(0.1)
            try:
                os.killpg(proc.pid, 0)
            except ProcessLookupError:
                break
        else:
            continue
        break
    await asyncio.wait_for(proc.wait(), 3)
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return
    raise Refusal(
        "Agent cleanup is unconfirmed. Verify stopped processes before retrying."
    )


async def check(cmd):
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=ROOT,
        env=ENV,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), 15)
        if proc.returncode:
            raise Refusal("Check OpenCodex delegation and your Antigravity sign-in.")
        return data
    finally:
        await stop(proc)


async def verify_workspace():
    config = json.loads(await check([OCX, "agy-task", "status", "--json"]))
    if (
        config.get("enabled") is not True
        or str(WORK) not in config.get("allowedWorkspaces", [])
        or WORK.resolve() != WORK
        or not WORK.is_dir()
        or config.get("resolvedBinary") != AGY
        or config.get("executionMode") != "default"
    ):
        raise Refusal(
            "OpenCodex must authorize this workspace and official CLI in default mode."
        )
    if b"Google OAuth" not in await check([AGY, "login", "--status"]):
        raise Refusal("Use your personal Google sign-in in Antigravity.")


def save(path, data):
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(data))
    staging.replace(path)


async def permission_notice(stderr):
    # Do not log CLI diagnostics. Some versions only report soft denials here.
    tail = b""
    denied = False
    while chunk := await stderr.read(8192):
        data = tail + chunk
        if (
            b"permission that headless mode cannot prompt for" in data
            and b"auto-denied" in data
        ):
            denied = True
        tail = data[-256:]
    return denied


def task_result(result, exit_code, notice=False):
    denied = (result or {}).get("denied_actions")
    if denied or notice:
        # Never echo display_name, arguments, file paths or stderr.
        labels = {
            "read_file": "file read",
            "write_file": "file write",
            "edit_file": "file edit",
            "run_command": "command",
            "mcp": "tool call",
        }
        actions = sorted(
            {
                labels.get(item.get("action"), "tool call")
                for item in (denied or [])
                if isinstance(item, dict)
            }
        )
        blocked = ", ".join(actions) or "tool call"
        raise Refusal(
            f"Antigravity blocked a {blocked} that needed approval. "
            "This chat is running without interactive permissions. "
            "Check for partial work before retrying. You can paste the relevant "
            "non-sensitive context and ask Neon to continue without that action."
        )
    if exit_code or not result or result.get("status") != "SUCCESS":
        raise Refusal(
            "Antigravity did not complete the task. Check CLI sign-in and subscription limits."
        )
    answer = (result.get("response") or "").strip()
    if not answer:
        raise Refusal("Neon returned no text.")
    return answer


async def finish_task(proc, result, diagnostics, grace=4):
    # Once the single turn ends, a child can still hold the CLI pipes open.
    # Bound both waits and let run_task's finally block reap the process group.
    try:
        async with asyncio.timeout(grace):
            code = await proc.wait()
            notice = await diagnostics
    except TimeoutError:
        if (result or {}).get("denied_actions"):
            return task_result(result, None)
        raise Refusal(
            "Antigravity did not close cleanly. Check for partial work before retrying."
        )
    return task_result(result, code, notice)


async def delegate(params):
    thread, tid, task = validate(params)
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("Neon setup is changing. Try again after it completes.")
        return await run_task(thread, tid, task)
    finally:
        os.close(fd)


async def run_task(thread, tid, task):
    if Path.cwd() != WORK or not (ROOT / "installed.json").is_file():
        raise Refusal(
            "Open the authorized project in Codex to run this agent. No task was sent."
        )
    manifest = json.loads((ROOT / "installed.json").read_bytes())
    for key, file in [
        ("mcp", WORK / ".agents" / "mcp_config.json"),
        ("profile", WORK / ".agents" / "agents" / "ocx-neon-lead.md"),
        ("worker.py", ROOT / "worker.py"),
    ]:
        if (
            file.resolve() != file
            or hashlib.sha256(file.read_bytes()).hexdigest() != manifest["hashes"][key]
        ):
            raise Refusal(
                "The project delegation settings changed. Inspect them before continuing."
            )
    await verify_workspace()
    STATE.mkdir(mode=0o700, exist_ok=True)
    path = STATE / (thread + ".json")
    with (STATE / (thread + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("A Neon task is already running in this chat.")
        state = json.loads(path.read_text()) if path.exists() else {}
        if state.get("turn") == tid:
            raise Refusal(
                "This task was already submitted. Check the original result before retrying."
            )
        # Session-only permission for the explicitly configured Astra worker.
        # All other tools keep Antigravity's normal permission checks.
        cmd = [
            AGY,
            "--sandbox",
            "--disable-slash-commands",
            "--agent",
            "ocx-neon-lead",
            "--model",
            NEON,
            "--settings",
            '{"permissions":{"allow":["mcp(ocx-astra/ask_astra)"]}}',
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
        previous = state.get("conversation")
        if previous:
            cmd.extend(["--conversation", str(uuid.UUID(previous))])
        state["turn"] = tid
        save(path, state)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=WORK,
            env=ENV,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4194304,
        )
        diagnostics = asyncio.create_task(permission_notice(proc.stderr))
        try:
            initialized = False
            result = None
            async with asyncio.timeout(480):
                async for line in proc.stdout:
                    event = json.loads(line)
                    if event.get("event") == "init" and not initialized:
                        init = event["init"]
                        if (
                            init.get("agent") != "ocx-neon-lead"
                            or init.get("model") != NEON
                            or init.get("cwd") != str(WORK)
                        ):
                            raise Refusal(
                                "The selected Antigravity agent, model, or folder did not match."
                            )
                        cid = str(uuid.UUID(event["conversation_id"]))
                        if previous and previous != cid:
                            raise Refusal(
                                "Antigravity could not resume this chat. Start a new Neon chat."
                            )
                        state["conversation"] = cid
                        save(path, state)
                        initialized = True
                        proc.stdin.write(
                            (
                                json.dumps(
                                    {"event": "user", "message": {"content": task}}
                                )
                                + "\n"
                            ).encode()
                        )
                        await proc.stdin.drain()
                        proc.stdin.close()
                    elif event.get("event") == "result" and initialized:
                        result = event["result"]
                        break
                return await finish_task(proc, result, diagnostics)
        finally:
            diagnostics.cancel()
            await stop(proc)


def send(i, **fields):
    print(json.dumps({"jsonrpc": "2.0", "id": i, **fields}), flush=True)


async def call(i, params):
    failed = True
    try:
        text = await delegate(params)
        failed = False
    except Refusal as e:
        text = str(e)
    except TimeoutError:
        text = "Neon timed out. Check for partial work before retrying."
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OSError,
        RuntimeError,
    ):
        text = "The Neon agent could not validate the request or CLI response."
    send(i, result={"content": [{"type": "text", "text": text}], "isError": failed})


async def main():
    os.umask(0o077)
    reader = asyncio.StreamReader(limit=1048576)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader), sys.stdin
    )
    pending = {}
    loop.add_signal_handler(signal.SIGTERM, cancel_once, asyncio.current_task())
    try:
        async for line in reader:
            req = json.loads(line)
            method = req.get("method")
            params = req.get("params", {})
            i = req.get("id")
            if method == "notifications/cancelled":
                job = pending.get(params.get("requestId"))
                cancel_once(job)
            elif i is None:
                continue
            elif method == "initialize":
                send(
                    i,
                    result={
                        "protocolVersion": params.get("protocolVersion", "2025-03-26"),
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "neon_agent", "version": "1.0.0"},
                    },
                )
            elif method == "tools/list":
                send(i, result={"tools": [TOOL]})
            elif method == "ping":
                send(i, result={})
            elif method == "tools/call" and i not in pending:
                pending[i] = asyncio.create_task(call(i, params))
                pending[i].add_done_callback(lambda _, key=i: pending.pop(key, None))
            else:
                send(i, error={"code": -32601, "message": "Unsupported request"})
    finally:
        tasks = list(pending.values())
        for job in tasks:
            cancel_once(job)
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
