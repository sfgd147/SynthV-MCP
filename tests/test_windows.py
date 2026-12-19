"""Protocol-level Windows adapter tests with no desktop, UI events or real projects."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import live
from bridge import BridgeError, Route, mailbox_lock
from settings import ROOT


def isolated_adapter():
    spec = importlib.util.spec_from_file_location("simulated_studio", ROOT / "studio_win.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules, {key: Mock() for key in ("win32api", "win32con", "win32gui", "win32process")}
    ):
        spec.loader.exec_module(module)
    return module


class WindowChoice(unittest.TestCase):
    def setUp(self):
        self.win = isolated_adapter()
        self.win.EXE.set(ROOT / "synthv-studio.exe")
        self.win.matching_windows = Mock(return_value=[6, 9])
        self.win.pid_of = lambda h: h * 10
        self.win.window_info = lambda h: dict(pid=h * 10, minimized=(h == 9))

    def test_no_default_foreground_window(self):
        jobs = SimpleNamespace(IsProcessInJob=lambda *_: False)
        with patch.dict(sys.modules, {"win32job": jobs}):
            result = self.win.describe()
        self.assertTrue(result["can_launch_from_server"])
        self.assertEqual(len(result["instances"]), 2)
        self.assertTrue(result["requires_pid"])
        with self.assertRaises(BridgeError) as error:
            self.win.studio(optional=True)
        self.assertEqual(error.exception.reply["code"], "AMBIGUOUS_EDITOR")
        self.win.SELECTED.set(90)
        self.assertEqual(self.win.studio(), 9)
        self.win.matching_windows.return_value = [6]
        with self.assertRaises(BridgeError) as gone:
            self.win.studio()
        self.assertEqual(gone.exception.reply["code"], "PID_GONE")

    def test_unknown_pid_cannot_spawn_a_replacement(self):
        self.win.SELECTED.set(500)
        with patch.object(self.win, "launch_project") as spawn, self.assertRaises(BridgeError):
            self.win.open_and_connect(Path("never.svp"), Path("never"))
        spawn.assert_not_called()

    def test_managed_job_declines_server_launch(self):
        jobs = SimpleNamespace(
            IsProcessInJob=lambda *_: True,
            JobObjectExtendedLimitInformation=9,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=8192,
            JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK=4096,
            QueryInformationJobObject=Mock(),
        )
        with patch.dict(sys.modules, {"win32job": jobs}):
            self.assertFalse(self.win.launch_is_safe())
            for flags, expected in [(8192, False), (12288, True), (0, True)]:
                jobs.QueryInformationJobObject.return_value = {"BasicLimitInformation": {"LimitFlags": flags}}
                self.assertEqual(self.win.launch_is_safe(standalone_cli=True), expected)
            jobs.QueryInformationJobObject.side_effect = OSError()
            self.assertFalse(self.win.launch_is_safe(standalone_cli=True))

    def test_disappearing_disabled_buttons(self):
        button = SimpleNamespace(CurrentName="Disconnect #" + "a" * 16, CurrentIsEnabled=True)
        panel = self.win.Panel.__new__(self.win.Panel)
        panel.buttons = [("Connect", "", None), (button.CurrentName, "", button)]
        self.assertTrue(panel.connected())
        self.assertEqual(panel.endpoint()[0], "a" * 16)
        panel.buttons.append(("Connect #" + "b" * 16, "", button))
        with self.assertRaises(BridgeError) as error:
            panel.endpoint()
        self.assertEqual(error.exception.reply["code"], "AMBIGUOUS_PANEL")


class DispatchChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.adapter = Mock()
        self.selections = []

        def worker(pid, fn, *args):
            self.selections.append(pid)
            return fn(*args)

        self.adapter.worker = worker
        self.stack.enter_context(patch.dict(sys.modules, {"studio_win": self.adapter}))
        self.stack.enter_context(patch.object(live, "os", SimpleNamespace(name="nt")))
        self.exchange = self.stack.enter_context(patch.object(live, "exchange", new_callable=AsyncMock))

    async def test_pid_rechecked_after_waiting(self):
        self.adapter.select_pid.return_value = 71
        self.adapter.resolve_route.side_effect = BridgeError("PID_GONE", "Editor closed")
        async with mailbox_lock(self.folder, "editor-71"):
            pending = asyncio.create_task(live.run_live("status", {}, self.folder))
            for _ in range(50):
                if self.adapter.select_pid.called:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(self.adapter.select_pid.called)
            self.adapter.resolve_route.assert_not_called()
        with self.assertRaises(BridgeError) as error:
            await pending
        self.assertEqual(error.exception.reply["code"], "PID_GONE")
        self.assertEqual(self.selections, [None, 71])
        self.exchange.assert_not_awaited()

    async def test_no_window_at_selection_can_only_launch_a_fresh_process(self):
        path = self.folder / "new.svp"
        path.touch()
        self.adapter.select_pid.return_value = None
        self.adapter.open_and_connect.return_value = Route(72, "1" * 16)
        self.exchange.return_value = {"ok": True, "filename": str(path)}
        await live.run_live("open_project", {"path": str(path)}, self.folder)
        self.adapter.open_and_connect.assert_called_once_with(path, self.folder, True)

    async def test_editor_rejection_survives_ui_preflight(self):
        self.adapter.resolve_route.return_value = Route(42, "1" * 16)
        failure = dict(ok=False, error="Save this project first", code="EDITOR_REJECTED")
        self.exchange.return_value = failure
        args = {"project": "42." + "1" * 16 + "." + "2" * 32}
        self.assertEqual(await live.run_live("save_project", args, self.folder), failure)
        self.adapter.save.assert_not_called()

    async def test_timeout_invalidates_only_the_chosen_route(self):
        self.adapter.resolve_route.return_value = Route(42, "1" * 16)
        for pid in (42, 43):
            (self.folder / f"instance-{pid}.json").write_text("{}")
        self.exchange.side_effect = BridgeError("NO_REPLY", "No response", uncertain=True)
        with self.assertRaises(BridgeError):
            await live.run_live("status", {"pid": 42}, self.folder)
        self.assertFalse((self.folder / "instance-42.json").exists())
        self.assertTrue((self.folder / "instance-43.json").exists())
        self.assertEqual(self.exchange.await_count, 1)


if __name__ == "__main__":
    unittest.main()
