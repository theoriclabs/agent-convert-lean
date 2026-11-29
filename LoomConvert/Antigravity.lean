import Loom.Formats.Antigravity
import Loom.Temporal
import Loom.WellFormed
import LoomConvert.Json

/-!
# Antigravity CLI and desktop transcript importer

Both surfaces record a linear sequence of steps. Tool calls have no native
identifier, so model result steps consume positional slots in the preceding
planner response. The catalog and attachment files are separate from this
pure JSONL decoder.
-/

namespace LoomConvert
open Loom
open Lean (Json)
open Loom.Formats.Antigravity (StepKind stepKind toolNameMap)

private structure AntigravityStep where
  line : Nat
  label : String
  raw : Json

private def AntigravityStep.loc (step : AntigravityStep) : String :=
  s!"line {step.line}"

private def AntigravityStep.kind (step : AntigravityStep) : StepKind :=
  stepKind step.label

private def AntigravityStep.status (step : AntigravityStep) : Option String :=
  ostr step.raw "status"

private def AntigravityStep.content (step : AntigravityStep) : String :=
  (ostr step.raw "content").getD ""

private def AntigravityStep.isCheckpoint (step : AntigravityStep) : Bool :=
  step.kind == .checkpoint && step.status == some "DONE" && !step.content.trimAscii.isEmpty

/-- The step index and a known discriminator distinguish this JSONL dialect
from other transcripts. Unknown steps may appear anywhere in its stream. -/
def looksLikeAntigravityRecord (raw : Json) : Bool :=
  (onat raw "step_index").isSome &&
    match stepKind ((ostr raw "type").getD "") with
    | .unrecognized _ => false
    | _ => true

private def antigravitySteps (text : String) : Except String (List AntigravityStep) := do
  let lines := (text.splitOn "\n").zipIdx.filter (fun (line, _) => !line.trimAscii.isEmpty)
  if lines.isEmpty then
    throw "empty Antigravity transcript"
  lines.mapM fun (line, index) => do
    let loc := s!"Antigravity line {index + 1}"
    let raw ← (Json.parse line).mapError (fun err => s!"{loc}: {err}")
    let label ← strField loc raw "type"
    unless (onat raw "step_index").isSome do
      throw s!"{loc}: expected nonnegative step_index"
    pure { line := index + 1, label, raw }

private def note (kind : AssumptionKind) (step : AntigravityStep) (detail : String) :
    ImportNote :=
  { kind, loc := some step.loc, detail }

private def textBlock (block : String → α) (text : String) : List α :=
  if text.isEmpty then [] else [block text]

private def antigravityMedia (step : AntigravityStep) : Except String (List UserBlock) :=
  match oobj step.raw "media" with
  | none | some .null => pure []
  | some raw => do
      let media ← arrJson (step.loc ++ ".media") raw
      parseJsonList (step.loc ++ ".media") media fun loc attachment => do
        let mime ← strField loc attachment "mime_type"
        let uri ← strField loc attachment "uri"
        if mime.isEmpty || uri.isEmpty then
          throw s!"{loc}: attachment requires a MIME type and a URI"
        pure (.media mime uri)

/-- Return a wrapper's interior and the text outside it. Match the last
closing delimiter so literal nested wrapper text in the request survives. -/
private def wrapped (tag text : String) : Option (String × String) := do
  let opening := s!"<{tag}>"
  let closing := s!"</{tag}>"
  let before :: rest@(_ :: _) := text.splitOn opening | none
  let after :: body@(_ :: _) := ((String.intercalate opening rest).splitOn closing).reverse | none
  pure (String.intercalate closing body.reverse, before ++ after)

private def requestBody (text : String) : String :=
  let text := if text.startsWith "\r\n" then (text.drop 2).toString
    else if text.startsWith "\n" then (text.drop 1).toString else text
  if text.endsWith "\r\n" then (text.dropEnd 2).toString
  else if text.endsWith "\n" then (text.dropEnd 1).toString else text

