"""Unit tests for the local TCP 9001 NVR protocol client (okam.nvr)."""

from __future__ import annotations

import json
import socket
import struct
import sys
import threading
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"))

from okam.nvr import (
    CMD_GET_OSD,
    CMD_LOGIN,
    CMD_SET_OSD,
    MAX_OSD_TEXT_LEN,
    NVR_LOGIN_KEY,
    NVR_MAGIC,
    NvrError,
    OkamNvrClient,
    OsdConfig,
    build_frame,
    derive_session_key,
    read_frame,
    xor_crypt,
)


class TestNvrProtocol(unittest.TestCase):
    def test_derive_session_key_matches_live_capture(self) -> None:
        # Verified against live 0x1011 (get_status) capture on ZH161.8.53.31
        key = derive_session_key(1644822528, device_id=0)
        ct = bytes.fromhex(
            "76a58d426e3bf32c3457a5d7e30600d35fe29c737b75a23e2245eba5f52c20c678f5cd2c3f2a"
        )
        pt = xor_crypt(ct, key)
        self.assertEqual(pt, b'{"bTalk":0,"bPtzReset":0,"bPtzTour":0}')

    def test_osd_config_clamping_and_types(self) -> None:
        osd = OsdConfig(
            alias="A" * 100,
            name_enable=True,
            date_enable=False,
            name_pos=99,
            date_pos=-2,
        )
        payload = osd.to_payload()
        self.assertEqual(len(payload["alias"]), MAX_OSD_TEXT_LEN)
        self.assertIs(type(payload["NameEnable"]), int)
        self.assertIs(type(payload["DateEnable"]), int)
        self.assertEqual(payload["NameEnable"], 1)
        self.assertEqual(payload["DateEnable"], 0)
        self.assertEqual(payload["eNamePos"], 3)
        self.assertEqual(payload["eDatePos"], 0)

    def test_frame_roundtrip_and_bad_crc(self) -> None:
        frame = build_frame(CMD_GET_OSD, b"{}", NVR_LOGIN_KEY)
        a, b = socket.socketpair()
        try:
            a.sendall(frame)
            cmd, ssrc, body = read_frame(b)
            self.assertEqual(cmd, CMD_GET_OSD)
            self.assertEqual(ssrc, 0)
            self.assertEqual(xor_crypt(body, NVR_LOGIN_KEY), b"{}")

            # Corrupt CRC byte
            bad = bytearray(frame)
            bad[16] ^= 0xFF
            a.sendall(bytes(bad))
            with self.assertRaises(NvrError):
                read_frame(b)
        finally:
            a.close()
            b.close()

    def test_client_get_and_set_osd_against_mock_server(self) -> None:
        state = {
            "alias": "",
            "DateEnable": 1,
            "NameEnable": 0,
            "eDatePos": 0,
            "eNamePos": 3,
        }
        login_key_int = 1644822528
        sess_key = derive_session_key(login_key_int)

        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(4)
        srv.settimeout(5.0)

        def _serve_two() -> None:
            for _ in range(2):
                conn, _ = srv.accept()
                with conn:
                    cmd, _, enc = read_frame(conn)
                    assert cmd == CMD_LOGIN
                    login_req = json.loads(xor_crypt(enc, NVR_LOGIN_KEY).decode())
                    assert login_req["user"] == "admin"
                    reply = json.dumps({"key": login_key_int}).encode()
                    conn.sendall(build_frame(CMD_LOGIN, reply, NVR_LOGIN_KEY))

                    cmd2, _, enc2 = read_frame(conn)
                    if cmd2 == CMD_GET_OSD:
                        body = json.dumps(state, separators=(",", ":")).encode()
                        conn.sendall(build_frame(CMD_GET_OSD, body, sess_key))
                    elif cmd2 == CMD_SET_OSD:
                        req = json.loads(xor_crypt(enc2, sess_key).decode())
                        state.update(req)
                        conn.sendall(build_frame(CMD_SET_OSD, b"", sess_key))

        t = threading.Thread(target=_serve_two, daemon=True)
        t.start()
        try:
            client = OkamNvrClient("127.0.0.1", port=port, timeout=2.0)
            osd = client.get_osd()
            self.assertEqual(osd.alias, "")
            self.assertFalse(osd.name_enable)
            self.assertTrue(osd.date_enable)
            self.assertEqual(osd.name_pos, 3)

            client.set_osd(
                OsdConfig(
                    alias="Porch | 22C",
                    name_enable=True,
                    date_enable=True,
                    name_pos=0,
                    date_pos=2,
                )
            )
            self.assertEqual(state["alias"], "Porch | 22C")
            self.assertEqual(state["NameEnable"], 1)
            self.assertEqual(state["eDatePos"], 2)
        finally:
            t.join(timeout=3.0)
            srv.close()

    def test_bad_magic_rejected(self) -> None:
        hdr16 = struct.pack("<IIII", NVR_MAGIC ^ 1, CMD_GET_OSD, 0, 0)
        crc = zlib.crc32(hdr16) & 0xFFFFFFFF
        a, b = socket.socketpair()
        try:
            a.sendall(hdr16 + struct.pack("<I", crc))
            with self.assertRaises(NvrError):
                read_frame(b)
        finally:
            a.close()
            b.close()


if __name__ == "__main__":
    unittest.main()
