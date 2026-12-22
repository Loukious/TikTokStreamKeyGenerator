import ctypes
import json
import hashlib
import random
import uuid
from urllib.parse import quote

import requests
try:
    from curl_cffi import requests as curl_requests
except Exception:
    curl_requests = None

from .log_encrypt_codec import DEFAULT_LOG_ENCRYPT_KEY, log_encrypt
from .mobile_device_gen import _system_zone, register_mobile_device_identifiers
from .studio_release import fetch_live_studio_latest_version, studio_webcast_sdk_version
from .domain_routing import (
    attach_webcast_ntp_t0,
    build_common_headers,
    build_endpoint,
    build_live_studio_browser_version,
    update_ntp_from_response,
)


def _new_http_session():
    if curl_requests is not None:
        return curl_requests.Session(impersonate="chrome", default_headers=False)
    return requests.session()


DEVICE_REGISTER_PATH = "/service/2/desktop/device_register/"
APP_ALERT_CHECK_PATH = "/service/2/app_alert_check/"

# Random values in the form LIVE Studio gets from WMIC, lowercased; nothing is read from this
# PC. System maker and product name as these boards' firmware reports them
# (linux-hardware.org DMI probes).
DESKTOP_SYSTEMS = (
    ("gigabyte technology co., ltd.", "b450 aorus elite"),
    ("gigabyte technology co., ltd.", "b450m aorus elite"),
    ("gigabyte technology co., ltd.", "b550 aorus elite v2"),
    ("micro-star international co., ltd.", "ms-7c56"),
    ("micro-star international co., ltd.", "ms-7c91"),
    ("micro-star international co., ltd.", "ms-7c95"),
)

# Windows releases that include WMIC (10 22H2, 11 22H2 and 23H2). Later ones do not have it.
WINDOWS_OS_VERSIONS = (
    "10.0.19045",
    "10.0.22621",
    "10.0.22631",
)

COMMON_RESOLUTIONS = (
    "1920x1080",
    "2560x1440",
    "1600x900",
    "1366x768",
)

def get_device_register_endpoint(session=None):
    return build_endpoint(
        "log.tiktokv.com",
        DEVICE_REGISTER_PATH,
        session=session,
    )


def generate_private_pc_identifiers(fingerprint):
    """pc_uuid as LIVE Studio joins it (UUID, maker, model, GMT offset, MAC), and the disk serial."""
    pc_uuid = (f"{uuid.uuid4()}{fingerprint.get('manufacturer', '')}{fingerprint['device_model']}"
               f"{fingerprint['time_zone']}{fingerprint['mac']}")
    # Windows reports an NVMe disk's EUI-64; 00-25-38 is Samsung's prefix.
    eui = f"002538{random.getrandbits(40):010x}"
    pc_serial = "_".join(eui[start:start + 4] for start in range(0, 16, 4)) + "."
    return pc_uuid, pc_serial


def _icu_zone_name(zone_id):
    """The zone's current English name from Windows' ICU, which Electron's Date also uses."""
    try:
        icu = ctypes.CDLL("icu")
        icu.ucal_open.restype = ctypes.c_void_p
        icu.ucal_open.argtypes = (ctypes.c_wchar_p, ctypes.c_int32, ctypes.c_char_p, ctypes.c_int,
                                  ctypes.POINTER(ctypes.c_int))
        icu.ucal_inDaylightTime.restype = ctypes.c_int8
        icu.ucal_inDaylightTime.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
        icu.ucal_getTimeZoneDisplayName.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p,
                                                    ctypes.c_wchar_p, ctypes.c_int32,
                                                    ctypes.POINTER(ctypes.c_int))
        icu.ucal_close.argtypes = (ctypes.c_void_p,)
        status = ctypes.c_int(0)
        calendar = icu.ucal_open(zone_id, len(zone_id), b"en_US", 0, ctypes.byref(status))
        if status.value > 0 or not calendar:
            return ""
        try:
            # UCalendarDisplayNameType: UCAL_STANDARD = 0, UCAL_DST = 2.
            kind = 2 if icu.ucal_inDaylightTime(calendar, ctypes.byref(status)) else 0
            name = ctypes.create_unicode_buffer(128)
            icu.ucal_getTimeZoneDisplayName(calendar, kind, b"en_US", name, 128, ctypes.byref(status))
            return "" if status.value > 0 else name.value
        finally:
            icu.ucal_close(calendar)
    except (OSError, AttributeError):
        return ""


