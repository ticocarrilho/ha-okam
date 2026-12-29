"""Unit tests for the pure-Python okam protocol package (no hardware required)."""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"))

from okam import adopt as okam_adopt
from okam.cipher import P2PCipher
from okam.commands import OkamClient
from okam.onvif import OnvifPtzClient, _wsse_header
from okam.qr import build_wifi_qr_payload, normalize_bssid
from okam.session import Credentials, encode_query, is_ok_result, parse_vars


class TestCipher(unittest.TestCase):
    def test_roundtrip(self) -> None:
        cipher = P2PCipher()
        samples = [
            b"\xf1\x30\x00\x00",
            b"\xf1\xd1\x00\x06\xd1\x07\x00\x01\xaa\xaa",
            b"GET /get_status.cgi?loginuse=admin&loginpas=888888&",
            bytes(range(256)),
        ]
        for plaintext in samples:
            ct = cipher.encrypt(plaintext)
            self.assertNotEqual(ct, plaintext)
            self.assertEqual(cipher.decrypt(ct), plaintext)

    def test_deterministic_discovery_frame(self) -> None:
        c1 = P2PCipher()
        c2 = P2PCipher()
        self.assertEqual(c1.encrypt(b"\xf1\x30\x00\x00"), c2.encrypt(b"\xf1\x30\x00\x00"))


class TestEncodingAndParsing(unittest.TestCase):
    def test_encode_query(self) -> None:
        q = encode_query([("a", "1"), ("b", "hello world"), ("c", "a&b=c")])
        self.assertEqual(q, "a=1&b=hello%20world&c=a%26b%3Dc&")

    def test_parse_vars(self) -> None:
        body = (
            'var result= 0;\n'
            'var deviceid="VE680XXXXXXRDIC";\n'
            'var alarm_motion_armed=1;\n'
            'var ExUserSwitch=1;\n'
        )
        parsed = parse_vars(body)
        self.assertEqual(parsed["result"], "0")
        self.assertEqual(parsed["deviceid"], "VE680XXXXXXRDIC")
        self.assertEqual(parsed["alarm_motion_armed"], "1")
        self.assertEqual(parsed["ExUserSwitch"], "1")

    def test_bw4_result_ok_helper_and_negatives(self) -> None:
        bw4_body = (
            "result= 0;\r\n"
            'var result="ok";\r\n'
            "var support_vuid=1;\r\n"
            'var realdeviceid="VQ1234567ABCD";\r\n'
            'var deviceid="VQ1234567ABCD";\r\n'
            "var support_Plaintext_Pwd=0;\r\n"
        )
        parsed = parse_vars(bw4_body)
        self.assertEqual(parsed["result"], "ok")
        self.assertTrue(is_ok_result(parsed))
        for ok_vars in (
            {"result": "0"},
            {"result": " 0 "},
            {"result": "ok"},
            {"result": " OK "},
        ):
            self.assertTrue(is_ok_result(ok_vars), ok_vars)
        for bad_vars in (
            {"result": "-1"},
            {"result": "-2"},
            {"result": "fail"},
            {"result": "error"},
            {"result": ""},
            {},
        ):
            self.assertFalse(is_ok_result(bad_vars), bad_vars)


class TestOkamClientCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.creds = Credentials(
            host="192.0.2.10",
            owner_password="owner_secret",
            user_id="123456",
            login_token="tok_abc",
            device_password="888888",
        )
        self.client = OkamClient(self.creds)
        self.session = MagicMock()
        self.session.request.return_value = "result=0;"

    def test_auth_shape_uses_device_password_for_pwd(self) -> None:
        self.client.ptz_center(self.session)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "decoder_control.cgi")
        pdict = dict(params)
        self.assertEqual(pdict["loginuse"], "admin")
        self.assertEqual(pdict["loginpas"], "owner_secret")
        self.assertEqual(pdict["user"], "admin")
        self.assertEqual(pdict["pwd"], "888888")
        self.assertEqual(pdict["userId"], "123456")
        self.assertEqual(pdict["command"], "25")

    def test_preset_command_numbers(self) -> None:
        expected = [
            ("set", 1, "30"),
            ("set", 5, "38"),
            ("goto", 1, "31"),
            ("goto", 5, "39"),
            ("delete", 1, "62"),
            ("delete", 5, "66"),
        ]
        for action, idx, cmd_num in expected:
            self.session.request.reset_mock()
            self.client.preset(self.session, action, idx)
            _, params = self.session.request.call_args.args
            self.assertEqual(dict(params)["command"], cmd_num)

    def test_enable_rtsp_onvif_three_step_sequence(self) -> None:
        self.client.enable_rtsp_onvif(self.session, rtsp_password="my_rtsp_pwd")
        self.assertEqual(self.session.request.call_count, 3)
        calls = self.session.request.call_args_list
        self.assertEqual(calls[0].args[0], "set_users.cgi")
        self.assertEqual(dict(calls[0].args[1])["OwnerUser"], "admin")
        self.assertEqual(dict(calls[0].args[1])["OwnerPwd"], "owner_secret")
        for call in calls[1:]:
            self.assertEqual(call.args[0], "set_users.cgi")
            p = dict(call.args[1])
            self.assertEqual(p["ExUser"], "admin")
            self.assertEqual(p["ExPwd"], "my_rtsp_pwd")
            self.assertEqual(p["ExUserSwitch"], "1")

    def test_telnet_command(self) -> None:
        self.client.telnet(self.session, True)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "trans_cmd_string.cgi")
        self.assertEqual(dict(params)["cmd"], "2101")
        self.assertEqual(dict(params)["command"], "1")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "2101")

        self.client.telnet(self.session, False)
        _, params = self.session.request.call_args.args
        self.assertEqual(dict(params)["command"], "2")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "2101")

    def test_set_datetime_command(self) -> None:
        self.client.set_datetime(
            self.session,
            unix_timestamp=1797296400,
            tz_offset_seconds=10800,
            ntp_enable=False,
        )
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "set_datetime.cgi")
        p = dict(params)
        self.assertEqual(p["now"], "1797296400")
        self.assertEqual(p["tz"], "10800")
        self.assertEqual(p["ntp_enable"], "0")

    def test_wifi_rssi_parsing(self) -> None:
        self.session.request.return_value = (
            'result= 0; var ap_number=1; ap_ssid[0]="home"; ap_rssi[0]=-62;'
        )
        self.assertEqual(self.client.wifi_rssi(self.session), -62)
        self.assertEqual(self.session.request.call_args.args[0], "get_wifi_scan_result.cgi")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "result=")

        # Populated body matching ZH161 after wifi_scan.cgi
        self.session.request.return_value = (
            'result= 0; var ap_number=1; ap_ssid[0]="home"; '
            'ap_mac[0]="AA:BB:CC:DD:EE:FF"; ap_dbm0[0]="80"; '
            'ap_dbm1[0]="100"; ap_rssi[0]=-53;'
        )
        self.assertEqual(self.client.wifi_rssi(self.session), -53)

        # Empty cache (ap_number=0 / no ap_rssi) returns None without raising
        self.session.request.return_value = "result= 0; var ap_number=0;"
        self.assertIsNone(self.client.wifi_rssi(self.session))

        # Missing ap_rssi without ap_number also returns None
        self.session.request.return_value = "result= 0;"
        self.assertIsNone(self.client.wifi_rssi(self.session))

    def test_wifi_scan_command(self) -> None:
        self.client.wifi_scan(self.session)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "wifi_scan.cgi")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "result=")
        pdict = dict(params)
        self.assertEqual(pdict["loginuse"], "admin")
        self.assertEqual(pdict["loginpas"], "owner_secret")
        self.assertEqual(pdict["userId"], "123456")

    def test_coexist_mode_omits_user_id(self) -> None:
        coexist_creds = Credentials(
            host="192.0.2.10",
            owner_password="plaintext88",
            user_id="",
            login_token="",
            device_password="888888",
        )
        client = OkamClient(coexist_creds)
        client.get_status(self.session)
        _, params = self.session.request.call_args.args
        pdict = dict(params)
        self.assertEqual(pdict["loginpas"], "plaintext88")
        self.assertNotIn("userId", pdict)

    def test_imaging_and_led_ai_commands(self) -> None:
        self.client.flip_mode(self.session, 3)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "camera_control.cgi")
        self.assertEqual((dict(params)["param"], dict(params)["value"]), ("5", "3"))
        with self.assertRaises(ValueError):
            self.client.flip_mode(self.session, 4)

        self.client.osd(self.session, False)
        _, params = self.session.request.call_args.args
        self.assertEqual((dict(params)["param"], dict(params)["value"]), ("10", "0"))

        self.client.hide_led(self.session, True)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "trans_cmd_string.cgi")
        p = dict(params)
        self.assertEqual((p["cmd"], p["command"], p["hide_led_disable"]), ("2125", "0", "1"))

        self.client.humanoid_frame(self.session, True)
        _, params = self.session.request.call_args.args
        p = dict(params)
        self.assertEqual((p["cmd"], p["command"], p["bHumanoidFrame"]), ("2126", "0", "1"))

    def test_anti_flicker_and_image_commands(self) -> None:
        for mode in (0, 1, 2):
            self.session.request.reset_mock()
            self.client.anti_flicker_mode(self.session, mode)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "camera_control.cgi")
            p = dict(params)
            self.assertEqual((p["param"], p["value"]), ("3", str(mode)))
        for bad in (-1, 3):
            with self.assertRaises(ValueError):
                self.client.anti_flicker_mode(self.session, bad)

        for method, expected_param in (
            ("brightness", "1"),
            ("contrast", "2"),
            ("saturation", "8"),
        ):
            fn = getattr(self.client, method)
            self.session.request.reset_mock()
            fn(self.session, 128)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "camera_control.cgi")
            p = dict(params)
            self.assertEqual((p["param"], p["value"]), (expected_param, "128"))
            for bad in (-1, 256):
                with self.assertRaises(ValueError):
                    fn(self.session, bad)

        self.session.request.reset_mock()
        self.client.reset_image_settings(self.session)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "camera_control.cgi")
        p = dict(params)
        self.assertEqual((p["param"], p["value"]), ("7", "0"))

    def test_clock_format_commands(self) -> None:
        self.session.request.return_value = "var osd_12h_mode=1;\nresult=0;"
        parsed = self.client.clock_time_format_status(self.session)
        self.assertEqual(parsed["osd_12h_mode"], "1")
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "trans_cmd_string.cgi")
        p = dict(params)
        self.assertEqual((p["cmd"], p["command"]), ("4109", "0"))
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "osd_12h_mode")

        self.session.request.return_value = "result=0;"
        for mode in (0, 1):
            self.session.request.reset_mock()
            self.client.clock_time_format(self.session, mode)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "trans_cmd_string.cgi")
            p = dict(params)
            self.assertEqual(
                (p["cmd"], p["command"], p["osd_12h_mode"]),
                ("4109", "1", str(mode)),
            )
        for bad in (-1, 2, 3, True, False, 1.0, "1"):
            with self.assertRaises(ValueError):
                self.client.clock_time_format(self.session, bad)

        for mode in (0, 1, 2):
            self.session.request.reset_mock()
            self.client.clock_date_format(self.session, mode)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "camera_control.cgi")
            p = dict(params)
            self.assertEqual((p["param"], p["value"]), ("34", str(mode)))
        for bad in (-1, 3, True, False, 1.0, "1"):
            with self.assertRaises(ValueError):
                self.client.clock_date_format(self.session, bad)

    def test_guard_preset_commands(self) -> None:
        self.session.request.return_value = (
            "result= 0;\r\nvar cmd=1;\r\nvar sensorid=-1073741824;\r\nvar presetid=3;\r\n"
        )
        self.assertEqual(self.client.get_guard_preset(self.session), 3)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "get_sensor_preset.cgi")
        self.assertEqual(dict(params)["cmd"], "1")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "presetid")

        self.session.request.return_value = (
            "result= 0;\r\nvar cmd=1;\r\nvar sensorid=0;\r\nvar presetid=0;\r\n"
        )
        self.assertEqual(self.client.get_guard_preset(self.session), 0)

        for body in (
            "var result=-1;\r\n",
            "result= 0;\r\nvar result=-1;\r\n",
            "var result=-1;\r\nvar presetid=2;\r\n",
            "var result=0;\r\nvar cmd=1;\r\n",
            "var result=0;\r\nvar presetid=abc;\r\n",
            "var result=0;\r\nvar presetid=17;\r\n",
            "var result=0;\r\nvar presetid=-1;\r\n",
        ):
            self.session.request.return_value = body
            self.assertIsNone(self.client.get_guard_preset(self.session))

        # Handler emits 0 bytes on success; P2P wrapper sends "result= 0;\r\n".
        self.session.request.return_value = "result= 0;\r\n"
        for preset_id in range(6):
            self.session.request.reset_mock()
            self.client.set_guard_preset(self.session, preset_id)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "set_sensor_preset.cgi")
            p = dict(params)
            self.assertEqual((p["sensorid"], p["presetid"]), ("255", str(preset_id)))
            self.assertEqual(self.session.request.call_args.kwargs["expect"], "result=")
        for bad in (-1, 6, 16, True, False, 1.0, "1"):
            with self.assertRaises(ValueError):
                self.client.set_guard_preset(self.session, bad)

    def test_ir_led_brightness_commands(self) -> None:
        self.session.request.return_value = "var value=65;\r\n"
        self.assertEqual(self.client.ir_led_brightness_status(self.session), "65")
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "irled_pwm_ctrl.cgi")
        self.assertEqual(dict(params)["common"], "0")
        self.assertEqual(self.session.request.call_args.kwargs["expect"], "value=")

        self.session.request.return_value = ""
        self.assertIsNone(self.client.ir_led_brightness_status(self.session))

        self.session.request.return_value = "var value=0;\r\n"
        for percent in (0, 1, 50, 100):
            self.session.request.reset_mock()
            self.client.ir_led_brightness(self.session, percent)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "irled_pwm_ctrl.cgi")
            p = dict(params)
            self.assertEqual((p["common"], p["value"]), ("1", str(percent)))
            self.assertEqual(self.session.request.call_args.kwargs["expect"], "value=")

        for bad in (-1, 101, True, False, 50.0, "50"):
            with self.assertRaises(ValueError):
                self.client.ir_led_brightness(self.session, bad)

    def test_humanoid_sensitivity_preserves_frame_and_validates(self) -> None:
        # When frame is None, reads current pd_config_status first in the same session.
        self.session.request.side_effect = [
            "var sensitive=1; var bHumanoidFrame=1;",
            "result=0;",
        ]
        self.client.humanoid_sensitivity(self.session, 3)
        self.assertEqual(self.session.request.call_count, 2)
        read_path, read_params = self.session.request.call_args_list[0].args
        self.assertEqual(read_path, "trans_cmd_string.cgi")
        self.assertEqual((dict(read_params)["cmd"], dict(read_params)["command"]), ("2126", "1"))
        write_path, write_params = self.session.request.call_args_list[1].args
        self.assertEqual(write_path, "trans_cmd_string.cgi")
        wp = dict(write_params)
        self.assertEqual(
            (wp["cmd"], wp["command"], wp["sensitive"], wp["bHumanoidFrame"]),
            ("2126", "0", "3", "1"),
        )

        # When frame is explicitly provided, sends a single write with that value.
        self.session.request.reset_mock()
        self.session.request.side_effect = None
        self.session.request.return_value = "result=0;"
        self.client.humanoid_sensitivity(self.session, 0, frame=False)
        self.assertEqual(self.session.request.call_count, 1)
        _, write_params = self.session.request.call_args.args
        wp = dict(write_params)
        self.assertEqual(
            (wp["cmd"], wp["command"], wp["sensitive"], wp["bHumanoidFrame"]),
            ("2126", "0", "0", "0"),
        )

        for bad in (-1, 4):
            with self.assertRaises(ValueError):
                self.client.humanoid_sensitivity(self.session, bad)

    def test_humanoid_frame_preserves_sensitive_and_validates(self) -> None:
        # When sensitive is None and readback includes it, write sends both keys.
        self.session.request.side_effect = [
            "var sensitive=2; var bHumanoidFrame=0;",
            "result=0;",
        ]
        self.client.humanoid_frame(self.session, True)
        self.assertEqual(self.session.request.call_count, 2)
        read_path, read_params = self.session.request.call_args_list[0].args
        self.assertEqual(read_path, "trans_cmd_string.cgi")
        self.assertEqual((dict(read_params)["cmd"], dict(read_params)["command"]), ("2126", "1"))
        write_path, write_params = self.session.request.call_args_list[1].args
        self.assertEqual(write_path, "trans_cmd_string.cgi")
        wp = dict(write_params)
        self.assertEqual(
            (wp["cmd"], wp["command"], wp["bHumanoidFrame"], wp["sensitive"]),
            ("2126", "0", "1", "2"),
        )

        # Zero sensitivity ("0") is preserved as well.
        self.session.request.reset_mock()
        self.session.request.side_effect = [
            "var sensitive=0; var bHumanoidFrame=1;",
            "result=0;",
        ]
        self.client.humanoid_frame(self.session, False)
        wp = dict(self.session.request.call_args_list[1].args[1])
        self.assertEqual(
            (wp["cmd"], wp["command"], wp["bHumanoidFrame"], wp["sensitive"]),
            ("2126", "0", "0", "0"),
        )

        # When readback omits sensitive (or returns empty), fall back to bHumanoidFrame only.
        for body in ("var bHumanoidFrame=1;", 'var bHumanoidFrame=1; var sensitive="";'):
            self.session.request.reset_mock()
            self.session.request.side_effect = [body, "result=0;"]
            self.client.humanoid_frame(self.session, True)
            self.assertEqual(self.session.request.call_count, 2)
            wp = dict(self.session.request.call_args_list[1].args[1])
            self.assertEqual((wp["cmd"], wp["command"], wp["bHumanoidFrame"]), ("2126", "0", "1"))
            self.assertNotIn("sensitive", wp)

        # When sensitive is explicitly provided, send a single write with both keys.
        self.session.request.reset_mock()
        self.session.request.side_effect = None
        self.session.request.return_value = "result=0;"
        self.client.humanoid_frame(self.session, True, sensitive=3)
        self.assertEqual(self.session.request.call_count, 1)
        wp = dict(self.session.request.call_args.args[1])
        self.assertEqual(
            (wp["cmd"], wp["command"], wp["bHumanoidFrame"], wp["sensitive"]),
            ("2126", "0", "1", "3"),
        )

        for bad in (-1, 4):
            with self.assertRaises(ValueError):
                self.client.humanoid_frame(self.session, True, sensitive=bad)

    def test_ir_cut_mode_and_legacy_wrapper(self) -> None:
        for mode in (0, 1, 2):
            self.session.request.reset_mock()
            self.client.ir_cut_mode(self.session, mode)
            path, params = self.session.request.call_args.args
            self.assertEqual(path, "camera_control.cgi")
            p = dict(params)
            self.assertEqual((p["param"], p["value"]), ("14", str(mode)))

        for bad in (-1, 3, 99):
            with self.assertRaises(ValueError):
                self.client.ir_cut_mode(self.session, bad)

        self.session.request.reset_mock()
        self.client.ir_cut(self.session, True)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "camera_control.cgi")
        p = dict(params)
        self.assertEqual((p["param"], p["value"]), ("14", "1"))

        self.session.request.reset_mock()
        self.client.ir_cut(self.session, False)
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "camera_control.cgi")
        p = dict(params)
        self.assertEqual((p["param"], p["value"]), ("14", "0"))

    def test_motion_armed_status_reads_only_flag_and_discards_secrets(self) -> None:
        self.session.request.return_value = (
            'result= 0;\n'
            'var wpa_psk="super_secret_wifi";\n'
            'var WebPwd="secret_rtsp";\n'
            'var alarm_motion_armed=1;\n'
        )
        self.assertEqual(self.client.motion_armed_status(self.session), "1")
        path, params = self.session.request.call_args.args
        self.assertEqual(path, "get_params.cgi")
        self.assertEqual(
            self.session.request.call_args.kwargs["expect"], "alarm_motion_armed"
        )
        self.assertNotIn("wpa_psk", dict(params))

        self.session.request.return_value = "var alarm_motion_armed=0;\n"
        self.assertEqual(self.client.motion_armed_status(self.session), "0")

        self.session.request.return_value = "var alarm_motion_armed=9;\n"
        self.assertIsNone(self.client.motion_armed_status(self.session))

        self.session.request.return_value = 'var wpa_psk="secret";\n'
        self.assertIsNone(self.client.motion_armed_status(self.session))

    def test_motion_and_wifi_params_reads_only_safe_fields(self) -> None:
        self.session.request.return_value = (
            'result= 0;\n'
            'var wifi_ssid="HomeWiFi";\n'
            'var wifi_wpa_psk="super_secret_wifi";\n'
            'var wpa_psk="legacy_secret";\n'
            'var WebPwd="secret_rtsp";\n'
            'var alarm_motion_armed=1;\n'
        )
        armed, ssid = self.client.motion_and_wifi_params(self.session)
        self.assertEqual((armed, ssid), ("1", "HomeWiFi"))
        self.assertEqual(self.session.request.call_args.args[0], "get_params.cgi")
        self.assertEqual(
            self.session.request.call_args.kwargs["expect"], "alarm_motion_armed"
        )

        # Empty SSID (ethernet-only) degrades to None
        self.session.request.return_value = 'var alarm_motion_armed=0;\nvar wifi_ssid="";\n'
        self.assertEqual(self.client.motion_and_wifi_params(self.session), ("0", None))

        # Missing SSID degrades to None
        self.session.request.return_value = "var alarm_motion_armed=1;\n"
        self.assertEqual(self.client.motion_and_wifi_params(self.session), ("1", None))

    def test_device_status_alarm_armed_fallback(self) -> None:
        from okam.commands import DeviceStatus

        self.assertTrue(DeviceStatus({"alarm_motion_armed": "1", "alarm_status": "0"}).alarm_armed)
        self.assertFalse(DeviceStatus({"alarm_motion_armed": "0", "alarm_status": "1"}).alarm_armed)
        self.assertTrue(DeviceStatus({"alarm_status": "1"}).alarm_armed)
        self.assertFalse(DeviceStatus({"alarm_status": "0"}).alarm_armed)
        self.assertFalse(DeviceStatus({}).alarm_armed)


