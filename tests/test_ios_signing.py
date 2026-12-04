"""Native iOS routing and saved-profile migration; no external requests."""
import base64
import copy
import os
import unittest
from unittest.mock import patch

from Libs import signing_backend as backend
from Libs import signers, XFrameSign
from Libs.client_profiles import (ClientImplementation, IOS_SDK_VERSION,
                                 mobile_record_defaults, switch_mobile_platform)


class IOSSigningTests(unittest.TestCase):
    def record(self, platform='iphone'):
        return mobile_record_defaults({'mobile_platform': platform, 'identity_platform': 'ios',
                                       'device_id': '1234567890123456789',
                                       'install_id': '2345678901234567890'})

    def test_android_context_migration_preserves_identity(self):
        record = self.record()
        record['device_token'] = 'saved-token'
        record['header_sdk'] = {'sdk_version': 'v05.03.04-ov-android', 'argus_fields': [1]}
        record['frame_sdk'] = {'sdk_version': 'v05.03.01-ov-android', 'rk_k': 0,
                               'metadata_field6': 270088, 'captured_rule_1008': False}
        original = copy.deepcopy(record)
        result = mobile_record_defaults(record)
        for key in ('device_id', 'install_id', 'device_token', 'identifiers', 'fingerprint'):
            self.assertEqual(result[key], original[key])
        self.assertEqual(result['header_sdk']['sdk_version'], IOS_SDK_VERSION)
        self.assertNotIn('argus_fields', result['header_sdk'])
        self.assertEqual(result['frame_sdk'], {'sdk_version': IOS_SDK_VERSION,
                         'metadata_identifier': '', 'metadata_field6': 1, 'metadata_field7': 4})
        self.assertEqual(record, original)
        result['frame_sdk']['metadata_identifier'] = 'custom'
        result['header_sdk']['argus_fields'] = [3]
        self.assertEqual(mobile_record_defaults(result), result)

    def test_platform_switch_restores_native_context_and_ids(self):
        record = self.record()
        record['frame_sdk']['metadata_identifier'] = 'saved'
        android = switch_mobile_platform(record, 'android')
        self.assertTrue(android['frame_sdk']['sdk_version'].endswith('-android'))
        restored = switch_mobile_platform(android, 'iphone')
        self.assertEqual(restored['frame_sdk'], record['frame_sdk'])
        self.assertEqual(restored['device_id'], record['device_id'])

    def test_both_ios_platforms_send_native_selector_and_exact_body(self):
        output = {'x-khronos': '1700000000', 'x-argus': 'a', 'x-ladon': 'l', 'x-gorgon': 'g'}
        body = b'a=%2F&b=+\x00'
        url = 'https://example.invalid/anchor_ping/?a=%2f&a=2'
        with patch.dict(os.environ, TIKTOK_SIGNER_MODE='api', TIKTOK_MOBILE_API_ENABLED='1'), \
             patch.object(signers, '_should_use_api', return_value=True), \
             patch.object(signers, '_post_signatures', return_value=output) as send:
            for platform in ('iphone', 'ipad'):
                record = self.record(platform)
                result = ClientImplementation('mobile', record).signature_headers(
                    1700000000, url=url, headers={'x-common-params-v2': 'not-in-query'}, body=body)
                self.assertEqual(result, output)
                payload = send.call_args.args[0]
                self.assertEqual(payload['implementation'], 'ios')
                self.assertEqual(payload['url'], url)
                self.assertEqual(base64.b64decode(payload['body_base64']), body)
                self.assertEqual(payload['sdk_context'], record['header_sdk'])
            for body in (None, b''):
                backend.signature_headers(1700000000, '1233', implementation='ios', body=body)
                self.assertEqual(send.call_args.args[0]['body_base64'], None if body is None else '')
            with patch.object(signers, '_post_signatures', return_value={k: v for k, v in output.items() if k != 'x-gorgon'}):
                with self.assertRaisesRegex(RuntimeError, 'x-gorgon'):
                    backend.signature_headers(1700000000, '1233', implementation='ios')

    def test_proxy_mobile_selector_uses_ios_frames_without_pc_cache(self):
        result = {'signversion': '2.0', 'signinfo': 'i', 'signvalue': 'v', 'lid': '123'}
        with patch.dict(os.environ, TIKTOK_SIGNER_MODE='api', TIKTOK_MOBILE_API_ENABLED='1'), \
             patch.object(signers, '_should_use_api', return_value=True), \
             patch.object(XFrameSign, '_post_json', return_value=result) as send, \
             patch.object(XFrameSign, '_frame_sign_from_cache') as pc_cache:
            for platform in ('iphone', 'ipad'):
                record = self.record(platform)
                backend.frame_sign({'aid': '1233'}, implementation='mobile', device_profile=record)
                self.assertEqual(send.call_args.args[1]['implementation'], 'ios')
                self.assertEqual(send.call_args.args[1]['sdk_context'], record['frame_sdk'])
            pc_cache.assert_not_called()

    def test_development_uses_ios_sdk_options(self):
        record = self.record()
        with patch.dict(os.environ, TIKTOK_SIGNER_MODE='dev'), patch.object(backend, '_local_mobile') as local:
            client = ClientImplementation('mobile', record)
            client.signature_headers(1700000000, url='https://example.invalid/')
            opts = local.return_value.signature_headers.call_args.kwargs
            self.assertEqual(opts['ios_sdk_version'], IOS_SDK_VERSION)
            self.assertEqual(opts['ios_os_version'], record['fingerprint']['os_version'])
            self.assertNotIn('android_sdk_version', opts)
            client.frame_sign({'aid': '1233'})
            opts = local.return_value.frame_sign.call_args.kwargs
            self.assertEqual(opts, {k: v for k, v in record['frame_sdk'].items() if k != 'sdk_version'})
            record['frame_sdk']['sdk_version'] = 'unsupported'
            with self.assertRaisesRegex(ValueError, 'SDK version'):
                ClientImplementation('mobile', record).frame_sign({'aid': '1233'})


if __name__ == '__main__':
    unittest.main()
