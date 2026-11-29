#!/usr/bin/env python3
"""Session discovery, conversion, checked native publication, and handoff."""
import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import antigravity
import codex_native
import claude_results
import claude_cleanup
import pdf_results
import rich_content
import session_latest

VERSION = '0.1.0'
TARGETS = ('claude', 'codex', 'pi', 'cursor-agent', 'opencode', 'loom')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command, **kwargs):
    result = subprocess.run([str(x) for x in command], capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or f'Command exited {result.returncode}')
    for line in result.stderr.splitlines():
        if line:
            print(line, file=sys.stderr)
    return result.stdout


def json_document(text):
    for line in reversed(text.splitlines()):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError('Converter returned no JSON result')


def find_core(explicit=None):
    local = Path(__file__).resolve()
    chosen = explicit or os.environ.get('AGENT_CONVERT_CORE')
    if chosen:
        if not Path(chosen).is_file() or not os.access(chosen, os.X_OK):
            raise ValueError(f'Loom core is not executable: {chosen}')
        return Path(chosen).resolve()
    candidates = [
                  local.parent.parent / 'bin' / 'loom', local.parent.parent / '.lake/build/bin/loom',
                  shutil.which('loom')]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return Path(candidate).resolve()
    raise ValueError('Loom core is not installed. Run python3 scripts/install-agent-convert.py --build, or pass --core /path/to/loom')


def settings(path):
    """Read only root scalar settings; no credentials or unrelated configuration."""
    if not path.exists():
        return {}
    try:
        import tomllib
        value = tomllib.loads(path.read_text())
        return {key: value[key] for key in ('model', 'model_provider', 'model_context_window') if key in value}
    except ImportError:
        # Python 3.9 ships on macOS. These three root scalar TOML values need no
        # third-party parser; table/profile settings are deliberately excluded.
        value = {}
        for line in path.read_text().splitlines():
            if line.lstrip().startswith('['):
                break
            match = re.match(r'^\s*(model|model_provider|model_context_window)\s*=\s*(.*)$', line)
            if not match:
                continue
            raw = match[2].strip()
            if raw.startswith("'"):
                parsed = raw.split("'", 2)[1]
            else:
                try:
                    parsed, _ = json.JSONDecoder().raw_decode(raw)
                except ValueError:
                    continue
            value[match[1]] = parsed
        return value


def search(core, query, store=None, cwd=None, limit=20, *, invoke=run):
    command = [core, 'search', query, '--json', '--limit', str(limit)]
    if store:
        command += ['--store', store]
    if cwd:
        command += ['--cwd', cwd]
    output = invoke(command)
    return [json.loads(line) for line in output.splitlines() if line.startswith('{')]


def resolve(core, reference, surface=None, *, invoke=run):
    candidate = Path(reference).expanduser()
    if candidate.is_file():
        path = candidate.resolve()
        thread = None
        if path.name in antigravity.LOG_NAMES:
            root = antigravity.data_root().resolve()
            if path.is_relative_to(root):
                thread = antigravity.thread_for_path(path, antigravity.catalog(root))
        if thread and surface is not None and thread.surface != surface:
            raise ValueError(f'Antigravity transcript belongs to the {thread.surface} surface, not {surface}')
        return path, thread
    threads = antigravity.catalog(antigravity.data_root())
    if (ident := antigravity.thread_id(reference)) is not None:
        matches = [thread for thread in threads if thread.id == ident and surface in (None, thread.surface)]
        roots = [(Path.home() / '.claude/projects', f'{reference}.jsonl'),
                 (Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'sessions', f'*{reference}.jsonl'),
                 (Path.home() / '.pi/agent/sessions', f'*{reference}.jsonl')]
        paths = {path.resolve() for root, pattern in roots if surface is None and root.exists()
                 for path in root.rglob(pattern) if path.is_file()}
    else:
        store = f'antigravity-{surface}' if surface else None
        matches = [thread for thread, _ in antigravity.matching_threads(threads, reference, store, None, 200)]
        paths = {Path(hit['file']).resolve() for hit in search(core, reference, limit=200, invoke=invoke)} if surface is None else set()
    paths.difference_update(thread.transcript.resolve() for thread in matches if thread.transcript)
    count = len(matches) + len(paths)
    if count == 1:
        if paths:
            return paths.pop(), None
        thread = matches[0]
        if thread.transcript is None:
            raise ValueError(f'Antigravity {thread.surface} conversation {thread.id} has no local JSONL transcript')
        return thread.transcript.resolve(), thread
    if not count:
        raise ValueError(f'No session matches {reference!r}; provide a transcript path or use agent-convert find')
    choices = [str(path) for path in sorted(paths)] + [
        f'Antigravity {thread.surface} {thread.id}: {thread.title or thread.transcript or "no local transcript"}'
        for thread in matches]
    raise ValueError('Multiple sessions match; select a path or use --surface cli or --surface desktop '
                     'for Antigravity:\n' + '\n'.join(choices[:20]))


