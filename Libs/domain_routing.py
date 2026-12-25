import secrets
import time
import os
import re
from collections import OrderedDict
from threading import Lock
from urllib.parse import quote

import requests
try:
    from curl_cffi import requests as curl_requests
except Exception:
    curl_requests = None

from .region_context import session_key
from .studio_release import fetch_live_studio_latest_version


STUDIO_CHROME_VERSION = "142.0.7444.48"
STUDIO_SEC_CH_UA = f'"Not_A Brand";v="99", "Chromium";v="{STUDIO_CHROME_VERSION.split(".", 1)[0]}"'


def _studio_electron_version(version):
    # Read from the installed releases: 1.40.2 has rc.0 and 1.42.4 has rc.16.
    release = tuple(int(part) for part in re.findall(r"\d+", str(version))[:3])
    return "39.5.1-rc.16" if release >= (1, 42, 4) else "39.5.1-rc.0"


def build_live_studio_browser_version(version):
    electron = _studio_electron_version(version)
    return (
        "5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) TikTokLIVEStudio/{version} Chrome/{STUDIO_CHROME_VERSION} "
        f"Electron/{electron} TTElectron/{electron} Safari/537.36"
    )


def _new_http_session():
    if curl_requests is not None:
        # Chrome's TLS only: its page-navigation headers do not belong in app requests.
        return curl_requests.Session(impersonate="chrome", default_headers=False)
    return requests.session()


def axios_query(params):
    """Encode a query as axios, LIVE Studio's HTTP client: "+" for a space, !'()*:$, as they are."""
    pairs = params.items() if hasattr(params, "items") else params
    return "&".join(
        f"{quote(str(key), safe='')}=" + quote(str(value), safe="!'()*:$,").replace("%20", "+")
        for key, value in pairs if value is not None)


def ttnet_trace_id(device_id, aid):
    """TTNet's x-tt-trace-id, the same on Windows and Android; empty without a device ID."""
    device = int(device_id) if str(device_id or "").isdigit() else 0
    if not device:
        return ""
    # Time (ms, low 32 bits), "10", device ID, one varying byte and app ID, then the first half again.
    trace = (f"{int(time.time() * 1000) & 0xffffffff:08x}10{device:016x}"
             f"{secrets.randbits(8):02x}{int(aid):04x}")
    return f"00-{trace}-{trace[:16]}-01"


def studio_ttnet_headers(device_id, store_region_source=""):
    """What TikTok's network library (TTNet) adds to LIVE Studio's requests."""
    headers = {"accept-encoding": "gzip, deflate", "x-ss-dp": "8311"}
    if store_region_source:
        headers["x-tt-store-region-src"] = store_region_source
    trace = ttnet_trace_id(device_id, 8311)
    if trace:
        headers["x-tt-trace-id"] = trace
    return headers


_DEFAULT_TNC_DISCOVERY_ENDPOINTS = (
    "https://tnc0-normal-alisg.tiktokv.com/get_domains/v4/",
    "https://tnc16-platform-useast1a.tiktokv.com/get_domains/v4/",
    "https://tnc16-platform-alisg.tiktokv.com/get_domains/v4/",
)
_STUDIO_EU_TNC_ENDPOINTS = (
    "https://tnc16-normal-no1a.tiktokv.eu/get_domains/v4/",
    "https://tnc16-normal-useastred.tiktokv.eu/get_domains/v4/",
)
_STUDIO_US_TNC_ENDPOINTS = (
    "https://tnc16-normal-useast8.tiktokv.us/get_domains/v4/",
    "https://tnc16-normal-useast5.tiktokv.us/get_domains/v4/",
)


def _load_tnc_endpoints():
    configured_endpoints = os.getenv("TIKTOK_TNC_ENDPOINTS", "").strip()
    if configured_endpoints:
        endpoints = [item.strip() for item in configured_endpoints.split(",") if item.strip()]
        if endpoints:
            return tuple(endpoints)

    return _DEFAULT_TNC_DISCOVERY_ENDPOINTS


TNC_DISCOVERY_ENDPOINTS = _load_tnc_endpoints()

TNC_DISCOVERY_PARAMS = {
    "aid": "8311",
    "ttwebview_version": "1130022001",
    "device_platform": "win",
    "tnc_src": "6",
}

