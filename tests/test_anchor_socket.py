"""TikTok 48.3.3's Android LIVE room socket: query, handshake, frames and the anchor's status uplinks.

Sizes and orders come from the app's own frames on a real LIVE (structure only, no IDs kept).
"""
import base64
import json
import contextlib
import gzip
import hashlib
import socket
import threading
import unittest

from Libs import anchor_socket as room
from Libs.live_chat import fields

ROOM = 7400000000000000001        # 19 digits like a real room/stream ID
CAPTURED_ORDER = (
    'app_language app_type channel device_type language rid resolution update_version_code cdid sys_region uoo '
    'last_install_time timezone_name residence ac effect_sdk_version current_network_quality_info device_id compress '
    'mcc_mnc version_code zstd_dict_version ab_version live_id device_platform region aid room_id _rticket '
    'manifest_version_code current_region iid host_abi locale openudid content_language sid is_pad ac2 os_api identity '
    'webcast_locale dpi carrier_region os os_version timezone_offset carrier_region_v2 webcast_sdk_version app_name '
    'version_name device_brand op_region webcast_language build_number sup_ws_ds_opt ts').split()
FRONTIER = ['aid', 'device_id', 'access_key', 'fpid', 'sdk_version', 'iid', 'pl', 'ne', 'version_code', 'is_background',
            'x_update_version', 'x_fsdk_v', 'ttnet_ignore_offline']


def common_params():
    values = {key: 'v' for key in room.SOCKET_COMMON_KEYS}
    values.update(aid='1233', device_id='7100000000000000009', iid='7100000000000000010', version_code='480303',
                  update_version_code='2024803030', ssmix='a', priority_region='US')
    return values


