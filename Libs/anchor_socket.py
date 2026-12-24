"""TikTok 48.3.3's LIVE room socket for an Android anchor.

Read from the app (LiveHostNetwork.registerWsChannel, the room message client
C35250RWe/C0RZ5, LiveHostWsManager C1P30) and checked against its frames on a
real LIVE. The socket carries the room IM protocol (enter room, IM heartbeats,
acks) and the anchor's status uplinks (UpdateStatusReqMessage every 30 s, the
app's anchor heartbeat). While the socket is down the app sends the same status
messages to /webcast/room/uplink/ instead.

The handshake and every uplink frame carry X-Cylons from the signing API: the
handshake signs its URL, a frame its payload (appended as the frame's last
header). The app asks for zstd_dict compression only once its dictionary has
downloaded and gzip until then; this client asks for gzip.
"""
from dataclasses import dataclass, field
import base64
import gzip
import hashlib
import io
import random
import struct
import threading
import time
import uuid

from Libs.client_profiles import android_query
from Libs.live_chat import ChatProtocolError, MAX_PACKET_BYTES, _bytes_field, _encode_varint, fields
from Libs.mobile_requests import java_hashmap_order

SOCKET_HOST = 'webcast-ws.tiktokv.com'
SOCKET_PATH = '/webcast/im/ws_proxy/'
SERVICE_IM = 1
SERVICE_STATUS = 134217839
METHOD = 1
FRONTIER_APP_KEY = 'e1bd35ec9db7b8d846de66ed140b1ad9'   # fpid 9 (TikTok)
FRONTIER_FPID = '9'
LIVE_ID = '12'
STATUS_INTERVAL_SECONDS = 30
MIN_HEARTBEAT_SECONDS = 10

# The common webcast parameters the room socket carries (the app's 48.3.3 set: with cdid and
# openudid, without ssmix), then room_id, rid, aid, identity, live_id, sup_ws_ds_opt, sid and
# the compression request, all in one Java HashMap.
SOCKET_COMMON_KEYS = (
    'app_language', 'app_type', 'channel', 'device_type', 'language', 'resolution', 'update_version_code', 'cdid',
    'sys_region', 'uoo', 'last_install_time', 'timezone_name', 'residence', 'ac', 'effect_sdk_version',
    'current_network_quality_info', 'device_id', 'mcc_mnc', 'version_code', 'ab_version', 'device_platform',
    'region', 'aid', '_rticket', 'manifest_version_code', 'current_region', 'iid', 'host_abi', 'locale', 'openudid',
    'content_language', 'is_pad', 'ac2', 'os_api', 'webcast_locale', 'dpi', 'carrier_region', 'os', 'os_version',
    'timezone_offset', 'carrier_region_v2', 'webcast_sdk_version', 'app_name', 'version_name', 'device_brand',
    'op_region', 'webcast_language', 'build_number', 'ts')


def access_key(device_id):
    """WsChannel's access_key (X.C1QU9): md5(fpid + app key + device ID + salt), lower-case hex."""
    return hashlib.md5(f'{FRONTIER_FPID}{FRONTIER_APP_KEY}{device_id}f8a69f1719916z'.encode()).hexdigest()


def socket_params(common, *, room_id, session_id, cdid='', openudid='', compress='gzip', zstd_dict_version=None):
    """The room socket's query as (key, value) pairs in the app's order."""
    base = {key: str(common[key]) for key in SOCKET_COMMON_KEYS
            if key not in ('cdid', 'openudid') and common.get(key) not in (None, '')}
    if cdid:
        base['cdid'] = str(cdid)
    if openudid:
        base['openudid'] = str(openudid)
    values = dict(java_hashmap_order(base))
    values.update(room_id=str(room_id), rid=str(room_id), aid=base.get('aid', '1233'), identity='anchor',
                  live_id=LIVE_ID, sup_ws_ds_opt='1', sid=str(session_id or ''), compress=compress)
    if zstd_dict_version:
        values['zstd_dict_version'] = str(zstd_dict_version)
    device_id = base.get('device_id', '0')
    frontier = [('aid', base.get('aid', '1233')), ('device_id', device_id), ('access_key', access_key(device_id)),
                ('fpid', FRONTIER_FPID), ('sdk_version', '3'), ('iid', base.get('iid', '0')), ('pl', '0'),
                ('ne', '1'), ('version_code', base.get('version_code', '')), ('is_background', '0'),
                ('x_update_version', base.get('update_version_code', '')), ('x_fsdk_v', '1.1.1'),
                ('ttnet_ignore_offline', '1')]
    return list(java_hashmap_order(values).items()) + frontier


