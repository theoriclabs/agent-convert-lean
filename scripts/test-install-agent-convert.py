#!/usr/bin/env python3
"""Exercise multi-harness installation in isolated directories."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / 'scripts/install-agent-convert.py'
SKILL = ROOT / 'skills/agent-session-converter'
SPEC = importlib.util.spec_from_file_location('install_agent_convert', INSTALLER)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class MultiHarnessInstallTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='test-agent-convert-install-')
        self.addCleanup(scratch.cleanup)
        self.directory = Path(scratch.name).resolve()
        self.core = self.directory / 'loom'
        self.core.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"protocolVersion":"loom.cli.v1"}\'\n')
        self.core.chmod(0o700)
        self.roots = {
            'codex': self.directory / 'codex-config/skills',
            'claude': self.directory / 'claude-config/skills',
            'antigravity': self.directory / '.agents/skills',
        }

    def install(self, *args, expect=0):
        argv = [str(INSTALLER), '--core', str(self.core), '--prefix', str(self.directory / 'prefix'), *args]
        output, errors = io.StringIO(), io.StringIO()
        configs = {'CODEX_HOME': str(self.roots['codex'].parent),
                   'CLAUDE_CONFIG_DIR': str(self.roots['claude'].parent)}
        with patch.object(sys, 'argv', argv), patch.object(Path, 'home', return_value=self.directory), \
                patch.object(tempfile, 'tempdir', str(self.directory)):
            with patch.dict(os.environ, configs), contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(installer.main(), expect, errors.getvalue())
        return errors.getvalue() if expect else json.loads(output.getvalue())

    def test_default_installs_all_resources_for_three_harnesses(self):
        codex_skill = self.roots['codex'] / SKILL.name
        private_reference = codex_skill / 'references/personal-workflow.md'
        private_reference.parent.mkdir(parents=True)
        private_reference.write_text('Personal skill resource\n')

        receipt = self.install()
        expected = {name: str(root / SKILL.name / 'SKILL.md') for name, root in self.roots.items()}
        self.assertEqual(receipt['skills'], expected)
        self.assertEqual(receipt['skill'], expected['codex'])
        self.assertEqual(private_reference.read_text(), 'Personal skill resource\n')
        packaged = [path for path in SKILL.rglob('*') if path.is_file()]
        for root in self.roots.values():
            for path in packaged:
                self.assertEqual((root / SKILL.name / path.relative_to(SKILL)).read_bytes(), path.read_bytes())
        result = json.loads(subprocess.check_output([receipt['cli'], 'version'], text=True))
        self.assertEqual(result['core']['protocolVersion'], 'loom.cli.v1')

    def test_repeated_harness_selection_only_installs_requested_skills(self):
        receipt = self.install('--harness', 'claude', '--harness', 'antigravity', '--harness', 'claude')
        self.assertEqual(set(receipt['skills']), {'claude', 'antigravity'})
        self.assertFalse(self.roots['codex'].exists())

    def test_legacy_root_keeps_installation_isolated(self):
        custom_root = self.directory / 'custom-skills'
        receipt = self.install('--skills-dir', str(custom_root))
        expected = custom_root / SKILL.name / 'SKILL.md'
        self.assertEqual(receipt['skill'], str(expected))
        self.assertTrue(expected.is_file())
        self.assertTrue(all(not root.exists() for root in self.roots.values()))

    def test_reinstall_can_retry_after_a_partial_core_copy(self):
        receipt = self.install()
        copy2 = installer.shutil.copy2

        def copy_with_failed_core(source, destination, **kwargs):
            if Path(source) == self.core:
                Path(destination).write_bytes(b'partial core')
                raise OSError('simulated core copy failure')
            return copy2(source, destination, **kwargs)

        with patch.object(installer.shutil, 'copy2', side_effect=copy_with_failed_core):
            self.assertIn('simulated core copy failure', self.install(expect=1))
        self.assertEqual(Path(receipt['core']).read_bytes(), self.core.read_bytes())
        self.assertEqual(self.install()['core'], receipt['core'])


if __name__ == '__main__':
    unittest.main()
