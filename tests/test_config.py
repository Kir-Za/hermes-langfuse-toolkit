"""Generic API must not infer a media deployment or an active Hermes profile."""
import importlib.util
import tempfile
import unittest
from pathlib import Path


class ConfigTests(unittest.TestCase):
    def test_explicit_non_media_policy_is_required_and_materializes_exact_bytes(self):
        self.assertIsNotNone(importlib.util.find_spec('hermes_langfuse_toolkit'), 'standalone library missing')
        from hermes_langfuse_toolkit import Config, using, sync
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            config = Config(role='researcher', profile='default', home=home,
                            package='research-policy', langfuse_base_url='http://localhost', status_home=home)
            files = {'SOUL.md': 'Research\r\n', 'memories/USER.md': 'Operator\r\n',
                     'memories/MEMORY.md': 'Facts', 'skills/research-policy/SKILL.md':
                     '---\nname: research-policy-researcher\ndescription: Use when researching.\n---\nRules'}
            with using(config):
                self.assertTrue(sync.activate(home, 'researcher', 1, files, refresh=False))
                self.assertTrue(sync.last_good_valid(home, 'researcher'))
                self.assertEqual((home / 'SOUL.md').read_bytes(), b'Research\r\n')
                self.assertFalse(sync.managed_path('skills/research-policy/scripts/run.py'))
            with self.assertRaisesRegex(ValueError, 'configuration'):
                sync.validate_files(files)

    def test_legacy_compatibility_is_opt_in_and_reads_old_environment_lazily(self):
        from hermes_langfuse_toolkit import compat, sync
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as root, patch.dict('os.environ', {
                'HERMES_HOME': root, 'MEDIA_ROLE': 'writer', 'MEDIA_SYNC_STATUS_HOME': root,
                'LANGFUSE_BASE_URL': 'http://localhost', 'MEDIA_SYNC_BOOTSTRAP': '1'}):
            with compat.media_context():
                self.assertEqual(sync.REQUIRED, {'SOUL.md', 'memories/USER.md', 'memories/MEMORY.md', 'skills/media-role/SKILL.md'})
                self.assertEqual(compat.current().package, 'media-role')
                self.assertTrue(compat.current().bootstrap)

    def test_explicit_status_authority_and_native_profile_do_not_depend_on_media_flags(self):
        from hermes_langfuse_toolkit import Config, using, sync
        from unittest.mock import patch
        import types
        with tempfile.TemporaryDirectory() as root:
            home, authority = Path(root) / 'profiles/named-profile', Path(root) / 'aggregate'
            config = Config(role='worker', profile='named-profile', home=home, package='company-policy',
                            langfuse_base_url='http://localhost', status_home=authority,
                            hermes_cli='/installation/bin/hermes')
            status = types.ModuleType('gateway.status')
            paths = []
            status.read_runtime_status = lambda path: paths.append(path) or {'gateway_state': 'stopped'}
            with using(config), patch.dict('sys.modules', {'gateway.status': status}), patch.dict('os.environ', {'MEDIA_GATEWAY': '0', 'HERMES_PROFILE': 'wrong'}), patch.object(sync.subprocess, 'run') as native:
                self.assertTrue(sync.status_allows_activation(sync.runtime_status(home)))
                sync.refresh_prompts(home)
                self.assertEqual(paths, [authority / 'gateway_state.json'])
                self.assertEqual(native.call_args.args[0], ['/installation/bin/hermes', '-p', 'named-profile', 'sessions', 'refresh-prompts', '--json'])
                self.assertEqual(native.call_args.kwargs['env']['HERMES_PROFILE'], 'named-profile')

    def test_invalid_configuration_has_no_implicit_home_or_media_defaults(self):
        from hermes_langfuse_toolkit import Config
        values = dict(role='worker', profile='default', home=Path('/explicit/home'), package='policy',
                      langfuse_base_url='http://localhost', status_home=Path('/explicit/authority'))
        for field, value in [('home', None), ('status_home', None), ('home', Path('relative')),
                             ('profile', ''), ('role', 'bad/role'), ('bootstrap', '1'),
                             ('langfuse_base_url', 'http://untrusted.example')]:
            with self.subTest(field=field, value=value), self.assertRaises((TypeError, ValueError)):
                Config(**dict(values, **{field: value}))

    def test_native_profile_layout_is_rejected_before_any_mutation(self):
        from hermes_langfuse_toolkit import Config
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            for home, profile in ((root / 'independent', 'analyst'),
                                  (root / 'profiles/other', 'analyst'),
                                  (root / 'profiles/analyst', 'default')):
                with self.subTest(home=home, profile=profile), self.assertRaisesRegex(ValueError, 'profile.*home|home.*profile'):
                    Config(role='worker', profile=profile, home=home, package='policy',
                           langfuse_base_url='http://localhost', status_home=root)
            self.assertEqual(list(root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
