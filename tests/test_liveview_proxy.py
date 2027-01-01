"""Offline tests for the loopback live-view proxy, snapshot cache, and placeholders."""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import shutil
import struct
import subprocess
import sys
import threading
import time
import types
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.livestream import (  # noqa: E402
    FfmpegMissingError,
    Hlp2pUnsupportedError,
    PreambleCache,
    build_ffmpeg_mux_cmd,
    grab_p2p_snapshot_jpeg,
    terminate_muxer,
)
from okam.liveview_proxy import (  # noqa: E402
    _END,
    BASIC_AUTH_USER,
    MAX_ARCHIVED_CLIENT_STATS,
    STREAM_PATH,
    TS_PACKET_SIZE,
    TS_SYNC_BYTE,
    ClientQueue,
    LiveViewSessionManager,
    LoopbackLiveViewServer,
    extract_ts_headers,
)
from okam.placeholders import (  # noqa: E402
    PNG_SIGNATURE,
    parse_png_header,
    render_placeholder_png,
)
from okam.session import Credentials, MediaFrame, OkamError  # noqa: E402
from okam.snapshot_cache import (  # noqa: E402
    CameraPowerState,
    GlobalSnapshotBudget,
    SnapshotCache,
    get_default_snapshot_budget,
    parse_jpeg_dimensions,
)

# ---------------------------------------------------------------------------
# Deterministic fake clocks & media doubles
# ---------------------------------------------------------------------------


class _FakeTimerHandle:
    def __init__(self, fire_at: float, callback: Callable[[], None]) -> None:
        self.fire_at = fire_at
        self.callback = callback
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self._lock = threading.Lock()
        self._now = start
        self._timers: list[_FakeTimerHandle] = []

    def now(self) -> float:
        with self._lock:
            return self._now

    def schedule(self, delay: float, callback: Callable[[], None]) -> _FakeTimerHandle:
        with self._lock:
            handle = _FakeTimerHandle(self._now + max(0.0, delay), callback)
            self._timers.append(handle)
            return handle

    def advance(self, seconds: float) -> int:
        with self._lock:
            target = self._now + seconds
        fired = 0
        while True:
            with self._lock:
                due = [
                    item
                    for item in self._timers
                    if not item.cancelled and item.fire_at <= target
                ]
                if not due:
                    self._now = target
                    return fired
                due.sort(key=lambda item: item.fire_at)
                nxt = due[0]
                self._timers.remove(nxt)
                self._now = nxt.fire_at
            nxt.callback()
            fired += 1


class _SimpleClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_h264_params_only(four_byte: bool = True) -> MediaFrame:
    sc = b"\x00\x00\x00\x01" if four_byte else b"\x00\x00\x01"
    sps = sc + b"\x67\x42\x00\x1f\xaa\xbb"
    pps = sc + b"\x68\xce\x38\x80"
    return MediaFrame(
        frame_type=0, ts_ms=0, ts_sec=1, seq=0, length=len(sps + pps), stream_marker=0x81, payload=sps + pps
    )


def _make_h264_idr(seq: int, *, four_byte: bool = True, filler: int = 32) -> MediaFrame:
    sc = b"\x00\x00\x00\x01" if four_byte else b"\x00\x00\x01"
    sps = sc + b"\x67\x42\x00\x1f\xaa\xbb"
    pps = sc + b"\x68\xce\x38\x80"
    idr = sc + b"\x65" + bytes([seq & 0xFF]) * filler
    payload = sps + pps + idr
    return MediaFrame(
        frame_type=0, ts_ms=seq * 40, ts_sec=1, seq=seq, length=len(payload), stream_marker=0x81, payload=payload
    )


def _make_h264_idr_only(seq: int, *, filler: int = 32) -> MediaFrame:
    sc = b"\x00\x00\x00\x01"
    payload = sc + b"\x65" + bytes([seq & 0xFF]) * filler
    return MediaFrame(
        frame_type=0, ts_ms=seq * 40, ts_sec=1, seq=seq, length=len(payload), stream_marker=0x81, payload=payload
    )


def _make_h264_p(seq: int, *, filler: int = 24) -> MediaFrame:
    sc = b"\x00\x00\x00\x01"
    payload = sc + b"\x41" + bytes([seq & 0xFF]) * filler
    return MediaFrame(
        frame_type=1, ts_ms=seq * 40, ts_sec=1, seq=seq, length=len(payload), stream_marker=0x81, payload=payload
    )


def _make_hevc_idr(seq: int, *, filler: int = 32) -> MediaFrame:
    sc = b"\x00\x00\x01"
    vps = sc + b"\x40\x01\x0c\x01\xff"
    sps = sc + b"\x42\x01\x01\x01\x60"
    pps = sc + b"\x44\x01\xc0\x73\xc0"
    idr = sc + b"\x26\x01" + bytes([seq & 0xFF]) * filler
    payload = vps + sps + pps + idr
    return MediaFrame(
        frame_type=0x10, ts_ms=seq * 40, ts_sec=1, seq=seq, length=len(payload), stream_marker=0x81, payload=payload
    )


def _make_audio(seq: int) -> MediaFrame:
    payload = b"AUDIO" * 8
    return MediaFrame(
        frame_type=8, ts_ms=seq * 20, ts_sec=1, seq=seq, length=len(payload), stream_marker=0x81, payload=payload
    )


def _make_minimal_jpeg(width: int = 1280, height: int = 720, tag: bytes = b"") -> bytes:
    sof0_payload = struct.pack(">BHHB", 8, height, width, 3) + bytes(
        [1, 0x22, 0, 2, 0x11, 1, 3, 0x11, 1]
    )
    sof0 = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    com = b""
    if tag:
        com = b"\xff\xfe" + struct.pack(">H", len(tag) + 2) + tag
    return b"\xff\xd8" + sof0 + com + b"\xff\xd9"


class _FakeMediaBus:
    """Tracks open/close counts across generations of FakeMediaSource."""

    def __init__(self, transport_uid: str = "") -> None:
        self.transport_uid = transport_uid
        self._cond = threading.Condition()
        self._queue: list[MediaFrame] = []
        self.open = False
        self.opened_count = 0
        self.closed_count = 0

    def make_source(self) -> _FakeMediaSource:
        return _FakeMediaSource(self)

    def push(self, frame: MediaFrame) -> None:
        with self._cond:
            self._queue.append(frame)
            self._cond.notify_all()


class _FakeMediaSource:
    def __init__(self, bus: _FakeMediaBus) -> None:
        self._bus = bus

    @property
    def transport_uid(self) -> str:
        return self._bus.transport_uid

    def open_and_start(self) -> None:
        if self._bus.transport_uid:
            raise Hlp2pUnsupportedError("HLP2P unsupported")
        with self._bus._cond:
            self._bus.open = True
            self._bus.opened_count += 1

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._bus._cond:
            while not self._bus._queue and self._bus.open:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._bus._cond.wait(timeout=rem)
            if not self._bus._queue:
                return None
            return self._bus._queue.pop(0)

    def stop_and_close(self) -> None:
        with self._bus._cond:
            self._bus.open = False
            self._bus.closed_count += 1
            self._bus._queue.clear()
            self._bus._cond.notify_all()


class _ByteStream:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._buf = bytearray()
        self._writer_closed = False
        self._reader_closed = False

    def write(self, data: bytes) -> int:
        with self._cond:
            if self._reader_closed:
                raise BrokenPipeError("pipe reader closed")
            if self._writer_closed:
                raise ValueError("write to closed pipe")
            self._buf.extend(data)
            self._cond.notify_all()
            return len(data)

    def read(self, size: int = -1) -> bytes:
        with self._cond:
            while not self._buf and not self._writer_closed and not self._reader_closed:
                self._cond.wait(timeout=0.05)
            if self._reader_closed or (not self._buf and self._writer_closed):
                return b""
            if size is None or size < 0 or size >= len(self._buf):
                out = bytes(self._buf)
                self._buf.clear()
                return out
            out = bytes(self._buf[:size])
            del self._buf[:size]
            return out

    def close_writer(self) -> None:
        with self._cond:
            self._writer_closed = True
            self._cond.notify_all()

    def close_reader(self) -> None:
        with self._cond:
            self._reader_closed = True
            self._cond.notify_all()


class _PipeWriter:
    def __init__(self, stream: _ByteStream) -> None:
        self._stream = stream
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.closed:
            raise ValueError("closed")
        return self._stream.write(data)

    def flush(self) -> None:
        return

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._stream.close_writer()


class _PipeReader:
    def __init__(self, stream: _ByteStream) -> None:
        self._stream = stream
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        if self.closed:
            return b""
        return self._stream.read(size)

    def close(self) -> None:
        self.closed = True
        self._stream.close_reader()


def _pack_ts_packets(payload: bytes, pid: int = 0x0100) -> bytes:
    out = bytearray()
    cap = TS_PACKET_SIZE - 4
    offset = 0
    cc = 0
    first = True
    while offset < len(payload):
        part = payload[offset : offset + cap]
        offset += len(part)
        pusi = 0x40 if first else 0x00
        first = False
        out.extend(bytes([TS_SYNC_BYTE, pusi | ((pid >> 8) & 0x1F), pid & 0xFF, 0x10 | (cc & 0x0F)]))
        cc = (cc + 1) & 0x0F
        out.extend(part)
        if len(part) < cap:
            out.extend(b"\xff" * (cap - len(part)))
    return bytes(out)


