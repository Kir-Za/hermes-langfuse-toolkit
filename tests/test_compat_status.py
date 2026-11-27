"""Preserve legacy authority guards without restricting generic explicit policy."""
import os
from pathlib import Path
import types
import unittest
from unittest.mock import Mock, patch
from hermes_langfuse_toolkit import compat, sync


class LegacyStatusTests(unittest.TestCase):
    def test_shared_status_requires_exact_legacy_root_gateway_and_immediate_valid_profile(self):
        reader = Mock(return_value={'gateway_state': 'running', 'active_agents': 1})
        modules = {'gateway': types.ModuleType('gateway'),
                   'gateway.status': types.SimpleNamespace(read_runtime_status=reader)}
        with compat.media_context(), patch.dict('sys.modules', modules):
            for home in ('/opt/data', '/opt/data/profiles/obs', '/opt/data/profiles/video-review'):
                with self.subTest(home=home), patch.dict(os.environ, {
                        'MEDIA_GATEWAY': '1', 'MEDIA_SYNC_STATUS_HOME': '/opt/data'}, clear=True):
                    self.assertFalse(sync.status_allows_activation(sync.runtime_status(Path(home))))
                    reader.assert_called_with(Path('/opt/data/gateway_state.json'))
            for gateway, root, home in (
                    ('1', '/unsafe', '/opt/data/profiles/obs'),
                    ('1', '/opt/data/', '/opt/data/profiles/obs'),
                    ('0', '/opt/data', '/opt/data/profiles/obs'),
                    (None, '/opt/data', '/opt/data/profiles/obs'),
                    ('1', '/opt/data', '/elsewhere'),
                    ('1', '/opt/data', '/opt/data/profiles'),
                    ('1', '/opt/data', '/opt/data/profiles/obs/nested'),
                    ('1', '/opt/data', '/opt/data/profiles/not_valid')):
                environment = {'MEDIA_SYNC_STATUS_HOME': root}
                if gateway is not None:
                    environment['MEDIA_GATEWAY'] = gateway
                reader.reset_mock()
                with self.subTest(gateway=gateway, root=root, home=home), patch.dict(os.environ, environment, clear=True):
                    with self.assertRaises(ValueError):
                        sync.runtime_status(Path(home))
                    reader.assert_not_called()
            with patch.dict(os.environ, {}, clear=True):
                sync.runtime_status(Path('/explicit/legacy/home'))
                reader.assert_called_with(Path('/explicit/legacy/home/gateway_state.json'))


if __name__ == '__main__':
    unittest.main()
