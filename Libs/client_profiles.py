"""Saved PC/mobile identities and signing contexts for the GUI."""
import copy
import re
from Libs import client_versions
from Libs.region_context import country_code


# iOS follows TikTok iOS 46.5.0 from static analysis only; it has not been tested on a LIVE yet.
MOBILE_PLATFORMS = (('Android', 'android'), ('iPhone (untested)', 'iphone'), ('iPad (untested)', 'ipad'))
IOS_APP_VERSION = '46.5.0'
# CFBundleVersion of each pinned iOS release (the User-Agent's rv:).
IOS_BUNDLE_VERSIONS = {'46.5.0': '465010'}
IOS_SDK_VERSION = 'v05.02.09-ov-iOS'
ANDROID_FRAME_SDK = {
    'sdk_version': 'v05.03.05-ov-android', 'rk_k': 0,
    'metadata_field6': 270088, 'metadata_field7': 3,
    'captured_rule_1008': True,
}
# Defaults that earlier GUI versions saved in profiles; never a user's choice.
ANDROID_471_FRAME_SDK = {**ANDROID_FRAME_SDK, 'sdk_version': 'v05.03.01-ov-android'}
ANDROID_FIXTURE_FRAME_SDK = {**ANDROID_471_FRAME_SDK, 'metadata_field7': 4, 'captured_rule_1008': False}

# What TikTok 48.2.4's network stack (TTNet) sends with a foreground app request, read from the
# app's own request header lists. Its PNS region headers (rpc-persist-pns-region-*) carry the
# phone's location and the token/ticket-guard headers come from a logged-in app, so neither is sent.
ANDROID_REQUEST_TAG = 'n=0;nr=011;bg=0;rs=112;s=-1;p=0'
# Android's Uri.encode: everything but letters, digits and these is percent-encoded (a space as %20).
_ANDROID_QUERY_SAFE = "-_.!~*'()"


def android_query(params):
    """Encode a query as TikTok's Android client does: "*" stays, "/" and "," and a space are escaped."""
    from urllib.parse import quote
    pairs = params.items() if hasattr(params, 'items') else params
    return '&'.join(quote(str(key), safe=_ANDROID_QUERY_SAFE) + '=' + quote(str(value), safe=_ANDROID_QUERY_SAFE)
                    for key, value in pairs if value is not None)


# x-tt-pba-encode: the app's PNS privacy flags as 4 hex digits: logged in (bits 15-14), guest mode (13-12),
# no consent (11-10), time in the background (9-7, 0 in the foreground), personalized-ads state (6-5).
# TikTok 48.3.3 in the foreground, logged in, sends 4040 on API, Gecko, CDN and socket requests.
ANDROID_PBA_ENCODE = '4040'


def android_cdn_headers(*, device_id, user_agent, aid='1233'):
    """What TTNet sends with a GET to a host outside the app's cookie hosts (a CDN), in its order: no
    Cookie, no TokenFactory headers and no X-SS-REQ-TICKET; the request tag without rs=, which TTNet's
    native side ends with s=-1;p=0."""
    from Libs.domain_routing import ttnet_trace_id
    release = client_versions.android_release()
    headers = {
        'x-bd-kmsv': '0',
        'x-tt-pba-encode': ANDROID_PBA_ENCODE,
        'oec-cs-si-a': '2',
        'oec-cs-sdk-version': release.get('oec_cs_sdk_version') or client_versions.BUILTIN_ANDROID['oec_cs_sdk_version'],
        'oec-vc-sdk-version': release.get('oec_vc_sdk_version') or client_versions.BUILTIN_ANDROID['oec_vc_sdk_version'],
        'x-vc-bdturing-sdk-version': (release.get('bdturing_sdk_version')
                                      or client_versions.BUILTIN_ANDROID['bdturing_sdk_version']),
        'x-tt-request-tag': 'n=0;nr=011;bg=0;s=-1;p=0',
        'rpc-persist-pyxis-policy-v-tnc': '1',
    }
    trace = ttnet_trace_id(device_id, aid)
    if trace:
        headers['x-tt-trace-id'] = trace
    headers['User-Agent'] = user_agent
    headers['Accept-Encoding'] = 'gzip, deflate, br'
    return headers


