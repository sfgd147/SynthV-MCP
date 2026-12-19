"""Offline installer checks. No real registry, user folder or editor required."""

import tempfile
import unittest
from pathlib import Path

import bootstrap
import settings


class SetupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "プロジェクト Beta"
        self.env = {"APPDATA": str(self.root / "Roaming"), "LOCALAPPDATA": str(self.root / "Local")}

    def test_install_reinstall_remove_and_keep_v3(self):
        path = settings.panel_path(self.env)
        path.parent.mkdir(parents=True)
        old = path.with_name("SynthV-MCP.lua")
        old.write_bytes(b"old installation")
        self.assertEqual(bootstrap.install_panel(self.env), "installed")
        self.assertEqual(bootstrap.install_panel(self.env), "unchanged")
        self.assertNotIn(b"__SYNTHV_MCP_", path.read_bytes())
        self.assertNotIn(b"/Users/", path.read_bytes())
        self.assertIn(settings.marker_name(self.env).encode(), path.read_bytes())
        self.assertEqual((settings.runtime(self.env) / settings.marker_name(self.env)).read_bytes(), b"v4")
        self.assertEqual(bootstrap.remove_panel(self.env), "removed")
        self.assertEqual(bootstrap.remove_panel(self.env), "absent")
        self.assertEqual(old.read_bytes(), b"old installation")

    def test_hand_edits_preserved(self):
        bootstrap.install_panel(self.env)
        path = settings.panel_path(self.env)
        path.write_bytes(b"local edits")
        with self.assertRaises(FileExistsError):
            bootstrap.install_panel(self.env)
        with self.assertRaises(ValueError):
            bootstrap.remove_panel(self.env)
        self.assertEqual(path.read_bytes(), b"local edits")

    def test_absolute_config_and_runtime(self):
        custom = dict(self.env, SYNTHV_MCP_HOME=str(self.root / "家"))
        self.assertNotEqual(settings.panel_bytes(custom), settings.panel_bytes(self.env))
        self.assertEqual(settings.runtime(custom), self.root / "家" / "runtime-v4")
        self.assertNotIn("EXTRA_SECRET", settings.client_env(dict(custom, EXTRA_SECRET="value")))
        with self.assertRaises(ValueError):
            settings.runtime({"SYNTHV_MCP_HOME": "../relative"})
        with self.assertRaises(ValueError):
            settings.panel_path({})

    def test_exact_executable_pin_and_ambiguity(self):
        dirs = [self.root / k for k in ("a", "b")]
        for d in dirs:
            d.mkdir(parents=True)
            (d / settings.BINARY).touch()
        with self.assertRaisesRegex(ValueError, "Multiple"):
            settings.find_executable({}, dirs)
        with self.assertRaises(FileNotFoundError):
            settings.find_executable({}, [])
        pin = dirs[1] / settings.BINARY
        self.assertEqual(settings.find_executable({"SYNTHV_EXE": str(pin)}, dirs), pin)
        self.assertEqual(settings.find_executable({}, [dirs[1]] * 2), pin)
        with self.assertRaises(FileNotFoundError):
            settings.find_executable({"SYNTHV_EXE": str(pin.with_name("other.exe"))}, dirs)
        with self.assertRaises(ValueError):
            settings.find_executable({"SYNTHV_EXE": "synthv-studio.exe"}, dirs)

    def test_decimal_lua_paths(self):
        text = settings.lua_paths("试唱/", ("utf-8", "gbk", "ascii"))
        self.assertTrue(text.isascii())
        self.assertEqual(text.count('"'), 4)
        self.assertIn(r"\047", text)


if __name__ == "__main__":
    unittest.main()