_DISPATCH_CACHE = OrderedDict()
_DISPATCH_CACHE_LOCK = Lock()
_CACHE_TTL_SECONDS = 300
_CACHE_RETRY_SECONDS = 30

_STUDIO_WEBCAST_HOST = "webcast.tiktokv.com"
_NORMAL_WEBCAST_HOST = "webcast-normal.tiktokv.com"
_STUDIO_BOOT_WEBCAST_HOST = "webcast-boot.tiktokv.com"
_WEBCAST_SEEDS = (_NORMAL_WEBCAST_HOST, _STUDIO_WEBCAST_HOST, "webcast16-normal.tiktokv.com")

_NTP_SYNC_STATE = {
    "time_updated": False,
    "half_rtt_ms": float("inf"),
    "server_time_ms": 0.0,
    "perf_updated_ms": 0.0,
    "path": "",
    "log_id": "",
}


_CLOCK_START = time.perf_counter()


def _perf_now_ms():
    """JavaScript's performance.now(): milliseconds since the app started."""
    return (time.perf_counter() - _CLOCK_START) * 1000.0 + 1000.0


def get_tiktok_user_agent(session=None):
    if session is not None:
        candidate = session.headers.get("user-agent") or session.headers.get("User-Agent")
        if candidate and not candidate.lower().startswith("python-requests/"):
            return candidate

    override = os.getenv("TIKTOK_USER_AGENT")
    if override is not None:
        return override
    return f"Mozilla/{build_live_studio_browser_version(fetch_live_studio_latest_version())}"


def _live_studio_version_from_user_agent(session=None):
    user_agent = get_tiktok_user_agent(session)
    match = re.search(r"TikTokLIVEStudio/([0-9]+(?:\.[0-9]+){1,3})", user_agent)
    if match:
        return match.group(1)
    return fetch_live_studio_latest_version()


def build_common_headers(session=None):
    if getattr(session, '_tiktok_tnc_params', None) is not None:
        return {'accept': 'application/json', 'accept-language': 'en-US',
                'user-agent': get_tiktok_user_agent(session)}
    return {
        "accept": "application/json, text/plain, */*",
        "user-agent": get_tiktok_user_agent(session),
        "sec-ch-ua": STUDIO_SEC_CH_UA,
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    }


def attach_webcast_ntp_t0(headers):
    t0_ms = _perf_now_ms()
    headers["webcast-ntp-t0"] = f"{t0_ms:.1f}".removesuffix(".0")
    return t0_ms


def update_ntp_from_response(t0_ms, response):
    if response is None:
        return False

    try:
        t2_header = response.headers.get("webcast-ntp-t2")
        t3_header = response.headers.get("webcast-ntp-t3")
        if not t2_header or not t3_header:
            return False

        t2_ms = float(t2_header)
        t3_ms = float(t3_header)
        t4_ms = _perf_now_ms()

        half_rtt_ms = (t4_ms - t0_ms - (t3_ms - t2_ms)) / 2.0
        server_time_ms = t3_ms + half_rtt_ms
        if server_time_ms <= 0:
            return False

        if (
            not _NTP_SYNC_STATE["time_updated"]
            or (half_rtt_ms < _NTP_SYNC_STATE["half_rtt_ms"] and half_rtt_ms <= 500)
        ):
            _NTP_SYNC_STATE["time_updated"] = True
            _NTP_SYNC_STATE["half_rtt_ms"] = half_rtt_ms
            _NTP_SYNC_STATE["server_time_ms"] = server_time_ms
            _NTP_SYNC_STATE["perf_updated_ms"] = t4_ms
            _NTP_SYNC_STATE["path"] = getattr(response.request, "url", "")
            _NTP_SYNC_STATE["log_id"] = response.headers.get("x-tt-logid", "")
        return True
    except Exception:
        return False


def get_synced_unix_seconds():
    if _NTP_SYNC_STATE["time_updated"]:
        elapsed_ms = _perf_now_ms() - _NTP_SYNC_STATE["perf_updated_ms"]
        now_ms = _NTP_SYNC_STATE["server_time_ms"] + elapsed_ms
        if now_ms > 0:
            return int(now_ms / 1000.0)

    return int(time.time())