def _make_fake_pat(pmt_pid: int = 0x1000) -> bytes:
    pkt = bytearray(b"\xff" * TS_PACKET_SIZE)
    pkt[0:4] = bytes([TS_SYNC_BYTE, 0x40, 0x00, 0x10])
    pkt[4] = 0x00  # pointer_field
    # table_id=0, section_length=13 (5 bytes header + 4 bytes entry + 4 bytes CRC)
    pkt[5:13] = bytes([0x00, 0xB0, 0x0D, 0x00, 0x01, 0xC1, 0x00, 0x00])
    pkt[13:17] = bytes([0x00, 0x01, 0xE0 | ((pmt_pid >> 8) & 0x1F), pmt_pid & 0xFF])
    return bytes(pkt)


def _make_fake_pmt(pmt_pid: int = 0x1000) -> bytes:
    pkt = bytearray(b"\xff" * TS_PACKET_SIZE)
    pkt[0:4] = bytes([TS_SYNC_BYTE, 0x40 | ((pmt_pid >> 8) & 0x1F), pmt_pid & 0xFF, 0x10])
    pkt[4] = 0x00
    pkt[5] = 0x02  # PMT table_id
    return bytes(pkt)


class _FakeFfmpegProcess:
    def __init__(
        self,
        cmd: list[str],
        *,
        hang_on_terminate: bool = False,
        exit_immediately_code: int | None = None,
    ) -> None:
        self.cmd = list(cmd)
        self.hang_on_terminate = hang_on_terminate
        self._in = _ByteStream()
        self._out = _ByteStream()
        self._err = _ByteStream()
        self.stdin = _PipeWriter(self._in)
        self.stdout = _PipeReader(self._out)
        self.stderr = _PipeReader(self._err)
        self.returncode: int | None = None
        self.terminated_called = False
        self.killed_called = False
        self._stop = threading.Event()
        self._done = threading.Event()
        if exit_immediately_code is not None:
            self.returncode = exit_immediately_code
            self._err.write(b"fake ffmpeg immediate error\n")
            self._out.close_writer()
            self._err.close_writer()
            self._done.set()
            self._thread = None
        else:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def _run(self) -> None:
        sent_tables = False
        try:
            while not self._stop.is_set():
                data = self._in.read(4096)
                if not data:
                    break
                out = bytearray()
                if not sent_tables:
                    out.extend(_make_fake_pat(0x1000))
                    out.extend(_make_fake_pmt(0x1000))
                    sent_tables = True
                out.extend(_pack_ts_packets(data))
                try:
                    self._out.write(bytes(out))
                except BrokenPipeError:
                    break
        finally:
            if self.returncode is None:
                self.returncode = 0
            self._out.close_writer()
            self._err.close_writer()
            self._done.set()

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated_called = True
        if self.hang_on_terminate:
            return
        self.returncode = -15
        self._stop.set()
        self._in.close_writer()

    def kill(self) -> None:
        self.killed_called = True
        self.returncode = -9
        self._stop.set()
        self._in.close_writer()
        self._out.close_reader()

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout=timeout):
            raise subprocess.TimeoutExpired(self.cmd, timeout or 0.0)
        return 0 if self.returncode is None else self.returncode