def resolve_conversion_source(core, args, *, invoke=run):
    if args.latest:
        workspace = Path(args.cwd or '.').expanduser().resolve()
        return session_latest.resolve(workspace, args.store, args.surface)
    source, thread = resolve(core, args.source, args.surface, invoke=invoke)
    return source, thread, 'antigravity' if thread else None


def audit_source_tools(transcript, rows, ledger):
    """Compare every native emitted call and result with the selected source IR."""
    calls, results = codex_native.history(rows)
    source_calls = {}
    source_results = {}
    for entry in transcript['entries']:
        if entry.get('disposition', 'native') != 'native':
            continue
        payload = entry['payload']
        if payload['type'] == 'assistantMsg':
            for block in payload['blocks']:
                if block['type'] == 'toolCall' and block.get('id'):
                    source_calls.setdefault(block['id'], []).append(block)
        elif payload['type'] == 'envMsg':
            for block in payload['blocks']:
                if block['type'] == 'toolResult' and block['call']['kind'] == 'resolved':
                    ref = block['call']
                    call = transcript['entries'][int(ref['entry'])]['payload']['blocks'][int(ref['block'])]
                    if call.get('id'):
                        source_results.setdefault(call['id'], []).append(block)
    mappings = {row.get('payload', {}).get('call_id'): row.get('_agent_convert_call_id', {}).get('source')
                for row in rows if row.get('_agent_convert_call_id')}
    antigravity_source = transcript['origin']['format'] == 'antigravity'
    if antigravity_source:
        expected_ids = source_calls.keys() & source_results.keys()
        emitted_ids = {mappings.get(call['call_id']) or call['call_id'] for call in calls}
        if emitted_ids != expected_ids:
            raise ValueError('Native Codex history did not retain every recorded Antigravity tool pair')
    for call in calls:
        source_id = mappings.get(call['call_id']) or call['call_id']
        originals = source_calls.get(source_id, [])
        if len(originals) != 1:
            raise ValueError(f'Native call does not uniquely identify a source call: {source_id}')
        original = originals[0]
        if call['type'] == 'custom_tool_call':
            arguments = {'patch' if call['name'] == 'apply_patch' else 'input': call['input']}
        else:
            arguments = call['arguments']
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
        if call.get('name') != original['name'] or arguments != original['arguments']:
            raise ValueError(f'Native call changed source name or arguments: {source_id}')
    for result in results:
        source_id = mappings.get(result['call_id']) or result['call_id']
        originals = source_results.get(source_id, [])
        if len(originals) != 1:
            raise ValueError(f'Native result does not uniquely identify a source result: {source_id}')
        original = originals[0]['content']
        output = result['output']
        actual = [{'type': 'input_text', 'text': output}] if isinstance(output, str) else output
        documents = {d['contentIndex']: d for d in ledger if d['callId'] == source_id}
        expected = []
        for index, block in enumerate(original):
            if index in documents:
                expected.extend(pdf_results.native_items(documents[index]))
            elif block['type'] == 'text':
                expected.append({'type': 'input_text', 'text': block['text']})
            elif block['type'] == 'media':
                expected.append(rich_content.image_item(block))
            elif block['type'] == 'unmodeled' and block.get('label') == 'tool_reference':
                expected.append(rich_content.structured_item(block))
            else:
                raise ValueError(f'No exact native projection for source result block: {source_id}')
        if actual != expected:
            raise ValueError(f'Native result changed source content or block order: {source_id}')
        if antigravity_source:
            marker = result.get('_agent_convert', {})
            error = dict(originals[0]['error'])
            if error['kind'] == 'unrecorded':
                matches = marker.get('kind') == 'tool_result_unrecorded'
            else:
                error['isError'] = error['isError'] == 'true'
                matches = marker.get('kind') == 'tool_result_error' and marker.get('error') == error
            if not matches:
                raise ValueError(f'Native result changed the recorded error signal: {source_id}')
    # Literal source prose is allowed; generated tool-carrier prose is not.
    literal = {block['text'] for entry in transcript['entries']
               if entry['payload']['type'] in ('userMsg', 'assistantMsg')
               for block in entry['payload']['blocks'] if block['type'] == 'text'}
    messages = [item for item in codex_native.replayed_items(rows) if item.get('type') == 'message']
    emitted_text = [(message.get('role'), block['text']) for message in messages
                    for block in message.get('content', []) if 'text' in block]
    for _, text in emitted_text:
        if text.startswith(('[Historical tool call', '[Historical tool result')) and text not in literal:
            raise ValueError('Generated tool-carrier prose appeared in model-facing dialogue')
    for role, target_role in (('userMsg', 'user'), ('assistantMsg', 'assistant')):
        latest = next((entry for entry in reversed(transcript['entries'])
                       if entry['payload']['type'] == role and
                       entry.get('disposition', 'native') == 'native' and
                       any(block['type'] == 'text' for block in entry['payload']['blocks'])), None)
        if latest:
            for block in latest['payload']['blocks']:
                if block['type'] == 'text' and (target_role, block['text']) not in emitted_text:
                    raise ValueError(f'Latest source {role} text was lost')
    return {'sourceArgumentsAndResults': True, 'latestDialogueRetained': True}


