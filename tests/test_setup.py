"""Offline install and rollback tests using a fake platform and temporary home."""

import json
import plistlib
import tempfile
import tomllib
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import neon


class Install(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root = home / "Runtime"
        self.root.mkdir()
        self.work = home / "Example space"
        self.work.mkdir()
        self.loaded = False
        self.provider = None
        self.fail_refresh = False
        stack.enter_context(
            patch.multiple(
                neon,
                ROOT=self.root,
                MANIFEST=self.root / "installed.json",
                PENDING=self.root / "pending.json",
                PLIST=home / "test.plist",
                authorized=lambda *_: "agy",
                executable=lambda name: str(home / name),
                worker_args=lambda: [str(home / "codex")],
                check_selector=lambda _: None,
                run=self.command,
                refresh=self.refresh,
                current=lambda _: self.provider,
                running=lambda: self.loaded,
            )
        )
        sock = stack.enter_context(patch.object(neon.socket, "socket"))
        sock.return_value.__enter__.return_value.getsockname.return_value = (
            "127.0.0.1",
            12345,
        )
        self.files = neon.paths(self.work)

    def refresh(self, _, enabled):
        self.assertEqual(self.provider is not None, enabled)
        if self.fail_refresh:
            self.fail_refresh = False
            raise neon.SetupError("sync failed")

    def command(self, *args):
        if args[1] == "bootstrap":
            self.loaded = True
        elif args[1] == "bootout":
            self.loaded = False
        elif args[2] == "set":
            self.provider = json.loads(args[-1])
        elif args[2] == "unset":
            self.provider = None
        else:
            self.fail("Unexpected command")

    def test_round_trip(self):
        cfg = self.files["config"]
        cfg.parent.mkdir()
        initial = b"# unrelated setting\r\n[features]\r\nexample = true"
        cfg.write_bytes(initial)
        neon.apply(self.work)
        neon.apply(self.work)
        config = tomllib.loads(cfg.read_text())
        self.assertEqual(config["model"], "neon/antigravity-xhigh")
        self.assertEqual(config["model_reasoning_effort"], "xhigh")
        self.assertTrue(config["features"]["example"])
        self.assertTrue(self.loaded)
        self.assertEqual(
            plistlib.loads(self.files["launch"].read_bytes())["Sockets"]["Selector"][
                "SockNodeName"
            ],
            "127.0.0.1",
        )
        self.assertIn(
            "ocx-astra", json.loads(self.files["mcp"].read_text())["mcpServers"]
        )
        neon.destroy()
        neon.destroy()
        self.assertFalse(self.loaded)
        self.assertIsNone(self.provider)
        self.assertEqual(initial, cfg.read_bytes())
        self.assertTrue(all(not f.exists() for f in self.files.values() if f != cfg))

    def test_collision(self):
        existing = self.files["mcp"]
        existing.parent.mkdir()
        existing.write_text("{}")
        with self.assertRaises(neon.SetupError):
            neon.apply(self.work)
        self.assertEqual(existing.read_text(), "{}")
        self.assertFalse(self.loaded)

    def test_existing_model(self):
        with self.assertRaises(neon.SetupError):
            neon.project_config(b'model = "other"', "python", self.root)

    def test_drift(self):
        neon.apply(self.work)
        self.files["config"].write_text("# edited")
        with self.assertRaises(neon.SetupError):
            neon.destroy()
        self.assertEqual(self.files["config"].read_text(), "# edited")
        self.assertTrue(self.loaded)

    def test_provider_drift(self):
        neon.apply(self.work)
        self.provider["baseUrl"] = "changed"
        with self.assertRaises(neon.SetupError):
            neon.destroy()
        self.assertTrue(self.loaded)

    def test_interrupted_removal(self):
        cfg = self.files["config"]
        cfg.parent.mkdir()
        original = b"# existing"
        cfg.write_bytes(original)
        neon.apply(self.work)
        self.fail_refresh = True
        with self.assertRaises(neon.SetupError):
            neon.destroy()
        self.assertEqual(cfg.read_bytes(), original)
        self.assertTrue(self.loaded)
        neon.destroy()
        self.assertFalse(self.loaded)
        self.assertFalse(neon.PENDING.exists())

    def test_dead_selector(self):
        with (
            patch.object(neon, "check_selector", side_effect=neon.SetupError()),
            self.assertRaises(neon.SetupError),
        ):
            neon.apply(self.work)
        self.assertFalse(self.loaded)
        self.assertIsNone(self.provider)

    def test_rollback(self):
        self.fail_refresh = True
        with self.assertRaises(neon.SetupError):
            neon.apply(self.work)
        self.assertFalse(self.loaded)
        self.assertIsNone(self.provider)
        self.assertTrue(all(not path.exists() for path in self.files.values()))
        self.assertFalse(neon.PENDING.exists())


class Restart(unittest.TestCase):
    def test_waits_for_replacement(self):
        with (
            patch.object(neon.time, "sleep"),
            patch.object(neon, "live_pid", side_effect=[1, 1, None, 2, 2]),
            patch.object(neon, "run") as call,
        ):
            call.return_value.stdout = json.dumps(
                [{"namespaced": neon.MODEL, "defaultReasoningEffort": "xhigh"}]
            )
            neon.refresh("ocx", True)
            call.assert_any_call("ocx", "restart")
            call.assert_called_with("ocx", "models", "live", "--json")

    def test_desktop_refresh(self):
        with patch.object(neon, "run") as call:
            ok = {
                "success": True,
                "code": "stopped",
                "failed": [],
                "surviving": [],
                "desktopApp": {"relaunch": "started"},
            }
            call.return_value.stdout = json.dumps(ok)
            neon.restart_client("ocx")
            call.assert_called_once_with(
                "ocx", "system", "codex-restart", "--yes", "--json"
            )
            for bad in [
                {"failed": [123]},
                {"surviving": [123]},
                {"desktopApp": {"relaunch": "skipped"}},
                {"success": False},
                {"code": "enumeration_unavailable"},
            ]:
                call.return_value.stdout = json.dumps(ok | bad)
                with self.assertRaises(neon.SetupError):
                    neon.restart_client("ocx")
            call.return_value.stdout = json.dumps(
                ok | {"desktopApp": {"relaunch": "skipped", "reason": "picker_current"}}
            )
            neon.restart_client("ocx")