def socket_url(params, host=SOCKET_HOST):
    return f'wss://{host}{SOCKET_PATH}?{android_query(params)}'


def request_tag(reconnects, last_error):
    """TTNet's x-tt-request-tag on a websocket handshake: reconnect count and the last net error."""
    return f'wsr-cnt={int(reconnects)};wsr-nerr={int(last_error)};s=-1;p=0'


def handshake_headers(*, host, user_agent, cookie='', trace_id='', reconnects=0, last_error=0, cylons=''):
    """The handshake headers in TTNet's order (Host and Sec-WebSocket-Key are added around them).

    The logged-in app also sends x-tt-abtest, x-tt-ext-info and X-Tt-Token from its own state;
    a cookie-only session has none of them.
    """
    headers = [('x-support-ack', '1'), ('passport-sdk-version', '1'), ('sdk-version', '2'), ('x-accept-ack', '1'),
               ('x-bd-kmsv', '0'), ('x-tt-request-tag', request_tag(reconnects, last_error)),
               ('Upgrade', 'websocket'), ('Connection', 'Upgrade'), ('Origin', f'wss://{host}'),
               ('Sec-WebSocket-Version', '13'), ('rpc-persist-pyxis-policy-v-tnc', '1'), ('X-SS-DP', '1233')]
    if trace_id:
        headers.append(('x-tt-trace-id', trace_id))
    if cookie:
        headers.append(('Cookie', cookie))
    headers += [('User-Agent', user_agent), ('Accept-Encoding', 'gzip, deflate, br'), ('x-tt-pba-encode', '41C0')]
    if cylons:
        headers.append(('X-Cylons', cylons))
    return headers


# Protobuf writers in the app's encoders' style: integers and floats always written,
# strings only when non-empty.
def _uint(number, value):
    return _encode_varint(number << 3) + _encode_varint(int(value) & 0xffffffffffffffff)


def _float(number, value):
    return _encode_varint((number << 3) | 5) + struct.pack('<f', float(value))


def _string(number, value):
    data = str(value or '').encode('utf-8')
    return _bytes_field(number, data) if data else b''


def encode_frame(*, seqid, logid, service, method=METHOD, headers=(), encoding, payload_type, payload):
    """The wschannel Frame: 1 seqid, 2 logid, 3 service, 4 method, 5 headers, 6 encoding, 7 type, 8 payload."""
    out = _uint(1, seqid) + _uint(2, logid) + _uint(3, service) + _uint(4, method)
    for key, value in headers:
        out += _bytes_field(5, _bytes_field(1, str(key).encode()) + _bytes_field(2, str(value).encode()))
    return out + _bytes_field(6, encoding.encode()) + _bytes_field(7, payload_type.encode()) + _bytes_field(8, payload)


def heartbeat_payload(room_id, seq):
    return _uint(1, room_id) + _uint(2, seq)


def enter_room_payload(room_id, enter_id, cursor='0'):
    """ImEnterRoom: room, live ID 12, identity, cursor, account type 0, enter ID, filter_welcome_msg "0"."""
    return (_uint(1, room_id) + _uint(4, LIVE_ID) + _string(5, 'anchor') + _string(6, cursor) + _uint(7, 0)
            + _uint(8, enter_id) + _string(9, '0') + _uint(10, 0))


