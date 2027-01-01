"""Unit tests for go2rtc credential-safe logging, stream-name grabs, and ffmpeg cache."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import logging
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

from okam.session import Credentials  # noqa: E402


class _FakeClientError(Exception):
    """Stand-in for aiohttp.ClientError carrying URL credentials in repr/str."""


def _load_camera_module():
    """Load camera.py with lightweight Home Assistant and aiohttp stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_cam = types.ModuleType("homeassistant.components.camera")
    class _FakeCameraBase:
        stream = None

        async def async_create_stream(self):
            return None

        async def async_will_remove_from_hass(self) -> None:
            calls = getattr(self, "_base_remove_calls", None)
            if calls is not None:
                calls.append("camera")

    ha_cam.Camera = _FakeCameraBase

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

        async def async_will_remove_from_hass(self) -> None:
            calls = getattr(self, "_base_remove_calls", None)
            if calls is not None:
                calls.append("entity")
            await super().async_will_remove_from_hass()

    entity_mod.OkamEntity = _FakeOkamEntity

    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.ClientError = _FakeClientError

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


class _FakeRespCM:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def read(self) -> bytes:
        return self._body


class _RaisingCM:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def __aenter__(self):
        raise self._exc

    async def __aexit__(self, *_args):
        return False


class _RaisingReadCM(_FakeRespCM):
    def __init__(self, exc: BaseException) -> None:
        super().__init__(200, b"")
        self._read_exc = exc

    async def read(self) -> bytes:
        raise self._read_exc


async def _drain_reregister(cam) -> None:
    task = getattr(cam, "_reregister_task", None)
    if task is not None:
        await task


class _HangingCM:
    def __init__(self, release: asyncio.Event | None = None, status: int = 200) -> None:
        self._release = release
        self._status = status
        self.entered = asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        if self._release is not None:
            await self._release.wait()
        else:
            await asyncio.sleep(60)
        return types.SimpleNamespace(status=self._status, read=AsyncMock(return_value=b""))

    async def __aexit__(self, *_args):
        return False


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())

    @property
    def text(self) -> str:
        return "\n".join(self.messages)