private def settingModelChange? (outsideRequest : String) : Option MetaEvent := do
  let (change, _) ← wrapped "USER_SETTINGS_CHANGE" outsideRequest
  let change := change.trimAscii.toString
  let marker ← ["The user changed setting `Model Selection` from ", "Model changed from "]
    |>.find? (fun marker => change.startsWith marker)
  let sentence := (((change.drop marker.length).toString.splitOn ". ").headD "").trimAscii.toString
  let sentence := if sentence.endsWith "." then (sentence.dropEnd 1).toString else sentence
  let [prev, next] := sentence.splitOn " to " | none
  guard (!prev.trimAscii.isEmpty && !next.trimAscii.isEmpty)
  pure (.modelChange (some prev.trimAscii.toString) (some next.trimAscii.toString))

private def userRequest (content : String) : String × String :=
  match wrapped "USER_REQUEST" content with
  | some (request, outside) => (requestBody request, outside)
  | none =>
      if content.trimAscii.toString.startsWith "<USER_SETTINGS_CHANGE>" ||
          content.trimAscii.toString.startsWith "<ADDITIONAL_METADATA>" ||
          content.trimAscii.toString.startsWith "<SKILL>" then
        ("", content)
      else (content, "")

private structure PendingAntigravityCall where
  entry : Nat
  block : Nat
  name : String

private def antigravityCalls (step : AntigravityStep) (entry startBlock : Nat) :
    Except String (List AssistantBlock × List PendingAntigravityCall × List ImportNote) := do
  let calls ← match oobj step.raw "tool_calls" with
    | none | some .null => pure #[]
    | some raw => arrJson (step.loc ++ ".tool_calls") raw
  let mut blocks := []
  let mut pending := []
  let mut notes := []
  for (call, index) in calls.toList.zipIdx do
    let loc := s!"{step.loc}.tool_calls[{index}]"
    let name ← strField loc call "name"
    if name.isEmpty then throw s!"{loc}: tool name is empty"
    let args ← match oobj call "args" with
      | some value@(.obj _) => pure value
      | none | some .null =>
          notes := note (.other "antigravity-no-tool-arguments") step
            s!"'{name}' recorded no arguments; used the target's empty argument object" :: notes
          pure (Json.mkObj [])
      | some _ => throw s!"{loc}: tool args must be an object or null"
    let canonical := (toolNameMap.find? (fun pair => pair.1 == name)).map Prod.snd
    if canonical.isSome then
      notes := note .toolNameMapped step s!"mapped Antigravity tool '{name}'" :: notes
    -- Original physical line and call position are stable across checkpoint slicing.
    let id := s!"call_antigravity_{step.line}_{index}"
    blocks := .toolCall { raw := name, canonical } args (some id) :: blocks
    pending := { entry, block := startBlock + index, name } :: pending
  unless pending.isEmpty do
    notes := note .idSynthesized step
      s!"assigned {calls.size} positional tool call IDs; Antigravity records no call ID" :: notes
  pure (blocks.reverse, pending.reverse, notes.reverse)

private def resultErrorPresent (step : AntigravityStep) : Bool :=
  (ostr step.raw "error").any (fun error => !error.trimAscii.isEmpty)

/-- The command runner wraps its status line in a timestamped header. A line
from command output or another tool's body is not runner status evidence. -/
private def runnerExitCode? (step : AntigravityStep) (name : String) : Option Int := do
  guard (step.kind == .runCommand || ["run_command", "command_status"].contains name)
  let created :: completed :: first :: rest := step.content.splitOn "\n" | none
  guard (created.startsWith "Created At: " && completed.startsWith "Completed At: ")
  let marker := "Command exited with code "
  let status ← if first.startsWith marker then pure first else do
    let lines := if first.startsWith "Created At: " then first :: rest else rest.drop 2
    let created :: completed :: status :: _ := lines | none
    guard (created.startsWith "Created At: " && completed.startsWith "Completed At: ")
    pure status
  guard (status.startsWith marker)
  let code := (status.drop marker.length).trimAscii.toString
  let code := if code.endsWith "." then (code.dropEnd 1).toString else code
  code.toInt?

private def toolError (step : AntigravityStep) (name : String) : ErrorSignal :=
  let exitCode := (step.raw.getObjVal? "exit_code" >>= Json.getInt?).toOption
  if exitCode.any (· != 0) then .native true
  else if step.status == some "ERROR" then .structured true "antigravity.status=ERROR"
  else if resultErrorPresent step then .structured true "antigravity.error"
  else if let some code := runnerExitCode? step name then
    .structured (code != 0) "antigravity.command-runner.exit-code"
  else if exitCode.isSome then .native false
  else .unrecorded

