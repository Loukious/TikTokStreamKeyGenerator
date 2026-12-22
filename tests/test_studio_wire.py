"""What the GUI's requests look like on the wire, read by a local server."""
import json
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

import TiktokStreamKeyGenerator as gui
from Libs import domain_routing as routing
from Libs.mobile_device_gen import generate_mobile_device

DESKTOP = {'device_id': '7100000000000000001', 'install_id': '7100000000000000002',
           'fingerprint': {'timezone_name': 'Europe/Berlin', 'screen_width': '1920', 'screen_height': '1080'}}
BROWSER_ONLY = {'upgrade-insecure-requests', 'sec-fetch-user', 'sec-fetch-site', 'sec-fetch-mode', 'sec-fetch-dest',
                'pragma', 'cache-control'}


class WireTests(unittest.TestCase):
    def setUp(self):
        self.requests = seen = []

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get('content-length') or 0))
                seen.append((self.command, self.path, [(k.lower(), v) for k, v in self.headers.items()], body))
                content = b'{"status_code":0,"data":{}}'
                self.send_response(200)
                self.send_header('Set-Cookie', 'ttreq=fresh; Path=/')
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            do_GET = do_POST = answer

            def log_message(self, *_):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_port}/'
        self.signed = []

    def sign(self, timestamp, aid='8311', **options):
        self.signed.append(options)
        return {'x-khronos': '1', 'x-ladon': 'l', 'x-argus': 'a'}

    def send(self, kind, record):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cookies = Path(directory.name) / 'cookies.json'
        cookies.write_text(json.dumps([
            {'name': name, 'value': value, 'domain': '127.0.0.1', 'path': '/'} for name, value in (
                ('sessionid', 'fixture'), ('store-country-code', 'tn'), ('store-country-code-src', 'uid'))]))
        with patch.object(gui, 'signature_headers', self.sign), \
             patch('Libs.signing_backend.signature_headers', self.sign), \
             gui.Stream(cookies_path=str(cookies), device_type=kind, device_profile=record) as stream, \
             patch.object(stream, 'getLiveStudioLatestVersion', return_value='1.42.4'), \
             patch.object(stream, '_webcast_candidate_urls', side_effect=lambda url, *_, **__: [url]), \
             patch.object(stream, 'save_cookies'):
            params = stream._studio_params(device_id=record['device_id'], install_id=record['install_id'])
            stream._signed_get_json(self.base + 'webcast/room/continue/', params=params)
            stream._signed_post_form(self.base + 'webcast/room/ping/anchor/', params=params, data={'status': '2'})
        self.assertEqual(len(self.requests), 2)
        for _, _, headers, _ in self.requests:
            names = [name for name, _ in headers]
            self.assertFalse(BROWSER_ONLY & set(names))
            self.assertEqual(names.count('cookie'), 1)
        self.assertNotIn('ttreq', dict(self.requests[0][2])['cookie'])
        self.assertIn('ttreq=fresh', dict(self.requests[1][2])['cookie'])

    def test_desktop_requests_match_live_studio(self):
        self.send('pc', DESKTOP)
        for index, (method, target, headers, _) in enumerate(self.requests):
            headers, query = dict(headers), target.split('?', 1)[1]
            self.assertEqual(self.signed[index]['params'], query)
            self.assertIn('&browser_version=5.0+(Windows+NT+10.0%3B+Win64%3B+x64)+AppleWebKit%2F537.36+(KHTML,+like+Gecko)+', query)
            self.assertNotIn('priority_region', query)
            self.assertIn('Electron/39.5.1-rc.16 TTElectron/39.5.1-rc.16', headers['user-agent'])
            self.assertEqual('content-type' in headers, method == 'POST')
            self.assertNotIn('accept-language', headers)
            self.assertEqual({key: headers[key] for key in ('accept-encoding', 'sdk_aid', 'x-ss-dp', 'x-tt-store-region',
                                                            'x-tt-store-region-src')},
                             {'accept-encoding': 'gzip, deflate', 'sdk_aid': '8311', 'x-ss-dp': '8311',
                              'x-tt-store-region': 'tn', 'x-tt-store-region-src': 'uid'})
            trace = re.fullmatch(r'00-([0-9a-f]{8}10([0-9a-f]{16})[0-9a-f]{2}2077)-([0-9a-f]{16})-01', headers['x-tt-trace-id'])
            self.assertEqual(int(trace[2], 16), int(DESKTOP['device_id']))
            self.assertEqual(trace[3], trace[1][:16])
            self.assertLess(float(headers['webcast-ntp-t0']), 24 * 3600 * 1000)

    def test_mobile_requests_do_not_look_like_a_browser(self):
        self.send('mobile', {**generate_mobile_device(), 'device_id': '7100000000000000003', 'install_id': '7100000000000000004'})
        for index, (_, _, headers, _) in enumerate(self.requests):
            headers = dict(headers)
            self.assertFalse([name for name in headers if name.startswith('sec-ch-')])
            self.assertEqual(headers['cookie'], self.signed[index]['headers']['Cookie'])

    def test_login_check_goes_through_chromium(self):
        with patch.object(gui.Stream, '__init__', return_value=None):
            stream = gui.Stream()
        headers = stream._studio_transport_headers(gui.STUDIO_LOGIN_CHECK_URL, {'content-type': 'form'}, True)
        self.assertEqual((headers['sec-fetch-site'], headers['sec-fetch-mode']), ('none', 'no-cors'))
        self.assertNotIn('x-tt-trace-id', headers)
        self.assertNotIn('x-ss-dp', headers)

    def test_electron_build_follows_the_studio_release(self):
        self.assertIn('Electron/39.5.1-rc.0 ', routing.build_live_studio_browser_version('1.40.2'))
        self.assertIn('Electron/39.5.1-rc.16 ', routing.build_live_studio_browser_version('1.42.4'))


if __name__ == '__main__':
    unittest.main()
