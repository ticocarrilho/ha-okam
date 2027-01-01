"""Offline tests for the shared P2P session of dual-lens no-RTSP cameras."""

from __future__ import annotations

import struct
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))
TESTS_DIR = ROOT / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from okam.lens_hub import (  # noqa: E402
    MAX_FRAMES_SEEN_KEYS,
    LensHub,
    LensSource,
    _TrackingPreambleCache,
    lens_of,
)
from okam.liveview_proxy import LiveViewSessionManager  # noqa: E402
from okam.session import (  # noqa: E402
    MEDIA_HEADER_SIZE,
    MEDIA_MAGIC,
    Credentials,
    MediaFrame,
    OkamError,
    OkamSession,
)
from okam.snapshot_cache import CameraPowerState  # noqa: E402
from test_p2p_livestream import _load_camera_module  # noqa: E402

_SC = b"\x00\x00\x00\x01"
_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _tag(lens: int) -> bytes:
    return bytes([0xA0 + lens]) * 20


def _frame(
    lens: int,
    *,
    key: bool,
    seq: int = 1,
    marker: int | None = None,
    payload_extra: bytes = b"",
    frame_type: int | None = None,
) -> MediaFrame:
    if key:
        payload = (
            b"".join(_SC + nal + _tag(lens) for nal in (b"\x67", b"\x68", b"\x65"))
            + payload_extra
        )
    else:
        payload = _SC + b"\x41" + _tag(lens) + payload_extra
    return MediaFrame(
        frame_type=(0 if key else 1) if frame_type is None else frame_type,
        ts_ms=0,
        ts_sec=1,
        seq=seq,
        length=len(payload),
        stream_marker=marker if marker is not None else (0x84 if lens else 0x81),
        payload=payload,
        sensor_idx=lens,
    )


def _sps_pps_frame(lens: int, *, seq: int = 1) -> MediaFrame:
    payload = b"".join(_SC + nal + _tag(lens) for nal in (b"\x67", b"\x68"))
    return MediaFrame(
        frame_type=1,
        ts_ms=0,
        ts_sec=1,
        seq=seq,
        length=len(payload),
        stream_marker=0x84 if lens else 0x81,
        payload=payload,
        sensor_idx=lens,
    )


def _raw_media_packet(
    *,
    frame_type: int,
    marker: int,
    sensor_idx: int,
    payload: bytes,
    ext_bytes: bytes = b"",
) -> bytes:
    header = bytearray(MEDIA_HEADER_SIZE)
    header[0:4] = MEDIA_MAGIC
    header[4] = frame_type
    struct.pack_into("<I", header, 16, len(payload))
    header[20] = marker
    if ext_bytes:
        header[23] = 0x64
        struct.pack_into("<H", header, 24, len(ext_bytes))
    header[26] = sensor_idx
    return bytes(header) + payload + ext_bytes


