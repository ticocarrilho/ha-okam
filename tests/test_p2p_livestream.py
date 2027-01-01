"""Synthetic tests for PPPP channel-1 media demux, livestream helpers, and no-RTSP camera gate."""

from __future__ import annotations

import importlib.util
import logging
import struct
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.cipher import P2PCipher  # noqa: E402
from okam.commands import OkamClient  # noqa: E402
from okam.livestream import (  # noqa: E402
    DEFAULT_LIVESTREAM_SUBSTREAM,
    MAX_DECODE_INPUT_BYTES,
    LivestreamSession,
    decode_annexb_to_jpeg,
    grab_p2p_snapshot_bundle,
    inspect_annexb,
)
from okam.session import (  # noqa: E402
    MEDIA_CHANNEL,
    MEDIA_HEADER_SIZE,
    MEDIA_MAGIC,
    MEDIA_OOO_MAX_PACKETS,
    MEDIA_QUEUE_MAX_BYTES,
    MEDIA_QUEUE_MAX_FRAMES,
    Credentials,
    OkamError,
    OkamSession,
    SessionConfig,
    encode_query,
)


def _make_media_header(
    payload_len: int,
    *,
    frame_type: int = 0,
    ts_ms: int = 123,
    ts_sec: int = 1700000000,
    seq: int = 1,
    stream_marker: int = 0x81,
    ext_flag: int = 0,
    ext_len: int = 0,
    magic: bytes = MEDIA_MAGIC,
) -> bytes:
    hdr = bytearray(MEDIA_HEADER_SIZE)
    hdr[0:4] = magic
    hdr[4] = frame_type
    struct.pack_into("<H", hdr, 6, ts_ms)
    struct.pack_into("<I", hdr, 8, ts_sec)
    struct.pack_into("<I", hdr, 12, seq)
    struct.pack_into("<I", hdr, 16, payload_len)
    hdr[20] = stream_marker
    hdr[22] = 0xFF
    hdr[23] = ext_flag
    if ext_flag == 0x64:
        struct.pack_into("<H", hdr, 24, ext_len)
    return bytes(hdr)


def _make_media_chunk_drw(cipher: P2PCipher, seq: int, data: bytes) -> bytes:
    inner = b"\xd1" + bytes([MEDIA_CHANNEL]) + seq.to_bytes(2, "big") + data
    return cipher.encrypt(b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner)


def _ingest_media_blob(
    session: OkamSession, peer: tuple[str, int], start_seq: int, blob: bytes
) -> int:
    """Feed an arbitrarily large media frame across realistic <=60 KiB DRW packets."""
    seq = start_seq
    chunk_max = 60000
    for offset in range(0, len(blob), chunk_max):
        pkt = _make_media_chunk_drw(session.cipher, seq & 0xFFFF, blob[offset : offset + chunk_max])
        session._handle_media_drw(session.cipher.decrypt(pkt), peer, capture=True)
        seq += 1
    return seq


def _make_cgi_drw(cipher: P2PCipher, seq: int, body: bytes) -> bytes:
    inner = b"\xd1\x00" + seq.to_bytes(2, "big") + (b"\x00" * 8) + body
    return cipher.encrypt(b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner)


def _synthetic_f141() -> bytes:
    return b"\xf1\x41\x00\x14SYNT" + b"\x00" * 16


# Minimal valid Annex-B NAL fixtures (start codes + NAL header + filler bytes)
_H264_SPS = b"\x00\x00\x00\x01\x67\x42\x00\x1f\xaa\xbb"
_H264_PPS = b"\x00\x00\x00\x01\x68\xce\x3c\x80"
_H264_IDR = b"\x00\x00\x00\x01\x65\x88\x84\x00" + b"\x11" * 16
_H264_P = b"\x00\x00\x00\x01\x41\x9a\x22\x33" + b"\x22" * 8
_HEVC_VPS = b"\x00\x00\x00\x01\x40\x01\x0c\x01"
_HEVC_SPS = b"\x00\x00\x00\x01\x42\x01\x01\x01"
_HEVC_IDR = b"\x00\x00\x00\x01\x26\x01\xaf\x00" + b"\x33" * 12


class _FakeSock:
    def __init__(self, rx_packets=None, on_sendto=None) -> None:
        self.rx = list(rx_packets or [])
        self.tx: list[tuple[bytes, tuple[str, int]]] = []
        self._on_sendto = on_sendto
        self.closed = False

    def settimeout(self, _t: float) -> None:
        pass

    def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
        self.tx.append((data, addr))
        if self._on_sendto is not None:
            self._on_sendto(self, data, addr)
        return len(data)

    def recvfrom(self, _n: int) -> tuple[bytes, tuple[str, int]]:
        if self.rx:
            return self.rx.pop(0)
        raise TimeoutError

    def close(self) -> None:
        self.closed = True


def _open_fake_session(
    creds: Credentials | None = None,
    config: SessionConfig | None = None,
    rx_packets=None,
    on_sendto=None,
) -> tuple[OkamSession, _FakeSock, tuple[str, int]]:
    creds = creds or Credentials(
        host="192.0.2.20", owner_password="pw", user_id="12345", device_password="888888"
    )
    cfg = config or SessionConfig(
        discovery_timeout=0.5, request_timeout=0.3, grace_window=0.04, retries=1
    )
    session = OkamSession(creds, cfg)
    peer = (creds.host, 40000)
    sock = _FakeSock(rx_packets=rx_packets, on_sendto=on_sendto)
    session.sock = sock  # type: ignore[assignment]
    session.peer = peer
    return session, sock, peer