def android_request_headers(*, aid, device_id, user_agent, cookie='', content_type=None, extra=None,
                            store_region='', store_region_src='', ticket_ms=None, stub=None, signatures=None,
                            passport=None, content_encoding=None, lead=None):
    """An Android app request's headers in the order TTNet sends them.

    Signatures go last as X-Argus, X-Gorgon, X-Khronos, X-Ladon; the body's X-SS-STUB follows Content-Type.
    passport: TokenFactory's ordered headers (Libs.passport_token.request_headers); by default only its
    sdk-version and passport-sdk-version. content_encoding: TTNet's x-bd-content-encoding for a body it
    compressed (after X-SS-STUB). lead: names that come first, in that order, for a request whose own
    headers TTNet places ahead of its common ones (the dsign sign-up).
    """
    import time
    from Libs.domain_routing import ttnet_trace_id
    release = client_versions.android_release()
    headers = {}
    if cookie:
        headers['Cookie'] = cookie
    headers.update({
        'x-bd-kmsv': '0',
        'X-SS-REQ-TICKET': str(ticket_ms or int(time.time() * 1000)),
        'x-tt-pba-encode': ANDROID_PBA_ENCODE,
    })
    headers.update(dict(passport) if passport is not None else {'sdk-version': '2', 'passport-sdk-version': '1'})
    headers.update({
        'oec-cs-si-a': '2',
        'oec-cs-sdk-version': release.get('oec_cs_sdk_version') or client_versions.BUILTIN_ANDROID['oec_cs_sdk_version'],
        'oec-vc-sdk-version': release.get('oec_vc_sdk_version') or client_versions.BUILTIN_ANDROID['oec_vc_sdk_version'],
        'x-vc-bdturing-sdk-version': (release.get('bdturing_sdk_version')
                                      or client_versions.BUILTIN_ANDROID['bdturing_sdk_version']),
        'x-tt-request-tag': ANDROID_REQUEST_TAG,
    })
    headers.update(extra or {})
    if content_type:
        headers['Content-Type'] = content_type
        if stub:
            headers['X-SS-STUB'] = str(stub).upper()   # the app writes the body's MD5 in capitals
        if content_encoding:
            headers['x-bd-content-encoding'] = content_encoding
    if store_region:
        headers['x-tt-store-region'] = store_region
        if store_region_src:
            headers['x-tt-store-region-src'] = store_region_src
    headers['rpc-persist-pyxis-policy-v-tnc'] = '1'
    headers['X-SS-DP'] = str(aid)
    trace = ttnet_trace_id(device_id, aid)
    if trace:
        headers['x-tt-trace-id'] = trace
    headers['User-Agent'] = user_agent
    headers['Accept-Encoding'] = 'gzip, deflate, br'
    signatures = {str(k).lower(): v for k, v in (signatures or {}).items()}
    for name, wire in (('x-argus', 'X-Argus'), ('x-gorgon', 'X-Gorgon'), ('x-khronos', 'X-Khronos'), ('x-ladon', 'X-Ladon')):
        if signatures.get(name):
            headers[wire] = signatures[name]
    if lead:
        first = {name: headers[name] for name in lead if name in headers}
        headers = {**first, **{name: value for name, value in headers.items() if name not in first}}
    return headers


# The dsign sign-up as TikTok 48.3.3 sends it (captured): its own headers ahead of TTNet's common ones.
DSIGN_HEADER_LEAD = ('Cookie', 'x-tt-request-tag', 'tt-ticket-guard-public-key', 'x-bd-kmsv', 'X-SS-REQ-TICKET',
                     'tt-device-guard-iteration-version', 'x-tt-pba-encode', 'sdk-version', 'X-Tt-Token',
                     'passport-sdk-version', 'oec-cs-si-a', 'oec-cs-sdk-version', 'oec-vc-sdk-version',
                     'x-vc-bdturing-sdk-version', 'Content-Type', 'X-SS-STUB', 'x-bd-content-encoding')