class _InterleavedCamera:
    """Counts sessions and alternates the frames of two lenses in each of them."""

    def __init__(self) -> None:
        self.opened = 0
        self.active = 0
        self.peak = 0
        self.fail = False
        self.fail_slowly_once = False
        self.lock = threading.Lock()

    def factory(self) -> _InterleavedSource:
        return _InterleavedSource(self)

    def wait_closed(self, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while self.active and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.active == 0


class _InterleavedSource:
    transport_uid = ""

    def __init__(self, camera: _InterleavedCamera) -> None:
        self.camera = camera
        self.count = 0
        self.started = False

    def open_and_start(self, stop_event: threading.Event | None = None) -> None:
        if stop_event is not None and stop_event.is_set():
            return
        if self.camera.fail_slowly_once:
            self.camera.fail_slowly_once = False
            time.sleep(0.2)
            raise OkamError("no discovery response from 192.0.2.50")
        if self.camera.fail:
            raise OkamError("synthetic open failure")
        with self.camera.lock:
            self.started = True
            self.camera.opened += 1
            self.camera.active += 1
            self.camera.peak = max(self.camera.peak, self.camera.active)

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame:
        time.sleep(0.003)
        self.count += 1
        return _frame(self.count % 2, key=(self.count // 2) % 10 == 0, seq=self.count)

    def stop_and_close(self) -> None:
        if self.started:
            time.sleep(0.03)
            with self.camera.lock:
                self.started = False
                self.camera.active -= 1


def _take(source, count: int) -> list[MediaFrame]:
    frames: list[MediaFrame] = []
    deadline = time.monotonic() + 5.0
    while len(frames) < count and time.monotonic() < deadline:
        frame = source.read_media_frame(timeout=0.5)
        if frame is not None:
            frames.append(frame)
    return frames


class _FakeFfmpeg:
    def __init__(self) -> None:
        self.stdin = self
        self.stdout = None
        self.stderr = None
        self.written = b""
        self.returncode: int | None = None

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = 0

    kill = terminate

    def wait(self, timeout: float | None = None) -> int:
        return 0


class TestLensOfFrame(unittest.TestCase):
    def test_sensor_index_is_parsed_from_the_media_header(self) -> None:
        payload = _SC + b"\x65abc"
        session = OkamSession(Credentials(host="192.0.2.50", owner_password="p", user_id="1"))
        session._append_media_bytes(
            _raw_media_packet(frame_type=0, marker=0x84, sensor_idx=1, payload=payload)
        )
        frame = session.pop_media_frame()
        self.assertEqual((frame.stream_marker, frame.sensor_idx), (0x84, 1))
        self.assertEqual(lens_of(frame), 1)

    def test_marker_and_index_mapping(self) -> None:
        def lens(marker: int, index: int) -> int | None:
            return lens_of(MediaFrame(0, 0, 0, 0, 0, marker, b"", sensor_idx=index))

        self.assertEqual(lens(0x81, 0), 0)
        self.assertEqual(lens(0x81, 3), 3)
        self.assertEqual(lens(0x84, 1), 1)
        self.assertEqual(lens(0x84, 0), 1)
        self.assertEqual(lens(0x85, 0), 2)
        self.assertEqual(lens(0x86, 0), 3)
        # Dual-sensor main reuses the index byte for another value.
        self.assertEqual(lens(0x82, 3), 0)
        self.assertIsNone(lens(0x81, 4))
        self.assertIsNone(lens(0x81, 200))
        self.assertIsNone(lens(0x81, -1))
        self.assertIsNone(lens(0x83, 0))
        self.assertIsNone(lens(0x87, 0))
        self.assertIsNone(lens(0x00, 0))

    def test_unknown_frames_dropped_without_touching_lens_zero(self) -> None:
        hub = LensHub(_InterleavedCamera().factory)
        from okam.lens_hub import _Run

        run = _Run(hub)
        consumer0 = hub.source(0)
        run.queues[consumer0] = hub._new_queue()

        unknown_frames = [
            _frame(0, key=True, marker=0x83),
            _frame(0, key=True, marker=0x87),
            _frame(0, key=True, marker=0x00),
            MediaFrame(0, 0, 1, 1, 10, 0x81, _SC + b"\x67\x01" + _SC + b"\x68\x01" + _SC + b"\x65\x01", sensor_idx=4),
            MediaFrame(0, 0, 1, 2, 10, 0x81, _SC + b"\x67\x01" + _SC + b"\x68\x01" + _SC + b"\x65\x01", sensor_idx=200),
            MediaFrame(0, 0, 1, 3, 10, 0x81, _SC + b"\x67\x01" + _SC + b"\x68\x01" + _SC + b"\x65\x01", sensor_idx=-1),
        ]
        for bad in unknown_frames:
            run._dispatch(bad)

        self.assertEqual(len(run.queues[consumer0].frames), 0)
        self.assertEqual(run.preambles, {})
        self.assertEqual(hub.bundles, {})
        self.assertEqual(hub.unknown_frames_dropped, len(unknown_frames))
        self.assertEqual(hub.frames_seen, {})

    def test_frames_seen_is_bounded_and_thread_safe(self) -> None:
        hub = LensHub(_InterleavedCamera().factory)
        errors: list[Exception] = []
        stop = threading.Event()

        def _writer() -> None:
            idx = 0
            while not stop.is_set():
                hub.record_frame(f"k={idx}")
                idx += 1

        def _reader() -> None:
            try:
                for _ in range(200):
                    snap = hub.as_diagnostics_dict()
                    self.assertLessEqual(
                        len(snap["frames_by_lens"]), MAX_FRAMES_SEEN_KEYS
                    )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        w = threading.Thread(target=_writer)
        r = threading.Thread(target=_reader)
        w.start()
        r.start()
        r.join(timeout=5.0)
        stop.set()
        w.join(timeout=5.0)
        self.assertEqual(errors, [])
        self.assertEqual(len(hub.frames_seen), MAX_FRAMES_SEEN_KEYS)
        self.assertGreater(hub.frames_seen_overflow, 0)

    def test_audio_and_ai_trailer_do_not_contaminate_lens_queues(self) -> None:
        session = OkamSession(Credentials(host="192.0.2.50", owner_password="p", user_id="1"))
        ai_trailer = b"\xde\xad\xbe\xef" * 4
        video0 = _frame(0, key=True, marker=0x81)
        video1 = _frame(1, key=True, marker=0x84)
        session._append_media_bytes(
            _raw_media_packet(frame_type=7, marker=0x81, sensor_idx=0, payload=b"\xd5" * 160)
            + _raw_media_packet(
                frame_type=0,
                marker=0x81,
                sensor_idx=0,
                payload=video0.payload,
                ext_bytes=ai_trailer,
            )
            + _raw_media_packet(frame_type=12, marker=0x84, sensor_idx=1, payload=b"\x55" * 160)
            + _raw_media_packet(
                frame_type=0,
                marker=0x84,
                sensor_idx=1,
                payload=video1.payload,
                ext_bytes=ai_trailer,
            )
        )
        from okam.lens_hub import _Run

        hub = LensHub(_InterleavedCamera().factory)
        run = _Run(hub)
        c0, c1 = hub.source(0), hub.source(1)
        run.queues[c0] = hub._new_queue()
        run.queues[c1] = hub._new_queue()

        while (frm := session.pop_media_frame()) is not None:
            if not frm.is_audio and frm.payload:
                run._dispatch(frm)

        self.assertEqual(len(run.queues[c0].frames), 1)
        self.assertEqual(len(run.queues[c1].frames), 1)
        self.assertEqual(run.queues[c0].frames[0].payload, video0.payload)
        self.assertEqual(run.queues[c1].frames[0].payload, video1.payload)
        self.assertNotIn(ai_trailer, run.queues[c0].frames[0].payload)
        self.assertNotIn(ai_trailer, run.queues[c1].frames[0].payload)


class TestLensHub(unittest.TestCase):
    def setUp(self) -> None:
        self.camera = _InterleavedCamera()
        self.hub = LensHub(self.camera.factory)

    def test_lenses_are_split_and_share_one_session(self) -> None:
        ptz, fixed = self.hub.source(0), self.hub.source(1)
        ptz.open_and_start()
        fixed.open_and_start()
        for source, lens in ((ptz, 0), (fixed, 1)):
            frames = _take(source, 30)
            self.assertEqual(len(frames), 30)
            self.assertEqual({f.sensor_idx for f in frames}, {lens})
        ptz.stop_and_close()
        self.assertEqual(len(_take(fixed, 10)), 10)
        fixed.stop_and_close()
        self.assertTrue(self.camera.wait_closed())
        self.assertEqual((self.camera.opened, self.camera.peak), (1, 1))

    def test_reopening_never_overlaps_sessions(self) -> None:
        for turn in range(5):
            source = self.hub.source(turn % 2)
            source.open_and_start()
            _take(source, 2)
            source.stop_and_close()
        self.assertTrue(self.camera.wait_closed())
        self.assertEqual((self.camera.opened, self.camera.peak), (5, 1))

    def test_parallel_snapshots_return_their_own_lens(self) -> None:
        found: dict[int, bytes] = {}

        def _grab(lens: int) -> None:
            found[lens] = self.hub.grab(lens, 3.0)[0]

        threads = [threading.Thread(target=_grab, args=(lens,)) for lens in (0, 1)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(self.camera.wait_closed())
        for lens in (0, 1):
            self.assertIn(_tag(lens), found[lens])
            self.assertNotIn(_tag(1 - lens), found[lens])
        self.assertEqual(self.camera.peak, 1)

    def test_open_failure_is_reported_and_recoverable(self) -> None:
        self.camera.fail = True
        source = self.hub.source(0)
        with self.assertRaises(OkamError):
            source.open_and_start()
        source.stop_and_close()
        self.camera.fail = False
        source = self.hub.source(0)
        source.open_and_start()
        self.assertEqual(len(_take(source, 1)), 1)
        source.stop_and_close()
        self.assertTrue(self.camera.wait_closed())

    def test_live_view_survives_a_failing_snapshot_of_the_other_lens(self) -> None:
        self.camera.fail_slowly_once = True
        errors: list[str] = []

        def _snapshot() -> None:
            try:
                self.hub.grab(1, 3.0)
            except OkamError as err:
                errors.append(str(err))

        thread = threading.Thread(target=_snapshot)
        thread.start()
        time.sleep(0.05)
        live = self.hub.source(0)
        live.open_and_start()
        self.assertEqual(len(_take(live, 5)), 5)
        live.stop_and_close()
        thread.join()
        self.assertTrue(self.camera.wait_closed())
        self.assertEqual(len(errors), 1)
        # The caller matches this text to keep the log quiet for sleeping cameras.
        self.assertIn("no discovery response", errors[0])
        self.assertEqual(self.camera.peak, 1)

    def test_passive_grab_joining_failing_live_open_does_not_retry(self) -> None:
        self.camera.fail_slowly_once = True
        live_err: list[str] = []
        grab_err: list[str] = []

        def _live() -> None:
            src = self.hub.source(0)
            try:
                src.open_and_start()
            except OkamError as err:
                live_err.append(str(err))
            finally:
                src.stop_and_close()

        def _grab() -> None:
            try:
                self.hub.grab(1, 3.0)
            except OkamError as err:
                grab_err.append(str(err))

        t1 = threading.Thread(target=_live)
        t2 = threading.Thread(target=_grab)
        t1.start()
        time.sleep(0.05)
        t2.start()
        t1.join(timeout=3.0)
        t2.join(timeout=3.0)
        self.assertEqual(len(live_err), 1)
        self.assertEqual(len(grab_err), 1)
        self.assertEqual(self.camera.opened, 0)

    def test_teardown_during_active_grab_prevents_overlap_and_closes_hub(self) -> None:
        entered_read = threading.Event()
        release_close = threading.Event()
        lock = threading.Lock()
        state = {"active": 0, "peak": 0, "opened": 0}

        class _SlowSource:
            transport_uid = ""

            def __init__(self) -> None:
                self.started = False

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                if stop_event is not None and stop_event.is_set():
                    return
                with lock:
                    self.started = True
                    state["opened"] += 1
                    state["active"] += 1
                    state["peak"] = max(state["peak"], state["active"])

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                entered_read.set()
                time.sleep(0.02)
                return None

            def stop_and_close(self) -> None:
                if self.started:
                    release_close.wait(timeout=1.0)
                    with lock:
                        self.started = False
                        state["active"] -= 1

        hub1 = LensHub(_SlowSource)
        grab_err: list[Exception] = []

        def _grab() -> None:
            try:
                hub1.grab(0, 5.0)
            except OkamError as err:
                grab_err.append(err)

        t = threading.Thread(target=_grab)
        t.start()
        self.assertTrue(entered_read.wait(timeout=2.0))
        # Simulate managers already popped by entity removal.
        hub1.managers.clear()
        release_timer = threading.Timer(0.1, release_close.set)
        release_timer.start()
        hub1.teardown_now()
        t.join(timeout=2.0)
        release_timer.cancel()
        self.assertFalse(t.is_alive())
        self.assertEqual(len(grab_err), 1)
        self.assertTrue(hub1.is_closed)
        self.assertEqual(state["active"], 0)

        with self.assertRaises(OkamError):
            hub1.grab(0, 1.0)
        with self.assertRaises(OkamError):
            hub1.attach(hub1.source(0))

        # A replacement hub created on reload must never overlap the torn-down session.
        hub2 = LensHub(_SlowSource)
        src2 = hub2.source(0)
        src2.open_and_start()
        hub2.teardown_now()
        self.assertEqual(state["peak"], 1)

    def test_teardown_during_slow_open_passes_stop_event_and_no_retry(self) -> None:
        in_open = threading.Event()
        saw_stop = threading.Event()
        opened_count = 0

        class _OpeningSource:
            transport_uid = ""

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                nonlocal opened_count
                opened_count += 1
                in_open.set()
                assert stop_event is not None
                if stop_event.wait(timeout=2.0):
                    saw_stop.set()

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                return None

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_OpeningSource)
        errors: list[Exception] = []

        def _consumer() -> None:
            src = hub.source(0)
            try:
                src.open_and_start()
            except OkamError as err:
                errors.append(err)

        t = threading.Thread(target=_consumer)
        t.start()
        self.assertTrue(in_open.wait(timeout=2.0))
        hub.teardown_now()
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertTrue(saw_stop.is_set())
        self.assertEqual(opened_count, 1)
        self.assertEqual(len(errors), 1)
        self.assertNotIn("NoneType", str(errors[0]))

    def test_attach_during_stop_and_close_retries_or_fails_cleanly(self) -> None:
        start_dying = threading.Event()
        in_close = threading.Event()
        allow_close = threading.Event()
        attempts = 0

        class _DyingSource:
            transport_uid = ""

            def __init__(self) -> None:
                nonlocal attempts
                attempts += 1
                self.attempt = attempts
                self.sent = False

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                return

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                if self.attempt == 1:
                    if start_dying.is_set():
                        raise RuntimeError("boom")
                    time.sleep(0.01)
                    return None
                if not self.sent:
                    self.sent = True
                    return _frame(0, key=True, seq=1)
                time.sleep(0.01)
                return None

            def stop_and_close(self) -> None:
                if self.attempt == 1:
                    in_close.set()
                    allow_close.wait(timeout=2.0)

        hub = LensHub(_DyingSource)
        c1 = hub.source(0)
        c1.open_and_start()
        start_dying.set()
        self.assertTrue(in_close.wait(timeout=2.0))
        # Wait briefly until closing is recorded, while thread is still in stop_and_close.
        c2_result: list[str] = []

        def _joiner() -> None:
            c2 = hub.source(1)
            try:
                c2.open_and_start()
                c2_result.append("opened")
                c2.stop_and_close()
            except OkamError as err:
                c2_result.append(f"err:{err}")

        t = threading.Thread(target=_joiner)
        t.start()
        time.sleep(0.05)
        allow_close.set()
        t.join(timeout=3.0)
        c1.stop_and_close()
        self.assertFalse(t.is_alive())
        self.assertEqual(len(c2_result), 1)
        self.assertNotIn("NoneType", c2_result[0])
        self.assertEqual(c2_result[0], "opened")

    def test_wait_ready_fails_when_done_even_if_ready_and_no_nonetype(self) -> None:
        from okam.lens_hub import _Run

        run = _Run(self.hub)
        run.ready = True
        run.done = True
        with self.assertRaises(OkamError) as ctx:
            LensSource._wait_ready(run)
        self.assertNotIn("NoneType", str(ctx.exception))

        run2 = _Run(self.hub)
        run2.ready = False
        run2.done = True
        run2.error = RuntimeError("unexpected")
        with self.assertRaises(OkamError) as ctx2:
            LensSource._wait_ready(run2)
        self.assertIn("RuntimeError", str(ctx2.exception))

    def test_unexpected_exception_in_loop_is_recorded(self) -> None:
        class _BoomSource:
            transport_uid = ""

            def open_and_start(self) -> None:
                raise RuntimeError("kaboom")

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                return None

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_BoomSource)
        src = hub.source(0)
        with self.assertRaises(OkamError) as ctx:
            src.open_and_start()
        self.assertIn("RuntimeError", str(ctx.exception))

    def test_ready_run_exception_publishes_shutdown_before_log_and_finally(self) -> None:
        from okam.lens_hub import _Run

        fail_read = threading.Event()
        in_log = threading.Event()
        release_log = threading.Event()

        class _FailAfterReadySource:
            transport_uid = ""

            def open_and_start(self) -> None:
                return

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                fail_read.wait(timeout=2.0)
                raise RuntimeError("midstream boom")

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_FailAfterReadySource)
        run = _Run(hub)

        def _fake_debug(msg: str, *args: object, **kwargs: object) -> None:
            if msg.startswith("lens hub session ended:"):
                in_log.set()
                release_log.wait(timeout=2.0)

        with patch("okam.lens_hub._LOGGER.debug", side_effect=_fake_debug):
            run.thread.start()
            with run.cond:
                ready = run.cond.wait_for(lambda: run.ready, timeout=2.0)
            self.assertTrue(ready)
            fail_read.set()
            try:
                self.assertTrue(in_log.wait(timeout=2.0))
                # Lock must already be released before logging, and failure state
                # must already be published before the finally block executes.
                acquired = run.cond.acquire(blocking=False)
                self.assertTrue(acquired)
                try:
                    self.assertIsInstance(run.error, RuntimeError)
                    self.assertTrue(run.closing)
                    self.assertTrue(run.stop.is_set())
                    self.assertFalse(run.done)
                finally:
                    run.cond.release()
                with self.assertRaises(OkamError) as ctx:
                    LensSource._wait_ready(run)
                self.assertIn("RuntimeError", str(ctx.exception))
                self.assertNotIn("NoneType", str(ctx.exception))
            finally:
                release_log.set()
                run.thread.join(timeout=2.0)
        self.assertFalse(run.thread.is_alive())
        self.assertTrue(run.done)

    def test_grab_deadline_caps_wait_and_returns_fresh_bundle_if_present(self) -> None:
        class _SlowOpenWithBundle:
            transport_uid = ""

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                time.sleep(0.35)

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                return None

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_SlowOpenWithBundle)
        started = time.monotonic()
        with self.assertRaises(OkamError):
            hub.grab(0, 0.12)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.5)

        # If a fresh bundle arrived before open timed out, return it.
        class _SlowOpenPublishesBundle:
            transport_uid = ""

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                hub2.record_dispatch_updates(0, (time.monotonic(), b"FRESH", "h264"), 0, 0)
                time.sleep(0.25)

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                return None

            def stop_and_close(self) -> None:
                pass

        hub2 = LensHub(_SlowOpenPublishesBundle)
        bundle, codec = hub2.grab(0, 0.08)
        self.assertEqual((bundle, codec), (b"FRESH", "h264"))

    def test_bundle_freshness_p_frames_do_not_refresh_timestamp(self) -> None:
        from okam.lens_hub import _Run

        run = _Run(self.hub)
        with patch.object(
            _TrackingPreambleCache,
            "preamble_bytes",
            wraps=_TrackingPreambleCache.preamble_bytes,
            autospec=True,
        ) as spy:
            run._dispatch(_frame(0, key=True, seq=1))
            first_ts = self.hub.bundles[0][0]
            self.assertEqual(spy.call_count, 1)

            time.sleep(0.02)
            for seq in range(2, 6):
                run._dispatch(_frame(0, key=False, seq=seq))
            self.assertEqual(self.hub.bundles[0][0], first_ts)
            self.assertEqual(spy.call_count, 1)

            # Parameter set refresh alone does not bump IDR timestamp.
            time.sleep(0.02)
            run._dispatch(_sps_pps_frame(0, seq=6))
            self.assertEqual(self.hub.bundles[0][0], first_ts)
            self.assertEqual(spy.call_count, 2)

            # New IDR does refresh the timestamp.
            time.sleep(0.02)
            run._dispatch(_frame(0, key=True, seq=7))
            self.assertGreater(self.hub.bundles[0][0], first_ts)
            self.assertEqual(spy.call_count, 3)

    def test_grab_waits_for_new_idr_not_p_frames_while_other_lens_streams(self) -> None:
        lens1_emit_idr = threading.Event()
        seq = 0

        class _MixedSource:
            transport_uid = ""

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                pass

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                nonlocal seq
                time.sleep(0.005)
                seq += 1
                if seq % 2 == 0:
                    return _frame(0, key=(seq % 20 == 0), seq=seq)
                if lens1_emit_idr.is_set():
                    lens1_emit_idr.clear()
                    return _frame(1, key=True, seq=seq)
                return _frame(1, key=False, seq=seq)

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_MixedSource)
        # Seed lens 1 with an old expired bundle (>10s old).
        old_ts = time.monotonic() - 20.0
        hub.record_dispatch_updates(1, (old_ts, b"OLD_LENS1", "h264"), 0, 0)
        live0 = hub.source(0)
        live0.open_and_start()
        try:
            # Delay lens 1 IDR so several lens 1 P-frames pass first.
            timer = threading.Timer(0.12, lens1_emit_idr.set)
            timer.start()
            started = time.monotonic()
            data, codec = hub.grab(1, 2.0)
            elapsed = time.monotonic() - started
            timer.cancel()
            self.assertGreaterEqual(elapsed, 0.1)
            self.assertEqual(codec, "h264")
            self.assertIn(_tag(1), data)
            self.assertNotIn(_tag(0), data)
        finally:
            live0.stop_and_close()

    def test_mid_gop_second_lens_join_uses_seeded_preamble(self) -> None:
        sent_lens1_key = False
        seq = 0

        class _MidGopSource:
            transport_uid = ""

            def open_and_start(self, stop_event: threading.Event | None = None) -> None:
                pass

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                nonlocal sent_lens1_key, seq
                time.sleep(0.005)
                seq += 1
                if not sent_lens1_key:
                    sent_lens1_key = True
                    return _frame(1, key=True, seq=seq)
                # After the initial keyframe, lens 1 sends only P-frames.
                if seq % 2 == 0:
                    return _frame(0, key=True, seq=seq)
                return _frame(1, key=False, seq=seq)

            def stop_and_close(self) -> None:
                pass

        hub = LensHub(_MidGopSource)
        live0 = hub.source(0)
        live0.open_and_start()
        deadline = time.monotonic() + 2.0
        while 1 not in hub.bundles and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn(1, hub.bundles)

        proc1 = _FakeFfmpeg()
        mgr1 = LiveViewSessionManager(
            lambda: hub.source(1),
            ffmpeg_path="ffmpeg",
            popen_factory=lambda _cmd: proc1,
            preamble_wait_timeout=0.5,
        )
        hub.managers[1] = mgr1
        sub1 = mgr1.acquire_viewer()
        try:
            deadline = time.monotonic() + 2.0
            while len(proc1.written) == 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIn(_tag(1), proc1.written)
            self.assertNotEqual(mgr1.stats().last_error, "preamble_timeout")
        finally:
            sub1.close()
            mgr1.teardown_now()
            live0.stop_and_close()
            hub.teardown_now()

    def test_slow_consumer_bounded_without_stalling_other_lens(self) -> None:
        from okam.lens_hub import _Run

        hub = LensHub(self.camera.factory, queue_max_frames=10, queue_max_bytes=200)
        run = _Run(hub)
        slow0 = hub.source(0)
        fast1 = hub.source(1)
        run.queues[slow0] = hub._new_queue()
        run.queues[fast1] = hub._new_queue()

        # Push oversized/many frames to lens 0 without draining, and frames to lens 1.
        for seq in range(30):
            run._dispatch(_frame(0, key=False, seq=seq, payload_extra=b"x" * 20))
            run._dispatch(_frame(1, key=False, seq=seq))

        q0 = run.queues[slow0]
        q1 = run.queues[fast1]
        self.assertLessEqual(len(q0.frames), 10)
        self.assertLessEqual(q0.queued_bytes, 200)
        self.assertGreater(q0.dropped_frames, 0)
        self.assertGreater(hub.queue_dropped_frames, 0)
        self.assertGreater(hub.queue_dropped_bytes, 0)
        # Fast consumer on lens 1 kept receiving its own frames cleanly.
        self.assertEqual(len(q1.frames), 8)
        self.assertTrue(all(f.sensor_idx == 1 for f in q1.frames))

    def test_live_view_managers_receive_only_their_lens(self) -> None:
        procs = {0: _FakeFfmpeg(), 1: _FakeFfmpeg()}
        for lens, proc in procs.items():
            manager = LiveViewSessionManager(
                lambda lens=lens: self.hub.source(lens),
                ffmpeg_path="ffmpeg",
                popen_factory=lambda _cmd, proc=proc: proc,
            )
            self.hub.managers[lens] = manager
            manager.acquire_viewer()
        deadline = time.monotonic() + 5.0
        while min(len(p.written) for p in procs.values()) < 500 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.hub.is_streaming)
        self.assertEqual(set(self.hub.stats().as_diagnostics_dict()["lenses"]), {"0", "1"})
        self.hub.teardown_now()
        self.assertTrue(self.camera.wait_closed())
        self.assertFalse(self.hub.is_streaming)
        for lens, proc in procs.items():
            self.assertIn(_tag(lens), proc.written)
            self.assertNotIn(_tag(1 - lens), proc.written)
        self.assertEqual(self.camera.opened, 1)

    def test_liveview_manager_passes_stop_event_to_lens_source(self) -> None:
        src = self.hub.source(0)
        seen: dict[str, object] = {}

        def _fake_open(stop_event=None):
            seen["stop_event"] = stop_event
            raise OkamError("stop here")

        src.open_and_start = _fake_open  # type: ignore[method-assign]
        mgr = LiveViewSessionManager(
            lambda: src,
            ffmpeg_path="ffmpeg",
            popen_factory=lambda _cmd: _FakeFfmpeg(),
            preamble_wait_timeout=0.5,
        )
        sub = mgr.acquire_viewer()
        deadline = time.monotonic() + 2.0
        while "stop_event" not in seen and time.monotonic() < deadline:
            time.sleep(0.01)
        sub.close()
        mgr.teardown_now()
        self.assertIsInstance(seen.get("stop_event"), threading.Event)


