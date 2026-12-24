"""Mobile version defaults and migration preserve saved installation identity."""
import copy
import json
import os
import unittest
from urllib.parse import parse_qs, urlsplit

from Libs import client_versions
from Libs.client_profiles import ClientImplementation, mobile_record_defaults
from Libs.mobile_device_gen import generate_mobile_device, prepare_mobile_registration

PUBLISHED = {'schema': 1, 'android': {
    **client_versions.BUILTIN_ANDROID, 'app_version': '49.1.2', 'version_code': '490102',
    'manifest_version_code': '2024901020', 'update_version_code': '2024901020',
    'ttnet_version': '4.2.250.1-tiktok', 'cronet_version': 'abcdef12_2027-01-01',
    'cronet_user_agent': 'Cronet/TTNetVersion:abcdef12 2027-01-01 QuicVersion:12345678 2027-01-01',
    'webcast_sdk_version': '4800', 'header_sdk_version': 'v05.03.06-ov-android',
    'applog_git_hash': '1234567', 'applog_sdk_version': '2.5.15.0', 'applog_sdk_version_code': 205150090}}


class MobileDefaultsTests(unittest.TestCase):
    def setUp(self):
        client_versions._reset_for_tests()
        if os.path.exists(client_versions._path()):
            os.remove(client_versions._path())

    tearDown = setUp

    def test_new_profile_and_registration_use_current_version(self):
        record = mobile_record_defaults({})
        self.assertEqual(record['app_version'], '48.3.3')
        self.assertEqual(record['version_code'], '2024803030')
        self.assertEqual(record['ttnet_version'], '4.2.243.68-tiktok')
        self.assertEqual(record['cronet_version'], '61c46069_2026-11-11')
        device = generate_mobile_device()
        prepared = prepare_mobile_registration(device, encoding='json')
        query = parse_qs(urlsplit(prepared['url']).query)
        self.assertEqual(query['app_version'], ['48.3.3'])
        self.assertEqual(query['version_code'], ['480303'])
        agent = prepared['headers']['user-agent']
        self.assertTrue(agent.startswith('com.zhiliaoapp.musically/2024803030 (Linux; U; Android '), agent)
        self.assertTrue(agent.endswith('; Cronet/TTNetVersion:61c46069 2026-11-11 QuicVersion:11b0c8c6 2026-10-27)'))

    def test_saved_old_defaults_upgrade_without_regenerating_identity(self):
        for old in ({'app_version': '47.1.4', 'version_code': '2024701040', 'manifest_version_code': 2024701040,
                     'update_version_code': '2024701040', 'ttnet_version': '4.2.243.64-tiktok',
                     'cronet_version': 'eeeffe19_2026-08-31',
                     'header_sdk': {'sdk_version': 'v05.03.01-ov-android', 'argus_fields': []}},
                    {'app_version': '47.9.3', 'version_code': '2024709030', 'ttnet_version': '4.2.243.66-tiktok',
                     'cronet_version': '093e42e6_2026-09-28',
                     'header_sdk': {'sdk_version': 'v05.03.04-ov-android', 'argus_fields': []}}):
            with self.subTest(version=old['app_version']):
                saved = {'aid': '1233', 'device_id': '456', 'install_id': '789', **old,
                         'identifiers': {'openudid': '0123456789abcdef', 'cdid': 'saved-installation'},
                         'fingerprint': {'model': 'saved-model'},
                         'frame_sdk': {'sdk_version': 'v05.03.01-ov-android', 'rk_k': 1}}
                original = copy.deepcopy(saved)
                result = mobile_record_defaults(saved)
                self.assertEqual(saved, original)
                for key in ('aid', 'device_id', 'install_id', 'identifiers', 'fingerprint', 'frame_sdk'):
                    self.assertEqual(result[key], original[key])
                self.assertNotIn('header_sdk', result)
                query = ClientImplementation('mobile', result).mobile_params(device_id='456', install_id='789')
                self.assertEqual(query['version_name'], '48.3.3')
                self.assertEqual(query['version_code'], '480303')
                self.assertEqual(query['manifest_version_code'], '2024803030')
                self.assertEqual(query['update_version_code'], '2024803030')
                self.assertNotIn('ttnet_version', query)   # 48.3.3 sends no network-stack version on webcast

    def test_custom_metadata_and_current_header_context_are_preserved(self):
        saved = {'app_version': '48.0.0', 'version_code': '2024800000',
                 'ttnet_version': 'custom-stack', 'cronet_version': 'custom-cronet',
                 'header_sdk': {'sdk_version': 'v05.03.04-ov-android'}}
        result = mobile_record_defaults(saved)
        for key, value in saved.items():
            self.assertEqual(result[key], value)

    def test_profiles_follow_the_release_the_api_publishes(self):
        before = mobile_record_defaults({'device_id': '456', 'install_id': '789',
                                         'header_sdk': {'sdk_version': 'v05.03.05-ov-android'}})
        custom = mobile_record_defaults({'app_version': '48.0.0', 'version_code': '2024800000'})
        self.assertTrue(client_versions.record_published(PUBLISHED))
        self.assertFalse(client_versions.record_published(PUBLISHED))
        with open(client_versions._path(), encoding='utf-8') as file:
            self.assertEqual(json.load(file)['android']['app_version'], '49.1.2')
        client_versions._reset_for_tests()       # a restarted GUI reads the saved release
        after = mobile_record_defaults(before)
        self.assertEqual((after['app_version'], after['version_code']), ('49.1.2', '2024901020'))
        self.assertEqual(after['ttnet_version'], '4.2.250.1-tiktok')
        self.assertNotIn('header_sdk', after)
        query = ClientImplementation('mobile', after).mobile_params(device_id='456', install_id='789')
        self.assertEqual((query['version_code'], query['webcast_sdk_version']), ('490102', '4800'))
        self.assertIn('Cronet/TTNetVersion:abcdef12', ClientImplementation('mobile', after).mobile_headers()['user-agent'])
        self.assertEqual(mobile_record_defaults(custom)['app_version'], '48.0.0')
        device = mobile_record_defaults(generate_mobile_device())
        prepared = prepare_mobile_registration(device, encoding='json')
        self.assertEqual(parse_qs(urlsplit(prepared['url']).query)['version_code'], ['490102'])

    def test_invalid_published_versions_are_ignored(self):
        for value in (None, {}, {'schema': 2, 'android': PUBLISHED['android']},
                      {'schema': 1, 'android': {**PUBLISHED['android'], 'app_version': '49'}},
                      {'schema': 1, 'android': {**PUBLISHED['android'], 'manifest_version_code': 'x'}}):
            with self.subTest(value=value):
                self.assertFalse(client_versions.record_published(value))
        self.assertEqual(client_versions.android_release()['app_version'], '48.3.3')


