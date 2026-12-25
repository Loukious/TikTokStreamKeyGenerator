"""Route signatures without bundling development algorithms in releases."""
import base64
import importlib
import os
import sys

from Libs.client_profiles import IOS_SDK_VERSION, mobile_record_defaults, signing_implementation


def is_development():
    packaged = bool(getattr(sys, 'frozen', False) or globals().get('__compiled__'))
    mode = os.environ.get('TIKTOK_SIGNER_MODE', 'api').lower()
    if mode not in ('dev', 'api'):
        raise ValueError('TIKTOK_SIGNER_MODE must be dev or api')
    if packaged and mode == 'dev':
        raise RuntimeError('Development signers are unavailable in production builds.')
    return mode == 'dev'


def _local_mobile(record):
    return importlib.import_module('DevTools.mobile_signers').mobile_signer(record)


def validate_mobile(record, *, frame_signing=True):
    if not record.get('device_id') or not record.get('install_id'):
        raise ValueError('Enter the mobile device and install IDs in Device settings.')
    if is_development():
        record = mobile_record_defaults(record)
        signer = _local_mobile(record)
        if frame_signing:
            signer.frame_sign({'aid': str(record.get('aid', '1233')),
                               'did': record['device_id'], 'uid': '', 'roomid': '',
                               'frametype': '2', 'timestamp': '1700000000'},
                              **_local_frame_options(record))
    else:
        from Libs.signers import mobile_api_ready
        mobile_api_ready()


def _local_frame_options(record):
    context = record.get('frame_sdk', {})
    if signing_implementation('mobile', record) == 'ios':
        if context.get('sdk_version', IOS_SDK_VERSION) != IOS_SDK_VERSION:
            raise ValueError('Unsupported iOS frame SDK version')
        return {k: v for k, v in context.items() if k != 'sdk_version'}
    return {'captured_rule': bool(context.get('captured_rule_1008'))}


def signature_headers_batch(entries, aid='1233', *, device_profile, device_id=None, install_id=None):
    """Sign several Android requests in one signing-API call; entries: [{timestamp, url, headers, body}].

    Each request keeps its own security-SDK state (request index), in order, as separate calls would.
    """
    implementation = signing_implementation('mobile', device_profile)
    if implementation not in ('mobile', 'ios') or len(entries) == 1 or is_development():
        return [signature_headers(entry['timestamp'], aid, implementation='mobile', device_profile=device_profile,
                                  url=entry['url'], headers=entry['headers'], body=entry['body'],
                                  device_id=device_id, install_id=install_id) for entry in entries]
    from Libs import sdk_session
    from Libs.signers import mobile_signature_payload, post_request_signature_items
    if implementation == 'ios':
        device_profile = mobile_record_defaults(device_profile)
    base_context = (device_profile or {}).get('header_sdk')
    payloads = []
    for entry in entries:
        context = base_context
        if implementation == 'mobile' and sdk_session.applies(device_profile):
            user_agent = next((v for k, v in (entry['headers'] or {}).items() if str(k).lower() == 'user-agent'), '')
            sdk_session.ensure(device_profile, user_agent)
            state = sdk_session.next_state(device_profile['device_id'])
            if state is not None:
                context = {**(context or {}), 'sdk_state': state}
        body = entry['body']
        payloads.append(mobile_signature_payload(
            entry['timestamp'], aid, device_id=device_id, url=entry['url'], request_headers=entry['headers'],
            body_base64=base64.b64encode(body).decode() if body is not None else None, install_id=install_id,
            sdk_context=context, implementation=implementation))
    return post_request_signature_items(payloads)


