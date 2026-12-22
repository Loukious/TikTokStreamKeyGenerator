"""Prepare independent desktop/mobile installations without hardware forms."""
import copy

from .client_profiles import mobile_record_defaults, mobile_platform, switch_mobile_platform
from .device_gen import generate_desktop_fingerprint, generate_private_pc_identifiers
from .mobile_device_gen import complete_mobile_device_profile


def has_registered_ids(record):
    for key in ('device_id', 'install_id'):
        value = str(record.get(key) or '')
        if not value.isascii() or not value.isdigit() or int(value) <= 0:
            return False
    return True


def prepare_device_profiles(records, region=''):
    """Generate missing local fields; never rotate an existing installation.

    A newly created mobile device takes ``region`` (the region box), else this PC's locale.
    """
    result = copy.deepcopy(records)
    pc = result.setdefault('pc', {})
    fingerprint = pc.get('fingerprint', {})
    identifiers = pc.get('identifiers', {})
    if not isinstance(fingerprint, dict) or not isinstance(identifiers, dict):
        raise ValueError('PC fingerprint and identifiers must be objects')
    pc['fingerprint'] = {**generate_desktop_fingerprint(),
                         **{k: v for k, v in fingerprint.items() if v not in ('', None)}}
    generated_uuid, generated_serial = generate_private_pc_identifiers(pc['fingerprint'])
    pc['identifiers'] = {'pc_uuid': generated_uuid, 'pc_serial': generated_serial,
                         **{k: v for k, v in identifiers.items() if v not in ('', None)}}
    mobile = result.get('mobile', {})
    if mobile_platform(mobile) != 'android':
        # Migrate the earlier compatibility-only iOS selection: those IDs and
        # hardware belonged to Android, so retain them in the Android slot.
        if mobile.get('identifiers', {}).get('android_id') and mobile.get('identity_platform') != 'ios':
            platform = mobile_platform(mobile)
            mobile = {**mobile, 'mobile_platform': 'android'}
            mobile = switch_mobile_platform(mobile, platform)
        result['mobile'] = mobile_record_defaults(mobile)
    else:
        result['mobile'] = mobile_record_defaults(complete_mobile_device_profile(mobile, region))
    return result