def unreplayable_reasoning(rows):
    """Reasoning items Responses accepts once but cannot chain from (unsupported_persisted_item_context)."""
    return sum(1 for row in rows if row.get('type') == 'response_item' and
               row.get('payload', {}).get('type') == 'reasoning' and not row['payload'].get('encrypted_content'))


def session_title(source):
    custom = None
    title = None
    try:
        for line in source.open():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get('type') == 'custom-title':
                custom = row.get('customTitle') or row.get('title')
            elif row.get('type') == 'ai-title':
                title = row.get('aiTitle') or row.get('title')
    except (OSError, UnicodeError):
        pass
    return custom or title or source.stem


SNAPSHOT_FORMATS = ('codex', 'claude', 'antigravity')


def complete_records(data, *, strict=False):
    """Complete JSONL records; a running writer may be partway through its final append."""
    lines = data.splitlines(keepends=True)
    records = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            if index != len(lines) - 1 or (strict and line.endswith(b'\n')):
                raise ValueError(f'Malformed source JSONL record at line {index + 1}') from None
            return records, True
        if not isinstance(row, dict):
            if strict or index != len(lines) - 1:
                raise ValueError(f'Expected a source JSONL object at line {index + 1}')
            return records, True
        records.append((row, line if line.endswith(b'\n') else line + b'\n'))
    return records, False


def tool_records(source_format, row):
    """Tool calls, results, and call names recorded by one source record."""
    if source_format == 'codex':
        payload = row.get('payload') or {}
        if row.get('type') != 'response_item':
            return (), (), {}
        if payload.get('type') in ('function_call', 'custom_tool_call'):
            return (payload.get('call_id'),), (), {payload.get('call_id'): payload.get('name')}
        if payload.get('type') in ('function_call_output', 'custom_tool_call_output'):
            return (), (payload.get('call_id'),), {}
        return (), (), {}
    content = (row.get('message') or {}).get('content')
    blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
    if row.get('type') == 'assistant':
        calls = [block for block in blocks if block.get('type') == 'tool_use']
        return tuple(b.get('id') for b in calls), (), {b.get('id'): b.get('name') for b in calls}
    if row.get('type') == 'user':
        return (), tuple(b.get('tool_use_id') for b in blocks if b.get('type') == 'tool_result'), {}
    return (), (), {}


def starts_turn(source_format, row):
    if source_format == 'codex':
        return row.get('type') == 'event_msg' and (row.get('payload') or {}).get('type') == 'task_started'
    if row.get('type') != 'user' or row.get('isMeta') or row.get('isSidechain'):
        return False
    content = (row.get('message') or {}).get('content')
    return isinstance(content, str) or (isinstance(content, list) and not any(
        isinstance(block, dict) and block.get('type') == 'tool_result' for block in content))


def snapshot_file(source_format, source, destination):
    """Write the longest complete prefix in which every current-turn tool call has its result.

    A running session usually ends inside a tool call. That call and every later
    record are left out; no result is invented for it. Earlier turns are copied
    unchanged, so their recorded outcomes keep their source representation.
    """
    if source_format == 'antigravity':
        records, partial = complete_records(antigravity.capture_log(source), strict=True)
        end, running = antigravity.pending_tail([row for row, _ in records])
        if not end:
            raise ValueError('Antigravity snapshot has no completed records')
        return publish_snapshot(destination, records, end, running, partial)
    records, partial = complete_records(source.read_bytes())
    start = max((i for i, (row, _) in enumerate(records) if starts_turn(source_format, row)), default=0)
    end = len(records)
    while True:
        resolved = {result for row, _ in records[start:end] for result in tool_records(source_format, row)[1]}
        pending = next((i for i in range(start, end)
                        if any(call not in resolved for call in tool_records(source_format, records[i][0])[0])), None)
        if pending is None:
            break
        end = pending
    recorded = {result for row, _ in records for result in tool_records(source_format, row)[1]}
    running = []
    for row, _ in records[end:]:
        calls, _, names = tool_records(source_format, row)
        running += [names.get(call) or 'tool' for call in calls if call not in recorded]
    return publish_snapshot(destination, records, end, running, partial)


def publish_snapshot(destination, records, end, running, partial):
    captured = b''.join(line for _, line in records[:end])
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb') as output:
        output.write(captured)
    return {'records': end, 'omittedRecords': len(records) - end, 'runningToolCalls': running,
            'partialRecordOmitted': partial,
            'sha256': hashlib.sha256(captured).hexdigest()}


