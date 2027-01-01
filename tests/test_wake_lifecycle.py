"""Offline unit tests for low-power / wake integration behavior.

Covers:
- Low-power & no-RTSP persistence on successful poll and preservation across
  credential updates (_save_credentials).
- Boot while asleep: persisted low-power entry degrades gracefully on
  ConfigEntryNotReady into SLEEPING state; mains entries still raise.
- is_no_rtsp_camera falls back to persisted flags only when status is empty.
- Availability semantics: OkamEntity and OkamP2PSnapshotCamera stay available
  while sleeping/waking for low-power cameras (allow_wake=False unchanged),
  mark unreachable states and mains offline unavailable, and keep HLP2P off.
- Battery-friendly polling: single short probe (retries=1, discovery_timeout=2s)
  after failed poll on low-power cameras; awake/mains unchanged; TCP-9001
  get_osd() skipped on no-RTSP / low-power heavy polls.
- Wake refresh hook: drops dead session, resets interval to base, runs a
  light poll first (get_status only), then keeps heavy-poll cadence sane.
- OkamWakeCamera button: visible only for persisted low-power entries;
  available while sleeping and when disabled; opt-in disabled raises clear
  error with zero traffic even with env keys set; enabled calls get_status +
  wake with stored VUID only and triggers wake refresh on cloud_awake;
  refuses POWERED_OFF / LOW_BATTERY_OFF / OFFLINE without calling wake().
- Options flow exposes wake_enabled under Advanced for low-power entries only.
- Diagnostics exports sanitized wake counters without DID, IP, or keys.
"""

from __future__ import annotations

import asyncio
import datetime
import importlib.util
import json
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.session import Credentials  # noqa: E402
from okam.snapshot_cache import CameraPowerState  # noqa: E402
from okam.wake import WakeCredentials, WakeState  # noqa: E402


class _FakeHomeAssistantError(Exception):
    pass


class _FakeConfigEntryNotReady(Exception):
    pass


class _FakeUpdateFailed(Exception):
    pass


def _make_entry(
    *,
    entry_id: str = "lp-entry-1",
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    title: str = "Battery Cam",
    update_listeners: tuple[Any, ...] | list[Any] = (),
) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        entry_id=entry_id,
        unique_id="VUID123456",
        title=title,
        data=MappingProxyType(dict(data or {})),
        options=MappingProxyType(dict(options or {})),
        disabled_by=None,
        update_listeners=tuple(update_listeners),
        runtime_data=None,
        async_on_unload=MagicMock(),
        add_update_listener=MagicMock(),
    )


def _load_real_module(name: str, filename: str, stubs: dict[str, Any]):
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location(name, COMPONENT_DIR / filename)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod


def _base_stubs() -> dict[str, Any]:
    ha = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_ce.ConfigEntryDisabler = types.SimpleNamespace(USER="user")
    ha_ce.SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.ServiceCall = object
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = _FakeHomeAssistantError
    ha_exc.ConfigEntryNotReady = _FakeConfigEntryNotReady
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_dr.DeviceInfo = lambda **kw: kw
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_call_later = MagicMock()
    ha_event.async_track_time_interval = MagicMock()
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

        async def async_config_entry_first_refresh(self) -> None:
            return None

        def async_add_listener(self, _update_callback):
            return lambda: None

    class _FakeCoordinatorEntity:
        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator

        def __class_getitem__(cls, _item):
            return cls

    ha_uc.DataUpdateCoordinator = _FakeDUC
    ha_uc.CoordinatorEntity = _FakeCoordinatorEntity
    ha_uc.UpdateFailed = _FakeUpdateFailed

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(COMPONENT_DIR)]

    return {
        "homeassistant": ha,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.device_registry": ha_dr,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.update_coordinator": ha_uc,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
    }


def _load_coordinator_and_entity():
    stubs = _base_stubs()
    with patch.dict(sys.modules, stubs):
        const_mod = _load_real_module(
            "custom_components.okam_local.const", "const.py", stubs
        )
        stubs["custom_components.okam_local.const"] = const_mod
        coord_mod = _load_real_module(
            "custom_components.okam_local.coordinator", "coordinator.py", stubs
        )
        stubs["custom_components.okam_local.coordinator"] = coord_mod
        entity_mod = _load_real_module(
            "custom_components.okam_local.entity", "entity.py", stubs
        )
        stubs["custom_components.okam_local.entity"] = entity_mod
        cred_mod = _load_real_module(
            "custom_components.okam_local.credential_store", "credential_store.py", stubs
        )
    return const_mod, coord_mod, entity_mod, cred_mod


def _load_button_with_wake(wake_store_mod=None, wake_mod=None):
    stubs = _base_stubs()
    ha_comp = types.ModuleType("homeassistant.components")
    ha_btn = types.ModuleType("homeassistant.components.button")
    ha_btn.ButtonDeviceClass = types.SimpleNamespace(RESTART="restart")
    ha_btn.ButtonEntity = type("ButtonEntity", (), {})
    ha_entity = types.ModuleType("homeassistant.helpers.entity")
    ha_entity.EntityCategory = types.SimpleNamespace(
        CONFIG="config", DIAGNOSTIC="diagnostic"
    )
    ha_util = types.ModuleType("homeassistant.util")
    ha_dt = types.ModuleType("homeassistant.util.dt")
    ha_dt.now = MagicMock()
    ha_util.dt = ha_dt
    ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_aio.async_get_clientsession = MagicMock()
    ha_storage = types.ModuleType("homeassistant.helpers.storage")
    ha_storage.Store = MagicMock()

    stubs.update(
        {
            "homeassistant.components": ha_comp,
            "homeassistant.components.button": ha_btn,
            "homeassistant.helpers.entity": ha_entity,
            "homeassistant.util": ha_util,
            "homeassistant.util.dt": ha_dt,
            "homeassistant.helpers.aiohttp_client": ha_aio,
            "homeassistant.helpers.storage": ha_storage,
        }
    )
    const_mod = _load_real_module(
        "custom_components.okam_local.const", "const.py", stubs
    )
    stubs["custom_components.okam_local.const"] = const_mod
    coord_mod = _load_real_module(
        "custom_components.okam_local.coordinator", "coordinator.py", stubs
    )
    stubs["custom_components.okam_local.coordinator"] = coord_mod
    entity_mod = _load_real_module(
        "custom_components.okam_local.entity", "entity.py", stubs
    )
    stubs["custom_components.okam_local.entity"] = entity_mod
    if wake_store_mod is not None:
        stubs["custom_components.okam_local.wake_store"] = wake_store_mod
    if wake_mod is not None:
        stubs["custom_components.okam_local.okam.wake"] = wake_mod
    btn_mod = _load_real_module(
        "custom_components.okam_local.button", "button.py", stubs
    )
    return btn_mod, coord_mod, entity_mod, const_mod, stubs


class _FakeHass:
    def __init__(self) -> None:
        self.config_entries = MagicMock()
        self.config_entries.async_update_entry.side_effect = self._update_entry
        self.config_entries.async_forward_entry_setups = AsyncMock(return_value=True)
        self.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        self.config_entries.async_reload = AsyncMock(return_value=True)
        self.config_entries.async_entries = MagicMock(return_value=[])
        self.data: dict[str, Any] = {}

    @staticmethod
    def _update_entry(entry, **kwargs):
        changed = False
        if "title" in kwargs and entry.title != kwargs["title"]:
            entry.title = kwargs["title"]
            changed = True
        if "data" in kwargs and entry.data != kwargs["data"]:
            entry.data = MappingProxyType(dict(kwargs["data"]))
            changed = True
        if "options" in kwargs and entry.options != kwargs["options"]:
            entry.options = MappingProxyType(dict(kwargs["options"]))
            changed = True
        return changed

    async def async_add_executor_job(self, target, *args):
        return target(*args)


