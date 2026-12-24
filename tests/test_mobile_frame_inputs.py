"""Mobile SDK plaintext, tick-batch and SEI contracts; synthetic identities and no network."""
import json
import unittest
from unittest.mock import patch

from Libs import ffmpeg_sei_proxy as proxy
from Libs.client_profiles import ANDROID_471_FRAME_SDK, ANDROID_FIXTURE_FRAME_SDK, mobile_record_defaults
from Libs.error_reporting import OperationError


def result(frametype='2', info='fixture'):
    return {'frametype': frametype, 'lid': '1', 'signinfo': info, 'signvalue': 'fixture', 'signversion': '2.0'}


def fake_ticks(calls):
    def sign(template, *, device_profile, mode, start_timestamp_ms, step_ms, count, start_index):
        calls.append({'template': template, 'mode': mode, 'start_ms': start_timestamp_ms,
                      'count': count, 'start_index': start_index})
        return [{'timestamp': (start_timestamp_ms + k * step_ms) // 1000,
                 'timestamp_ms': start_timestamp_ms + k * step_ms, 'index': start_index + k,
                 'signResult': result(info=str(start_index + k))} for k in range(count)]
    return sign


class MobileFrameInputTests(unittest.TestCase):
    def signer(self, platform='android'):
        return proxy.create_sei_signer(uid='1', device_id='2', room_id='3', aid='1233', width=1080, height=1920,
                                       implementation='mobile', device_profile={'mobile_platform': platform})

    def test_android_plaintext_is_the_linked_hash_map_without_frametype(self):
        signer = self.signer()
        self.assertEqual(signer._plaintext(1700000000123, 1),
                         '{"aid":"1233","uid":"1","did":"2","roomid":"3","timestamp":"1700000000123","index":"1"}')
        self.assertEqual(signer._template(), '{"aid":"1233","uid":"1","did":"2","roomid":"3"}')

    def test_ios_plaintext_uses_nsjsonserialization_key_order(self):
        for platform in ('iphone', 'ipad'):
            signer = self.signer(platform)
            self.assertEqual(signer.implementation, 'ios')
            self.assertEqual(signer._template(),
                             '{"index":"0","uid":"1","did":"2","roomid":"3","aid":"1233","timestamp":"0","frametype":"2"}')
            for timestamp, expected in ((1700000000123, 1700000000), (1700000000500, 1700000000),
                                        (1700000001500, 1700000002), (1700000000789, 1700000001)):
                self.assertEqual(signer._signed_timestamp(timestamp), expected)

    def test_ticks_are_batched_and_published_only_when_due(self):
        signer = self.signer()
        calls = []
        with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks(calls)), \
                patch.object(proxy.time, 'time', return_value=1700000000.789):
            signer.start_initial_prefetch()
        self.assertEqual(calls, [{'template': signer._template(), 'mode': 2, 'start_ms': 1700000000789,
                                  'count': 10, 'start_index': 1}])
        self.assertEqual(signer.latest_signature(1700000029000)['signinfo'], '1')
        self.assertEqual(signer.latest_signature(1700000045000)['signinfo'], '2')
        self.assertIsNone(signer.latest_signature(1699999999000))
        # Refill happens once under a minute of ticks remains, from the next unsigned tick.
        with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks(calls)):
            signer._fill(1700000250000)
        self.assertEqual((calls[-1]['start_ms'], calls[-1]['start_index']), (1700000300789, 11))

    def test_missed_ticks_keep_their_indices(self):
        signer = self.signer()
        calls = []
        with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks(calls)):
            signer._fill(1700000000000)
            signer._fill(1700000400000)  # outage: ticks at +300 s and +330 s passed unsigned
        self.assertEqual((calls[-1]['start_ms'], calls[-1]['start_index']), (1700000390000, 14))

    def test_failed_refill_does_not_consume_indices(self):
        signer = self.signer()
        calls = []
        with patch.object(proxy, 'frame_sign_ticks', side_effect=RuntimeError('offline')):
            with self.assertRaises(RuntimeError):
                signer._fill(1700000000000)
        with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks(calls)):
            signer._fill(1700000010000)
        self.assertEqual((calls[0]['start_ms'], calls[0]['start_index']), (1700000000000, 1))

    def test_android_and_ios_keyframe_sei(self):
        for platform in ('android', 'iphone'):
            signer = self.signer(platform)
            with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks([])):
                signer._fill(1700000000000)
            first = signer.keyframe_payload(0, False, now_ms=1700000001000)
            self.assertIsNone(signer.keyframe_payload(33, False, now_ms=1700000001033))
            second = signer.keyframe_payload(2000, True, now_ms=1700000003000)
            sign = json.dumps(result(info='1'), separators=(',', ':'))
            if platform == 'android':
                self.assertEqual(first, ('JSON{"push_video_height":1920,"push_video_width":1080,"sei_index":0,'
                                         '"signResult":' + sign + ',"source":"TTLiveSDK_Android","ts":1700000001000}').encode())
                self.assertTrue(second.endswith(b'"source":"TTLiveSDK_Android","ts":1700000003000}'))
            else:
                self.assertEqual(first, ('JSON{"push_video_height":1920,"push_video_width":1080,"signResult":' + sign +
                                         ',"source":"TTLiveSDK_IOS","sei_index":0}').encode())
                self.assertTrue(second.endswith(b'"source":"TTLiveSDK_IOS","ts":1700000003000,"sei_index":1}'))

    def test_stale_cache_halts_forwarding(self):
        signer = self.signer()
        with patch.object(proxy, 'frame_sign_ticks', side_effect=fake_ticks([])):
            signer._fill(1700000000000)
        signer._refreshing = True  # no refill attempt in this test
        with self.assertRaises(OperationError):
            signer.keyframe_payload(0, True, now_ms=1700000000000 + 400 * 1000)

    def test_startup_metadata_is_type_1_and_does_not_consume_periodic_index(self):
        for platform, expected, mode in (
                ('android', '{"aid":"1233","uid":"1","did":"2","roomid":"3","timestamp":"1700000000789"}', 1),
                ('iphone', '{"index":"0","uid":"1","did":"2","roomid":"3","aid":"1233","timestamp":"1700000001","frametype":"1"}', None)):
            signer = self.signer(platform)
            with patch.object(proxy, 'frame_sign', return_value=result('1')) as sign:
                metadata = json.loads(signer.startup_metadata(1700000000789))
            self.assertEqual(metadata['frametype'], '1')
            self.assertEqual(sign.call_args.args[0], expected)
            self.assertEqual(sign.call_args.kwargs.get('mode'), mode)
            self.assertEqual(signer._next_signed_index, 1)

    def test_wrong_startup_signature_type_fails_before_publishing(self):
        with patch.object(proxy, 'frame_sign', return_value=result('2')):
            with self.assertRaises(OperationError):
                self.signer().startup_metadata(1700000000000)

    def test_metadata_is_added_to_output_muxer_only_for_mobile(self):
        pc = proxy.create_sei_signer(uid='1', device_id='2', room_id='3', aid='8311', width=1920, height=1080)
        with patch.object(proxy, 'frame_sign') as sign:
            self.assertIsNone(pc.startup_metadata())
            sign.assert_not_called()
        metadata = '{"frametype":"1","signinfo":"fixture","signvalue":"fixture"}'
        command = proxy.ffmpeg_push_cmd('ffmpeg', 'fixture.flv', startup_metadata=metadata)
        self.assertEqual(command[command.index('-metadata') + 1], 'signResult=' + metadata)
        self.assertNotIn('-metadata', proxy.ffmpeg_push_cmd('ffmpeg', 'fixture.flv'))

    def test_pc_payload_keeps_live_studio_order(self):
        pc = proxy.create_sei_signer(uid='1', device_id='2', room_id='3', aid='8311', width=1920, height=1080)
        self.assertEqual(list(pc._build_sign_input(1700000000789).items()), [
            ('aid', '8311'), ('uid', '1'), ('did', '2'), ('roomid', '3'), ('frametype', '2'), ('timestamp', '1700000000')])

    def test_android_frame_sdk_defaults_to_live_registry_state(self):
        fresh = mobile_record_defaults({'mobile_platform': 'android'})
        self.assertEqual((fresh['frame_sdk']['metadata_field7'], fresh['frame_sdk']['captured_rule_1008']), (3, True))
        self.assertEqual(fresh['frame_sdk']['sdk_version'], 'v05.03.05-ov-android')
        for former in (ANDROID_471_FRAME_SDK, ANDROID_FIXTURE_FRAME_SDK):
            saved = mobile_record_defaults({'mobile_platform': 'android', 'frame_sdk': dict(former)})
            self.assertEqual(saved['frame_sdk'], fresh['frame_sdk'])
        custom = {**ANDROID_FIXTURE_FRAME_SDK, 'metadata_field6': 1}
        self.assertEqual(mobile_record_defaults({'mobile_platform': 'android', 'frame_sdk': custom})['frame_sdk'], custom)


if __name__ == '__main__':
    unittest.main()