# The common parameters TikTok 48.3.3 appends to an Android webcast request, in its order, after the
# request's own ones (read from the app's own URLs). The app sends no cdid, openudid, android_id,
# clientudid, ttnet_version or cronet_version on these requests.
# Added by the LIVE module's own network stack (ResponseInterceptorV2) to its webcast requests only; the
# account SDK's /passport/ requests and Gecko's go out without them.
ANDROID_WEBCAST_ONLY_PARAMS = ('webcast_sdk_version', 'webcast_language', 'webcast_locale', 'effect_sdk_version',
                               'current_network_quality_info')
ANDROID_COMMON_ORDER = (
    'device_platform', 'os', 'ssmix', '_rticket', 'channel', 'aid', 'app_name', 'version_code', 'version_name',
    'manifest_version_code', 'update_version_code', 'ab_version', 'resolution', 'dpi', 'device_type', 'device_brand',
    'language', 'os_api', 'os_version', 'ac', 'is_pad', 'current_region', 'app_type', 'sys_region', 'last_install_time',
    'mcc_mnc', 'timezone_name', 'carrier_region_v2', 'residence', 'app_language', 'carrier_region', 'timezone_offset',
    'host_abi', 'locale', 'content_language', 'ac2', 'uoo', 'op_region', 'build_number', 'region', 'ts', 'iid',
    'device_id', 'webcast_sdk_version', 'webcast_language', 'webcast_locale', 'effect_sdk_version',
    'current_network_quality_info')
_NETWORK_QUALITY = {}


def _network_quality(device_id):
    """current_network_quality_info: TTNet's network estimate, good home Wi-Fi, steady within a run."""
    import json
    import random
    rng = _NETWORK_QUALITY.setdefault(str(device_id), random.Random())
    rtt = rng.randint(18, 45)
    return json.dumps({'tcp_rtt': rtt, 'quic_rtt': rtt, 'http_rtt': rtt + rng.randint(0, 3),
                       'downstream_throughput_kbps': rng.randint(9000, 24000), 'quic_send_loss_rate': -1,
                       'quic_receive_loss_rate': -1, 'net_effective_connection_type': 8,
                       'video_download_speed': rng.randint(2500, 7500)}, separators=(',', ':'))


def _timezone_offset(name, fallback):
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return str(int(datetime.now(ZoneInfo(str(name))).utcoffset().total_seconds()))
    except Exception:
        return str(fallback or 0)


