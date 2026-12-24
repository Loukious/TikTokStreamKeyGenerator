"""The TikTok app release the hosted signer signs for, kept in sync from its responses.

Mobile signing responses carry ``client_versions``. They are saved next to
config.json and replace the built-in release below, so request parameters,
user agents and registration follow the API without a GUI update. Saved
profiles still on a release this module published move to the new one;
versions a user entered are left alone.
"""
import copy
import json
import os
import re
import threading

from Libs.app_paths import user_data_dir

SCHEMA = 1
BUILTIN_ANDROID = {
    'app_version': '48.3.3',
    'version_code': '480303',
    'manifest_version_code': '2024803030',
    'update_version_code': '2024803030',
    'ttnet_version': '4.2.243.68-tiktok',
    'cronet_version': '61c46069_2026-11-11',
    'cronet_user_agent': 'Cronet/TTNetVersion:61c46069 2026-11-11 QuicVersion:11b0c8c6 2026-10-27',
    'webcast_sdk_version': '4740',
    'effect_sdk_version': '22.9.0',
    'header_sdk_version': 'v05.03.05-ov-android',
    'media_sdk_version': '7.33.1.28200',
    'applog_git_hash': '2830775',
    'applog_sdk_version': '2.5.14.9',
    'applog_sdk_version_code': 205140990,
    'oec_cs_sdk_version': 'v10.03.08-ov-android_V37',
    'oec_vc_sdk_version': '3.2.4.i18n',
    'bdturing_sdk_version': '2.4.4.i18n',
}
BUILTIN_IOS = {'app_version': '46.5.0', 'webcast_sdk_version': '4560', 'header_sdk_version': 'v05.02.09-ov-iOS'}

# Releases earlier GUI builds used as defaults; profiles on them follow the API.
_EARLIER_ANDROID = (
    {'app_version': '47.1.4', 'manifest_version_code': '2024701040', 'ttnet_version': '4.2.243.64-tiktok',
     'cronet_version': 'eeeffe19_2026-08-31', 'header_sdk_version': 'v05.03.01-ov-android'},
    {'app_version': '47.9.3', 'manifest_version_code': '2024709030', 'ttnet_version': '4.2.243.66-tiktok',
     'cronet_version': '093e42e6_2026-09-28', 'webcast_sdk_version': '4700',
     'header_sdk_version': 'v05.03.04-ov-android'},
    {'app_version': '48.2.4', 'manifest_version_code': '2024802040', 'update_version_code': '2024802040',
     'version_code': '480204', 'ttnet_version': '4.2.243.68-tiktok', 'cronet_version': '61c46069_2026-11-11',
     'webcast_sdk_version': '4730', 'effect_sdk_version': '22.8.0', 'header_sdk_version': 'v05.03.05-ov-android',
     'media_sdk_version': '7.33.0.82300', 'applog_git_hash': '2830775', 'applog_sdk_version': '2.5.14.9',
     'applog_sdk_version_code': 205140990, 'oec_cs_sdk_version': 'v10.03.06-ov-android_V37'},
)
_EARLIER_APPLOG = ('43cd1bf', '2.5.14.6', 205140690)
_FILE = 'client_versions.json'
_STRING_KEYS = ('app_version', 'version_code', 'manifest_version_code', 'update_version_code', 'ttnet_version',
                'cronet_version', 'cronet_user_agent', 'webcast_sdk_version', 'effect_sdk_version',
                'header_sdk_version', 'media_sdk_version', 'applog_git_hash', 'applog_sdk_version',
                'oec_cs_sdk_version', 'oec_vc_sdk_version', 'bdturing_sdk_version')

_lock = threading.Lock()
_state = None


def _path():
    return os.path.join(user_data_dir(), _FILE)


def _valid_android(value):
    if not isinstance(value, dict) or not re.fullmatch(r'[0-9]+(?:\.[0-9]+){2}', str(value.get('app_version', ''))):
        return None
    if not str(value.get('manifest_version_code', '')).isdecimal():
        return None
    result = {key: str(value[key]) for key in _STRING_KEYS if isinstance(value.get(key), (str, int))
              and not isinstance(value.get(key), bool) and len(str(value[key])) <= 200}
    code = value.get('applog_sdk_version_code')
    if isinstance(code, int) and not isinstance(code, bool) and 0 < code < 1 << 31:
        result['applog_sdk_version_code'] = code
    return result


def _load():
    global _state
    if _state is None:
        state = {'android': dict(BUILTIN_ANDROID), 'history': []}
        try:
            with open(_path(), encoding='utf-8') as file:
                saved = json.load(file)
            android = _valid_android(saved.get('android')) if isinstance(saved, dict) else None
            if android:
                state['android'] = {**BUILTIN_ANDROID, **android}
            history = saved.get('history') if isinstance(saved, dict) else None
            if isinstance(history, list):
                state['history'] = [entry for entry in map(_valid_android, history) if entry][-10:]
        except (OSError, ValueError):
            pass
        _state = state
    return _state


def android_release():
    """The current Android release: the API's latest, else the built-in one."""
    with _lock:
        return copy.deepcopy(_load()['android'])


def earlier_android_releases():
    """Releases published before the current one, newest last."""
    with _lock:
        state = _load()
        known = list(_EARLIER_ANDROID)
        if state['android']['app_version'] != BUILTIN_ANDROID['app_version']:
            known.append(dict(BUILTIN_ANDROID))
        known.extend(state['history'])
        return [copy.deepcopy(entry) for entry in known if entry['app_version'] != state['android']['app_version']]


def record_published(value):
    """Adopt ``client_versions`` from a signing response; True when it changed."""
    if not isinstance(value, dict) or value.get('schema') != SCHEMA:
        return False
    android = _valid_android(value.get('android'))
    if not android:
        return False
    with _lock:
        state = _load()
        merged = {**BUILTIN_ANDROID, **android}
        if merged == state['android']:
            return False
        if state['android']['app_version'] != merged['app_version']:
            state['history'] = (state['history'] + [state['android']])[-10:]
        state['android'] = merged
        try:
            os.makedirs(os.path.dirname(_path()), exist_ok=True)
            temporary = _path() + '.tmp'
            with open(temporary, 'w', encoding='utf-8') as file:
                json.dump({'schema': SCHEMA, 'android': merged, 'history': state['history']}, file, indent=1)
            os.replace(temporary, _path())
        except OSError:
            pass   # Still used for this session.
        return True


def webcast_sdk_version(app_version):
    for release in [android_release()] + earlier_android_releases():
        if release.get('app_version') == app_version and release.get('webcast_sdk_version'):
            return release['webcast_sdk_version']
    return {'48.0.4': '4710'}.get(app_version, '')


def applog_values(app_version):
    """(git_hash, sdk_version, sdk_version_code) of the AppLog SDK in that app build."""
    for release in [android_release()] + earlier_android_releases():
        if release.get('app_version') == app_version and release.get('applog_git_hash'):
            return (release['applog_git_hash'], release['applog_sdk_version'],
                    int(release['applog_sdk_version_code']))
    return _EARLIER_APPLOG


def cronet_user_agent(manifest_version_code, os_version, model, build_id=None):
    """The app's Cronet user agent, as TTNet sends it."""
    release = android_release()
    return (f'com.zhiliaoapp.musically/{manifest_version_code} (Linux; U; Android {os_version}; en; {model}; '
            f'Build/{build_id or "UP1A.231005.007"}; {release["cronet_user_agent"]})')


def _reset_for_tests():
    global _state
    with _lock:
        _state = None