# UpdateStatusReqMessage (_UpdateStatusReqMessage_ProtoEncoder): (number, name, kind).
STATUS_FIELDS = (
    (1, 'room_id', 'u'), (2, 'stream_id', 'u'), (3, 'status', 'u'), (4, 'reason_no', 'u'), (5, 'source', 's'),
    (6, 'frame_rate', 'u'), (7, 'bit_rate', 'u'), (8, 'push_fps', 'f'), (9, 'thermal_value', 'f'),
    (10, 'thermal_level', 'u'), (11, 'pss_app_usage', 'f'), (12, 'memory_usage_rate_android', 'f'),
    (13, 'memory_usage_rate_ios', 'f'), (14, 'cpu_speed', 'f'), (15, 'cpu_rate', 'f'), (16, 'broadcast_scene', 's'),
    (17, 'resolution_height', 'u'), (18, 'resolution_width', 'u'), (19, 'is_charging', 'u'), (20, 'is_hw', 'u'),
    (21, 'drop_3_duration_ratio', 'f'), (22, 'ui_fps', 'f'), (23, 'battery_level', 'f'), (24, 'battery_value', 'f'),
    (25, 'push_param_invalid', 's'), (26, 'event_key', 's'), (27, 'camera_mode', 's'), (28, 'report_mode', 'u'),
    (29, 'transport_send_video_stall_time', 'u'), (30, 'drop_count', 'u'),
    (31, 'transport_send_video_stall_count', 'u'), (32, 'pusher_type', 's'), (33, 'reconnect_count', 'u'),
    (34, 'request_time_ms', 's'), (35, 'volume', 'f'), (36, 'camera_target_fps', 'f'), (37, 'out_cap_fps', 'f'),
    (38, 'effect_process_time', 'f'), (39, 'realtime_cpu_speed_score_host', 'f'),
    (40, 'realtime_thermal_score_host', 'f'), (41, 'realtime_stream_drop_score', 'f'),
    (42, 'realtime_effect_process_score', 'f'), (43, 'realtime_performance_host_score', 'f'),
    (44, 'realtime_performance_normalized_host_score', 'f'), (45, 'needs_store', 'u'), (46, 'extra_info', 's'),
    (47, 'go_live_session_id', 's'), (48, 'client_ts', 'u'), (49, 'is_foreground', 'u'), (50, 'live_type', 's'),
    (51, 'stream_stall100_duration_ratio', 'f'), (52, 'stream_stall200_duration_ratio', 'f'),
    (53, 'stream_stall500_duration_ratio', 'f'), (54, 'livesdk_anchor_stable_mode_button', 'u'),
    (55, 'model_stable_degrade_level', 'u'), (56, 'adaptive_strategy_status', 's'),
    (57, 'resolution_strategy_extra_status', 's'), (58, 'cpu_rate_main_thread', 'f'))


def status_payload(values):
    out = b''
    for number, name, kind in STATUS_FIELDS:
        value = values.get(name)
        if kind == 'u':
            out += _uint(number, value or 0)
        elif kind == 'f':
            out += _float(number, value or 0.0)
        else:
            out += _string(number, value)
    return out


