"""Offline WAV regression tests using synthetic fixtures."""

import json
import math
import struct
import tempfile
import unittest
import wave
from pathlib import Path

from audio_check import audio_tools, check_audio, inspect_wav


def chunk(name, payload):
    return name + struct.pack("<I", len(payload)) + payload + bytes(len(payload) % 2)


def fmt(code=1, bits=16, channels=1, extended=False):
    stride = channels * (bits // 8)
    raw = struct.pack("<HHIIHH", 65534 if extended else code, channels, 44100, 44100 * stride, stride, bits)
    if extended:
        raw += struct.pack("<HHII", 22, bits, 0, code) + bytes.fromhex("00001000800000aa00389b71")
    return chunk(b"fmt ", raw)


def riff(*chunks):
    return chunk(b"RIFF", b"WAVE" + b"".join(chunks))


def wav(data, **kwargs):
    # Exercise odd chunk padding and metadata on either side of the samples.
    return riff(chunk(b"JUNK", b"abc"), fmt(**kwargs), chunk(b"data", data), chunk(b"LIST", b"INFO"))


class AudioTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "テスト音声 - 测试.wav"

    def inspect(self, payload):
        self.path.write_bytes(payload)
        result = inspect_wav(self.path)
        json.dumps(result, allow_nan=False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["bytes"], len(payload))
        return result

    def test_pcm_and_float_with_and_without_extensible(self):
        for tag, bits in ((1, 16), (1, 24), (1, 32), (3, 32)):
            for extended in (False, True):
                with self.subTest(tag=tag, bits=bits, extended=extended):
                    values = (-1, 0.5, 0)
                    if tag == 3:
                        data = struct.pack("<3f", *values)
                    else:
                        scale = 1 << (bits - 1)
                        data = b"".join(
                            int(v * scale).to_bytes(bits // 8, "little", signed=True) for v in values
                        )
                    r = self.inspect(wav(data, code=tag, bits=bits, extended=extended))
                    self.assertEqual(r["format"], "PCM" if tag == 1 else "IEEE_FLOAT")
                    self.assertEqual(r["bit_depth"], bits)
                    self.assertEqual(r["peak"], 1)
                    self.assertAlmostEqual(r["rms_dbfs"], 10 * math.log10(1.25 / 3))
                    self.assertFalse(r["silent"])
                    self.assertFalse(r["sampled"])
                    self.assertEqual(r["frames_checked"], 3)

    def test_stereo_frame_count_and_levels(self):
        r = self.inspect(wav(struct.pack("<4h", 0, 16384, 0, 0), channels=2))
        self.assertEqual((r["sample_rate"], r["channels"], r["frames"]), (44100, 2, 2))
        self.assertAlmostEqual(r["duration_seconds"], 2 / 44100)
        self.assertEqual(r["peak"], 0.5)
        self.assertAlmostEqual(r["rms_dbfs"], 20 * math.log10(0.25))

    def test_odd_final_pcm24_no_padding(self):
        with wave.open(str(self.path), "wb") as out:
            out.setparams((1, 3, 48000, 1, "NONE", "not compressed"))
            out.writeframes((-1).to_bytes(3, "little", signed=True))
        self.assertEqual(inspect_wav(self.path)["peak"], 1 / (1 << 23))

    def test_silence_and_noise_floor(self):
        r = self.inspect(wav(bytes(12)))
        self.assertTrue(r["silent"])
        self.assertIsNone(r["rms_dbfs"])
        self.assertTrue(self.inspect(wav(struct.pack("<h", -1)))["silent"])
        self.assertFalse(self.inspect(wav(struct.pack("<h", 2)))["silent"])

    def test_float_headroom(self):
        r = self.inspect(wav(struct.pack("<f", -1.25), code=3, bits=32))
        self.assertEqual(r["peak"], 1.25)
        self.assertGreater(r["rms_dbfs"], 0)

    def test_nonfinite_float(self):
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.inspect(wav(struct.pack("<f", value), code=3, bits=32, extended=True))

    def test_truncation_and_missing_data(self):
        valid = wav(bytes(4))
        for blob in (
            b"",
            valid[:7],
            valid[:-1],
            valid + b"x",
            wav(b""),
            wav(bytes(3)),
            wav(bytes(2), channels=2),
            riff(fmt()),
            riff(chunk(b"data", bytes(4))),
            riff(fmt(), b"data" + struct.pack("<I", 8) + bytes(4)),
        ):
            with self.subTest(blob=blob), self.assertRaises(ValueError):
                self.inspect(blob)

    def test_malformed_or_unsupported_format(self):
        ext = fmt(extended=True)
        data = chunk(b"data", bytes(8))
        for bad in (
            fmt(bits=8),
            fmt(code=3, bits=16),
            fmt(code=99, extended=True),
            fmt(channels=0),
            chunk(b"fmt ", bytes(14)),
            fmt(code=65534),
            ext[:-1] + b"\x00",
            fmt() + fmt(),
            fmt() + data,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.inspect(riff(bad, data))

    def test_long_export_checks_both_ends(self):
        # Seek over the silent portion instead of allocating the entire recording.
        frames = 8_400_001
        with self.path.open("wb") as out:
            out.write(b"RIFF" + struct.pack("<I", 36 + frames * 2) + b"WAVE" + fmt())
            out.write(b"data" + struct.pack("<I", frames * 2) + struct.pack("<h", 16384))
            out.seek(44 + (frames - 1) * 2)
            out.write(struct.pack("<h", -32768))
        r = inspect_wav(self.path)
        self.assertTrue(r["sampled"])
        self.assertEqual(r["frames"], frames)
        self.assertLess(r["frames_checked"], frames)
        self.assertEqual(r["peak"], 1)
        self.assertAlmostEqual(r["rms_dbfs"], 10 * math.log10(1.25 / r["frames_checked"]))

    def test_read_only_tool_and_local_path(self):
        (tool,) = audio_tools()
        self.assertEqual(tool.name, "check_audio")
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertEqual(tool.inputSchema["required"], ["path"])
        payload = wav(b"\x00\x40")
        self.path.write_bytes(payload)
        self.assertEqual(check_audio(str(self.path))["peak"], 0.5)
        self.assertEqual(self.path.read_bytes(), payload)
        for invalid in (self.path.name, str(self.path.with_suffix(".svp"))):
            with self.subTest(path=invalid), self.assertRaises(ValueError):
                check_audio(invalid)


if __name__ == "__main__":
    unittest.main()