class TestSessionMediaDemux(unittest.TestCase):
    def test_cgi_completes_while_ch1_media_interleaves(self) -> None:
        cipher = P2PCipher()
        media_payload = _H264_SPS + _H264_PPS + _H264_IDR
        media_blob = _make_media_header(
            len(media_payload), frame_type=0, seq=7
        ) + media_payload
        # Split media frame across two DRW packets with CGI response between them
        part1, part2 = media_blob[:24], media_blob[24:]
        peer = ("192.0.2.20", 40000)
        rx_after_send = [
            (_make_media_chunk_drw(cipher, 10, part1), peer),
            (_make_cgi_drw(cipher, 0, b"result= 0;\r\nvar result=\"ok\";\r\n"), peer),
            (_make_media_chunk_drw(cipher, 11, part2), peer),
        ]

        def _on_send(sock: _FakeSock, data: bytes, _addr) -> None:
            plain = cipher.decrypt(data)
            if plain[:2] == b"\xf1\xd0" and b"livestream.cgi" in plain:
                sock.rx.extend(rx_after_send)

        session, sock, _peer = _open_fake_session(on_sendto=_on_send)
        session.set_media_capture(True)
        resp = session.request(
            "livestream.cgi", [("streamid", "10"), ("substream", "2")], expect="result="
        )
        self.assertIn('result="ok"', resp)

        # Complete read of part2 (which arrived right after the fast single-frame CGI reply)
        frame = session.read_media_frame(timeout=0.1)
        self.assertIsNotNone(frame)
        assert frame is not None

        # Both ch1 packets AND ch0 packet were ACKed on their respective channels
        acks = [cipher.decrypt(pkt) for pkt, _ in sock.tx]
        ch1_ack_10 = b"\xf1\xd1\x00\x06\xd1\x01\x00\x01\x00\x0a"
        ch1_ack_11 = b"\xf1\xd1\x00\x06\xd1\x01\x00\x01\x00\x0b"
        ch0_ack_0 = b"\xf1\xd1\x00\x06\xd1\x00\x00\x01\x00\x00"
        self.assertIn(ch1_ack_10, acks)
        self.assertIn(ch1_ack_11, acks)
        self.assertIn(ch0_ack_0, acks)
        self.assertEqual(frame.frame_type, 0)
        self.assertEqual(frame.seq, 7)
        self.assertEqual(frame.payload, media_payload)
        self.assertTrue(frame.is_video)
        self.assertFalse(frame.is_audio)
        self.assertTrue(frame.is_keyframe_hint)
        self.assertIsNone(session.pop_media_frame())

    def test_duplicate_and_out_of_order_media_packets(self) -> None:
        session, sock, peer = _open_fake_session()
        cipher = session.cipher
        p0 = _make_media_header(len(_H264_IDR), frame_type=0, seq=1) + _H264_IDR
        # Split p0 across seq 100 and 101; deliver 100, dup 100, 102 (next frame), 101
        p1 = _make_media_header(len(_H264_P), frame_type=1, seq=2) + _H264_P
        half_a, half_b = p0[:20], p0[20:]
        sock.rx.extend(
            [
                (_make_media_chunk_drw(cipher, 100, half_a), peer),
                (_make_media_chunk_drw(cipher, 100, half_a), peer),  # duplicate
                (_make_media_chunk_drw(cipher, 102, p1), peer),      # out-of-order
                (_make_media_chunk_drw(cipher, 101, half_b), peer),  # fills gap
            ]
        )
        f1 = session.read_media_frame(timeout=0.1)
        f2 = session.read_media_frame(timeout=0.1)
        self.assertIsNotNone(f1)
        self.assertIsNotNone(f2)
        assert f1 is not None and f2 is not None
        self.assertEqual(f1.seq, 1)
        self.assertEqual(f1.payload, _H264_IDR)
        self.assertEqual(f2.seq, 2)
        self.assertEqual(f2.payload, _H264_P)
        self.assertEqual(session.media_stats["duplicate_packets"], 1)
        self.assertEqual(session.media_stats["ooo_buffered"], 0)

    def test_bounded_queue_drops_oldest_on_frame_and_byte_overflow(self) -> None:
        session, _sock, peer = _open_fake_session()
        cipher = session.cipher
        # 1) Frame count cap
        total = MEDIA_QUEUE_MAX_FRAMES + 10
        for i in range(total):
            payload = b"\x00\x00\x00\x01\x41" + bytes([i % 256]) * 4
            blob = _make_media_header(len(payload), frame_type=1, seq=i) + payload
            session._handle_media_drw(
                cipher.decrypt(_make_media_chunk_drw(cipher, i, blob)),
                peer,
                capture=True,
            )
        stats = session.media_stats
        self.assertEqual(stats["frames_queued"], MEDIA_QUEUE_MAX_FRAMES)
        self.assertEqual(stats["dropped_frames"], 10)
        oldest = session.pop_media_frame()
        assert oldest is not None
        self.assertEqual(oldest.seq, 10)

        # 2) Byte cap
        session.clear_media_queue()
        session._media_dropped_frames = 0
        chunk_size = 512 * 1024
        num_big = (MEDIA_QUEUE_MAX_BYTES // chunk_size) + 3
        big_payload = b"X" * chunk_size
        seq = 0
        for i in range(num_big):
            blob = _make_media_header(len(big_payload), frame_type=1, seq=100 + i) + big_payload
            seq = _ingest_media_blob(session, peer, seq, blob)
        self.assertLessEqual(session.media_stats["queued_bytes"], MEDIA_QUEUE_MAX_BYTES)
        self.assertGreaterEqual(session.media_stats["dropped_frames"], 3)

        # 3) Invalid magic resync
        session.clear_media_queue()
        garbage = b"NOISE!" * 8
        good_blob = _make_media_header(len(_H264_P), frame_type=1, seq=999) + _H264_P
        session._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, 0, garbage + good_blob)),
            peer,
            capture=True,
        )
        recovered = session.pop_media_frame()
        assert recovered is not None
        self.assertEqual(recovered.seq, 999)
        self.assertGreaterEqual(session.media_stats["invalid_headers"], 1)

    def test_stale_drain_discards_when_disabled_and_keeps_when_enabled(self) -> None:
        session, sock, peer = _open_fake_session()
        cipher = session.cipher
        blob = _make_media_header(len(_H264_P), frame_type=1, seq=5) + _H264_P
        pkt = _make_media_chunk_drw(cipher, 0, blob)

        session.set_media_capture(False)
        session._handle_stale(pkt, peer)
        self.assertIsNone(session.pop_media_frame())
        self.assertIn(b"\xf1\xd1\x00\x06\xd1\x01\x00\x01\x00\x00", [cipher.decrypt(d) for d, _ in sock.tx])

        session.set_media_capture(True)
        session._handle_stale(pkt, peer)
        kept = session.pop_media_frame()
        assert kept is not None
        self.assertEqual(kept.seq, 5)

    def test_ch0_duplicate_dedupe_and_grace_window_unaffected(self) -> None:
        cipher = P2PCipher()
        peer = ("192.0.2.20", 40000)
        cgi_body = b"var deviceid=\"SYNT0001\";\nresult=0;\n"
        cgi_pkt = _make_cgi_drw(cipher, 0, cgi_body)
        media_blob = _make_media_header(len(_H264_P), frame_type=1, seq=1) + _H264_P

        def _on_send(sock: _FakeSock, data: bytes, _addr) -> None:
            plain = cipher.decrypt(data)
            if plain[:2] == b"\xf1\xd0" and b"get_status.cgi" in plain:
                sock.rx.append((cgi_pkt, peer))
                sock.rx.append((cgi_pkt, peer))  # duplicate ch0 frame
                for i in range(3):
                    sock.rx.append((_make_media_chunk_drw(cipher, i, media_blob), peer))

        session, _sock, _peer = _open_fake_session(
            config=SessionConfig(request_timeout=0.5, grace_window=0.03, retries=1),
            on_sendto=_on_send,
        )
        t0 = time.monotonic()
        body = session.request("get_status.cgi", [("a", "1")], expect="deviceid")
        elapsed = time.monotonic() - t0
        self.assertEqual(body.count("deviceid"), 1)
        self.assertLess(elapsed, 0.25)

    def test_ai_metadata_trailer_skipped_from_payload(self) -> None:
        session, _sock, peer = _open_fake_session()
        cipher = session.cipher
        ext = b"\xaa" * 12
        blob = (
            _make_media_header(
                len(_H264_IDR), frame_type=0, seq=3, ext_flag=0x64, ext_len=len(ext)
            )
            + _H264_IDR
            + ext
        )
        session._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, 0, blob)),
            peer,
            capture=True,
        )
        frame = session.pop_media_frame()
        assert frame is not None
        self.assertEqual(frame.payload, _H264_IDR)
        self.assertEqual(frame.ext_flag, 0x64)
        self.assertEqual(frame.ext_len, 12)

    def test_media_peer_update_disabled_capture_and_ooo_overflow_ack_and_wrap(self) -> None:
        # 1) Media from a different port cannot change the authenticated peer.
        session, sock, _peer = _open_fake_session()
        cipher = session.cipher
        new_peer = ("192.0.2.20", 41234)
        blob = _make_media_header(len(_H264_P), frame_type=1, seq=1) + _H264_P
        session._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, 0, blob)),
            new_peer,
            capture=False,
        )
        self.assertEqual(session.peer, _peer)
        self.assertFalse(hasattr(session, "_peer"))
        self.assertEqual(sock.tx, [])
        self.assertIsNone(session.pop_media_frame())
        self.assertEqual(session.media_stats["packets_rx"], 0)

        # 2) Disabled capture during _request_once ACKs ch1 but never buffers it
        def _on_send(s: _FakeSock, data: bytes, addr) -> None:
            plain = cipher.decrypt(data)
            if plain[:2] == b"\xf1\xd0" and b"get_status.cgi" in plain:
                s.rx.append((_make_media_chunk_drw(cipher, 5, blob), addr))
                s.rx.append((_make_cgi_drw(cipher, 0, b"result=0;\r\n"), addr))

        s2, sock2, _p2 = _open_fake_session(on_sendto=_on_send)
        s2.set_media_capture(False)
        self.assertIn("result=0", s2.request("get_status.cgi", [], expect="result="))
        self.assertIsNone(s2.pop_media_frame())
        self.assertEqual(s2.media_stats["packets_rx"], 0)
        self.assertIn(
            b"\xf1\xd1\x00\x06\xd1\x01\x00\x01\x00\x05",
            [cipher.decrypt(pkt) for pkt, _ in sock2.tx],
        )

        # 3) OOO overflow does NOT ACK unbuffered packets + 16-bit seq wraparound
        s3, sock3, p3 = _open_fake_session()
        # Establish expected_seq at 0xFFFE by delivering 0xFFFD first
        f0 = _make_media_header(len(_H264_P), frame_type=1, seq=10) + _H264_P
        s3._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, 0xFFFD, f0)),
            p3,
            capture=True,
        )
        self.assertIsNotNone(s3.pop_media_frame())
        sock3.tx.clear()
        # Hold back 0xFFFE; fill OOO cache across 0xFFFF, 0x0000, ...
        for offset in range(1, MEDIA_OOO_MAX_PACKETS + 1):
            seq = (0xFFFE + offset) & 0xFFFF
            s3._handle_media_drw(
                cipher.decrypt(_make_media_chunk_drw(cipher, seq, b"")),
                p3,
                capture=True,
            )
        self.assertEqual(len(sock3.tx), MEDIA_OOO_MAX_PACKETS)
        # Next future packet overflows OOO -> must NOT be ACKed
        overflow_seq = (0xFFFE + MEDIA_OOO_MAX_PACKETS + 1) & 0xFFFF
        s3._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, overflow_seq, f0)),
            p3,
            capture=True,
        )
        self.assertEqual(len(sock3.tx), MEDIA_OOO_MAX_PACKETS)
        self.assertEqual(s3.media_stats["dropped_frames"], 1)
        # Now deliver missing 0xFFFE -> drains wraparound OOO, then retransmitted overflow_seq succeeds
        s3._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, 0xFFFE, b"")),
            p3,
            capture=True,
        )
        self.assertEqual(s3.media_stats["ooo_buffered"], 0)
        s3._handle_media_drw(
            cipher.decrypt(_make_media_chunk_drw(cipher, overflow_seq, f0)),
            p3,
            capture=True,
        )
        recovered = s3.pop_media_frame()
        assert recovered is not None
        self.assertEqual(recovered.seq, 10)

    def test_request_once_bounded_stale_drain_and_retransmit_under_ch1_flood(self) -> None:
        cipher = P2PCipher()
        peer = ("192.0.2.20", 40000)
        blob = _make_media_header(len(_H264_P), frame_type=1, seq=1) + _H264_P

        class _FloodSock(_FakeSock):
            def __init__(self) -> None:
                super().__init__()
                self.ch1_seq = 0
                self.cgi_sends = 0

            def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
                self.tx.append((data, addr))
                plain = cipher.decrypt(data)
                if plain[:2] == b"\xf1\xd0" and b"streamid=16" in plain:
                    self.cgi_sends += 1
                    if self.cgi_sends >= 2:
                        self.rx.append((_make_cgi_drw(cipher, 1, b"result=0;\r\n"), addr))
                return len(data)

            def recvfrom(self, _n: int) -> tuple[bytes, tuple[str, int]]:
                if self.rx:
                    return self.rx.pop(0)
                pkt = _make_media_chunk_drw(cipher, self.ch1_seq & 0xFFFF, blob)
                self.ch1_seq += 1
                time.sleep(0.002)
                return pkt, peer

        creds = Credentials(host="192.0.2.20", owner_password="pw", user_id="1")
        session = OkamSession(
            creds,
            SessionConfig(request_timeout=2.0, grace_window=0.05, retries=1),
        )
        sock = _FloodSock()
        session.sock = sock  # type: ignore[assignment]
        session.peer = peer
        session.set_media_capture(True)

        # Must exit stale drain promptly, send CGI #1, retransmit CGI #2 after >0.8s
        # despite nonstop ch1 flood, and complete cleanly!
        resp = session.request(
            "livestream.cgi", [("streamid", "16"), ("substream", "0")], expect="result="
        )
        self.assertIn("result=0", resp)
        self.assertGreaterEqual(sock.cgi_sends, 2)


