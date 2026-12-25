"""Mobile room fields: traced Android requests and traced iOS 46.5.0 camera/gaming profiles.

Camera LIVE supports single or Studio dual canvas. SCREEN_RECORD sets screen_shot,
live_room_mode=4, orientation and game_tag_id; orientation must come from
the Android profile, rather than the desktop dual-layout checkbox.
"""
import time

from Libs.live_settings import LiveSettings
from Libs.client_profiles import mobile_platform

# X.0gFM.LJII maps GameLandScapeOrientationChannel to 2 when true, else 1;
# X.0gEE.LIZIZ sends that value as the screen-record orientation.
def java_hashmap_order(fields):
    """The fields in a Java HashMap's iteration order, the order TikTok's Android forms are sent in.

    The app fills a HashMap and sends its entries; that order depends only on the keys (String.hashCode,
    HashMap's table size), with insertion order within a bucket. Checked against the app's own ping form.
    """
    def java_hash(text):
        value = 0
        for char in text:
            value = (31 * value + ord(char)) & 0xffffffff
        return value
    keys = list(fields)
    size = 16
    while len(keys) > size * 3 // 4:
        size *= 2
    position = {key: index for index, key in enumerate(keys)}
    bucket = {key: (java_hash(key) ^ (java_hash(key) >> 16)) & (size - 1) for key in keys}
    return {key: fields[key] for key in sorted(keys, key=lambda key: (bucket[key], position[key]))}


def new_go_live_session_id(now_ms=None):
    """The app's go-live session ID (C0gD0): "goLiveSession_<uuid>_<ms>_<0..99>", made when going live."""
    import secrets
    import uuid
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    return f'goLiveSession_{uuid.uuid4()}_{now_ms}_{secrets.randbelow(100)}'


