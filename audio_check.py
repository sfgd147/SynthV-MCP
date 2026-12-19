"""Read-only checks for completed, uncompressed SynthV WAV exports."""

from __future__ import annotations

import math
import os
import struct
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp import types


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError("Truncated WAV file")
    return data


def _header(stream, size):
    riff, length, wave = struct.unpack("<4sI4s", _read(stream, 12))
    if (riff, wave) != (b"RIFF", b"WAVE"):
        raise ValueError("Expected a RIFF/WAVE file")
    if length + 8 != size:
        raise ValueError("Truncated or unfinished WAV: RIFF length differs from file size")

    fmt = data = None
    # JUCE includes a JUNK chunk before fmt. Skip metadata without buffering it.
    for _ in range(65536):
        if stream.tell() == size:
            break
        name, n = struct.unpack("<4sI", _read(stream, 8))
        end = stream.tell() + n
        if end > size:
            raise ValueError("Truncated WAV chunk")
        if name == b"fmt ":
            if fmt is not None or n < 16:
                raise ValueError("Duplicate or incomplete WAV format")
            fmt = _read(stream, min(n, 40))
            if n >= 18 and struct.unpack_from("<H", fmt, 16)[0] + 18 > n:
                raise ValueError("Truncated WAV format extension")
        elif name == b"data":
            if data is not None:
                raise ValueError("Multiple WAV data chunks are unsupported")
            data = stream.tell(), n
        # Some writers omit the final alignment byte for odd-length mono PCM24.
        stream.seek(end + (n & 1) if end < size else end)
    else:
        raise ValueError("Too many WAV chunks")
    if fmt is None or data is None:
        raise ValueError("WAV is missing fmt or data")
    code, channels, rate, byte_rate, stride, bits = struct.unpack_from("<HHIIHH", fmt)
    if code == 0xFFFE:
        if len(fmt) < 40 or struct.unpack_from("<H", fmt, 16)[0] < 22:
            raise ValueError("Incomplete WAVE_FORMAT_EXTENSIBLE")
        if fmt[28:40] != bytes.fromhex("00001000800000aa00389b71"):
            raise ValueError("Unknown WAV subformat GUID")
        code = struct.unpack_from("<I", fmt, 24)[0]
        if struct.unpack_from("<H", fmt, 18)[0] > bits:
            raise ValueError("Invalid WAV valid bits per sample")
    if not ((code == 1 and bits in (16, 24, 32)) or (code == 3 and bits == 32)):
        raise ValueError("Expected PCM 16/24/32 or 32-bit float WAV")
    if not channels or not rate or stride != channels * (bits // 8) or byte_rate != rate * stride:
        raise ValueError("Invalid WAV channel count, sample rate or frame size")
    offset, length = data
    if not length or length % stride:
        raise ValueError("Empty or truncated WAV data: expected whole frames")
    return code, channels, rate, stride, bits, offset, length // stride


def _samples(raw, bits, floating):
    if bits == 24:
        # Left-align each signed 24-bit sample so the sign bit is preserved.
        expanded = bytearray(len(raw) // 3 * 4)
        for i in range(3):
            expanded[i + 1 :: 4] = raw[i::3]
        raw = expanded
    kind = "f" if floating else "h" if bits == 16 else "i"
    if sys.byteorder == "little":
        return memoryview(raw).cast(kind)
    from array import array

    values = array(kind, raw)
    values.byteswap()
    return values


def _windows(frames, channels):
    """Full scan for short exports, then 1024 windows including both ends."""
    block = max(1, 8192 // channels)
    if frames <= block * 1024:
        for start in range(0, frames, block):
            yield start, min(block, frames - start)
    else:
        for i in range(1024):
            yield i * (frames - block) // 1023, block


def inspect_wav(path: Path) -> dict:
    """Raise ValueError/OSError for incomplete or invalid files. Peak is linear."""
    path = Path(path)
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        code, channels, rate, stride, bits, offset, frames = _header(stream, before.st_size)
        floating = code == 3
        scale = 1 if floating else 2 ** (15 if bits == 16 else 31)
        peak = power = checked = 0
        for start, count in _windows(frames, channels):
            stream.seek(offset + stride * start)
            values = _samples(_read(stream, count * stride), bits, floating)
            peak = max(peak, max(values), -min(values))
            power += math.sumprod(values, values) if hasattr(math, "sumprod") else sum(v * v for v in values)
            checked += count
        after = path.stat()
        if (
            not os.path.samestat(before, after)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise ValueError("WAV changed during inspection, retry when rendering finishes")
    if not math.isfinite(power):
        raise ValueError("WAV contains non-finite samples")
    rms = math.sqrt(power / (checked * channels)) / scale
    peak /= scale
    return {
        "ok": True,
        "path": str(path),
        "bytes": before.st_size,
        "format": "IEEE_FLOAT" if floating else "PCM",
        "bit_depth": bits,
        "sample_rate": rate,
        "channels": channels,
        "frames": frames,
        "duration_seconds": frames / rate,
        "peak": peak,
        "rms_dbfs": 20 * math.log10(rms) if rms else None,
        "silent": peak <= 10 ** (-90 / 20),
        "sampled": checked < frames,
        "frames_checked": checked,
    }


def check_audio(path: str) -> dict:
    """Apply the same local-file policy as the SVP tools before reading user input."""
    from svp_files import _path

    return inspect_wav(_path(path, ".wav"))


def audio_tools() -> list[types.Tool]:
    from mcp import types

    return [
        types.Tool(
            name="check_audio",
            description=(
                "Validate an existing local PCM 16/24/32 or float32 WAV. Returns duration, "
                "format, linear peak, RMS dBFS (null for zero) and silent (peak <= -90 dBFS). "
                "For long files sampled=true marks estimated levels from 1024 windows."
            ),
            inputSchema={
                "type": "object",
                "required": ["path"],
                "additionalProperties": False,
                "properties": {
                    "path": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 30000,
                        "description": "Absolute local path to a .wav file",
                    }
                },
            },
            annotations=types.ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
    ]
