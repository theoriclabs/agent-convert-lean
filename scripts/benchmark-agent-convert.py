#!/usr/bin/env python3
"""Measure process counts and wall time for representative file exports."""
import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SOURCES = {
    'claude': ROOT / 'testdata/claude/2.1.274/versioned-session.jsonl',
    'codex': ROOT / 'testdata/codex/0.162.1/compacted-rollout.jsonl',
    'antigravity': ROOT / 'testdata/antigravity/checkpoint-active.jsonl',
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', type=Path, default=ROOT / '.lake/build/bin/loom')
    parser.add_argument('--validation', choices=('native', 'fast', 'artifact'), default='artifact')
    parser.add_argument('--budget-seconds', type=float, help='Fail if any route exceeds this wall time')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='agent-convert-benchmark-') as scratch:
        directory = Path(scratch)
        for origin, source in SOURCES.items():
            for target in ('codex', 'claude'):
                output = directory / f'{origin}-{target}.jsonl'
                command = [sys.executable, ROOT / 'cli/agent_convert.py', '--core', args.core, 'convert',
                           source, target, output, '--cwd', directory, '--codex-home', directory / 'codex-home',
                           '--validation', args.validation, '--json']
                start = time.perf_counter()
                result = subprocess.run(command, capture_output=True, text=True)
                elapsed = time.perf_counter() - start
                route = f'{origin} -> {target}'
                if result.returncode:
                    parser.exit(1, f'{route}\n{result.stderr}')
                timing = json.loads(result.stdout)['timing']
                print(json.dumps({'route': route, 'wallSeconds': round(elapsed, 3), **timing}), flush=True)
                if timing['loomProcesses'] > 2:
                    parser.exit(1, f'{route} used more than two Loom subprocesses\n')
                if args.budget_seconds is not None and elapsed > args.budget_seconds:
                    parser.exit(1, f'{route} exceeded {args.budget_seconds:g} seconds\n')


if __name__ == '__main__':
    main()
