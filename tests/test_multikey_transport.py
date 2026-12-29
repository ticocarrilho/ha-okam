"""Unit tests for multi-key PPPP transport, discovery, readiness, and cloud classification.

All UIDs, hosts, payloads, and initstrings are synthetic fixtures only.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import threading
import time
import types
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.cipher import (  # noqa: E402
    DEFAULT_P2P_KEY,
    KNOWN_PPP_KEYS,
    P2P_KEY,
    P2PCipher,
    build_pppp_key_order,
    match_pppp_discovery_reply,
    normalize_p2p_key,
)
from okam.cloud_import import (  # noqa: E402
    _LOGGER as CLOUD_LOGGER,
)
from okam.cloud_import import (  # noqa: E402
    CloudCameraRecord,
    classify_initstring,
    fetch_cloud_cameras,
    resolve_cloud_transport,
)
from okam.discovery import (  # noqa: E402
    discover,
    discover_pppp_with_details,
    discover_pppp_with_fingerprints,
    discover_subnet_with_details,
)
from okam.hlp2p import _HLP2P_APP_ID, _HLP2P_KEY_418, _aes_enc  # noqa: E402
from okam.session import Credentials, OkamSession, SessionConfig  # noqa: E402


def _independent_effective_key(key_name: str) -> list[int]:
    """Compute the 4-byte PPPP effective key independently from specification."""
    raw = key_name.encode("ascii")[:21]
    k0 = sum(raw) & 0xFF
    k1 = (-sum(raw)) & 0xFF
    k2 = sum(b // 3 for b in raw) & 0xFF
    k3 = 0
    for b in raw:
        k3 ^= b
    return [k0, k1, k2, k3]


def _synthetic_f141(tag: bytes, vendor: bytes = b"SYNT") -> bytes:
    body = (b"\x00\x00\x01\x02\x03\x04" + tag).ljust(16, b"\x00")[:16]
    return b"\xf1\x41\x00\x14" + vendor + body


def _synthetic_f142(tag: bytes = b"SYNTH00001") -> bytes:
    body = tag.ljust(20, b"\x00")[:20]
    return b"\xf1\x42\x00\x14" + body


def _fake_hlp2p_reply(uid_text: str) -> bytes:
    pt = struct.pack("<I", _HLP2P_APP_ID) + uid_text.encode("ascii").ljust(12, b"\x00")[:12]
    return b"\x01" + _aes_enc(_HLP2P_KEY_418, pt) + b"\x00\x00\x00\x00\x00"


class _FakeHttpResp:
    def __init__(self, status: int, body: object) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read1(self, n: int) -> bytes:
        chunk, self._raw = self._raw[:n], self._raw[n:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class TestMultiKeyCipher(unittest.TestCase):
    def test_known_keys_have_distinct_effective_keys_and_probes(self) -> None:
        self.assertEqual(
            KNOWN_PPP_KEYS,
            ("vstarcam2018", "vstarcam2019", "vstarcam2021", "veepai2023", "veepai2024"),
        )
        effective_keys = set()
        probes = set()
        for key_name in KNOWN_PPP_KEYS:
            expected_k = _independent_effective_key(key_name)
            cipher = P2PCipher(key_name)
            self.assertEqual(cipher.key, expected_k)
            effective_keys.add(tuple(cipher.key))
            probe = cipher.encrypt(b"\xf1\x30\x00\x00")
            self.assertEqual(cipher.decrypt(probe), b"\xf1\x30\x00\x00")
            probes.add(probe)
        self.assertEqual(len(effective_keys), 5)
        self.assertEqual(len(probes), 5)

    def test_default_key_byte_identical(self) -> None:
        c_default = P2PCipher()
        c_bytes = P2PCipher(P2P_KEY)
        c_str = P2PCipher(DEFAULT_P2P_KEY)
        for sample in (
            b"\xf1\x30\x00\x00",
            b"\xf1\xd1\x00\x06\xd1\x07\x00\x01\xaa\xaa",
            b"GET /get_status.cgi?loginuse=admin&loginpas=888888&",
        ):
            self.assertEqual(c_default.encrypt(sample), c_bytes.encrypt(sample))
            self.assertEqual(c_default.encrypt(sample), c_str.encrypt(sample))

    def test_dynamic_key_roundtrip_and_order(self) -> None:
        dyn = P2PCipher("dynkey2026")
        sample = b"\xf1\x41\x00\x14SYNT" + b"\x11" * 16
        self.assertEqual(dyn.decrypt(dyn.encrypt(sample)), sample)
        self.assertEqual(normalize_p2p_key(""), DEFAULT_P2P_KEY)
        self.assertEqual(normalize_p2p_key("  veepai2024 "), "veepai2024")
        self.assertEqual(normalize_p2p_key("veepai\u00e92024"), "veepai2024")
        self.assertEqual(normalize_p2p_key("\u00e9\u00e9"), DEFAULT_P2P_KEY)
        order = build_pppp_key_order("veepai2024")
        self.assertEqual(order[0], "veepai2024")
        self.assertEqual(len(order), 5)
        self.assertEqual(set(order), set(KNOWN_PPP_KEYS))

    def test_match_prefers_strict_length_header(self) -> None:
        c_2019 = P2PCipher("vstarcam2019")
        c_2024 = P2PCipher("veepai2024")
        pkt = c_2024.encrypt(_synthetic_f141(b"B240"))
        matched = match_pppp_discovery_reply(
            pkt, [("vstarcam2019", c_2019), ("veepai2024", c_2024)]
        )
        self.assertIsNotNone(matched)
        assert matched is not None
        self.assertEqual(matched[0], "veepai2024")
        self.assertEqual(matched[2][:2], b"\xf1\x41")


class TestMultiKeyDiscovery(unittest.TestCase):
    def test_broadcast_discovery_identifies_key_per_host(self) -> None:
        plain_a = _synthetic_f141(b"AAAA")
        plain_b = _synthetic_f141(b"BBBB")
        pkt_a = P2PCipher("vstarcam2019").encrypt(plain_a)
        pkt_b = P2PCipher("veepai2024").encrypt(plain_b)
        sent_payloads: list[bytes] = []
        queue = [
            (pkt_a, ("198.51.100.10", 12345)),
            (pkt_b, ("198.51.100.20", 12346)),
        ]

        class _FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return None

            def setsockopt(self, *_a):
                pass

            def settimeout(self, *_a):
                pass

            def sendto(self, data, _addr):
                sent_payloads.append(data)
                return len(data)

            def recvfrom(self, _n):
                if queue:
                    return queue.pop(0)
                raise TimeoutError

        start = time.monotonic()
        with patch("okam.discovery.socket.socket", return_value=_FakeSock()):
            hosts, fps, keys = discover_pppp_with_details(timeout=0.15)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.4)
        self.assertEqual(hosts, ["198.51.100.10", "198.51.100.20"])
        self.assertEqual(
            keys,
            {
                "198.51.100.10": "vstarcam2019",
                "198.51.100.20": "veepai2024",
            },
        )
        self.assertEqual(
            fps["198.51.100.10"], hashlib.sha256(plain_a[8:]).hexdigest()[:32]
        )
        self.assertEqual(
            fps["198.51.100.20"], hashlib.sha256(plain_b[8:]).hexdigest()[:32]
        )
        expected_probes = {P2PCipher(k).encrypt(b"\xf1\x30\x00\x00") for k in KNOWN_PPP_KEYS}
        self.assertTrue(expected_probes.issubset(set(sent_payloads)))

        # Existing discover() and discover_pppp_with_fingerprints() shapes preserved
        queue[:] = [(pkt_a, ("198.51.100.10", 12345))]
        with patch("okam.discovery.socket.socket", return_value=_FakeSock()):
            self.assertEqual(discover(timeout=0.05), ["198.51.100.10"])
        queue[:] = [(pkt_b, ("198.51.100.20", 12346))]
        with patch("okam.discovery.socket.socket", return_value=_FakeSock()):
            h2, f2 = discover_pppp_with_fingerprints(timeout=0.05)
        self.assertEqual(h2, ["198.51.100.20"])
        self.assertIn("198.51.100.20", f2)

    def test_subnet_discovery_identifies_keys_and_separates_hlp2p(self) -> None:
        pkt_2021 = P2PCipher("vstarcam2021").encrypt(_synthetic_f141(b"C210"))
        pkt_2023 = P2PCipher("veepai2023").encrypt(_synthetic_f141(b"D230"))
        pkt_hlp = _fake_hlp2p_reply("VPTN000123")

        class _FakeSock:
            def __init__(self, idx: int) -> None:
                self.idx = idx
                self.packets = (
                    [
                        (pkt_2021, ("192.0.2.10", 20001)),
                        (pkt_2023, ("192.0.2.11", 20002)),
                    ]
                    if idx == 0
                    else [(pkt_hlp, ("192.0.2.12", 65530))]
                )

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return None

            def setblocking(self, _flag):
                pass

            def sendto(self, data, _addr):
                return len(data)

            def recvfrom(self, _n):
                if self.packets:
                    return self.packets.pop(0)
                raise BlockingIOError

        socks = [_FakeSock(0), _FakeSock(1)]
        idx = 0

        def _make_sock(*_a, **_kw):
            nonlocal idx
            s = socks[idx]
            idx += 1
            return s

        def _fake_select(rlist, _w, _x, _t):
            ready = [s for s in rlist if s.packets]
            if not ready:
                time.sleep(0.01)
            return ready, [], []

        with (
            patch("okam.discovery.socket.socket", side_effect=_make_sock),
            patch("okam.discovery.select.select", side_effect=_fake_select),
        ):
            hosts, hlp_uids, fps, keys = discover_subnet_with_details(
                "192.0.2.0/28", timeout=0.08
            )
        self.assertEqual(hosts, ["192.0.2.10", "192.0.2.11", "192.0.2.12"])
        self.assertEqual(hlp_uids, {"192.0.2.12": "VPTN-000123"})
        self.assertEqual(
            keys,
            {"192.0.2.10": "vstarcam2021", "192.0.2.11": "veepai2023"},
        )
        self.assertNotIn("192.0.2.12", keys)
        self.assertNotIn("192.0.2.12", fps)


class TestSessionFallbackAndReadiness(unittest.TestCase):
    def test_pppp_pins_resolved_target_through_drain_and_control(self):
        cipher = P2PCipher()
        peer = ("192.0.2.50", 40234)
        stray = ("192.0.2.51", 40234)
        wrong_port = (peer[0], 40235)
        hello = cipher.encrypt(_synthetic_f142())
        body = b"\xf1\xd0\x00\x15\xd1\x00" + bytes(10)
        sock = MagicMock()
        sock.recvfrom.side_effect = [
            (hello, stray), (hello, peer), (hello, stray), (hello, wrong_port), TimeoutError(),
            (cipher.encrypt(body + b"result=-2;"), wrong_port),
            (cipher.encrypt(body + b"result=0;"), peer),
        ]
        with (
            patch("okam.session.socket.socket", return_value=sock),
            patch("okam.session.socket.gethostbyname", return_value=peer[0]) as resolve,
            OkamSession(Credentials("camera.invalid", "example", "1")) as session,
        ):
            self.assertEqual(session.peer, peer)
            self.assertEqual(session.request("get_status.cgi", []), "result=0;")
            self.assertEqual(session.peer, peer)
        resolve.assert_called_once_with("camera.invalid")
        self.assertEqual({c.args[1] for c in sock.sendto.call_args_list}, {peer, (peer[0], 32108)})

    def test_hlp2p_rejects_wrong_probe_handshake_open_and_control_sources(self):
        from okam.hlp2p import Hlp2pSession, probe_hlp2p
        from okam.session import OkamError

        ip = "192.0.2.55"
        target = (ip, 65530)
        stray = ("192.0.2.56", 65530)
        peer = (ip, 40777)
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.recvfrom.side_effect = [
            (_fake_hlp2p_reply("TEST-000001"), stray),
            (_fake_hlp2p_reply("TEST-000002"), target),
            (b"\x05" + struct.pack("<H", 40999), stray),
            (b"\x05" + struct.pack("<H", peer[1]), target),
            (b"\x12", target), (b"\x12", peer), TimeoutError(),
            (b"\x0b", target), (b"\x0b", stray), TimeoutError(),
        ]
        clock = [0.0]
        def receive(_size):
            if not packets:
                clock[0] += 1
                raise TimeoutError
            packet = packets.pop(0)
            if isinstance(packet, TimeoutError):
                raise packet
            return packet

        packets = list(sock.recvfrom.side_effect)
        sock.recvfrom.side_effect = receive
        creds = Credentials(ip, "example", "1", transport_uid="TEST-000002")
        with (
            patch("okam.hlp2p.socket.socket", return_value=sock),
            patch("okam.hlp2p.time.monotonic", side_effect=lambda: clock[0]),
        ):
            self.assertEqual(probe_hlp2p(ip), "TEST-000002")
            with Hlp2pSession(creds) as session:
                self.assertEqual(session.peer, peer)
                self.assertEqual(sock.recvfrom.call_count, 6)
                sock.sendto.reset_mock()
                with self.assertRaises(OkamError):
                    session.request("set_wifi.cgi", [])
                # One keepalive + one header/data pair, no response to stray packets.
                self.assertEqual(sock.sendto.call_count, 3)
                self.assertEqual({c.args[1] for c in sock.sendto.call_args_list}, {peer})

    def test_session_falls_back_to_second_key_within_budget(self) -> None:
        cam_cipher = P2PCipher("veepai2024")
        probe_2019 = P2PCipher("vstarcam2019").encrypt(b"\xf1\x30\x00\x00")
        probe_2024 = cam_cipher.encrypt(b"\xf1\x30\x00\x00")
        peer = ("192.0.2.50", 40123)
        rx_queue: list[tuple[bytes, tuple[str, int]]] = []
        tx_log: list[bytes] = []

        class _FakeSock:
            def settimeout(self, _t):
                pass

            def sendto(self, data, _addr):
                tx_log.append(data)
                if data == probe_2024:
                    rx_queue.append((cam_cipher.encrypt(_synthetic_f141(b"V240")), peer))
                else:
                    plain = cam_cipher.decrypt(data)
                    if plain[:2] == b"\xf1\xd0" and b"get_status.cgi" in plain:
                        body = b"var result=0;\nvar deviceid=\"SYNT00001\";\n"
                        inner = b"\xd1\x00\x00\x00" + (b"\x00" * 8) + body
                        frame = b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner
                        rx_queue.append((cam_cipher.encrypt(frame), peer))
                return len(data)

            def recvfrom(self, _n):
                if rx_queue:
                    return rx_queue.pop(0)
                time.sleep(0.03)
                raise TimeoutError

            def close(self):
                pass

        creds = Credentials(host="192.0.2.50", owner_password="pw", user_id="1")
        cfg = SessionConfig(discovery_timeout=0.8, request_timeout=0.5, grace_window=0.05)
        start = time.monotonic()
        with patch("okam.session.socket.socket", return_value=_FakeSock()):
            with OkamSession(creds, cfg) as session:
                self.assertEqual(session.p2p_key, "veepai2024")
                resp = session.request(
                    "get_status.cgi", [("loginuse", "admin")], expect="deviceid"
                )
                self.assertIn("result=0", resp)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.8)
        self.assertEqual(tx_log[0], probe_2019)
        self.assertIn(probe_2024, tx_log)
        self.assertEqual(tx_log[-1], cam_cipher.encrypt(b"\xf1\xf0\x00\x00"))

    def test_default_key_succeeds_without_fallback_probes(self) -> None:
        c_2019 = P2PCipher("vstarcam2019")
        peer = ("192.0.2.51", 40124)
        probe_2019 = c_2019.encrypt(b"\xf1\x30\x00\x00")
        tx_log: list[bytes] = []
        rx_queue: list[tuple[bytes, tuple[str, int]]] = []

        class _FakeSock:
            def settimeout(self, _t):
                pass

            def sendto(self, data, _addr):
                tx_log.append(data)
                if data == probe_2019:
                    rx_queue.append((c_2019.encrypt(_synthetic_f141(b"V190")), peer))
                return len(data)

            def recvfrom(self, _n):
                if rx_queue:
                    return rx_queue.pop(0)
                raise TimeoutError

            def close(self):
                pass

        creds = Credentials(host="192.0.2.51", owner_password="pw", user_id="1")
        with patch("okam.session.socket.socket", return_value=_FakeSock()):
            with OkamSession(creds, SessionConfig(discovery_timeout=0.5)) as session:
                self.assertEqual(session.p2p_key, "vstarcam2019")
        other_probes = {
            P2PCipher(k).encrypt(b"\xf1\x30\x00\x00")
            for k in KNOWN_PPP_KEYS
            if k != "vstarcam2019"
        }
        self.assertTrue(other_probes.isdisjoint(set(tx_log)))

    def test_f142_is_acked_with_f143_on_open_and_mid_session(self) -> None:
        cipher = P2PCipher("veepai2024")
        peer = ("192.0.2.52", 40125)
        f142_pkt = cipher.encrypt(_synthetic_f142())
        expected_f143 = cipher.encrypt(b"\xf1\x43\x00\x00")
        sent: list[tuple[bytes, tuple[str, int]]] = []
        rx_queue: list[tuple[bytes, tuple[str, int]]] = []

        def _make_sock_sendto(data, addr):
            sent.append((data, addr))
            if data == cipher.encrypt(b"\xf1\x30\x00\x00"):
                rx_queue.append((f142_pkt, peer))
            else:
                plain = cipher.decrypt(data)
                if plain[:2] == b"\xf1\xd0" and b"get_status.cgi" in plain:
                    body = b"var result=0;\n"
                    inner = b"\xd1\x00\x00\x00" + (b"\x00" * 8) + body
                    rx_queue.append((f142_pkt, peer))
                    rx_queue.append(
                        (
                            cipher.encrypt(
                                b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner
                            ),
                            peer,
                        )
                    )
            return len(data)

        class _FakeSock:
            def settimeout(self, _t):
                pass

            def sendto(self, data, addr):
                return _make_sock_sendto(data, addr)

            def recvfrom(self, _n):
                if rx_queue:
                    return rx_queue.pop(0)
                raise TimeoutError

            def close(self):
                pass

        creds = Credentials(
            host="192.0.2.52",
            owner_password="pw",
            user_id="1",
            p2p_key="veepai2024",
        )
        with patch("okam.session.socket.socket", return_value=_FakeSock()):
            with OkamSession(creds, SessionConfig(request_timeout=0.2, grace_window=0.02)) as session:
                self.assertIn((expected_f143, peer), sent)
                # Mid-session F1 42 during _request_once
                sent.clear()
                out = session.request("get_status.cgi", [("a", "1")], expect="result=")
                self.assertIn("result=0", out)
                self.assertIn((expected_f143, peer), sent)
                # Stale drain F1 42
                sent.clear()
                self.assertTrue(session._handle_stale(f142_pkt, peer))
                self.assertIn((expected_f143, peer), sent)


class TestCloudInitstringResolution(unittest.TestCase):
    def test_classify_initstring_cases(self) -> None:
        self.assertEqual(
            classify_initstring("ABCDEFGHIJKLMNOP:veepai2024"), ("cs2", "veepai2024")
        )
        self.assertEqual(
            classify_initstring("ABCDEFGHIJKLMNOP:vstarcam2021"), ("cs2", "vstarcam2021")
        )
        self.assertEqual(
            classify_initstring("ABCDEFGHIJKLMNOP:dynkey2026"), ("cs2", "dynkey2026")
        )
        self.assertEqual(classify_initstring("DAS-0123456789ABCDEF"), ("hlp2p", ""))
        self.assertEqual(classify_initstring("SERVERLIST-$$"), ("ilnk", ""))
        for garbage in (
            "",
            "   ",
            "https://example.com:8443",
            "ABCDEFGHIJKLMNOP:",
            ":veepai2024",
            "ABCDEFGHIJKLMNOP:12345",
            "ABCDEFGHIJKLMNOP:bad key!",
            "error:timeout",
            "ABCDEFG:veepai2024",
            "\u00c9\u00c9\u00c9\u00c9\u00c9\u00c9\u00c9\u00c9:veepai2024",
            "not-an-initstring",
        ):
            self.assertEqual(classify_initstring(garbage), ("unknown", ""), garbage)

    def test_resolve_cloud_transport_vuid_and_cs2_and_logging(self) -> None:
        called: list[tuple[str, bytes | None]] = []

        def _fake_urlopen(req, timeout=10.0):
            called.append((req.full_url, req.data))
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.netloc == "vuid.eye4.cn":
                return _FakeHttpResp(200, {"uid": "VPTN000123SYNTH"})
            if parsed.netloc == "authentication.eye4.cn":
                body = json.loads(req.data.decode("utf-8"))
                prefix = body["uid"][0]
                if prefix == "VPTN":
                    return _FakeHttpResp(200, ["DAS-FAKEINITBLOB0123456789"])
                if prefix == "VSKM":
                    return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOPQRST:veepai2024"])
                raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)
            raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)

        full_vuid = "VD1234567890SYNTHX"
        with (
            self.assertLogs(CLOUD_LOGGER.name, level="DEBUG") as cm,
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            res_hlp = resolve_cloud_transport(full_vuid)
            res_cs2 = resolve_cloud_transport("VSKM000999SYNTH")
            res_err = resolve_cloud_transport("ZZZZ000111SYNTH")

        self.assertEqual(res_hlp, ("hlp2p", "", "VPTN000123SYNTH"))
        self.assertEqual(res_cs2, ("cs2", "veepai2024", ""))
        self.assertEqual(res_err, ("unknown", "", ""))
        logs = "\n".join(cm.output)
        self.assertNotIn(full_vuid, logs)
        self.assertNotIn("VPTN000123SYNTH", logs)
        self.assertNotIn("VSKM000999SYNTH", logs)
        self.assertNotIn("ABCDEFGHIJKLMNOPQRST", logs)
        self.assertNotIn("DAS-FAKEINITBLOB", logs)
        self.assertIn("veepai2024", logs)
        self.assertIn("hlp2p", logs)
        # Non-VUID CS2 UID must not hit vuid.eye4.cn
        self.assertEqual(sum("vuid.eye4.cn" in url for url, _ in called), 1)

    def test_fetch_cloud_cameras_populates_transport_fields(self) -> None:
        def _fake_urlopen(req, timeout=10.0):
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(
                    200,
                    [
                        {"uid": "VSKM000111SYNT", "nickname": "Cam24", "password": "p1"},
                        {"uid": "VF1234567890SYNTX", "nickname": "CamHlp", "password": "p2"},
                    ],
                )
            if parsed.netloc == "vuid.eye4.cn":
                return _FakeHttpResp(200, {"uid": "VPTN000222SYNT"})
            if parsed.path == "/getInitstring":
                prefix = json.loads(req.data.decode("utf-8"))["uid"][0]
                if prefix == "VSKM":
                    return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOP:veepai2024"])
                if prefix == "VPTN":
                    return _FakeHttpResp(200, ["DAS-SYNTHBLOB00001"])
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            cams = fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual(len(cams), 2)
        self.assertEqual(cams[0].p2p_key, "veepai2024")
        self.assertEqual(cams[0].transport_uid, "")
        self.assertEqual(cams[1].p2p_key, "")
        self.assertEqual(cams[1].transport_uid, "VPTN000222SYNT")

    def test_cloud_password_candidates_priority_and_fallbacks(self) -> None:
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from okam.cloud_import import _extract_password_candidates

        def _enc(plain: str, key_str: str) -> str:
            key = hashlib.md5(f"{key_str}_+Vstarcam++20200715".encode()).digest()
            padder = padding.PKCS7(128).padder()
            padded = padder.update(plain.encode()) + padder.finalize()
            enc = Cipher(algorithms.AES(key), modes.CBC(b"\x00" * 16)).encryptor()
            return (enc.update(padded) + enc.finalize()).hex()

        # 1) security encrypted with userid when doubleCheck != userid
        c_uid = _extract_password_candidates(
            {
                "security": _enc("UserIdPass1", "999999"),
                "doubleCheck": "0",
                "password": "",
            },
            "999999",
        )
        self.assertEqual(c_uid, ("UserIdPass1",))

        # 2) stale derived security + live item password both ordered
        c_stale = _extract_password_candidates(
            {
                "security": _enc("StalePass1", "111222"),
                "doubleCheck": "111222",
                "password": "LiveItemPass2",
            },
            "111222",
        )
        self.assertEqual(c_stale, ("StalePass1", "LiveItemPass2"))

        # 3) securityPwd prioritized ahead of security and item password
        c_secpwd = _extract_password_candidates(
            {
                "securityPwd": _enc("SecPwdFirst1", "111222"),
                "security": _enc("SecSecond2", "111222"),
                "doubleCheck": "111222",
                "password": "ItemThird3",
            },
            "111222",
        )
        self.assertEqual(c_secpwd, ("SecPwdFirst1", "SecSecond2", "ItemThird3"))

        # 4) printable non-alnum decrypt kept AFTER alnum decrypts and item password
        c_nonalnum = _extract_password_candidates(
            {
                "securityPwd": _enc("Sym!Pass", "111222"),
                "security": _enc("AlnumGood1", "111222"),
                "doubleCheck": "111222",
                "password": "ItemLive2",
            },
            "111222",
        )
        self.assertEqual(c_nonalnum, ("AlnumGood1", "ItemLive2", "Sym!Pass"))

        # 5) empty security and empty password -> factory 888888 fallback (no drop)
        def _fake_urlopen(req, timeout=10.0):
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(
                    200,
                    [
                        {
                            "uid": "VSKM000111SYNT",
                            "nickname": "EmptyCreds",
                            "security": "",
                            "password": "",
                        },
                        {
                            "uid": "VSKM000222SYNT",
                            "nickname": "DupCreds",
                            "security": _enc("SamePwd1", "100"),
                            "doubleCheck": "100",
                            "password": "SamePwd1",
                        },
                    ],
                )
            if parsed.path == "/getInitstring":
                return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOP:vstarcam2018"])
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            cams = fetch_cloud_cameras("user@example.com", "pw")
        by_nick = {c.nickname: c for c in cams}
        self.assertEqual(by_nick["EmptyCreds"].owner_password, "888888")
        self.assertEqual(by_nick["EmptyCreds"].candidate_passwords(), ("888888",))
        self.assertEqual(by_nick["EmptyCreds"].p2p_key, "vstarcam2018")
        # 6) dedupe preserves single entry and survives _enrich_cloud_records
        self.assertEqual(by_nick["DupCreds"].candidate_passwords(), ("SamePwd1",))
        self.assertEqual(by_nick["DupCreds"].p2p_key, "vstarcam2018")

    def test_enrichment_caches_prefix4_and_caps_timeouts(self) -> None:
        counts: dict[str, int] = {}
        timeouts: dict[str, list[float]] = {}
        lock = threading.Lock()
        devices = [
            {"uid": f"VSKM{i:06d}SYNT", "nickname": f"Cam{i}", "password": "pw"}
            for i in range(30)
        ]

        def _fake_urlopen(req, timeout=10.0):
            parsed = urllib.parse.urlparse(req.full_url)
            key = parsed.netloc if parsed.netloc in ("vuid.eye4.cn", "authentication.eye4.cn") else parsed.path
            with lock:
                counts[key] = counts.get(key, 0) + 1
                timeouts.setdefault(key, []).append(timeout)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices)
            if parsed.path == "/getInitstring":
                return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOP:veepai2024"])
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            cams = fetch_cloud_cameras("user@example.com", "pw", timeout=10.0)

        self.assertEqual(len(cams), 30)
        self.assertTrue(all(c.p2p_key == "veepai2024" for c in cams))
        self.assertEqual(counts.get("authentication.eye4.cn"), 1)
        self.assertEqual(counts.get("vuid.eye4.cn", 0), 0)
        # Region/token/device-list keep caller's timeout=10.0
        self.assertTrue(all(t == 10.0 for t in timeouts["/user/summary"]))
        self.assertEqual(timeouts["/login/token"], [10.0])
        self.assertEqual(timeouts["/PC/device/show"], [10.0])
        # Enrichment request timeout capped at 3.0
        self.assertTrue(all(t <= 3.0 for t in timeouts["authentication.eye4.cn"]))

        # Direct resolve_cloud_transport also caps timeout at min(timeout, 3.0)
        seen_direct: list[tuple[str, float]] = []

        def _fake_direct(req, timeout=10.0):
            parsed = urllib.parse.urlparse(req.full_url)
            seen_direct.append((parsed.netloc, timeout))
            if parsed.netloc == "vuid.eye4.cn":
                return _FakeHttpResp(200, {"uid": "VPTN000123SYNTH"})
            return _FakeHttpResp(200, ["DAS-SYNTHBLOB00001"])

        with patch("urllib.request.urlopen", side_effect=_fake_direct):
            resolve_cloud_transport("VD1234567890SYNTX", timeout=10.0)
            resolve_cloud_transport("VD1234567890SYNTX", timeout=1.5)
        self.assertEqual(
            seen_direct,
            [
                ("vuid.eye4.cn", 3.0),
                ("authentication.eye4.cn", 3.0),
                ("vuid.eye4.cn", 1.5),
                ("authentication.eye4.cn", 1.5),
            ],
        )

    def test_enrichment_concurrency_and_budget_expiry(self) -> None:
        release = threading.Event()
        lock = threading.Lock()
        active = 0
        peak = 0
        vuid_calls = 0
        devices = [
            {"uid": f"VF{i:010d}SYNTX", "nickname": f"V{i}", "password": "pw"}
            for i in range(10)
        ]

        def _fake_urlopen(req, timeout=10.0):
            nonlocal active, peak, vuid_calls
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices)
            if parsed.netloc == "vuid.eye4.cn":
                with lock:
                    vuid_calls += 1
                    active += 1
                    peak = max(peak, active)
                try:
                    # Simulate a hung endpoint until test teardown releases it
                    release.wait(timeout=5.0)
                    raise TimeoutError("simulated hang")
                finally:
                    with lock:
                        active -= 1
            return _FakeHttpResp(200, ["DAS-SYNTHBLOB00001"])

        start = time.monotonic()
        try:
            with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                cams = fetch_cloud_cameras(
                    "user@example.com",
                    "pw",
                    timeout=10.0,
                    enrichment_budget=0.15,
                )
            elapsed = time.monotonic() - start
        finally:
            release.set()

        self.assertEqual(len(cams), 10)
        self.assertLess(elapsed, 1.0)
        self.assertLessEqual(peak, 4)
        self.assertLessEqual(vuid_calls, 4)
        self.assertTrue(all(c.p2p_key == "" and c.transport_uid == "" for c in cams))

        # Zero budget skips enrichment altogether
        zero_calls = 0

        def _fake_zero(req, timeout=10.0):
            nonlocal zero_calls
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices[:2])
            zero_calls += 1
            raise AssertionError("Should not call enrichment when budget <= 0")

        with patch("urllib.request.urlopen", side_effect=_fake_zero):
            cams_zero = fetch_cloud_cameras(
                "user@example.com", "pw", enrichment_budget=0.0
            )
        self.assertEqual(len(cams_zero), 2)
        self.assertEqual(zero_calls, 0)

    def test_enrichment_dead_host_short_circuit(self) -> None:
        # Use max_workers=1 to verify deterministic short-circuit on first failure
        # for both vuid.eye4.cn and authentication.eye4.cn without racing.
        import okam.cloud_import as cloud_mod

        devices_vuid = [
            {"uid": f"VF{i:010d}SYNTX", "nickname": f"V{i}", "password": "pw"}
            for i in range(6)
        ]
        vuid_calls = 0
        init_calls = 0

        def _fake_dead_vuid(req, timeout=10.0):
            nonlocal vuid_calls, init_calls
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices_vuid)
            if parsed.netloc == "vuid.eye4.cn":
                vuid_calls += 1
                raise urllib.error.URLError("connection refused")
            if parsed.path == "/getInitstring":
                init_calls += 1
                return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOP:veepai2024"])
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with (
            patch.object(cloud_mod, "_ENRICHMENT_MAX_WORKERS", 1),
            self.assertLogs(CLOUD_LOGGER.name, level="DEBUG") as cm_v,
            patch("urllib.request.urlopen", side_effect=_fake_dead_vuid),
        ):
            cams_v = fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual(len(cams_v), 6)
        self.assertEqual(vuid_calls, 1)
        # All 6 unresolved VUIDs share prefix VF00 -> cached single getInitstring call
        self.assertEqual(init_calls, 1)
        logs_v = "\n".join(cm_v.output)
        self.assertIn("vuid.eye4.cn", logs_v)
        for d in devices_vuid:
            self.assertNotIn(d["uid"], logs_v)

        devices_cs2 = [
            {"uid": f"PRE{i}000111SYNT", "nickname": f"C{i}", "password": "pw"}
            for i in range(6)
        ]
        init_calls_dead = 0

        def _fake_dead_init(req, timeout=10.0):
            nonlocal init_calls_dead
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices_cs2)
            if parsed.path == "/getInitstring":
                init_calls_dead += 1
                raise TimeoutError("timed out")
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with (
            patch.object(cloud_mod, "_ENRICHMENT_MAX_WORKERS", 1),
            self.assertLogs(CLOUD_LOGGER.name, level="DEBUG") as cm_i,
            patch("urllib.request.urlopen", side_effect=_fake_dead_init),
        ):
            cams_i = fetch_cloud_cameras("user@example.com", "pw")
        self.assertEqual(len(cams_i), 6)
        self.assertEqual(init_calls_dead, 1)
        self.assertTrue(all(c.p2p_key == "" and c.transport_uid == "" for c in cams_i))
        logs_i = "\n".join(cm_i.output)
        self.assertIn("authentication.eye4.cn", logs_i)
        for d in devices_cs2:
            self.assertNotIn(d["uid"], logs_i)

    def test_enrichment_http_errors_do_not_mark_host_dead(self) -> None:
        import okam.cloud_import as cloud_mod

        devices = [
            {"uid": "VF0000000001SYNTX", "nickname": "BadV", "password": "pw"},
            {"uid": "VF0000000002SYNTX", "nickname": "GoodV", "password": "pw"},
            {"uid": "BADP000111SYNT", "nickname": "BadP", "password": "pw"},
            {"uid": "GOOD000111SYNT", "nickname": "GoodP", "password": "pw"},
        ]

        def _fake_urlopen(req, timeout=10.0):
            parsed = urllib.parse.urlparse(req.full_url)
            if parsed.path == "/user/summary":
                if parsed.netloc == "api-1.eye4.cn":
                    return _FakeHttpResp(200, {"userid": 100, "dbArea": 1})
                raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)
            if parsed.path == "/login/token":
                return _FakeHttpResp(200, {"token": "tok_syn"})
            if parsed.path == "/PC/device/show":
                return _FakeHttpResp(200, devices)
            if parsed.netloc == "vuid.eye4.cn":
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("vuid") == ["VF0000000001SYNTX"]:
                    raise urllib.error.HTTPError(req.full_url, 500, "err", {}, None)
                return _FakeHttpResp(200, {"uid": "VPTN000222SYNT"})
            if parsed.path == "/getInitstring":
                prefix = json.loads(req.data.decode("utf-8"))["uid"][0]
                if prefix in ("VF00", "BADP"):
                    raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)
                if prefix == "VPTN":
                    return _FakeHttpResp(200, ["DAS-SYNTHBLOB00001"])
                if prefix == "GOOD":
                    return _FakeHttpResp(200, ["ABCDEFGHIJKLMNOP:veepai2024"])
            raise urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

        with (
            patch.object(cloud_mod, "_ENRICHMENT_MAX_WORKERS", 1),
            patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        ):
            cams = fetch_cloud_cameras("user@example.com", "pw")
        by_nick = {c.nickname: c for c in cams}
        self.assertEqual(by_nick["BadV"].transport_uid, "")
        self.assertEqual(by_nick["GoodV"].transport_uid, "VPTN000222SYNT")
        self.assertEqual(by_nick["BadP"].p2p_key, "")
        self.assertEqual(by_nick["GoodP"].p2p_key, "veepai2024")

    def test_enrichment_single_flight_and_unexpected_exception_no_poison(self) -> None:
        import okam.cloud_import as cloud_mod

        # 1) Unexpected exception in leader wakes waiters and does NOT poison cache
        state = cloud_mod._EnrichmentState(budget=5.0)
        attempts = 0

        def _flaky_http(*_a, **_kw):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("unexpected boom")
            return 200, ["ABCDEFGHIJKLMNOP:veepai2024"]

        with patch.object(cloud_mod, "_http_json", side_effect=_flaky_http):
            with self.assertRaises(RuntimeError):
                cloud_mod._lookup_initstring("VSKM", timeout=3.0, state=state)
            # Inflight entry must be cleared and cache must NOT hold ("unknown", "")
            self.assertEqual(
                cloud_mod._lookup_initstring("VSKM", timeout=3.0, state=state),
                ("cs2", "veepai2024"),
            )
        self.assertEqual(attempts, 2)

        # 2) Same-key concurrent single-flight: leader runs once, waiters share result
        state2 = cloud_mod._EnrichmentState(budget=5.0)
        entered = threading.Event()
        release = threading.Event()
        calls = 0
        calls_lock = threading.Lock()

        def _slow_vuid(*_a, **_kw):
            nonlocal calls
            with calls_lock:
                calls += 1
            entered.set()
            release.wait(timeout=2.0)
            return 200, {"uid": "VPTN000777SYNT"}

        results: list[str] = []

        def _worker():
            results.append(
                cloud_mod._resolve_vuid_unauth(
                    "VD1234567890SYNTX", timeout=3.0, state=state2
                )
            )

        with patch.object(cloud_mod, "_http_json", side_effect=_slow_vuid):
            t1 = threading.Thread(target=_worker)
            t1.start()
            self.assertTrue(entered.wait(timeout=1.0))
            waiters = [threading.Thread(target=_worker) for _ in range(3)]
            for t in waiters:
                t.start()
            time.sleep(0.05)
            release.set()
            t1.join(timeout=2.0)
            for t in waiters:
                t.join(timeout=2.0)
        self.assertEqual(calls, 1)
        self.assertEqual(results, ["VPTN000777SYNT"] * 4)


class TestCredentialsAndEntryPersistence(unittest.IsolatedAsyncioTestCase):
    async def test_bulk_payload_and_entry_and_finish_persistence(self) -> None:
        test_dir = ROOT / "tests"
        if str(test_dir) not in sys.path:
            sys.path.insert(0, str(test_dir))
        import test_fleet_discovery_and_setup as fleet_tests

        cf_mod, _ = fleet_tests._load_config_flow_mod()
        bulk_mod = types.SimpleNamespace(**cf_mod.BulkCameraPayload.__init__.__globals__)

        # Default key omitted; non-default key persisted; HLP2P omits p2p_key
        p_default = bulk_mod.BulkCameraPayload(
            host="192.0.2.10",
            name="Default",
            credentials=Credentials("192.0.2.10", "pw", "1"),
        )
        p_custom = bulk_mod.BulkCameraPayload(
            host="192.0.2.11",
            name="Custom",
            credentials=Credentials("192.0.2.11", "pw", "1", p2p_key="veepai2024"),
        )
        p_hlp = bulk_mod.BulkCameraPayload(
            host="192.0.2.12",
            name="Hlp",
            credentials=Credentials(
                "192.0.2.12",
                "pw",
                "1",
                transport_uid="VPTN-000123",
                p2p_key="veepai2024",
            ),
        )
        self.assertNotIn("p2p_key", p_default.to_flow_data())
        self.assertEqual(p_custom.to_flow_data()["p2p_key"], "veepai2024")
        self.assertNotIn("p2p_key", p_hlp.to_flow_data())

        # async_step_bulk_entry persists valid non-default p2p_key and rejects bad values
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow.hass = MagicMock()
        flow._entries = []
        flow._async_current_entries = lambda: []
        res_ok = await flow.async_step_bulk_entry(p_custom.to_flow_data())
        self.assertEqual(res_ok["type"], "create_entry")
        self.assertEqual(res_ok["data"]["p2p_key"], "veepai2024")

        bad = p_custom.to_flow_data()
        bad["p2p_key"] = "bad key!\n"
        flow_bad = cf_mod.OkamConfigFlow()
        flow_bad.context = {}
        flow_bad.hass = MagicMock()
        flow_bad._entries = []
        flow_bad._async_current_entries = lambda: []
        res_bad = await flow_bad.async_step_bulk_entry(bad)
        self.assertEqual(res_bad["type"], "abort")
        self.assertEqual(res_bad["reason"], "invalid_input")

        # Single finish flow stores discovery-identified key from _ppp_keys
        fflow = cf_mod.OkamConfigFlow()
        fflow.context = {}
        fflow.hass = MagicMock()
        fflow._entries = []
        fflow._async_current_entries = lambda: []
        fflow._new_creds = Credentials(
            host="192.0.2.20", owner_password="pw", user_id="1", vuid="VUID-20"
        )
        fflow._camera_name = "Cam 20"
        fflow._ppp_keys = {"192.0.2.20": "vstarcam2021"}
        res_finish = await fflow.async_step_finish()
        self.assertEqual(res_finish["type"], "form")
        self.assertEqual(res_finish["step_id"], "local_motion")
        self.assertEqual(fflow._entry_data["p2p_key"], "vstarcam2021")

        # Reconfigure preserves previous non-default p2p_key when discovery didn't observe one
        existing_entry = types.SimpleNamespace(
            entry_id="e-reconf",
            unique_id="VUID-20",
            source="user",
            disabled_by=None,
            data={"host": "192.0.2.20", "p2p_key": "veepai2023"},
            options={},
        )
        rflow = cf_mod.OkamConfigFlow()
        rflow.context = {}
        rflow.hass = MagicMock()
        rflow.hass.config_entries.async_entries.return_value = [existing_entry]
        def update(entry, **values):
            vars(entry).update(values)
        async def reload(entry_id):
            return True
        rflow.hass.config_entries.async_update_entry = update
        rflow.hass.config_entries.async_reload = reload
        rflow._entries = [existing_entry]
        rflow._async_current_entries = lambda: [existing_entry]
        rflow._new_creds = Credentials(
            host="192.0.2.20", owner_password="pw2", user_id="1", vuid="VUID-20"
        )
        rflow._camera_name = "Cam 20"
        rflow._ppp_keys = {}
        res_reconf = await rflow.async_step_finish()
        self.assertEqual(res_reconf["reason"], "reconfigured")
        self.assertEqual(existing_entry.data["p2p_key"], "veepai2023")

        # Cloud candidate creds prefer cam.p2p_key then host key then default
        rec = CloudCameraRecord(
            uid="VSKM000111SYNT",
            nickname="C",
            owner_password="pw",
            user_id="1",
            login_token="tok",
            p2p_key="veepai2024",
        )
        creds = cf_mod._cloud_candidate_creds("192.0.2.30", rec, "", p2p_key="vstarcam2021")
        self.assertEqual(creds.p2p_key, "veepai2024")
        rec_no_key = CloudCameraRecord(
            uid="VSKM000112SYNT",
            nickname="C2",
            owner_password="pw",
            user_id="1",
            login_token="tok",
        )
        creds2 = cf_mod._cloud_candidate_creds(
            "192.0.2.30", rec_no_key, "", p2p_key="vstarcam2021"
        )
        self.assertEqual(creds2.p2p_key, "vstarcam2021")

        # Cloud-resolved HLP2P transport_uid matches in candidate prioritization
        rec_vuid = CloudCameraRecord(
            uid="VD1234567890SYNTX",
            nickname="VuidHlp",
            owner_password="pw",
            user_id="1",
            login_token="tok",
            transport_uid="VPTN000222SYNT",
        )
        ordered = cf_mod._prioritize_cloud_candidates(
            [rec_no_key, rec_vuid], "VPTN-000222"
        )
        self.assertEqual(ordered[0].uid, "VD1234567890SYNTX")

        # _probe_factory_state_with_key keeps latched key on auth rejection (and omits for HLP2P)
        class _AuthRejectSession:
            def __init__(self, creds, _cfg=None):
                self.p2p_key = "veepai2024" if not creds.transport_uid else DEFAULT_P2P_KEY

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return None

            def request(self, *_a, **_kw):
                raise cf_mod.OkamError("camera rejected request (result=-2)")

        with patch.object(cf_mod, "OkamSession", _AuthRejectSession):
            st, tuid, key = cf_mod._probe_factory_state_with_key("192.0.2.40")
            self.assertEqual((st, tuid, key), ("owned", "", "veepai2024"))
            st_h, tuid_h, key_h = cf_mod._probe_factory_state_with_key(
                "192.0.2.41", transport_uid="VPTN-000123"
            )
            self.assertEqual((st_h, tuid_h, key_h), ("owned", "VPTN-000123", ""))

    async def test_manual_step_device_uid_resolution(self) -> None:
        test_dir = ROOT / "tests"
        if str(test_dir) not in sys.path:
            sys.path.insert(0, str(test_dir))
        import test_fleet_discovery_and_setup as fleet_tests

        cf_mod, _ = fleet_tests._load_config_flow_mod()

        def _make_flow():
            hass = MagicMock()

            async def _exec(fn, *args):
                return fn(*args)

            hass.async_add_executor_job = _exec
            hass.data = {}
            flow = cf_mod.OkamConfigFlow()
            flow.hass = hass
            flow.context = {}
            flow._entries = []
            flow._async_current_entries = lambda: []
            return flow

        # Schema exposes optional device_uid and no p2p_key
        form = await _make_flow().async_step_manual()
        schema_keys = [k.schema for k in form["data_schema"].schema]
        self.assertIn("host", schema_keys)
        self.assertIn("device_uid", schema_keys)
        self.assertNotIn("p2p_key", schema_keys)

        # 1) Single IP + CS2 UID resolves and populates _ppp_keys before probe
        flow_cs2 = _make_flow()
        flow_cs2._hlp2p_uids["192.0.2.60"] = "STALE-000001"
        observed: list[tuple[str, str, str]] = []
        resolve_calls: list[tuple[str, float]] = []

        def _fake_resolve_cs2(uid, *, timeout=10.0):
            resolve_calls.append((uid, timeout))
            return ("cs2", "veepai2024", "")

        async def _fake_probe_cs2(host):
            observed.append(
                (host, flow_cs2._ppp_keys.get(host, ""), flow_cs2._hlp2p_uids.get(host, ""))
            )
            return {"type": "form", "step_id": "adopt_unbound"}

        with (
            patch.object(cf_mod, "resolve_cloud_transport", side_effect=_fake_resolve_cs2),
            patch.object(flow_cs2, "_async_probe_and_route", side_effect=_fake_probe_cs2),
        ):
            res = await flow_cs2.async_step_manual(
                {"host": "192.0.2.60", "device_uid": "VSKM000999SYNT"}
            )
        self.assertEqual(res["step_id"], "adopt_unbound")
        self.assertEqual(resolve_calls, [("VSKM000999SYNT", 3.0)])
        self.assertEqual(observed, [("192.0.2.60", "veepai2024", "")])

        # 2) Single IP + HLP2P UID resolves and populates _hlp2p_uids before probe
        flow_hlp = _make_flow()
        flow_hlp._ppp_keys["192.0.2.61"] = "vstarcam2021"
        observed.clear()
        resolve_calls.clear()

        def _fake_resolve_hlp(uid, *, timeout=10.0):
            resolve_calls.append((uid, timeout))
            return ("hlp2p", "", "VPTN000222SYNT")

        async def _fake_probe_hlp(host):
            observed.append(
                (host, flow_hlp._ppp_keys.get(host, ""), flow_hlp._hlp2p_uids.get(host, ""))
            )
            return {"type": "form", "step_id": "owned_choice"}

        with (
            patch.object(cf_mod, "resolve_cloud_transport", side_effect=_fake_resolve_hlp),
            patch.object(flow_hlp, "_async_probe_and_route", side_effect=_fake_probe_hlp),
        ):
            res = await flow_hlp.async_step_manual(
                {"host": "192.0.2.61", "device_uid": "VD1234567890SYNTX"}
            )
        self.assertEqual(res["step_id"], "owned_choice")
        self.assertEqual(resolve_calls, [("VD1234567890SYNTX", 3.0)])
        self.assertEqual(observed, [("192.0.2.61", "", "VPTN000222SYNT")])

        # 3) Blank UID makes zero outbound calls
        flow_blank = _make_flow()
        resolve_calls.clear()
        with (
            patch.object(
                cf_mod,
                "resolve_cloud_transport",
                side_effect=AssertionError("must not be called for blank UID"),
            ),
            patch.object(
                flow_blank,
                "_async_probe_and_route",
                return_value={"type": "form", "step_id": "adopt_unbound"},
            ) as mock_probe,
        ):
            res = await flow_blank.async_step_manual({"host": "192.0.2.62", "device_uid": "   "})
        self.assertEqual(res["step_id"], "adopt_unbound")
        mock_probe.assert_awaited_once_with("192.0.2.62")

        # 4) Garbage UID or resolver failure proceeds cleanly to probe
        for bad_uid, side_effect in (
            ("not-a-real-uid", lambda *_a, **_kw: ("unknown", "", "")),
            ("oversized" * 10, AssertionError("oversized UID must be skipped")),
            ("boom-uid", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("offline"))),
        ):
            flow_bad = _make_flow()
            with (
                patch.object(cf_mod, "resolve_cloud_transport", side_effect=side_effect),
                patch.object(
                    flow_bad,
                    "_async_probe_and_route",
                    return_value={"type": "form", "step_id": "owned_choice"},
                ) as mock_probe,
            ):
                res = await flow_bad.async_step_manual(
                    {"host": "192.0.2.63", "device_uid": bad_uid}
                )
            self.assertEqual(res["step_id"], "owned_choice")
            mock_probe.assert_awaited_once_with("192.0.2.63")
            self.assertEqual(flow_bad._ppp_keys, {})
            self.assertEqual(flow_bad._hlp2p_uids, {})

        # 5) Subnet + UID ignores device_uid (zero resolve calls)
        flow_sub = _make_flow()
        with (
            patch.object(
                cf_mod,
                "resolve_cloud_transport",
                side_effect=AssertionError("must not be called for subnet"),
            ),
            patch.object(
                cf_mod,
                "_safe_discover_subnet_with_details",
                return_value=([], {}, {}, {}),
            ),
        ):
            res = await flow_sub.async_step_manual(
                {"host": "192.168.20.0/24", "device_uid": "VSKM000999SYNT"}
            )
        self.assertEqual(res["step_id"], "manual")
        self.assertEqual(res["errors"]["base"], "no_cameras_in_subnet")

        # 6) unknown / ilnk / ValueError keep existing maps untouched; UID echoed
        #    only on error re-render and never persisted to session defaults or logged
        secret_uid = "VSKM999888SECRET"
        for outcome in (
            lambda *_a, **_kw: ("unknown", "", ""),
            lambda *_a, **_kw: ("ilnk", "", ""),
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad parse")),
        ):
            flow_keep = _make_flow()
            flow_keep._ppp_keys["192.0.2.64"] = "vstarcam2021"
            flow_keep._hlp2p_uids["192.0.2.64"] = "VPTN-000111"
            flow_keep._state = "timeout"
            with (
                self.assertLogs(cf_mod._LOGGER.name, level="DEBUG")
                if outcome is not None
                else patch.object(cf_mod, "_LOGGER")
            ) as cm_m:
                cf_mod._LOGGER.debug("sentinel")
                with (
                    patch.object(cf_mod, "resolve_cloud_transport", side_effect=outcome),
                    patch.object(flow_keep, "_async_probe_and_route", return_value=None),
                ):
                    res = await flow_keep.async_step_manual(
                        {"host": "192.0.2.64", "device_uid": secret_uid}
                    )
            self.assertEqual(res["step_id"], "manual")
            self.assertEqual(res["errors"]["base"], "camera_timeout")
            self.assertEqual(flow_keep._ppp_keys["192.0.2.64"], "vstarcam2021")
            self.assertEqual(flow_keep._hlp2p_uids["192.0.2.64"], "VPTN-000111")
            # Echoed in error re-render schema default, but NOT in session defaults
            defaults_by_key = {
                k.schema: k.default() if callable(k.default) else k.default
                for k in res["data_schema"].schema
            }
            self.assertEqual(defaults_by_key["device_uid"], secret_uid)
            self.assertNotIn("device_uid", cf_mod._get_session_defaults(flow_keep.hass))
            self.assertNotIn(secret_uid, "\n".join(cm_m.output))
            # Fresh render with same hass does NOT retain previous device_uid
            fresh_form = await flow_keep.async_step_manual()
            fresh_defaults = {
                k.schema: k.default() if callable(k.default) else k.default
                for k in fresh_form["data_schema"].schema
            }
            self.assertEqual(fresh_defaults["device_uid"], "")

        # 7) owned_local_instructions re-probe carries resolved non-default p2p_key
        flow_owned = _make_flow()
        flow_owned._selected_host = "192.0.2.65"
        flow_owned._ppp_keys["192.0.2.65"] = "dynkey2026"
        seen_probe_args: list[tuple[str, str, str]] = []

        def _fake_probe_with_key(host, tuid, key, observations=None):
            seen_probe_args.append((host, tuid, key))
            return "unbound", "", "dynkey2026"

        with (
            patch.object(
                cf_mod, "_probe_factory_state_with_key", side_effect=_fake_probe_with_key
            ),
            patch.object(
                flow_owned,
                "async_step_adopt_unbound",
                return_value={"type": "form", "step_id": "adopt_unbound"},
            ),
        ):
            res = await flow_owned.async_step_owned_local_instructions({})
        self.assertEqual(res["step_id"], "adopt_unbound")
        self.assertEqual(seen_probe_args, [("192.0.2.65", "", "dynkey2026")])


if __name__ == "__main__":
    unittest.main()
