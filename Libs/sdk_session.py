"""TikTok 48.2.4's security-SDK session for hosted Android signing.

When the app starts, its SDK fetches a seed (/ms/get_seed) and a token
(/sdi/get_token) from TikTok; every later signature carries them with the
session's start time and request counter. The signing API prepares and opens
these exchanges (sdk_exchange on /signatures); this module sends them from the
user's PC and keeps the state for this run of the GUI, like one run of the app.
Between the seed and the token, the SDK's device report (/ri/report) returns
the per-device value TikTok expects in Argus field 32.
"""
import base64
import threading
import time

_RETRY_SECONDS = 15 * 60
_lock = threading.Lock()
_sessions: dict[str, dict] = {}


def _log(message):
    try:
        from Libs.signers import _log as log
        log(message)
    except Exception:
        pass


def _session(device_id):
    return _sessions.setdefault(device_id, {'started': 0, 'attempted': 0, 'index': 0, 'seed': '',
                                            'status': None, 'token': '', 'report': '', 'ready': False})


def applies(record):
    from Libs.client_profiles import signing_implementation
    return bool(record and record.get('device_id') and record.get('install_id')
                and signing_implementation('mobile', record) == 'mobile')


def next_state(device_id, *, require_session=True):
    """sdk_state for the next signed request, or None before a session exists.

    Without a session the API keeps its synthetic state, so signers without
    session support still work.
    """
    with _lock:
        session = _session(str(device_id))
        if require_session and not (session['seed'] or session['token']):
            return None
        if not session['started']:
            session['started'] = int(time.time())
        session['index'] += 1
        state = {'session_start': session['started'], 'request_index': session['index']}
        if session['seed']:
            state.update(seed=session['seed'], seed_status=session['status'])
        if session['token']:
            state['token'] = session['token']
        if session['report']:
            state['report_value'] = session['report']
        return state


# Profile fields the API reads to build get_seed/get_token; nothing else leaves the PC.
_DEVICE_KEYS = ('aid', 'app_version', 'version_code', 'identifiers', 'fingerprint', 'apk_first_install_time')


def _device(record):
    device = {k: record[k] for k in _DEVICE_KEYS if k in record}
    device['device_id'], device['install_id'] = str(record['device_id']), str(record['install_id'])
    return device


def _exchange(record, exchange, token, user_agent, http_post):
    from Libs.signers import post_sdk_exchange
    context = dict(record.get('header_sdk') or {})
    context['sdk_state'] = next_state(record['device_id'], require_session=False)
    request = {'exchange': exchange, 'device': _device(record)}
    if exchange in ('get_token', 'ri_report'):
        request['token'] = token
    if exchange == 'ri_report':
        state = context['sdk_state']
        request['session'] = {'session_start': state['session_start'], 'request_index': state['request_index']}
    base = {'implementation': 'mobile', 'timestamp': int(time.time()), 'aid': '1233',
            'device_id': str(record['device_id']), 'install_id': str(record['install_id']),
            'headers': {'user-agent': user_agent}, 'sdk_context': context}
    prepared = post_sdk_exchange({**base, 'sdk_exchange': request})
    body = base64.b64decode(prepared['body_base64'])
    status, content = http_post(prepared['url'], prepared['headers'], body)
    if status != 200 or not content:
        raise RuntimeError(f'TikTok {exchange} returned HTTP {status}')
    opened = {'exchange': exchange, 'device': request['device'],
              'response_base64': base64.b64encode(content).decode('ascii')}
    return post_sdk_exchange({**base, 'sdk_exchange': opened})


def _default_post(url, headers, body):
    from curl_cffi import requests
    response = requests.post(url, headers=headers, data=body, timeout=15, impersonate='chrome',
                             allow_redirects=False)
    return response.status_code, response.content


def ensure(record, user_agent, http_post=None):
    """Run get_seed and get_token once per device (retried after 15 minutes on failure)."""
    if not applies(record):
        return
    device_id = str(record['device_id'])
    now = time.time()
    with _lock:
        session = _session(device_id)
        if session['ready'] or (session['attempted'] and now - session['attempted'] < _RETRY_SECONDS):
            return
        session['attempted'] = now
        token = session['token']
    post = http_post or _default_post
    try:
        seed = _exchange(record, 'get_seed', '', user_agent, post)
        if not seed.get('seed'):
            raise RuntimeError('get_seed returned no seed')
        with _lock:
            session = _session(device_id)
            session['seed'], session['status'] = seed['seed'], seed.get('seed_status')
        # The app reports right after the seed, with its previous token, then refreshes the token
        # (47.9.3 capture: get_seed, /ri/report, get_token). The report earns Argus field 32.
        report = {}
        try:
            report = _exchange(record, 'ri_report', token, user_agent, post)
        except Exception as exc:
            _log(f"sdk device report unavailable: {exc}")
        if report.get('report_value'):
            with _lock:
                _session(device_id)['report'] = report['report_value']
        issued = _exchange(record, 'get_token', token, user_agent, post)
        with _lock:
            session = _session(device_id)
            if issued.get('token'):
                session['token'] = issued['token']
            session['ready'] = True
        _log(f"sdk session ready seed_status={seed.get('seed_status')} token={'yes' if issued.get('token') else 'no'} "
             f"report={'yes' if report.get('report_value') else 'no'}")
    except Exception as exc:
        _log(f"sdk session unavailable: {exc}")


def reset():
    with _lock:
        _sessions.clear()
