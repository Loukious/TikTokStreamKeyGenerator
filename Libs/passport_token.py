"""TikTok 48.3.3's passport token (X-Tt-Token) and ticket-guard headers on Android requests.

The app's TokenFactory adds sdk-version 2, passport-sdk-version 1 and the X-Tt-Token it holds to every
request for its cookie hosts (tiktok.com, tiktokv.com, ...). On /passport/ paths it also asks for a token
(passport-sdk-settings/-sign: x-tt-token) and presents its ticket-guard key (an ECDSA P-256 key the app
generates once per install). On guarded paths, once it holds a token, it signs
"ticket=<token>&path=<path>&timestamp=<s>" with that key (tt-ticket-guard-client-data). The ts_sign in that
data is issued only at a login inside the app, so here it stays empty, as the app sends it without one.

The token comes from the token beat (GET /passport/token/beat/v2/), which the app sends at start
(scene=boot) and every 10 minutes (scene=polling) for any logged-in account, and from any response that
carries X-Tt-Token. The token belongs to the login session; a different sessionid drops it.

Device guard (bdinstall's BDDeviceTokenInterceptor): once per install the app signs up for a device token
(POST /service/2/dsign/, Libs.sdk_session.dsign_body) and then sends it on every /passport/ request, signed
with the same key: tt-device-guard-iteration-version 1 and tt-device-guard-client-data. When TikTok answers
with one of the app's retry codes in tt-device-guard-result, the token is dropped and a new one requested
after 300 seconds, as the app does.

State per device: passport_tokens.json next to config.json, like the app's own storage. It holds the
ticket-guard private key, the token, a short hash of the session it belongs to, whether the device's
first beat happened, and the device token with the public key it was issued for.

iOS (TikTok 46.5.0, MusicallyCore; static analysis, see LIFECYCLE notes): the same token, beat and keys, with
the iOS SDKs' own values. TTAccountSessionXTTToken adds x-Tt-Token (that case), sdk-version 2 and
passport-sdk-version 5.12.1 to HTTPS requests for its needTokenDomins (.tiktok.com, .byteoversea.com, .tiktokv.com,
...). TTAccountTicketGuard adds, on /passport/, passport-sdk-settings/-sign: x-tt-token and the get-ticket headers
(tt-ticket-guard-version 3, -iteration-version 1, public key), and on its token-guard paths (default config
version 5: 17 prefixes, 144 paths) the use-ticket headers with client data. Its ticket is the x-Tt-Token the
request carries (enable_sequential_use_ticket_req and enable_token_check_skip default on) and, without a
ts_sign, the key is left out. The JSON is NSJSONSerialization's ('/' as '\\/'). TTInstall's device guard
(Device-ZTI, on by default) signs up with an encrypted POST /service/2/dsign/ and sends
tt-device-guard-client-data (dreq_sign) on /passport/ and /aweme/v1/aweme/stats/. The beat's first_beat is an
NSNumber BOOL in the query: 1 or 0.
"""
import base64
import hashlib
import json
import os
import threading
import time
import urllib.parse

BEAT_HOST = 'api-va.tiktokv.com'
BEAT_PATH = '/passport/token/beat/v2/'
BEAT_SECONDS = 600
_FILE = 'passport_tokens.json'
# The app's share_cookie_host_list: a host matches itself or any subdomain.
SHARE_COOKIE_HOSTS = ('tiktok.com', 'tiktokv.com', 'tiktokv.us', 'tiktokv.eu', 'tiktokw.eu', 'tiktokw.us',
                      'byteoversea.com', 'ttapis.com')
# The app's token_guard_config (version 11): every path under these prefixes is guarded ...
GUARD_PREFIXES = ('/passport/', '/aweme/comment/', '/aweme/v1/comment/', '/aweme/v2/comment/', '/tiktok/upvote/',
                  '/tiktok/v1/upvote/', '/tiktok/v2/upvote/', '/tiktok/bulletin/', '/aweme/v2/commit/',
                  '/aweme/v1/commit/', '/aweme/commit/', '/tiktok/v1/im/', '/tiktok/v2/im/', '/tiktok/im/',
                  '/aweme/v1/create/', '/aweme/v2/create/', '/aweme/create/', '/aweme/upload/', '/aweme/v1/upload/',
                  '/aweme/v2/upload/', '/tiktok/thought/', '/tiktok/v1/thought/', '/tiktok/v2/thought/',
                  '/v1/conversation/', '/v2/conversation/', '/tiktok/ba/', '/tiktok/v1/ba/', '/tiktok/v2/ba/')
