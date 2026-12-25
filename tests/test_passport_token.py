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


IOS = {'device_id': DEVICE, 'install_id': '7100000000000000008', 'mobile_platform': 'iphone'}


def _verify(public_b64, content, signature_b64):
    point = base64.b64decode(public_b64)
    key = ECC.import_key(point, curve_name='P-256')
    DSS.new(key, 'fips-186-3', encoding='der').verify(SHA256.new(content.encode()), base64.b64decode(signature_b64))


class IOSPassportTests(unittest.TestCase):
    """TikTok iOS 46.5.0 (static analysis of MusicallyCore)."""
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='passport-token-test-')
        p = patch.object(pt, '_path', lambda: os.path.join(self.folder, 'passport_tokens.json'))
        p.start()
        self.addCleanup(p.stop)
        pt.reset()
        self.addCleanup(pt.reset)

    def test_token_headers_go_to_the_ios_token_domains_over_https_only(self):
        for url in ('https://api16-normal-c-useast2a.tiktokv.com/webcast/room/ping/anchor/',
                    'https://www.tiktok.com/x/', 'https://a.byteoversea.com/x/'):
            self.assertEqual(pt.ios_request_headers(DEVICE, 's', url, 1),
                             [('sdk-version', '2'), ('passport-sdk-version', '5.12.1')], url)
        # Not in TikTok iOS's needTokenDomins (unlike Android's cookie hosts), or not HTTPS.
        for url in ('https://webcast16-normal-useast5.tiktokv.us/webcast/room/ping/anchor/',
                    'http://api-va.tiktokv.com/x/', 'https://example.com/x/'):
            self.assertEqual(pt.ios_request_headers(DEVICE, 's', url, 1), [], url)

    def test_passport_requests_carry_the_token_ticket_guard_and_device_guard(self):
        pt.store_token(DEVICE, 's', 'held-token')
        pt.store_device_token(DEVICE, '1|{"did":"%s"}' % DEVICE, 'dsig')
        url = 'https://api-va.tiktokv.com/passport/account/info/v2/'
        headers = dict(pt.ios_request_headers(DEVICE, 's', url, 1798000000))
        self.assertEqual(headers['x-Tt-Token'], 'held-token')
        self.assertNotIn('X-Tt-Token', headers)
        self.assertEqual((headers['sdk-version'], headers['passport-sdk-version'], headers['passport-sdk-settings'],
                          headers['passport-sdk-sign'], headers['tt-ticket-guard-version'],
                          headers['tt-ticket-guard-iteration-version'], headers['tt-device-guard-iteration-version']),
                         ('2', '5.12.1', 'x-tt-token', 'x-tt-token', '3', '1', '1'))
        public = headers['tt-ticket-guard-public-key']
        self.assertEqual(len(base64.b64decode(public)), 65)
        raw = base64.b64decode(headers['tt-ticket-guard-client-data']).decode()
        data = json.loads(raw)
        # No ts_sign without one; the signed ticket is the x-Tt-Token the request carries.
        self.assertEqual(set(data), {'timestamp', 'req_content', 'req_sign'})
        self.assertEqual((data['timestamp'], data['req_content']), (1798000000, 'ticket,path,timestamp'))
        _verify(public, 'ticket=held-token&path=/passport/account/info/v2/&timestamp=1798000000', data['req_sign'])
        guard_raw = base64.b64decode(headers['tt-device-guard-client-data']).decode()
        guard = json.loads(guard_raw)
        self.assertEqual(set(guard), {'device_token', 'timestamp', 'req_content', 'dtoken_sign', 'dreq_sign'})
        self.assertIn('\\/', guard_raw) if '/' in guard['device_token'] else None
        _verify(public, 'device_token=%s&path=/passport/account/info/v2/&timestamp=%d'
                % (guard['device_token'], guard['timestamp']), guard['dreq_sign'])
        self.assertNotIn('/', guard_raw.replace('\\/', ''))   # NSJSONSerialization writes '/' as '\/'

    def test_live_paths_get_use_ticket_data_without_a_ticket_and_no_device_guard(self):
        url = 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/create/'
        headers = dict(pt.ios_request_headers(DEVICE, 's', url, 1798000000))
        self.assertEqual(set(headers), {'tt-ticket-guard-iteration-version', 'tt-ticket-guard-version',
                                        'tt-ticket-guard-public-key', 'tt-ticket-guard-client-data'})
        data = json.loads(base64.b64decode(headers['tt-ticket-guard-client-data']))
        _verify(headers['tt-ticket-guard-public-key'], 'ticket=&path=/webcast/room/create/&timestamp=1798000000',
                data['req_sign'])
        self.assertEqual(pt.ios_request_headers(DEVICE, 's', 'https://x.tiktokv.us/webcast/room/ping/anchor/', 1), [])
        # Device guard: /passport/ (not popup/configuration) and the stats path.
        self.assertIn('tt-device-guard-client-data',
                      dict(pt.ios_request_headers(DEVICE, 's', 'https://x.tiktokv.us/aweme/v1/aweme/stats/', 1)))
        self.assertNotIn('tt-device-guard-client-data', dict(pt.ios_request_headers(
            DEVICE, 's', 'https://x.tiktokv.us/passport/popup/configuration/', 1)))

    def test_the_ios_beat_writes_first_beat_as_a_number(self):
        with patch.object(pt, 'beats_enabled', True):
            self.assertEqual(pt.beat_due(DEVICE, 's', ios=True), {'scene': 'boot', 'first_beat': '1'})
            pt.beat_done(DEVICE, 's', {'data': {}, 'message': 'success'})
            pt.reset()
            self.assertEqual(pt.beat_due(DEVICE, 's', ios=True)['first_beat'], '0')

    def test_ios_retry_codes_drop_the_device_token_without_1005(self):
        pt.store_device_token(DEVICE, 't', 'sig')
        pt.observe(DEVICE, 's', 'https://api-va.tiktokv.com/passport/x/', {'tt-device-guard-result': '1005'}, ios=True)
        self.assertEqual(pt.device_token(DEVICE), ('t', 'sig'))
        pt.observe(DEVICE, 's', 'https://api-va.tiktokv.com/passport/x/', {'tt-device-guard-result': '1202'}, ios=True)
        self.assertEqual(pt.device_token(DEVICE), ('', ''))

    def test_the_dsign_request_and_generated_values(self):
        from Libs.ios_device_gen import ios_dsign_request
        import hashlib
        values = pt.ios_device_values(DEVICE, 'iPhone15,4')
        self.assertTrue(values['generated'])
        self.assertEqual(pt.ios_device_values(DEVICE, 'iPhone15,4'), values)   # kept per device
        request = ios_dsign_request(IOS, values)
        self.assertEqual(request['params'], {'tt_data': 'a', 'from': 'normal'})
        self.assertEqual(ios_dsign_request(IOS, values, scene='zti_server_err', from_error=1202)['params'],
                         {'tt_data': 'a', 'from': 'zti_server_err', 'from_error': '1202'})
        self.assertEqual(request['headers']['Content-Type'], 'application/octet-stream;tt-data=a')
        self.assertEqual((request['headers']['aid'], request['headers']['x-tt-request-tag']), ('1233', 't=0;n=0'))
        body = json.loads(request['json'])
        self.assertEqual(list(body), ['device_id', 'install_id', 'aid', 'app_version', 'os', 'model',
                                      'properties_version', 'device_properties', 'clientudid'])
        self.assertEqual((body['aid'], body['os'], body['properties_version'], body['app_version']),
                         (1233, 'iOS', 'ios-1.0', '46.5.0'))
        sha = lambda text: hashlib.sha256(str(text).encode()).hexdigest()
        props = body['device_properties']
        self.assertEqual(props['device_model'], sha(body['model']))
        self.assertEqual(props['memory_size'], sha(values['memory_size']))
        self.assertEqual(set(props), {'disk_mount_id', 'device_model', 'disk_size', 'memory_size', 'resolution'})
        self.assertGreater(len(request['body']), 32)
        self.assertNotEqual(request['body'][:2], b'\x1f\x8b')   # wrapped (tt_data=a), not bare gzip

    def test_ios_user_agent(self):
        from Libs.client_profiles import ios_user_agent
        self.assertEqual(ios_user_agent({'mobile_platform': 'iphone', 'app_version': '46.5.0',
                                         'fingerprint': {'os_version': '18.0', 'language': 'en', 'region': 'US'}}),
                         'TikTok 46.5.0 rv:465010 (iPhone; iOS 18.0; en_US) Cronet')
        self.assertIn('(iPad; iOS', ios_user_agent({'mobile_platform': 'ipad', 'app_version': '46.5.0'}))


