"""Desktop eligibility defaults and authentication errors; no real user data/network."""
import contextlib
import unittest
from unittest.mock import Mock, patch

from Libs.mobile_dual_layout import studio_dual_layout_info, dual_layout_info
from tests import test_client_modes as modes

gui = modes.gui


def scene(value=True):
    return {'status_code': 0, 'data': {'allow_multi_stream': value}}


def threshold(**flags):
    return {'status_code': 0, 'data': flags}


class StudioThresholdTests(unittest.TestCase):
    def test_only_two_explicit_negative_flags_add_a_threshold_lock(self):
        for flags in ({}, {'allowed': True}, {'allowed': False},
                      {'dual_canvas_used': False}, {'allowed': None, 'dual_canvas_used': False},
                      {'allowed': False, 'dual_canvas_used': None},
                      {'allowed': True, 'dual_canvas_used': False},
                      {'allowed': False, 'dual_canvas_used': True}):
            with self.subTest(flags=flags):
                self.assertTrue(studio_dual_layout_info(scene(), threshold(**flags))['dual_layout_unlocked'])
        result = studio_dual_layout_info(scene(), threshold(
            allowed=False, dual_canvas_used=False, days_to_reach=2))
        self.assertFalse(result['dual_layout_unlocked'])
        self.assertEqual(result['dual_days_to_reach'], 2)

    def test_threshold_failure_does_not_revoke_scene_permission(self):
        for value in (None, {}, {'status_code': 5, 'data': {'allowed': False, 'dual_canvas_used': False}},
                      {'status_code': 0, 'data': None}):
            with self.subTest(value=value):
                self.assertTrue(studio_dual_layout_info(scene(), value)['dual_layout_unlocked'])

    def test_missing_failed_or_negative_scene_permission_never_grants_dual(self):
        for value in (None, {}, scene(False), scene('false'),
                      {'status_code': 5, 'data': {'allow_multi_stream': True}}):
            with self.subTest(value=value):
                self.assertFalse(studio_dual_layout_info(value, threshold(allowed=True))['dual_layout_unlocked'])
        self.assertIsNone(studio_dual_layout_info(None, None)['allow_multi_stream_scene1'])

    def test_android_retains_its_stricter_verified_gate(self):
        self.assertFalse(dual_layout_info(scene(), None)['dual_layout_unlocked'])
        self.assertFalse(dual_layout_info(scene(), threshold())['dual_layout_unlocked'])
        self.assertTrue(dual_layout_info(scene(), threshold(allowed=True))['dual_layout_unlocked'])

    def test_server_disabling_sensitive_restrictions_removes_threshold_lock(self):
        settings = threshold(sensitive_restricted_config={'enable': False})
        locked = threshold(allowed=False, dual_canvas_used=False, days_to_reach=1)
        self.assertTrue(studio_dual_layout_info(scene(), locked,
                        settings_payload=settings)['dual_layout_unlocked'])
        self.assertFalse(studio_dual_layout_info(scene(False), locked,
                         settings_payload=settings)['dual_layout_unlocked'])

    def test_source_whitelist_exemption_removes_threshold_lock(self):
        access = threshold(in_list={'source_access_whitelist': True})
        locked = threshold(allowed=False, dual_canvas_used=False)
        self.assertTrue(studio_dual_layout_info(scene(), locked,
                        access_payload=access)['dual_layout_unlocked'])
        self.assertFalse(studio_dual_layout_info(scene(False), locked,
                         access_payload=access)['dual_layout_unlocked'])

    def test_failed_settings_or_access_response_cannot_create_an_exemption(self):
        locked = threshold(allowed=False, dual_canvas_used=False)
        for settings, access in ((None, None),
                ({'status_code': 5, 'data': {'sensitive_restricted_config': {'enable': False}}}, None),
                (threshold(sensitive_restricted_config={'enable': True}),
                 threshold(in_list={'source_access_whitelist': False})),
                (None, {'status_code': 5, 'data': {'in_list': {'source_access_whitelist': True}}})):
            with self.subTest(settings=settings, access=access):
                self.assertFalse(studio_dual_layout_info(scene(), locked,
                                 settings_payload=settings, access_payload=access)['dual_layout_unlocked'])

    def test_flags_are_normalized_before_the_gui_uses_them(self):
        self.assertFalse(studio_dual_layout_info(scene('false'), None)['allow_multi_stream_scene1'])
        self.assertFalse(studio_dual_layout_info(scene('true'), threshold(
            allowed='false', dual_canvas_used='0'))['dual_layout_unlocked'])
        self.assertTrue(studio_dual_layout_info(scene('true'), threshold(
            allowed='1', dual_canvas_used='false'))['dual_layout_unlocked'])


