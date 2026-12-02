"""Exercise offline diagnostics and conditional preview without Azure access."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

WORKFLOW = yaml.safe_load(Path('.github/workflows/ci-bicep.yml').read_text())


class BicepCI(unittest.TestCase):
    def test_strict_build(self):
        step = next(s for s in WORKFLOW['jobs']['build']['steps'] if s.get('name') == 'Lint and build with warnings as errors')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stub = root / 'bicep'
            stub.write_text('#!/bin/bash\nif test "${WARN:-}" = yes; then echo "Warning no-unused-params: new warning"; fi\nwhile test "$#" -gt 0; do if test "$1" = --outfile; then echo "{}" > "$2"; fi; shift; done\nexit "${FAIL:-0}"\n')
            stub.chmod(0o755)
            def run(good=True, **extra):
                out = root / 'compiled'
                if out.exists():
                    for p in out.iterdir(): p.unlink()
                    out.rmdir()
                env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'], FILES='["main.bicep"]', BICEP_OUTPUT=str(out), **extra)
                result = subprocess.run(['bash', '-e', '-c', step['run']], cwd=tmp, env=env, capture_output=True)
                self.assertEqual(result.returncode == 0, good, result.stderr.decode())
            run()
            run(False, WARN='yes')
            run(False, FAIL='1')
            for core in ({'enabled': False}, {'rules': {'no-unused-params': {'level': 'off'}}}):
                (root / 'bicepconfig.json').write_text(json.dumps({'analyzers': {'core': core}}))
                run(False)

    def test_preview_boundary_and_cancelled_gate(self):
        self.assertNotIn('id-token', WORKFLOW['jobs']['build'].get('permissions', {}))
        preview = WORKFLOW['jobs']['what-if']
        self.assertEqual(preview['permissions'], {'contents': 'read', 'id-token': 'write'})
        command = preview['steps'][-1]['run']
        self.assertIn('deployment group what-if', command)
        self.assertNotIn('deployment group create', command)
        self.assertIn('ProviderNoRbac', command)
        gate = WORKFLOW['jobs']['ci']['steps'][0]['run']
        for enabled, result in [('false', 'skipped'), ('true', 'success'), ('true', 'skipped'), ('true', 'cancelled'), ('false', 'cancelled')]:
            p = subprocess.run(['bash', '-e', '-c', gate], env=dict(os.environ, POLICY='success', BUILD='success', EXPECTED=enabled, PREVIEW=result), capture_output=True)
            self.assertEqual(p.returncode == 0, (enabled, result) in [('false', 'skipped'), ('true', 'success')])
