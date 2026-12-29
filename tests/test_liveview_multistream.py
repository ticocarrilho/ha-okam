"""Offline tests for multi-stream robustness (low-power/no-RTSP live view)."""

from __future__ import annotations

import asyncio
import base64
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))
TESTS_DIR = ROOT / "tests"
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from okam.liveview_proxy import (  # noqa: E402
    LiveViewSessionManager,
    LoopbackLiveViewServer,
)
from okam.session import Credentials, MediaFrame  # noqa: E402
from okam.snapshot_cache import CameraPowerState  # noqa: E402
from test_wake_liveview import _FakeHass, _load_stack, _make_entry  # noqa: E402

_FAKE_H264_IDR = (
    b"\x00\x00\x00\x01\x67\x42\x00\x1f"
    b"\x00\x00\x00\x01\x68\xce\x3c\x80"
    b"\x00\x00\x00\x01\x65\x88\x84\x00"
)
_FAKE_TS_PACKET = bytes([0x47, 0x40, 0x00, 0x10]) + b"\x00" * 184


class _ControllablePipe:
    def __init__(self, chunk: bytes = b"", *, continuous: bool = False) -> None:
        self._chunk = chunk
        self._continuous = continuous
        self._sent = False
        self.closed = False

    def write(self, data: bytes) -> int:
        return len(data)

    def flush(self) -> None:
        pass

    def read(self, _n: int) -> bytes:
        if self.closed:
            return b""
        if self._continuous:
            time.sleep(0.02)
            return self._chunk
        if self._sent:
            # Stay open like a real ffmpeg stdout pipe until terminated/closed.
            while not self.closed:
                time.sleep(0.01)
            return b""
        self._sent = True
        return self._chunk

    def close(self) -> None:
        self.closed = True


class _ControllableMuxer:
    def __init__(self, _cmd: list[str], *, continuous: bool = False) -> None:
        self.stdin = _ControllablePipe()
        self.stdout = _ControllablePipe(_FAKE_TS_PACKET * 2, continuous=continuous)
        self.stderr = _ControllablePipe(b"")
        self._rc: int | None = None

    def poll(self) -> int | None:
        return self._rc

    def terminate(self) -> None:
        self._rc = 0
        self.stdout.close()

    def kill(self) -> None:
        self._rc = -9
        self.stdout.close()

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        if self._rc is None:
            self._rc = 0
        return self._rc


class _SleepyMediaSource:
    """Fake channel-1 media source that emits `frames_before_sleep` then stalls."""

    def __init__(self, *, frames_before_sleep: int = 1, interval: float = 0.02) -> None:
        self.frames_before_sleep = frames_before_sleep
        self.interval = interval
        self._emitted = 0
        self._seq = 0
        self.closed = False

    @property
    def transport_uid(self) -> str:
        return ""

    def open_and_start(self) -> None:
        pass

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        if self._emitted < self.frames_before_sleep:
            self._emitted += 1
            self._seq += 1
            if self._emitted > 1:
                time.sleep(min(timeout, self.interval))
            return MediaFrame(
                frame_type=0,
                ts_ms=self._seq * 40,
                ts_sec=self._seq,
                seq=self._seq,
                length=len(_FAKE_H264_IDR),
                stream_marker=1,
                payload=_FAKE_H264_IDR,
            )
        time.sleep(min(timeout, 0.02))
        return None

    def stop_and_close(self) -> None:
        self.closed = True