def android_common_params(record, *, device_id, install_id):
    """TikTok 48.3.3's common webcast parameters for an Android profile (values a profile can source)."""
    import time
    fp = record.get('fingerprint', {})
    region = country_code(fp.get('region')).upper() if country_code(fp.get('region')) else ''
    versions = mobile_version_params(record)
    release = client_versions.android_release()
    sim = ''
    if device_id:
        try:
            from Libs import sdk_session
            sim = str((sdk_session.device_state(device_id) or {}).get('sim_operator') or '')
        except Exception:
            sim = ''
    install_ms = record.get('apk_first_install_time')
    from Libs.mobile_device_gen import ttnet_resolution
    now = time.time()
    values = {
        'device_platform': 'android', 'os': 'android', 'ssmix': 'a', '_rticket': str(int(now * 1000)),
        'channel': 'googleplay', 'aid': str(record.get('aid') or '1233'), 'app_name': 'musical_ly',
        **versions, 'ab_version': versions['version_name'],
        'resolution': ttnet_resolution(fp.get('resolution')), 'dpi': fp.get('dpi'), 'device_type': fp.get('model'),
        'device_brand': fp.get('brand'), 'language': fp.get('language') or 'en', 'os_api': fp.get('os_api'),
        'os_version': fp.get('os_version'), 'ac': 'wifi', 'is_pad': '0', 'current_region': region, 'app_type': 'normal',
        'sys_region': region, 'last_install_time': str(int(install_ms) // 1000) if install_ms else None,
        'mcc_mnc': sim or None, 'timezone_name': fp.get('timezone_name'),
        'carrier_region_v2': sim[:3] or None, 'residence': region, 'app_language': 'en',
        'carrier_region': region if sim else None,
        'timezone_offset': _timezone_offset(fp.get('timezone_name'), fp.get('tz_offset')),
        'host_abi': fp.get('cpu_abi') or 'arm64-v8a', 'locale': 'en', 'content_language': 'en,', 'ac2': 'wifi5g',
        'uoo': '0', 'op_region': region, 'build_number': versions['version_name'], 'region': region,
        'ts': str(int(now)), 'iid': str(install_id), 'device_id': str(device_id), 'webcast_language': 'en',
        'webcast_locale': f'en_{region}' if region else 'en', 'effect_sdk_version': release.get('effect_sdk_version'),
        'current_network_quality_info': _network_quality(device_id),
    }
    return {key: str(value) for key, value in values.items() if value not in (None, '')}


def android_param_order(params):
    """The request's own parameters first, then the common ones in the app's order."""
    pairs = params.items() if hasattr(params, 'items') else params
    own = [(key, value) for key, value in pairs if key not in ANDROID_COMMON_ORDER]
    common = dict(params)
    return own + [(key, common[key]) for key in ANDROID_COMMON_ORDER if key in common]


# The Webcast SDK uses a version series independent of the TikTok app.
_IOS_WEBCAST_SDK_VERSIONS = {'46.5.0': '4560'}


def _mobile_webcast_sdk_version(record, platform):
    request_params = record.get('request_params')
    override = request_params.get('webcast_sdk_version') if isinstance(request_params, dict) else None
    if isinstance(override, (str, int, float)):
        value = str(override).strip()
        if value:
            return value
    if platform == 'android':
        return client_versions.webcast_sdk_version(str(record['app_version']))
    return _IOS_WEBCAST_SDK_VERSIONS.get(str(record.get('app_version', IOS_APP_VERSION)), '')


def signing_implementation(kind, record=None):
    if kind == 'mobile' and mobile_platform(record or {}) != 'android':
        return 'ios'
    if kind not in ('pc', 'mobile', 'ios'):
        raise ValueError('implementation must be pc, mobile or ios')
    return kind


def mobile_platform(record):
    platform = record.get('mobile_platform', 'android')
    if platform not in ('android', 'iphone', 'ipad'):
        raise ValueError('Mobile platform must be android, iphone or ipad')
    return platform


def ios_user_agent(record):
    """TTNetworkManagerChromium's defaultUserAgentString: "TikTok <version> rv:<CFBundleVersion> (<UIDevice model>;
    iOS <version>; <locale identifier>) Cronet"."""
    version = str(record.get('app_version', IOS_APP_VERSION))
    build = IOS_BUNDLE_VERSIONS.get(version)
    fp = record.get('fingerprint') if isinstance(record.get('fingerprint'), dict) else {}
    locale = f"{fp.get('language') or 'en'}_{fp.get('region') or 'US'}"
    device = 'iPad' if mobile_platform(record) == 'ipad' else 'iPhone'
    shown = f'{version} rv:{build}' if build and build != version else version
    return f"TikTok {shown} ({device}; iOS {fp.get('os_version') or '18.0'}; {locale}) Cronet"


# TikTok iOS 46.5.0's LIVE SDK (IESLiveMTKit Config.plist IESLiveSDKVersion; effect SDK constant).
IOS_EFFECT_SDK_VERSION = '22.0.0'
# NSURL's URLQueryAllowedCharacterSet: the app appends values raw, and only characters a URL cannot hold get escaped.
_IOS_QUERY_SAFE = "-._~!$'()*+,;:@/?"


def _ios_screen_width(resolution):
    try:
        return str(min(int(part) for part in str(resolution).split('*')))
    except ValueError:
        return ''


# Parameters callers carry from the desktop or Android clients that TikTok iOS's builders never add.
IOS_FOREIGN_PARAMS = frozenset((
    'version_name', 'manifest_version_code', 'update_version_code', 'ttnet_version', 'cronet_version', 'android_id',
    'clientudid', 'device_brand', 'resolution', 'dpi', 'live_mode', 'install_id', 'live_studio', 'multi_stream_scene',
    'multi_stream_source', 'priority_region', 'timezone_name', 'vid', 'device_token', 'webcast_sdk_version', 'os',
    'ssmix', '_rticket', 'ts', 'host_abi', 'region', 'js_sdk_version', 'timezone_offset', 'ab_version',
    'webcast_locale', 'webcast_language', 'current_network_quality_info', 'effect_sdk_version', 'pass-route',
    'pass-region'))


def ios_common_params(record, *, device_id, install_id, region='', webcast=False):
    """TikTok iOS 46.5.0's common parameters (AWENetworkCommonParamUtilites: the static part, then the dynamic
    part), and on LIVE requests the LIVE SDK's own set on top (IESLiveHTTPClientWrapper buildSafeCommonParams).

    The app takes them from NSDictionaries, so their order in the URL is not fixed by its code; they keep the
    order the app adds them in. region: the account's region, for op_region, account_region, residence and
    current_region (which the app takes from its account and settings). No IDFA (tracking not authorised: uoo 1).
    """
    version = str(record.get('app_version', IOS_APP_VERSION))
    fp = record.get('fingerprint') if isinstance(record.get('fingerprint'), dict) else {}
    ids = record.get('identifiers') if isinstance(record.get('identifiers'), dict) else {}
    language = str(fp.get('language') or 'en')
    sys_region = str(fp.get('region') or 'US').upper()
    account = str(region or '').upper()
    channel = record.get('channel') or 'App Store'
    params = {'channel': 'App Store' if channel == 'TestFlight_online' else channel, 'app_name': 'musical_ly', 'aid': '1233',
              'version_code': version}
    if IOS_BUNDLE_VERSIONS.get(version):
        params['build_number'] = IOS_BUNDLE_VERSIONS[version]
    params.update(device_platform=mobile_platform(record), os_version=str(fp.get('os_version') or '18.0'),
                  device_type=str(fp.get('model') or ''), os_api='18',
                  screen_width=_ios_screen_width(fp.get('resolution', '')), app_version=version,
                  mcc_mnc=str(fp.get('mcc_mnc') or ''), language=language, sys_region=sys_region)
    if fp.get('carrier_region'):
        params['carrier_region'] = str(fp['carrier_region']).upper()
    if account:
        params['op_region'] = account
    params.update(ac='wifi')
    if install_id:
        params['iid'] = str(install_id)
    params.update(device_id=str(device_id or ''), cdid=str(ids.get('cdid') or ''), app_language=language,
                  locale=language, tz_name=str(fp.get('timezone_name') or 'Etc/UTC'),
                  tz_offset=str(_timezone_offset(fp.get('timezone_name'), fp.get('tz_offset'))),
                  account_region=account, residence=account, current_region=account, uoo='1', content_language='')
    if ids.get('vendor_id') and not record.get('disable_idfv', False):
        params['idfv'] = str(ids['vendor_id'])
    if webcast:
        params.update(webcast_sdk_version=_mobile_webcast_sdk_version(record, mobile_platform(record)),
                      **{'pass-route': '0', 'pass-region': '0'}, effect_sdk_version=IOS_EFFECT_SDK_VERSION,
                      webcast_language=language, webcast_locale=language,
                      current_network_quality_info=_network_quality(device_id))
        if not params['webcast_sdk_version']:
            params.pop('webcast_sdk_version')
    return params


# TikTok iOS 46.5.0's TTNet: the TNC host (AWEAppURLConfiguration firstHostForTTNetwork) and versions it reports.
IOS_TNC_ENDPOINTS = ('https://tnc-boot.tiktokv.com/get_domains/v4/',)
IOS_TNC_VERSIONS = {'cronet_version': '3a9f3ddf_2026-06-25', 'ttnet_version': '4.2.243.24-tiktok'}


def ios_tnc_params(record):
    """The iOS TNC request's query (tt_app_info GetCommonParameters): fixed keys in a fixed order, each only with a
    value; regions lowercased; then the Cronet and TTNet versions (the attempt's tnc_src and delay follow)."""
    common = ios_common_params(record, device_id=record.get('device_id', ''), install_id=record.get('install_id', ''))
    params = {}
    for key in ('aid', 'device_id', 'device_platform', 'version_code', 'channel', 'region', 'sys_region',
                'carrier_region', 'update_version_code', 'user_id', 'ac', 'device_type', 'app_name', 'os_version'):
        value = str(common.get(key) or '')
        if value:
            params[key] = value.lower() if key in ('region', 'sys_region', 'carrier_region') else value
    params.update(IOS_TNC_VERSIONS)
    return params


def ios_query(params):
    """A query as the iOS app writes it: key=value pairs with the values raw (only characters a URL cannot hold
    escaped); current_network_quality_info is URL-encoded beforehand (btd_stringByURLEncode)."""
    from urllib.parse import quote
    parts = []
    for key, value in (params.items() if isinstance(params, dict) else params):
        value = '' if value is None else str(value)
        value = quote(value, safe='') if key == 'current_network_quality_info' else quote(value, safe=_IOS_QUERY_SAFE)
        parts.append(f'{key}={value}')
    return '&'.join(parts)


def ios_request_params(record):
    """The minimal iOS profile verified in the 46.5.0 room-create probes.

    iOS registration and signing use an independent native iOS profile.
    """
    version = str(record.get('app_version', IOS_APP_VERSION))
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){2}', version):
        raise ValueError('iOS app_version must have three numeric components')
    code = 0
    for component in version.split('.'):
        code = code * 100 + int(component)
    return {'aid': '1233', 'app_name': 'musical_ly',
            'device_platform': mobile_platform(record), 'channel': 'App Store' if record.get('channel', 'TestFlight_online') == 'TestFlight_online' else record['channel'],
            'version_name': version, 'version_code': str(code)}


