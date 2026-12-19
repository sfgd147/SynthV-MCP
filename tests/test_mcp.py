"""Integration tests through two isolated stdio clients."""

import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import unquote

from client import HERE, connect, request
from settings import VERSION

CHANNEL = "1234abcd1234abcd"
SESSION = "a" * 32
TOKEN = f"42.{CHANNEL}.{SESSION}"
WRONG = f"42.{CHANNEL}." + "b" * 32
TIMEOUT = f"42.{CHANNEL}." + "c" * 32
EXPECTED = set(
    """status notes computed_pitch edit_note get_point set_point stop create_track add_notes
delete_notes set_lyrics set_points capabilities transport set_tempo set_meter mix_track remove_track
pronunciation voice_settings curve active_voice studio_status connect_editor open_project save_project
render_audio list_voices inspect_project create_project clone_project switch_voice configure_voice
attach_backing configure_render check_audio inspect_group edit_project_copy compare_projects create_preview extract_audio make_ab_audio render_status""".split()
)


class MockLua:
    def __init__(self, folder):
        self.folder = folder
        self.received = []

    async def run(self):
        path = self.folder / f"request.{CHANNEL}.txt"
        seen = set()
        while True:
            try:
                raw = path.read_bytes()
            except (FileNotFoundError, PermissionError):
                raw = b""
            if raw and raw not in seen:
                seen.add(raw)
                assert raw.endswith(b"\n") and b"\r" not in raw
                data = dict(line.split("=", 1) for line in raw.decode("ascii").splitlines())
                data = {k: unquote(v) for k, v in data.items()}
                self.received.append(data)
                rid = data["id"]
                assert re.fullmatch(r"[0-9a-f]{32}", rid)
                assert int(data["expires"]) >= int(time.time())
                output = self.folder / (rid + ".json")
                if data.get("project") == TIMEOUT[-32:]:
                    continue
                result = {"id": rid, "ok": True, "echo": data}
                if data.get("project") == WRONG[-32:]:
                    result = {"id": rid, "ok": False, "error": "Project changed"}
                assert data["channel"] == CHANNEL and data["bridge_version"] == VERSION
                result.update(channel=CHANNEL, bridge_version=VERSION, project=SESSION)
                encoded = json.dumps(result, ensure_ascii=False).encode()
                # Mimic a partially flushed JSON reply and a slow editor tick.
                output.write_bytes(encoded[:10])
                await asyncio.sleep(0.055)
                assert path.read_bytes() == raw, "Concurrent client clobbered the first request"
                if data["op"] == "stop":
                    # Hold the read handle across the response, denying Windows deletion.
                    with path.open("rb"):
                        output.write_bytes(encoded)
                        await asyncio.sleep(0.065)
                else:
                    output.write_bytes(encoded)
            await asyncio.sleep(0.005)