# ... and these LIVE paths (the config's webcast entries; its other exact paths are outside LIVE).
GUARD_LIVE_PATHS = frozenset((
    '/tikcast/linkmic/apply/', '/webcast/anchor/live_fragment/post/', '/webcast/envelope/rush/',
    '/webcast/envelope/send/', '/webcast/game_revenue/guess/bet/', '/webcast/game_revenue/guess/claim_task_reward/',
    '/webcast/game_revenue/guess/create_guess/', '/webcast/gift/send/', '/webcast/goody_bag/send/',
    '/webcast/goody_bag/signup/', '/webcast/linkmic_multi_guest/reserve/', '/webcast/partnership/reward/drops_claim/',
    '/webcast/portal/send/', '/webcast/privilege/star_comment/purchase/', '/webcast/room/chat/',
    '/webcast/room/create/', '/webcast/room/enter/', '/webcast/room/like/', '/webcast/room/pin/',
    '/webcast/room/share/', '/webcast/sub/contract/create/', '/webcast/sub/gift/contract_create/',
    '/webcast/user/relation/update/', '/webcast/wallet_api/diamond_buy/', '/webcast/wallet_api/diamond_buy_external/',
    '/webcast/wallet_api/diamond_exchange/', '/webcast/wallet_api_tiktok/withdraw/get_withdraw_version/'))

# iOS 46.5.0: TikTok's needTokenDomins (TTAccountSessionXTTToken; a host matches by suffix) and the ticket
# guard's default token_guard_config (TTKTicketGuardDefaultConfig, version 5): its prefixes and LIVE paths.
IOS_TOKEN_DOMAINS = ('.tiktok.com', '.byteoversea.com', '.tiktokv.com', '.xzcs3zlph.com', '.mzfvozqybf.com',
                     '.qfyf1toi.com')
IOS_PASSPORT_SDK_VERSION = '5.12.1'
IOS_GUARD_PREFIXES = ('/passport/', '/aweme/comment/', '/aweme/v1/comment/', '/aweme/v2/comment/', '/tiktok/upvote/',
                      '/tiktok/v1/upvote/', '/tiktok/v2/upvote/', '/tiktok/bulletin/', '/aweme/v2/commit/',
                      '/aweme/v1/commit/', '/aweme/commit/', '/tiktok/v1/im/', '/tiktok/v2/im/', '/tiktok/im/',
                      '/aweme/v1/create/', '/aweme/v2/create/', '/aweme/create/')
IOS_GUARD_LIVE_PATHS = frozenset((
    '/webcast/envelope/rush/', '/webcast/envelope/send/', '/webcast/game_revenue/guess/bet/',
    '/webcast/game_revenue/guess/claim_task_reward/', '/webcast/game_revenue/guess/create_guess/',
    '/webcast/gift/send/', '/webcast/goody_bag/send/', '/webcast/goody_bag/signup/',
    '/webcast/partnership/reward/drops_claim/', '/webcast/portal/send/', '/webcast/privilege/star_comment/purchase/',
    '/webcast/room/chat/', '/webcast/room/create/', '/webcast/room/enter/', '/webcast/room/like/',
    '/webcast/room/pin/', '/webcast/room/share/', '/webcast/sub/contract/create/', '/webcast/sub/gift/contract_create/',
    '/webcast/user/relation/update/', '/webcast/wallet_api/diamond_buy/', '/webcast/wallet_api/diamond_buy_external/',
    '/webcast/wallet_api/diamond_exchange/', '/webcast/wallet_api_tiktok/withdraw/get_withdraw_version/'))
# TTInstall's device guard (Device-ZTI): its default path lists and retry_error_codes (no 1005 on iOS).
IOS_DEVICE_GUARD_PATHS = frozenset(('/aweme/v1/aweme/stats/',))
IOS_DSIGN_RETRY_CODES = frozenset((1003, 1103, 1202, 1203, 1204))

