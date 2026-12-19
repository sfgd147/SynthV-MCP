"""Bounded SVP file operations. A write always publishes a new file, never its source."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import uuid
import wave
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING

from bridge import checkpoint
from settings import home

if TYPE_CHECKING:
    from mcp import types

QUARTER = 705600000
DB_ROOT = Path(
    os.environ.get("SYNTHV_DB_ROOT")
    or (
        Path(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming")))
        / "Dreamtonics/Synthesizer V Studio 2/databases"
    )
)
LANGUAGES = ["mandarin", "japanese", "english", "cantonese", "spanish", "korean"]
VOICE_FIELDS = {
    "gender": ("paramGender", -1, 1),
    "tension": ("paramTension", -1, 1),
    "breathiness": ("paramBreathiness", -1, 1),
    "loudness": ("paramLoudness", -48, 12),
    "tone_shift": ("paramToneShift", -800, 800),
}
MODE_FIELDS = ("pitch", "timbre", "pronunciation")


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _text(value, label, size=128):
    _check(
        isinstance(value, str)
        and 0 < len(value) <= size
        and value.strip() == value
        and not any(ord(c) < 32 or ord(c) == 127 for c in value),
        f"Invalid {label}",
    )
    return value


def _leaf(value):
    _text(value, "file name", 220)
    _check(
        not set(value) & set('<>:"/\\|?*')
        and not value.endswith((".", " "))
        and not (getattr(os.path, "isreserved", lambda _: False))(value),
        "Expected a plain file name",
    )
    return value


def _local(path):
    _check(
        path.is_absolute() and not str(path).startswith(("\\\\", "//")) and ".." not in path.parts,
        "Use an absolute local path without '..'",
    )
    if os.name == "nt":
        import ctypes

        _check(
            len(path.drive) == 2
            and path.drive[1] == ":"
            and ":" not in str(path)[2:]
            and ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) in (2, 3, 6),
            "Only local drive paths are supported",
        )
    return path


def _path(raw, suffix=None, *, create=False):
    p = _local(Path(_text(raw, "path", 30000)))
    if suffix is None:
        resolved = _local(p.resolve(strict=True))
        _check(resolved.is_dir(), "Expected an existing folder")
        return resolved
    _leaf(p.name)
    _check(p.suffix.lower() == suffix, f"Expected a {suffix} file")
    parent = _local(p.parent.resolve(strict=True))
    _check(parent.is_dir(), "Parent folder must exist")
    p = parent / p.name
    if create:
        _check(not os.path.lexists(p), f"Destination exists. Choose a new {suffix} path")
    else:
        _check(not p.is_symlink() and p.is_file(), f"Missing or linked {suffix} file")
    return p


def _number(value, lo, hi, label, integral=False):
    allowed = (int,) if integral else (int, float)
    _check(
        type(value) in allowed and math.isfinite(value) and lo <= value <= hi,
        f"Invalid {label}, expected {lo}..{hi}",
    )
    return value


def _invalid_constant(value):
    raise ValueError(f"Invalid numeric value in project: {value}")


def _load(path):
    _check(0 < path.stat().st_size <= 128 * 1024 * 1024, "Empty or oversized project")
    raw = path.read_bytes()
    obj = json.loads(raw.rstrip(b"\0").decode("utf-8-sig"), parse_constant=_invalid_constant)
    _check(
        isinstance(obj, dict)
        and isinstance(obj.get("version"), int)
        and isinstance(obj.get("tracks"), list)
        and isinstance(obj.get("library"), list)
        and isinstance(obj.get("renderConfig"), dict)
        and obj.get("time", {}).get("tempo"),
        "Invalid or unsupported JSON .svp project",
    )
    for t in obj["tracks"]:
        _check(
            isinstance(t.get("mainRef"), dict)
            and isinstance(t.get("mainGroup"), dict)
            and isinstance(t.get("groups"), list),
            "Invalid track structure",
        )
    return obj, hashlib.sha256(raw).hexdigest()


def _voice_map():
    """Optional user mapping, never an assumption about other machines' bank IDs."""
    try:
        path = home() / "voices.json"
        if not path.exists():
            return {}, None
        _check(not path.is_symlink() and path.stat().st_size <= 64 * 1024, "Check voices.json size or link")
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        _check(isinstance(data, dict), "Expected a voices.json object")
        for key, item in data.items():
            _leaf(key)
            _check(
                isinstance(item, dict)
                and set(item) == {"name", "language"}
                and item.get("language") in LANGUAGES,
                "Each voice needs a name and supported native language",
            )
            _text(item["name"], "voice name")
        names = [v["name"].casefold() for v in data.values()]
        _check(len(set(names)) == len(names), "Duplicate mapped singer names")
        return data, None
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        return {}, f"Voice map ignored: {exc}"