class StdioTest(unittest.IsolatedAsyncioTestCase):
    async def exercise_extensions(self, client, peer):
        group = dict(project=TOKEN, track=1, group=2, uuid="g1")
        create = dict(
            project=TOKEN, name="回声 · 耳语", source_track=1, source_group=2, gain_db=-9.5, pan=0.2
        )
        a = dict(onset=0, duration=352800000, pitch=62, lyrics="叮")
        b = dict(onset=a["duration"], duration=705600000, pitch=60, lyrics="咚", vibrato=0.45)
        p = dict(note=1, param="breathiness", value=0.17)
        q = dict(note=2, param="loudness", offset=88200000, remove=True)
        reject = [
            ("create_track", dict(project="x", name="  ")),
            ("create_track", dict(project="x", name="v", source_track=1)),
            ("create_track", dict(project="x", name="v", source_group=2)),
            ("create_track", dict(create, pan=1.1)),
            ("create_track", dict(create, gain_db=-25)),
            ("create_track", dict(name="voix")),
            ("add_notes", dict(group, notes=[])),
            ("add_notes", dict(group, notes=[dict(a, pitch=128)])),
            ("add_notes", dict(group, notes=[dict(b, onset=-1)])),
            ("add_notes", dict(group, notes=[dict(b, onset=2**53 - 1)])),
            ("add_notes", dict(group, notes=[a, dict(b, onset=a["duration"] - 1)])),
            ("add_notes", dict(group, notes=[b, a])),
            ("add_notes", dict(group, notes=[dict(a, temper=0.2)])),
            ("add_notes", dict(group, notes=[dict(a, lyrics="")])),
            ("add_notes", dict(group, notes=[dict(a, duration=0)])),
            ("delete_notes", dict(group, indices=[1])),
            ("delete_notes", dict(group, indices=[1, 1], expected_total=2)),
            ("delete_notes", dict(group, indices=[0, 1], expected_total=2)),
            ("delete_notes", dict(group, indices=[1, 3], expected_total=2)),
            ("edit_note", dict(group, note=1, duration=0)),
            ("edit_note", dict(group, note=1, onset=0.1)),
            ("edit_note", dict(group, note=1, onset=0, expected_duration=-1)),
            ("edit_note", dict(group, note=1, expected_onset=10)),
            ("edit_note", dict(group, note=1, onset=2**53 - 1, duration=1)),
            ("set_lyrics", dict(group, start=1, lyrics=["嗯", ""])),
            ("set_lyrics", dict(group, start=1, lyrics=["嗯", "啊\n"])),
            ("set_lyrics", dict(group, start=1, lyrics="不能自动分词")),
            ("set_lyrics", dict(group, start=1, lyrics=["啊"] * 129)),
            ("set_points", dict(group, points=[])),
            ("set_points", dict(group, points=[p, dict(p, offset=0, value=0.25)])),
            ("set_points", dict(group, points=[p, dict(q, value=0.1)])),
            ("set_points", dict(group, points=[dict(p, value=2)])),
            ("set_points", dict(group, points=[dict(p, param="unsupported")])),
            ("set_points", dict(group, points=[dict(q, remove=False)])),
            ("set_points", dict(group, points=[dict(q, offset=-1)])),
            ("set_points", dict(group, points=[dict(p, bad=3)])),
            ("transport", {"action": "pause"}),
            ("transport", dict(project="p", action="seek", seconds=0, beat=0)),
            ("transport", dict(project="p", action="loop", beat=4, end_beat=4)),
            ("set_tempo", dict(project="p", beat=0, remove=True)),
            ("set_meter", dict(project="p", measure=1, remove=True)),
            ("voice_settings", dict(group, action="write", mode="Mellow")),
            ("pronunciation", dict(group, note=1)),
            ("curve", dict(group, action="write", param="tension", points=[dict(position=1, value=2)])),
            ("curve", dict(group, action="write", param="tension", points=[dict(position=1, value=0.2)] * 2)),
            ("remove_track", {"project": "p", "track": 2}),
            ("render_audio", {"project": "p", "timeout_seconds": 999}),
        ]
        count = len(peer.received)
        for name, args in reject:
            with self.subTest(name=name, args=args):
                self.assertFalse((await request(client, name, args))["ok"])
        self.assertEqual(count, len(peer.received), "Rejected commands reached the Lua mailbox")

        async def sent(name, args, expected):
            count_before = len(peer.received)
            reply = await request(client, name, args)
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(count_before + 1, len(peer.received))
            fields = {
                k: v
                for k, v in reply["echo"].items()
                if k not in {"id", "op", "expires", "channel", "bridge_version"}
            }
            self.assertEqual(fields, {k: str(v) if k != "project" else SESSION for k, v in expected.items()})

        await sent("create_track", create, create)
        for op, fields in [
            ("transport", dict(group, action="seek", note=1)),
            ("voice_settings", dict(group, action="write", mode="Mellow", timbre=37)),
            ("pronunciation", dict(group, note=1, language="mandarin", phonemes="")),
        ]:
            await sent(op, fields, fields)
        await sent(
            "curve",
            dict(group, action="write", param="loudness", points=[dict(position=44, remove=True)]),
            dict(group, action="write", param="loudness", count=1, position_1=44, remove_1=1),
        )
        await sent(
            "add_notes",
            dict(group, notes=[a, b]),
            dict(
                group,
                count=2,
                onset_1=0,
                duration_1=a["duration"],
                pitch_1=62,
                lyrics_1="叮",
                onset_2=b["onset"],
                duration_2=b["duration"],
                pitch_2=60,
                lyrics_2="咚",
                vibrato_2=0.45,
            ),
        )
        timing = dict(group, note=1, onset=100, expected_onset=0, duration=200, expected_duration=300)
        await sent("edit_note", timing, timing)
        await sent(
            "delete_notes",
            dict(group, indices=[3, 1], expected_total=3),
            dict(group, count=2, note_1=3, note_2=1, expected_total=3),
        )
        texts = ["词=叮&💡", "咚 + 100%", "-"]
        await sent(
            "set_lyrics",
            dict(group, start=1, lyrics=texts),
            dict(group, count=3, start=1, lyrics_1=texts[0], lyrics_2=texts[1], lyrics_3="-"),
        )
        await sent(
            "set_points",
            dict(group, points=[p, q]),
            dict(
                group,
                count=2,
                note_1=1,
                param_1="breathiness",
                offset_1=0,
                value_1=0.17,
                note_2=2,
                param_2="loudness",
                offset_2=88200000,
                remove_2=1,
            ),
        )
        texts = ["🌒" * 64] * 128
        await sent(
            "set_lyrics",
            dict(group, start=1, lyrics=texts),
            dict(group, count=128, start=1, **{f"lyrics_{i}": v for i, v in enumerate(texts, 1)}),
        )

    async def test_roundtrip(self):
        # Explicitly isolate both MCP processes from the live editor's shared AppData mailbox.
        with tempfile.TemporaryDirectory(prefix="synthv-mock-") as d:
            script = Path(d) / "isolated_server.py"
            script.write_text(
                "import asyncio, importlib.util\n"
                "from pathlib import Path\n"
                f"spec = importlib.util.spec_from_file_location('under_test', {str(HERE / 'server.py')!r})\n"
                "server = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(server)\n"
                "server.RUNTIME = Path(__file__).resolve().parent / 'runtime'\n"
                "from bridge import exchange, Route\n"
                "async def mock_live(name, args, folder):\n"
                f"    return await exchange(name, args, folder, Route(42, {CHANNEL!r}))\n"
                "server.run_live = mock_live\n"
                "asyncio.run(server.main())\n",
                encoding="utf-8",
            )
            mailbox = script.parent / "runtime"
            peer = MockLua(mailbox)
            worker = asyncio.create_task(peer.run())
            try:
                async with connect(script) as (a, _), connect(script) as (b, _):
                    self.assertEqual(set((await request(a, "list", {}))["tools"]), EXPECTED)
                    addr = {"track": 1, "group": 2, "note": 1, "project": TOKEN}
                    point = dict(addr, param="tension")
                    rejected = [
                        ("edit_note", addr),
                        ("edit_note", dict(addr, pitch=128)),
                        ("edit_note", dict(addr, lyrics="x\ny")),
                        ("edit_note", dict(addr, vibrato=2.2)),
                        ("edit_note", dict(addr, pitch=65, unexpected=True)),
                        ("edit_note", dict(track=1, group=1, note=1, pitch=65)),
                        ("set_point", dict(point, value=1.1)),
                        ("set_point", dict(point, remove=True, value=0.4)),
                        ("set_point", dict(point, value=0.1, offset=-1)),
                        ("notes", dict(track=1, group=2, start=0)),
                        ("notes", dict(track=1, group=2, limit=500)),
                    ]
                    for name, args in rejected:
                        self.assertFalse((await request(a, name, args))["ok"], name)
                    self.assertEqual(peer.received, [])
                    await self.exercise_extensions(a, peer)
                    lyric = "叮 + %=🎵"
                    first, second, third = await asyncio.gather(
                        request(a, "edit_note", dict(addr, pitch=64, lyrics=lyric, vibrato=0.42)),
                        request(b, "get_point", point),
                        request(a, "notes", {"track": 1, "group": 2}),
                    )
                    self.assertEqual(first["echo"]["lyrics"], lyric)
                    self.assertEqual(second["echo"]["offset"], "0")
                    self.assertEqual(third["echo"]["limit"], "32")
                    self.assertEqual(len({x["id"] for x in peer.received}), len(peer.received))
                    for flag in (True, 1):
                        deleted = await request(a, "set_point", dict(point, remove=flag))
                        self.assertEqual(deleted["echo"]["remove"], "1")
                    updated = await request(a, "set_point", dict(point, value=0.0))
                    self.assertEqual(float(updated["echo"]["value"]), 0.0)
                    stale = await request(a, "edit_note", dict(addr, pitch=60, project=WRONG))
                    self.assertFalse(stale["ok"])
                    self.assertEqual(stale["error"], "Project changed")
                    timed = await request(a, "edit_note", dict(addr, pitch=60, project=TIMEOUT))
                    self.assertFalse(timed["ok"])
                    self.assertIn("3 s", timed["error"])
                    self.assertEqual(timed["code"], "NO_REPLY")
                    self.assertTrue(timed["may_have_applied"])
                    self.assertEqual(sum(x.get("project") == TIMEOUT[-32:] for x in peer.received), 1)
                    self.assertFalse((mailbox / f"request.{CHANNEL}.txt").exists())
                    self.assertTrue((await request(b, "status", {}))["ok"])
                    self.assertTrue((await request(b, "stop", {"project": TOKEN}))["ok"])
                    self.assertEqual(sorted(p.name for p in mailbox.iterdir()), [f"channel-{CHANNEL}.lock"])
            finally:
                worker.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await worker


if __name__ == "__main__":
    unittest.main()
