"""Create a repo-local environment and install only the versioned opt-in panel."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from settings import ROOT, VERSION, client_env, find_executable, panel_bytes, panel_path, prepare_runtime

VENV = ROOT / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def install_panel(env=os.environ):
    data = panel_bytes(env)
    path = panel_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    prepare_runtime(env)
    if path.is_symlink():
        raise ValueError("Panel path is a link. Inspect it manually.")
    if path.exists():
        if path.read_bytes() == data:
            return "unchanged"
        raise FileExistsError(
            f"Different panel already exists at {path}. Back it up and move it before installing."
        )
    # Publish once. A concurrent installation must not overwrite a different panel.
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if os.name == "nt":
            tmp.rename(path)
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return "installed"


def remove_panel(env=os.environ):
    path = panel_path(env)
    if path.is_symlink():
        raise ValueError("Will not remove linked files")
    if not path.exists():
        return "absent"
    if path.read_bytes() != panel_bytes(env):
        raise ValueError("Panel differs from this installation. Left it untouched.")
    path.unlink()
    return "removed"


def config(python=PYTHON):
    if not python.is_file():
        raise FileNotFoundError("Run bootstrap.py setup or use config --current-python")
    args = ["-I", "-B", "-X", "utf8", str(ROOT / "server.py")]
    return {
        "command": str(python),
        "args": args,
        "env": {k: v for k, v in client_env().items() if k.startswith("SYNTHV_")},
    }


def show_config(python, fmt):
    params = config(python)
    if fmt == "json":
        print(json.dumps({"mcpServers": {"synthv": params}}, ensure_ascii=False, indent=2))
    else:
        print("[mcp_servers.synthv]")
        for key in ("command", "args"):
            print(key, "=", json.dumps(params[key], ensure_ascii=False))
        if params["env"]:
            print("[mcp_servers.synthv.env]")
            for key, value in params["env"].items():
                print(key, "=", json.dumps(value, ensure_ascii=False))


def doctor(python, offline, probe=False):
    checks = {}

    def check(key, action, required=True):
        try:
            checks[key] = {"ok": True, "value": action(), "required": required}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            checks[key] = {"ok": False, "error": str(exc), "required": required}

    def check_environment():
        if not python.is_file():
            raise ValueError("Missing .venv. Run bootstrap.py setup or use --current-python.")
        command = [str(python), "-I", "-B", "-X", "utf8", str(ROOT / "client.py"), "list"]
        child = subprocess.run(command, encoding="utf-8", capture_output=True, timeout=30)
        if child.returncode:
            raise ValueError(child.stderr[-1000:] or child.stdout[-1000:] or "stdio startup failed")
        result = json.loads(child.stdout)
        if not result.get("ok") or result.get("version") != VERSION:
            raise ValueError("Wrong server version or stdio handshake failed")
        return {"python": str(python), "protocol": result["protocol"], "tools": len(result["tools"])}

    def check_writable():
        folder = prepare_runtime()
        with tempfile.NamedTemporaryFile(dir=folder) as out:
            out.write(b"test")
            out.flush()
        return str(folder)

    def check_panel():
        path = panel_path()
        if not path.is_file() or path.is_symlink() or path.read_bytes() != panel_bytes():
            raise ValueError(f"Panel missing or different: {path}. Run install-panel and restart SynthV.")
        return str(path)

    def check_windows():
        if os.name != "nt":
            raise ValueError("Live tools require Windows. Use doctor --offline for file tools.")
        child = subprocess.run(
            [
                str(python),
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                "import win32gui, win32api, win32process, pythoncom, comtypes.client;"
                "comtypes.client.GetModule('UIAutomationCore.dll')",
            ],
            capture_output=True,
            timeout=30,
            encoding="utf-8",
        )
        if child.returncode:
            raise ValueError(child.stderr[-1000:] or "Windows dependencies unavailable")
        return "UI Automation available"

    def check_desktop():
        child = subprocess.run(
            [str(python), "-I", "-B", "-X", "utf8", str(ROOT / "client.py"), "studio_status"],
            encoding="utf-8",
            capture_output=True,
            timeout=30,
        )
        if not child.stdout:
            raise ValueError(child.stderr[-500:] or "Cannot contact Windows desktop")
        result = json.loads(child.stdout)
        if not result.get("ok"):
            raise ValueError(result.get("error", "Cannot query editor state"))
        # Do not print local project names, paths, window titles or session tokens.
        return dict(
            running=result["running"],
            windows=len(result["instances"]),
            requires_pid=result["requires_pid"],
            panel_connected=result.get("panel_connected"),
            can_launch_from_server=result.get("can_launch_from_server"),
        )

    check("stdio", check_environment)
    if not offline:
        check("windows", check_windows)
        check("studio", lambda: str(find_executable()))
        check("runtime", check_writable)
        check("panel", check_panel)
        if probe:
            check("desktop", check_desktop)
    ok = all(c["ok"] or not c["required"] for c in checks.values())
    print(json.dumps(dict(ok=ok, version=VERSION, checks=checks), ensure_ascii=False, indent=2))
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    setup = cmd.add_parser("setup", help="Install packages into .venv and install the v4 panel on Windows")
    setup.add_argument(
        "--offline", action="store_true", help="Set up file tools only (pip still installs dependencies)"
    )
    setup.add_argument("--wheelhouse", type=Path, help="Install from a local wheel directory without network")
    setup.add_argument(
        "--locked", action="store_true", help="Use the full Windows CPython 3.13 dependency lock"
    )
    cmd.add_parser("install-panel")
    cmd.add_parser(
        "remove-panel", help="Remove only this exact v4 panel, preserving backups and all other scripts"
    )
    doc = cmd.add_parser("doctor", help="Test a real stdio handshake, dependencies and panel configuration")
    mode = doc.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true")
    mode.add_argument(
        "--probe",
        action="store_true",
        help="Also enumerate editor windows without connecting or changing them",
    )
    cfg = cmd.add_parser("config", help="Print MCP client settings without editing any client")
    cfg.add_argument("--format", choices=["json", "toml"], default="json")
    for c in (doc, cfg):
        c.add_argument(
            "--current-python", action="store_true", help="Use the current interpreter instead of .venv"
        )
    args = parser.parse_args()
    python = Path(sys.executable) if getattr(args, "current_python", False) else PYTHON
    if args.command == "config":
        show_config(python, args.format)
    elif args.command == "doctor":
        return doctor(python, args.offline, args.probe)
    elif args.command == "setup":
        if sys.version_info < (3, 11):
            raise ValueError("Use CPython 3.11 or newer. 3.13 is recommended.")
        if args.locked and (
            os.name != "nt"
            or sys.version_info[:2] != (3, 13)
            or platform.machine().lower() not in ("amd64", "x86_64")
            or sys.maxsize <= 2**32
        ):
            raise ValueError("--locked targets Windows x64 CPython 3.13")
        if VENV.is_symlink() or getattr(VENV, "is_junction", lambda: False)():
            raise ValueError("Refusing a linked .venv. Use a separate environment and --current-python.")
        if VENV.exists() and not (VENV / "pyvenv.cfg").is_file():
            raise ValueError("Existing .venv is not a Python virtual environment")
        if not PYTHON.is_file():
            venv.EnvBuilder(with_pip=True).create(VENV)
        if subprocess.run(
            [str(PYTHON), "-I", "-X", "utf8", "-m", "pip", "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode:
            subprocess.run([str(PYTHON), "-I", "-X", "utf8", "-m", "ensurepip"], check=True)
        requirements = ROOT / ("requirements.lock.txt" if args.locked else "requirements.txt")
        flags = ["--no-index", "--find-links", str(args.wheelhouse.resolve())] if args.wheelhouse else []
        if args.locked:
            flags.append("--require-hashes")
        subprocess.run(
            [
                str(PYTHON),
                "-I",
                "-X",
                "utf8",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                *flags,
                "-r",
                str(requirements),
            ],
            check=True,
        )
        subprocess.run([str(PYTHON), "-I", "-X", "utf8", "-m", "pip", "check"], check=True)
        if os.name == "nt" and not args.offline:
            print("Panel", install_panel(), "at", panel_path())
            print("Restart SynthV after installing the panel.")
        show_config(PYTHON, "json")
    elif args.command == "install-panel":
        print("Panel", install_panel(), "at", panel_path())
    else:
        print("Panel", remove_panel(), "at", panel_path())
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