private def toolResultObserved (step : AntigravityStep) : Bool :=
  match step.status with
  | some "DONE" | some "ERROR" => true
  | some "RUNNING" =>
      -- A background-process launch can already have returned its tool
      -- output, independently of the process still running after that return.
      let line := ((step.content.splitOn "\n").drop 1).headD ""
      (step.content.startsWith "Created At: ") &&
        line.startsWith "Tool is running as a background task with task id:"
  | _ => false

private def pushEntry (entries : Array Entry) (step : AntigravityStep) (time : Time)
    (payload : Payload) (disposition : EntryDisposition := .native) : Array Entry :=
  entries.push {
    parent := if entries.isEmpty then none else some (entries.size - 1)
    time, payload, disposition
    origin := {
      format := .antigravity
      sourceRef := step.loc
      extras := some (Json.mkObj [("antigravityRaw", step.raw)]) } }

private def archivedStep (step : AntigravityStep) (labelPrefix := "antigravity.") : Payload :=
  .event (.custom (labelPrefix ++ step.label) step.raw)

private def importAntigravityMode (active : Bool) (text : String) :
    Except String Transcript := do
  let steps ← antigravitySteps text
  let checkpoints := steps.zipIdx.filter (fun (step, _) => step.isCheckpoint)
  let start := if active then (checkpoints.getLast?).map Prod.snd |>.getD 0 else 0
  let mut entries := #[]
  let mut pending := []
  let mut notes : Array ImportNote := #[]
  let mut model := none
  for step in steps.drop start do
    let time := (ostr step.raw "created_at").map recordedTimeFromIso8601 |>.getD .absent
    if (ostr step.raw "created_at").isSome && time == .absent then
      notes := notes.push (note (.other "antigravity-time-unparsed") step
        "created_at could not be represented as a recorded timestamp; exact value retained")
    match step.kind with
    | .userInput =>
        pending := []
        let (request, outside) := userRequest step.content
        let media ← antigravityMedia step
        let blocks := textBlock UserBlock.text request ++ media
        if let some change := settingModelChange? outside then
          entries := pushEntry entries step time (.event change) .historicalUnverified
        if !blocks.isEmpty then
          entries := pushEntry entries step time (.userMsg blocks)
        else
          entries := pushEntry entries step time (archivedStep step) .historicalUnverified
    | .plannerResponse =>
        let blocks := textBlock (fun value => AssistantBlock.thinking value none)
          ((ostr step.raw "thinking").getD "") ++ textBlock AssistantBlock.text step.content
        let (calls, newPending, callNotes) ← antigravityCalls step entries.size blocks.length
        pending := newPending
        notes := notes ++ callNotes.toArray
        model := (ostr step.raw "model").filter (!·.isEmpty) <|> model
        if (blocks ++ calls).isEmpty then
          entries := pushEntry entries step time (archivedStep step) .historicalUnverified
        else
          entries := pushEntry entries step time (.assistantMsg (blocks ++ calls))
    | .generic | .viewFile | .runCommand | .listDirectory | .codeAction =>
        if ostr step.raw "source" != some "MODEL" then
          entries := pushEntry entries step time (archivedStep step) .historicalUnverified
        else if let call :: remaining := pending then
          pending := remaining
          if toolResultObserved step then
            let media ← antigravityMedia step
            let content :=
              if step.content.isEmpty && resultErrorPresent step then
                textBlock UserBlock.text ((ostr step.raw "error").getD "")
              else if let some text := ostr step.raw "content" then
                if text.isEmpty && !media.isEmpty then [] else [.text text]
              else []
            let error := toolError step call.name
            if let .structured _ source := error then
              notes := notes.push (note .errorInferred step s!"derived tool error signal from {source}")
            entries := pushEntry entries step time
              (.envMsg [.toolResult (.resolved call.entry call.block)
                (content ++ media) error])
          else
            entries := pushEntry entries step time (archivedStep step) .historicalUnverified
        else
          notes := notes.push (note (.other "antigravity-unattributed-tool-result") step
            "model tool result had no preceding unconsumed call; retained as inert provenance")
          entries := pushEntry entries step time (archivedStep step "antigravity.unattributed.")
            .historicalUnverified
    | .checkpoint =>
        if step.isCheckpoint then
          entries := pushEntry entries step time
            (.compaction step.content .unknownPrefix (onat step.raw "input_tokens"))
        else
          entries := pushEntry entries step time (archivedStep step) .historicalUnverified
    | .systemMessage | .errorMessage | .conversationHistory | .unrecognized _ =>
        entries := pushEntry entries step time (archivedStep step) .historicalUnverified
  pure {
    threads := #[{ kind := .main }]
    entries
    activeLeaf := if entries.isEmpty then none else some (entries.size - 1)
    env := { model }
    importNotes := notes.toList
    origin := {
      format := .antigravity
      sourceRef := "transcript_full.jsonl"
      extras := some (Json.mkObj [
        ("active_context", .bool active),
        ("compaction_events", .num checkpoints.length)]) } }