def detect_source(core, source, directory, *, snapshot=False, invoke=run):
    def detect(path):
        detected = json_document(invoke([core, 'detect', path, '--json']))
        return detected.get('format') or detected.get('detectedFormat')

    try:
        return detect(source)
    except ValueError as error:
        if source.suffix != '.jsonl':
            raise
        try:
            records, partial = complete_records(source.read_bytes(), strict=True)
        except ValueError:
            raise error from None
        if not records or not partial:
            raise
        if not snapshot:
            raise ValueError(f'{error}. Use --snapshot to convert the complete JSONL records') from None
        probe = directory / 'detect-prefix.jsonl'
        probe.write_bytes(b''.join(line for _, line in records))
        return detect(probe)


def take_snapshot(source_format, source, directory):
    """Capture a possibly running session, with its Claude subagent sidecars, for conversion."""
    if source_format not in SNAPSHOT_FORMATS:
        raise ValueError(f'--snapshot supports Codex, Claude, and Antigravity sessions, not {source_format}')
    path = directory / source.name
    snapshot = snapshot_file(source_format, source, path)
    children = source.with_suffix('') / 'subagents'
    if source_format == 'claude' and children.is_dir():
        for child in sorted(children.iterdir()):
            copied = path.with_suffix('') / 'subagents' / child.name
            if child.suffix == '.jsonl':
                snapshot_file('claude', child, copied)
            elif child.is_file():
                copied.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, copied)
    snapshot['path'] = path
    return snapshot


def capture_if_requested(source, source_format, directory, args):
    if args.snapshot or (args.latest and source_format in SNAPSHOT_FORMATS):
        return take_snapshot(source_format, source, directory)
    return None


def snapshot_receipt(snapshot, source, initial_hash):
    public = {key: value for key, value in snapshot.items() if key != 'path'}
    public['sourceChangedDuringConversion'] = not source_matches(source, initial_hash)
    return public


def snapshot_line(snapshot):
    line = f"Snapshot: converted {snapshot['records']} completed records."
    if snapshot['omittedRecords']:
        running = sorted(set(snapshot['runningToolCalls']))
        line += f" Left out the last {snapshot['omittedRecords']} records of the turn in progress"
        line += f", from the running {', '.join(running)} call onward." if running else '.'
    if snapshot['partialRecordOmitted']:
        line += ' Left out a partially written final record.'
    return line + ' Later source activity is not included.'


def source_matches(source, initial_hash):
    try:
        return digest(source) == initial_hash
    except FileNotFoundError:
        return False


def capture_antigravity(source, directory, initial_hash):
    data = antigravity.capture_log(source, allow_partial=False)
    if hashlib.sha256(data).hexdigest() != initial_hash:
        raise ValueError('Antigravity source changed while capturing it. Use --snapshot to convert its completed records')
    captured = directory / source.name
    captured.write_bytes(data)
    return captured


def enrich_antigravity(transcript, source, thread):
    source_metadata = {}
    if thread:
        source_metadata.update(sourceSessionId=thread.id, sourceSurface=thread.surface)
        if thread.title:
            source_metadata['sourceTitle'] = thread.title
        if thread.workspaces:
            transcript['env']['cwd'] = thread.workspaces[0]
    elif source.name in antigravity.LOG_NAMES:
        if (ident := antigravity.thread_id(antigravity.conversation_directory(source).name)) is not None:
            source_metadata['sourceSessionId'] = ident
    if 'sourceSessionId' in source_metadata:
        transcript['env']['sessionId'] = source_metadata['sourceSessionId']
        transcript['origin']['rawId'] = source_metadata['sourceSessionId']
    if source_metadata:
        transcript['origin'].setdefault('extras', {})['antigravitySource'] = source_metadata.copy()
    uris, unavailable = antigravity.inline_media(transcript)
    source_metadata['sourceLocalAttachments'] = len(uris)
    if uris:
        source_metadata['sourceAttachmentUris'] = uris
    if unavailable:
        source_metadata['sourceUnavailableAttachments'] = unavailable
    return source_metadata


