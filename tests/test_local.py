import asyncio
import runpy
import signal
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "src"
agent = runpy.run_path(str(ROOT / "agent.py"))
ui = runpy.run_path(str(ROOT / "selector.py"))


class Tests(unittest.TestCase):
    def setUp(self):
        self.thread = str(uuid.uuid4())
        self.meta = {
            "threadId": self.thread,
            "x-codex-turn-metadata": {
                "model": agent["ROUTE"],
                "thread_source": "user",
                "turn_trigger": "exec",
                "turn_id": str(uuid.uuid4()),
                "thread_id": self.thread,
            },
        }
        self.req = {
            "_meta": self.meta,
            "name": "neon",
            "arguments": {"task": "hello"},
        }
        self.data = {
            "model": ui["MODEL"],
            "messages": [
                {"role": "system", "content": "private context"},
                {"role": "user", "content": "old prompt"},
                {"role": "user", "content": "hello"},
            ],
            "tools": [{"function": {"name": "tool_search"}}],
        }

    def test_gate(self):
        self.assertEqual(agent["validate"](self.req)[-1], "hello")
        for k, v in [
            ("model", "other"),
            ("thread_source", "subagent"),
            ("turn_trigger", "auto"),
            ("thread_id", "different"),
        ]:
            with (
                patch.dict(self.meta["x-codex-turn-metadata"], {k: v}),
                self.assertRaises(agent["Refusal"]),
            ):
                agent["validate"](self.req)

    def test_repeated_cancel(self):
        async def scenario():
            reached = asyncio.Event()
            release = asyncio.Event()
            done = []

            async def cleanup(_, paused):
                self.assertFalse(paused)
                reached.set()
                await release.wait()
                done.append(True)

            with patch.dict(agent["stop"].__globals__, {"stop_group": cleanup}):
                task = asyncio.create_task(agent["stop"](None))
                await reached.wait()
                agent["cancel_once"](task)
                await asyncio.sleep(0)
                agent["cancel_once"](task)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(done, [True])

        asyncio.run(scenario())

    def test_app_project_chat(self):
        turn = self.meta["x-codex-turn-metadata"]
        turn.update(
            thread_source="agent_created_thread",
            turn_trigger="app_tool_create_thread",
            session_id=self.thread,
        )
        with self.assertRaises(agent["Refusal"]):
            agent["validate"](self.req)
        turn["turn_trigger"] = "user_message"
        self.assertEqual(agent["validate"](self.req)[-1], "hello")
        for key, val in [
            ("thread_source", "subagent"),
            ("turn_trigger", "auto"),
            ("session_id", "other"),
        ]:
            with patch.dict(turn, {key: val}), self.assertRaises(agent["Refusal"]):
                agent["validate"](self.req)

    def test_desktop(self):
        turn = self.meta["x-codex-turn-metadata"]
        del turn["thread_source"], turn["turn_trigger"]
        with self.assertRaises(agent["Refusal"]):
            agent["validate"](self.req)
        turn["session_id"] = self.thread
        self.assertEqual(agent["validate"](self.req)[-1], "hello")
        for key, val in [
            ("session_id", "other"),
            ("turn_trigger", "auto"),
            ("thread_source", "subagent"),
        ]:
            with patch.dict(turn, {key: val}), self.assertRaises(agent["Refusal"]):
                agent["validate"](self.req)

    def test_composer_submissions(self):
        turn = self.meta["x-codex-turn-metadata"]
        turn.update(session_id=self.thread)
        for origin in ("user", "agent_created_thread"):
            for trigger in (
                "composer",
                "edit_user_message",
                "composer_queue",
                "composer_queue_run_now",
            ):
                with self.subTest(origin=origin, trigger=trigger):
                    turn.update(thread_source=origin, turn_trigger=trigger)
                    self.assertEqual(agent["validate"](self.req)[-1], "hello")
                    for field, value in [
                        ("thread_source", "subagent"),
                        ("session_id", "other"),
                    ]:
                        with (
                            patch.dict(turn, {field: value}),
                            self.assertRaises(agent["Refusal"]),
                        ):
                            agent["validate"](self.req)
        for trigger in (
            "reconnect",
            "app_update_resume",
            "app_tool_create_thread",
            "app_tool_send_message",
            "safety_buffer_retry",
            "automation_cron_run",
            "composer_predictions",
            "unknown",
        ):
            with (
                patch.dict(turn, turn_trigger=trigger),
                self.assertRaises(agent["Refusal"]),
            ):
                agent["validate"](self.req)

    def test_partial_result(self):
        check = agent["task_result"]
        result = {"status": "SUCCESS", "response": "A useful summary."}
        self.assertEqual(check(result, 0), result["response"])
        result["denied_actions"] = [
            {"action": "read_file", "display_name": "private path"}
        ]
        with self.assertRaises(agent["Refusal"]) as err:
            check(result, 0)
        msg = str(err.exception)
        self.assertIn("file read", msg)
        self.assertNotIn(result["response"], msg)
        self.assertNotIn("private path", msg)
        result["response"] = ""
        with self.assertRaisesRegex(agent["Refusal"], "file read"):
            check(result, 0)

    def test_cli_notice(self):
        async def test(text):
            stream = asyncio.StreamReader()
            stream.feed_data(b"." * 8170 + text)
            stream.feed_eof()
            return await agent["permission_notice"](stream)

        notice = (
            b"permission that headless mode cannot prompt for, so it was auto-denied."
        )
        self.assertTrue(asyncio.run(test(notice)))
        self.assertFalse(asyncio.run(test(b"unrelated permission warning")))
        with self.assertRaisesRegex(agent["Refusal"], "blocked"):
            agent["task_result"]({"status": "SUCCESS", "response": "Done"}, 0, True)

    def test_inherited_pipe(self):
        class Exited:
            async def wait(self):
                return 0

        async def scenario():
            pipe = asyncio.StreamReader()
            pending = asyncio.create_task(agent["permission_notice"](pipe))
            with self.assertRaisesRegex(agent["Refusal"], "close cleanly"):
                await agent["finish_task"](
                    Exited(), {"status": "SUCCESS"}, pending, grace=0.01
                )
            self.assertTrue(pending.cancelled())

        asyncio.run(scenario())

    def test_during_setup(self):
        import fcntl
        import os

        fd = os.open(ROOT, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(agent["Refusal"], "setup is changing"):
                asyncio.run(agent["Turns"]().poll(self.req))
        finally:
            os.close(fd)

    def test_shape(self):
        for change in [
            {"task": ""},
            {"task": "x" * 64001},
            {"task": "hi", "workspace": "other"},
        ]:
            with (
                patch.dict(self.req, {"arguments": change}),
                self.assertRaises(agent["Refusal"]),
            ):
                agent["validate"](self.req)

    def test_dispatch(self):
        import json

        for name in ["tool_search", ui["TOOL"]]:
            result = ui["select"](self.data)
            call = result["tool_calls"][0]
            self.assertEqual(call["function"]["name"], name)
            self.assertNotIn("private context", str(result))
            self.assertNotIn("old prompt", str(result))
            if name == ui["TOOL"]:
                self.assertEqual(
                    json.loads(call["function"]["arguments"]), {"task": "hello"}
                )
            self.data["messages"].extend(
                [
                    result,
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "Wall time: 0.123 seconds\nOutput:answer",
                    },
                ]
            )
            self.data["tools"].append({"function": {"name": ui["TOOL"]}})
        self.assertEqual(
            ui["select"](self.data), {"role": "assistant", "content": "answer"}
        )
        self.data["messages"].append({"role": "system", "content": "clock"})
        self.assertEqual(
            ui["select"](self.data), {"role": "assistant", "content": "answer"}
        )
        self.data["messages"].pop()
        self.data["messages"][-1]["tool_call_id"] = "other"
        self.assertNotIn("answer", str(ui["select"](self.data)))

    def test_upgrade_rediscovers_live_tool_in_existing_chat(self):
        import json

        # A previous tool search can survive in the conversation even though
        # the server no longer implements delegate.
        tools = self.data["tools"]
        tools.append({"function": {"name": "mcp__neon_agent__delegate"}})
        search = ui["select"](self.data)
        call = search["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "tool_search")
        self.assertNotIn("hello", str(call))
        self.data["messages"].extend(
            [
                search,
                {"role": "tool", "tool_call_id": call["id"], "content": "found"},
            ]
        )
        self.assertNotIn("tool_calls", ui["select"](self.data))
        expected = "mcp__neon_agent__" + agent["TOOL"]["name"]
        tools.append({"function": {"name": expected}})
        start = ui["select"](self.data)
        self.assertIn("Starting Neon", start["content"])
        fn = start["tool_calls"][0]["function"]
        self.assertEqual(fn["name"], expected)
        self.assertEqual(json.loads(fn["arguments"]), {"task": "hello"})

    def test_upgrade_finishes_legacy_call_without_replaying(self):
        start = ui["action"](ui["LEGACY"], {"task": "hello"})
        self.data["messages"].extend(
            [
                start,
                {
                    "role": "tool",
                    "tool_call_id": start["tool_calls"][0]["id"],
                    "content": "[Neon progress] old answer",
                },
            ]
        )
        self.assertEqual(
            ui["select"](self.data), ui["final"]("[Neon progress] old answer")
        )

    def test_no_synthetic_turns(self):
        for role, content in [
            ("system", "foo"),
            ("user", "<environment_context>"),
            ("user", [{"type": "image_url"}]),
            ("assistant", "hi"),
        ]:
            self.data["messages"][-1] = {"role": role, "content": content}
            self.assertNotIn("tool_calls", ui["select"](self.data))

    def test_activity_is_sanitized_and_deduplicated(self):
        activity = agent["Activity"]()
        for invalid in [None, "invalid", [], {"step_type": "tool"}]:
            activity.update(invalid)
        step = {
            "step_type": "tool",
            "step_index": 1,
            "state": "ACTIVE",
            "tool_name": "call_mcp_tool",
            "tool_info": {
                "parameters": {"ToolName": "slack_read_thread", "Arguments": "private"}
            },
        }
        activity.update(step)
        self.assertIn("Reading Slack threads", activity.summary())
        activity.update(dict(step, state="DONE", tool_info={}))
        activity.update(step)
        activity.update(dict(step, step_index=2, state="DONE"))
        activity.update(dict(step, step_index=3, state="ERROR"))
        activity.update(dict(step, step_index=4, tool_name="private"))
        activity.update({"step_type": "agent_response", "text_delta": "private"})
        summary = activity.summary()
        self.assertIn("2 thread reads", summary)
        self.assertIn("1 failed", summary)
        self.assertNotIn("private", summary)
        for invalid in [
            dict(step, tool_info=1),
            dict(step, tool_name=[]),
            dict(step, tool_info={"parameters": {"ToolName": {}}}),
        ]:
            self.assertEqual(agent["category"](invalid), "other")

    def test_cancel_during_launch(self):
        async def scenario():
            started, release = asyncio.Event(), asyncio.Event()
            stopped = []
            proc = object()

            async def spawn(*args, **kwargs):
                self.assertIs(kwargs["start_new_session"], True)
                started.set()
                await release.wait()
                return proc

            async def cleanup(target, paused):
                self.assertFalse(paused)
                stopped.append(target)

            with (
                patch.object(asyncio, "create_subprocess_exec", spawn),
                patch.dict(agent["launch"].__globals__, stop_group=cleanup),
            ):
                task = asyncio.create_task(agent["launch"]("synthetic"))
                await started.wait()
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(stopped, [proc])

        asyncio.run(scenario())

    def test_delayed_denial_after_progress(self):
        async def scenario():
            finish = asyncio.Event()

            async def run(thread, turn, task, activity):
                activity.update(
                    {
                        "step_type": "tool",
                        "step_index": 1,
                        "state": "ACTIVE",
                        "tool_name": "call_mcp_tool",
                        "tool_info": {
                            "parameters": {
                                "ServerName": "ocx-astra",
                                "ToolName": "ask_astra",
                            }
                        },
                    }
                )
                await finish.wait()
                raise agent["Refusal"]("Action blocked")

            self.data["tools"].append({"function": {"name": ui["TOOL"]}})
            turns = agent["Turns"]()
            with (
                patch.dict(agent["Turns"].poll.__globals__, delegate=run),
                patch.dict(
                    agent["call"].__globals__,
                    send=lambda i, result: sent.append(result),
                ),
            ):
                msg = ui["select"](self.data)
                text = await asyncio.wait_for(turns.poll(self.req, lease=0.01), 1)
                self.assertIn("Checking with Astra", text)
                self.data["messages"].extend(
                    [
                        msg,
                        {
                            "role": "tool",
                            "content": text,
                            "tool_call_id": msg["tool_calls"][0]["id"],
                        },
                    ]
                )
                again = ui["select"](self.data)
                finish.set()
                await asyncio.sleep(0.03)
                sent = []
                await agent["call"](1, dict(self.req, arguments={}), turns)
                self.assertTrue(sent[0]["isError"])
                self.data["messages"].extend(
                    [
                        again,
                        {
                            "role": "tool",
                            "content": sent[0]["content"][0]["text"],
                            "tool_call_id": again["tool_calls"][0]["id"],
                        },
                    ]
                )
                self.assertEqual(
                    ui["select"](self.data),
                    {"role": "assistant", "content": "Action blocked"},
                )
                self.assertFalse(turns.runs)
                await turns.close()

        asyncio.run(scenario())

    def test_progress_dispatch(self):
        import json

        self.data["tools"].append({"function": {"name": ui["TOOL"]}})
        result = ui["select"](self.data)
        self.assertIn("Neon", result["content"])
        for output in [
            "[Neon progress] Reading files",
            "[Neon reply] [Neon progress] reply",
        ]:
            call = result["tool_calls"][0]
            self.assertEqual(call["function"]["name"], ui["TOOL"])
            self.data["messages"].extend(
                [
                    result,
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "Wall time: 0.1 seconds\nOutput:" + output,
                    },
                ]
            )
            result = ui["select"](self.data)
            if output.startswith("[Neon progress]"):
                self.assertEqual(result["content"], "Reading files")
                self.assertEqual(
                    json.loads(result["tool_calls"][0]["function"]["arguments"]), {}
                )
        self.assertEqual(
            result, {"role": "assistant", "content": "[Neon progress] reply"}
        )

    def test_same_turn_only(self):
        calls = []
        signals = []

        async def run(thread, turn, task, activity):
            calls.append(task)
            # The group may contain live tools after its leader exits.
            activity.proc = SimpleNamespace(pid=42, returncode=0)
            await finish.wait()
            await activity.attached.wait()
            return "answer"

        async def scenario():
            turns = agent["Turns"]()
            check = dict(self.req, arguments={})
            text = await turns.poll(self.req, first=0.01)
            self.assertIn("Waiting for Neon", text)
            self.assertEqual(signals, [(42, signal.SIGSTOP)])
            with self.assertRaises(agent["Refusal"]):
                await turns.poll(self.req)
            with (
                patch.dict(
                    self.meta["x-codex-turn-metadata"], turn_id=str(uuid.uuid4())
                ),
                self.assertRaises(agent["Refusal"]),
            ):
                await turns.poll(check)
            self.assertEqual(signals, [(42, signal.SIGSTOP)])
            finish.set()
            self.assertEqual(await turns.poll(check), "[Neon reply] answer")
            self.assertEqual(signals[-1], (42, signal.SIGCONT))
            with self.assertRaises(agent["Refusal"]):
                await turns.poll(check)
            self.assertEqual(calls, ["hello"])
            await turns.close()

        finish = asyncio.Event()
        with (
            patch.dict(agent["Turns"].poll.__globals__, delegate=run),
            patch.object(agent["os"], "killpg", lambda *args: signals.append(args)),
        ):
            asyncio.run(scenario())

    def test_abandoned_group_never_resumes(self):
        signals = []

        def killpg(pid, sig):
            if sig == 0:
                raise ProcessLookupError
            signals.append(sig)

        async def exited():
            return 0

        with patch.object(agent["os"], "killpg", killpg):
            proc = SimpleNamespace(pid=42, wait=exited)
            asyncio.run(agent["stop"](proc, paused=True))
        self.assertEqual(signals, [signal.SIGKILL])

    def test_exit_grace_is_not_interrupted_by_progress(self):
        async def run(thread, turn, task, activity):
            activity.finishing = True
            activity.changed.set()
            await asyncio.sleep(0.01)
            return "finished"

        async def scenario():
            turns = agent["Turns"]()
            self.assertEqual(await turns.poll(self.req), "[Neon reply] finished")
            self.assertFalse(turns.runs)
            await turns.close()

        with patch.dict(agent["Turns"].poll.__globals__, delegate=run):
            asyncio.run(scenario())

    def test_disconnect_before_initialization_prevents_submission(self):
        async def run(thread, turn, task, activity):
            await initialized.wait()
            await activity.attached.wait()
            sent.append(task)

        async def scenario():
            turns = agent["Turns"]()
            await turns.poll(self.req, first=0.01)
            initialized.set()
            await asyncio.sleep(0)
            await turns.close()
            self.assertEqual(sent, [])

        sent = []
        initialized = asyncio.Event()
        with patch.dict(agent["Turns"].poll.__globals__, delegate=run):
            asyncio.run(scenario())

    def test_stop_or_abandon(self):
        async def run(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def scenario(mode):
            turns = agent["Turns"]()
            if mode == "cancel":
                task = asyncio.create_task(turns.poll(self.req))
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            else:
                await turns.poll(self.req, first=0.01, lease=0.01)
                if mode == "close":
                    await turns.close()
            await asyncio.wait_for(stopped.wait(), 1)
            self.assertFalse(turns.runs)
            await turns.close()

        with patch.dict(agent["Turns"].poll.__globals__, delegate=run):
            for mode in ("cancel", "close", "expire"):
                started, stopped = asyncio.Event(), asyncio.Event()
                asyncio.run(scenario(mode))


if __name__ == "__main__":
    unittest.main()