async def _async_http_get(
    port: int,
    target: str,
    *,
    method: str = "GET",
    read_bytes: int = 0,
    basic_auth: tuple[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        auth_line = ""
        if basic_auth is not None:
            raw = f"{basic_auth[0]}:{basic_auth[1]}".encode("latin-1")
            b64 = base64.b64encode(raw).decode("ascii")
            auth_line = f"Authorization: Basic {b64}\r\n"
        req = (
            f"{method} {target} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"{auth_line}"
            "Connection: close\r\n\r\n"
        )
        writer.write(req.encode("ascii"))
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split(" ")[1])
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        body = bytearray()
        if read_bytes > 0:
            while len(body) < read_bytes:
                chunk = await asyncio.wait_for(
                    reader.read(min(TS_PACKET_SIZE * 2, read_bytes - len(body))),
                    timeout=5.0,
                )
                if not chunk:
                    break
                body.extend(chunk)
        return status, headers, bytes(body)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Unit & loopback tests
# ---------------------------------------------------------------------------


class TestAnnexBAndFfmpegHelpers(unittest.TestCase):
    def test_preamble_cache_h264_hevc_idr_n_lp_and_reset(self) -> None:
        cache = PreambleCache()
        cache.feed_frame(_make_h264_p(1).payload)
        self.assertFalse(cache.is_ready)
        self.assertFalse(cache.is_keyframe_ready)
        self.assertEqual(cache.preamble_bytes(), b"")

        # Parameter sets alone mark is_ready but NOT is_keyframe_ready.
        cache.feed_frame(_make_h264_params_only(four_byte=False).payload)
        self.assertTrue(cache.is_ready)
        self.assertFalse(cache.is_keyframe_ready)

        cache.feed_frame(_make_h264_idr_only(2).payload)
        self.assertTrue(cache.is_keyframe_ready)
        self.assertEqual(cache.codec, "h264")
        self.assertTrue(cache.preamble_bytes().startswith(b"\x00\x00\x01\x67"))
        self.assertIn(b"\x00\x00\x01\x68", cache.preamble_bytes())
        self.assertIn(b"\x00\x00\x00\x01\x65", cache.preamble_bytes())

        # Chunk-split feeding across NAL boundary preserves 4-byte start codes.
        cache.reset()
        self.assertFalse(cache.is_ready)
        f4 = _make_h264_idr(3, four_byte=True).payload + _make_h264_p(4).payload
        mid = len(f4) // 2
        cache.feed_chunk(f4[:mid])
        cache.feed_chunk(f4[mid:])
        self.assertTrue(cache.is_keyframe_ready)
        self.assertTrue(cache.preamble_bytes().startswith(b"\x00\x00\x00\x01\x67"))

        # HEVC requires VPS + SPS + PPS + IDR and must classify IDR_N_LP (0x28 0x01) as HEVC IDR.
        cache.reset()
        cache.feed_frame(_make_hevc_idr(5).payload, frame_type_hint=0x10)
        self.assertTrue(cache.is_keyframe_ready)
        self.assertEqual(cache.codec, "hevc")
        self.assertTrue(cache.preamble_bytes().startswith(b"\x00\x00\x01\x40\x01"))
        hevc_idr_n_lp = b"\x00\x00\x00\x01\x28\x01\xaf\x00" + b"\x44" * 8
        cache.feed_frame(hevc_idr_n_lp, frame_type_hint=0)
        self.assertEqual(cache.idr, hevc_idr_n_lp)
        self.assertEqual(cache.codec, "hevc")

    def test_ffmpeg_cmd_builder_and_terminate_escalation(self) -> None:
        cmd = build_ffmpeg_mux_cmd("/usr/bin/ffmpeg", "h264")
        self.assertIsInstance(cmd, list)
        self.assertEqual(cmd[0], "/usr/bin/ffmpeg")
        self.assertIn("-fflags", cmd)
        self.assertIn("+genpts", cmd)
        self.assertIn("-use_wallclock_as_timestamps", cmd)
        self.assertIn("copy", cmd)
        self.assertIn("mpegts", cmd)
        self.assertIn("+resend_headers", cmd)
        self.assertIn("-muxdelay", cmd)
        self.assertIn("-muxpreload", cmd)
        self.assertIn("hevc", build_ffmpeg_mux_cmd("/usr/bin/ffmpeg", "hevc"))
        with self.assertRaises(ValueError):
            build_ffmpeg_mux_cmd("/usr/bin/ffmpeg", "vp9")
        with self.assertRaises(FfmpegMissingError):
            build_ffmpeg_mux_cmd("", "h264")

        proc = _FakeFfmpegProcess(["/fake/ffmpeg"], hang_on_terminate=True)
        terminated, killed = terminate_muxer(proc, term_timeout=0.05, kill_timeout=0.5)
        self.assertTrue(terminated)
        self.assertTrue(killed)
        self.assertTrue(proc.terminated_called)
        self.assertTrue(proc.killed_called)
        self.assertEqual(proc.poll(), -9)

    def test_extract_ts_headers_pat_pmt(self) -> None:
        pat = _make_fake_pat(0x1234)
        pmt = _make_fake_pmt(0x1234)
        data = pat + pmt + _pack_ts_packets(b"video", pid=0x0100)
        found_pat, found_pmt, pmt_pid = extract_ts_headers(data, b"", b"", None)
        self.assertEqual(pmt_pid, 0x1234)
        self.assertEqual(found_pat, pat)
        self.assertEqual(found_pmt, pmt)

    def test_client_queue_byte_cap_and_oversized_drop(self) -> None:
        cq = ClientQueue("c1", max_chunks=10, max_bytes=100)
        self.assertEqual(cq.push(b"a" * 60), 0)
        self.assertEqual(cq.push(b"b" * 60), 1)
        self.assertEqual(cq.push(b"c" * 120), 1)
        stats = cq.snapshot_stats()
        self.assertEqual(stats.dropped_chunks, 2)
        self.assertEqual(stats.dropped_bytes, 180)
        self.assertEqual(cq.get(timeout=0.1), b"b" * 60)
        cq.close()
        self.assertIs(cq.get(timeout=0.1), _END)


class TestLoopbackLiveViewProxy(unittest.IsolatedAsyncioTestCase):
    async def test_lazy_start_auth_and_sanitization(self) -> None:
        clock = _FakeClock()
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=clock,
            unused_token_ttl=60.0,
        )
        server = LoopbackLiveViewServer(mgr)
        port = await server.start()
        try:
            url = server.stream_source()
            parsed = urlsplit(url)
            self.assertEqual(parsed.scheme, "http")
            self.assertEqual(parsed.hostname, "127.0.0.1")
            self.assertEqual(parsed.port, port)
            self.assertEqual(parsed.username, BASIC_AUTH_USER)
            self.assertEqual(parsed.path, STREAM_PATH)
            self.assertEqual(parsed.query, "")
            # Repeated stream_source() calls return the identical URL/token.
            self.assertEqual(server.stream_source(), url)
            # Strictly lazy: calling stream_source() does NOT open P2P yet.
            self.assertEqual(bus.opened_count, 0)
            self.assertFalse(mgr.is_streaming)

            token = parsed.password
            assert token is not None
            self.assertNotIn(token, repr(mgr))
            diag = mgr.stats().as_diagnostics_dict()
            self.assertNotIn(token, str(diag))
            self.assertNotIn("token", str(diag).lower())

            path = parsed.path
            s_missing, h_missing, _ = await _async_http_get(port, path)
            s_wrong_q, _, _ = await _async_http_get(port, f"{path}?token=bad")
            s_wrong_basic, _, _ = await _async_http_get(
                port, path, basic_auth=(BASIC_AUTH_USER, "bad")
            )
            s_wrong_user, _, _ = await _async_http_get(
                port, path, basic_auth=("wronguser", token)
            )
            s_old_gen_path, _, _ = await _async_http_get(
                port, "/stream/1.ts", basic_auth=(BASIC_AUTH_USER, token)
            )
            s_wrong_gen, _, _ = await _async_http_get(
                port, "/stream/99.ts", basic_auth=(BASIC_AUTH_USER, token)
            )
            s_method, _, _ = await _async_http_get(
                port, path, method="POST", basic_auth=(BASIC_AUTH_USER, token)
            )
            s_other, h_other, _ = await _async_http_get(port, "/other")
            s_long, _, _ = await _async_http_get(port, "/stream/" + ("a" * 600) + ".ts")
            # Uniform 401 with Basic challenge & nosniff across all auth/route failures.
            for status in (
                s_missing,
                s_wrong_q,
                s_wrong_basic,
                s_wrong_user,
                s_old_gen_path,
                s_wrong_gen,
                s_other,
            ):
                self.assertEqual(status, 401)
            self.assertEqual(h_missing.get("www-authenticate"), 'Basic realm="okam"')
            self.assertEqual(h_missing.get("x-content-type-options"), "nosniff")
            self.assertEqual(h_other.get("www-authenticate"), 'Basic realm="okam"')
            self.assertEqual(s_method, 405)
            self.assertEqual(s_long, 414)
            self.assertEqual(bus.opened_count, 0)

            # Unredeemed server-lifetime token does NOT expire past old unused_token_ttl.
            clock.advance(600.0)
            self.assertEqual(server.stream_source(), url)
            self.assertTrue(mgr.verify_token(token))
            self.assertEqual(bus.opened_count, 0)
        finally:
            mgr.teardown_now()
            await server.close()

        # After server.close(), the old URL is no longer usable and token is cleared.
        self.assertFalse(mgr.verify_token(token))
        closed_ok = False
        try:
            s_after, _, _ = await _async_http_get(
                port, path, basic_auth=(BASIC_AUTH_USER, token)
            )
            closed_ok = s_after != 200
        except OSError:
            closed_ok = True
        self.assertTrue(closed_ok)

    async def test_is_acquiring_tracks_concurrent_and_failed_or_cancelled_clients(self) -> None:
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
            max_viewers=4,
        )
        entered = [asyncio.Event(), asyncio.Event()]
        release = [asyncio.Event(), asyncio.Event()]
        results: list[float | bool | None | Exception] = [OkamError("wake failed"), None]
        call_idx = 0

        async def _before_acquire() -> float | bool | None:
            nonlocal call_idx
            idx = call_idx
            call_idx += 1
            if idx < len(entered):
                entered[idx].set()
                await release[idx].wait()
                outcome = results[idx]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            return None

        server = LoopbackLiveViewServer(mgr, before_acquire=_before_acquire)
        port = await server.start()
        try:
            parsed = urlsplit(server.stream_source())
            assert parsed.password is not None
            auth = (BASIC_AUTH_USER, parsed.password)
            self.assertFalse(server.is_acquiring)
            self.assertEqual(server._acquiring, 0)

            # Two simultaneous clients increment the counter to 2.
            req1 = asyncio.create_task(_async_http_get(port, parsed.path, basic_auth=auth))
            await asyncio.wait_for(entered[0].wait(), timeout=2.0)
            req2 = asyncio.create_task(
                _async_http_get(port, parsed.path, basic_auth=auth, read_bytes=TS_PACKET_SIZE)
            )
            await asyncio.wait_for(entered[1].wait(), timeout=2.0)
            self.assertTrue(server.is_acquiring)
            self.assertEqual(server._acquiring, 2)

            # Failing client 1 decrements to 1 while client 2 is still acquiring.
            release[0].set()
            s1, _, _ = await asyncio.wait_for(req1, timeout=2.0)
            self.assertEqual(s1, 503)
            self.assertTrue(server.is_acquiring)
            self.assertEqual(server._acquiring, 1)

            # Succeeding client 2 decrements back to 0 and starts streaming.
            release[1].set()
            await asyncio.sleep(0.05)
            bus.push(_make_h264_idr(1, filler=64))
            s2, _, body2 = await asyncio.wait_for(req2, timeout=2.0)
            self.assertEqual(s2, 200)
            self.assertEqual(body2[0], TS_SYNC_BYTE)
            self.assertFalse(server.is_acquiring)
            self.assertEqual(server._acquiring, 0)

            # Failing acquire_viewer (missing ffmpeg) resets counter to 0.
            mgr.teardown_now()
            mgr._ffmpeg_path = None
            s3, _, _ = await asyncio.wait_for(
                _async_http_get(port, parsed.path, basic_auth=auth), timeout=2.0
            )
            self.assertEqual(s3, 503)
            self.assertFalse(server.is_acquiring)
            self.assertEqual(server._acquiring, 0)
        finally:
            mgr.teardown_now()
            await server.close()

        # Cancellation while blocked inside _before_acquire resets counter to 0.
        cancel_entered = asyncio.Event()
        cancel_block = asyncio.Event()

        async def _blocking_before_acquire() -> None:
            cancel_entered.set()
            await cancel_block.wait()

        bus_c = _FakeMediaBus()
        mgr_c = LiveViewSessionManager(
            bus_c.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
        )
        srv_c = LoopbackLiveViewServer(mgr_c, before_acquire=_blocking_before_acquire)
        port_c = await srv_c.start()
        try:
            parsed_c = urlsplit(srv_c.stream_source())
            assert parsed_c.password is not None
            req_c = asyncio.create_task(
                _async_http_get(
                    port_c, parsed_c.path, basic_auth=(BASIC_AUTH_USER, parsed_c.password)
                )
            )
            await asyncio.wait_for(cancel_entered.wait(), timeout=2.0)
            self.assertTrue(srv_c.is_acquiring)
            self.assertEqual(srv_c._acquiring, 1)
            await asyncio.wait_for(srv_c.close(), timeout=2.0)
            self.assertFalse(srv_c.is_acquiring)
            self.assertEqual(srv_c._acquiring, 0)
            req_c.cancel()
            try:
                await req_c
            except (asyncio.CancelledError, asyncio.IncompleteReadError, OSError):
                pass
        finally:
            mgr_c.teardown_now()
            await srv_c.close()

    async def test_preamble_gating_no_ffmpeg_bytes_before_sps_pps_idr(self) -> None:
        bus = _FakeMediaBus()
        spawned: list[_FakeFfmpegProcess] = []

        def _spawn(cmd: list[str]) -> _FakeFfmpegProcess:
            proc = _FakeFfmpegProcess(cmd)
            spawned.append(proc)
            return proc

        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_spawn,
            clock=_FakeClock(),
            preamble_wait_timeout=5.0,
        )
        sub = mgr.acquire_viewer("gate_test")
        try:
            # P-frame alone -> no ffmpeg spawn (and not fed later as orphaned pre-IDR frame).
            bus.push(_make_h264_p(1))
            await asyncio.sleep(0.08)
            self.assertEqual(len(spawned), 0)
            self.assertEqual(mgr.stats().video_frames_fed, 0)

            # SPS+PPS without IDR -> still no ffmpeg spawn.
            bus.push(_make_h264_params_only())
            await asyncio.sleep(0.08)
            self.assertEqual(len(spawned), 0)
            self.assertEqual(mgr.stats().video_frames_fed, 0)

            # IDR completes preamble -> ffmpeg spawns once and receives SPS+PPS + IDR cleanly.
            bus.push(_make_h264_idr_only(2, filler=64))
            await asyncio.sleep(0.15)
            self.assertEqual(len(spawned), 1)
            self.assertIn("h264", spawned[0].cmd)
            self.assertEqual(mgr.stats().video_frames_fed, 2)
            self.assertTrue(mgr.stats().preamble_ready)
        finally:
            sub.close()
            mgr.teardown_now()

    async def test_concurrent_clients_slow_drop_snapshot_and_idle_teardown(self) -> None:
        clock = _FakeClock()
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=clock,
            idle_timeout=20.0,
            client_max_chunks=3,
            client_max_bytes=TS_PACKET_SIZE * 6,
        )
        server = LoopbackLiveViewServer(mgr)
        port = await server.start()
        try:
            url = server.stream_source()
            parsed = urlsplit(url)
            token = parsed.password
            assert token is not None
            stream_path = parsed.path

            stalled = mgr.acquire_viewer("slow_stalled")
            stop_push = threading.Event()

            def _feed() -> None:
                seq = 0
                while not stop_push.is_set() and seq < 40:
                    if seq % 10 == 0:
                        bus.push(_make_h264_idr(seq, filler=180))
                    elif seq % 5 == 0:
                        bus.push(_make_audio(seq))
                    else:
                        bus.push(_make_h264_p(seq, filler=180))
                    seq += 1
                    time.sleep(0.01)

            fast_task = asyncio.create_task(
                _async_http_get(
                    port,
                    f"{stream_path}?cid=ignored_attacker_cid",
                    basic_auth=(BASIC_AUTH_USER, token),
                    read_bytes=TS_PACKET_SIZE * 4,
                )
            )
            slow_task = asyncio.create_task(
                _async_http_get(
                    port,
                    f"{stream_path}?token={token}",
                    read_bytes=TS_PACKET_SIZE * 4,
                )
            )
            await asyncio.sleep(0.05)
            feed_t = threading.Thread(target=_feed, daemon=True)
            feed_t.start()

            bundle, codec = await asyncio.to_thread(mgr.grab_snapshot_bundle, 2.0)
            self.assertEqual(codec, "h264")
            self.assertIn(b"\x67", bundle)
            self.assertIn(b"\x65", bundle)

            res_fast, res_slow = await asyncio.gather(fast_task, slow_task)
            # Let enough audio + video frames flow to deterministically exercise
            # both audio skipping and stalled-viewer drop-oldest backpressure.
            await asyncio.to_thread(feed_t.join, 2.0)
            stop_push.set()
            await asyncio.sleep(0.08)
            stalled.close()

            for status, headers, body in (res_fast, res_slow):
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("content-type"), "video/mp2t")
                self.assertEqual(headers.get("cache-control"), "no-store")
                self.assertEqual(headers.get("x-content-type-options"), "nosniff")
                self.assertEqual(body[0], TS_SYNC_BYTE)
                self.assertEqual(len(body) % TS_PACKET_SIZE, 0)

            self.assertEqual(bus.opened_count, 1)
            stats = mgr.stats()
            self.assertGreater(stats.audio_frames_skipped, 0)
            self.assertGreater(stats.video_frames_fed, 0)
            self.assertGreater(stats.ts_bytes_out, 0)
            self.assertGreater(stats.client_stats["slow_stalled"].dropped_chunks, 0)
            # Untrusted query cid must be ignored (server-generated IDs only).
            self.assertNotIn("ignored_attacker_cid", stats.client_stats)
            http_clients = [
                cs for cid, cs in stats.client_stats.items() if cid != "slow_stalled"
            ]
            self.assertEqual(len(http_clients), 2)
            self.assertTrue(
                all(cs.delivered_bytes >= TS_PACKET_SIZE * 4 for cs in http_clients)
            )
            self.assertTrue(any(cs.dropped_chunks == 0 for cs in http_clients))
            self.assertEqual(stats.active_viewers, 0)

            # Idle teardown with injected clock.
            self.assertTrue(stats.streaming)
            clock.advance(19.0)
            self.assertTrue(mgr.stats().streaming)
            self.assertEqual(bus.closed_count, 0)

            # Re-acquiring cancels teardown.
            rejoin = mgr.acquire_viewer("rejoin")
            clock.advance(10.0)
            self.assertTrue(mgr.stats().streaming)
            self.assertEqual(bus.closed_count, 0)
            rejoin.close()

            # Full idle expiry tears down session but preserves the stable server URL/token.
            clock.advance(20.0)
            self.assertFalse(mgr.stats().streaming)
            self.assertEqual(bus.closed_count, 1)
            self.assertEqual(mgr.stats().idle_teardowns, 1)
            gen_before_replay = mgr.stats().active_generation

            # Regression test: replaying the ORIGINAL URL after idle teardown still
            # authorizes (200) and restarts a new internal pump generation cleanly.
            self.assertEqual(server.stream_source(), url)
            replay_task = asyncio.create_task(
                _async_http_get(
                    port,
                    stream_path,
                    basic_auth=(BASIC_AUTH_USER, token),
                    read_bytes=TS_PACKET_SIZE * 2,
                )
            )
            await asyncio.sleep(0.05)
            bus.push(_make_h264_idr(50, filler=180))
            replay_status, replay_headers, replay_body = await replay_task
            self.assertEqual(replay_status, 200)
            self.assertEqual(replay_headers.get("content-type"), "video/mp2t")
            self.assertEqual(replay_body[0], TS_SYNC_BYTE)
            self.assertEqual(bus.opened_count, 2)
            self.assertGreater(mgr.stats().active_generation, gen_before_replay)
            self.assertEqual(server.stream_source(), url)

            # Explicit teardown_now() + restart cycle also preserves the stable URL/token.
            mgr.teardown_now()
            self.assertFalse(mgr.stats().streaming)
            self.assertEqual(server.stream_source(), url)
            self.assertTrue(mgr.verify_token(token))
            replay2_task = asyncio.create_task(
                _async_http_get(
                    port,
                    stream_path,
                    basic_auth=(BASIC_AUTH_USER, token),
                    read_bytes=TS_PACKET_SIZE * 2,
                )
            )
            await asyncio.sleep(0.05)
            bus.push(_make_h264_idr(60, filler=180))
            replay2_status, _, replay2_body = await replay2_task
            self.assertEqual(replay2_status, 200)
            self.assertEqual(replay2_body[0], TS_SYNC_BYTE)
            self.assertEqual(bus.opened_count, 3)
        finally:
            mgr.teardown_now()
            await server.close()

    async def test_hlp2p_missing_ffmpeg_and_muxer_immediate_exit(self) -> None:
        hlp_bus = _FakeMediaBus(transport_uid="VPTN-000123")
        hlp_mgr = LiveViewSessionManager(
            hlp_bus.make_source, transport_uid="VPTN-000123", ffmpeg_path="/fake/ffmpeg"
        )
        with self.assertRaises(Hlp2pUnsupportedError):
            hlp_mgr.prepare_stream_token()
        with self.assertRaises(Hlp2pUnsupportedError):
            hlp_mgr.acquire_viewer()
        self.assertEqual(hlp_bus.opened_count, 0)

        no_ff_bus = _FakeMediaBus()
        no_ff_mgr = LiveViewSessionManager(no_ff_bus.make_source, resolve_ffmpeg=False)
        with self.assertRaises(FfmpegMissingError):
            no_ff_mgr.prepare_stream_token()
        with self.assertRaises(FfmpegMissingError):
            no_ff_mgr.acquire_viewer()
        self.assertEqual(no_ff_bus.opened_count, 0)

        # HTTP returns 503 when ffmpeg vanishes before GET.
        bus_503 = _FakeMediaBus()
        mgr_503 = LiveViewSessionManager(
            bus_503.make_source, ffmpeg_path="/fake/ffmpeg", popen_factory=_FakeFfmpegProcess
        )
        srv_503 = LoopbackLiveViewServer(mgr_503)
        port_503 = await srv_503.start()
        try:
            url = srv_503.stream_source()
            parsed = urlsplit(url)
            assert parsed.password is not None
            mgr_503._ffmpeg_path = None
            status, _, _ = await _async_http_get(
                port_503, parsed.path, basic_auth=(BASIC_AUTH_USER, parsed.password)
            )
            self.assertEqual(status, 503)
            self.assertEqual(bus_503.opened_count, 0)
        finally:
            mgr_503.teardown_now()
            await srv_503.close()

        # Immediate ffmpeg exit unblocks viewer, clears streaming while keeping token, and allows clean recovery.
        exit_bus = _FakeMediaBus()
        fail_first = [True]

        def _spawn_fail_then_ok(cmd: list[str]) -> _FakeFfmpegProcess:
            if fail_first[0]:
                fail_first[0] = False
                return _FakeFfmpegProcess(cmd, exit_immediately_code=1)
            return _FakeFfmpegProcess(cmd)

        exit_mgr = LiveViewSessionManager(
            exit_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_spawn_fail_then_ok,
            clock=_FakeClock(),
        )
        gen1, tok1 = exit_mgr.prepare_stream_token()
        sub = exit_mgr.acquire_viewer("v1")
        exit_bus.push(_make_h264_idr(1, filler=64))
        chunks = await asyncio.to_thread(list, sub)
        self.assertEqual(chunks, [])
        sub.close()
        # Pump detects dead muxer within ~50ms, clears _streaming, and keeps tok1 valid.
        for _ in range(30):
            if not exit_mgr.is_streaming:
                break
            await asyncio.sleep(0.02)
        self.assertFalse(exit_mgr.is_streaming)
        self.assertTrue(exit_mgr.verify_token(tok1, generation=gen1))
        self.assertEqual(exit_mgr.prepare_stream_token()[1], tok1)

        # Fresh internal generation recovers cleanly with the same token and delivers TS packets.
        gen_before_retry = exit_mgr.stats().active_generation
        sub2 = exit_mgr.acquire_viewer("v2")
        try:
            self.assertGreater(exit_mgr.stats().active_generation, gen_before_retry)
            self.assertTrue(exit_mgr.verify_token(tok1))
            exit_bus.push(_make_h264_idr(2, filler=64))
            piece = await asyncio.to_thread(sub2.queue.get, 1.0)
            self.assertIsInstance(piece, bytes)
            assert isinstance(piece, bytes)
            self.assertEqual(piece[0], TS_SYNC_BYTE)
        finally:
            sub2.close()
            exit_mgr.teardown_now()

    async def test_server_caps_archived_stats_bound_and_snapshot_allow_start_false(self) -> None:
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
            max_viewers=1,
        )
        server = LoopbackLiveViewServer(mgr, max_connections=1)
        # Concurrent start() shares one listening socket.
        p1, p2 = await asyncio.gather(server.start(), server.start())
        self.assertEqual(p1, p2)
        try:
            # grab_snapshot_bundle(allow_start=False) refuses to start a stopped stream.
            with self.assertRaises(OkamError):
                mgr.grab_snapshot_bundle(timeout=0.1, allow_start=False)
            self.assertFalse(mgr.is_streaming)
            self.assertEqual(bus.opened_count, 0)

            url = server.stream_source()
            parsed = urlsplit(url)
            assert parsed.password is not None

            # Hold the single allowed viewer slot -> HTTP request hits max_viewers (503).
            held = mgr.acquire_viewer("holder")
            try:
                status, _, _ = await _async_http_get(
                    p1, parsed.path, basic_auth=(BASIC_AUTH_USER, parsed.password)
                )
                self.assertEqual(status, 503)
            finally:
                held.close()
                mgr.teardown_now()

            # Bounded _archived_stats caps memory while keeping total_dropped counters accurate.
            for idx in range(MAX_ARCHIVED_CLIENT_STATS + 10):
                cq = ClientQueue(f"c{idx}", max_chunks=1, max_bytes=16)
                cq.push(b"0123456789")
                cq.push(b"abcdefghij")  # drops 1 chunk (10 bytes)
                with mgr._lock:
                    mgr._archive_client_stats_locked(cq.client_id, cq.snapshot_stats())
            stats = mgr.stats()
            self.assertLessEqual(len(stats.client_stats), MAX_ARCHIVED_CLIENT_STATS)
            self.assertEqual(stats.total_dropped_chunks, MAX_ARCHIVED_CLIENT_STATS + 10)
            self.assertEqual(
                stats.total_dropped_bytes, (MAX_ARCHIVED_CLIENT_STATS + 10) * 10
            )
        finally:
            mgr.teardown_now()
            await server.close()

    async def test_close_while_viewer_connected_and_restart_on_same_manager(self) -> None:
        clock = _FakeClock()
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=clock,
        )
        server = LoopbackLiveViewServer(mgr)
        # Calling stream_source() before start() must fail without minting a token.
        with self.assertRaises(RuntimeError):
            server.stream_source()
        self.assertIsNone(mgr._token)

        port1 = await server.start()
        url1 = server.stream_source()
        parsed1 = urlsplit(url1)
        tok1 = parsed1.password
        assert tok1 is not None

        # Open a live HTTP viewer and keep it connected while server.close() runs.
        reader, writer = await asyncio.open_connection("127.0.0.1", port1)
        try:
            b64 = base64.b64encode(f"{BASIC_AUTH_USER}:{tok1}".encode("latin-1")).decode("ascii")
            writer.write(
                f"GET {STREAM_PATH} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port1}\r\n"
                f"Authorization: Basic {b64}\r\n"
                "Connection: close\r\n\r\n".encode("ascii")
            )
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            self.assertTrue(head.startswith(b"HTTP/1.1 200 OK"))
            bus.push(_make_h264_idr(1, filler=64))
            first_bytes = await asyncio.wait_for(reader.read(TS_PACKET_SIZE), timeout=2.0)
            self.assertEqual(first_bytes[0], TS_SYNC_BYTE)
            self.assertEqual(mgr.stats().active_viewers, 1)

            # server.close() must NOT deadlock waiting on the active viewer handler.
            await asyncio.wait_for(server.close(), timeout=1.5)
            self.assertFalse(server.is_running)
            self.assertFalse(mgr.verify_token(tok1))
            self.assertEqual(mgr.stats().active_viewers, 0)
            # stream_source() after close() must raise without re-minting a token.
            with self.assertRaises(RuntimeError):
                server.stream_source()
            self.assertIsNone(mgr._token)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            mgr.teardown_now()

        # Starting a new server on the same manager binds a fresh port & mints a new token.
        server2 = LoopbackLiveViewServer(mgr)
        port2 = await server2.start()
        try:
            url2 = server2.stream_source()
            tok2 = urlsplit(url2).password
            assert tok2 is not None
            self.assertNotEqual(tok2, tok1)
            self.assertFalse(mgr.verify_token(tok1))
            self.assertTrue(mgr.verify_token(tok2))
            self.assertGreater(port2, 0)
        finally:
            mgr.teardown_now()
            await server2.close()

    async def test_stall_deadlines_audio_only_missing_keyframes_healthy_silent_and_disconnect(
        self,
    ) -> None:
        # 1. Audio-only flood cannot bypass preamble_wait_timeout.
        audio_bus = _FakeMediaBus()
        mgr_audio = LiveViewSessionManager(
            audio_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
            preamble_wait_timeout=0.12,
            video_inactivity_timeout=5.0,
        )
        sub_audio = mgr_audio.acquire_viewer("audio_flood")
        stop_audio = threading.Event()

        def _flood_audio() -> None:
            seq = 0
            while not stop_audio.is_set():
                audio_bus.push(_make_audio(seq))
                seq += 1
                time.sleep(0.005)

        t_audio = threading.Thread(target=_flood_audio, daemon=True)
        t_audio.start()
        try:
            deadline = time.monotonic() + 1.5
            while mgr_audio.stats().streaming and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertFalse(mgr_audio.stats().streaming)
            self.assertEqual(mgr_audio.stats().last_error, "preamble_timeout")
            self.assertGreater(mgr_audio.stats().audio_frames_skipped, 0)
            self.assertEqual(mgr_audio.stats().video_frames_fed, 0)
            self.assertIs(sub_audio.queue.get(timeout=0.2), _END)
        finally:
            stop_audio.set()
            await asyncio.to_thread(t_audio.join, 2.0)
            sub_audio.close()
            mgr_audio.teardown_now()

        # 2. Continuous non-keyframe video flood cannot bypass preamble_wait_timeout.
        p_bus = _FakeMediaBus()
        mgr_p = LiveViewSessionManager(
            p_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
            preamble_wait_timeout=0.12,
            video_inactivity_timeout=5.0,
        )
        sub_p = mgr_p.acquire_viewer("no_keyframe")
        stop_p = threading.Event()

        def _flood_p() -> None:
            seq = 0
            while not stop_p.is_set():
                if seq % 3 == 0:
                    p_bus.push(_make_h264_params_only())
                else:
                    p_bus.push(_make_h264_p(seq))
                seq += 1
                time.sleep(0.005)

        t_p = threading.Thread(target=_flood_p, daemon=True)
        t_p.start()
        try:
            deadline = time.monotonic() + 1.5
            while mgr_p.stats().streaming and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertFalse(mgr_p.stats().streaming)
            self.assertEqual(mgr_p.stats().last_error, "preamble_timeout")
            self.assertEqual(mgr_p.stats().video_frames_fed, 0)
            self.assertIs(sub_p.queue.get(timeout=0.2), _END)
        finally:
            stop_p.set()
            await asyncio.to_thread(t_p.join, 2.0)
            sub_p.close()
            mgr_p.teardown_now()

        # 3. Healthy start followed by silence (or audio-only) hits video_inactivity_timeout
        #    while preserving the server token for reconnect.
        silent_bus = _FakeMediaBus()
        spawned: list[_FakeFfmpegProcess] = []

        def _spawn(cmd: list[str]) -> _FakeFfmpegProcess:
            proc = _FakeFfmpegProcess(cmd)
            spawned.append(proc)
            return proc

        mgr_silent = LiveViewSessionManager(
            silent_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_spawn,
            clock=_FakeClock(),
            preamble_wait_timeout=2.0,
            video_inactivity_timeout=0.15,
        )
        _gen, stable_tok = mgr_silent.prepare_stream_token()
        sub_silent = mgr_silent.acquire_viewer("healthy_then_silent")
        try:
            silent_bus.push(_make_h264_idr(1, filler=64))
            await asyncio.sleep(0.06)
            self.assertTrue(mgr_silent.stats().streaming)
            self.assertEqual(len(spawned), 1)
            # Push audio only after healthy start; must not keep video watchdog alive.
            silent_bus.push(_make_audio(2))
            deadline = time.monotonic() + 1.5
            while mgr_silent.stats().streaming and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertFalse(mgr_silent.stats().streaming)
            self.assertEqual(
                mgr_silent.stats().last_error, "video_inactivity_timeout"
            )
            self.assertTrue(mgr_silent.verify_token(stable_tok))
            saw_end = False
            for _ in range(16):
                item = sub_silent.queue.get(timeout=0.2)
                if item is _END:
                    saw_end = True
                    break
                if item is None:
                    break
            self.assertTrue(saw_end)
        finally:
            sub_silent.close()
            mgr_silent.teardown_now()

        # 4. Explicit teardown does not get overwritten with a timeout error.
        stop_bus = _FakeMediaBus()
        mgr_stop = LiveViewSessionManager(
            stop_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=_FakeClock(),
            preamble_wait_timeout=0.5,
            video_inactivity_timeout=0.5,
        )
        sub_stop = mgr_stop.acquire_viewer("explicit_stop")
        await asyncio.sleep(0.03)
        mgr_stop.teardown_now()
        sub_stop.close()
        self.assertIsNone(mgr_stop.stats().last_error)

        # 5. Disconnected HTTP client waiting on an empty queue releases viewer and
        #    allows idle teardown without ever receiving a video frame.
        disc_clock = _FakeClock()
        disc_bus = _FakeMediaBus()
        mgr_disc = LiveViewSessionManager(
            disc_bus.make_source,
            ffmpeg_path="/fake/ffmpeg",
            popen_factory=_FakeFfmpegProcess,
            clock=disc_clock,
            idle_timeout=5.0,
            preamble_wait_timeout=10.0,
            video_inactivity_timeout=10.0,
        )
        srv_disc = LoopbackLiveViewServer(mgr_disc)
        port = await srv_disc.start()
        try:
            tok = urlsplit(srv_disc.stream_source()).password
            assert tok is not None
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            b64 = base64.b64encode(
                f"{BASIC_AUTH_USER}:{tok}".encode("latin-1")
            ).decode("ascii")
            writer.write(
                f"GET {STREAM_PATH} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"Authorization: Basic {b64}\r\n\r\n".encode("ascii")
            )
            await writer.drain()
            headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.0)
            self.assertIn(b"200 OK", headers)
            self.assertEqual(mgr_disc.stats().active_viewers, 1)

            # Close client socket while queue is empty.
            writer.close()
            await writer.wait_closed()

            deadline = time.monotonic() + 1.5
            while mgr_disc.stats().active_viewers > 0 and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            self.assertEqual(mgr_disc.stats().active_viewers, 0)
            disc_clock.advance(5.0)
            self.assertFalse(mgr_disc.stats().streaming)
            self.assertEqual(mgr_disc.stats().idle_teardowns, 1)
        finally:
            mgr_disc.teardown_now()
            await srv_disc.close()

    async def test_close_during_start_lock_contention(self) -> None:
        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(
            bus.make_source, ffmpeg_path="/fake/ffmpeg", popen_factory=_FakeFfmpegProcess
        )
        server = LoopbackLiveViewServer(mgr)
        started_bind = asyncio.Event()
        release_bind = asyncio.Event()
        real_start_server = asyncio.start_server

        async def _slow_start_server(*args, **kwargs):
            started_bind.set()
            await release_bind.wait()
            return await real_start_server(*args, **kwargs)

        with patch("okam.liveview_proxy.asyncio.start_server", side_effect=_slow_start_server):
            start_task = asyncio.create_task(server.start())
            await started_bind.wait()
            close_task = asyncio.create_task(server.close())
            await asyncio.sleep(0.01)
            release_bind.set()
            await asyncio.gather(start_task, close_task)

        self.assertFalse(server.is_running)
        self.assertIsNone(mgr._token)
        mgr.teardown_now()

    def test_grab_p2p_snapshot_jpeg_skips_p2p_when_ffmpeg_missing(self) -> None:
        creds = Credentials(host="192.0.2.55", owner_password="pw", user_id="1")
        with (
            patch("okam.livestream.shutil.which", return_value=None),
            patch("okam.livestream.grab_p2p_snapshot_bundle") as bundle_mock,
        ):
            self.assertIsNone(grab_p2p_snapshot_jpeg(creds))
            bundle_mock.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed in test env")
    async def test_real_ffmpeg_mux_smoke(self) -> None:
        ffmpeg_bin = shutil.which("ffmpeg")
        assert ffmpeg_bin is not None
        cmd = build_ffmpeg_mux_cmd(ffmpeg_bin, "h264")
        self.assertEqual(cmd[0], ffmpeg_bin)