class HostedResponseTests(unittest.TestCase):
    def setUp(self):
        client_versions._reset_for_tests()
        if os.path.exists(client_versions._path()):
            os.remove(client_versions._path())

    tearDown = setUp

    def test_signing_and_frame_responses_update_the_release(self):
        from unittest.mock import Mock, patch
        from Libs import XFrameSign, signers
        headers = {'x-khronos': '1', 'x-ladon': 'l', 'x-argus': 'a', 'x-gorgon': 'g'}
        response = Mock(status_code=200, headers={}, text='',
                        json=lambda: {'success': True, 'headers': headers, 'client_versions': PUBLISHED})
        with patch.object(signers.requests, 'post', return_value=response), patch.object(signers, '_log'):
            self.assertEqual(signers._post_signatures({'implementation': 'mobile'})['x-gorgon'], 'g')
        self.assertEqual(client_versions.android_release()['app_version'], '49.1.2')
        client_versions._reset_for_tests()
        os.remove(client_versions._path())
        frame = Mock(status_code=200, headers={}, text='',
                     json=lambda: {'success': True, 'signatures': [], 'client_versions': PUBLISHED})
        with patch.object(XFrameSign.requests, 'post', return_value=frame), patch.object(XFrameSign, '_log'):
            XFrameSign._post_json('/framesign/batch', {'implementation': 'mobile'})
        self.assertEqual(client_versions.android_release()['app_version'], '49.1.2')
