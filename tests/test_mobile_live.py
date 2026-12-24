"""The Android LIVE lifecycle over HTTP as TikTok 48.3.3 sends it (real LIVE capture, 2026-12-24)."""
import re
import unittest
from unittest.mock import patch
from urllib.parse import parse_qsl

from tests import test_client_modes as base
from Libs.mobile_device_gen import generate_mobile_device
from Libs.mobile_requests import anchor_ping_form, java_hashmap_order, new_go_live_session_id

gui = base.gui


class AndroidLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = base.QApplication.instance() or base.QApplication([])

    def setUp(self):
        base.ModeTests.setUp(self)
        gui._GO_LIVE_SESSIONS.clear()
        gui._STREAM_STATUS_STARTED.clear()

    def stream(self):
        record = {**generate_mobile_device(), 'device_id': '7100000000000000007', 'install_id': '7100000000000000008'}
        stream = gui.Stream(cookies_path=self.cookies, device_type='mobile', device_profile=record)
        self.addCleanup(stream.s.close)
        return stream

    def test_ping_form_is_the_apps_hashmap(self):
        form = anchor_ping_form(room_id='1', stream_id='2', status=2, go_live_session_id='s', now_ms=1798000000000)
        self.assertEqual(list(form), ['room_id', 'bit_rate', 'report_mode', 'stream_id', 'reason_no',
                                      'go_live_session_id', 'request_time_ms', 'status'])
        self.assertEqual((form['bit_rate'], form['report_mode'], form['reason_no']), ('0', '0', '0'))
        self.assertEqual(anchor_ping_form(room_id='1', stream_id='2', status=4, go_live_session_id='s')['reason_no'], '1')
        self.assertRegex(new_go_live_session_id(1798000000000),
                         r'^goLiveSession_[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}_1798000000000_\d{1,2}$')
        self.assertEqual(list(java_hashmap_order({'b': 1, 'a': 2})), ['a', 'b'])

    def test_first_ping_reports_the_push_and_finish_is_one_ping_then_stream_end(self):
        stream = self.stream()
        posts, gets = [], []

        def post(method, url, *, params, data, headers, timeout=None, **_):
            posts.append(dict(parse_qsl(data.decode())))
            return {'status_code': 0, 'data': {}}

        def get(url, *, params, **_):
            gets.append((url.rsplit('/webcast/', 1)[1], dict(params)))
            return {'status_code': 0}

        with patch.object(stream, '_request_json_with_webcast_fallback', side_effect=post), \
             patch.object(stream, '_signed_get_json', side_effect=get), \
             patch.object(stream, 'getServerUrl', return_value='https://webcast.test/'), \
             patch.object(stream, '_ensure_region_context'):
            stream.liveHeartbeat(room_id='11', stream_id='22')
            stream.liveHeartbeat(room_id='11', stream_id='22')
            stream.endStream(room_id='11', stream_id='22')
        self.assertEqual([p['status'] for p in posts], ['2', '2', '4'])
        self.assertEqual(posts[-1]['reason_no'], '1')
        session = {p['go_live_session_id'] for p in posts}
        self.assertEqual(len(session), 1)
        self.assertTrue(session.pop().startswith('goLiveSession_'))
        statuses = [(path, params.get('status')) for path, params in gets if path.startswith('room/stream_status')]
        self.assertEqual(statuses, [('room/stream_status/', '1'), ('room/stream_status/', '3')])
        self.assertTrue(re.fullmatch(r'\d{13}', gets[-1][1]['timestamp']))

    def test_created_room_keeps_its_go_live_session(self):
        gui._remember_go_live_session('55', 'goLiveSession_x')
        self.assertEqual(gui._go_live_session('55'), 'goLiveSession_x')
        self.assertTrue(gui._go_live_session('56').startswith('goLiveSession_'))


if __name__ == '__main__':
    unittest.main()
