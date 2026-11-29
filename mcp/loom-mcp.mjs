#!/usr/bin/env node
/**
 * loom-mcp — a Model Context Protocol server exposing the `loom` binary as the
 * control plane for agent transcript operations: search, projection,
 * conversion, inspection, detection, and identity.
 *
 * Zero dependencies. Speaks newline-delimited JSON-RPC 2.0 over stdio. It
 * delegates session handoffs to agent-convert and raw operations to Loom.
 *
 * Binary resolution: $LOOM_BIN, else ../.lake/build/bin/loom next to this file,
 * else `loom` on PATH.
 *
 * Register with an MCP client, e.g. Claude Code:
 *   claude mcp add loom -- node /abs/path/to/agent-convert-lean/mcp/loom-mcp.mjs
 */

import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";

const HERE = dirname(fileURLToPath(import.meta.url));
const PROTOCOL_VERSION = "2024-11-05";
const SERVER_INFO = { name: "loom", version: "0.1.0" };

function resolveLoom() {
  if (process.env.LOOM_BIN) return process.env.LOOM_BIN;
  const local = join(HERE, "..", ".lake", "build", "bin", "loom");
  if (existsSync(local)) return local;
  return "loom";
}
const LOOM = resolveLoom();
const installedAgentConvert = join(homedir(), ".local", "bin", "agent-convert");
const AGENT_CONVERT = process.env.AGENT_CONVERT_BIN ||
  (existsSync(installedAgentConvert) ? installedAgentConvert : "agent-convert");

function run(executable, args) {
  return new Promise((resolve) => {
    execFile(
      executable,
      args,
      { maxBuffer: 256 * 1024 * 1024, encoding: "utf8" },
      (err, stdout, stderr) => {
        resolve({
          code: err && typeof err.code === "number" ? err.code : err ? 1 : 0,
          stdout: stdout ?? "",
          stderr: stderr || (err && typeof err.code !== "number" ? err.message : ""),
        });
      },
    );
  });
}

const runLoom = (args) => run(LOOM, args);
const runAgentConvert = (args) => run(AGENT_CONVERT,
  process.env.LOOM_BIN ? ["--core", process.env.LOOM_BIN, ...args] : args);

const HANDOFF_TARGETS = ["loom", "pi", "claude", "codex", "cursor-agent", "opencode"];
const LATEST_STORES = ["codex", "claude", "pi", "antigravity", "antigravity-cli", "antigravity-desktop"];
const ANTIGRAVITY_SURFACES = ["cli", "desktop"];

function antigravityCommand(dataDir) {
  return dataDir ? ["antigravity", "--data-dir", String(dataDir)] : ["antigravity"];
}

/** Delegate each tool to its CLI with explicit arguments. */
async function callLoom(tool, a = {}) {
  const flags = [];
  const opt = (name, val) => {
    if (val !== undefined && val !== null && val !== "") flags.push(name, String(val));
  };
  switch (tool) {
    case "agent_convert": {
      if (Boolean(a.input) === (a.latest === true)) {
        throw new Error("Supply either input or latest: true");
      }
      if (!HANDOFF_TARGETS.includes(a.target)) throw new Error("Unsupported or missing target");
      opt("--cwd", a.targetCwd);
      opt("--provider", a.targetProvider);
      opt("--model", a.targetModel);
      opt("--session-id", a.targetSessionId);
      opt("--name", a.name);
      opt("--surface", a.surface);
      opt("--store", a.store);
      opt("--validation", a.validation);
      if (a.latest === true) flags.push("--latest");
      if (a.snapshot === true) flags.push("--snapshot");
      if (a.install === true) flags.push("--install");
      if (a.withSubagents === true) flags.push("--with-subagents");
      if (a.allowEmptyDialogue === true) flags.push("--allow-empty-dialogue");
      if (a.json !== false) flags.push("--json");
      const positional = a.latest === true ? [a.target] : [String(a.input), a.target];
      if (a.output) positional.push(String(a.output));
      return runAgentConvert(["convert", ...flags, "--", ...positional]);
    }
    case "agent_find":
      if (!String(a.query ?? "").trim()) throw new Error("query is required");
      opt("--store", a.store);
      opt("--cwd", a.cwd);
      opt("--limit", a.limit);
      if (a.json !== false) flags.push("--json");
      return runAgentConvert(["find", ...flags, "--", String(a.query)]);
    case "antigravity_list":
      opt("--surface", a.surface);
      opt("--cwd", a.cwd);
      opt("--limit", a.limit);
      return runAgentConvert([...antigravityCommand(a.dataDir), "list", "--json", ...flags]);
    case "antigravity_show":
      if (!a.input) throw new Error("conversation UUID is required");
      opt("--surface", a.surface);
      opt("--tail", a.tail);
      return runAgentConvert([...antigravityCommand(a.dataDir), "show", "--json", ...flags, "--", String(a.input)]);
    case "loom_version":
      return runLoom(["version", "--json"]);
    case "loom_search": {
      if (!a.query || !String(a.query).trim()) throw new Error("query is required");
      opt("--store", a.store);
      opt("--role", a.role);
      opt("--cwd", a.cwd);
      opt("--limit", a.limit);
      // Default to JSON so the caller gets structured rows unless it opts out.
      if (a.json !== false) flags.push("--json");
      return runLoom(["search", String(a.query), ...flags]);
    }
    case "loom_text": {
      const inputs = Array.isArray(a.inputs) ? a.inputs : a.input ? [a.input] : [];
      if (inputs.length === 0) throw new Error("inputs (or input) is required");
      return runLoom(["text", ...inputs.map(String)]);
    }
    case "loom_detect": {
      if (!a.input) throw new Error("input is required");
      return runLoom(["detect", String(a.input), "--json"]);
    }
    case "loom_inspect": {
      if (!a.format) throw new Error("format is required");
      if (!a.input) throw new Error("input is required");
      if (a.json !== false) flags.push("--json");
      return runLoom(["inspect", String(a.format), String(a.input), ...flags]);
    }
    case "loom_convert": {
      if (!a.input) throw new Error("input (session id or path) is required");
      if (!a.target) throw new Error("target is required");
      opt("--target-cwd", a.targetCwd);
      opt("--target-provider", a.targetProvider);
      opt("--target-model", a.targetModel);
      opt("--target-session-id", a.targetSessionId);
      opt("--target-timestamp", a.targetTimestamp);
      if (a.json !== false) flags.push("--json");
      const positional = ["convert", String(a.input), String(a.target)];
      if (a.output) positional.push(String(a.output));
      return runLoom([...positional, ...flags]);
    }
    default:
      throw new Error(`unknown tool: ${tool}`);
  }
}

