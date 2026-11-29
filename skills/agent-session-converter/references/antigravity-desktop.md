# Antigravity native controls

Conversion uses `agent-convert convert`. Use this reference when the user wants
to inspect, resume, or send a follow-up in Antigravity itself.

Use `agent-convert antigravity list --json` or
`agent-convert find "keywords" --store antigravity --json` to identify the UUID
and surface. `agent-convert antigravity show <id> --surface <cli|desktop>
--tail 6 --json` reads recent dialogue. `agent-convert antigravity transcript
<id> --surface <cli|desktop>` prints the recorded JSONL log when available.

## CLI

`agent-convert antigravity resume <id> --surface cli` prints the native command.
Add `--launch` in an interactive terminal when the user asks to open the thread.
For a requested follow-up, use `agent-convert antigravity send <id> --surface cli
--prompt-file <path>` or `--prompt <text>` and wait for the reply.

For a subagent, resume the plan's `rootId` and use `/agents` to inspect the named
subagent. Send to that subagent from the interactive client using its `@`
mention. To import a desktop thread into Antigravity CLI, select it in the
**Other** tab of `agy`'s `/resume` picker and use the resulting CLI copy's UUID.

## Desktop

`agent-convert antigravity resume <id> --surface desktop --json` returns the
picker shortcut, search text, UUID, and workspace. Use computer control when
available. Find the thread in the conversation picker and compare its title,
workspace, and preview before selecting it. Verify the UUID in the local
`/c/<uuid>` route when exposed. For a requested follow-up, use **Message input**
in the verified thread and submit after confirming the prompt matches the
request. If computer control is unavailable, provide the printed picker handoff.

If the resume plan has `subagents`, start in `rootId` and follow the subagent
entries in order. Open **Overview → Subagents** and choose the `agentLabel`.
The reviewed app exposes the active subagent as
`tab=subagent_convo__<uuid>` in the conversation URL. Verify the UUID and use
the side-panel composer for that subagent. The main composer addresses the
parent conversation.