class AnchorSocketWireTests(unittest.TestCase):
    def test_query_follows_the_apps_hashmap_and_frontier_order(self):
        params = room.socket_params(common_params(), room_id=ROOM, session_id='s' * 32, cdid='c', openudid='o',
                                    compress='zstd_dict', zstd_dict_version='250330')
        self.assertEqual([key for key, _ in params], CAPTURED_ORDER + FRONTIER)
        values = dict(params[:len(CAPTURED_ORDER)])
        self.assertEqual((values['identity'], values['rid'], values['room_id'], values['live_id'], values['sid']),
                         ('anchor', str(ROOM), str(ROOM), '12', 's' * 32))
        self.assertNotIn('ssmix', values)
        self.assertNotIn('priority_region', values)
        frontier = dict(params[len(CAPTURED_ORDER):])
        self.assertEqual(frontier['access_key'], hashlib.md5(
            b'9e1bd35ec9db7b8d846de66ed140b1ad97100000000000000009f8a69f1719916z').hexdigest())
        self.assertEqual((frontier['x_update_version'], frontier['ttnet_ignore_offline']), ('2024803030', '1'))
        gzip_params = dict(room.socket_params(common_params(), room_id=ROOM, session_id=''))
        self.assertEqual(gzip_params['compress'], 'gzip')
        self.assertNotIn('zstd_dict_version', gzip_params)

    def test_handshake_headers_in_the_apps_wire_order(self):
        headers = room.handshake_headers(user_agent='ua', webcast_sdk_version='4740', ttnet_version='4.2.243.68-tiktok',
                                         tnc_abtest='12345678,23456789', tnc_etag='e', cookie='sessionid=x',
                                         trace_id='t', reconnects=1, last_error=-7, cylons='C')
        self.assertEqual([key for key, _ in headers], [
            'Connection', 'Pragma', 'Cache-Control', 'x-support-ack', 'x-tt-abtest', 'x-tt-ext-info',
            'fallback_timeout_mills', 'sdk-version', 'x-bd-kmsv', 'x-tt-request-tag', 'Upgrade', 'Origin',
            'Sec-WebSocket-Version', 'rpc-persist-pyxis-policy-v-tnc', 'X-SS-DP', 'x-tt-trace-id', 'Cookie', 'User-Agent',
            'Accept-Encoding', 'x-tt-pba-encode', 'X-Cylons'])
        values = dict(headers)
        self.assertEqual(values['x-tt-request-tag'], 'wsr-cnt=1;wsr-nerr=-7;s=-1;p=0')
        self.assertEqual(values['Origin'], 'wss://webcast-ws.tiktokv.com')
        self.assertEqual(values['x-tt-pba-encode'], '4040')
        self.assertEqual(values['sdk-version'], '4740')
        self.assertEqual(values['fallback_timeout_mills'], '1000')
        self.assertEqual(values['x-tt-abtest'], '12345678,23456789')
        self.assertEqual(values['x-tt-ext-info'], 'etag=e;net_type=2;version=4.2.243.68-tiktok')
        self.assertEqual(dict(room.handshake_headers(user_agent='ua', webcast_sdk_version='4740', ttnet_version='v',
                                                     tnc_abtest='11111111,22222222,11111111'))['x-tt-abtest'],
                         '11111111,22222222')
        names = [name for name, _ in room.handshake_headers(user_agent='ua', webcast_sdk_version='4740', ttnet_version='v',
                                                            tnc_abtest='1', tnc_etag='e', tt_token='token')]
        self.assertEqual(names[names.index('x-tt-ext-info') + 1:names.index('x-tt-ext-info') + 3],
                         ['X-Tt-Token', 'fallback_timeout_mills'])
        self.assertNotIn('X-Tt-Token', dict(room.handshake_headers(user_agent='ua', webcast_sdk_version='4740',
                                                                   ttnet_version='v', tnc_etag='e')))
        self.assertNotIn('x-tt-abtest', dict(room.handshake_headers(user_agent='ua', webcast_sdk_version='4740',
                                                                     ttnet_version='v')))

    def test_frames_match_the_apps_sizes(self):
        hb = lambda headers: room.encode_frame(seqid=1, logid=1, service=1, headers=headers, encoding='pb',
                                               payload_type='hb', payload=room.heartbeat_payload(ROOM, 1))
        self.assertEqual(len(room.heartbeat_payload(ROOM, 1)), 12)
        self.assertEqual(len(hb([('nqe_score', '8')])), 46)
        ordered = list(room.java_hashmap_order({'exp_score': '97.46', 'nqe_score': '8'}))
        self.assertEqual(ordered, ['nqe_score', 'exp_score'])
        self.assertEqual(len(hb([('nqe_score', '8'), ('exp_score', '97.46')])), 66)
        enter = 7_000_000_000_000_000_001
        payload = room.enter_room_payload(ROOM, enter, '0')
        self.assertEqual(len(payload), 40)
        self.assertEqual(len(room.encode_frame(seqid=enter, logid=enter, service=1, encoding='pb',
                                               payload_type='im_enter_room', payload=payload)), 85)
        self.assertEqual(list(room.java_hashmap_order({'queue_length': '0', 'client_handle_ms': '22'})),
                         ['queue_length', 'client_handle_ms'])
        logid = 700_000_000_000_000_001
        ack = room.encode_frame(seqid=logid, logid=logid, service=1, headers=[('queue_length', '0'),
                                ('client_handle_ms', '22')], encoding='none', payload_type='ack', payload=b'e' * 126)
        self.assertEqual(len(ack), 206)

    def test_status_messages_match_the_apps_sizes(self):
        telemetry = room.StatusTelemetry(bitrate_kbps=780, rng=__import__('random').Random(1))
        full = telemetry.values(report_mode=1, room_id=ROOM, stream_id=ROOM + 1, status=2,
                                request_time_ms=1798100000123)
        full['bit_rate'] = 97
        bare = telemetry.values(report_mode=0, room_id=ROOM, stream_id=ROOM + 1, status=2,
                                request_time_ms=1798100000123)
        self.assertEqual(len(room.status_payload(full)), 306)
        self.assertEqual(len(room.status_payload(bare)), 231)
        frame = room.encode_frame(seqid=1, logid=1798100000123, service=room.SERVICE_STATUS, headers=[
            ('livesdk_ws_up_msg_id', 'x' * 36), ('livesdk_ws_up_client_time_ms', '1798100000123')],
            encoding='pb', payload_type='', payload=room.status_payload(full))
        self.assertEqual(len(frame), 440)
        decoded = fields(room.status_payload(bare))
        self.assertEqual((decoded[3], decoded[28], decoded[34]), ([2], [0], [b'1798100000123']))
        self.assertNotIn(16, decoded)      # bare messages omit the strings

    def test_acks_of_logids_above_2_63_take_the_native_counter(self):
        self.assertEqual(room.ack_seqid(555), 555)
        first, second = room.ack_seqid(1 << 63), room.ack_seqid((1 << 64) - 1)
        self.assertEqual(second, first + 1)
        self.assertLess(first, 1 << 32)

    def test_downlink_decodes_gzip_responses(self):
        response = (room._string(2, 'cursor') + room._uint(3, 1000) + room._string(5, 'ext') + room._uint(8, 15)
                    + room._uint(9, 1))
        frame = room.encode_frame(seqid=6, logid=123, service=8888, method=8,
                                  headers=[('compress_type', 'gzip')], encoding='pb', payload_type='msg',
                                  payload=gzip.compress(response))
        downlink = room.decode_downlink(frame)
        self.assertEqual((downlink.logid, downlink.cursor, downlink.internal_ext, downlink.heartbeat_duration,
                          downlink.need_ack), (123, 'cursor', 'ext', 15, True))