def switch_mobile_platform(record, platform):
    """Keep independent installations while retaining the existing mobile schema.

    The active installation stays at devices.mobile for existing callers. Inactive
    installations live in platform_profiles, without recursive snapshots.
    """
    mobile_platform({'mobile_platform': platform})
    current = copy.deepcopy(record)
    previous = mobile_platform(current)
    profiles = current.pop('platform_profiles', {})
    if not isinstance(profiles, dict) or any(not isinstance(v, dict) for v in profiles.values()):
        raise ValueError('Mobile platform_profiles must contain profile objects')
    profiles[previous] = current
    target = copy.deepcopy(profiles.pop(platform, {}))
    target.pop('platform_profiles', None)
    target['mobile_platform'] = platform
    for key in ('broadcast_type', 'orientation'):
        target.setdefault(key, current.get(key, 'video' if key == 'broadcast_type' else '1'))
    target = mobile_record_defaults(target)
    target['platform_profiles'] = profiles
    return target


def mobile_version_params(record):
    version = str(record['app_version'])
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]+){2}', version):
        raise ValueError('Android app_version must have three numeric components')
    code = 0
    for component in version.split('.'):
        code = code * 100 + int(component)
    # Saved version_code is historically the APK build code. Keep saved
    # profiles compatible, but use the app code for the wire version_code.
    build = str(record['version_code'])
    return {'version_name': version, 'version_code': str(code),
            'manifest_version_code': str(record.get('manifest_version_code', build)),
            'update_version_code': str(record.get('update_version_code', build))}