DSIGN_PATH = '/service/2/dsign/'
DSIGN_REST_SECONDS = 300
DSIGN_RETRY_CODES = frozenset((1003, 1103, 1202, 1203, 1204, 1005))   # the app's retry_error_codes
DEVICE_GUARD_EXCLUDED = frozenset(('/passport/popup/configuration/',))
_dsign_attempts = {}   # device -> monotonic time of this run's last sign-up attempt
_lock = threading.Lock()
_cache = None
beats_enabled = True   # the offline tests switch the beat off
signups_enabled = True  # ... and the device-guard sign-up
_beats = {}          # (device, session) -> monotonic time of this run's last beat


def _path():
    from Libs.app_paths import user_data_dir
    return os.path.join(user_data_dir(), _FILE)


def _devices():
    global _cache
    if _cache is None:
        try:
            with open(_path(), encoding='utf-8') as file:
                _cache = {k: v for k, v in json.load(file).get('devices', {}).items() if isinstance(v, dict)}
        except (OSError, ValueError, AttributeError):
            _cache = {}
    return _cache


def _save():
    try:
        os.makedirs(os.path.dirname(_path()), exist_ok=True)
        temporary = _path() + '.tmp'
        with open(temporary, 'w', encoding='utf-8') as file:
            json.dump({'schema': 1, 'devices': _devices()}, file, indent=1)
        os.replace(temporary, _path())
    except OSError:
        pass   # Still used for this run.


def session_hash(sessionid):
    """Which login a token belongs to, without keeping the session itself."""
    return hashlib.sha256(str(sessionid or '').encode()).hexdigest()[:16] if sessionid else ''


def _entry(device_id):
    return _devices().setdefault(str(device_id), {})


def _key(device_id):
    """The device's ticket-guard key, created on first use (call with _lock held)."""
    from Crypto.PublicKey import ECC
    entry = _entry(device_id)
    scalar = str(entry.get('ticket_guard_key') or '')
    if len(scalar) == 64:
        try:
            return ECC.construct(curve='P-256', d=int(scalar, 16))
        except ValueError:
            pass
    key = ECC.generate(curve='P-256')
    entry['ticket_guard_key'] = f'{int(key.d):064x}'
    _save()
    return key


def public_key(device_id):
    """Base64 of the 65-byte uncompressed point, as tt-ticket-guard-public-key."""
    with _lock:
        key = _key(device_id)
    return base64.b64encode(key.public_key().export_key(format='SEC1', compress=False)).decode()


def token(device_id, sessionid):
    with _lock:
        entry = _devices().get(str(device_id)) or {}
        session = session_hash(sessionid)
        return str(entry.get('token') or '') if session and entry.get('session') == session else ''


def store_token(device_id, sessionid, value):
    session = session_hash(sessionid)
    if not session:
        return
    with _lock:
        entry = _entry(device_id)
        if entry.get('token') != value or entry.get('session') != session:
            entry.update(token=str(value or ''), session=session, saved_at=int(time.time()))
            _save()


def shared_host(host):
    host = str(host or '').lower().rstrip('.')
    return any(host == item or host.endswith('.' + item) for item in SHARE_COOKIE_HOSTS)


def guarded(path):
    path = path if path.endswith('/') else path + '/'
    return path in GUARD_LIVE_PATHS or path.startswith(GUARD_PREFIXES)


def ios_token_host(url):
    """An HTTPS URL whose host TikTok iOS sends its x-Tt-Token to."""
    parts = urllib.parse.urlsplit(url)
    host = '.' + str(parts.hostname or '').lower().rstrip('.')
    return parts.scheme == 'https' and host.endswith(IOS_TOKEN_DOMAINS)


def ios_guarded(path):
    path = path if path.endswith('/') else path + '/'
    return path in IOS_GUARD_LIVE_PATHS or path.startswith(IOS_GUARD_PREFIXES)


def ns_json(data):
    """JSON as NSJSONSerialization writes it with no options: compact, '/' escaped as '\\/'.

    Its key order is NSDictionary's hash order, which static analysis does not give; the keys keep the order the
    app adds them in (the server reads the JSON).
    """
    return json.dumps(data, separators=(',', ':'), ensure_ascii=False).replace('/', '\\/')


def _sign(device_id, content):
    from Crypto.Hash import SHA256
    from Crypto.Signature import DSS
    with _lock:
        key = _key(device_id)
    return base64.b64encode(DSS.new(key, 'fips-186-3', encoding='der').sign(SHA256.new(content.encode()))).decode()