class FakeSocket:
    def __init__(self, clock, incoming):
        self.clock, self.incoming, self.sent = clock, list(incoming), []
        self.ping_interval, self.pings = 23, []

    def ping(self):
        self.pings.append(self.clock.now)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send(self, data):
        self.sent.append((self.clock.now, data))

    def recv(self, timeout):
        self.clock.now += timeout
        while self.incoming and self.incoming[0][0] <= self.clock.now:
            return self.incoming.pop(0)[1]
        if self.clock.now > self.clock.end:
            self.clock.owner._stop.set()
        raise TimeoutError()

    def close_socket(self):
        pass


class Clock:
    def __init__(self, now, end):
        self.now, self.end, self.owner = now, end, None

    def __call__(self):
        return self.now


class FakeStream:
    def __init__(self):
        self.client = type('Client', (), {
            'record': {'device_id': '7100000000000000009', 'install_id': '7100000000000000010', 'aid': '1233',
                       'identifiers': {'cdid': 'c', 'openudid': 'o'}},
            'mobile_params': lambda self, **kw: common_params(), 'android_user_agent': lambda self: 'ua'})()
        self.s = type('S', (), {'cookies': __import__('requests').cookies.RequestsCookieJar()})()
        self.uplinks = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _cookie_value(self, name):
        return 'f' * 32 if name == 'sessionid' else ''

    def sendRoomUplink(self, **kwargs):
        self.uplinks.append(kwargs)


def frame_headers(data):
    return [(fields(raw)[1][0].decode(), fields(raw)[2][0].decode()) for raw in fields(data).get(5, [])]


