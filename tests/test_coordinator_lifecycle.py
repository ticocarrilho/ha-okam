"""Unit tests for unload transactions, coordinator close/gate, panel cache, and PPPP fallback."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.cipher import P2PCipher  # noqa: E402
from okam.session import Credentials, OkamSession, SessionConfig  # noqa: E402


def _load_coordinator_module():
    """Import coordinator.py with lightweight HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_exc = types.ModuleType("homeassistant.exceptions")

    class _HAError(Exception):
        pass

    ha_exc.HomeAssistantError = _HAError
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_call_later = MagicMock()
    ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _UpdateFailed(Exception):
        pass

    class _FakeDUC:
        def __init__(self, hass, logger, *, config_entry=None, name="", update_interval=None):
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.data = None

        def __class_getitem__(cls, _item):
            return cls

    ha_uc.DataUpdateCoordinator = _FakeDUC
    ha_uc.UpdateFailed = _UpdateFailed

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(COMPONENT_DIR)]

    stubs = {
        "homeassistant": ha,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.update_coordinator": ha_uc,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
    }
    spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local.coordinator",
        COMPONENT_DIR / "coordinator.py",
    )
    assert spec and spec.loader
    with patch.dict(sys.modules, stubs):
        mod = importlib.util.module_from_spec(spec)
        stubs["custom_components.okam_local.coordinator"] = mod
        sys.modules["custom_components.okam_local.coordinator"] = mod
        spec.loader.exec_module(mod)
    return mod, _HAError, _UpdateFailed


