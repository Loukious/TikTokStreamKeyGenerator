"""The LIVE IM zstd dictionary, fetched through Gecko as TikTok 48.3.3 does.

The app's LIVE SDK asks for compress=zstd_dict once its Gecko resource
live_im_push_compress_zstd_dict (offlineX access key 365b20e8...) is on the
device, and for gzip until then. The resource is checked with Gecko's v7
package API (POST /gecko/server/v7/package, routed by TNC); the reply names a
zstd-compressed zip on TikTok's CDN holding zstd_dict_model.zstd and
zstd_dict_model_conf.json ({"zstd_dict_version", "zstd_dict_md5"}).
The download is cached with its package version, which later checks report as
the local version, as Gecko does.
"""
import hashlib
import io
import json
import os
import threading
import zipfile

from Libs.app_paths import user_data_dir

GECKO_HOST = 'gecko-va.tiktokv.com'
GECKO_PATH = '/gecko/server/v7/package'
ACCESS_KEY = '365b20e8f6c343df1eff65214a0e3e74'
CHANNEL = 'live_im_push_compress_zstd_dict'
MAX_PACKAGE_BYTES = 4 * 1024 * 1024
# Gecko URLs carry the app's common parameters without the webcast-only ones.
_WEBCAST_ONLY = ('webcast_sdk_version', 'webcast_language', 'webcast_locale', 'effect_sdk_version',
                 'current_network_quality_info')
_LOCK = threading.Lock()
_LOADED = {}


class ZstdDictionary:
    def __init__(self, version, data, package_version):
        import zstandard
        self.version, self.data, self.package_version = str(version), data, int(package_version)
        self._dict = zstandard.ZstdCompressionDict(data)

    def decompress(self, payload, max_output_size):
        import zstandard
        return zstandard.ZstdDecompressor(dict_data=self._dict).decompress(payload, max_output_size=max_output_size)


def _directory():
    return os.path.join(user_data_dir(), 'gecko', CHANNEL)


def load_cached():
    with _LOCK:
        if 'dict' in _LOADED:
            return _LOADED['dict']
    try:
        meta = json.load(open(os.path.join(_directory(), 'meta.json'), encoding='utf-8'))
        data = open(os.path.join(_directory(), 'zstd_dict_model.zstd'), 'rb').read()
        if hashlib.md5(data).hexdigest() != meta['zstd_dict_md5']:
            return None
        found = ZstdDictionary(meta['zstd_dict_version'], data, meta['package_version'])
    except (OSError, ValueError, KeyError, ImportError):
        return None
    with _LOCK:
        _LOADED['dict'] = found
    return found


def check_body(record, *, local_version=None):
    """Gecko's v7 check body for the dictionary channel (CheckRequestBodyV7Model, the app's key order)."""
    fp = record.get('fingerprint', {}) or {}
    from Libs import client_versions
    app_version = client_versions.android_release().get('app_version') or str(record.get('app_version', ''))
    local = {ACCESS_KEY: {CHANNEL: {'l_v': int(local_version)}}} if local_version else {}
    return json.dumps({
        'common': {'aid': int(record.get('aid') or 1233), 'app_name': 'TikTok', 'app_version': app_version,
                   'device_id': str(record.get('device_id', '')), 'device_model': str(fp.get('model', '')),
                   'device_platform': 'android', 'os': 0, 'os_version': str(fp.get('os_version', '')),
                   'region': str(fp.get('region', '')).upper(), 'sdk_version': '1.0.0'},
        'custom': {ACCESS_KEY: {'business_version': app_version, 'live_resource_opt': 5, 'enable_deployment_bytecode': 1}},
        'deployments': {ACCESS_KEY: {'group_name': [], 'target_channels': [{'c': CHANNEL}]}},
        'local': local,
        'req_meta': {'req_type': 1, 'sync_task_id': 0},
    }, separators=(',', ':')).encode()