class AnchorSocketSessionTests(unittest.TestCase):
    dictionary = None

    def test_socket_asks_for_zstd_dict_once_the_dictionary_is_cached(self):
        self.dictionary = type('Dict', (), {'version': '250330', 'decompress': lambda self, data, limit: data})()
        _, _, _, handshakes = self.run_socket([], end=5)
        query = handshakes[0][0].split('?', 1)[1]
        self.assertIn('compress=zstd_dict', query)
        self.assertIn('zstd_dict_version=250330', query)

    def run_socket(self, incoming, end, connector=None):
        self.batches = []
        clock = Clock(1_798_100_000.0, 1_798_100_000.0 + end)
        stream, signed, handshakes = FakeStream(), [], []
        ws = FakeSocket(clock, [(clock.now + at, data) for at, data in incoming])

        def connect(url, headers):
            handshakes.append((url, headers))
            if connector:
                return connector()
            return ws

        def signer(items, record):
            self.batches.append([item['id'] for item in items])
            signed.extend(items)
            return [{'id': item['id'], 'timestamp': item['timestamp'], 'x-cylons': 'C' + item['id']} for item in items]

        socket = room.AnchorSocket(ROOM, ROOM + 1, lambda: stream, signer, connector=connect, clock=clock,
                                   sleep=lambda seconds: setattr(clock, 'now', clock.now + seconds) or (
                                       clock.now > clock.end and socket._stop.set()),
                                   rng=__import__('random').Random(3))
        clock.owner = socket
        socket.host = room.SOCKET_HOST
        socket.dictionary_source = lambda stream: self.dictionary
        socket.next_status_at = clock.now + room.STATUS_INTERVAL_SECONDS
        from unittest.mock import patch
        with patch('Libs.domain_routing.tnc_state', return_value={'etag': 'E', 'abtest': '12345678'}):
            socket._run()
        return ws, stream, signed, handshakes

    def test_session_enters_heartbeats_acks_and_reports_status(self):
        response = room._string(5, 'ext') + room._uint(8, 15) + room._uint(9, 1)
        msg = room.encode_frame(seqid=6, logid=555, service=8888, method=8, headers=[('compress_type', 'none')],
                                encoding='pb', payload_type='msg', payload=response)
        ws, stream, signed, handshakes = self.run_socket([(2, msg)], end=70)
        url, headers = handshakes[0]
        self.assertTrue(url.startswith('wss://webcast-ws.tiktokv.com/webcast/im/ws_proxy/?'))
        self.assertEqual(headers[-1], ('X-Cylons', 'Chandshake'))
        self.assertEqual(dict(headers)['x-tt-abtest'], '12345678')
        self.assertTrue(dict(headers)['x-tt-ext-info'].startswith('etag=E;net_type=2;version='))
        self.assertEqual([round(b - a) for a, b in zip(ws.pings, ws.pings[1:])], [23, 23])   # Handshake-Options
        self.assertEqual(signed[0]['url'], url)
        kinds = [fields(data)[7][0].decode() for _, data in ws.sent]
        self.assertEqual(kinds[:2], ['im_enter_room', 'hb'])
        for _, data in ws.sent:
            self.assertEqual(frame_headers(data)[-1][0], 'X-Cylons')
        frames = [s for s in signed if s['id'] != 'handshake']
        self.assertTrue(all(s['url'] == 'wss://webcast-ws.tiktokv.com/webcast/im/ws_proxy/' for s in frames))
        self.assertTrue(all(isinstance(s['body'], bytes) for s in frames))
        ack = next(data for _, data in ws.sent if fields(data)[7][0] == b'ack')
        self.assertEqual((fields(ack)[1][0], fields(ack)[2][0], fields(ack)[8][0]), (555, 555, b'ext'))
        self.assertEqual([k for k, _ in frame_headers(ack)], ['queue_length', 'client_handle_ms', 'X-Cylons'])
        self.assertLess(int(dict(frame_headers(ack))['client_handle_ms']), 50)   # local handling, not signing
        hb_times = [at for at, data in ws.sent if fields(data)[7][0] == b'hb']
        self.assertEqual([round(b - a) for a, b in zip(hb_times[1:], hb_times[2:])][:2], [15, 15])
        status = [data for _, data in ws.sent if fields(data)[3][0] == room.SERVICE_STATUS]
        self.assertEqual(len(status), 2)
        modes = [fields(fields(data)[8][0])[28][0] for data in status]
        self.assertEqual(modes, [1, 0])
        self.assertEqual([k for k, _ in frame_headers(status[0])],
                         ['livesdk_ws_up_msg_id', 'livesdk_ws_up_client_time_ms', 'X-Cylons'])
        self.assertEqual(stream.uplinks, [])
        # Heartbeats and status uplinks are signed a minute ahead in one request; acks as they arrive.
        self.assertEqual(self.batches[0], ['handshake'])
        self.assertEqual(self.batches[1], ['enter', 'hb1'])
        planned = next(batch for batch in self.batches if any(i.startswith('st') for i in batch))
        self.assertGreaterEqual(sum(i.startswith('hb') for i in planned), 3)
        self.assertEqual([i for i in planned if i.startswith('st')], ['st1', 'st2'])
        self.assertLessEqual(len(self.batches), 5)
        signed_at = {item['id']: item['timestamp'] for item in signed}
        for at, data in ws.sent:
            frame_id = {b'hb': 'hb%d' % fields(data)[1][0]}.get(fields(data)[7][0])
            if frame_id:
                self.assertEqual(signed_at[frame_id], int(at))   # sent in the second it was signed for

    def test_status_falls_back_to_http_while_the_socket_is_down(self):
        def refuse():
            raise ConnectionRefusedError()
        _, stream, _, handshakes = self.run_socket([], end=65, connector=refuse)
        self.assertGreaterEqual(len(stream.uplinks), 2)
        self.assertEqual(stream.uplinks[0]['service'], room.SERVICE_STATUS)
        self.assertEqual([u['seq_id'] for u in stream.uplinks][:2], [1, 2])
        tags = [dict(h)['x-tt-request-tag'] for _, h in handshakes]
        self.assertEqual(tags[:2], ['wsr-cnt=0;wsr-nerr=0;s=-1;p=0', 'wsr-cnt=1;wsr-nerr=-102;s=-1;p=0'])


