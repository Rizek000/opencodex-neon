"""Codex stdio tool for an explicit task in the user's local Antigravity agent."""

import asyncio
import fcntl
import hashlib
import json
import os
import signal
import sys
import time
import uuid
from collections import Counter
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
    "name": "neon",
    "title": "Neon XHigh",
    "description": "Run a complete user task with Neon XHigh in the authorized project. Pass a task once, then use an empty object for the same turn's next update. Never use as a model API.",
    "inputSchema": {
        "type": "object",
        "properties": {"task": {"type": "string", "minLength": 1, "maxLength": 64000}},
        "additionalProperties": False,
    },
}


class Refusal(Exception):
    pass


# Only these labels leave the local CLI while a turn is running. Never
# forward arguments, tool output, generated text or arbitrary tool names.
ACTIVITIES = {
    "files": ("Reading files", "file read"),
    "search": ("Searching the project", "project search"),
    "edits": ("Editing files", "edit"),
    "command": ("Running a command", "command"),
    "web": ("Searching the web", "web search"),
    "astra": ("Checking with Astra", "Astra check"),
    "slack": ("Searching Slack", "Slack search"),
    "channel": ("Reading Slack channels", "channel read"),
    "thread": ("Reading Slack threads", "thread read"),
    "other": ("Using a tool", "other tool call"),
}


def category(step):
    name = step.get("tool_name")
    if not isinstance(name, str):
        return "other"
    if name == "call_mcp_tool":
        info = step.get("tool_info")
        args = info.get("parameters") if isinstance(info, dict) else None
        if not isinstance(args, dict):
            return "other"
        tool = args.get("ToolName")
        if not isinstance(tool, str):
            return "other"
        if tool == "ask_astra" and args.get("ServerName") == "ocx-astra":
            return "astra"
        if tool.startswith("slack_search"):
            return "slack"
        return {"slack_read_channel": "channel", "slack_read_thread": "thread"}.get(
            tool, "other"
        )
    return {
        "read_file": "files",
        "grep_search": "search",
        "find_by_name": "search",
        "list_dir": "search",
        "write_file": "edits",
        "edit_file": "edits",
        "run_command": "command",
        "search_web": "web",
    }.get(name, "other")