def signature_headers(timestamp, aid='8311', *, implementation='pc', device_profile=None,
                      url=None, headers=None, body=None, install_id=None, sdk_context=None, **kwargs):
    implementation = signing_implementation(implementation, device_profile)
    if implementation == 'ios' and device_profile is not None:
        device_profile = mobile_record_defaults(device_profile)
    if implementation in ('mobile', 'ios'):
        if sdk_context is None:
            sdk_context = (device_profile or {}).get('header_sdk')
        allowed = {'sdk_version', 'argus_fields'}
        if implementation == 'ios':
            allowed.add('os_version')
        if sdk_context is not None and (not isinstance(sdk_context, dict)
                or set(sdk_context) - allowed):
            raise ValueError('Unsupported header SDK context')
    if is_development():
        if implementation in ('mobile', 'ios'):
            context = sdk_context or {}
            version_options = ({'ios_sdk_version': context.get('sdk_version'),
                                'ios_os_version': context.get('os_version', '')}
                               if implementation == 'ios' else
                               {'android_sdk_version': context.get('sdk_version')})
            return _local_mobile(device_profile).signature_headers(
                timestamp, url=url, params=kwargs.get('params'), headers=headers, body=body,
                x_ss_stub=kwargs.get('x_ss_stub'),
                argus_fields=context.get('argus_fields'), **version_options)
        local = importlib.import_module('DevTools.signers')
        return local.TikTokSigners.signature_headers(timestamp, aid, **kwargs)
    from Libs.signers import signature_headers as hosted
    if implementation == 'pc':
        return hosted(timestamp, aid, **kwargs)
    if implementation == 'mobile' and device_profile is not None:
        from Libs import sdk_session
        if sdk_session.applies(device_profile):
            user_agent = next((v for k, v in (headers or {}).items() if str(k).lower() == 'user-agent'), '')
            sdk_session.ensure(device_profile, user_agent)
            state = sdk_session.next_state(device_profile['device_id'])
            if state is not None:
                sdk_context = {**(sdk_context or {}), 'sdk_state': state}
    return hosted(timestamp, aid, implementation=implementation, url=url,
                  request_headers=headers, body_base64=base64.b64encode(body).decode() if body is not None else None,
                  install_id=install_id, sdk_context=sdk_context, **kwargs)


def websocket_signatures(items, *, device_profile):
    """X-Cylons for Android websocket handshakes and uplink frames, in one signer request.

    Each item is {id, url, timestamp[, body]}: the handshake URL with its query, or a frame
    signed with the socket URL without its query and the frame payload as body.
    """
    items = list(items)
    if is_development():
        signer = _local_mobile(device_profile)
        return [{'id': str(item['id']), 'timestamp': int(item['timestamp']),
                 'x-cylons': signer.signature_headers(int(item['timestamp']), url=item['url'],
                                                      body=item.get('body'))['x-cylons']} for item in items]
    from Libs.signers import post_signature_items
    return post_signature_items([
        {'id': str(item['id']), 'url': item['url'], 'timestamp': int(item['timestamp']),
         **({'body_base64': base64.b64encode(item['body']).decode()} if item.get('body') is not None else {})}
        for item in items])


def frame_sign(payload, *, implementation='pc', device_profile=None, **options):
    implementation = signing_implementation(implementation, device_profile)
    if implementation == 'ios' and device_profile is not None:
        device_profile = mobile_record_defaults(device_profile)
    if is_development():
        if implementation in ('mobile', 'ios'):
            return _local_mobile(device_profile).frame_sign(
                payload, **{**_local_frame_options(device_profile), **options})
        return importlib.import_module('DevTools.XFrameSign').frame_sign(payload, **options)
    from Libs.XFrameSign import frame_sign as hosted
    if implementation == 'pc':
        return hosted(payload, **options)
    return hosted(payload, implementation=implementation,
                  sdk_context=(device_profile or {}).get('frame_sdk', {}), **options)


def frame_sign_ticks(template, *, device_profile, mode=None, start_timestamp_ms, step_ms, count, start_index):
    """Pre-sign upcoming mobile timer ticks; see Libs.XFrameSign.frame_sign_mobile_ticks."""
    implementation = signing_implementation('mobile', device_profile)
    device_profile = mobile_record_defaults(device_profile or {})
    if not is_development():
        from Libs.XFrameSign import frame_sign_mobile_ticks
        return frame_sign_mobile_ticks(
            template, implementation=implementation, sdk_context=device_profile.get('frame_sdk', {}),
            mode=mode, start_timestamp_ms=start_timestamp_ms, step_ms=step_ms, count=count,
            start_index=start_index)
    import json
    keys = json.loads(template)
    items = []
    for k in range(int(count)):
        tick_ms = int(start_timestamp_ms) + k * int(step_ms)
        signed = round(tick_ms / 1000) if implementation == 'ios' else tick_ms
        plaintext = json.dumps({**keys, 'timestamp': str(signed), 'index': str(int(start_index) + k)},
                               separators=(',', ':'), ensure_ascii=False)
        options = {} if mode is None else {'mode': int(mode)}
        items.append({'timestamp': tick_ms // 1000, 'timestamp_ms': tick_ms, 'index': int(start_index) + k,
                      'signResult': frame_sign(plaintext, implementation='mobile',
                                               device_profile=device_profile, **options)})
    return items



def prepare_mobile_registration(record, **options):
    """Compatibility import; registration preparation is always local Libs code."""
    from Libs.mobile_device_gen import prepare_mobile_registration as prepare
    return prepare(record, **options)