class IOSRequestTests(AndroidRequestTests):
    def setUp(self):
        super().setUp()
        self.gui._IOS_LAUNCHED.clear()
        self.addCleanup(self.gui._IOS_LAUNCHED.clear)

    def test_ios_launch_adopts_the_install_id_registration_returns(self):
        gui = self.gui
        sent = []
        def respond(**kwargs):
            sent.append(kwargs)
            response = Mock(status_code=200, headers={}, text='{}', content=b'{}')
            response.json.return_value = {'data': {}, 'message': 'success'}
            return response
        def register(session, **kwargs):
            return {**kwargs['device_profile'], 'install_id': '7100000000000000077'}
        with gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=dict(IOS)) as stream, \
             patch('Libs.ios_device_gen.register_ios_device_identifiers', side_effect=register), \
             patch.object(pt, 'signups_enabled', True), patch.object(pt, 'beats_enabled', False), \
             patch.object(stream.client, 'signature_headers', return_value={'x-gorgon': 'g'}), \
             patch.object(stream, 'save_cookies'), patch.object(gui, 'resolve_host', return_value='api-va.tiktokv.com'), \
             patch.object(gui, '_audit_webcast_request'), patch.object(stream.s, 'request', side_effect=respond):
            stream._request_json('GET', 'https://api-va.tiktokv.com/passport/account/info/v2/')
        self.assertEqual(pt.ios_install_id(DEVICE), '7100000000000000077')
        info = [item for item in sent if '/account/info/' in item['url']][0]
        self.assertEqual(dict(parse_qsl(urlsplit(info['url']).query))['iid'], '7100000000000000077')
        with gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=dict(IOS)) as later:
            self.assertEqual(later.client.record['install_id'], '7100000000000000077')

    def test_ios_anchor_ping_form_protobuf_reply_and_stream_status(self):
        gui = self.gui
        def varint(n):
            out = b''
            while True:
                byte, n = n & 127, n >> 7
                if n:
                    out += bytes([byte | 128])
                else:
                    return out + bytes([byte])
        def ld(field, data):
            return varint(field << 3 | 2) + varint(len(data)) + data
        reply = ld(1, varint(1 << 3) + varint(0) + varint(5 << 3) + varint(1766600000)) + ld(2, ld(1, varint(1 << 3) + varint(0)))
        sent = []
        def respond(**kwargs):
            sent.append(kwargs)
            response = Mock(status_code=200, headers={}, content=reply, text='')
            response.json.side_effect = ValueError('not JSON')
            return response
        with gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=dict(IOS)) as stream, \
             patch.object(stream.client, 'signature_headers', return_value={'x-gorgon': 'g'}), \
             patch.object(stream, 'save_cookies'), patch.object(stream, '_ensure_region_context'), \
             patch.object(stream, 'getServerUrl', return_value='https://webcast16-normal-c-useast2a.tiktokv.com/'), \
             patch.object(gui, '_audit_webcast_request'), patch.object(stream.s, 'request', side_effect=respond):
            info = stream._pingAnchorStatus(gui.ANCHOR_STATUS_LIVING, room_id='9001', stream_id='9002')
            stream._pingAnchorStatus(gui.ANCHOR_STATUS_FINISH, room_id='9001', stream_id='9002')
        self.assertEqual(info['status_code'], 0)
        ping, status, finish = [item for item in sent if '/get_domains/' not in item['url']]
        self.assertEqual(urlsplit(ping['url']).path, '/webcast/room/ping/anchor/')
        self.assertEqual(ping['headers']['response-format'], 'protobuf')
        form = ping['data'].decode()
        self.assertRegex(form, r'^request_time_ms=1[0-9]{12}(\.[0-9]+)?&room_id=9001&status=2&stream_id=9002$')
        self.assertNotIn('frame_rate', form)   # a screen-share LIVE has no stream-engine log
        self.assertEqual((status['method'], urlsplit(status['url']).path), ('POST', '/webcast/room/stream_status/'))
        self.assertRegex(status['data'].decode(), r'^room_id=9001&status=1&stream_id=9002&timestamp=1[0-9]{12}$')
        self.assertRegex(finish['data'].decode(), r'^reason_no=1&request_time_ms=[0-9.]+&room_id=9001&status=4&stream_id=9002$')
        query = dict(parse_qsl(urlsplit(ping['url']).query))
        self.assertEqual((query['effect_sdk_version'], query['webcast_sdk_version'], query['version_code']),
                         ('22.0.0', '4560', '46.5.0'))
    def test_room_create_signs_up_beats_first_then_carries_the_tokens(self):
        gui = self.gui
        sent = []
        server_data = base64.b64encode(json.dumps({'device_token': '1|{"did":"%s"}' % DEVICE,
                                                   'dtoken_sign': 'sig'}).encode()).decode()
        def respond(**kwargs):
            sent.append(kwargs)
            beat = '/passport/token/beat/v2/' in kwargs['url']
            dsign = '/service/2/dsign/' in kwargs['url']
            headers = {'x-Tt-Token': 'issued'} if beat else {'tt-device-guard-server-data': server_data} if dsign else {}
            response = Mock(status_code=200, headers=headers, text='{}', content=b'{}')
            response.json.return_value = ({'data': {'is_activated': 1}, 'message': 'success'}
                                          if 'app_alert_check' in kwargs['url'] else {'data': {}, 'message': 'success'})
            return response
        registered = []
        def register(session, **kwargs):
            registered.append(kwargs['device_profile']['device_id'])
            return dict(kwargs['device_profile'])
        with gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=dict(IOS)) as stream, \
             patch('Libs.ios_device_gen.register_ios_device_identifiers', side_effect=register), \
             patch.object(pt, 'beats_enabled', True), patch.object(pt, 'signups_enabled', True), \
             patch.object(stream.client, 'signature_headers', return_value={'x-gorgon': 'g'}) as single, \
             patch.object(stream.client, 'signature_headers_batch', side_effect=lambda entries: [{'x-gorgon': 'g'}] * len(entries)) as batch, \
             patch.object(stream, 'save_cookies'), patch.object(gui, 'resolve_host', return_value='api-va.tiktokv.com'), \
             patch.object(gui, '_audit_webcast_request'), patch.object(stream.s, 'request', side_effect=respond):
            stream._request_json('POST', 'https://webcast16-normal-c-useast2a.tiktokv.com/webcast/room/create/',
                                 params={'title': 't'}, data={'title': 't'})
            stream._request_json('GET', 'https://webcast16-normal-c-useast2a.tiktokv.com/webcast/room/ping/anchor/')
        dsign, activation, beat, create, ping = sent
        # Each launch: device registration, the sign-up after it, then the activation with TTInstall's own query.
        self.assertEqual(registered, [DEVICE])
        self.assertEqual((activation['method'], urlsplit(activation['url']).path), ('GET', '/service/2/app_alert_check/'))
        query = urlsplit(activation['url']).query
        self.assertTrue(query.startswith('iid=7100000000000000008&channel=App%20Store&app_name=musical_ly&aid=1233&'))
        self.assertTrue(query.endswith('&is_upgrade_user=0&is_activated=0'))
        self.assertNotIn('os_api', query)
        self.assertEqual(activation['headers']['x-tt-request-tag'], 't=0;n=0')
        self.assertTrue(pt.ios_activated(DEVICE, '46.5.0', 'App Store'))
        self.assertEqual((dsign['method'], urlsplit(dsign['url']).path), ('POST', '/service/2/dsign/'))
        self.assertEqual(parse_qsl(urlsplit(dsign['url']).query)[:2], [('tt_data', 'a'), ('from', 'normal')])
        self.assertEqual((dsign['headers']['Content-Type'], dsign['headers']['aid'],
                          dsign['headers']['tt-device-guard-iteration-version']),
                         ('application/octet-stream;tt-data=a', '1233', '1'))
        self.assertEqual(pt.device_token(DEVICE)[1], 'sig')
        self.assertEqual(batch.call_count, 1)
        self.assertEqual([urlsplit(entry['url']).path for entry in batch.call_args.args[0]],
                         ['/passport/token/beat/v2/', '/webcast/room/create/'])
        self.assertEqual(single.call_count, 3)   # the dsign sign-up, the activation and the ping
        self.assertEqual(dict(parse_qsl(urlsplit(beat['url']).query))['first_beat'], '1')
        self.assertIn('tt-device-guard-client-data', beat['headers'])
        self.assertEqual(create['headers']['x-Tt-Token'], 'issued')   # sent after the beat
        self.assertIn('tt-ticket-guard-client-data', create['headers'])
        for item in (beat, create, ping):
            names = {name.lower() for name in item['headers']}
            self.assertFalse(names & {'sdk_aid', 'x-ss-dp', 'accept', 'x-tt-token-sign'}, item['url'])
            self.assertTrue(item['headers']['user-agent'].startswith('TikTok 46.5.0 rv:465010 (iPhone; iOS '))
            self.assertRegex(item['headers']['x-tt-trace-id'], r'^00-[0-9a-f]{32}-[0-9a-f]{16}-01$')
            self.assertEqual(item['headers']['sdk-version'], '2')
        self.assertNotIn('content-type', {name.lower() for name in ping['headers']})
        self.assertIn('Content-Type', create['headers'])