def _pending_path(test):
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    return Path(directory.name) / "pending"


class TestAdopt(unittest.TestCase):
    def test_lost_password_reply_verifies_same_camera_and_preserves_private_record(self):
        host = "192.0.2.75"
        identity = okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
        for live in ("cam", "other"):
            path = _pending_path(self)
            factory, owner = MagicMock(), MagicMock()
            factory.__enter__.return_value = factory
            owner.__enter__.return_value = owner

            def write(endpoint, *args, **kwargs):
                if endpoint == "get_status.cgi":
                    return 'result=0;deviceid="cam";'
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(path.read_text())["identity"]["device_ids"], ["cam"])
                if endpoint == "set_users.cgi":
                    raise okam_adopt.OkamError("lost reply")
                return "result=0;"

            factory.request.side_effect = write
            owner.request.return_value = f'result=0;deviceid="{live}";'
            with patch.object(okam_adopt, "OkamSession", side_effect=[factory, owner]) as sessions:
                if live == "cam":
                    result = okam_adopt.adopt(host, "1", "Hall", expected=identity, pending_path=path)
                    self.assertEqual(result.credentials.vuid, live)
                else:
                    with self.assertRaises(okam_adopt.recovery.RecoveryError):
                        okam_adopt.adopt(host, "1", "Hall", expected=identity, pending_path=path)
                    self.assertEqual(owner.request.call_count, 1)
            record, rotated = okam_adopt.recovery.load(path)
            self.assertEqual(sessions.call_args.args[0], rotated)
            self.assertEqual([c.args[0] for c in factory.request.call_args_list],
                             ["get_status.cgi", "set_ipc_binding_info.cgi", "set_users.cgi"])
            data = {**record["credentials"], "rtsp_password": record["rtsp_password"]}
            entry = {"entry_id": "one", "data": data, "options": {}}
            path.with_name("core.config_entries").write_text(json.dumps({"data": {"entries": [entry]}}))
            okam_adopt.recovery.retire(path, rotated, "", record["rtsp_password"], "one", data, {})
            self.assertTrue(path.exists())
            with patch.object(okam_adopt.recovery, "_PROCESS", "next-process"):
                okam_adopt.recovery.retire(path, rotated, "wrong", record["rtsp_password"], "one", data, {})
                self.assertTrue(path.exists())
                if live == "cam":
                    okam_adopt.recovery.retire(path, rotated, "", record["rtsp_password"], "one", data, {})
                    self.assertFalse(path.exists())

    def test_lost_bind_ack_rechecks_identity_before_password_change(self):
        host = "192.0.2.75"
        identity = okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
        factory, check = MagicMock(), MagicMock()
        factory.__enter__.return_value = factory
        check.__enter__.return_value = check
        factory.request.side_effect = ['result=0;deviceid="cam";', okam_adopt.OkamError("timeout")]
        check.request.return_value = 'result=0;deviceid="other";'
        path = _pending_path(self)
        with patch.object(okam_adopt, "OkamSession", side_effect=[factory, check]) as sessions:
            with self.assertRaises(okam_adopt.OkamError):
                okam_adopt.adopt(host, "1", "Hall", expected=identity, pending_path=path)
        self.assertEqual(sessions.call_count, 2)
        self.assertEqual(sessions.call_args.args[0].login_token,
                         okam_adopt.recovery.load(path)[1].login_token)
        self.assertEqual([c.args[0] for c in check.request.call_args_list], ["get_status.cgi"])

    def test_discard_if_matches_only_removes_persisted_credentials(self):
        path = _pending_path(self)
        creds = Credentials("192.0.2.75", "newpw", "1", login_token="tok")
        identity = okam_adopt.AdoptionIdentity("192.0.2.75", device_ids=("cam",))
        okam_adopt.recovery.stage(path, identity, creds, "Hall", "888888")
        # Unpersisted rotation (different saved password) is kept.
        self.assertFalse(okam_adopt.recovery.discard_if_matches(
            path, owner_password="other", login_token="tok"))
        self.assertTrue(path.exists())
        # Persisted credentials match -> safe to drop.
        self.assertTrue(okam_adopt.recovery.discard_if_matches(
            path, owner_password="newpw", login_token="tok"))
        self.assertFalse(path.exists())

    def test_recovery_of_never_bound_camera_flags_record_for_discard(self):
        host = "192.0.2.75"
        path = _pending_path(self)
        creds = Credentials(host, "newpw", "1", login_token="tok")
        identity = okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
        okam_adopt.recovery.stage(
            path, identity, creds, "Hall", "888888", previous_password="888888")
        record, saved = okam_adopt.recovery.load(path)
        factory_session = MagicMock()
        factory_session.__enter__.return_value = factory_session
        factory_session.request.return_value = 'result=0;deviceid="cam";'
        factory_client = MagicMock()
        factory_client.get_status.return_value.raw = {"result": "0", "deviceid": "cam"}
        with (
            patch.object(okam_adopt, "verify_adoption", side_effect=okam_adopt.OkamError("no")) as verify,
            patch.object(okam_adopt, "_finish_rotation", side_effect=okam_adopt.OkamError("no")) as finish,
            patch.object(okam_adopt, "OkamSession", return_value=factory_session),
            patch.object(okam_adopt, "OkamClient", return_value=factory_client),
        ):
            with self.assertRaises(okam_adopt.recovery.RecoveryError):
                okam_adopt.recover_adoption(saved, identity, record)
        verify.assert_called()
        finish.assert_called()
        factory_client.get_status.assert_called_once()

    def test_existing_recovery_record_prevents_further_mutation(self):
        path = _pending_path(self)
        path.write_text("previous")
        host = "192.0.2.75"
        session = MagicMock()
        session.__enter__.return_value = session
        session.request.return_value = 'result=0;deviceid="cam";'
        with patch.object(okam_adopt, "OkamSession", return_value=session):
            with self.assertRaises(okam_adopt.recovery.RecoveryError):
                okam_adopt.adopt(host, "1", "Hall", pending_path=path,
                                 expected=okam_adopt.AdoptionIdentity(host, device_ids=("cam",)))
        self.assertEqual(path.read_text(), "previous")
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ["get_status.cgi"])

    def test_manual_ip_only_can_adopt_without_stable_ids(self):
        host = "192.0.2.10"
        session = MagicMock()
        session.__enter__.return_value = session
        session.request.return_value = "result=0;"
        with patch.object(okam_adopt, "OkamSession", return_value=session):
            result = okam_adopt.adopt(
                host, "1", "Cam", pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity(host, manual=True)
            )
        self.assertTrue(result.credentials.login_token)
        self.assertEqual([c.args[0] for c in session.request.call_args_list[:2]],
                         ["get_status.cgi", "set_ipc_binding_info.cgi"])

    def test_reassigned_or_unidentified_camera_never_bound(self):
        host = "192.0.2.10"
        for ids, fp in [(("original",), ""), ((), "original"), ((), "")]:
            session = MagicMock(ppp_fingerprint="changed")
            session.__enter__.return_value = session
            session.request.return_value = 'result=0;deviceid="changed";'
            expected = okam_adopt.AdoptionIdentity(host, fingerprint=fp, device_ids=ids)
            with patch.object(okam_adopt, "OkamSession", return_value=session):
                with self.assertRaises(okam_adopt.OkamError):
                    okam_adopt.adopt(host, "1", "Cam", expected=expected)
            self.assertEqual([c.args[0] for c in session.request.call_args_list], ["get_status.cgi"])

    def test_adopt_mints_credentials_and_unlocks_rtsp(self) -> None:
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session.__exit__.return_value = None

        def fake_request(path, params, expect="result="):
            if path == "get_status.cgi":
                return 'result=0;deviceid="VSTJ000";realdeviceid="VE680XXXXXXRDIC";'
            return "result=0;"

        mock_session.request.side_effect = fake_request

        with patch.object(okam_adopt, "OkamSession", return_value=mock_session):
            res = okam_adopt.adopt(
                "192.0.2.10",
                "987654321",
                'Front "Porch" Cam',
                pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity("192.0.2.10", manual=True),
                rtsp_password="custom_rtsp",
            )

        self.assertEqual(res.credentials.host, "192.0.2.10")
        self.assertEqual(res.credentials.user_id, "987654321")
        self.assertEqual(res.credentials.vuid, "VE680XXXXXXRDIC")
        self.assertTrue(res.credentials.owner_password)
        self.assertTrue(res.credentials.login_token)

        # Verify binding_body was valid JSON even with quotes in camera name
        binding_calls = [
            c for c in mock_session.request.call_args_list
            if c.args[0] == "set_ipc_binding_info.cgi"
        ]
        self.assertEqual(len(binding_calls), 1)
        body_json = json.loads(dict(binding_calls[0].args[1])["binding_body"])
        self.assertEqual(body_json["name"], 'Front "Porch" Cam')
        self.assertEqual(body_json["U"], "987654321")

        # Verify RTSP/ONVIF 3-step unlock ran with custom_rtsp
        ex_calls = [
            c for c in mock_session.request.call_args_list
            if c.args[0] == "set_users.cgi" and "ExUserSwitch" in dict(c.args[1])
        ]
        self.assertEqual(len(ex_calls), 2)
        self.assertEqual(dict(ex_calls[0].args[1])["ExPwd"], "custom_rtsp")

    def test_adopt_accepts_bw4_result_ok_status(self) -> None:
        mock_session = MagicMock()
        mock_session.__enter__.return_value = mock_session
        mock_session.__exit__.return_value = None

        def fake_request(path, params, expect="result="):
            if path == "get_status.cgi":
                return (
                    "result= 0;\r\n"
                    'var result="ok";\r\n'
                    'var realdeviceid="VQ1234567ABCD";\r\n'
                    'var deviceid="VQ1234567ABCD";\r\n'
                )
            return 'result= 0;\r\nvar result="ok";\r\n'

        mock_session.request.side_effect = fake_request

        with patch.object(okam_adopt, "OkamSession", return_value=mock_session):
            res = okam_adopt.adopt("192.0.2.10", "987654321", "Battery Cam",
                pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity("192.0.2.10", device_ids=("VQ1234567ABCD",)))

        self.assertEqual(res.credentials.vuid, "VQ1234567ABCD")
        self.assertTrue(res.rtsp_unlocked)


