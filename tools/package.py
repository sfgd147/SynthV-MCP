"""Build deterministic, source-only release assets from an explicit file list."""

from __future__ import annotations

import argparse
import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from settings import VERSION

MANIFEST = ROOT / "tools/release-files.txt"
ALLOWED = {".md", ".py", ".lua", ".toml", ".txt", ".yml", ".gitignore", ".gitattributes"}


def sources():
    names = MANIFEST.read_text(encoding="utf-8").splitlines()
    if names != sorted(set(names)) or "tools/release-files.txt" not in names:
        raise ValueError("Release manifest must be unique, sorted and include itself.")
    for name in names:
        rel = PurePosixPath(name)
        path = ROOT / name
        if (
            not name
            or rel.is_absolute()
            or ".." in rel.parts
            or rel.as_posix() != name
            or "\\" in name
            or ":" in name
            or not path.is_file()
            or path.is_symlink()
            or path.resolve() != path
            or not path.resolve().is_relative_to(ROOT)
            or (name != "LICENSE" and (rel.suffix or rel.name) not in ALLOWED)
        ):
            raise ValueError(f"Unexpected release path {name}")
        raw = path.read_bytes()
        if not raw or len(raw) > 1_000_000 or b"\x00" in raw:
            raise ValueError(f"Non-text, empty, or oversized file {name}")
        content = raw.decode("utf-8").replace("\r\n", "\n")
        if re.search(
            r"(?i)(?:[a-z]:[\\/](?:users|desktop)[\\/]|-----BEGIN [A-Z ]*PRIVATE KEY-----"
            r"|(?:ghp_|github_pat_)[a-zA-Z0-9_]{20,}|sk-[a-zA-Z0-9_-]{24,})",
            content,
        ):
            raise ValueError(f"Review possible local information in {name}")
        if name == "SynthV-MCP.lua" and (
            "__SYNTHV_MCP_RUNTIME__" not in content or f'local VERSION = "{VERSION}"' not in content
        ):
            raise ValueError("Only a matching unconfigured Lua template can be shipped")
        yield name, content.encode("utf-8")


def archive():
    data = io.BytesIO()
    entries = dict(sources())
    top = f"SynthV-MCP-{VERSION}/"
    with zipfile.ZipFile(data, mode="w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, payload in entries.items():
            item = zipfile.ZipInfo(top + name, date_time=(2020, 1, 1, 0, 0, 0))
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            z.writestr(item, payload, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(data) as z:
        if z.testzip() or {x.removeprefix(top): z.read(x) for x in z.namelist()} != entries:
            raise ValueError("ZIP read-back failed")
    return data.getvalue()


def write_once(path: Path, payload: bytes):
    if path.is_symlink():
        raise ValueError(f"Refusing linked path {path}")
    try:
        with path.open("xb") as out:
            out.write(payload)
    except FileExistsError:
        if path.read_bytes() != payload:
            raise ValueError(f"Output exists and differs. Choose a new output folder: {path}") from None


def build(folder):
    payload = archive()
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / f"SynthV-MCP-v{VERSION}.zip"
    digest = hashlib.sha256(payload).hexdigest()
    checksum = output.with_suffix(".zip.sha256")
    write_once(output, payload)
    write_once(checksum, f"{digest}  {output.name}\n".encode("ascii"))
    if hashlib.sha256(output.read_bytes()).hexdigest() != digest:
        raise ValueError("Published ZIP digest changed")
    return output, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    path, checksum = build(args.out.resolve())
    print(path)
    print("SHA-256", checksum)