def ios_client_data(device_id, ticket, path, timestamp):
    """iOS tt-ticket-guard-client-data (BDTGTicketManager): timestamp, req_content, req_sign; no ts_sign without one."""
    data = {'timestamp': int(timestamp), 'req_content': 'ticket,path,timestamp',
            'req_sign': _sign(device_id, f'ticket={ticket}&path={path}&timestamp={int(timestamp)}')}
    return base64.b64encode(ns_json(data).encode()).decode()


def ios_device_client_data(device_id, path, timestamp):
    """iOS tt-device-guard-client-data (TTInstallDeviceZTIManager); without a device token its two keys are left out."""
    token, sign = device_token(device_id)
    data = {}
    if token:
        data['device_token'] = token
    data.update(timestamp=int(timestamp), req_content='device_token,path,timestamp')
    if sign:
        data['dtoken_sign'] = sign
    data['dreq_sign'] = _sign(device_id, f'device_token={token}&path={path}&timestamp={int(timestamp)}')
    return base64.b64encode(ns_json(data).encode()).decode()


def ios_request_headers(device_id, sessionid, url, timestamp):
    """The iOS SDKs' headers for one request: TTAccount's token headers, the ticket guard's and the device guard's.

    The app adds them through NSMutableURLRequest setValue:forHTTPHeaderField:; their order on the wire is not
    established, so they keep the order the SDKs add them in.
    """
    parts = urllib.parse.urlsplit(url)
    path = parts.path or '/'
    slashed = path if path.endswith('/') else path + '/'
    out = []
    held = token(device_id, sessionid) if ios_token_host(url) else ''
    if ios_token_host(url):   # TTAccountSessionXTTToken addXTokenToRequest:
        if held:
            out.append(('x-Tt-Token', held))
        out += [('sdk-version', '2'), ('passport-sdk-version', IOS_PASSPORT_SDK_VERSION)]
    # TTAccountTicketGuard's request filters (by path, on any host): get-ticket on /passport/, then use-ticket.
    if slashed.startswith('/passport/'):
        out += [('passport-sdk-settings', 'x-tt-token'), ('passport-sdk-sign', 'x-tt-token'),
                ('tt-ticket-guard-version', '3'), ('tt-ticket-guard-iteration-version', '1'),
                ('tt-ticket-guard-public-key', public_key(device_id))]
    if ios_guarded(path):
        use = {'tt-ticket-guard-iteration-version': '1', 'tt-ticket-guard-version': '3',
               'tt-ticket-guard-public-key': public_key(device_id),
               'tt-ticket-guard-client-data': ios_client_data(device_id, held, path, timestamp)}
        out = [(name, use.pop(name)) if name in use else (name, value) for name, value in out]
        out += list(use.items())
    if (slashed.startswith('/passport/') and slashed not in DEVICE_GUARD_EXCLUDED) or slashed in IOS_DEVICE_GUARD_PATHS:
        guard = {'tt-device-guard-iteration-version': '1', 'tt-ticket-guard-public-key': public_key(device_id)}
        out = [(name, guard.pop(name)) if name in guard else (name, value) for name, value in out]
        out += list(guard.items())
        out.append(('tt-device-guard-client-data', ios_device_client_data(device_id, path, int(time.time()))))
    return out


# Memory and disk sizes by model, for the generated values below (GiB of RAM, GB of storage).
_IOS_MEMORY_GIB = {'iPhone15,4': 6, 'iPhone14,5': 4, 'iPad14,8': 8}


def ios_device_values(device_id, model):
    """Per-device values for the device guard's hashed device properties that no profile holds: the root
    volume's snapshot name and the disk and memory sizes. GENERATED once per device and kept (the app hashes
    the real ones, so only their SHA-256 ever leaves); not taken from any phone."""
    import secrets
    with _lock:
        entry = _entry(device_id)
        values = entry.get('ios_device_values')
        if not (isinstance(values, dict) and values.get('generated') and values.get('snapshot')):
            memory = _IOS_MEMORY_GIB.get(str(model), 6) * 1024 ** 3 - secrets.randbelow(64) * 1024 ** 2
            disk = 127_900_000_000 + secrets.randbelow(24_000) * 4096
            values = {'generated': True, 'snapshot': secrets.token_hex(48).upper() + '@/dev/disk1s1',
                      'disk_size': disk, 'memory_size': memory}
            entry['ios_device_values'] = values
            _save()
        return dict(values)