class TestDualLensCameraSetup(unittest.IsolatedAsyncioTestCase):
    STATUS = {"support_Plaintext_Pwd": "0", "support_low_power": "8"}

    @classmethod
    def setUpClass(cls) -> None:
        cls.cam_mod = _load_camera_module()

    async def _setup(self, status: dict[str, str], *, known=None, transport_uid: str = ""):
        coord = MagicMock()
        coord.data.status = status
        coord.creds = Credentials(
            host="192.0.2.51", owner_password="p", user_id="1", transport_uid=transport_uid
        )
        entry = types.SimpleNamespace(
            entry_id="e1",
            data={"host": "192.0.2.51", "vuid": "SYNT1"},
            options={},
            runtime_data=coord,
        )
        registry = MagicMock()
        registry.async_get_entity_id.return_value = known
        added: list = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[])),
            patch.object(self.cam_mod.shutil, "which", return_value="ffmpeg"),
            patch.object(self.cam_mod.er, "async_get", return_value=registry),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        return coord, added

    async def test_p2p_lens_count_edge_inputs(self) -> None:
        for raw, known, expected in (
            ("2", None, 2),
            ("3", None, 2),
            ("1", None, 1),
            ("0", None, 1),
            ("abc", None, 1),
            ("", None, 1),
            ("abc", "camera.fixed", 2),
        ):
            coord = types.SimpleNamespace(
                data=types.SimpleNamespace(status={"support_mutil_sensor_stream": raw}),
                creds=Credentials(host="192.0.2.51", owner_password="p", user_id="1"),
            )
            registry = MagicMock()
            registry.async_get_entity_id.return_value = known
            with patch.object(self.cam_mod.er, "async_get", return_value=registry):
                self.assertEqual(self.cam_mod.p2p_lens_count(MagicMock(), coord), expected)

    async def test_second_camera_only_when_a_second_lens_is_known(self) -> None:
        dual = {**self.STATUS, "support_mutil_sensor_stream": "2"}
        self.assertEqual(len((await self._setup(dual))[1]), 2)
        self.assertEqual(len((await self._setup(self.STATUS))[1]), 1)
        # Home Assistant started while the camera was asleep: no status yet.
        self.assertEqual(len((await self._setup({}, known="camera.fixed"))[1]), 2)
        # HLP2P has no channel-1 media support.
        self.assertEqual(len((await self._setup(dual, transport_uid="VPTN-000123"))[1]), 1)

    async def test_motorless_dual_lens_entity_naming(self) -> None:
        _, ptz_cams = await self._setup({**self.STATUS, "support_mutil_sensor_stream": "2"})
        self.assertEqual([c._attr_name for c in ptz_cams], ["PTZ lens main", "Fixed lens main"])
        _, fixed_cams = await self._setup(
            {**self.STATUS, "support_mutil_sensor_stream": "2", "haveMotor": "0"}
        )
        self.assertEqual([c._attr_name for c in fixed_cams], ["Lens 1 main", "Lens 2 main"])

    async def test_both_cameras_use_the_hub(self) -> None:
        coord, cams = await self._setup({**self.STATUS, "support_mutil_sensor_stream": "2"})
        hub = cams[0]._hub
        self.assertIs(cams[1]._hub, hub)
        self.assertIs(coord.liveview_proxy, hub)
        self.assertIs(cams[0].shared_snapshot_cache, cams[1].shared_snapshot_cache)

        async def _run(func, *args):
            return func(*args)

        for cam in cams:
            cam.hass = MagicMock()
            cam.hass.async_add_executor_job = _run
        with (
            patch.object(self.cam_mod.shutil, "which", return_value="ffmpeg"),
            patch.object(hub, "grab", side_effect=lambda lens, _t: (b"L%d" % lens, "h264")),
            patch.object(
                self.cam_mod, "decode_annexb_to_jpeg", side_effect=lambda data, codec: data
            ),
        ):
            stills = [await cam._grab_jpeg_unlocked() for cam in cams]
        self.assertEqual(stills, [b"L0", b"L1"])
        # Missing ffmpeg skips hub.grab so no P2P session opens only to discard bytes.
        with (
            patch.object(self.cam_mod.shutil, "which", return_value=None),
            patch.object(hub, "grab") as grab,
        ):
            self.assertIsNone(await cams[0]._grab_jpeg_unlocked())
        grab.assert_not_called()
        urls = [await cam.stream_source() for cam in cams]
        self.assertNotEqual(urls[0], urls[1])
        self.assertEqual(set(hub.managers), {0, 1})
        self.assertEqual(set(hub.servers), {0, 1})
        # While one lens wakes the camera, stills of both lenses stay out of the way.
        cams[0]._liveview_server._acquiring = 1
        with patch.object(hub, "grab") as grab:
            self.assertEqual([await cam._grab_jpeg_unlocked() for cam in cams], [None, None])
        grab.assert_not_called()
        cams[0]._liveview_server._acquiring = 0
        for cam in cams:
            await cam.async_will_remove_from_hass()
        self.assertEqual((hub.managers, hub.servers), ({}, {}))
        self.assertIsNone(coord.liveview_proxy)
        self.assertIsNone(coord.snapshot_cache)
        self.assertTrue(hub.is_closed)

    async def test_removing_one_entity_preserves_survivor_cache_and_proxy(self) -> None:
        coord, cams = await self._setup({**self.STATUS, "support_mutil_sensor_stream": "2"})
        hub = cams[0]._hub
        cache = cams[0].shared_snapshot_cache
        cache.put(cams[0]._cache_key, _JPEG)
        cache.put(cams[1]._cache_key, _JPEG)

        async def _run(func, *args):
            return func(*args)

        for cam in cams:
            cam.hass = MagicMock()
            cam.hass.async_add_executor_job = _run

        # Remove first entity before either starts live view (hub.managers empty).
        await cams[0].async_will_remove_from_hass()
        self.assertIsNone(cache.get_entry(cams[0]._cache_key))
        self.assertIsNotNone(cache.get_entry(cams[1]._cache_key))
        self.assertIs(coord.snapshot_cache, cache)
        self.assertIs(coord.liveview_proxy, hub)
        self.assertFalse(hub.is_closed)

        # Removing the surviving entity performs full cleanup.
        await cams[1].async_will_remove_from_hass()
        self.assertIsNone(cache.get_entry(cams[1]._cache_key))
        self.assertIsNone(coord.snapshot_cache)
        self.assertIsNone(coord.liveview_proxy)
        self.assertTrue(hub.is_closed)

    async def test_midview_sleep_guarded_while_other_lens_streams(self) -> None:
        coord, cams = await self._setup({**self.STATUS, "support_mutil_sensor_stream": "2"})
        coord.power_state = CameraPowerState.AWAKE
        coord._is_wake_enabled = MagicMock(return_value=True)
        coord.async_ensure_awake = AsyncMock()
        hub = cams[0]._hub
        hub.managers[0] = types.SimpleNamespace(is_streaming=True)
        hub.managers[1] = types.SimpleNamespace(is_streaming=False)

        await cams[1]._async_handle_midview_sleep("preamble_timeout", 1)
        self.assertEqual(coord.power_state, CameraPowerState.AWAKE)
        coord.async_ensure_awake.assert_not_awaited()

        # Once lens 0 stops streaming, sleep handling runs normally.
        hub.managers[0] = types.SimpleNamespace(is_streaming=False)
        await cams[1]._async_handle_midview_sleep("preamble_timeout", 1)
        self.assertEqual(coord.power_state, CameraPowerState.SLEEPING)


if __name__ == "__main__":
    unittest.main()