def _database_root():
    """Unavailable or malformed model directories must not block offline SVP work."""
    try:
        root = _local(_local(DB_ROOT).resolve(strict=True))
        return root if root.is_dir() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _banks():
    """Count installed model files only. Catalog metadata alone does not mean installed."""
    result = []
    root = _database_root()
    if root is None:
        return result
    mapping, _ = _voice_map()
    try:
        folders = sorted(root.iterdir())
    except OSError:
        return result
    for folder in folders:
        try:
            if not folder.is_dir() or folder.name in ("meta", "tmp") or folder.is_symlink():
                continue
            versions = sorted(
                (
                    v.name
                    for v in folder.iterdir()
                    if v.is_dir()
                    and not v.is_symlink()
                    and v.name.isascii()
                    and v.name.isdecimal()
                    and len(v.name) <= 6
                    and any(f.is_file() for f in v.glob("*.dnni"))
                ),
                key=int,
            )
            if versions:
                result.append(
                    dict(id=folder.name, singer=mapping.get(folder.name, {}).get("name"), versions=versions)
                )
        except OSError:
            continue
    return result


def _catalog(name):
    root = _database_root()
    if root is None:
        return {}
    for meta in (root / "meta").glob("*.json"):
        try:
            if meta.is_symlink() or meta.stat().st_size > 1024 * 1024:
                continue
            row = json.loads(meta.read_bytes().rstrip(b"\0"))
            if row.get("name", "").casefold() == name.casefold():
                return row
        except (OSError, ValueError, AttributeError, RecursionError):
            continue
    return {}


def _database(name, version=None, language=None, previous=None, legacy=False):
    """Build database selection using actual metadata and track defaults when available."""
    if not name:
        _check(version is None and language is None, "Specify singer before version/language")
        db = dict(name="", version="-2", language="", languageOverride="", backendType="")
    else:
        _text(name, "singer")
        metadata = _catalog(name)
        old = previous if previous and previous.get("name", "").casefold() == name.casefold() else {}
        bank = next((b for b in _banks() if (b["singer"] or "").casefold() == name.casefold()), None)
        _check(bank or old or metadata, "Singer is absent from local metadata and this track")
        if version is None:
            version = bank["versions"][-1] if bank else old.get("version")
        _check(
            isinstance(version, str) and version.isascii() and version.isdecimal() and 1 <= len(version) <= 6,
            "Specify an installed numeric voice version, e.g. '205'",
        )
        _check(not bank or version in bank["versions"], "Voice version not installed")
        native = (
            old.get("language")
            or (metadata.get("languages") or [""])[0]
            or (_voice_map()[0].get(bank["id"], {}).get("language") if bank else "")
        )
        _check(native, "Cannot determine native language")
        _check(language is None or language in LANGUAGES, "Unsupported singing language")
        db = dict(old)
        db.update(
            name=metadata.get("name") or old.get("name") or bank["singer"],
            language=native,
            version=version,
            backendType=old.get("backendType") or "SVR3",
            languageOverride=language or (previous or {}).get("languageOverride", ""),
        )
    if legacy:
        phones = {"japanese": "romaji", "mandarin": "xsampa", "english": "arpabet"}
        db["phoneset"] = phones.get(db["language"], db.get("phoneset", ""))
        db["phonesetOverride"] = phones.get(db["languageOverride"], "")
    return db


def _uid():
    return str(uuid.uuid4())


def _group(name):
    params = "pitchDelta vibratoEnv loudness tension breathiness voicing gender toneShift mouthOpening"
    return dict(
        uuid=_uid(),
        name=name,
        notes=[],
        pitchControls=[],
        vocalModes={},
        musicalScale=dict(type="Major", root="C"),
        parameters={key: dict(mode="cubic", points=[]) for key in params.split()},
    )