class StatusTelemetry:
    """Plausible push statistics for the full (report_mode 1) status messages.

    The app alternates full messages with bare ones (report_mode 0: ids, status, time, zeros).
    Values follow a phone pushing the configured stream: steady device figures (memory, volume,
    battery) per run and small drifts for the rest.
    """
    def __init__(self, *, width=1080, height=1920, fps=30, bitrate_kbps=2500, rng=None):
        self.rng = rng or random.Random()
        self.width, self.height, self.fps, self.bitrate_kbps = int(width), int(height), int(fps), int(bitrate_kbps)
        self.thermal = self.rng.uniform(31.0, 34.0)
        self.battery = self.rng.uniform(0.6, 0.98)
        self.pss = float(self.rng.randrange(1_250_000_000, 1_550_000_000, 4096))
        self.memory_rate = self.rng.uniform(0.90, 0.98)
        self.volume = float(self.rng.choice((20, 24, 28, 32, 36)))
        self.effect_score = self.rng.uniform(94.0, 97.5)

    def values(self, *, report_mode, room_id, stream_id, status, request_time_ms):
        values = {'room_id': room_id, 'stream_id': stream_id, 'status': status, 'reason_no': 0,
                  'report_mode': report_mode, 'request_time_ms': str(request_time_ms)}
        if report_mode != 1:
            return values
        rng = self.rng
        self.thermal = min(41.0, max(30.0, self.thermal + rng.uniform(-0.4, 0.7)))
        self.battery = max(0.05, self.battery - rng.uniform(0.0, 0.004))
        cpu_speed = rng.uniform(0.6, 0.72)
        cpu_score = 100 - (cpu_speed - 0.5) * 60 + rng.uniform(-1.5, 1.5)
        thermal_score = max(40.0, 100 - (self.thermal - 30) * 2.4 + rng.uniform(-1, 1))
        drop_score = 100.0 if rng.random() < 0.8 else rng.uniform(45, 99)
        push_fps = float(max(1, self.fps - (5 if rng.random() < 0.6 else 0)))
        values.update({
            'bit_rate': max(1, round(self.bitrate_kbps / 8 * rng.uniform(0.9, 1.1) / 25)),
            'push_fps': push_fps, 'thermal_value': round(self.thermal, 1), 'thermal_level': 0,
            'pss_app_usage': self.pss, 'memory_usage_rate_android': round(self.memory_rate, 4),
            'cpu_speed': round(cpu_speed, 4), 'broadcast_scene': 'normal_video_live',
            'resolution_height': self.height, 'resolution_width': self.width, 'is_charging': 0, 'is_hw': 1,
            'ui_fps': 60.0, 'battery_value': round(self.battery, 2), 'push_param_invalid': 'false',
            'event_key': 'push_stream', 'camera_mode': '1', 'pusher_type': 'anchor_net_noroom_native',
            'volume': self.volume, 'camera_target_fps': float(self.fps), 'out_cap_fps': push_fps,
            'effect_process_time': float(rng.choice((3, 4, 4, 5))),
            'realtime_cpu_speed_score_host': round(cpu_score, 4), 'realtime_thermal_score_host': round(thermal_score, 4),
            'realtime_stream_drop_score': round(drop_score, 4), 'realtime_effect_process_score': round(self.effect_score, 3),
            'realtime_performance_host_score': round((cpu_score + thermal_score + drop_score + self.effect_score) / 4, 4),
        })
        return values


@dataclass
class Downlink:
    seqid: int = 0
    logid: int = 0
    service: int = 0
    payload_type: str = ''
    headers: dict = field(default_factory=dict)
    payload: bytes = b''
    cursor: str = ''
    internal_ext: str = ''
    heartbeat_duration: int = 0
    need_ack: bool = False


def decode_downlink(data):
    frame = fields(data)
    def integer(number):
        value = frame.get(number, [0])[-1]
        return value if isinstance(value, int) else 0
    def text(number, record=frame):
        value = record.get(number, [b''])[-1]
        return value.decode('utf-8', 'replace') if isinstance(value, bytes) else ''
    result = Downlink(integer(1), integer(2), integer(3), text(7))
    for raw in frame.get(5, []):
        entry = fields(raw)
        result.headers[text(1, entry)] = text(2, entry)
    payload = frame.get(8, [b''])[-1]
    result.payload = payload if isinstance(payload, bytes) else b''
    if result.payload_type in ('msg', 'im_enter_room_resp'):
        body = result.payload
        if result.headers.get('compress_type') == 'gzip' or body[:2] == b'\x1f\x8b':
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as zipped:
                    body = zipped.read(MAX_PACKET_BYTES + 1)
            except (OSError, EOFError) as exc:
                raise ChatProtocolError('Invalid compressed room payload') from exc
        elif result.headers.get('compress_type') not in (None, '', 'none'):
            return result   # zstd_dict needs the app's dictionary; not requested by this client
        response = fields(body)
        result.cursor = text(2, response)
        result.internal_ext = text(5, response)
        duration = response.get(8, [0])[-1]
        result.heartbeat_duration = duration if isinstance(duration, int) else 0
        result.need_ack = bool(response.get(9, [0])[-1])
    return result


