"""Offline exact-frame WAV excerpts, A/B audition files and render verification."""

from __future__ import annotations

import math
import os
import struct
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import types

import svp_files as sv
from audio_check import _header, _read, inspect_wav
from bridge import checkpoint
from lua_tools import record

PATH = {"type": "string", "minLength": 1, "maxLength": 30000}
START = {"type": "number", "minimum": 0, "maximum": 86400}
DURATION = {"type": "number", "exclusiveMinimum": 0, "maximum": 600}
AUDIO_SPECS = {
    "extract_audio": (
        "Copy exact WAV sample frames into a new file. Positions are seconds, rounded to the nearest frame. "
        "Use a finished render when full-song context is important. Does not synthesize audio.",
        {"source": PATH, "path": PATH, "start_seconds": START, "duration_seconds": DURATION},
        ["source", "path", "start_seconds", "duration_seconds"],
        False,
    ),
    "make_ab_audio": (
        "Build one new WAV with equal-length A then B excerpts separated by silence. Identical format required. "
        "No resampling, gain matching or processing. b_start_seconds defaults to start_seconds. "
        "Returns sample offsets and measured levels.",
        {
            "a": PATH,
            "b": PATH,
            "path": PATH,
            "start_seconds": START,
            "b_start_seconds": START,
            "duration_seconds": DURATION,
            "gap_ms": {"type": "integer", "minimum": 0, "maximum": 5000},
        },
        ["a", "b", "path", "duration_seconds"],
        False,
    ),
    "render_status": (
        "Inspect WAVs matching a saved .svp renderConfig without re-exporting. Reports complete, missing, "
        "pending, stale, mismatch or ambiguous. Does not prove which instance wrote a pre-existing file.",
        {"path": PATH},
        ["path"],
        True,
    ),
}
VALIDATORS = {
    n: Draft202012Validator(record(properties, required))
    for n, (_, properties, required, _) in AUDIO_SPECS.items()
}


def audio_ops_tools():
    return [
        types.Tool(
            name=n,
            description=desc,
            inputSchema=record(properties, required),
            annotations=types.ToolAnnotations(readOnlyHint=read, destructiveHint=False, openWorldHint=False),
        )
        for n, (desc, properties, required, read) in AUDIO_SPECS.items()
    ]


@dataclass
class Clip:
    path: Path
    stream: object
    stamp: os.stat_result
    fmt: tuple
    offset: int
    first: int
    count: int

    def check(self):
        current = self.path.stat()
        sv._check(
            os.path.samestat(current, self.stamp)
            and self.stamp.st_size == current.st_size
            and self.stamp.st_mtime_ns == current.st_mtime_ns,
            "Source WAV changed during extraction",
        )

    def emit(self, out):
        code, channels, rate, stride, bits = self.fmt
        self.stream.seek(self.offset + self.first * stride)
        left = self.count
        power, peak = 0.0, 0.0
        from audio_check import _samples

        scale = 1 if code == 3 else 2 ** (15 if bits == 16 else 31)
        while left:
            block = min(left, 8192)
            data = _read(self.stream, block * stride)
            values = _samples(data, bits, code == 3)
            peak = max(peak, max(values), -min(values))
            power += math.sumprod(values, values) if hasattr(math, "sumprod") else sum(v * v for v in values)
            out.write(data)
            left -= block
        sv._check(math.isfinite(power), "Clip contains non-finite samples")
        rms = math.sqrt(power / (channels * self.count)) / scale
        return dict(
            source=str(self.path),
            start_frame=self.first,
            frames=self.count,
            peak=peak / scale,
            rms_dbfs=20 * math.log10(rms) if rms else None,
        )


def open_clip(stack, raw, start, length):
    path = sv._path(raw, ".wav")
    stream = stack.enter_context(path.open("rb"))
    stamp = os.fstat(stream.fileno())
    *fmt, offset, frames = _header(stream, stamp.st_size)
    _, channels, rate, _, _ = fmt
    sv._check(channels in (1, 2) and 1000 <= rate <= 384000, "Expected mono/stereo audio at 1–384 kHz")
    first, count = round(rate * start), round(rate * length)
    sv._check(count > 0 and first + count <= frames, "Selection is empty or exceeds a source WAV")
    return Clip(path, stream, stamp, tuple(fmt), offset, first, count)


def _write_header(out, fmt, frames):
    code, channels, rate, stride, bits = fmt
    size = stride * frames
    sv._check(size <= 512 * 1024 * 1024, "Preview WAV exceeds 512 MiB")
    params = struct.pack("<HHIIHH", code, channels, rate, stride * rate, stride, bits)
    if code == 3:
        params += b"\0\0"
    extra = struct.pack("<4sI", b"fmt ", len(params)) + params
    if code == 3:
        extra += struct.pack("<4sII", b"fact", 4, frames)
    out.write(struct.pack("<4sI4s", b"RIFF", 12 + len(extra) + size + (size & 1), b"WAVE"))
    out.write(extra)
    out.write(struct.pack("<4sI", b"data", size))


