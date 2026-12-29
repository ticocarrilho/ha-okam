"""Unit tests for go2rtc credential-safe logging, stream-name grabs, and ffmpeg cache."""

from __future__ import annotations

import importlib.util
import logging
import sys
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
    ha_cam.Camera = type("Camera", (), {})

    class _Feature(int):
        STREAM = 2

    ha_cam.CameraEntityFeature = _Feature
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_helpers = types.ModuleType("homeassistant.helpers")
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
    aiohttp_mod.ClientError = _FakeClientError

    stubs = {
        "aiohttp": aiohttp_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.camera": ha_cam,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.helpers": ha_helpers,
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
        self.assertIn("registration failed", captured.text)
        self.assertIn("okam_SYNT_VUID_ptz_main", captured.text)
        self.assertIn("503", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn(sentinel_url, captured.text)
        self.assertTrue(all(c[1]["src"].startswith("rtsp://") for c in put_calls))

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

        def _put_ok(url, *, params=None, timeout=None):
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

        # HTTP failure log includes operation, stream name, and status only
        session_404 = types.SimpleNamespace(
            get=lambda *_a, **_kw: _FakeRespCM(404),
        )
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_404):
            self.assertIsNone(await cam.async_camera_image())
        self.assertIn("frame grab failed", captured.text)
        self.assertIn("okam_SYNT_CAM1_ptz_main", captured.text)
        self.assertIn("404", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)

        # Exception log includes operation, stream name, and exception class only
        captured.messages.clear()
        raw_err = RuntimeError(
            f"GET {sentinel_url}/api/frame.jpeg?src=rtsp://admin:{sentinel_rtsp_pw}@192.0.2.11:10554/tcp/av0_0"
        )
        session_boom = types.SimpleNamespace(get=lambda *_a, **_kw: _RaisingCM(raw_err))
        with patch.object(self.cam_mod, "async_get_clientsession", return_value=session_boom):
            self.assertIsNone(await cam.async_camera_image())
        self.assertIn("frame grab error", captured.text)
        self.assertIn("okam_SYNT_CAM1_ptz_main", captured.text)
        self.assertIn("RuntimeError", captured.text)
        self.assertNotIn(sentinel_go2rtc_pw, captured.text)
        self.assertNotIn(sentinel_rtsp_pw, captured.text)
        self.assertNotIn(sentinel_url, captured.text)
        self.assertNotIn("rtsp://", captured.text)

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
