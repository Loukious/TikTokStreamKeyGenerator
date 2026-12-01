import builtins
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from Libs import studio_release as studio


class StudioReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name) / 'api-releases.sqlite3'
        self.discovery = studio.StudioReleaseDiscovery(self.cache)
        self.client = Mock()
        self.clock = self.enterContext(patch.object(studio.time, 'monotonic', return_value=100))
        self.enterContext(patch.dict(studio.os.environ, {'TIKTOK_TRON_UPDATE_ENDPOINT': ''}))

    def offer(self, enabled, version):
        self.client.get.return_value.json.return_value = {
            'data': {'settings': {'live_studio_upgrade_windows': {'enable': enabled, 'version': version}}}}

    def test_refresh_queries_api_from_fallback_then_adopts_api_releases(self):
        self.offer(True, '1.41.2')
        self.assertEqual(self.discovery.latest(self.client), '1.41.2')
        self.assertEqual(self.client.get.call_args.args, (studio.STUDIO_SETTINGS_URL,))
        params = self.client.get.call_args.kwargs['params']
        self.assertEqual(params['from_version'], studio.MIN_LIVE_STUDIO_VERSION)
        self.assertEqual(params['version_code'], studio.MIN_LIVE_STUDIO_VERSION)
        self.assertEqual(self.discovery.latest(self.client), '1.41.2')
        self.client.get.assert_called_once()
        self.clock.return_value += studio.CHECK_INTERVAL
        self.offer(True, '1.42.0')
        self.assertEqual(self.discovery.latest(self.client), '1.42.0')
        self.assertEqual(self.client.get.call_args.kwargs['params']['from_version'], '1.41.2')

    def test_restart_offline_keeps_last_api_release_then_retries(self):
        self.offer(True, '1.41.2')
        self.discovery.latest(self.client)
        restarted = studio.StudioReleaseDiscovery(self.cache)
        self.client.get.side_effect = requests.ConnectionError()
        self.assertEqual(restarted.latest(self.client), '1.41.2')
        self.client.get.side_effect = None
        self.offer(True, '1.42.0')
        self.clock.return_value += studio.RETRY_INTERVAL
        self.assertEqual(restarted.latest(self.client), '1.42.0')

    def test_disabled_invalid_missing_and_stale_offers_do_not_downgrade(self):
        self.offer(True, '1.42.0')
        self.discovery.latest(self.client)
        for enabled, version in [(False, '9.9.9'), (True, 'invalid'), (True, '1.12.0')]:
            with self.subTest(enabled=enabled, version=version):
                self.clock.return_value += studio.CHECK_INTERVAL
                self.offer(enabled, version)
                self.assertEqual(self.discovery.latest(self.client), '1.42.0')
        self.clock.return_value += studio.CHECK_INTERVAL
        self.client.get.return_value.json.return_value = {'data': {'settings': {}}}
        self.assertEqual(self.discovery.latest(self.client), '1.42.0')

    def test_works_without_registry_or_installation_file_access(self):
        self.offer(True, '1.41.2')
        original = builtins.__import__
        def import_without_registry(name, *args, **kwargs):
            if name == 'winreg':
                raise AssertionError('Discovery attempted to inspect an installed application')
            return original(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=import_without_registry), \
                patch.object(Path, 'read_text', side_effect=AssertionError('Installation file read')):
            self.assertEqual(self.discovery.latest(self.client), '1.41.2')

    def test_failed_first_check_uses_fallback_without_caching_it_as_api_result(self):
        self.client.get.side_effect = requests.Timeout()
        self.assertEqual(self.discovery.latest(self.client), studio.MIN_LIVE_STUDIO_VERSION)
        with closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM api_releases').fetchone()[0], 0)

    def test_default_discovery_uses_an_anonymous_session(self):
        self.offer(True, '1.41.2')
        with patch.object(studio.requests, 'Session') as session:
            session.return_value.__enter__.return_value = self.client
            self.assertEqual(self.discovery.latest(), '1.41.2')
        session.assert_called_once_with()
        self.assertNotIn('cookies', self.client.get.call_args.kwargs)
        self.assertNotIn('headers', self.client.get.call_args.kwargs)

    def test_explicitly_configured_update_api_remains_supported(self):
        with patch.dict(studio.os.environ, {'TIKTOK_TRON_UPDATE_ENDPOINT': 'https://updates.test/check'}):
            self.client.get.return_value.json.return_value = {'data': {'manifest': {'win32': {'version': '1.44.0'}}}}
            self.assertEqual(self.discovery.latest(self.client), '1.44.0')
        self.assertEqual(self.client.get.call_args.args, ('https://updates.test/check',))