def _ref(group, db):
    take = dict(id=0, seedDuration=0, seedPitch=0, seedTimbre=0, liked=False)
    return dict(
        uuid=_uid(),
        groupID=group["uuid"],
        blickOffset=0,
        pitchOffset=0,
        blickAbsoluteBegin=0,
        blickAbsoluteEnd=-1,
        mute=False,
        isInstrumental=False,
        database=db,
        dictionary="",
        voicePresetName="",
        timestampLMR=0,
        timestampLRSR=0,
        voice=dict(vocalModeInherited=True, vocalModePreset="", vocalModeParams={}),
        takes=dict(activeTakeId=0, takes=[take]),
    )


def _track(name, db, order=0):
    main = _group("main")
    return dict(
        name=name,
        dispOrder=order,
        dispColor="ff25b8a4",
        renderEnabled=False,
        mixer=dict(gainDecibel=0.0, pan=0.0, mute=False, solo=False, display=True),
        mainGroup=main,
        mainRef=_ref(main, db),
        groups=[],
    )


def _create(a):
    bpm = _number(a.get("bpm", 120), 20, 400, "bpm")
    top = _number(a.get("numerator", 4), 1, 32, "numerator", True)
    bottom = a.get("denominator", 4)
    _check(type(bottom) is int and bottom in (1, 2, 4, 8, 16, 32), "Invalid denominator")
    bars = _number(a.get("bars", 16), 1, 10000, "bars", True)
    time = dict(
        tempo=[dict(position=0, bpm=float(bpm))],
        startTimeSeconds=0.0,
        meter=[dict(index=0, numerator=top, denominator=bottom)],
    )
    lead = _track(
        _text(a.get("name", "主唱"), "track name", 64),
        _database(a.get("singer"), a.get("version"), a.get("language")),
    )
    group = _group(lead["name"] + " 1")
    ref = _ref(group, _database(None))
    ref["blickAbsoluteEnd"] = QUARTER * 4 * bars * top // bottom
    lead["groups"].append(ref)
    return dict(
        version=204,
        uuid=_uid(),
        time=time,
        tracks=[lead],
        library=[group],
        projectMixer=dict(linkRoomSettings=True),
        loopBegin=0,
        loopEnd=0,
        loopEnabled=False,
        renderConfig=dict(
            numChannels=2,
            aspirationFormat="noAspiration",
            bitDepth=24,
            sampleRate=44100,
            exportMixDown=True,
            exportPitch=False,
            bypassPan=False,
            bypassGain=False,
            bypassEffects=False,
        ),
    )


def _select_track(p, index):
    return p["tracks"][_number(index, 1, len(p["tracks"]), "track", True) - 1]


def effective_database(main, override):
    """Studio 2 can override the version alone and inherit singer identity."""
    if override.get("name"):
        return dict(override)
    db = dict(main)
    for key in ("languageOverride", "phonesetOverride"):
        if override.get(key):
            db[key] = override[key]
    if str(override.get("version", "")).isdecimal():
        db["version"] = str(override["version"])
    return db


def _set_voice(p, a):
    t = _select_track(p, a["track"])
    refs = [t["mainRef"], *t["groups"]]
    _check(not refs[0].get("isInstrumental"), "Cannot assign a singer to an audio track")
    target = _number(a.get("group", 1), 1, len(refs), "group", True)
    ref = refs[target - 1]
    _check(not ref.get("isInstrumental"), "Instrumental reference")
    prev = effective_database(refs[0].get("database") or {}, ref.get("database") or {})
    legacy = p["version"] < 200
    db = _database(a["singer"], a.get("version"), a.get("language"), prev, legacy)
    ref["database"] = db
    if "group" not in a:
        for other in refs[1:]:
            if not other.get("isInstrumental"):
                local = other.get("database", {})
                if local.get("name"):
                    other["database"] = _database(None, legacy=legacy)
                elif str(local.get("version", "")).isdecimal():
                    local["version"] = "-2"


def _write_modes(main, voice, changes):
    _check(
        isinstance(changes, list) and 1 <= len(changes) <= 128, "modes must contain 1..128 named vocal modes"
    )
    params = voice.setdefault("vocalModeParams", {})
    if voice is not main and voice.get("vocalModeInherited", True):
        # Freeze inherited values so a one-dimension edit keeps the other modes intact.
        params.update(deepcopy(main.get("vocalModeParams", {})))
    seen = set()
    for patch in changes:
        _check(
            isinstance(patch, dict)
            and "name" in patch
            and 2 <= len(patch)
            and patch.keys() <= {"name", *MODE_FIELDS},
            "Each mode needs a name and pitch, timbre or pronunciation",
        )
        name = _text(patch["name"], "vocal mode name", 64)
        _check(name.casefold() not in seen, f"Repeated vocal mode {name}")
        seen.add(name.casefold())
        mode = params.setdefault(name, {})
        for key in MODE_FIELDS:
            if key in patch:
                mode[key] = float(_number(patch[key], 0, 150, f"{name}.{key}"))
            else:
                mode.setdefault(key, 0.0)
    voice["vocalModeInherited"] = False
    voice["vocalModePreset"] = ""


