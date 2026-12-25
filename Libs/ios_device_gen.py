"""Local iOS installation profiles and direct TTInstall registration.

Request structure follows the 46.5.0 IPA's TTInstallUtil / TTInstallIDManager.
Generated vendor UUIDs describe a synthetic installation, not a physical phone.
No signing service or native TikTok binary is needed for local preparation.
"""
import copy
import gzip
import hashlib
import json
import secrets
import time
import uuid
from urllib.parse import urlencode

REGISTRATION_HOSTS = ('log-va.tiktokv.com', 'api.tiktokv.com')
IOS_HARDWARE_PROFILES = {
    'iphone': (
        {'model': 'iPhone15,4', 'model_display_name': 'iPhone 15', 'os_version': '18.0', 'resolution': '1179*2556'},
        {'model': 'iPhone14,5', 'model_display_name': 'iPhone 13', 'os_version': '18.0', 'resolution': '1170*2532'},
    ),
    'ipad': (
        {'model': 'iPad14,8', 'model_display_name': 'iPad Air 11-inch (M2)', 'os_version': '18.0', 'resolution': '1640*2360'},
    ),
}


class IOSRegistrationNotIssued(ValueError):
    """TikTok did not issue usable iOS device/install IDs."""


def complete_ios_device_profile(record=None, *, platform=None):
    result = copy.deepcopy({} if record is None else record)
    if not isinstance(result, dict):
        raise ValueError('iOS device_profile must be an object')
    platform = platform or result.get('mobile_platform', 'iphone')
    if platform not in IOS_HARDWARE_PROFILES:
        raise ValueError('iOS platform must be iphone or ipad')
    for key in ('identifiers', 'fingerprint', 'registration', 'registration_options'):
        if not isinstance(result.get(key, {}), dict):
            raise ValueError('iOS ' + key + ' must be an object')
    result.update(mobile_platform=platform, identity_platform='ios')
    result.setdefault('aid', '1233')
    result.setdefault('device_id', '')
    result.setdefault('install_id', '')
    result.setdefault('app_version', '46.5.0')
    # The App Store build's channel (the analysed IPA, a TestFlight build, says TestFlight_online).
    if result.get('channel') in (None, '', 'TestFlight_online'):
        result['channel'] = 'App Store'
    ids = result.setdefault('identifiers', {})
    for key in ('cdid', 'vendor_id'):
        if not ids.get(key):
            ids[key] = str(uuid.uuid4()).upper()
        try:
            uuid.UUID(str(ids[key]))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError('Invalid iOS ' + key + ' UUID') from exc
    saved_fp = {k: v for k, v in result.get('fingerprint', {}).items() if v not in ('', None)}
    preset = next((p for p in IOS_HARDWARE_PROFILES[platform] if p['model'] == saved_fp.get('model')), None)
    result['fingerprint'] = {**(preset or secrets.choice(IOS_HARDWARE_PROFILES[platform])),
                             'language': 'en', 'region': 'US', 'timezone_name': 'Etc/UTC',
                             'tz_offset': 0, 'access': 'wifi', **saved_fp}
    result.setdefault('registration', {})
    return result


def generate_ios_device(*, platform='iphone', fingerprint=None):
    if fingerprint is not None and not isinstance(fingerprint, dict):
        raise ValueError('iOS fingerprint must be an object')
    return complete_ios_device_profile({'fingerprint': fingerprint or {}}, platform=platform)