class GameCatalogTests(unittest.TestCase):
    def test_catalog_sends_current_studio_sdk_version(self):
        with patch.object(gui, 'resolve_webcast_base_url', return_value='https://webcast.test/'), \
             patch.object(gui, 'build_common_headers', return_value={}), \
             patch.object(gui, 'fetch_live_studio_latest_version', return_value='1.41.2'), \
             patch.object(gui, '_http_get') as request:
            request.return_value.headers = {}
            request.return_value.json.return_value = {'data': {'game_tag_list': [{'id': 1, 'show_name': 'Game'}]}}
            self.assertEqual(gui.fetch_game_tags(), {1: 'Game'})
            self.assertEqual(request.call_args.args, ('https://webcast.test/webcast/room/hashtag/list/',))
            self.assertEqual(request.call_args.kwargs['params'], {'webcast_sdk_version': '1412'})


class DesktopAccountTests(unittest.TestCase):
    setUpClass = classmethod(modes.ModeTests.setUpClass.__func__)
    setUp = modes.ModeTests.setUp
    window = modes.ModeTests.window

    @contextlib.contextmanager
    def stream(self):
        with gui.Stream(cookies_path=self.cookies, device_type='pc', device_profile={
                'device_id': '333', 'install_id': '444'}) as stream, \
             patch.object(stream, 'getServerUrl', return_value='https://example.invalid/'), \
             patch.object(stream, 'getLiveStudioLatestVersion', return_value='1.40.2'), \
             patch.object(stream, '_ensure_region_context'), \
             patch.object(stream, '_signed_post_form', side_effect=lambda url, **options: stream._signed_get_json(
                 url, params=options['params'])), \
             patch.object(stream, '_signed_post_json', return_value=threshold(
                 in_list={'source_access_whitelist': False})), \
             patch.object(gui, 'build_endpoint', return_value='https://example.invalid/passport/account/info/v2/'):
            yield stream

    @staticmethod
    def responses(*, allow=True, threshold_response=None):
        return [
            {'message': 'success', 'data': {'user_id_str': '99', 'username': 'fixture'}},
            {'status_code': 0, 'data': {}},
            {'status_code': 0, 'data': {'has_live_studio_login': True}},
            scene(allow),
            threshold_response,
        ]

    def test_expired_passport_session_stops_before_capability_requests(self):
        for code in (13, '13'):
            with self.stream() as stream, patch.object(stream, '_signed_get_json', return_value={
                    'message': 'error', 'data': {'error_code': code}}) as request:
                with self.assertRaisesRegex(gui.WebcastError, 'session expired') as caught:
                    stream.getAccountInfo('333', '444')
                self.assertEqual(caught.exception.status_code, 13)
                self.assertEqual(request.call_count, 1)

    def test_unidentified_account_never_becomes_a_restricted_profile(self):
        with self.stream() as stream, patch.object(stream, '_signed_get_json', return_value={
                'message': 'success', 'data': {}}) as request:
            with self.assertRaisesRegex(RuntimeError, 'Cannot identify'):
                stream.getAccountInfo('333', '444')
            self.assertEqual(request.call_count, 1)

    def test_permission_endpoint_errors_are_reported_instead_of_false_access(self):
        for index in (1, 2, 3):
            responses = self.responses()
            responses[index] = {'status_code': 20003, 'data': {'prompts': 'Please login first'}}
            with self.subTest(endpoint=index), self.stream() as stream, \
                 patch.object(stream, '_signed_get_json', side_effect=responses) as request:
                with self.assertRaises(gui.WebcastError) as caught:
                    stream.getAccountInfo('333', '444')
                self.assertEqual(caught.exception.status_code, 20003)
                self.assertEqual(request.call_count, index + 1)

    def test_pc_account_result_matches_studio_when_threshold_is_unavailable(self):
        for response in (None, threshold(), threshold(allowed=False), RuntimeError('offline'),
                         {'status_code': 5, 'data': {}}):
            with self.subTest(response=response), self.stream() as stream, \
                 patch.object(stream, '_signed_get_json', side_effect=self.responses(threshold_response=response)):
                info = stream.getAccountInfo('333', '444')
                self.assertTrue(info['can_go_live'])
                self.assertTrue(info['dual_layout_unlocked'])
                self.assertIs(info['allow_multi_stream_scene1'], True)

    def test_explicit_threshold_lock_and_scene_denial_are_preserved(self):
        for allow, response in ((True, threshold(allowed=False, dual_canvas_used=False)),
                                (False, threshold(allowed=True))):
            with self.subTest(allow=allow), self.stream() as stream, \
                 patch.object(stream, '_signed_get_json', side_effect=self.responses(
                     allow=allow, threshold_response=response)):
                self.assertFalse(stream.getAccountInfo('333', '444')['dual_layout_unlocked'])

    def test_account_uses_studio_settings_before_applying_threshold_lock(self):
        responses = self.responses(threshold_response=threshold(
            allowed=False, dual_canvas_used=False, days_to_reach=1))
        responses.append(threshold(sensitive_restricted_config={'enable': False}))
        with self.stream() as stream, patch.object(stream, '_signed_get_json', side_effect=responses) as get:
            info = stream.getAccountInfo('333', '444')
            self.assertTrue(info['dual_layout_unlocked'])
            self.assertTrue(get.call_args.args[0].endswith('/webcast/game/studio/setting/'))
            self.assertTrue(all(call.kwargs['params']['webcast_sdk_version'] == '1402'
                                for call in get.call_args_list))
            stream._signed_post_json.assert_not_called()
            w = self.window()
            w.dual_layout_output.setToolTip('Old new-user restriction')
            w.apply_account_info(info)
            self.assertTrue(w.dual_layout_supported)
            self.assertTrue(w.dual_layout_checkbox.isEnabled())
            self.assertNotIn('new-user restriction', w.dual_layout_output.toolTip())

    def test_account_checks_source_exemption_when_restrictions_are_enabled(self):
        responses = self.responses(threshold_response=threshold(allowed=False, dual_canvas_used=False))
        responses.append(threshold(sensitive_restricted_config={'enable': True}))
        with self.stream() as stream, patch.object(stream, '_signed_get_json', side_effect=responses):
            stream._signed_post_json.return_value = threshold(in_list={'source_access_whitelist': True})
            self.assertTrue(stream.getAccountInfo('333', '444')['dual_layout_unlocked'])
            request = stream._signed_post_json.call_args
            self.assertTrue(request.args[0].endswith('/webcast/game/basic/list_check/'))
            self.assertEqual(request.kwargs['payload'], {'item_name': ['source_access_whitelist']})

    def test_studio_violation_list_uses_current_sdk_version(self):
        with self.stream() as stream, patch.object(stream, 'getLiveStudioLatestVersion', return_value='1.41.2'), \
             patch.object(stream, '_signed_get_json', return_value={'status_code': 0, 'data': {}}) as get:
            for kind in (0, 1):
                stream.getEcoViolationList('333', '444', violation_list_type=kind)
                self.assertEqual(get.call_args.kwargs['params'], {
                    'aid': '8311', 'device_id': '333', 'iid': '444', 'violation_list_type': str(kind),
                    'webcast_sdk_version': '1412'})

    def test_failed_gui_refresh_clears_a_previous_capability_result(self):
        w = self.window()
        for previous in (True, False):
            w.dual_layout_supported = previous
            w.devices[w.device_type]['dual_layout_supported'] = previous
            w.handle_account_info_error('')
            self.assertIsNone(w.dual_layout_supported)
            self.assertIsNone(w.devices[w.device_type]['dual_layout_supported'])
            self.assertEqual(w.dual_layout_output.text(), 'Unknown')
            self.assertFalse(w.dual_layout_checkbox.isEnabled())


if __name__ == '__main__':
    unittest.main()