def excerpt(a, pair):
    dest = sv._path(a["path"], ".wav", create=True)
    start = a.get("start_seconds", 0)
    length = a["duration_seconds"]
    with ExitStack() as stack:
        first = open_clip(stack, a["a"] if pair else a["source"], start, length)
        clips = [first]
        count = first.count
        gap = 0
        if pair:
            second = open_clip(stack, a["b"], a.get("b_start_seconds", start), length)
            sv._check(
                first.fmt == second.fmt, "A and B require the same encoding, channels, rate and bit depth"
            )
            gap = round(first.fmt[2] * a.get("gap_ms", 400) / 1000)
            count += gap + second.count
            clips.append(second)
        fd, name = tempfile.mkstemp(prefix=".sv-ab-", suffix=".tmp", dir=dest.parent)
        tmp = Path(name)
        parts = []
        try:
            with os.fdopen(fd, "wb") as out:
                _write_header(out, first.fmt, count)
                for i, clip in enumerate(clips):
                    if i:
                        out.write(bytes(gap * first.fmt[3]))
                    part = clip.emit(out)
                    parts.append(dict(part, output_start_frame=(first.count + gap if i else 0)))
                if (count * first.fmt[3]) & 1:
                    out.write(b"\0")
                out.flush()
                os.fsync(out.fileno())
            checked = inspect_wav(tmp)
            sv._check(checked["frames"] == count, "Output length mismatch")
            for clip in clips:
                clip.check()
            checkpoint(writing=True)
            if os.name == "nt":
                tmp.rename(dest)
                tmp = None
            else:
                os.link(tmp, dest)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
    return dict(checked, path=str(dest), clips=parts, gap_frames=gap)


def render_status(path):
    source = sv._path(path, ".svp")
    p, digest = sv._load(source)
    cfg = p["renderConfig"]
    dest = sv._path(cfg["destination"])
    name = sv._leaf(cfg["filename"])
    prefix = name.casefold() + "_"
    mix = bool(cfg.get("exportMixDown"))
    stems = [t["name"] for t in p["tracks"] if t.get("renderEnabled")]
    expected = len(stems) + int(mix)
    sv._check(
        expected
        and not cfg.get("exportPitch")
        and cfg.get("aspirationFormat", "noAspiration") == "noAspiration",
        "Expected a saved mixdown or stems without extra pitch/aspiration exports",
    )

    def snapshots():
        result = {}
        for item in dest.iterdir():
            if item.suffix.casefold() == ".wav" and (
                item.stem.casefold().startswith(prefix) or item.stem.casefold() == name.casefold()
            ):
                path = sv._path(str(item), ".wav")
                stat = path.stat()
                result[path] = (stat.st_size, stat.st_mtime_ns)
        return result

    def report(status, files=None, reason=None):
        return dict(
            ok=True,
            status=status,
            complete=status == "complete",
            path=str(source),
            sha256=digest,
            expected=expected,
            observed=len(found),
            files=files or [],
            stems=stems,
            reason=reason,
            candidates=[str(f) for f in sorted(found)[:128]],
        )

    found = snapshots()
    if not found:
        return report("missing")
    if len(found) < expected:
        return report("pending", reason="Fewer than the configured number of exports")
    stems_observed = {item.stem.casefold() for item in found}
    if (
        len(found) != expected
        or len(stems_observed) != expected
        or name.casefold() in stems_observed
        or (prefix + "mixdown" in stems_observed) != mix
    ):
        return report("ambiguous", reason="Unexpected output names or count")
    if min(stamp[1] for stamp in found.values()) < source.stat().st_mtime_ns:
        return report("stale", reason="An export predates the saved project")
    time.sleep(0.25)
    try:
        if snapshots() != found:
            return report("pending", reason="Files are changing")
        rows = [inspect_wav(path) for path in sorted(found)]
        if snapshots() != found or sv._load(source)[1] != digest:
            return report("pending", reason="Source or exports changed during the check")
    except (ValueError, OSError) as exc:
        return report("pending", reason=f"Incomplete or invalid WAV: {exc}")
    if any(
        row["sample_rate"] != cfg["sampleRate"]
        or row["bit_depth"] != cfg["bitDepth"]
        or row["channels"] != cfg["numChannels"]
        for row in rows
    ):
        return report("mismatch", rows, "WAV format differs from renderConfig")
    return report("complete", rows)


def run_audio_op(name, a):
    VALIDATORS[name].validate(a)
    if name == "render_status":
        return render_status(a["path"])
    return excerpt(a, name == "make_ab_audio")
