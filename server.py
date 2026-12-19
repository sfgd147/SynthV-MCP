"""Local stdio MCP server for the Synthesizer V Studio 2 Pro Lua script (Windows)."""

import asyncio
import json
import math
import sys
from pathlib import Path

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audio_check import audio_tools, check_audio
from audio_ops import AUDIO_SPECS, audio_ops_tools, run_audio_op
from bridge import CURRENT, BridgeError, Operation
from live import add_pid, run_live, studio_tools
from lua_tools import lua_tools, prepare_lua
from project_ops import SPECS as PROJECT_OPS
from project_ops import project_ops_tools, run_project_op
from settings import VERSION, runtime
from svp_files import FILE_TOOLS, project_tools, run_file_tool

RUNTIME = None  # Tests can inject an isolated runtime. Resolve live settings lazily.
MAX_BATCH = 128
MAX_BLICK = 2**53 - 1
RANGES = {
    "loudness": (-48, 12),
    "tension": (-1, 1),
    "breathiness": (-1, 1),
    "gender": (-1, 1),
    "pitchDelta": (-1200, 1200),
}
app = Server(
    "synthv",
    version=VERSION,
    instructions=(
        "Control the saved project connected in Synthesizer V Studio 2 Pro. "
        "If offline use connect_editor or open_project. Use create_project for a new .svp. "
        "Call studio_status to list windows. Use pid if multiple. Call status and verify filename. Use the current project token and 1-based track, "
        "group and note indices. Check nonempty_vocal_groups before choosing a vocal group. "
        "Read notes or get_point before editing. Include the group uuid on writes and check "
        "expected fields when possible. Changes affect all references sharing a group UUID. "
        "Group-local timing uses integer blicks (one quarter = 705600000). "
        "Use create_track for new vocal tracks, add_notes and delete_notes for insertions and "
        "removals, edit_note for timing or individual edits, set_lyrics and set_points for batches. "
        "Refresh note indices after structural changes. Read back after writing. "
        "Use transport for playback, active_voice to change the selected group's version. "
        "Use save_project before render_audio. Only export with a fresh prefix. "
        "File operations such as switch_voice work on saved data. Open the new file with open_project. "
        "Use edit_project_copy for validated multi-group edits to a fresh file. "
        "Use computed_pitch for engine pitch. Use render_status to check a timed-out export. "
        "After any timeout check state before retrying. Call stop with project only to disconnect that panel."
    ),
)


INDEX = {"type": "integer", "minimum": 1}
PROJECT = {
    "type": "string",
    "minLength": 1,
    "maxLength": 128,
    "description": "Exact project token from status",
}
PITCH = {"type": "integer", "minimum": 0, "maximum": 127}
TEXT = {"type": "string", "maxLength": 64, "pattern": r"^[^\x00-\x1f\x7f]*$"}
LYRIC = {**TEXT, "minLength": 1}
ONSET = {
    "type": "integer",
    "minimum": 0,
    "maximum": MAX_BLICK,
    "description": "Group-local onset in blicks (705600000 per quarter note)",
}
DURATION = {
    "type": "integer",
    "minimum": 1,
    "maximum": MAX_BLICK,
    "description": "Length in blicks, excluding any trailing rest",
}
VIBRATO = {"type": "number", "minimum": 0, "maximum": 2}
GUARD = {
    "uuid": {
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "description": "Expected group UUID from status or notes, recommended for writes",
    }
}
GROUP = {"track": INDEX, "group": INDEX, "project": PROJECT}
NOTE = {**GROUP, "note": INDEX}
LOCATION = {
    "note": INDEX,
    "param": {"type": "string", "enum": list(RANGES)},
    "offset": {
        "type": "integer",
        "minimum": 0,
        "maximum": MAX_BLICK,
        "default": 0,
        "description": "Blicks after note onset, bounded by note duration",
    },
}
POINT = {
    **LOCATION,
    "value": {"type": "number"},
    "remove": {"anyOf": [{"type": "boolean"}, {"type": "integer", "enum": [0, 1]}]},
}
NEW_NOTE = {"onset": ONSET, "duration": DURATION, "pitch": PITCH, "lyrics": LYRIC, "vibrato": VIBRATO}


def record(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "required": list(required),
    }


def batch(items):
    return {"type": "array", "items": items, "minItems": 1, "maxItems": MAX_BATCH}


def tool(name, description, properties, required=(), *, read=True):
    return types.Tool(
        name=name,
        description=description,
        inputSchema=record(properties, required),
        annotations=types.ToolAnnotations(readOnlyHint=read, destructiveHint=not read, openWorldHint=False),
    )