class TestSnapshotCacheAndPlaceholders(unittest.IsolatedAsyncioTestCase):
    async def test_ttl_validation_and_expiry(self) -> None:
        with self.assertRaises(ValueError):
            SnapshotCache(ttl_seconds=31.0, max_ttl_seconds=30.0)
        with self.assertRaises(ValueError):
            SnapshotCache(ttl_seconds=-1.0)

        clock = _SimpleClock()
        cache = SnapshotCache(ttl_seconds=10.0, max_ttl_seconds=30.0, clock=clock)
        calls = 0

        async def grab() -> bytes:
            nonlocal calls
            calls += 1
            return _make_minimal_jpeg(1280, 720, tag=f"f{calls}".encode())

        r1 = await cache.get_or_fetch("cam1", grab)
        self.assertEqual(r1.source, "live")
        self.assertFalse(r1.stale)
        self.assertEqual((r1.width, r1.height), (1280, 720))
        self.assertEqual(parse_jpeg_dimensions(r1.data or b""), (1280, 720))
        self.assertEqual(calls, 1)

        clock.advance(9.9)
        r2 = await cache.get_or_fetch("cam1", grab)
        self.assertEqual(r2.source, "cache_fresh")
        self.assertEqual(r2.data, r1.data)
        self.assertEqual(calls, 1)

        clock.advance(0.1)
        r3 = await cache.get_or_fetch("cam1", grab)
        self.assertEqual(r3.source, "live")
        self.assertNotEqual(r3.data, r1.data)
        self.assertEqual(calls, 2)

    async def test_single_flight_and_cancelled_waiter(self) -> None:
        clock = _SimpleClock()
        cache = SnapshotCache(ttl_seconds=10.0, clock=clock)
        started = asyncio.Event()
        release = asyncio.Event()
        calls = 0
        payload = _make_minimal_jpeg(640, 360, tag=b"single")

        async def slow_grab() -> bytes:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return payload

        t1 = asyncio.create_task(cache.get_or_fetch("cam1", slow_grab))
        await started.wait()
        t2 = asyncio.create_task(cache.get_or_fetch("cam1", slow_grab))
        t3 = asyncio.create_task(cache.get_or_fetch("cam1", slow_grab))
        await asyncio.sleep(0)
        t1.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t1
        release.set()

        r2, r3 = await asyncio.gather(t2, t3)
        self.assertEqual(calls, 1)
        self.assertEqual(r2.data, payload)
        self.assertEqual(r3.data, payload)
        self.assertTrue(r2.coalesced)
        self.assertTrue(r3.coalesced)
        self.assertEqual(cache.stats.coalesced_waiters, 2)

    async def test_stale_grace_failures_and_lru_caps(self) -> None:
        clock = _SimpleClock()
        cache = SnapshotCache(ttl_seconds=10.0, grace_seconds=300.0, clock=clock)
        good = _make_minimal_jpeg(1280, 720, tag=b"good")

        async def ok_grab() -> bytes:
            return good

        async def fail_grab() -> bytes:
            raise TimeoutError("offline")

        async def bad_grab() -> bytes:
            return b"not-jpeg"

        # Failures never enter cache.
        for fn in (lambda: asyncio.sleep(0, result=None), lambda: asyncio.sleep(0, result=b""), bad_grab, fail_grab):
            res = await cache.get_or_fetch("cam1", fn)
            self.assertIsNone(res.data)
            self.assertEqual(cache.stats.total_bytes, 0)

        await cache.get_or_fetch("cam1", ok_grab)
        orig_ts = cache.get_entry("cam1").fetched_at  # type: ignore[union-attr]
        clock.advance(20.0)
        stale = await cache.get_or_fetch("cam1", fail_grab)
        self.assertEqual(stale.source, "cache_stale")
        self.assertTrue(stale.stale)
        self.assertEqual(stale.data, good)
        self.assertEqual(cache.get_entry("cam1").fetched_at, orig_ts)  # type: ignore[union-attr]

        clock.advance(280.0)
        self.assertEqual((await cache.get_or_fetch("cam1", fail_grab)).source, "cache_stale")
        clock.advance(0.1)
        expired = await cache.get_or_fetch("cam1", fail_grab)
        self.assertEqual(expired.source, "none")
        self.assertIsNone(expired.data)

        # LRU eviction & oversized rejection.
        f1 = _make_minimal_jpeg(640, 360, tag=b"1" * 70)
        f2 = _make_minimal_jpeg(640, 360, tag=b"2" * 70)
        f3 = _make_minimal_jpeg(640, 360, tag=b"3" * 70)
        cap = len(f1) * 2 + 10
        lru = SnapshotCache(ttl_seconds=10.0, max_total_bytes=cap, clock=clock)
        lru.put("c1", f1)
        lru.put("c2", f2)
        self.assertEqual(lru.get_cached("c1").source, "cache_fresh")
        lru.put("c3", f3)
        self.assertIsNotNone(lru.get_entry("c1"))
        self.assertIsNone(lru.get_entry("c2"))
        self.assertIsNotNone(lru.get_entry("c3"))
        self.assertIsNone(lru.put("c4", _make_minimal_jpeg(1920, 1080, tag=b"x" * (cap + 50))))
        self.assertEqual(lru.stats.oversized_rejected, 1)

    async def test_placeholder_png_and_state_switching(self) -> None:
        sleep_a = render_placeholder_png("sleeping", width=640, height=360)
        sleep_b = render_placeholder_png("sleeping", width=640, height=360)
        wake = render_placeholder_png("waking", width=640, height=360)
        self.assertIs(sleep_a, sleep_b)
        self.assertNotEqual(sleep_a, wake)
        for png in (sleep_a, wake):
            parsed = parse_png_header(png)
            ihdr = parsed["ihdr"]
            assert isinstance(ihdr, dict)
            self.assertEqual((ihdr["width"], ihdr["height"]), (640, 360))
            self.assertEqual(ihdr["color_type"], 2)
            self.assertEqual(parsed["raw_scanline_bytes"], 360 * (1 + 640 * 3))
        full = parse_png_header(render_placeholder_png("sleeping"))
        self.assertEqual((full["ihdr"]["width"], full["ihdr"]["height"]), (960, 540))  # type: ignore[index]

        clock = _SimpleClock()
        cache = SnapshotCache(ttl_seconds=10.0, grace_seconds=300.0, clock=clock)
        calls = 0
        jpg = _make_minimal_jpeg(1280, 720, tag=b"live")

        async def grab() -> bytes:
            nonlocal calls
            calls += 1
            return jpg

        for st in (
            CameraPowerState.SLEEPING,
            CameraPowerState.DEEP_SLEEP,
            CameraPowerState.MICRO_POWER,
            CameraPowerState.AOV_SLEEP,
        ):
            r = await cache.resolve_for_state("bw4", st, grab)
            self.assertEqual(r.source, "placeholder_sleeping")
            self.assertEqual(r.content_type, "image/png")
            self.assertTrue((r.data or b"").startswith(PNG_SIGNATURE))
        rw = await cache.resolve_for_state("bw4", CameraPowerState.WAKING, grab)
        self.assertEqual(rw.source, "placeholder_waking")
        self.assertEqual(calls, 0)

        ra = await cache.resolve_for_state("bw4", CameraPowerState.AWAKE, grab)
        self.assertEqual(ra.source, "live")
        self.assertEqual(calls, 1)

        clock.advance(20.0)
        rs = await cache.resolve_for_state("bw4", CameraPowerState.SLEEPING, grab)
        self.assertEqual(rs.source, "cache_stale")
        self.assertTrue(rs.stale)
        self.assertEqual(calls, 1)

        clock.advance(400.0)
        self.assertEqual(
            (await cache.resolve_for_state("bw4", CameraPowerState.SLEEPING, grab)).source,
            "placeholder_sleeping",
        )
        self.assertIsNone(
            (await cache.resolve_for_state("bw4", CameraPowerState.OFFLINE, grab)).data
        )
        self.assertEqual(calls, 1)

    async def test_global_snapshot_budget_across_two_instances(self) -> None:
        clock = _SimpleClock()
        # Default instances share the process-wide budget automatically.
        default_a = SnapshotCache(clock=clock)
        default_b = SnapshotCache(clock=clock)
        self.assertIs(default_a._budget, get_default_snapshot_budget())
        self.assertIs(default_b._budget, get_default_snapshot_budget())

        # Custom budget with max_concurrent_grabs=1 across two instances verifies
        # strict global serialization while preserving per-camera single-flight coalescing.
        budget = GlobalSnapshotBudget(max_concurrent_grabs=1)
        cache_a = SnapshotCache(ttl_seconds=10.0, clock=clock, global_budget=budget)
        cache_b = SnapshotCache(ttl_seconds=10.0, clock=clock, global_budget=budget)

        active = 0
        peak = 0
        a_started = asyncio.Event()
        release_a = asyncio.Event()
        b_started = asyncio.Event()
        release_b = asyncio.Event()
        jpg_a = _make_minimal_jpeg(640, 360, tag=b"camA")
        jpg_b = _make_minimal_jpeg(640, 360, tag=b"camB")
        calls_a = 0
        calls_b = 0

        async def grab_a() -> bytes:
            nonlocal active, peak, calls_a
            calls_a += 1
            active += 1
            peak = max(peak, active)
            a_started.set()
            try:
                await release_a.wait()
                return jpg_a
            finally:
                active -= 1

        async def grab_b() -> bytes:
            nonlocal active, peak, calls_b
            calls_b += 1
            active += 1
            peak = max(peak, active)
            b_started.set()
            try:
                await release_b.wait()
                return jpg_b
            finally:
                active -= 1

        # Two waiters on cam_a coalesce on one global slot; cam_b queues behind cam_a.
        t_a1 = asyncio.create_task(cache_a.get_or_fetch("cam_a", grab_a))
        await a_started.wait()
        t_a2 = asyncio.create_task(cache_a.get_or_fetch("cam_a", grab_a))
        t_b = asyncio.create_task(cache_b.get_or_fetch("cam_b", grab_b))
        await asyncio.sleep(0.02)

        self.assertFalse(b_started.is_set())
        mid_stats = cache_a.stats.as_dict()
        self.assertEqual(mid_stats["global_max_concurrent_grabs"], 1)
        self.assertEqual(mid_stats["global_active_grabs"], 1)
        self.assertEqual(mid_stats["global_queued_waiters"], 1)
        self.assertEqual(mid_stats["global_wait_events"], 1)

        release_a.set()
        await asyncio.wait_for(b_started.wait(), timeout=2.0)
        release_b.set()

        r_a1, r_a2, r_b = await asyncio.gather(t_a1, t_a2, t_b)
        self.assertEqual(peak, 1)
        self.assertEqual(calls_a, 1)
        self.assertEqual(calls_b, 1)
        self.assertEqual(r_a1.data, jpg_a)
        self.assertEqual(r_a2.data, jpg_a)
        self.assertTrue(r_a2.coalesced)
        self.assertEqual(r_b.data, jpg_b)

        end_stats = cache_b.stats.as_dict()
        self.assertEqual(end_stats["global_active_grabs"], 0)
        self.assertEqual(end_stats["global_queued_waiters"], 0)
        self.assertEqual(end_stats["global_peak_active_grabs"], 1)
        self.assertEqual(end_stats["global_grabs_started"], 2)
        self.assertEqual(end_stats["global_grabs_succeeded"], 2)
        self.assertEqual(end_stats["global_grabs_failed"], 0)
        self.assertEqual(end_stats["global_entry_count"], 2)
        self.assertEqual(end_stats["global_total_bytes"], len(jpg_a) + len(jpg_b))

        # Verify default shared budget also enforces bound <= default max across 2 instances.
        d_budget = get_default_snapshot_budget()
        before_waits = d_budget.wait_events
        d_active = 0
        d_peak = 0
        all_started_cap = asyncio.Event()
        release_all = asyncio.Event()
        count = d_budget.max_concurrent_grabs + 1

        async def _d_grab() -> bytes:
            nonlocal d_active, d_peak
            d_active += 1
            d_peak = max(d_peak, d_active)
            if d_active == d_budget.max_concurrent_grabs:
                all_started_cap.set()
            try:
                await release_all.wait()
                return _make_minimal_jpeg(320, 240, tag=b"def")
            finally:
                d_active -= 1

        tasks = [
            asyncio.create_task(
                (default_a if i % 2 == 0 else default_b).get_or_fetch(f"d{i}", _d_grab)
            )
            for i in range(count)
        ]
        await asyncio.wait_for(all_started_cap.wait(), timeout=2.0)
        await asyncio.sleep(0.02)
        self.assertLessEqual(d_peak, d_budget.max_concurrent_grabs)
        release_all.set()
        await asyncio.gather(*tasks)
        self.assertLessEqual(d_peak, d_budget.max_concurrent_grabs)
        self.assertGreater(d_budget.wait_events, before_waits)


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