def _desktop_zone():
    """This PC's timezone in the forms JavaScript's Date and Intl give it."""
    zone = _system_zone()
    offset = zone["tz_offset"]
    hours, minutes = divmod(abs(offset) // 60, 60)
    sign = "-" if offset < 0 else "+"
    # ICU itself falls back to this form for zones without a name.
    unnamed = f"GMT{sign}{hours:02d}:{minutes:02d}" if offset else "GMT"
    return {
        "timezone_name": zone["timezone_name"],
        "time_zone": f"GMT{sign}{hours:02d}{minutes:02d}",
        "tz_name": _icu_zone_name(zone["timezone_name"]) or unnamed,
        "tz_offset": offset,
    }


def generate_random_mac():
    octets = [random.randint(0, 255) for _ in range(6)]
    octets[0] = (octets[0] | 0x02) & 0xFE
    return ":".join(f"{value:02x}" for value in octets)


def _split_resolution(resolution):
    width, height = resolution.split("x", 1)
    return width, height


def generate_desktop_fingerprint():
    resolution = random.choice(COMMON_RESOLUTIONS)
    screen_width, screen_height = _split_resolution(resolution)
    manufacturer, model = random.choice(DESKTOP_SYSTEMS)
    return {
        "mac": generate_random_mac(),
        "os_version": random.choice(WINDOWS_OS_VERSIONS),
        "manufacturer": manufacturer,
        "device_model": model,
        **_desktop_zone(),
        "resolution": resolution,
        "screen_width": screen_width,
        "screen_height": screen_height,
    }


def _common_query_params(version, browser_version, fingerprint):
    """What LIVE Studio's HTTP client appends to every request while no device is saved."""
    return [
        ("aid", "8311"),
        ("app_name", "tiktok_live_studio"),
        ("device_id", "0"),
        ("install_id", "0"),
        ("channel", "studio"),
        ("version_code", version),
        ("device_platform", "windows"),
        ("timezone_name", fingerprint["timezone_name"]),
        ("screen_width", fingerprint["screen_width"]),
        ("screen_height", fingerprint["screen_height"]),
        ("browser_language", "en-US"),
        ("browser_platform", "Win32"),
        ("browser_name", "Mozilla"),
        ("browser_version", browser_version),
        ("language", "en"),
        ("app_language", "en"),
        ("webcast_language", "en"),
        ("webcast_sdk_version", studio_webcast_sdk_version(version)),
        ("live_mode", "6"),
    ]


def _studio_url(endpoint, own_params, common_params):
    """Join the URL as LIVE Studio does.

    The app writes its own parameters unescaped (pc_uuid keeps a literal "+"; only its spaces
    become %20), and axios encodes the common ones, with "+" for a space.
    """
    own = "&".join(f"{key}={quote(str(value), safe='+:,')}" for key, value in own_params)
    common = "&".join(f"{key}={quote(str(value), safe=chr(39) + '!()*:$,').replace('%20', '+')}"
                      for key, value in common_params)
    return f"{endpoint}?{own}&{common}"


def _build_device_register_query_params(version, pc_uuid, pc_serial, fingerprint):
    return [
        ("aid", "8311"),
        ("channel", "studio"),
        ("os", "Windows"),
        ("os_version", fingerprint["os_version"]),
        ("device_type", "windows"),
        ("device_platform", "windows"),
        ("version_code", version),
        ("pc_uuid", pc_uuid),
        ("pc_serial", pc_serial),
    ]


def _build_app_alert_check_query_params(version, device_id, install_id, pc_uuid, pc_serial):
    return [
        ("aid", "8311"),
        ("app_name", "tiktok_live_studio"),
        ("channel", "studio"),
        ("device_id", device_id),
        ("iid", install_id),
        ("os", "Windows"),
        ("device_platform", "windows"),
        ("version_code", version),
        ("pc_uuid", pc_uuid),
        ("pc_serial", pc_serial),
    ]


def _build_device_register_payload(version, pc_uuid, pc_serial, fingerprint):
    return {
        "header": {
            "device_id": 0,
            "install_id": 0,
            "os": "Windows",
            "device_platform": "windows",
            "sdk_version": "1.0.2",
            "aid": "8311",
            "mc": fingerprint["mac"],
            "channel": "studio",
            "package": "tiktok_live_studio",
            "language": "en-US",
            "app_version": version,
            "os_version": fingerprint["os_version"],
            "device_model": fingerprint["device_model"],
            "time_zone": fingerprint["time_zone"],
            "tz_name": fingerprint["tz_name"],
            "tz_offset": fingerprint["tz_offset"],
            "resolution": fingerprint["resolution"],
            "app_region": "",
            "app_language": "",
            "display_name": "tiktok_live_studio",
            "pc_uuid": pc_uuid,
            "pc_serial": pc_serial,
        },
        "_gen_time": 0,
        "magic_tag": "ss_app_log",
    }


def _post_studio(client, url, body, timeout):
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "user-agent": "TTNetwork PC",
        "accept-encoding": "gzip, deflate",
        "x-ss-dp": "8311",
        "sdk_aid": "8311",
        "x-ss-stub": hashlib.md5(body).hexdigest(),
    }
    t0_ms = attach_webcast_ntp_t0(headers)
    response = client.post(url, headers=headers, data=body, timeout=timeout)
    update_ntp_from_response(t0_ms, response)
    response.raise_for_status()
    return response.json()


