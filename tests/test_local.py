import asyncio
import runpy
import unittest
import uuid
from pathlib import Path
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
            "name": "delegate",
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

            async def cleanup(_):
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

    def test_during_setup(self):
        import fcntl
        import os

        fd = os.open(ROOT, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(agent["Refusal"], "setup is changing"):
                asyncio.run(agent["delegate"](self.req))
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

    def test_no_synthetic_turns(self):
        for role, content in [
            ("system", "foo"),
            ("user", "<environment_context>"),
            ("user", [{"type": "image_url"}]),
            ("assistant", "hi"),
        ]:
            self.data["messages"][-1] = {"role": role, "content": content}
            self.assertNotIn("tool_calls", ui["select"](self.data))


if __name__ == "__main__":
    unittest.main()
