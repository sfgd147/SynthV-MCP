"""A real MCP stdio client. Example: python client.py status

Pass arguments as a JSON object or '-' for stdin. For one persistent session,
use 'batch' with one {"op":"status"} style JSON object per line. The first error
ends a batch so dependent changes cannot continue after a failed operation.
"""

import asyncio
import json
import sys
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from settings import client_env

PYTHON = Path(sys.executable)

if __name__ == "__main__":
    import importlib.util
    import subprocess

    if importlib.util.find_spec("mcp") is None:
        from bootstrap import PYTHON as local_python

        if local_python.is_file() and local_python != PYTHON:
            raise SystemExit(
                subprocess.call([str(local_python), "-I", "-B", "-X", "utf8", __file__, *sys.argv[1:]])
            )
        raise SystemExit("Install dependencies with python bootstrap.py setup")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def error_message(exc):
    """Surface the actual failure inside the stdio transport's nested task groups."""
    if isinstance(exc, BaseExceptionGroup):
        return " | ".join(dict.fromkeys(error_message(child) for child in exc.exceptions))
    return str(exc) or type(exc).__name__


@asynccontextmanager
async def connect(script=HERE / "server.py"):
    params = StdioServerParameters(
        command=str(PYTHON), args=["-I", "-B", "-X", "utf8", str(script)], env=client_env()
    )
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=630)) as session:
            info = await session.initialize()
            yield session, info


async def request(session, name, args, *, desktop_launch=False):
    start = time.perf_counter()
    if name == "list":
        tools = (await session.list_tools()).tools
        result = {"ok": True, "tools": [t.name for t in tools]}
    else:
        response = await session.call_tool(name, args)
        result = response.structuredContent or {
            "ok": not response.isError,
            "error": "\n".join(item.text for item in response.content if item.type == "text"),
        }
    if (
        desktop_launch
        and name == "open_project"
        and "pid" not in args
        and result.get("code") == "LAUNCH_FROM_CLIENT"
        and result.get("may_have_applied") is False
    ):
        # Only after a verified pre-launch refusal. No retries for uncertain results.
        from bridge import BridgeError

        try:
            import studio_win

            pid = await asyncio.to_thread(
                studio_win.worker,
                None,
                studio_win.launch_for_client,
                args["path"],
                args.get("new_instance", False),
            )
            result = await request(session, "connect_editor", {"pid": pid})
            result["pid"] = pid
            if result.get("ok") and Path(result["filename"]).resolve() != Path(args["path"]).resolve():
                result = dict(
                    ok=False, pid=pid, code="PATH_MISMATCH", error="Verify the open file with status."
                )
        except BridgeError as exc:
            result = exc.reply
        except Exception as exc:
            result = dict(ok=False, code="LAUNCH_FAILED", error=str(exc), may_have_applied=True)
    result["mcp_ms"] = round(1000 * (time.perf_counter() - start), 1)
    return result


async def run(name, raw):
    async with connect() as (session, info):
        while True:
            if name == "batch":
                raw = await asyncio.to_thread(sys.stdin.readline)
                if not raw:
                    return 0
                if not raw.strip():
                    continue
            try:
                args = json.loads(raw.lstrip("\ufeff"))
                if not isinstance(args, dict):
                    raise ValueError("Expected a JSON object")
                op = args.pop("op", None) if name == "batch" else name
                if not isinstance(op, str):
                    raise ValueError("Each batch line must include a string op")
                result = await request(session, op, args, desktop_launch=True)
                if op == "list":
                    result["protocol"] = info.protocolVersion
                    result["version"] = info.serverInfo.version
            except ValueError as exc:
                result = {"ok": False, "error": str(exc)}
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if not result.get("ok"):
                return 1
            if name != "batch":
                return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8-sig")
    if len(sys.argv) > 3:
        raise SystemExit("Usage: python client.py TOOL [JSON|-]  or  python client.py batch")
    name = sys.argv[1] if len(sys.argv) >= 2 else "status"
    raw = sys.argv[2] if len(sys.argv) >= 3 else "{}"
    try:
        raise SystemExit(asyncio.run(run(name, sys.stdin.read() if raw == "-" else raw)))
    except Exception as exc:
        print(
            json.dumps(
                dict(ok=False, code="CLIENT_ERROR", error=error_message(exc), may_have_applied=True),
                ensure_ascii=False,
            ),
            flush=True,
        )
        raise SystemExit(1) from None