async def _open_stream(url: str) -> tuple[int, asyncio.StreamReader, asyncio.StreamWriter]:
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection(parsed.hostname, parsed.port)
    raw_creds = f"{parsed.username}:{parsed.password}".encode("latin-1")
    b64 = base64.b64encode(raw_creds).decode("ascii")
    req = (
        f"GET {parsed.path} HTTP/1.1\r\n"
        f"Host: {parsed.hostname}:{parsed.port}\r\n"
        f"Authorization: Basic {b64}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(req)
    await writer.drain()
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
    status = int(head.split(b"\r\n", 1)[0].decode("ascii").split(" ")[1])
    return status, reader, writer


async def _read_until_eof(reader: asyncio.StreamReader, timeout: float = 3.0) -> bytes:
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("stream did not reach clean EOF before timeout")
        data = await asyncio.wait_for(reader.read(4096), timeout=remaining)
        if not data:
            return b"".join(chunks)
        chunks.append(data)


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass


class _ManualClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestSessionChurn(unittest.IsolatedAsyncioTestCase):
    async def test_poll_deferred_while_low_power_streaming_and_recovers_after(self) -> None:
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.20",
                const_mod.CONF_VUID: "LPCHUNKVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            }
        )
        creds = Credentials(
            host="192.0.2.20", owner_password="pw", user_id="1", vuid="LPCHUNKVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.data.status = {"support_low_power": "1", "sys_cpu": "12"}
        coord.data.camera_params = {"ircut": "1"}
        coord.liveview_proxy = types.SimpleNamespace(is_streaming=True)

        fill_calls = 0

        def _fake_fill(data: Any) -> None:
            nonlocal fill_calls
            fill_calls += 1
            data.status = {"support_low_power": "1", "sys_cpu": "44"}
            data.camera_params = {"ircut": "0", "night_vision_mode": "1"}

        coord._fill_poll = _fake_fill  # type: ignore[method-assign]
        with (
            patch.dict(sys.modules, stubs),
            patch.object(coord_mod, "OkamSession") as mock_session,
        ):
            deferred = coord._poll()
            self.assertIs(deferred, coord.data)
            self.assertEqual(fill_calls, 0)
            mock_session.assert_not_called()
            self.assertTrue(coord._force_heavy)

            # Once live view stops, the very next poll runs a full heavy recovery.
            coord.liveview_proxy.is_streaming = False
            recovered = coord._poll()
            self.assertEqual(fill_calls, 1)
            self.assertTrue(coord._last_was_heavy)
            self.assertEqual(recovered.status["sys_cpu"], "44")
            self.assertEqual(recovered.camera_params["ircut"], "0")
            self.assertEqual(recovered.night_mode, "1")

    async def test_mains_rtsp_poll_unchanged_even_if_proxy_flag_set(self) -> None:
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.21",
                const_mod.CONF_VUID: "MAINSVUID",
                const_mod.CONF_IS_LOW_POWER: False,
                const_mod.CONF_IS_NO_RTSP: False,
            }
        )
        creds = Credentials(
            host="192.0.2.21", owner_password="pw", user_id="1", vuid="MAINSVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.data.status = {"haveMotor": "1"}
        coord.liveview_proxy = types.SimpleNamespace(is_streaming=True)
        fill_calls = 0

        def _fake_fill(data: Any) -> None:
            nonlocal fill_calls
            fill_calls += 1
            data.status = {"haveMotor": "1", "sys_cpu": "19"}

        coord._fill_poll = _fake_fill  # type: ignore[method-assign]
        with patch.dict(sys.modules, stubs):
            res = coord._poll()
        self.assertEqual(fill_calls, 1)
        self.assertEqual(res.status["sys_cpu"], "19")

    async def test_snapshot_never_opens_parallel_session_while_streaming(self) -> None:
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.22",
                const_mod.CONF_VUID: "LPCHUNKVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            }
        )
        creds = Credentials(
            host="192.0.2.22", owner_password="pw", user_id="1", vuid="LPCHUNKVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        cam._liveview_manager = types.SimpleNamespace(
            is_streaming=True,
            grab_snapshot_bundle=MagicMock(side_effect=cam_mod.OkamError("timed out")),
        )
        with (
            patch.dict(sys.modules, stubs),
            patch.object(cam_mod, "grab_p2p_snapshot_jpeg") as mock_grab,
        ):
            img = await cam._grab_jpeg_unlocked()
        self.assertIsNone(img)
        mock_grab.assert_not_called()


