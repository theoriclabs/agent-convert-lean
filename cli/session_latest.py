"""Locate the newest workspace transcript using native session metadata."""
import itertools
import json
import os
import stat
from pathlib import Path

import antigravity


STORES = ('codex', 'claude', 'pi', 'antigravity', *antigravity.SEARCH_STORES)
NATIVE_STORES = STORES[:3]


def native_paths(store):
    home = Path.home()
    if store == 'codex':
        root = Path(os.environ.get('CODEX_HOME', home / '.codex')).expanduser() / 'sessions'
        return root.rglob('rollout-*.jsonl')
    if store == 'claude':
        config = Path(os.environ.get('CLAUDE_CONFIG_DIR', home / '.claude')).expanduser()
        root = Path(os.environ.get('CLAUDE_PROJECTS', config / 'projects')).expanduser()
        return (path for path in root.rglob('*.jsonl') if 'subagents' not in path.relative_to(root).parts)
    return (home / '.pi/agent/sessions').rglob('*.jsonl')


def recorded_cwd(path, store):
    """Inspect launch metadata, stopping before the body of long transcripts."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            lines = itertools.islice(stream, 32 if store == 'claude' else 1)
            for line in lines:
                row = json.loads(line)
                if not isinstance(row, dict):
                    break
                if store == 'codex' and row.get('type') == 'session_meta':
                    payload = row.get('payload')
                    if not isinstance(payload, dict):
                        break
                    source = payload.get('source')
                    if isinstance(source, dict) and 'subagent' in source:
                        break
                    return payload.get('cwd')
                if store == 'claude' and row.get('sessionId') and isinstance(row.get('cwd'), str):
                    if not row.get('isSidechain'):
                        return row['cwd']
                    break
                if store == 'pi' and row.get('type') == 'session':
                    return row.get('cwd')
    except (OSError, ValueError):
        pass
    return None


def in_workspace(recorded, workspace):
    if not isinstance(recorded, str) or '\0' in recorded:
        return False
    path = Path(recorded)
    try:
        return path.is_absolute() and path.resolve().is_relative_to(workspace)
    except (OSError, RuntimeError):
        return False


def file_activity(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns if stat.S_ISREG(info.st_mode) and info.st_size else None


def resolve(workspace, store=None, surface=None):
    """Return the newest eligible main transcript and its known store format."""
    if surface and store and store not in ('antigravity', f'antigravity-{surface}'):
        raise ValueError(f'--surface {surface} conflicts with --store {store}')
    candidates = []
    for native in NATIVE_STORES:
        if not surface and store in (None, native):
            for path in native_paths(native):
                activity = file_activity(path)
                if activity is not None:
                    candidates.append((activity, path, native, None))
    if store not in NATIVE_STORES:
        selected_surface = surface or antigravity.SEARCH_STORES.get(store)
        for thread in antigravity.catalog(antigravity.data_root()):
            if (thread.transcript is None or thread.parent_id or
                    selected_surface not in (None, thread.surface) or
                    not any(in_workspace(cwd, workspace) for cwd in thread.workspaces)):
                continue
            activity = file_activity(thread.transcript)
            if activity is not None:
                candidates.append((activity, thread.transcript, 'antigravity', thread))
    candidates.sort(key=lambda candidate: (candidate[0], str(candidate[1])), reverse=True)
    for _, path, source_format, thread in candidates:
        if thread is not None or in_workspace(recorded_cwd(path, source_format), workspace):
            return path.resolve(), thread, source_format
    scope = f' in {store}' if store else ''
    raise ValueError(f'No recent session{scope} has a recorded workspace within {workspace}')