/-- Decode the whole recorded stream for archival. -/
def importAntigravity (text : String) : Except String Transcript :=
  importAntigravityMode false text

/-- Start at the latest completed checkpoint, including its summary. -/
def importAntigravityActive (text : String) : Except String Transcript :=
  importAntigravityMode true text

private def basicFixturePreserved : Bool :=
  match importAntigravity (include_str "../testdata/antigravity/basic-tools.jsonl") with
  | .error _ => false
  | .ok t =>
      (violations t).isEmpty &&
        (match t.entries.toList.map (·.payload) with
        | Payload.event (.modelChange (some "fixture-model-old") (some "fixture-model-new")) ::
          Payload.userMsg [.text "Read the fixture and check the recorded command output."] :: _ => true
        | _ => false) &&
        t.entries.any (fun e => match e.payload with
          | .envMsg [.toolResult (.resolved 2 3) [.text "recorded command output"] (.native true)] =>
              true
          | _ => false)

example : basicFixturePreserved = true := by native_decide

private def interleavedFixturePreserved : Bool :=
  match importAntigravity (include_str "../testdata/antigravity/interleaved-system.jsonl") with
  | .error _ => false
  | .ok t =>
      (violations t).isEmpty &&
        (match t.entries[2]?.map (·.disposition), t.entries[4]?.map (·.disposition) with
        | some EntryDisposition.historicalUnverified, some EntryDisposition.historicalUnverified => true
        | _, _ => false) &&
        (match t.entries[3]?.map (·.payload), t.entries[5]?.map (·.payload) with
        | some (Payload.envMsg [.toolResult (.resolved 1 0) [.text "first result"] .unrecorded]),
          some (Payload.envMsg [.toolResult (.resolved 1 1) [.text "second result"]
            (.structured true "antigravity.status=ERROR")]) => true
        | _, _ => false)

example : interleavedFixturePreserved = true := by native_decide

private def resultEvidencePinned : Bool :=
  let header := "Created At: 2026-01-01T00:00:00Z\nCompleted At: 2026-01-01T00:00:01Z\n"
  let single := header ++ "Command exited with code 7.\nOutput:"
  let double := header ++ single
  let mkStep := fun content : String => {
    line := 1
    label := "GENERIC"
    raw := Json.mkObj [("content", Json.str content)] : AntigravityStep }
  toolError (mkStep double) "run_command" == .structured true "antigravity.command-runner.exit-code" &&
    toolError (mkStep single) "run_command" == .structured true "antigravity.command-runner.exit-code" &&
    toolError (mkStep (header ++ "Command exited with code 0.")) "run_command" ==
      .structured false "antigravity.command-runner.exit-code" &&
    toolError (mkStep single) "read_file" == .unrecorded &&
    toolError (mkStep "Command exited with code 7") "run_command" == .unrecorded

example : resultEvidencePinned = true := by native_decide

example : toolResultObserved {
    line := 1
    label := "GENERIC"
    raw := Json.mkObj [("status", .str "RUNNING"), ("content", .str
      ("Created At: 2026-01-01T00:00:00-08:00\n" ++
       "Tool is running as a background task with task id: fixture/1"))] } =
  true := by native_decide

end LoomConvert