class TestMidViewSleepRecovery(unittest.IsolatedAsyncioTestCase):
    def _build_camera(
        self,
        *,
        entry_id: str = "p4-cam",
        wake_enabled: bool = True,
        low_power: bool = True,
        clock: _ManualClock | None = None,
        source_factory: Any = None,
        continuous_mux: bool = False,
        preamble_timeout: float = 0.25,
        inactivity_timeout: float = 0.15,
    ):
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            entry_id=entry_id,
            data={
                const_mod.CONF_HOST: "192.0.2.30",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: low_power,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: wake_enabled},
        )
        creds = Credentials(
            host="192.0.2.30", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = True
        # WAKING (not AWAKE): with cloud wake on, the pre-acquire hook probes
        # even AWAKE cameras, which would consume the fake wake's first call.
        # The stale-AWAKE probe path has its own dedicated test.
        coord.power_state = CameraPowerState.WAKING
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord,
            entry.entry_id,
            "ptz_main",
            "Main stream",
            clock=clock,
            ffmpeg_path="/usr/bin/ffmpeg",
        )
        cam.hass = hass
        factory = source_factory or (lambda: _SleepyMediaSource(frames_before_sleep=1))
        mgr = LiveViewSessionManager(
            factory,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=lambda cmd: _ControllableMuxer(cmd, continuous=continuous_mux),
            preamble_wait_timeout=preamble_timeout,
            video_inactivity_timeout=inactivity_timeout,
            idle_timeout=5.0,
        )
        srv = LoopbackLiveViewServer(
            mgr,
            before_acquire=cam._async_before_liveview_acquire,
            on_sleep_disconnect=cam._async_handle_midview_sleep,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = srv
        coord.liveview_proxy = mgr
        return const_mod, coord_mod, coord, cam, mgr, srv, stubs

    async def test_midview_sleep_rewakes_once_closes_eof_and_reopen_succeeds(self) -> None:
        clock = _ManualClock(100.0)
        attempts = 0
        sources_created = 0

        def _make_src():
            nonlocal sources_created
            sources_created += 1
            # First session sleeps after 1 frame; second session streams frames.
            return _SleepyMediaSource(frames_before_sleep=1 if sources_created == 1 else 20)

        _c, coord_mod, coord, cam, mgr, _srv, stubs = self._build_camera(
            clock=clock, source_factory=_make_src
        )

        async def _fake_wake(timeout: float = 20.0):
            nonlocal attempts
            del timeout
            if coord.power_state == CameraPowerState.WAKING:
                return coord_mod.WakeOutcome(
                    status=coord_mod.WakeStatus.ALREADY_AWAKE,
                    lan_reachable=True,
                    remaining_seconds=1.5,
                )
            attempts += 1
            coord.power_state = CameraPowerState.WAKING
            return coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.WOKEN,
                lan_reachable=True,
                remaining_seconds=1.5,
            )

        coord.async_ensure_awake = AsyncMock(side_effect=_fake_wake)
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            status1, r1, w1 = await _open_stream(url)
            try:
                self.assertEqual(status1, 200)
                body1 = await _read_until_eof(r1, timeout=3.0)
                self.assertTrue(body1.startswith(b"\x47"))
                self.assertEqual(mgr.stats().last_error, "video_inactivity_timeout")
                self.assertEqual(attempts, 1)
                self.assertEqual(coord.power_state, CameraPowerState.WAKING)
            finally:
                await _close_writer(w1)

            # Fresh GET after clean EOF opens generation 2 and receives MPEG-TS.
            status2, r2, w2 = await _open_stream(url)
            try:
                self.assertEqual(status2, 200)
                first = await asyncio.wait_for(r2.read(188), timeout=2.0)
                self.assertTrue(first.startswith(b"\x47"))
                self.assertEqual(mgr.stats().active_generation, 2)
                # Fast-path ALREADY_AWAKE check on WAKING does not send a second cloud wake.
                self.assertEqual(attempts, 1)
            finally:
                await _close_writer(w2)
        await cam.async_will_remove_from_hass()

    async def test_midview_sleep_three_viewers_coalesce_to_single_rewake(self) -> None:
        clock = _ManualClock(100.0)
        wake_calls = 0

        _c, coord_mod, coord, cam, _mgr, _srv, stubs = self._build_camera(clock=clock)

        wake_inflight = False

        async def _slow_wake(timeout: float = 20.0):
            nonlocal wake_calls, wake_inflight
            del timeout
            if wake_inflight or wake_calls:
                return coord_mod.WakeOutcome(
                    status=coord_mod.WakeStatus.ALREADY_AWAKE,
                    lan_reachable=True,
                    remaining_seconds=1.0,
                )
            wake_inflight = True
            wake_calls += 1
            await asyncio.sleep(0.08)
            coord.power_state = CameraPowerState.WAKING
            return coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.WOKEN,
                lan_reachable=True,
                remaining_seconds=1.0,
            )

        coord.async_ensure_awake = AsyncMock(side_effect=_slow_wake)
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            conns = await asyncio.gather(*(_open_stream(url) for _ in range(3)))
            try:
                for status, _r, _w in conns:
                    self.assertEqual(status, 200)
                bodies = await asyncio.gather(
                    *(_read_until_eof(r, timeout=3.0) for _s, r, _w in conns)
                )
                for body in bodies:
                    self.assertTrue(body.startswith(b"\x47"))
                self.assertEqual(wake_calls, 1)
            finally:
                await asyncio.gather(*(_close_writer(w) for _s, _r, w in conns))
        await cam.async_will_remove_from_hass()

    async def test_refusal_and_disabled_close_cleanly_without_retry_loop(self) -> None:
        # Case 1: wake opt-in disabled -> 0 wakes, clean EOF.
        _c, coord_mod, coord_off, cam_off, _m1, _s1, stubs1 = self._build_camera(
            entry_id="p4-off", wake_enabled=False
        )
        coord_off.async_ensure_awake = AsyncMock(
            return_value=coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.NOT_ENABLED,
                lan_reachable=None,
                message="Cloud wake is disabled.",
            )
        )
        with patch.dict(sys.modules, stubs1):
            url = await cam_off.stream_source()
            st, r, w = await _open_stream(url)
            try:
                # WAKING + opt-in off: hook consults ensure_awake, gets
                # NOT_ENABLED, refuses cleanly. No stream, no wake sent.
                self.assertEqual(st, 503)
                coord_off.async_ensure_awake.assert_awaited_once()
            finally:
                await _close_writer(w)
        await cam_off.async_will_remove_from_hass()

        # Case 2: unreachable cloud states -> 0 wakes, clean EOF.
        for bad_state in (
            CameraPowerState.POWERED_OFF,
            CameraPowerState.LOW_BATTERY_OFF,
            CameraPowerState.OFFLINE,
        ):
            _c, _cm, coord_u, cam_u, _mu, _su, stubs_u = self._build_camera(
                entry_id=f"p4-{bad_state.value}", wake_enabled=True
            )
            coord_u.async_ensure_awake = AsyncMock(
                return_value=coord_mod.WakeOutcome(
                    status=coord_mod.WakeStatus.ALREADY_AWAKE,
                    lan_reachable=True,
                    remaining_seconds=1.0,
                )
            )
            with patch.dict(sys.modules, stubs_u):
                url = await cam_u.stream_source()
                st, r, w = await _open_stream(url)
                try:
                    self.assertEqual(st, 200)
                    # Camera transitions to unreachable cloud state mid-stream.
                    coord_u.power_state = bad_state
                    await _read_until_eof(r, timeout=3.0)
                    # Only the pre-acquire probe ran; no mid-view wake.
                    self.assertEqual(coord_u.async_ensure_awake.await_count, 1)
                finally:
                    await _close_writer(w)
            await cam_u.async_will_remove_from_hass()

        # Case 3: wake returns REFUSED_STATE -> 1 wake, clean EOF, next GET returns 503.
        _c, coord_mod, coord_ref, cam_ref, _mr, _sr, stubs_r = self._build_camera(
            entry_id="p4-refused", wake_enabled=True
        )

        _refuse_calls = 0

        async def _refuse(timeout: float = 20.0):
            nonlocal _refuse_calls
            del timeout
            _refuse_calls += 1
            if _refuse_calls == 1:
                return coord_mod.WakeOutcome(
                    status=coord_mod.WakeStatus.ALREADY_AWAKE,
                    lan_reachable=True,
                    remaining_seconds=1.0,
                )
            coord_ref.power_state = CameraPowerState.POWERED_OFF
            return coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.REFUSED_STATE,
                lan_reachable=False,
                cloud_state="powered_off",
            )

        coord_ref.async_ensure_awake = AsyncMock(side_effect=_refuse)
        with patch.dict(sys.modules, stubs_r):
            url = await cam_ref.stream_source()
            st, r, w = await _open_stream(url)
            try:
                self.assertEqual(st, 200)
                await _read_until_eof(r, timeout=3.0)
            finally:
                await _close_writer(w)
            # 1 pre-acquire probe (ALREADY_AWAKE) + 1 mid-view refusal.
            self.assertEqual(coord_ref.async_ensure_awake.await_count, 2)
            self.assertEqual(coord_ref.power_state, CameraPowerState.POWERED_OFF)
            # Subsequent reconnect sees REFUSED_STATE / POWERED_OFF and returns 503.
            st2, _r2, w2 = await _open_stream(url)
            try:
                self.assertEqual(st2, 503)
            finally:
                await _close_writer(w2)
            self.assertEqual(coord_ref.async_ensure_awake.await_count, 3)
        await cam_ref.async_will_remove_from_hass()

    async def test_cooldown_blocks_second_rewake_across_sessions_until_elapsed(self) -> None:
        clock = _ManualClock(100.0)
        _c, coord_mod, coord, cam, mgr, _srv, stubs = self._build_camera(
            clock=clock, wake_enabled=True
        )
        coord.async_ensure_awake = AsyncMock(
            return_value=coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.TIMEOUT,
                lan_reachable=False,
            )
        )
        with patch.dict(sys.modules, stubs):
            # Session 1 sleeps at t=100 -> auto re-wake #1.
            await cam._async_handle_midview_sleep("video_inactivity_timeout", 1)
            self.assertEqual(coord.async_ensure_awake.await_count, 1)

            # New session (idle teardown happened) at t=130 (<60s cooldown) -> blocked!
            mgr._idle_teardowns = 1
            clock.advance(30.0)
            await cam._async_handle_midview_sleep("video_inactivity_timeout", 2)
            self.assertEqual(coord.async_ensure_awake.await_count, 1)

            # New session at t=165 (>=60s cooldown) -> auto re-wake #2 allowed!
            mgr._idle_teardowns = 2
            clock.advance(35.0)
            await cam._async_handle_midview_sleep("video_inactivity_timeout", 3)
            self.assertEqual(coord.async_ensure_awake.await_count, 2)
        await cam.async_will_remove_from_hass()

    async def test_one_per_session_cap_blocks_second_rewake_even_after_cooldown(self) -> None:
        clock = _ManualClock(100.0)
        _c, coord_mod, coord, cam, _mgr, _srv, stubs = self._build_camera(
            clock=clock, wake_enabled=True
        )
        coord.async_ensure_awake = AsyncMock(
            return_value=coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.TIMEOUT,
                lan_reachable=False,
            )
        )
        with patch.dict(sys.modules, stubs):
            # Gen 1 sleeps at t=100 -> auto re-wake #1.
            await cam._async_handle_midview_sleep("video_inactivity_timeout", 1)
            self.assertEqual(coord.async_ensure_awake.await_count, 1)

            # Advance clock well past cooldown (t=220) with NO idle teardown (same session).
            clock.advance(120.0)
            await cam._async_handle_midview_sleep("preamble_timeout", 2)
            self.assertEqual(coord.async_ensure_awake.await_count, 1)
        await cam.async_will_remove_from_hass()

    async def test_wake_storm_five_rapid_deaths_at_most_one_auto_wake(self) -> None:
        clock = _ManualClock(100.0)
        _c, coord_mod, coord, cam, mgr, _srv, stubs = self._build_camera(
            clock=clock, wake_enabled=True
        )
        _storm_streaming = False
        _storm_midview_calls = 0

        async def _storm_wake(timeout: float = 20.0):
            nonlocal _storm_midview_calls
            del timeout
            if not _storm_streaming:
                return coord_mod.WakeOutcome(
                    status=coord_mod.WakeStatus.ALREADY_AWAKE,
                    lan_reachable=True,
                    remaining_seconds=1.0,
                )
            _storm_midview_calls += 1
            return coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.FAILED,
                lan_reachable=False,
            )

        coord.async_ensure_awake = AsyncMock(side_effect=_storm_wake)
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            for idx in range(5):
                coord.power_state = CameraPowerState.WAKING
                _storm_streaming = False
                st, r, w = await _open_stream(url)
                _storm_streaming = True
                try:
                    self.assertEqual(st, 200)
                    await _read_until_eof(r, timeout=3.0)
                finally:
                    await _close_writer(w)
                clock.advance(5.0)
                self.assertEqual(mgr.stats().active_viewers, 0)
            # Pre-acquire probes (ALREADY_AWAKE) are not mid-view re-wakes.
            self.assertEqual(_storm_midview_calls, 1)
            self.assertEqual(coord.async_ensure_awake.await_count, 6)
        await cam.async_will_remove_from_hass()