class TestGo2rtcLoggingAndStreamNames(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cam_mod = _load_camera_module()

    def _capture_logs(self) -> tuple[_LogCapture, logging.Logger]:
        handler = _LogCapture()
        logger = self.cam_mod._LOGGER
        logger.addHandler(handler)
        logger.setLevel(logging.DEBUG)
        self.addCleanup(logger.removeHandler, handler)
        return handler, logger

    async def test_registration_failure_and_exception_redact_credentials(self) -> None:
        sentinel_go2rtc_pw = "SENTINEL_G2_PASS_9182"
        sentinel_rtsp_pw = "SENTINEL_RTSP_PASS_7364"
        sentinel_url = f"http://admin:{sentinel_go2rtc_pw}@127.0.0.1:1984"
        captured, _ = self._capture_logs()

        # Case 1: non-2xx HTTP status during registration
        put_calls: list[tuple[str, dict]] = []

        def _put_500(url, *, params=None, timeout=None):
            put_calls.append((url, dict(params or {})))
            return _FakeRespCM(503)

        session_503 = types.SimpleNamespace(put=_put_500, get=MagicMock())
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-reg-503",
            data={
                "host": "192.0.2.10",
                "vuid": "SYNT_VUID",
                "rtsp_password": sentinel_rtsp_pw,
            },
            options={"go2rtc_url": sentinel_url},
            runtime_data=coord,
        )
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session_503),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)

        self.assertFalse(coord.go2rtc_enabled)
        self.assertEqual(coord.go2rtc_names, {})
        self.assertEqual(len(put_calls), 1)
        self.assertIn("registration failed", captured.text)
        self.assertIn("okam_SYNT_VUID_ptz_main", captured.text)
        self.assertIn("503", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn(sentinel_url, captured.text)
        self.assertTrue(all(c[1]["src"].startswith("rtsp://") for c in put_calls))

        # Case 1b: multi-lens stops after first HTTP registration failure
        put_calls.clear()
        added_multi = []
        with (
            patch.object(
                self.cam_mod,
                "_probe_rtsp_ports",
                new=AsyncMock(return_value=[10554, 10555]),
            ),
            patch.object(
                self.cam_mod, "async_get_clientsession", return_value=session_503
            ),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added_multi.extend)
        self.assertFalse(coord.go2rtc_enabled)
        self.assertEqual(len(put_calls), 1)

        # Case 2: ClientError whose message/repr contains full credential URLs
        captured.messages.clear()
        err_msg = (
            f"failed PUT {sentinel_url}/api/streams"
            f"?src=rtsp://admin:{sentinel_rtsp_pw}@192.0.2.10:10554/tcp/av0_0"
        )
        session_err = types.SimpleNamespace(
            put=lambda *_a, **_kw: _RaisingCM(_FakeClientError(err_msg)),
            get=MagicMock(),
        )
        added_err = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session_err),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added_err.extend)

        self.assertFalse(coord.go2rtc_enabled)
        self.assertIn("registration error", captured.text)
        self.assertIn("okam_SYNT_VUID_ptz_main", captured.text)
        self.assertIn("_FakeClientError", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn(sentinel_url, captured.text)
        self.assertNotIn("rtsp://", captured.text)

    async def test_frame_grab_uses_registered_name_and_redacts_logs(self) -> None:
        sentinel_go2rtc_pw = "SENTINEL_G2_FRAME_1122"
        sentinel_rtsp_pw = "SENTINEL_RTSP_FRAME_3344"
        sentinel_url = f"http://user:{sentinel_go2rtc_pw}@127.0.0.1:1984"
        captured, _ = self._capture_logs()

        get_calls: list[tuple[str, dict]] = []
        put_calls: list[tuple[str, dict]] = []

        def _put_ok(url, *, params=None, timeout=None):
            put_calls.append((url, dict(params or {})))
            return _FakeRespCM(200)

        def _get_ok(url, *, params=None, timeout=None):
            get_calls.append((url, dict(params or {})))
            return _FakeRespCM(200, b"\xff\xd8JPEG")

        session = types.SimpleNamespace(put=_put_ok, get=_get_ok)
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-frame",
            data={
                "host": "192.0.2.11",
                "vuid": "SYNT_CAM1",
                "rtsp_password": sentinel_rtsp_pw,
            },
            options={"go2rtc_url": sentinel_url},
            runtime_data=coord,
        )
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)

        self.assertTrue(coord.go2rtc_enabled)
        self.assertEqual(coord.go2rtc_names["ptz_main"], "okam_SYNT_CAM1_ptz_main")
        cam = added[0]
        cam.hass = MagicMock()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session):
            img = await cam.async_camera_image()
        self.assertEqual(img, b"\xff\xd8JPEG")
        self.assertEqual(len(get_calls), 1)
        self.assertEqual(get_calls[0][1], {"src": "okam_SYNT_CAM1_ptz_main"})
        self.assertNotIn(sentinel_rtsp_pw, get_calls[0][1]["src"])

        # HTTP failure: logs safely, re-registers, falls back to stream still
        put_calls.clear()
        stream_image_calls: list[tuple] = []

        async def _stream_image(**kwargs):
            stream_image_calls.append((kwargs.get("width"), kwargs.get("height")))
            return b"\xff\xd8STREAM"

        class _FakeStream:
            async_get_image = staticmethod(_stream_image)

        cam.stream = _FakeStream()
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404),
            put=_put_ok,
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            img2 = await cam.async_camera_image()
            await _drain_reregister(cam)
        self.assertEqual(img2, b"\xff\xd8STREAM")
        self.assertIn("frame grab failed", captured.text)
        self.assertIn("okam_SYNT_CAM1_ptz_main", captured.text)
        self.assertIn("404", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        # Failed grab triggered a best-effort background re-registration.
        self.assertEqual(len(put_calls), 1)
        self.assertEqual(put_calls[0][1]["name"], "okam_SYNT_CAM1_ptz_main")
        self.assertTrue(put_calls[0][1]["src"].startswith("rtsp://"))
        self.assertEqual(stream_image_calls, [(None, None)])

        # Exception log includes operation, stream name, and exception class only;
        # with no stream available the fallback returns None (no raise).
        captured.messages.clear()
        cam.stream = None
        raw_err = RuntimeError(
            f"GET {sentinel_url}/api/frame.jpeg?src=rtsp://admin:{sentinel_rtsp_pw}@192.0.2.11:10554/tcp/av0_0"
        )
        session_boom = types.SimpleNamespace(
            get=lambda *_a, **_kw: _RaisingCM(raw_err),
            put=_put_ok,
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_boom):
            self.assertIsNone(await cam.async_camera_image())
            await _drain_reregister(cam)
        self.assertIn("frame grab error", captured.text)
        self.assertIn("okam_SYNT_CAM1_ptz_main", captured.text)
        self.assertIn("RuntimeError", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn(sentinel_url, captured.text)
        self.assertNotIn("rtsp://", captured.text)
        # Transport failure: go2rtc never answered, so no re-registration PUT.
        self.assertEqual(len(put_calls), 1)

    async def test_lazy_stream_creation_and_concurrent_fallback_locking(self) -> None:
        captured, _ = self._capture_logs()
        sentinel_rtsp_pw = "SENTINEL_RTSP_LAZY_5566"
        sentinel_url = "http://user:SENTINEL_G2_LAZY_7788@127.0.0.1:1984"
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-lazy",
            data={"host": "192.0.2.12", "vuid": "SYNT_LAZY", "rtsp_password": sentinel_rtsp_pw},
            options={"go2rtc_url": sentinel_url},
            runtime_data=coord,
        )
        get_calls: list[tuple[str, dict]] = []
        put_calls: list[tuple[str, dict]] = []

        def _get_404(url, *, params=None, timeout=None):
            get_calls.append((url, dict(params or {})))
            return _FakeRespCM(404)

        def _put_ok(url, *, params=None, timeout=None):
            put_calls.append((url, dict(params or {})))
            return _FakeRespCM(201)

        session = types.SimpleNamespace(get=_get_404, put=_put_ok)
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        cam = added[0]
        cam.hass = MagicMock()
        cam.stream = None
        # OkamCamera must rely on HA Camera.async_create_stream()'s lock rather
        # than carrying a redundant creation lock.
        self.assertFalse(hasattr(cam, "_fallback_stream_lock"))
        create_lock = asyncio.Lock()
        create_calls = 0
        image_calls: list[tuple] = []

        class _LazyStream:
            async def async_get_image(self, **kwargs):
                image_calls.append(
                    (kwargs.get("width"), kwargs.get("height"), kwargs.get("wait_for_next_keyframe"))
                )
                return bytearray(b"\xff\xd8LAZY")

        lazy_stream = _LazyStream()

        async def _create_stream():
            nonlocal create_calls
            async with create_lock:
                if cam.stream is None:
                    create_calls += 1
                    await asyncio.sleep(0.02)
                    cam.stream = lazy_stream
                return cam.stream

        cam.async_create_stream = _create_stream
        put_calls.clear()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session):
            results = await asyncio.gather(
                cam.async_camera_image(width=640, height=360),
                cam.async_camera_image(width=640, height=360),
            )
            await _drain_reregister(cam)
        self.assertEqual(results, [b"\xff\xd8LAZY", b"\xff\xd8LAZY"])
        self.assertTrue(all(isinstance(r, bytes) for r in results))
        self.assertEqual(create_calls, 1)
        # Cold creation waits for the next keyframe rather than returning None immediately.
        self.assertEqual(image_calls, [(640, 360, True), (640, 360, True)])
        # Concurrent failures coalesce into a single background re-registration PUT.
        self.assertEqual(len(put_calls), 1)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn("SENTINEL_G2_LAZY_7788", captured.text)

    async def test_reregister_and_fallback_errors_are_redacted(self) -> None:
        captured, _ = self._capture_logs()
        sentinel_rtsp_pw = "SENTINEL_RTSP_ERR_9900"
        sentinel_url = "http://user:SENTINEL_G2_ERR_1122@127.0.0.1:1984"
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-err",
            data={"host": "192.0.2.13", "vuid": "SYNT_ERR", "rtsp_password": sentinel_rtsp_pw},
            options={"go2rtc_url": sentinel_url},
            runtime_data=coord,
        )
        secret_msg = f"boom {sentinel_url} rtsp://admin:{sentinel_rtsp_pw}@192.0.2.13:10554/tcp/av0_0"
        failed_puts: list[tuple[str, dict]] = []

        def _get_500(url, *, params=None, timeout=None):
            return _FakeRespCM(500)

        def _put_boom(url, *, params=None, timeout=None):
            failed_puts.append((url, dict(params or {})))
            return _RaisingCM(RuntimeError(secret_msg))

        def _put_setup_ok(url, *, params=None, timeout=None):
            return _FakeRespCM(200)

        session_setup = types.SimpleNamespace(get=_get_500, put=_put_setup_ok)
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session_setup),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        cam = added[0]
        cam.hass = MagicMock()
        session = types.SimpleNamespace(get=_get_500, put=_put_boom)

        class _BoomStream:
            async def async_get_image(self, **_kwargs):
                raise RuntimeError(secret_msg)

        cam.stream = _BoomStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session):
            self.assertIsNone(await cam.async_camera_image())
            await _drain_reregister(cam)
        self.assertIn("frame grab failed", captured.text)
        self.assertIn("stream still fallback failed", captured.text)
        self.assertIn("RuntimeError", captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn("SENTINEL_G2_ERR_1122", captured.text)
        self.assertNotIn("rtsp://", captured.text)
        self.assertEqual(len(failed_puts), 1)

        # Re-registration HTTP 500 is debug-logged by status only (once cooldown expires).
        captured.messages.clear()
        cam._last_reregister_attempt = None

        def _put_500(url, *, params=None, timeout=None):
            return _FakeRespCM(500)

        class _OkStream:
            async def async_get_image(self, **_kwargs):
                return b"\xff\xd8OK"

        cam.stream = _OkStream()
        session2 = types.SimpleNamespace(get=_get_500, put=_put_500)
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session2):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8OK")
            await _drain_reregister(cam)
        self.assertIn("re-registration", captured.text)
        self.assertIn("500", captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)

    async def test_cancelled_error_propagates_and_non_jpeg_200_falls_back(self) -> None:
        captured, _ = self._capture_logs()
        sentinel_rtsp_pw = "SENTINEL_RTSP_CAN_3344"
        sentinel_url = "http://user:SENTINEL_G2_CAN_5566@127.0.0.1:1984"
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-can",
            data={"host": "192.0.2.14", "vuid": "SYNT_CAN", "rtsp_password": sentinel_rtsp_pw},
            options={"go2rtc_url": sentinel_url},
            runtime_data=coord,
        )
        put_calls: list[tuple[str, dict]] = []

        def _put_ok(url, *, params=None, timeout=None):
            put_calls.append((url, dict(params or {})))
            return _FakeRespCM(200)

        session = types.SimpleNamespace(get=lambda *_a, **_kw: _FakeRespCM(200), put=_put_ok)
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        cam = added[0]
        cam.hass = MagicMock()

        class _OkStream:
            async def async_get_image(self, **_kwargs):
                return b"<html>not jpeg</html>"

        cam.stream = _OkStream()
        put_calls.clear()
        session_html = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(200, b"<html>bad</html>"), put=_put_ok
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_html):
            self.assertIsNone(await cam.async_camera_image())
            await _drain_reregister(cam)
        self.assertIn("non-JPEG", captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn("<html>bad</html>", captured.text)
        self.assertEqual(len(put_calls), 1)

        # Cancellation from the go2rtc GET propagates (never swallowed).
        cam.stream = _OkStream()
        session_cancel = types.SimpleNamespace(
            get=lambda *_a, **_kw: _RaisingCM(asyncio.CancelledError()), put=_put_ok
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_cancel):
            with self.assertRaises(asyncio.CancelledError):
                await cam.async_camera_image()

        # Cancellation from resp.read() propagates.
        session_cancel_read = types.SimpleNamespace(
            get=lambda *_a, **_kw: _RaisingReadCM(asyncio.CancelledError()), put=_put_ok
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_cancel_read):
            with self.assertRaises(asyncio.CancelledError):
                await cam.async_camera_image()

        # Cancellation from fallback async_create_stream() and async_get_image() propagates.
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404), put=_put_ok
        )
        cam.stream = None

        async def _cancel_create():
            raise asyncio.CancelledError()

        cam.async_create_stream = _cancel_create
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            with self.assertRaises(asyncio.CancelledError):
                await cam.async_camera_image()

        class _CancelStream:
            async def async_get_image(self, **_kwargs):
                raise asyncio.CancelledError()

        cam.stream = _CancelStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            with self.assertRaises(asyncio.CancelledError):
                await cam.async_camera_image()

        # Read errors are contained, redacted, and trigger fallback.
        captured.messages.clear()
        cam.stream = _OkStream()
        secret_msg = f"read boom rtsp://admin:{sentinel_rtsp_pw}@192.0.2.14:10554/tcp/av0_0"
        session_read = types.SimpleNamespace(
            get=lambda *_a, **_kw: _RaisingReadCM(RuntimeError(secret_msg)), put=_put_ok
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_read):
            self.assertIsNone(await cam.async_camera_image())
            await _drain_reregister(cam)
        self.assertIn("frame grab error", captured.text)
        self.assertIn("RuntimeError", captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn("rtsp://", captured.text)

    async def test_reregister_is_non_blocking_throttled_and_skips_auth_errors(self) -> None:
        coord = MagicMock()
        coord.data.status = {"haveMotor": "1"}
        entry = types.SimpleNamespace(
            entry_id="e-throttle",
            data={"host": "192.0.2.15", "vuid": "SYNT_THR", "rtsp_password": "pw"},
            options={"go2rtc_url": "http://127.0.0.1:1984"},
            runtime_data=coord,
        )
        release_put = asyncio.Event()
        put_cms: list[_HangingCM] = []
        put_count = 0

        def _put_setup_ok(url, *, params=None, timeout=None):
            return _FakeRespCM(200)

        session_setup = types.SimpleNamespace(get=lambda *_a, **_kw: _FakeRespCM(200), put=_put_setup_ok)
        added = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[10554])),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session_setup),
        ):
            await self.cam_mod.async_setup_entry(MagicMock(), entry, added.extend)
        cam = added[0]
        cam.hass = MagicMock()

        class _OkStream:
            async def async_get_image(self, **_kwargs):
                return b"\xff\xd8FAST"

        cam.stream = _OkStream()

        def _put_hang(url, *, params=None, timeout=None):
            nonlocal put_count
            put_count += 1
            cm = _HangingCM(release=release_put, status=200)
            put_cms.append(cm)
            return cm

        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404), put=_put_hang
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            img = await asyncio.wait_for(cam.async_camera_image(), timeout=0.3)
            self.assertEqual(img, b"\xff\xd8FAST")
            await asyncio.sleep(0)
            # Second call while PUT is still running does not spawn another PUT.
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8FAST")
            await asyncio.sleep(0)
            self.assertEqual(put_count, 1)
            # Let the background PUT finish, then verify cooldown blocks another PUT.
            release_put.set()
            await _drain_reregister(cam)
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8FAST")
            await asyncio.sleep(0)
            self.assertEqual(put_count, 1)

        # Auth errors (401/403) fall back without scheduling re-registration.
        for status in (401, 403):
            auth_puts = 0

            def _put_auth(*_a, **_kw):
                nonlocal auth_puts
                auth_puts += 1
                return _FakeRespCM(200)

            cam._last_reregister_attempt = None
            session_auth = types.SimpleNamespace(
                get=lambda *_a, _s=status, **_kw: _FakeRespCM(_s), put=_put_auth
            )
            with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_auth):
                self.assertEqual(await cam.async_camera_image(), b"\xff\xd8FAST")
                await _drain_reregister(cam)
            self.assertEqual(auth_puts, 0)

        # A successful frame grab resets the cooldown so a later failure re-registers.
        session_ok = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(200, b"\xff\xd8LIVE"), put=_put_hang
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_ok):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8LIVE")
        release_put = asyncio.Event()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8FAST")
            await asyncio.sleep(0)
            self.assertEqual(put_count, 2)
            # Removing the entity cancels any in-flight re-registration task
            # and prevents later snapshot calls from running.
            task = cam._reregister_task
            self.assertIsNotNone(task)
            await cam.async_will_remove_from_hass()
            self.assertTrue(task.cancelled() or task.done())
            self.assertIsNone(await cam.async_camera_image())

    async def test_cold_inactive_and_active_stream_keyframe_semantics(self) -> None:
        cam = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-kf",
            "ptz_main",
            "Main",
            "192.0.2.16",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_kf_ptz_main",
        )
        cam.hass = MagicMock()
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )

        # Case 1: stopped/inactive stream (outputs() empty) waits for next keyframe.
        calls: list[bool] = []

        class _InactiveStream:
            available = True

            def outputs(self):
                return {}

            async def async_get_image(self, **kwargs):
                calls.append(kwargs.get("wait_for_next_keyframe"))
                return b"\xff\xd8FRESH" if kwargs.get("wait_for_next_keyframe") else None

        cam.stream = _InactiveStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8FRESH")
            await _drain_reregister(cam)
        self.assertEqual(calls, [True])

        # Case 2: stream marked unavailable waits for next keyframe.
        calls.clear()

        class _UnavailableStream:
            available = False

            def outputs(self):
                return {"hls": object()}

            async def async_get_image(self, **kwargs):
                calls.append(kwargs.get("wait_for_next_keyframe"))
                return b"\xff\xd8RECOVERED" if kwargs.get("wait_for_next_keyframe") else b"\xff\xd8STALE"

        cam.stream = _UnavailableStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8RECOVERED")
        self.assertEqual(calls, [True])

        # Case 3: active stream with frame returns fast without waiting for next keyframe.
        calls.clear()

        class _WarmStream:
            available = True

            def outputs(self):
                return {"hls": object()}

            async def async_get_image(self, **kwargs):
                calls.append(kwargs.get("wait_for_next_keyframe"))
                return b"\xff\xd8WARM"

        cam.stream = _WarmStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8WARM")
        self.assertEqual(calls, [False])

        # Case 4: active stream returning None retries once with wait_for_next_keyframe=True.
        calls.clear()

        class _StartingActiveStream:
            available = True

            def outputs(self):
                return {"hls": object()}

            async def async_get_image(self, **kwargs):
                calls.append(kwargs.get("wait_for_next_keyframe"))
                return b"\xff\xd8KEYFRAME" if kwargs.get("wait_for_next_keyframe") else None

        cam.stream = _StartingActiveStream()
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8KEYFRAME")
        self.assertEqual(calls, [False, True])

    async def test_fresh_keyframe_requirement_persists_across_concurrency_and_timeouts(
        self,
    ) -> None:
        cam = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-fkf",
            "ptz_main",
            "Main",
            "192.0.2.18",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_fkf_ptz_main",
        )
        cam.hass = MagicMock()
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )
        session_200 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(200, b"\xff\xd8GO2RTC"),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )

        class _FlippingStream:
            def __init__(self) -> None:
                self._outputs: dict[str, object] = {}
                self.available = True
                self.calls: list[bool] = []
                self.gate = asyncio.Event()
                self.entered = asyncio.Event()
                self.result: bytes | None = b"\xff\xd8FRESH"

            def outputs(self):
                return dict(self._outputs)

            async def async_get_image(self, **kwargs):
                wait = bool(kwargs.get("wait_for_next_keyframe"))
                self.calls.append(wait)
                # Mirror HA Stream.async_get_image adding HLS output before waiting.
                self._outputs.setdefault("hls", object())
                if not wait:
                    return b"\xff\xd8STALE"
                self.entered.set()
                await self.gate.wait()
                return self.result

        stream = _FlippingStream()
        cam.stream = stream
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            # 1. Concurrent caller after HLS output is added still waits.
            t1 = asyncio.create_task(cam.async_camera_image())
            await stream.entered.wait()
            self.assertTrue(stream.outputs())
            t2 = asyncio.create_task(cam.async_camera_image())
            await asyncio.sleep(0.01)
            self.assertFalse(t1.done())
            self.assertFalse(t2.done())
            self.assertEqual(stream.calls, [True, True])
            # Non-JPEG result from wait does not clear the requirement.
            stream.result = b"<html>bad</html>"
            stream.gate.set()
            self.assertEqual(await asyncio.gather(t1, t2), [None, None])
            await _drain_reregister(cam)

            # 2. A successful go2rtc grab must not clear pending fallback wait.
            with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_200):
                self.assertEqual(await cam.async_camera_image(), b"\xff\xd8GO2RTC")

            # 3. Timeout leaves outputs non-empty; next call still waits.
            stream.calls.clear()
            stream.gate = asyncio.Event()
            stream.result = b"\xff\xd8FRESH"
            with patch.object(self.cam_mod, "_GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS", 0.05):
                self.assertIsNone(await cam.async_camera_image())
            self.assertTrue(stream.outputs())
            stream.gate = asyncio.Event()
            t_next = asyncio.create_task(cam.async_camera_image())
            await asyncio.sleep(0.01)
            self.assertFalse(t_next.done())
            # Flipping unavailable mid-wait bumps generation so earlier wait won't clear it.
            stream.available = False
            t_recheck = asyncio.create_task(cam.async_camera_image())
            await asyncio.sleep(0.01)
            stream.available = True
            stream.gate.set()
            self.assertEqual(await t_next, b"\xff\xd8FRESH")
            self.assertEqual(await t_recheck, b"\xff\xd8FRESH")
            self.assertEqual(stream.calls, [True, True, True])

            # 4. Once latest wait succeeds with valid JPEG, next warm call does not wait.
            stream.calls.clear()
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8STALE")
            self.assertEqual(stream.calls, [False])

    async def test_removal_cancels_inflight_work_prevents_late_reregister_and_preserves_outer_cancel(
        self,
    ) -> None:
        # 1. Delayed GET completing with HTTP 404 after removal (even if uncancelled)
        # must neither schedule re-registration nor create/start a fallback stream.
        cam = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm1",
            "ptz_main",
            "Main",
            "192.0.2.19",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm1_ptz_main",
        )
        cam.hass = MagicMock()
        cam._base_remove_calls = []
        get_entered = asyncio.Event()
        get_release = asyncio.Event()
        put_calls = 0
        create_calls = 0

        class _ShieldedGetCM:
            async def __aenter__(self):
                get_entered.set()
                await asyncio.shield(get_release.wait())
                return types.SimpleNamespace(status=404, read=AsyncMock(return_value=b""))

            async def __aexit__(self, *_args):
                return False

        def _put_count(*_a, **_kw):
            nonlocal put_calls
            put_calls += 1
            return _FakeRespCM(200)

        async def _count_create():
            nonlocal create_calls
            create_calls += 1
            return None

        cam.async_create_stream = _count_create
        session = types.SimpleNamespace(
            get=lambda *_a, **_kw: _ShieldedGetCM(),
            put=_put_count,
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session):
            snap_task = asyncio.create_task(cam.async_camera_image())
            await get_entered.wait()
            rm_task = asyncio.create_task(cam.async_will_remove_from_hass())
            await asyncio.sleep(0.01)
            get_release.set()
            await rm_task
            self.assertIsNone(await asyncio.wait_for(snap_task, timeout=1.0))
            self.assertFalse(snap_task.cancelled())
            self.assertEqual(snap_task.cancelling(), 0)
        self.assertEqual(put_calls, 0)
        self.assertEqual(create_calls, 0)
        self.assertEqual(cam._base_remove_calls, ["entity", "camera"])
        self.assertIsNone(await cam.stream_source())

        # 2. Direct race: async_camera_image resumes from a delayed GET returning 404
        # after removal flag is already set (never registered in _snapshot_tasks race).
        cam_late = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm2",
            "ptz_main",
            "Main",
            "192.0.2.21",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm2_ptz_main",
        )
        cam_late.hass = MagicMock()
        cam_late._base_remove_calls = []
        late_puts = 0
        late_creates = 0

        class _RemovingGetCM:
            async def __aenter__(self):
                cam_late._removed = True
                return types.SimpleNamespace(status=404, read=AsyncMock(return_value=b""))

            async def __aexit__(self, *_args):
                return False

        def _late_put(*_a, **_kw):
            nonlocal late_puts
            late_puts += 1
            return _FakeRespCM(200)

        async def _late_create():
            nonlocal late_creates
            late_creates += 1
            return None

        cam_late.async_create_stream = _late_create
        with patch.object(
            self.cam_mod,
            "async_get_clientsession",
            return_value=types.SimpleNamespace(
                get=lambda *_a, **_kw: _RemovingGetCM(), put=_late_put
            ),
        ):
            self.assertIsNone(await cam_late.async_camera_image())
        self.assertEqual(late_puts, 0)
        self.assertEqual(late_creates, 0)

        # 3. Stream creation already awaiting inside HA when removal starts:
        # cancellable create is drained without creating a stream; a late-returned
        # stream is cleared and stopped without calling async_get_image().
        cam_cr = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm3",
            "ptz_main",
            "Main",
            "192.0.2.22",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm3_ptz_main",
        )
        cam_cr.hass = MagicMock()
        cam_cr._base_remove_calls = []
        cr_entered = asyncio.Event()
        cr_finished = False

        async def _hanging_create():
            nonlocal cr_finished
            cr_entered.set()
            await asyncio.sleep(10.0)
            cr_finished = True
            return None

        cam_cr.async_create_stream = _hanging_create
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            cr_task = asyncio.create_task(cam_cr.async_camera_image())
            await cr_entered.wait()
            await cam_cr.async_will_remove_from_hass()
            self.assertIsNone(await asyncio.wait_for(cr_task, timeout=1.0))
            self.assertFalse(cr_task.cancelled())
            self.assertEqual(cr_task.cancelling(), 0)
        self.assertFalse(cr_finished)
        self.assertEqual(cam_cr._base_remove_calls, ["entity", "camera"])

        cam_late_cr = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm4",
            "ptz_main",
            "Main",
            "192.0.2.23",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm4_ptz_main",
        )
        cam_late_cr.hass = MagicMock()
        cam_late_cr._base_remove_calls = []
        stopped = 0
        got_image = 0

        class _LateStream:
            async def async_get_image(self, **_kwargs):
                nonlocal got_image
                got_image += 1
                return b"\xff\xd8LATE"

            async def stop(self):
                nonlocal stopped
                await asyncio.sleep(0.06)
                stopped += 1

        async def _create_after_removed():
            await asyncio.sleep(0.025)
            cam_late_cr._removed = True
            stream = _LateStream()
            cam_late_cr.stream = stream
            return stream

        cam_late_cr.async_create_stream = _create_after_removed
        self.assertIsNone(
            await cam_late_cr._async_fallback_stream_image(
                None, None, "lbl", deadline=time.monotonic() + 0.04
            )
        )
        self.assertIsNone(cam_late_cr.stream)
        self.assertEqual(stopped, 1)
        self.assertEqual(got_image, 0)

        # 3b. Late stream set right as snapshot timeout fires while removed
        # is still cleared and stopped outside the snapshot deadline.
        cam_to_cr = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm4b",
            "ptz_main",
            "Main",
            "192.0.2.25",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm4b_ptz_main",
        )
        cam_to_cr.hass = MagicMock()
        to_stopped = 0

        class _TimeoutLateStream:
            async def stop(self):
                nonlocal to_stopped
                await asyncio.sleep(0.05)
                to_stopped += 1

        async def _create_then_timeout():
            stream = _TimeoutLateStream()
            cam_to_cr.stream = stream
            cam_to_cr._removed = True
            await asyncio.sleep(0.5)
            return stream

        cam_to_cr.async_create_stream = _create_then_timeout
        self.assertIsNone(
            await cam_to_cr._async_fallback_stream_image(
                None, None, "lbl", deadline=time.monotonic() + 0.03
            )
        )
        self.assertIsNone(cam_to_cr.stream)
        self.assertEqual(to_stopped, 1)

        # 4. Outer cancellation during async_will_remove_from_hass propagates
        # while still invoking base HA teardown hooks.
        cam_oc = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm5",
            "ptz_main",
            "Main",
            "192.0.2.24",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm5_ptz_main",
        )
        cam_oc.hass = MagicMock()
        cam_oc._base_remove_calls = []
        release_stubborn = asyncio.Event()
        stubborn_started = asyncio.Event()

        async def _stubborn_task():
            stubborn_started.set()
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                await release_stubborn.wait()
                raise

        cam_oc._reregister_task = asyncio.create_task(_stubborn_task())
        await stubborn_started.wait()
        outer = asyncio.create_task(cam_oc.async_will_remove_from_hass())
        await asyncio.sleep(0.01)
        outer.cancel()
        release_stubborn.set()
        with self.assertRaises(asyncio.CancelledError):
            await outer
        self.assertEqual(cam_oc._base_remove_calls, ["entity", "camera"])

        # 5. Direct external cancellation of caller propagates and cancels child task,
        # including when removal runs simultaneously.
        cam_ext = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-rm6",
            "ptz_main",
            "Main",
            "192.0.2.26",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_rm6_ptz_main",
        )
        cam_ext.hass = MagicMock()
        ext_cm = _HangingCM()
        session_ext = types.SimpleNamespace(
            get=lambda *_a, **_kw: ext_cm,
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_ext):
            caller = asyncio.create_task(cam_ext.async_camera_image())
            await ext_cm.entered.wait()
            child = next(iter(cam_ext._snapshot_tasks))
            self.assertIsNot(child, caller)
            caller.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller
            await asyncio.sleep(0)
            self.assertTrue(child.cancelled() or child.done())
            self.assertFalse(cam_ext._snapshot_tasks)

        ext_cm2 = _HangingCM()
        session_ext2 = types.SimpleNamespace(
            get=lambda *_a, **_kw: ext_cm2,
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_ext2):
            caller2 = asyncio.create_task(cam_ext.async_camera_image())
            await ext_cm2.entered.wait()
            child2 = next(iter(cam_ext._snapshot_tasks))
            rm_task2 = asyncio.create_task(cam_ext.async_will_remove_from_hass())
            caller2.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await caller2
            await rm_task2
            self.assertTrue(child2.cancelled() or child2.done())
            self.assertFalse(cam_ext._removal_cancelled_tasks)

    async def test_stop_stream_detaches_preload_copy_cleans_providers_and_skips_keepalive(
        self,
    ) -> None:
        @dataclasses.dataclass
        class _FakeDynamicSettings:
            preload_stream: bool = False
            orientation: str = "rot180"

        cam = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-stop",
            "ptz_main",
            "Main",
            "192.0.2.27",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_stop_ptz_main",
        )
        cam.hass = MagicMock()

        # Case 1: Preloaded stream with providers cleans providers, detaches copy
        # without mutating shared preferences, and does not access keepalive.
        shared_prefs = _FakeDynamicSettings(preload_stream=True, orientation="rot180")
        events: list[str] = []

        class _NoKeepaliveStream:
            __slots__ = ("dynamic_stream_settings", "_outputs", "stopped")

            def __init__(self, settings):
                self.dynamic_stream_settings = settings
                self._outputs = {"hls": types.SimpleNamespace(name="hls")}
                self.stopped = 0

            def outputs(self):
                return dict(self._outputs)

            async def remove_provider(self, provider):
                events.append(f"remove:{provider.name}")
                self._outputs.pop(provider.name, None)
                if not self._outputs:
                    await self.stop()

            async def stop(self):
                events.append(f"stop:{self.dynamic_stream_settings.preload_stream}")
                if not self.dynamic_stream_settings.preload_stream:
                    self.stopped += 1

        stream_with_provider = _NoKeepaliveStream(shared_prefs)
        await cam._async_stop_stream(stream_with_provider)
        self.assertTrue(shared_prefs.preload_stream)
        self.assertEqual(shared_prefs.orientation, "rot180")
        self.assertIsNot(stream_with_provider.dynamic_stream_settings, shared_prefs)
        self.assertFalse(stream_with_provider.dynamic_stream_settings.preload_stream)
        self.assertEqual(events, ["remove:hls", "stop:False"])
        self.assertEqual(stream_with_provider.stopped, 1)

        # Case 2: Preloaded stream with no providers still detaches copy and stops.
        shared_prefs_empty = _FakeDynamicSettings(preload_stream=True)
        events.clear()
        stream_empty = _NoKeepaliveStream(shared_prefs_empty)
        stream_empty._outputs.clear()
        await cam._async_stop_stream(stream_empty)
        self.assertTrue(shared_prefs_empty.preload_stream)
        self.assertFalse(stream_empty.dynamic_stream_settings.preload_stream)
        self.assertEqual(events, ["stop:False"])
        self.assertEqual(stream_empty.stopped, 1)

    async def test_shared_snapshot_deadline_stays_under_ha_timeout(self) -> None:
        self.assertLess(self.cam_mod._GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS, 10.0)
        self.assertLess(
            self.cam_mod._GO2RTC_FRAME_TIMEOUT_SECONDS,
            self.cam_mod._GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS,
        )
        captured, _ = self._capture_logs()
        cam = self.cam_mod.OkamCamera(
            MagicMock(),
            "e-dl",
            "ptz_main",
            "Main",
            "192.0.2.17",
            10554,
            "av0_0",
            "pw",
            go2rtc_url="http://127.0.0.1:1984",
            go2rtc_name="okam_dl_ptz_main",
        )
        cam.hass = MagicMock()

        class _OkStream:
            async def async_get_image(self, **_kwargs):
                return b"\xff\xd8DL"

        class _SlowStream:
            async def async_get_image(self, **_kwargs):
                await asyncio.sleep(5.0)
                return b"\xff\xd8LATE"

        session_hang = types.SimpleNamespace(
            get=lambda *_a, **_kw: _HangingCM(),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        )
        with (
            patch.object(self.cam_mod, "_GO2RTC_FRAME_TIMEOUT_SECONDS", 0.05),
            patch.object(self.cam_mod, "_GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS", 0.2),
            patch.object(self.cam_mod, "async_get_clientsession", return_value=session_hang),
        ):
            # Hanging GET times out at frame budget and falls back inside total budget.
            cam.stream = _OkStream()
            started = asyncio.get_running_loop().time()
            self.assertEqual(await cam.async_camera_image(), b"\xff\xd8DL")
            self.assertLess(asyncio.get_running_loop().time() - started, 0.2)

            # Hanging GET + hanging fallback terminate at the shared deadline.
            captured.messages.clear()
            cam.stream = _SlowStream()
            started = asyncio.get_running_loop().time()
            self.assertIsNone(await cam.async_camera_image())
            self.assertLess(asyncio.get_running_loop().time() - started, 0.5)
            self.assertIn("TimeoutError", captured.text)

        # Already-expired deadline skips stream creation entirely.
        create_called = False

        async def _fail_if_called():
            nonlocal create_called
            create_called = True
            return None

        cam.stream = None
        cam.async_create_stream = _fail_if_called
        self.assertIsNone(
            await cam._async_fallback_stream_image(None, None, "lbl", deadline=0.0)
        )
        self.assertFalse(create_called)

    async def test_ffmpeg_path_resolved_once_in_executor_and_cached(self) -> None:
        exec_calls: list[tuple] = []

        async def _run_exec(fn, *args):
            exec_calls.append((fn, args))
            return fn(*args)

        hass = types.SimpleNamespace(data={}, async_add_executor_job=_run_exec)
        which_calls = 0

        def _fake_which(name: str):
            nonlocal which_calls
            which_calls += 1
            return f"/usr/bin/{name}"

        def _make_entry(eid: str):
            coord = MagicMock()
            coord.data.status = {"support_Plaintext_Pwd": "0", "support_low_power": "8"}
            coord.creds = Credentials(host="192.0.2.20", owner_password="pw", user_id="1")
            return types.SimpleNamespace(
                entry_id=eid,
                data={"host": "192.0.2.20", "vuid": eid},
                options={},
                runtime_data=coord,
            )

        added1: list = []
        added2: list = []
        with (
            patch.object(self.cam_mod, "_probe_rtsp_ports", new=AsyncMock(return_value=[])),
            patch.object(self.cam_mod.shutil, "which", side_effect=_fake_which),
        ):
            await self.cam_mod.async_setup_entry(hass, _make_entry("c1"), added1.extend)
            await self.cam_mod.async_setup_entry(hass, _make_entry("c2"), added2.extend)

        self.assertEqual(which_calls, 1)
        self.assertEqual(len(exec_calls), 1)
        self.assertEqual(added1[0]._ffmpeg_path, "/usr/bin/ffmpeg")
        self.assertEqual(added2[0]._ffmpeg_path, "/usr/bin/ffmpeg")


if __name__ == "__main__":
    unittest.main()
