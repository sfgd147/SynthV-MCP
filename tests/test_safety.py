"""Failure injection for cancelled requests, offline imports and safe publication."""

import asyncio
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import server
import svp_files as sv
from bridge import CURRENT, BridgeError, Operation, Route, exchange, mailbox_lock


class Cancellation(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_waiter_does_not_send_after_lock_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            route = Route(92, "1" * 16)
            started = asyncio.Event()

            async def worker(*unused):
                started.set()
                return await exchange("status", {}, folder, route, timeout=0.05)

            async with mailbox_lock(folder, f"channel-{route.channel}"):
                with patch.object(server, "dispatch", side_effect=worker):
                    waiter = asyncio.create_task(server.call_tool("status", {}))
                    await started.wait()
                    active = list(server._inflight)
                    waiter.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await waiter
            reports = await asyncio.gather(*active)
            self.assertEqual(reports[0]["code"], "CANCELLED")
            self.assertFalse(reports[0]["may_have_applied"])
            self.assertFalse(list(folder.glob("request*")))

    async def test_cancelled_before_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / "cancelled.svp"
            token = CURRENT.set(Operation(cancelled=True))
            try:
                with self.assertRaises(BridgeError):
                    sv.run_file_tool("create_project", {"path": str(dest)})
                self.assertFalse(dest.exists())
                self.assertEqual(list(dest.parent.iterdir()), [])
            finally:
                CURRENT.reset(token)

    async def test_cli_stops_on_failed_batch(self):
        import io

        import client

        @contextlib.asynccontextmanager
        async def fake_connect():
            yield object(), None

        stdin = io.StringIO('{"op":"first"}\n{"op":"second"}\n')
        with (
            patch.object(client, "connect", fake_connect),
            patch.object(sys, "stdin", stdin),
            patch.object(client, "request", return_value={"ok": False}) as req,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(await client.run("batch", ""), 1)
        self.assertEqual(req.await_count, 1)
        self.assertEqual(json.loads(stdin.readline())["op"], "second")

    async def test_file_only_setup_does_not_require_valid_editor_paths(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"SYNTHV_MCP_HOME": "relative"}):
            dest = Path(tmp).resolve() / "offline.svp"
            result = await server.safe_dispatch("create_project", {"path": str(dest)})
            self.assertTrue(result["ok"], result)
            self.assertTrue((await server.safe_dispatch("inspect_project", {"path": str(dest)}))["ok"])


class Contracts(unittest.TestCase):
    def test_schemas(self):
        from jsonschema import Draft202012Validator

        names = [t.name for t in server.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        for t in server.TOOLS:
            with self.subTest(tool=t.name):
                Draft202012Validator.check_schema(t.inputSchema)
                self.assertIs(t.inputSchema["additionalProperties"], False)


if __name__ == "__main__":
    unittest.main()