class TestPersistenceAndCredentialStore(unittest.IsolatedAsyncioTestCase):
    async def test_poll_persists_low_power_flag_and_skips_mains(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )

        # Low-power camera: first successful poll persists is_low_power=True.
        entry_lp = _make_entry(data={"host": "192.0.2.10", "vuid": "BW4VUID01"})
        coord_lp = coord_mod.OkamCoordinator(hass, entry_lp, creds)
        lp_data = coord_mod.OkamData(status={"support_low_power": "8"})
        with patch.object(coord_lp, "_poll", return_value=lp_data):
            await coord_lp._async_update_data()
        self.assertIsInstance(entry_lp.data, MappingProxyType)
        self.assertIs(entry_lp.data.get(const_mod.CONF_IS_LOW_POWER), True)
        self.assertEqual(coord_lp.power_state, CameraPowerState.AWAKE)
        self.assertEqual(hass.config_entries.async_update_entry.call_count, 1)
        # Persisting during setup (no update listeners) must not leak suppression.
        self.assertFalse(coord_lp.consume_suppress_reload())

        # Second identical poll does not rewrite entry.data.
        with patch.object(coord_lp, "_poll", return_value=lp_data):
            await coord_lp._async_update_data()
        self.assertEqual(hass.config_entries.async_update_entry.call_count, 1)

        # Mains camera (support_low_power="0"): never persists is_low_power.
        entry_m = _make_entry(
            entry_id="mains-1", data={"host": "192.0.2.11", "vuid": "MAINS01"}
        )
        coord_m = coord_mod.OkamCoordinator(hass, entry_m, creds)
        mains_data = coord_mod.OkamData(status={"support_low_power": "0"})
        with patch.object(coord_m, "_poll", return_value=mains_data):
            await coord_m._async_update_data()
        self.assertNotIn(const_mod.CONF_IS_LOW_POWER, entry_m.data)

    async def test_suppress_reload_respects_listeners_and_exceptions(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )

        # No listeners (during setup): persist does not increment suppress count.
        entry_setup = _make_entry(
            data={"host": "192.0.2.10", "vuid": "BW4VUID01"},
            update_listeners=(),
        )
        coord_setup = coord_mod.OkamCoordinator(hass, entry_setup, creds)
        coord_setup.persist_classification(is_low_power=True)
        self.assertIs(entry_setup.data.get(const_mod.CONF_IS_LOW_POWER), True)
        # Next real Configure save still takes the reload path.
        self.assertFalse(coord_setup.consume_suppress_reload())

        # With listener attached: normal suppression increments and consumes once.
        entry_live = _make_entry(
            data={"host": "192.0.2.10", "vuid": "BW4VUID01"},
            update_listeners=(lambda *_args: None,),
        )
        coord_live = coord_mod.OkamCoordinator(hass, entry_live, creds)
        coord_live.persist_classification(is_low_power=True)
        self.assertTrue(coord_live.consume_suppress_reload())
        self.assertFalse(coord_live.consume_suppress_reload())

        # Exception inside async_update_entry rolls back the suppress counter.
        hass.config_entries.async_update_entry.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            coord_live.update_entry_without_reload(data={"host": "192.0.2.99"})
        self.assertFalse(coord_live.consume_suppress_reload())

    async def test_save_credentials_preserves_low_power_and_no_rtsp_flags(self) -> None:
        const_mod, _coord_mod, _entity_mod, cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
                const_mod.CONF_OWNER_PASSWORD: "old",
                const_mod.CONF_USER_ID: "1",
            }
        )
        new_data = {
            const_mod.CONF_HOST: "192.0.2.10",
            const_mod.CONF_VUID: "BW4VUID01",
            const_mod.CONF_OWNER_PASSWORD: "new",
            const_mod.CONF_USER_ID: "1",
        }
        await cred_mod._save_credentials(
            hass,
            entry,
            lambda: entry,
            "Battery Cam",
            new_data,
            {},
        )
        self.assertIs(entry.data.get(const_mod.CONF_IS_LOW_POWER), True)
        self.assertIs(entry.data.get(const_mod.CONF_IS_NO_RTSP), True)
        self.assertEqual(entry.data.get(const_mod.CONF_OWNER_PASSWORD), "new")


class TestBootWhileAsleep(unittest.IsolatedAsyncioTestCase):
    def _load_init(self):
        stubs = _base_stubs()
        ha_comp = types.ModuleType("homeassistant.components")
        ha_http = types.ModuleType("homeassistant.components.http")
        ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
        ha_http.StaticPathConfig = object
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
        ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
        ha_cv.make_entity_service_schema = lambda s: s
        ha_cv.boolean = bool
        ha_cv.string = str
        ha_df = types.ModuleType("homeassistant.helpers.discovery_flow")
        ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
        ha_er.async_get = MagicMock(return_value=MagicMock())
        ha_er.async_entries_for_config_entry = MagicMock(return_value=[])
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

        ld_mod = types.ModuleType("custom_components.okam_local.local_detection")
        ld_mod.LocalDetectionManager = MagicMock()

        stubs.update(
            {
                "homeassistant.components": ha_comp,
                "homeassistant.components.http": ha_http,
                "homeassistant.const": ha_const,
                "homeassistant.helpers.config_validation": ha_cv,
                "homeassistant.helpers.discovery_flow": ha_df,
                "homeassistant.helpers.entity_registry": ha_er,
                "aiohttp": aiohttp_mod,
                "voluptuous": vol_mod,
                "custom_components.okam_local.local_detection": ld_mod,
            }
        )
        const_mod = _load_real_module(
            "custom_components.okam_local.const", "const.py", stubs
        )
        stubs["custom_components.okam_local.const"] = const_mod
        coord_mod = _load_real_module(
            "custom_components.okam_local.coordinator", "coordinator.py", stubs
        )
        stubs["custom_components.okam_local.coordinator"] = coord_mod
        init_mod = _load_real_module(
            "custom_components.okam_local.__init__", "__init__.py", stubs
        )
        return init_mod, coord_mod, const_mod

    async def test_low_power_entry_boots_sleeping_on_first_refresh_failure(self) -> None:
        init_mod, coord_mod, const_mod = self._load_init()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_OWNER_PASSWORD: "pw",
                const_mod.CONF_USER_ID: "1",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            }
        )

        with (
            patch.object(
                coord_mod.OkamCoordinator,
                "async_config_entry_first_refresh",
                new=AsyncMock(side_effect=_FakeConfigEntryNotReady("asleep")),
            ),
            patch.object(init_mod, "async_register_sidebar_panel", new=AsyncMock()),
            patch.object(init_mod.recovery, "record_path", return_value=None),
        ):
            ok = await init_mod.async_setup_entry(hass, entry)

        self.assertTrue(ok)
        self.assertIsNotNone(entry.runtime_data)
        self.assertFalse(entry.runtime_data.last_update_success)
        self.assertTrue(entry.runtime_data._last_poll_failed)
        self.assertEqual(entry.runtime_data.power_state, CameraPowerState.SLEEPING)
        hass.config_entries.async_forward_entry_setups.assert_awaited_once()

    async def test_boot_degrade_ignores_string_false_low_power_flag(self) -> None:
        init_mod, coord_mod, const_mod = self._load_init()
        hass = _FakeHass()
        entry = _make_entry(
            entry_id="mains-str-false",
            data={
                const_mod.CONF_HOST: "192.0.2.11",
                const_mod.CONF_OWNER_PASSWORD: "pw",
                const_mod.CONF_USER_ID: "1",
                const_mod.CONF_VUID: "MAINS01",
                const_mod.CONF_IS_LOW_POWER: "false",
            },
        )
        with (
            patch.object(
                coord_mod.OkamCoordinator,
                "async_config_entry_first_refresh",
                new=AsyncMock(side_effect=_FakeConfigEntryNotReady("offline")),
            ),
            patch.object(init_mod, "async_register_sidebar_panel", new=AsyncMock()),
            patch.object(init_mod.recovery, "record_path", return_value=None),
        ):
            with self.assertRaises(_FakeConfigEntryNotReady):
                await init_mod.async_setup_entry(hass, entry)
        hass.config_entries.async_forward_entry_setups.assert_not_awaited()

    async def test_mains_entry_still_raises_config_entry_not_ready(self) -> None:
        init_mod, coord_mod, const_mod = self._load_init()
        hass = _FakeHass()
        entry = _make_entry(
            entry_id="mains-boot-1",
            data={
                const_mod.CONF_HOST: "192.0.2.11",
                const_mod.CONF_OWNER_PASSWORD: "pw",
                const_mod.CONF_USER_ID: "1",
                const_mod.CONF_VUID: "MAINS01",
            },
        )
        with (
            patch.object(
                coord_mod.OkamCoordinator,
                "async_config_entry_first_refresh",
                new=AsyncMock(side_effect=_FakeConfigEntryNotReady("offline")),
            ),
            patch.object(init_mod, "async_register_sidebar_panel", new=AsyncMock()),
            patch.object(init_mod.recovery, "record_path", return_value=None),
        ):
            with self.assertRaises(_FakeConfigEntryNotReady):
                await init_mod.async_setup_entry(hass, entry)
        hass.config_entries.async_forward_entry_setups.assert_not_awaited()


