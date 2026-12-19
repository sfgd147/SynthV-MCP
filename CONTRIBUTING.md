# Development

Work in a writable clone. The stdio server, CLI and installer remain separate entry points. CI uses generated fixtures only.

```powershell
py -3.13 -I -B -X utf8 bootstrap.py setup --offline
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements-dev.txt
& $python -m pip check
& $python -m ruff check .
& $python -m ruff format --check .
& $python -B -m unittest discover -v
& $python -I -B -X utf8 examples/demo.py ".\build\demo"
& $python -I -B -X utf8 tools/package.py
```

On Linux replace the interpreter with `python3` for setup and `.venv/bin/python` for subsequent commands. Install `requirements-dev.txt` before running the suite to include the Lua 5.4 fake host. A skipped Lua test is not full coverage.

## Layout

| Module | Responsibility |
|---|---|
| `bootstrap.py`, `settings.py` | Environment, local paths, panel installation, client configuration and diagnostics |
| `server.py`, `client.py` | Low-level MCP server and a real SDK stdio client |
| `bridge.py`, `live.py` | Route validation, process locks, deadlines, cancellation and live dispatch |
| `studio_win.py` | Windows-only process and UI adapter, imported lazily |
| `SynthV-MCP.lua`, `lua_tools.py` | Host panel, bounded validation and scalar command encoding |
| `svp_files.py`, `project_ops.py` | JSON SVP validation, copy edits, previews and semantic diffs |
| `audio_check.py`, `audio_ops.py` | WAV inspection, render verification and sample-preserving excerpts |
| `tests/` | Synthetic regression cases, isolated stdio subprocesses and a fake Lua host |
| `tools/package.py` | Verified deterministic archive using `tools/release-files.txt` |

## Change checklist

- Keep public tool schemas closed and review validation on both sides of the mailbox. Preserve one-based indices and group-local blicks.
- Add read-back tests for writes, malformed requests, stale sessions, cancellation and failure before publication.
- Never automatically resend a write, accept a modal prompt or replace an existing export.
- Keep the Lua template and Python bridge version aligned. Bump the protocol version when changing semantics. Reinstall the paired panel for live checks.
- Update `tests/test_mcp.py`, `docs/TOOLS.md` and the explicit release manifest when changing the public surface.
- Run live checks on disposable projects. Report the exact Studio version, UI locale and whether the window was minimized. Do not attach licensed assets or private project details.
- Review [security and privacy](SECURITY.md) before sharing logs or test results.
