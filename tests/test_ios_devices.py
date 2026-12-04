"""Native iOS registration vectors, direct transport, and independent storage."""
import copy
import gzip
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from Libs.client_profiles import mobile_record_defaults, switch_mobile_platform
from Libs.device_profiles import prepare_device_profiles
from Libs.ios_device_gen import (generate_ios_device, complete_ios_device_profile,
    prepare_ios_registration, parse_ios_registration, register_ios_device_identifiers,
    IOSRegistrationNotIssued)
from Libs.mobile_log_encrypt_codec import tt_encrypt, tt_decrypt
from tests import test_device_setup as setup


class IOSDeviceTests(unittest.TestCase):
    def test_native_ios_codec_vector(self):
        # Actual MusicallyCore 46.5.0 bd_dataByRandom output, offline ARM64
        # execution, deterministic libc rand low byte 0x78; no crypto hooks.
        native_sha256 = '7c59a184154f14f42672c62df21c438921155ec0352502d1d8e8975df11133c0'
        envelope = tt_encrypt(b'a' * 16, seed=b'\x78' * 32)
        self.assertEqual(hashlib.sha256(envelope).hexdigest(), native_sha256)
        self.assertEqual(len(envelope), 134)

    def test_generation_stays_coherent_and_completion_does_not_rotate(self):
        for platform in ('iphone', 'ipad'):
            a, b = generate_ios_device(platform=platform), generate_ios_device(platform=platform)
            self.assertNotEqual(a['identifiers'], b['identifiers'])
            self.assertEqual(a['device_id'], '')
            self.assertEqual(a['install_id'], '')
            self.assertTrue(a['fingerprint']['model'].lower().startswith(platform))
            self.assertNotIn('android_id', a['identifiers'])
            self.assertNotIn('idfa', a['identifiers'])
            original = copy.deepcopy(a)
            self.assertEqual(complete_ios_device_profile(a), original)
            self.assertEqual(a, original)

    def test_native_payload_encrypted_over_gzip_and_direct_json(self):
        record = generate_ios_device(platform='ipad')
        encrypted = prepare_ios_registration(record)
        plain = prepare_ios_registration(record, encoding='json')
        raw = gzip.decompress(tt_decrypt(encrypted['body']))
        self.assertEqual(raw, plain['body'])
        data = json.loads(raw)
        self.assertEqual(data['magic_tag'], 'ss_app_log')
        header = data['header']
        self.assertEqual(header['os'], 'iOS')
        self.assertEqual(header['sdk_version'], 272)
        self.assertEqual(header['cdid'], record['identifiers']['cdid'])
        self.assertEqual(header['vendor_id'], record['identifiers']['vendor_id'])
        self.assertEqual(header['app_version'], '46.5.0')
        for key in ('device_id', 'install_id', 'idfa', 'auth_status', 'os_api', 'openudid', 'google_aid', 'clientudid'):
            self.assertNotIn(key, header)
        self.assertEqual(encrypted['headers']['x-ss-stub'], hashlib.md5(encrypted['body']).hexdigest())
        self.assertEqual(encrypted['headers']['content-type'], 'application/octet-stream;tt-data=a')
        query = parse_qs(urlsplit(encrypted['url']).query)
        self.assertEqual(query['device_platform'], ['ipad'])
        self.assertEqual(query['tt_data'], ['a'])
        self.assertEqual(query['aid'], ['1233'])
        self.assertNotIn('tt_data', parse_qs(urlsplit(plain['url']).query))
        record['disable_idfv'] = True
        self.assertNotIn('vendor_id', prepare_ios_registration(record)['payload']['header'])

    def test_response_precision_and_registration_state(self):
        parsed = parse_ios_registration({'device_id': 123, 'device_id_str': '9876543210987654321',
            'install_id_str': '8765432109876543210', 'device_token': 'fixture-token', 'new_user': 1})
        self.assertEqual(parsed['device_id'], '9876543210987654321')
        self.assertEqual(parsed['registration']['device_token'], 'fixture-token')
        self.assertEqual(parsed['registration']['platform'], 'ios')
        for value in (None, False, -1, 'not-an-id'):
            with self.assertRaises(ValueError):
                parse_ios_registration({'device_id': value, 'install_id': '456'})
        with self.assertRaises(IOSRegistrationNotIssued):
            parse_ios_registration({'device_id': 0, 'install_id': 0})

    def test_direct_registration_preserves_identity_and_session_ownership(self):
        profile = generate_ios_device()
        original = copy.deepcopy(profile)
        client = Mock()
        client.post.return_value.json.return_value = {'device_id': '333', 'install_id': '444', 'new_user': 1}
        registered = register_ios_device_identifiers(client, device_profile=profile, return_profile=True)
        self.assertEqual(profile, original)
        self.assertEqual(registered['identifiers'], profile['identifiers'])
        self.assertEqual(registered['device_id'], '333')
        self.assertFalse(client.post.call_args.kwargs['allow_redirects'])
        self.assertNotIn('Cookie', client.post.call_args.kwargs['headers'])
        client.close.assert_not_called()
        with patch('Libs.mobile_device_gen._new_http_session', return_value=client):
            self.assertEqual(register_ios_device_identifiers(device_profile=profile), ('333', '444'))
        client.close.assert_called_once()
        client.reset_mock()
        client.post.return_value.json.return_value = {'device_id': 0, 'install_id': 0}
        with patch('Libs.mobile_device_gen._new_http_session', return_value=client):
            with self.assertRaises(IOSRegistrationNotIssued):
                register_ios_device_identifiers(device_profile=profile)
        client.close.assert_called_once()
        self.assertEqual(profile, original)

    def test_invalid_profiles_and_hosts_fail_before_network(self):
        invalid = ([], {'identifiers': []}, {'fingerprint': []},
                   {'identifiers': {'cdid': 'bad'}}, {'aid': '8311'},
                   {'registration_options': {'host': 'attacker.invalid'}},
                   {'registration_options': {'encoding': 'unknown'}})
        with patch('Libs.mobile_device_gen._new_http_session') as session:
            for profile in invalid:
                with self.subTest(profile=profile), self.assertRaises(ValueError):
                    register_ios_device_identifiers(device_profile=profile)
            session.assert_not_called()

    def test_three_platform_roundtrip_preserves_ids_and_saved_metadata(self):
        android = mobile_record_defaults({'device_id': '111', 'install_id': '222',
            'fingerprint': {'model': 'fixture-Android'}, 'header_sdk': {'sdk_version': 'custom'},
            'create_params': {'custom': 'keep'}})
        first = switch_mobile_platform(android, 'iphone')
        self.assertEqual(first['device_id'], '')
        self.assertEqual(first['app_version'], '46.5.0')
        first.update(device_id='333', install_id='444')
        ids = copy.deepcopy(first['identifiers'])
        ipad = switch_mobile_platform(first, 'ipad')
        self.assertNotEqual(ipad['identifiers'], ids)
        self.assertEqual(ipad['device_id'], '')
        ipad.update(device_id='555', install_id='666')
        restored = switch_mobile_platform(ipad, 'android')
        for key, value in android.items():
            self.assertEqual(restored[key], value)
        restored = switch_mobile_platform(restored, 'iphone')
        self.assertEqual((restored['device_id'], restored['install_id']), ('333', '444'))
        self.assertEqual(restored['identifiers'], ids)
        self.assertNotIn('platform_profiles', restored['platform_profiles']['android'])
        self.assertEqual(switch_mobile_platform(restored, 'ipad')['device_id'], '555')

    def test_old_compatibility_selection_archives_android_instead_of_reusing_ids(self):
        old = {'mobile_platform': 'iphone', 'device_id': '111', 'install_id': '222',
               'app_version': '47.9.3', 'identifiers': {'android_id': 'abcdef0123456789'},
               'fingerprint': {'model': 'Pixel 8'}}
        prepared = prepare_device_profiles({'mobile': old})['mobile']
        self.assertEqual(prepared['device_id'], '')
        self.assertEqual(prepared['app_version'], '46.5.0')
        self.assertEqual(prepared['identity_platform'], 'ios')
        self.assertNotIn('android_id', prepared['identifiers'])
        self.assertEqual(prepared['platform_profiles']['android']['device_id'], '111')
        self.assertEqual(prepare_device_profiles({'mobile': prepared})['mobile'], prepared)


