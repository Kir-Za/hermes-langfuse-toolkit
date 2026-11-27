"""Small behavior-first safety suite; live API evidence is generated separately."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class SyncTests(unittest.TestCase):
    def setUp(self):
        from hermes_langfuse_toolkit import compat
        context = compat.media_context()
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def test_timer_rejects_another_valid_version_returned_for_pinned_metadata_version(self):
        import os
        from unittest.mock import patch
        from hermes_langfuse_toolkit import sync
        from test_reconcile import bundle, document
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            files = bundle()
            sync.activate(home, 'gimp', 1, files, refresh=False)
            before = {name: (home / name).read_bytes() for name in [*files, '.media-sync/active.json', '.media-sync/candidate.json']}
            wrong = document(dict(files, **{'SOUL.md': 'valid but wrong immutable version'}), version=3)
            with patch.dict(os.environ, {'LANGFUSE_BASE_URL': 'http://localhost',
                                        'LANGFUSE_PUBLIC_KEY': 'fixture', 'LANGFUSE_SECRET_KEY': 'fixture'}), \
                 patch.object(sync, 'request_api', side_effect=[document(files, version=2), wrong]) as api, \
                 patch.object(sync, 'runtime_status', return_value={'gateway_state': 'stopped'}), \
                 patch.object(sync.subprocess, 'run') as refresh:
                refresh.return_value.returncode = 0
                with self.assertRaisesRegex(ValueError, 'immutable version'):
                    sync.synchronize(home, 'gimp')
            self.assertIn('?version=2&includeContent=true', api.call_args.args[3])
            refresh.assert_not_called()
            self.assertEqual({name: (home / name).read_bytes() for name in before}, before)

    def test_role_bundle_validation(self):
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        self.assertTrue(Path(spec.origin).exists(), 'sync component is not implemented')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        bundle = {'SOUL.md': 'Synthetic gimp identity', 'memories/USER.md': 'Synthetic operator', 'memories/MEMORY.md': 'Synthetic rules', 'skills/media-role/SKILL.md': '---\nname: media-role\ndescription: Use when creating media.\n---\nUse GIMP.'}
        self.assertEqual(mod.validate_files(bundle), bundle)
        for path in ['/etc/passwd', '../auth.json', 'config.yaml', 'auth.json', 'skills/media-role/scripts/run.py', 'skills/../auth.json']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                mod.validate_files(dict(bundle, **{path: 'bad'}))


    def test_activation_refuses_local_edits_and_symlinks(self):
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(hasattr(mod, 'activate'), 'activation is not implemented')
        files = {'SOUL.md': 'one', 'memories/USER.md': 'operator', 'memories/MEMORY.md': 'rules', 'skills/media-role/SKILL.md': '---\nname: media-role\ndescription: Use when creating media.\n---\nRules'}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertTrue(mod.activate(home, 'gimp', 1, files, refresh=False))
            self.assertFalse(mod.activate(home, 'gimp', 1, files, refresh=False))
            (home / 'SOUL.md').write_text('local operator edit')
            with self.assertRaises(ValueError):
                mod.activate(home, 'gimp', 2, dict(files, **{'SOUL.md': 'two'}), refresh=False)
            self.assertEqual((home / 'SOUL.md').read_text(), 'local operator edit')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / 'memories').symlink_to(home / 'outside')
            with self.assertRaises(ValueError):
                mod.activate(home, 'gimp', 1, files, refresh=False)
            self.assertFalse((home / 'SOUL.md').exists(), 'all paths must validate before first write')


    def test_native_skill_mapping_and_hash_verification(self):
        import base64, hashlib
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(hasattr(mod, 'decode_skill'), 'native skill mapping is not implemented')
        def item(path, text):
            return {'path': path, 'content': text, 'sha256Hash': base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}
        doc = {'name': 'media-role-gimp', 'version': 1, 'files': [item('SKILL.md', '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nGimp'), item('SOUL.md','Gimp identity'), item('USER.md','synthetic user'), item('MEMORY.md','synthetic rules')]}
        files = mod.decode_skill(doc, 'gimp')
        self.assertIn('memories/USER.md', files)
        with self.assertRaises(ValueError):
            mod.decode_skill(doc, 'obs')
        doc['files'][0]['content'] += 'tamper'
        with self.assertRaises(ValueError):
            mod.decode_skill(doc, 'gimp')


    def test_busy_gateway_defers_bundle_activation(self):
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(hasattr(mod, 'status_allows_activation'), 'idle gate is not implemented')
        self.assertFalse(mod.status_allows_activation({'gateway_state': 'running', 'active_agents': 1}))
        self.assertFalse(mod.status_allows_activation({'gateway_state': 'starting'}))
        self.assertTrue(mod.status_allows_activation({'gateway_state': 'running', 'active_agents': 0}))
        self.assertFalse(mod.status_allows_activation(None))


    def test_unknown_status_defers_entire_sync_unless_explicit_bootstrap(self):
        import base64, hashlib, json, os, sys, types
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        files = {'SOUL.md': 'version one', 'memories/USER.md': 'user', 'memories/MEMORY.md': 'rules',
                 'skills/media-role/SKILL.md': '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nRules'}
        newer = dict(files, **{'SOUL.md': 'version two', 'memories/USER.md': 'new user'})
        mapping = {'SOUL.md': 'SOUL.md', 'memories/USER.md': 'USER.md', 'memories/MEMORY.md': 'MEMORY.md', 'skills/media-role/SKILL.md': 'SKILL.md'}
        doc = {'name': 'media-role-gimp', 'version': 2, 'files': [
            {'path': mapping[name], 'content': text, 'sha256Hash': base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()}
            for name, text in newer.items()]}
        status_module = types.ModuleType('gateway.status')
        setattr(status_module, 'read_runtime_status', lambda path: None)
        for bootstrap in ('0', None, '1'):
            with self.subTest(bootstrap=bootstrap), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                mod.activate(home, 'gimp', 1, files, refresh=False)
                original = {name: (home / name).read_bytes() for name in [*files, '.media-sync/active.json']}
                env = {'LANGFUSE_BASE_URL': 'http://localhost', 'LANGFUSE_PUBLIC_KEY': 'fixture', 'LANGFUSE_SECRET_KEY': 'fixture'}
                if bootstrap is not None:
                    env['MEDIA_SYNC_BOOTSTRAP'] = bootstrap
                with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, {'gateway.status': status_module}), \
                     patch.object(mod, 'request_api', return_value=doc), patch.object(mod.subprocess, 'run') as refresh:
                    refresh.return_value.returncode = 0
                    result = mod.synchronize(home, 'gimp')
                if bootstrap == '1':
                    self.assertTrue(result['changed'])
                    self.assertEqual((home / 'SOUL.md').read_text(), 'version two')
                    refresh.assert_called_once()
                else:
                    self.assertEqual(result['activation'], 'deferred-until-idle')
                    self.assertFalse(result['changed'])
                    self.assertEqual({name: (home / name).read_bytes() for name in original}, original)
                    self.assertEqual(json.loads((home / '.media-sync/candidate.json').read_text())['version'], 2)
                    refresh.assert_not_called()


    def test_interrupted_materialization_restores_last_good_without_network(self):
        import json
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertTrue(hasattr(mod, 'recover'), 'offline recovery is not implemented')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / '.media-sync').mkdir()
            (home / 'SOUL.md').write_text('partly written candidate')
            (home / '.media-sync/journal.json').write_text(json.dumps({'SOUL.md': 'last good', '.media-sync/active.json': None}))
            mod.recover(home)
            self.assertEqual((home / 'SOUL.md').read_text(), 'last good')
            self.assertFalse((home / '.media-sync/journal.json').exists())


    def test_abrupt_exit_recovers_unicode_and_maximum_escaped_bundles(self):
        import json, os, subprocess, sys
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        skill = '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nRules'
        cyrillic = {'SOUL.md': 'Я' * 16000, 'memories/USER.md': 'Ю' * 15999,
                    'memories/MEMORY.md': 'rules!', 'skills/media-role/SKILL.md': skill}
        # Exactly 64,071 UTF-8 bytes, with the required skill header intact.
        cyrillic['memories/MEMORY.md'] += 'x' * (64071 - sum(len(v.encode()) for v in cyrillic.values()))
        escaped = {'SOUL.md': '\x01' * 32768, 'memories/USER.md': '\x02' * 32768,
                   'memories/MEMORY.md': ('"\\\r\n' * 8192), 'skills/media-role/SKILL.md': skill}
        # Exercise all 24 allowed files and the exact 128-KiB content ceiling.
        for i in range(20):
            escaped[f'skills/media-role/references/{i}.md'] = '\x03' * 1024
        escaped['skills/media-role/SKILL.md'] += '\x04' * (131072 - sum(len(v.encode()) for v in escaped.values()))
        child = '''import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('crash_sync', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
home = Path(sys.argv[2])
files = __import__('json').loads((home / '.media-sync/active.json').read_text())['files']
files['SOUL.md'] = 'new candidate identity'
files['skills/media-role/references/added.md'] = 'new reference'
files.pop('skills/media-role/references/0.md', None)
real = m.atomic_text
def crash(path, text):
    real(path, text)
    if path == home / 'SOUL.md':
        os._exit(73)
m.atomic_text = crash
m.activate(home, 'gimp', 2, files, refresh=False)
'''
        for files in (cyrillic, escaped):
            with self.subTest(bundle_bytes=sum(len(v.encode()) for v in files.values())), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                mod.activate(home, 'gimp', 1, files, refresh=False)
                original = {name: (home / name).read_bytes() for name in [*files, '.media-sync/active.json']}
                result = subprocess.run([sys.executable, '-c', child, str(ROOT / 'examples/legacy-shims/sync.py'), tmp], capture_output=True)
                self.assertEqual(result.returncode, 73, result.stderr.decode())
                self.assertEqual((home / 'SOUL.md').read_text(), 'new candidate identity')
                self.assertEqual(json.loads((home / '.media-sync/active.json').read_text())['version'], 1)
                self.assertTrue((home / '.media-sync/journal.json').exists())
                self.assertLessEqual((home / '.media-sync/journal.json').stat().st_size, mod.MAX_JOURNAL_BYTES)
                boot = '''import importlib.util, sys
spec = importlib.util.spec_from_file_location('boot_sync', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
def offline(*args, **kwargs):
    raise ConnectionError('fixture offline')
m.request_api = offline
sys.argv = ['sync.py']
m.main()
'''
                result = subprocess.run([sys.executable, '-c', boot, str(ROOT / 'examples/legacy-shims/sync.py')], capture_output=True,
                                        env=dict(os.environ, HERMES_HOME=tmp, MEDIA_ROLE='gimp', MEDIA_SYNC_BOOTSTRAP='1',
                                                 LANGFUSE_BASE_URL='http://localhost', LANGFUSE_PUBLIC_KEY='fixture', LANGFUSE_SECRET_KEY='fixture'))
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(json.loads(result.stdout)['last_good'], 'validated')
                self.assertEqual({name: (home / name).read_bytes() for name in original}, original)
                self.assertFalse((home / '.media-sync/journal.json').exists())
                self.assertFalse((home / 'skills/media-role/references/added.md').exists())
                # Recovery itself remains idempotent and the active cache is usable.
                mod.recover(home)
                self.assertFalse(mod.activate(home, 'gimp', 1, files, refresh=False))


    def test_legacy_journal_and_writer_share_the_recovery_bound(self):
        import json
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        files = {'SOUL.md': 'Я' * 16000, 'memories/USER.md': '\x01' * 32768, 'memories/MEMORY.md': 'rules',
                 'skills/media-role/SKILL.md': '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nRules'}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            mod.activate(home, 'gimp', 1, files, refresh=False)
            active = home / '.media-sync/active.json'
            # A pre-upgrade writer used ASCII escaping, including nested active JSON.
            active.write_text(json.dumps(json.loads(active.read_text())))
            original = {name: (home / name).read_bytes() for name in [*files, '.media-sync/active.json']}
            before = dict(files, **{'.media-sync/active.json': active.read_text()})
            legacy = json.dumps(before)
            self.assertGreater(len(legacy.encode()), 300000)
            (home / '.media-sync/journal.json').write_text(legacy)
            (home / 'SOUL.md').write_text('mixed candidate')
            mod.recover(home)
            self.assertEqual({name: (home / name).read_bytes() for name in original}, original)
            # A future size-limit change must reject before the first native write,
            # not leave a journal its own recovery refuses.
            with patch.object(mod, 'MAX_JOURNAL_BYTES', 100), self.assertRaises(ValueError):
                mod.activate(home, 'gimp', 2, dict(files, **{'SOUL.md': 'new'}), refresh=False)
            self.assertFalse((home / '.media-sync/journal.json').exists())
            self.assertEqual({name: (home / name).read_bytes() for name in original}, original)


    def test_bootstrap_only_tolerates_offline_with_validated_last_good(self):
        import json, os, subprocess, sys
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        files = {'SOUL.md': 'last good', 'memories/USER.md': 'user', 'memories/MEMORY.md': 'rules',
                 'skills/media-role/SKILL.md': '---\nname: media-role-gimp\ndescription: Use when editing.\n---\nRules'}
        child = '''import importlib.util, sys
spec = importlib.util.spec_from_file_location('offline_sync', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
def offline(*args, **kwargs):
    raise ConnectionError('fixture offline')
m.request_api = offline
sys.argv = ['sync.py']
m.main()
'''
        for case in ('valid', 'corrupt-journal', 'oversized-journal', 'unsafe-journal', 'mixed-files', 'corrupt-active', 'no-active', 'wrong-role'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                mod.activate(home, 'gimp', 1, files, refresh=False)
                if case == 'corrupt-journal':
                    (home / '.media-sync/journal.json').write_text('{broken')
                elif case == 'oversized-journal':
                    (home / '.media-sync/journal.json').write_text('x' * (2 * 1024 * 1024 + 1))
                elif case == 'unsafe-journal':
                    (home / '.media-sync/journal.json').write_text(json.dumps({'../outside': 'unsafe'}))
                elif case == 'mixed-files':
                    (home / 'SOUL.md').write_text('partly materialized candidate')
                elif case == 'corrupt-active':
                    (home / '.media-sync/active.json').write_text('{broken')
                elif case == 'no-active':
                    (home / '.media-sync/active.json').unlink()
                before = {str(p.relative_to(home)): p.read_bytes() for p in home.rglob('*') if p.is_file()}
                env = dict(os.environ, HERMES_HOME=tmp, MEDIA_ROLE='obs' if case == 'wrong-role' else 'gimp', MEDIA_SYNC_BOOTSTRAP='1',
                           LANGFUSE_BASE_URL='http://localhost', LANGFUSE_PUBLIC_KEY='fixture', LANGFUSE_SECRET_KEY='fixture')
                result = subprocess.run([sys.executable, '-c', child, str(ROOT / 'examples/legacy-shims/sync.py')], env=env, capture_output=True)
                report = json.loads(result.stdout)
                self.assertEqual(result.returncode, 0 if case == 'valid' else 1, result.stderr.decode())
                self.assertEqual(report['last_good'], 'validated' if case == 'valid' else 'unverified')
                self.assertEqual(report['status'], 'offline-or-rejected' if case == 'valid' else 'startup-blocked')
                self.assertEqual({name: (home / name).read_bytes() for name in before}, before)


    def test_remote_skill_is_instructions_not_executable(self):
        spec = importlib.util.spec_from_file_location('media_sync', ROOT / 'examples/legacy-shims/sync.py')
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        files = {'SOUL.md': 'identity', 'memories/USER.md': 'user', 'memories/MEMORY.md': 'rules', 'skills/media-role/SKILL.md': '---\nname: media-role\ndescription: Use when editing media.\n---\nRules'}
        for content in ['---\nname: media-role\ndescription: Use when editing.\ndeps: [unreviewed-package]\n---\nRules', files['skills/media-role/SKILL.md'] + '\n!`touch /opt/data/executed`']:
            with self.subTest(content=content), self.assertRaises(ValueError):
                mod.validate_files(dict(files, **{'skills/media-role/SKILL.md': content}))


