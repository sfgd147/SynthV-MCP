"""Studio 2 Lua MCP operations, encoded for the panel's scalar-only mailbox."""

import math

from jsonschema import Draft202012Validator
from mcp import types

INDEX = {"type": "integer", "minimum": 1}
PROJECT = {
    "type": "string",
    "minLength": 1,
    "maxLength": 128,
    "description": "Current project token from status. Verify the filename first.",
}
TEXT = {"type": "string", "maxLength": 64, "pattern": r"^[^\x00-\x1f\x7f]*$"}
NAME = {**TEXT, "minLength": 1}
EXPECTED_NAME = {**NAME, "maxLength": 512}
BOOL = {"type": "boolean"}
SECOND = {"type": "number", "minimum": 0, "maximum": 86400}
BEAT = {
    "type": "number",
    "minimum": 0,
    "maximum": 1000000,
    "description": "Quarter notes from project start. First beat is 0.",
}
BLICK = {"type": "integer", "minimum": 0, "maximum": 2**53 - 1}
GROUP = {"track": INDEX, "group": INDEX, "uuid": {**NAME, "maxLength": 128}}
RANGES = {
    "loudness": (-48, 12),
    "pitchDelta": (-1200, 1200),
    "breathiness": (-1, 1),
    "gender": (-1, 1),
    "tension": (-1, 1),
}
VOICE_RANGES = {key: limits for key, limits in RANGES.items() if key != "pitchDelta"}
VOICE_RANGES["tone_shift"] = (-800, 800)
MODE_KEYS = ("pitch", "timbre", "pronunciation")


def record(props, required):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


def tool(name, help_text, props, required=(), *, read=False, destructive=False):
    return types.Tool(
        name=name,
        description=help_text,
        inputSchema=record(props, required),
        annotations=types.ToolAnnotations(
            readOnlyHint=read, destructiveHint=destructive, openWorldHint=False
        ),
    )


def lua_tools() -> list[types.Tool]:
    return [
        tool(
            "capabilities",
            "Inspect available editor API methods for playback, voice, saving, "
            "export and timeline control. Only checks for method presence.",
            {},
            read=True,
        ),
        tool(
            "transport",
            "Read playback status and playhead or control playback. All actions except "
            "status require project. For seek, loop, or optional play position, use seconds, beat "
            "or track+group+note. Loop ends at end_seconds or end_beat, defaulting to the selected "
            "note's end. Pause holds position, stop resets to playback start and stays connected.",
            {
                "project": PROJECT,
                "action": {"type": "string", "enum": ["status", "play", "pause", "stop", "seek", "loop"]},
                "seconds": SECOND,
                "beat": BEAT,
                **GROUP,
                "note": INDEX,
                "end_seconds": SECOND,
                "end_beat": BEAT,
            },
            ("action",),
        ),
        tool(
            "set_tempo",
            "Insert or update a tempo at beat (quarter notes from 0) with bpm, "
            "or remove a noninitial mark with remove=true. Returns the tempo and meter maps.",
            {
                "project": PROJECT,
                "beat": BEAT,
                "bpm": {"type": "number", "minimum": 20, "maximum": 400},
                "remove": BOOL,
            },
            ("project", "beat"),
            destructive=True,
        ),
        tool(
            "set_meter",
            "Insert or update the time signature at a 1-based measure with numerator "
            "and denominator, or remove a noninitial mark with remove=true.",
            {
                "project": PROJECT,
                "measure": {**INDEX, "maximum": 100000},
                "numerator": {**INDEX, "maximum": 32},
                "denominator": {"type": "integer", "enum": [1, 2, 4, 8, 16, 32]},
                "remove": BOOL,
            },
            ("project", "measure"),
            destructive=True,
        ),
        tool(
            "mix_track",
            "Rename a track or set its gain, pan (-1 left, +1 right), mute, solo, "
            "or file export selection (bounced). Supply expected_name to guard the track index.",
            {
                "project": PROJECT,
                "track": INDEX,
                "expected_name": EXPECTED_NAME,
                "name": NAME,
                "gain_db": {"type": "number", "minimum": -24, "maximum": 24},
                "pan": {"type": "number", "minimum": -1, "maximum": 1},
                "muted": BOOL,
                "solo": BOOL,
                "bounced": BOOL,
            },
            ("project", "track"),
            destructive=True,
        ),
        tool(
            "remove_track",
            "Remove the indexed track and its references. Confirm its current "
            "name from status. Cannot remove the last track. Refresh status after removal.",
            {"project": PROJECT, "track": INDEX, "expected_name": EXPECTED_NAME},
            ("project", "track", "expected_name"),
            destructive=True,
        ),
        tool(
            "pronunciation",
            "Set a note's space-separated phoneme override and/or language. "
            "An empty string clears that override. Read computed_phonemes from notes when ready.",
            {
                "project": PROJECT,
                **GROUP,
                "note": INDEX,
                "expected_lyrics": TEXT,
                "phonemes": TEXT,
                "language": {"type": "string", "enum": ["", "mandarin", "japanese", "english", "cantonese"]},
            },
            ("project", "track", "group", "note"),
            destructive=True,
        ),
        tool(
            "voice_settings",
            "Read or write voice defaults for one group reference, including "
            "loudness (dB), tone_shift (cents), tension, gender and breathiness. To adjust a "
            "vocal mode use its exact editor name with pitch, timbre and/or pronunciation "
            "(0..150). Existing amounts are retained, unset ones default to 0. Untouched modes "
            "may be absent. Experimental singers controls unison count (1..16), spacing is "
            "read-only. Writes require project and must pass a detached clone test first. "
            "Use curve for unsupported defaults. This does not switch voice databases.",
            {
                "project": PROJECT,
                **GROUP,
                "action": {"type": "string", "enum": ["read", "write"]},
                **{
                    key: {"type": "number", "minimum": lo, "maximum": hi}
                    for key, (lo, hi) in VOICE_RANGES.items()
                },
                "mode": NAME,
                "singers": {**INDEX, "maximum": 16},
                **{key: {"type": "number", "minimum": 0, "maximum": 150} for key in MODE_KEYS},
            },
            ("track", "group", "action"),
            destructive=True,
        ),
        tool(
            "curve",
            "Read automation within inclusive start/end group-local blicks. Continue at "
            "next_start. For write supply project and up to 128 points, each with position and "
            "either value or remove=true. Only the listed positions are changed. Loudness -48..12 "
            "dB, pitchDelta -1200..1200 cents, other values -1..1.",
            {
                "project": PROJECT,
                **GROUP,
                "param": {"type": "string", "enum": list(RANGES)},
                "action": {"type": "string", "enum": ["read", "write"]},
                "start": BLICK,
                "end": BLICK,
                "limit": {**INDEX, "maximum": 512},
                "points": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 128,
                    "items": record(
                        {"position": BLICK, "value": {"type": "number"}, "remove": BOOL}, ("position",)
                    ),
                },
            },
            ("track", "group", "param", "action"),
            destructive=True,
        ),
    ]


