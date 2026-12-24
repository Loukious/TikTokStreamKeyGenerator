"""TikTok 48.2.4's security-SDK session for hosted Android signing.

When the app starts, its SDK fetches a seed (/ms/get_seed) and a token
(/sdi/get_token) from TikTok; every later signature carries them with the
session's start time and request counter. The signing API prepares and opens
these exchanges (sdk_exchange on /signatures); this module sends them from the
user's PC and keeps the state in sdk_sessions.json next to config.json, so the
next run starts from it, as the app does with its own storage.
Between the seed and the token, the SDK's device report (/ri/report) returns
the per-device value TikTok expects in Argus field 32.

Each device's entry also keeps "device_state": the memory, storage, battery,
boot time, home network and install values the SDK reports. The API returns it
with every exchange and this module saves it, so the device keeps its values;
edit it by hand while the GUI is closed (the API rejects impossible values).
Its "reported_root_state" only shows what the report says and is ignored if edited.
"""
import base64
import json
import os
import threading
import time

_RETRY_SECONDS = 15 * 60
_FILE = 'sdk_sessions.json'
_lock = threading.Lock()
_sessions: dict[str, dict] = {}
_cache: dict | None = None


def _path():
    from Libs.app_paths import user_data_dir
    return os.path.join(user_data_dir(), _FILE)


def _load_cache():
    """Per-device SDK state kept between runs, like the app's own storage."""
    global _cache
    if _cache is None:
        try:
            with open(_path(), encoding='utf-8') as file:
                data = json.load(file)
            _cache = {k: v for k, v in data.get('devices', {}).items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            _cache = {}
    return _cache


def _save(device_id, session):
    """Persist one device's seed, token and report value (call with _lock held)."""
    cache = _load_cache()
    entry = {'seed': session['seed'], 'seed_status': session['status'], 'token': session['token'],
             'report_value': session['report'], 'saved_at': int(time.time())}
    if session.get('device_state'):
        entry['device_state'] = session['device_state']
    cache[device_id] = entry
    try:
        os.makedirs(os.path.dirname(_path()), exist_ok=True)
        temporary = _path() + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as file:
            json.dump({'schema': 1, 'devices': cache}, file, indent=1)
        os.replace(temporary, _path())
    except OSError:
        pass   # Still used for this run.


def _log(message):
    try:
        from Libs.signers import _log as log
        log(message)
    except Exception:
        pass


def _session(device_id):
    if device_id not in _sessions:
        # A new run starts from what the previous one kept, then refreshes it.
        saved = _load_cache().get(device_id, {})
        _sessions[device_id] = {'started': 0, 'attempted': 0, 'index': 0, 'seed': str(saved.get('seed') or ''),
                                'status': saved.get('seed_status'), 'token': str(saved.get('token') or ''),
                                'report': str(saved.get('report_value') or ''), 'ready': False,
                                'device_state': saved['device_state'] if isinstance(saved.get('device_state'), dict)
                                else None}
    return _sessions[device_id]


def device_state(device_id):
    """The device's saved security-SDK values (boot time, SIM, ...), or None before any exchange."""
    with _lock:
        state = _session(str(device_id))['device_state']
        return dict(state) if isinstance(state, dict) else None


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
    device_id = str(record['device_id'])
    with _lock:
        saved_state = _session(device_id)['device_state']
    if saved_state:
        request['device_state'] = saved_state
    if exchange in ('get_token', 'ri_report'):
        request['token'] = token
    if exchange == 'ri_report':
        state = context['sdk_state']
        request['session'] = {'session_start': state['session_start'], 'request_index': state['request_index']}
    base = {'implementation': 'mobile', 'timestamp': int(time.time()), 'aid': '1233',
            'device_id': str(record['device_id']), 'install_id': str(record['install_id']),
            'headers': {'user-agent': user_agent}, 'sdk_context': context}
    prepared = post_sdk_exchange({**base, 'sdk_exchange': request})
    if isinstance(prepared.get('device_state'), dict):
        # The values this exchange reports; the device keeps them from now on.
        with _lock:
            session = _session(device_id)
            session['device_state'] = prepared['device_state']
            _save(device_id, session)
    body = base64.b64decode(prepared['body_base64'])
    status, content = http_post(prepared['url'], prepared['headers'], body)
    if status != 200 or not content:
        raise RuntimeError(f'TikTok {exchange} returned HTTP {status}')
    opened = {'exchange': exchange, 'device': request['device'],
              'response_base64': base64.b64encode(content).decode('ascii')}
    return post_sdk_exchange({**base, 'sdk_exchange': opened})


def dsign_body(record):
    """The device-guard sign-up's JSON text (TikTok 48.3.3's POST /service/2/dsign/), from the API.

    Its /data inode numbers and directory times are generated per device by the API (a PC has no phone
    file system); every other value comes from the profile and the saved device state.
    """
    from Libs.signers import post_sdk_exchange
    device_id = str(record['device_id'])
    request = {'exchange': 'dsign', 'device': _device(record)}
    with _lock:
        saved_state = _session(device_id)['device_state']
    if saved_state:
        request['device_state'] = saved_state
    prepared = post_sdk_exchange({'implementation': 'mobile', 'sdk_exchange': request})
    body = prepared.get('body') if isinstance(prepared, dict) else None
    if not isinstance(body, str) or not body.startswith('{'):
        raise RuntimeError('The signing API returned no dsign body')
    return body


def _default_post(url, headers, body):
    from curl_cffi import requests
    response = requests.post(url, headers=headers, data=body, timeout=15, impersonate='chrome',
                             default_headers=False, allow_redirects=False)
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
            _save(device_id, session)
        # The app reports right after the seed, with its previous token, then refreshes the token
        # (47.9.3 capture: get_seed, /ri/report, get_token). The report earns Argus field 32.
        report = {}
        try:
            report = _exchange(record, 'ri_report', token, user_agent, post)
        except Exception as exc:
            _log(f"sdk device report unavailable: {exc}")
        if report.get('report_value'):
            with _lock:
                session = _session(device_id)
                session['report'] = report['report_value']
                _save(device_id, session)
        issued = _exchange(record, 'get_token', token, user_agent, post)
        with _lock:
            session = _session(device_id)
            if issued.get('token'):
                session['token'] = issued['token']
            session['ready'] = True
            _save(device_id, session)
        _log(f"sdk session ready seed_status={seed.get('seed_status')} token={'yes' if issued.get('token') else 'no'} "
             f"report={'yes' if report.get('report_value') else 'no'}")
    except Exception as exc:
        _log(f"sdk session unavailable: {exc}")


def reset():
    """Forget this run's sessions and reload the saved state on next use (tests)."""
    global _cache
    with _lock:
        _sessions.clear()
        _cache = None