def package_from_reply(payload):
    """The dictionary package from a Gecko v7 reply, or None when the local version is current."""
    if not isinstance(payload, dict) or payload.get('status') != 0:
        raise ValueError('Gecko check failed')
    for package in (payload.get('data') or {}).get('packages') or []:
        if package.get('access_key') == ACCESS_KEY and package.get('channel') == CHANNEL:
            content = (package.get('content') or {}).get('package') or {}
            urls = content.get('url_list') or [f'https://{domain}{content.get("obj_path", "")}'
                                              for domain in content.get('domains') or []]
            return {'version': int(package.get('package_version')), 'urls': urls, 'md5': content.get('md5', ''),
                    'decompress_md5': content.get('decompress_md5', ''), 'is_zstd': bool(package.get('is_zstd'))}
    return None


def unpack(package, data):
    """Verify a downloaded package and return (dict bytes, dict version)."""
    if hashlib.md5(data).hexdigest() != package['md5']:
        raise ValueError('Gecko package checksum mismatch')
    if package['is_zstd']:
        import zstandard
        data = zstandard.ZstdDecompressor().decompress(data, max_output_size=MAX_PACKAGE_BYTES)
        if package['decompress_md5'] and hashlib.md5(data).hexdigest() != package['decompress_md5']:
            raise ValueError('Gecko package checksum mismatch')
    archive = zipfile.ZipFile(io.BytesIO(data))
    conf = json.loads(archive.read(f'{CHANNEL}/zstd_dict_model_conf.json'))
    model = archive.read(f'{CHANNEL}/zstd_dict_model.zstd')
    if hashlib.md5(model).hexdigest() != conf['zstd_dict_md5']:
        raise ValueError('zstd dictionary checksum mismatch')
    return model, conf['zstd_dict_version'], conf['zstd_dict_md5']


def ensure(stream):
    """The dictionary for this Android stream: check Gecko (once per run), download when new.

    Any failure keeps what is cached, or none: the socket then asks for gzip as the app does.
    """
    with _LOCK:
        checked = _LOADED.get('checked')
    cached = load_cached()
    if checked:
        return cached
    try:
        from Libs.client_profiles import android_param_order
        from Libs.domain_routing import resolve_host
        record = stream.client.record
        common = stream.client.mobile_params(device_id=record.get('device_id', ''), install_id=record.get('install_id', ''))
        params = android_param_order({k: v for k, v in common.items() if k not in _WEBCAST_ONLY
                                      and k != 'priority_region'})
        host = resolve_host(GECKO_HOST, stream.s) or GECKO_HOST
        body = check_body(record, local_version=cached.package_version if cached else None)
        url, body, headers = stream._android_request('POST', f'https://{host}{GECKO_PATH}', params, body, None,
                                                     {'content-type': 'application/json'})
        response = stream.s.request(method='POST', url=url, data=body, headers=headers, timeout=15, allow_redirects=False)
        package = package_from_reply(response.json()) if response.status_code == 200 else None
        if response.status_code != 200:
            raise ValueError(f'Gecko HTTP {response.status_code}')
        if package and package['version'] != (cached.package_version if cached else None):
            data = None
            for url in package['urls']:
                download = stream.s.get(url, headers={'User-Agent': stream.client.android_user_agent(),
                                                      'Accept-Encoding': 'gzip, deflate, br'},
                                        timeout=30, allow_redirects=False)
                if download.status_code == 200 and len(download.content) <= MAX_PACKAGE_BYTES:
                    data = download.content
                    break
            if data is None:
                raise ValueError('Gecko package download failed')
            model, version, md5 = unpack(package, data)
            os.makedirs(_directory(), exist_ok=True)
            with open(os.path.join(_directory(), 'zstd_dict_model.zstd'), 'wb') as handle:
                handle.write(model)
            with open(os.path.join(_directory(), 'meta.json'), 'w', encoding='utf-8') as handle:
                json.dump({'zstd_dict_version': version, 'zstd_dict_md5': md5, 'package_version': package['version']}, handle)
            with _LOCK:
                _LOADED.pop('dict', None)
            cached = load_cached()
    except Exception as exc:
        print(f'LIVE dictionary check failed: {type(exc).__name__}')
    with _LOCK:
        _LOADED['checked'] = True
    return cached