class TestCameraLiveViewAndCacheWiring(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cam_mod = _load_camera_module()

    async def test_stream_source_gating_and_laziness(self) -> None:
        coord = MagicMock()
        coord.data.status = {"support_Plaintext_Pwd": "0", "support_low_power": "8"}
        coord.creds = Credentials(host="192.0.2.50", owner_password="pw", user_id="1")
        coord.last_update_success = True
        coord.power_state = None

        # Without ffmpeg -> STREAM omitted, stream_source() returns None.
        with patch.object(self.cam_mod.shutil, "which", return_value=None):
            cam_no_ff = self.cam_mod.OkamP2PSnapshotCamera(coord, "e1", "ptz_main", "Main")
        self.assertEqual(int(cam_no_ff._attr_supported_features), 0)
        self.assertIsNone(await cam_no_ff.stream_source())
        self.assertFalse(cam_no_ff.use_stream_for_stills)

        # With ffmpeg -> STREAM enabled, lazy loopback URL without opening P2P.
        with patch.object(self.cam_mod.shutil, "which", return_value="/usr/bin/ffmpeg"):
            cam = self.cam_mod.OkamP2PSnapshotCamera(coord, "e1", "ptz_main", "Main")
        self.assertEqual(
            int(cam._attr_supported_features),
            int(self.cam_mod.CameraEntityFeature.STREAM),
        )
        self.assertFalse(cam.use_stream_for_stills)
        with patch("okam.session.OkamSession") as sess_cls:
            url = await cam.stream_source()
            self.assertIsNotNone(url)
            assert url is not None
            parsed = urlsplit(url)
            self.assertEqual(parsed.hostname, "127.0.0.1")
            self.assertEqual(parsed.username, BASIC_AUTH_USER)
            self.assertEqual(parsed.path, STREAM_PATH)
            self.assertEqual(await cam.stream_source(), url)
            sess_cls.assert_not_called()
        token = parsed.password
        assert token is not None
        mgr_ref = coord.liveview_proxy
        srv_ref = cam._liveview_server
        assert srv_ref is not None
        self.assertNotIn(token, str(mgr_ref.stats().as_diagnostics_dict()))
        self.assertNotIn(str(parsed.port), str(mgr_ref.stats().as_diagnostics_dict()))

        fake_hass = MagicMock()
        fake_hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))
        cam.hass = fake_hass
        fake_stream = MagicMock()
        fake_stream.keepalive = True
        fake_stream.stop = AsyncMock()
        cam.stream = fake_stream
        await cam.async_will_remove_from_hass()
        self.assertIsNone(coord.liveview_proxy)
        self.assertFalse(srv_ref.is_running)
        self.assertFalse(mgr_ref.verify_token(token))
        self.assertIsNone(cam.stream)
        self.assertFalse(fake_stream.keepalive)
        fake_stream.stop.assert_awaited_once()

        # HLP2P stays unavailable and refuses stream_source even when ffmpeg exists.
        coord_hlp = MagicMock()
        coord_hlp.data.status = {"support_Plaintext_Pwd": "0"}
        coord_hlp.creds = Credentials(
            host="192.0.2.51", owner_password="pw", user_id="1", transport_uid="VPTN-1"
        )
        coord_hlp.last_update_success = True
        with patch.object(self.cam_mod.shutil, "which", return_value="/usr/bin/ffmpeg"):
            cam_hlp = self.cam_mod.OkamP2PSnapshotCamera(coord_hlp, "e2", "ptz_main", "Main")
        self.assertFalse(cam_hlp.available)
        self.assertEqual(int(cam_hlp._attr_supported_features), 0)
        self.assertIsNone(await cam_hlp.stream_source())

    async def test_snapshot_cache_and_sleeping_waking_placeholders_no_wake(self) -> None:
        clock = _SimpleClock()
        coord = MagicMock()
        coord.data.status = {"support_Plaintext_Pwd": "0", "support_low_power": "8"}
        coord.creds = Credentials(host="192.0.2.52", owner_password="pw", user_id="1")
        coord.last_update_success = False
        coord.power_state = None
        fake_hass = MagicMock()
        fake_hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))

        with patch.object(self.cam_mod.shutil, "which", return_value=None):
            cam = self.cam_mod.OkamP2PSnapshotCamera(
                coord, "e3", "ptz_main", "Main", clock=clock
            )
        cam.hass = fake_hass

        with patch.object(self.cam_mod, "grab_p2p_snapshot_jpeg") as grab_mock:
            sleep_img = await cam.async_camera_image()
            self.assertEqual(cam.content_type, "image/png")
            self.assertTrue((sleep_img or b"").startswith(PNG_SIGNATURE))
            coord.power_state = "waking"
            wake_img = await cam.async_camera_image()
            self.assertEqual(cam.content_type, "image/png")
            self.assertNotEqual(sleep_img, wake_img)
            grab_mock.assert_not_called()

        # Awake: grabs once, serves fresh cache within TTL, switches content_type back to JPEG.
        coord.power_state = None
        coord.last_update_success = True
        jpg = _make_minimal_jpeg(640, 360, tag=b"ok")
        with patch.object(self.cam_mod, "grab_p2p_snapshot_jpeg", return_value=jpg) as grab_mock:
            img1 = await cam.async_camera_image()
            clock.advance(5.0)
            img2 = await cam.async_camera_image()
            self.assertEqual(img1, jpg)
            self.assertEqual(img2, jpg)
            self.assertEqual(cam.content_type, "image/jpeg")
            grab_mock.assert_called_once()

    async def test_diagnostics_redacts_liveview_and_never_leaks_token_or_url(self) -> None:
        ha = types.ModuleType("homeassistant")
        ha_comp = types.ModuleType("homeassistant.components")
        ha_diag = types.ModuleType("homeassistant.components.diagnostics")

        def _redact(data, to_redact):
            return {
                k: ("**REDACTED**" if k in to_redact else v) for k, v in data.items()
            }

        ha_diag.async_redact_data = _redact
        ha_ce = types.ModuleType("homeassistant.config_entries")
        ha_ce.ConfigEntry = object
        ha_core = types.ModuleType("homeassistant.core")
        ha_core.HomeAssistant = object
        pkg_cc = types.ModuleType("custom_components")
        pkg_okam = types.ModuleType("custom_components.okam_local")
        pkg_okam.__path__ = [str(COMPONENT_DIR)]
        coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
        coord_mod.OkamCoordinator = object

        stubs = {
            "homeassistant": ha,
            "homeassistant.components": ha_comp,
            "homeassistant.components.diagnostics": ha_diag,
            "homeassistant.config_entries": ha_ce,
            "homeassistant.core": ha_core,
            "custom_components": pkg_cc,
            "custom_components.okam_local": pkg_okam,
            "custom_components.okam_local.coordinator": coord_mod,
        }
        spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local.diagnostics",
            COMPONENT_DIR / "diagnostics.py",
        )
        assert spec and spec.loader
        with patch.dict(sys.modules, stubs):
            diag_mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(diag_mod)

        self.assertIn("stream_source", diag_mod.TO_REDACT)
        self.assertIn("stream_url", diag_mod.TO_REDACT)
        self.assertIn("token", diag_mod.TO_REDACT)

        bus = _FakeMediaBus()
        mgr = LiveViewSessionManager(bus.make_source, ffmpeg_path="/fake/ffmpeg")
        srv = LoopbackLiveViewServer(mgr)
        port = await srv.start()
        try:
            url = srv.stream_source()
            self.assertEqual(urlsplit(url).path, STREAM_PATH)
            token = urlsplit(url).password
            assert token is not None
            cache = SnapshotCache()
            coord = types.SimpleNamespace(
                data=types.SimpleNamespace(
                    light_on=False,
                    whiteled=0,
                    ircut="0",
                    night_mode="0",
                    tracking_enable="0",
                    motion_armed="0",
                    siren_status="0",
                    wifi_ssid="test",
                    status={"stream_url": url, "stream_source": url},
                    camera_params={},
                ),
                update_interval=None,
                last_update_success=True,
                go2rtc_enabled=False,
                detection_manager=None,
                liveview_proxy=mgr,
                snapshot_cache=cache,
            )
            entry = types.SimpleNamespace(data={}, options={}, runtime_data=coord)
            payload = await diag_mod.async_get_config_entry_diagnostics(MagicMock(), entry)
            serialized = str(payload)
            self.assertNotIn(token, serialized)
            self.assertNotIn(url, serialized)
            self.assertNotIn(str(port), serialized)
            self.assertEqual(payload["status"]["stream_url"], "**REDACTED**")
            self.assertEqual(payload["status"]["stream_source"], "**REDACTED**")
            self.assertIn("active_generation", payload["liveview"])
            self.assertIn("hits", payload["snapshot_cache"])
        finally:
            mgr.teardown_now()
            await srv.close()


