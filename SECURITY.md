# Security and privacy

SynthV MCP runs as the current user. Use it only with a trusted, local stdio client. Review the client's tool permissions before opening an important project.

## Trust boundaries

- The server does not open a listening port. It passes a fixed set of operations to a local Lua panel. It exposes no general-purpose shell, arbitrary Lua evaluation, or arbitrary script loader.
- The client can see tool responses, including project names, paths, lyrics, phonemes, pitches and voice settings. A network-connected AI client may transmit these responses according to its own settings.
- Offline tools read supported file types and write new files in existing directories accessible to the current user. This is local path validation, not a workspace sandbox. Use trusted paths, projects, installers, client configurations and executables.
- The panel polls a per-channel file under the current user's local data directory. Tokens and identifiers prevent accidental cross-target operations. They do not authenticate a malicious process running as the same user. Do not share the runtime folder across users or place it on a synchronized drive.
- The Windows adapter checks process identity and expected controls before using a narrow set of editor actions. It may focus the editor or open panels. Avoid simultaneous manual interaction during file operations. Do not run it elevated.
- Disconnect the panel with `stop` or its Disconnect button when finished. Keep `backups-v4` private. It contains complete pre-save project files. The server does not delete project backups automatically.
- The command-line installer can download packages with pip. On Windows x64 CPython 3.13, `setup --locked` verifies the listed wheel hashes. A local `--wheelhouse` avoids contacting a package index.

## Reporting a problem

Use a private security report if enabled on the hosting repository. Otherwise contact the maintainer privately. Reproduce with the generated example or a new blank project. Include the tool name, version, error code and observed behavior. Omit credentials, absolute paths, project tokens, lyrics, commercial voice files and personal data. Do not post a working exploit or private project to a public issue.