TOOLS = [
    tool(
        "status",
        "Read the open SynthV project, tracks, groups, active_group, note counts, tempo and transport.",
        {},
    ),
    tool(
        "notes",
        "Read a 1-based page of notes, lyrics, MIDI pitches, vibrato and timing in blicks. "
        "Pitch and onset are group-local. Add pitchOffset and timeOffset for global positions.",
        {**GROUP, "start": {**INDEX, "default": 1}, "limit": {**INDEX, "maximum": 100, "default": 32}},
        ("track", "group"),
    ),
    tool(
        "computed_pitch",
        "Read SynthV's computed fractional MIDI pitch, including fine variation. "
        "Use group-local start and interval in blicks. Empty values with ready=false mean no data yet. "
        "Missing frames are null. Some editor versions return 0 in rests. Raw values are preserved.",
        {
            **GROUP,
            **GUARD,
            "start": ONSET,
            "interval": {**DURATION, "default": 7350000},
            "frames": {**INDEX, "maximum": 1024, "default": 96},
        },
        GROUP,
    ),
    tool(
        "edit_note",
        "Change any combination of pitch, lyrics, vibrato, onset and duration. "
        "Use expected_* fields to reject stale edits. Check neighboring notes for overlap.",
        {
            **NOTE,
            **GUARD,
            **NEW_NOTE,
            "expected_pitch": PITCH,
            "expected_lyrics": TEXT,
            "expected_onset": ONSET,
            "expected_duration": DURATION,
        },
        NOTE,
        read=False,
    ),
    tool(
        "get_point",
        "Read automation at a note-relative position, including whether a point exists.",
        {**GROUP, **LOCATION},
        ("track", "group", "note", "param"),
    ),
    tool(
        "set_point",
        "Set one automation point or remove it with remove=true. Loudness -48 to +12 dB, "
        "pitchDelta -1200 to +1200 cents, other parameters -1 to +1.",
        {**GROUP, **GUARD, **POINT},
        (*NOTE, "param"),
        read=False,
    ),
    tool(
        "stop",
        "Stop the editor's Lua bridge without saving or closing the project. "
        "Use connect_editor to reconnect. Use transport(action=stop) to stop playback.",
        {"project": PROJECT},
        ("project",),
        read=False,
    ),
    tool(
        "create_track",
        "Create a vocal track. Specify both source_track and source_group "
        "to request voice inheritance from an existing vocal group. Verify the singer in the editor.",
        {
            "project": PROJECT,
            "name": {**TEXT, "minLength": 1},
            "gain_db": {"type": "number", "minimum": -24, "maximum": 6},
            "pan": {"type": "number", "minimum": -1, "maximum": 1},
            "source_track": INDEX,
            "source_group": INDEX,
        },
        ("project", "name"),
        read=False,
    ),
    tool(
        "add_notes",
        "Insert 1 to 128 vocal notes in ascending onset order without overlaps. "
        "Use group-local MIDI pitch and integer blicks. Refresh indices after insertion.",
        {**GROUP, **GUARD, "notes": batch(record(NEW_NOTE, ("onset", "duration", "pitch", "lyrics")))},
        (*GROUP, "notes"),
        read=False,
    ),
    tool(
        "delete_notes",
        "Delete 1 to 128 distinct note indices from one group. Pass expected_total "
        "from notes.total before deletion, then refresh indices.",
        {**GROUP, **GUARD, "indices": {**batch(INDEX), "uniqueItems": True}, "expected_total": INDEX},
        (*GROUP, "indices", "expected_total"),
        read=False,
    ),
    tool(
        "set_lyrics",
        "Fill consecutive notes starting at the 1-based start index. "
        "Supply 1 to 128 strings, one lyric per note. Use '-' for a melisma when appropriate.",
        {**GROUP, **GUARD, "start": INDEX, "lyrics": batch(LYRIC)},
        (*GROUP, "start", "lyrics"),
        read=False,
    ),
    tool(
        "set_points",
        "Apply 1 to 128 automation edits to one group. Each point uses a 1-based "
        "note, param, optional offset in blicks and either value or remove=true. Loudness -48 to "
        "+12 dB, pitchDelta -1200 to +1200 cents, other parameters -1 to +1.",
        {**GROUP, **GUARD, "points": batch(record(POINT, ("note", "param")))},
        (*GROUP, "points"),
        read=False,
    ),
]


LUA = lua_tools()
LUA_NAMES = {t.name for t in LUA}
STUDIO = studio_tools(tool, PROJECT)
STUDIO_NAMES = {t.name for t in STUDIO}
TOOLS += LUA + STUDIO
add_pid(TOOLS)
TOOLS += project_tools() + audio_tools() + project_ops_tools() + audio_ops_tools()


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return TOOLS


def prepare_point(point):
    point.setdefault("offset", 0)
    remove = point.pop("remove", False)
    if bool(remove) == ("value" in point):
        raise ValueError("Supply exactly one of value or remove=true")
    if remove:
        point["remove"] = 1
    else:
        low, high = RANGES[point["param"]]
        if not low <= point["value"] <= high:
            raise ValueError(f"{point['param']} must be between {low} and {high}")