const TOOLS = [
  {
    name: "agent_convert",
    description: "Convert an agent session with the installed CLI. Supports checked Codex and Claude installation, attachments, validation, snapshots, and Antigravity discovery. Codex and Claude install to their native stores when output is omitted.",
    inputSchema: {
      type: "object",
      properties: {
        input: { type: "string", description: "Session ID, transcript path, or unique search query." },
        latest: { type: "boolean", description: "Select the newest session in the workspace." },
        store: { type: "string", enum: LATEST_STORES, description: "Scope latest selection to a source store." },
        target: { type: "string", enum: HANDOFF_TARGETS },
        output: { type: "string", description: "Export to this file." },
        targetCwd: { type: "string", description: "Target workspace. Also filters latest selection." },
        targetProvider: { type: "string" },
        targetModel: { type: "string" },
        targetSessionId: { type: "string" },
        name: { type: "string", description: "Name for a native Codex installation." },
        surface: { type: "string", enum: ANTIGRAVITY_SURFACES },
        validation: { type: "string", enum: ["native", "fast", "artifact"] },
        snapshot: { type: "boolean", description: "Capture a session's completed prefix." },
        install: { type: "boolean", description: "Install in Codex in addition to exporting." },
        withSubagents: { type: "boolean" },
        allowEmptyDialogue: { type: "boolean" },
        json: { type: "boolean", description: "Emit a conversion receipt (default true)." },
      },
      required: ["target"],
    },
  },
  {
    name: "agent_find",
    description: "Search native stores and the Antigravity CLI and desktop catalog from agent-convert.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string" },
        store: { type: "string", enum: [...LATEST_STORES, "cursor-agent", "hermes"] },
        cwd: { type: "string" },
        limit: { type: "integer", minimum: 1 },
        json: { type: "boolean" },
      },
      required: ["query"],
    },
  },
  {
    name: "antigravity_list",
    description: "List recent Antigravity conversations with UUIDs, surfaces, workspaces, and transcript paths.",
    inputSchema: {
      type: "object",
      properties: {
        dataDir: { type: "string", description: "Antigravity data directory override." },
        surface: { type: "string", enum: ANTIGRAVITY_SURFACES },
        cwd: { type: "string" },
        limit: { type: "integer", minimum: 1 },
      },
    },
  },
  {
    name: "antigravity_show",
    description: "Inspect an Antigravity conversation and optionally read its recent dialogue.",
    inputSchema: {
      type: "object",
      properties: {
        dataDir: { type: "string", description: "Antigravity data directory override." },
        input: { type: "string", description: "Full conversation UUID." },
        surface: { type: "string", enum: ANTIGRAVITY_SURFACES },
        tail: { type: "integer", minimum: 0 },
      },
      required: ["input"],
    },
  },
  {
    name: "loom_search",
    description:
      "Search agent transcripts across every local store (codex, claude, pi, cursor-agent, hermes). Case-insensitive AND-of-tokens over the canonical IR projection. Returns JSON rows: {store, file, role, index, snippet}. Scope with store/limit for speed.",
    inputSchema: {
      type: "object",
      properties: {
        query: { type: "string", description: "Whitespace-separated tokens; every token must appear." },
        store: { type: "string", enum: ["codex", "claude", "pi", "cursor-agent", "hermes"], description: "Restrict to one harness." },
        role: { type: "string", enum: ["user", "assistant", "toolResult"], description: "Restrict to one role." },
        cwd: { type: "string", description: "Only sessions whose recorded cwd contains this substring." },
        limit: { type: "integer", description: "Max hits (default 200)." },
        json: { type: "boolean", description: "Structured rows (default true)." },
      },
      required: ["query"],
    },
  },
  {
    name: "loom_text",
    description:
      "Project one or more sessions (by id or path) to JSON search rows: a session header row plus one entry row per IR entry {role, index, ms, iso, tools, text}. Failures are isolated per input.",
    inputSchema: {
      type: "object",
      properties: {
        inputs: { type: "array", items: { type: "string" }, description: "Session ids or file paths." },
        input: { type: "string", description: "A single session id or path (alternative to inputs)." },
      },
    },
  },
  {
    name: "loom_convert",
    description:
      "Raw Loom conversion for adapter inspection and explicit timestamps. Use agent_convert for a checked session handoff.",
    inputSchema: {
      type: "object",
      properties: {
        input: { type: "string", description: "Session id or source path." },
        target: { type: "string", enum: ["loom", "pi", "claude", "codex", "cursor-agent", "opencode"] },
        output: { type: "string", description: "Output path (optional)." },
        targetCwd: { type: "string" },
        targetProvider: { type: "string" },
        targetModel: { type: "string" },
        targetSessionId: { type: "string" },
        targetTimestamp: { type: "string" },
        json: { type: "boolean", description: "Emit a JSON result summary (default true)." },
      },
      required: ["input", "target"],
    },
  },
  {
    name: "loom_inspect",
    description: "Human/JSON review of one session: roles, threads, tool calls, losses. Requires the source format.",
    inputSchema: {
      type: "object",
      properties: {
        format: { type: "string", description: "Source format, including antigravity, cursor-ide, and loom." },
        input: { type: "string", description: "File path." },
        json: { type: "boolean", description: "JSON (default true)." },
      },
      required: ["format", "input"],
    },
  },
  {
    name: "loom_detect",
    description: "Detect the harness format of a transcript file from its bytes. Returns JSON.",
    inputSchema: {
      type: "object",
      properties: { input: { type: "string", description: "File path." } },
      required: ["input"],
    },
  },
  {
    name: "loom_version",
    description: "Report the loom core identity: engine, engineVersion, coreRevision, protocolVersion, wireSchemas.",
    inputSchema: { type: "object", properties: {} },
  },
];

