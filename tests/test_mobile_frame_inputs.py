"""Mobile SDK timestamp/index contracts; synthetic identities and no network."""
import concurrent.futures
import json
import unittest
from unittest.mock import patch

from Libs import ffmpeg_sei_proxy as proxy


class MobileFrameInputTests(unittest.TestCase):
    def signer(self, implementation='mobile', platform='android'):
        return proxy.LocalSeiSigner(uid='1', device_id='2', room_id='3',
            aid='8311' if implementation == 'pc' else '1233', width=1080, height=1920,
            implementation=implementation, device_profile={'mobile_platform': platform})

    def test_android_uses_exact_milliseconds_and_a_separate_signed_counter(self):
        signer = self.signer()
        first = signer._build_sign_input(1700000000123)
        second = signer._build_sign_input(1700000030456)
        self.assertEqual((first['timestamp'], first['index']), ('1700000000123', '1'))
        self.assertEqual((second['timestamp'], second['index']), ('1700000030456', '2'))
        self.assertEqual(signer.index, -1)
        outer = json.loads(signer.small_payload(now_ms=1700000030456)[4:])
        self.assertEqual(outer['sei_index'], 0)
        self.assertEqual(signer._build_sign_input(1700000060789)['index'], '3')
        self.assertEqual(self.signer()._build_sign_input(1700000060789)['index'], '1')

    def test_iphone_and_ipad_keep_rounded_unix_seconds(self):
        for platform in ('iphone', 'ipad'):
            signer = self.signer(platform=platform)
            self.assertEqual(signer.implementation, 'ios')
            for i, (timestamp, expected) in enumerate((
                    (1700000000123, '1700000000'),
                    (1700000000789, '1700000001'),
                    (1700000000500, '1700000000'),
                    (1700000001500, '1700000002')), 1):
                payload = signer._build_sign_input(timestamp)
                self.assertEqual(payload['timestamp'], expected)
                self.assertEqual(payload['index'], str(i))

    def test_pc_payload_is_unchanged_and_does_not_get_an_index(self):
        signer = self.signer('pc')
        expected = {'aid': '8311', 'uid': '1', 'did': '2', 'roomid': '3',
                    'frametype': '2', 'timestamp': '1700000000'}
        self.assertEqual(signer._build_sign_input(1700000000789), expected)
        self.assertEqual(signer._build_sign_input(1700000000789), expected)

    def test_concurrent_requests_cannot_reuse_the_signed_index(self):
        signer = self.signer()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            payloads = list(pool.map(signer._build_sign_input, [1700000000123] * 80))
        self.assertEqual(sorted(int(p['index']) for p in payloads), list(range(1, 81)))

    def test_failed_attempts_advance_index_and_reused_packets_do_not(self):
        signer = self.signer()
        result = {'frametype': '2', 'signversion': '2.0', 'signinfo': 'fixture',
                  'signvalue': 'fixture', 'lid': '1'}
        with patch.object(proxy, 'frame_sign', side_effect=[RuntimeError('offline'), result, result]) as sign:
            signer._refresh_sign_result(1700000000123, 'test')()
            signer._refresh_sign_result(1700000030123, 'test')()
            signer.startup_signed_payload(now_ms=1700000030123)
            signer.signed_payload(now_ms=1700000031123, refresh_signature=False)
            self.assertEqual(sign.call_count, 2)
            signer._refresh_sign_result(1700000060123, 'test')()
            self.assertEqual([c.args[0]['index'] for c in sign.call_args_list], ['1', '2', '3'])

    def test_startup_metadata_has_its_own_type_and_does_not_consume_periodic_index(self):
        for platform in ('android', 'iphone', 'ipad'):
            signer = self.signer(platform=platform)
            def result(payload, **kwargs):
                return {'frametype': payload['frametype'], 'signinfo': 'fixture',
                        'signvalue': 'fixture', 'signversion': '2.0', 'lid': '1'}
            with patch.object(proxy, 'frame_sign', side_effect=result) as sign:
                metadata = json.loads(signer.startup_metadata(1700000000789))
                payload = sign.call_args.args[0]
                self.assertEqual(metadata['frametype'], '1')
                self.assertEqual(payload['timestamp'], '1700000000789' if platform == 'android' else '1700000001')
                if platform == 'android':
                    self.assertNotIn('index', payload)
                else:
                    self.assertEqual(payload['index'], '0')
                self.assertFalse(signer.has_sign_result())
                self.assertEqual(signer._build_sign_input(1700000000999)['index'], '1')
                signer.startup_metadata(1700000060789)
                self.assertEqual(sign.call_count, 2)  # new RTMP connection signs fresh metadata

    def test_metadata_is_added_to_output_muxer_only_for_mobile(self):
        pc = self.signer('pc')
        with patch.object(proxy, 'frame_sign') as sign:
            self.assertIsNone(pc.startup_metadata())
            sign.assert_not_called()
        metadata = '{"frametype":"1","signinfo":"fixture","signvalue":"fixture"}'
        command = proxy.ffmpeg_push_cmd('ffmpeg', 'fixture.flv', startup_metadata=metadata)
        self.assertEqual(command[command.index('-metadata') + 1], 'signResult=' + metadata)
        self.assertNotIn('-metadata', proxy.ffmpeg_push_cmd('ffmpeg', 'fixture.flv'))

    def test_wrong_startup_signature_type_fails_before_publishing(self):
        with patch.object(proxy, 'frame_sign', return_value={
                'frametype': '2', 'signinfo': 'fixture', 'signvalue': 'fixture'}):
            with self.assertRaises(proxy.OperationError):
                self.signer().startup_metadata(1700000000000)


if __name__ == '__main__':
    unittest.main()
