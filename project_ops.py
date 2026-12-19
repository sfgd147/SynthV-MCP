"""Hash-guarded, all-or-nothing edits of saved SVP copies.

Indexes address the original file. No transaction touches editor memory.
"""

from __future__ import annotations

import math
import uuid
from collections import Counter

from jsonschema import Draft202012Validator
from mcp import types

import svp_files as sv
from lua_tools import BLICK, INDEX, RANGES, record

MAX_TIME = BLICK["maximum"]
SOURCE = {"type": "string", "minLength": 1}
SHA = {"type": "string", "pattern": "^[a-fA-F0-9]{64}$"}
TEXT = {"type": "string", "maxLength": 64, "pattern": r"^[^\x00-\x1f\x7f]*$"}
TARGET = {"track": INDEX, "group": INDEX, "uuid": {"type": "string", "minLength": 1, "maxLength": 128}}
FIELDS = {
    "pitch": {"type": "integer", "minimum": 0, "maximum": 127},
    "onset": BLICK,
    "duration": {**BLICK, "minimum": 1},
    "lyrics": {**TEXT, "minLength": 1},
    "phonemes": {**TEXT, "maxLength": 256},
    "vibrato": {"type": "number", "minimum": 0, "maximum": 2},
}
WRITE = {"source": SOURCE, "path": SOURCE, "sha256": SHA}
PARAM = {"type": "string", "enum": list(RANGES)}


def batch(item, maximum):
    return {"type": "array", "items": item, "minItems": 1, "maxItems": maximum}


GROUP_EDIT = record(
    {
        **TARGET,
        "patches": batch(record({"note": INDEX, **FIELDS}, ["note"]), 2048),
        "remove": {**batch(INDEX, 2048), "uniqueItems": True},
        "add": batch(record(FIELDS, ["onset", "duration", "pitch", "lyrics"]), 2048),
        "points": batch(
            record(
                {"param": PARAM, "position": BLICK, "value": {"type": "number"}, "remove": {"const": True}},
                ["param", "position"],
            ),
            8192,
        ),
    },
    TARGET,
)

SPECS = {
    "inspect_group": (
        "Read one saved vocal group. 1-based rows include original note indices, UUIDs and timing. "
        "Optionally page through one raw parameter curve by point index. No editor needed.",
        {
            "path": SOURCE,
            **TARGET,
            "start": INDEX,
            "limit": {**INDEX, "maximum": 256},
            "param": PARAM,
            "point_start": INDEX,
        },
        ["path", "track", "group"],
        True,
    ),
    "edit_project_copy": (
        "Validate mixed edits in memory, then publish one new .svp. Supply source sha256, fresh path and "
        "group UUIDs. Patches/removals use original 1-based indices. Additions and points use group-local "
        "blicks. Curves stay at their explicit positions. Use dry_run before committing. Never edits the live project.",
        {**WRITE, "edits": batch(GROUP_EDIT, 32), "dry_run": {"type": "boolean", "default": False}},
        [*WRITE, "edits"],
        False,
    ),
    "compare_projects": (
        "Compare two saved projects by track/group index and note identity. Includes timing, lyrics, pitches, "
        "voice, mixer and curve changes, with bounded examples. No writes.",
        {"a": SOURCE, "b": SOURCE, "limit": {**INDEX, "maximum": 100}},
        ["a", "b"],
        True,
    ),
    "create_preview": (
        "Make a short, isolated, single-vocal .svp for preview rendering. Supply group-local [start, end) "
        "in blicks, source sha256, group UUID and a new path. Notes must be whole. Omits backing and all other "
        "groups. Use open_project then render_audio on the copy. No native range bounce is implied.",
        {**WRITE, **TARGET, "start": BLICK, "end": BLICK, "pre_roll": BLICK, "tail": BLICK},
        [*WRITE, *TARGET, "start", "end"],
        False,
    ),
}
VALIDATORS = {
    name: Draft202012Validator(record(props, required)) for name, (_, props, required, _) in SPECS.items()
}


def project_ops_tools():
    return [
        types.Tool(
            name=name,
            description=desc,
            inputSchema=record(props, required),
            annotations=types.ToolAnnotations(readOnlyHint=read, destructiveHint=False, openWorldHint=False),
        )
        for name, (desc, props, required, read) in SPECS.items()
    ]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def locate(p, selection):
    track = sv._select_track(p, selection["track"])
    n = selection["group"]
    require(1 <= n <= 1 + len(track["groups"]), "Group index out of range")
    ref = track["mainRef"] if n == 1 else track["groups"][n - 2]
    require(not ref.get("isInstrumental"), "Expected a vocal group, found backing audio")
    uid = ref["groupID"]
    require(selection.get("uuid", uid) == uid, "Group UUID changed. Read inspect_project again.")
    matches = [track["mainGroup"]] if n == 1 else [g for g in p["library"] if g["uuid"] == uid]
    require(len(matches) == 1 and matches[0]["uuid"] == uid, "Missing or ambiguous vocal group")
    return track, ref, matches[0]


