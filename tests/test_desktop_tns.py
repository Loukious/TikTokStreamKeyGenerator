import io
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from Libs.desktop_tns import DesktopTnsReporter, relay_has_video
from Libs.ffmpeg_sei_proxy import inject_stream


class DesktopTnsTests(unittest.TestCase):
    def make_reporter(self, factory, active):
        return DesktopTnsReporter(factory, '9000000000000000001', '9000000000000000002', active,
            device_id='123', install_id='456', priority_region='gb',
            room_host='https://webcast-fixture.tiktokv.us/', session_cookie='fixture-session')

    def test_each_live_relay_needs_recent_video(self):
        with tempfile.TemporaryDirectory() as directory:
            landscape = Path(directory, 'landscape.activity')
            portrait = Path(directory, 'portrait.activity')
            first, second = Mock(), Mock()
            first.poll.return_value = second.poll.return_value = None
            relays = [(first, landscape), (second, portrait)]
            self.assertFalse(relay_has_video(relays))
            landscape.touch()
            self.assertTrue(relay_has_video(relays[:1]))
            self.assertFalse(relay_has_video(relays))
            portrait.touch()
            self.assertTrue(relay_has_video(relays))
            stale = time.time() - 10
            os.utime(portrait, (stale, stale))
            self.assertFalse(relay_has_video(relays))
            portrait.touch()
            second.poll.return_value = 0
            self.assertFalse(relay_has_video(relays))

    def test_signed_batches_wait_for_media_and_discard_a_failed_batch(self):
        stream = Mock()
        stream._studio_params.return_value = {'aid': '8311'}
        stream._signed_get_json.return_value = {'status_code': 0, 'data': {
            'cli_tns_collect_interval_ms': 500, 'tns_report_interval_ms': 2000}}
        stream._signed_post_json.side_effect = [TimeoutError(), {'status_code': 0}]
        clock = SimpleNamespace(tick=0)
        reporter = self.make_reporter(Mock(), lambda: clock.tick not in (4, 5))

        def wait(_):
            clock.tick += 1
            return clock.tick == 9

        reporter._stopped.wait = wait
        base = 'https://webcast-fixture.tiktokv.us/'
        with patch('Libs.desktop_tns.time.monotonic', side_effect=lambda: clock.tick), \
                patch('Libs.desktop_tns._milliseconds', side_effect=lambda: clock.tick * 1000), \
                self.assertLogs('Libs.desktop_tns', level='WARNING'):
            reporter._report(stream, base)

        stream._signed_get_json.assert_called_once_with(base + 'webcast/game/basic/create_info/',
            params={'aid': '8311', 'scene': '1'}, timeout=5, retry=False)
        expected_batches = [[2000, 3000], [7000, 8000]]
        self.assertEqual(stream._signed_post_json.call_count, len(expected_batches))
        for call, expected_times in zip(stream._signed_post_json.call_args_list, expected_batches):
            self.assertEqual(call.args, (base + 'webcast/game/tns/piracy_info/',))
            self.assertEqual(call.kwargs['params'], {'aid': '8311'})
            self.assertFalse(call.kwargs['retry'])
            payload = call.kwargs['payload']
            self.assertEqual(payload['room_id'], '9000000000000000001')
            self.assertEqual(payload['user_id'], '9000000000000000002')
            self.assertEqual([item['record_time'] for item in payload['details']], expected_times)
            for item in payload['details']:
                self.assertEqual(item['micro_sound'], 100)
                self.assertIs(item['has_microphones'], True)
            self.assertEqual(payload['operation_info']['is_allow_collect'], 0)
            self.assertEqual(payload['details'][0]['game_program'], [])

    def test_worker_uses_room_host_with_the_same_desktop_session(self):
        for kind, cookie, expected in [('pc', 'fixture-session', True),
                ('mobile', 'fixture-session', False), ('pc', 'replaced-session', False)]:
            with self.subTest(kind=kind, cookie=cookie):
                stream = Mock(client=SimpleNamespace(kind=kind))
                stream._cookie_value.return_value = cookie
                manager = Mock()
                manager.__enter__ = Mock(return_value=stream)
                manager.__exit__ = Mock(return_value=False)
                reporter = self.make_reporter(lambda: manager, lambda: True)
                with patch.object(reporter, '_report') as report:
                    reporter._run()
                if expected:
                    report.assert_called_once_with(stream, 'https://webcast-fixture.tiktokv.us/')
                else:
                    report.assert_not_called()

    def test_proxy_marks_video_after_writing_a_media_packet(self):
        def flv_tag(tag_type, data):
            header = bytes([tag_type]) + len(data).to_bytes(3, 'big') + bytes(7)
            return header + data + (len(data) + len(header)).to_bytes(4, 'big')

        header = b'FLV\x01\x05\x00\x00\x00\x09' + bytes(4)
        packets = (flv_tag(8, b'\xaf\x01\0') + flv_tag(9, b'\x17\x00\0\0\0') +
                   flv_tag(9, b'\x17\x01\0\0\0\x65'))
        output = io.BytesIO()
        positions = []
        with patch('Libs.ffmpeg_sei_proxy.StudioSeiPacer.due', return_value=[]):
            inject_stream(io.BytesIO(header + packets), lambda: output, Mock(), 60, io.StringIO(),
                          on_video=lambda: positions.append(output.tell()))
        self.assertEqual(positions, [len(header + packets)])