def _configure_voice(p, settings):
    _check(
        isinstance(settings, list) and 1 <= len(settings) <= 128,
        "settings must contain 1..128 track/group patches",
    )
    plan = {}
    for patch in settings:
        _check(
            isinstance(patch, dict)
            and "track" in patch
            and patch.keys() <= {"track", "group", "modes", *VOICE_FIELDS}
            and patch.keys() - {"track", "group"},
            "Specify track and one or more voice settings",
        )
        track = _select_track(p, patch["track"])
        refs = [track["mainRef"], *track["groups"]]
        group = _number(patch.get("group", 1), 1, len(refs), "group", True)
        ref = refs[group - 1]
        _check(
            not refs[0].get("isInstrumental") and not ref.get("isInstrumental"),
            "Cannot set voice parameters on an audio track",
        )
        key = (patch["track"], group)
        _check(key not in plan, f"Duplicate voice settings for track/group {key}")
        plan[key] = (patch, refs[0], ref)
    # A child inheriting the main group's settings must see all main changes,
    # independently of the order in which settings appeared in the request.
    for key in sorted(plan):
        patch, main, ref = plan[key]
        voice = ref.setdefault("voice", {})
        for field, (saved, low, high) in VOICE_FIELDS.items():
            if field in patch:
                voice[saved] = float(_number(patch[field], low, high, field))
        if "modes" in patch:
            _write_modes(main.get("voice", {}), voice, patch["modes"])


def _refs(p):
    for t in p["tracks"]:
        yield from (t["mainRef"], *t["groups"])


def _relative(audio, directory):
    try:
        return Path(os.path.relpath(audio, directory)).as_posix()
    except ValueError:
        return audio.as_posix()  # File is on another Windows drive.


def _audio_path(filename, directory):
    path = Path(_text(filename, "audio reference", 30000))
    _check(
        path.suffix.lower() in {".wav", ".flac", ".aiff", ".aif", ".mp3", ".ogg", ".m4a", ".wma"},
        "Unsupported audio reference",
    )
    _check(not path.anchor or path.is_absolute(), "Invalid audio reference")
    return _local(Path(os.path.normpath(directory / path)))


def _rebase(p, source, dest):
    for ref in _refs(p):
        audio = ref.get("audio")
        if audio and audio.get("filename"):
            audio["filename"] = _relative(_audio_path(audio["filename"], source.parent), dest.parent)


def _timeline(p, duration):
    tempo = p["time"]["tempo"]
    _check(tempo[0]["position"] == 0, "Timeline must start at tick 0")
    elapsed = 0.0
    for i, event in enumerate(tempo):
        pos, bpm = event["position"], event["bpm"]
        _check(isinstance(pos, int) and 0 < bpm <= 1000, "Invalid tempo")
        end = pos + int(round((duration - elapsed) * bpm * QUARTER / 60))
        if i + 1 == len(tempo) or end <= tempo[i + 1]["position"]:
            return end
        delta = tempo[i + 1]["position"] - pos
        _check(delta > 0, "Unsorted tempo events")
        elapsed += delta * 60 / (bpm * QUARTER)
    raise ValueError("Missing tempo")


