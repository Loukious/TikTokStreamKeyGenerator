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
                          'tt-ticket-guard-version', 'passport-sdk-settings', 'passport-sdk-sign', 'passport-sdk-version',
                          'tt-device-guard-iteration-version', 'tt-device-guard-client-data'])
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

    def test_passport_paths_carry_device_guard_data(self):
        beat = pt.request_headers(DEVICE, 's', 'https://api-va.tiktokv.com/passport/token/beat/v2/', 1)
        names = [name for name, _ in beat]
        self.assertEqual(names[-3:], ['passport-sdk-version', 'tt-device-guard-iteration-version', 'tt-device-guard-client-data'])
        self.assertEqual(names.count('tt-ticket-guard-public-key'), 1)
        raw = base64.b64decode(dict(beat)['tt-device-guard-client-data'])
        data = json.loads(raw)
        self.assertEqual(list(data), ['device_token', 'timestamp', 'req_content', 'dtoken_sign', 'dreq_sign'])
        self.assertEqual((data['device_token'], data['dtoken_sign']), ('', ''))   # before the sign-up, as the app sends it
        pt.store_device_token(DEVICE, '1|{"aid":1233,"did":"x"}', 'sig/+=')
        beat = dict(pt.request_headers(DEVICE, 's', 'https://api-va.tiktokv.com/passport/token/beat/v2/', 1))
        raw = base64.b64decode(beat['tt-device-guard-client-data'])
        self.assertIn(b'"device_token":"1|{\\"aid\\":1233,\\"did\\":\\"x\\"}"', raw)   # org.json escapes
        self.assertIn(b'"dtoken_sign":"sig\\/+="', raw)
        data = json.loads(raw)
        key = ECC.import_key(base64.b64decode(beat['tt-ticket-guard-public-key']), curve_name='P-256')
        DSS.new(key, 'fips-186-3', encoding='der').verify(
            SHA256.new(f'device_token={data["device_token"]}&path=/passport/token/beat/v2/&timestamp={data["timestamp"]}'.encode()),
            base64.b64decode(data['dreq_sign']))
        self.assertNotIn('tt-device-guard-client-data',
                         dict(pt.request_headers(DEVICE, 's', 'https://api16-normal-useast5.tiktokv.us/passport/popup/configuration/', 1)))
        self.assertNotIn('tt-device-guard-client-data',
                         dict(pt.request_headers(DEVICE, 's', 'https://api16-normal-useast5.tiktokv.us/webcast/room/create/', 1)))
        # A retry code drops the token; a new sign-up follows after the app's pause.
        patcher = patch.object(pt, 'signups_enabled', True); patcher.start(); self.addCleanup(patcher.stop)
        self.assertFalse(pt.dsign_due(DEVICE))
        pt.observe(DEVICE, 's', 'https://api-va.tiktokv.com/passport/token/beat/v2/', {'tt-device-guard-result': '1003'})
        self.assertEqual(pt.device_token(DEVICE), ('', ''))
        self.assertTrue(pt.dsign_due(DEVICE))
        self.assertFalse(pt.dsign_due(DEVICE))

    def test_an_expired_session_drops_its_token(self):
        pt.store_token(DEVICE, 's', 'token-value')
        pt.beat_done(DEVICE, 's', {'data': {'name': 'session_expired', 'error_code': 5}, 'message': 'error'})
        self.assertEqual(pt.token(DEVICE, 's'), '')


