"""Unit tests for the pure-Python okam protocol package (no hardware required)."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"))

from okam import adopt as okam_adopt
from okam.cipher import P2PCipher
from okam.commands import OkamClient
from okam.onvif import OnvifPtzClient, _wsse_header
from okam.qr import build_wifi_qr_payload, normalize_bssid
from okam.session import Credentials, encode_query, parse_vars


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

        self.client.telnet(self.session, False)
        _, params = self.session.request.call_args.args
        self.assertEqual(dict(params)["command"], "2")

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


class TestAdopt(unittest.TestCase):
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
            res = okam_adopt.adopt("192.0.2.10", "123456", "Cam")

        self.assertEqual(res.credentials.vuid, "TESTVUID")
        self.assertNotEqual(res.credentials.owner_password, "888888")
        self.assertFalse(res.rtsp_unlocked)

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

        def _fake_http(url, *, data=None, timeout=10.0):
            if "api-1.eye4.cn/user/summary" in url:
                return 404, {}
            if "api-2.eye4.cn/user/summary" in url:
                return 200, {"userid": 12345678, "dbArea": 3}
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
            raise AssertionError(f"unexpected url: {url}")

        with patch.object(cloud_import, "_http_json", side_effect=_fake_http):
            cams = cloud_import.fetch_cloud_cameras("user@example.com", "pw")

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


if __name__ == "__main__":
    unittest.main()