def normalize_device_type(value):
    value = str(value or 'pc').strip().lower()
    if value not in ('pc', 'mobile'):
        raise ValueError('device_type must be pc or mobile')
    return value


def selected_device_type(args, config):
    return normalize_device_type(getattr(args, 'device_type', None) or config.get('device_type', 'pc'))


def device_records(config):
    """Migrate old top-level IDs into their original implementation only."""
    records = copy.deepcopy(config.get('devices', {}))
    if not isinstance(records, dict) or any(not isinstance(v, dict) for v in records.values()):
        raise ValueError('config.devices must contain objects keyed by pc/mobile')
    # Before this feature the project only generated PC IDs. Merely setting
    # device_type=mobile in an old config cannot reclassify those IDs.
    previous = 'pc' if 'devices' not in config else normalize_device_type(config.get('device_type', 'pc'))
    if previous not in records and any(config.get(k) for k in ('device_id', 'install_id')):
        records[previous] = {k: config[k] for k in ('device_id', 'install_id') if k in config}
    return records


def mobile_record_defaults(record):
    if mobile_platform(record) != 'android':
        if record.get('identifiers', {}).get('android_id') and record.get('identity_platform') != 'ios':
            return switch_mobile_platform({**record, 'mobile_platform': 'android'}, mobile_platform(record))
        from Libs.ios_device_gen import complete_ios_device_profile
        result = complete_ios_device_profile(record)
        for key in ('header_sdk', 'frame_sdk'):
            context = result.get(key, {})
            if isinstance(context, dict) and (
                    str(context.get('sdk_version', '')).endswith('-android')
                    or (key == 'frame_sdk' and set(context) & {'rk_k', 'captured_rule_1008'})):
                result.pop(key, None)
        header_defaults = {'sdk_version': IOS_SDK_VERSION,
                           'os_version': result.get('fingerprint', {}).get('os_version', '')}
        frame_defaults = {'sdk_version': IOS_SDK_VERSION, 'metadata_identifier': '',
                          'metadata_field6': 1, 'metadata_field7': 4}
        for key, defaults in (('header_sdk', header_defaults), ('frame_sdk', frame_defaults)):
            result[key] = {**defaults, **result.get(key, {})}
        return result
    result = copy.deepcopy(record)
    if 'identifiers' not in result:
        result['identifiers'] = {}
    result.setdefault('fingerprint', {})
    result.setdefault('aid', '1233')
    # Profiles on a release the GUI or API published follow the API's current
    # release, without replacing installation identifiers or custom metadata.
    # Versions a user entered are left alone.
    release = client_versions.android_release()
    earlier = client_versions.earlier_android_releases()
    published = {entry['app_version'] for entry in earlier}
    if 'app_version' not in result or str(result['app_version']) in published:
        result['app_version'] = release['app_version']
        result['version_code'] = release['manifest_version_code']
        for key in ('manifest_version_code', 'update_version_code'):
            if key in result:
                result[key] = release['manifest_version_code']
    if str(result['app_version']) == release['app_version']:
        for key in ('ttnet_version', 'cronet_version'):
            if key not in result or str(result[key]) in {entry.get(key) for entry in earlier}:
                result[key] = release[key]
    if 'version_code' not in result:
        result['version_code'] = release['manifest_version_code']
    header_sdk = result.get('header_sdk')
    if (isinstance(header_sdk, dict) and str(result['app_version']) == release['app_version']
            and header_sdk.get('sdk_version') in {entry.get('header_sdk_version') for entry in earlier}
            - {release.get('header_sdk_version')}):
        # (An earlier release can ship the current SDK: 48.2.4 and 48.3.3 share v05.03.05.)
        # Old captured header state cannot be promoted into a new SDK session.
        result.pop('header_sdk')
    result.setdefault('request_params', {})
    # Frame signing has a separately verified SDK/rule configuration. The live
    # app's registry holds the "*" rule 229 (version 1008) matching
    # /live/ms/framesign, so collection succeeds (field 7 = 3) with one
    # evidence record; field 7 = 4 without evidence is only the empty-registry
    # fixture state. Saved copies of former defaults were never a user
    # choice and are upgraded too.
    if result.get('frame_sdk') in (None, ANDROID_471_FRAME_SDK, ANDROID_FIXTURE_FRAME_SDK):
        result['frame_sdk'] = dict(ANDROID_FRAME_SDK)
    return result


