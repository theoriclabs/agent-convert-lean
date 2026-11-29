import Loom.Concepts

/-!
# Format — Antigravity

The CLI and desktop retain ordered steps in `transcript_full.jsonl`. The
conversation catalog is separate and supplies thread identity, title, and
workspace paths. The transcript has no recorded harness schema version.

The schema below follows the key-only census in
`docs/plans/antigravity-conversion.md` (168 local files, 22 with compaction).
-/

namespace Loom.Formats.Antigravity

def storage : String :=
  "~/.gemini/{antigravity-cli,antigravity}/brain/<conversation-id>/.system_generated/logs/transcript_full.jsonl"

def fileShape : FileShape := .jsonlAppend

inductive StepKind where
  | userInput
  | plannerResponse
  | generic
  | viewFile
  | runCommand
  | listDirectory
  | codeAction
  | checkpoint
  | systemMessage
  | errorMessage
  | conversationHistory
  | unrecognized (label : String)
  deriving Repr, DecidableEq

def stepKind (label : String) : StepKind :=
  match label with
  | "USER_INPUT" => .userInput
  | "PLANNER_RESPONSE" => .plannerResponse
  | "GENERIC" => .generic
  | "VIEW_FILE" => .viewFile
  | "RUN_COMMAND" => .runCommand
  | "LIST_DIRECTORY" => .listDirectory
  | "CODE_ACTION" => .codeAction
  | "CHECKPOINT" => .checkpoint
  | "SYSTEM_MESSAGE" => .systemMessage
  | "ERROR_MESSAGE" => .errorMessage
  | "CONVERSATION_HISTORY" => .conversationHistory
  | _ => .unrecognized label

def disposition : StepKind → Disposition
  | .userInput => .mapped "Payload.userMsg; source metadata remains in provenance"
  | .plannerResponse => .mapped "Payload.assistantMsg with text, thinking, and tool calls"
  | .generic | .viewFile | .runCommand | .listDirectory | .codeAction =>
      .conditional "Observed positional results become Payload.envMsg; other steps remain inert events"
  | .checkpoint => .mapped "Payload.compaction with unknownPrefix"
  | .systemMessage | .errorMessage | .conversationHistory =>
      .mapped "Payload.event with historical provenance"
  | .unrecognized _ => .mapped "Payload.event with the raw step"

def toolNameMap : List (String × CanonicalTool) := [
  ("read_file", .read), ("view_file", .read), ("run_command", .bash),
  ("edit_file", .edit), ("search_web", .webSearch), ("write_file", .write),
  ("write_to_file", .write), ("invoke_subagent", .agentSpawn)
]

def supports : Concept → Support
  | .identity => .approximate "catalog conversation UUID and step indexes; tools have no call ID"
  | .threading => .native
  | .time => .native
  | .roles => .native
  | .textContent => .native
  | .thinkingContent => .approximate "thinking text without provider signatures"
  | .toolLifecycle => .approximate "calls and results pair by order across intervening system steps"
  | .errorSignaling => .native
  | .compaction => .approximate "checkpoints provide a summary without exact retained entries"
  | .branching => .absent
  | .sidechains => .absent
  | .usage => .native
  | .environment => .approximate "model on planner steps; workspace from separate catalog metadata"
  | .metaEvents => .approximate "system events and settings changes have source-specific shapes"
  | .media => .native

def claims : List Claim := [
  { id := "antigravity-positional-tool-results"
    statement := "Tool calls contain name and args, with results appearing as ordered MODEL steps. System steps do not consume result positions."
    status := .confirmed "168-file census: 6,821 of 6,852 turns had exact positional pairing." },
  { id := "antigravity-checkpoints"
    statement := "CHECKPOINT records carry a compaction summary in content."
    status := .confirmed "168-file census: 65 checkpoints across 22 files." },
  { id := "antigravity-media-locators"
    statement := "Media references use file URIs or bare absolute paths."
    status := .confirmed "168-file census: 321 file URIs and nine bare absolute paths, with PNG, JPEG, and PDF MIME types." }
]

end Loom.Formats.Antigravity
