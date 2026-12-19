# SynthV MCP

A local stdio server for Synthesizer V Studio 2 Pro. Edit notes, lyrics, phonemes and automation, sample computed pitch, prepare alternate takes and check exported audio. There are 43 tools. File operations and the regression suite can run without an editor.

[中文说明](README.md) · [Tool reference](docs/TOOLS.md) · [Design and measurements](docs/EVALUATION.md) · [Security](SECURITY.md)

This independent community project does not include the Synthesizer V editor, voice databases or recordings.

## Install

Use Windows x64 with CPython 3.13 for the tested lock file. Extract the repository to a writable directory and run PowerShell from there.

```powershell
py -3.13 -I -B -X utf8 bootstrap.py setup --locked
py -3.13 -I -B -X utf8 bootstrap.py doctor
py -3.13 -I -B -X utf8 bootstrap.py config --format json
```

The installer creates `.venv` and a separate user-level `SynthV-MCP-4.lua`. Keep the raw Lua template in the repository. Save your work and restart the editor after installing. The old v3 script can coexist. The config command prints settings without editing any client. Use `--format toml` for clients that read `[mcp_servers.synthv]`.

If detection fails, set `SYNTHV_EXE` to the full path of `synthv-studio.exe`. The optional `SYNTHV_MCP_HOME` controls the private runtime and backup root. Set it before installation and configuration. `SYNTHV_DB_ROOT` overrides model discovery. Never commit your generated config, voice mappings or local projects.

## Connect

Open a saved SVP and show the Scripts panel. The live integration has been tested with the Chinese UI of Studio 2 Pro 2.3.1. English labels are included for some controls. Other versions and languages need independent checks.

```powershell
$sv = ".\.venv\Scripts\python.exe"
& $sv -I -B -X utf8 client.py list
& $sv -I -B -X utf8 client.py studio_status
& $sv -I -B -X utf8 client.py connect_editor
```

With multiple windows, pass a specific `pid` from `studio_status`. Check `filename` before editing. The `project` token is bound to a process, a panel channel and a session. Re-read `status` after switching files or reconnecting. Groups are indexed from one. The first can be empty. Check `nonempty_vocal_groups` for shared UUIDs.

```powershell
$targetPid = [int](Read-Host "SynthV PID")
@{pid=$targetPid} | ConvertTo-Json -Compress | & $sv -I -B -X utf8 client.py connect_editor -
```

The server declines to start a GUI from managed jobs that could terminate it at disconnect. Open a saved project yourself or use the bundled desktop CLI with `open_project`. Use `new_instance=true` for an independent window. If an operation times out, inspect the actual state before repeating any edit. `render_status` checks existing files without exporting again.

## Try the offline demo

```powershell
py -3.13 bootstrap.py setup --offline
py -3.13 bootstrap.py doctor --offline
.\.venv\Scripts\python.exe -I -B -X utf8 examples/demo.py ".\build\demo"
```

On Linux use `python3` and `.venv/bin/python`. Supply a fresh output folder. `--offline` skips installation of the editor panel. Pip still needs a package source unless you supply a local `--wheelhouse`.

The example writes a six-note Japanese phrase, delays its final syllable by half a beat, compares revisions and prepares a short vocal excerpt. For a live render, supply `--live --singer "Exact installed name" --version 205` with a version available on your machine. This launches a separate editor and leaves the demo window open for inspection.

Use `edit_project_copy` with `dry_run=true` for mixed changes to a saved file. Supply the current SHA-256 and group UUIDs. The commit publishes a fresh file after validation. Live undo groups have no automatic rollback guarantee. `create_preview` creates an isolated single-group project. For exact full-mix samples use `extract_audio` on the completed WAV. `make_ab_audio` joins equal-length excerpts without gain matching.

## Maintenance

Run `py -3.13 bootstrap.py remove-panel` to remove only the matching v4 script. The command preserves local backups and does not change client settings. See [development](CONTRIBUTING.md) and [release checks](docs/RELEASE.md).

## License

The code and documentation in this repository are available under the [MIT License](LICENSE). The Synthesizer V editor, voice databases and third-party audio remain subject to their respective licenses.