class BatchSigningTests(unittest.TestCase):
    def test_two_requests_cost_one_signing_call_with_their_own_sdk_states(self):
        from Libs import signing_backend, signers, sdk_session
        calls = []
        def post(payload, **kwargs):
            calls.append((payload, kwargs))
            return {'signatures': [{'id': item['id'], 'headers': {'x-gorgon': 'g%s' % item['id'], 'x-khronos': '1',
                                                                  'x-ladon': 'l', 'x-argus': 'a'}} for item in payload['items']]}, 200, 5
        states = iter([{'session_start': 1, 'request_index': 7}, {'session_start': 1, 'request_index': 8}])
        record = {'device_id': DEVICE, 'install_id': '7100000000000000008'}
        with patch.object(signing_backend, 'is_development', return_value=False), \
             patch.object(signing_backend, 'signing_implementation', return_value='mobile'), \
             patch.object(sdk_session, 'applies', return_value=True), patch.object(sdk_session, 'ensure'), \
             patch.object(sdk_session, 'next_state', side_effect=lambda *_: next(states)), \
             patch.object(signers, 'mobile_api_ready'), patch.object(signers, '_should_use_api', return_value=True), \
             patch.object(signers, '_post_signer_json', side_effect=post):
            out = signing_backend.signature_headers_batch(
                [{'timestamp': 1798000000, 'url': 'https://a.tiktokv.com/passport/token/beat/v2/?x=1', 'headers': {'User-Agent': 'ua'}, 'body': None},
                 {'timestamp': 1798000000, 'url': 'https://a.tiktokv.com/webcast/room/create/?x=1', 'headers': {}, 'body': b'b'}],
                '1233', device_profile=record, device_id=DEVICE, install_id='7100000000000000008')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1].get('path'), 'signatures/batch')
        items = calls[0][0]['items']
        self.assertEqual([item['sdk_context']['sdk_state']['request_index'] for item in items], [7, 8])
        self.assertEqual([item['implementation'] for item in items], ['mobile', 'mobile'])
        self.assertEqual(items[1]['body_base64'], base64.b64encode(b'b').decode())
        self.assertEqual([headers['x-gorgon'] for headers in out], ['g0', 'g1'])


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

    def test_room_create_signs_up_beats_first_then_carries_the_tokens(self):
        gui = self.gui
        sent = []
        server_data = base64.b64encode(json.dumps({'device_token': '1|{"aid":1233}', 'dtoken_sign': 'sig'}).encode()).decode()
        def respond(**kwargs):
            sent.append(kwargs)
            beat = '/passport/token/beat/v2/' in kwargs['url']
            dsign = '/service/2/dsign/' in kwargs['url']
            response = Mock(status_code=200, headers={'X-Tt-Token': 'issued'} if beat else {}, text='{}')
            response.json.return_value = ({'message': 'success', 'tt-device-guard-server-data': server_data}
                                          if '/service/2/dsign/' in kwargs['url'] else {'data': {}, 'message': 'success'})
            return response
        dsign_json = '{"device_id":"%s","device_properties":{"re_time":"x"}}' % DEVICE
        with gui.Stream(cookies_path=self.cookies, device_type='mobile',
                        device_profile={'device_id': DEVICE, 'install_id': '7100000000000000008'}) as stream, \
             patch.object(pt, 'beats_enabled', True), patch.object(pt, 'signups_enabled', True), \
             patch.object(stream.client, 'signature_headers', return_value={'x-gorgon': 'g'}) as single, \
             patch.object(stream.client, 'signature_headers_batch', side_effect=lambda entries: [{'x-gorgon': 'g'}] * len(entries)) as batch, \
             patch.object(stream, '_activate_android'), patch.object(stream, 'save_cookies'), \
             patch.object(gui, 'resolve_host', return_value='api16-normal-useast5.tiktokv.us'), \
             patch.object(gui, '_audit_webcast_request'), patch.object(stream.s, 'request', side_effect=respond), \
             patch('Libs.sdk_session.dsign_body', return_value=dsign_json):
            stream._request_json('POST', 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/create/',
                                 params={'title': 't'}, data={'title': 't'})
            token_after_beat = pt.token(DEVICE, 'fixture-session')
            stream._request_json('POST', 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/create/',
                                 params={'title': 't'}, data={'title': 't'})
        dsign, beat, first, create = sent
        self.assertEqual(token_after_beat, 'issued')
        # Signed with the beat, sent after it: it carries the token the beat brought back.
        self.assertEqual(first['headers'].get('X-Tt-Token'), 'issued')
        # The beat was signed together with room create: one signing call for both.
        self.assertEqual(batch.call_count, 1)
        self.assertEqual([urlsplit(entry['url']).path for entry in batch.call_args.args[0]],
                         ['/passport/token/beat/v2/', '/webcast/room/create/'])
        self.assertEqual(single.call_count, 2)   # the dsign sign-up and the second room create
        # The sign-up: TTNet's gzipped JSON, the app's own headers ahead of the common ones.
        self.assertEqual((dsign['method'], urlsplit(dsign['url']).path), ('POST', '/service/2/dsign/'))
        self.assertEqual(parse_qsl(urlsplit(dsign['url']).query)[:2], [('from', 'normal'), ('from_error', 'normal')])
        import gzip
        self.assertEqual(gzip.decompress(dsign['data']).decode(), dsign_json)
        self.assertEqual(list(dsign['headers'])[:5], ['Cookie', 'x-tt-request-tag', 'tt-ticket-guard-public-key',
                                                      'x-bd-kmsv', 'X-SS-REQ-TICKET'])
        self.assertEqual((dsign['headers']['x-tt-request-tag'], dsign['headers']['tt-device-guard-iteration-version'],
                          dsign['headers']['Content-Type'], dsign['headers']['x-bd-content-encoding']),
                         ('n=1;nr=011;bg=0;rs=112;t=0;s=-1;p=0', '1', 'application/json; charset=utf-8', 'gzip'))
        self.assertEqual(pt.device_token(DEVICE), ('1|{"aid":1233}', 'sig'))
        guard = json.loads(base64.b64decode(beat['headers']['tt-device-guard-client-data']))
        self.assertEqual(guard['device_token'], '1|{"aid":1233}')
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
        self.assertEqual(pt.token(DEVICE, 'fixture-session'), 'issued')


if __name__ == '__main__':
    unittest.main()