// --- JSON-RPC plumbing over newline-delimited stdio -------------------------

function send(msg) {
  process.stdout.write(JSON.stringify(msg) + "\n");
}
function ok(id, result) {
  send({ jsonrpc: "2.0", id, result });
}
function fail(id, code, message) {
  send({ jsonrpc: "2.0", id, error: { code, message } });
}

async function handle(msg) {
  const { id, method, params } = msg;
  const isNotification = id === undefined || id === null;
  try {
    switch (method) {
      case "initialize":
        return ok(id, {
          protocolVersion: PROTOCOL_VERSION,
          capabilities: { tools: {} },
          serverInfo: SERVER_INFO,
        });
      case "notifications/initialized":
        return; // notification, no response
      case "ping":
        return ok(id, {});
      case "tools/list":
        return ok(id, { tools: TOOLS });
      case "tools/call": {
        const name = params?.name;
        const args = params?.arguments ?? {};
        let res;
        try {
          res = await callLoom(name, args);
        } catch (e) {
          return ok(id, {
            content: [{ type: "text", text: `error: ${e.message}` }],
            isError: true,
          });
        }
        const body = res.stdout.trim() || res.stderr.trim() || "(no output)";
        const text = res.code === 0 ? body : `exit ${res.code}\n${res.stderr.trim() || body}`;
        return ok(id, { content: [{ type: "text", text }], isError: res.code !== 0 });
      }
      default:
        if (isNotification) return;
        return fail(id, -32601, `method not found: ${method}`);
    }
  } catch (e) {
    if (!isNotification) fail(id, -32603, `internal error: ${e.message}`);
  }
}

let pending = 0;
let closed = false;
const maybeExit = () => {
  if (closed && pending === 0) process.exit(0);
};

const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let msg;
  try {
    msg = JSON.parse(trimmed);
  } catch {
    return; // ignore non-JSON lines
  }
  pending += 1;
  Promise.resolve(handle(msg)).finally(() => {
    pending -= 1;
    maybeExit();
  });
});
// Don't kill in-flight tool calls on EOF; drain them, then exit.
rl.on("close", () => {
  closed = true;
  maybeExit();
});
