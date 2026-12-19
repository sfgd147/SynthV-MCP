"""Paths shared by the installer, stdio server and Windows adapter (stdlib only)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Mapping

VERSION = "4.0.0"
APP = "Synthesizer V Studio 2 Pro"
BINARY = "synthv-studio.exe"
PANEL_TITLE = "SynthV MCP 4"
PANEL_FILE = "SynthV-MCP-4.lua"
ROOT = Path(__file__).resolve().parent
ENV_KEYS = (
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "SYNTHV_EXE",
    "SYNTHV_MCP_HOME",
    "SYNTHV_DB_ROOT",
)


def _absolute(value: str, key: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError(f"{key} must be an absolute local path")
    if any(ord(c) < 32 for c in str(path)):
        raise ValueError(f"Invalid characters in {key}")
    return path.resolve()


def home(env: Mapping = os.environ) -> Path:
    if env.get("SYNTHV_MCP_HOME"):
        return _absolute(env["SYNTHV_MCP_HOME"], "SYNTHV_MCP_HOME")
    local = env.get("LOCALAPPDATA")
    base = _absolute(local, "LOCALAPPDATA") if local else Path.home() / "AppData" / "Local"
    return base / "Dreamtonics" / "SynthV-MCP"


def runtime(env: Mapping = os.environ) -> Path:
    return home(env) / "runtime-v4"


def panel_path(env: Mapping = os.environ) -> Path:
    appdata = env.get("APPDATA")
    if not appdata:
        raise ValueError("APPDATA missing. Install the panel from your Windows desktop account.")
    return _absolute(appdata, "APPDATA") / "Dreamtonics" / "Synthesizer V Studio 2" / "scripts" / PANEL_FILE


def marker_name(env: Mapping = os.environ) -> str:
    key = runtime(env).as_posix().casefold().encode("utf-8")
    return "protocol-v4-" + hashlib.sha256(key).hexdigest()[:20] + ".txt"


def prepare_runtime(env: Mapping = os.environ) -> Path:
    folder = runtime(env)
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / marker_name(env)
    try:
        with marker.open("xb") as f:
            f.write(b"v4")
    except FileExistsError:
        if marker.is_symlink() or marker.read_bytes() != b"v4":
            raise ValueError("Unexpected runtime marker. Check SYNTHV_MCP_HOME.") from None
    return folder


def lua_paths(folder, encodings=("utf-8", "mbcs")):
    # SynthV builds can use different C runtimes for Lua's narrow io.open.
    # Use ASCII decimal escapes. Never silently replace unrepresentable characters.
    alternatives = []
    for encoding in encodings:
        try:
            raw = folder.encode(encoding)
        except (UnicodeError, LookupError):
            continue
        value = '"' + "".join("\\%03d" % ch for ch in raw) + '"'
        if value not in alternatives:
            alternatives.append(value)
    return "{" + ",".join(alternatives) + "}"


def panel_bytes(env: Mapping = os.environ) -> bytes:
    template = (ROOT / "SynthV-MCP.lua").read_text(encoding="utf-8")
    marker = "__SYNTHV_MCP_RUNTIME__"
    if template.count(marker) != 1 or f'local VERSION = "{VERSION}"' not in template:
        raise ValueError("Inconsistent Lua template or release version")
    folder = runtime(env).as_posix().rstrip("/") + "/"
    return (
        template.replace(marker, lua_paths(folder))
        .replace("__SYNTHV_MCP_MARKER__", marker_name(env))
        .encode("utf-8")
    )


def registry_folders():
    """Use the product's registered install location, including custom drives."""
    if os.name != "nt":
        return
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as base:
                    for i in range(winreg.QueryInfoKey(base)[0]):
                        try:
                            with winreg.OpenKey(base, winreg.EnumKey(base, i)) as item:
                                name = winreg.QueryValueEx(item, "DisplayName")[0]
                                if isinstance(name, str) and (name == APP or name.startswith(APP + " ")):
                                    folder = winreg.QueryValueEx(item, "InstallLocation")[0]
                                    if isinstance(folder, str) and folder:
                                        yield _absolute(folder.strip('"'), "InstallLocation")
                        except (ValueError, OSError):
                            continue
            except OSError:
                continue


def find_executable(env: Mapping = os.environ, folders=None) -> Path:
    """An explicit but incorrect pin must never start a different installation."""
    if env.get("SYNTHV_EXE"):
        path = _absolute(env["SYNTHV_EXE"], "SYNTHV_EXE")
        if path.name.casefold() != BINARY or not path.is_file():
            raise FileNotFoundError(f"SYNTHV_EXE must point to an installed {BINARY}")
        return path
    if folders is None:
        folders = [*registry_folders()]
        for key in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
            if env.get(key):
                base = _absolute(env[key], key)
                folders.extend([base / APP, base / "Dreamtonics" / APP])
    hits = {(Path(folder) / BINARY).resolve() for folder in folders if (Path(folder) / BINARY).is_file()}
    if not hits:
        raise FileNotFoundError(
            f"SynthV Studio 2 Pro not detected. Set SYNTHV_EXE to the absolute path of {BINARY}."
        )
    if len(hits) != 1:
        raise ValueError("Multiple SynthV installations. Set SYNTHV_EXE to one exact executable.")
    return hits.pop()


def client_env(env: Mapping = os.environ) -> dict[str, str]:
    return {key: env[key] for key in ENV_KEYS if key in env}
