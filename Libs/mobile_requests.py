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