class TestLivestreamHelpers(unittest.TestCase):
    def test_start_and_stop_request_bytes_exact(self) -> None:
        creds = Credentials(
            host="192.0.2.30",
            owner_password="owner_pw",
            user_id="98765",
            device_password="888888",
        )
        client = OkamClient(creds)
        cipher = P2PCipher()
        sent_requests: list[bytes] = []

        def _on_send(sock: _FakeSock, data: bytes, addr) -> None:
            plain = cipher.decrypt(data)
            if plain[:2] == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
                req = plain[16:]
                sent_requests.append(req)
                sock.rx.append((_make_cgi_drw(cipher, len(sent_requests), b"result= 0;\r\n"), addr))

        session, _sock, _peer = _open_fake_session(creds=creds, on_sendto=_on_send)
        with LivestreamSession(session, client) as stream:
            stream.start()
        self.assertEqual(len(sent_requests), 2)
        expected_base = encode_query(
            [
                ("loginuse", "admin"),
                ("loginpas", "owner_pw"),
                ("user", "admin"),
                ("pwd", "888888"),
                ("userId", "98765"),
            ]
        )
        self.assertEqual(
            sent_requests[0],
            f"GET /livestream.cgi?{expected_base}streamid=10&substream={DEFAULT_LIVESTREAM_SUBSTREAM}&".encode(),
        )
        self.assertEqual(
            sent_requests[1],
            f"GET /livestream.cgi?{expected_base}streamid=16&substream=0&".encode(),
        )

    def test_stop_sent_only_when_started(self) -> None:
        creds = Credentials(host="192.0.2.31", owner_password="pw", user_id="1")
        client = OkamClient(creds)
        session = MagicMock()
        # Never started -> __exit__ must NOT send stop
        with LivestreamSession(session, client):
            pass
        session.request.assert_not_called()

        # Start fails -> __exit__ must NOT send stop
        session.reset_mock()
        session.request.side_effect = OkamError("boom")
        with self.assertRaises(OkamError):
            with LivestreamSession(session, client) as stream:
                stream.start()
        self.assertEqual(session.request.call_count, 1)

        # Started and explicitly stopped -> __exit__ must NOT double-send stop
        session.reset_mock()
        session.request.side_effect = None
        session.request.return_value = "result=0;"
        with LivestreamSession(session, client) as stream:
            stream.start()
            stream.stop()
        self.assertEqual(session.request.call_count, 2)

    def test_grab_snapshot_collects_sps_pps_idr_and_skips_audio_and_p(self) -> None:
        creds = Credentials(host="192.0.2.32", owner_password="pw", user_id="1")
        client = OkamClient(creds)
        cipher = P2PCipher()
        peer = (creds.host, 40000)
        seq_counter = 0

        def _enqueue(sock: _FakeSock, ftype: int, payload: bytes) -> None:
            nonlocal seq_counter
            blob = _make_media_header(len(payload), frame_type=ftype, seq=seq_counter) + payload
            sock.rx.append((_make_media_chunk_drw(cipher, seq_counter, blob), peer))
            seq_counter += 1

        def _on_send(sock: _FakeSock, data: bytes, addr) -> None:
            plain = cipher.decrypt(data)
            if plain[:2] == b"\xf1\xd0" and b"streamid=10" in plain:
                sock.rx.append((_make_cgi_drw(cipher, 0, b"result= 0;\r\n"), addr))
                _enqueue(sock, 1, _H264_P)               # leading P-frame: skipped
                _enqueue(sock, 7, b"\xd5" * 160)         # G.711A 8 kHz audio: skipped
                _enqueue(sock, 0, _H264_SPS + _H264_PPS) # param sets: collected
                _enqueue(sock, 12, b"\xd5" * 160)        # G.711A 16 kHz audio: skipped
                _enqueue(sock, 0, _H264_IDR)             # IDR: completes bundle
                _enqueue(sock, 1, _H264_P)               # trailing P-frame: not needed
            elif plain[:2] == b"\xf1\xd0" and b"streamid=16" in plain:
                sock.rx.append((_make_cgi_drw(cipher, 1, b"result= 0;\r\n"), addr))

        session, _sock, _peer = _open_fake_session(creds=creds, on_sendto=_on_send)
        with LivestreamSession(session, client) as stream:
            stream.start()
            bundle = stream.grab_snapshot(timeout=0.5, max_frames=5)
        self.assertEqual(bundle.codec, "h264")
        self.assertTrue(bundle.keyframe_seen)
        self.assertEqual(bundle.frame_count, 2)
        self.assertEqual(bundle.audio_frames_skipped, 2)
        self.assertEqual(bundle.data, _H264_SPS + _H264_PPS + _H264_IDR)

    def test_inspect_annexb_hevc_and_grab_p2p_bundle_closes_session(self) -> None:
        valid, kp, idr, codec = inspect_annexb(_HEVC_VPS + _HEVC_SPS + _HEVC_IDR, 0x10)
        self.assertTrue(valid)
        self.assertTrue(kp)
        self.assertTrue(idr)
        self.assertEqual(codec, "hevc")

        # HEVC keyframe with frame_type=0 (and IDR_N_LP 0x28 0x01) must not misdetect as H.264
        self.assertEqual(
            inspect_annexb(_HEVC_VPS + _HEVC_SPS + _HEVC_IDR, 0),
            (True, True, True, "hevc"),
        )
        hevc_idr_n_lp = b"\x00\x00\x00\x01\x28\x01\xaf\x00" + b"\x44" * 8
        self.assertEqual(
            inspect_annexb(hevc_idr_n_lp, 0),
            (True, True, True, "hevc"),
        )
        # H.264 P-frame (0x41 0x9a) with frame_type=0x11 must not misdetect as HEVC VPS
        self.assertEqual(
            inspect_annexb(_H264_P, 0x11),
            (True, False, False, "h264"),
        )
        # Hitting max_frames without an IDR must fail cleanly
        s_noidr, sock_noidr, p_noidr = _open_fake_session()
        c_noidr = OkamClient(s_noidr.creds)
        sps_blob = _make_media_header(len(_H264_SPS), frame_type=0, seq=1) + _H264_SPS
        p_blob = _make_media_header(len(_H264_P), frame_type=1, seq=2) + _H264_P
        sock_noidr.rx.extend(
            [
                (_make_media_chunk_drw(s_noidr.cipher, 0, sps_blob), p_noidr),
                (_make_media_chunk_drw(s_noidr.cipher, 1, p_blob), p_noidr),
            ]
        )
        ls_noidr = LivestreamSession(s_noidr, c_noidr)
        ls_noidr.started = True
        with self.assertRaises(OkamError):
            ls_noidr.grab_snapshot(timeout=0.2, max_frames=2, require_keyframe=True)

        # Full short-lived session helper
        creds = Credentials(host="192.0.2.33", owner_password="pw", user_id="1")
        cipher = P2PCipher()
        peer = (creds.host, 40001)
        tx_cmds: list[bytes] = []

        def _on_send(sock: _FakeSock, data: bytes, addr) -> None:
            plain = cipher.decrypt(data)
            if plain == b"\xf1\x30\x00\x00":
                sock.rx.append((cipher.encrypt(_synthetic_f141()), peer))
            elif plain[:2] == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
                tx_cmds.append(plain[16:])
                if b"streamid=10" in plain:
                    sock.rx.append((_make_cgi_drw(cipher, 0, b"result=0;"), peer))
                    payload = _H264_SPS + _H264_PPS + _H264_IDR
                    blob = _make_media_header(len(payload), frame_type=0, seq=1) + payload
                    sock.rx.append((_make_media_chunk_drw(cipher, 0, blob), peer))
                elif b"streamid=16" in plain:
                    sock.rx.append((_make_cgi_drw(cipher, 1, b"result=0;"), peer))

        fake_sock = _FakeSock(on_sendto=_on_send)
        with patch("okam.session.socket.socket", return_value=fake_sock):
            bundle = grab_p2p_snapshot_bundle(
                creds,
                config=SessionConfig(
                    discovery_timeout=0.3, request_timeout=0.3, grace_window=0.02, retries=1
                ),
                timeout=0.4,
            )
        self.assertEqual(bundle.codec, "h264")
        self.assertEqual(bundle.frame_count, 1)
        self.assertTrue(fake_sock.closed)
        self.assertTrue(any(b"streamid=10&substream=2&" in c for c in tx_cmds))
        self.assertTrue(any(b"streamid=16&substream=0&" in c for c in tx_cmds))
        self.assertEqual(cipher.decrypt(fake_sock.tx[-1][0]), b"\xf1\xf0\x00\x00")

    def test_hlp2p_media_guard(self) -> None:
        creds = Credentials(
            host="192.0.2.34", owner_password="pw", user_id="1", transport_uid="VPTN-000123"
        )
        with self.assertRaises(OkamError):
            grab_p2p_snapshot_bundle(creds)
        session = OkamSession(creds)
        session._hlp2p = MagicMock()
        with self.assertRaises(OkamError):
            session.set_media_capture(True)
        with self.assertRaises(OkamError):
            session.read_media_frame(timeout=0.1)

    def test_decode_annexb_to_jpeg_optional_ffmpeg(self) -> None:
        with patch("okam.livestream.shutil.which", return_value=None):
            self.assertIsNone(decode_annexb_to_jpeg(_H264_IDR))

        fake_ok = types.SimpleNamespace(returncode=0, stdout=b"\xff\xd8\xff\xe0JPEGDATA")
        with (
            patch("okam.livestream.shutil.which", return_value="/usr/bin/ffmpeg"),
            patch("okam.livestream.subprocess.run", return_value=fake_ok) as run_mock,
        ):
            out = decode_annexb_to_jpeg(_H264_IDR, codec="hevc")
        self.assertEqual(out, b"\xff\xd8\xff\xe0JPEGDATA")
        self.assertIn("hevc", run_mock.call_args.args[0])

        fake_bad = types.SimpleNamespace(returncode=0, stdout=b"NOTJPEG")
        with (
            patch("okam.livestream.shutil.which", return_value="/usr/bin/ffmpeg"),
            patch("okam.livestream.subprocess.run", return_value=fake_bad),
        ):
            self.assertIsNone(decode_annexb_to_jpeg(_H264_IDR))

        # Input exceeding stdin size cap is rejected without spawning ffmpeg
        with (
            patch("okam.livestream.shutil.which", return_value="/usr/bin/ffmpeg"),
            patch("okam.livestream.subprocess.run") as run_mock,
        ):
            self.assertIsNone(
                decode_annexb_to_jpeg(b"\x00" * (MAX_DECODE_INPUT_BYTES + 1))
            )
            run_mock.assert_not_called()