def build_ios_registration(record, *, host=REGISTRATION_HOSTS[0], encoding='ttencrypt'):
    if host not in REGISTRATION_HOSTS:
        raise ValueError('Unsupported iOS registration host')
    if encoding not in ('json', 'ttencrypt'):
        raise ValueError('iOS registration encoding must be json or ttencrypt')
    local = complete_ios_device_profile(record)
    if str(local['aid']) != '1233':
        raise ValueError('iOS registration requires aid 1233')
    fp, ids = local['fingerprint'], local['identifiers']
    version = str(local['app_version'])
    if len(version.split('.')) != 3 or any(not p.isascii() or not p.isdecimal() for p in version.split('.')):
        raise ValueError('iOS app_version must have three numeric components')
    for key in ('model', 'os_version', 'resolution', 'language', 'timezone_name', 'region'):
        if not isinstance(fp.get(key), str) or not fp[key].strip():
            raise ValueError('Invalid iOS fingerprint ' + key)
    offset = fp['tz_offset']
    if isinstance(offset, bool) or not isinstance(offset, int) or not -50400 <= offset <= 50400:
        raise ValueError('Invalid iOS timezone offset')
    agent = local.get('user_agent') or f'TikTok/{version} ({"iPad" if local["mobile_platform"] == "ipad" else "iPhone"})'
    header = {
        'aid': 1233, 'app_name': 'musical_ly', 'package': 'com.zhiliaoapp.musically',
        'channel': local['channel'], 'app_version': version, 'sdk_version': 272,
        'os': 'iOS', 'os_version': fp['os_version'], 'device_model': fp['model'],
        'model_display_name': fp['model_display_name'], 'display_name': 'TikTok',
        'resolution': fp['resolution'], 'language': fp['language'], 'access': fp['access'],
        'region': fp['region'], 'app_region': fp['region'], 'app_language': fp['language'],
        'timezone': int(offset / 3600), 'tz_name': fp['timezone_name'], 'tz_offset': offset,
        'cdid': ids['cdid'], 'user_agent': agent, 'is_jailbroken': False, 'is_upgrade_user': False,
    }
    # Match the privacy-aware native builder: do not fabricate an advertising ID.
    if not local.get('disable_idfv', False):
        header['vendor_id'] = ids['vendor_id']
    if ids.get('idfa') and not local.get('disable_idfa', True):
        header['idfa'] = str(uuid.UUID(str(ids['idfa']))).upper()
        header['auth_status'] = 3
    for name in ('device_id', 'install_id'):
        value = str(local.get(name) or '0')
        if not value.isascii() or not value.isdecimal():
            raise ValueError('Invalid iOS ' + name)
        if int(value) > 0:
            header[name] = value
    token = local['registration'].get('device_token')
    if token:
        header['device_token'] = token
    for name in ('carrier', 'carrier_region', 'mcc_mnc'):
        if fp.get(name):
            header[name] = fp[name]
    params = {'aid': '1233', 'device_id': str(local.get('device_id') or '0'), 'is_activated': '0',
              'device_platform': local['mobile_platform'], 'channel': local['channel'],
              'app_name': 'musical_ly', 'version_code': version, 'os_version': fp['os_version']}
    if header.get('vendor_id'):
        params['vid'] = header['vendor_id']
    if local.get('install_id'):
        params['iid'] = str(local['install_id'])
    if encoding == 'ttencrypt':
        params['tt_data'] = 'a'
    return {'url': f'https://{host}/service/2/device_register/?' + urlencode(params),
            'headers': {'content-type': 'application/json; encoding=utf-8', 'accept': 'application/json',
                        'connection': 'keep-alive', 'user-agent': agent},
            'payload': {'header': header, 'magic_tag': 'ss_app_log'}}