def _backing(p, a, dest):
    wav = _path(a["backing_wav"], ".wav")
    with wave.open(str(wav), "rb") as file:
        frames, rate = file.getnframes(), file.getframerate()
        _check(
            file.getnchannels() in (1, 2) and frames > 0 and 8000 <= rate <= 384000,
            "Expected a nonempty PCM mono/stereo WAV",
        )
        file.setpos(frames - 1)
        _check(len(file.readframes(1)) == file.getsampwidth() * file.getnchannels(), "Truncated WAV")
        seconds = frames / rate
    end = _timeline(p, seconds)
    if "audio_track" in a:
        t = _select_track(p, a["audio_track"])
        _check(t["mainRef"].get("isInstrumental"), "Replacement target must be an audio track")
    else:
        t = _track("伴奏", _database(None, legacy=p["version"] < 200), len(p["tracks"]))
        t["dispColor"] = "ffd99751"
        t["mixer"]["gainDecibel"] = -5.0
        p["tracks"].append(t)
    t["mainRef"].update(
        isInstrumental=True,
        blickAbsoluteBegin=0,
        blickAbsoluteEnd=end,
        blickOffset=0,
        audio=dict(
            filename=_relative(wav, dest.parent),
            duration=seconds,
            bpm=float(p["time"]["tempo"][0]["bpm"]),
            alternativeBPMs=[],
            beatLocations=[],
        ),
    )
    t["mainRef"].setdefault("voice", {})["vocalModeInherited"] = False


def _render(p, a, dest):
    c = p["renderConfig"]
    c.update(
        destination=str(_path(a["render_dir"]) if "render_dir" in a else dest.parent),
        filename=_leaf(a.get("render_name", dest.stem)),
    )
    for arg, key, allowed in (
        ("channels", "numChannels", (1, 2)),
        ("bit_depth", "bitDepth", (16, 24, 32)),
        ("sample_rate", "sampleRate", (44100, 48000, 88200, 96000)),
    ):
        if arg in a:
            _check(type(a[arg]) is int and a[arg] in allowed, f"Unsupported {arg}")
            c[key] = a[arg]
    c["exportMixDown"] = a.get("mixdown", c.get("exportMixDown", True))
    _check(type(c["exportMixDown"]) is bool, "mixdown must be true or false")
    if "stems" in a:
        _check(isinstance(a["stems"], list), "stems must be a list of 1-based track indices")
        chosen = {_number(j, 1, len(p["tracks"]), "stem index", True) for j in a["stems"]}
        for j, t in enumerate(p["tracks"], 1):
            t["renderEnabled"] = j in chosen
    if "stems" in a or "mixdown" in a:
        _check(
            c["exportMixDown"] or any(t.get("renderEnabled") for t in p["tracks"]),
            "Select mixdown or at least one stem",
        )


def _fresh_render(config):
    name = config["filename"].casefold()
    for item in Path(config["destination"]).iterdir():
        if item.suffix.casefold() == ".wav":
            stem = item.stem.casefold()
            _check(
                stem != name and not stem.startswith(name + "_"),
                "An export already uses this prefix. Choose a fresh render_name or render_dir.",
            )


def _summary(p, dest, digest):
    groups = {g["uuid"]: g for g in p["library"]}
    result = []
    available = {(b["singer"], version) for b in _banks() for version in b["versions"]}
    warnings = set()
    for i, t in enumerate(p["tracks"], 1):
        main = t["mainRef"]
        db = main.get("database", {})
        mixer = t.get("mixer", {})
        row = dict(
            track=i,
            name=t["name"],
            instrumental=bool(main.get("isInstrumental")),
            singer=db.get("name"),
            version=db.get("version"),
            language=db.get("languageOverride") or db.get("language"),
            mixer={k: mixer[k] for k in ("gainDecibel", "pan", "mute", "solo", "display") if k in mixer},
            render_enabled=t.get("renderEnabled"),
            groups=[],
        )
        for j, ref in enumerate((main, *t["groups"]), 1):
            g = t["mainGroup"] if j == 1 else groups.get(ref["groupID"], {})
            d = effective_database(db, ref.get("database", {}))
            if d.get("name") and (d["name"], d.get("version")) not in available:
                warnings.add(f"Installation unconfirmed for {d['name']} version {d.get('version')}")
            info = dict(
                group=j,
                name=g.get("name"),
                uuid=ref.get("groupID"),
                notes=len(g.get("notes", [])),
                offset=ref.get("blickOffset", 0),
                singer=d.get("name") or row["singer"],
                version=d.get("version"),
                language=d.get("languageOverride")
                or (d.get("language") if d.get("name") else row["language"]),
            )
            if not ref.get("isInstrumental"):
                voice = ref.get("voice", {})
                keys = [
                    "vocalModeInherited",
                    "vocalModePreset",
                    "vocalModeParams",
                    *(v[0] for v in VOICE_FIELDS.values()),
                ]
                info["voice"] = {key: voice[key] for key in keys if key in voice}
            audio = ref.get("audio", {})
            if audio and audio.get("filename"):
                info["audio"] = dict(
                    filename=audio["filename"],
                    duration=audio.get("duration"),
                    path=str(_audio_path(audio["filename"], dest.parent)),
                )
                if j == 1:
                    row["audio"] = info["audio"]
            row["groups"].append(info)
        row["notes"] = sum(g["notes"] for g in row["groups"])
        result.append(row)
    return dict(
        path=str(dest),
        sha256=digest,
        version=p["version"],
        uuid=p.get("uuid"),
        tracks=result,
        time=p["time"],
        render=p["renderConfig"],
        warnings=sorted(warnings),
    )