class HandshakeOrderTests(unittest.TestCase):
    def test_connect_sends_the_apps_header_order_and_reads_the_ping_interval(self):
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen(1)
        received = {}

        def serve():
            conn, _ = server.accept()
            with conn:
                data = b''
                while b'\r\n\r\n' not in data:
                    data += conn.recv(4096)
                received['request'] = data.decode()
                key = next(line.split(':', 1)[1].strip() for line in received['request'].split('\r\n')
                           if line.lower().startswith('sec-websocket-key:'))
                accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode())
                                          .digest()).decode()
                conn.sendall(f'HTTP/1.1 101 Switching Protocols\r\nHandshake-Msg: OK\r\nHandshake-Options: ping-interval=23\r\n'
                             f'Handshake-Status: 0\r\nSec-Websocket-Protocol: pbbp2\r\nUpgrade: websocket\r\n'
                             f'Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n'.encode())
                conn.sendall(b'\x82\x03abc')                 # one server message
                frame = b''
                while len(frame) < 2 + 4 + 2:
                    frame += conn.recv(64)
                mask = frame[2:6]
                received['client'] = (frame[0], bytes(b ^ mask[i % 4] for i, b in enumerate(frame[6:8])))
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        port = server.getsockname()[1]
        headers = room.handshake_headers(user_agent='ua', webcast_sdk_version='4740', ttnet_version='v', cylons='C')
        with room.connect_socket(f'ws://127.0.0.1:{port}/webcast/im/ws_proxy/?a=1', headers) as ws:
            self.assertEqual(ws.ping_interval, 23)
            self.assertEqual(ws.recv(2), b'abc')
            ws.send(b'hi')
        thread.join(3)
        server.close()
        lines = received['request'].split('\r\n')
        self.assertEqual(lines[0], 'GET /webcast/im/ws_proxy/?a=1 HTTP/1.1')
        names = [line.split(':', 1)[0] for line in lines[1:] if ':' in line]
        self.assertEqual(names, ['Host'] + [k for k, _ in headers] +
                         ['Sec-WebSocket-Key', 'Sec-WebSocket-Extensions', 'Sec-WebSocket-Protocol'])
        self.assertIn('Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits', received['request'])
        self.assertIn('Sec-WebSocket-Protocol: pbbp2', received['request'])
        self.assertEqual(received['client'], (0x82, b'hi'))


class AnchorSocketWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests import test_client_modes as base
        base.ModeTests.setUpClass.__func__(cls)

    def setUp(self):
        from tests import test_client_modes as base
        base.ModeTests.setUp(self)

    def window(self):
        from unittest.mock import patch
        from PySide6.QtCore import QCoreApplication, QEvent
        import TiktokStreamKeyGenerator as gui
        with patch.object(gui.StreamKeyGeneratorWindow, 'ensure_device_identifiers', return_value=True), \
                patch.object(gui.StreamKeyGeneratorWindow, 'get_cookie_file_status', return_value=(False, 'No cookies')):
            w = gui.StreamKeyGeneratorWindow()
        def dispose():
            w.close()
            w.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose)
        return w

    def test_android_lives_use_the_room_socket_instead_of_the_http_timer(self):
        from unittest.mock import patch
        w = self.window()
        started, stopped = [], []

        class Socket:
            def __init__(self, room_id, stream_id, *args, **kwargs):
                self.ids = (room_id, stream_id)
                self.status = kwargs['status']

            def start(self):
                started.append(self.ids)

            def stop(self, timeout=3):
                stopped.append(self.ids)

        w.current_room_id, w.current_stream_id = '123', '456'
        with patch.object(w, '_android_selected', return_value=True), patch('Libs.anchor_socket.AnchorSocket', Socket), \
                patch.object(w, 'sync_audience_safety_timer'), patch.object(w, 'sync_realtime_stats_timer'), \
                patch.object(w, 'sync_chat'):
            w.set_stream_state(is_live=True)
            w.anchor_ping_status = 2
            w.sync_anchor_heartbeat_timer()
            self.assertFalse(w.anchor_heartbeat_timer.isActive())
            self.assertEqual(started, [('123', '456')])
            w.sync_anchor_heartbeat_timer()
            self.assertEqual(started, [('123', '456')])          # one socket per room
            self.assertEqual(w.anchor_socket.status(), 2)
            w.is_paused = True
            self.assertEqual(w.anchor_socket.status(), 3)
            w.set_stream_state(is_live=False)
            self.assertEqual(stopped, [('123', '456')])
            self.assertIsNone(w.anchor_socket)

    def test_desktop_lives_keep_the_five_second_ping(self):
        from unittest.mock import patch
        w = self.window()
        w.current_room_id, w.current_stream_id = '123', '456'
        with patch.object(w, '_android_selected', return_value=False), patch('Libs.anchor_socket.AnchorSocket') as socket, \
                patch.object(w, 'sync_audience_safety_timer'), patch.object(w, 'sync_realtime_stats_timer'), \
                patch.object(w, 'sync_chat'):
            w.set_stream_state(is_live=True)
            w.anchor_ping_status = 2
            w.sync_anchor_heartbeat_timer()
            self.assertTrue(w.anchor_heartbeat_timer.isActive())
            self.assertEqual(w.anchor_heartbeat_timer.interval(), 5000)
            socket.assert_not_called()
            w.set_stream_state(is_live=False)


