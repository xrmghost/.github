"""Execute reusable shell steps with isolated lockfiles and package-manager stubs."""
import json
import os
import pathlib
import re
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / '.github/workflows/ci-node.yml'


class NodeManagerTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load(WORKFLOW.read_text())
        self.jobs = self.workflow['jobs']
        self.steps = self.jobs['build']['steps']
        self.select = next(s for s in self.steps if s.get('id') == 'manager')
        self.install = next(s for s in self.steps if s.get('name') == 'Install locked dependencies')
        self.build = next(s for s in self.steps if s.get('name', '').startswith('Build and lint'))
        self.test = next(s for s in self.steps if s.get('if') == "inputs.tests == 'real'")
        self.evidence = next(s for s in self.steps if "zero executed tests" in s.get('run', ''))
        self.temp = tempfile.TemporaryDirectory(prefix='node-managers-', dir='/tmp/opencode')
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name)
        self.directory = self.root / 'nested'
        self.directory.mkdir()
        self.env = {**os.environ, 'GITHUB_OUTPUT': str(self.root / 'outputs'),
                    'GITHUB_WORKSPACE': str(self.root), 'CALLS': str(self.root / 'calls'), 'BUILD_ENV': '{}'}
        for manager in ('npm', 'pnpm'):
            stub = self.root / manager
            stub.write_text('#!/bin/bash\necho "$(basename "$0") $*" >> "$CALLS"\n'
                            'if test -n "${BUILD_CALLS:-}"; then echo "$CI|$NODE_OPTIONS|$EXAMPLE" >> "$BUILD_CALLS"; fi\n'
                            'exit "${FAIL:-0}"\n')
            stub.chmod(0o755)
        self.env['PATH'] = str(self.root) + os.pathsep + self.env['PATH']

    def run_step(self, step, success=True, **env):
        result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', step['run']],
                                cwd=self.directory, env={**self.env, **env}, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result

    def select_manager(self, locks, explicit='', package=None, success=True):
        for lock in ('package-lock.json', 'pnpm-lock.yaml'):
            (self.directory / lock).unlink(missing_ok=True)
        for lock in locks:
            (self.directory / lock).touch()
        (self.directory / 'package.json').write_text(json.dumps(package or {}))
        pathlib.Path(self.env['GITHUB_OUTPUT']).unlink(missing_ok=True)
        result = self.run_step(self.select, success, PACKAGE_MANAGER=explicit)
        output = pathlib.Path(self.env['GITHUB_OUTPUT'])
        if not success:
            self.assertFalse(output.exists())
            return result.stderr
        return dict(line.split('=', 1) for line in output.read_text().splitlines())

    def test_selection_and_ambiguity(self):
        locks = ['package-lock.json', 'pnpm-lock.yaml']
        for manager, lock in zip(('npm', 'pnpm'), locks):
            self.assertEqual(self.select_manager([lock])['name'], manager)
            self.assertEqual(self.select_manager(locks, manager)['name'], manager)
            self.assertIn('Missing lockfile', self.select_manager([], manager, success=False))
        self.assertIn('exactly one lockfile', self.select_manager(locks, success=False))
        self.assertIn('exactly one lockfile', self.select_manager([], success=False))
        self.assertIn('must be npm or pnpm', self.select_manager(locks, 'yarn', success=False))
        self.assertEqual(self.select_manager([locks[1]], package={'packageManager': 'pnpm@8.15.1'})['pnpm-version'], '')
        self.assertEqual(self.select_manager([locks[1]])['pnpm-version'], '10')
        # Detection must not borrow a lockfile from the repository root.
        (self.root / locks[0]).touch()
        self.select_manager([], success=False)

    def test_commands_and_failure_propagation(self):
        for manager in ('npm', 'pnpm'):
            with self.subTest(manager=manager):
                calls = pathlib.Path(self.env['CALLS'])
                calls.unlink(missing_ok=True)
                env = {'PACKAGE_MANAGER': manager}
                self.run_step(self.install, **env)
                self.run_step(self.build, **env)
                self.run_step(self.test, TEST_COMMAND='', **env)
                expected = ([f'{manager} ci'] if manager == 'npm' else [f'{manager} install --frozen-lockfile'])
                delimiter = ' --' if manager == 'npm' else ''
                expected += [f'{manager} run build', f'{manager} run lint{delimiter} --max-warnings=0',
                             f'{manager} test{delimiter} --reporter=junit --outputFile=junit.xml']
                self.assertEqual(calls.read_text().splitlines(), expected)
                for step in (self.install, self.build, self.test):
                    self.run_step(step, False, FAIL='9', TEST_COMMAND='', **env)
                self.run_step(self.test, False, TEST_COMMAND='exit 7', **env)
                self.run_step(self.test, TEST_COMMAND='test "$PACKAGE_MANAGER" = ' + manager, **env)

    def test_build_environment_cannot_weaken_warning_gates(self):
        output = self.root / 'build-env'
        for manager in ('npm', 'pnpm'):
            output.unlink(missing_ok=True)
            self.run_step(self.build, PACKAGE_MANAGER=manager, BUILD_CALLS=str(output),
                          BUILD_ENV=json.dumps({'EXAMPLE': 'https://example.test', 'CI': 'false', 'NODE_OPTIONS': ''}))
            self.assertEqual(output.read_text().splitlines(), ['true|--throw-deprecation|https://example.test'] * 2)
            for invalid in ('[]', '{"EXAMPLE": 1}', 'not json'):
                self.run_step(self.build, False, PACKAGE_MANAGER=manager, BUILD_ENV=invalid)

    def test_shared_evidence_gate(self):
        for manager in ('npm', 'pnpm'):
            for xml, success in [('<testsuite><testcase/></testsuite>', True),
                                 ('<testsuite/>', False),
                                 ('<testsuite><testcase><skipped/></testcase></testsuite>', False),
                                 ('<testsuite><testcase><failure/></testcase></testsuite>', False)]:
                (self.directory / 'junit.xml').write_text(xml)
                self.run_step(self.evidence, success, TESTS='real', PACKAGE_MANAGER=manager)
            (self.directory / 'junit.xml').unlink()
            self.run_step(self.evidence, False, TESTS='real')

    def test_policy_and_final_gate(self):
        policy = self.jobs['policy']['steps'][-1]
        workflows = self.directory / '.github/workflows'
        workflows.mkdir(parents=True)
        fixture = workflows / 'ci.yml'
        env = {'TESTS': 'real', 'WARNINGS': 'true', 'CANCELLED': 'true', 'PATHS': '[]', 'BEFORE': ''}
        fixture.write_text('jobs:\n  node:\n    uses: owner/repo/workflow.yml@' + 'a' * 40 + '\n')
        self.run_step(policy, **env)
        for key in ('WARNINGS', 'CANCELLED'):
            self.run_step(policy, False, **{**env, key: 'false'})
        fixture.write_text('jobs:\n  node:\n    uses: owner/repo/workflow.yml@master\n')
        self.run_step(policy, False, **env)
        final = self.jobs['ci']['steps'][0]
        self.assertEqual(self.jobs['ci']['if'], 'always()')
        self.assertEqual(self.jobs['ci']['needs'], ['policy', 'build'])
        for status in ('success', 'failure', 'cancelled', 'skipped'):
            self.run_step(final, status == 'success', POLICY='success', BUILD=status, EXPECTED='true')
        self.run_step(final, POLICY='success', BUILD='skipped', EXPECTED='false')
        self.run_step(final, False, POLICY='failure', BUILD='skipped', EXPECTED='false')

    def test_wiring_and_pins(self):
        self.assertEqual(self.jobs['build']['defaults']['run']['working-directory'], '${{ inputs.directory }}')
        setup = next(s for s in self.steps if s.get('name') == 'Setup pnpm')
        self.assertEqual(setup['if'], "steps.manager.outputs.name == 'pnpm'")
        self.assertEqual(setup['with']['package_json_file'], '${{ inputs.directory }}/package.json')
        self.assertIs(setup['with']['run_install'], False)
        self.assertEqual(self.build['env']['CI'], 'true')
        self.assertEqual(self.build['env']['NODE_OPTIONS'], '--throw-deprecation')
        self.assertLess(self.steps.index(self.select), self.steps.index(setup))
        self.assertLess(self.steps.index(setup), self.steps.index(self.install))
        for job in self.jobs.values():
            for step in job.get('steps', []):
                if 'uses' in step:
                    self.assertRegex(step['uses'], re.compile(r'^[^@]+@[0-9a-f]{40}$'))


if __name__ == '__main__':
    unittest.main()
