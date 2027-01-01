"""Offline unit & integration tests for wake-on-live-view with LAN probing."""

from __future__ import annotations

import asyncio
import base64
import enum
import importlib.util
import logging
import socket
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from types import MappingProxyType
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

from okam.cipher import P2PCipher  # noqa: E402
from okam.discovery import extract_pppp_fingerprint  # noqa: E402
from okam.liveview_proxy import (  # noqa: E402
    LiveViewSessionManager,
    LoopbackLiveViewServer,
)
from okam.session import (  # noqa: E402
    Credentials,
    MediaFrame,
    probe_pppp_reachable,
)
from okam.snapshot_cache import CameraPowerState  # noqa: E402
from okam.wake import (  # noqa: E402
    WakeCredentials,
    WakeError,
    WakeNotRegisteredError,
    WakeState,
    WakeUnreachableError,
)
from test_wake import _FakeMasterServer, _FakeWakeNodeServer  # noqa: E402


class _FakeHomeAssistantError(Exception):
    pass


class _FakeUpdateFailed(Exception):
    pass


def _make_entry(
    *,
    entry_id: str = "lp-p3-1",
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    title: str = "BW4 Battery Cam",
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        entry_id=entry_id,
        unique_id="BW4TESTVUID",
        title=title,
        data=MappingProxyType(dict(data or {})),
        options=MappingProxyType(dict(options or {})),
        disabled_by=None,
        update_listeners=(),
        runtime_data=None,
        async_on_unload=MagicMock(),
        add_update_listener=MagicMock(),
    )


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.config_entries = MagicMock()

    async def async_add_executor_job(self, target, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, target, *args)


def _load_real_module(name: str, filename: str, stubs: dict[str, Any]):
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location(name, COMPONENT_DIR / filename)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod


def _load_stack(
    *,
    fake_store: Any = None,
    fake_wake: Any = None,
    fake_session_probe: Any = None,
):
    ha = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_ce.ConfigEntryDisabler = types.SimpleNamespace(USER="user")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = _FakeHomeAssistantError
    ha_exc.ConfigEntryNotReady = Exception
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_dr.DeviceInfo = lambda **kw: kw
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_call_later = MagicMock()
    ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _FakeDUC:
        def __init__(self, hass, logger, *, config_entry=None, name="", update_interval=None):
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.last_update_success = True
            self.data = None

        def __class_getitem__(cls, _item):
            return cls

        async def async_request_refresh(self) -> None:
            return None

        def async_add_listener(self, _cb):
            return lambda: None

    class _FakeCoordinatorEntity:
        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator

        def __class_getitem__(cls, _item):
            return cls

    ha_uc.DataUpdateCoordinator = _FakeDUC
    ha_uc.CoordinatorEntity = _FakeCoordinatorEntity
    ha_uc.UpdateFailed = _FakeUpdateFailed

    ha_comp = types.ModuleType("homeassistant.components")
    ha_btn = types.ModuleType("homeassistant.components.button")
    ha_btn.ButtonDeviceClass = types.SimpleNamespace(RESTART="restart")
    ha_btn.ButtonEntity = type("ButtonEntity", (), {})
    ha_cam = types.ModuleType("homeassistant.components.camera")

    class _FakeCameraEntityFeature(enum.IntFlag):
        STREAM = 1

    ha_cam.CameraEntityFeature = _FakeCameraEntityFeature
    ha_cam.Camera = type("Camera", (), {})
    ha_entity = types.ModuleType("homeassistant.helpers.entity")
    ha_entity.EntityCategory = types.SimpleNamespace(
        CONFIG="config", DIAGNOSTIC="diagnostic"
    )
    ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_er.async_get = MagicMock()
    ha_er.async_get.return_value.async_get_entity_id.return_value = None
    ha_ir = types.ModuleType("homeassistant.helpers.issue_registry")
    ha_ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")
    ha_ir.async_create_issue = MagicMock()
    ha_ir.async_delete_issue = MagicMock()
    ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_aio.async_get_clientsession = MagicMock()
    ha_storage = types.ModuleType("homeassistant.helpers.storage")
    ha_storage.Store = MagicMock()
    ha_util = types.ModuleType("homeassistant.util")
    ha_dt = types.ModuleType("homeassistant.util.dt")
    ha_dt.now = MagicMock()
    ha_util.dt = ha_dt
    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.ClientError = Exception

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(COMPONENT_DIR)]

    stubs: dict[str, Any] = {
        "aiohttp": aiohttp_mod,
        "homeassistant": ha,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_dr,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.update_coordinator": ha_uc,
        "homeassistant.components": ha_comp,
        "homeassistant.components.button": ha_btn,
        "homeassistant.components.camera": ha_cam,
        "homeassistant.helpers.entity": ha_entity,
        "homeassistant.helpers.entity_registry": ha_er,
        "homeassistant.helpers.issue_registry": ha_ir,
        "homeassistant.helpers.aiohttp_client": ha_aio,
        "homeassistant.helpers.storage": ha_storage,
        "homeassistant.util": ha_util,
        "homeassistant.util.dt": ha_dt,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
    }
    const_mod = _load_real_module("custom_components.okam_local.const", "const.py", stubs)
    stubs["custom_components.okam_local.const"] = const_mod
    coord_mod = _load_real_module(
        "custom_components.okam_local.coordinator", "coordinator.py", stubs
    )
    stubs["custom_components.okam_local.coordinator"] = coord_mod
    entity_mod = _load_real_module(
        "custom_components.okam_local.entity", "entity.py", stubs
    )
    stubs["custom_components.okam_local.entity"] = entity_mod
    btn_mod = _load_real_module("custom_components.okam_local.button", "button.py", stubs)
    stubs["custom_components.okam_local.button"] = btn_mod
    cam_mod = _load_real_module("custom_components.okam_local.camera", "camera.py", stubs)
    stubs["custom_components.okam_local.camera"] = cam_mod

    if fake_store is not None:
        stubs["custom_components.okam_local.wake_store"] = fake_store
    if fake_wake is not None:
        stubs["custom_components.okam_local.okam.wake"] = fake_wake
    if fake_session_probe is not None:
        real_sess = _load_real_module(
            "custom_components.okam_local.okam.session", "okam/session.py", stubs
        )
        real_sess.probe_pppp_reachable = fake_session_probe
        stubs["custom_components.okam_local.okam.session"] = real_sess

    return const_mod, coord_mod, btn_mod, cam_mod, stubs