def prepare_source(core, captured, target, archive, candidate, options, expected, invoke):
    command = [core, 'convert', captured, target]
    if candidate is not None:
        command.append(candidate)
    command += ['--prepare-source', archive, '--json', *options]
    if expected:
        command += ['--expect-source', expected]
    try:
        return json_document(invoke(command))
    except ValueError as error:
        # Older loom.cli.v1 binaries recognize convert but lack staged preparation.
        if not str(error).startswith('invocation error: unknown or incomplete option: --prepare-source\n'):
            raise
        return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version='agent-convert ' + VERSION)
    parser.add_argument('--core', help='Path to a Loom conversion core')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('version', help='CLI and core identity')
    sub.add_parser('doctor', help='Check installed converter and native tools')
    find = sub.add_parser('find', help='Find sessions by words in their messages')
    find.add_argument('query')
    find.add_argument('--store', help='Limit to one harness or use antigravity, antigravity-cli, or antigravity-desktop')
    find.add_argument('--cwd')
    find.add_argument('--limit', type=int, default=20)
    find.add_argument('--json', action='store_true')
    antigravity.add_commands(sub.add_parser('antigravity', help='Find and resume Antigravity conversations'))
    convert = sub.add_parser('convert', help='Convert a session; installs Codex or Claude when output is omitted',
                             usage='%(prog)s [options] SOURCE TARGET [OUTPUT]\n'
                                   '       %(prog)s --latest [options] TARGET [OUTPUT]')
    convert.add_argument('source', nargs='?', help='Session ID, transcript path, or unambiguous search query')
    convert.add_argument('--latest', action='store_true',
                         help='Use the most recently updated session in this workspace and snapshot live formats')
    convert.add_argument('--store', choices=session_latest.STORES, help='Restrict --latest to a source session store')
    convert.add_argument('--surface', choices=antigravity.STORES, help='Restrict Antigravity lookup to the CLI or desktop store')
    convert.add_argument('target', nargs='?', help='Destination harness: ' + ', '.join(TARGETS))
    convert.add_argument('output', nargs='?', type=Path)
    convert.add_argument('--install', action='store_true', help='Install a Codex conversion even with an output path')
    convert.add_argument('--model')
    convert.add_argument('--provider')
    convert.add_argument('--cwd')
    convert.add_argument('--session-id')
    convert.add_argument('--name', help='Name for the installed Codex session')
    convert.add_argument('--codex', default='codex', help='Codex executable for native validation')
    convert.add_argument('--codex-home', type=Path,
                         default=Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))))
    convert.add_argument('--validation', choices=tuple(codex_native.VALIDATION_LABELS), default='native',
                         help='Codex checks: native request serialization (default), fast runtime loading, or artifact only')
    convert.add_argument('--with-subagents', action='store_true')
    convert.add_argument('--allow-empty-dialogue', action='store_true')
    convert.add_argument('--json', action='store_true', help='Emit one machine-readable receipt')
    convert.add_argument('--snapshot', action='store_true',
                         help='Convert a session that may still be running: use the records completed so far, '
                              'leaving out a tool call still in progress and everything after it')
    convert.add_argument('--keep-work', action='store_true', help='Retain intermediate conversion files on success')
    args = parser.parse_args(argv)
    if args.command == 'convert':
        if args.latest:
            if args.output is not None:
                convert.error('--latest takes TARGET and optional OUTPUT, without a source reference')
            args.source, args.target, args.output = None, args.source, Path(args.target) if args.target else None
            if args.cwd is not None:
                args.cwd = str(Path(args.cwd).expanduser().resolve())
        elif args.store:
            convert.error('--store requires --latest')
        elif args.source is None:
            convert.error('a source reference or --latest is required')
        if args.target not in TARGETS:
            convert.error('specify one target: ' + ', '.join(TARGETS))
    return args