def curve_pairs(group, key):
    raw = group["parameters"][key]["points"]
    require(isinstance(raw, list) and len(raw) % 2 == 0, f"Malformed {key} curve")
    pairs = []
    for i in range(0, len(raw), 2):
        pos, val = raw[i : i + 2]
        require(
            type(pos) is int
            and -MAX_TIME <= pos <= MAX_TIME
            and type(val) in (int, float)
            and math.isfinite(val),
            f"Invalid {key} point",
        )
        require(not pairs or pairs[-1][0] < pos, f"Unsorted or duplicate {key} position")
        pairs.append((pos, val))
    return pairs


def flatten_pairs(pairs):
    return [x for pair in pairs for x in pair]


def note_view(note):
    return dict(
        uuid=note.get("uuid"),
        onset=note["onset"],
        duration=note["duration"],
        pitch=note["pitch"],
        lyrics=note["lyrics"],
        phonemes=note.get("phonemes", ""),
        vibrato=note.get("attributes", {}).get("dF0VbrMod", 1.0),
    )


def inspect_group(a):
    path = sv._path(a["path"], ".svp")
    p, digest = sv._load(path)
    _, ref, group = locate(p, a)
    notes = group["notes"]
    first, limit = a.get("start", 1) - 1, a.get("limit", 64)
    require(first <= len(notes), "Start exceeds group length")
    rows = [dict(note=i + 1, **note_view(n)) for i, n in enumerate(notes[first : first + limit], first)]
    result = dict(
        ok=True,
        path=str(path),
        sha256=digest,
        uuid=group["uuid"],
        track=a["track"],
        group=a["group"],
        total=len(notes),
        notes=rows,
        offset=ref.get("blickOffset", 0),
        pitch_offset=ref.get("pitchOffset", 0),
        references=sum(r["groupID"] == group["uuid"] for r in sv._refs(p)),
        next_start=first + limit + 1 if first + limit < len(notes) else None,
    )
    if "param" in a:
        key, index = a["param"], a.get("point_start", 1) - 1
        pairs = curve_pairs(group, key)
        require(index <= len(pairs), "Point index exceeds curve length")
        result.update(
            param=key,
            total_points=len(pairs),
            points=[dict(position=x, value=y) for x, y in pairs[index : index + limit]],
            next_point_start=index + limit + 1 if index + limit < len(pairs) else None,
        )
    else:
        require("point_start" not in a, "Specify param to page a curve")
    return result


def apply_fields(note, change):
    require(change.keys() & FIELDS.keys(), "Empty note patch")
    for key in ("onset", "duration", "pitch", "lyrics", "phonemes"):
        if key in change:
            value = change[key]
            if key in ("lyrics", "phonemes"):
                require(not any(ord(c) < 32 or ord(c) == 127 for c in value), "Control character in text")
                if key == "lyrics":
                    require(value.strip(), "Blank lyric")
            note[key] = value
    if "vibrato" in change:
        v = change["vibrato"]
        require(math.isfinite(v), "Invalid vibrato")
        note.setdefault("attributes", {})["dF0VbrMod"] = v


def new_note(data):
    take = dict(id=0, seedDuration=0, seedPitch=0, seedTimbre=0, liked=False)
    note = dict(
        uuid=uuid.uuid4().hex[:16],
        musicalType="singing",
        phonemes="",
        accent="",
        detune=0,
        attributes=dict(muted=False, evenSyllableDuration=True),
        takes=dict(activeTakeId=0, takes=[take]),
    )
    apply_fields(note, data)
    return note