def ios_install_id(device_id):
    """The install ID TikTok issued at this iOS device's latest registration ('' before one); the app adopts it."""
    with _lock:
        return str((_devices().get(str(device_id)) or {}).get('ios_install_id') or '')


def set_ios_install_id(device_id, install_id):
    with _lock:
        entry = _entry(device_id)
        if entry.get('ios_install_id') != str(install_id):
            entry['ios_install_id'] = str(install_id)
            _save()


def ios_activated(device_id, version, channel):
    """TTInstall's isDeviceActivated: the server said so for this version and channel."""
    with _lock:
        entry = _devices().get(str(device_id)) or {}
        return entry.get('ios_activated') == f'{version}|{channel}'


def set_ios_activated(device_id, version, channel, activated):
    with _lock:
        entry = _entry(device_id)
        value = f'{version}|{channel}' if activated else None
        if entry.get('ios_activated') != value:
            if value:
                entry['ios_activated'] = value
            else:
                entry.pop('ios_activated', None)
            _save()


def client_data(device_id, ticket, path, timestamp):
    """tt-ticket-guard-client-data: Base64 of ClientData in Gson's field order, signed with the device key."""
    from Crypto.Hash import SHA256
    from Crypto.Signature import DSS
    with _lock:
        key = _key(device_id)
    content = f'ticket={ticket}&path={path}&timestamp={int(timestamp)}'.encode()
    sign = DSS.new(key, 'fips-186-3', encoding='der').sign(SHA256.new(content))
    data = {'req_content': 'ticket,path,timestamp', 'req_sign': base64.b64encode(sign).decode(),
            'timestamp': int(timestamp), 'ts_sign': ''}
    return base64.b64encode(gson_json(data).encode()).decode()


def gson_json(data):
    """JSON as a default Gson writes it: compact, with its HTML-safe escapes (= < > & ')."""
    text = json.dumps(data, separators=(',', ':'), ensure_ascii=False)
    for char, escape in (('<', '\\u003c'), ('>', '\\u003e'), ('&', '\\u0026'), ('=', '\\u003d'), ("'", '\\u0027')):
        text = text.replace(char, escape)
    return text


def org_json(data):
    """JSON as Android's org.json writes it: compact, '/' escaped as '\\/'."""
    return json.dumps(data, separators=(',', ':'), ensure_ascii=False).replace('/', '\\/')


def device_token(device_id):
    """(device_token, dtoken_sign) issued for this device's current key, else ('', '')."""
    key = public_key(device_id)
    with _lock:
        entry = _devices().get(str(device_id)) or {}
        if entry.get('device_token') and entry.get('device_token_key') == key:
            return str(entry['device_token']), str(entry.get('dtoken_sign') or '')
    return '', ''


def store_device_token(device_id, token, sign):
    key = public_key(device_id)
    with _lock:
        entry = _entry(device_id)
        entry.update(device_token=str(token), dtoken_sign=str(sign), device_token_key=key)
        _save()


def dsign_due(device_id, *, force=False):
    """True when the device has no device token (or force: iOS signs up again after each registration) and no
    sign-up was tried in the last 300 seconds; marks it tried."""
    if not signups_enabled or (device_token(device_id)[0] and not force):
        return False
    with _lock:
        last = _dsign_attempts.get(str(device_id))
        now = time.monotonic()
        if last is not None and now - last < DSIGN_REST_SECONDS:
            return False
        _dsign_attempts[str(device_id)] = now
    return True


def device_client_data(device_id, path, timestamp):
    """tt-device-guard-client-data: Base64 of the org.json object the app builds, signed with the device key."""
    from Crypto.Hash import SHA256
    from Crypto.Signature import DSS
    token, sign = device_token(device_id)
    with _lock:
        key = _key(device_id)
    content = f'device_token={token}&path={path}&timestamp={int(timestamp)}'.encode()
    signature = base64.b64encode(DSS.new(key, 'fips-186-3', encoding='der').sign(SHA256.new(content))).decode()
    data = {'device_token': token, 'timestamp': int(timestamp), 'req_content': 'device_token,path,timestamp',
            'dtoken_sign': sign, 'dreq_sign': signature}
    return base64.b64encode(org_json(data).encode()).decode()


