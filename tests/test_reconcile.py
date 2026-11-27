"""Disposable homes and an in-memory immutable Skills API; never production."""
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
from hermes_langfuse_toolkit import sync, compat


def bundle():
    return {'SOUL.md': 'identity\r\n', 'memories/USER.md': 'operator',
            'memories/MEMORY.md': 'rules', 'skills/media-role/SKILL.md':
            '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nRules\n'}


def document(files, version=1):
    mapping = {'skills/media-role/SKILL.md': 'SKILL.md', 'memories/USER.md': 'USER.md',
               'memories/MEMORY.md': 'MEMORY.md'}
    return {'name': 'media-role-gimp', 'version': version, 'files': [
        {'path': mapping.get(p, p.removeprefix('skills/media-role/')), 'content': c,
         'sha256Hash': base64.b64encode(hashlib.sha256(c.encode()).digest()).decode()}
        for p, c in files.items()]}


class SkillsAPI:
    def __init__(self, files=None, version=1):
        self.versions = {version: document(files, version)} if files else {}
        self.production = version if files else None
        self.calls = []

    def __call__(self, path, method='GET', payload=None):
        self.calls.append((path, method, payload))
        query = parse_qs(urlsplit(path).query)
        if method == 'POST':
            version = max(self.versions, default=0) + 1
            mapping = {'SKILL.md': 'skills/media-role/SKILL.md', 'USER.md': 'memories/USER.md', 'MEMORY.md': 'memories/MEMORY.md'}
            files = {mapping.get(item['path'], 'skills/media-role/' + item['path'] if item['path'].startswith('references/') else item['path']): item['content'] for item in payload['files']}
            self.versions[version] = document(files, version)
            return {'version': version}
        if method == 'PATCH':
            self.production = int(path.rsplit('/', 1)[1])
            return {}
        version = int(query['version'][0]) if 'version' in query else self.production
        if version not in self.versions:
            raise urllib.error.HTTPError('http://fixture', 404, 'missing', {}, None)
        return self.versions[version]


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        context = compat.media_context()
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def load_reconcile(self):
        from hermes_langfuse_toolkit import reconcile
        return reconcile

    def materialize(self, home, files):
        for path, content in files.items():
            target = home / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode())

    def test_check_existing_home_is_read_only_and_reports_no_baseline_conflict(self):
        self.assertTrue((ROOT / 'examples/legacy-shims/reconcile.py').exists(), 'reconcile CLI is missing')
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            files = bundle()
            self.materialize(home, dict(files, **{'SOUL.md': 'operator edit'}))
            before = {str(p.relative_to(home)): (p.read_bytes(), p.stat().st_mtime_ns)
                      for p in home.rglob('*') if p.is_file()}
            with patch.object(module, 'api', return_value=document(files)) as calls:
                result = module.reconcile(home, 'gimp', mode='check', refresh=False)
            self.assertEqual(result['action'], 'conflict')
            self.assertIsNone(result['base_version'])
            self.assertEqual(result['remote_version'], 1)
            self.assertEqual(result['differences']['local_remote'], ['SOUL.md'])
            self.assertEqual({str(p.relative_to(home)): (p.read_bytes(), p.stat().st_mtime_ns)
                              for p in home.rglob('*') if p.is_file()}, before)
            self.assertFalse((home / '.media-sync').exists())
            self.assertTrue(all(call.args[1:] == () for call in calls.call_args_list))

    def test_extra_categorized_skill_roundtrip_preserves_native_bytes(self):
        files = bundle()
        files['skills/productivity/my-skill/SKILL.md'] = (
            '---\r\ndescription: "Use when checking."\r\nname: my-skill\r\n---\r\nNative bytes\r\n')
        files['skills/productivity/my-skill/references/nested/rules.md'] = 'Я\r\n'
        self.assertEqual(sync.decode_skill(document(files), 'gimp'), files)
        for invalid in (0, -1, True):
            with self.subTest(version=invalid), self.assertRaises(ValueError):
                sync.decode_skill(document(files, invalid), 'gimp')

    def test_collect_excludes_pristine_bundled_catalog_but_includes_native_new_skill(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home, shipped = root / 'home', root / 'shipped'
            self.materialize(home, bundle())
            for index in range(45):
                files = {f'skills/category/shipped-{index}/SKILL.md': 'original metadata is not exported',
                         f'skills/category/shipped-{index}/scripts/tool.py': 'original code'}
                self.materialize(home, files)
                self.materialize(shipped, files)
            extra = {'skills/creative/new-skill/SKILL.md': '---\nname: new-skill\ndescription: Use when needed.\n---\nRules',
                     'skills/creative/new-skill/references/rule.md': 'native reference'}
            self.materialize(home, extra)
            with patch.object(module, 'BUNDLED_SKILLS', shipped / 'skills', create=True):
                collected = module.local_files(home)
            self.assertEqual(collected, dict(bundle(), **extra))
            target = home / 'skills/category/shipped-0/SKILL.md'
            target.write_text('changed')
            with patch.object(module, 'BUNDLED_SKILLS', shipped / 'skills'), self.assertRaisesRegex(ValueError, 'unsupported'):
                module.local_files(home)
            target.write_text('original metadata is not exported')
            (home / 'skills/creative/new-skill/references/no.txt').write_text('never partially upload')
            with patch.object(module, 'BUNDLED_SKILLS', shipped / 'skills'), self.assertRaisesRegex(ValueError, 'unsupported'):
                module.local_files(home)

    def test_check_classifies_three_way_changes_without_writes(self):
        module = self.load_reconcile()
        original = bundle()
        edited = dict(original, **{'SOUL.md': 'local'})
        moved = dict(original, **{'SOUL.md': 'remote'})
        cases = [
            (original, original, 1, 'noop'),
            (edited, original, 1, 'push'),
            (original, moved, 2, 'pull'),
            (original, moved, 1, 'conflict'),
            (edited, moved, 2, 'conflict'),
            (edited, edited, 2, 'adopt'),
            (original, moved, 0, 'conflict'),
            ({p: c for p, c in original.items() if p != 'SOUL.md'}, original, 1, 'conflict'),
        ]
        for local, central, movement, expected in cases:
            with self.subTest(action=expected, movement=movement), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                sync.activate(home, 'gimp', 2 if movement == 0 else 1, original, refresh=False)
                for p in original:
                    (home / p).unlink()
                self.materialize(home, local)
                with patch.object(module, 'remote', return_value={'version': 1 if movement == 0 else movement, 'files': central}):
                    result = module.reconcile(home, 'gimp', mode='check', refresh=False)
                self.assertEqual(result['action'], expected)

    def test_explicit_pull_snapshot_is_narrow_and_backs_up_replaced_deleted_bytes(self):
        original = bundle()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, original, refresh=False)
            edited = dict(original, **{'SOUL.md': 'operator CRLF\r\n',
                                      'skills/media-role/references/local.md': 'local only\r\n'})
            self.materialize(home, edited)
            target = dict(original, **{'SOUL.md': 'remote'})
            self.assertIn('expected_snapshot', __import__('inspect').signature(sync.activate).parameters)
            with self.assertRaises(ValueError):
                sync.activate(home, 'gimp', 2, target, refresh=False,
                              expected_snapshot=dict(edited, **{'SOUL.md': 'stale'}))
            self.assertTrue(sync.activate(home, 'gimp', 2, target, refresh=False, expected_snapshot=edited))
            self.assertEqual((home / 'SOUL.md').read_bytes(), b'remote')
            self.assertFalse((home / 'skills/media-role/references/local.md').exists())
            backups = list((home / '.media-sync/backups').rglob('snapshot.json'))
            self.assertEqual(len(backups), 1)
            saved = json.loads(backups[0].read_text())['files']
            self.assertEqual(saved['SOUL.md'], 'operator CRLF\r\n')
            self.assertEqual(saved['skills/media-role/references/local.md'], 'local only\r\n')
            self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(backups[0].parent.stat().st_mode & 0o777, 0o700)

    def test_auto_pull_commits_only_when_idle_and_then_refreshes_once(self):
        module = self.load_reconcile()
        files = bundle()
        central = {'version': 2, 'files': dict(files, **{'SOUL.md': 'remote bytes'})}
        for status in (None, {'gateway_state': 'running', 'active_agents': 1},
                       {'gateway_state': 'running', 'active_agents': 0}):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                sync.activate(home, 'gimp', 1, files, refresh=False)
                with patch.object(module, 'remote', return_value=central), \
                     patch.object(module, 'runtime_status', return_value=status, create=True), \
                     patch.object(sync.subprocess, 'run') as refresh:
                    refresh.return_value.returncode = 0
                    result = module.reconcile(home, 'gimp')
                idle = status == {'gateway_state': 'running', 'active_agents': 0}
                self.assertEqual(result['action'], 'pull' if idle else 'deferred')
                self.assertEqual((home / 'SOUL.md').read_text(), 'remote bytes' if idle else files['SOUL.md'].replace('\r\n', '\n'))
                self.assertEqual(refresh.call_count, 1 if idle else 0)
                if idle:
                    self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 2)
                    self.assertEqual(refresh.call_args.args[0], ['hermes', '-p', 'default', 'sessions', 'refresh-prompts', '--json'])

    def test_auto_push_uses_langfuse_assigned_version_readback_and_is_idempotent(self):
        module = self.load_reconcile()
        original = bundle()
        server = SkillsAPI(original, version=7)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 7, original, refresh=False)
            (home / 'SOUL.md').write_bytes(b'local change\r\n')
            with patch.object(module, 'api', side_effect=server), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                result = module.reconcile(home, 'gimp', refresh=False)
                again = module.reconcile(home, 'gimp', refresh=False)
                unchanged_pull = module.reconcile(home, 'gimp', mode='pull', refresh=False)
            self.assertEqual(unchanged_pull['action'], 'noop')
            self.assertEqual(result['action'], 'push')
            self.assertEqual(result['remote_version'], 8)
            self.assertEqual(again['action'], 'noop')
            self.assertEqual(server.production, 8)
            self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
            patch_index = next(i for i, row in enumerate(server.calls) if row[1] == 'PATCH')
            self.assertTrue(any('?version=8&includeContent=true' in row[0] for row in server.calls[:patch_index]))
            self.assertEqual(server.calls[patch_index][2], {'labels': ['production']})
            self.assertEqual((home / 'SOUL.md').read_bytes(), b'local change\r\n')
            self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 8)
            self.assertFalse((home / '.media-sync/publication.json').exists())

    def test_publication_retry_resumes_recorded_version_after_upload_or_promotion(self):
        module = self.load_reconcile()
        for failure in ('immutable-readback', 'promoted-response', 'lost-post-response'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                original = bundle()
                server = SkillsAPI(original, version=7)
                sync.activate(home, 'gimp', 7, original, refresh=False)
                (home / 'SOUL.md').write_text('local edit')
                failed = False
                def flaky(path, method='GET', payload=None):
                    nonlocal failed
                    response = server(path, method, payload)
                    trigger = ((failure == 'immutable-readback' and '?version=8&' in path) or
                               (failure == 'promoted-response' and method == 'PATCH') or
                               (failure == 'lost-post-response' and method == 'POST'))
                    if trigger and not failed:
                        failed = True
                        raise ConnectionError('lost response containing secret fixture details')
                    return response
                with patch.object(module, 'api', side_effect=flaky), \
                     patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                    with self.assertRaises(ConnectionError):
                        module.reconcile(home, 'gimp', refresh=False)
                    self.assertTrue((home / '.media-sync/publication.json').exists())
                    result = module.reconcile(home, 'gimp', refresh=False)
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
                if failure == 'lost-post-response':
                    self.assertEqual(result['action'], 'publication-unknown')
                    self.assertTrue((home / '.media-sync/publication.json').exists())
                    self.assertEqual(server.production, 7)
                else:
                    self.assertEqual(result['action'], 'push')
                    self.assertEqual(result['remote_version'], 8)
                    self.assertFalse((home / '.media-sync/publication.json').exists())
                    self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 8)

    def test_explicit_sides_resolve_conflict_without_mutating_history(self):
        module = self.load_reconcile()
        for mode in ('push', 'pull'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                original = bundle()
                central = dict(original, **{'SOUL.md': 'remote'})
                server = SkillsAPI(central, version=2)
                sync.activate(home, 'gimp', 1, original, refresh=False)
                (home / 'SOUL.md').write_bytes(b'local operator\r\n')
                with patch.object(module, 'api', side_effect=server), \
                     patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                    conflict = module.reconcile(home, 'gimp', refresh=False)
                    result = module.reconcile(home, 'gimp', mode=mode, refresh=False)
                self.assertEqual(conflict['action'], 'conflict')
                self.assertEqual(result['action'], mode)
                expected = b'local operator\r\n' if mode == 'push' else b'remote'
                self.assertEqual((home / 'SOUL.md').read_bytes(), expected)
                self.assertEqual(server.versions[2], document(central, 2))
                self.assertEqual(server.production, 3 if mode == 'push' else 2)
                if mode == 'pull':
                    backup = next((home / '.media-sync/backups').rglob('snapshot.json'))
                    self.assertEqual(json.loads(backup.read_text())['files']['SOUL.md'], 'local operator\r\n')

    def test_pending_receipt_interlocks_timer_and_check_never_recovers(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            receipt = home / '.media-sync/publication.json'
            receipt.write_text('{ambiguous durable publication}')
            journal = home / '.media-sync/journal.json'
            journal.write_text(json.dumps({'SOUL.md': 'old bytes'}))
            original = (home / 'SOUL.md').read_bytes()
            with patch.object(sync, 'request_api') as timer_api:
                result = sync.synchronize(home, 'gimp')
            self.assertEqual(result['activation'], 'publication-pending')
            timer_api.assert_not_called()
            self.assertEqual((home / 'SOUL.md').read_bytes(), original)
            with patch.object(module, 'api') as api:
                report = module.reconcile(home, 'gimp', mode='check')
            self.assertEqual(report['action'], 'recovery-required')
            api.assert_not_called()
            self.assertTrue(journal.exists())
            self.assertEqual((home / 'SOUL.md').read_bytes(), original)

    def test_cli_is_json_only_safe_errors_and_nonzero_conflicts(self):
        import contextlib
        import io
        module = self.load_reconcile()
        self.assertTrue(hasattr(module, 'main'), 'CLI entrypoint missing')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.materialize(home, dict(bundle(), **{'SOUL.md': 'private operator content'}))
            with patch.dict(os.environ, {'MEDIA_ROLE': 'gimp', 'HERMES_HOME': tmp}), \
                 patch.object(sys, 'argv', ['reconcile.py', '--mode', 'check']), \
                 patch.object(module, 'api', return_value=document(bundle())), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as stopped:
                    module.main()
            self.assertNotEqual(stopped.exception.code, 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result['role'], 'gimp')
            self.assertEqual(result['action'], 'conflict')
            self.assertNotIn('private operator content', output.getvalue())
            with patch.dict(os.environ, {'MEDIA_ROLE': 'gimp', 'HERMES_HOME': tmp}), \
                 patch.object(sys, 'argv', ['reconcile.py', '--mode', 'check']), \
                 patch.object(module, 'api', side_effect=ConnectionError('SECRET://fixture')), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as stopped:
                    module.main()
            self.assertNotEqual(stopped.exception.code, 0)
            self.assertEqual(json.loads(output.getvalue())['error_type'], 'ConnectionError')
            self.assertNotIn('SECRET', output.getvalue())
            self.assertFalse((home / '.media-sync').exists())

    def test_check_rejects_unapproved_native_metadata_before_reporting_publishable(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            files = bundle()
            files['skills/new-skill/SKILL.md'] = '---\nname: new-skill\ndescription: Use when needed.\nmetadata: {install: unsafe}\n---\nRules'
            self.materialize(home, files)
            with patch.object(module, 'api', side_effect=SkillsAPI()), self.assertRaises(ValueError):
                module.reconcile(home, 'gimp', mode='check')
            self.assertFalse((home / '.media-sync').exists())

    def test_pull_missing_remote_never_creates_and_empty_home_can_adopt_remote(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.materialize(home, bundle())
            server = SkillsAPI()
            with patch.object(module, 'api', side_effect=server), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                result = module.reconcile(home, 'gimp', mode='pull', refresh=False)
            self.assertEqual(result['action'], 'conflict')
            self.assertFalse(any(method != 'GET' for _, method, _ in server.calls))
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.object(module, 'api', side_effect=SkillsAPI(bundle())), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                result = module.reconcile(home, 'gimp', refresh=False)
            self.assertEqual(result['action'], 'pull')
            self.assertEqual((home / 'SOUL.md').read_bytes(), bundle()['SOUL.md'].encode())

    def test_http_body_limit_is_checked_before_any_network_io(self):
        import urllib.request
        with patch.object(urllib.request, 'build_opener') as opener, self.assertRaises(ValueError):
            sync.request_api('http://localhost', 'fixture', 'fixture', '/api/public/skills',
                             'POST', {'content': 'x' * 262144})
        opener.assert_not_called()

    def test_unrepresentable_http_bundle_fails_before_receipt_or_post(self):
        module = self.load_reconcile()
        files = dict(bundle(), **{'SOUL.md': '\x01' * 32768, 'memories/USER.md': '\x02' * 32768})
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.materialize(home, files)
            server = SkillsAPI()
            with patch.object(module, 'api', side_effect=server), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}), self.assertRaises(ValueError):
                module.reconcile(home, 'gimp', refresh=False)
            self.assertFalse((home / '.media-sync/publication.json').exists())
            self.assertFalse(any(method != 'GET' for _, method, _ in server.calls))

    def test_cli_reports_excluded_paths_without_uploading_partial_skill(self):
        import contextlib
        import io
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            files = dict(bundle(), **{'skills/new-skill/SKILL.md': '---\nname: new-skill\ndescription: Use when needed.\n---\nRules',
                                      'skills/new-skill/scripts/run.py': 'PRIVATE CODE NOT RETURNED'})
            self.materialize(home, files)
            with patch.dict(os.environ, {'MEDIA_ROLE': 'gimp', 'HERMES_HOME': tmp}), \
                 patch.object(sys, 'argv', ['reconcile.py', '--mode', 'check']), \
                 patch.object(module, 'api', side_effect=SkillsAPI()), \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as stopped:
                    module.main()
            result = json.loads(output.getvalue())
            self.assertNotEqual(stopped.exception.code, 0)
            self.assertEqual(result['excluded'], ['skills/new-skill/scripts/run.py'])
            self.assertNotIn('PRIVATE CODE', output.getvalue())

    def test_timer_and_explicit_sync_do_not_recover_pending_journal_while_unknown(self):
        import types
        status = types.ModuleType('gateway.status')
        status.read_runtime_status = lambda path: None
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            (home / 'SOUL.md').write_text('interrupted local transaction')
            (home / '.media-sync/journal.json').write_text(json.dumps({'SOUL.md': 'rollback bytes'}))
            with patch.dict(sys.modules, {'gateway.status': status}), \
                 patch.object(sync, 'request_api') as api:
                result = sync.synchronize(home, 'gimp')
            self.assertEqual(result['activation'], 'deferred-until-idle')
            api.assert_not_called()
            self.assertEqual((home / 'SOUL.md').read_text(), 'interrupted local transaction')
            with patch.object(module, 'runtime_status', return_value=None), patch.object(module, 'api') as api:
                result = module.reconcile(home, 'gimp', mode='pull')
            self.assertEqual(result['action'], 'deferred')
            api.assert_not_called()
            self.assertTrue((home / '.media-sync/journal.json').exists())

    def test_abrupt_exit_retries_upload_promotion_and_state_commit_without_duplicates(self):
        import subprocess
        child = '''import json, os, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1] + '/examples/legacy-shims', sys.argv[1] + '/tests']
import reconcile, sync
from test_reconcile import SkillsAPI
home = Path(sys.argv[2])
state_path = home / 'fixture-server.json'
saved = json.loads(state_path.read_text())
server = SkillsAPI()
server.versions = {int(k): v for k, v in saved['versions'].items()}
server.production = saved['production']
server.calls = saved['calls']
point = sys.argv[3]
def api(path, method='GET', payload=None):
    response = server(path, method, payload)
    state_path.write_text(json.dumps({'versions': server.versions, 'production': server.production, 'calls': server.calls}))
    if (point == 'uploaded' and '?version=8&' in path) or (point == 'promoted' and method == 'PATCH'):
        os._exit(73)
    return response
reconcile.api = api
reconcile.runtime_status = lambda home: {'gateway_state': 'stopped'}
real = sync.atomic_text
def atomic(path, text):
    real(path, text)
    if point == 'state' and path == home / '.media-sync/active.json':
        os._exit(73)
sync.atomic_text = atomic
reconcile.reconcile(home, 'gimp', refresh=False)
'''
        module = self.load_reconcile()
        for point in ('uploaded', 'promoted', 'state'):
            with self.subTest(point=point), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                server = SkillsAPI(bundle(), version=7)
                sync.activate(home, 'gimp', 7, bundle(), refresh=False)
                (home / 'SOUL.md').write_bytes(b'operator CRLF\r\n')
                state = home / 'fixture-server.json'
                state.write_text(json.dumps({'versions': server.versions, 'production': server.production, 'calls': server.calls}))
                result = subprocess.run([sys.executable, '-B', '-c', child, str(ROOT), tmp, point], capture_output=True)
                self.assertEqual(result.returncode, 73, result.stderr.decode())
                saved = json.loads(state.read_text())
                server.versions = {int(k): v for k, v in saved['versions'].items()}
                server.production, server.calls = saved['production'], saved['calls']
                with patch.object(module, 'api', side_effect=server), \
                     patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                    resumed = module.reconcile(home, 'gimp', refresh=False)
                self.assertEqual(resumed['remote_version'], 8)
                self.assertEqual([row[1] for row in server.calls].count('POST'), 1)
                self.assertEqual([row[1] for row in server.calls].count('PATCH'), 1)
                self.assertEqual((home / 'SOUL.md').read_bytes(), b'operator CRLF\r\n')
                self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 8)
                self.assertFalse((home / '.media-sync/publication.json').exists())
                self.assertFalse((home / '.media-sync/journal.json').exists())

    def test_races_preserve_created_versions_and_never_promote_unresolved_changes(self):
        module = self.load_reconcile()
        for race in ('local', 'remote', 'busy'):
            with self.subTest(race=race), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                server = SkillsAPI(bundle(), version=7)
                sync.activate(home, 'gimp', 7, bundle(), refresh=False)
                (home / 'SOUL.md').write_text('approved local candidate')
                status = {'gateway_state': 'stopped'}
                def racing(path, method='GET', payload=None):
                    response = server(path, method, payload)
                    if method == 'POST':
                        if race == 'local':
                            (home / 'SOUL.md').write_text('newer operator edit')
                        elif race == 'remote':
                            server.versions[9] = document(dict(bundle(), **{'SOUL.md': 'newer UI version'}), 9)
                            server.production = 9
                        else:
                            status.update(gateway_state='running', active_agents=1)
                    return response
                with patch.object(module, 'api', side_effect=racing), \
                     patch.object(module, 'runtime_status', side_effect=lambda home: status):
                    with self.assertRaises(ValueError):
                        module.reconcile(home, 'gimp', refresh=False)
                    if race != 'busy':
                        with self.assertRaises(ValueError):
                            module.reconcile(home, 'gimp', mode='push', refresh=False)
                    else:
                        self.assertEqual(module.reconcile(home, 'gimp', refresh=False)['action'], 'deferred')
                self.assertIn(8, server.versions)
                self.assertEqual([row[1] for row in server.calls].count('POST'), 1)
                self.assertEqual([row[1] for row in server.calls].count('PATCH'), 0)
                self.assertEqual(server.production, 9 if race == 'remote' else 7)
                self.assertTrue((home / '.media-sync/publication.json').exists())
                self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 7)

    def test_nonregular_managed_targets_and_control_journal_paths_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            os.mkfifo(home / 'SOUL.md')
            with self.assertRaises(ValueError):
                sync.checked(home, 'SOUL.md')
            with self.assertRaises(ValueError):
                sync.journal_entries(home, json.dumps({'.media-sync/publication.json': 'must not rewrite control state'}))
            with self.assertRaises(ValueError):
                sync.journal_entries(home, json.dumps({'.media-sync/backups/' + 'a' * 32 + '/snapshot.json': 'must not replace backups'}))

    def test_extra_skill_references_cannot_smuggle_inline_shell_or_executable_mode(self):
        module = self.load_reconcile()
        files = dict(bundle(), **{'skills/new-skill/SKILL.md': '---\nname: new-skill\ndescription: Use when needed.\n---\nRules',
                                  'skills/new-skill/references/rules.md': '!`arbitrary-code`'})
        with self.assertRaises(ValueError):
            sync.validate_files(files)
        files['skills/new-skill/references/rules.md'] = 'plain text'
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.materialize(home, files)
            (home / 'skills/new-skill/references/rules.md').chmod(0o700)
            with self.assertRaises(ValueError):
                module.local_files(home)

    def test_bootstrap_does_not_start_on_mixed_files_hidden_by_publication_receipt(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            active = (home / '.media-sync/active.json').read_text()
            (home / 'SOUL.md').write_text('partial candidate')
            (home / '.media-sync/journal.json').write_text(json.dumps({'SOUL.md': 'pre-push operator edit', '.media-sync/active.json': active}))
            (home / '.media-sync/publication.json').write_text('durable unknown receipt')
            child = 'import sys; sys.path.insert(0, sys.argv.pop(1)); import sync; sync.main()'
            result = subprocess.run([sys.executable, '-B', '-c', child, str(ROOT / 'examples/legacy-shims')],
                                    env=dict(os.environ, HERMES_HOME=tmp, MEDIA_ROLE='gimp', MEDIA_SYNC_BOOTSTRAP='1'), capture_output=True)
            self.assertEqual(result.returncode, 1, result.stderr.decode())
            self.assertEqual(json.loads(result.stdout)['status'], 'startup-blocked')
            self.assertEqual((home / 'SOUL.md').read_text(), 'pre-push operator edit')
            self.assertTrue((home / '.media-sync/publication.json').exists())

    def test_explicit_pull_restores_operator_edits_even_when_production_version_is_unchanged(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            (home / 'SOUL.md').write_text('operator edit to replace explicitly')
            with patch.object(module, 'api', side_effect=SkillsAPI(bundle())), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                result = module.reconcile(home, 'gimp', mode='pull', refresh=False)
            self.assertEqual(result['action'], 'pull')
            self.assertEqual((home / 'SOUL.md').read_bytes(), bundle()['SOUL.md'].encode())
            backup = next((home / '.media-sync/backups').rglob('snapshot.json'))
            self.assertEqual(json.loads(backup.read_text())['files']['SOUL.md'], 'operator edit to replace explicitly')

    def test_publication_never_promotes_an_assigned_numeric_rollback(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 7, bundle(), refresh=False)
            edited = dict(bundle(), **{'SOUL.md': 'local'})
            self.materialize(home, edited)
            server = SkillsAPI(bundle(), version=7)
            def wrong_version(path, method='GET', payload=None):
                response = server(path, method, payload)
                if method == 'POST':
                    server.versions[6] = document(edited, 6)
                    return {'version': 6}
                return response
            with patch.object(module, 'api', side_effect=wrong_version), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}), self.assertRaises(ValueError):
                module.reconcile(home, 'gimp', refresh=False)
            self.assertEqual(server.production, 7)
            self.assertFalse(any(row[1] == 'PATCH' for row in server.calls))
            self.assertTrue((home / '.media-sync/publication.json').exists())

    def test_retry_completes_pending_refresh_after_a_committed_pull(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            server = SkillsAPI(dict(bundle(), **{'SOUL.md': 'new remote'}), version=2)
            with patch.object(module, 'api', side_effect=server), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}), \
                 patch.object(sync.subprocess, 'run') as refresh:
                refresh.return_value.returncode = 1
                with self.assertRaises(RuntimeError):
                    module.reconcile(home, 'gimp')
                self.assertTrue(json.loads((home / '.media-sync/active.json').read_text())['refresh_pending'])
                refresh.return_value.returncode = 0
                module.reconcile(home, 'gimp')
                self.assertEqual(refresh.call_count, 2)
            self.assertFalse(json.loads((home / '.media-sync/active.json').read_text())['refresh_pending'])
            self.assertFalse(any(row[1] != 'GET' for row in server.calls))

    def test_backup_directory_entries_are_durable_before_native_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            edited = dict(bundle(), **{'SOUL.md': 'operator edit'})
            self.materialize(home, edited)
            calls = []
            real = os.fsync
            def fsync(fd):
                calls.append(os.readlink('/proc/self/fd/' + str(fd)))
                return real(fd)
            real_atomic = sync.atomic_text
            def atomic(path, text):
                calls.append('replace:' + str(path))
                return real_atomic(path, text)
            with patch.object(os, 'fsync', side_effect=fsync), patch.object(sync, 'atomic_text', side_effect=atomic):
                sync.activate(home, 'gimp', 2, bundle(), refresh=False, expected_snapshot=edited)
            self.assertIn(str(home / '.media-sync/backups'), calls)
            self.assertLess(calls.index(str(home / '.media-sync/backups')), calls.index('replace:' + str(home / 'SOUL.md')))

    def test_expected_snapshot_cannot_expand_the_native_allowlist_to_control_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            expected = dict(bundle(), **{'.media-sync/active.json': (home / '.media-sync/active.json').read_text()})
            with self.assertRaises(ValueError):
                sync.activate(home, 'gimp', 2, bundle(), refresh=False, expected_snapshot=expected)

    def test_shared_lock_covers_decision_publication_and_local_adoption(self):
        import fcntl
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            sync.activate(home, 'gimp', 1, bundle(), refresh=False)
            lock = home / '.media-sync/lock'
            with lock.open('w') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                with patch.object(module, 'api') as api:
                    for mode in ('check', 'auto', 'push', 'pull'):
                        self.assertEqual(module.reconcile(home, 'gimp', mode=mode)['action'], 'busy')
                api.assert_not_called()
            (home / 'SOUL.md').write_text('local candidate')
            server = SkillsAPI(bundle())
            def assert_held():
                with lock.open('r') as competitor, self.assertRaises(BlockingIOError):
                    fcntl.flock(competitor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def api(path, method='GET', payload=None):
                assert_held()
                return server(path, method, payload)
            real_activate = sync.activate
            def activate(*args, **kwargs):
                assert_held()
                return real_activate(*args, **kwargs)
            with patch.object(module, 'api', side_effect=api), patch.object(sync, 'activate', side_effect=activate), \
                 patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                self.assertEqual(module.reconcile(home, 'gimp', refresh=False)['action'], 'push')

    def test_publication_retry_refuses_to_replace_external_target_labels(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            server = SkillsAPI(bundle(), version=7)
            sync.activate(home, 'gimp', 7, bundle(), refresh=False)
            (home / 'SOUL.md').write_bytes(b'local reviewed bytes\r\n')
            def interrupted(path, method='GET', payload=None):
                response = server(path, method, payload)
                if '?version=8&' in path:
                    raise ConnectionError('fixture lost readback')
                return response
            with patch.object(module, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                with patch.object(module, 'api', side_effect=interrupted), self.assertRaises(ConnectionError):
                    module.reconcile(home, 'gimp', refresh=False)
                receipt = (home / '.media-sync/publication.json').read_bytes()
                active = (home / '.media-sync/active.json').read_bytes()
                server.versions[8]['labels'] = ['latest', 'staging']
                with patch.object(module, 'api', side_effect=server), self.assertRaisesRegex(ValueError, 'unexpected.*labels'):
                    module.reconcile(home, 'gimp', refresh=False)
                self.assertEqual(server.versions[8]['labels'], ['latest', 'staging'])
                self.assertEqual(server.production, 7)
                self.assertEqual((home / '.media-sync/publication.json').read_bytes(), receipt)
                self.assertEqual((home / '.media-sync/active.json').read_bytes(), active)
                self.assertFalse(any(method == 'PATCH' for _, method, _ in server.calls))
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)
                # A separately reviewed operator action clears the foreign label.
                server.versions[8]['labels'] = ['latest']
                with patch.object(module, 'api', side_effect=server):
                    resumed = module.reconcile(home, 'gimp', refresh=False)
                self.assertEqual(resumed['remote_version'], 8)
                self.assertEqual(server.production, 8)
                self.assertEqual([method for _, method, _ in server.calls].count('POST'), 1)

    def test_unreadable_skill_tree_cannot_be_silently_omitted(self):
        module = self.load_reconcile()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.materialize(home, bundle())
            def unreadable(*args, **kwargs):
                kwargs.get('onerror', lambda error: None)(PermissionError('fixture unreadable skill'))
                return iter(())
            with patch.object(module.os, 'walk', side_effect=unreadable), self.assertRaises(PermissionError):
                module.local_files(home)


if __name__ == '__main__':
    unittest.main()