def _load_init_module(panel_custom_mod=None):
    """Import custom_components.okam_local.__init__ with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})

    class _StaticPathConfig:
        def __init__(self, url_path: str, path: str, cache_headers: bool = True) -> None:
            self.url_path = url_path
            self.path = path
            self.cache_headers = cache_headers

    ha_http.StaticPathConfig = _StaticPathConfig
    if panel_custom_mod is not None:
        ha_comp.panel_custom = panel_custom_mod

    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
    ha_ce.ConfigEntry = object
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.Platform = types.SimpleNamespace(
        CAMERA="camera",
        LIGHT="light",
        NUMBER="number",
        SWITCH="switch",
        SELECT="select",
        TEXT="text",
        BUTTON="button",
        SENSOR="sensor",
        BINARY_SENSOR="binary_sensor",
        IMAGE="image",
    )
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.ServiceCall = object
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = Exception
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_cv.make_entity_service_schema = lambda s: s
    ha_cv.boolean = bool
    ha_cv.string = str
    ha_df = types.ModuleType("homeassistant.helpers.discovery_flow")
    ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_track_time_interval = MagicMock()

    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.web = MagicMock()
    vol_mod = types.ModuleType("voluptuous")
    vol_mod.Required = lambda x: x
    vol_mod.Optional = lambda x, default=None: x
    vol_mod.In = lambda x: x
    vol_mod.All = lambda *a: a
    vol_mod.Coerce = lambda x: x
    vol_mod.Range = lambda **kw: kw
    vol_mod.Length = lambda **kw: kw

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(COMPONENT_DIR)]
    const_spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local.const", COMPONENT_DIR / "const.py"
    )
    assert const_spec and const_spec.loader
    const_mod = importlib.util.module_from_spec(const_spec)
    const_spec.loader.exec_module(const_mod)

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object
    ld_mod = types.ModuleType("custom_components.okam_local.local_detection")
    ld_mod.LocalDetectionManager = object
    okam_pkg = types.ModuleType("custom_components.okam_local.okam")
    okam_pkg.__path__ = [str(COMPONENT_DIR / "okam")]
    disc_mod = types.ModuleType("custom_components.okam_local.okam.discovery")
    disc_mod.discover = MagicMock(return_value=[])
    disc_mod.discover_pppp_with_fingerprints = MagicMock(return_value=([], {}))
    disc_mod.discover_pppp_with_details = MagicMock(return_value=([], {}, {}))
    disc_mod.discover_hlp2p = MagicMock(return_value={})
    disc_mod.format_pppp_fingerprint_key = lambda fp: fp or ""
    disc_mod.merge_discovery_with_fingerprints = lambda p, h, f=None: ([], {}, {})
    disc_mod.filter_unconfigured_with_fingerprints = lambda *a, **kw: ([], {}, {})
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32
    cipher_mod = types.ModuleType("custom_components.okam_local.okam.cipher")
    cipher_mod.DEFAULT_P2P_KEY = "vstarcam2019"
    cipher_mod.normalize_p2p_key = lambda k: (k or "").strip() or "vstarcam2019"
    sess_mod = types.ModuleType("custom_components.okam_local.okam.session")
    sess_mod.Credentials = object

    stubs = {
        "aiohttp": aiohttp_mod,
        "voluptuous": vol_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.http": ha_http,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.config_validation": ha_cv,
        "homeassistant.helpers.discovery_flow": ha_df,
        "homeassistant.helpers.entity_registry": ha_er,
        "homeassistant.helpers.event": ha_event,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.const": const_mod,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.local_detection": ld_mod,
        "custom_components.okam_local.okam": okam_pkg,
        "custom_components.okam_local.okam.cipher": cipher_mod,
        "custom_components.okam_local.okam.discovery": disc_mod,
        "custom_components.okam_local.okam.nvr": nvr_mod,
        "custom_components.okam_local.okam.session": sess_mod,
    }
    if panel_custom_mod is not None:
        stubs["homeassistant.components.panel_custom"] = panel_custom_mod

    spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local",
        COMPONENT_DIR / "__init__.py",
        submodule_search_locations=[str(COMPONENT_DIR)],
    )
    assert spec and spec.loader
    with patch.dict(sys.modules, stubs):
        mod = importlib.util.module_from_spec(spec)
        stubs["custom_components.okam_local"] = mod
        spec.loader.exec_module(mod)
    return mod, stubs


class TestUnloadAndSetupCleanup(unittest.IsolatedAsyncioTestCase):
    async def test_unload_returns_false_keeps_detection_manager_and_task_intact(self) -> None:
        mod, _ = _load_init_module()
        mgr = types.SimpleNamespace(async_stop=AsyncMock())
        pending_task = asyncio.create_task(asyncio.sleep(10))
        self.addCleanup(pending_task.cancel)
        coord = types.SimpleNamespace(
            platforms=["camera"],
            detection_manager=mgr,
            detection_start_task=pending_task,
            close=MagicMock(),
        )
        entry = types.SimpleNamespace(runtime_data=coord)
        hass = types.SimpleNamespace(
            config_entries=types.SimpleNamespace(
                async_unload_platforms=AsyncMock(return_value=False)
            ),
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
        )

        ok = await mod.async_unload_entry(hass, entry)

        self.assertFalse(ok)
        self.assertIs(coord.detection_manager, mgr)
        self.assertIs(coord.detection_start_task, pending_task)
        self.assertFalse(pending_task.done())
        mgr.async_stop.assert_not_awaited()
        coord.close.assert_not_called()

    async def test_unload_returns_true_stops_manager_cancels_task_and_closes(self) -> None:
        mod, _ = _load_init_module()
        mgr = types.SimpleNamespace(async_stop=AsyncMock())
        pending_task = asyncio.create_task(asyncio.sleep(10))
        coord = types.SimpleNamespace(
            platforms=["camera"],
            detection_manager=mgr,
            detection_start_task=pending_task,
            close=MagicMock(),
        )
        entry = types.SimpleNamespace(runtime_data=coord)
        hass = types.SimpleNamespace(
            config_entries=types.SimpleNamespace(
                async_unload_platforms=AsyncMock(return_value=True)
            ),
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
        )

        ok = await mod.async_unload_entry(hass, entry)

        self.assertTrue(ok)
        self.assertIsNone(coord.detection_manager)
        self.assertIsNone(coord.detection_start_task)
        self.assertTrue(pending_task.cancelled())
        mgr.async_stop.assert_awaited_once()
        coord.close.assert_called_once()

    async def test_setup_failure_after_first_refresh_cleans_up(self) -> None:
        await self._check_setup_failure(False)

    async def test_failure_after_forwarding_unloads_platforms(self):
        await self._check_setup_failure(True)

    async def _check_setup_failure(self, forwarded):
        mod, _ = _load_init_module()
        mgr_instance = types.SimpleNamespace(
            async_stop=AsyncMock(),
            on_coordinator_update=MagicMock(),
            mark_starting=MagicMock(side_effect=RuntimeError("platform boom")),
        )
        coord = types.SimpleNamespace(
            is_coexist=False,
            platforms=[],
            detection_manager=None,
            detection_start_task=None,
            async_config_entry_first_refresh=AsyncMock(),
            async_add_listener=MagicMock(return_value=lambda: None),
            close=MagicMock(),
        )
        entry = types.SimpleNamespace(
            entry_id="fail-after-refresh",
            data={"host": "192.0.2.30", "owner_password": "pw", "user_id": "1", "vuid": "V1"},
            options={"local_detection": True},
            async_on_unload=MagicMock(),
            add_update_listener=MagicMock(return_value=lambda: None),
        )
        fake_reg = types.SimpleNamespace(async_remove=MagicMock())
        hass = types.SimpleNamespace(
            data={},
            config_entries=types.SimpleNamespace(
                async_entries=lambda _d: [],
                async_forward_entry_setups=AsyncMock(
                    side_effect=None if forwarded else RuntimeError("platform boom")
                ),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
        )
        with (
            patch.object(mod, "Credentials", side_effect=lambda **kw: types.SimpleNamespace(**kw)),
            patch.object(mod, "OkamCoordinator", return_value=coord),
            patch.object(mod, "LocalDetectionManager", return_value=mgr_instance),
            patch.object(mod.er, "async_get", return_value=fake_reg, create=True),
            patch.object(mod.er, "async_entries_for_config_entry", return_value=[], create=True),
        ):
            with self.assertRaisesRegex(RuntimeError, "platform boom"):
                await mod.async_setup_entry(hass, entry)

        args = hass.config_entries.async_forward_entry_setups.await_args.args
        hass.config_entries.async_unload_platforms.assert_awaited_once_with(*args)
        self.assertEqual(coord.platforms, [])
        self.assertIsNone(coord.detection_manager)
        mgr_instance.async_stop.assert_awaited_once()
        coord.close.assert_called_once()

    async def test_setup_failure_during_first_refresh_closes_coordinator(self) -> None:
        mod, _ = _load_init_module()
        coord = types.SimpleNamespace(
            is_coexist=False,
            platforms=[],
            detection_manager=None,
            detection_start_task=None,
            async_config_entry_first_refresh=AsyncMock(side_effect=RuntimeError("unreachable")),
            close=MagicMock(),
        )
        entry = types.SimpleNamespace(
            entry_id="fail-first-refresh",
            data={"host": "192.0.2.31", "owner_password": "pw", "user_id": "1", "vuid": "V2"},
            options={},
            async_on_unload=MagicMock(),
            add_update_listener=MagicMock(return_value=lambda: None),
        )
        hass = types.SimpleNamespace(
            data={},
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
        )
        with (
            patch.object(mod, "Credentials", side_effect=lambda **kw: types.SimpleNamespace(**kw)),
            patch.object(mod, "OkamCoordinator", return_value=coord),
        ):
            with self.assertRaisesRegex(RuntimeError, "unreachable"):
                await mod.async_setup_entry(hass, entry)

        coord.close.assert_called_once()

    async def test_panel_js_check_runs_in_executor_once_and_caches(self) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock(
            side_effect=[RuntimeError("transient"), None]
        )
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)
        exec_calls: list = []

        async def _run_exec(fn, *args):
            exec_calls.append(fn)
            return fn(*args)

        http = types.SimpleNamespace(async_register_static_paths=AsyncMock())
        hass = types.SimpleNamespace(
            data={},
            http=http,
            config_entries=types.SimpleNamespace(
                async_entries=lambda _d: [types.SimpleNamespace(options={"sidebar_panel": True})]
            ),
            async_add_executor_job=_run_exec,
        )
        with (
            patch.dict(sys.modules, stubs),
            patch.object(mod._LOGGER, "warning"),
        ):
            first = await mod.async_register_sidebar_panel(hass)
            second = await mod.async_register_sidebar_panel(hass)

        self.assertFalse(first)
        self.assertTrue(second)
        self.assertEqual(len(exec_calls), 1)
        self.assertEqual(exec_calls[0], mod.PANEL_JS_PATH.is_file)


class TestCoordinatorClosedAndGate(unittest.IsolatedAsyncioTestCase):
    async def test_direct_stop_and_service_move_isolate_nudges(self):
        from test_ptz_button import _load_button_module

        mod, error, _ = _load_coordinator_module()
        buttons = _load_button_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="ptz", data={}, options={}),
            Credentials(host="192.0.2.40", owner_password="pw", user_id=""),
        )
        coord._onvif = MagicMock()
        btn = buttons.OkamPTZMove(coord, "ptz", "up")
        started, release = asyncio.Event(), asyncio.Event()
        events = []

        async def stop():
            started.set()
            await release.wait()
            events.append("stop")

        coord._send_onvif_stop = stop
        coord.async_onvif_move = AsyncMock(side_effect=lambda *a, **kw: events.append("move"))
        pending = asyncio.create_task(coord.async_onvif_stop())
        await asyncio.wait_for(started.wait(), 1)
        await btn.async_press()
        self.assertFalse(events)
        release.set()
        await pending
        with patch.object(buttons, "PTZ_NUDGE_HOLD", 0):
            await btn.async_press()
        self.assertEqual(events, ["stop", "move", "stop", "stop"])

        started.clear()
        release.clear()

        async def move(*args, **kwargs):
            started.set()
            await release.wait()
            events.append("service move")

        coord.async_onvif_move = move
        coord._send_onvif_stop = AsyncMock(side_effect=lambda: events.append("service stop"))
        service = asyncio.create_task(coord.async_ptz_service_move("up", 5, False))
        await asyncio.wait_for(started.wait(), 1)
        with self.assertRaises(error):
            await coord.async_ptz_service_move("left", 5, False)
        await btn.async_press()
        await coord.async_ptz_service_stop("up")
        release.set()
        await service
        self.assertEqual(events[-3:], ["service stop", "service move", "service stop"])

    async def test_pending_stop_blocks_motor_buttons_switch_and_services(self):
        from test_image_and_ai_controls import _load_platform
        from test_ptz_button import _load_button_module

        mod, error, _ = _load_coordinator_module()
        buttons = _load_button_module()
        with patch.dict(sys.modules, {"homeassistant.components.switch": types.SimpleNamespace(
            SwitchDeviceClass=types.SimpleNamespace(SWITCH="switch"), SwitchEntity=object
        )}):
            switches = _load_platform("switch", "switch.py")
        integration, _ = _load_init_module()
        handlers = {}
        hass = types.SimpleNamespace(
            async_add_executor_job=asyncio.to_thread,
            async_create_task=lambda coro: coro.close(),
            services=types.SimpleNamespace(async_register=lambda domain, name, fn, **kw:
                                           handlers.update({name: fn})),
        )
        coord = mod.OkamCoordinator(
            hass, types.SimpleNamespace(entry_id="ptz", data={}, options={}),
            Credentials(host="192.0.2.40", owner_password="pw", user_id="1"),
        )
        coord.run = MagicMock()
        release = asyncio.Event()
        coord._send_onvif_stop = AsyncMock(side_effect=release.wait)
        pending = asyncio.create_task(coord.async_onvif_stop())
        duplicate = asyncio.create_task(coord.async_onvif_stop())
        await asyncio.sleep(0)
        preset = buttons.OkamPreset(coord, "ptz", 1)
        patrol = switches.OkamPatrolSwitch(coord, "ptz", "horizontal")
        with self.assertRaises(error):
            await preset.async_press()
        with self.assertRaises(error):
            await patrol.async_turn_on()
        with (
            patch.object(integration, "ensure_qr_view"),
            patch.object(integration, "async_register_sidebar_panel"),
            patch.object(integration, "async_track_time_interval"),
            patch.object(integration, "_coordinator_for", return_value=coord),
        ):
            await integration.async_setup(hass, {})
            data = {"preset": 1, "axis": "horizontal", "enable": True, "direction": "up"}
            for name in ("preset_goto", "patrol", "center"):
                with self.assertRaises(error):
                    await handlers[name](types.SimpleNamespace(service=name, data=data))
            coord.run.assert_not_called()
            await handlers["ptz_stop"](types.SimpleNamespace(data=data))
            data["enable"] = False
            await handlers["patrol"](types.SimpleNamespace(data=data))
        release.set()
        await asyncio.gather(pending, duplicate)
        coord._send_onvif_stop.assert_awaited_once()
        await preset.async_press()
        self.assertEqual(coord.run.call_count, 3)

    async def test_stop_ownership_deadline_and_emergency_lane(self):
        mod, error, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="ptz", data={}, options={}),
            Credentials(host="192.0.2.40", owner_password="pw", user_id="1"),
        )
        release = threading.Event()
        coord._onvif = MagicMock()
        coord._onvif.stop.side_effect = lambda _timeout=None: release.wait(2)
        coord.run = MagicMock()
        with patch.object(mod, "PTZ_STOP_TIMEOUT", 0.02), self.assertLogs(mod._LOGGER, "WARNING"):
            with self.assertRaises(error):
                await coord.async_onvif_stop()
        self.assertTrue(coord.ptz_stuck)
        with self.assertRaises(error):
            await coord.async_ptz_service_move("up", 3, False)
        async with coord._get_async_gate():
            await asyncio.wait_for(coord.async_ptz_service_stop("up"), 0.5)
        coord.run.assert_called_once()
        self.assertTrue(coord.ptz_stops)
        release.set()
        await asyncio.gather(*coord.ptz_stops)
        self.assertFalse(coord.ptz_stuck)
        await coord.async_ptz_service_move("up", 3, False)
        self.assertEqual(coord.run.call_count, 2)

    async def test_timestamp_survives_stale_poll(self):
        mod, *_ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="timestamp", data={}, options={}),
            Credentials(host="192.0.2.40", owner_password="pw", user_id="1"),
        )
        coord.async_set_updated_data = MagicMock()
        coord.run = MagicMock()
        stale = mod.OkamData(camera_params={"OSDEnable": "0"})
        original = coord._admit

        async def interleave(gate, operation):
            coord._admit = original
            await coord.async_set_timestamp(True)
            return stale

        coord._admit = interleave
        self.assertEqual((await coord._async_update_data()).camera_params["OSDEnable"], "1")

    async def test_stale_poll_between_partial_osd_writes(self):
        mod, *_ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="osd", data={}, options={}),
            Credentials(host="192.0.2.40", owner_password="pw", user_id="1"),
        )
        coord.async_set_updated_data = MagicMock()
        coord.data.osd = mod.OsdConfig()
        captured, resume = threading.Event(), threading.Event()

        def poll():
            snapshot = mod.OkamData(osd=coord.data.osd)
            captured.set()
            resume.wait(2)
            return snapshot

        with patch.object(mod, "OkamNvrClient"), patch.object(coord, "_poll", poll):
            pending = asyncio.create_task(coord._async_update_data())
            self.assertTrue(await asyncio.to_thread(captured.wait, 1))
            await coord.async_set_osd(text="Door")
            resume.set()
            coord.data = await pending
            result = await coord.async_set_osd(show_date=False)
            self.assertEqual(result.alias, "Door")
            self.assertFalse(result.date_enable)

    async def test_closed_coordinator_never_reopens_session_under_race(self) -> None:
        coord_mod, ha_err, update_failed = _load_coordinator_module()
        loop = asyncio.get_running_loop()
        pool = ThreadPoolExecutor(max_workers=4)
        self.addCleanup(pool.shutdown, wait=True)

        async def _run_exec(fn, *args):
            return await loop.run_in_executor(pool, fn, *args)

        hass = types.SimpleNamespace(async_add_executor_job=_run_exec)
        creds = Credentials(host="192.0.2.40", owner_password="pw", user_id="1")
        entry = types.SimpleNamespace(entry_id="race-1", data={}, options={})
        coord = coord_mod.OkamCoordinator(hass, entry, creds)

        in_first_call = threading.Event()
        release_first = threading.Event()
        session_enters = 0
        session_exits = 0

        class _FakeSession:
            def __init__(self, *_a, **_kw) -> None:
                pass

            def __enter__(self):
                nonlocal session_enters
                session_enters += 1
                return self

            def __exit__(self, *_a):
                nonlocal session_exits
                session_exits += 1

        def _slow_first(_client, _session):
            in_first_call.set()
            release_first.wait(timeout=2.0)
            return "first-ok"

        with patch.object(coord_mod, "OkamSession", _FakeSession):
            t1 = pool.submit(coord.run_returning, _slow_first)
            self.assertTrue(in_first_call.wait(timeout=2.0))
            # Start close() while t1 holds _lock, then queue another executor call behind _lock
            t_close = pool.submit(coord.close)
            time.sleep(0.05)
            t_queued = pool.submit(coord.run_returning, lambda _c, _s: "should-not-run")
            time.sleep(0.05)
            release_first.set()

            self.assertEqual(t1.result(timeout=2.0), "first-ok")
            t_close.result(timeout=2.0)
            with self.assertRaises(coord_mod.OkamError):
                t_queued.result(timeout=2.0)

            self.assertTrue(coord.closed)
            self.assertEqual(session_enters, 1)
            self.assertEqual(session_exits, 1)

            # Subsequent async calls fail before opening any session
            with self.assertRaises(update_failed):
                await coord._async_update_data()
            with self.assertRaises(coord_mod.OkamError):
                await coord.async_call(lambda _c, _s: "nope")
            with self.assertRaises(ha_err):
                await coord.async_command(lambda _c, _s: None)
            self.assertEqual(session_enters, 1)
            coord._onvif = MagicMock()
            with self.assertRaises(ha_err):
                await coord.async_onvif_move("up")
            with self.assertRaises(ha_err):
                await coord.async_set_osd(text="closed")
            coord._onvif.move.assert_not_called()
            await coord.async_onvif_stop()
            coord._onvif.stop.assert_called_once()

    async def test_async_gate_prevents_waiters_from_consuming_executor_workers(self) -> None:
        coord_mod, _ha_err, _update_failed = _load_coordinator_module()
        active_exec = 0
        peak_exec = 0
        order: list[str] = []
        poll_started = asyncio.Event()
        pool = ThreadPoolExecutor(max_workers=4)
        self.addCleanup(pool.shutdown, wait=True)
        loop = asyncio.get_running_loop()
        release_thread_evt = threading.Event()

        async def _run_exec(fn, *args):
            nonlocal active_exec, peak_exec
            active_exec += 1
            peak_exec = max(peak_exec, active_exec)
            try:
                return await loop.run_in_executor(pool, fn, *args)
            finally:
                active_exec -= 1

        hass = types.SimpleNamespace(async_add_executor_job=_run_exec)
        creds = Credentials(host="192.0.2.41", owner_password="pw", user_id="1")
        entry = types.SimpleNamespace(entry_id="gate-1", data={}, options={})
        coord = coord_mod.OkamCoordinator(hass, entry, creds)

        def _fake_fill(data):
            order.append("poll-start")
            loop.call_soon_threadsafe(poll_started.set)
            release_thread_evt.wait(timeout=2.0)
            data.status = {"ok": "1"}
            order.append("poll-end")

        class _FakeSession:
            def __init__(self, *_a, **_kw) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                pass

        with (
            patch.object(coord_mod, "OkamSession", _FakeSession),
            patch.object(coord, "_fill_poll", side_effect=_fake_fill),
        ):
            poll_task = asyncio.create_task(coord._async_update_data())
            await asyncio.wait_for(poll_started.wait(), timeout=2.0)
            waiters = [
                asyncio.create_task(
                    coord.async_command(lambda _c, _s, i=i: order.append(f"cmd-{i}"))
                )
                for i in range(4)
            ]
            await asyncio.sleep(0)
            waiters[1].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiters.pop(1)
            poll_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await poll_task
            # Let waiters reach the async gate
            await asyncio.sleep(0.05)
            # Only the poll itself may occupy an executor worker
            self.assertEqual(active_exec, 1)
            self.assertEqual(peak_exec, 1)
            release_thread_evt.set()
            await asyncio.gather(*waiters)

        self.assertEqual(peak_exec, 1)
        self.assertEqual(order, ["poll-start", "poll-end", "cmd-0", "cmd-2", "cmd-3"])


class TestPpppMonotonicFallback(unittest.TestCase):
    def test_fallback_activates_by_monotonic_time_under_continuous_noise(self) -> None:
        cam_cipher = P2PCipher("veepai2024")
        probe_2019 = P2PCipher("vstarcam2019").encrypt(b"\xf1\x30\x00\x00")
        probe_2024 = cam_cipher.encrypt(b"\xf1\x30\x00\x00")
        peer = ("192.0.2.60", 41234)
        noise = b"\xaa\xbb\xcc\xdd"
        body = (b"\x00\x00\x01\x02\x03\x04V240").ljust(16, b"\x00")[:16]
        reply_2024 = cam_cipher.encrypt(b"\xf1\x41\x00\x14SYNT" + body)
        sent: list[bytes] = []
        rx: list[tuple[bytes, tuple[str, int]]] = []

        class _NoisySock:
            def settimeout(self, _t):
                pass

            def sendto(self, data, _addr):
                sent.append(data)
                if data == probe_2024:
                    rx.append((reply_2024, peer))
                return len(data)

            def recvfrom(self, _n):
                if rx:
                    return rx.pop(0)
                # Return noise without EVER raising TimeoutError
                time.sleep(0.02)
                return noise, ("192.0.2.99", 55555)

            def close(self):
                pass

        creds = Credentials(host="192.0.2.60", owner_password="pw", user_id="1")
        cfg = SessionConfig(discovery_timeout=1.0, request_timeout=0.5, grace_window=0.05)
        with patch("okam.session.socket.socket", return_value=_NoisySock()):
            with OkamSession(creds, cfg) as session:
                self.assertEqual(session.p2p_key, "veepai2024")

        self.assertEqual(sent[0], probe_2019)
        self.assertIn(probe_2024, sent)


if __name__ == "__main__":
    unittest.main()


def test_onvif_connect_and_receive_timeout():
    from okam import onvif

    with patch.object(onvif.http.client, "HTTPConnection") as factory:
        conn = factory.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"ok"
        assert onvif._soap_post("camera.invalid", "/", "", "", "", timeout=0.3) == (200, "ok")
        factory.assert_called_once_with("camera.invalid", onvif.ONVIF_PORT, timeout=0.3)
        conn.connect.assert_called_once()
        assert conn.sock.settimeout.call_count >= 1
        for call in conn.sock.settimeout.call_args_list:
            remaining = call.args[0]
            assert 0 < remaining <= 0.3
        conn.close.assert_called_once()


def test_onvif_sock_none_and_shared_deadline():
    from okam import onvif

    # conn.sock being None must not raise AttributeError.
    with patch.object(onvif.http.client, "HTTPConnection") as factory:
        conn = factory.return_value
        conn.sock = None
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"ok"
        assert onvif._soap_post("camera.invalid", "/", "", "", "", timeout=0.3) == (200, "ok")

    # Watchdog deadline starts before connect(), shrinking remaining time after slow connect.
    clock = [100.0]

    def _monotonic():
        return clock[0]

    with (
        patch.object(onvif.time, "monotonic", side_effect=_monotonic),
        patch.object(onvif.http.client, "HTTPConnection") as factory,
    ):
        conn = factory.return_value
        conn.connect.side_effect = lambda: clock.__setitem__(0, 100.25)
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b"ok"
        assert onvif._soap_post("camera.invalid", "/", "", "", "", timeout=0.5) == (200, "ok")
        first_timeout = conn.sock.settimeout.call_args_list[0].args[0]
        assert 0.2 <= first_timeout <= 0.26

    # OnvifPtzClient.stop(timeout=...) shares one outer deadline across profile + stop.
    seen_timeouts: list[float] = []
    clock2 = [200.0]

    def _fake_soap_post(_host, path, _body, _user, _pwd, _port, timeout=4.0):
        seen_timeouts.append(timeout)
        clock2[0] += 0.6
        if "media" in path:
            return 200, '<Profiles token="Profile_1"/>'
        return 200, "<StopResponse/>"

    client = onvif.OnvifPtzClient("camera.invalid", "pw")
    with (
        patch.object(onvif.time, "monotonic", side_effect=lambda: clock2[0]),
        patch.object(onvif, "_soap_post", side_effect=_fake_soap_post),
    ):
        assert client.stop(timeout=1.0) is True
    assert len(seen_timeouts) == 2
    assert abs(seen_timeouts[0] - 1.0) < 1e-6
    assert abs(seen_timeouts[1] - 0.4) < 1e-6


class TestSessionDeadline(unittest.IsolatedAsyncioTestCase):
    async def test_stop_aborts_socket_and_keeps_ownership_until_worker_returns(self):
        mod, error, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="deadline", data={}, options={}),
            Credentials(host="camera.invalid", owner_password="pw", user_id="1"),
        )
        interrupted, release = threading.Event(), threading.Event()
        first, next_session = MagicMock(), MagicMock()
        first.abort.side_effect = interrupted.set

        def blocked(client, session):
            release.wait(2)

        with (
            patch.object(mod, "OkamSession", side_effect=[first, next_session]),
            patch.object(mod, "PTZ_STOP_TIMEOUT", 0.04),
            self.assertLogs(mod._LOGGER, "WARNING") as logs,
        ):
            start = time.monotonic()
            with self.assertRaises(error):
                await coord.async_p2p_stop(blocked)
            self.assertTrue(await asyncio.to_thread(interrupted.wait, 0.5))
            self.assertLess(time.monotonic() - start, 0.6)
            self.assertTrue(coord.session_stuck)
            self.assertTrue(coord._emergency_gate.locked())
            release.set()
            await asyncio.gather(*coord.ptz_stops, return_exceptions=True)
            self.assertFalse(coord.session_stuck)
            self.assertFalse(coord._emergency_gate.locked())
            self.assertIsNone(coord._session)
            self.assertIs(await coord.async_call(lambda c, s: s), next_session)
            self.assertTrue(any("session stuck" in msg for msg in logs.output))
            coord.close()

    async def test_emergency_stop_aborts_session_when_slow_poll_holds_lock(self):
        mod, error, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="slow-poll-lock", data={}, options={}),
            Credentials(host="camera.invalid", owner_password="pw", user_id="1"),
        )
        poll_in_session = threading.Event()
        aborted = threading.Event()
        release_poll = threading.Event()
        poll_calls: list[str] = []
        poll_session, next_session = MagicMock(), MagicMock()
        poll_session.abort.side_effect = aborted.set

        def _slow_status(_session):
            poll_calls.append("status")
            poll_in_session.set()
            release_poll.wait(2.0)
            raise mod.OkamError("socket aborted")

        def _should_not_run(_session):
            poll_calls.append("camera_params")
            return {}

        coord.client.get_status = _slow_status
        coord.client.get_camera_params = _should_not_run

        with (
            patch.object(mod, "OkamSession", side_effect=[poll_session, next_session]),
            patch.object(mod, "PTZ_STOP_TIMEOUT", 0.05),
            self.assertLogs(mod._LOGGER, "WARNING") as logs,
        ):
            poll_task = asyncio.create_task(coord._async_update_data())
            self.assertTrue(await asyncio.to_thread(poll_in_session.wait, 1.0))

            start = time.monotonic()
            with self.assertRaises(error):
                await coord.async_p2p_stop(lambda _c, _s: None)
            self.assertLess(time.monotonic() - start, 0.5)
            self.assertTrue(await asyncio.to_thread(aborted.wait, 0.5))
            self.assertTrue(coord.session_stuck)
            self.assertTrue(coord._emergency_gate.locked())
            self.assertTrue(coord.ptz_stuck)

            release_poll.set()
            with self.assertRaises(Exception):
                await poll_task
            await asyncio.gather(*coord.ptz_stops, return_exceptions=True)

            # Poll must not continue to subsequent CGIs after abort.
            self.assertEqual(poll_calls, ["status"])
            self.assertFalse(coord.session_stuck)
            self.assertFalse(coord._emergency_gate.locked())
            self.assertFalse(coord.ptz_stuck)
            self.assertIsNone(coord._session)
            self.assertIs(await coord.async_call(lambda _c, s: s), next_session)
            self.assertTrue(
                any(
                    "session stuck" in msg or "PTZ stop timed out" in msg
                    for msg in logs.output
                )
            )
            coord.close()

    async def test_close_aborts_active_session_when_slow_poll_holds_lock(self):
        mod, _, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="close-abort", data={}, options={}),
            Credentials(host="camera.invalid", owner_password="pw", user_id="1"),
        )
        in_session = threading.Event()
        unblock = threading.Event()
        session = MagicMock()
        session.abort.side_effect = unblock.set

        def _slow_status(_s):
            in_session.set()
            unblock.wait(2.0)
            raise mod.OkamError("aborted")

        coord.client.get_status = _slow_status
        with patch.object(mod, "OkamSession", return_value=session):
            poll_task = asyncio.create_task(coord._async_update_data())
            self.assertTrue(await asyncio.to_thread(in_session.wait, 1.0))
            start = time.monotonic()
            await asyncio.to_thread(coord.close)
            self.assertLess(time.monotonic() - start, 0.5)
            session.abort.assert_called_once()
            with self.assertRaises(Exception):
                await poll_task
            self.assertIsNone(coord._session)

    async def test_onvif_stop_passes_ptz_stop_timeout(self):
        mod, _, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="onvif-stop", data={}, options={}),
            Credentials(host="camera.invalid", owner_password="pw", user_id=""),
        )
        fake_onvif = MagicMock()
        fake_onvif.stop.return_value = True
        coord._onvif = fake_onvif
        await coord.async_onvif_stop()
        fake_onvif.stop.assert_called_once_with(mod.PTZ_STOP_TIMEOUT)
        coord.close()

    async def test_fill_poll_single_outer_deadline_stops_remaining_cgis(self):
        mod, _, _ = _load_coordinator_module()
        coord = mod.OkamCoordinator(
            types.SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            types.SimpleNamespace(entry_id="poll-deadline", data={}, options={}),
            Credentials(host="camera.invalid", owner_password="pw", user_id="1"),
        )
        calls: list[str] = []
        session = MagicMock()
        aborted = threading.Event()
        session.abort.side_effect = aborted.set

        def _status(_s):
            calls.append("status")
            time.sleep(0.03)
            return types.SimpleNamespace(raw={"haveMotor": "1", "haveWifi": "1"})

        def _params(_s):
            calls.append("camera_params")
            aborted.wait(1.0)
            raise mod.OkamError("aborted")

        def _light(_s):
            calls.append("light_state")
            return types.SimpleNamespace(on=False, siren_status="0")

        coord.client.get_status = _status
        coord.client.get_camera_params = _params
        coord.client.light_state = _light

        with (
            patch.object(mod, "OkamSession", return_value=session),
            patch.object(mod, "_SESSION_OPERATION_TIMEOUT", 0.06),
            self.assertLogs(mod._LOGGER, "WARNING"),
        ):
            start = time.monotonic()
            with self.assertRaises(Exception):
                await coord._async_update_data()
            self.assertLess(time.monotonic() - start, 0.5)
        self.assertEqual(calls, ["status", "camera_params"])
        self.assertIsNone(coord._session)
        coord.close()

    def test_abort_closes_both_transport_variants(self):
        session = OkamSession(Credentials(host="camera.invalid", owner_password="", user_id=""))
        session.sock = MagicMock()
        session.abort()
        session.sock.close.assert_called_once()
        session._hlp2p = MagicMock()
        session.abort()
        session._hlp2p.sock.close.assert_called_once()