def flatten(fields, key):
    """Encode one compact indexed request for a single Lua callback and undo record."""
    items = fields.pop(key)
    fields["count"] = len(items)
    previous_end = 0
    locations = set()
    for i, item in enumerate(items, start=1):
        if key == "lyrics":
            row = {"lyrics": item}
        elif key == "indices":
            if item > fields["expected_total"]:
                raise ValueError(f"Note {item} exceeds expected_total")
            row = {"note": item}
        elif key == "notes":
            if item["onset"] < previous_end:
                raise ValueError(f"Note {i} is out of order or overlaps the previous note")
            previous_end = item["onset"] + item["duration"]
            if previous_end > MAX_BLICK:
                raise ValueError(f"Note {i} ends beyond the supported time range")
            row = item
        else:
            row = dict(item)
            prepare_point(row)
            location = (row["note"], row["param"], row["offset"])
            if location in locations:
                raise ValueError(f"Duplicate automation point at item {i}")
            locations.add(location)
        fields.update({f"{field}_{i}": value for field, value in row.items()})


BATCH_KEYS = {"set_lyrics": "lyrics", "delete_notes": "indices", "add_notes": "notes", "set_points": "points"}


def prepare(name, args):
    """Per-operation invariants beyond the public JSON input schemas."""
    fields = dict(args)
    if name not in {t.name for t in TOOLS}:
        raise ValueError("Unknown operation")
    if name == "notes":
        fields.setdefault("start", 1)
        fields.setdefault("limit", 32)
    elif name == "create_track":
        if not fields["name"].strip():
            raise ValueError("Track name is blank")
        if ("source_track" in fields) != ("source_group" in fields):
            raise ValueError("Supply both source_track and source_group or neither")
    elif name == "edit_note":
        if not NEW_NOTE.keys() & fields.keys():
            raise ValueError("Supply pitch, lyrics, vibrato, onset or duration")
        if fields.get("onset", 0) + fields.get("duration", 1) > MAX_BLICK:
            raise ValueError("Note ends beyond the supported time range")
    elif name == "get_point":
        fields.setdefault("offset", 0)
    elif name == "set_point":
        prepare_point(fields)
    elif name in BATCH_KEYS:
        flatten(fields, BATCH_KEYS[name])
    for value in fields.values():
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Values must be finite")
        if isinstance(value, str) and any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Control characters are not permitted")
    return fields


_inflight = set()


async def dispatch(name, arguments):
    if name == "check_audio":
        return await asyncio.to_thread(check_audio, arguments["path"])
    if name in AUDIO_SPECS:
        return await asyncio.to_thread(run_audio_op, name, arguments)
    if name in PROJECT_OPS:
        return await asyncio.to_thread(run_project_op, name, arguments)
    if name in FILE_TOOLS:
        return await asyncio.to_thread(run_file_tool, name, arguments)
    args = dict(arguments)
    pid = args.pop("pid", None)
    prepared = prepare_lua(name, args) if name in LUA_NAMES else prepare(name, args)
    if pid is not None:
        prepared["pid"] = pid
    return await run_live(name, prepared, RUNTIME or runtime())


async def safe_dispatch(name, arguments):
    try:
        result = await dispatch(name, arguments)
        if not result.get("ok"):
            result.setdefault("code", "VALIDATION")
            result.setdefault("may_have_applied", False)
        return result
    except BridgeError as exc:
        return exc.reply
    except Exception as exc:
        # A UI worker can have clicked Export/Save before a timeout. Never replay.
        op = CURRENT.get()
        uncertain = bool(op and op.started)
        code = (
            "TIMEOUT"
            if isinstance(exc, TimeoutError)
            else ("VALIDATION" if isinstance(exc, ValueError) else "OPERATION_FAILED")
        )
        return {
            "ok": False,
            "code": code,
            "error": str(exc) or type(exc).__name__,
            "may_have_applied": uncertain,
        }


@app.call_tool(validate_input=True)
async def call_tool(name, arguments) -> types.CallToolResult:
    # Keep OS locks while an already-started UI thread finishes. A cancelled
    # waiter may not start a new edit when it eventually acquires a busy lock.
    op = Operation()
    token = CURRENT.set(op)
    timeout = (
        arguments.get("timeout_seconds", 90) + 25
        if name == "render_audio"
        else 80
        if name in STUDIO_NAMES
        else 120
        if name in FILE_TOOLS or name in PROJECT_OPS or name in AUDIO_SPECS or name == "check_audio"
        else 15
    )
    try:
        task = asyncio.create_task(safe_dispatch(name, arguments))
        _inflight.add(task)
        task.add_done_callback(_inflight.discard)
        reply = await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
    except asyncio.CancelledError:
        op.cancelled = True
        raise
    except TimeoutError:
        op.cancelled = True
        reply = dict(
            ok=False,
            code="DEADLINE",
            error="Tool deadline exceeded. Check state before retrying.",
            may_have_applied=op.started,
        )
    finally:
        CURRENT.reset(token)
    return types.CallToolResult(
        isError=not reply["ok"],
        structuredContent=reply,
        content=[types.TextContent(type="text", text=json.dumps(reply, ensure_ascii=False))],
    )


async def main():
    async with stdio_server() as (reader, writer):
        await app.run(reader, writer, app.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