class IOSSetupTests(unittest.TestCase):
    setUpClass = classmethod(setup.DeviceSetupTests.setUpClass.__func__)
    setUp = setup.DeviceSetupTests.setUp
    window = setup.DeviceSetupTests.window
    finish = setup.DeviceSetupTests.finish

    def test_gui_saves_local_ios_before_registration_and_restores_android(self):
        w = self.window()
        w.devices['mobile'] = mobile_record_defaults({'device_id': '333', 'install_id': '444'})
        w.device_type_combo.setCurrentIndex(1)
        options = w.mobile_broadcast_options
        options.platform_combo.setCurrentIndex(options.platform_combo.findData('iphone'))
        self.assertTrue(w.device_initialization_in_flight)
        saved = json.loads(Path(self.path).read_text())['devices']['mobile']
        self.assertEqual(saved['identity_platform'], 'ios')
        self.assertEqual(saved['device_id'], '')
        self.assertEqual(saved['platform_profiles']['android']['device_id'], '333')
        before = copy.deepcopy(saved['identifiers'])
        def registered(**kwargs):
            return {**kwargs['device_profile'], 'device_id': '555', 'install_id': '666',
                    'registration': {'platform': 'ios', 'device_token': 'fixture-token'}}
        with patch('TiktokStreamKeyGenerator.register_ios_device_identifiers', side_effect=registered) as ios, \
             patch('TiktokStreamKeyGenerator.register_mobile_device_identifiers') as android:
            self.finish()
            ios.assert_called_once()
            android.assert_not_called()
        self.assertEqual(w.device_id, '555')
        self.assertEqual(w.devices['mobile']['identifiers'], before)
        options.platform_combo.setCurrentIndex(0)
        self.assertEqual((w.device_id, w.install_id), ('333', '444'))
        options.platform_combo.setCurrentIndex(options.platform_combo.findData('iphone'))
        self.assertEqual((w.device_id, w.install_id), ('555', '666'))
        restored = self.window()
        self.assertEqual(restored.device_id, '555')
        self.assertEqual(restored.devices['mobile']['identifiers'], before)

    def test_failed_ios_setup_retains_local_profile_for_retry(self):
        w = self.window()
        w.devices['mobile'] = generate_ios_device()
        w.devices['mobile']['registration_options'] = {'host': 'api.tiktokv.com'}
        before = copy.deepcopy(w.devices['mobile']['identifiers'])
        with patch('TiktokStreamKeyGenerator.register_ios_device_identifiers',
                   side_effect=IOSRegistrationNotIssued('TikTok returned zero iOS IDs')):
            w.start_device_initialization()
            self.finish()
        self.assertIn('iPhone device setup failed', w.device_setup_status.text())
        self.assertEqual(w.devices['mobile']['identifiers'], before)
        self.assertEqual(w.devices['mobile']['device_id'], '')
        self.assertEqual(json.loads(Path(self.path).read_text())['devices']['mobile']['identifiers'], before)
