import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from hermes_langfuse_toolkit import Config, using, sync, reconcile
from test_reconcile import SkillsAPI, bundle


class SelectedVersionTests(unittest.TestCase):
    def test_apply_exact_version_keeps_production_and_backs_up_local_edits(self):
        self.assertTrue(hasattr(reconcile, 'apply_version'), 'selected immutable version activation missing')
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            config = Config(role='gimp', profile='default', home=home, package='media-role',
                            langfuse_base_url='http://localhost', status_home=home)
            server = SkillsAPI(bundle(), version=2)
            with using(config):
                sync.activate(home, 'gimp', 2, bundle(), refresh=False)
                (home / 'SOUL.md').write_bytes(b'operator\r\n')
                with patch.object(reconcile, 'api', side_effect=server), patch.object(reconcile, 'runtime_status', return_value=None):
                    self.assertEqual(reconcile.apply_version(home, 'gimp', 2, refresh=False)['action'], 'deferred')
                with patch.object(reconcile, 'api', side_effect=server), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                    result = reconcile.apply_version(home, 'gimp', 2, refresh=False)
                self.assertEqual(result['action'], 'apply')
                self.assertEqual(server.production, 2)
                self.assertTrue(all(method == 'GET' for _, method, _ in server.calls))
                backup = next((home / '.media-sync/backups').rglob('snapshot.json'))
                self.assertEqual(json.loads(backup.read_text())['files']['SOUL.md'], 'operator\r\n')

    def test_approved_candidate_cannot_publish_different_local_bytes(self):
        from hermes_langfuse_toolkit import compat
        with tempfile.TemporaryDirectory() as temporary, compat.media_context():
            home = Path(temporary)
            sync.activate(home, 'gimp', 2, bundle(), refresh=False)
            server = SkillsAPI(bundle(), version=2)
            approval = {'files': dict(bundle(), **{'SOUL.md': 'approved'}),
                        'remote': {'version': 2, 'files': bundle()}, 'base_version': 2}
            (home / 'SOUL.md').write_text('not approved')
            with patch.object(reconcile, 'api', side_effect=server), patch.object(reconcile, 'runtime_status', return_value={'gateway_state': 'stopped'}):
                with self.assertRaisesRegex(ValueError, 'approved candidate changed'):
                    reconcile.reconcile(home, 'gimp', mode='push', refresh=False, approval=approval)
            self.assertTrue(all(method == 'GET' for _, method, _ in server.calls))


if __name__ == '__main__':
    unittest.main()