_VALIDATORS = {t.name: Draft202012Validator(t.inputSchema) for t in lua_tools()}


def _transport(fields):
    action = fields["action"]
    if action != "status" and "project" not in fields:
        raise ValueError("Playback controls require the current project token")
    if {"track", "group", "note", "uuid"} & fields.keys() and not {"track", "group", "note"} <= fields.keys():
        raise ValueError("Supply track, group and note together")
    starts = {"beat", "seconds", "note"} & fields.keys()
    ends = {"end_beat", "end_seconds"} & fields.keys()
    if len(starts) > 1 or (starts and action not in ("seek", "play", "loop")):
        raise ValueError("Only seek, play and loop accept one position")
    if action in ("seek", "loop") and not starts:
        raise ValueError("Specify seconds, beat or a note")
    if ends and action != "loop":
        raise ValueError("Only loop accepts an end position")
    if action == "loop":
        if len(ends) > 1 or (not ends and "note" not in starts):
            raise ValueError("Specify one end_seconds or end_beat for the loop")
        for unit in ("beat", "seconds"):
            if unit in starts and f"end_{unit}" in ends and fields[f"end_{unit}"] <= fields[unit]:
                raise ValueError("Loop end must follow start")


def _curve(fields):
    if fields["action"] == "read":
        if "points" in fields or fields.get("start", 0) > fields.get("end", BLICK["maximum"]):
            raise ValueError("Read with start <= end and no input points")
        return
    if not {"project", "points"} <= fields.keys() or {"start", "end", "limit"} & fields.keys():
        raise ValueError("Write requires project and points, without start, end or limit")
    points = fields.pop("points")
    fields["count"] = len(points)
    low, high = RANGES[fields["param"]]
    seen = set()
    for i, point in enumerate(points, 1):
        position = point["position"]
        if position in seen:
            raise ValueError("Duplicate control point")
        seen.add(position)
        fields[f"position_{i}"] = position
        if point.get("remove", False) == ("value" in point):
            raise ValueError("Specify either value or remove=true")
        if point.get("remove"):
            fields[f"remove_{i}"] = 1
        else:
            if not low <= point["value"] <= high:
                raise ValueError(f"Curve values must be between {low} and {high}")
            fields[f"value_{i}"] = point["value"]


def prepare_lua(name, args) -> dict:
    """Validate direct callers as well as MCP requests, then encode one Lua operation."""
    if name not in _VALIDATORS:
        raise ValueError("Unknown Lua operation")
    error = next(_VALIDATORS[name].iter_errors(args), None)
    if error:
        raise ValueError(error.message)
    fields = dict(args)
    if name == "transport":
        _transport(fields)
    elif name == "curve":
        _curve(fields)
    elif name == "voice_settings":
        amounts = set(MODE_KEYS) & fields.keys()
        settings = (VOICE_RANGES.keys() | {"singers"}) & fields.keys()
        if ("mode" in fields) != bool(amounts) or not fields.get("mode", "ok").strip():
            raise ValueError("Specify a vocal mode name together with one or more amounts")
        if fields["action"] == "read":
            if settings or amounts:
                raise ValueError("Read does not accept voice changes")
        elif "project" not in fields or not (settings or amounts):
            raise ValueError("Write requires project and at least one voice setting")
    elif name == "mix_track":
        if not {"name", "gain_db", "pan", "muted", "solo", "bounced"} & fields.keys():
            raise ValueError("Supply one or more track changes")
        if "name" in fields and not fields["name"].strip():
            raise ValueError("Track name is blank")
    elif name in ("set_tempo", "set_meter"):
        values = {"bpm"} if name == "set_tempo" else {"numerator", "denominator"}
        if fields.get("remove"):
            if values & fields.keys() or fields.get("beat") == 0 or fields.get("measure") == 1:
                raise ValueError("Only remove a noninitial mark, without new values")
        elif not values <= fields.keys():
            raise ValueError("Missing tempo or meter values")
    elif name == "pronunciation" and not {"language", "phonemes"} & fields.keys():
        raise ValueError("Supply phonemes or language")
    for key, value in fields.items():
        if isinstance(value, bool):
            fields[key] = int(value)
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Values must be finite")
        if isinstance(value, str) and any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError("Control characters are not permitted")
    return fields
