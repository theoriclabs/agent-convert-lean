# First-Class Antigravity → Codex / Claude Conversion Plan

Status: planned (ready for execution).
Product intent: `../../INTENT.md`.
Tracking (Linear — Theoric):
- Epic: **THE-247** — First-class Antigravity → Codex/Claude one-step conversion
  - **THE-248** (1/5): Unblock non-Claude → Codex foreign events & rich media projection
  - **THE-249** (2/5): Register `Format.antigravity` in Lean core & synthetic fixtures
  - **THE-250** (3/5): Implement pure Lean Antigravity importer, detection & checkpoint slicing
  - **THE-251** (4/5): Media inlining, catalog metadata, one-step resolve & `--snapshot`
  - **THE-252** (5/5): Verification, conversion matrix, `LoomRequirements` & CLI reinstall
- Follow-up tickets:
  - **THE-245**: Tighten `agent-session-converter` skill, multi-harness installer, and MCP alignment
  - **THE-246**: Speed up conversion latency, streamline Codex validation, and add `--latest` ergonomics

## Goal

Make converting an Antigravity CLI or desktop conversation into Codex, Claude Code, or any other Loom target a **single-step command** with full native tool history, inlined images/PDFs, active-checkpoint slicing, workspace `cwd`, and title preservation:

```sh
agent-convert convert "Homepage Redesign And Simplification" codex
agent-convert convert <antigravity-uuid> claude --snapshot
```

No ad-hoc `.loom.json` scripts, no Lean source spelunking, and no manual `--cwd` / `--name` flags.

---

## Ground-Truth Schema Census (Completed)

Read-only key-only scan of **168 local Antigravity `transcript_full.jsonl` files** across `~/.gemini/antigravity/brain` and `~/.gemini/antigravity-cli/brain` (22 files with compaction checkpoints):

### Observed step types (11 total)

| `type` | Count | `source` | `status` values | Keys | IR mapping |
| --- | ---: | --- | --- | --- | --- |
| `USER_INPUT` | 225 | `USER_EXPLICIT` | `DONE` | `content`, `created_at`, `media`, `source`, `status`, `step_index`, `type` | `Payload.userMsg` (unwrap `<USER_REQUEST>`, translate `<USER_SETTINGS_CHANGE>`, archive `<ADDITIONAL_METADATA>` in `origin.extras`) |
| `PLANNER_RESPONSE` | 7,659 | `MODEL` | `DONE` (7628), `ERROR` (31) | `cache_read_tokens`, `content`, `created_at`, `error`, `input_tokens`, `model`, `output_tokens`, `source`, `status`, `step_index`, `thinking`, `tool_calls`, `type` | `Payload.assistantMsg` (`[.thinking?, .text?, .toolCall*]`, `model`, usage) |
| `GENERIC` | 23,369 | `MODEL` | `DONE` (22544), `RUNNING` (638), `ERROR` (181), `PENDING` (5), `INVALID` (1) | `content`, `created_at`, `error`, `media`, `source`, `status`, `step_index`, `type` | `Payload.envMsg [.toolResult ...]` (paired positionally with preceding `PLANNER_RESPONSE.tool_calls`) |
| `VIEW_FILE` | 31 | `MODEL` | `DONE` | `content`, `created_at`, `source`, `status`, `step_index`, `type` | `Payload.envMsg [.toolResult ...]` |
| `RUN_COMMAND` | 7 | `MODEL` | `DONE` | `content`, `created_at`, `exit_code`, `source`, `status`, `step_index`, `type` | `Payload.envMsg [.toolResult ...]` (`exit_code != 0` → `ErrorSignal.native true`) |
| `LIST_DIRECTORY` | 3 | `MODEL` | `DONE` | `content`, `created_at`, `source`, `status`, `step_index`, `type` | `Payload.envMsg [.toolResult ...]` |
| `CODE_ACTION` | 2 | `MODEL` | `DONE` | `content`, `created_at`, `source`, `status`, `step_index`, `type` | `Payload.envMsg [.toolResult ...]` |
| `CHECKPOINT` | 65 | `SYSTEM` | `DONE` | `cache_read_tokens`, `content`, `created_at`, `input_tokens`, `output_tokens`, `source`, `status`, `step_index`, `type` | `Payload.compaction summary .unknownPrefix tokensBefore` (`content` begins `# Resuming from a compaction\n\n...`) |
| `SYSTEM_MESSAGE` | 2,922 | `SYSTEM` | `DONE` | `content`, `created_at`, `media`, `source`, `status`, `step_index`, `type` | `Payload.event (.custom "antigravity.SYSTEM_MESSAGE" raw)` |
| `ERROR_MESSAGE` | 97 | `SYSTEM` | `DONE` | `content`, `created_at`, `error`, `source`, `status`, `step_index`, `type` | `Payload.event (.custom "antigravity.ERROR_MESSAGE" raw)` |
| `CONVERSATION_HISTORY` | 2 | `SYSTEM` | `DONE` | `created_at`, `source`, `status`, `step_index`, `type` (no `content`) | `Payload.event (.custom "antigravity.CONVERSATION_HISTORY" raw)` |

