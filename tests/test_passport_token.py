"""TikTok 48.3.3's passport token (X-Tt-Token), token beat and ticket-guard headers on Android requests."""
import base64
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from Libs import passport_token as pt

DEVICE = '7100000000000000009'


class PassportTokenTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='passport-token-test-')
        p = patch.object(pt, '_path', lambda: os.path.join(self.folder, 'passport_tokens.json'))
        p.start()
        self.addCleanup(p.stop)
        pt.reset()
        self.addCleanup(pt.reset)

    def test_only_the_apps_cookie_hosts_get_tokenfactory_headers(self):
        self.assertEqual(pt.request_headers(DEVICE, 's', 'https://example.com/webcast/room/create/', 1), [])
        self.assertEqual(pt.request_headers(DEVICE, 's', 'https://nottiktokv.com/x/', 1), [])
        for host in ('api16-normal-useast5.tiktokv.us', 'tiktokv.com', 'gecko16-normal-useast5.tiktokv.us',
                     'www.tiktok.com', 'api.ttapis.com'):
            self.assertEqual(pt.request_headers(DEVICE, 's', f'https://{host}/webcast/room/ping/anchor/', 1),
                             [('sdk-version', '2'), ('passport-sdk-version', '1')], host)

    def test_passport_paths_ask_for_a_token_with_the_ticket_guard_key(self):
        headers = pt.request_headers(DEVICE, 's', 'https://api-va.tiktokv.com/passport/token/beat/v2/', 1)
        # Java HashMap order: the phone's captured order of these names.
        self.assertEqual([name for name, _ in headers],
                         ['tt-ticket-guard-public-key', 'sdk-version', 'tt-ticket-guard-iteration-version',
                          'tt-ticket-guard-version', 'passport-sdk-settings', 'passport-sdk-sign', 'passport-sdk-version'])
        values = dict(headers)
        self.assertEqual((values['passport-sdk-settings'], values['passport-sdk-sign'], values['tt-ticket-guard-version'],
                          values['tt-ticket-guard-iteration-version']), ('x-tt-token', 'x-tt-token', '3', '0'))
        point = base64.b64decode(values['tt-ticket-guard-public-key'])
        self.assertEqual((len(point), point[0]), (65, 4))
        # One key per device, kept between runs.
        pt.reset()
        self.assertEqual(pt.public_key(DEVICE), values['tt-ticket-guard-public-key'])
        self.assertNotEqual(pt.public_key('7100000000000000010'), values['tt-ticket-guard-public-key'])

    def test_a_held_token_goes_out_and_guarded_paths_carry_signed_client_data(self):
        pt.store_token(DEVICE, 'session-a', 'token-value')
        self.assertEqual(pt.request_headers(DEVICE, 'session-a', 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/ping/anchor/', 1),
                         [('sdk-version', '2'), ('X-Tt-Token', 'token-value'), ('passport-sdk-version', '1')])
        headers = pt.request_headers(DEVICE, 'session-a', 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/create/?a=1', 1766600000)
        self.assertEqual([name for name, _ in headers],
                         ['tt-ticket-guard-public-key', 'sdk-version', 'tt-ticket-guard-iteration-version',
                          'tt-ticket-guard-client-data', 'X-Tt-Token', 'tt-ticket-guard-version', 'passport-sdk-version'])
        values = dict(headers)
        raw = base64.b64decode(values['tt-ticket-guard-client-data'])
        data = json.loads(raw)
        self.assertEqual(list(data), ['req_content', 'req_sign', 'timestamp', 'ts_sign'])   # Gson's field order
        self.assertEqual((data['req_content'], data['timestamp'], data['ts_sign']), ('ticket,path,timestamp', 1766600000, ''))
        self.assertNotIn(b' ', raw)
        self.assertNotIn(b'=', raw)   # Gson writes '=' (Base64 padding) as \u003d
        self.assertEqual(pt.gson_json({'a': 'x=<>&\''}), '{"a":"x\\u003d\\u003c\\u003e\\u0026\\u0027"}')
        key = ECC.import_key(base64.b64decode(values['tt-ticket-guard-public-key']), curve_name='P-256')
        DSS.new(key, 'fips-186-3', encoding='der').verify(
            SHA256.new(b'ticket=token-value&path=/webcast/room/create/&timestamp=1766600000'),
            base64.b64decode(data['req_sign']))
        # The token belongs to its login session.
        self.assertEqual(pt.token(DEVICE, 'session-b'), '')
        self.assertNotIn('X-Tt-Token', dict(pt.request_headers(DEVICE, 'session-b', 'https://api16-normal-useast5.tiktokv.us/webcast/room/create/', 1)))
        with open(pt._path()) as file:
            self.assertNotIn('session-a', file.read())

    def test_tokens_are_taken_from_the_apps_hosts_only(self):
        pt.observe(DEVICE, 'session-a', 'https://evil.example/passport/token/beat/v2/', {'X-Tt-Token': 'bad'})
        self.assertEqual(pt.token(DEVICE, 'session-a'), '')
        pt.observe(DEVICE, 'session-a', 'https://api16-normal-useast5.tiktokv.us/passport/token/beat/v2/', {'x-tt-token': 'good'})
        self.assertEqual(pt.token(DEVICE, 'session-a'), 'good')
        pt.observe(DEVICE, 'session-a', 'https://api16-normal-useast5.tiktokv.us/webcast/room/create/', {})
        self.assertEqual(pt.token(DEVICE, 'session-a'), 'good')

    def test_the_beat_runs_at_start_then_every_ten_minutes(self):
        with patch.object(pt, 'beats_enabled', True), patch.object(pt.time, 'monotonic', return_value=1000.0) as clock:
            self.assertIsNone(pt.beat_due(DEVICE, ''))   # no login, no beat
            self.assertEqual(pt.beat_due(DEVICE, 's'), {'scene': 'boot', 'first_beat': 'true'})
            self.assertIsNone(pt.beat_due(DEVICE, 's'))
            pt.beat_done(DEVICE, 's', {'data': {}, 'message': 'success'})
            clock.return_value = 1000.0 + 599
            self.assertIsNone(pt.beat_due(DEVICE, 's'))
            clock.return_value = 1000.0 + 600
            self.assertEqual(pt.beat_due(DEVICE, 's'), {'scene': 'polling', 'first_beat': 'false'})
            pt.reset()   # a new run: the stored first beat stays done
            self.assertEqual(pt.beat_due(DEVICE, 's'), {'scene': 'boot', 'first_beat': 'false'})

    def test_an_expired_session_drops_its_token(self):
        pt.store_token(DEVICE, 's', 'token-value')
        pt.beat_done(DEVICE, 's', {'data': {'name': 'session_expired', 'error_code': 5}, 'message': 'error'})
        self.assertEqual(pt.token(DEVICE, 's'), '')


class AndroidRequestTests(unittest.TestCase):
    def setUp(self):
        import TiktokStreamKeyGenerator as gui
        self.gui = gui
        self.folder = tempfile.mkdtemp(prefix='passport-token-test-')
        p = patch.object(pt, '_path', lambda: os.path.join(self.folder, 'passport_tokens.json'))
        p.start()
        self.addCleanup(p.stop)
        pt.reset()
        self.addCleanup(pt.reset)
        self.cookies = os.path.join(self.folder, 'cookies.json')
        with open(self.cookies, 'w') as file:
            json.dump([{'name': 'sessionid', 'value': 'fixture-session'}], file)

    def test_room_create_beats_first_then_carries_the_token_and_keeps_new_ones(self):
        gui = self.gui
        sent = []
        def respond(**kwargs):
            sent.append(kwargs)
            beat = '/passport/token/beat/v2/' in kwargs['url']
            response = Mock(status_code=200, headers={'X-Tt-Token': 'issued' if beat else 'renewed'}, text='{}')
            response.json.return_value = {'data': {}, 'message': 'success'}
            return response
        with gui.Stream(cookies_path=self.cookies, device_type='mobile',
                        device_profile={'device_id': DEVICE, 'install_id': '7100000000000000008'}) as stream, \
             patch.object(pt, 'beats_enabled', True), \
             patch.object(stream.client, 'signature_headers', return_value={'x-gorgon': 'g'}), \
             patch.object(stream, '_activate_android'), patch.object(stream, 'save_cookies'), \
             patch.object(gui, 'resolve_host', return_value='api16-normal-useast5.tiktokv.us'), \
             patch.object(gui, '_audit_webcast_request'), patch.object(stream.s, 'request', side_effect=respond):
            stream._request_json('POST', 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/create/',
                                 params={'title': 't'}, data={'title': 't'})
        beat, create = sent
        self.assertEqual((beat['method'], urlsplit(beat['url']).path), ('GET', '/passport/token/beat/v2/'))
        self.assertEqual(parse_qsl(urlsplit(beat['url']).query)[:2], [('scene', 'boot'), ('first_beat', 'true')])
        self.assertNotIn('X-Tt-Token', beat['headers'])
        # The account SDK's request: no parameters of the LIVE module's network stack.
        beat_query, create_query = (dict(parse_qsl(urlsplit(item['url']).query)) for item in (beat, create))
        from Libs.client_profiles import ANDROID_WEBCAST_ONLY_PARAMS
        self.assertFalse(set(ANDROID_WEBCAST_ONLY_PARAMS) & set(beat_query))
        self.assertIn('webcast_sdk_version', create_query)
        self.assertIn('device_id', beat_query)
        self.assertEqual(beat['headers']['passport-sdk-settings'], 'x-tt-token')
        names = list(create['headers'])
        self.assertEqual(create['headers']['X-Tt-Token'], 'issued')
        self.assertIn('tt-ticket-guard-client-data', names)
        # TokenFactory's headers sit where TTNet puts them: after x-tt-pba-encode, before oec-cs-si-a.
        self.assertLess(names.index('x-tt-pba-encode'), names.index('tt-ticket-guard-public-key'))
        self.assertLess(names.index('passport-sdk-version'), names.index('oec-cs-si-a'))
        self.assertEqual(pt.token(DEVICE, 'fixture-session'), 'renewed')


if __name__ == '__main__':
    unittest.main()
