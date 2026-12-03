"""Exercise the published Windows gates without claiming to emulate MSBuild."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = yaml.safe_load(Path('.github/workflows/ci-dotnet-windows.yml').read_text())


def script(name, job='build'):
    step = next(s for s in WORKFLOW['jobs'][job]['steps'] if s.get('name') == name)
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
                       CMAKE_SOURCE='native', CMAKE_ARGS='', MINIMUM='1', ARCHITECTURES='x86,x64')
            for arch in ('x86', 'x64'):
                p = root / f'trx-{arch}-net472'
                p.mkdir()
                (p / 'result.trx').write_text('<TestRun xmlns="urn:test"><UnitTestResult outcome="Passed"/><UnitTestResult outcome="NotExecuted"/></TestRun>')
                (root / f'native-{arch}.xml').write_text('<testsuite><testcase/><testcase><skipped/></testcase></testsuite>')
            def run():
                return subprocess.run(['python3', '-c', body], env=env, cwd=tmp, capture_output=True)
            self.assertEqual(run().returncode, 0)
            evidence = json.loads((root / 'ci-evidence.json').read_text())
            self.assertEqual(evidence['tests'], 4)
            self.assertEqual(evidence['architectures'], ['x86', 'x64'])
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

    def test_minimum_applies_to_every_lane_not_to_the_sum(self):
        body = script('Count successful executed tests in every lane')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for arch in ('x86', 'x64'):
                p = root / f'trx-{arch}-net472'
                p.mkdir()
                (p / 'r.trx').write_text('<TestRun xmlns="urn:test"><UnitTestResult outcome="Passed"/></TestRun>')
            def run(minimum):
                env = dict(os.environ, RUNNER_TEMP=tmp, FRAMEWORKS='["net472"]', CMAKE_SOURCE='', CMAKE_ARGS='',
                           MINIMUM=minimum, ARCHITECTURES='x86,x64')
                return subprocess.run(['python3', '-c', body], env=env, cwd=tmp, capture_output=True).returncode
            self.assertEqual(run('1'), 0)
            self.assertNotEqual(run('2'), 0)  # sum is 2, but each lane has 1

    def test_evidence_records_effective_options(self):
        body = script('Count successful executed tests in every lane')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'trx-x64-net472').mkdir()
            (root / 'trx-x64-net472/r.trx').write_text('<TestRun xmlns="urn:test"><UnitTestResult outcome="Passed"/></TestRun>')
            env = dict(os.environ, RUNNER_TEMP=tmp, FRAMEWORKS='["net472"]', CMAKE_SOURCE='', MINIMUM='1',
                       ARCHITECTURES='x64', CMAKE_ARGS='-DFOO=1\n\n -DBAR=a/b ')
            self.assertEqual(subprocess.run(['python3', '-c', body], env=env, cwd=tmp).returncode, 0)
            evidence = json.loads((root / 'ci-evidence.json').read_text())
            self.assertEqual(evidence['architectures'], ['x64'])
            self.assertEqual(evidence['cmake-args'], ['-DFOO=1', '-DBAR=a/b'])

    def test_single_architecture_does_not_require_the_other(self):
        body = script('Count successful executed tests in every lane')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'trx-x86-net472').mkdir()
            (root / 'trx-x86-net472/r.trx').write_text('<TestRun xmlns="urn:test"><UnitTestResult outcome="Passed"/></TestRun>')
            env = dict(os.environ, RUNNER_TEMP=tmp, FRAMEWORKS='["net472"]', CMAKE_SOURCE='', CMAKE_ARGS='',
                       MINIMUM='1', ARCHITECTURES='x86')
            self.assertEqual(subprocess.run(['python3', '-c', body], env=env, cwd=tmp).returncode, 0)
            evidence = json.loads((root / 'ci-evidence.json').read_text())
            self.assertEqual(list(evidence['lanes']), ['x86/net472'])
            self.assertEqual(evidence['cmake-args'], [])
            env['ARCHITECTURES'] = 'x64'
            self.assertNotEqual(subprocess.run(['python3', '-c', body], env=env, cwd=tmp).returncode, 0)


def policy(**overrides):
    body = script('Validate caller gates and immutable references', 'policy')
    env = dict(os.environ, TESTS='real', WARNINGS='true', CANCELLED='true', MINIMUM='1',
               FRAMEWORKS='["net472"]', PATHS='[]', ARCHITECTURES='x86,x64', CMAKE_ARGS='',
               CMAKE_SOURCE='native')
    env.update(overrides)
    with tempfile.TemporaryDirectory() as tmp:  # the policy scans the caller's workflows, not ours
        workflows = Path(tmp) / '.github/workflows'
        workflows.mkdir(parents=True)
        (workflows / 'caller.yml').write_text('jobs: {a: {steps: [{uses: "x/y@' + '0' * 40 + '"}]}}')
        return subprocess.run(['python3', '-c', body], env=env, cwd=tmp, capture_output=True).returncode


class Inputs(unittest.TestCase):
    def test_defaults_preserve_today_behaviour(self):
        inputs = WORKFLOW[True]['workflow_call']['inputs']
        self.assertEqual(inputs['architectures']['default'], 'x86,x64')
        self.assertEqual(inputs['cmake-args']['default'], '')
        self.assertEqual(policy(), 0)

    def test_architectures_accepts_only_a_nonempty_subset(self):
        for ok in ('x86', 'x64', 'x86,x64', 'x64,x86', 'x86, x64'):
            self.assertEqual(policy(ARCHITECTURES=ok), 0, ok)
        for bad in ('', ',', 'x86,', 'arm64', 'x86,arm64', 'X86', 'x86,x86', 'x86;x64', 'x86 x64', 'any', 'all'):
            self.assertNotEqual(policy(ARCHITECTURES=bad), 0, bad)

    def test_cmake_args_accepts_only_define_forms(self):
        for ok in ('', '-DFOO=ON', '-DFOO_1=a/b.c-d:e,f+g\n-DBAR=', '\n-DFOO=1\n\n'):
            self.assertEqual(policy(CMAKE_ARGS=ok), 0, repr(ok))
        for bad in ('-Dfoo=1', '-DFOO', '-D=1', '-UFOO', '--fresh', '-G Ninja', '-DFOO=a b', '-DFOO=$(id)',
                    '-DFOO=a;b', '-DFOO=`id`', '-DFOO="x"', "-DFOO='x'", '-DFOO=1 -DBAR=2', '-DFOO:BOOL=ON',
                    '-DFOO=1&&x', '-DFOO=${X}', '-DFOO=a|b', '-DFOO=a>b', '-DFOO=\\x', 'FOO=1',
                    '-DFOO=1\n-DBAR=$HOME', '-DCMAKE_C_FLAGS=/W0', '-DCMAKE_CXX_FLAGS_RELEASE=x',
                    '-DCMAKE_COMPILE_WARNING_AS_ERROR=OFF'):
            self.assertNotEqual(policy(CMAKE_ARGS=bad), 0, repr(bad))

    def test_cmake_args_reject_code_injecting_and_gate_removing_names(self):
        for bad in ('-DCMAKE_PROJECT_INCLUDE=x.cmake', '-DCMAKE_PROJECT_INCLUDE_BEFORE=x', '-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES=x',
                    '-DCMAKE_PROJECT_NAME_INCLUDE=x', '-DCMAKE_TOOLCHAIN_FILE=t.cmake',
                    '-DCMAKE_USER_MAKE_RULES_OVERRIDE=r', '-DCMAKE_USER_MAKE_RULES_OVERRIDE_CXX=r',
                    '-DCMAKE_SUPPRESS_DEVELOPER_WARNINGS=ON', '-DCMAKE_SUPPRESS_DEVELOPER_ERRORS=ON',
                    '-DCMAKE_ERROR_DEPRECATED=OFF', '-DCMAKE_WARN_DEPRECATED=OFF'):
            self.assertNotEqual(policy(CMAKE_ARGS='-DOK=1\n' + bad), 0, bad)
        # equivalent spellings that would inject CMake code or a cache are not -D<NAME>=<VALUE>
        for bad in ('-DCMAKE_TOOLCHAIN_FILE:FILEPATH=t', '-DX:STRING=1', '-C cache.cmake', '-Ccache.cmake', '-P script.cmake',
                    '--toolchain t.cmake', '--toolchain=t.cmake', '-D CMAKE_TOOLCHAIN_FILE=t', '-dCMAKE_TOOLCHAIN_FILE=t'):
            self.assertNotEqual(policy(CMAKE_ARGS=bad), 0, bad)
        for ok in ('-DCMAKE_PROJECT_NAME=x', '-DCMAKE_BUILD_TYPE=Release', '-DMY_TOOLCHAIN_FILE=x'):
            self.assertEqual(policy(CMAKE_ARGS=ok), 0, ok)

    def test_cmake_args_without_native_source_is_rejected(self):
        self.assertNotEqual(policy(CMAKE_ARGS='-DFOO=1', CMAKE_SOURCE=''), 0)
        self.assertEqual(policy(CMAKE_ARGS='', CMAKE_SOURCE=''), 0)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_powershell_step_revalidates_and_orders_arguments(self):
        text = next(s['run'] for s in WORKFLOW['jobs']['build']['steps'] if s.get('shell') == 'pwsh')
        prelude = text.split('foreach ($arch in $architectures)', 1)[0]
        def run(**env):
            full = {**os.environ, 'FRAMEWORKS': '["net472"]', 'PROJECT': 'p', 'CMAKE_SOURCE': 'native', 'ARCHITECTURES': 'x86,x64', 'CMAKE_ARGS': '', **env}
            return subprocess.run(['pwsh', '-NoProfile', '-Command', prelude + "; $architectures -join '|'; $callerArgs -join '|'"],
                                  env=full, capture_output=True, text=True)
        good = run(ARCHITECTURES='x64', CMAKE_ARGS='-DFOO=1\n-DBAR=a/b')
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(good.stdout.split(), ['x64', '-DFOO=1|-DBAR=a/b'])
        for env in ({'ARCHITECTURES': 'arm64'}, {'ARCHITECTURES': ''}, {'ARCHITECTURES': 'x86,x86'},
                    {'CMAKE_ARGS': '-DFOO=1;rm'}, {'CMAKE_ARGS': '-Dfoo=1'}, {'CMAKE_ARGS': '--fresh'},
                    {'CMAKE_ARGS': '-DCMAKE_TOOLCHAIN_FILE=t'}, {'CMAKE_ARGS': '-DCMAKE_PROJECT_INCLUDE=x'},
                    {'CMAKE_ARGS': '-DCMAKE_USER_MAKE_RULES_OVERRIDE_C=x'}, {'CMAKE_ARGS': '-DCMAKE_SUPPRESS_DEVELOPER_WARNINGS=ON'},
                    {'CMAKE_ARGS': '-DCMAKE_WARN_DEPRECATED=OFF'}, {'CMAKE_ARGS': '-DCMAKE_C_FLAGS=/W0'}):
            self.assertNotEqual(run(**env).returncode, 0, env)
        order = text.index('$callerArgs + @(')
        self.assertLess(text.index("'-Werror=deprecated'"), order)
        self.assertLess(order, text.index("'-DCMAKE_COMPILE_WARNING_AS_ERROR=ON'"))