class TestQrPayload(unittest.TestCase):
    def test_build_wifi_qr_payload_shape(self) -> None:
        raw = build_wifi_qr_payload('My "Home" WiFi', "p@ss:123", "987654")
        parsed = json.loads(raw)
        self.assertEqual(
            parsed,
            {
                "BS": "",
                "RS": 'My "Home" WiFi',
                "P": "p@ss:123",
                "U": "987654",
            },
        )
        # No "A" key by default so firmware skips cloud bind & 120s wipe timer
        self.assertNotIn("A", parsed)
        # All values must be JSON strings (firmware checks cJSON_String == 4)
        for v in parsed.values():
            self.assertIsInstance(v, str)

    def test_normalize_bssid(self) -> None:
        self.assertEqual(normalize_bssid("AA:BB:CC:DD:EE:FF"), "aabbccddeeff")
        self.assertEqual(normalize_bssid("aa-bb-cc-dd-ee-ff"), "aabbccddeeff")
        self.assertEqual(normalize_bssid("invalid"), "")
        self.assertEqual(normalize_bssid(""), "")


class TestOnvifPtz(unittest.TestCase):
    def test_wsse_header_contains_digest_and_username(self) -> None:
        hdr = _wsse_header("admin", "secret88")
        self.assertIn("<Username>admin</Username>", hdr)
        self.assertIn("PasswordDigest", hdr)
        self.assertIn("<Nonce ", hdr)
        self.assertIn("<Created ", hdr)

    def test_onvif_move_rejects_invalid_direction(self) -> None:
        cl = OnvifPtzClient("192.0.2.10", "secret88")
        with self.assertRaises(ValueError):
            cl.move("diagonal")