class RoomUplinkFallbackTests(unittest.TestCase):
    def test_form_follows_retrofit_order_and_okhttp_encoding(self):
        import TiktokStreamKeyGenerator as gui
        sent = {}

        class Fake:
            def _studio_params(self, **kwargs):
                return {'aid': '1233'}

            def getServerUrl(self):
                return 'https://webcast16-normal-useast5.tiktokv.us/'

            def _store_region_headers(self):
                return {}

            def _request_json_with_webcast_fallback(self, method, url, **kwargs):
                sent.update(method=method, url=url, **kwargs)
                return {'status_code': 0, 'data': {}}

        payload = bytes(range(250, 256)) + b'\xfb\xff'
        gui.Stream.sendRoomUplink(Fake(), seq_id=3, service=room.SERVICE_STATUS, method=1, payload=payload,
                                  msg_id='m', request_time_ms=1798100000123)
        self.assertEqual(sent['url'], 'https://webcast16-normal-useast5.tiktokv.us/webcast/room/uplink/')
        body = sent['data'].decode()
        self.assertEqual([part.split('=')[0] for part in body.split('&')],
                         ['seq_id', 'service', 'method', 'payload_encoding', 'payload', 'header_msg_id',
                          'request_time_ms', 'trace_enable'])
        encoded = dict(part.split('=', 1) for part in body.split('&'))['payload']
        self.assertNotIn('/', encoded)
        self.assertNotIn('+', encoded)
        from urllib.parse import unquote
        self.assertEqual(base64.b64decode(unquote(encoded)), payload)
        self.assertIn('pb_base64', body)


class SignerTests(unittest.TestCase):
    def test_frames_are_signed_as_batch_items(self):
        from unittest.mock import patch
        from Libs import signers, signing_backend
        calls = []

        def post(payload, *, timeout=20, path='signatures'):
            calls.append((path, payload))
            return ({'success': True, 'signatures': [
                {'id': item['id'], 'timestamp': str(item['timestamp']), 'headers': {'x-cylons': 'X' + item['id']}}
                for item in payload['items']]}, 200, 5)

        with patch.object(signers, '_post_signer_json', post), patch.object(signers, 'mobile_api_ready'), \
                patch.object(signers, '_should_use_api', return_value=True):
            result = signing_backend.websocket_signatures(
                [{'id': 'handshake', 'url': 'wss://h/p?a=1', 'timestamp': 5},
                 {'id': 'hb1', 'url': 'wss://h/p', 'timestamp': 6, 'body': b'\x08\x01'}], device_profile={})
        self.assertEqual(calls[0][0], 'signatures/batch')
        self.assertEqual(calls[0][1]['implementation'], 'mobile')
        self.assertNotIn('body_base64', calls[0][1]['items'][0])
        self.assertEqual(calls[0][1]['items'][1]['body_base64'], 'CAE=')
        self.assertEqual(result, [{'id': 'handshake', 'timestamp': 5, 'x-cylons': 'Xhandshake'},
                                  {'id': 'hb1', 'timestamp': 6, 'x-cylons': 'Xhb1'}])