class TestAvailabilityAndNoRtspFallback(unittest.IsolatedAsyncioTestCase):
    def _load_camera_and_entity(self):
        stubs = _base_stubs()
        ha_comp = types.ModuleType("homeassistant.components")
        ha_cam = types.ModuleType("homeassistant.components.camera")
        ha_cam.Camera = type("Camera", (), {})

        class _CEF(int):
            STREAM = 1

        ha_cam.CameraEntityFeature = _CEF
        ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
        ha_er.async_get = MagicMock()
        ha_er.async_get.return_value.async_get_entity_id.return_value = None
        ha_ir = types.ModuleType("homeassistant.helpers.issue_registry")
        ha_ir.async_delete_issue = MagicMock()
        ha_ir.async_create_issue = MagicMock()
        ha_ir.IssueSeverity = types.SimpleNamespace(WARNING="warning")
        ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
        ha_aio.async_get_clientsession = MagicMock()
        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.ClientError = Exception
        stubs.update(
            {
                "homeassistant.components": ha_comp,
                "homeassistant.components.camera": ha_cam,
                "homeassistant.helpers.entity_registry": ha_er,
                "homeassistant.helpers.issue_registry": ha_ir,
                "homeassistant.helpers.aiohttp_client": ha_aio,
                "aiohttp": aiohttp_mod,
            }
        )
        const_mod = _load_real_module(
            "custom_components.okam_local.const", "const.py", stubs
        )
        stubs["custom_components.okam_local.const"] = const_mod
        coord_mod = _load_real_module(
            "custom_components.okam_local.coordinator", "coordinator.py", stubs
        )
        stubs["custom_components.okam_local.coordinator"] = coord_mod
        entity_mod = _load_real_module(
            "custom_components.okam_local.entity", "entity.py", stubs
        )
        stubs["custom_components.okam_local.entity"] = entity_mod
        cam_mod = _load_real_module(
            "custom_components.okam_local.camera", "camera.py", stubs
        )
        return cam_mod, entity_mod, coord_mod, const_mod

    async def test_no_rtsp_consults_persisted_flags_only_when_status_empty(self) -> None:
        cam_mod, _entity_mod, _coord_mod, _const_mod = self._load_camera_and_entity()
        fn = cam_mod.is_no_rtsp_camera
        self.assertTrue(fn([], {}, persisted_is_low_power=True))
        self.assertTrue(fn([], {}, persisted_is_no_rtsp=True))
        self.assertFalse(fn([], {}, persisted_is_low_power=False, persisted_is_no_rtsp=False))
        self.assertFalse(fn([10554], {}, persisted_is_low_power=True))
        self.assertFalse(
            fn(
                [],
                {"support_Plaintext_Pwd": "1", "support_low_power": "0"},
                persisted_is_low_power=True,
                persisted_is_no_rtsp=True,
            )
        )

    async def test_entity_and_camera_availability_and_no_wake_stills(self) -> None:
        cam_mod, entity_mod, coord_mod, const_mod = self._load_camera_and_entity()
        hass = _FakeHass()

        # Low-power camera: sleeping stays available=True and never wakes on stills.
        lp_entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            }
        )
        lp_creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        lp_coord = coord_mod.OkamCoordinator(hass, lp_entry, lp_creds)
        lp_coord.last_update_success = False
        lp_coord.power_state = None  # failed poll + persisted low power -> SLEEPING
        lp_ent = entity_mod.OkamEntity(lp_coord, lp_entry.entry_id, "test")
        with patch.object(cam_mod.shutil, "which", return_value=None):
            lp_cam = cam_mod.OkamP2PSnapshotCamera(
                lp_coord, lp_entry.entry_id, "ptz_main", "Main"
            )
        lp_cam.hass = hass

        self.assertTrue(lp_ent.available)
        self.assertTrue(lp_cam.available)

        with patch.object(cam_mod, "grab_p2p_snapshot_jpeg") as grab_mock:
            img = await lp_cam.async_camera_image()
            self.assertIsNotNone(img)
            self.assertEqual(lp_cam.content_type, "image/png")
            grab_mock.assert_not_called()

        # Unreachable cloud states mark both entity and camera unavailable,
        # even when last_update_success is still True.
        for last_ok in (False, True):
            lp_coord.last_update_success = last_ok
            for bad_state in (
                CameraPowerState.OFFLINE,
                CameraPowerState.POWERED_OFF,
                CameraPowerState.LOW_BATTERY_OFF,
            ):
                lp_coord.power_state = bad_state
                self.assertFalse(lp_ent.available)
                self.assertFalse(lp_cam.available)
        lp_coord.last_update_success = False

        # Waking stays available.
        lp_coord.power_state = CameraPowerState.WAKING
        self.assertTrue(lp_ent.available)
        self.assertTrue(lp_cam.available)

        # HLP2P stays unavailable even while sleeping.
        hlp_creds = Credentials(
            host="192.0.2.12",
            owner_password="pw",
            user_id="1",
            vuid="HLP01",
            transport_uid="VPTN-1",
        )
        hlp_coord = coord_mod.OkamCoordinator(hass, lp_entry, hlp_creds)
        hlp_coord.last_update_success = False
        hlp_coord.power_state = CameraPowerState.SLEEPING
        with patch.object(cam_mod.shutil, "which", return_value=None):
            hlp_cam = cam_mod.OkamP2PSnapshotCamera(
                hlp_coord, lp_entry.entry_id, "ptz_main", "Main"
            )
        self.assertFalse(hlp_cam.available)

        # Mains camera offline MUST remain unavailable.
        mains_entry = _make_entry(
            entry_id="mains-1",
            data={const_mod.CONF_HOST: "192.0.2.11", const_mod.CONF_VUID: "MAINS01"},
        )
        mains_creds = Credentials(
            host="192.0.2.11", owner_password="pw", user_id="1", vuid="MAINS01"
        )
        mains_coord = coord_mod.OkamCoordinator(hass, mains_entry, mains_creds)
        mains_coord.last_update_success = False
        mains_coord.power_state = None
        mains_ent = entity_mod.OkamEntity(mains_coord, mains_entry.entry_id, "test")
        with patch.object(cam_mod.shutil, "which", return_value=None):
            mains_cam = cam_mod.OkamP2PSnapshotCamera(
                mains_coord, mains_entry.entry_id, "ptz_main", "Main"
            )
        self.assertFalse(mains_ent.available)
        self.assertFalse(mains_cam.available)

    async def test_strict_persisted_bool_and_non_string_status_guards(self) -> None:
        cam_mod, entity_mod, coord_mod, const_mod = self._load_camera_and_entity()
        hass = _FakeHass()

        for bad_flag in ("false", "true", "0", "1", 1, MagicMock()):
            entry = _make_entry(
                entry_id="strict-1",
                data={
                    const_mod.CONF_HOST: "192.0.2.15",
                    const_mod.CONF_VUID: "STRICT01",
                    const_mod.CONF_IS_LOW_POWER: bad_flag,
                    const_mod.CONF_IS_NO_RTSP: bad_flag,
                },
            )
            creds = Credentials(
                host="192.0.2.15", owner_password="pw", user_id="1", vuid="STRICT01"
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.last_update_success = False
            coord.power_state = None
            self.assertFalse(coord.is_low_power)
            self.assertFalse(coord.is_no_rtsp)
            self.assertIsNone(coord.power_state)
            self.assertFalse(entity_mod._is_sleeping_low_power(coord))
            with patch.object(cam_mod.shutil, "which", return_value=None):
                cam = cam_mod.OkamP2PSnapshotCamera(
                    coord, entry.entry_id, "ptz_main", "Main"
                )
            self.assertFalse(cam._is_low_power())
            self.assertFalse(cam.available)

        # Non-string support_low_power values never crash or evaluate True.
        clean_entry = _make_entry(
            entry_id="strict-status",
            data={const_mod.CONF_HOST: "192.0.2.16", const_mod.CONF_VUID: "STRICT02"},
        )
        clean_creds = Credentials(
            host="192.0.2.16", owner_password="pw", user_id="1", vuid="STRICT02"
        )
        clean_coord = coord_mod.OkamCoordinator(hass, clean_entry, clean_creds)
        clean_coord.last_update_success = False
        for bad_lp in (1, 0, None, MagicMock(), ["8"]):
            clean_coord.data.status = {"support_low_power": bad_lp}
            self.assertFalse(coord_mod._status_is_low_power(clean_coord.data.status))
            self.assertFalse(clean_coord.is_low_power)
            self.assertFalse(entity_mod._is_sleeping_low_power(clean_coord))
            self.assertFalse(cam_mod.is_no_rtsp_camera([], clean_coord.data.status))
            with patch.object(cam_mod.shutil, "which", return_value=None):
                cam = cam_mod.OkamP2PSnapshotCamera(
                    clean_coord, clean_entry.entry_id, "ptz_main", "Main"
                )
            self.assertFalse(cam._is_low_power())


class TestBatteryPollingAndWakeRefresh(unittest.IsolatedAsyncioTestCase):
    async def test_failed_low_power_poll_uses_single_short_probe(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        entry_lp = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord_lp = coord_mod.OkamCoordinator(hass, entry_lp, creds)
        coord_lp._last_poll_failed = True

        seen_cfgs: list[Any] = []

        class _FailSession:
            def __init__(self, _creds, cfg):
                seen_cfgs.append(cfg)

            def __enter__(self):
                raise coord_mod.OkamError("no discovery")

            def __exit__(self, *_exc):
                pass

        with patch.object(coord_mod, "OkamSession", _FailSession):
            with self.assertRaises(coord_mod.OkamError):
                coord_lp._call_with_retry(lambda _c, _s: None)
        self.assertEqual(len(seen_cfgs), 1)
        self.assertEqual(seen_cfgs[0].discovery_timeout, 2.0)
        self.assertEqual(seen_cfgs[0].retries, 1)

        # Awake low-power keeps 2x5s behavior.
        seen_cfgs.clear()
        coord_lp._last_poll_failed = False
        with patch.object(coord_mod, "OkamSession", _FailSession):
            with self.assertRaises(coord_mod.OkamError):
                coord_lp._call_with_retry(lambda _c, _s: None)
        self.assertEqual(len(seen_cfgs), 2)
        self.assertEqual(seen_cfgs[0].discovery_timeout, 5.0)
        self.assertEqual(seen_cfgs[0].retries, 2)

        # Mains camera with failed previous poll keeps 2x5s behavior.
        seen_cfgs.clear()
        entry_m = _make_entry(
            entry_id="mains-1",
            data={const_mod.CONF_HOST: "192.0.2.11", const_mod.CONF_VUID: "MAINS01"},
        )
        coord_m = coord_mod.OkamCoordinator(hass, entry_m, creds)
        coord_m._last_poll_failed = True
        with patch.object(coord_mod, "OkamSession", _FailSession):
            with self.assertRaises(coord_mod.OkamError):
                coord_m._call_with_retry(lambda _c, _s: None)
        self.assertEqual(len(seen_cfgs), 2)
        self.assertEqual(seen_cfgs[0].discovery_timeout, 5.0)
        self.assertEqual(seen_cfgs[0].retries, 2)

    async def test_heavy_poll_skips_get_osd_for_no_rtsp_and_low_power(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )

        # Full-local no-RTSP low-power camera skips get_osd.
        def _make_stub_call(status_dict):
            first = True

            def _stub_call(_fn):
                nonlocal first
                if first:
                    first = False
                    return status_dict
                raise coord_mod.OkamError("skip detail")

            return _stub_call

        entry_lp = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_IS_LOW_POWER: True,
                const_mod.CONF_IS_NO_RTSP: True,
            }
        )
        coord_lp = coord_mod.OkamCoordinator(hass, entry_lp, creds)
        coord_lp._heavy = True
        with (
            patch.object(coord_lp, "_call", side_effect=_make_stub_call({"support_low_power": "8"})),
            patch.object(coord_mod, "OkamNvrClient") as nvr_cls,
        ):
            coord_lp._fill_poll(coord_mod.OkamData())
        nvr_cls.assert_not_called()

        # Coexist no-RTSP low-power camera also skips get_osd.
        coexist_creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="", vuid="BW4VUID01"
        )
        coord_co = coord_mod.OkamCoordinator(hass, entry_lp, coexist_creds)
        coord_co._heavy = True
        with (
            patch.object(coord_co, "_call", side_effect=_make_stub_call({"support_low_power": "8"})),
            patch.object(coord_mod, "OkamNvrClient") as nvr_cls,
        ):
            coord_co._fill_poll(coord_mod.OkamData())
        nvr_cls.assert_not_called()

        # Mains camera heavy poll still calls get_osd.
        entry_m = _make_entry(
            entry_id="mains-1",
            data={const_mod.CONF_HOST: "192.0.2.11"},
        )
        coord_m = coord_mod.OkamCoordinator(hass, entry_m, creds)
        coord_m._heavy = True
        with (
            patch.object(coord_m, "_call", side_effect=_make_stub_call({"haveWifi": "0"})),
            patch.object(coord_mod, "OkamNvrClient") as nvr_cls,
        ):
            nvr_cls.return_value.get_osd.return_value = None
            coord_m._fill_poll(coord_mod.OkamData())
        nvr_cls.assert_called_once()

        # Fresh status marking low-power or no-RTSP skips get_osd even when entry
        # has no persisted flags yet (first poll of new/upgrading entry).
        for fresh_status in ({"support_low_power": "8"}, {"support_Plaintext_Pwd": "0"}):
            for c_creds in (creds, coexist_creds):
                coord_fresh = coord_mod.OkamCoordinator(hass, entry_m, c_creds)
                coord_fresh._heavy = True
                with (
                    patch.object(
                        coord_fresh, "_call", side_effect=_make_stub_call(fresh_status)
                    ),
                    patch.object(coord_mod, "OkamNvrClient") as nvr_cls,
                ):
                    coord_fresh._fill_poll(coord_mod.OkamData())
                nvr_cls.assert_not_called()

    async def test_wake_refresh_hook_resets_interval_and_polls_light_first(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord._last_poll_failed = True
        coord.update_interval = datetime.timedelta(seconds=99)
        coord._initial_interval = datetime.timedelta(seconds=42)
        coord.async_request_refresh = AsyncMock()
        coord._drop_session = MagicMock()

        await coord.async_request_wake_refresh()

        coord._drop_session.assert_called_once()
        self.assertFalse(coord._last_poll_failed)
        self.assertEqual(coord.update_interval, coord._base_update_interval)
        self.assertEqual(coord._initial_interval, coord._base_update_interval)
        coord.async_request_refresh.assert_awaited_once()

        # First _poll() after wake refresh is LIGHT even when _poll_count becomes 1.
        heavy_flags: list[bool] = []

        def _fake_fill(data):
            heavy_flags.append(coord._heavy)
            data.status = {"support_low_power": "8"}

        with patch.object(coord, "_fill_poll", side_effect=_fake_fill):
            data1 = coord._poll()
            coord._apply_update_interval(data1)
            self.assertEqual(coord.update_interval, coord._base_update_interval)
            coord._poll()  # next poll fetches heavy details
            coord._poll()  # resumes normal cadence (count=3 -> light)
            coord._poll()  # count=4 -> light
            coord._poll()  # count=5 -> heavy

        self.assertEqual(heavy_flags, [False, True, False, False, True])

    async def test_wake_refresh_cadence_no_back_to_back_heavy_at_mod2(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord._poll_count = 2
        coord.async_request_refresh = AsyncMock()
        await coord.async_request_wake_refresh()

        heavy_flags: list[bool] = []

        def _fake_fill(data):
            heavy_flags.append(coord._heavy)
            data.status = {"support_low_power": "8"}

        with patch.object(coord, "_fill_poll", side_effect=_fake_fill):
            for _ in range(7):
                coord._poll()

        # Counts 3..9: light(3), heavy(4), light(5, no double-fire), 6..8 light, heavy(9).
        self.assertEqual(heavy_flags, [False, True, False, False, False, False, True])

    async def test_concurrent_poll_abort_does_not_downgrade_wake_refresh(self) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()

        async def _real_exec(target, *args):
            return await asyncio.to_thread(target, *args)

        hass.async_add_executor_job = _real_exec
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        poll_entered = threading.Event()
        release_poll = threading.Event()
        seen_cfgs: list[Any] = []
        poll_call_num = 0

        def _fake_poll():
            nonlocal poll_call_num
            poll_call_num += 1
            if poll_call_num == 1:
                poll_entered.set()
                release_poll.wait(timeout=2.0)
                raise coord_mod.OkamError("aborted scheduled poll")
            # Wake refresh poll: verify flags and retry profile are NOT downgraded.
            self.assertFalse(coord._last_poll_failed)
            self.assertTrue(coord._force_light)
            coord._force_light = False
            coord._heavy = False
            coord._force_heavy = True
            seen_cfgs.append(
                coord_mod.SessionConfig(request_timeout=2.5, retries=2)
                if not (coord.is_low_power and coord._last_poll_failed)
                else coord_mod.SessionConfig(
                    discovery_timeout=2.0, request_timeout=2.5, retries=1
                )
            )
            return coord_mod.OkamData(status={"support_low_power": "8"})

        coord._abort_active_session = MagicMock()
        coord.async_request_refresh = AsyncMock()
        with patch.object(coord, "_poll", side_effect=_fake_poll):
            stale_task = asyncio.create_task(coord._async_update_data())
            await asyncio.to_thread(poll_entered.wait, 2.0)
            coord.power_state = CameraPowerState.WAKING
            await coord.async_request_wake_refresh()
            # Release the aborted scheduled poll AFTER wake refresh set its flags.
            release_poll.set()
            with self.assertLogs(coord_mod._LOGGER, level="DEBUG") as logs:
                stale_result = await stale_task
            self.assertIs(stale_result, coord.data)
            self.assertFalse(coord._last_poll_failed)
            self.assertEqual(coord.power_state, CameraPowerState.WAKING)
            self.assertTrue(
                any("DEBUG:" in line and "Ignoring aborted poll" in line for line in logs.output)
            )
            self.assertFalse(
                any(
                    level in line
                    for line in logs.output
                    for level in ("INFO:", "WARNING:", "ERROR:")
                )
            )
            # Now run the wake refresh poll.
            await coord._async_update_data()

        self.assertEqual(len(seen_cfgs), 1)
        self.assertEqual(seen_cfgs[0].retries, 2)
        self.assertEqual(seen_cfgs[0].discovery_timeout, 5.0)
        self.assertFalse(coord._last_poll_failed)
        self.assertEqual(coord.power_state, CameraPowerState.AWAKE)

    async def test_sleeping_low_power_poll_returns_data_quietly_and_resets_interval(
        self,
    ) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()

        async def _real_exec(target, *args):
            return await asyncio.to_thread(target, *args)

        hass.async_add_executor_job = _real_exec
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        snapshot = coord_mod.OkamData(status={"support_low_power": "8"})
        coord.data = snapshot
        coord.power_state = CameraPowerState.AWAKE
        # Simulate siren 3s fast-poll interval before going to sleep.
        coord.update_interval = datetime.timedelta(seconds=3)

        with patch.object(
            coord, "_poll", side_effect=coord_mod.OkamError("no discovery response")
        ):
            with self.assertLogs(coord_mod._LOGGER, level="DEBUG") as first_logs:
                result1 = await coord._async_update_data()
            self.assertIs(result1, snapshot)
            self.assertTrue(coord._last_poll_failed)
            self.assertEqual(coord.power_state, CameraPowerState.SLEEPING)
            self.assertEqual(coord.update_interval, coord._base_update_interval)
            self.assertTrue(
                any("INFO:" in line and "sleeping" in line.lower() for line in first_logs.output)
            )
            self.assertFalse(
                any("ERROR:" in line or "WARNING:" in line for line in first_logs.output)
            )

            # Subsequent sleeping polls stay quiet at DEBUG and reset sticky _initial_interval.
            coord._initial_interval = coord._base_update_interval + datetime.timedelta(
                seconds=7
            )
            coord.update_interval = coord._initial_interval
            with self.assertLogs(coord_mod._LOGGER, level="DEBUG") as second_logs:
                result2 = await coord._async_update_data()
            self.assertIs(result2, snapshot)
            self.assertTrue(coord._last_poll_failed)
            self.assertEqual(coord.power_state, CameraPowerState.SLEEPING)
            self.assertEqual(coord.update_interval, coord._base_update_interval)
            self.assertTrue(
                any("DEBUG:" in line and "still sleeping" in line.lower() for line in second_logs.output)
            )
            self.assertFalse(
                any(
                    level in line
                    for line in second_logs.output
                    for level in ("INFO:", "WARNING:", "ERROR:")
                )
            )

    async def test_unreachable_mains_and_closed_polls_still_raise_update_failed(
        self,
    ) -> None:
        const_mod, coord_mod, _entity_mod, _cred_mod = _load_coordinator_and_entity()
        hass = _FakeHass()

        async def _real_exec(target, *args):
            return await asyncio.to_thread(target, *args)

        hass.async_add_executor_job = _real_exec
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )

        # Low-power camera in UNREACHABLE_STATES still raises UpdateFailed.
        for bad_state in (
            CameraPowerState.OFFLINE,
            CameraPowerState.POWERED_OFF,
            CameraPowerState.LOW_BATTERY_OFF,
        ):
            entry_lp = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4VUID01",
                    const_mod.CONF_IS_LOW_POWER: True,
                }
            )
            coord_lp = coord_mod.OkamCoordinator(hass, entry_lp, creds)
            coord_lp.power_state = bad_state
            with patch.object(
                coord_lp, "_poll", side_effect=coord_mod.OkamError("no discovery response")
            ):
                with self.assertRaises(_FakeUpdateFailed):
                    await coord_lp._async_update_data()
            self.assertTrue(coord_lp._last_poll_failed)
            self.assertEqual(coord_lp.power_state, bad_state)

        # Closed low-power coordinator still raises UpdateFailed.
        entry_closed = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4VUID01",
                const_mod.CONF_IS_LOW_POWER: True,
            }
        )
        coord_closed = coord_mod.OkamCoordinator(hass, entry_closed, creds)
        coord_closed._closed = True
        with patch.object(
            coord_closed, "_poll", side_effect=coord_mod.OkamError("coordinator closed")
        ):
            with self.assertRaises(_FakeUpdateFailed):
                await coord_closed._async_update_data()

        # Mains camera still raises UpdateFailed and marks OFFLINE.
        entry_m = _make_entry(
            entry_id="mains-1",
            data={const_mod.CONF_HOST: "192.0.2.11", const_mod.CONF_VUID: "MAINS01"},
        )
        coord_m = coord_mod.OkamCoordinator(
            hass,
            entry_m,
            Credentials(host="192.0.2.11", owner_password="pw", user_id="1", vuid="MAINS01"),
        )
        with patch.object(
            coord_m, "_poll", side_effect=coord_mod.OkamError("no discovery response")
        ):
            with self.assertRaises(_FakeUpdateFailed):
                await coord_m._async_update_data()
        self.assertTrue(coord_m._last_poll_failed)
        self.assertEqual(coord_m.power_state, CameraPowerState.OFFLINE)


class TestWakeButtonAndOptionsAndDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_setup_adds_wake_button_only_for_persisted_low_power(self) -> None:
        btn_mod, _coord_mod, _entity_mod, const_mod, _stubs = _load_button_with_wake()
        hass = _FakeHass()

        # Mains camera: no wake button.
        entry_m = _make_entry(data={const_mod.CONF_HOST: "192.0.2.11"})
        coord_m = MagicMock()
        coord_m.is_coexist = False
        coord_m.data.status = {"haveMotor": "0"}
        coord_m.creds = Credentials(host="192.0.2.11", owner_password="pw", user_id="1")
        coord_m.config_entry = entry_m
        entry_m.runtime_data = coord_m
        added_m: list[Any] = []
        await btn_mod.async_setup_entry(hass, entry_m, added_m.extend)
        self.assertFalse(any(isinstance(b, btn_mod.OkamWakeCamera) for b in added_m))

        # Low-power camera (full local): wake button added.
        entry_lp = _make_entry(
            data={const_mod.CONF_HOST: "192.0.2.10", const_mod.CONF_IS_LOW_POWER: True}
        )
        self.assertIsInstance(entry_lp.data, MappingProxyType)
        self.assertIsInstance(entry_lp.options, MappingProxyType)
        coord_lp = MagicMock()
        coord_lp.is_coexist = False
        coord_lp.data.status = {}
        coord_lp.creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord_lp.config_entry = entry_lp
        entry_lp.runtime_data = coord_lp
        added_lp: list[Any] = []
        await btn_mod.async_setup_entry(hass, entry_lp, added_lp.extend)
        self.assertTrue(any(isinstance(b, btn_mod.OkamWakeCamera) for b in added_lp))

        # Low-power camera (coexist): wake button also added.
        coord_lp_co = MagicMock()
        coord_lp_co.is_coexist = True
        coord_lp_co.data.status = {}
        coord_lp_co.creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="", vuid="BW4VUID01"
        )
        coord_lp_co.config_entry = entry_lp
        entry_lp.runtime_data = coord_lp_co
        added_co: list[Any] = []
        await btn_mod.async_setup_entry(hass, entry_lp, added_co.extend)
        self.assertTrue(any(isinstance(b, btn_mod.OkamWakeCamera) for b in added_co))

        # Persisted "false" string must not create the wake button.
        entry_str = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_IS_LOW_POWER: "false",
            }
        )
        coord_str = MagicMock()
        coord_str.is_coexist = False
        coord_str.data.status = {"haveMotor": "0"}
        coord_str.creds = Credentials(host="192.0.2.10", owner_password="pw", user_id="1")
        coord_str.config_entry = entry_str
        entry_str.runtime_data = coord_str
        added_str: list[Any] = []
        await btn_mod.async_setup_entry(hass, entry_str, added_str.extend)
        self.assertFalse(any(isinstance(b, btn_mod.OkamWakeCamera) for b in added_str))

    async def test_wake_button_opt_in_disabled_raises_without_traffic(self) -> None:
        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock()
        btn_mod, coord_mod, _entity_mod, const_mod, btn_stubs = _load_button_with_wake(
            wake_store_mod=fake_store
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={const_mod.CONF_HOST: "192.0.2.10", const_mod.CONF_IS_LOW_POWER: True},
            options={const_mod.CONF_WAKE_ENABLED: False},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4VUID01"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.last_update_success = False
        coord.power_state = CameraPowerState.SLEEPING
        btn = btn_mod.OkamWakeCamera(coord, entry.entry_id, "wake_camera")
        btn.hass = hass

        self.assertTrue(btn.available)
        with (
            patch.dict(sys.modules, btn_stubs),
            patch.dict(
                os.environ,
                {"OKAM_WAKE_ACCESS_KEY": "envAK", "OKAM_WAKE_SECRET_KEY": "envSK"},
            ),
        ):
            with self.assertRaises(_FakeHomeAssistantError) as ctx:
                await btn.async_press()
        self.assertIn("Allow cloud wake", str(ctx.exception))
        fake_store.async_get_wake_credentials.assert_not_awaited()
        self.assertEqual(coord.wake_stats["attempts"], 0)

    async def test_wake_button_uses_stored_vuid_and_refreshes_on_cloud_awake(self) -> None:
        calls: list[tuple[str, str, float]] = []

        class _FakeWakeClient:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did.strip()

            async def get_status(self, did: str, *, timeout: float = 8.0):
                calls.append(("get_status", did, timeout))
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                calls.append(("wake", did, timeout))
                return types.SimpleNamespace(
                    cloud_awake=True, final_state=WakeState.AWAKE
                )

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK1", "SK1")
        )
        from okam import wake as real_wake

        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_FakeWakeClient,
            WakeError=real_wake.WakeError,
            WakeNotRegisteredError=real_wake.WakeNotRegisteredError,
            WakeState=real_wake.WakeState,
            WakeUnreachableError=real_wake.WakeUnreachableError,
        )
        btn_mod, coord_mod, _entity_mod, const_mod, btn_stubs = _load_button_with_wake(
            wake_store_mod=fake_store, wake_mod=fake_wake
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4STOREDVUID",
                const_mod.CONF_PPP_FINGERPRINT: "ppp:deadbeef",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10",
            owner_password="pw",
            user_id="1",
            vuid="BW4STOREDVUID",
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_request_wake_refresh = AsyncMock()
        btn = btn_mod.OkamWakeCamera(coord, entry.entry_id, "wake_camera")
        btn.hass = hass

        # Fake LAN probe: silent during fast pre-check, answers once wake() ran.
        def _fake_probe(_creds, _timeout=0.5, _fp=""):
            return any(c[0] == "wake" for c in calls)

        with (
            patch.dict(sys.modules, btn_stubs),
            patch("custom_components.okam_local.okam.session.probe_pppp_reachable", _fake_probe),
        ):
            await btn.async_press()
        self.assertEqual([c[0] for c in calls], ["get_status", "wake"])
        self.assertEqual(calls[0][1], "BW4STOREDVUID")
        self.assertEqual(calls[1][1], "BW4STOREDVUID")
        self.assertLessEqual(calls[1][2], 20.0)
        coord.async_request_wake_refresh.assert_awaited_once()
        self.assertEqual(coord.power_state, CameraPowerState.WAKING)
        self.assertEqual(coord.wake_stats["attempts"], 1)
        self.assertEqual(coord.wake_stats["success"], 1)
        self.assertEqual(coord.wake_stats["lan_confirmed"], 1)
        self.assertEqual(coord.wake_stats["last_cloud_state"], "awake")

    async def test_wake_button_refuses_powered_off_low_battery_and_offline(self) -> None:
        from okam import wake as real_wake

        for cloud_state, expected_power_state in (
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
                    return types.SimpleNamespace(state=cloud_state)

                async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                    nonlocal wake_called
                    wake_called = True
                    return types.SimpleNamespace(cloud_awake=False, final_state=cloud_state)

            fake_store = types.ModuleType("custom_components.okam_local.wake_store")
            fake_store.async_get_wake_credentials = AsyncMock(
                return_value=WakeCredentials("AK1", "SK1")
            )
            fake_wake = types.SimpleNamespace(
                LiteOsWakeClient=_RefuseClient,
                WakeError=real_wake.WakeError,
                WakeNotRegisteredError=real_wake.WakeNotRegisteredError,
                WakeState=real_wake.WakeState,
                WakeUnreachableError=real_wake.WakeUnreachableError,
            )
            btn_mod, coord_mod, _entity_mod, const_mod, btn_stubs = _load_button_with_wake(
                wake_store_mod=fake_store, wake_mod=fake_wake
            )
            hass = _FakeHass()
            entry = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4STOREDVUID",
                    const_mod.CONF_IS_LOW_POWER: True,
                },
                options={const_mod.CONF_WAKE_ENABLED: True},
            )
            creds = Credentials(
                host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4STOREDVUID"
            )
            coord = coord_mod.OkamCoordinator(hass, entry, creds)
            coord.async_request_wake_refresh = AsyncMock()
            coord.async_update_listeners = MagicMock()
            btn = btn_mod.OkamWakeCamera(coord, entry.entry_id, "wake_camera")
            btn.hass = hass

            with (
                patch.dict(sys.modules, btn_stubs),
                patch(
                    "custom_components.okam_local.okam.session.probe_pppp_reachable",
                    lambda *_a, **_kw: False,
                ),
            ):
                with self.assertRaises(_FakeHomeAssistantError):
                    await btn.async_press()
            self.assertFalse(wake_called, f"wake() must not be called for {cloud_state}")
            coord.async_request_wake_refresh.assert_not_awaited()
            coord.async_update_listeners.assert_called_once()
            self.assertEqual(coord.power_state, expected_power_state)
            self.assertEqual(coord.wake_stats["refused"], 1)
            self.assertEqual(coord.wake_stats["last_cloud_state"], cloud_state.value)

    async def test_wake_button_refusal_after_wake_notifies_and_outer_timeout_enforced(self) -> None:
        from okam import wake as real_wake

        class _WakeRefuseClient:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                return types.SimpleNamespace(
                    cloud_awake=False, final_state=WakeState.LOW_BATTERY_OFF
                )

        fake_store = types.ModuleType("custom_components.okam_local.wake_store")
        fake_store.async_get_wake_credentials = AsyncMock(
            return_value=WakeCredentials("AK1", "SK1")
        )
        fake_wake = types.SimpleNamespace(
            LiteOsWakeClient=_WakeRefuseClient,
            WakeError=real_wake.WakeError,
            WakeNotRegisteredError=real_wake.WakeNotRegisteredError,
            WakeState=real_wake.WakeState,
            WakeUnreachableError=real_wake.WakeUnreachableError,
        )
        btn_mod, coord_mod, _entity_mod, const_mod, btn_stubs = _load_button_with_wake(
            wake_store_mod=fake_store, wake_mod=fake_wake
        )
        hass = _FakeHass()
        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "BW4STOREDVUID",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        creds = Credentials(
            host="192.0.2.10", owner_password="pw", user_id="1", vuid="BW4STOREDVUID"
        )
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        coord.async_update_listeners = MagicMock()
        btn = btn_mod.OkamWakeCamera(coord, entry.entry_id, "wake_camera")
        btn.hass = hass
        with (
            patch.dict(sys.modules, btn_stubs),
            patch(
                "custom_components.okam_local.okam.session.probe_pppp_reachable",
                lambda *_a, **_kw: False,
            ),
        ):
            with self.assertRaises(_FakeHomeAssistantError):
                await btn.async_press()
        self.assertEqual(coord.power_state, CameraPowerState.LOW_BATTERY_OFF)
        coord.async_update_listeners.assert_called_once()

        # Slow 2-region fallback exceeding WAKE_TIMEOUT_SECONDS is hard-stopped.
        class _SlowFallbackClient:
            def __init__(self, _creds) -> None:
                pass

            @staticmethod
            def _validate_did(did: str) -> str:
                return did

            async def get_status(self, _did: str, *, timeout: float = 8.0):
                # Ignores per-call timeout across region fallback.
                await asyncio.sleep(2.0)
                return types.SimpleNamespace(state=WakeState.SLEEPING)

            async def wake(self, _did: str, *, timeout: float = 20.0, wait_for_awake: bool = True):
                await asyncio.sleep(2.0)
                return types.SimpleNamespace(cloud_awake=True, final_state=WakeState.AWAKE)

        fake_wake.LiteOsWakeClient = _SlowFallbackClient
        coord_to = coord_mod.OkamCoordinator(hass, entry, creds)
        btn_to = btn_mod.OkamWakeCamera(coord_to, entry.entry_id, "wake_camera")
        btn_to.hass = hass
        loop = asyncio.get_running_loop()
        started = loop.time()
        with (
            patch.dict(sys.modules, btn_stubs),
            patch.object(btn_mod, "WAKE_TIMEOUT_SECONDS", 0.15),
            patch(
                "custom_components.okam_local.okam.session.probe_pppp_reachable",
                lambda *_a, **_kw: False,
            ),
        ):
            with self.assertRaises(_FakeHomeAssistantError):
                await btn_to.async_press()
        self.assertLess(loop.time() - started, 0.8)
        self.assertEqual(coord_to.wake_stats["timeout"], 1)

        # Strict bool check: wake_enabled="false" or 1 must stay disabled.
        for bad_opt in ("false", "true", 1):
            entry_bad = _make_entry(
                data={
                    const_mod.CONF_HOST: "192.0.2.10",
                    const_mod.CONF_VUID: "BW4STOREDVUID",
                    const_mod.CONF_IS_LOW_POWER: True,
                },
                options={const_mod.CONF_WAKE_ENABLED: bad_opt},
            )
            coord_bad = coord_mod.OkamCoordinator(hass, entry_bad, creds)
            btn_bad = btn_mod.OkamWakeCamera(coord_bad, entry_bad.entry_id, "wake_camera")
            btn_bad.hass = hass
            with patch.dict(sys.modules, btn_stubs):
                with self.assertRaises(_FakeHomeAssistantError) as ctx:
                    await btn_bad.async_press()
            self.assertIn("Allow cloud wake", str(ctx.exception))

    async def test_diagnostics_exports_sanitized_wake_stats(self) -> None:
        stubs = _base_stubs()
        ha_comp = types.ModuleType("homeassistant.components")
        ha_diag = types.ModuleType("homeassistant.components.diagnostics")
        ha_diag.async_redact_data = lambda d, _r: d
        stubs["homeassistant.components"] = ha_comp
        stubs["homeassistant.components.diagnostics"] = ha_diag
        const_mod = _load_real_module(
            "custom_components.okam_local.const", "const.py", stubs
        )
        stubs["custom_components.okam_local.const"] = const_mod
        coord_mod = _load_real_module(
            "custom_components.okam_local.coordinator", "coordinator.py", stubs
        )
        stubs["custom_components.okam_local.coordinator"] = coord_mod
        diag_mod = _load_real_module(
            "custom_components.okam_local.diagnostics", "diagnostics.py", stubs
        )

        entry = _make_entry(
            data={
                const_mod.CONF_HOST: "192.0.2.10",
                const_mod.CONF_VUID: "SENTINEL_VUID_99",
                const_mod.CONF_IS_LOW_POWER: True,
            },
            options={const_mod.CONF_WAKE_ENABLED: True},
        )
        coord = types.SimpleNamespace(
            data=coord_mod.OkamData(),
            last_update_success=False,
            update_interval=datetime.timedelta(seconds=30),
            _base_update_interval=datetime.timedelta(seconds=30),
            go2rtc_enabled=False,
            detection_manager=None,
            liveview_proxy=None,
            snapshot_cache=None,
            wake_stats={
                "attempts": 2,
                "success": 1,
                "lan_confirmed": 1,
                "timeout": 0,
                "refused": 1,
                "failures": 0,
                "last_cloud_state": "power_off",
                "did": "LEAK_DID_SENTINEL",
                "ip": "203.0.113.9",
                "secret_key": "LEAK_SK_SENTINEL",
            },
        )
        entry.runtime_data = coord
        payload = await diag_mod.async_get_config_entry_diagnostics(None, entry)
        self.assertEqual(
            payload["wake"],
            {
                "attempts": 2,
                "success": 1,
                "lan_confirmed": 1,
                "timeout": 0,
                "refused": 1,
                "failures": 0,
                "last_cloud_state": "power_off",
            },
        )
        serialized = json.dumps(payload)
        self.assertNotIn("SENTINEL_VUID_99", serialized)
        self.assertNotIn("192.0.2.10", serialized)
        self.assertNotIn("LEAK_DID_SENTINEL", serialized)
        self.assertNotIn("203.0.113.9", serialized)
        self.assertNotIn("LEAK_SK_SENTINEL", serialized)


