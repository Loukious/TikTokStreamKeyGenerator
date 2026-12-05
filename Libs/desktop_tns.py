"""Signed source reports for a desktop LIVE while its local relay carries video."""
import logging
import os
import threading
import time
from urllib.parse import urlsplit


_LOG = logging.getLogger(__name__)
_OBSERVATION_LIMIT = 300
_MEDIA_MAX_AGE = 3
_SESSION_COOKIES = ('sessionid', 'sessionid_ss', 'sid_tt')


def session_cookie(stream):
    return next((value for name in _SESSION_COOKIES if (value := stream._cookie_value(name))), '')


def relay_has_video(relays):
    """Each configured relay must have forwarded a recent video packet."""
    now = time.time()
    try:
        return bool(relays) and all(process.poll() is None and
            0 <= now - os.stat(marker).st_mtime < _MEDIA_MAX_AGE for process, marker in relays)
    except OSError:
        return False


def _interval(value, default):
    if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 10:
        value = int(value)
    return value if type(value) is int and 0 < value <= 2**31 - 1 else default


def _milliseconds():
    return time.time_ns() // 1_000_000


class DesktopTnsReporter:
    def __init__(self, factory, room_id, user_id, relay_active, *, device_id, install_id,
                 priority_region, room_host, session_cookie):
        self._factory = factory
        self._room_id, self._user_id = str(room_id), str(user_id)
        self._relay_active = relay_active
        self._room_host = room_host
        self._session_cookie = session_cookie
        self._identity = dict(device_id=device_id, install_id=install_id, priority_region=priority_region)
        self._stopped = threading.Event()
        self._paused = threading.Event()

    def start(self):
        try:
            threading.Thread(target=self._run, daemon=True, name='desktop-tns').start()
        except RuntimeError:
            _LOG.warning('Could not start TikTok LIVE source reporting.')

    def stop(self):
        self._stopped.set()

    def set_paused(self, paused):
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def _active(self):
        return not self._stopped.is_set() and not self._paused.is_set() and self._relay_active()

    def _run(self):
        while not self._stopped.wait(1):
            if self._active():
                break
        else:
            return
        try:
            with self._factory() as stream:
                if stream.client.kind != 'pc' or session_cookie(stream) != self._session_cookie:
                    return
                base = urlsplit(self._room_host or stream.getServerUrl())
                host = base.hostname or ''
                if base.scheme != 'https' or not any(host == domain or host.endswith('.' + domain)
                        for domain in ('tiktok.com', 'tiktokv.com', 'tiktokv.us', 'tiktokv.eu')):
                    return
                base_url = f'https://{host}/'
                self._report(stream, base_url)
        except Exception:
            if not self._stopped.is_set():
                _LOG.warning('Could not start TikTok LIVE source reporting.')

    def _report(self, stream, base_url):
        if not self._active():
            return
        params = stream._studio_params(**self._identity)
        collect_ms, report_ms = 500, 30_000
        try:
            reply = stream._signed_get_json(base_url + 'webcast/game/basic/create_info/',
                params={**params, 'scene': '1'}, timeout=5, retry=False)
            data = reply.get('data')
            if str(reply.get('status_code')) == '0' and isinstance(data, dict):
                collect_ms = _interval(data.get('cli_tns_collect_interval_ms'), collect_ms)
                report_ms = _interval(data.get('tns_report_interval_ms'), report_ms)
        except Exception:
            _LOG.debug('Using default TikTok LIVE source-report intervals.')

        last_report = None
        details = []
        while not self._stopped.wait(1):
            if not self._active():
                last_report = None
                details.clear()
                continue
            now = time.monotonic()
            if last_report is None:
                last_report = now
            elapsed = (now - last_report) * 1000
            if elapsed >= collect_ms:
                details.append({'record_time': _milliseconds(), 'micro_sound': 100, 'user_mute': 0,
                    'has_microphones': True, 'video_input': False, 'browser_url': [], 'game_program': [],
                    'browser_info': {'single_browser_info': [], 'total_cover_ratio': 0}})
                if len(details) > _OBSERVATION_LIMIT:
                    del details[0]
            if elapsed < report_ms or not details or not self._active():
                continue
            payload = {'room_id': self._room_id, 'user_id': self._user_id, 'details': details,
                'operation_info': {'is_allow_collect': 0, 'keyboard_signal': 0, 'mouse_signal': 0,
                    'controller_signal': 0, 'has_stream_deck_app': 0, 'vad_signal': 0}}
            try:
                response = stream._signed_post_json(base_url + 'webcast/game/tns/piracy_info/',
                    params=params, payload=payload, timeout=5, retry=False)
                if str(response.get('status_code')) != '0':
                    _LOG.warning('TikTok did not accept the LIVE source report.')
            except Exception:
                if not self._stopped.is_set():
                    _LOG.warning('TikTok LIVE source report failed.')
            details = []
            last_report = time.monotonic()
