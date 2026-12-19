import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from settings import VERSION
from tools.package import archive, build


class Packaging(unittest.TestCase):
    def test_source_archive_includes_mit_license(self):
        license_path = Path(__file__).resolve().parents[1] / "LICENSE"
        expected = license_path.read_text(encoding="utf-8")
        self.assertTrue(expected.startswith("MIT License\n\nCopyright (c) 2026 sfgd147\n"))
        with zipfile.ZipFile(io.BytesIO(archive())) as zipped:
            self.assertEqual(zipped.read(f"SynthV-MCP-{VERSION}/LICENSE"), expected.encode("utf-8"))

    def test_reproducible_zip_and_checksum(self):
        first, second = archive(), archive()
        self.assertEqual(first, second)
        with zipfile.ZipFile(io.BytesIO(first)) as zipped:
            names = zipped.namelist()
            prefix = f"SynthV-MCP-{VERSION}/"
            self.assertTrue(all(n.startswith(prefix) for n in names))
            self.assertIn(prefix + ".github/workflows/check.yml", names)
            self.assertIn(prefix + "examples/demo.py", names)
            self.assertNotIn(prefix + ".git/config", names)
            self.assertTrue(all(not n.endswith((".svp", ".wav", ".exe", ".dll")) for n in names))
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            path, digest = build(folder)
            self.assertEqual(path.read_bytes(), first)
            self.assertEqual(hashlib.sha256(first).hexdigest(), digest)
            self.assertEqual(path.with_suffix(".zip.sha256").read_text().strip(), f"{digest}  {path.name}")
            self.assertEqual(build(folder), (path, digest))
            path.write_bytes(b"another release")
            with self.assertRaises(ValueError):
                build(folder)
            self.assertEqual(path.read_bytes(), b"another release")

    def test_readme_documents_tools(self):
        import server

        guide = (Path(__file__).resolve().parents[1] / "docs/TOOLS.md").read_text(encoding="utf-8")
        for item in server.TOOLS:
            self.assertIn(chr(96) + item.name + chr(96), guide)


if __name__ == "__main__":
    unittest.main()