def _publish(dest, p):
    # Validate a complete round-trip before exclusive, same-directory publication.
    raw = json.dumps(p, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    f, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".sv-mcp-", suffix=".tmp")
    try:
        with os.fdopen(f, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        checked, digest = _load(Path(tmp))
        _check(checked == p, "SVP read-back mismatch")
        response = _summary(checked, dest, digest)
        checkpoint(writing=True)
        if os.name == "nt":
            os.rename(tmp, dest)  # Windows rename refuses to replace an existing file.
            tmp = None
        else:
            os.link(tmp, dest)
        return response
    finally:
        if tmp:
            Path(tmp).unlink(missing_ok=True)


_VOICE = "singer version language"
_BACKING = "backing_wav audio_track"
_RENDER = "render_dir render_name mixdown stems sample_rate bit_depth channels"
_SPECS = {
    "list_voices": (
        "",
        "project_path",
        "List local model versions and optional saved project references. Installation does not guarantee activation.",
    ),
    "inspect_project": (
        "path",
        "",
        "Read a saved local SVP and report groups, voice, audio, tempo, mixer and render settings.",
    ),
    "create_project": (
        "path",
        f"name bpm numerator denominator bars {_VOICE} backing_wav {_RENDER}",
        "Create a blank SVP with one vocal track and editable group 2. Default 16 bars, 120 BPM, 4/4.",
    ),
    "clone_project": (
        "source path",
        f"track group {_VOICE} {_BACKING} {_RENDER}",
        "Clone a saved SVP, rebasing audio paths. Optionally change singer (requires track), WAV and render settings.",
    ),
    "switch_voice": (
        "source path track singer",
        "group version language",
        "Select a singer for a whole vocal track, clearing group singer overrides, or only the specified group.",
    ),
    "configure_voice": (
        "source path settings",
        "render_name render_dir",
        "Patch saved voice defaults and vocal modes on up to 128 distinct track/group pairs. "
        "Group defaults to 1. Explicit modes disable inheritance and preserve other dimensions. "
        "Requires a fresh WAV prefix. Inspect the copy's tracks[].groups[].voice for stored values.",
    ),
    "attach_backing": (
        "source path backing_wav",
        "audio_track",
        "Append a backing track or replace an existing audio_track, using a linked mono/stereo PCM WAV.",
    ),
    "configure_render": (
        "source path",
        _RENDER,
        "Set export options in a project copy. No rendering is performed.",
    ),
}
FILE_TOOLS = frozenset(_SPECS)


def project_tools() -> list[types.Tool]:
    from mcp import types

    fields = {
        "path": {"type": "string", "description": "Absolute local .svp path. Writes require a new filename."},
        "source": {"type": "string", "description": "Existing absolute local .svp path to copy."},
        "project_path": {"type": "string", "description": "Optional absolute saved .svp path."},
        "name": {"type": "string", "maxLength": 64},
        "bpm": {"type": "number", "minimum": 20, "maximum": 400},
        "numerator": {"type": "integer", "minimum": 1, "maximum": 32},
        "denominator": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32]},
        "bars": {"type": "integer", "minimum": 1, "maximum": 10000},
        "track": {"type": "integer", "minimum": 1},
        "group": {"type": "integer", "minimum": 1, "description": "1 main, 2 first additional group."},
        "singer": {"type": "string", "minLength": 1, "description": "Exact singer name from list_voices."},
        "version": {
            "type": "string",
            "pattern": "^[0-9]{1,6}$",
            "description": "Installed revision, e.g. 205. Defaults to latest known.",
        },
        "language": {"type": "string", "enum": LANGUAGES},
        "backing_wav": {"type": "string", "description": "Absolute local PCM WAV path to link, not embed."},
        "audio_track": {"type": "integer", "minimum": 1, "description": "Existing audio track to replace."},
        "render_dir": {
            "type": "string",
            "description": "Existing local absolute directory. Default new project directory.",
        },
        "render_name": {"type": "string", "description": "Plain output basename. Default new project stem."},
        "mixdown": {"type": "boolean"},
        "stems": {"type": "array", "items": {"type": "integer", "minimum": 1}, "uniqueItems": True},
        "sample_rate": {"type": "integer", "enum": [44100, 48000, 88200, 96000]},
        "bit_depth": {"type": "integer", "enum": [16, 24, 32]},
        "channels": {"type": "integer", "enum": [1, 2]},
    }
    mode = dict(
        type="object",
        required=["name"],
        minProperties=2,
        additionalProperties=False,
        properties={
            "name": {"type": "string", "minLength": 1, "maxLength": 64},
            **{k: {"type": "number", "minimum": 0, "maximum": 150} for k in MODE_FIELDS},
        },
    )
    patch = dict(
        type="object",
        required=["track"],
        additionalProperties=False,
        anyOf=[{"required": [key]} for key in (*VOICE_FIELDS, "modes")],
        properties={
            "track": fields["track"],
            "group": fields["group"],
            **{
                k: {"type": "number", "minimum": lo, "maximum": hi} for k, (_, lo, hi) in VOICE_FIELDS.items()
            },
            "modes": {"type": "array", "minItems": 1, "maxItems": 128, "items": mode},
        },
    )
    fields["settings"] = {"type": "array", "minItems": 1, "maxItems": 128, "items": patch}
    out = []
    for name, (required, optional, description) in _SPECS.items():
        keys = required.split() + optional.split()
        if name not in {"inspect_project", "list_voices"}:
            description += " Offline, 1-based. Creates a new file only. Render path defaults to new folder/stem. Open the copy to apply."
        out.append(
            types.Tool(
                name=name,
                description=description,
                inputSchema=dict(
                    type="object",
                    properties={k: fields[k] for k in keys},
                    required=required.split(),
                    additionalProperties=False,
                ),
            )
        )
    return out


