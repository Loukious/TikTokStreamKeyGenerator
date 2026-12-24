"""Saved PC/mobile identities and signing contexts for the GUI."""
import copy
import re
from Libs import client_versions
from Libs.region_context import country_code


MOBILE_PLATFORMS = (('Android', 'android'), ('iPhone', 'iphone'), ('iPad', 'ipad'))
IOS_APP_VERSION = '46.5.0'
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


def android_request_headers(*, aid, device_id, user_agent, cookie='', content_type=None, extra=None,
                            store_region='', store_region_src='', ticket_ms=None, stub=None, signatures=None):
    """An Android app request's headers in the order TTNet sends them.

    Signatures go last as X-Argus, X-Gorgon, X-Khronos, X-Ladon; the body's X-SS-STUB follows Content-Type.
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
        'x-tt-pba-encode': '4020',
        'sdk-version': '2',
        'passport-sdk-version': '1',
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
    return headers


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
            'device_platform': mobile_platform(record), 'channel': record.get('channel', 'TestFlight_online'),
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
            and header_sdk.get('sdk_version') in {entry.get('header_sdk_version') for entry in earlier}):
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
            params = ios_request_params(self.record)
            if webcast_sdk_version:
                params['webcast_sdk_version'] = webcast_sdk_version
            params.update(device_id=str(device_id), iid=str(install_id),
                          language='en', app_language='en', webcast_language='en')
            fp = self.record.get('fingerprint', {})
            ids = self.record.get('identifiers', {})
            for source, destination in (('os_version', 'os_version'), ('timezone_name', 'timezone_name')):
                if fp.get(source):
                    params[destination] = str(fp[source])
            if ids.get('vendor_id') and not self.record.get('disable_idfv', False):
                params['vid'] = ids['vendor_id']
            if self.record.get('registration', {}).get('device_token'):
                params['device_token'] = self.record['registration']['device_token']
            region = country_code(priority_region)
            if region:
                params['priority_region'] = region
            return params
        fp = self.record.get('fingerprint', {})
        identifiers = self.record.get('identifiers', {})
        params = {
            'aid': self.aid, 'app_name': 'musical_ly',
            'device_platform': 'android', 'channel': 'googleplay',
            **mobile_version_params(self.record),
            'ttnet_version': self.record.get('ttnet_version', client_versions.android_release()['ttnet_version']),
            'cronet_version': self.record.get('cronet_version', client_versions.android_release()['cronet_version']),
            'language': 'en', 'app_language': 'en', 'webcast_language': 'en',
        }
        for source, dest in (('model', 'device_type'), ('brand', 'device_brand'),
                             ('os_version', 'os_version'), ('os_api', 'os_api'),
                             ('resolution', 'resolution'), ('dpi', 'dpi'),
                             ('timezone_name', 'timezone_name'), ('region', 'region'),
                             ('android_id', 'android_id'), ('clientudid', 'clientudid')):
            value = fp.get(source) or identifiers.get(source)
            if value:
                params[dest] = str(value)
        if params.get('resolution'):
            from Libs.mobile_device_gen import ttnet_resolution
            params['resolution'] = ttnet_resolution(params['resolution'])   # the app sends width*height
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
            return {'user-agent': f'TikTok/{self.record.get("app_version", IOS_APP_VERSION)} ({"iPad" if platform == "ipad" else "iPhone"})',
                    'accept': 'application/json', 'accept-language': 'en-US',
                    'content-type': 'application/x-www-form-urlencoded; charset=UTF-8',
                    'sdk_aid': self.aid, 'X-SS-DP': self.aid}
        # The rest is per request (android_request_headers): TTNet sends no Accept, Accept-Language
        # or sdk_aid, and a Content-Type only with a body.
        return {'user-agent': self.android_user_agent()}

    def android_user_agent(self):
        return self.record.get('user_agent') or self._android_user_agent()
