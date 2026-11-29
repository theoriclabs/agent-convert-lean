#!/usr/bin/env python3
"""Install the session CLI, an immutable Loom core, and its discoverable skill."""
import argparse
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


SKILL_NAME = 'agent-session-converter'
HARNESSES = ('codex', 'claude', 'antigravity')


def command(argv, cwd=None):
    result = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout[-3000:])
    return result.stdout


def skill_destinations(args):
    if args.skills_dir is not None:
        return {'codex': args.skills_dir.expanduser().resolve() / SKILL_NAME}
    home = Path.home()
    roots = {
        'codex': Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'skills',
        'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'skills',
        'antigravity': home / '.agents/skills',
    }
    return {harness: roots[harness].expanduser().resolve() / SKILL_NAME
            for harness in dict.fromkeys(args.harness or HARNESSES)}


def install_skill(source, destination):
    """Publish packaged resources and preserve local files alongside them."""
    destination = destination.resolve()
    if destination == source.resolve():
        return
    files = sorted((path for path in source.rglob('*') if path.is_file()),
                   key=lambda path: (path == source / 'SKILL.md', path))
    for path in files:
        target = destination / path.relative_to(source)
        if not target.parent.resolve().is_relative_to(destination):
            raise ValueError(f'Packaged skill directory resolves outside {destination}: {target.parent}')
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='.agent-convert-', dir=target.parent) as scratch:
            staged = Path(scratch) / target.name
            shutil.copy2(path, staged)
            os.replace(staged, target)


def install(args):
    repo = Path(__file__).resolve().parent.parent
    scratch = Path(tempfile.mkdtemp(prefix='agent-convert-install-'))
    source_revision = None
    owned_stage = None
    try:
        if args.build:
            source_revision = command(['git', 'rev-parse', 'HEAD'], repo).strip()
            blob = subprocess.check_output(['git', 'archive', source_revision], cwd=repo)
            source = scratch / 'source'
            source.mkdir()
            with tarfile.open(fileobj=io.BytesIO(blob)) as archive:
                # The archive is from this trusted checkout, never a downloaded tar.
                archive.extractall(source)
            print(f'Building Loom core from committed source {source_revision[:12]}', file=sys.stderr)
            result = subprocess.run(['lake', '-KcoreRevision=' + source_revision, 'build', 'loom'],
                                    cwd=source, stdout=(scratch / 'build.log').open('w'), stderr=subprocess.STDOUT)
            if result.returncode:
                raise ValueError(f'Core build failed; see {scratch / "build.log"}')
            core = source / '.lake/build/bin/loom'
        else:
            core = args.core.expanduser().resolve()
        identity = json.loads(command([str(core), 'version', '--json']))
        if identity.get('protocolVersion') != 'loom.cli.v1':
            raise ValueError('The supplied binary does not implement loom.cli.v1')
        destination = args.prefix.expanduser().resolve() / 'share/agent-convert'
        launcher = args.prefix.expanduser().resolve() / 'bin/agent-convert'
        stage = destination.with_name('agent-convert.install-stage')
        backup = destination.with_name('agent-convert.install-backup')
        if stage.exists():
            raise ValueError(f'Installation stage already exists: {stage}')
        if backup.exists():
            raise ValueError(f'Installation backup already exists: {backup}')
        stage.mkdir(parents=True)
        owned_stage = stage
        shutil.copytree(repo / 'cli', stage / 'cli', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (stage / 'bin').mkdir()
        shutil.copy2(core, stage / 'bin/loom')
        shutil.copy2(repo / 'LICENSE', stage / 'LICENSE')
        receipt = {'core': identity, 'sourceRevision': source_revision,
                   'coreSha256': hashlib.sha256(core.read_bytes()).hexdigest(),
                   'cliVersion': '0.1.0', 'python': sys.executable}
        (stage / 'installation.json').write_text(json.dumps(receipt, indent=2))
        if destination.exists():
            destination.rename(backup)
        try:
            stage.rename(destination)
            owned_stage = None
            launcher.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.agent-convert-', dir=launcher.parent) as launcher_scratch:
                launcher_stage = Path(launcher_scratch) / launcher.name
                with launcher_stage.open('x') as output:
                    output.write('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' ' +
                                 shlex.quote(str(destination / 'cli/agent_convert.py')) + ' "$@"\n')
                launcher_stage.chmod(0o755)
                os.replace(launcher_stage, launcher)
        except Exception:
            if owned_stage is None:
                shutil.rmtree(destination)
            if backup.exists():
                backup.rename(destination)
            raise
        if backup.exists():
            shutil.rmtree(backup)
        destinations = skill_destinations(args)
        for target in dict.fromkeys(path.resolve() for path in destinations.values()):
            install_skill(repo / 'skills' / SKILL_NAME, target)
        skills = {harness: str(path / 'SKILL.md') for harness, path in destinations.items()}
        print(json.dumps({'cli': str(launcher), 'core': str(destination / 'bin/loom'),
                          'skill': next(iter(skills.values())), 'skills': skills,
                          'identity': receipt}, indent=2))
        shutil.rmtree(scratch)
    except Exception:
        if owned_stage is not None:
            shutil.rmtree(owned_stage, ignore_errors=True)
        print(f'Installer work retained: {scratch}', file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--core', type=Path, help='Use an already built/released Loom binary')
    source.add_argument('--build', action='store_true', help='Build the current committed revision in an isolated directory')
    parser.add_argument('--prefix', type=Path, default=Path.home() / '.local')
    skills = parser.add_mutually_exclusive_group()
    skills.add_argument('--harness', action='append', choices=HARNESSES,
                        help='Install the skill for this harness (repeatable, default: all three)')
    skills.add_argument('--skills-dir', type=Path,
                        help='Install the skill only under this custom skills directory')
    args = parser.parse_args()
    try:
        install(args)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'install-agent-convert: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