def request_headers(device_id, sessionid, url, timestamp):
    """TokenFactory's headers for one request, in the order TTNet sends them (its HashMap's order).

    Empty for hosts outside the app's cookie hosts (the request then has neither sdk-version header).
    """
    from Libs.mobile_requests import java_hashmap_order
    parts = urllib.parse.urlsplit(url)
    if not shared_host(parts.hostname):
        return []
    path = parts.path or '/'
    held = token(device_id, sessionid)
    fields = {}
    if held:
        fields['X-Tt-Token'] = held
    fields.update({'sdk-version': '2', 'passport-sdk-version': '1'})
    provider = {}
    if path.startswith('/passport/'):
        fields.update({'passport-sdk-settings': 'x-tt-token', 'passport-sdk-sign': 'x-tt-token'})
        provider = {'tt-ticket-guard-public-key': public_key(device_id), 'tt-ticket-guard-version': '3',
                    'tt-ticket-guard-iteration-version': '0'}
        fields.update(provider)
    if held and guarded(path):
        fields.update({'tt-ticket-guard-version': '3', 'tt-ticket-guard-iteration-version': '0',
                       'tt-ticket-guard-public-key': provider.get('tt-ticket-guard-public-key') or public_key(device_id),
                       'tt-ticket-guard-client-data': client_data(device_id, held, path, timestamp)})
    ordered = [(name, fields[name]) for name in java_hashmap_order(fields)]
    if path.startswith('/passport/') and (path if path.endswith('/') else path + '/') not in DEVICE_GUARD_EXCLUDED:
        # BDDeviceTokenInterceptor adds these after TokenFactory's (its public key is already there).
        ordered += [('tt-device-guard-iteration-version', '1'),
                    ('tt-device-guard-client-data', device_client_data(device_id, path, int(time.time())))]
    return ordered


def observe(device_id, sessionid, url, response_headers, *, ios=False):
    """Keep an X-Tt-Token the server sends on one of the app's cookie hosts (iOS: its token domains)."""
    if not (ios_token_host(url) if ios else shared_host(urllib.parse.urlsplit(url).hostname)):
        return
    try:
        items = list((response_headers or {}).items())
    except (AttributeError, TypeError):
        return
    value, guard = '', ''
    for name, item in items:
        if str(name).lower() == 'x-tt-token':
            value = str(item or '')
        elif str(name).lower() == 'tt-device-guard-result':
            guard = str(item or '').strip()
    if value:
        store_token(device_id, sessionid, value)
    if guard.isdigit() and int(guard) in (IOS_DSIGN_RETRY_CODES if ios else DSIGN_RETRY_CODES):
        with _lock:
            entry = _entry(device_id)
            if entry.pop('device_token', None) is not None:
                entry.pop('dtoken_sign', None)
                _save()


def beat_due(device_id, sessionid, *, ios=False):
    """The beat's query when one is due (start of a run, then every 10 minutes), else None.

    Marks the beat as sent, so concurrent requests don't send another. iOS writes first_beat, an NSNumber BOOL,
    as 1 or 0; Android as true or false.
    """
    session = session_hash(sessionid)
    if not session or not beats_enabled:
        return None
    with _lock:
        last = _beats.get((str(device_id), session))
        now = time.monotonic()
        if last is not None and now - last < BEAT_SECONDS:
            return None
        _beats[(str(device_id), session)] = now
        first = not _entry(device_id).get('first_beat_done')
    flag = ('1' if first else '0') if ios else ('true' if first else 'false')
    return {'scene': 'boot' if last is None else 'polling', 'first_beat': flag}


def beat_done(device_id, sessionid, payload):
    """After a beat: the device's first beat is over; an expired session drops its token."""
    data = (payload or {}).get('data') if isinstance(payload, dict) else None
    with _lock:
        entry = _entry(device_id)
        changed = not entry.get('first_beat_done')
        entry['first_beat_done'] = True
        if isinstance(data, dict) and str(data.get('name') or data.get('error_name') or '') == 'session_expired':
            changed = changed or bool(entry.get('token'))
            entry.pop('token', None)
            entry.pop('session', None)
        if changed:
            _save()


def reset():
    """Forget this run's beats and the loaded file (tests)."""
    global _cache
    with _lock:
        _cache = None
        _beats.clear()
        _dsign_attempts.clear()
