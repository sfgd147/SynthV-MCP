"""Live operations. Import the Windows adapter only when an editor is requested."""

import asyncio
import os
from contextlib import AsyncExitStack
from pathlib import Path

from bridge import BridgeError, checkpoint, exchange, mailbox_lock, target_pid
from svp_files import _path


def studio_tools(tool, token):
    version = {"type": "string", "pattern": "^[0-9]{1,6}$"}
    index = {"type": "integer", "minimum": 1}
    return [
        tool(
            "active_voice",
            "Open the Voice panel and read the current vocal group's active version, "
            "or switch via the installed version dropdown. Write requires the complete active_group "
            "from status and expected_version. The selected group may override the track version. "
            "For other tracks or singers use switch_voice and open_project.",
            {
                "project": token,
                "track": index,
                "group": index,
                "uuid": {"type": "string", "minLength": 1},
                "expected_version": version,
                "version": version,
            },
            ["project"],
            read=False,
        ),
        tool(
            "studio_status",
            "List SynthV instances including minimized windows. Pass pid for one. Multiple instances require explicit targeting.",
            {},
        ),
        tool(
            "connect_editor",
            "Show the version 4 MCP panel and connect the open saved project. Returns live status.",
            {},
            read=False,
        ),
        tool(
            "open_project",
            "Open an existing local .svp in SynthV and connect. Refuses to replace unsaved work. "
            "Choose pid for an existing window. Verify filename and use the new token.",
            {
                "path": {"type": "string"},
                "new_instance": {
                    "type": "boolean",
                    "default": False,
                    "description": "Launch a separate process. Cannot combine with pid. Never reuses a different PID.",
                },
            },
            ["path"],
            read=False,
        ),
        tool(
            "save_project",
            "Save the connected project in SynthV. Backs up the previous .svp first. "
            "Optionally guard against disk changes with sha256 from inspect_project.",
            {"project": token, "sha256": {"type": "string", "pattern": "^[a-fA-F0-9]{64}$"}},
            ["project"],
            read=False,
        ),
        tool(
            "render_audio",
            "Export the saved project's mixdown / checked stems through SynthV's Render panel. "
            "Requires a fresh output name and a saved project. Never confirms overwrites. Waits for WAV files and checks audio.",
            {
                "project": token,
                "timeout_seconds": {"type": "integer", "minimum": 5, "maximum": 600, "default": 90},
            },
            ["project"],
            read=False,
        ),
    ]


PID = {
    "type": "integer",
    "minimum": 1,
    "maximum": 4294967295,
    "description": "Exact process from studio_status. Required with multiple windows unless using a token.",
}


def add_pid(tools):
    for entry in tools:
        entry.inputSchema["properties"]["pid"] = PID


def candidates(state):
    """Make nonempty vocal groups easy to find without guessing a group number."""
    counts = {}
    groups = []
    for track in state.get("tracks", []):
        for ref in track.get("groups", []):
            if not ref.get("instrumental") and ref.get("uuid"):
                uid = ref["uuid"]
                counts[uid] = counts.get(uid, 0) + 1
                if ref.get("notes"):
                    groups.append(
                        dict(track=track["track"], group=ref["group"], uuid=uid, notes=ref["notes"])
                    )
    for ref in groups:
        ref["references"] = counts[ref["uuid"]]
    state["nonempty_vocal_groups"] = groups
    return state


async def run_live(name: str, args: dict, runtime: Path):
    pid = target_pid(args)
    if os.name != "nt":
        raise BridgeError("WINDOWS_REQUIRED", "Live tools require Windows. Saved-file tools work offline.")
    try:
        import studio_win as win
    except ImportError as exc:
        raise BridgeError("SETUP_REQUIRED", "Windows bindings unavailable. Run bootstrap.py doctor.") from exc

    async def work(fn, *params):
        checkpoint()
        return await asyncio.to_thread(win.worker, pid, fn, *params)

    if name == "studio_status":
        return await work(win.describe)
    ui = name in {"connect_editor", "open_project", "active_voice", "save_project", "render_audio"}
    async with AsyncExitStack() as stack:
        if ui:
            await stack.enter_async_context(mailbox_lock(runtime, "studio-ui"))
        opening = name in ("connect_editor", "open_project")
        target = _path(args["path"], ".svp") if name == "open_project" else None
        new = args.get("new_instance", False)
        if new and pid is not None:
            raise BridgeError("INVALID_TARGET", "Choose either pid or new_instance.")
        # Order locks consistently. Select an existing process before waiting,
        # then revalidate that exact PID inside the Windows worker.
        if not new and pid is None:
            pid = await work(win.select_pid, name == "open_project")
        if pid is not None:
            await stack.enter_async_context(mailbox_lock(runtime, f"editor-{pid}"))
        if opening:
            # An unrelated editor can appear between enumeration and activation.
            # The initial absence of a window must not turn into permission to replace it.
            route = await work(win.open_and_connect, target, runtime, new or pid is None)
        else:
            route = await work(win.resolve_route, runtime)
        if pid is None:
            pid = route.pid
            await stack.enter_async_context(mailbox_lock(runtime, f"editor-{pid}"))
        elif route.pid != pid:
            raise BridgeError("WRONG_INSTANCE", "Window identity changed. Check studio_status.")

        def invalidate():
            path = runtime / f"instance-{pid}.json"
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        async def send(op, fields):
            try:
                result = await exchange(op, fields, runtime, route)
            except BridgeError as exc:
                if exc.reply["code"] in ("NO_REPLY", "BAD_REPLY"):
                    invalidate()
                raise
            if op == "stop" and result["ok"]:
                invalidate()
            return result

        if not ui:
            result = await send(name, args)
            return candidates(result) if name == "status" else result

        state = await send("status", {})
        if not state["ok"]:
            return state
        candidates(state)
        if opening:
            if target and _path(state["filename"], ".svp") != target:
                raise BridgeError("PATH_MISMATCH", "Different project with the same filename. Verify status.")
            return state
        if args["project"] != state["project"]:
            raise BridgeError("STALE_TOKEN", "Project changed. Call status and verify the filename.")
        path = _path(state["filename"], ".svp")
        if name == "save_project":
            return await work(win.save, path, args, runtime.parent / "backups-v4", state)
        if name == "active_voice":
            result = await work(win.current_voice, path, args, state)
            updated = await send("status", {})
            if not updated["ok"]:
                updated["may_have_applied"] = True
                return updated
            if updated["project"] != args["project"] or updated.get("active_group") != state.get(
                "active_group"
            ):
                raise BridgeError("STALE_TOKEN", "Group changed. Check voice panel.", uncertain=True)
            return result
        if name == "render_audio":
            if state.get("playback", {}).get("status") != "stopped":
                reply = await send("transport", {"action": "stop", "project": args["project"]})
                if not reply["ok"]:
                    return reply
            return await work(win.render, path, args.get("timeout_seconds", 90), state)
        raise ValueError("Unknown Studio operation")
