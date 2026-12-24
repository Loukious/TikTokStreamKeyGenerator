"""Android activation (app_alert_check) as TikTok 48.2.4's AppLog sends it."""
import base64
import gzip
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, unquote, urlsplit

from tests import test_client_modes as base
from Libs.mobile_device_gen import (build_mobile_activation, generate_mobile_device, ttnet_resolution,
                                    _android_base64)
from Libs.mobile_log_encrypt_codec import tt_decrypt

gui = base.gui
STATE = {'boot_time': 1798000000, 'sim_operator': '23415'}


def record():
    device = {**generate_mobile_device(region='GB'), 'device_id': '7100000000000000005', 'install_id': '7100000000000000006'}
    device['fingerprint'] = {**device['fingerprint'], 'model': 'Pixel 8', 'resolution': '2400x1080',
                             'timezone_name': 'Asia/Kolkata', 'region': 'GB'}
    return device


class ActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = base.QApplication.instance() or base.QApplication([])

    def setUp(self):
        base.ModeTests.setUp(self)
        gui._ANDROID_ACTIVATIONS.clear()

    def test_query_is_applog_order_gzipped_and_encrypted_into_tt_info(self):
        device = record()
        url, pairs = build_mobile_activation(device, STATE, now_ms=1798000123456)
        self.assertEqual(url, 'https://log-va.tiktokv.com/service/2/app_alert_check/')
        self.assertEqual([name for name, _ in pairs], ['aid', 'device_id', 'tt_info'])
        self.assertEqual(pairs[:2], [('aid', '1233'), ('device_id', '7100000000000000005')])
        lines = pairs[2][1].split('\n')
        # Android's URL-safe Base64: a newline after each 76 characters and at the end.
        self.assertEqual(lines[-1], '')
        self.assertTrue(all(len(line) == 76 for line in lines[:-2]) and 0 < len(lines[-2]) <= 76)
        inner = gzip.decompress(tt_decrypt(base64.urlsafe_b64decode(pairs[2][1].replace('\n', '')))).decode()
        names = [part.split('=', 1)[0] for part in inner.split('&')]
        self.assertEqual(names, ['device_platform', 'os', 'ssmix', '_rticket', 'cdid', 'channel', 'aid', 'app_name',
                                 'version_code', 'version_name', 'manifest_version_code', 'update_version_code',
                                 'resolution', 'dpi', 'device_type', 'device_brand', 'language', 'os_api', 'os_version',
                                 'ac', 'iid', 'device_id', 'openudid', 'req_id', 'timezone', 'package',
                                 'real_package_name', 'mcc_mnc', 'sim_region', 'custom_bt'])
        values = dict(part.split('=', 1) for part in inner.split('&'))
        self.assertEqual((values['_rticket'], values['resolution'], values['device_type'], values['timezone']),
                         ('1798000123456', '1080*2400', 'Pixel 8', '5.5'))
        self.assertEqual((values['mcc_mnc'], values['sim_region'], values['package']), ('23415', 'gb', 'com.zhiliaoapp.musically'))
        self.assertEqual(int(values['custom_bt']) // 1000, STATE['boot_time'])

    def test_without_sdk_state_there_is_no_sim_or_boot_time(self):
        _, pairs = build_mobile_activation(record(), None)
        inner = gzip.decompress(tt_decrypt(base64.urlsafe_b64decode(pairs[2][1].replace('\n', '')))).decode()
        self.assertNotIn('mcc_mnc=', inner)
        self.assertNotIn('custom_bt=', inner)

    def test_android_base64_matches_the_platform_encoder(self):
        self.assertEqual(_android_base64(b'\xfb\xff'), '-_8=\n')
        self.assertEqual(_android_base64(bytes(57)), 'A' * 76 + '\n')
        self.assertEqual(ttnet_resolution('2400x1080'), '1080*2400')

    def test_activates_once_per_device_and_run_with_the_app_request_tag(self):
        device = record()
        stream = gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=device)
        self.addCleanup(stream.s.close)
        response = Mock(status_code=200)
        response.json.return_value = {'message': 'success'}
        with patch('Libs.sdk_session.device_state', return_value=STATE), \
             patch.object(stream.client, 'signature_headers', return_value={'x-argus': 'a'}), \
             patch.object(stream.s, 'request', return_value=response) as send:
            stream._activate_android()
            stream._activate_android()
        self.assertEqual(send.call_count, 1)
        url, headers = send.call_args.kwargs['url'], send.call_args.kwargs['headers']
        self.assertEqual(urlsplit(url).path, '/service/2/app_alert_check/')
        query = urlsplit(url).query
        self.assertEqual([name for name, _ in parse_qsl(query)], ['aid', 'device_id', 'tt_info'])
        self.assertIn('%0A', query)
        self.assertTrue(unquote(query.split('tt_info=')[1]).endswith('\n'))
        self.assertEqual(headers['x-tt-request-tag'], 't=0;n=1')
        self.assertEqual((headers['X-SS-DP'], headers['X-Argus']), ('1233', 'a'))
        self.assertNotIn('Content-Type', headers)

    def test_no_activation_before_the_sdk_session(self):
        stream = gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=record())
        self.addCleanup(stream.s.close)
        with patch('Libs.sdk_session.device_state', return_value=None), patch.object(stream.s, 'request') as send:
            stream._activate_android()
        send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
