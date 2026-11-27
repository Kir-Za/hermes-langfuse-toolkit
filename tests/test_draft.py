"""Draft bytes stay outside the target home until an explicit approved transaction."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from hermes_langfuse_toolkit import Config, using, sync, reconcile
from hermes_langfuse_toolkit import cli
from test_reconcile import SkillsAPI, bundle


class DraftTests(unittest.TestCase):
    def fixture(self, root):
        home = root / 'live'
        home.mkdir()
        config = Config(role='gimp', profile='default', home=home, package='media-role',
                        langfuse_base_url='http://localhost', status_home=home)
        return home, config, SkillsAPI(bundle(), version=7)

    def test_external_full_bundle_is_reviewed_without_changing_live_home_then_applied_exactly(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, config, server = self.fixture(root)
            with using(config), patch.object(reconcile, 'api', side_effect=server), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                original = bundle()
                sync.activate(home, 'gimp', 7, original, refresh=False)
                (home / 'config.yaml').write_bytes(b'operator: unchanged\r\n')
                before = {str(p.relative_to(home)): p.read_bytes() for p in home.rglob('*') if p.is_file()}
                desired = dict(original, **{'SOUL.md': 'Exact operator text\r\nЯ\r\n',
                                            'skills/media-role/references/new.md': 'New draft reference\r\n'})
                draft = root / 'draft.json'
                draft.write_bytes(json.dumps(desired, ensure_ascii=False).encode())
                review = root / 'review.json'
                result = cli.candidate(config, review, bundle=draft)
                self.assertEqual(result['sha256'], hashlib.sha256(review.read_bytes()).hexdigest())
                self.assertEqual({str(p.relative_to(home)): p.read_bytes() for p in home.rglob('*') if p.is_file()}, before)
                self.assertTrue(all(method == 'GET' for _, method, _ in server.calls))
                approved = cli.approved(config, review, result['sha256'])
                self.assertEqual(approved['files'], desired)
                self.assertEqual(approved['expected_local'], original)
                self.assertIsNone(approved['expected_snapshot']['skills/media-role/references/new.md'])
                applied = reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approved)
                self.assertEqual(applied['remote_version'], 8)
                for name, text in desired.items():
                    self.assertEqual((home / name).read_bytes(), text.encode())
                self.assertEqual((home / 'config.yaml').read_bytes(), before['config.yaml'])
                self.assertEqual((home / 'memories/USER.md').read_bytes(), original['memories/USER.md'].encode())
                backup = next((home / '.media-sync/backups').rglob('snapshot.json'))
                self.assertEqual(json.loads(backup.read_bytes())['files'], {'SOUL.md': original['SOUL.md']})
                self.assertEqual(server.production, 8)

    def test_primary_crlf_survives_approved_publication_recovery_and_roundtrip(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, config, server = self.fixture(root)
            primary = 'skills/media-role/SKILL.md'
            original = dict(bundle())
            original[primary] = original[primary].replace('\n', '\r\n')
            server = SkillsAPI(original, version=7)
            with using(config), patch.object(reconcile, 'api', side_effect=server), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                sync.activate(home, 'gimp', 7, original, refresh=False)
                desired = dict(original)
                desired[primary] = original[primary] + 'Exact operator Я\r\n'
                draft, review = root / 'draft.json', root / 'review.json'
                draft.write_bytes(json.dumps(desired, ensure_ascii=False).encode())
                result = cli.candidate(config, review, bundle=draft)
                approval = cli.approved(config, review, result['sha256'])
                self.assertEqual(approval['files'], desired)
                self.assertEqual(approval['expected_local'], original)
                atomic = sync.atomic_text
                def interrupted(path, text):
                    atomic(path, text)
                    if path == home / primary:
                        raise SystemExit(73)
                with patch.object(sync, 'atomic_text', side_effect=interrupted), self.assertRaises(SystemExit):
                    reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                self.assertEqual(json.loads((home / '.media-sync/candidate.json').read_bytes())['files'], desired)
                self.assertEqual(json.loads((home / '.media-sync/publication.json').read_bytes())['files'], desired)
                self.assertEqual(json.loads((home / '.media-sync/journal.json').read_bytes())[primary], original[primary])
                sync.recover(home)
                self.assertEqual((home / primary).read_bytes(), original[primary].encode())
                resumed = reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                self.assertEqual(resumed['remote_version'], 8)
                self.assertEqual(sync.decode_skill(server.versions[8], 'gimp'), desired)
                self.assertEqual((home / primary).read_bytes(), desired[primary].encode())
                self.assertEqual(reconcile.reconcile(home, 'gimp', mode='check')['action'], 'noop')
                self.assertTrue(sync.last_good_valid(home, 'gimp'))
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
                self.assertEqual([method for _, method, _ in server.calls].count('PATCH'), 1)

    def test_unapproved_local_drift_blocks_before_post_and_receipt_cannot_rebaseline_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, config, server = self.fixture(root)
            with using(config), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                sync.activate(home, 'gimp', 7, bundle(), refresh=False)
                desired = dict(bundle(), **{'SOUL.md': 'Draft only\r\n'})
                draft = root / 'draft.json'
                draft.write_text(json.dumps(desired))
                with patch.object(reconcile, 'api', side_effect=server):
                    result = cli.candidate(config, root / 'review.json', bundle=draft)
                approval = cli.approved(config, root / 'review.json', result['sha256'])
                original = (home / 'SOUL.md').read_bytes()
                (home / 'SOUL.md').write_bytes(b'new unapproved local edit')
                with patch.object(reconcile, 'api', side_effect=server), self.assertRaisesRegex(ValueError, 'approved candidate changed'):
                    reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                self.assertFalse(any(method == 'POST' for _, method, _ in server.calls))
                (home / 'SOUL.md').write_bytes(original)
                def racing(path, method='GET', payload=None):
                    response = server(path, method, payload)
                    if method == 'POST':
                        (home / 'SOUL.md').write_bytes(b'changed after POST')
                    return response
                with patch.object(reconcile, 'api', side_effect=racing), self.assertRaisesRegex(ValueError, 'approved local snapshot changed'):
                    reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                receipt_path = home / '.media-sync/publication.json'
                receipt_bytes = receipt_path.read_bytes()
                receipt = json.loads(receipt_bytes)
                self.assertEqual(receipt['expected_local'], bundle())
                self.assertEqual(receipt['expected_snapshot']['SOUL.md'], bundle()['SOUL.md'])
                self.assertEqual(receipt['files'], desired)
                with patch.object(reconcile, 'api', side_effect=server), self.assertRaisesRegex(ValueError, 'approved local snapshot changed'):
                    reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                self.assertEqual(receipt_path.read_bytes(), receipt_bytes)
                self.assertEqual(server.production, 7)
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
                (home / 'SOUL.md').write_bytes(original)
                with patch.object(reconcile, 'api', side_effect=server):
                    resumed = reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
                self.assertEqual(resumed['remote_version'], 8)
                self.assertEqual((home / 'SOUL.md').read_bytes(), desired['SOUL.md'].encode())
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)

    def test_bundle_json_rejects_partial_unsafe_duplicate_wrong_identity_and_oversized_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home, config, server = self.fixture(root)
            with using(config), patch.object(reconcile, 'api', side_effect=server):
                sync.activate(home, 'gimp', 7, bundle(), refresh=False)
                invalid = [json.dumps({'SOUL.md': 'partial'}),
                           json.dumps(dict(bundle(), **{'auth.json': 'forbidden'})),
                           json.dumps(dict(bundle(), **{'skills/media-role/SKILL.md': '---\nname: media-role-other\ndescription: Wrong.\n---\nRules'})),
                           '{"SOUL.md":"first","SOUL.md":"second"}',
                           'x' * (sync.MAX_JOURNAL_BYTES + 1)]
                original = {str(p.relative_to(home)): p.read_bytes() for p in home.rglob('*') if p.is_file()}
                for index, text in enumerate(invalid):
                    draft = root / f'draft-{index}.json'
                    draft.write_text(text)
                    output = root / f'review-{index}.json'
                    with self.subTest(index=index), self.assertRaises(ValueError):
                        cli.candidate(config, output, bundle=draft)
                    self.assertFalse(output.exists())
                self.assertEqual({str(p.relative_to(home)): p.read_bytes() for p in home.rglob('*') if p.is_file()}, original)
                self.assertTrue(all(method == 'GET' for _, method, _ in server.calls))

    def test_abrupt_exit_resumes_external_draft_receipt_without_duplicate_publication(self):
        import subprocess
        import sys
        child = '''import json, os, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[1] + '/tests']
from hermes_langfuse_toolkit import Config, using, sync, reconcile
from test_reconcile import SkillsAPI
root = Path(sys.argv[2]); home = root / 'live'; point = sys.argv[3]
state = root / 'server.json'; saved = json.loads(state.read_bytes())
server = SkillsAPI(); server.versions = {int(k):v for k,v in saved['versions'].items()}
server.production = saved['production']; server.calls = saved['calls']
config = Config(role='gimp', profile='default', home=home, package='media-role', langfuse_base_url='http://localhost', status_home=home)
def api(path, method='GET', payload=None):
 response = server(path, method, payload)
 state.write_text(json.dumps({'versions':server.versions,'production':server.production,'calls':server.calls}))
 if (point == 'uploaded' and '?version=8&' in path) or (point == 'promoted' and method == 'PATCH') or (point == 'lost-post' and method == 'POST'): os._exit(73)
 return response
reconcile.api = api; reconcile.runtime_status = lambda home: {'gateway_state':'stopped'}
real = sync.atomic_text
def atomic(path, text):
 real(path, text)
 if point == 'materialized' and path == home / 'SOUL.md': os._exit(73)
sync.atomic_text = atomic
if point == 'refresh': sync.refresh_prompts = lambda home: os._exit(73)
with using(config): reconcile.reconcile(home, 'gimp', mode='push', refresh=(point == 'refresh'), approval=json.loads((root / 'review.json').read_bytes()))
'''
        for point in ('uploaded', 'promoted', 'materialized', 'refresh', 'lost-post'):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                home, config, server = self.fixture(root)
                with using(config), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                    sync.activate(home, 'gimp', 7, bundle(), refresh=False)
                    desired = dict(bundle(), **{'SOUL.md': 'External approved\r\n',
                                                'skills/media-role/references/new.md': 'Draft reference'})
                    (root / 'draft.json').write_text(json.dumps(desired))
                    with patch.object(reconcile, 'api', side_effect=server):
                        report = cli.candidate(config, root / 'review.json', bundle=root / 'draft.json')
                    approval = cli.approved(config, root / 'review.json', report['sha256'])
                    state = root / 'server.json'
                    state.write_text(json.dumps({'versions': server.versions, 'production': server.production, 'calls': server.calls}))
                    crashed = subprocess.run([sys.executable, '-B', '-c', child, str(Path(__file__).parents[1]), str(root), point], capture_output=True)
                    self.assertEqual(crashed.returncode, 73, crashed.stderr.decode())
                    receipt = json.loads((home / '.media-sync/publication.json').read_bytes())
                    self.assertEqual(receipt['expected_local'], bundle())
                    self.assertEqual(receipt['expected_snapshot']['SOUL.md'], bundle()['SOUL.md'])
                    saved = json.loads(state.read_bytes())
                    server.versions = {int(k): v for k, v in saved['versions'].items()}
                    server.production, server.calls = saved['production'], saved['calls']
                    with patch.object(reconcile, 'api', side_effect=server), patch.object(sync, 'refresh_prompts', return_value=subprocess.CompletedProcess([], 0)):
                        resumed = reconcile.reconcile(home, 'gimp', mode='push', refresh=True,
                                                      approval=None if point == 'uploaded' else approval)
                    self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
                    if point == 'lost-post':
                        self.assertEqual(resumed['action'], 'publication-unknown')
                        self.assertEqual((home / 'SOUL.md').read_bytes(), bundle()['SOUL.md'].encode())
                        self.assertTrue((home / '.media-sync/publication.json').exists())
                    else:
                        self.assertEqual(resumed['remote_version'], 8)
                        self.assertEqual(server.production, 8)
                        self.assertEqual([method for _, method, _ in server.calls].count('PATCH'), 1)
                        for name, text in desired.items():
                            self.assertEqual((home / name).read_bytes(), text.encode())
                        self.assertFalse((home / '.media-sync/publication.json').exists())
                        self.assertFalse((home / '.media-sync/journal.json').exists())


if __name__ == '__main__':
    unittest.main()