class TestCrossCameraIsolation(unittest.IsolatedAsyncioTestCase):
    async def test_three_cameras_cam2_dies_and_refuses_wake_others_uninterrupted(self) -> None:
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        cams = []
        coords = []
        stop_healthy = threading.Event()

        class _HealthySource:
            def __init__(self) -> None:
                self._seq = 0

            @property
            def transport_uid(self) -> str:
                return ""

            def open_and_start(self) -> None:
                pass

            def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
                if stop_healthy.is_set():
                    time.sleep(min(timeout, 0.02))
                    return None
                self._seq += 1
                time.sleep(min(timeout, 0.02))
                return MediaFrame(
                    frame_type=0,
                    ts_ms=self._seq * 20,
                    ts_sec=self._seq,
                    seq=self._seq,
                    length=len(_FAKE_H264_IDR),
                    stream_marker=1,
                    payload=_FAKE_H264_IDR,
                )

            def stop_and_close(self) -> None:
                pass

        for idx in (1, 2, 3):
            entry = _make_entry(
                entry_id=f"iso-{idx}",
                data={
                    const_mod.CONF_HOST: f"192.0.2.{40 + idx}",
                    const_mod.CONF_VUID: f"ISOVUID{idx}",
                    const_mod.CONF_IS_LOW_POWER: True,
                    const_mod.CONF_IS_NO_RTSP: True,
                },
                options={const_mod.CONF_WAKE_ENABLED: True},
                title=f"Cam {idx}",
            )
            creds = Credentials(
                host=f"192.0.2.{40 + idx}",
                owner_password="pw",
                user_id="1",
                vuid=f"ISOVUID{idx}",
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.last_update_success = True
            coord.power_state = CameraPowerState.WAKING
            if idx == 2:
                _refuse_calls = 0

                async def _refuse(timeout: float = 20.0, _c=coord):
                    nonlocal _refuse_calls
                    del timeout
                    _refuse_calls += 1
                    if _refuse_calls == 1:
                        return coord_mod.WakeOutcome(
                            status=coord_mod.WakeStatus.ALREADY_AWAKE,
                            lan_reachable=True,
                            remaining_seconds=1.0,
                        )
                    _c.power_state = CameraPowerState.OFFLINE
                    return coord_mod.WakeOutcome(
                        status=coord_mod.WakeStatus.REFUSED_STATE,
                        lan_reachable=False,
                        cloud_state="offline",
                    )

                coord.async_ensure_awake = AsyncMock(side_effect=_refuse)
                src_factory = lambda: _SleepyMediaSource(frames_before_sleep=1)  # noqa: E731
                continuous = False
                inactivity = 0.15
            else:
                coord.async_ensure_awake = AsyncMock(
                    return_value=coord_mod.WakeOutcome(
                        status=coord_mod.WakeStatus.ALREADY_AWAKE,
                        lan_reachable=True,
                        remaining_seconds=1.0,
                    )
                )
                src_factory = _HealthySource
                continuous = True
                inactivity = 2.0

            cam = cam_mod.OkamP2PSnapshotCamera(
                coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
            )
            cam.hass = hass
            mgr = LiveViewSessionManager(
                src_factory,
                ffmpeg_path="/usr/bin/ffmpeg",
                resolve_ffmpeg=False,
                popen_factory=lambda cmd, _cont=continuous: _ControllableMuxer(
                    cmd, continuous=_cont
                ),
                preamble_wait_timeout=0.5,
                video_inactivity_timeout=inactivity,
                idle_timeout=5.0,
            )
            srv = LoopbackLiveViewServer(
                mgr,
                before_acquire=cam._async_before_liveview_acquire,
                on_sleep_disconnect=cam._async_handle_midview_sleep,
            )
            cam._liveview_manager = mgr
            cam._liveview_server = srv
            coord.liveview_proxy = mgr
            cams.append(cam)
            coords.append(coord)

        try:
            with patch.dict(sys.modules, stubs):
                urls = [await cam.stream_source() for cam in cams]
                conns = await asyncio.gather(*(_open_stream(u) for u in urls))
                try:
                    for status, _r, _w in conns:
                        self.assertEqual(status, 200)
                    # Cam #1 and #3 deliver initial frames.
                    pre1 = await asyncio.wait_for(conns[0][1].read(376), timeout=2.0)
                    pre3 = await asyncio.wait_for(conns[2][1].read(376), timeout=2.0)
                    self.assertTrue(pre1.startswith(b"\x47"))
                    self.assertTrue(pre3.startswith(b"\x47"))

                    # Cam #2 dies mid-stream, refuses wake, and closes cleanly with EOF.
                    body2 = await _read_until_eof(conns[1][1], timeout=3.0)
                    self.assertTrue(body2.startswith(b"\x47"))
                    self.assertEqual(coords[1].async_ensure_awake.await_count, 2)
                    self.assertEqual(coords[1].power_state, CameraPowerState.OFFLINE)

                    # Cam #1 and #3 keep streaming uninterrupted after Cam #2 dies.
                    post1 = await asyncio.wait_for(conns[0][1].read(376), timeout=2.0)
                    post3 = await asyncio.wait_for(conns[2][1].read(376), timeout=2.0)
                    self.assertTrue(post1.startswith(b"\x47"))
                    self.assertTrue(post3.startswith(b"\x47"))
                    self.assertTrue(cams[0]._liveview_manager.is_streaming)
                    self.assertTrue(cams[2]._liveview_manager.is_streaming)
                    # Healthy cams only got the pre-acquire LAN probe.
                    self.assertEqual(coords[0].async_ensure_awake.await_count, 1)
                    self.assertEqual(coords[2].async_ensure_awake.await_count, 1)
                finally:
                    stop_healthy.set()
                    await asyncio.gather(*(_close_writer(w) for _s, _r, w in conns))
        finally:
            stop_healthy.set()
            await asyncio.gather(*(cam.async_will_remove_from_hass() for cam in cams))


if __name__ == "__main__":
    unittest.main()