def register_desktop_device_identifiers(session=None, timeout=25, *, device_profile=None, return_profile=False):
    close_session = session is None
    client = session if session is not None else _new_http_session()
    try:
        client.headers.update(build_common_headers(client))

        version = fetch_live_studio_latest_version()
        saved = device_profile or {}
        fingerprint = saved.get('fingerprint') or generate_desktop_fingerprint()
        identifiers = saved.get('identifiers') or {}
        if identifiers.get('pc_uuid') and identifiers.get('pc_serial'):
            pc_uuid, pc_serial = identifiers['pc_uuid'], identifiers['pc_serial']
        else:
            pc_uuid, pc_serial = generate_private_pc_identifiers(fingerprint)
        browser_version = build_live_studio_browser_version(version)
        common = _common_query_params(version, browser_version, fingerprint)

        payload = _build_device_register_payload(version, pc_uuid, pc_serial, fingerprint)
        payload_text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        encrypted_payload = log_encrypt(
            payload_text,
            magic_number=29795,
            version=3,
            sub_version=3,
            key=DEFAULT_LOG_ENCRYPT_KEY,
        )
        response_data = _post_studio(client, _studio_url(
            get_device_register_endpoint(client),
            _build_device_register_query_params(version, pc_uuid, pc_serial, fingerprint),
            common), encrypted_payload, timeout)
        source = response_data.get("data", response_data)
        device_id = str(source.get("device_id_str") or source.get("device_id") or "").strip()
        install_id = str(source.get("install_id_str") or source.get("install_id") or "").strip()

        if not device_id or device_id == "0" or not install_id or install_id == "0":
            raise RuntimeError(f"Device registration failed: {response_data}")

        # LIVE Studio activates the new installation right away. The IDs are already
        # issued, so a failure here does not lose them.
        try:
            _post_studio(client, _studio_url(
                build_endpoint("log.tiktokv.com", APP_ALERT_CHECK_PATH, session=client),
                _build_app_alert_check_query_params(version, device_id, install_id, pc_uuid, pc_serial),
                common), b"{}", timeout)
        except Exception as exc:
            print(f"LIVE Studio activation check failed: {type(exc).__name__}")

        if return_profile:
            return {'device_id': device_id, 'install_id': install_id, 'aid': '8311',
                    'app_version': version, 'browser_version': browser_version,
                    'identifiers': {'pc_uuid': pc_uuid, 'pc_serial': pc_serial},
                    'fingerprint': fingerprint}
        return device_id, install_id
    finally:
        if close_session:
            client.close()
