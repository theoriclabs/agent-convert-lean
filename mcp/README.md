# loom-mcp — Loom as an MCP control plane

`loom-mcp.mjs` is a [Model Context Protocol](https://modelcontextprotocol.io)
server for searching, converting, and inspecting transcripts. The server uses
newline-delimited JSON-RPC over stdio. It delegates handoffs to the installed
`agent-convert` CLI and raw transcript operations to `loom`.

## Tools

| Tool | What it does |
|---|---|
| `agent_convert` | Run the installed handoff workflow with a source reference or `latest`. Supports Codex and Claude installation, attachments, snapshots, naming, validation, and conversion receipts. |
| `agent_find` | Search supported stores and the Antigravity catalog using the CLI. |
| `antigravity_list` | List Antigravity conversations by surface or workspace. |
| `antigravity_show` | Inspect an Antigravity thread by UUID and optionally read recent dialogue. |
| `loom_search` | Search all stores (codex, claude, pi, cursor-agent, hermes) for tokens. Returns `{store, file, role, index, snippet}` rows. Scope with `store` / `limit`. |
| `loom_text` | Project sessions to JSON search rows (session header + one row per entry). |
| `loom_convert` | Use the raw Loom converter for adapter inspection or explicit target timestamps. |
| `loom_inspect` | Human/JSON review of one session: roles, threads, tool calls, losses. |
| `loom_detect` | Detect a transcript's harness format from its bytes. |
| `loom_version` | Report the loom core identity. |

## Binary resolution

Set `AGENT_CONVERT_BIN` to select a launcher. Otherwise handoff tools use
`~/.local/bin/agent-convert` or the launcher on `PATH`. They use its installed
core unless `LOOM_BIN` overrides it. Raw tools use `LOOM_BIN`, the checkout's
`.lake/build/bin/loom`, or `loom` on `PATH`.

The conversion tool accepts `input` or `latest: true`, and requires `target`.
An `output` path requests file export. Omitting it installs a Codex or Claude
session. Set `validation: "fast"` to check that Codex opens an artifact without
a localhost provider.

## Register with a client

Claude Code:

```sh
claude mcp add loom -- node /abs/path/to/agent-convert-lean/mcp/loom-mcp.mjs
```

Any client that speaks MCP stdio: run `node mcp/loom-mcp.mjs`, set
`LOOM_BIN` if the binary is not at the default path.

## Smoke test

```sh
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"x","version":"0"}}}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"loom_version","arguments":{}}}' \
  | node mcp/loom-mcp.mjs
```
