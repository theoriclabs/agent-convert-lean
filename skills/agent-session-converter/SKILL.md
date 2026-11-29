---
name: agent-session-converter
description: Find, convert, and install coding-agent sessions, or operate a known Antigravity conversation in its native app.
---

# Convert a coding-agent session

Start with the installed CLI and the source UUID, transcript path, or unique query.

```sh
agent-convert convert <ref> <target>
```

An omitted output installs Codex or Claude and prints the resume command. For a
file export use `agent-convert convert <ref> <target> <output>`. Pi, Cursor Agent,
OpenCode, and Loom require an output path. Codex also accepts `--install` with
an output path. Import an OpenCode export with
`opencode import <output>`.

Resolve an ambiguous reference with `agent-convert find "keywords" --json`.
Check the project or dialogue against the user's evidence. For Antigravity UUIDs
shared by both surfaces, use `--surface cli` or `--surface desktop`.
For the latest session in a workspace, use `agent-convert convert --latest
<target> --cwd .`. Add `--store` to restrict the source harness.

Use `--snapshot` for live Antigravity, Claude, or Codex sessions. It captures the
completed prefix and reports omitted in-flight work. `--latest` can snapshot
automatically. Continuation uses the active checkpoint, and Loom keeps the full
archive.

Conversion accepts Antigravity, Claude, Codex, and Pi transcripts. Other sources
include Cursor Agent JSONL, Hermes, Google AI Studio, OpenCode export JSON, and
Loom archives. For Cursor IDE, acquire the selected composer with
`loom cursor-ide <state.vscdb> <composer-id> loom <archive>`. For OpenCode, acquire
an interchange file with `opencode export <id>`.

## If conversion fails

Report the CLI error and retained diagnostic path. Use `agent-convert doctor`
for an installation or dependency error. Reserve hand-written archives and
converter source inspection for an explicit development or repair request.

Default Codex native validation checks a serialized request with a localhost
provider. Explicit `--validation fast` checks that Codex opens the artifact.
If the sandbox blocks loopback, use the harness's approved outside-sandbox
execution for one retry of the same command. For a file export, offer explicit
`--validation artifact` and disclose the reduced verification if selected.

Put bookkeeping in receipts or metadata. Keep source files intact and preserve
recorded tools, outcomes, and user dialogue. Report the selected source, target,
installed or output path, adaptations, verification, and exact resume command.

## Other workflows

- For Antigravity native inspection, use `agent-convert antigravity show <id>`.
  For a CLI or desktop resume or follow-up, read [Antigravity native controls](references/antigravity-desktop.md).
- For generated Claude notifications in an existing conversion, read [notification repair](references/notification-repair.md).
- For a missing CLI, run `python3 scripts/install-agent-convert.py --build` from
  its checkout or use `--core /path/to/loom` with a built core.
