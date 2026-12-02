"""Exercise the actual Bun commands with a subprocess stub and real reports."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = yaml.safe_load(Path('.github/workflows/ci-bun.yml').read_text())


class BunCI(unittest.TestCase):
    def test_commands_reports_and_warnings(self):
        steps = WORKFLOW['jobs']['build']['steps']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, GITHUB_WORKSPACE=tmp, MINIMUM='1', CALLS=str(root / 'calls'), PATH=tmp + os.pathsep + os.environ['PATH'])
            stub = root / 'bun'
            stub.write_text('#!/bin/bash\necho "$*" >> "$CALLS"\nif test "${WARN:-}" = yes; then echo "warning: new diagnostic"; fi\nexit "${FAIL:-0}"\n')
            stub.chmod(0o755)
            def run(name, good=True, **extra):
                body = next(s['run'] for s in steps if s.get('name') == name)
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', body], env={**env, **extra}, cwd=tmp, capture_output=True)
                self.assertEqual(result.returncode == 0, good, result.stderr.decode())
            (root / 'package.json').write_text('{"scripts":{"build":"build","lint":"lint"}}')
            run('Validate package manifest and lockfile', False)
            (root / 'bun.lock').touch()
            run('Validate package manifest and lockfile')
            (root / 'bun.lockb').touch()
            run('Validate package manifest and lockfile', False)
            run('Install frozen dependencies')
            run('Install frozen dependencies', False, FAIL='1')
            run('Strict build and lint')
            run('Strict build and lint', False, WARN='yes')
            run('Strict build and lint', False, FAIL='1')
            run('Execute finite Bun tests with JUnit reporter')
            calls = (root / 'calls').read_text()
            self.assertIn('install --frozen-lockfile', calls)
            self.assertIn('run lint --max-warnings=0', calls)
            self.assertIn('test --timeout 10000 --reporter=junit --reporter-outfile=junit.xml', calls)
            self.assertNotIn('--watch', calls)
            for xml, good in [('<testsuite><testcase/><testcase><skipped/></testcase></testsuite>', True), ('<testsuite/>', False), ('<testsuite failures="1"><testcase/></testsuite>', False), ('<testsuite><testcase><failure/></testcase></testsuite>', False)]:
                (root / 'junit.xml').write_text(xml)
                run('Count successful executed tests', good)
            self.assertEqual(json.loads((root / 'ci-evidence.json').read_text())['tests'], 1)

    def test_cancellation_and_pins(self):
        self.assertEqual(WORKFLOW['jobs']['ci']['if'], 'always()')
        body = WORKFLOW['jobs']['ci']['steps'][0]['run']
        for result in ('success', 'failure', 'cancelled', 'skipped'):
            p = subprocess.run(['bash', '-e', '-c', body], env=dict(os.environ, POLICY='success', BUILD=result))
            self.assertEqual(p.returncode == 0, result == 'success')
        for job in WORKFLOW['jobs'].values():
            for step in job.get('steps', []):
                if 'uses' in step:
                    self.assertRegex(step['uses'], r'@[0-9a-f]{40}$')
