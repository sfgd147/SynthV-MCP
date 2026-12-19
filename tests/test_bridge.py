"""Real mailbox and route invariants in isolated workspaces."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from bridge import BridgeError, Route, _clear_orphans, exchange, mailbox_lock, target_pid
from live import candidates
from settings import VERSION


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.route = Route(321, "a" * 16)
        self.project = "321." + "a" * 16 + "." + "b" * 32

    def test_target_and_prefix(self):
        args = dict(project=self.project, pid=321, track=1)
        self.assertEqual(target_pid(args), 321)
        self.assertEqual(self.route.encode(args), {"project": "b" * 32, "track": 1})
        self.assertEqual(args["pid"], 321)
        self.assertEqual(
            self.route.decode(
                dict(id="test", project="b" * 32, ok=True, bridge_version=VERSION, channel="a" * 16), "test"
            )["project"],
            self.project,
        )
        for wrong in [
            dict(project=self.project, pid=323),
            dict(project="old-token"),
            dict(project=self.project.replace("a", "c")),
            dict(pid=222),
        ]:
            with self.assertRaises(BridgeError) as rejected:
                self.route.encode(wrong)
            self.assertFalse(rejected.exception.reply["may_have_applied"])

    def test_invalid_reply_cannot_supply_a_token(self):
        valid = dict(id="test", project="b" * 32, ok=True, bridge_version=VERSION, channel="a" * 16)
        for k, v in (
            ("id", "other"),
            ("ok", 1),
            ("channel", "a"),
            ("bridge_version", "3.0.0"),
            ("project", "old_token"),
        ):
            with self.assertRaises(BridgeError) as rejected:
                self.route.decode(dict(valid, **{k: v}), "test")
            self.assertTrue(rejected.exception.reply["may_have_applied"])
        failure = self.route.decode(dict(valid, ok=False, error="Group changed"), "test")
        self.assertNotIn("project", failure)

    def test_group_candidates_omit_instrumental_and_empty(self):
        state = dict(
            tracks=[
                dict(
                    track=1,
                    groups=[
                        dict(instrumental=False, group=1, notes=0, uuid="main"),
                        dict(instrumental=False, group=2, notes=4, uuid="g"),
                        dict(instrumental=True, group=3, notes=4, uuid="audio"),
                        dict(instrumental=False, group=4, notes=4, uuid="g"),
                    ],
                )
            ]
        )
        result = candidates(state)["nonempty_vocal_groups"]
        self.assertEqual([r["group"] for r in result], [2, 4])
        self.assertEqual([r["references"] for r in result], [2, 2])


class MailboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.route = Route(1, "0" * 16)
        self.path = self.folder / f"request.{self.route.channel}.txt"

    async def test_timeout_cleanup_and_no_send_while_locked(self):
        async with mailbox_lock(self.folder, "test"):
            with self.assertRaises(BridgeError) as error:
                async with mailbox_lock(self.folder, "test", 0.03):
                    self.fail("Acquired a second lock")
            self.assertFalse(error.exception.reply["may_have_applied"])
        with self.assertRaises(BridgeError) as timeout:
            await exchange("status", {}, self.folder, self.route, timeout=0.03)
        self.assertTrue(timeout.exception.reply["may_have_applied"])
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.folder.glob("*.tmp")))

    async def test_cancelled_exchange_cleans_mailbox(self):
        pending = asyncio.create_task(exchange("status", {}, self.folder, self.route))
        await asyncio.sleep(0.04)
        self.assertTrue(self.path.exists())
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertFalse(self.path.exists())
        async with mailbox_lock(self.folder, "channel-" + self.route.channel, 0.05):
            pass

    async def test_two_channels_can_make_progress_at_once(self):
        routes = [self.route, Route(2, "1" * 16)]
        tasks = [asyncio.create_task(exchange("status", {}, self.folder, r)) for r in routes]
        await asyncio.sleep(0.06)
        for route in reversed(routes):
            payload = (self.folder / f"request.{route.channel}.txt").read_text()
            data = dict(line.split("=", 1) for line in payload.splitlines())
            rid = data["id"]
            (self.folder / (rid + ".json")).write_text(
                json.dumps(
                    dict(ok=True, id=rid, channel=route.channel, bridge_version=VERSION, project="e" * 32)
                )
            )
        results = await asyncio.gather(*tasks)
        self.assertEqual([r["pid"] for r in results], [1, 2])
        self.assertFalse(list(self.folder.glob("request.*.txt")))

    async def test_stale_cleanup_is_narrow(self):
        old = time.time() - 8000
        for name in [
            "a" * 32 + ".json",
            "b" * 32 + ".tmp",
            "request." + "c" * 16 + ".txt",
            "score.svp",
            "notes.txt",
            "instance-2.json",
            "request.txt",
        ]:
            path = self.folder / name
            path.write_bytes(b"old")
            os.utime(path, (old, old))
        fresh = self.folder / ("d" * 32 + ".json")
        fresh.write_bytes(b"new")
        _clear_orphans(self.folder)
        self.assertEqual(
            {p.name for p in self.folder.iterdir()},
            {"score.svp", "notes.txt", "instance-2.json", "request.txt", fresh.name},
        )


if __name__ == "__main__":
    unittest.main()
