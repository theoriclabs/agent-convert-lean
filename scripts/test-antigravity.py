#!/usr/bin/env python3
"""Exercise Antigravity discovery and handoff with isolated local stores."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / 'testdata/antigravity'
sys.path.insert(0, str(ROOT / 'cli'))
import agent_convert
import antigravity


DESKTOP = '00000000-0000-4000-8000-000000000001'
CHILD = '00000000-0000-4000-8000-000000000002'
CLI = '00000000-0000-4000-8000-000000000003'
CLI_CHILD = '00000000-0000-4000-8000-000000000004'


class AntigravityTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory(prefix='agent-convert-antigravity-test-')
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.workspace = self.root / "alice's work"
        self.workspace.mkdir()
        self.desktop = self.root / 'antigravity'
        self.cli = self.root / 'antigravity-cli'
        for surface, ident in ((self.desktop, DESKTOP), (self.cli, CLI)):
            conversations = surface / 'conversations'
            conversations.mkdir(parents=True)
            (conversations / f'{ident}.db').touch()
        self.db = self.desktop / 'conversation_summaries.db'
        self.workspaces = [self.workspace.as_uri()]

        # Keep committed rows in the WAL throughout the test. The desktop DB
        # also catalogs CLI conversations on the reviewed Antigravity build.
        self.connection = sqlite3.connect(self.db)
        self.addCleanup(self.connection.close)
        self.connection.execute('PRAGMA journal_mode=WAL')
        self.connection.execute('PRAGMA wal_autocheckpoint=0')
        self.connection.execute('''
          CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT,
            workspace_uris TEXT, parent_conversation_id TEXT, agent_name TEXT, source TEXT
          )''')
        self.connection.executemany('INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)', [
            (DESKTOP, 'Desktop project', 'First prompt', json.dumps(self.workspaces), '', '', ''),
            (CHILD, '', '', '[]', DESKTOP, 'research', ''),
            (CLI, 'CLI project', '', json.dumps(self.workspaces), '', '', 'CORTEX_TRAJECTORY_SOURCE_CLI'),
        ])
        self.connection.commit()

        self.descriptor(self.desktop, DESKTOP, CHILD, 'Dependency researcher')
        self.descriptor(self.cli, CLI, CLI_CHILD, 'Tests reviewer')
        self.log = self.desktop / 'brain' / DESKTOP / '.system_generated/logs/transcript_full.jsonl'
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.write_bytes(
            b'{"type":"USER_INPUT","content":"First prompt","step_index":0}\n'
            b'{"type":"GENERIC","content":"Recorded tool bytes","step_index":1}\n'
            b'{"type":"PLANNER_RESPONSE","content":"Unique reply text","step_index":2}\n')
        self.log.with_name('transcript.jsonl').write_text('{"type":"USER_INPUT","content":"Short log"}\n')

    def descriptor(self, base, parent, child, label):
        path = base / 'brain' / parent / '.system_generated/subagents' / f'{child}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'conversationId': child, 'workspaceUris': self.workspaces,
                                    'subagentDescriptor': {'typeName': 'research', 'role': label}}))

    def invoke(self, *args, expect=0):
        output = io.StringIO()
        errors = io.StringIO()
        with patch.object(antigravity, 'data_root', return_value=self.root), \
                redirect_stdout(output), redirect_stderr(errors):
            status = agent_convert.main(list(args))
        self.assertEqual(status, expect, errors.getvalue())
        return output.getvalue(), errors.getvalue()

    def convert(self, *args, expect=0):
        core = os.environ.get('LOOM_BIN', str(ROOT / '.lake/build/bin/loom'))
        return self.invoke('--core', core, 'convert', *args, '--json', expect=expect)

    def test_catalog_search_and_desktop_handoff(self):
        result, _ = self.invoke('antigravity', 'list', '--json', '--cwd', str(self.workspace))
        threads = {row['id']: row for row in json.loads(result)}
        self.assertEqual(set(threads), {DESKTOP, CHILD, CLI, CLI_CHILD})
        self.assertEqual(threads[CLI]['surface'], 'cli')
        self.assertEqual(threads[CHILD]['agentLabel'], 'Dependency researcher')
        self.assertEqual(threads[CHILD]['parentId'], DESKTOP)
        self.assertEqual(threads[DESKTOP]['transcript'], str(self.log))

        result, _ = self.invoke('find', 'unique reply', '--store', 'antigravity-desktop', '--json')
        self.assertEqual([row['id'] for row in json.loads(result)], [DESKTOP])
        result, _ = self.invoke('find', 'dependency researcher', '--store', 'antigravity', '--json')
        self.assertEqual([row['id'] for row in json.loads(result)], [CHILD])

        result, _ = self.invoke('antigravity', 'resume', CHILD, '--surface', 'desktop', '--json')
        plan = json.loads(result)
        self.assertEqual((plan['rootId'], plan['id']), (DESKTOP, CHILD))
        self.assertEqual(plan['searchText'], 'Desktop project')
        self.assertEqual([item['id'] for item in plan['subagents']], [CHILD])
        with patch.object(antigravity.sys, 'platform', 'darwin'), \
                patch.object(antigravity.subprocess, 'run') as launch:
            self.invoke('antigravity', 'resume', CHILD, '--surface', 'desktop', '--launch')
            launch.assert_called_once_with(['open', '-a', 'Antigravity'], check=True)

    def test_snapshot_fallback_includes_committed_wal(self):
        wal = self.db.with_name(self.db.name + '-wal')
        before = self.db.read_bytes(), wal.read_bytes()
        query = antigravity.query_summaries

        def block_live_index(path, *, private_copy=False):
            if path == self.db:
                raise sqlite3.OperationalError('unable to open database file')
            self.assertTrue(private_copy)
            return query(path, private_copy=private_copy)

        with patch.object(antigravity, 'query_summaries', side_effect=block_live_index):
            rows = antigravity.read_summaries(self.db)
        self.assertEqual({row[0] for row in rows}, {DESKTOP, CHILD, CLI})
        self.assertEqual(before, (self.db.read_bytes(), wal.read_bytes()))

        busy, remaining, _ = self.connection.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        self.assertEqual((busy, remaining), (0, 0))
        self.connection.close()
        wal.unlink(missing_ok=True)
        self.db.with_name(self.db.name + '-shm').unlink(missing_ok=True)
        self.assertFalse(wal.exists())
        with patch.object(antigravity, 'query_summaries', side_effect=block_live_index):
            rows = antigravity.read_summaries(self.db)
        self.assertEqual({row[0] for row in rows}, {DESKTOP, CHILD, CLI})
        self.assertFalse(wal.exists())

    def test_raw_export_and_partial_record(self):
        command = [sys.executable, str(ROOT / 'cli/agent_convert.py'), 'antigravity',
                   '--data-dir', str(self.root), 'transcript', DESKTOP, '--surface', 'desktop']
        result = subprocess.run(command, check=True, capture_output=True)
        self.assertEqual(result.stdout, self.log.read_bytes())
        result, _ = self.invoke('antigravity', 'show', DESKTOP, '--tail', '5', '--json')
        self.assertEqual([row['role'] for row in json.loads(result)['dialogue']], ['user', 'assistant'])

        with self.log.open('ab') as stream:
            stream.write(b'{"type":')
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b'')
        self.assertIn(b'partial last record', result.stderr)

    def test_cli_routes_subagent_through_parent_and_preserves_prompt(self):
        result, _ = self.invoke('antigravity', 'resume', CLI_CHILD, '--surface', 'cli', '--json')
        plan = json.loads(result)
        self.assertEqual(plan['argv'], ['agy', '--conversation', CLI])
        self.assertEqual([item['id'] for item in plan['subagents']], [CLI_CHILD])

        with patch.object(antigravity.subprocess, 'call', return_value=0) as launch:
            self.invoke('antigravity', 'resume', CLI_CHILD, '--surface', 'cli', '--launch')
            launch.assert_called_once_with(['agy', '--conversation', CLI], cwd=str(self.workspace))
            prompt = '--flag-like text\nUnicode reply: café'
            self.invoke('antigravity', 'send', CLI, '--surface', 'cli', '--prompt=' + prompt)
            self.assertEqual(launch.call_args.args[0], ['agy', '--conversation', CLI, '--print=' + prompt])
            _, error = self.invoke('antigravity', 'send', CLI_CHILD, '--surface', 'cli', '--prompt', 'hi', expect=1)
            self.assertIn('/agents', error)
            self.assertEqual(launch.call_count, 2)

    def test_ambiguous_uuid_and_parent_cycle_are_rejected(self):
        (self.cli / 'conversations' / f'{DESKTOP}.db').touch()
        _, error = self.invoke('antigravity', 'show', DESKTOP, expect=1)
        self.assertIn('both surfaces', error)
        self.descriptor(self.desktop, CHILD, DESKTOP, 'Stale descriptor')
        _, error = self.invoke('antigravity', 'resume', CHILD, '--surface', 'desktop', expect=1)
        self.assertIn('parent cycle', error)

    def test_conversion_uses_catalog_and_keeps_native_claude_history(self):
        self.log.write_bytes((FIXTURES / 'basic-tools.jsonl').read_bytes())
        projects = self.root / 'claude-projects'
        projects.mkdir()
        with patch.dict(os.environ, {'CLAUDE_PROJECTS': str(projects)}):
            with patch.object(agent_convert, 'search', return_value=[]):
                result, _ = self.convert('Desktop project', 'claude')
        receipt = json.loads(result)
        self.assertEqual(receipt['sourceFormat'], 'antigravity')
        self.assertEqual(receipt['sourceSessionId'], DESKTOP)
        self.assertEqual(receipt['sourceSurface'], 'desktop')
        self.assertEqual(receipt['sourceTitle'], 'Desktop project')
        summary = receipt['conversion']
        self.assertEqual(Path(summary['targetCwd']).resolve(), self.workspace)
        output = Path(summary['output'])
        self.assertTrue(output.resolve().is_relative_to(projects))
        self.assertIn("alice", receipt['resumeCommand'])
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        blocks = [block for row in rows for block in row.get('message', {}).get('content', [])
                  if isinstance(block, dict)]
        calls = [block for block in blocks if block['type'] == 'tool_use']
        results = [block for block in blocks if block['type'] == 'tool_result']
        self.assertEqual(len(calls), 3)
        self.assertEqual([call['id'] for call in calls], [result['tool_use_id'] for result in results])
        self.assertEqual([bool(result.get('is_error')) for result in results], [False, True, False])
        self.assertIn('recorded command output', json.dumps(results[1]['content']))
        self.assertFalse(any('Synthetic metadata' in str(block.get('text', '')) for block in blocks))
        self.assertEqual(self.log.read_bytes(), (FIXTURES / 'basic-tools.jsonl').read_bytes())

    def test_convert_distinguishes_surfaces_and_absent_logs(self):
        output = self.root / 'archive.loom.json'
        _, error = self.convert(CLI, 'loom', str(output), expect=1)
        self.assertIn('transcript', error.lower())
        (self.cli / 'conversations' / f'{DESKTOP}.db').touch()
        _, error = self.convert(DESKTOP, 'loom', str(output), expect=1)
        self.assertIn('--surface', error)
        result, _ = self.convert(DESKTOP, 'loom', str(output), '--surface', 'desktop')
        self.assertEqual(json.loads(result)['sourceFormat'], 'antigravity')
        self.assertEqual(json.loads(result)['source'], str(self.log))

    def test_codex_catalog_title_and_query_ambiguity(self):
        self.log.write_bytes((FIXTURES / 'interleaved-system.jsonl').read_bytes())
        codex_home = self.root / 'codex'
        alternative = self.root / 'another.jsonl'
        alternative.touch()
        with patch.object(agent_convert, 'search', return_value=[{'file': str(alternative)}]):
            _, error = self.convert('Desktop project', 'codex', '--validation', 'artifact',
                                    '--codex-home', str(codex_home), expect=1)
            self.assertIn('Multiple sessions match', error)
        with patch.object(agent_convert.codex_native, 'name_session') as name_session:
            result, _ = self.convert('Desktop project', 'codex', '--surface', 'desktop',
                                     '--validation', 'artifact', '--codex-home', str(codex_home))
        receipt = json.loads(result)
        self.assertEqual(receipt['registeredName'], 'Desktop project')
        self.assertEqual(receipt['sourceSessionId'], DESKTOP)
        self.assertEqual(name_session.call_args.args[3], 'Desktop project')
        output = Path(receipt['outputs'][0])
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        header = rows[0]
        self.assertEqual(Path(header['payload']['cwd']).resolve(), self.workspace)
        calls, results = agent_convert.codex_native.history(rows)
        self.assertEqual([json.loads(call['arguments'])['path'] for call in calls], ['first.txt', 'second.txt'])
        self.assertEqual([result['output'] for result in results], ['first result', 'second result'])
        dialogue = [row['payload']['content'] for row in rows if row.get('payload', {}).get('type') == 'message']
        self.assertNotIn('Synthetic system', json.dumps(dialogue))

    def test_snapshot_omits_unfinished_batch_and_partial_append(self):
        self.log.write_bytes((FIXTURES / 'running-turn.jsonl').read_bytes())
        output = self.root / 'snapshot-claude.jsonl'
        _, error = self.convert(DESKTOP, 'claude', str(output), expect=1)
        self.assertIn('snapshot', error.lower())
        self.assertFalse(output.exists())
        result, _ = self.convert(DESKTOP, 'claude', str(output), '--snapshot')
        receipt = json.loads(result)
        self.assertEqual(receipt['snapshot']['omittedRecords'], 3)
        self.assertTrue(receipt['snapshot']['partialRecordOmitted'])
        self.assertIn('read_file', receipt['snapshot']['runningToolCalls'])
        converted = output.read_text()
        self.assertIn('stable fixture result', converted)
        self.assertIn('Read two more fixture files', converted)
        self.assertNotIn('one result in the unfinished batch', converted)
        self.assertEqual(self.log.read_bytes(), (FIXTURES / 'running-turn.jsonl').read_bytes())

    def test_snapshot_retains_returned_background_task_handle(self):
        records = [
            {'type': 'USER_INPUT', 'status': 'DONE'},
            {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'tool_calls': [{'name': 'run_command'}]},
            {'type': 'GENERIC', 'source': 'MODEL', 'status': 'RUNNING',
             'content': 'Created At: 2026-01-01T00:00:00Z\n'
                        'Tool is running as a background task with task id: fixture/1'},
        ]
        self.assertEqual(antigravity.pending_tail(records), (3, []))
        records[-1]['content'] = 'Created At: 2026-01-01T00:00:00Z\nStill waiting for a response'
        self.assertEqual(antigravity.pending_tail(records), (1, ['run_command']))

    def test_inert_media_failures_remain_in_provenance(self):
        records = [json.loads(line) for line in (FIXTURES / 'interleaved-system.jsonl').read_text().splitlines()]
        jpeg = self.workspace / 'fixture.jpg'
        jpeg.write_bytes(b'\xff\xd8\xffsynthetic JPEG signature')
        missing = self.workspace / 'removed.png'
        records[0]['media'] = [{'mime_type': 'IMAGE/JPG', 'uri': jpeg.as_uri()}]
        records[2]['media'] = [
            {'mime_type': 'image/png', 'uri': missing.as_uri()},
            {'mime_type': 'image/png', 'uri': jpeg.as_uri()},
        ]
        self.log.write_text(''.join(json.dumps(row) + '\n' for row in records))
        archive = self.root / 'with-inert-media.loom.json'
        result, _ = self.convert(DESKTOP, 'loom', str(archive))
        receipt = json.loads(result)
        self.assertEqual(receipt['sourceAttachmentUris'], [jpeg.as_uri()])
        self.assertEqual(receipt['sourceLocalAttachments'], 1)
        entries = json.loads(archive.read_text())['entries']
        media = entries[0]['payload']['blocks'][1]
        self.assertEqual(media['mimeType'], 'image/jpeg')
        self.assertTrue(media['data'].startswith('data:image/jpeg;base64,'))
        extras = entries[2]['origin']['extras']
        self.assertEqual(extras['antigravityRaw']['media'], records[2]['media'])
        unavailable = extras['antigravityMedia']
        self.assertEqual(unavailable, receipt['sourceUnavailableAttachments'])
        self.assertEqual([item['status'] for item in unavailable], ['unavailable', 'unavailable'])
        self.assertIn('Cannot read Antigravity attachment', unavailable[0]['reason'])
        self.assertIn('MIME mismatch', unavailable[1]['reason'])

    def test_latest_selects_workspace_and_automatically_snapshots(self):
        self.log.write_bytes((FIXTURES / 'running-turn.jsonl').read_bytes())
        output = self.root / 'latest-claude.jsonl'
        result, _ = self.convert('--latest', 'claude', str(output), '--cwd', str(self.workspace),
                                 '--store', 'antigravity-desktop')
        receipt = json.loads(result)
        self.assertEqual(receipt['sourceSessionId'], DESKTOP)
        self.assertEqual(receipt['snapshot']['omittedRecords'], 3)
        self.assertTrue(receipt['snapshot']['partialRecordOmitted'])
        self.assertIn('stable fixture result', output.read_text())
        self.assertNotIn('one result in the unfinished batch', output.read_text())

    def test_latest_respects_store_and_workspace_boundaries(self):
        scratch_home = self.root / 'codex-source'
        rollouts = scratch_home / 'sessions'
        projects = self.root / 'claude-projects'
        rollouts.mkdir(parents=True)
        projects.mkdir()
        fixture = ROOT / 'testdata/codex/0.162.1/compacted-rollout.jsonl'
        rows = [json.loads(line) for line in fixture.read_text().splitlines()]
        codex_source = rollouts / 'rollout-workspace.jsonl'
        wrong_workspace = rollouts / 'rollout-other.jsonl'

        def write_codex(path, cwd, seconds):
            rows[0]['payload']['cwd'] = str(cwd)
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            os.utime(path, (seconds, seconds))

        write_codex(codex_source, self.workspace, 2)
        write_codex(wrong_workspace, self.workspace.with_name(self.workspace.name + '-other'), 4)
        claude_source = projects / 'other-source.jsonl'
        claude_source.write_text(json.dumps({'type': 'user', 'sessionId': DESKTOP, 'cwd': str(self.workspace)}) + '\n')
        os.utime(claude_source, (3, 3))
        with patch.dict(os.environ, {'CODEX_HOME': str(scratch_home), 'CLAUDE_PROJECTS': str(projects)}):
            output = self.root / 'latest-codex.jsonl'
            result, _ = self.convert('--latest', 'codex', str(output), '--cwd', str(self.workspace),
                                     '--store', 'codex', '--validation', 'artifact')
        receipt = json.loads(result)
        self.assertEqual(Path(receipt['source']), codex_source)
        self.assertTrue(receipt['conversion']['activeContext'])
        self.assertEqual(receipt['snapshot']['omittedRecords'], 0)

    def test_checkpoint_slice_and_full_archive(self):
        self.log.write_bytes((FIXTURES / 'checkpoint-active.jsonl').read_bytes())
        claude = self.root / 'active-claude.jsonl'
        archive = self.root / 'full.loom.json'
        self.convert(DESKTOP, 'claude', str(claude))
        self.convert(DESKTOP, 'loom', str(archive))
        self.assertNotIn('pre-checkpoint fixture request', claude.read_text())
        self.assertIn('The archived context concerned an earlier fixture.', claude.read_text())
        self.assertIn('active fixture result', claude.read_text())
        self.assertIn('pre-checkpoint fixture request', archive.read_text())

    def test_opencode_conversion_uses_a_target_session_id(self):
        fixture = (FIXTURES / 'checkpoint-active.jsonl').read_text().splitlines()
        rows = [json.loads(line) for line in fixture[3:]]
        rows[2].update(status='ERROR', error='Recorded fixture failure')
        self.log.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        output = self.root / 'opencode.json'
        result, _ = self.convert(DESKTOP, 'opencode', str(output))
        self.assertTrue(json.loads(result)['sessionId'].startswith('ses_'))
        self.assertIn('active fixture result', output.read_text())


if __name__ == '__main__':
    unittest.main()
