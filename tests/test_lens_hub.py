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

from okam.lens_hub import LensHub, lens_of  # noqa: E402
from okam.liveview_proxy import LiveViewSessionManager  # noqa: E402
from okam.session import (  # noqa: E402
    MEDIA_HEADER_SIZE,
    MEDIA_MAGIC,
    Credentials,
    MediaFrame,
    OkamError,
    OkamSession,
)
from test_p2p_livestream import _load_camera_module  # noqa: E402

_SC = b"\x00\x00\x00\x01"


def _tag(lens: int) -> bytes:
    return bytes([0xA0 + lens]) * 20


def _frame(lens: int, *, key: bool, seq: int = 1, marker: int | None = None) -> MediaFrame:
    if key:
        payload = b"".join(_SC + nal + _tag(lens) for nal in (b"\x67", b"\x68", b"\x65"))
    else:
        payload = _SC + b"\x41" + _tag(lens)
    return MediaFrame(
        frame_type=0 if key else 1,
        ts_ms=0,
        ts_sec=1,
        seq=seq,
        length=len(payload),
        stream_marker=marker if marker is not None else (0x84 if lens else 0x81),
        payload=payload,
        sensor_idx=lens,
    )


class _InterleavedCamera:
    """Counts sessions and alternates the frames of two lenses in each of them."""

    def __init__(self) -> None:
        self.opened = 0
        self.active = 0
        self.peak = 0
        self.fail = False
        self.fail_slowly_once = False

    def factory(self) -> _InterleavedSource:
        return _InterleavedSource(self)

    def wait_closed(self) -> bool:
        deadline = time.monotonic() + 3.0
        while self.active and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.active == 0


class _InterleavedSource:
    transport_uid = ""

    def __init__(self, camera: _InterleavedCamera) -> None:
        self.camera = camera
        self.count = 0
        self.started = False

    def open_and_start(self) -> None:
        if self.camera.fail_slowly_once:
            self.camera.fail_slowly_once = False
            time.sleep(0.2)
            raise OkamError("no discovery response from 192.0.2.50")
        if self.camera.fail:
            raise OkamError("synthetic open failure")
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
        header = bytearray(MEDIA_HEADER_SIZE)
        header[0:4] = MEDIA_MAGIC
        struct.pack_into("<I", header, 16, len(payload))
        header[20] = 0x84
        header[26] = 1
        session = OkamSession(Credentials(host="192.0.2.50", owner_password="p", user_id="1"))
        session._append_media_bytes(bytes(header) + payload)
        frame = session.pop_media_frame()
        self.assertEqual((frame.stream_marker, frame.sensor_idx), (0x84, 1))
        self.assertEqual(lens_of(frame), 1)

    def test_marker_and_index_mapping(self) -> None:
        def lens(marker: int, index: int) -> int:
            return lens_of(MediaFrame(0, 0, 0, 0, 0, marker, b"", sensor_idx=index))

        self.assertEqual(lens(0x81, 0), 0)
        self.assertEqual(lens(0x84, 1), 1)
        self.assertEqual(lens(0x84, 0), 1)
        # Dual-sensor main reuses the index byte for another value.
        self.assertEqual(lens(0x82, 3), 0)
        self.assertEqual(lens(0x81, 200), 0)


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

    async def test_second_camera_only_when_a_second_lens_is_known(self) -> None:
        dual = {**self.STATUS, "support_mutil_sensor_stream": "2"}
        self.assertEqual(len((await self._setup(dual))[1]), 2)
        self.assertEqual(len((await self._setup(self.STATUS))[1]), 1)
        # Home Assistant started while the camera was asleep: no status yet.
        self.assertEqual(len((await self._setup({}, known="camera.fixed"))[1]), 2)
        # HLP2P has no channel-1 media support.
        self.assertEqual(len((await self._setup(dual, transport_uid="VPTN-000123"))[1]), 1)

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
            patch.object(hub, "grab", side_effect=lambda lens, _t: (b"L%d" % lens, "h264")),
            patch.object(
                self.cam_mod, "decode_annexb_to_jpeg", side_effect=lambda data, codec: data
            ),
        ):
            stills = [await cam._grab_jpeg_unlocked() for cam in cams]
        self.assertEqual(stills, [b"L0", b"L1"])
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


if __name__ == "__main__":
    unittest.main()
