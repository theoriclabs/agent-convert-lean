#!/usr/bin/env node
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const repo = fileURLToPath(new URL("../", import.meta.url));
const scratch = mkdtempSync(join(tmpdir(), "loom-mcp-test-"));
const source = join(repo, "testdata/antigravity/basic-tools.jsonl");
const dataDir = join(scratch, "antigravity-data");
const id = "00000000-0000-4000-8000-000000000051";
const transcript = join(dataDir, "antigravity-cli", "brain", id, "transcript_full.jsonl");
const output = join(scratch, "converted.codex.jsonl");
try {
  mkdirSync(dirname(transcript), { recursive: true });
  copyFileSync(source, transcript);
  const launcher = join(scratch, "agent-convert");
  writeFileSync(launcher, '#!/bin/sh\nexec python3 "$MCP_TEST_AGENT_CONVERT_ENTRY" "$@"\n', { mode: 0o700 });
  const rpc = (id, method, params) => ({ jsonrpc: "2.0", id, method, params });
  const call = (id, name, args) => rpc(id, "tools/call", { name, arguments: args });
  const result = spawnSync(process.execPath, [join(repo, "mcp/loom-mcp.mjs")], {
    input: [
      rpc(1, "initialize", { protocolVersion: "2024-11-05" }),
      rpc(2, "tools/list"),
      call(3, "antigravity_list", { dataDir, surface: "cli" }),
      call(4, "antigravity_show", { dataDir, input: id, surface: "cli", tail: 1 }),
      call(5, "agent_convert", { input: source, target: "codex", targetCwd: scratch, output, validation: "artifact" }),
      call(6, "agent_convert", { input: source, target: "codex", latest: true }),
      call(7, "loom_detect", { input: source }),
    ].map((row) => JSON.stringify(row)).join("\n") + "\n",
    encoding: "utf8",
    env: {
      ...process.env,
      LOOM_BIN: resolve(process.env.LOOM_BIN || join(repo, ".lake/build/bin/loom")),
      AGENT_CONVERT_BIN: launcher,
      MCP_TEST_AGENT_CONVERT_ENTRY: join(repo, "cli/agent_convert.py"),
      CODEX_HOME: join(scratch, "codex-store"),
      TMPDIR: scratch,
    },
  });
  assert.equal(result.status, 0, result.stderr);
  const replies = new Map(result.stdout.trim().split("\n").map((row) => {
    const reply = JSON.parse(row);
    return [reply.id, reply.result];
  }));
  assert.equal(replies.get(1).protocolVersion, "2024-11-05");
  for (const name of ["agent_convert", "agent_find", "antigravity_list", "antigravity_show", "loom_convert"]) {
    assert.ok(replies.get(2).tools.some((tool) => tool.name === name), name);
  }
  function payload(id) {
    const reply = replies.get(id);
    assert.equal(reply.isError, false, reply.content[0].text);
    return JSON.parse(reply.content[0].text);
  }
  assert.equal(payload(3)[0].id, id);
  assert.equal(payload(4).dialogue.length, 1);
  const receipt = payload(5);
  assert.equal(receipt.sourceFormat, "antigravity");
  assert.equal(receipt.verification.validationMode, "artifact");
  assert.equal(receipt.conversion.toolResultsEmitted, 3);
  assert.ok(existsSync(output));
  assert.equal(replies.get(6).isError, true);
  assert.match(replies.get(6).content[0].text, /either input or latest/);
  assert.equal(payload(7).format, "antigravity");
  console.log("MCP stdio: checked conversion, Antigravity discovery, raw detection, and argument errors passed.");
} finally {
  rmSync(scratch, { recursive: true, force: true });
}
