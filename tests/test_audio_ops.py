"""Exact-frame output tests using synthetic PCM and float fixtures only."""

import os
import struct
import tempfile
import unittest
from pathlib import Path

import svp_files as sv
from audio_check import _header
from audio_ops import render_status, run_audio_op
from tests.test_audio import wav


def raw_audio(path):
    with path.open("rb") as f:
        *_, stride, _, offset, frames = _header(f, path.stat().st_size)
        f.seek(offset)
        return f.read(stride * frames)


class Excerpts(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.a = self.root / "甲.wav"
        self.b = self.root / "乙.wav"
        self.out = self.root / "AB.wav"

    def pair(self, **options):
        args = dict(
            a=str(self.a),
            b=str(self.b),
            path=str(self.out),
            duration_seconds=3 / 44100,
            start_seconds=1 / 44100,
            b_start_seconds=0,
            gap_ms=10,
        )
        return run_audio_op("make_ab_audio", dict(args, **options))

    def test_24_bit_odd_mono_samples_unchanged(self):
        raw = bytes(range(15))
        self.a.write_bytes(wav(raw, bits=24, extended=True))
        self.b.write_bytes(wav(raw[::-1], bits=24))
        result = self.pair()
        self.assertEqual(result["gap_frames"], 441)
        self.assertEqual(result["frames"], 447)
        self.assertEqual(raw_audio(self.out), raw[3:12] + bytes(441 * 3) + raw[::-1][:9])
        with self.assertRaises(ValueError):
            self.pair()

    def test_float_clip_has_identical_samples(self):
        data = struct.pack("<4f", -0.1, 0.2, 0.5, -1)
        self.a.write_bytes(wav(data, code=3, bits=32))
        out = run_audio_op(
            "extract_audio",
            dict(source=str(self.a), path=str(self.out), start_seconds=1 / 44100, duration_seconds=2 / 44100),
        )
        self.assertEqual(out["format"], "IEEE_FLOAT")
        self.assertEqual(raw_audio(self.out), data[4:12])

    def test_reject_different_encodings_and_lengths(self):
        self.a.write_bytes(wav(bytes(10)))
        self.b.write_bytes(wav(bytes(15), bits=24))
        with self.assertRaisesRegex(ValueError, "same encoding"):
            self.pair()
        self.b.write_bytes(wav(bytes(4)))
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.pair()
        self.assertFalse(self.out.exists())

    def test_nonfinite_input_never_published(self):
        bad = wav(struct.pack("<4f", 0, float("nan"), 0.2, 0.3), code=3, bits=32)
        self.a.write_bytes(bad)
        self.b.write_bytes(bad)
        with self.assertRaisesRegex(ValueError, "non-finite"):
            self.pair()
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_render_status_does_not_trigger_a_second_export(self):
        path = self.root / "render.svp"
        project = sv.run_file_tool("create_project", dict(path=str(path), channels=1, bit_depth=16))
        self.assertTrue(project["ok"], project)

        def status():
            return render_status(str(path))["status"]

        self.assertEqual(status(), "missing")
        mix = self.root / "render_MixDown.wav"
        mix.write_bytes(b"broken")
        self.assertEqual(status(), "pending")
        mix.write_bytes(wav(bytes(15), bits=24))
        self.assertEqual(status(), "mismatch")
        mix.write_bytes(wav(bytes(10)))
        self.assertEqual(status(), "complete")
        os.utime(mix, (1000000000, 1000000000))
        self.assertEqual(status(), "stale")
        (self.root / "render_extra.wav").write_bytes(wav(bytes(10)))
        self.assertEqual(status(), "ambiguous")


if __name__ == "__main__":
    unittest.main()
