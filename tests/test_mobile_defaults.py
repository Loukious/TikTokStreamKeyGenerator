"""Mobile version defaults and migration preserve saved installation identity."""
import copy
import unittest

from Libs.client_profiles import ClientImplementation, mobile_record_defaults
from Libs.mobile_device_gen import generate_mobile_device, prepare_mobile_registration
from urllib.parse import parse_qs, urlsplit


class MobileDefaultsTests(unittest.TestCase):
    def test_new_profile_and_registration_use_current_version(self):
        record = mobile_record_defaults({})
        self.assertEqual(record['app_version'], '47.9.3')
        self.assertEqual(record['version_code'], '2024709030')
        self.assertEqual(record['ttnet_version'], '4.2.243.66-tiktok')
        self.assertEqual(record['cronet_version'], '093e42e6_2026-09-28')
        prepared = prepare_mobile_registration(generate_mobile_device(), encoding='json')
        query = parse_qs(urlsplit(prepared['url']).query)
        self.assertEqual(query['app_version'], ['47.9.3'])
        self.assertEqual(query['version_code'], ['470903'])

    def test_saved_old_defaults_upgrade_without_regenerating_identity(self):
        saved = {'aid': '1233', 'device_id': '456', 'install_id': '789',
                 'app_version': '47.1.4', 'version_code': '2024701040',
                 'manifest_version_code': 2024701040, 'update_version_code': '2024701040',
                 'ttnet_version': '4.2.243.64-tiktok', 'cronet_version': 'eeeffe19_2026-08-31',
                 'identifiers': {'openudid': '0123456789abcdef', 'cdid': 'saved-installation'},
                 'fingerprint': {'model': 'saved-model'},
                 'header_sdk': {'sdk_version': 'v05.03.01-ov-android', 'argus_fields': []},
                 'frame_sdk': {'sdk_version': 'v05.03.01-ov-android', 'rk_k': 1}}
        original = copy.deepcopy(saved)
        result = mobile_record_defaults(saved)
        self.assertEqual(saved, original)
        for key in ('aid', 'device_id', 'install_id', 'identifiers', 'fingerprint', 'frame_sdk'):
            self.assertEqual(result[key], original[key])
        self.assertNotIn('header_sdk', result)
        query = ClientImplementation('mobile', result).mobile_params(device_id='456', install_id='789')
        self.assertEqual(query['version_name'], '47.9.3')
        self.assertEqual(query['version_code'], '470903')
        self.assertEqual(query['manifest_version_code'], '2024709030')
        self.assertEqual(query['update_version_code'], '2024709030')

    def test_custom_metadata_and_current_header_context_are_preserved(self):
        saved = {'app_version': '48.0.0', 'version_code': '2024800000',
                 'ttnet_version': 'custom-stack', 'cronet_version': 'custom-cronet',
                 'header_sdk': {'sdk_version': 'v05.03.04-ov-android'}}
        result = mobile_record_defaults(saved)
        for key, value in saved.items():
            self.assertEqual(result[key], value)