def anchor_ping_form(*, room_id, stream_id, status, go_live_session_id, now_ms=None):
    """TikTok 48.3.3's HTTP anchor ping (start and finish): its fields, values and HashMap order."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    fields = {'room_id': str(room_id), 'status': str(status), 'stream_id': str(stream_id),
              # reason_no 1 = ended by the anchor (the finish's default); bit_rate is 0 without push stats.
              'reason_no': '1' if str(status) == '4' else '0', 'bit_rate': '0', 'report_mode': '0',
              'request_time_ms': str(now_ms)}
    if go_live_session_id:
        fields['go_live_session_id'] = go_live_session_id
    return java_hashmap_order(fields)


MOBILE_BROADCAST_MODES = (('Camera LIVE', 'video'), ('Mobile gaming (screen capture)', 'screen_record'))
MOBILE_ORIENTATIONS = (('Portrait', '1'), ('Landscape', '2'))


def create_room_form(record, *, title, hashtag_id, game_tag_id='0', gen_replay=True,
                     age_restricted=False, cover_uri='', multi_stream_scene=False, multi_stream_source=1,
                     allow_gifts=True, allow_comments=True, content_disclosure='off',
                     filter_comments=True, subscriber_only_chat=False, star_comments=None,
                     filter_spam=True, filter_flagged=False, review_flagged=False):
    ios = mobile_platform(record) != 'android'
    if ios and multi_stream_scene:
        raise ValueError('iOS supports single-canvas LIVE only.')
    settings = LiveSettings(allow_gifts, allow_comments, content_disclosure,
                           filter_comments, subscriber_only_chat, star_comments,
                           filter_spam, filter_flagged, review_flagged)
    if multi_stream_scene and record.get('broadcast_type', 'video') != 'video':
        raise ValueError('Android Dual Layout requires Camera LIVE; screen capture uses a single canvas.')
    if multi_stream_scene and str(multi_stream_source) != '1':
        raise ValueError('Android Dual Layout requires multi_stream_source=1')
    form = {
        'title': title, 'cover_uri': cover_uri, 'hashtag_id': str(hashtag_id),
        'gen_replay': str(bool(gen_replay)).lower(),
        'age_restricted': '4' if age_restricted else '0',
        'live_agreement': '0', 'game': '', 'tags': '',
        'has_commerce_goods': 'false', 'deco_list': '',
        'hold_living_room': '1', 'create_source': '0',
        'timestamp': str(int(time.time() * 1000)),
    }
    form.update({k: str(v) for k, v in record.get('create_params', {}).items()})
    if record.get('broadcast_type', 'video') == 'screen_record':
        orientation = record.get('orientation')
        if orientation is None or not str(orientation).isdigit():
            raise ValueError('Screen capture requires the orientation value from your mobile request.')
        if ios and str(orientation) not in ('1', '2'):
            raise ValueError('iOS gaming orientation must be Portrait (1) or Landscape (2).')
        form.update(screen_shot='1', orientation=str(orientation), game_tag_id=str(game_tag_id))
        if ios:
            # The iOS guide model supplies orientation as an extra parameter;
            # the Android screen-record room mode is absent from this path.
            form.pop('live_room_mode', None)
        else:
            form['live_room_mode'] = '4'
    else:
        for key in ('screen_shot', 'live_room_mode', 'orientation', 'game_tag_id'):
            form.pop(key, None)
    # Imported extras cannot select Studio mode; only the explicit dual option can.
    for key in ('live_studio', 'multi_stream_scene', 'multi_stream_source',
                'close_room_when_close_stream', 'chat_l2', 'rtc_net_enabled'):
        form.pop(key, None)
    form.update(title=title, hashtag_id=str(hashtag_id), cover_uri=cover_uri,
                gen_replay=str(bool(gen_replay)).lower(),
                age_restricted='4' if age_restricted else '0')
    # Explicit startup choices take precedence over imported request extras.
    for key in ('star_comment_switch', 'grant_group', 'grant_level', 'star_comment_qualification'):
        form.pop(key, None)
    form.update(settings.room_fields('mobile'))
    if multi_stream_scene:
        form.pop('live_mode', None)
        form.update(live_studio='1', multi_stream_scene='1', multi_stream_source='1')
    if ios:
        now_ms = time.time_ns() / 1_000_000
        form.update(live_agreement='1',
                    live_type_str='screen_share' if record.get('broadcast_type') == 'screen_record' else 'video_live',
                    timestamp=f'{now_ms:.6f}', expected_start_time=str(int(now_ms)))
        form.pop('live_mode', None)
        return form
    # Android builds the create form in a HashMap too.
    return java_hashmap_order(form)


def decode_protobuf_status_response(body):
    """A LIVE API reply in protobuf (asked for with response-format: protobuf), as the JSON reply's shape.

    The envelope (Android's ProtoResponse, the same server): 1 header {1 status_code, 2/3/4/6 strings, 5 now},
    2 body. The body is UpdateStatusResponse {1 data {1 end_reason, 2 status_not_match, 3 go_live_distribution}},
    what ping/anchor and stream_status answer. Which header string is the error message is not established;
    the first non-empty one is used as data.message on an error.
    """
    from Libs.live_chat import fields

    def first(record, key, default=None):
        values = record.get(key)
        return values[-1] if values else default

    envelope = fields(bytes(body or b''))
    header_raw = first(envelope, 1)
    if not isinstance(header_raw, (bytes, bytearray)):
        raise ValueError('protobuf reply has no header')
    header = fields(bytes(header_raw))
    status = first(header, 1)
    if not isinstance(status, int):
        raise ValueError('protobuf reply has no status code')
    if status >= 1 << 63:
        status -= 1 << 64
    result = {'status_code': status, 'extra': {'now': first(header, 5, 0)}, 'data': {}}
    inner = first(envelope, 2, b'')
    if isinstance(inner, (bytes, bytearray)) and inner:
        data_raw = first(fields(bytes(inner)), 1, b'')
        if isinstance(data_raw, (bytes, bytearray)):
            data = fields(bytes(data_raw))
            for number, name in ((1, 'end_reason'), (2, 'status_not_match'), (3, 'go_live_distribution')):
                if isinstance(first(data, number), int):
                    result['data'][name] = first(data, number)
    if status != 0:
        for number in (2, 3, 4, 6):
            text = first(header, number, b'')
            if isinstance(text, (bytes, bytearray)) and text:
                result['data']['message'] = bytes(text).decode('utf-8', errors='replace')
                break
    return result


def ios_status_form(fields):
    """A TikTok iOS LIVE POST form (HTSLiveApiRequest): its keys sorted, AFNetworking-style percent escaping
    (unreserved characters, '/' and '?' stay)."""
    from urllib.parse import quote
    return '&'.join(f'{key}={quote(str(value), safe="-._~/?")}' for key, value in sorted(fields.items())).encode()