def _load_camera_module():
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_cam = types.ModuleType("homeassistant.components.camera")
    ha_cam.Camera = type("Camera", (), {})

    class _Feature(int):
        STREAM = 2

    ha_cam.CameraEntityFeature = _Feature
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_er.async_get = MagicMock()
    ha_er.async_get.return_value.async_get_entity_id.return_value = None
    ha_ir = types.ModuleType("homeassistant.helpers.issue_registry")
    ha_ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")
    ha_ir.async_delete_issue = MagicMock()
    ha_ir.async_create_issue = MagicMock()
    ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_aio.async_get_clientsession = MagicMock()

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(COMPONENT_DIR)]

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object

    entity_mod = types.ModuleType("custom_components.okam_local.entity")

    class _FakeOkamEntity:
        def __init__(self, coordinator, entry_id: str, key: str) -> None:
            self.coordinator = coordinator
            self.entry_id = entry_id
            self.key = key
            self.entity_id = f"camera.{key}"

        @property
        def available(self) -> bool:
            return bool(getattr(self.coordinator, "last_update_success", True))

    entity_mod.OkamEntity = _FakeOkamEntity

    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.ClientError = Exception

    stubs = {
        "aiohttp": aiohttp_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.camera": ha_cam,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.entity_registry": ha_er,
        "homeassistant.helpers.issue_registry": ha_ir,
        "homeassistant.helpers.aiohttp_client": ha_aio,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.entity": entity_mod,
    }
    spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local.camera",
        COMPONENT_DIR / "camera.py",
    )
    assert spec and spec.loader
    with patch.dict(sys.modules, stubs):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