def validate_notes(notes, ref):
    previous = 0
    ids = set()
    left, right = ref.get("blickAbsoluteBegin", 0), ref.get("blickAbsoluteEnd", -1)
    offset = ref.get("blickOffset", 0)
    for i, n in enumerate(notes, 1):
        start, length, pitch = n["onset"], n["duration"], n["pitch"]
        require(
            type(start) is int
            and type(length) is int
            and length > 0
            and type(pitch) is int
            and 0 <= pitch <= 127,
            f"Invalid note {i}",
        )
        end = start + length
        require(previous <= start and end <= MAX_TIME, f"Overlap or invalid time at note {i}")
        require(
            left <= start + offset and end + offset <= MAX_TIME and (right < 0 or end + offset <= right),
            f"Note {i} lies outside the active group range",
        )
        if n.get("uuid"):
            require(n["uuid"] not in ids, f"Duplicate note UUID at note {i}")
            ids.add(n["uuid"])
        previous = end


def edit_group(group, ref, change):
    notes = group["notes"]
    original = len(notes)
    removed = set(change.get("remove", []))
    require(all(1 <= i <= original for i in removed), "Removal index outside original group")
    updated = set()
    timing_change = bool(removed or change.get("add"))
    for patch in change.get("patches", []):
        index = patch["note"]
        require(1 <= index <= original, "Patch index outside original group")
        require(index not in removed and index not in updated, "Repeated or deleted note patch")
        timing_change |= bool({"onset", "duration"} & patch.keys())
        apply_fields(notes[index - 1], patch)
        updated.add(index)
    if timing_change:
        require(not group.get("pitchControls"), "Timing edits with linked pitch controls require the editor")
    notes = [n for i, n in enumerate(notes, 1) if i not in removed]
    notes.extend(new_note(item) for item in change.get("add", []))
    notes.sort(key=lambda n: n["onset"])
    validate_notes(notes, ref)
    group["notes"] = notes
    changes, curves = set(), {}
    for point in change.get("points", []):
        key, pos = point["param"], point["position"]
        require((key, pos) not in changes, "Duplicate automation position")
        changes.add((key, pos))
        if key not in curves:
            curves[key] = dict(curve_pairs(group, key))
        require(
            ("value" in point) != point.get("remove", False), "Supply exactly one of value or remove=true"
        )
        if point.get("remove"):
            require(pos in curves[key], f"No {key} control point to remove at {pos}")
            del curves[key][pos]
        else:
            low, high = RANGES[key]
            require(low <= point["value"] <= high, f"Invalid {key} value")
            curves[key][pos] = point["value"]
    for key, points in curves.items():
        group["parameters"][key]["points"] = flatten_pairs(sorted(points.items()))
    require(removed or updated or change.get("add") or changes, "Empty group edit")
    return dict(
        uuid=group["uuid"],
        before=original,
        after=len(notes),
        patched=len(updated),
        removed=len(removed),
        added=len(change.get("add", [])),
        points=len(changes),
    )


def copied_source(a):
    source, dest = sv._path(a["source"], ".svp"), sv._path(a["path"], ".svp", create=True)
    p, digest = sv._load(source)
    require(a["sha256"].lower() == digest, "Source SHA-256 changed. Inspect the latest saved revision.")
    require(200 <= p["version"] <= 204, "Writing this project version is unsupported. Use a Studio 2 copy.")
    p["uuid"] = sv._uid()
    return p, source, dest, digest


def publish(p, source, dest, digest, dry_run=False):
    sv._render(p, {}, dest)
    sv._fresh_render(p["renderConfig"])
    require(sv._load(source)[1] == digest, "Source changed during validation. No copy published.")
    if dry_run:
        sv._summary(p, dest, digest)
        return dict(ok=True, published=False, source_sha256=digest, path=str(dest))
    return dict(ok=True, published=True, source_sha256=digest, **sv._publish(dest, p))


def edit_copy(a):
    p, source, dest, digest = copied_source(a)
    counts = Counter(r["groupID"] for r in sv._refs(p))
    seen, report = set(), []
    for change in a["edits"]:
        _, ref, group = locate(p, change)
        uid = group["uuid"]
        require(counts[uid] == 1, "Cannot edit a shared group in place. Unlink it in Studio first.")
        require(uid not in seen, "Group appears in more than one edit")
        seen.add(uid)
        report.append(edit_group(group, ref, change))
    sv._rebase(p, source, dest)
    result = publish(p, source, dest, digest, a.get("dry_run", False))
    return dict(result, edits=report)


def _clip_curve(pairs, left, right):
    """Retain original in-range knots. Approximate any cut through a cubic segment."""
    if not pairs:
        return [], False
    result = [(x - left, y) for x, y in pairs if left <= x <= right]
    approximate = False
    for boundary in (left, right):
        if any(x == boundary for x, _ in pairs):
            continue
        if boundary < pairs[0][0]:
            value = pairs[0][1]
        elif boundary > pairs[-1][0]:
            value = pairs[-1][1]
        else:
            i = next(i for i, (x, _) in enumerate(pairs) if x > boundary)
            x, a = pairs[i - 1]
            y, b = pairs[i]
            value = a + (b - a) * (boundary - x) / (y - x)
            approximate = True
        result.append((boundary - left, value))
    return sorted(result), approximate