def test_global_snapshot_lru_and_oversize_delivery():
    budget = GlobalSnapshotBudget(max_total_bytes=8)
    first, second, third = (
        SnapshotCache(global_budget=budget, max_total_bytes=5, max_entry_bytes=4)
        for _ in range(3)
    )
    first.put("a", b"aaaa", require_jpeg=False)
    second.put("b", b"bbbb", require_jpeg=False)
    assert first.get_cached("a").data == b"aaaa"
    third.put("c", b"cccc", require_jpeg=False)
    assert second.get_entry("b") is None
    assert first.get_entry("a") is not None

    # Direct put() rejects both oversize bands consistently (not stored).
    assert first.put("mid_put", b"123456", require_jpeg=False) is None
    assert first.put("big_put", b"1234567890", require_jpeg=False) is None
    assert first.stats.oversized_rejected == 2

    # get_or_fetch() delivers BOTH oversize bands uncached with accurate metrics:
    # band 1: max_entry_bytes < size <= budget.max_total_bytes (6 bytes)
    # band 2: size > budget.max_total_bytes (10 bytes)
    async def grab_mid():
        return b"123456"

    async def grab_big():
        return b"1234567890"

    res_mid = asyncio.run(first.get_or_fetch("mid", grab_mid, require_jpeg=False))
    assert res_mid.data == b"123456"
    assert res_mid.source == "live"
    assert first.get_entry("mid") is None

    res_big = asyncio.run(first.get_or_fetch("big", grab_big, require_jpeg=False))
    assert res_big.data == b"1234567890"
    assert res_big.source == "live"
    assert first.get_entry("big") is None

    assert first.stats.oversized_rejected == 4
    assert first.stats.grabs_succeeded == 2
    assert first.stats.grabs_failed == 0
    stats = second.stats.as_dict()
    assert stats["global_grabs_succeeded"] == 2
    assert stats["global_grabs_failed"] == 0
    assert stats["global_total_bytes"] == stats["global_max_total_bytes"] == 8
    assert stats["global_evictions"] == stats["evictions"] == 1
    assert stats["global_entry_count"] == 2
