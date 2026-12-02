"""Exercise the published Windows gates without claiming to emulate MSBuild."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = yaml.safe_load(Path('.github/workflows/ci-dotnet-windows.yml').read_text())


def script(name):
    step = next(s for s in WORKFLOW['jobs']['build']['steps'] if s.get('name') == name)
    return step['run'].split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]


class WindowsCI(unittest.TestCase):
    def test_strict_contract(self):
        build = WORKFLOW['jobs']['build']
        self.assertEqual(build['runs-on'], 'windows-latest')
        text = next(s['run'] for s in build['steps'] if s.get('shell') == 'pwsh')
        for required in ('x86', 'x64', '-warnaserror', '/W4 /WX',
                         'CMAKE_COMPILE_WARNING_AS_ERROR=ON', '--no-tests=error',
                         'RunConfiguration.TargetPlatform=', '$LASTEXITCODE'):
            self.assertIn(required, text)
        self.assertEqual(WORKFLOW['jobs']['ci']['if'], 'always()')
        for job in WORKFLOW['jobs'].values():
            for step in job.get('steps', []):
                if 'uses' in step:
                    self.assertRegex(step['uses'], r'@[0-9a-f]{40}$')

    def test_real_counts_and_each_lane_required(self):
        body = script('Count successful executed tests in every lane')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ, RUNNER_TEMP=tmp, FRAMEWORKS='["net472"]',
                       CMAKE_SOURCE='native', MINIMUM='4')
            for arch in ('x86', 'x64'):
                p = root / f'trx-{arch}-net472'
                p.mkdir()
                (p / 'result.trx').write_text('<TestRun xmlns="urn:test"><UnitTestResult outcome="Passed"/><UnitTestResult outcome="NotExecuted"/></TestRun>')
                (root / f'native-{arch}.xml').write_text('<testsuite><testcase/><testcase><skipped/></testcase></testsuite>')
            def run():
                return subprocess.run(['python3', '-c', body], env=env, cwd=tmp, capture_output=True)
            self.assertEqual(run().returncode, 0)
            self.assertEqual(json.loads((root / 'ci-evidence.json').read_text())['tests'], 4)
            for replacement in ('<testsuite/>', '<testsuite><testcase><failure/></testcase></testsuite>', '<testsuite><testcase><skipped/></testcase></testsuite>'):
                (root / 'native-x86.xml').write_text(replacement)
                self.assertNotEqual(run().returncode, 0)
            (root / 'native-x86.xml').write_text('<testsuite><testcase/></testsuite>')
            (root / 'trx-x64-net472/result.trx').unlink()
            self.assertNotEqual(run().returncode, 0)

    def test_cancelled_and_skipped_never_pass(self):
        body = WORKFLOW['jobs']['ci']['steps'][0]['run']
        for policy, build in [('success', 'success'), ('success', 'cancelled'),
                              ('success', 'skipped'), ('failure', 'success')]:
            result = subprocess.run(['bash', '-e', '-c', body],
                                    env=dict(os.environ, POLICY=policy, BUILD=build))
            self.assertEqual(result.returncode == 0, policy == build == 'success')