class TestCameraNoRtspGate(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cam_mod = _load_camera_module()

    def test_is_no_rtsp_camera_signals(self) -> None:
        fn = self.cam_mod.is_no_rtsp_camera
        # Open RTSP port always wins (mains RTSP path)
        self.assertFalse(fn([10554], {"support_Plaintext_Pwd": "0", "support_low_power": "8"}))
        # BW4-Plus signals with no open RTSP port
        self.assertTrue(fn([], {"support_Plaintext_Pwd": "0"}))
        self.assertTrue(fn([], {"support_low_power": "8"}))
        # Misleading stub support_rtspTls=1 alone does NOT trigger no-RTSP
        self.assertFalse(fn([], {"support_rtspTls": "1"}))
        # Mains before RTSP unlock (omitted or 1) stays on RTSP path
        self.assertFalse(fn([], {}))
        self.assertFalse(fn([], {"support_Plaintext_Pwd": "1", "support_low_power": "0"}))

    async def test_setup_no_rtsp_creates_snapshot_camera_without_go2rtc(self) -> None:
        coord = MagicMock()
        coord.data.status = {"support_Plaintext_Pwd": "0", "support_low_power": "8"}
        coord.creds = Credentials(host="192.0.2.40", owner_password="pw", user_id="1")
        entry = types.SimpleNamespace(
            entry_id="e1",
            data={"host": "192.0.2.40", "vuid": "SYNT1"},
            options={"go2rtc_url": "http://127.0.0.1:1984"},
            runtime_data=coord,
        )
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[])),
            patch.object(self.cam_mod.shutil, "which", return_value=None),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        self.assertEqual(len(added), 1)
        cam = added[0]
        self.assertIsInstance(cam, self.cam_mod.OkamP2PSnapshotCamera)
        self.assertEqual(int(cam._attr_supported_features), 0)
        self.assertFalse(cam.use_stream_for_stills)
        self.assertIsNone(await cam.stream_source())
        self.assertFalse(coord.go2rtc_enabled)

        # async_camera_image runs on dedicated short-lived helper, never coordinator._session
        fake_hass = MagicMock()

        async def _run_exec(fn, *args):
            return fn(*args)

        fake_hass.async_add_executor_job = _run_exec
        cam.hass = fake_hass
        lock_entered = False

        class _TrackedLock:
            def __enter__(self):
                nonlocal lock_entered
                lock_entered = True

            def __exit__(self, *_a):
                pass

        coord._lock = _TrackedLock()
        with patch.object(
            self.cam_mod, "grab_p2p_snapshot_jpeg", return_value=b"\xff\xd8SNAP"
        ) as grab_mock:
            img = await cam.async_camera_image()
        self.assertEqual(img, b"\xff\xd8SNAP")
        grab_mock.assert_called_once()
        self.assertFalse(lock_entered)
        coord.async_call.assert_not_called()

        # Error degrades cleanly to None once no cached frame exists
        cam._snapshot_cache.clear()
        with patch.object(
            self.cam_mod,
            "grab_p2p_snapshot_jpeg",
            side_effect=self.cam_mod.OkamError("offline"),
        ):
            self.assertIsNone(await cam.async_camera_image())

        # HLP2P unit marks snapshot entity unavailable and skips unverified PPPP ch1 snapshot
        self.assertTrue(cam.available)
        coord.creds = Credentials(
            host="192.0.2.40", owner_password="pw", user_id="1", transport_uid="VPTN-000123"
        )
        self.assertFalse(cam.available)
        with patch.object(self.cam_mod, "grab_p2p_snapshot_jpeg") as grab_mock:
            self.assertIsNone(await cam.async_camera_image())
            grab_mock.assert_not_called()

    async def test_snapshot_log_level_and_acquiring_guard(self) -> None:
        async def _make_camera(*, is_low_power: bool):
            coord = MagicMock()
            coord.is_low_power = is_low_power
            coord.power_state = self.cam_mod.CameraPowerState.AWAKE
            coord.last_update_success = True
            coord.data.status = {
                "support_Plaintext_Pwd": "0",
                "support_low_power": "8" if is_low_power else "0",
            }
            coord.creds = Credentials(host="192.0.2.42", owner_password="pw", user_id="1")
            entry = types.SimpleNamespace(
                entry_id="e_log",
                data={"host": "192.0.2.42", "vuid": "SYNT_LOG", "is_low_power": is_low_power},
                options={},
                runtime_data=coord,
            )
            coord.config_entry = entry
            added = []
            with (
                patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[])),
                patch.object(self.cam_mod.shutil, "which", return_value=None),
            ):
                await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
            cam = added[0]
            fake_hass = MagicMock()

            async def _run_exec(fn, *args):
                return fn(*args)

            fake_hass.async_add_executor_job = _run_exec
            cam.hass = fake_hass
            cam._snapshot_cache.clear()
            return cam

        discovery_err = self.cam_mod.OkamError("no discovery response from 192.0.2.42")

        # Low-power camera with "no discovery response": DEBUG only, no WARNING.
        lp_cam = await _make_camera(is_low_power=True)
        with (
            patch.object(self.cam_mod, "grab_p2p_snapshot_jpeg", side_effect=discovery_err),
            self.assertLogs(self.cam_mod._LOGGER, level=logging.DEBUG) as logs,
        ):
            self.assertIsNone(await lp_cam.async_camera_image())
        snap_records = [r for r in logs.records if "P2P snapshot failed" in r.getMessage()]
        self.assertTrue(any(r.levelno == logging.DEBUG for r in snap_records))
        self.assertFalse(any(r.levelno == logging.WARNING for r in snap_records))

        # Mains camera with the same error: keeps WARNING.
        mains_cam = await _make_camera(is_low_power=False)
        with (
            patch.object(self.cam_mod, "grab_p2p_snapshot_jpeg", side_effect=discovery_err),
            self.assertLogs(self.cam_mod._LOGGER, level=logging.DEBUG) as logs,
        ):
            self.assertIsNone(await mains_cam.async_camera_image())
        snap_records = [r for r in logs.records if "P2P snapshot failed" in r.getMessage()]
        self.assertTrue(any(r.levelno == logging.WARNING for r in snap_records))

        # Low-power camera with a different OkamError: keeps WARNING.
        lp_cam._snapshot_cache.clear()
        with (
            patch.object(
                self.cam_mod,
                "grab_p2p_snapshot_jpeg",
                side_effect=self.cam_mod.OkamError("offline"),
            ),
            self.assertLogs(self.cam_mod._LOGGER, level=logging.DEBUG) as logs,
        ):
            self.assertIsNone(await lp_cam.async_camera_image())
        snap_records = [r for r in logs.records if "P2P snapshot failed" in r.getMessage()]
        self.assertTrue(any(r.levelno == logging.WARNING for r in snap_records))

        # While loopback server is acquiring and manager is not streaming yet: skip discovery.
        fake_mgr = types.SimpleNamespace(is_streaming=False)
        real_srv = self.cam_mod.LoopbackLiveViewServer(fake_mgr)
        lp_cam._liveview_manager = fake_mgr
        lp_cam._liveview_server = real_srv
        lp_cam._snapshot_cache.clear()
        real_srv._acquiring = 1
        self.assertTrue(real_srv.is_acquiring)
        with patch.object(
            self.cam_mod, "grab_p2p_snapshot_jpeg", return_value=b"\xff\xd8SNAP"
        ) as grab_mock:
            self.assertIsNone(await lp_cam.async_camera_image())
            grab_mock.assert_not_called()

        # Once acquiring returns to zero and stream is still inactive, normal grab resumes.
        real_srv._acquiring = 0
        self.assertFalse(real_srv.is_acquiring)
        lp_cam._snapshot_cache.clear()
        with patch.object(
            self.cam_mod, "grab_p2p_snapshot_jpeg", return_value=b"\xff\xd8SNAP"
        ) as grab_mock:
            self.assertEqual(await lp_cam.async_camera_image(), b"\xff\xd8SNAP")
            grab_mock.assert_called_once()

    async def test_mains_rtsp_path_unchanged(self) -> None:
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1", "support_mutil_sensor_stream": "1"}
        coord.creds = Credentials(host="192.0.2.41", owner_password="pw", user_id="1")
        entry = types.SimpleNamespace(
            entry_id="e2",
            data={"host": "192.0.2.41", "vuid": "SYNT2"},
            options={},
            runtime_data=coord,
        )
        added = []
        with patch.object(
            self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554, 10555])
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        self.assertEqual(len(added), 4)
        self.assertTrue(all(isinstance(c, self.cam_mod.OkamCamera) for c in added))
        self.assertEqual(
            await added[0].stream_source(),
            "rtsp://admin:888888@192.0.2.41:10554/tcp/av0_0",
        )
        self.assertTrue(added[0].use_stream_for_stills)
        self.assertEqual(
            int(added[0]._attr_supported_features),
            int(self.cam_mod.CameraEntityFeature.STREAM),
        )