def preview_time(timeline, origin, length):
    require(len(timeline["meter"]) == 1, "Preview does not support changes of meter")
    require(timeline.get("startTimeSeconds", 0) == 0, "Nonzero time origin requires the editor")
    marks = timeline["tempo"]
    require(marks and marks[0]["position"] == 0, "Missing tempo at zero")
    first = marks[0]
    remaining = []
    last = -1
    for mark in marks:
        pos = mark["position"]
        require(type(pos) is int and pos > last and 0 < mark["bpm"] <= 1000, "Invalid tempo map")
        last = pos
        if pos <= origin:
            first = mark
        elif pos and pos < origin + length:
            remaining.append(dict(position=pos - origin, bpm=mark["bpm"]))
    timeline["tempo"] = [dict(position=0, bpm=first["bpm"]), *remaining]


def create_preview(a):
    p, source, dest, digest = copied_source(a)
    track, ref, group = locate(p, a)
    q = sv.QUARTER
    start, end = a["start"], a["end"]
    lead, tail = a.get("pre_roll", q // 2), a.get("tail", q)
    require(
        0 < end - start <= 512 * q and max(lead, tail) <= 16 * q,
        "Preview must span 1 blick to 512 beats, with at most 16 beats of padding",
    )
    require(
        not group.get("pitchControls") and not group.get("vocalModes"),
        "Group pitch controls or vocal mode automation require the editor",
    )
    require(not track["mainRef"].get("isInstrumental"), "Expected a vocal track")
    offset = ref.get("blickOffset", 0)
    require(
        start + offset >= ref.get("blickAbsoluteBegin", 0)
        and (ref.get("blickAbsoluteEnd", -1) < 0 or end + offset <= ref["blickAbsoluteEnd"]),
        "Preview is outside the active reference",
    )
    origin = start - lead
    length = end - start + lead + tail
    selected = []
    for note in group["notes"]:
        x, y = note["onset"], note["onset"] + note["duration"]
        if x < end and y > start:
            require(x >= start and y <= end, "Boundary crosses a note. Expand to whole notes.")
            selected.append(dict(note, onset=x - origin))
    require(selected, "Preview contains no notes")
    require(selected[0].get("lyrics") not in ("-", "+"), "Include the initial syllable of the phrase")
    group["notes"] = selected
    approx = []
    for key, param in group["parameters"].items():
        pairs, cut = _clip_curve(curve_pairs(group, key), origin, end + tail)
        if cut:
            approx.append(key)
        param["points"] = flatten_pairs(pairs)
    preview_time(p["time"], offset + origin, length)

    # Keep the track's singer and inherited settings. A fresh empty main group
    # ensures that no notes from another take can leak into the vocal excerpt.
    main = track["mainRef"]
    if a["group"] == 1:
        require(not main.get("pitchOffset") and not main.get("blickOffset"), "Unsupported main group offset")
        ref = sv._ref(group, sv._database(None))
    track["mainGroup"] = sv._group("main")
    main.update(
        groupID=track["mainGroup"]["uuid"],
        blickOffset=0,
        blickAbsoluteBegin=0,
        blickAbsoluteEnd=-1,
        mute=False,
    )
    ref.update(blickOffset=0, blickAbsoluteBegin=0, blickAbsoluteEnd=length, mute=False)
    validate_notes(selected, ref)
    track.update(groups=[ref], dispOrder=0, renderEnabled=False)
    track["mixer"].update(mute=False, solo=False)
    p.update(tracks=[track], library=[group], loopBegin=0, loopEnd=0, loopEnabled=False)
    p["renderConfig"].update(exportMixDown=True, exportPitch=False, aspirationFormat="noAspiration")
    result = publish(p, source, dest, digest)
    result["preview"] = dict(
        source_track=a["track"],
        source_group=a["group"],
        source_global_start=offset + start,
        source_global_end=offset + end,
        pre_roll=lead,
        tail=tail,
        notes=len(selected),
        approximated_curve_edges=approx,
        isolated_vocal=True,
    )
    result["warnings"].append(
        "Isolated vocal preview. Phrase context and curve edges can differ from a full render."
    )
    return result


def _note_map(notes, use_ids):
    return {(n["uuid"] if use_ids else i): (i, n) for i, n in enumerate(notes, 1)}


def _unique_ids(notes):
    ids = {n.get("uuid") for n in notes}
    return None not in ids and "" not in ids and len(ids) == len(notes)


def compare_projects(a):
    left, left_id = sv._load(sv._path(a["a"], ".svp"))
    right, right_id = sv._load(sv._path(a["b"], ".svp"))
    examples, counts = [], Counter()
    limit = a.get("limit", 16)

    def change(kind, detail, **address):
        counts[kind] += 1
        if len(examples) < limit:
            examples.append(dict(kind=kind, **address, **detail))

    def compare_notes(x, y, where):
        identity = (
            _unique_ids(x)
            and _unique_ids(y)
            and bool({n["uuid"] for n in x}.intersection(n["uuid"] for n in y))
        )
        ax, by = _note_map(x, identity), _note_map(y, identity)
        for key in dict.fromkeys([*ax, *by]):
            before, after = ax.get(key), by.get(key)
            if before is None:
                change("note_added", dict(note_b=after[0], after=note_view(after[1])), **where)
            elif after is None:
                change("note_removed", dict(note_a=before[0], before=note_view(before[1])), **where)
            elif before[1] != after[1]:
                lhs, rhs = note_view(before[1]), note_view(after[1])
                values = {k: [lhs[k], rhs[k]] for k in lhs if k != "uuid" and lhs[k] != rhs[k]}
                hidden = sorted(
                    k
                    for k in set(before[1]) | set(after[1])
                    if k not in lhs and before[1].get(k) != after[1].get(k)
                )
                if values or hidden:
                    change(
                        "note_changed",
                        dict(
                            note_a=before[0],
                            note_b=after[0],
                            fields=values,
                            other_fields=hidden,
                            match="uuid" if identity else "index",
                        ),
                        **where,
                    )

    def structure(p):
        lib = {g["uuid"]: g for g in p["library"]}
        for i, t in enumerate(p["tracks"], 1):
            yield (i, 0), (dict(name=t["name"], mixer=t["mixer"], render=t.get("renderEnabled")), None)
            for j, ref in enumerate([t["mainRef"], *t["groups"]], 1):
                g = t["mainGroup"] if j == 1 else lib.get(ref["groupID"])
                yield (
                    (i, j),
                    (
                        {
                            k: ref.get(k)
                            for k in (
                                "database",
                                "voice",
                                "voicePresetName",
                                "pitchOffset",
                                "blickOffset",
                                "blickAbsoluteBegin",
                                "blickAbsoluteEnd",
                                "audio",
                                "mute",
                                "dictionary",
                                "isInstrumental",
                                "takes",
                            )
                        },
                        g,
                    ),
                )

    if left["time"] != right["time"]:
        change("timeline", {})
    if left.get("projectMixer") != right.get("projectMixer"):
        change("project_mixer", {})
    la, rb = dict(structure(left)), dict(structure(right))
    for key in sorted(la.keys() | rb.keys()):
        where = dict(track=key[0], group=key[1]) if key[1] else dict(track=key[0])
        kind = "group" if key[1] else "track"
        if key not in la or key not in rb:
            change(kind + ("_added" if key not in la else "_removed"), {}, **where)
            continue
        (x, g), (y, h) = la[key], rb[key]
        if x != y:
            change(kind + "_settings", dict(fields=sorted(k for k in x if x[k] != y[k])), **where)
        if g is None or h is None:
            if g != h:
                change("group_content", {}, **where)
            continue
        for field in ("name", "pitchControls", "vocalModes", "musicalScale"):
            if g.get(field) != h.get(field):
                change("group_metadata", dict(field=field), **where)
        for field in sorted(g["parameters"].keys() | h["parameters"].keys()):
            if g["parameters"].get(field) != h["parameters"].get(field):
                change("curve", dict(param=field), **where)
        compare_notes(g["notes"], h["notes"], where)
    return dict(
        ok=True,
        sha256_a=left_id,
        sha256_b=right_id,
        byte_identical=left_id == right_id,
        counts=dict(counts),
        examples=examples,
        truncated=sum(counts.values()) > len(examples),
        scope="Track/group positions and musical fields. Export paths, internal IDs and timestamps excluded.",
    )


def run_project_op(name, args):
    VALIDATORS[name].validate(args)
    return {
        "inspect_group": inspect_group,
        "edit_project_copy": edit_copy,
        "compare_projects": compare_projects,
        "create_preview": create_preview,
    }[name](args)
