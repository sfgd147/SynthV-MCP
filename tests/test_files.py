"""Offline project I/O and voice inventory in a temporary directory."""

import hashlib
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import svp_files as f


class FileTools(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.dest = self.root / "测试.svp"
        self.sub = self.root / "新位置"
        self.sub.mkdir()
        self.db = self.root / "databases"
        override = patch.object(f, "DB_ROOT", self.db)
        override.start()
        self.addCleanup(override.stop)
        self.bank_id, self.singer = "test-bank-1", "Fixture Voice"
        home = patch.object(f, "home", return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        (self.root / "voices.json").write_text(
            json.dumps({self.bank_id: {"name": self.singer, "language": "japanese"}}), encoding="utf-8"
        )
        for version in ("201", "205", "207"):
            folder = self.db / self.bank_id / version
            folder.mkdir(parents=True)
            if version != "207":
                (folder / "mock.dnni").touch()
        (self.db / "meta").mkdir()
        for index, singer in enumerate((self.singer, "Example")):
            (self.db / "meta" / f"{index}.json").write_text(
                json.dumps(dict(name=singer, languages=["japanese"])), encoding="utf-8"
            )
        self.wav = self.root / "伴奏.wav"
        with wave.open(str(self.wav), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "NONE"))
            stream.writeframes(b"\0\0" * 16000)

    def call(self, tool, success=True, **args):
        result = f.run_file_tool(tool, {k: str(v) if isinstance(v, Path) else v for k, v in args.items()})
        self.assertEqual(result["ok"], success, result)
        return result

    def test_create_and_inspect(self):
        saved = self.call(
            "create_project",
            path=self.dest,
            name="主唱",
            bpm=123.5,
            numerator=3,
            denominator=8,
            bars=8,
            singer=self.singer,
            language="mandarin",
        )
        self.assertEqual(saved, self.call("inspect_project", path=self.dest))
        self.assertEqual(saved["sha256"], hashlib.sha256(self.dest.read_bytes()).hexdigest())
        self.assertEqual(saved["tracks"][0]["version"], "205")
        self.assertEqual(saved["tracks"][0]["groups"][1]["language"], "mandarin")
        self.assertEqual(saved["render"]["filename"], self.dest.stem)
        self.assertEqual(saved["time"]["tempo"][0]["bpm"], 123.5)
        fields = json.loads(self.dest.read_bytes())
        ref = fields["tracks"][0]["groups"][0]
        self.assertEqual(ref["groupID"], fields["library"][0]["uuid"])
        self.assertEqual(ref["blickAbsoluteEnd"], 12 * f.QUARTER)
        self.assertEqual(saved["tracks"][0]["notes"], 0)

    def test_bank_inventory_and_references(self):
        self.call("create_project", path=self.dest, singer=self.singer, version="201")
        voices = self.call("list_voices", project_path=self.dest)
        self.assertEqual(
            voices["installed"], [dict(id=self.bank_id, singer=self.singer, versions=["201", "205"])]
        )
        self.assertEqual(voices["project_references"][0]["version"], "201")
        self.call(
            "switch_voice",
            False,
            source=self.dest,
            path=self.sub / "bad.svp",
            track=1,
            singer=self.singer,
            version="207",
        )
        self.call(
            "switch_voice",
            False,
            source=self.dest,
            path=self.sub / "bad.svp",
            track=1,
            singer="Unknown",
            version="205",
        )

    def test_unknown_voice_is_not_guessed(self):
        (self.root / "voices.json").write_text("broken", encoding="utf-8")
        voices = self.call("list_voices")
        self.assertIsNone(voices["installed"][0]["singer"])
        self.assertIn("ignored", voices["mapping_warning"])

    def test_switching_whole_track_and_single_group(self):
        self.call("create_project", path=self.dest, singer=self.singer, version="201", language="mandarin")
        source_data = self.dest.read_bytes()
        a, b = self.sub / "a.svp", self.sub / "b.svp"
        first = self.call(
            "switch_voice",
            source=self.dest,
            path=a,
            track=1,
            group=2,
            singer="Example",
            version="201",
            language="english",
        )["tracks"][0]
        self.assertEqual(first["singer"], self.singer)
        self.assertEqual(first["groups"][1]["singer"], "Example")
        self.assertEqual(first["groups"][1]["language"], "english")
        second = self.call("switch_voice", source=a, path=b, track=1, singer=self.singer)["tracks"][0]
        self.assertEqual(second["version"], "205")
        self.assertEqual(second["groups"][1]["singer"], self.singer)
        self.assertEqual(second["groups"][1]["language"], "mandarin")
        self.assertEqual(source_data, self.dest.read_bytes())
        self.assertEqual(json.loads(b.read_bytes())["tracks"][0]["groups"][0]["database"]["name"], "")

    def test_inherited_singer_with_local_version(self):
        self.call("create_project", path=self.dest, singer=self.singer, version="205", language="mandarin")
        obj = json.loads(self.dest.read_bytes())
        obj["tracks"][0]["groups"][0]["database"]["version"] = "201"
        self.dest.write_bytes(json.dumps(obj).encode())
        track = self.call("inspect_project", path=self.dest)["tracks"][0]
        self.assertEqual(track["version"], "205")
        self.assertEqual(track["groups"][1]["version"], "201")
        self.assertEqual(track["groups"][1]["language"], "mandarin")
        other = self.call(
            "switch_voice",
            source=self.dest,
            path=self.sub / "voice.svp",
            track=1,
            singer=self.singer,
            version="205",
        )
        self.assertEqual(other["tracks"][0]["groups"][1]["version"], "205")

    def test_backing_and_tempo_changes(self):
        self.call("create_project", path=self.dest, bpm=120)
        data = json.loads(self.dest.read_bytes())
        data["time"]["tempo"].append(dict(position=2 * f.QUARTER, bpm=60))
        self.dest.write_bytes(json.dumps(data).encode() + b"\0")
        a, b = self.root / "a.svp", self.sub / "b.svp"
        orig = self.call("attach_backing", source=self.dest, path=a, backing_wav=self.wav)
        self.assertEqual(orig["tracks"][1]["audio"]["filename"], self.wav.name)
        self.assertEqual(orig["tracks"][1]["audio"]["duration"], 2.0)
        self.assertEqual(
            json.loads(a.read_bytes())["tracks"][1]["mainRef"]["blickAbsoluteEnd"], 3 * f.QUARTER
        )
        clone = self.call("clone_project", source=a, path=b)
        self.assertEqual(clone["tracks"][1]["audio"]["filename"], "../伴奏.wav")
        self.assertEqual(clone["tracks"][1]["audio"]["path"], str(self.wav))
        self.assertNotEqual(orig["uuid"], clone["uuid"])
        replacement = self.sub / "text.wav"
        replacement.write_bytes(self.wav.read_bytes())
        new = self.call(
            "attach_backing", source=b, path=self.sub / "c.svp", audio_track=2, backing_wav=replacement
        )
        self.assertEqual(len(new["tracks"]), 2)
        self.assertEqual(new["tracks"][1]["audio"]["filename"], replacement.name)
        self.call(
            "attach_backing", False, source=b, path=self.sub / "d.svp", audio_track=1, backing_wav=self.wav
        )
        self.call("switch_voice", False, source=b, path=self.sub / "e.svp", track=2, singer=self.singer)

    def test_render_and_preserve_unknown_fields(self):
        self.call("create_project", path=self.dest, backing_wav=self.wav)
        raw = json.loads(self.dest.read_bytes())
        raw["newField"] = {"nested": [42, "保留"]}
        raw["library"][0]["notes"] = [{"lyrics": "星"}]
        self.dest.write_bytes(json.dumps(raw).encode())
        a = self.sub / "a.svp"
        out = self.call(
            "configure_render",
            source=self.dest,
            path=a,
            sample_rate=48000,
            bit_depth=16,
            channels=1,
            mixdown=False,
            stems=[1],
            render_dir=self.root,
            render_name="提取",
        )
        self.assertTrue(out["tracks"][0]["render_enabled"])
        self.assertFalse(out["tracks"][1]["render_enabled"])
        self.assertEqual(out["tracks"][0]["notes"], 1)
        self.assertEqual(out["render"]["filename"], "提取")
        self.assertEqual(out["render"]["destination"], str(self.root))
        self.assertFalse(out["render"]["exportMixDown"])
        self.assertEqual(out["render"]["bitDepth"], 16)
        self.assertEqual(out["render"]["numChannels"], 1)
        self.assertEqual(out["render"]["sampleRate"], 48000)
        copied = json.loads(a.read_bytes())
        self.assertEqual(copied["library"], raw["library"])
        self.assertEqual(copied["newField"], raw["newField"])
        self.call("configure_render", False, source=a, path=self.sub / "b.svp", stems=[], mixdown=False)

    def test_voice_settings_batch_and_readback(self):
        self.call(
            "create_project",
            path=self.dest,
            singer=self.singer,
            language="mandarin",
            backing_wav=self.wav,
            name="主唱",
        )
        old = json.loads(self.dest.read_bytes())
        old["tracks"][0]["mainRef"]["voice"]["choirSeatingSeparation"] = 0.7
        old["tracks"].append(f._track("和声", f._database(self.singer), 2))
        self.dest.write_bytes(json.dumps(old).encode())
        original = self.dest.read_bytes()
        new = self.sub / "合成.svp"
        settings = [
            dict(track=1, group=2, breathiness=0.03, modes=[dict(name="Mellow", timbre=35)]),
            dict(
                track=3,
                tension=-0.08,
                gender=-0.055,
                loudness=-1,
                tone_shift=100,
                modes=[dict(name="Mini", pronunciation=9)],
            ),
            dict(
                track=1,
                modes=[
                    dict(name="Mellow", pitch=42, timbre=42, pronunciation=42),
                    dict(name="Joyful", pitch=19, timbre=19, pronunciation=19),
                ],
            ),
        ]
        result = self.call("configure_voice", source=self.dest, path=new, settings=settings)
        self.assertEqual(result, self.call("inspect_project", path=new))
        self.assertEqual(self.dest.read_bytes(), original)
        self.assertEqual(result["render"]["filename"], "合成")
        self.assertEqual(result["tracks"][1]["audio"]["filename"], "../伴奏.wav")
        main, child = [g["voice"] for g in result["tracks"][0]["groups"]]
        self.assertFalse(main["vocalModeInherited"])
        self.assertFalse(child["vocalModeInherited"])
        self.assertEqual(main["vocalModeParams"]["Mellow"]["timbre"], 42)
        self.assertEqual(child["vocalModeParams"]["Mellow"], dict(pitch=42, timbre=35, pronunciation=42))
        self.assertEqual(child["vocalModeParams"]["Joyful"]["timbre"], 19)
        self.assertEqual(child["paramBreathiness"], 0.03)
        harmony = result["tracks"][2]["groups"][0]["voice"]
        self.assertEqual(harmony["vocalModeParams"]["Mini"], dict(pitch=0, timbre=0, pronunciation=9))
        self.assertEqual(harmony["paramTension"], -0.08)
        self.assertEqual(harmony["paramGender"], -0.055)
        self.assertEqual(harmony["paramLoudness"], -1)
        self.assertEqual(harmony["paramToneShift"], 100)
        raw = json.loads(new.read_bytes())
        self.assertEqual(raw["tracks"][0]["mainRef"]["voice"]["choirSeatingSeparation"], 0.7)
        self.assertEqual(old["library"], raw["library"])
        self.assertEqual(old["tracks"][0]["mainRef"]["database"], raw["tracks"][0]["mainRef"]["database"])

    def test_partial_voice_edits_and_render_conflict(self):
        self.call("create_project", path=self.dest, singer=self.singer)
        target = self.sub / "vocal.svp"
        change = [dict(track=1, group=2, gender=0.3)]
        (self.sub / "Vocal_MixDown.wav").touch()
        (self.root / "Other.WAV").touch()
        self.call("configure_voice", False, source=self.dest, path=target, settings=change)
        self.call(
            "configure_voice",
            False,
            source=self.dest,
            path=target,
            settings=change,
            render_dir=self.root,
            render_name="other",
        )
        out = self.call("configure_voice", source=self.dest, path=target, settings=change, render_name="new")
        self.assertEqual(out["render"]["filename"], "new")
        self.assertTrue(out["tracks"][0]["groups"][1]["voice"]["vocalModeInherited"])
        self.assertEqual(out["tracks"][0]["groups"][1]["voice"]["paramGender"], 0.3)

    def test_invalid_voice_rejects_entire_batch(self):
        self.call("create_project", path=self.dest, singer=self.singer, backing_wav=self.wav)
        original = self.dest.read_bytes()
        target = self.sub / "reject.svp"
        valid = dict(track=1, group=2, gender=0.2)
        for invalid in [
            [],
            [valid] * 129,
            [valid, valid],
            [valid, dict(track=2, gender=0.3)],
            [dict(track=1)],
            [dict(track=0, gender=0.3)],
            [dict(track=1, group=4, tension=1)],
            [dict(track=1, gender=True)],
            [dict(track=1, gender=2)],
            [dict(track=1, unknown=0.4)],
            [dict(track=1, modes=[])],
            [dict(track=1, modes=[dict(name="Mellow")])],
            [dict(track=1, modes=[dict(name="Mini", timbre=151)])],
            [dict(track=1, modes=[dict(name="Mellow", pitch=1), dict(name="mellow", timbre=1)])],
        ]:
            self.call("configure_voice", False, source=self.dest, path=target, settings=invalid)
            self.assertFalse(target.exists())
        self.assertEqual(self.dest.read_bytes(), original)

    def test_invalid_data(self):
        for path in (
            "relative.svp",
            self.root / "not.svp.exe",
            self.sub / ".." / "bad.svp",
            self.root / "missing" / "bad.svp",
            self.root / "x:bad.svp",
        ):
            self.call("create_project", False, path=path)
        for options in [
            dict(bpm=True),
            dict(bpm=float("nan")),
            dict(denominator=3),
            dict(singer=""),
            dict(version="205"),
            dict(render_name="../bad"),
            dict(mixdown=False, stems=[]),
            dict(stems=[2]),
            dict(bit_depth=4),
            dict(channels=True),
            dict(sample_rate=100),
            dict(extra="no"),
        ]:
            self.call("create_project", False, path=self.dest, **options)
        self.assertFalse(self.dest.exists())
        self.dest.write_bytes(b"{}")
        self.call("inspect_project", False, path=self.dest)
        self.call("clone_project", False, path=self.sub / "copy.svp", source=self.dest)
        self.wav.write_bytes(self.wav.read_bytes()[:-1])
        self.call("create_project", False, path=self.sub / "copy.svp", backing_wav=self.wav)
        self.assertFalse(list(self.sub.iterdir()))

    def test_no_overwrite_even_on_race(self):
        self.call("create_project", path=self.dest)
        original = self.dest.read_bytes()
        self.call("clone_project", False, source=self.dest, path=self.dest)
        self.call("create_project", False, path=self.dest)
        with self.assertRaises(FileExistsError):
            f._publish(self.dest, f._create({}))
        self.assertEqual(self.dest.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".sv-mcp-*.tmp")))


if __name__ == "__main__":
    unittest.main()