class TestOptionsFlowWakeToggle(unittest.IsolatedAsyncioTestCase):
    async def test_options_flow_exposes_wake_enabled_for_low_power_only(self) -> None:
        # Reuse the comprehensive config_flow loader from test_local_detection.
        tests_dir = str(ROOT / "tests")
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        from test_local_detection import TestConfigFlowQrAndOptions

        cf_mod = TestConfigFlowQrAndOptions()._load_config_flow()

        async def _exec(fn, *args):
            return fn(*args)

        lp_entry = _make_entry(
            data={
                "host": "198.51.100.10",
                "owner_password": "pw",
                "user_id": "123456",
                "login_token": "tok",
                "rtsp_password": "old",
                "is_low_power": True,
            },
            options={"wake_enabled": False},
        )
        flow = cf_mod.OkamOptionsFlow(lp_entry)
        flow.hass = types.SimpleNamespace(
            http=types.SimpleNamespace(ssl_certificate=None),
            async_add_executor_job=_exec,
        )
        form = await flow.async_step_init()
        top_keys = {k.schema: v for k, v in form["data_schema"].schema.items()}
        adv_keys = {k.schema for k in top_keys["advanced"].schema.schema}
        self.assertIn("wake_enabled", adv_keys)

        res = await flow.async_step_init(
            {"rtsp_password": "old", "advanced": {"wake_enabled": True}}
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertIs(res["data"]["wake_enabled"], True)

        # Mains entry omits wake_enabled from Advanced.
        mains_entry = _make_entry(
            entry_id="mains-opt-1",
            data={
                "host": "198.51.100.11",
                "owner_password": "pw",
                "user_id": "123456",
                "login_token": "tok",
                "rtsp_password": "old",
            },
            options={},
        )
        flow_m = cf_mod.OkamOptionsFlow(mains_entry)
        flow_m.hass = flow.hass
        form_m = await flow_m.async_step_init()
        top_m = {k.schema: v for k, v in form_m["data_schema"].schema.items()}
        adv_m = {k.schema for k in top_m["advanced"].schema.schema}
        self.assertNotIn("wake_enabled", adv_m)


if __name__ == "__main__":
    unittest.main()