def _net_error(exc):
    """Chromium net error numbers for x-tt-request-tag's wsr-nerr (1006 = closed abnormally)."""
    if isinstance(exc, TimeoutError):
        return -7
    if isinstance(exc, ConnectionRefusedError):
        return -102
    if isinstance(exc, ConnectionResetError):
        return -101
    name = type(exc).__name__
    if name.startswith('ConnectionClosed'):
        return 1006
    if name == 'gaierror':
        return -105
    return -2


def connect_socket(url, headers, *, timeout=10):
    """Open the socket with the app's handshake header order (Host first, the key and the
    permessage-deflate offer Chromium adds last)."""
    from websockets.datastructures import Headers
    from websockets.protocol import State
    from websockets.sync.client import ClientConnection, connect

    class AppHandshake(ClientConnection):
        def handshake(self, additional_headers=None, user_agent_header=None, timeout=None):
            with self.send_context(expected_state=State.CONNECTING):
                self.request = self.protocol.connect()
                generated = self.request.headers
                ordered = Headers()
                ordered['Host'] = generated['Host']
                for key, value in headers:
                    ordered[key] = value
                ordered['Sec-WebSocket-Key'] = generated['Sec-WebSocket-Key']
                if 'Sec-WebSocket-Extensions' in generated:
                    ordered['Sec-WebSocket-Extensions'] = generated['Sec-WebSocket-Extensions']
                self.request.headers = ordered
                self.protocol.send_request(self.request)
            if not self.response_rcvd.wait(timeout):
                raise TimeoutError('timed out while waiting for handshake response')
            if self.protocol.handshake_exc is not None:
                raise self.protocol.handshake_exc

    return connect(url, create_connection=AppHandshake, user_agent_header=None, open_timeout=timeout,
                   close_timeout=1, max_size=MAX_PACKET_BYTES, ping_interval=None)


