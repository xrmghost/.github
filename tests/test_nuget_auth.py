"""Job-scoped GitHub Packages credentials without changing caller configs."""
import os
import pathlib
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / '.github/workflows/ci-dotnet.yml'


class NuGetAuthTests(unittest.TestCase):
    def setUp(self):
        self.job = yaml.safe_load(WORKFLOW.read_text())['jobs']['build']
        self.step = next(s for s in self.job['steps'] if s.get('name', '').startswith('Authenticate caller'))

    def test_permissions_and_order(self):
        self.assertEqual(self.job['permissions'], {'contents': 'read', 'packages': 'read'})
        self.assertEqual(self.step['env'], {'NUGET_TOKEN': '${{ github.token }}', 'NUGET_USER': '${{ github.actor }}'})
        steps = self.job['steps']
        self.assertLess(steps.index(self.step), next(i for i, s in enumerate(steps) if s.get('run', '').startswith('dotnet build')))

    def run_auth(self, configs, success=True):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for name, sources in configs.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('<configuration><packageSources>' + ''.join(
                    f'<add key="{key}" value="{url}" />' for key, url in sources) + '</packageSources></configuration>')
            before = {name: (root / name).read_bytes() for name in configs}
            output = root / 'runner-env'
            result = subprocess.run(['bash', '-e', '-c', self.step['run']], cwd=root,
                                    env={**os.environ, 'GITHUB_ENV': str(output), 'NUGET_USER': 'test-actor', 'NUGET_TOKEN': 'test-placeholder'},
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertNotIn('test-placeholder', result.stdout + result.stderr)
            self.assertEqual(before, {name: (root / name).read_bytes() for name in configs})
            return output.read_text() if output.exists() else ''

    def test_sources_and_nested_configs(self):
        actual = self.run_auth({'nuget.config': [('github', 'https://nuget.pkg.github.com/example/index.json'), ('public', 'https://api.nuget.org/v3/index.json')],
                                'src/NuGet.Config': [('private', 'https://nuget.pkg.github.com/another/index.json')]})
        self.assertEqual(actual, ''.join(f'NuGetPackageSourceCredentials_{key}=Username=test-actor;Password=test-placeholder;ValidAuthenticationTypes=Basic\n' for key in ['github', 'private']))

    def test_no_token_to_other_hosts_or_plain_http(self):
        self.assertEqual(self.run_auth({'nuget.config': [('other', 'https://packages.example/index.json'), ('http', 'http://nuget.pkg.github.com/example/index.json'), ('lookalike', 'https://nuget.pkg.github.com.example/index.json')]}), '')
        self.assertEqual(self.run_auth({}), '')

    def test_ambiguous_source_fails_closed(self):
        self.assertEqual(self.run_auth({'nuget.config': [('github', 'https://nuget.pkg.github.com/example/index.json')],
                                       'src/nuget.config': [('github', 'https://packages.example/index.json')]}, success=False), '')


if __name__ == '__main__':
    unittest.main()
