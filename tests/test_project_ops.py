"""Regression coverage for multi-group atomic publication and isolated previews."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import project_ops as ops
import svp_files as sv

Q = sv.QUARTER


class SavedEdits(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "最初.svp"
        self.dest = self.root / "第二版.svp"
        self.override = patch.object(sv, "DB_ROOT", self.root / "db")
        self.override.start()
        self.addCleanup(self.override.stop)
        self.obj = sv._create({"name": "Main", "bars": 4})
        sv._render(self.obj, {}, self.source)
        self.obj["custom"] = {"test": "kept"}
        self.group = self.obj["library"][0]
        self.track = self.obj["tracks"][0]
        self.main = self.track["mainGroup"]
        self.target = dict(track=1, group=2, uuid=self.group["uuid"])
        self.main_target = dict(track=1, group=1, uuid=self.main["uuid"])
        self.group["notes"] = [
            ops.new_note(dict(onset=(i + 1) * Q, duration=Q, pitch=64 + i, lyrics=text))
            for i, text in enumerate("おはよう")
        ]
        self.group["parameters"]["tension"]["points"] = [Q, 0.1, Q * 3, 0.4]
        self.change = dict(
            self.target,
            patches=[dict(note=2, lyrics="か", pitch=69, vibrato=0.7)],
            remove=[1],
            add=[dict(onset=6 * Q, duration=Q, pitch=70, lyrics="ら")],
            points=[
                dict(position=Q, param="tension", remove=True),
                dict(position=2 * Q, param="pitchDelta", value=-22.5),
            ],
        )
        self.write_source()

    def write_source(self):
        self.original = json.dumps(self.obj).encode() + b"\0"
        self.source.write_bytes(self.original)
        self.args = dict(
            source=str(self.source), path=str(self.dest), sha256=hashlib.sha256(self.original).hexdigest()
        )

    def edit(self, edits=None, **extra):
        return ops.run_project_op("edit_project_copy", dict(self.args, edits=edits or [self.change], **extra))

    def preview(self, **extra):
        return ops.run_project_op(
            "create_preview", {**self.args, **self.target, "start": 2 * Q, "end": 4 * Q, **extra}
        )

    def test_preview_and_commit(self):
        preview = self.edit(dry_run=True)
        self.assertFalse(preview["published"])
        self.assertFalse(self.dest.exists())
        committed = self.edit()
        self.assertEqual(committed["edits"], preview["edits"])
        result, digest = sv._load(self.dest)
        self.assertEqual(digest, committed["sha256"])
        self.assertEqual(result["custom"], self.obj["custom"])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertNotEqual(result["uuid"], self.obj["uuid"])
        self.assertEqual(result["renderConfig"]["filename"], self.dest.stem)
        notes = result["library"][0]["notes"]
        self.assertEqual("".join(n["lyrics"] for n in notes), "かようら")
        self.assertEqual(notes[0]["uuid"], self.group["notes"][1]["uuid"])
        curve = result["library"][0]["parameters"]
        self.assertEqual(curve["pitchDelta"]["points"], [Q * 2, -22.5])
        self.assertEqual(curve["tension"]["points"], [Q * 3, 0.4])
        view = ops.run_project_op(
            "inspect_group", dict(path=str(self.dest), param="pitchDelta", limit=1, **self.target)
        )
        self.assertEqual(view["next_start"], 2)
        self.assertEqual(view["points"], [dict(position=2 * Q, value=-22.5)])
        with self.assertRaises(ValueError):
            self.edit()
        self.assertEqual(sv._load(self.dest)[1], digest)

    def test_multi_group_failure_publishes_nothing(self):
        bad = dict(self.main_target, points=[dict(position=0, param="loudness", value=15)])
        with self.assertRaisesRegex(ValueError, "loudness"):
            self.edit([self.change, bad])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(self.dest.exists())
        ok = dict(self.main_target, points=[dict(position=0, param="loudness", value=-3)])
        self.assertEqual(len(self.edit([self.change, ok])["edits"]), 2)

    def test_optimistic_concurrency(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.edit(sha256="0" * 64)
        original_load = sv._load

        def changed(path):
            result = original_load(path)
            if path == self.source:
                self.source.write_bytes(self.original + b"\0")
            return result

        with (
            patch.object(sv, "_load", side_effect=changed),
            self.assertRaisesRegex(ValueError, "during validation"),
        ):
            self.edit()
        self.assertFalse(self.dest.exists())

    def test_conflicts_and_malformed_inputs(self):
        for changes in (
            [dict(self.change, uuid="wrong")],
            [self.change, self.change],
            [dict(self.target, remove=[5])],
            [dict(self.change, remove=[2])],
            [dict(self.change, patches=[dict(note=2)])],
            [dict(self.change, patches=[dict(note=2, onset=3 * Q)])],
            [dict(self.change, add=[dict(onset=16 * Q, duration=1, pitch=1, lyrics="x")])],
            [dict(self.change, points=[dict(param="tension", position=12, remove=True)])],
            [dict(self.change, points=[dict(param="tension", position=Q, value=0.1)] * 2)],
            [dict(self.change, points=[dict(param="tension", position=Q, value=0, remove=True)])],
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.edit(changes)
            self.assertFalse(self.dest.exists())
            self.assertEqual(self.original, self.source.read_bytes())

    def test_reject_shared_or_unsupported(self):
        self.track["groups"].append(dict(self.track["groups"][0]))
        self.write_source()
        with self.assertRaisesRegex(ValueError, "shared"):
            self.edit()
        self.obj["version"] = 999
        self.write_source()
        with self.assertRaisesRegex(ValueError, "version"):
            self.preview()
        self.assertFalse(self.dest.exists())

    def test_diff_resolves_insertions_by_note_id(self):
        self.edit()
        result = ops.run_project_op("compare_projects", dict(a=str(self.source), b=str(self.dest), limit=2))
        self.assertEqual(result["counts"], dict(note_removed=1, note_added=1, note_changed=1, curve=2))
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["examples"]), 2)
        same = ops.run_project_op("compare_projects", dict(a=str(self.source), b=str(self.source)))
        self.assertTrue(same["byte_identical"])
        self.assertEqual(same["counts"], {})

    def test_true_preview_preserves_tempo_and_rebases_notes(self):
        self.track["groups"][0]["blickOffset"] = 5 * Q
        self.obj["time"]["tempo"] += [dict(position=6 * Q, bpm=88), dict(position=8 * Q, bpm=96)]
        self.obj["tracks"].append(sv._track("Other", sv._database(None)))
        self.write_source()
        result = self.preview()
        self.assertEqual(result["preview"]["source_global_start"], 7 * Q)
        self.assertIn("tension", result["preview"]["approximated_curve_edges"])
        p, _ = sv._load(self.dest)
        self.assertEqual(len(p["tracks"]), 1)
        self.assertEqual(len(p["library"]), 1)
        self.assertEqual(p["library"][0]["notes"][0]["onset"], Q // 2)
        self.assertEqual(p["tracks"][0]["groups"][0]["blickAbsoluteEnd"], 7 * Q // 2)
        self.assertEqual(p["time"]["tempo"], [dict(position=0, bpm=88), dict(position=3 * Q // 2, bpm=96)])
        self.assertEqual(self.original, self.source.read_bytes())

    def test_preview_rejects_cut_notes_and_complex_controls(self):
        for kwargs in (
            dict(start=Q + 1),
            dict(end=4 * Q - 1),
            dict(start=0, end=Q),
            dict(start=3 * Q, end=2 * Q),
        ):
            with self.assertRaises(ValueError):
                self.preview(**kwargs)
        self.group["pitchControls"] = [dict(test=True)]
        self.write_source()
        with self.assertRaisesRegex(ValueError, "controls"):
            self.preview()
        self.assertFalse(self.dest.exists())

    def test_no_prefix_reuse(self):
        (self.root / f"{self.dest.stem}_MixDown.wav").touch()
        with self.assertRaisesRegex(ValueError, "prefix"):
            self.preview()
        self.assertFalse(self.dest.exists())


if __name__ == "__main__":
    unittest.main()