### Critical corpus invariants discovered

1. **Positional tool pairing (`6,821 / 6,852 = 99.55%` exact 1-to-1):**
   - `PLANNER_RESPONSE.tool_calls` items have keys `["args", "name"]` — **no native `id` field**.
   - Tool results follow as `MODEL`-sourced result steps (`GENERIC`, `VIEW_FILE`, `RUN_COMMAND`, `LIST_DIRECTORY`, `CODE_ACTION`) in exact positional order.
   - **Interleaving rule:** Non-model steps (`SYSTEM_MESSAGE`: 1,985, `ERROR_MESSAGE`: 66, `CHECKPOINT`: 60, `CONVERSATION_HISTORY`: 1) frequently appear *between* a `PLANNER_RESPONSE` and its tool results or next turn. They MUST NOT consume tool-call slots.
   - Only 23 turns had fewer model results (interrupted/errored), 7 had more, and 1 was EOF-running. Leave unmatched calls open rather than inventing results; keep extra unattributed results explicit.
2. **Media attachments (`media: [{mime_type, uri}]`):**
   - Appear on `USER_INPUT`, `GENERIC`, and `SYSTEM_MESSAGE`.
   - Observed MIMEs: `image/png` (219), `image/jpeg` (108), `application/pdf` (3).
   - Observed URI schemes: **`file://` (321)** and **bare absolute path (9)**. Path-aware inlining MUST decode `file://` URL-encoded URIs (`urlsplit` + `unquote`, matching `cli/antigravity.py:local_workspaces`) as well as bare absolute paths.
3. **User prompt XML wrappers:**
   - Observed tags in `USER_INPUT.content`: `<USER_REQUEST>` (227), `<ADDITIONAL_METADATA>` (226), `<USER_SETTINGS_CHANGE>` (51), `<SKILL>` (11).
   - **Translation policy:** Translate harness-specific wrappers into equivalent IR concepts rather than leaking Antigravity XML into Codex/Claude dialogue:
     - Unwrap `<USER_REQUEST>...</USER_REQUEST>` as the user's `.text` block (keep verbatim raw record in `origin.extras.antigravityRaw`).
     - Translate `<USER_SETTINGS_CHANGE>` model changes into `.event (.modelChange ...)` (or provenance).
     - Archive `<ADDITIONAL_METADATA>` (timestamp is already `Time.recorded` via `created_at`; uploads are already in `media[]`) and `<SKILL>` wrappers in `origin.extras`.
4. **Top Antigravity tool names (for `toolNameMap`):**
   - `read_file` (10,209) / `view_file` (32) → `.read`
   - `run_command` (3,645) → `.bash`
   - `edit_file` (3,144) → `.edit`
   - `search_web` (1,030) → `.webSearch`
   - `write_file` (918) / `write_to_file` (2) → `.write`
   - `invoke_subagent` (56) → `.agentSpawn`
   - All other tool names (`update_focus`, `read_board`, `update_steps`, `call_mcp_tool`, `swarm*`, `manage_task`, `send_message`, `schedule`, `webview_browser`, `ask_question`, etc.) pass through with their exact raw name.

---

## Topological Execution Order

```text
[THE-248 (1/5): Unblock Codex foreign events & media] ──────────┐
                                                                 ├──▶ [THE-251 (4/5): Media inlining, resolve & --snapshot] ──▶ [THE-252 (5/5): Verify, matrix & reinstall]
[THE-249 (2/5): Format.antigravity + fixtures] ──▶ [THE-250 (3/5): Pure Lean importer] ──┘
```

### Step 1 — THE-248 (1/5): Unblock non-Claude → Codex foreign events & rich media projection
*No blockers; parallel with THE-249.*