class AnchorSocket:
    """One worker per Android LIVE: keeps the room socket up and sends the anchor's status.

    ``stream_factory`` returns a context-managed Android Stream (cookies, profile, HTTP fallback).
    ``signer(items, record)`` returns X-Cylons for [{id, url, timestamp[, body]}].
    ``status()`` gives the anchor status to report (2 living, 3 paused).
    """
    def __init__(self, room_id, stream_id, stream_factory, signer, *, status=lambda: 2, on_status=None,
                 telemetry=None, connector=connect_socket, clock=time.time, sleep=None,
                 retry_delays=(1, 2, 4, 8, 15, 30), rng=None):
        self.room_id, self.stream_id = int(room_id), int(stream_id)
        self.stream_factory, self.signer = stream_factory, signer
        self.status, self.on_status = status, on_status or (lambda text: None)
        self.rng = rng or random.SystemRandom()
        self.telemetry = telemetry or StatusTelemetry(rng=random.Random(self.rng.random()))
        self.connector, self.clock, self.retry_delays = connector, clock, retry_delays
        self._stop = threading.Event()
        self._sleep = sleep or (lambda seconds: self._stop.wait(max(0.0, seconds)))
        self._socket = None
        self._lock = threading.Lock()
        self._thread = None
        self._opened_at = None
        self.status_seq = 0
        self.report_mode = 1
        self.next_status_at = None
        self.heartbeat_seconds = MIN_HEARTBEAT_SECONDS
        self.cursor = '0'

    def start(self):
        if self._thread is None:
            self.next_status_at = self.clock() + STATUS_INTERVAL_SECONDS
            self._thread = threading.Thread(target=self._run, name='anchor-socket', daemon=True)
            self._thread.start()

    def stop(self, timeout=3):
        self._stop.set()
        with self._lock:
            ws = self._socket
        if ws is not None:
            try:
                ws.close_socket()
            except Exception:
                pass
        if timeout and self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    # Status messages: on the socket when connected, else the app's HTTP uplink fallback.
    def _status_message(self, now_ms):
        self.status_seq += 1
        mode, self.report_mode = self.report_mode, 1 - self.report_mode
        values = self.telemetry.values(report_mode=mode, room_id=self.room_id, stream_id=self.stream_id,
                                       status=self.status(), request_time_ms=now_ms)
        return self.status_seq, status_payload(values), str(uuid.uuid4())

    def _send_status_fallback(self, stream):
        now_ms = int(self.clock() * 1000)
        seq, payload, msg_id = self._status_message(now_ms)
        try:
            stream.sendRoomUplink(seq_id=seq, service=SERVICE_STATUS, method=METHOD, payload=payload,
                                  msg_id=msg_id, request_time_ms=now_ms)
        except Exception as exc:
            print(f'LIVE status uplink failed: {type(exc).__name__}')

    def _idle(self, stream, seconds):
        """Wait out a reconnect delay, still sending status messages over HTTP when they are due."""
        deadline = self.clock() + seconds
        while not self._stop.is_set():
            now = self.clock()
            if self.next_status_at is not None and now >= self.next_status_at:
                self.next_status_at = now + STATUS_INTERVAL_SECONDS
                self._send_status_fallback(stream)
                continue
            wait = min(deadline, self.next_status_at or deadline) - now
            if now >= deadline:
                return
            self._sleep(min(wait, 1.0))

    def _run(self):
        reconnects, last_error, failures = 0, 0, 0
        while not self._stop.is_set():
            self._opened_at = None
            try:
                with self.stream_factory() as stream:
                    try:
                        self.on_status('Connecting room socket…')
                        self._session(stream, reconnects, last_error)
                    except Exception as exc:
                        if self._stop.is_set():
                            break
                        last_error = _net_error(exc)
                        reason = str(exc) if isinstance(exc, ChatProtocolError) else type(exc).__name__
                        if self._opened_at is not None and self.clock() - self._opened_at >= 30:
                            failures = 0
                        delay = self.retry_delays[min(failures, len(self.retry_delays) - 1)]
                        failures += 1
                        reconnects += 1
                        self.on_status(f'Room socket reconnecting in {delay}s · {reason}')
                        self._idle(stream, delay)
            except Exception as exc:
                print(f'Room socket stopped: {type(exc).__name__}')
                if self._stop.wait(5):
                    break
            finally:
                with self._lock:
                    self._socket = None

    def _session(self, stream, reconnects, last_error):
        record = stream.client.record
        device_id, install_id = str(record.get('device_id', '')), str(record.get('install_id', ''))
        common = stream.client.mobile_params(device_id=device_id, install_id=install_id)
        ids = record.get('identifiers', {}) or {}
        params = socket_params(common, room_id=self.room_id, session_id=stream._cookie_value('sessionid') or '',
                               cdid=ids.get('cdid', ''), openudid=ids.get('openudid', ''))
        url = socket_url(params)
        frame_url = f'wss://{SOCKET_HOST}{SOCKET_PATH}'
        sign = lambda items: {item['id']: item['x-cylons'] for item in self.signer(items, record)}
        now = int(self.clock())
        cylons = sign([{'id': 'handshake', 'url': url, 'timestamp': now}])['handshake']
        from Libs.domain_routing import ttnet_trace_id
        import requests
        jar = getattr(stream.s.cookies, 'jar', stream.s.cookies)
        cookie = requests.cookies.get_cookie_header(
            jar, requests.Request('GET', url.replace('wss://', 'https://', 1)).prepare()) or ''
        headers = handshake_headers(host=SOCKET_HOST, user_agent=stream.client.android_user_agent(), cookie=cookie,
                                    trace_id=ttnet_trace_id(device_id, record.get('aid', '1233')),
                                    reconnects=reconnects, last_error=last_error, cylons=cylons)
        ws = self.connector(url, headers)
        with ws:
            with self._lock:
                self._socket = ws
            if self._stop.is_set():
                return
            self._opened_at = self.clock()
            self.on_status('Room socket connected')
            self._converse(ws, stream, sign, frame_url)

    def _send(self, ws, sign, frame_url, frames):
        """Sign frames [(id, seqid, logid, service, headers, encoding, type, payload, timestamp)] and send them."""
        signed = sign([{'id': f[0], 'url': frame_url, 'timestamp': f[8], 'body': f[7]} for f in frames])
        for frame in frames:
            self._send_signed(ws, frame, signed[frame[0]])

    @staticmethod
    def _send_signed(ws, frame, cylons):
        frame_id, seqid, logid, service, headers, encoding, payload_type, payload, _ = frame
        ws.send(encode_frame(seqid=seqid, logid=logid, service=service,
                             headers=list(headers) + [('X-Cylons', cylons)], encoding=encoding,
                             payload_type=payload_type, payload=payload))

    def _heartbeat_frame(self, seq, timestamp, exp_score):
        headers = {'nqe_score': '8'}
        if exp_score is not None:
            headers = {'exp_score': f'{exp_score:.2f}', 'nqe_score': '8'}
        return (f'hb{seq}', seq, seq, SERVICE_IM, list(java_hashmap_order(headers).items()), 'pb', 'hb',
                heartbeat_payload(self.room_id, seq), timestamp)

    def _status_frame(self, due):
        """The next status uplink, prepared for its send time (its payload carries that time)."""
        now_ms = int(due * 1000)
        state = (self.status_seq, self.report_mode, self.next_status_at)
        status = self.status()
        seq, payload, msg_id = self._status_message(now_ms)
        frame = (f'st{seq}', seq, now_ms, SERVICE_STATUS,
                 [('livesdk_ws_up_msg_id', msg_id), ('livesdk_ws_up_client_time_ms', str(now_ms))],
                 'pb', '', payload, int(due))
        return {'due': due, 'kind': 'status', 'frame': frame, 'rollback': state, 'status': status}

    def _converse(self, ws, stream, sign, frame_url):
        """Enter the room, then send frames signed ahead in batches at their planned times.

        IM heartbeats and status uplinks have payloads known in advance, so the next minute of
        them is signed in one signer request; acks carry the server's data and are signed as
        they arrive.
        """
        enter_id = self.rng.randrange(1, 1 << 63)
        started = self.clock()
        self._send(ws, sign, frame_url, [
            ('enter', enter_id, enter_id, SERVICE_IM, (), 'pb', 'im_enter_room',
             enter_room_payload(self.room_id, enter_id, self.cursor), int(started)),
            self._heartbeat_frame(1, int(started), None)])
        hb = {'next_seq': 2, 'last_due': started, 'interval': self.heartbeat_seconds, 'exp': None}
        planned, pending_acks = [], []
        plan_after = started + 3          # the room's first response sets the heartbeat interval
        try:
            while not self._stop.is_set():
                now = self.clock()
                if hb['interval'] != self.heartbeat_seconds:
                    self._replan_heartbeats(planned, hb)
                status = self.status()
                if any(entry['kind'] == 'status' and entry['status'] != status for entry in planned):
                    self._drop_statuses(planned)
                new = []
                if now >= plan_after and not any(entry['kind'] == 'hb' and entry['due'] > now + 15
                                                 for entry in planned):
                    new = self._plan(now, hb)
                acks = []
                if pending_acks:
                    handled = self.clock()
                    for logid, ext, at in pending_acks:
                        acks.append((f'ack{logid}', logid, logid, SERVICE_IM, list(java_hashmap_order({
                            'queue_length': '0', 'client_handle_ms': str(max(1, int((handled - at) * 1000)))
                        }).items()), 'none', 'ack', ext.encode('utf-8'), int(handled)))
                    pending_acks = []
                if new or acks:
                    signed = sign([{'id': f[0], 'url': frame_url, 'timestamp': f[8], 'body': f[7]}
                                   for f in [entry['frame'] for entry in new] + acks])
                    for frame in acks:
                        self._send_signed(ws, frame, signed[frame[0]])
                    for entry in new:
                        entry['cylons'] = signed[entry['frame'][0]]
                    planned = sorted(planned + new, key=lambda entry: entry['due'])
                now = self.clock()
                while planned and planned[0]['due'] <= now:
                    entry = planned.pop(0)
                    self._send_signed(ws, entry['frame'], entry['cylons'])
                upcoming = planned[0]['due'] if planned else now + 1.0
                wait = max(0.05, min(upcoming - now, 1.0, (plan_after - now) if now < plan_after else 1.0))
                try:
                    packet = ws.recv(timeout=wait)
                except TimeoutError:
                    continue
                if not isinstance(packet, bytes):
                    continue
                downlink = decode_downlink(packet)
                if downlink.payload_type == 'close':
                    raise ChatProtocolError('Room socket closed by the server')
                if downlink.heartbeat_duration:
                    seconds = downlink.heartbeat_duration
                    seconds = seconds / 1000 if seconds >= 1000 else seconds
                    self.heartbeat_seconds = max(MIN_HEARTBEAT_SECONDS, min(120, seconds))
                    plan_after = min(plan_after, self.clock())
                if downlink.cursor:
                    self.cursor = downlink.cursor
                if downlink.need_ack and downlink.internal_ext and downlink.payload_type in ('msg', 'im_enter_room_resp'):
                    pending_acks.append((downlink.logid, downlink.internal_ext, self.clock()))
        finally:
            # Unsent status messages go out again (over HTTP if the socket stays down).
            self._drop_statuses(planned)

    PLAN_SECONDS = 60

    def _plan(self, now, hb):
        new = []
        horizon = now + self.PLAN_SECONDS
        while hb['last_due'] + hb['interval'] <= horizon:
            due = max(now, hb['last_due'] + hb['interval'])
            if hb['next_seq'] >= 3:
                hb['exp'] = (hb['exp'] or self.rng.uniform(96.8, 97.9)) + self.rng.uniform(-0.05, 0.02)
            new.append({'due': due, 'kind': 'hb', 'seq': hb['next_seq'],
                        'frame': self._heartbeat_frame(hb['next_seq'], int(due), hb['exp'])})
            hb['next_seq'] += 1
            hb['last_due'] = due
        while self.next_status_at is not None and self.next_status_at <= horizon:
            due = max(now, self.next_status_at)
            entry = self._status_frame(due)
            self.next_status_at = due + STATUS_INTERVAL_SECONDS
            new.append(entry)
        return new

    def _replan_heartbeats(self, planned, hb):
        """The server changed the interval: re-plan heartbeats that were not sent yet."""
        unsent = [entry for entry in planned if entry['kind'] == 'hb']
        if unsent:
            hb['next_seq'] = unsent[0]['seq']
            hb['last_due'] = unsent[0]['due'] - hb['interval']
        planned[:] = [entry for entry in planned if entry['kind'] != 'hb']
        hb['interval'] = self.heartbeat_seconds

    def _drop_statuses(self, planned):
        unsent = [entry for entry in planned if entry['kind'] == 'status']
        if unsent:
            self.status_seq, self.report_mode, self.next_status_at = unsent[0]['rollback']
        planned[:] = [entry for entry in planned if entry['kind'] != 'status']