def run_file_tool(name, args) -> dict:
    try:
        _check(name in _SPECS and isinstance(args, dict), "Invalid file tool or arguments")
        required, optional, _ = _SPECS[name]
        missing = set(required.split()) - args.keys()
        unknown = args.keys() - set((required + " " + optional).split())
        _check(not missing, f"Missing arguments {sorted(missing)}")
        _check(not unknown, f"Unknown arguments {sorted(unknown)}")
        if name == "list_voices":
            references = []
            _, warning = _voice_map()
            if "project_path" in args:
                p, _ = _load(_path(args["project_path"], ".svp"))
                for track in p["tracks"]:
                    for ref in [track["mainRef"], *track["groups"]]:
                        db = effective_database(track["mainRef"].get("database", {}), ref.get("database", {}))
                        if db.get("name") and db not in references:
                            references.append(db)
            return dict(
                ok=True,
                installed=_banks(),
                project_references=references,
                mapping_warning=warning,
                note="Installed model files only. Activation is not checked. Unknown banks have singer=null. Map confirmed IDs in voices.json.",
            )
        dest = _path(args["path"], ".svp", create=name != "inspect_project")
        if name == "inspect_project":
            p, digest = _load(dest)
            return dict(ok=True, **_summary(p, dest, digest))
        if "singer" in args:
            _text(args["singer"], "singer")
        if name == "create_project":
            p = _create(args)
        else:
            source = _path(args["source"], ".svp")
            p, _ = _load(source)
            if "uuid" in p:
                p["uuid"] = _uid()
            _rebase(p, source, dest)
            if args.keys() & {"track", "group", "singer", "version", "language"}:
                _check("singer" in args and "track" in args, "Specify both track and singer")
                _set_voice(p, args)
        _check("audio_track" not in args or "backing_wav" in args, "Missing backing_wav")
        if "backing_wav" in args:
            _backing(p, args, dest)
        _render(p, args, dest)
        if name == "configure_voice":
            _fresh_render(p["renderConfig"])
            _configure_voice(p, args["settings"])
        return dict(ok=True, **_publish(dest, p))
    except (
        OSError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        IndexError,
        EOFError,
        wave.Error,
        OverflowError,
        RecursionError,
    ) as exc:
        return dict(ok=False, error=str(exc) or type(exc).__name__)
