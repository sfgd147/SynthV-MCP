"""A generated, song-sized transaction over real MCP stdio. No user data."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import svp_files as sv
from client import connect, request

STEP = sv.QUARTER // 2


class Workload(unittest.IsolatedAsyncioTestCase):
    async def test_four_track_edit_and_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            src, dest = root / "source.svp", root / "output.svp"
            obj = sv._create(dict(bars=64))
            edits = []
            for i in range(4):
                if i:
                    extra = sv._create(dict(bars=64, name=f"Voice {i + 1}"))
                    extra["tracks"][0]["dispOrder"] = i
                    obj["tracks"].extend(extra["tracks"])
                    obj["library"].extend(extra["library"])
                notes = [
                    dict(onset=n * STEP, duration=STEP - 1, pitch=58 + (n % 9), lyrics="ら")
                    for n in range(204 + int(i < 3))
                ]
                points = [
                    dict(
                        param=("loudness" if j % 2 else "tension"),
                        position=j * (STEP // 8),
                        value=round((j % 11 - 5) / 10, 2),
                    )
                    for j in range(1330 + int(i < 3))
                ]
                edits.append(
                    dict(track=i + 1, group=2, uuid=obj["library"][i]["uuid"], add=notes, points=points)
                )
            sv._render(obj, {}, src)
            with patch.object(sv, "DB_ROOT", root / "empty"):
                digest = sv._publish(src, obj)["sha256"]
            payload = dict(source=str(src), path=str(dest), sha256=digest, edits=edits)
            self.assertGreater(len(json.dumps(payload).encode()), 131072)
            async with connect() as (session, _):
                result = await request(session, "edit_project_copy", payload)
                self.assertTrue(result["ok"], result)
                self.assertEqual(sum(row["points"] for row in result["edits"]), 5323)
                self.assertEqual(sum(row["notes"] for row in result["tracks"]), 819)
                last = await request(
                    session,
                    "inspect_group",
                    dict(path=str(dest), track=4, group=2, param="tension", start=204),
                )
                self.assertEqual(last["total_points"], 665)
                self.assertEqual(last["notes"][0]["onset"], 203 * STEP)
                self.assertEqual(sv._load(src)[1], digest)
                self.assertEqual(sv._load(dest)[1], result["sha256"])


if __name__ == "__main__":
    unittest.main()