def convert(core, args):
    started = time.monotonic()
    core_elapsed = 0
    core_processes = 0

    def invoke(command, **kwargs):
        nonlocal core_elapsed, core_processes
        invocation_started = time.monotonic()
        core_processes += 1
        try:
            return run(command, **kwargs)
        finally:
            core_elapsed += time.monotonic() - invocation_started

    def timings():
        return {'totalMs': round((time.monotonic() - started) * 1000),
                'loomMs': round(core_elapsed * 1000), 'loomProcesses': core_processes}

    if args.output and args.output.expanduser().exists():
        raise ValueError(f'Output already exists: {args.output}')
    if args.install and args.target != 'codex':
        raise ValueError('--install currently applies to Codex; omit output to install Claude')
    if args.output is None and args.target not in ('codex', 'claude'):
        raise ValueError(f'{args.target} requires an output path; native installation is supported for Codex and Claude')
    if args.target == 'codex':
        codex_native.preflight(args.codex, args.validation)
    source, thread, source_format = resolve_conversion_source(core, args, invoke=invoke)
    initial_hash = digest(source)
    directory = Path(tempfile.mkdtemp(prefix='agent-convert-'))
    successful = False
    try:
        if args.snapshot and source_format is None:
            source_format = detect_source(core, source, directory, snapshot=True, invoke=invoke)
        snapshot = capture_if_requested(source, source_format, directory / 'snapshot', args)
        captured = snapshot['path'] if snapshot else source
        if source_format == 'antigravity' and snapshot is None:
            captured = capture_antigravity(source, directory, initial_hash)
        session_id = args.session_id
        if session_id is None:
            identifier = uuid.uuid4()
            session_id = f'ses_{identifier.hex}' if args.target == 'opencode' else str(identifier)
        options = ['--target-session-id', session_id]
        if args.with_subagents:
            options += ['--with-subagents']
        if args.allow_empty_dialogue:
            options += ['--allow-empty-dialogue']
        target_cwd = args.cwd or (thread.workspaces[0] if thread and thread.workspaces else None)
        for flag, value in (('--target-model', args.model), ('--target-provider', args.provider), ('--target-cwd', target_cwd)):
            if value:
                options += [flag, value]
        install_claude = args.target == 'claude' and args.output is None
        if install_claude:
            projects = Path(os.environ.get('CLAUDE_PROJECTS', str(Path.home() / '.claude/projects')))
            # Refuse a reused ID before delegating to the core’s native installer.
            if str(uuid.UUID(session_id)) != session_id.lower():
                raise ValueError('Claude target session ID must be a canonical UUID')
            existing = next(projects.rglob(session_id + '.jsonl'), None) if projects.exists() else None
            if existing is not None:
                raise ValueError(f'Claude session ID already exists: {existing}')
            if snapshot is None and not source_matches(source, initial_hash):
                raise ValueError('Source changed during conversion. Use --snapshot to convert its completed records')
        configured = settings(args.codex_home / 'config.toml') if args.target == 'codex' else {}
        if args.target == 'codex':
            if not args.model and configured.get('model'):
                options += ['--target-model', configured['model']]
            if not args.provider:
                options += ['--target-provider', configured.get('model_provider', 'openai')]
        archive = directory / 'source.loom.json'
        candidate = None if install_claude else directory / 'converted.jsonl'
        try:
            summary = prepare_source(core, captured, args.target, archive, candidate, options, source_format, invoke)
        except ValueError as error:
            if snapshot is None and source.suffix == '.jsonl' and 'cannot detect source format' in str(error):
                try:
                    records, partial = complete_records(source.read_bytes(), strict=True)
                except ValueError:
                    raise error from None
                if records and partial:
                    raise ValueError(f'{error}. Use --snapshot to convert the complete JSONL records') from None
            raise
        if summary is None:
            # A previous loom.cli.v1 build can use the established explicit conversion path.
            detected_format = detect_source(core, captured, directory, invoke=invoke)
            if source_format and source_format != detected_format:
                raise ValueError(f'Expected source format {source_format}, detected {detected_format}')
            source_format = detected_format
            if source_format == 'antigravity':
                if snapshot is None and captured == source:
                    captured = capture_antigravity(source, directory, initial_hash)
                archive_options = ['--active-context'] if args.target != 'loom' else []
                invoke([core, 'convert', 'antigravity', 'loom', captured, archive] + archive_options)
            elif args.target == 'codex' and source_format != 'codex':
                subagents = '--with-subagents' if args.with_subagents else '--no-subagents'
                invoke([core, 'convert', captured, 'loom', archive, subagents])
        else:
            source_format = summary['from']

        transcript = None
        ledger = []
        rich_ledger = []
        recovered_results = []
        source_metadata = {}
        conversion_source = captured
        if archive.is_file():
            transcript = json.loads(archive.read_text())
            conversion_source = archive
            if source_format == 'antigravity':
                source_metadata = enrich_antigravity(transcript, source, thread)
                if args.target != 'loom' and target_cwd is None:
                    options += ['--target-cwd', str(Path.cwd())]
                archive.write_text(json.dumps(transcript, ensure_ascii=False), encoding='utf-8')
            if args.target == 'codex':
                if source_format == 'claude':
                    transcript, recovered_results = claude_results.recover(core, captured, transcript, directory, invoke)
                prepared, ledger = pdf_results.project(transcript, directory / 'attachments')
                prepared, rich_ledger = rich_content.project(prepared)
                if ledger or rich_ledger or recovered_results:
                    conversion_source = directory / 'prepared.loom.json'
                    conversion_source.write_text(json.dumps(prepared, ensure_ascii=False))
            summary = None
        if summary is None:
            command = [core, 'convert', conversion_source, args.target]
            if candidate is not None:
                command.append(candidate)
            if install_claude and snapshot is None and not source_matches(source, initial_hash):
                raise ValueError('Source changed during conversion. Use --snapshot to convert its completed records')
            summary = json_document(invoke(command + ['--json', *options]))

        if install_claude:
            installed_path = Path(summary['output'])
            quiet_reasoning = claude_cleanup.clean_file(
                installed_path, render_tool_wrappers=source_format != 'antigravity')
            if snapshot is None and not source_matches(source, initial_hash):
                raise ValueError(f'Source changed during conversion; installed snapshot: {installed_path}. '
                                 'The session is probably still running; use --snapshot to convert its completed records')
            cwd = summary.get('targetCwd') or summary.get('cwd')
            receipt = {'cliVersion': VERSION, 'source': str(source), 'target': 'claude',
                       'sourceFormat': source_format, **source_metadata,
                       'sessionId': session_id, 'conversion': summary, 'core': summary.get('core'),
                       'reasoningRecordsMovedToMetadata': quiet_reasoning,
                       'sourceSnapshotSha256': snapshot['sha256'] if snapshot else initial_hash,
                       'outputSha256': digest(installed_path),
                       'resumeCommand': 'cd ' + shlex.quote(cwd) + ' && ' + shlex.join(['claude', '--resume', session_id]),
                       'timing': timings()}
            if snapshot:
                receipt['snapshot'] = snapshot_receipt(snapshot, source, initial_hash)
            with Path(str(installed_path) + '.conversion.json').open('x') as stream:
                json.dump(receipt, stream, indent=2)
            if args.json:
                print(json.dumps(receipt))
            else:
                print('Output: ' + str(installed_path))
                if snapshot:
                    print(snapshot_line(snapshot))
                print(receipt['resumeCommand'])
            successful = True
            return
        receipt = {'cliVersion': VERSION, 'source': str(source),
                   'sourceSha256': snapshot['sha256'] if snapshot else initial_hash,
                   'sourceFormat': source_format, 'target': args.target, 'sessionId': session_id,
                   'core': summary.get('core') or json_document(invoke([core, 'version', '--json'])),
                   'conversion': summary,
                   'recoveredResults': len(recovered_results),
                   'sourceImages': sum(r['kind'] == 'image' for r in rich_ledger),
                   'peerMessages': sum(r['kind'] == 'peer' for r in rich_ledger),
                   'structuredToolReferences': sum(r['kind'] == 'tool_reference' for r in rich_ledger),
                   'pdfDocuments': len(ledger), 'pdfPages': sum(len(d['pageFiles']) for d in ledger),
                   'verification': {'liveModelRecall': False}}
        receipt.update(source_metadata)
        if args.target == 'codex':
            rows = [json.loads(line) for line in candidate.read_text().splitlines() if line.strip()]
            pdf_results.attach(rows, ledger)
            rich_content.attach(rows, rich_ledger)
            claude_results.attach(rows, recovered_results)
            rows = rich_content.refresh_display_twins(rows, [record['marker'] for record in ledger + rich_ledger])
            calls, results = codex_native.history(rows)
            if len(calls) != summary['toolCallsEmittedNative'] or len(results) != summary['toolResultsEmitted']:
                raise ValueError('Native history counts disagree with converter summary')
            unreplayable = unreplayable_reasoning(rows)
            if unreplayable:
                raise ValueError(f'{unreplayable} Codex reasoning items lack OpenAI encrypted_content; Responses refuses '
                                 'to continue such a session after its first tool call (issue #30). Update the Loom core')
            if transcript is not None:
                receipt['verification'].update(audit_source_tools(transcript, rows, ledger))
            header = codex_native.verify_artifact_identity(rows, session_id, summary.get('targetCwd'))
            receipt['verification']['validationMode'] = args.validation
            if args.validation == 'native':
                receipt['verification'].update(codex_native.validate(rows, directory, args.codex, summary.get('targetModel'),
                    args.codex_home / 'models_cache.json', configured.get('model_context_window')))
            elif args.validation == 'fast':
                receipt['verification'].update(codex_native.validate_load(rows, directory, args.codex))
            else:
                receipt['verification']['nativeLoad'] = False
                receipt['verification']['nativeRequestSerialization'] = False
            candidate.write_text(''.join(map(codex_native.artifact_line, rows)))
        if args.target == 'claude':
            receipt['reasoningRecordsMovedToMetadata'] = claude_cleanup.clean_file(
                candidate, render_tool_wrappers=source_format != 'antigravity')
        if snapshot is None and not source_matches(source, initial_hash):
            raise ValueError('Source changed during conversion; the session is probably still running. '
                             'Use --snapshot to convert its completed records, or retry after the turn finishes')
        if snapshot:
            receipt['snapshot'] = snapshot_receipt(snapshot, source, initial_hash)
        destinations = []
        if args.output:
            destinations.append(args.output.expanduser().resolve())
        install = args.target == 'codex' and (args.install or args.output is None)
        if install:
            now = datetime.datetime.now(datetime.timezone.utc)
            destination = args.codex_home / 'sessions' / now.strftime('%Y/%m/%d') / (
                f"rollout-{now.strftime('%Y-%m-%dT%H-%M-%S')}-{session_id}.jsonl")
            # Different timestamps must not permit a second session with this ID.
            existing = list((args.codex_home / 'sessions').rglob(f'*{session_id}.jsonl'))
            if existing:
                raise ValueError(f'Codex session ID already exists: {existing[0]}')
            destinations.append(destination.resolve())
        for destination in destinations:
            if destination.exists() or destination.is_symlink():
                raise ValueError(f'Destination already exists: {destination}')
            if destination == source:
                raise ValueError('Destination is the source session')
            if Path(str(destination) + '.conversion.json').exists():
                raise ValueError(f'Conversion receipt already exists beside {destination}')
        if install:
            asset_directory = args.codex_home / 'imports' / session_id
        else:
            asset_directory = Path(str(destinations[0]) + '.attachments')
        if asset_directory.exists():
            raise ValueError(f'Attachment/receipt directory already exists: {asset_directory}')
        asset_directory.mkdir(parents=True)
        reasoning_archive = Path(str(candidate) + '.reasoning-provenance.json')
        if reasoning_archive.exists():
            shutil.copy2(reasoning_archive, asset_directory / 'reasoning-provenance.json')
        for document in ledger:
            pdf = Path(document['pdf'])
            with (asset_directory / pdf.name).open('xb') as output:
                output.write(pdf.read_bytes())
        receipt.update({'outputs': [str(p) for p in destinations], 'attachments': str(asset_directory),
                        'outputSha256': digest(candidate), 'sourceUnchanged': source_matches(source, initial_hash)})
        if ledger:
            receipt['adaptations'] = ['Recorded PDFs contain extracted text and page images; original PDF bytes are retained in metadata and attachments.']
        if receipt['verification'].get('nativeImageDetailOmissions'):
            receipt.setdefault('adaptations', []).append(
                'Codex omits recorded tool-image detail preferences in serialized requests; '
                'original image bytes and detail values remain in the installed history and request audit.')
        if receipt['recoveredResults']:
            receipt.setdefault('adaptations', []).append('Retained same-session results omitted by the selected Claude parent walk were restored by exact call identity and source order; no tools were rerun.')
        if receipt['structuredToolReferences']:
            receipt.setdefault('adaptations', []).append('Recorded ToolSearch references are preserved as JSON text in native tool results, with original structured blocks in metadata.')
        if receipt['peerMessages']:
            receipt.setdefault('adaptations', []).append('Peer-authored messages remain labeled peer context in native user-role entries; original role and author evidence are retained in metadata.')
        for destination in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open('xb') as output:
                output.write(candidate.read_bytes())
            if digest(destination) != receipt['outputSha256']:
                raise ValueError(f'Published artifact checksum mismatch: {destination}')
        if install:
            cwd = header['cwd']
            name = args.name or source_metadata.get('sourceTitle') or session_title(captured) + ' (converted)'
            try:
                codex_native.name_session(args.codex, args.codex_home, session_id, name, directory)
                receipt['registeredName'] = name
            except (ValueError, OSError) as error:
                receipt['namingWarning'] = str(error)
                print(f'Installed session; naming failed: {error}', file=sys.stderr)
            command = [args.codex, '-C', cwd, 'resume', session_id]
            # The output carries the requested model; pin it in the handoff too.
            model = args.model or configured.get('model')
            if model:
                command += ['--model', model]
            default_home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).resolve()
            if args.codex_home.resolve() != default_home:
                command = ['env', 'CODEX_HOME=' + str(args.codex_home.resolve())] + command
            receipt['resumeCommand'] = shlex.join(command)
        elif args.target == 'opencode':
            receipt['nextCommand'] = shlex.join(['opencode', 'import', str(destinations[0])])
        elif args.target == 'pi':
            receipt['nextCommand'] = shlex.join(['pi', '--session', str(destinations[0])])
        receipt['timing'] = timings()
        for destination in destinations:
            with Path(str(destination) + '.conversion.json').open('x') as output:
                json.dump(receipt, output, indent=2, ensure_ascii=False)
        with (asset_directory / 'conversion-receipt.json').open('x') as output:
            json.dump(receipt, output, indent=2, ensure_ascii=False)
        if args.json:
            print(json.dumps(receipt, ensure_ascii=False))
        else:
            print(f'Converted {source} → {args.target}')
            for destination in destinations:
                print(f'Output: {destination}')
            if snapshot:
                print(snapshot_line(snapshot))
            if args.target == 'codex':
                print(f'Native tool history: {len(calls)} calls, {len(results)} results; PDF attachments: {len(ledger)}')
                print('Validation: ' + codex_native.VALIDATION_LABELS[args.validation])
            print(receipt.get('resumeCommand') or receipt.get('nextCommand') or '')
        successful = True
    finally:
        if successful and not args.keep_work:
            shutil.rmtree(directory)
        else:
            print(f'Conversion work retained: {directory}', file=sys.stderr)


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.command == 'antigravity':
            return antigravity.run(args)
        antigravity_only = args.command == 'find' and args.store in ('antigravity', *antigravity.SEARCH_STORES)
        core = None if antigravity_only else find_core(args.core)
        if args.command == 'version':
            print(json.dumps({'cliVersion': VERSION, 'corePath': str(core), 'core': json_document(run([core, 'version', '--json']))}))
        elif args.command == 'doctor':
            print(json.dumps({'cliVersion': VERSION, 'corePath': str(core),
                              'core': json_document(run([core, 'version', '--json'])),
                              'codex': shutil.which('codex'), 'agy': shutil.which('agy'),
                              'pdftotext': shutil.which('pdftotext'),
                              'pdftoppm': shutil.which('pdftoppm')}, indent=2))
        elif args.command == 'find':
            if args.limit < 1:
                raise ValueError('--limit must be positive')
            hits = [] if antigravity_only else search(core, args.query, args.store, args.cwd, args.limit)
            if (antigravity_only or not args.store) and len(hits) < args.limit:
                store = None if args.store == 'antigravity' else args.store
                hits += antigravity.find(antigravity.data_root(), args.query, store, args.cwd, args.limit - len(hits))
            if args.json:
                print(json.dumps(hits, ensure_ascii=False))
            else:
                for hit in hits:
                    label = f"[{hit['store']}] {hit['id']}" if 'surface' in hit else hit['file']
                    print(f"{label}\n  {hit.get('snippet', '')[:180]}")
        elif args.command == 'convert':
            convert(core, args)
        return 0
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
        print(f'agent-convert: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