class ClientImplementation:
    def __init__(self, kind='pc', record=None):
        self.kind = normalize_device_type(kind)
        self.record = copy.deepcopy(record or {})
        self.aid = str(self.record.get('aid', '1233' if self.kind == 'mobile' else '8311'))

    def validate(self, *, frame_signing=True):
        from Libs.signing_backend import validate_mobile
        if self.kind == 'mobile':
            validate_mobile(self.record, frame_signing=frame_signing)

    def frame_sign(self, payload, **options):
        from Libs.signing_backend import frame_sign
        return frame_sign(payload, implementation=signing_implementation(self.kind, self.record), device_profile=self.record, **options)

    def signature_headers_batch(self, entries):
        """Several Android requests signed in one signing-API call (see signing_backend)."""
        from Libs.signing_backend import signature_headers_batch
        return signature_headers_batch(entries, self.aid, device_profile=self.record,
                                       device_id=self.record.get('device_id'), install_id=self.record.get('install_id'))

    def signature_headers(self, timestamp, *, url, params=None, headers=None, body=None):
        from Libs.signing_backend import signature_headers
        return signature_headers(timestamp, self.aid, url=url, params=params, headers=headers,
                                 body=body, device_id=self.record.get('device_id'),
                                 install_id=self.record.get('install_id'),
                                 implementation=signing_implementation(self.kind, self.record), device_profile=self.record)

    def mobile_params(self, *, device_id, install_id, priority_region=''):
        platform = mobile_platform(self.record)
        webcast_sdk_version = _mobile_webcast_sdk_version(self.record, platform)
        if platform != 'android':
            # TikTok iOS's common parameters; requests to /webcast/ get the LIVE SDK's set (Stream does that).
            return ios_common_params(self.record, device_id=device_id, install_id=install_id,
                                     region=country_code(priority_region))
        params = android_common_params(self.record, device_id=device_id, install_id=install_id)
        params.update(self.record.get('request_params', {}))
        if webcast_sdk_version:
            params['webcast_sdk_version'] = webcast_sdk_version
        else:
            params.pop('webcast_sdk_version', None)
        # The resolved/explicit request context wins over a stale profile capture.
        region = country_code(priority_region or params.get('priority_region'))
        if region:
            params['priority_region'] = region
        else:
            params.pop('priority_region', None)
        # Android registration uses iid; install_id is the PC query spelling.
        for key in ('install_id', 'live_studio', 'live_mode', 'browser_name',
                    'browser_version', 'browser_platform', 'browser_language',
                    'screen_width', 'screen_height', 'multi_stream_scene', 'multi_stream_source'):
            params.pop(key, None)
        params.update(aid=self.aid, device_id=str(device_id), iid=str(install_id),
                      device_platform='android', **mobile_version_params(self.record))
        return params

    def _android_user_agent(self):
        fp = self.record.get('fingerprint', {})
        build = self.record.get('manifest_version_code') or self.record.get('version_code') \
            or client_versions.android_release()['manifest_version_code']
        return client_versions.cronet_user_agent(build, fp.get('os_version', '14'), fp.get('model', 'Pixel 8'),
                                                 fp.get('build_id'))

    def mobile_headers(self):
        platform = mobile_platform(self.record)
        if platform != 'android':
            # TTNet's request serializer adds only the User-Agent; the Content-Type goes with a body (per request).
            return {'user-agent': ios_user_agent(self.record), 'accept-language': 'en-US'}
        # The rest is per request (android_request_headers): TTNet sends no Accept, Accept-Language
        # or sdk_aid, and a Content-Type only with a body.
        return {'user-agent': self.android_user_agent()}

    def android_user_agent(self):
        return self.record.get('user_agent') or self._android_user_agent()