async def _http_get_raw(
    url: str, *, override_auth: str | None = None, read_body: bool = True
) -> tuple[int, bytes, bytes]:
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection(parsed.hostname, parsed.port)
    try:
        if override_auth is not None:
            auth_header = f"Authorization: {override_auth}\r\n"
        else:
            raw_creds = f"{parsed.username}:{parsed.password}".encode("latin-1")
            b64 = base64.b64encode(raw_creds).decode("ascii")
            auth_header = f"Authorization: Basic {b64}\r\n"
        req = (
            f"GET {parsed.path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            f"{auth_header}"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(req)
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        status_line = head.split(b"\r\n", 1)[0].decode("ascii")
        status_code = int(status_line.split(" ")[1])
        body = b""
        if read_body and status_code == 200:
            body = await asyncio.wait_for(reader.read(4096), timeout=5.0)
        return status_code, head, body
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


# H.264 Annex-B SPS + PPS + IDR (minimal valid markers for PreambleCache).
_FAKE_H264_IDR = (
    b"\x00\x00\x00\x01\x67\x42\x00\x1f"
    b"\x00\x00\x00\x01\x68\xce\x3c\x80"
    b"\x00\x00\x00\x01\x65\x88\x84\x00"
)
_FAKE_TS_PACKET = bytes([0x47, 0x40, 0x00, 0x10]) + b"\x00" * 184


class _DelayedFakeSource:
    """Fake channel-1 media source that delays first frame by `delay_seconds`."""

    def __init__(self, delay_seconds: float = 0.0) -> None:
        self.delay_seconds = delay_seconds
        self.opened = False
        self.closed = False
        self._open_at = 0.0
        self._sent = False

    @property
    def transport_uid(self) -> str:
        return ""

    def open_and_start(self) -> None:
        self.opened = True
        self._open_at = time.monotonic()

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        elapsed = time.monotonic() - self._open_at
        if elapsed < self.delay_seconds:
            time.sleep(min(timeout, max(0.005, self.delay_seconds - elapsed)))
            return None
        if not self._sent:
            self._sent = True
            return MediaFrame(
                frame_type=0,
                ts_ms=0,
                ts_sec=1,
                seq=1,
                length=len(_FAKE_H264_IDR),
                stream_marker=1,
                payload=_FAKE_H264_IDR,
            )
        time.sleep(min(timeout, 0.02))
        return None

    def stop_and_close(self) -> None:
        self.closed = True


class _FakePipe:
    def __init__(self, data: bytes = b"") -> None:
        self._data = data
        self._sent = False
        self.closed = False

    def write(self, _chunk: bytes) -> int:
        return len(_chunk)

    def flush(self) -> None:
        pass

    def read(self, _n: int) -> bytes:
        if self._sent or self.closed:
            time.sleep(0.01)
            return b""
        self._sent = True
        return self._data

    def close(self) -> None:
        self.closed = True


class _FakeMuxer:
    def __init__(self, _cmd: list[str]) -> None:
        self.stdin = _FakePipe()
        self.stdout = _FakePipe(_FAKE_TS_PACKET * 2)
        self.stderr = _FakePipe(b"")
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


class TestProbePpppReachable(unittest.TestCase):
    def test_hlp2p_refuses_without_opening_socket(self) -> None:
        creds = Credentials(
            host="127.0.0.1",
            owner_password="pw",
            user_id="1",
            transport_uid="VPTN-123456",
        )
        with patch("okam.session.socket.socket") as mock_sock:
            self.assertFalse(probe_pppp_reachable(creds, timeout=0.2))
        mock_sock.assert_not_called()

    def test_loopback_probe_uses_entry_key_order_and_fingerprint(self) -> None:
        key = "veepai2024"
        cipher = P2PCipher(key)
        expected_probe = cipher.encrypt(b"\xf1\x30\x00\x00")
        # Build a minimal valid F1 41 reply carrying a 20-byte ID field so fingerprint extracts.
        dev_id = b"ABCDEFGH123456789012"
        reply_plain = b"\xf1\x41\x00" + bytes([len(dev_id)]) + dev_id
        reply_pkt = cipher.encrypt(reply_plain)

        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        srv_port = srv.getsockname()[1]
        srv.settimeout(1.0)
        seen_probes: list[bytes] = []
        stop = threading.Event()

        def _responder() -> None:
            while not stop.is_set():
                try:
                    data, addr = srv.recvfrom(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                seen_probes.append(data)
                if data == expected_probe:
                    srv.sendto(reply_pkt, addr)

        thread = threading.Thread(target=_responder, daemon=True)
        thread.start()
        try:
            creds = Credentials(
                host="127.0.0.1",
                owner_password="pw",
                user_id="1",
                p2p_key=key,
            )
            expected_fp = extract_pppp_fingerprint(reply_plain)
            self.assertIsNotNone(expected_fp)
            with patch("okam.session.P2P_PORT", srv_port):
                self.assertTrue(probe_pppp_reachable(creds, timeout=0.5))
                self.assertIn(expected_probe, seen_probes)
                # Matching expected fingerprint accepts the reply.
                self.assertTrue(
                    probe_pppp_reachable(
                        creds, timeout=0.5, expected_fingerprint=expected_fp or ""
                    )
                )
                # Uppercase / ppp:-prefixed expected fingerprints are normalized.
                self.assertTrue(
                    probe_pppp_reachable(
                        creds,
                        timeout=0.5,
                        expected_fingerprint=f"ppp:{(expected_fp or '').upper()}",
                    )
                )
                # Wrong expected fingerprint rejects the reply.
                self.assertFalse(
                    probe_pppp_reachable(
                        creds, timeout=0.25, expected_fingerprint="ppp:0000000000000000"
                    )
                )
        finally:
            stop.set()
            srv.close()
            thread.join(timeout=1.0)

    def test_silent_peer_returns_false_within_budget(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        srv_port = srv.getsockname()[1]
        try:
            creds = Credentials(host="127.0.0.1", owner_password="pw", user_id="1")
            started = time.monotonic()
            with patch("okam.session.P2P_PORT", srv_port):
                self.assertFalse(probe_pppp_reachable(creds, timeout=0.15))
            self.assertLess(time.monotonic() - started, 0.8)
        finally:
            srv.close()

    def test_invalid_idna_hostname_returns_false_and_closes_socket(self) -> None:
        creds = Credentials(
            host=f"{'a' * 64}.example",
            owner_password="pw",
            user_id="1",
        )
        fake_sock = MagicMock()
        with (
            patch("okam.session.socket.socket", return_value=fake_sock),
            patch("okam.session.socket.gethostbyname", side_effect=UnicodeError("label too long")),
        ):
            self.assertFalse(probe_pppp_reachable(creds, timeout=0.2))
        fake_sock.close.assert_called_once()
        # Also verify real stdlib gethostbyname IDNA failure is swallowed cleanly.
        self.assertFalse(probe_pppp_reachable(creds, timeout=0.2))

    def test_empty_or_nul_host_short_circuits_without_socket(self) -> None:
        for host in ("", "   ", "127.0.0.1\x00evil"):
            creds = Credentials(host=host, owner_password="pw", user_id="1")
            with patch("okam.session.socket.socket") as mock_sock:
                self.assertFalse(probe_pppp_reachable(creds, timeout=0.2))
            mock_sock.assert_not_called()


class TestWakeOrchestrator(unittest.IsolatedAsyncioTestCase):
    async def test_already_awake_fast_path_skips_cloud(self) -> None:
        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        client_constructed = 0

        class _BoomClient:
            def __init__(self, _creds) -> None:
                nonlocal client_constructed
                client_constructed += 1

        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_BoomClient,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=lambda *_a, **_kw: True,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=2.0)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.ALREADY_AWAKE)
        self.assertTrue(outcome.lan_reachable)
        self.assertTrue(outcome.is_awake)
        fake_store.async_get_wake_credentials.assert_not_awaited()
        self.assertEqual(client_constructed, 0)
        self.assertEqual(coord.wake_stats["attempts"], 0)
        # Ensure outcome never exposes DID or IP.
        self.assertNotIn("BW4TESTVUID", repr(outcome))
        self.assertNotIn("192.0.2.10", repr(outcome))

    async def test_already_awake_fast_path_recovers_after_low_battery_off(self) -> None:
        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_session_probe=lambda *_a, **_kw: True,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.power_state = CameraPowerState.LOW_BATTERY_OFF
        coord.last_update_success = False
        coord.async_request_wake_refresh = AsyncMock()
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=2.0)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.ALREADY_AWAKE)
        self.assertTrue(outcome.lan_reachable)
        coord.async_request_wake_refresh.assert_awaited_once()
        self.assertEqual(coord.power_state, CameraPowerState.WAKING)
        fake_store.async_get_wake_credentials.assert_not_awaited()

    async def test_already_awake_fast_path_refreshes_from_sleeping_and_waking(self) -> None:
        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_session_probe=lambda *_a, **_kw: True,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        for state in (CameraPowerState.SLEEPING, CameraPowerState.WAKING):
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.power_state = state
            coord.last_update_success = True
            coord.async_request_wake_refresh = AsyncMock()
            with patch.dict(sys.modules, stubs):
                outcome = await coord.async_ensure_awake(timeout=2.0)
            self.assertEqual(outcome.status, coord_mod.WakeStatus.ALREADY_AWAKE)
            self.assertTrue(outcome.lan_reachable)
            coord.async_request_wake_refresh.assert_awaited_once()
            self.assertEqual(coord.power_state, CameraPowerState.WAKING)

        # Already AWAKE with last_update_success=True skips redundant refresh.
        coord_awake = coord_mod.OkamCoordinator(hass, entry, creds)
        coord_awake.power_state = CameraPowerState.AWAKE
        coord_awake.last_update_success = True
        coord_awake.async_request_wake_refresh = AsyncMock()
        with patch.dict(sys.modules, stubs):
            outcome = await coord_awake.async_ensure_awake(timeout=2.0)
        self.assertEqual(outcome.status, coord_mod.WakeStatus.ALREADY_AWAKE)
        coord_awake.async_request_wake_refresh.assert_not_awaited()
        self.assertEqual(coord_awake.power_state, CameraPowerState.AWAKE)
        fake_store.async_get_wake_credentials.assert_not_awaited()

    async def test_slow_credential_fetch_succeeds_outside_wake_budget(self) -> None:
        # The first credential fetch downloads a ~42 MB SDK archive with its
        # own 120 s budget. A fetch slower than the 20 s wake timeout must
        # still complete, cache, and let the wake proceed with a fresh budget.
        async def _slow_creds(_hass, *, enabled):
            del enabled
            await asyncio.sleep(0.25)
            return WakeCredentials("AK", "SK")

        wake_calls = 0

        class _Client:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                nonlocal wake_calls
                wake_calls += 1
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = _slow_creds
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_Client,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        probe_calls = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            return probe_calls >= 2

        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=0.15)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.WOKEN)
        self.assertTrue(outcome.lan_reachable)
        self.assertEqual(wake_calls, 1)
        self.assertEqual(coord.wake_stats["attempts"], 1)
        self.assertEqual(coord.wake_stats["success"], 1)

    async def test_stale_cloud_awake_still_sends_wake_after_failed_probe(self) -> None:
        wake_calls = 0

        class _Client:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                return types.SimpleNamespace(state=WakeState.AWAKE)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                nonlocal wake_calls
                wake_calls += 1
                await asyncio.sleep(0.02)
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK", "SK")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_Client,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        probe_calls = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            return probe_calls >= 3

        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=2.0)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.WOKEN)
        self.assertEqual(wake_calls, 1)

    async def test_opt_in_disabled_zero_store_client_and_network_calls(self) -> None:
        probe_calls = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            return True

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        client_calls = 0

        class _BoomClient:
            def __init__(self, _creds) -> None:
                nonlocal client_calls
                client_calls += 1

        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_BoomClient,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        for bad_opt in (False, "true", "false", 1, None):
            opts = {} if bad_opt is None else {const_mod.CONF_WAKE_ENABLED: bad_opt}
            entry = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4TESTVUID",
                    const_mod.CONF_IS_LOW_POWER: True,
                },
                options=opts,
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            with patch.dict(sys.modules, stubs):
                outcome = await coord.async_ensure_awake(timeout=2.0)
            self.assertEqual(outcome.status, coord_mod.WakeStatus.NOT_ENABLED)
            self.assertIn("Allow cloud wake", outcome.message)
        self.assertEqual(probe_calls, 0)
        self.assertEqual(client_calls, 0)
        fake_store.async_get_wake_credentials.assert_not_awaited()

    async def test_hlp2p_entry_refused_outright(self) -> None:
        probe_calls = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            return True

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_TRANSPORT_UID: "VPTN-999999",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10",
            owner_password="pw",
            user_id="1",
            vuid="BW4TESTVUID",
            transport_uid="VPTN-999999",
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=2.0)
        self.assertEqual(outcome.status, coord_mod.WakeStatus.REFUSED_STATE)
        self.assertEqual(probe_calls, 0)
        fake_store.async_get_wake_credentials.assert_not_awaited()

    async def test_refused_states_short_circuit_before_wake(self) -> None:
        for state, expected_ps in (
            (WakeState.POWERED_OFF, CameraPowerState.POWERED_OFF),
            (WakeState.LOW_BATTERY_OFF, CameraPowerState.LOW_BATTERY_OFF),
            (WakeState.OFFLINE, CameraPowerState.OFFLINE),
        ):
            wake_called = False

            class _RefuseClient:
                def __init__(self, _creds) -> None:
                    pass

                @staticmethod
                def _validate_did(did: str) -> str:
                    return did

                async def get_status(self, _did: str, *, timeout: float = 8.0):
                    return types.SimpleNamespace(state=state)

                async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                    nonlocal wake_called
                    wake_called = True
                    return types.SimpleNamespace(cloud_awake=False, final_state=state)

            fake_store = types.ModuleType("custom_components.okam_local.wake_store")
            fake_store.async_get_wake_credentials = AsyncMock(
                return_value=WakeCredentials("AK", "SK")
            )
            fake_wake = types.SimpleNamespace(
                LiteOsWakeClient=_RefuseClient,
                WakeError=WakeError,
                WakeNotRegisteredError=WakeNotRegisteredError,
                WakeState=WakeState,
                WakeUnreachableError=WakeUnreachableError,
            )
            const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
                fake_store=fake_store,
                fake_wake=fake_wake,
                fake_session_probe=lambda *_a, **_kw: False,
            )
            hass = _FakeHass()
            entry = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4TESTVUID",
                    const_mod.CONF_IS_LOW_POWER: True,
                },
                options={const_mod.CONF_WAKE_ENABLED: True},
            )
            creds = Credentials(
                host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.async_update_listeners = MagicMock()
            coord.async_request_wake_refresh = AsyncMock()
            with patch.dict(sys.modules, stubs):
                outcome = await coord.async_ensure_awake(timeout=2.0)

            self.assertEqual(outcome.status, coord_mod.WakeStatus.REFUSED_STATE)
            self.assertFalse(wake_called)
            self.assertEqual(coord.power_state, expected_ps)
            self.assertEqual(coord.wake_stats["refused"], 1)
            coord.async_update_listeners.assert_called_once()
            coord.async_request_wake_refresh.assert_not_awaited()

    async def test_cloud_wake_plus_delayed_lan_answer_succeeds(self) -> None:
        wake_sent_ev = threading.Event()
        probe_count = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_count
            probe_count += 1
            return wake_sent_ev.is_set() and probe_count >= 3

        class _Client:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                wake_sent_ev.set()
                await asyncio.sleep(0.05)
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK", "SK")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_Client,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        with (
            patch.dict(sys.modules, stubs),
            patch.object(coord_mod, "_WAKE_LAN_PROBE_INTERVAL", 0.02),
        ):
            outcome = await coord.async_ensure_awake(timeout=2.0)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.WOKEN)
        self.assertTrue(outcome.lan_reachable)
        self.assertTrue(outcome.wake_sent)
        self.assertGreater(outcome.remaining_seconds, 0.5)
        self.assertEqual(coord.power_state, CameraPowerState.WAKING)
        self.assertEqual(coord.wake_stats["attempts"], 1)
        self.assertEqual(coord.wake_stats["success"], 1)
        self.assertEqual(coord.wake_stats["lan_confirmed"], 1)
        coord.async_request_wake_refresh.assert_awaited_once()

    async def test_cloud_awake_push_with_silent_lan_times_out(self) -> None:
        """LAN is authoritative: cloud_awake=True alone must NEVER return woken."""

        class _CloudOnlyAwakeClient:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK", "SK")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_CloudOnlyAwakeClient,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=lambda *_a, **_kw: False,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        with (
            patch.dict(sys.modules, stubs),
            patch.object(coord_mod, "_WAKE_LAN_PROBE_INTERVAL", 0.02),
            self.assertLogs(coord_mod._LOGGER, level=logging.WARNING) as logs,
        ):
            outcome = await coord.async_ensure_awake(timeout=0.25)

        self.assertEqual(outcome.status, coord_mod.WakeStatus.TIMEOUT)
        self.assertFalse(outcome.lan_reachable)
        self.assertEqual(coord.wake_stats["timeout"], 1)
        self.assertEqual(coord.wake_stats["success"], 0)
        self.assertEqual(coord.wake_stats["lan_confirmed"], 0)
        coord.async_request_wake_refresh.assert_not_awaited()
        self.assertTrue(any("Camera did not wake within" in line for line in logs.output))
        joined = "\n".join(logs.output)
        self.assertNotIn("BW4TESTVUID", joined)
        self.assertNotIn("192.0.2.10", joined)

    async def test_hard_deadline_across_slow_region_fallback(self) -> None:
        class _SlowFallbackClient:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                await asyncio.sleep(5.0)
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                await asyncio.sleep(5.0)
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK", "SK")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_SlowFallbackClient,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=lambda *_a, **_kw: False,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        started = time.monotonic()
        with patch.dict(sys.modules, stubs):
            outcome = await coord.async_ensure_awake(timeout=0.2)
        self.assertLess(time.monotonic() - started, 0.8)
        self.assertEqual(outcome.status, coord_mod.WakeStatus.TIMEOUT)
        self.assertEqual(coord.wake_stats["timeout"], 1)

    async def test_wake_task_exception_retrieved_when_waiters_cancel(self) -> None:
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _boom(_timeout: float, *, enabled: bool):
            del enabled
            entered.set()
            await release.wait()
            raise RuntimeError("boom after cancel")

        coord._execute_ensure_awake = _boom  # type: ignore[method-assign]
        loop = asyncio.get_running_loop()
        loop_errors: list[dict[str, Any]] = []
        orig_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))
        try:
            with patch.dict(sys.modules, stubs):
                w1 = asyncio.create_task(coord.async_ensure_awake(timeout=2.0))
                w2 = asyncio.create_task(coord.async_ensure_awake(timeout=2.0))
                await entered.wait()
                w1.cancel()
                w2.cancel()
                await asyncio.gather(w1, w2, return_exceptions=True)
                wake_task = coord._wake_task
                self.assertIsNotNone(wake_task)
                with self.assertLogs(coord_mod._LOGGER, level=logging.WARNING) as logs:
                    release.set()
                    await asyncio.sleep(0.05)
                import gc

                del wake_task
                gc.collect()
                await asyncio.sleep(0.01)
            self.assertIsNone(coord._wake_task)
            self.assertEqual(loop_errors, [])
            self.assertTrue(
                any("Unexpected error in wake task: RuntimeError" in line for line in logs.output)
            )
        finally:
            loop.set_exception_handler(orig_handler)

    async def test_concurrent_callers_coalesce_to_one_wake_and_button_delegates(self) -> None:
        constructions = 0
        status_calls = 0
        wake_calls = 0
        wake_triggered = threading.Event()

        def _probe(*_a, **_kw) -> bool:
            return wake_triggered.is_set()

        class _SlowAwakeClient:
            def __init__(self, _creds) -> None:
                nonlocal constructions
                constructions += 1

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                nonlocal status_calls
                status_calls += 1
                await asyncio.sleep(0.05)
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                nonlocal wake_calls
                wake_calls += 1
                await asyncio.sleep(0.05)
                wake_triggered.set()
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK", "SK")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_SlowAwakeClient,
            WakeError=WakeError,
            WakeNotRegisteredError=WakeNotRegisteredError,
            WakeState=WakeState,
            WakeUnreachableError=WakeUnreachableError,
        )
        const_mod, coord_mod, btn_mod, _cam, stubs = _load_stack(
            fake_store=fake_store,
            fake_wake=fake_wake,
            fake_session_probe=_probe,
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        btn = btn_mod.OkamWakeCamera(coord, entry.entry_id, "wake_camera")
        btn.hass = hass

        with (
            patch.dict(sys.modules, stubs),
            patch.object(coord_mod, "_WAKE_LAN_PROBE_INTERVAL", 0.02),
        ):
            t1 = asyncio.create_task(coord.async_ensure_awake(timeout=2.0))
            t2 = asyncio.create_task(coord.async_ensure_awake(timeout=2.0))
            t_btn = asyncio.create_task(btn.async_press())
            await asyncio.sleep(0.01)
            t1.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t1
            res2, res_btn = await asyncio.gather(t2, t_btn)

        self.assertEqual(res2.status, coord_mod.WakeStatus.WOKEN)
        self.assertIsNone(res_btn)
        self.assertEqual(constructions, 1)
        self.assertEqual(status_calls, 1)
        self.assertEqual(wake_calls, 1)
        fake_store.async_get_wake_credentials.assert_awaited_once()
        coord.async_request_wake_refresh.assert_awaited_once()
        self.assertEqual(coord.wake_stats["attempts"], 1)
        self.assertEqual(coord.wake_stats["success"], 1)
        self.assertEqual(coord.wake_stats["lan_confirmed"], 1)

    async def test_loopback_wake_node_end_to_end(self) -> None:
        wake_creds = WakeCredentials("LoopbackAK", "LoopbackSK")
        node = _FakeWakeNodeServer(
            wake_creds, initial_state="sleep", wake_push_delay=0.05
        )
        await node.start()
        master = _FakeMasterServer(
            wake_creds, device_map={"BW4LOOPBACK1": ("127.0.0.1", node.port)}
        )
        await master.start()

        lan_awake = threading.Event()

        def _probe(*_a, **_kw) -> bool:
            return lan_awake.is_set()

        from okam import wake as real_wake

        class _LoopbackClient(real_wake.LiteOsWakeClient):
            def __init__(self, creds: WakeCredentials) -> None:
                super().__init__(
                    creds,
                    fallback_hosts=(),
                    ports=(master.port,),
                    master_address_override=lambda _h, _p: ("127.0.0.1", master.port),
                    node_address_override=lambda _h, _p: ("127.0.0.1", node.port),
                )

            async def wake(self, did: str, **kwargs):
                res = await super().wake(did, **kwargs)
                if res.wake_sent:
                    lan_awake.set()
                return res

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(return_value=wake_creds)
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_LoopbackClient,
            WakeError=real_wake.WakeError,
            WakeNotRegisteredError=real_wake.WakeNotRegisteredError,
            WakeState=real_wake.WakeState,
            WakeUnreachableError=real_wake.WakeUnreachableError,
        )
        try:
            const_mod, coord_mod, _btn, _cam, stubs = _load_stack(
                fake_store=fake_store,
                fake_wake=fake_wake,
                fake_session_probe=_probe,
            )
            hass = _FakeHass()
            entry = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4LOOPBACK1",
                    const_mod.CONF_IS_LOW_POWER: True,
                },
                options={const_mod.CONF_WAKE_ENABLED: True},
            )
            creds = Credentials(
                host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4LOOPBACK1"
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.async_request_wake_refresh = AsyncMock()
            with (
                patch.dict(sys.modules, stubs),
                patch.object(coord_mod, "_WAKE_LAN_PROBE_INTERVAL", 0.02),
            ):
                outcome = await coord.async_ensure_awake(timeout=3.0)
            self.assertEqual(outcome.status, coord_mod.WakeStatus.WOKEN)
            self.assertTrue(outcome.lan_reachable)
            self.assertTrue(outcome.wake_sent)
            self.assertEqual(coord.wake_stats["lan_confirmed"], 1)
            coord.async_request_wake_refresh.assert_awaited_once()
        finally:
            await master.stop()
            await node.stop()


class TestLiveViewWakeIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_liveview_wakes_before_200_and_streams(self) -> None:
        events: list[str] = []
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = False
        coord.power_state = CameraPowerState.SLEEPING

        async def _fake_ensure_awake(timeout: float = 20.0):
            del timeout
            events.append("wake_start")
            await asyncio.sleep(0.05)
            events.append("wake_done")
            return coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.WOKEN,
                lan_reachable=True,
                remaining_seconds=1.5,
            )

        coord.async_ensure_awake = AsyncMock(side_effect=_fake_ensure_awake)
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        source = _DelayedFakeSource(delay_seconds=0.05)
        mgr = LiveViewSessionManager(
            lambda: source,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
            preamble_wait_timeout=0.5,
            idle_timeout=5.0,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = LoopbackLiveViewServer(
            mgr, before_acquire=cam._async_before_liveview_acquire
        )

        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            # stream_source() itself must stay strictly lazy.
            coord.async_ensure_awake.assert_not_awaited()
            # Unauthorized request must NOT wake.
            status_401, _, _ = await _http_get_raw(url, override_auth="Basic invalid")
            self.assertEqual(status_401, 401)
            coord.async_ensure_awake.assert_not_awaited()
            # Authorized GET wakes before 200 and delivers MPEG-TS.
            status_200, _head, body = await _http_get_raw(url)
            self.assertEqual(status_200, 200)
            self.assertTrue(body.startswith(b"\x47"))
            self.assertEqual(events, ["wake_start", "wake_done"])
            coord.async_ensure_awake.assert_awaited_once()
        await cam.async_will_remove_from_hass()

    async def test_liveview_wake_timeout_returns_503_no_viewer(self) -> None:
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = False
        coord.power_state = CameraPowerState.SLEEPING
        coord.async_ensure_awake = AsyncMock(
            return_value=coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.TIMEOUT,
                lan_reachable=False,
                message="Camera did not wake within 20s.",
            )
        )
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        source_created = 0

        def _make_src():
            nonlocal source_created
            source_created += 1
            return _DelayedFakeSource()

        mgr = LiveViewSessionManager(
            _make_src,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = LoopbackLiveViewServer(
            mgr, before_acquire=cam._async_before_liveview_acquire
        )
        with (
            patch.dict(sys.modules, stubs),
            self.assertLogs(cam_mod._LOGGER, level=logging.WARNING) as logs,
        ):
            url = await cam.stream_source()
            status, _head, body = await _http_get_raw(url)
        self.assertEqual(status, 503)
        self.assertEqual(body, b"")
        self.assertEqual(source_created, 0)
        self.assertEqual(mgr.stats().active_viewers, 0)
        self.assertTrue(any("Camera did not wake within 20s" in line for line in logs.output))
        await cam.async_will_remove_from_hass()

    async def test_preamble_budget_extended_for_waking_camera(self) -> None:
        # Default preamble_wait_timeout (0.15s) aborts a source delayed 0.4s.
        src_short = _DelayedFakeSource(delay_seconds=0.4)
        mgr_short = LiveViewSessionManager(
            lambda: src_short,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
            preamble_wait_timeout=0.15,
            idle_timeout=5.0,
        )
        sub_short = mgr_short.acquire_viewer("short")
        deadline = time.monotonic() + 1.5
        while mgr_short.is_streaming and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        sub_short.close()
        self.assertEqual(mgr_short.stats().last_error, "preamble_timeout")
        mgr_short.teardown_now()

        # With explicit startup_timeout allowance (from remaining wake deadline),
        # the delayed source succeeds without aborting at preamble_wait_timeout.
        src_long = _DelayedFakeSource(delay_seconds=0.4)
        mgr_long = LiveViewSessionManager(
            lambda: src_long,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
            preamble_wait_timeout=0.15,
            idle_timeout=5.0,
        )
        srv = LoopbackLiveViewServer(
            mgr_long, before_acquire=AsyncMock(return_value=1.0)
        )
        await srv.start()
        try:
            status, _head, body = await _http_get_raw(srv.stream_source())
            self.assertEqual(status, 200)
            self.assertTrue(body.startswith(b"\x47"))
            self.assertIsNone(mgr_long.stats().last_error)
        finally:
            await srv.close()
            mgr_long.teardown_now()

    async def test_awake_low_power_with_opt_in_off_still_streams(self) -> None:
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: False},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = True
        coord.power_state = CameraPowerState.AWAKE
        coord.async_ensure_awake = AsyncMock()
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        mgr = LiveViewSessionManager(
            lambda: _DelayedFakeSource(delay_seconds=0.02),
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = LoopbackLiveViewServer(
            mgr, before_acquire=cam._async_before_liveview_acquire
        )
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            status, _head, body = await _http_get_raw(url)
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\x47"))
        coord.async_ensure_awake.assert_not_awaited()
        await cam.async_will_remove_from_hass()

    async def test_stale_awake_state_still_probes_when_opt_in_on(self) -> None:
        # power_state stays AWAKE until the next poll (~30 s) even though the
        # camera already fell asleep. With cloud wake opted in, live view must
        # probe via ensure_awake instead of trusting the stale state.
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = True
        coord.power_state = CameraPowerState.AWAKE
        coord.async_ensure_awake = AsyncMock(
            return_value=coord_mod.WakeOutcome(
                status=coord_mod.WakeStatus.ALREADY_AWAKE,
                lan_reachable=True,
                remaining_seconds=19.5,
            )
        )
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        mgr = LiveViewSessionManager(
            lambda: _DelayedFakeSource(delay_seconds=0.02),
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = LoopbackLiveViewServer(
            mgr, before_acquire=cam._async_before_liveview_acquire
        )
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            status, _head, body = await _http_get_raw(url)
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\x47"))
        coord.async_ensure_awake.assert_awaited_once()
        await cam.async_will_remove_from_hass()

    async def test_close_cancels_inflight_wake_task(self) -> None:
        const_mod, coord_mod, _btn, _cam, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        started = asyncio.Event()

        async def _hang(_timeout: float = 20.0, **_kwargs):
            started.set()
            await asyncio.sleep(60)
            return coord_mod.WakeOutcome(status=coord_mod.WakeStatus.TIMEOUT)

        coord._execute_ensure_awake = _hang  # type: ignore[method-assign]
        with patch.dict(sys.modules, stubs):
            task = asyncio.create_task(coord.async_ensure_awake(timeout=1.0))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            coord.close()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2.0)
        self.assertTrue(coord.closed)

    async def test_viewer_cap_skips_wake_when_full(self) -> None:
        wake_mock = AsyncMock(return_value=1.0)
        mgr = LiveViewSessionManager(
            lambda: _DelayedFakeSource(delay_seconds=0.02),
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
            max_viewers=1,
        )
        held = mgr.acquire_viewer("existing")
        srv = LoopbackLiveViewServer(mgr, before_acquire=wake_mock)
        await srv.start()
        try:
            status, _head, _body = await _http_get_raw(srv.stream_source())
            self.assertEqual(status, 503)
            wake_mock.assert_not_awaited()
        finally:
            held.close()
            await srv.close()
            mgr.teardown_now()

    async def test_stills_path_never_calls_wake_orchestrator(self) -> None:
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = False
        coord.power_state = CameraPowerState.SLEEPING
        coord.async_ensure_awake = AsyncMock()
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        with patch.dict(sys.modules, stubs):
            data = await cam.async_camera_image()
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(cam.content_type, "image/png")
        coord.async_ensure_awake.assert_not_awaited()

    async def test_liveview_sleeping_opt_in_off_returns_503_zero_calls(self) -> None:
        probe_calls = 0

        def _probe(*_a, **_kw) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            return True

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        const_mod, coord_mod, _btn, cam_mod, stubs = _load_stack(
            fake_store=fake_store, fake_session_probe=_probe
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4TESTVUID",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: False},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4TESTVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = False
        coord.power_state = CameraPowerState.SLEEPING
        cam = cam_mod.OkamP2PSnapshotCamera(
            coord, entry.entry_id, "ptz_main", "Main stream", ffmpeg_path="/usr/bin/ffmpeg"
        )
        cam.hass = hass
        source_created = 0

        def _make_src():
            nonlocal source_created
            source_created += 1
            return _DelayedFakeSource()

        mgr = LiveViewSessionManager(
            _make_src,
            ffmpeg_path="/usr/bin/ffmpeg",
            resolve_ffmpeg=False,
            popen_factory=_FakeMuxer,
        )
        cam._liveview_manager = mgr
        cam._liveview_server = LoopbackLiveViewServer(
            mgr, before_acquire=cam._async_before_liveview_acquire
        )
        with patch.dict(sys.modules, stubs):
            url = await cam.stream_source()
            status, _head, body = await _http_get_raw(url)
        self.assertEqual(status, 503)
        self.assertEqual(body, b"")
        self.assertEqual(source_created, 0)
        self.assertEqual(probe_calls, 0)
        fake_store.async_get_wake_credentials.assert_not_awaited()
        await cam.async_will_remove_from_hass()


if __name__ == "__main__":
    unittest.main()