def prepare_ios_registration(record, *, host=REGISTRATION_HOSTS[0], encoding='ttencrypt'):
    draft = build_ios_registration(record, host=host, encoding=encoding)
    raw = json.dumps(draft['payload'], separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(raw) > 32768:
        raise ValueError('iOS registration payload exceeds 32 KiB')
    if encoding == 'ttencrypt':
        # Native iOS bd_dataByDecorated matches this codec byte-for-byte on
        # six emulated vectors, including gzipped registration JSON.
        from .mobile_log_encrypt_codec import tt_encrypt
        compressed = gzip.compress(raw, compresslevel=6, mtime=0)
        compressed = compressed[:9] + b'\x00' + compressed[10:]
        body = tt_encrypt(compressed)
        headers = {**draft['headers'], 'content-type': 'application/octet-stream;tt-data=a',
                   'x-ss-stub': hashlib.md5(body).hexdigest()}
        return {**draft, 'headers': headers, 'body': body}
    return {**draft, 'body': raw}


def ios_dsign_request(record, values, *, scene='normal', from_error=None):
    """The device guard's sign-up (TTInstallDeviceZTIManager, POST /service/2/dsign/): its query, headers and body.

    Body: TTInstall's JSON (getRequestBodyParamsForGetDToken) gzipped and wrapped as tt_data=a, as device
    registration is. device_properties are SHA-256 hashes: of the root snapshot name (statfs "/" after
    "com.apple.os.update-"), hw.machine, NSFileSystemSize, physicalMemory and the screen's "W*H" pixels; values
    holds the generated ones (passport_token.ios_device_values). The caller adds the device-guard headers.
    """
    local = complete_ios_device_profile(record)
    fp, ids = local['fingerprint'], local['identifiers']
    sha = lambda text: hashlib.sha256(str(text).encode()).hexdigest()
    body = {'device_id': str(local.get('device_id') or ''), 'install_id': str(local.get('install_id') or ''),
            'aid': 1233, 'app_version': local['app_version'], 'os': 'iOS', 'model': fp['model'],
            'properties_version': 'ios-1.0',
            'device_properties': {'disk_mount_id': sha(values['snapshot']), 'device_model': sha(fp['model']),
                                  'disk_size': sha(values['disk_size']), 'memory_size': sha(values['memory_size']),
                                  'resolution': sha(fp['resolution'])}}
    if not local.get('disable_idfv', False) and ids.get('vendor_id'):
        body['clientudid'] = ids['vendor_id']
    raw = json.dumps(body, separators=(',', ':'), ensure_ascii=False).replace('/', '\\/').encode()
    from .mobile_log_encrypt_codec import tt_encrypt
    compressed = gzip.compress(raw, compresslevel=6, mtime=0)
    compressed = compressed[:9] + b'\x00' + compressed[10:]
    params = {'tt_data': 'a', 'from': scene}
    if from_error is not None:
        params['from_error'] = str(int(from_error))
    return {'params': params, 'body': tt_encrypt(compressed), 'json': raw,
            'headers': {'Content-Type': 'application/octet-stream;tt-data=a', 'Accept': 'application/json',
                        'Connection': 'keep-alive', 'aid': '1233', 'x-tt-request-tag': 't=0;n=0'}}


def ios_activation_query(record, *, activated):
    """TTInstall's app_alert_check query (TTInstallUtil commonURLParameters, then is_activated): no common
    parameters. Its dictionary's enumeration order is not established, so the keys keep the order it adds them in;
    values escaped with URLPathAllowedCharacterSet. No IDFA (tracking not authorised)."""
    from urllib.parse import quote
    local = complete_ios_device_profile(record)
    fp, ids = local['fingerprint'], local['identifiers']
    fields = []
    if local.get('install_id'):
        fields.append(('iid', str(local['install_id'])))
    fields += [('channel', local['channel']), ('app_name', 'musical_ly'), ('aid', '1233'),
               ('version_code', local['app_version']), ('device_platform', local['mobile_platform']),
               ('os_version', fp['os_version'])]
    if ids.get('vendor_id') and not local.get('disable_idfv', False):
        fields.append(('vid', ids['vendor_id']))
    if local.get('device_id'):
        fields.append(('device_id', str(local['device_id'])))
    fields += [('device_token', str(local['registration'].get('device_token') or '')),
               ('mcc_mnc', str(fp.get('mcc_mnc') or '')), ('ac', 'wifi'),
               ('timezone', str(int(fp['tz_offset'] / 3600))), ('is_upgrade_user', '0')]
    query = '&'.join(f'{key}={quote(value, safe="-._~!$&\'()*+,;=:@/")}' for key, value in fields)
    return f'{query}&is_activated={1 if activated else 0}'


def parse_ios_registration(response):
    if not isinstance(response, dict):
        raise ValueError('iOS registration response must be an object')
    data = response.get('data', response)
    if not isinstance(data, dict):
        raise ValueError('iOS registration data must be an object')
    result = {}
    for name in ('device_id', 'install_id'):
        value = data.get(name + '_str') or data.get(name)
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise ValueError('iOS registration did not return a valid ' + name)
        value = str(value).strip()
        if value.isascii() and value.isdecimal() and int(value) == 0:
            raise IOSRegistrationNotIssued('TikTok returned zero iOS device/install IDs. The server did not issue a usable installation.')
        if not value.isascii() or not value.isdecimal() or int(value) <= 0:
            raise ValueError('iOS registration did not return a valid ' + name)
        result[name] = value
    result['registration'] = {k: data[k] for k in ('device_token', 'new_user', 'ssid', 'server_time') if k in data}
    result['registration'].update(platform='ios', registered_at=int(time.time()))
    return result


def register_ios_device_identifiers(session=None, timeout=25, *, device_profile=None, return_profile=False):
    from .mobile_device_gen import _new_http_session
    local = complete_ios_device_profile(device_profile)
    options = local.get('registration_options', {})
    prepared = prepare_ios_registration(local, host=options.get('host', REGISTRATION_HOSTS[0]),
                                        encoding=options.get('encoding', 'ttencrypt'))
    owned = session is None
    client = _new_http_session() if owned else session
    try:
        response = client.post(prepared['url'], headers=prepared['headers'], data=prepared['body'],
                               timeout=timeout, allow_redirects=False)
        response.raise_for_status()
        result = parse_ios_registration(response.json())
        result['registration'] = {**local.get('registration', {}), **result['registration']}
        local.update(result)
        return local if return_profile else (local['device_id'], local['install_id'])
    finally:
        if owned:
            client.close()
