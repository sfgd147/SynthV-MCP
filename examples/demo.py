"""Create two local vocal takes and a short preview through MCP. Offline by default."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import connect, error_message, request

Q = 705600000


async def demo(args):
    folder = args.directory.resolve()
    folder.mkdir(parents=True, exist_ok=False)
    blank, first, second, preview = (
        folder / f"{name}.svp" for name in ("Demo_blank", "Demo_A", "Demo_B", "Demo_clip")
    )
    async with connect() as (session, info):

        async def call(tool, **fields):
            result = await request(session, tool, fields, desktop_launch=args.live)
            if not result.get("ok"):
                raise RuntimeError(json.dumps({"tool": tool, **result}, ensure_ascii=False))
            return result

        voice = {}
        if args.singer:
            voice.update(singer=args.singer, version=args.version, language="japanese")
        initial = await call("create_project", path=str(blank), name="Vocal", bpm=112, bars=3, **voice)
        group = dict(track=1, group=2, uuid=initial["tracks"][0]["groups"][1]["uuid"])
        notes = [
            dict(onset=x * Q, duration=Q, pitch=p, lyrics=lyric, vibrato=0.46)
            for x, (p, lyric) in enumerate(zip([60, 64, 67, 69, 67, 64], "あおいそらへ", strict=True), 1)
        ]
        first_edit = dict(
            source=str(blank), path=str(first), sha256=initial["sha256"], edits=[dict(group, add=notes)]
        )
        await call("edit_project_copy", **first_edit, dry_run=True)
        a = await call("edit_project_copy", **first_edit)
        # Delay the last syllable by half a beat and soften the release.
        b = await call(
            "edit_project_copy",
            source=str(first),
            path=str(second),
            sha256=a["sha256"],
            edits=[
                dict(
                    group,
                    patches=[dict(note=6, onset=6 * Q + Q // 2, pitch=62, vibrato=0.28)],
                    points=[
                        dict(param="loudness", position=6 * Q, value=0),
                        dict(param="loudness", position=7 * Q, value=-2),
                    ],
                )
            ],
        )
        diff = await call("compare_projects", a=str(first), b=str(second))
        clip = await call(
            "create_preview",
            source=str(second),
            sha256=b["sha256"],
            path=str(preview),
            start=4 * Q,
            end=8 * Q,
            **group,
        )
        report = dict(
            ok=True,
            server=info.serverInfo.version,
            folder=str(folder),
            changes=diff["counts"],
            isolated_notes=clip["preview"]["notes"],
            live=args.live,
        )
        if args.live:
            state = await call("open_project", path=str(preview), new_instance=True)
            if Path(state["filename"]).resolve() != preview:
                raise RuntimeError("Unexpected project. Nothing rendered.")
            token = state["project"]
            live = await call("notes", project=token, track=1, group=2)
            if live["uuid"] != group["uuid"] or live["total"] != clip["preview"]["notes"]:
                raise RuntimeError("Live group mismatch. Nothing rendered.")
            await call("render_audio", project=token, timeout_seconds=90)
            status = await call("render_status", path=str(preview))
            if not status["complete"] or any(row["silent"] for row in status["files"]):
                raise RuntimeError("Check the editor and voice activation. Output is incomplete or silent.")
            pitch = await call("computed_pitch", project=token, frames=216, interval=Q // 48, **group)
            report.update(
                pid=state["pid"],
                audio=status["files"][0]["path"],
                duration_seconds=status["files"][0]["duration_seconds"],
                pitch_ready=pitch["ready"],
                nonzero_frames=pitch["nonzero_frames"],
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="A NEW folder. Existing folders are never reused.")
    parser.add_argument("--singer", help="Exact installed voice name")
    parser.add_argument("--version", help="Installed numeric voice revision")
    parser.add_argument("--live", action="store_true", help="Launch a separate editor and export the clip")
    args = parser.parse_args()
    if bool(args.singer) != bool(args.version) or (args.live and not args.singer):
        parser.error("Supply --singer and --version together. Both are required for --live.")
    try:
        asyncio.run(demo(args))
    except Exception as exc:
        raise SystemExit(error_message(exc)) from None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
