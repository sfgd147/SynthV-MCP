"""Versioned, per-panel mailbox. Every live request has one send point."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from settings import VERSION

TIMEOUT = 3
POLL = 0.020
MAX_PAYLOAD = 131072
CHANNEL = re.compile(r"[a-f0-9]{16}")
SESSION = re.compile(r"[a-f0-9]{32}")
TOKEN = re.compile(r"([1-9][0-9]{0,9})\.([a-f0-9]{16})\.([a-f0-9]{32})")


class BridgeError(Exception):
    def __init__(self, code, message, *, uncertain=False, **details):
        super().__init__(message)
        self.reply = dict(ok=False, code=code, error=message, may_have_applied=uncertain, **details)


@dataclass
class Operation:
    cancelled: bool = False
    started: bool = False


# asyncio.to_thread propagates this same object into the UI worker.
CURRENT = ContextVar("synthv_operation", default=None)


def checkpoint(*, writing=False):
    """Do not begin queued work after client cancellation or a server deadline."""
    op = CURRENT.get()
    if op is None:
        return
    if op.cancelled:
        raise BridgeError(
            "CANCELLED", "Request cancelled. Inspect the project before retrying.", uncertain=op.started
        )
    if writing:
        op.started = True


def target_pid(args):
    """Resolve once. A stale token can never fall back to the foreground process."""
    pid = args.get("pid")
    if "project" in args:
        match = TOKEN.fullmatch(args["project"])
        if not match:
            raise BridgeError("STALE_TOKEN", "Use the full v4 token from status. Verify the filename.")
        expected = int(match[1])
        if pid is not None and pid != expected:
            raise BridgeError("WRONG_INSTANCE", "PID differs from the project token. No request sent.")
        return expected
    return pid


@dataclass(frozen=True)
class Route:
    pid: int
    channel: str

    def __post_init__(self):
        if not (0 < self.pid <= 0xFFFFFFFF and CHANNEL.fullmatch(self.channel)):
            raise BridgeError("BAD_ROUTE", "Invalid panel identity. Reconnect the editor.")

    def encode(self, args):
        fields = dict(args)
        pid = target_pid(fields)
        fields.pop("pid", None)
        if pid is not None and pid != self.pid:
            raise BridgeError("WRONG_INSTANCE", "PID does not match this route.")
        if "project" in fields:
            token = TOKEN.fullmatch(fields["project"])
            if token[2] != self.channel:
                raise BridgeError("STALE_TOKEN", "Panel changed. Call status and verify the project.")
            fields["project"] = token[3]
        return fields

    def decode(self, result, rid):
        if not (
            isinstance(result, dict)
            and result.get("id") == rid
            and result.get("channel") == self.channel
            and result.get("bridge_version") == VERSION
            and type(result.get("ok")) is bool
        ):
            raise BridgeError(
                "BAD_REPLY",
                "Unexpected Lua reply. Check state before retrying.",
                uncertain=True,
                request_id=rid,
            )
        result["pid"] = self.pid
        token = result.pop("project", None)
        if result["ok"]:
            if not isinstance(token, str) or not SESSION.fullmatch(token):
                raise BridgeError(
                    "BAD_REPLY", "Missing Lua project identity. Check status.", uncertain=True, request_id=rid
                )
            result["project"] = f"{self.pid}.{self.channel}.{token}"
        else:
            error = str(result.get("error", "Lua refused the operation"))
            stale = error.startswith(("Project token mismatch", "Project changed", "Group changed"))
            result.update(code="STALE_TOKEN" if stale else "EDITOR_REJECTED", may_have_applied=not stale)
        return result


def _lock(file, release=False):
    if os.name == "nt":
        import msvcrt

        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_UN if release else fcntl.LOCK_EX | fcntl.LOCK_NB)


@asynccontextmanager
async def mailbox_lock(folder, name="mailbox", timeout=TIMEOUT):
    """A process crash releases the OS lock. Never infer ownership from file existence."""
    folder.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with (folder / f"{name}.lock").open("a+b", buffering=0) as lock:
        while True:
            try:
                _lock(lock)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise BridgeError("BUSY", "Another operation is in progress. Request not sent.") from None
                await asyncio.sleep(POLL)
        try:
            checkpoint()
            yield
        finally:
            _lock(lock, True)


async def cleanup_message(path, expected=None):
    for attempt in range(10):
        try:
            if expected is not None and path.read_bytes() != expected:
                return
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            await asyncio.sleep(0.012 + attempt * 0.002)
        except OSError:
            return


def _clear_orphans(folder):
    """Only remove expired, precisely named bridge leftovers. Never touch project backups."""
    cutoff = time.time() - 3600
    for path in folder.iterdir():
        if re.fullmatch(r"(?:[a-f0-9]{32}\.(?:tmp|json)|request\.[a-f0-9]{16}\.txt)", path.name):
            with suppress(OSError):
                if not path.is_symlink() and path.stat().st_mtime < cutoff:
                    path.unlink()


async def exchange(op: str, arguments: dict, folder: Path, route: Route, timeout=TIMEOUT):
    checkpoint()
    fields = route.encode(arguments)
    async with mailbox_lock(folder, "channel-" + route.channel):
        if op == "status":
            _clear_orphans(folder)
        rid = uuid.uuid4().hex
        mailbox = folder / f"request.{route.channel}.txt"
        stage = folder / (rid + ".tmp")
        response = folder / (rid + ".json")
        data = {
            **fields,
            "id": rid,
            "op": op,
            "channel": route.channel,
            "bridge_version": VERSION,
            "expires": int(time.time()) + TIMEOUT,
        }
        payload = "".join(f"{k}={quote(str(v), safe='')}\n" for k, v in data.items() if v is not None).encode(
            "ascii"
        )
        if len(payload) > MAX_PAYLOAD:
            raise ValueError("Command exceeds the Lua mailbox limit")
        deadline = time.monotonic() + timeout
        sent = False
        try:
            stage.write_bytes(payload)
            # Windows can deny replacement while the panel briefly holds an old request.
            while True:
                try:
                    checkpoint()
                    stage.replace(mailbox)
                    sent = True
                    if op not in ("status", "capabilities", "notes", "get_point", "computed_pitch"):
                        checkpoint(writing=True)
                    break
                except PermissionError:
                    if time.monotonic() > deadline:
                        raise BridgeError("BUSY", "Previous request locked. Request not sent.") from None
                    await asyncio.sleep(POLL)
            while time.monotonic() < deadline:
                try:
                    result = json.loads(response.read_bytes())
                except (FileNotFoundError, PermissionError, UnicodeError, json.JSONDecodeError):
                    await asyncio.sleep(POLL)
                    continue
                return route.decode(result, rid)
            raise BridgeError(
                "NO_REPLY",
                f"No Lua response in {timeout:g} s. Reconnect if necessary. "
                "Inspect state before repeating any edit.",
                uncertain=True,
                pid=route.pid,
                request_id=rid,
            )
        except OSError as exc:
            raise BridgeError("MAILBOX_IO", str(exc), uncertain=sent, request_id=rid) from exc
        finally:
            with suppress(OSError):
                stage.unlink(missing_ok=True)
            await cleanup_message(mailbox, payload)
            await cleanup_message(response)