class TestValidationAndResilience(unittest.TestCase):
    def test_preset_rejects_out_of_range_for_all_actions(self) -> None:
        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        client = OkamClient(creds)
        sess = MagicMock()
        for action in ("set", "goto", "delete"):
            for bad in (0, 6, -1):
                with self.assertRaises(ValueError):
                    client.preset(sess, action, bad)

    def test_patrol_rejects_invalid_axis(self) -> None:
        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        client = OkamClient(creds)
        sess = MagicMock()
        with self.assertRaises(ValueError):
            client.patrol(sess, "diagonal", True)

    def test_adopt_preserves_creds_if_rtsp_unlock_fails(self) -> None:
        from okam.session import OkamError

        class _PartialSession:
            def __init__(self, creds, config=None):
                self.creds = creds

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def request(self, path, params, expect="result="):
                if path == "get_status.cgi":
                    return 'var result=0;\nvar realdeviceid="TESTVUID";'
                if path == "set_users.cgi" and any(k == "OwnerUser" for k, _ in params):
                    raise OkamError("simulated WiFi blip during RTSP unlock")
                return "var result=0;"

        with patch.object(okam_adopt, "OkamSession", _PartialSession):
            res = okam_adopt.adopt("192.0.2.10", "123456", "Cam",
                pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity("192.0.2.10", manual=True))

        self.assertEqual(res.credentials.vuid, "TESTVUID")
        self.assertNotEqual(res.credentials.owner_password, "888888")
        self.assertFalse(res.rtsp_unlocked)

    def test_adopt_preserves_creds_if_post_rotation_verification_fails(self) -> None:
        from okam.session import OkamError

        # Case 1: second session (post-rotation) fails to connect/get_status with OkamError
        class _VerifyTimeoutSession:
            call_num = 0

            def __init__(self, creds, config=None):
                self.creds = creds
                type(self).call_num += 1
                self.instance_num = type(self).call_num

            def __enter__(self):
                if self.instance_num == 2:
                    raise OkamError("transient WiFi timeout after rotation")
                return self

            def __exit__(self, *exc):
                return None

            def request(self, path, params, expect="result="):
                return "var result=0;"

        with patch.object(okam_adopt, "OkamSession", _VerifyTimeoutSession):
            res = okam_adopt.adopt("192.0.2.10", "123456", "Cam",
                pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity("192.0.2.10", manual=True))

        self.assertEqual(res.credentials.vuid, "")
        self.assertNotEqual(res.credentials.owner_password, "888888")
        self.assertTrue(res.credentials.login_token)
        self.assertFalse(res.rtsp_unlocked)

        # Case 2: get_status returns non-zero result after rotation
        class _VerifyBadResultSession:
            def __init__(self, creds, config=None):
                self.creds = creds

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def request(self, path, params, expect="result="):
                if path == "get_status.cgi" and self.creds.login_token:
                    return "var result=-1;"
                return "var result=0;"

        with patch.object(okam_adopt, "OkamSession", _VerifyBadResultSession):
            res2 = okam_adopt.adopt("192.0.2.10", "123456", "Cam",
                pending_path=_pending_path(self), expected=okam_adopt.AdoptionIdentity("192.0.2.10", manual=True))

        self.assertEqual(res2.credentials.vuid, "")
        self.assertNotEqual(res2.credentials.owner_password, "888888")
        self.assertTrue(res2.credentials.login_token)
        self.assertFalse(res2.rtsp_unlocked)

    def test_cloud_derive_owner_password_and_fetch(self) -> None:
        import hashlib

        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from okam import cloud_import

        double_check = "12345678"
        expected_pwd = "MyOwnerSecret99"
        key = hashlib.md5(f"{double_check}_+Vstarcam++20200715".encode()).digest()
        padder = padding.PKCS7(128).padder()
        padded = padder.update(expected_pwd.encode()) + padder.finalize()
        enc = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).encryptor()
        sec_hex = (enc.update(padded) + enc.finalize()).hex()

        self.assertEqual(cloud_import.derive_owner_password(sec_hex, double_check), expected_pwd)

        seen_urls: list[str] = []

        def _fake_http(url, *, data=None, timeout=10.0, **_kw):
            seen_urls.append(url)
            if "api-2.eye4.cn/user/summary" in url:
                return 200, {"userid": 12345678, "dbArea": 3}
            if "/user/summary" in url:
                return 404, {}
            if "api-3.eye4.cn/login/token" in url:
                return 200, {"token": "tok_abc"}
            if "api-3.eye4.cn/PC/device/show" in url:
                return 200, [
                    {
                        "uid": "CAM0001TEST",
                        "nickname": "Living Room",
                        "password": "",
                        "security": sec_hex,
                        "doubleCheck": double_check,
                        "model": "ZH161",
                        "version": "1.0",
                    }
                ]
            if "authentication.eye4.cn/getInitstring" in url:
                return 404, {}
            raise AssertionError(f"unexpected url: {url}")

        with patch.object(cloud_import, "_http_json", side_effect=_fake_http):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")

        self.assertEqual(sum("api-3.eye4.cn/login/token" in u for u in seen_urls), 1)
        self.assertEqual(sum("api-3.eye4.cn/PC/device/show" in u for u in seen_urls), 1)
        self.assertEqual(len(cams), 1)
        self.assertEqual(cams[0].uid, "CAM0001TEST")
        self.assertEqual(cams[0].owner_password, expected_pwd)
        self.assertEqual(cams[0].user_id, "12345678")
        self.assertEqual(cams[0].login_token, "tok_abc")

    def test_cloud_auth_error_does_not_retry(self) -> None:
        from okam import cloud_import

        calls: list[str] = []

        def _fake_http(url, *, data=None, timeout=10.0):
            calls.append(url)
            if "/user/summary" in url:
                return 200, {"userid": 42, "dbArea": 1}
            if "/login/token" in url:
                return 401, {}
            raise AssertionError(f"unexpected url: {url}")

        with patch.object(cloud_import, "_http_json", side_effect=_fake_http):
            with self.assertRaises(cloud_import.OkamCloudAuthError):
                cloud_import.fetch_cloud_cameras("user@example.com", "wrong")

        self.assertEqual(sum("/login/token" in u for u in calls), 1)

    def test_cloud_resolve_accounts_region_resilience(self) -> None:
        import http.client
        import urllib.error

        from okam import cloud_import

        class _FakeResp:
            def __init__(self, status: int, body: object) -> None:
                self.status = status
                self._raw = json.dumps(body).encode("utf-8")

            def read1(self, n: int) -> bytes:
                chunk, self._raw = self._raw[:n], self._raw[n:]
                return chunk

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        def _http_err(url: str, code: int) -> urllib.error.HTTPError:
            return urllib.error.HTTPError(url, code, "err", {}, None)

        # 1) Region 1 timeout -> region 2 returns userid -> resolves region 2.
        calls1: list[str] = []

        def _timeout_then_ok(req, timeout=10.0):
            calls1.append(req.full_url)
            if "api-1.eye4.cn/user/summary" in req.full_url:
                raise TimeoutError("SSL handshake timed out")
            if "api-2.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 99, "dbArea": 2})
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_timeout_then_ok):
            self.assertEqual(cloud_import._resolve_accounts("user@example.com"), [("99", 2)])
        self.assertIn("https://api-2.eye4.cn/user/summary", calls1)

        # 2) Region 1 DNS/URLError -> later region returns userid -> resolves.
        calls2: list[str] = []

        def _dns_then_ok(req, timeout=10.0):
            calls2.append(req.full_url)
            if "api-1.eye4.cn/user/summary" in req.full_url:
                raise urllib.error.URLError("Name or service not known")
            if "api-2.eye4.cn/user/summary" in req.full_url:
                raise _http_err(req.full_url, 404)
            if "api-3.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 77, "dbArea": 3})
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_dns_then_ok):
            self.assertEqual(cloud_import._resolve_accounts("user@example.com"), [("77", 3)])
        self.assertIn("https://api-3.eye4.cn/user/summary", calls2)

        expected_urls = {f"https://api-{a}.eye4.cn/user/summary" for a in cloud_import._API_AREAS}

        # 3) All regions timeout/DNS -> OkamCloudError (not OkamCloudUserNotFound).
        calls3: list[str] = []

        def _all_transport_fail(req, timeout=10.0):
            calls3.append(req.full_url)
            if "api-5.eye4.cn" in req.full_url:
                raise urllib.error.URLError("NXDOMAIN")
            raise TimeoutError("timed out")

        with patch("urllib.request.urlopen", side_effect=_all_transport_fail):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx:
                cloud_import._resolve_accounts("user@example.com")
        self.assertNotIsInstance(ctx.exception, cloud_import.OkamCloudUserNotFound)
        self.assertIn("api-1:", str(ctx.exception))
        self.assertIn("timed out", str(ctx.exception))
        self.assertIn("api-5:", str(ctx.exception))
        self.assertEqual(set(calls3), expected_urls)

        # 4) All regions 404 -> OkamCloudUserNotFound unchanged.
        calls4: list[str] = []

        def _all_404(req, timeout=10.0):
            calls4.append(req.full_url)
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_all_404):
            with self.assertRaises(cloud_import.OkamCloudUserNotFound):
                cloud_import._resolve_accounts("missing@example.com")
        self.assertEqual(set(calls4), expected_urls)

        # 5) One region 500 -> later region returns userid -> resolves.
        calls5: list[str] = []

        def _500_then_ok(req, timeout=10.0):
            calls5.append(req.full_url)
            if "api-1.eye4.cn/user/summary" in req.full_url:
                raise _http_err(req.full_url, 500)
            if "api-2.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 55, "dbArea": 4})
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_500_then_ok):
            self.assertEqual(cloud_import._resolve_accounts("user@example.com"), [("55", 4)])
        self.assertIn("https://api-2.eye4.cn/user/summary", calls5)

        # 6) Unexpected statuses only (no 404 / usable absent response) -> OkamCloudError.
        calls6: list[str] = []

        def _all_500(req, timeout=10.0):
            calls6.append(req.full_url)
            raise _http_err(req.full_url, 500)

        with patch("urllib.request.urlopen", side_effect=_all_500):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_500:
                cloud_import._resolve_accounts("user@example.com")
        self.assertNotIsInstance(ctx_500.exception, cloud_import.OkamCloudUserNotFound)
        self.assertEqual(set(calls6), expected_urls)

        # 7) Regions 1-4 return 404 and api-5 is NXDOMAIN -> OkamCloudUserNotFound.
        calls7: list[str] = []

        def _404_then_nxdomain(req, timeout=10.0):
            calls7.append(req.full_url)
            if "api-5.eye4.cn" in req.full_url:
                raise urllib.error.URLError("NXDOMAIN")
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_404_then_nxdomain):
            with self.assertRaises(cloud_import.OkamCloudUserNotFound):
                cloud_import._resolve_accounts("missing@example.com")
        self.assertEqual(set(calls7), expected_urls)

        # 8) http.client.HTTPException (e.g. BadStatusLine) is caught and skipped.
        calls8: list[str] = []

        def _bad_status_then_ok(req, timeout=10.0):
            calls8.append(req.full_url)
            if "api-1.eye4.cn/user/summary" in req.full_url:
                raise http.client.BadStatusLine("garbage")
            if "api-2.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 88, "dbArea": 2})
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_bad_status_then_ok):
            self.assertEqual(cloud_import._resolve_accounts("user@example.com"), [("88", 2)])
        self.assertIn("https://api-2.eye4.cn/user/summary", calls8)

        # 9) Non-dict 200 across all regions -> OkamCloudError (not absent);
        #    200 empty dict without userid -> absent (OkamCloudUserNotFound);
        #    debug logs never include the account identifier.
        secret_acct = "private-user@example.com"
        with (
            self.assertLogs(cloud_import._LOGGER.name, level="DEBUG") as cm,
            patch("urllib.request.urlopen", side_effect=lambda *_a, **_kw: _FakeResp(200, ["not", "a", "dict"])),
        ):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_nondict:
                cloud_import._resolve_accounts(secret_acct)
        self.assertNotIsInstance(ctx_nondict.exception, cloud_import.OkamCloudUserNotFound)
        self.assertIn("non-object JSON body", str(ctx_nondict.exception))
        self.assertFalse(any(secret_acct in line for line in cm.output))

        with patch("urllib.request.urlopen", side_effect=lambda *_a, **_kw: _FakeResp(200, {})):
            with self.assertRaises(cloud_import.OkamCloudUserNotFound):
                cloud_import._resolve_accounts(secret_acct)

        # 10) dbArea null falls back to probed area; invalid dbArea skipped without crashing.
        def _dbarea_edge_cases(req, timeout=10.0):
            if "api-1.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 10, "dbArea": "bad"})
            if "api-2.eye4.cn/user/summary" in req.full_url:
                return _FakeResp(200, {"userid": 20, "dbArea": None})
            raise _http_err(req.full_url, 404)

        with patch("urllib.request.urlopen", side_effect=_dbarea_edge_cases):
            self.assertEqual(cloud_import._resolve_accounts("user@example.com"), [("20", 2)])

    def test_cloud_resolve_accounts_concurrent_collect_all(self) -> None:
        import threading
        import time
        import urllib.error

        from okam import cloud_import

        class _FakeResp:
            def __init__(self, status: int, body: object) -> None:
                self.status = status
                self._raw = json.dumps(body).encode("utf-8")

            def read1(self, n: int) -> bytes:
                chunk, self._raw = self._raw[:n], self._raw[n:]
                return chunk

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        # Proof 1: all 5 regions overlap simultaneously, collect all hits,
        # dedupe (userid, dbArea), and return deterministic ascending dbArea order.
        barrier = threading.Barrier(len(cloud_import._API_AREAS), timeout=5.0)
        lock = threading.Lock()
        active = 0
        peak = 0

        def _barrier_probe(req, timeout=10.0):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                barrier.wait()
                if "api-4.eye4.cn/user/summary" in req.full_url:
                    return _FakeResp(200, {"userid": 44, "dbArea": 4})
                if "api-1.eye4.cn/user/summary" in req.full_url:
                    # Duplicate of api-4 hit; must dedupe cleanly.
                    return _FakeResp(200, {"userid": 44, "dbArea": 4})
                if "api-2.eye4.cn/user/summary" in req.full_url:
                    return _FakeResp(200, {"userid": 22, "dbArea": 2})
                raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)
            finally:
                with lock:
                    active -= 1

        with patch("urllib.request.urlopen", side_effect=_barrier_probe):
            hits = cloud_import._resolve_accounts("user@example.com")
        self.assertEqual(peak, len(cloud_import._API_AREAS))
        self.assertEqual(hits, [("22", 2), ("44", 4)])

        # Proof 2: token phase does NOT start until ALL summary futures complete,
        # and a slow region still contributes its hit alongside a faster region.
        summary_done_lock = threading.Lock()
        summary_finished = 0
        summary_count_at_first_token: list[int] = []
        token_hosts: list[str] = []
        summary_barrier = threading.Barrier(len(cloud_import._API_AREAS), timeout=5.0)

        def _collect_all_then_token(req, timeout=10.0):
            nonlocal summary_finished
            url = req.full_url
            if "/user/summary" in url:
                summary_barrier.wait()
                try:
                    if "api-1.eye4.cn" in url:
                        # Slower than api-3, must still be awaited and collected.
                        time.sleep(0.05)
                        return _FakeResp(200, {"userid": 11, "dbArea": 1})
                    if "api-3.eye4.cn" in url:
                        return _FakeResp(200, {"userid": 33, "dbArea": 3})
                    raise urllib.error.HTTPError(url, 404, "not found", {}, None)
                finally:
                    with summary_done_lock:
                        summary_finished += 1
            if "/login/token" in url:
                with summary_done_lock:
                    if not summary_count_at_first_token:
                        summary_count_at_first_token.append(summary_finished)
                token_hosts.append(url.split("/")[2])
                if "api-1.eye4.cn" in url:
                    return _FakeResp(200, {"token": "tok_1"})
                if "api-3.eye4.cn" in url:
                    return _FakeResp(200, {"token": "tok_3"})
            if "/PC/device/show" in url:
                if "api-1.eye4.cn" in url:
                    return _FakeResp(200, [{"uid": "CAM1", "password": "p1"}])
                if "api-3.eye4.cn" in url:
                    return _FakeResp(200, [{"uid": "CAM3", "password": "p3"}])
            if "authentication.eye4.cn/getInitstring" in url:
                raise urllib.error.HTTPError(url, 404, "missing", {}, None)
            raise AssertionError(f"unexpected url: {url}")

        with patch("urllib.request.urlopen", side_effect=_collect_all_then_token):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")

        self.assertEqual(summary_count_at_first_token, [len(cloud_import._API_AREAS)])
        self.assertEqual(token_hosts, ["api-1.eye4.cn", "api-3.eye4.cn"])
        self.assertEqual([(c.uid, c.user_id, c.login_token) for c in cams], [
            ("CAM1", "11", "tok_1"),
            ("CAM3", "33", "tok_3"),
        ])

    def test_cloud_multi_region_aggregation(self) -> None:
        import urllib.error
        import urllib.parse

        from okam import cloud_import

        class _FakeResp:
            def __init__(self, status: int, body: object) -> None:
                self.status = status
                self._raw = json.dumps(body).encode("utf-8")

            def read1(self, n: int) -> bytes:
                chunk, self._raw = self._raw[:n], self._raw[n:]
                return chunk

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

        def _dispatch(routes):
            calls: list[str] = []

            def _urlopen(req, timeout=10.0):
                url = req.full_url
                calls.append(url)
                parsed = urllib.parse.urlparse(url)
                handler = routes.get((parsed.netloc, parsed.path))
                if handler is None:
                    raise urllib.error.HTTPError(url, 404, "not found", {}, None)
                res = handler(url)
                if isinstance(res, Exception):
                    raise res
                status, body = res
                if status >= 400:
                    raise urllib.error.HTTPError(url, status, "err", {}, None)
                return _FakeResp(status, body)

            return calls, _urlopen

        # 1) Two hits, different userid/dbArea (plus duplicate summary hit), both token-ok.
        #    - Deterministic ascending dbArea order (api-2 before api-4).
        #    - Token called once per hit region.
        #    - Same (uid.strip(), user_id) deduped keeping first; same uid with different
        #      user_id both preserved with their own user_id/login_token.
        routes_both_ok = {
            ("api-1.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_2"}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-2.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": " CAM_A ", "nickname": "A2", "password": "pw_a2"},
                {"uid": "CAM_A", "nickname": "A2_dup", "password": "pw_a2_dup"},
                {"uid": "CAM_SHARED", "nickname": "S2", "password": "pw_s2"},
            ]),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": "CAM_SHARED", "nickname": "S4", "password": "pw_s4"},
                {"uid": "CAM_B", "nickname": "B4", "password": "pw_b4"},
            ]),
        }
        calls, fake = _dispatch(routes_both_ok)
        with patch("urllib.request.urlopen", side_effect=fake):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "shared-pw")
        self.assertEqual(
            [(c.uid, c.nickname, c.user_id, c.login_token, c.owner_password) for c in cams],
            [
                ("CAM_A", "A2", "200", "tok_2", "pw_a2"),
                ("CAM_SHARED", "S2", "200", "tok_2", "pw_s2"),
                ("CAM_SHARED", "S4", "400", "tok_4", "pw_s4"),
                ("CAM_B", "B4", "400", "tok_4", "pw_b4"),
            ],
        )
        self.assertEqual(sum("api-2.eye4.cn/login/token" in u for u in calls), 1)
        self.assertEqual(sum("api-4.eye4.cn/login/token" in u for u in calls), 1)

        # 2) Same (uid, user_id) across two dbAreas keeps lowest dbArea record.
        routes_same_uid_user = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 900, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 900, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_low"}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_high"}),
            ("api-2.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": "CAM_X", "nickname": "Low", "password": "pw_low"},
            ]),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": " CAM_X ", "nickname": "High", "password": "pw_high"},
            ]),
        }
        calls, fake = _dispatch(routes_same_uid_user)
        with patch("urllib.request.urlopen", side_effect=fake):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual(
            [(c.uid, c.nickname, c.user_id, c.login_token) for c in cams],
            [("CAM_X", "Low", "900", "tok_low")],
        )

        # 3) One hit 401 + other hit ok -> ok records only, no raise, no secrets in logs.
        secret_acct = "secret-multi@example.com"
        secret_pw = "SuperSecretMultiPw!"
        routes_partial_401 = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (401, {}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": "CAM_OK", "nickname": "OK", "password": "pw_ok"},
            ]),
        }
        calls, fake = _dispatch(routes_partial_401)
        with (
            self.assertLogs(cloud_import._LOGGER.name, level="DEBUG") as cm,
            patch("urllib.request.urlopen", side_effect=fake),
        ):
            cams = cloud_import.fetch_cloud_cameras(secret_acct, secret_pw)
        self.assertEqual([(c.uid, c.user_id, c.login_token) for c in cams], [
            ("CAM_OK", "400", "tok_4"),
        ])
        self.assertEqual(sum("api-2.eye4.cn/login/token" in u for u in calls), 1)
        self.assertEqual(sum("api-4.eye4.cn/login/token" in u for u in calls), 1)
        self.assertFalse(any(secret_acct in line or secret_pw in line for line in cm.output))
        field_logs = [line for line in cm.output if "device record fields" in line]
        self.assertEqual(len(field_logs), 1)
        self.assertIn("api-4.eye4.cn", field_logs[0])
        self.assertIn("['nickname', 'password', 'uid']", field_logs[0])
        self.assertNotIn("CAM_OK", field_logs[0])
        self.assertNotIn("pw_ok", field_logs[0])

        # 4) All hits 401 -> OkamCloudAuthError, token called once per region.
        routes_all_401 = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (401, {}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (401, {}),
        }
        calls, fake = _dispatch(routes_all_401)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudAuthError):
                cloud_import.fetch_cloud_cameras("user@example.com", "wrong")
        self.assertEqual(sum("api-2.eye4.cn/login/token" in u for u in calls), 1)
        self.assertEqual(sum("api-4.eye4.cn/login/token" in u for u in calls), 1)

        # 5) Hit transport fail on token + other hit ok -> ok records only.
        routes_transport_token = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: TimeoutError("timed out"),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": "CAM_4", "password": "pw_4"},
            ]),
        }
        calls, fake = _dispatch(routes_transport_token)
        with patch("urllib.request.urlopen", side_effect=fake):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual([c.uid for c in cams], ["CAM_4"])

        # 6) Hit transport fail on device/show + other hit ok -> ok records only.
        routes_transport_dev = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_2"}),
            ("api-2.eye4.cn", "/PC/device/show"): lambda u: urllib.error.URLError("reset"),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, [
                {"uid": "CAM_4", "password": "pw_4"},
            ]),
        }
        calls, fake = _dispatch(routes_transport_dev)
        with patch("urllib.request.urlopen", side_effect=fake):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual([c.uid for c in cams], ["CAM_4"])

        # 7) One hit 401 + other hit succeeds with zero devices -> returns [], no raise.
        routes_empty_ok = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (401, {}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, []),
        }
        calls, fake = _dispatch(routes_empty_ok)
        with patch("urllib.request.urlopen", side_effect=fake):
            self.assertEqual(cloud_import.fetch_cloud_cameras("user@example.com", "pw"), [])

        # 8) All hits fail transport/device-list (no 401) -> aggregated OkamCloudError.
        routes_all_hit_fail = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: TimeoutError("token timeout"),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_4"}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (502, {}),
        }
        calls, fake = _dispatch(routes_all_hit_fail)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_hits:
                cloud_import.fetch_cloud_cameras("user@example.com", "pw")
        self.assertNotIsInstance(ctx_hits.exception, cloud_import.OkamCloudAuthError)
        self.assertNotIsInstance(ctx_hits.exception, cloud_import.OkamCloudUserNotFound)
        self.assertIn("api-2:", str(ctx_hits.exception))
        self.assertIn("api-4:", str(ctx_hits.exception))

        # 9) Single hit token-ok + device/show 401 -> OkamCloudAuthError.
        routes_dev_401 = {
            ("api-3.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 300, "dbArea": 3}),
            ("api-3.eye4.cn", "/login/token"): lambda u: (200, {"token": "tok_3"}),
            ("api-3.eye4.cn", "/PC/device/show"): lambda u: (401, {}),
        }
        calls, fake = _dispatch(routes_dev_401)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudAuthError):
                cloud_import.fetch_cloud_cameras("user@example.com", "pw")

        # 10) Zero-hit semantics preserved through fetch_cloud_cameras:
        #     404 on 1-4 + api-5 NXDOMAIN -> OkamCloudUserNotFound.
        routes_zero_404 = {
            ("api-5.eye4.cn", "/user/summary"): lambda u: urllib.error.URLError("NXDOMAIN"),
        }
        calls, fake = _dispatch(routes_zero_404)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudUserNotFound):
                cloud_import.fetch_cloud_cameras("missing@example.com", "pw")

        #     All transport fail -> aggregated OkamCloudError retaining per-region failures.
        routes_zero_transport = {
            (f"api-{a}.eye4.cn", "/user/summary"): (
                (lambda u: urllib.error.URLError("NXDOMAIN"))
                if a == 5
                else (lambda u: TimeoutError("timed out"))
            )
            for a in cloud_import._API_AREAS
        }
        calls, fake = _dispatch(routes_zero_transport)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_zero:
                cloud_import.fetch_cloud_cameras("user@example.com", "pw")
        self.assertNotIsInstance(ctx_zero.exception, cloud_import.OkamCloudUserNotFound)
        for area in cloud_import._API_AREAS:
            self.assertIn(f"api-{area}:", str(ctx_zero.exception))

        # 11) Zero-success edge cells: token 404, token 200 missing token / non-dict,
        #     device-list 200 non-list JSON, and token-401 vs device-401 precedence
        #     (plus verification that md5(password) and login_token never leak into logs/errors).
        import hashlib

        secret_edge_pw = "EdgeSecretPw!42"
        secret_edge_md5 = hashlib.md5(secret_edge_pw.encode("utf-8")).hexdigest()
        secret_edge_tok = "tok_secret_value_999"

        # 11a) Single-hit token 404 -> OkamCloudError (not UserNotFound).
        routes_tok_404 = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (404, {}),
        }
        calls, fake = _dispatch(routes_tok_404)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_t404:
                cloud_import.fetch_cloud_cameras("user@example.com", secret_edge_pw)
        self.assertNotIsInstance(ctx_t404.exception, cloud_import.OkamCloudUserNotFound)
        self.assertNotIsInstance(ctx_t404.exception, cloud_import.OkamCloudAuthError)
        self.assertIn("HTTP 404", str(ctx_t404.exception))

        # 11b) Multi-hit token 200 missing token + device 200 non-list -> OkamCloudError;
        #      no password/md5/token in logs or exception.
        routes_malformed = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (200, {}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (200, {"token": secret_edge_tok}),
            ("api-4.eye4.cn", "/PC/device/show"): lambda u: (200, {"not": "a-list"}),
        }
        calls, fake = _dispatch(routes_malformed)
        with (
            self.assertLogs(cloud_import._LOGGER.name, level="DEBUG") as cm_edge,
            patch("urllib.request.urlopen", side_effect=fake),
        ):
            with self.assertRaises(cloud_import.OkamCloudError) as ctx_mal:
                cloud_import.fetch_cloud_cameras("user@example.com", secret_edge_pw)
        self.assertNotIsInstance(ctx_mal.exception, cloud_import.OkamCloudAuthError)
        self.assertIn("missing token", str(ctx_mal.exception))
        self.assertIn("non-list JSON body", str(ctx_mal.exception))
        for leak in (secret_edge_pw, secret_edge_md5, secret_edge_tok):
            self.assertNotIn(leak, str(ctx_mal.exception))
            self.assertFalse(any(leak in line for line in cm_edge.output))

        # 11c) Device-list 401 on lower area + token 401 on higher area -> token-401 message wins.
        routes_prec = {
            ("api-2.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 200, "dbArea": 2}),
            ("api-4.eye4.cn", "/user/summary"): lambda u: (200, {"userid": 400, "dbArea": 4}),
            ("api-2.eye4.cn", "/login/token"): lambda u: (200, {"token": secret_edge_tok}),
            ("api-2.eye4.cn", "/PC/device/show"): lambda u: (401, {}),
            ("api-4.eye4.cn", "/login/token"): lambda u: (401, {}),
        }
        calls, fake = _dispatch(routes_prec)
        with patch("urllib.request.urlopen", side_effect=fake):
            with self.assertRaises(cloud_import.OkamCloudAuthError) as ctx_prec:
                cloud_import.fetch_cloud_cameras("user@example.com", secret_edge_pw)
        self.assertIn("Invalid O-KAM account password", str(ctx_prec.exception))

    def test_hlp2p_parse_uid_and_beacon_roundtrip(self) -> None:
        import struct

        from okam import hlp2p

        self.assertEqual(hlp2p.parse_transport_uid("ABCD-012345-XYZ"), (b"ABCD", 12345))
        self.assertEqual(hlp2p.parse_transport_uid("ABCD012345"), (b"ABCD", 12345))
        self.assertIsNone(hlp2p.parse_transport_uid("bad"))

        pt = struct.pack("<II4sI", hlp2p._HLP2P_APP_ID, 0, b"ABCD", 12345)
        pkt = b"\x03" + hlp2p._aes_enc(hlp2p._HLP2P_KEY_418, pt)
        self.assertEqual(hlp2p.decode_beacon(pkt), ("ABCD-012345", b"ABCD", 12345))

        probe = hlp2p.build_discovery_probe()
        self.assertEqual(len(probe), 17)
        self.assertEqual(probe[0], 0x00)
        reply_pt = struct.pack("<I", hlp2p._HLP2P_APP_ID) + b"ABCD00012345"
        reply = b"\x01" + hlp2p._aes_enc(hlp2p._HLP2P_KEY_418, reply_pt) + b"XYZAB"
        self.assertEqual(hlp2p.decode_discovery_reply(reply), "ABCD-012345")

    def test_parse_subnet_cidr(self) -> None:
        from okam.discovery import parse_subnet_cidr

        net = parse_subnet_cidr("192.168.20.0/24")
        self.assertEqual(str(net), "192.168.20.0/24")
        net_star = parse_subnet_cidr("192.168.20.*")
        self.assertEqual(str(net_star), "192.168.20.0/24")
        with self.assertRaises(ValueError):
            parse_subnet_cidr("10.0.0.0/16")
        with self.assertRaises(ValueError):
            parse_subnet_cidr("not-a-subnet")


class TestOkamSessionReliability(unittest.TestCase):
    def _make_data_frame(self, cipher: P2PCipher, seq: int, body: bytes) -> bytes:
        inner = (
            b"\xd1\x00"
            + seq.to_bytes(2, "big")
            + b"\x01\x0a\x00\x00"
            + len(body).to_bytes(4, "little")
            + body
        )
        frame = b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner
        return cipher.encrypt(frame)

    def test_exit_sends_msg_close_before_closing_socket(self) -> None:
        from okam.session import OkamSession

        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        session = OkamSession(creds)
        events: list[tuple] = []
        fake_sock = MagicMock()
        fake_sock.sendto.side_effect = lambda data, addr: events.append(("sendto", data, addr))
        fake_sock.close.side_effect = lambda: events.append(("close",))
        session.sock = fake_sock
        session.peer = ("192.0.2.10", 40000)

        session.__exit__(None, None, None)

        self.assertEqual(len(events), 2)
        self.assertEqual(events[0][0], "sendto")
        self.assertEqual(events[0][1], session.cipher.encrypt(b"\xf1\xf0\x00\x00"))
        self.assertEqual(events[0][2], ("192.0.2.10", 40000))
        self.assertEqual(events[1], ("close",))
        self.assertIsNone(session.sock)
        self.assertIsNone(session.peer)

    def test_exit_handles_none_peer_and_sendto_oserror(self) -> None:
        from okam.session import OkamSession

        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")

        # peer is None: does not send, still closes
        session = OkamSession(creds)
        fake_sock = MagicMock()
        session.sock = fake_sock
        session.peer = None
        session.__exit__(None, None, None)
        fake_sock.sendto.assert_not_called()
        fake_sock.close.assert_called_once()
        self.assertIsNone(session.sock)
        self.assertIsNone(session.peer)

        # sendto raises OSError: swallowed, still closes and clears peer
        session2 = OkamSession(creds)
        fake_sock2 = MagicMock()
        fake_sock2.sendto.side_effect = OSError("network unreachable")
        session2.sock = fake_sock2
        session2.peer = ("192.0.2.10", 40000)
        session2.__exit__(None, None, None)
        fake_sock2.sendto.assert_called_once()
        fake_sock2.close.assert_called_once()
        self.assertIsNone(session2.sock)
        self.assertIsNone(session2.peer)

    def test_request_once_ignores_stale_eye4_auth_frame_when_expecting_2101(self) -> None:
        from okam.session import OkamError, OkamSession, SessionConfig

        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        session = OkamSession(creds, SessionConfig(request_timeout=0.3, grace_window=0.05))
        peer = ("192.0.2.10", 40000)
        stale_frame = self._make_data_frame(session.cipher, 0, b"result= 0;\r\neye4_auth=1;\r\n")
        target_frame = self._make_data_frame(session.cipher, 1, b"var cmd=2101;\r\nresult= 0;\r\n")

        # First recvfrom drains stale queue (TimeoutError); then stale frame; then target; then idle.
        queue: list[tuple[bytes, tuple[str, int]] | Exception] = [
            TimeoutError(),
            (stale_frame, peer),
            (target_frame, peer),
        ]

        def _recv(_bufsize: int):
            if queue:
                item = queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            time.sleep(0.01)
            raise TimeoutError()

        fake_sock = MagicMock()
        fake_sock.recvfrom.side_effect = _recv
        session.sock = fake_sock
        session.peer = peer

        body = session._request_once(
            b"GET /trans_cmd_string.cgi?cmd=2101&command=1&",
            expect="2101",
            grace=0.02,
        )
        self.assertIn("var cmd=2101;", body)
        self.assertIn("result= 0;", body)

        # Without the 2101 frame, the stale eye4_auth frame alone is rejected.
        stale_only_queue: list[tuple[bytes, tuple[str, int]] | Exception] = [
            TimeoutError(),
            (stale_frame, peer),
        ]

        def _recv_stale_only(_bufsize: int):
            if stale_only_queue:
                item = stale_only_queue.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            time.sleep(0.01)
            raise TimeoutError()

        fake_sock.recvfrom.side_effect = _recv_stale_only
        with self.assertRaisesRegex(OkamError, "2101"):
            session._request_once(
                b"GET /trans_cmd_string.cgi?cmd=2101&command=1&",
                expect="2101",
                grace=0.02,
            )

    def test_enter_sends_msg_close_when_eye4_auth_fails(self) -> None:
        from okam.session import OkamError, OkamSession

        creds = Credentials(
            host="192.0.2.10",
            owner_password="pw",
            user_id="1",
            login_token="tok",
        )
        session = OkamSession(creds)
        peer = ("192.0.2.10", 40000)
        reply = session.cipher.encrypt(b"\xf1\x41\x00\x00")
        fake_sock = MagicMock()
        fake_sock.recvfrom.return_value = (reply, peer)

        with (
            patch("okam.session.socket.socket", return_value=fake_sock),
            patch.object(
                session,
                "_authenticate_eye4",
                side_effect=OkamError("auth failed"),
            ),
        ):
            with self.assertRaisesRegex(OkamError, "auth failed"):
                session.__enter__()

        expected_close = session.cipher.encrypt(b"\xf1\xf0\x00\x00")
        self.assertEqual(fake_sock.sendto.call_args_list[-1].args, (expected_close, peer))
        fake_sock.close.assert_called_once()
        self.assertIsNone(session.sock)
        self.assertIsNone(session.peer)

    def test_reused_session_ignores_stale_duplicate_negative_result_frame(self) -> None:
        from okam.session import OkamError, OkamSession, SessionConfig

        creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        session = OkamSession(creds, SessionConfig(request_timeout=0.3, grace_window=0.05))
        peer = ("192.0.2.10", 40000)
        err_frame = self._make_data_frame(session.cipher, 0, b"var result=-1;\r\n")
        ok_frame = self._make_data_frame(
            session.cipher, 1, b"var result=0;\r\nvar deviceid='V-1';\r\n"
        )

        # Call 1 receives first copy of seq=0 result=-1 and raises immediately.
        q1: list[tuple[bytes, tuple[str, int]] | Exception] = [
            TimeoutError(),
            (err_frame, peer),
        ]

        def _make_recv(q):
            def _recv(_bufsize: int):
                if q:
                    item = q.pop(0)
                    if isinstance(item, Exception):
                        raise item
                    return item
                time.sleep(0.01)
                raise TimeoutError()

            return _recv

        fake_sock = MagicMock()
        fake_sock.recvfrom.side_effect = _make_recv(q1)
        session.sock = fake_sock
        session.peer = peer

        with self.assertRaisesRegex(OkamError, r"result=-1"):
            session._request_once(b"GET /get_status.cgi?a=1&", expect="deviceid", grace=0.02)

        # Call 2 on the same session receives a late retransmit of seq=0 result=-1
        # after the drain, followed by seq=1 result=0; must skip the stale error.
        q2: list[tuple[bytes, tuple[str, int]] | Exception] = [
            TimeoutError(),
            (err_frame, peer),
            (ok_frame, peer),
        ]
        fake_sock.recvfrom.side_effect = _make_recv(q2)
        body = session._request_once(
            b"GET /get_status.cgi?a=2&", expect="deviceid", grace=0.02
        )
        self.assertIn("deviceid='V-1'", body)

    def test_cloud_http_json_shrinks_socket_timeout_per_read_on_one_deadline(self) -> None:
        import types

        from okam import cloud_import

        clock = [500.0]
        seen_timeouts: list[float] = []

        class _FakeSock:
            def settimeout(self, val: float) -> None:
                seen_timeouts.append(val)

        class _TrickleResp:
            def __init__(self) -> None:
                self.status = 200
                self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=_FakeSock()))
                self._chunks = [b'{"ok":', b"true}", b""]

            def read1(self, _n: int) -> bytes:
                chunk = self._chunks.pop(0)
                if chunk:
                    clock[0] += 0.3
                return chunk

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

        def _urlopen(_req, timeout=10.0):
            clock[0] += 0.2  # connect + headers consume 0.2s of outer budget
            return _TrickleResp()

        with (
            patch.object(cloud_import.time, "monotonic", side_effect=lambda: clock[0]),
            patch("urllib.request.urlopen", side_effect=_urlopen),
        ):
            status, body = cloud_import._http_json("https://api-1.eye4.cn/test", timeout=1.0)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True})
        self.assertEqual(len(seen_timeouts), 3)
        self.assertAlmostEqual(seen_timeouts[0], 0.8, places=5)
        self.assertAlmostEqual(seen_timeouts[1], 0.5, places=5)
        self.assertAlmostEqual(seen_timeouts[2], 0.2, places=5)

        # If trickle exceeds the single outer deadline, fail with OkamCloudError.
        clock2 = [600.0]

        class _SlowTrickleResp(_TrickleResp):
            def read1(self, _n: int) -> bytes:
                clock2[0] += 0.6
                return b"{"

        with (
            patch.object(cloud_import.time, "monotonic", side_effect=lambda: clock2[0]),
            patch("urllib.request.urlopen", return_value=_SlowTrickleResp()),
        ):
            with self.assertRaises(cloud_import.OkamCloudError):
                cloud_import._http_json("https://api-1.eye4.cn/test", timeout=1.0)

    def test_nvr_client_uses_single_outer_deadline_across_login_and_command(self) -> None:
        from okam import nvr

        clock = [300.0]
        seen_settimeouts: list[float] = []
        session_key = nvr.derive_session_key(42)
        login_reply = nvr.build_frame(
            nvr.CMD_LOGIN, b'{"key":42}', nvr.NVR_LOGIN_KEY, ssrc=0
        )
        cmd_reply = nvr.build_frame(
            nvr.CMD_GET_OSD,
            b'{"alias":"Cam","NameEnable":1,"DateEnable":1,"eNamePos":3,"eDatePos":0}',
            session_key,
            ssrc=0,
        )
        stream = bytearray(login_reply + cmd_reply)

        class _FakeSock:
            def settimeout(self, val: float) -> None:
                seen_settimeouts.append(val)

            def sendall(self, _data: bytes) -> None:
                clock[0] += 0.2

            def recv(self, n: int) -> bytes:
                clock[0] += 0.1
                out = bytes(stream[:n])
                del stream[:n]
                return out

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

        def _connect(_addr, timeout=3.0):
            seen_settimeouts.append(timeout)
            clock[0] += 0.3
            return _FakeSock()

        client = nvr.OkamNvrClient("camera.invalid", timeout=2.0)
        with (
            patch.object(nvr.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(nvr.socket, "create_connection", side_effect=_connect),
        ):
            osd = client.get_osd()
        self.assertEqual(osd.alias, "Cam")
        # Every subsequent timeout must strictly shrink from the single outer 2.0s deadline.
        self.assertAlmostEqual(seen_settimeouts[0], 2.0, places=5)
        self.assertLess(seen_settimeouts[-1], 1.3)
        for prev, curr in zip(seen_settimeouts, seen_settimeouts[1:]):
            self.assertLessEqual(curr, prev)


if __name__ == "__main__":
    unittest.main()