class Activity:
    def __init__(self):
        self.started = time.monotonic()
        self.proc = None
        self.finishing = False
        self.attached = asyncio.Event()
        self.attached.set()
        self.steps = {}
        self.changed = asyncio.Event()
        self.next_report = 0

    def set_attached(self, attached):
        # Codex can cancel an outstanding tool call, but sends no cancellation
        # between calls. Park the dedicated CLI group before returning progress.
        if self.attached.is_set() == attached:
            return
        # A tool may outlive the group leader.
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, signal.SIGCONT if attached else signal.SIGSTOP)
            except ProcessLookupError:
                pass
        if attached:
            self.attached.set()
        else:
            self.attached.clear()

    def update(self, step):
        if not isinstance(step, dict):
            return
        index = step.get("step_index")
        status = step.get("state")
        if step.get("step_type") != "tool" or type(index) is not int:
            return
        if status not in ("ACTIVE", "DONE", "ERROR"):
            return
        previous = self.steps.get(index)
        if previous and previous[0] != "ACTIVE":
            return
        label = category(step)
        if previous and label == "other":
            label = previous[1]
        if previous != (status, label):
            self.steps[index] = (status, label)
            self.changed.set()

    async def next_change(self):
        # Announce the first tool immediately. Group rapid changes together.
        await self.changed.wait()
        delay = self.next_report - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)

    def summary(self):
        if self.changed.is_set():
            self.next_report = time.monotonic() + 15
            self.changed.clear()
        elapsed = int(time.monotonic() - self.started)
        elapsed = (
            f"{elapsed // 60}m {elapsed % 60:02d}s" if elapsed >= 60 else f"{elapsed}s"
        )
        stage = "Waiting for Neon" if self.proc else "Connecting to Antigravity"
        if self.steps:
            stage = "Neon"
        counts = Counter()
        errors = 0
        for state, label in self.steps.values():
            if state == "ACTIVE":
                stage = ACTIVITIES[label][0]
            elif state == "DONE":
                counts[label] += 1
            else:
                errors += 1
        parts = [stage, elapsed]
        for label, count in counts.items():
            noun = ACTIVITIES[label][1]
            suffix = "" if count == 1 else "es" if noun.endswith("search") else "s"
            parts.append(f"{count} {noun}{suffix}")
        if errors:
            parts.append(f"{errors} failed tool call" + ("s" if errors != 1 else ""))
        return " · ".join(parts)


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
    if params.get("name") != TOOL["name"] or not isinstance(args, dict):
        raise Refusal("Expected the Neon project tool.")
    if not args:
        return thread, tid, None
    task = args.get("task")
    if (
        set(args) != {"task"}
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


async def finish_operation(operation):
    # Keep the chat lock through process creation and cleanup, even if
    # repeated cancellation arrives before we have a process handle.
    pending = asyncio.create_task(operation)
    cancelled = False
    while not pending.done():
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            cancelled = True
    return pending.result(), cancelled


async def launch(*args, **kwargs):
    proc, cancelled = await finish_operation(
        asyncio.create_subprocess_exec(*args, start_new_session=True, **kwargs)
    )
    if cancelled:
        await stop(proc)
        raise asyncio.CancelledError
    return proc


async def stop(proc, paused=False):
    _, cancelled = await finish_operation(stop_group(proc, paused))
    if cancelled:
        raise asyncio.CancelledError


async def stop_group(proc, paused):
    # A CLI may exit before its tools. Signal the private process group as a unit.
    # Never resume an abandoned group, even if a tool ignores SIGTERM.
    signals = [(signal.SIGKILL, 10)]
    if not paused:
        signals.insert(0, (signal.SIGTERM, 20))
    for sig, tries in signals:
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
    proc = await launch(
        *cmd,
        cwd=ROOT,
        env=ENV,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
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


async def delegate(thread, tid, task, activity):
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("Neon setup is changing. Try again after it completes.")
        return await run_task(thread, tid, task, activity)
    finally:
        os.close(fd)


async def run_task(thread, tid, task, activity):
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
        proc = await launch(
            *cmd,
            cwd=WORK,
            env=ENV,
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
                        # Initialization may finish while Codex is between polls.
                        await activity.attached.wait()
                        activity.proc = proc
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
                    elif event.get("event") == "step_update" and initialized:
                        activity.update(event.get("step_update"))
                    elif event.get("event") == "result" and initialized:
                        result = event["result"]
                        break
                # The last bytes may have been buffered before SIGSTOP.
                # Start the bounded exit wait only once the CLI can run again.
                await activity.attached.wait()
                activity.finishing = True
                return await finish_task(proc, result, diagnostics)
        finally:
            diagnostics.cancel()
            paused = activity.proc is not None and not activity.attached.is_set()
            activity.proc = None
            await stop(proc, paused)


class Turns:
    """Keep one CLI job per user turn. Only a matching poll may collect it."""

    def __init__(self):
        self.runs = {}
        self.jobs = set()

    def finished(self, job):
        self.jobs.discard(job)
        if not job.cancelled():
            # A disconnected client may never collect the final result.
            job.exception()

    def expire(self, key):
        job, _, _ = self.runs.pop(key)
        cancel_once(job)

    def idle(self, key):
        job, activity, _ = self.runs[key]
        if not job.done():
            self.expire(key)
            return
        # A late poll can still collect a finished reply or refusal, without
        # keeping a CLI process running. Never store results on disk.
        timer = asyncio.get_running_loop().call_later(120, self.expire, key)
        self.runs[key] = (job, activity, timer)

    async def close(self):
        for _, _, timer in self.runs.values():
            if timer:
                timer.cancel()
        self.runs.clear()
        for job in self.jobs:
            cancel_once(job)
        await asyncio.gather(*self.jobs, return_exceptions=True)

    async def poll(self, params, first=10, interval=50, lease=12):
        thread, tid, task = validate(params)
        key = (thread, tid)
        if task is not None:
            if key in self.runs:
                raise Refusal("Neon is already working on this turn.")
            activity = Activity()
            job = asyncio.create_task(delegate(thread, tid, task, activity))
            self.jobs.add(job)
            job.add_done_callback(self.finished)
        else:
            if key not in self.runs:
                raise Refusal(
                    "No live Neon task for this turn. Check for partial work before retrying."
                )
            job, activity, timer = self.runs[key]
            if timer is None:
                raise Refusal("This turn is already waiting for an update.")
            timer.cancel()
        self.runs[key] = (job, activity, None)
        changed = asyncio.create_task(activity.next_change())
        try:
            activity.set_attached(True)
            await asyncio.wait(
                {job, changed},
                timeout=first if task is not None else interval,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if activity.finishing and not job.done():
                # Do not suspend a process in its short exit grace period.
                await asyncio.shield(job)
            if job.done():
                answer = job.result()
                # An answer that looks like a progress record is still text.
                return "[Neon reply] " + answer
            activity.set_attached(False)
            message = "[Neon progress] " + activity.summary()
            timer = asyncio.get_running_loop().call_later(lease, self.idle, key)
            self.runs[key] = (job, activity, timer)
            return message
        finally:
            changed.cancel()
            if self.runs[key][2] is None:
                self.expire(key)
                await asyncio.gather(job, return_exceptions=True)


def send(i, **fields):
    print(json.dumps({"jsonrpc": "2.0", "id": i, **fields}), flush=True)


async def call(i, params, turns):
    failed = True
    try:
        text = await turns.poll(params)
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
    turns = Turns()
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
                pending[i] = asyncio.create_task(call(i, params, turns))
                pending[i].add_done_callback(lambda _, key=i: pending.pop(key, None))
            else:
                send(i, error={"code": -32601, "message": "Unsupported request"})
    finally:
        tasks = list(pending.values())
        for job in tasks:
            cancel_once(job)
        await asyncio.gather(*tasks, return_exceptions=True)
        await turns.close()


if __name__ == "__main__":
    asyncio.run(main())
