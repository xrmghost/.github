"""Run the reusable's actual policy, manifest and evidence scripts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

WORKFLOW = yaml.safe_load(Path('.github/workflows/ci-python.yml').read_text())


class PythonCI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'python').symlink_to(sys.executable)
        self.env = dict(os.environ, GITHUB_WORKSPACE=self.tmp.name,
                        PATH=self.tmp.name + os.pathsep + os.environ['PATH'],
                        SCHEMAS='{}', MINIMUM='1', TESTS='real', WARNINGS='true',
                        CANCELLED='true', PATHS='[]')
        subprocess.run(['git', 'init', '-q', self.tmp.name], check=True)

    def step(self, name, job='build', good=True, **env):
        body = next(s['run'] for s in WORKFLOW['jobs'][job]['steps'] if s.get('name') == name)
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', body],
                                cwd=self.tmp.name, env={**self.env, **env}, capture_output=True)
        self.assertEqual(result.returncode == 0, good, result.stderr.decode())

    def test_manifest_validation(self):
        name = 'Validate YAML and JSON manifests fail closed'
        for value in ('a: 1\na: 2\n', 'x: [', '', 'scalar'):
            (self.root / 'config.yml').write_text(value)
            subprocess.run(['git', 'add', '.'], cwd=self.tmp.name, check=True)
            self.step(name, good=False)
        (self.root / 'config.yml').write_text('a: 1\n')
        (self.root / 'manifest.json').write_text('{"mode":"safe"}')
        (self.root / 'schema.json').write_text(json.dumps({'type': 'object', 'required': ['mode'], 'additionalProperties': False, 'properties': {'mode': {'const': 'safe'}}}))
        subprocess.run(['git', 'add', '.'], cwd=self.tmp.name, check=True)
        schemas = '{"manifest.json":"schema.json"}'
        self.step(name, SCHEMAS=schemas)
        (self.root / 'manifest.json').write_text('{"mode":"unsafe"}')
        self.step(name, good=False, SCHEMAS=schemas)
        (self.root / 'manifest.json').write_text('{"mode":1,"mode":2}')
        self.step(name, good=False)
        (self.root / 'manifest.json').write_text('{"x":NaN}')
        self.step(name, good=False)
        (self.root / 'manifest.json').write_text('{}')
        (self.root / 'schema.json').write_text('{"$ref":"https://invalid.example/schema"}')
        self.step(name, good=False, SCHEMAS=schemas)
        (self.root / 'schema.json').write_text('{"$schema":"https://invalid.example/unknown-dialect"}')
        self.step(name, good=False, SCHEMAS=schemas)

    def test_evidence(self):
        name = 'Count successful executed tests'
        for value, good in [('<testsuite><testcase/><testcase><skipped/></testcase></testsuite>', True),
                            ('<testsuite/>', False), ('<testsuite errors="1"/>', False),
                            ('<testsuite><testcase><failure/></testcase></testsuite>', False),
                            ('<testsuite><testcase><skipped/></testcase></testsuite>', False)]:
            (self.root / 'junit.xml').write_text(value)
            self.step(name, good=good)
        self.assertEqual(json.loads((self.root / 'ci-evidence.json').read_text())['tests'], 1)

    def test_policy_rejects_weakened_gates(self):
        name = 'Validate caller gates and immutable references'
        self.step(name, job='policy')
        for env in ({'WARNINGS': 'false'}, {'CANCELLED': 'false'}, {'TESTS': 'none'},
                    {'MINIMUM': '0'}, {'MINIMUM': '1.5'}, {'PATHS': '["src/"]'}):
            self.step(name, job='policy', good=False, **env)
        (self.root / '.github/workflows').mkdir(parents=True)
        (self.root / '.github/workflows/ci.yml').write_text('jobs:\n  task:\n    uses: owner/repo/file.yml@main\n')
        self.step(name, job='policy', good=False)

    def test_isolation_and_final_gate(self):
        text = '\n'.join(s.get('run', '') for s in WORKFLOW['jobs']['build']['steps'])
        for gate in ('python -m venv', 'python -m build --wheel', "cwd=os.environ['RUNNER_TEMP']", 'shellcheck', "['ruff','check'", 'rm -f junit.xml'):
            self.assertIn(gate, text)
        test = next(s for s in WORKFLOW['jobs']['build']['steps'] if s.get('name') == 'Execute finite fixture tests')
        self.assertEqual(test['env']['PYTHONWARNINGS'], 'error')
        final = WORKFLOW['jobs']['ci']['steps'][0]['run']
        for result in ('success', 'failure', 'cancelled', 'skipped'):
            p = subprocess.run(['bash', '-e', '-c', final], env=dict(self.env, POLICY='success', BUILD=result))
            self.assertEqual(p.returncode == 0, result == 'success')

    def test_strict_lint_and_extensionless_shell(self):
        for command in ('ruff', 'shellcheck'):
            stub = self.root / command
            stub.write_text('#!/bin/bash\nif test "${WARN:-}" = yes; then echo "warning: new diagnostic"; fi\nexit "${FAIL:-0}"\n')
            stub.chmod(0o755)
        (self.root / 'module.py').write_text('answer = 42\n')
        (self.root / 'script').write_text('#!/usr/bin/env bash\necho 42\n')
        subprocess.run(['git', 'add', 'module.py', 'script'], cwd=self.tmp.name, check=True)
        self.step('Strict Python and shell lint')
        self.step('Strict Python and shell lint', good=False, WARN='yes')
        self.step('Strict Python and shell lint', good=False, FAIL='1')
        # With no Python files, the extensionless shell still reaches ShellCheck.
        subprocess.run(['git', 'rm', '-f', 'module.py'], cwd=self.tmp.name, check=True, capture_output=True)
        (self.root / 'shellcheck').write_text('#!/bin/bash\nexit 1\n')
        self.step('Strict Python and shell lint', good=False)
