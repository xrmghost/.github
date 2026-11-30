"""D-21: separate repository writer and read-only service catalog token."""
import copy
import pathlib
import re
import unittest

import yaml


WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / '.github/workflows/bot-merge.yml'


def validate(workflow):
    steps = workflow['jobs']['merge']['steps']
    tokens = {s['id']: s['with'] for s in steps if 'create-github-app-token@' in s.get('uses', '')}
    assert set(tokens) == {'app', 'catalog'}
    assert tokens['app']['repositories'] == '${{ github.event.repository.name }}'
    assert tokens['catalog']['repositories'] == 'loom'
    for name, permissions in [('app', {'permission-contents': 'write', 'permission-pull-requests': 'write'}),
                              ('catalog', {'permission-contents': 'read'})]:
        assert {k: v for k, v in tokens[name].items() if k.startswith('permission-')} == permissions
        assert tokens[name]['owner'] == '${{ github.repository_owner }}'
    consumers = [s for s in steps if 'steps.catalog.outputs.token' in str(s)]
    assert len(consumers) == 1
    assert sum(str(s).count('steps.catalog.outputs.token') for s in steps) == 1
    step = consumers[0]
    assert step['env']['CATALOG_TOKEN'] == '${{ steps.catalog.outputs.token }}'
    script = step['with']['script']
    assert script.count('env.CATALOG_TOKEN') == 1
    assert script.count('env.APP_TOKEN') == 1
    assert script.count('catalogReader') == 2
    assert "const catalogReader=new github.constructor({auth:env.CATALOG_TOKEN});" in script
    assert "catalogReader.rest.repos.getContent({owner,repo:'loom',path:'catalog/repos.json',ref:env.SERVICE_SHA})" in script
    assert "if(r!==repo&&r!=='.github') fail('unauthorized content repository');" in script
    calls = re.findall(r'writer\.rest\.\w+\.\w+\(\{([^\n]+)', script)
    assert len(calls) == script.count('writer.') == 3
    assert all(c.startswith('owner,repo,') and 'repo:' not in c for c in calls)
    assert sum(str(s).count('steps.app.outputs.token') for s in steps) == 1


class TokenBoundaryTests(unittest.TestCase):
    def test_delivery(self):
        validate(yaml.safe_load(WORKFLOW.read_text()))

    def test_reject_writer_on_loom(self):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        for token, key, value in [('app', 'repositories', 'loom'),
                                  ('catalog', 'permission-contents', 'write'),
                                  ('catalog', 'permission-pull-requests', 'write')]:
            changed = copy.deepcopy(workflow)
            next(s for s in changed['jobs']['merge']['steps'] if s.get('id') == token)['with'][key] = value
            with self.subTest(token=token, key=key), self.assertRaises(AssertionError):
                validate(changed)

    def test_reject_other_catalog_token_use(self):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        script_step = workflow['jobs']['merge']['steps'][-1]
        script_step['env']['APP_TOKEN'] = '${{ steps.catalog.outputs.token }}'
        with self.assertRaises(AssertionError):
            validate(workflow)


if __name__ == '__main__':
    unittest.main()