def _extract_strategy_maps(response_json):
    data = response_json.get("data") if isinstance(response_json, dict) else None
    actions = data.get("ttnet_dispatch_actions") if isinstance(data, dict) else None
    if not isinstance(actions, list):
        return []

    # Live Studio's domain response contains both load-balancing candidate rules
    # and final IDC rewrite rules. For this tool we want the deterministic final
    # host, for example webcast.tiktokv.com -> webcast16-normal-c-alisg.tiktokv.com.
    # Turning candidate rules into mappings can incorrectly select webcast19 or a
    # region host before the IDC rewrite is applied, so keep direct string maps only.
    strategy_maps = []
    for action in sorted(actions, key=lambda item: int(item.get("act_priority") or 0)):
        if not isinstance(action, dict):
            continue
        params = action.get("param")
        if not isinstance(params, dict):
            continue
        strategy_info = params.get("strategy_info")
        if not isinstance(strategy_info, dict) or not strategy_info:
            continue

        direct_map = {
            _canonicalize_tiktok_host(key): _canonicalize_tiktok_host(value)
            for key, value in strategy_info.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        if direct_map:
            strategy_maps.append(direct_map)

    return strategy_maps


def _tnc_discovery_params(session):
    if getattr(session, '_tiktok_tnc_exact', False):
        # The app's own query, then the attempt's source: 1 at startup, 3 for its polling timer; delay 0.
        first = not getattr(session, '_tiktok_tnc_sent', False)
        return {**session._tiktok_tnc_params, 'tnc_src': '1' if first else '3', 'delay': '0'}
    overrides = getattr(session, '_tiktok_tnc_params', None)
    params = dict(overrides if overrides is not None else TNC_DISCOVERY_PARAMS)
    if overrides is None:
        params["version_code"] = _live_studio_version_from_user_agent(session)
    device_id = _session_cookie_value(session, "device_id") or _session_cookie_value(session, "ttwid") or ""
    if device_id and not params.get("device_id"):
        params["device_id"] = str(device_id)
    region = _session_cookie_value(session, "store-country-code") or ""
    if region:
        params["region"] = str(region).lower()
    return params


def _fetch_strategy_maps(session, timeout):
    headers = build_common_headers(session)
    own_headers = getattr(session, '_tiktok_tnc_headers', None)
    if own_headers is not None:
        headers = own_headers()
    elif getattr(session, '_tiktok_tnc_params', None) is not None:
        # The mobile session sends only explicit cookies (see Stream.__init__).
        cookie = "; ".join(f"{name}={value}" for name in ("store-country-code", "store-idc", "tt-target-idc")
                           if (value := _session_cookie_value(session, name)))
        if cookie:
            headers["cookie"] = cookie
    for endpoint in _tnc_discovery_endpoints(session):   # None when no endpoint answers
        try:
            if getattr(session, '_tiktok_tnc_exact', False):
                from Libs.client_profiles import ios_query   # the C++ client writes the query raw
                query = ios_query(_tnc_discovery_params(session))
                session._tiktok_tnc_sent = True
                response = session.get(endpoint + '?' + query, headers=headers, timeout=timeout)
            else:
                response = session.get(
                    endpoint,
                    params=_tnc_discovery_params(session),
                    headers=headers,
                    timeout=timeout,
                )
            response.raise_for_status()
            strategy_maps = _extract_strategy_maps(response.json())
            mobile = getattr(session, '_tiktok_tnc_params', None) is not None
            if strategy_maps or mobile:   # a mobile app takes TNC's answer, with or without dispatch rules
                if mobile:
                    # TTNet keeps TNC's etag and A/B-test list (x-ss-etag, x-tt-tnc-abtest) and sends
                    # them on its websocket handshakes (x-tt-ext-info, x-tt-abtest).
                    session._tiktok_tnc_state = {'etag': response.headers.get('x-ss-etag', '') or '',
                                                 'abtest': response.headers.get('x-tt-tnc-abtest', '') or ''}
                return strategy_maps
        except Exception:
            continue

    return None


def _get_strategy_maps(session, timeout=12):
    if getattr(session, '_tiktok_tnc_params', None) is not None:
        # Mobile dispatch must not reuse the global Windows cache. An answer is kept for the cache's lifetime
        # even without dispatch rules (as iOS's TNC answers), so host lookups don't ask TNC again each time.
        cache = getattr(session, '_tiktok_dispatch_cache', {})
        if 'strategy_maps' in cache and time.time() - cache.get('fetched_at', 0) < cache.get('ttl', _CACHE_TTL_SECONDS):
            return cache['strategy_maps']
        maps = _fetch_strategy_maps(session, timeout)
        session._tiktok_dispatch_cache = {'fetched_at': time.time(), 'strategy_maps': maps or [],
                                          'ttl': _CACHE_TTL_SECONDS if maps is not None else _CACHE_RETRY_SECONDS}
        return maps or []
    def cookie_value(name):
        return _session_cookie_value(session, name) or ""

    routing_cookies = tuple(cookie_value(name) for name in ("store-idc", "tt-target-idc", "store-country-code"))
    key = (session_key("", "pc", cookie_value), routing_cookies)
    with _DISPATCH_CACHE_LOCK:
        expires_at, cached = _DISPATCH_CACHE.get(key, (0, []))
        if time.monotonic() < expires_at:
            _DISPATCH_CACHE.move_to_end(key)
            return cached
    fresh_maps = _fetch_strategy_maps(session, timeout) or []
    with _DISPATCH_CACHE_LOCK:
        expires_at, cached = _DISPATCH_CACHE.get(key, (0, []))
        now = time.monotonic()
        if not fresh_maps and now < expires_at:
            return cached
        maps = fresh_maps or cached
        ttl = _CACHE_TTL_SECONDS if fresh_maps else _CACHE_RETRY_SECONDS
        _DISPATCH_CACHE[key] = (now + ttl, maps)
        _DISPATCH_CACHE.move_to_end(key)
        while len(_DISPATCH_CACHE) > 128:
            _DISPATCH_CACHE.popitem(last=False)
    return maps


def tnc_state(session, timeout=12):
    """The Android TNC reply's etag and A/B-test list, fetching TNC first if this session has none."""
    if getattr(session, '_tiktok_tnc_state', None) is None:
        maps = _fetch_strategy_maps(session, timeout)
        if maps and getattr(session, '_tiktok_tnc_params', None) is not None:
            session._tiktok_dispatch_cache = {'fetched_at': time.time(), 'strategy_maps': maps}
    return dict(getattr(session, '_tiktok_tnc_state', None) or {'etag': '', 'abtest': ''})


def _session_cookie_value(session, name):
    if session is None:
        return None

    try:
        value = session.cookies.get(name)
        if value:
            return value
    except Exception:
        pass

    cookie_header = session.headers.get("cookie") or session.headers.get("Cookie")
    if not cookie_header:
        return None

    for chunk in cookie_header.split(";"):
        key, separator, value = chunk.strip().partition("=")
        if separator and key == name:
            return value
    return None


def _canonical_idc_segment(idc):
    value = str(idc or "").strip().lower()
    if not value:
        return ""

    aliases = {
        "alisg": "c-alisg",
    }
    return aliases.get(value, value)


def _canonicalize_tiktok_host(host):
    value = str(host or "").strip().lower()
    if not value:
        return value

    if value.startswith("webcast16-normal-alisg."):
        return "webcast16-normal-c-alisg.tiktokv.com"

    if value.startswith("api16-normal-alisg."):
        return "api16-normal-c-alisg.tiktokv.com"

    if value.startswith("webcast16-ws-alisg."):
        return "webcast16-ws-c-alisg.tiktokv.com"

    return value


def _suffix_for_idc(idc_segment, target_idc="", store_country=""):
    segment = str(idc_segment or "").lower()
    target_idc = str(target_idc or "").lower()
    store_country = str(store_country or "").lower()

    if segment == "c-alisg":
        return "tiktokv.com"

    if segment.startswith("useast"):
        return "tiktokv.us"

    if segment.startswith("no"):
        return "tiktokv.eu"

    eu_regions = {
        "at", "be", "bg", "ch", "cy", "cz", "de", "dk", "ee", "es", "fi", "fr", "gb",
        "gr", "hr", "hu", "ie", "is", "it", "li", "lt", "lu", "lv", "mt", "nl", "no",
        "pl", "pt", "ro", "se", "si", "sk",
    }

    if target_idc.startswith("eu") or store_country in eu_regions:
        return "tiktokv.eu"

    return "tiktokv.com"


def _authenticated_idc_segment(session):
    return _canonical_idc_segment(_session_cookie_value(session, "store-idc"))


def _tnc_discovery_endpoints(session):
    own = getattr(session, '_tiktok_tnc_endpoints', None)
    if own:
        return tuple(own)
    if (TNC_DISCOVERY_ENDPOINTS != _DEFAULT_TNC_DISCOVERY_ENDPOINTS
            or getattr(session, "_tiktok_tnc_params", None) is not None):
        return TNC_DISCOVERY_ENDPOINTS
    idc = _authenticated_idc_segment(session)
    target_idc = str(_session_cookie_value(session, "tt-target-idc") or "").strip().lower()
    store_country = str(_session_cookie_value(session, "store-country-code") or "").strip().lower()
    suffix = _suffix_for_idc(idc, target_idc, store_country)
    if idc in {"us-eastred", "useastred"} or suffix == "tiktokv.eu":
        return (*_STUDIO_EU_TNC_ENDPOINTS, *TNC_DISCOVERY_ENDPOINTS)
    if suffix == "tiktokv.us" or (not idc and (target_idc.startswith("useast") or store_country == "us")):
        return (*_STUDIO_US_TNC_ENDPOINTS, *TNC_DISCOVERY_ENDPOINTS)
    return TNC_DISCOVERY_ENDPOINTS


def _authenticated_webcast_host(session):
    idc_segment = _authenticated_idc_segment(session)
    if not idc_segment:
        return None

    target_idc = _session_cookie_value(session, "tt-target-idc") or ""
    store_country = _session_cookie_value(session, "store-country-code") or ""
    suffix = _suffix_for_idc(idc_segment, target_idc, store_country)
    return _canonicalize_tiktok_host(f"webcast16-normal-{idc_segment}.{suffix}")


def _region_webcast_host(session):
    store_country = str(_session_cookie_value(session, "store-country-code") or "").strip().lower()
    target_idc = str(_session_cookie_value(session, "tt-target-idc") or "").strip().lower()

    eu_regions = {
        "at", "be", "bg", "ch", "cy", "cz", "de", "dk", "ee", "es", "fi", "fr", "gb",
        "gr", "hr", "hu", "ie", "is", "it", "li", "lt", "lu", "lv", "mt", "nl", "no",
        "pl", "pt", "ro", "se", "si", "sk",
    }

    if target_idc.startswith("eu") or store_country in eu_regions:
        return "webcast16-normal-no1a.tiktokv.eu"

    if store_country == "us" or target_idc.startswith("useast"):
        return "webcast16-normal-useast5.tiktokv.us"

    return None


def _authenticated_api_host(session):
    idc_segment = _authenticated_idc_segment(session)
    if not idc_segment:
        return None

    target_idc = _session_cookie_value(session, "tt-target-idc") or ""
    store_country = _session_cookie_value(session, "store-country-code") or ""
    suffix = _suffix_for_idc(idc_segment, target_idc, store_country)
    return _canonicalize_tiktok_host(f"api16-normal-{idc_segment}.{suffix}")


def _dispatch_strategy_maps(session, timeout):
    if session is not None:
        return _get_strategy_maps(session, timeout=timeout)

    client = _new_http_session()
    try:
        return _get_strategy_maps(client, timeout=timeout)
    finally:
        client.close()


def _resolve_dispatched_host(seed_host, strategy_maps, max_hops=8):
    current_host = seed_host
    for _ in range(max_hops):
        next_host = None
        for strategy_map in strategy_maps:
            candidate = strategy_map.get(current_host)
            if candidate:
                next_host = _canonicalize_tiktok_host(candidate)
                break

        if not next_host or next_host == current_host:
            break
        current_host = next_host

    return current_host


def _studio_webcast_host_candidates(session, timeout, *, include_dispatch=False, max_hops=8):
    try:
        strategy_maps = _dispatch_strategy_maps(session, timeout)
    except Exception:
        strategy_maps = []

    dispatched = []
    for seed in _WEBCAST_SEEDS:
        host = _resolve_dispatched_host(seed, strategy_maps, max_hops)
        if host != seed and re.fullmatch(r"webcast[a-z0-9.-]*\.(?:tiktokv\.(?:com|us|eu)|tiktok\.com)", host):
            dispatched.append(host)

    regional = _region_webcast_host(session)
    if include_dispatch:
        return _dedupe_hosts([*dispatched, regional, _STUDIO_BOOT_WEBCAST_HOST, *_WEBCAST_SEEDS])
    return _dedupe_hosts([dispatched[0] if dispatched else None, regional]) or [_STUDIO_BOOT_WEBCAST_HOST]


def resolve_host(seed_host, session=None, timeout=12, max_hops=8):
    seed_host = _canonicalize_tiktok_host(seed_host)

    if seed_host in {_NORMAL_WEBCAST_HOST, _STUDIO_WEBCAST_HOST}:
        if getattr(session, "_tiktok_tnc_params", None) is None:
            return _studio_webcast_host_candidates(session, timeout, max_hops=max_hops)[0]
        authenticated_host = _authenticated_webcast_host(session)
        if authenticated_host:
            return authenticated_host

    if seed_host in {"api.tiktokv.com", "api16-normal.tiktokv.com"}:
        authenticated_host = _authenticated_api_host(session)
        if authenticated_host:
            return authenticated_host

    return _resolve_dispatched_host(seed_host, _dispatch_strategy_maps(session, timeout), max_hops)


def _dedupe_hosts(hosts):
    seen = set()
    out = []
    for host in hosts:
        host = _canonicalize_tiktok_host(host)
        if host and host not in seen:
            seen.add(host)
            out.append(host)
    return out


def build_endpoint(seed_host, path, session=None, timeout=12):
    host = resolve_host(seed_host, session=session, timeout=timeout)
    normalized_path = "/" + path.lstrip("/")
    return f"https://{host}{normalized_path}"


def resolve_webcast_base_url(session=None, timeout=12):
    if getattr(session, "_tiktok_tnc_params", None) is None:
        host = resolve_host(_STUDIO_WEBCAST_HOST, session=session, timeout=timeout)
    else:
        host = resolve_host(_NORMAL_WEBCAST_HOST, session=session, timeout=timeout)
    return f"https://{host}/"


def resolve_log_base_url(session=None, timeout=12):
    host = resolve_host("log.tiktokv.com", session=session, timeout=timeout)
    return f"https://{host}/"


def resolve_api_base_url(session=None, timeout=12):
    host = resolve_host("api.tiktokv.com", session=session, timeout=timeout)
    return f"https://{host}/"


def resolve_api_host_candidates(session=None, timeout=12):
    candidates = [
        _authenticated_api_host(session),
    ]

    seed_candidates = [
        "api.tiktokv.com",
        "api16-normal-c-alisg.tiktokv.com",
        "api16-normal-no1a.tiktokv.eu",
        "api16-normal-useast8.tiktokv.us",
        "api16-normal-useast5.tiktokv.us",
    ]

    for seed_host in seed_candidates:
        try:
            candidates.append(resolve_host(seed_host, session=session, timeout=timeout))
        except Exception:
            candidates.append(seed_host)

    return _dedupe_hosts(candidates)


def resolve_webcast_host_candidates(session=None, timeout=12, *, include_dispatch=False):
    if getattr(session, "_tiktok_tnc_params", None) is None:
        return _studio_webcast_host_candidates(session, timeout, include_dispatch=include_dispatch)

    # Prefer the account/IDC route over UI region. A user may choose priority_region=fr
    # while their logged-in session is stored in alisg; forcing no1a causes 403s.
    authenticated = _authenticated_webcast_host(session)
    regional = _region_webcast_host(session)
    if authenticated and not include_dispatch:
        return _dedupe_hosts([authenticated, regional])

    try:
        strategy_maps = _dispatch_strategy_maps(session, timeout)
    except Exception:
        strategy_maps = []
    dispatched = [_resolve_dispatched_host(seed, strategy_maps) for seed in _WEBCAST_SEEDS]

    if include_dispatch:
        return _dedupe_hosts([authenticated, regional, *dispatched, *_WEBCAST_SEEDS])
    return _dedupe_hosts([*dispatched, regional])