class ZstdDictionaryTests(unittest.TestCase):
    def test_cdn_download_carries_ttnets_headers_for_other_hosts(self):
        from Libs.client_profiles import android_cdn_headers
        headers = android_cdn_headers(device_id='7100000000000000003', user_agent='ua')
        self.assertEqual(list(headers), ['x-bd-kmsv', 'x-tt-pba-encode', 'oec-cs-si-a', 'oec-cs-sdk-version',
                                         'oec-vc-sdk-version', 'x-vc-bdturing-sdk-version', 'x-tt-request-tag',
                                         'rpc-persist-pyxis-policy-v-tnc', 'x-tt-trace-id', 'User-Agent', 'Accept-Encoding'])
        self.assertEqual((headers['x-tt-pba-encode'], headers['x-tt-request-tag'], headers['Accept-Encoding']),
                         ('4040', 'n=0;nr=011;bg=0;s=-1;p=0', 'gzip, deflate, br'))
        self.assertTrue(headers['x-tt-trace-id'].endswith('-01'))

    def test_gecko_check_body_matches_the_apps(self):
        from Libs import zstd_dict
        record = {'aid': '1233', 'device_id': '7100000000000000009',
                  'fingerprint': {'model': 'Pixel 8', 'os_version': '16', 'region': 'us'}}
        body = json.loads(zstd_dict.check_body(record))
        self.assertEqual(list(body), ['common', 'custom', 'deployments', 'local', 'req_meta'])
        self.assertEqual(list(body['common']), ['aid', 'app_name', 'app_version', 'device_id', 'device_model',
                                                'device_platform', 'os', 'os_version', 'region', 'sdk_version'])
        self.assertEqual((body['common']['region'], body['common']['app_name'], body['common']['os']), ('US', 'TikTok', 0))
        key = zstd_dict.ACCESS_KEY
        self.assertEqual(body['deployments'], {key: {'group_name': [], 'target_channels': [{'c': zstd_dict.CHANNEL}]}})
        self.assertEqual(body['local'], {})
        self.assertEqual(body['req_meta'], {'req_type': 1, 'sync_task_id': 0})
        later = json.loads(zstd_dict.check_body(record, local_version=475584401))
        self.assertEqual(later['local'], {key: {zstd_dict.CHANNEL: {'l_v': 475584401}}})

    def test_package_is_verified_and_unpacked(self):
        import hashlib, io, zipfile, zstandard
        from Libs import zstd_dict
        samples = [json.dumps({'m': i, 'text': 'room message %d' % (i % 7)}).encode() * 3 for i in range(400)]
        model = zstandard.train_dictionary(2048, samples).as_bytes()
        conf = json.dumps({'zstd_dict_version': 250330, 'zstd_dict_md5': hashlib.md5(model).hexdigest()}).encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr(f'{zstd_dict.CHANNEL}/zstd_dict_model.zstd', model)
            archive.writestr(f'{zstd_dict.CHANNEL}/zstd_dict_model_conf.json', conf)
        raw = buffer.getvalue()
        packed = zstandard.ZstdCompressor().compress(raw)
        reply = {'status': 0, 'message': 'success', 'data': {'packages': [{
            'access_key': zstd_dict.ACCESS_KEY, 'channel': zstd_dict.CHANNEL, 'package_version': 475584401, 'is_zstd': 1,
            'content': {'package': {'obj_path': '/obj/x/y_zstd', 'domains': ['cdn.example'], 'md5': hashlib.md5(packed).hexdigest(),
                                    'decompress_md5': hashlib.md5(raw).hexdigest()}}}]}}
        package = zstd_dict.package_from_reply(reply)
        self.assertEqual(package['urls'], ['https://cdn.example/obj/x/y_zstd'])
        found, version, _ = zstd_dict.unpack(package, packed)
        self.assertEqual((found, version), (model, 250330))
        with self.assertRaises(ValueError):
            zstd_dict.unpack(package, packed + b'x')
        dictionary = zstd_dict.ZstdDictionary(version, found, 475584401)
        response = room._string(5, 'ext') + room._uint(9, 1)
        compressed = zstandard.ZstdCompressor(dict_data=zstandard.ZstdCompressionDict(found)).compress(response)
        frame = room.encode_frame(seqid=6, logid=1, service=8888, method=8, headers=[('compress_type', 'zstd_dict')],
                                  encoding='pb', payload_type='msg', payload=compressed)
        downlink = room.decode_downlink(frame, dictionary)
        self.assertEqual((downlink.internal_ext, downlink.need_ack), ('ext', True))
        self.assertIsNone(zstd_dict.package_from_reply({'status': 0, 'data': {'packages': []}}))