1. **Codex foreign-event handling (`LoomConvert/CodexCli.lean`, `LoomOps/Conversion.lean`):**
   - Currently `hasCodexUnexportableEvents` (`LoomOps/Conversion.lean:342-347`, `L1242-1246`) flags any non-Codex `.event` in `nativeRepresentationSurface` as `.dropEvents` → `.destructive`, refusing export.
   - **Watch existing compile-time pin:** `codexStructuredEventsUseInertCarrierTwoHops` (`LoomConvert/CodexCli.lean:7449-7465`) explicitly pins that *native* structured events refuse while `EntryDisposition.historicalUnverified` events emit Codex's inert carrier (`codexHistoricalMetaEventJson`, `L1211`).
   - Implement clean archiving for foreign `.event` entries in Codex:
     - Either archive foreign events in a protocol-stamped inert provenance carrier/header (like Claude's `agent-convert-provenance` batching from commit `c4d0d2d`) so they stay outside Codex model-facing `response_item.message` and round-trip cleanly on re-import (updating `hasCodexUnexportableEvents` and the pin deliberately), **or** mark non-dialogue Antigravity/foreign bookkeeping steps (`SYSTEM_MESSAGE`, `ERROR_MESSAGE`, `CONVERSATION_HISTORY`, `<USER_SETTINGS_CHANGE>`) as `EntryDisposition.historicalUnverified` so they flow through Codex's existing inert carrier without touching the native-event refusal pin.
     - Whichever contract is chosen, verify via `native_decide` that zero foreign events ever leak into Codex model-facing messages AND that `antigravity → codex` succeeds when `SYSTEM_MESSAGE`, `ERROR_MESSAGE`, `CONVERSATION_HISTORY`, and `.modelChange` are present.
2. **Generalize Codex rich media / PDF projection (`cli/agent_convert.py` L460–473):**
   - Currently `pdf_results.project` and `rich_content.project` run **only** when `source_format == 'claude'`.
   - Extend `cli/agent_convert.py` so **every non-Codex source** (`claude`, `antigravity`, `loom`, `cursor-ide`, `pi`, `opencode`, `hermes`, `gais`) targeting `codex` runs `pdf_results.project` + `rich_content.project`:
     - Keep `claude_results.recover` Claude-only.
     - Keep `source_format == 'codex'` entering the core directly (never through a full `loom` archive — preserving the `CLAUDE.md` compaction invariant!).
     - Ensure `antigravity` active-context slicing runs BEFORE the intermediate `loom` archive (or via a core active-export flag) so pre-checkpoint Antigravity history is never inflated into the archive.
   - Confirm `rich_content.image_item` and `LoomOps/Conversion.lean`'s `codexImageLocatorValid` / `hasCodexUnexportableMedia` align on `image` vs `image/{png,jpeg,gif,webp}`.

### Step 2 — THE-249 (2/5): Register `Format.antigravity` in Lean core & synthetic fixtures
*No blockers; parallel with THE-248.*

1. **Create synthetic fixtures under `testdata/antigravity/`** (zero private content):
   - `basic-tools.jsonl` — `USER_INPUT` with `<USER_REQUEST>`/`<ADDITIONAL_METADATA>`/`<USER_SETTINGS_CHANGE>`, `PLANNER_RESPONSE` (`thinking`, parallel `tool_calls`, `model`, usage), `GENERIC` + `RUN_COMMAND` (`exit_code`) + `VIEW_FILE` results.
   - `interleaved-system.jsonl` — `SYSTEM_MESSAGE` and `ERROR_MESSAGE` interleaved between `PLANNER_RESPONSE` and its `GENERIC` outputs.
   - `media-and-events.jsonl` — `file://` and bare absolute image/PDF URIs + `CONVERSATION_HISTORY` + unknown future step type.
   - `checkpoint-active.jsonl` — pre-checkpoint dialogue + `CHECKPOINT` (`# Resuming from a compaction...`) + post-checkpoint dialogue/tools.
   - `running-turn.jsonl` — trailing `PLANNER_RESPONSE` with `status: RUNNING` / incomplete `GENERIC` results + partial last JSONL line case.
2. **Register `.antigravity` across Lean core:**
   - `Loom/Provenance.lean` (`Format.antigravity`)
   - `Loom/Formats/Antigravity.lean` (storage, `.jsonlAppend`, dispositions, `toolNameMap`, `supports`, 168-file census claims)
   - `Loom/Formats.lean` (`supports`)
   - `LoomConvert/IRCodec.lean` (`formatToWireString` / `formatFromWireString` ↔ `"antigravity"`)
   - `LoomConvert/Wire.lean` (format round-trip list)
   - `LoomConvert/SourceVersion.lean` (`reviewedSourceVersion`, `sourceReviewName`)
   - `LoomOps/Refinement.lean` (`wfAntigravity` + `antigravity ⊑ pi`)
   - `LoomOps/Conversion.lean` (`piProviderAvailable`)

### Step 3 — THE-250 (3/5): Implement pure Lean Antigravity importer, detection & checkpoint slicing
*Blocked by: THE-249.*

1. **Create `LoomConvert/Antigravity.lean` and export from `LoomConvert.lean`:**
   - `importAntigravity (text : String) : Except String Transcript` (full stream for `loom` archive).
   - `importAntigravityActive (text : String) : Except String Transcript` (latest `CHECKPOINT` + post-checkpoint records for continuation targets).
   - Implement `<USER_REQUEST>` unwrapping, `<USER_SETTINGS_CHANGE>` translation, and `<ADDITIONAL_METADATA>` archiving into `origin.extras.antigravityRaw`.
   - Implement positional `PLANNER_RESPONSE.tool_calls` ↔ `MODEL` result step pairing (`GENERIC`, `VIEW_FILE`, `RUN_COMMAND`, `LIST_DIRECTORY`, `CODE_ACTION`), ignoring interleaved non-model steps (`SYSTEM_MESSAGE`, `ERROR_MESSAGE`, `CHECKPOINT`, `CONVERSATION_HISTORY`).
   - Derive `ErrorSignal` strictly from recorded `exit_code`, `status == "ERROR"`, non-empty `error`, or structured command exit lines — never speculative text heuristics.
   - Preserve `media[]` on `USER_INPUT` and `GENERIC` as `.media` blocks.
2. **Format detection & CLI dispatch:**
   - Add `looksLikeAntigravityRecord` to `detectFormat` in `LoomConvert/Cli/Formats.lean`.
   - Wire `"antigravity"` into `formatByCliName?`, `importByFormat`, `explicitSourceName`, and `importSourceText` (active-context for continuation targets, full stream for `loom`) in `LoomConvert/Cli/Formats.lean` and `LoomConvert/Main.lean`.
3. **Compile-time `native_decide` pins:**
   - Zero `violations`, interleaved pairing, `<USER_REQUEST>` unwrapping, active checkpoint slicing (`codex`/`claude` vs `loom`), and non-ambiguous `detectFormat`.

### Step 4 — THE-251 (4/5): Path-aware media inlining, catalog metadata, one-step `resolve()` & `--snapshot`
*Blocked by: THE-248, THE-250.*

1. **Path-aware media inlining** (keeping `importAntigravity` pure bytes-only):
   - Decode both `file://` URL-encoded URIs (`urlsplit` + `unquote`) and bare absolute paths.
   - Read local image bytes, detect/verify MIME from magic bytes (PNG/JPEG/GIF/WebP), inline as `data:<mime>;base64,...` while retaining original `uri` in metadata.
   - Route `application/pdf` attachments through `pdf_results.project` with originals retained.
   - Refuse or explicitly annotate unreadable/missing files — never silently drop media.
2. **Catalog metadata enrichment (`cli/antigravity.py` + `cli/agent_convert.py`):**
   - Auto-supply `--target-cwd` from `thread.workspaces[0]`, default Codex `--name` from `thread.title`, and source identity from `thread.id`.
3. **Unified one-step `resolve()` in `cli/agent_convert.py`:**
   - Accept Antigravity UUID (with optional `--surface {cli,desktop}` disambiguator), direct `transcript_full.jsonl` path, or unambiguous title/keyword query across `loom search` + `antigravity.find()`.
   - Fail clearly when a matched thread has no local JSONL transcript (`thread.transcript is None`).
4. **Live-session `--snapshot` for Antigravity (`cli/agent_convert.py`):**
   - Add `'antigravity'` to `SNAPSHOT_FORMATS`.
   - Trim partial trailing JSON lines and drop any trailing `PLANNER_RESPONSE` whose `tool_calls` lack complete `DONE` model-result steps (or any trailing `RUNNING`/`PENDING` record) without inventing results.
5. **Audit:** Confirm `audit_source_tools` validates Antigravity → Codex native calls, outputs, inlined images, and latest user/assistant dialogue.

### Step 5 — THE-252 (5/5): Verification, conversion matrix, `LoomRequirements` & CLI reinstall
*Blocked by: THE-251.*

1. Update `docs/conversion-matrix.md` (`routes` table + `What to supply`), `README.md`, `CHANGELOG.md` (`Unreleased`), and sync `skills/agent-session-converter/SKILL.md`.
2. Add synthetic end-to-end tests in `scripts/test-antigravity.py` and `scripts/test-agent-convert.py` covering `antigravity → codex` (including `--validation native`), `antigravity → claude`, `--snapshot`, checkpoint slicing, `file://` + bare-path images, and missing-image refusal.
3. Update `LoomRequirements/AgentConvert.lean` and `LoomRequirements/Proofs.lean`.
4. Run full verification gates and reinstall:
   ```sh
   scripts/verify-local.sh
   python3 scripts/test-agent-convert.py --native
   python3 scripts/install-agent-convert.py --build
   ```
