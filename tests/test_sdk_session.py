"""Hosted Android signing runs TikTok 48.2.4's SDK session (get_seed/get_token) once per device."""
import base64
import os
import unittest
from unittest.mock import patch

from Libs import sdk_session
from Libs import signing_backend as backend

RECORD = {
    'aid': '1233', 'device_id': '7123456789012345678', 'install_id': '7234567890123456789',
    'app_version': '48.2.4', 'identifiers': {'android_id': '0123456789abcdef', 'clientudid': 'c'},
    'fingerprint': {'model': 'Pixel 8', 'brand': 'google', 'os_version': '14', 'os_api': '34'},
    'registration': {'device_token': 'private'}, 'header_sdk': {},
}


class FakeSigner:
    def __init__(self):
        self.calls = []

    def __call__(self, payload, **_):
        self.calls.append(payload)
        exchange = payload['sdk_exchange']
        if 'response_base64' in exchange:
            assert base64.b64decode(exchange['response_base64']) == b'mssdk-' + exchange['exchange'].encode()
            if exchange['exchange'] == 'get_seed':
                return {'success': True, 'seed': 'fixture-seed', 'seed_status': 8}
            if exchange['exchange'] == 'ri_report':
                return {'success': True, 'report_code': 180, 'report_value': 'cmVwb3J0'}
            return {'success': True, 'token': 'fixture-token', 'token_code': 202}
        path = {'get_seed': '/ms/get_seed', 'get_token': '/sdi/get_token', 'ri_report': '/ri/report'}[exchange['exchange']]
        # Like the API: the saved state comes back moved on.
        state = dict(exchange.get('device_state') or {'battery_level': 50, 'reported_root_state': {'bootloader': 'unlocked'}})
        state['uses'] = state.get('uses', 0) + 1
        return {'success': True, 'url': 'https://mssdk-va.tiktokv.com' + path + '?aid=1233',
                'headers': {'content-type': 'application/octet-stream', 'x-argus': 'a'},
                'body_base64': base64.b64encode(b'\x01\x02').decode(), 'device_state': state}


class SdkSessionTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.folder = tempfile.mkdtemp(prefix='sdk-sessions-test-')
        path_patch = patch.object(sdk_session, '_path', lambda: os.path.join(self.folder, 'sdk_sessions.json'))
        path_patch.start()
        self.addCleanup(path_patch.stop)
        sdk_session.reset()
        self.addCleanup(sdk_session.reset)
        self.signer = FakeSigner()
        self.sent = []
        patcher = patch('Libs.signers.post_sdk_exchange', self.signer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, url, headers, body):
        self.sent.append((url, headers, body))
        name = 'get_seed' if '/ms/get_seed' in url else 'ri_report' if '/ri/report' in url else 'get_token'
        return 200, b'mssdk-' + name.encode()

    def test_session_runs_once_and_feeds_later_signatures(self):
        self.assertIsNone(sdk_session.next_state(RECORD['device_id']))
        sdk_session.ensure(RECORD, 'UA', self.post)
        sdk_session.ensure(RECORD, 'UA', self.post)
        self.assertEqual([c['sdk_exchange']['exchange'] for c in self.signer.calls],
                         ['get_seed', 'get_seed', 'ri_report', 'ri_report', 'get_token', 'get_token'])
        self.assertEqual(len(self.sent), 3)
        report = self.signer.calls[2]['sdk_exchange']
        self.assertEqual(report['token'], '')   # No earlier token in a first session.
        self.assertEqual(set(report['session']), {'session_start', 'request_index'})
        self.assertEqual(self.sent[0][2], b'\x01\x02')
        first = self.signer.calls[0]
        self.assertEqual(first['headers'], {'user-agent': 'UA'})
        self.assertNotIn('registration', first['sdk_exchange']['device'])
        self.assertEqual(first['sdk_exchange']['device']['install_id'], RECORD['install_id'])
        self.assertEqual(self.signer.calls[4]['sdk_exchange']['token'], '')
        state = sdk_session.next_state(RECORD['device_id'])
        self.assertEqual((state['seed'], state['seed_status'], state['token'], state['report_value']),
                         ('fixture-seed', 8, 'fixture-token', 'cmVwb3J0'))
        self.assertGreater(state['request_index'], 2)

    def test_failed_session_is_retried_later_and_signing_continues(self):
        def failing(url, headers, body):
            return 503, b''
        sdk_session.ensure(RECORD, 'UA', failing)
        self.assertIsNone(sdk_session.next_state(RECORD['device_id']))
        sdk_session.ensure(RECORD, 'UA', self.post)
        self.assertEqual(self.sent, [])   # Within the retry interval nothing is resent.

    def test_next_run_starts_from_the_saved_state(self):
        sdk_session.ensure(RECORD, 'UA', self.post)
        with open(os.path.join(self.folder, 'sdk_sessions.json'), encoding='utf-8') as file:
            saved = __import__('json').load(file)['devices'][RECORD['device_id']]
        self.assertEqual((saved['seed'], saved['seed_status'], saved['token'], saved['report_value']),
                         ('fixture-seed', 8, 'fixture-token', 'cmVwb3J0'))
        sdk_session.reset()   # A new run of the GUI.
        state = sdk_session.next_state(RECORD['device_id'])
        self.assertEqual((state['token'], state['report_value']), ('fixture-token', 'cmVwb3J0'))
        self.signer.calls.clear()
        sdk_session.ensure(RECORD, 'UA', self.post)
        calls = {c['sdk_exchange']['exchange']: c['sdk_exchange'] for c in self.signer.calls if 'response_base64' not in c['sdk_exchange']}
        self.assertEqual(calls['ri_report']['token'], 'fixture-token')   # Like the app: the previous token.
        self.assertEqual(calls['get_token']['token'], 'fixture-token')

    def test_device_state_is_kept_with_the_device(self):
        import json
        sdk_session.ensure(RECORD, 'UA', self.post)
        prepared = [c['sdk_exchange'] for c in self.signer.calls if 'response_base64' not in c['sdk_exchange']]
        self.assertNotIn('device_state', prepared[0])   # A new device: the API starts it.
        self.assertEqual([p['device_state']['uses'] for p in prepared[1:]], [1, 2])
        path = os.path.join(self.folder, 'sdk_sessions.json')
        with open(path, encoding='utf-8') as file:
            saved = json.load(file)
        self.assertEqual(saved['devices'][RECORD['device_id']]['device_state']['uses'], 3)
        # Edited by hand while the GUI was closed: the next run sends the edit.
        saved['devices'][RECORD['device_id']]['device_state']['battery_level'] = 77
        with open(path, 'w', encoding='utf-8') as file:
            json.dump(saved, file)
        sdk_session.reset()
        self.signer.calls.clear()
        sdk_session.ensure(RECORD, 'UA', self.post)
        self.assertEqual(self.signer.calls[0]['sdk_exchange']['device_state']['battery_level'], 77)

    def test_failed_report_keeps_seed_and_token(self):
        def no_report(url, headers, body):
            return (503, b'') if '/ri/report' in url else self.post(url, headers, body)
        sdk_session.ensure(RECORD, 'UA', no_report)
        state = sdk_session.next_state(RECORD['device_id'])
        self.assertEqual((state['seed'], state['token']), ('fixture-seed', 'fixture-token'))
        self.assertNotIn('report_value', state)

    def test_hosted_mobile_signing_adds_state(self):
        sdk_session.ensure(RECORD, 'UA', self.post)
        with patch.dict(os.environ, {'TIKTOK_SIGNER_MODE': 'api'}), \
                patch('Libs.signers.signature_headers', return_value={'x-argus': 'x'}) as hosted, \
                patch.object(sdk_session, 'ensure') as ensure:
            backend.signature_headers(1797812000, '1233', implementation='mobile', device_profile=RECORD,
                                      url='https://api16-normal-useast5.tiktokv.com/a?aid=1233',
                                      headers={'User-Agent': 'UA2'}, body=None,
                                      device_id=RECORD['device_id'], install_id=RECORD['install_id'])
        ensure.assert_called_once_with(RECORD, 'UA2')
        state = hosted.call_args.kwargs['sdk_context']['sdk_state']
        self.assertEqual(state['token'], 'fixture-token')

    def test_ios_and_unregistered_profiles_are_left_alone(self):
        sdk_session.ensure({**RECORD, 'install_id': ''}, 'UA', self.post)
        sdk_session.ensure({**RECORD, 'mobile_platform': 'iphone'}, 'UA', self.post)
        self.assertEqual(self.signer.calls, [])


if __name__ == '__main__':
    unittest.main()
