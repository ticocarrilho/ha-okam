"""Unit tests for anti-flicker, image tuning, person sensitivity, WiFi, and diagnostics."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

_INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"


class _FakeHomeAssistantError(Exception):
    pass


class _FakeUpdateFailed(Exception):
    pass


def _make_ha_stubs() -> dict[str, types.ModuleType]:
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")

    ha_select = types.ModuleType("homeassistant.components.select")
    ha_select.SelectEntity = type("SelectEntity", (), {})

    ha_number = types.ModuleType("homeassistant.components.number")
    ha_number.NumberEntity = type("NumberEntity", (), {})
    ha_number.NumberMode = SimpleNamespace(SLIDER="slider", BOX="box")

    ha_sensor = types.ModuleType("homeassistant.components.sensor")
    ha_sensor.SensorEntity = type("SensorEntity", (), {})
    ha_sensor.SensorDeviceClass = SimpleNamespace(
        SIGNAL_STRENGTH="signal_strength",
        DATA_RATE="data_rate",
    )
    ha_sensor.SensorStateClass = SimpleNamespace(MEASUREMENT="measurement")

    ha_const = types.ModuleType("homeassistant.const")
    ha_const.SIGNAL_STRENGTH_DECIBELS_MILLIWATT = "dBm"
    ha_const.UnitOfDataRate = SimpleNamespace(KILOBITS_PER_SECOND="kbit/s")

    ha_diag = types.ModuleType("homeassistant.components.diagnostics")

    def _fake_redact(data, to_redact):
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if k in to_redact else _fake_redact(v, to_redact))
                for k, v in data.items()
            }
        return data

    ha_diag.async_redact_data = _fake_redact

    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object

    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = _FakeHomeAssistantError
    ha_exc.ConfigEntryNotReady = Exception

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_entity = types.ModuleType("homeassistant.helpers.entity")
    ha_entity.EntityCategory = SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")

    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_call_later = MagicMock()

    ha_restore = types.ModuleType("homeassistant.helpers.restore_state")

    class _FakeRestoreEntity:
        async def async_added_to_hass(self) -> None:
            pass

        async def async_get_last_state(self):
            return None

    ha_restore.RestoreEntity = _FakeRestoreEntity

    ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _FakeDataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, hass, logger, *, config_entry=None, name="", update_interval=None):
            self.hass = hass
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval

    ha_uc.DataUpdateCoordinator = _FakeDataUpdateCoordinator
    ha_uc.UpdateFailed = _FakeUpdateFailed

    ha_util = types.ModuleType("homeassistant.util")
    ha_dt = types.ModuleType("homeassistant.util.dt")
    ha_dt.now = MagicMock()
    ha_util.dt = ha_dt

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

    const_mod = types.ModuleType("custom_components.okam_local.const")
    const_mod.CONF_LOCAL_DETECTION = "local_detection"
    const_mod.CONF_RESTORE_PENDING = "detection_restore_pending"
    const_mod.DEFAULT_LOCAL_DETECTION = False
    const_mod.CONF_SIDEBAR_PANEL = "sidebar_panel"
    const_mod.DEFAULT_SIDEBAR_PANEL = False
    const_mod.CONF_IS_LOW_POWER = "is_low_power"
    const_mod.CONF_IS_NO_RTSP = "is_no_rtsp"
    const_mod.CONF_WAKE_ENABLED = "wake_enabled"
    const_mod.DEFAULT_WAKE_ENABLED = False
    const_mod.CONF_DETECTION_HOLD_SECONDS = "detection_hold_seconds"
    const_mod.DEFAULT_DETECTION_HOLD_SECONDS = 60
    const_mod.CONF_RTSP_PASSWORD = "rtsp_password"
    const_mod.DEFAULT_DEVICE_PASSWORD = "888888"
    const_mod.POLL_INTERVAL_SECONDS = 30
    const_mod.CONF_DETECTION_BASELINE = "detection_baseline"
    const_mod.CONF_DEVICE_PASSWORD = "device_password"
    const_mod.CONF_EVENT_TOKEN = "event_token"
    const_mod.CONF_HOST = "host"
    const_mod.CONF_LOGIN_TOKEN = "login_token"
    const_mod.CONF_OWNER_PASSWORD = "owner_password"
    const_mod.CONF_P2P_KEY = "p2p_key"
    const_mod.CONF_PPP_FINGERPRINT = "ppp_fingerprint"
    const_mod.CONF_TRANSPORT_UID = "transport_uid"
    const_mod.CONF_USER_ID = "user_id"
    const_mod.CONF_VUID = "vuid"

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object

    entity_mod = types.ModuleType("custom_components.okam_local.entity")

    class _FakeOkamEntity:
        def __init__(self, coordinator, entry_id: str, suffix: str) -> None:
            self.coordinator = coordinator
            self.entry_id = entry_id
            self.suffix = suffix
            self.written_state = 0

        def async_write_ha_state(self) -> None:
            self.written_state += 1

    entity_mod.OkamEntity = _FakeOkamEntity

    return {
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.select": ha_select,
        "homeassistant.components.number": ha_number,
        "homeassistant.components.sensor": ha_sensor,
        "homeassistant.const": ha_const,
        "homeassistant.components.diagnostics": ha_diag,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.entity": ha_entity,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.restore_state": ha_restore,
        "homeassistant.helpers.update_coordinator": ha_uc,
        "homeassistant.util": ha_util,
        "homeassistant.util.dt": ha_dt,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.const": const_mod,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.entity": entity_mod,
    }


def _load_module(full_name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(full_name, _INTEGRATION_DIR / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_platform(module_name: str, filename: str):
    """Import a single platform module with minimal Home Assistant stubs."""
    with patch.dict(sys.modules, _make_ha_stubs()):
        return _load_module(f"custom_components.okam_local.{module_name}", filename)


def _load_coordinator_suite():
    """Import coordinator together with okam subpackage using minimal HA stubs."""
    stubs = _make_ha_stubs()
    stubs.pop("custom_components.okam_local.coordinator", None)
    with patch.dict(sys.modules, stubs):
        _load_module("custom_components.okam_local.okam", "okam/__init__.py")
        _load_module("custom_components.okam_local.okam.cipher", "okam/cipher.py")
        session_mod = _load_module("custom_components.okam_local.okam.session", "okam/session.py")
        _load_module("custom_components.okam_local.okam.commands", "okam/commands.py")
        nvr_mod = _load_module("custom_components.okam_local.okam.nvr", "okam/nvr.py")
        _load_module("custom_components.okam_local.okam.onvif", "okam/onvif.py")
        coord_mod = _load_module("custom_components.okam_local.coordinator", "coordinator.py")
        diag_mod = _load_module("custom_components.okam_local.diagnostics", "diagnostics.py")
    return coord_mod, session_mod, nvr_mod, diag_mod


def _make_coord(
    *,
    is_coexist: bool = False,
    have_motor: str = "1",
    camera_params: dict[str, str] | None = None,
    humanoid_sensitive: str | None = None,
    clock_12h_mode: str | None = None,
    guard_preset: str | None = None,
    ir_led_brightness: str | None = None,
    status: dict[str, str] | None = None,
    wifi_rssi: int | None = None,
    wifi_ssid: str | None = None,
) -> MagicMock:
    coord = MagicMock()
    coord.is_coexist = is_coexist
    base_status = {"haveMotor": have_motor, "haveHorn": "1", "haveMic": "1"}
    if status is not None:
        base_status.update(status)
    coord.data = SimpleNamespace(
        status=base_status,
        camera_params=dict(camera_params or {}),
        humanoid_sensitive=humanoid_sensitive,
        clock_12h_mode=clock_12h_mode,
        guard_preset=guard_preset,
        ir_led_brightness=ir_led_brightness,
        wifi_rssi=wifi_rssi,
        wifi_ssid=wifi_ssid,
        ircut="0",
        night_mode="0",
    )
    coord.async_command = AsyncMock()
    coord.async_request_refresh = AsyncMock()
    coord.async_request_heavy_refresh = AsyncMock()
    return coord


class TestImageAndAiControls(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.select_mod = _load_platform("select", "select.py")
        cls.number_mod = _load_platform("number", "number.py")
        cls.sensor_mod = _load_platform("sensor", "sensor.py")
        cls.coord_mod, cls.session_mod, cls.nvr_mod, cls.diag_mod = _load_coordinator_suite()

    async def test_select_setup_anti_flicker_and_sensitivity_behavior(self) -> None:
        added_owner = []
        coord = _make_coord(
            is_coexist=False,
            camera_params={"mode": "1"},
            humanoid_sensitive="2",
        )
        entry = SimpleNamespace(entry_id="e1", runtime_data=coord)
        await self.select_mod.async_setup_entry(None, entry, added_owner.extend)
        by_suffix = {e.suffix: e for e in added_owner}
        self.assertIn("anti_flicker", by_suffix)
        self.assertIn("humanoid_sensitivity", by_suffix)

        added_coexist = []
        coord_cx = _make_coord(is_coexist=True)
        entry_cx = SimpleNamespace(entry_id="e2", runtime_data=coord_cx)
        await self.select_mod.async_setup_entry(None, entry_cx, added_coexist.extend)
        cx_suffixes = {e.suffix for e in added_coexist}
        self.assertNotIn("anti_flicker", cx_suffixes)
        self.assertNotIn("humanoid_sensitivity", cx_suffixes)

        ent = by_suffix["anti_flicker"]
        self.assertEqual(ent._attr_name, "Anti-flicker")
        self.assertEqual(ent._attr_translation_key, "anti_flicker")
        self.assertEqual(ent._attr_icon, "mdi:sine-wave")
        self.assertEqual(ent._attr_entity_category, "config")
        self.assertFalse(ent._attr_entity_registry_enabled_default)
        self.assertEqual(ent._attr_options, ["auto", "50_hz", "60_hz"])
        self.assertEqual(ent.current_option, "50_hz")

        coord.data.camera_params["mode"] = "99"
        self.assertIsNone(ent.current_option)
        del coord.data.camera_params["mode"]
        self.assertIsNone(ent.current_option)

        await ent.async_select_option("60_hz")
        self.assertEqual(coord.data.camera_params["mode"], "2")
        client = MagicMock()
        sess = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.anti_flicker_mode.assert_called_once_with(sess, 2)
        coord.async_request_heavy_refresh.assert_awaited_once()

        with self.assertRaises(_FakeHomeAssistantError):
            await ent.async_select_option("invalid")

        # Person sensitivity select (0..3 -> level_0..level_3)
        coord.async_command.reset_mock()
        coord.async_request_heavy_refresh.reset_mock()
        sens = by_suffix["humanoid_sensitivity"]
        self.assertEqual(sens._attr_name, "Person sensitivity")
        self.assertEqual(sens._attr_translation_key, "humanoid_sensitivity")
        self.assertEqual(sens._attr_icon, "mdi:gauge")
        self.assertEqual(sens._attr_entity_category, "config")
        self.assertEqual(sens._attr_options, ["level_0", "level_1", "level_2", "level_3"])
        self.assertEqual(sens.current_option, "level_2")

        coord.data.humanoid_sensitive = "9"
        self.assertIsNone(sens.current_option)
        coord.data.humanoid_sensitive = ""
        self.assertIsNone(sens.current_option)
        coord.data.humanoid_sensitive = None
        self.assertIsNone(sens.current_option)

        await sens.async_select_option("level_1")
        self.assertEqual(coord.data.humanoid_sensitive, "1")
        client = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.humanoid_sensitivity.assert_called_once_with(sess, 1)
        coord.async_request_heavy_refresh.assert_awaited_once()

        with self.assertRaises(_FakeHomeAssistantError):
            await sens.async_select_option("high")

    async def test_select_clock_time_and_date_format_behavior(self) -> None:
        added_owner = []
        coord = _make_coord(is_coexist=False, clock_12h_mode="0")
        entry = SimpleNamespace(entry_id="e1", runtime_data=coord)
        await self.select_mod.async_setup_entry(None, entry, added_owner.extend)
        by_suffix = {e.suffix: e for e in added_owner}
        self.assertIn("clock_time_format", by_suffix)
        self.assertIn("clock_date_format", by_suffix)

        added_coexist = []
        coord_cx = _make_coord(is_coexist=True)
        entry_cx = SimpleNamespace(entry_id="e2", runtime_data=coord_cx)
        await self.select_mod.async_setup_entry(None, entry_cx, added_coexist.extend)
        cx_suffixes = {e.suffix for e in added_coexist}
        self.assertNotIn("clock_time_format", cx_suffixes)
        self.assertNotIn("clock_date_format", cx_suffixes)

        # Clock time format (readback + write)
        tf = by_suffix["clock_time_format"]
        self.assertEqual(tf._attr_name, "Clock time format")
        self.assertEqual(tf._attr_translation_key, "clock_time_format")
        self.assertEqual(tf._attr_entity_category, "config")
        self.assertFalse(tf._attr_entity_registry_enabled_default)
        self.assertEqual(tf._attr_options, ["24_hours", "12_hours"])
        self.assertEqual(tf.current_option, "24_hours")

        coord.data.clock_12h_mode = "1"
        self.assertEqual(tf.current_option, "12_hours")
        for missing in (None, "", "2"):
            coord.data.clock_12h_mode = missing
            self.assertIsNone(tf.current_option)

        await tf.async_select_option("12_hours")
        self.assertEqual(coord.data.clock_12h_mode, "1")
        self.assertEqual(tf.written_state, 1)
        client = MagicMock()
        sess = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.clock_time_format.assert_called_once_with(sess, 1)
        coord.async_request_heavy_refresh.assert_awaited_once()

        await tf.async_select_option("24_hours")
        self.assertEqual(coord.data.clock_12h_mode, "0")
        client = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.clock_time_format.assert_called_once_with(sess, 0)

        with self.assertRaises(_FakeHomeAssistantError):
            await tf.async_select_option("invalid")

        # Clock date format (RestoreEntity, assumed state, no readback)
        coord.async_command.reset_mock()
        coord.async_request_heavy_refresh.reset_mock()
        df = by_suffix["clock_date_format"]
        self.assertEqual(df._attr_name, "Clock date format")
        self.assertEqual(df._attr_translation_key, "clock_date_format")
        self.assertEqual(df._attr_entity_category, "config")
        self.assertFalse(df._attr_entity_registry_enabled_default)
        self.assertTrue(df._attr_assumed_state)
        self.assertEqual(
            df._attr_options, ["year_month_day", "month_day_year", "day_month_year"]
        )
        self.assertIsNone(df.current_option)

        # Restoring None or an invalid state keeps current_option None
        with patch.object(df, "async_get_last_state", new=AsyncMock(return_value=None)):
            await df.async_added_to_hass()
        self.assertIsNone(df.current_option)

        with patch.object(
            df,
            "async_get_last_state",
            new=AsyncMock(return_value=SimpleNamespace(state="unknown")),
        ):
            await df.async_added_to_hass()
        self.assertIsNone(df.current_option)

        # Restoring a valid state populates current_option
        with patch.object(
            df,
            "async_get_last_state",
            new=AsyncMock(return_value=SimpleNamespace(state="month_day_year")),
        ):
            await df.async_added_to_hass()
        self.assertEqual(df.current_option, "month_day_year")

        # Selecting options writes param=34, stores state, does not force heavy refresh
        for idx, (opt, expected_mode) in enumerate(
            [
                ("year_month_day", 0),
                ("month_day_year", 1),
                ("day_month_year", 2),
            ],
            start=1,
        ):
            await df.async_select_option(opt)
            self.assertEqual(df.current_option, opt)
            self.assertEqual(df.written_state, idx)
            client = MagicMock()
            coord.async_command.call_args.args[0](client, sess)
            client.clock_date_format.assert_called_once_with(sess, expected_mode)
        coord.async_request_heavy_refresh.assert_not_awaited()

        with self.assertRaises(_FakeHomeAssistantError):
            await df.async_select_option("iso")

    async def test_select_default_preset_behavior_and_gating(self) -> None:
        added_owner = []
        coord = _make_coord(is_coexist=False, have_motor="1", guard_preset="0")
        entry = SimpleNamespace(entry_id="e1", runtime_data=coord)
        await self.select_mod.async_setup_entry(None, entry, added_owner.extend)
        by_suffix = {e.suffix: e for e in added_owner}
        self.assertIn("default_preset", by_suffix)

        added_fixed = []
        coord_fixed = _make_coord(is_coexist=False, have_motor="0", guard_preset="0")
        entry_fixed = SimpleNamespace(entry_id="e_fixed", runtime_data=coord_fixed)
        await self.select_mod.async_setup_entry(None, entry_fixed, added_fixed.extend)
        self.assertNotIn("default_preset", {e.suffix for e in added_fixed})

        added_coexist = []
        coord_cx = _make_coord(is_coexist=True, have_motor="1", guard_preset="0")
        entry_cx = SimpleNamespace(entry_id="e_cx", runtime_data=coord_cx)
        await self.select_mod.async_setup_entry(None, entry_cx, added_coexist.extend)
        self.assertNotIn("default_preset", {e.suffix for e in added_coexist})

        dp = by_suffix["default_preset"]
        self.assertEqual(dp._attr_name, "Default preset")
        self.assertEqual(dp._attr_translation_key, "default_preset")
        self.assertEqual(dp._attr_entity_category, "config")
        self.assertTrue(getattr(dp, "_attr_entity_registry_enabled_default", True))
        self.assertEqual(
            dp._attr_options,
            ["off", "preset_1", "preset_2", "preset_3", "preset_4", "preset_5"],
        )
        self.assertEqual(dp.current_option, "off")

        coord.data.guard_preset = "3"
        self.assertEqual(dp.current_option, "preset_3")
        for missing in (None, "", "6", "-1"):
            coord.data.guard_preset = missing
            self.assertIsNone(dp.current_option)

        await dp.async_select_option("preset_2")
        self.assertEqual(coord.data.guard_preset, "2")
        self.assertEqual(dp.written_state, 1)
        client = MagicMock()
        sess = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.set_guard_preset.assert_called_once_with(sess, 2)
        coord.async_request_heavy_refresh.assert_awaited_once()
        coord.async_request_refresh.assert_not_awaited()

        # When get_status provides watch_preset, select uses fast refresh instead of heavy.
        coord.async_request_heavy_refresh.reset_mock()
        coord.data.status["watch_preset"] = "2"
        await dp.async_select_option("off")
        self.assertEqual(coord.data.guard_preset, "0")
        self.assertEqual(coord.data.status["watch_preset"], "0")
        client = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.set_guard_preset.assert_called_once_with(sess, 0)
        coord.async_request_refresh.assert_awaited_once()
        coord.async_request_heavy_refresh.assert_not_awaited()

        with self.assertRaises(_FakeHomeAssistantError):
            await dp.async_select_option("invalid")

    async def test_sensor_setup_firmware_stream_and_coexist_gating(self) -> None:
        added_owner = []
        coord = _make_coord(
            is_coexist=False,
            status={"haveWifi": "1", "app_version": "ZH161.8.53.31"},
            camera_params={
                "enc_bitrate": "1024",
                "enc_framerate": "15",
                "sub_enc_bitrate": "512",
                "sub_enc_framerate": "10",
            },
            wifi_rssi=-55,
            wifi_ssid="HomeWiFi",
        )
        entry = SimpleNamespace(entry_id="e1", runtime_data=coord)
        await self.sensor_mod.async_setup_entry(None, entry, added_owner.extend)
        by_suffix = {e.suffix: e for e in added_owner}
        self.assertEqual(
            set(by_suffix),
            {
                "cpu",
                "mem",
                "users",
                "firmware_version",
                "wifi_network",
                "wifi_rssi",
                "main_bitrate",
                "main_fps",
                "sub_bitrate",
                "sub_fps",
            },
        )

        wifi_net = by_suffix["wifi_network"]
        self.assertEqual(wifi_net._attr_name, "WiFi network")
        self.assertEqual(wifi_net._attr_entity_category, "diagnostic")
        self.assertFalse(hasattr(wifi_net, "_attr_device_class"))
        self.assertFalse(hasattr(wifi_net, "_attr_state_class"))
        self.assertEqual(wifi_net.native_value, "HomeWiFi")
        coord.data.wifi_ssid = ""
        self.assertIsNone(wifi_net.native_value)
        coord.data.wifi_ssid = "  "
        self.assertIsNone(wifi_net.native_value)
        coord.data.wifi_ssid = 123
        self.assertIsNone(wifi_net.native_value)
        coord.data.wifi_ssid = None
        self.assertIsNone(wifi_net.native_value)

        fw = by_suffix["firmware_version"]
        self.assertEqual(fw._attr_name, "Firmware version")
        self.assertEqual(fw._attr_entity_category, "diagnostic")
        self.assertFalse(hasattr(fw, "_attr_device_class"))
        self.assertFalse(hasattr(fw, "_attr_state_class"))
        self.assertEqual(fw.native_value, "ZH161.8.53.31")
        coord.data.status["app_version"] = "  "
        self.assertIsNone(fw.native_value)
        del coord.data.status["app_version"]
        self.assertIsNone(fw.native_value)

        for suf, key, expected_val, expected_unit, expected_dc in (
            ("main_bitrate", "enc_bitrate", 1024, "kbit/s", "data_rate"),
            ("main_fps", "enc_framerate", 15, "fps", None),
            ("sub_bitrate", "sub_enc_bitrate", 512, "kbit/s", "data_rate"),
            ("sub_fps", "sub_enc_framerate", 10, "fps", None),
        ):
            ent = by_suffix[suf]
            self.assertEqual(ent._attr_entity_category, "diagnostic")
            self.assertEqual(ent._attr_state_class, "measurement")
            self.assertEqual(ent._attr_native_unit_of_measurement, expected_unit)
            self.assertEqual(getattr(ent, "_attr_device_class", None), expected_dc)
            self.assertEqual(ent.native_value, expected_val)

            coord.data.camera_params[key] = "bad"
            self.assertIsNone(ent.native_value)
            coord.data.camera_params[key] = "-1"
            self.assertIsNone(ent.native_value)
            coord.data.camera_params[key] = ""
            self.assertIsNone(ent.native_value)
            del coord.data.camera_params[key]
            self.assertIsNone(ent.native_value)

        # Wired owner camera skips wifi sensors but keeps firmware and stream sensors
        added_wired = []
        coord_wired = _make_coord(is_coexist=False, status={"haveWifi": "0"})
        await self.sensor_mod.async_setup_entry(
            None, SimpleNamespace(entry_id="ew", runtime_data=coord_wired), added_wired.extend
        )
        wired_suffixes = {e.suffix for e in added_wired}
        self.assertNotIn("wifi_network", wired_suffixes)
        self.assertNotIn("wifi_rssi", wired_suffixes)
        self.assertIn("firmware_version", wired_suffixes)
        self.assertIn("main_bitrate", wired_suffixes)

        # Coexist mode keeps firmware_version but excludes wifi_rssi and stream sensors
        added_cx = []
        coord_cx = _make_coord(
            is_coexist=True,
            status={"haveWifi": "1", "app_version": "ZH161.8.53.31"},
            camera_params={"enc_bitrate": "1024", "enc_framerate": "15"},
        )
        await self.sensor_mod.async_setup_entry(
            None, SimpleNamespace(entry_id="e2", runtime_data=coord_cx), added_cx.extend
        )
        cx_by_suffix = {e.suffix: e for e in added_cx}
        self.assertEqual(
            set(cx_by_suffix), {"cpu", "mem", "users", "firmware_version"}
        )
        self.assertEqual(cx_by_suffix["firmware_version"].native_value, "ZH161.8.53.31")

    async def test_number_setup_and_image_sliders_behavior(self) -> None:
        added_owner = []
        coord = _make_coord(
            is_coexist=False,
            camera_params={
                "vbright": "128",
                "vcontrast": "140",
                "vsaturation": "120",
            },
            ir_led_brightness="60",
        )
        entry = SimpleNamespace(entry_id="e1", runtime_data=coord)
        await self.number_mod.async_setup_entry(None, entry, added_owner.extend)
        by_suffix = {e.suffix: e for e in added_owner}
        for suf in ("brightness", "contrast", "saturation"):
            self.assertIn(suf, by_suffix)
            self.assertEqual(by_suffix[suf]._attr_entity_category, "config")
            self.assertEqual(by_suffix[suf]._attr_mode, "slider")
            self.assertEqual(by_suffix[suf]._attr_native_min_value, 0.0)
            self.assertEqual(by_suffix[suf]._attr_native_max_value, 255.0)
        self.assertNotIn("humanoid_sensitivity", by_suffix)
        self.assertIn("ir_light_brightness", by_suffix)

        added_coexist = []
        coord_cx = _make_coord(is_coexist=True)
        entry_cx = SimpleNamespace(entry_id="e2", runtime_data=coord_cx)
        await self.number_mod.async_setup_entry(None, entry_cx, added_coexist.extend)
        cx_suffixes = {e.suffix for e in added_coexist}
        for suf in (
            "brightness",
            "contrast",
            "saturation",
            "ir_light_brightness",
            "motion_hold_seconds",
        ):
            self.assertNotIn(suf, cx_suffixes)

        ir = by_suffix["ir_light_brightness"]
        self.assertEqual(ir._attr_name, "IR light brightness")
        self.assertEqual(ir._attr_entity_category, "config")
        self.assertEqual(ir._attr_mode, "slider")
        self.assertEqual(ir._attr_native_min_value, 0.0)
        self.assertEqual(ir._attr_native_max_value, 100.0)
        self.assertEqual(ir._attr_native_unit_of_measurement, "%")
        self.assertEqual(ir.native_value, 60.0)

        coord.async_command.reset_mock()
        coord.async_request_heavy_refresh.reset_mock()
        await ir.async_set_native_value(120.0)
        self.assertEqual(coord.data.ir_led_brightness, "100")
        self.assertEqual(ir.written_state, 1)
        client = MagicMock()
        sess = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.ir_led_brightness.assert_called_once_with(sess, 100)
        coord.async_request_heavy_refresh.assert_awaited_once()

        coord.data.ir_led_brightness = "bad"
        self.assertIsNone(ir.native_value)
        coord.data.ir_led_brightness = None
        self.assertIsNone(ir.native_value)
        coord.data.ir_led_brightness = "150"
        self.assertEqual(ir.native_value, 100.0)
        coord.data.ir_led_brightness = "-5"
        self.assertEqual(ir.native_value, 0.0)

        for suf, key, method, expected_val, new_input, expected_int in (
            ("brightness", "vbright", "brightness", 128.0, 180.4, 180),
            ("contrast", "vcontrast", "contrast", 140.0, 200.0, 200),
            ("saturation", "vsaturation", "saturation", 120.0, 300.0, 255),
        ):
            ent = by_suffix[suf]
            self.assertEqual(ent.native_value, expected_val)
            coord.async_command.reset_mock()
            coord.async_request_heavy_refresh.reset_mock()
            await ent.async_set_native_value(new_input)
            self.assertEqual(coord.data.camera_params[key], str(expected_int))
            client = MagicMock()
            sess = MagicMock()
            coord.async_command.call_args.args[0](client, sess)
            getattr(client, method).assert_called_once_with(sess, expected_int)
            coord.async_request_heavy_refresh.assert_awaited_once()

        # Non-numeric / missing / out-of-range readbacks
        coord.data.camera_params["vbright"] = "bad"
        self.assertIsNone(by_suffix["brightness"].native_value)
        del coord.data.camera_params["vbright"]
        self.assertIsNone(by_suffix["brightness"].native_value)
        coord.data.camera_params["vcontrast"] = "999"
        self.assertEqual(by_suffix["contrast"].native_value, 255.0)
        coord.data.camera_params["vsaturation"] = "-10"
        self.assertEqual(by_suffix["saturation"].native_value, 0.0)

    def test_coordinator_poll_parses_and_preserves_image_sensitivity_and_wifi(self) -> None:
        creds = self.session_mod.Credentials(
            host="198.51.100.10", owner_password="pw", user_id="123456"
        )
        entry = SimpleNamespace(entry_id="e1", title="Cam", data={}, options={})
        coord = self.coord_mod.OkamCoordinator(MagicMock(), entry, creds)

        client = MagicMock()
        client.get_status.return_value = SimpleNamespace(raw={"haveWifi": "1"})
        client.get_camera_params.return_value = {
            "mode": "1",
            "vbright": "130",
            "vcontrast": "125",
            "vsaturation": "140",
            "ircut": "1",
            "night_vision_mode": "2",
        }
        client.light_state.return_value = SimpleNamespace(on=False, siren_status="0")
        client.request.return_value = {"whiteled": "75"}
        client.tracking_status.return_value = {"enable": "1"}
        client.hide_led_status.return_value = {"hide_led_disable": "0"}
        client.pd_config_status.return_value = {"bHumanoidFrame": "1", "sensitive": "2"}
        client.clock_time_format_status.return_value = {"osd_12h_mode": "1"}
        client.get_guard_preset.return_value = 3
        client.ir_led_brightness_status.return_value = "65"
        client.motion_and_wifi_params.return_value = ("1", "HomeWiFi")
        client.wifi_rssi.side_effect = [None, -53]
        coord.client = client

        session_obj = MagicMock()
        nvr_mock = MagicMock()
        nvr_mock.get_osd.side_effect = self.nvr_mod.NvrError("no osd")
        with (
            patch.object(coord, "_ensure_session", return_value=session_obj),
            patch.object(self.coord_mod, "OkamNvrClient", return_value=nvr_mock),
        ):
            # Poll 1: heavy poll parses camera_params, sensitive, wifi_ssid,
            # triggers wifi_scan once when wifi_rssi returns None, and re-reads in same session.
            coord.data = coord._poll()
            self.assertEqual(coord.data.humanoid_sensitive, "2")
            self.assertEqual(coord.data.clock_12h_mode, "1")
            self.assertEqual(coord.data.guard_preset, "3")
            self.assertEqual(coord.data.ir_led_brightness, "65")
            self.assertEqual(coord.data.wifi_ssid, "HomeWiFi")
            self.assertEqual(coord.data.wifi_rssi, -53)
            self.assertEqual(coord.data.camera_params["mode"], "1")
            self.assertEqual(coord.data.camera_params["vbright"], "130")
            self.assertEqual(client.wifi_rssi.call_count, 2)
            client.wifi_scan.assert_called_once_with(session_obj)
            self.assertEqual(client.wifi_rssi.call_args_list[0].args, (session_obj,))
            self.assertEqual(client.wifi_rssi.call_args_list[1].args, (session_obj,))

            # Poll 2: light poll skips heavy calls and preserves values
            client.get_camera_params.reset_mock()
            client.pd_config_status.reset_mock()
            client.clock_time_format_status.reset_mock()
            client.get_guard_preset.reset_mock()
            client.ir_led_brightness_status.reset_mock()
            client.motion_and_wifi_params.reset_mock()
            client.wifi_rssi.reset_mock()
            client.wifi_scan.reset_mock()
            coord.data = coord._poll()
            client.get_camera_params.assert_not_called()
            client.pd_config_status.assert_not_called()
            client.clock_time_format_status.assert_not_called()
            client.get_guard_preset.assert_not_called()
            client.ir_led_brightness_status.assert_not_called()
            client.motion_and_wifi_params.assert_not_called()
            client.wifi_rssi.assert_not_called()
            client.wifi_scan.assert_not_called()
            self.assertEqual(coord.data.humanoid_sensitive, "2")
            self.assertEqual(coord.data.clock_12h_mode, "1")
            self.assertEqual(coord.data.guard_preset, "3")
            self.assertEqual(coord.data.ir_led_brightness, "65")
            self.assertEqual(coord.data.wifi_ssid, "HomeWiFi")
            self.assertEqual(coord.data.wifi_rssi, -53)
            self.assertEqual(coord.data.camera_params["mode"], "1")
            self.assertEqual(coord.data.camera_params["vbright"], "130")

            # Poll 3 (forced heavy): populated wifi_rssi does NOT trigger wifi_scan;
            # missing/empty sensitive or OkamError preserves prior state.
            coord._force_heavy = True
            client.get_camera_params.side_effect = self.session_mod.OkamError("timeout")
            client.pd_config_status.return_value = {"bHumanoidFrame": "1", "sensitive": ""}
            client.clock_time_format_status.return_value = {"osd_12h_mode": "2"}
            client.get_guard_preset.return_value = None
            client.ir_led_brightness_status.return_value = "101"
            client.motion_and_wifi_params.return_value = ("1", None)
            client.wifi_rssi.side_effect = None
            client.wifi_rssi.return_value = -58
            coord.data = coord._poll()
            client.wifi_scan.assert_not_called()
            self.assertEqual(coord.data.humanoid_sensitive, "2")
            self.assertEqual(coord.data.clock_12h_mode, "1")
            self.assertEqual(coord.data.guard_preset, "3")
            self.assertEqual(coord.data.ir_led_brightness, "65")
            self.assertEqual(coord.data.wifi_ssid, "HomeWiFi")
            self.assertEqual(coord.data.wifi_rssi, -58)
            self.assertEqual(coord.data.camera_params["mode"], "1")
            self.assertEqual(coord.data.camera_params["vbright"], "130")

            # Poll 4 (forced heavy): pd_config_status, clock_time_format_status,
            # motion_and_wifi_params, and wifi_scan failures preserve prior state.
            coord._force_heavy = True
            client.pd_config_status.side_effect = self.session_mod.OkamError("timeout")
            client.clock_time_format_status.side_effect = self.session_mod.OkamError("timeout")
            client.get_guard_preset.side_effect = self.session_mod.OkamError("timeout")
            client.ir_led_brightness_status.side_effect = self.session_mod.OkamError("timeout")
            client.motion_and_wifi_params.side_effect = self.session_mod.OkamError("timeout")
            client.wifi_rssi.side_effect = None
            client.wifi_rssi.return_value = None
            client.wifi_scan.side_effect = self.session_mod.OkamError("scan failed")
            coord.data = coord._poll()
            self.assertEqual(coord.data.humanoid_sensitive, "2")
            self.assertEqual(coord.data.clock_12h_mode, "1")
            self.assertEqual(coord.data.guard_preset, "3")
            self.assertEqual(coord.data.ir_led_brightness, "65")
            self.assertEqual(coord.data.wifi_ssid, "HomeWiFi")
            self.assertEqual(coord.data.wifi_rssi, -58)

            # Poll 5 (wired + fixed camera, haveWifi="0", haveMotor="0"):
            # skips wifi_rssi, wifi_scan, and get_guard_preset fallback.
            coord._force_heavy = True
            client.get_status.return_value = SimpleNamespace(
                raw={"haveWifi": "0", "haveMotor": "0"}
            )
            client.wifi_rssi.reset_mock()
            client.wifi_scan.reset_mock()
            client.get_guard_preset.reset_mock()
            coord.data = coord._poll()
            client.wifi_rssi.assert_not_called()
            client.wifi_scan.assert_not_called()
            client.get_guard_preset.assert_not_called()

            # Poll 6 (watch_preset in get_status on heavy poll): reads watch_preset
            # directly without calling get_guard_preset, including firmware slots 6..16.
            coord._force_heavy = True
            client.get_status.return_value = SimpleNamespace(
                raw={"haveWifi": "0", "haveMotor": "1", "watch_preset": "7"}
            )
            client.get_guard_preset.reset_mock()
            coord.data = coord._poll()
            client.get_guard_preset.assert_not_called()
            self.assertEqual(coord.data.guard_preset, "7")

            # Poll 7 (light poll with watch_preset in get_status): updates directly.
            client.get_status.return_value = SimpleNamespace(
                raw={"haveWifi": "0", "haveMotor": "1", "watch_preset": "4"}
            )
            client.get_guard_preset.reset_mock()
            coord.data = coord._poll()
            client.get_guard_preset.assert_not_called()
            self.assertEqual(coord.data.guard_preset, "4")

    def test_coexist_heavy_poll_skips_privileged_cgis(self) -> None:
        creds = self.session_mod.Credentials(
            host="198.51.100.10", owner_password="ex_pw", user_id=""
        )
        entry = SimpleNamespace(entry_id="e1", title="Cam", data={}, options={})
        coord = self.coord_mod.OkamCoordinator(MagicMock(), entry, creds)
        self.assertTrue(coord.is_coexist)

        client = MagicMock()
        client.get_status.return_value = SimpleNamespace(raw={"haveWifi": "1"})
        coord.client = client
        session_obj = MagicMock()
        nvr_mock = MagicMock()
        nvr_mock.get_osd.side_effect = self.nvr_mod.NvrError("no osd")
        with (
            patch.object(coord, "_ensure_session", return_value=session_obj),
            patch.object(self.coord_mod, "OkamNvrClient", return_value=nvr_mock),
        ):
            coord.data = coord._poll()

        client.get_status.assert_called_once_with(session_obj)
        client.get_camera_params.assert_not_called()
        client.pd_config_status.assert_not_called()
        client.clock_time_format_status.assert_not_called()
        client.get_guard_preset.assert_not_called()
        client.ir_led_brightness_status.assert_not_called()
        client.motion_and_wifi_params.assert_not_called()
        client.wifi_rssi.assert_not_called()
        client.wifi_scan.assert_not_called()
        self.assertIsNone(coord.data.clock_12h_mode)
        self.assertIsNone(coord.data.guard_preset)
        self.assertIsNone(coord.data.ir_led_brightness)
        self.assertIsNone(coord.data.wifi_ssid)
        self.assertIsNone(coord.data.wifi_rssi)

    async def test_diagnostics_redacts_wifi_ssid_go2rtc_url_and_secrets(self) -> None:
        for key in (
            "wifi_ssid",
            "ssid",
            "go2rtc_url",
            "wifi_wpa_psk",
            "wpa_psk",
            "owner_password",
            "login_token",
            "WebPwd",
            "ppp_fingerprint",
        ):
            self.assertIn(key, self.diag_mod.TO_REDACT)

        data = self.coord_mod.OkamData(
            status={
                "haveWifi": "1",
                "wifi_ssid": "HomeWiFi",
                "ssid": "LegacySSID",
                "wifi_wpa_psk": "top_secret_psk",
                "wpa_psk": "legacy_psk",
            },
            camera_params={"WebPwd": "rtsp_secret", "vbright": "128"},
            wifi_ssid="HomeWiFi",
        )
        coord = SimpleNamespace(
            data=data,
            last_update_success=True,
            update_interval=None,
            go2rtc_enabled=False,
            detection_manager=None,
        )
        entry = SimpleNamespace(
            data={
                "host": "198.51.100.10",
                "owner_password": "pw",
                "login_token": "tok",
                "ppp_fingerprint": "00000102030405064141413100000000",
            },
            options={"go2rtc_url": "http://user:pass@127.0.0.1:1984"},
            runtime_data=coord,
        )
        diag = await self.diag_mod.async_get_config_entry_diagnostics(None, entry)
        self.assertNotIn("wifi_ssid", diag["state"])
        self.assertEqual(diag["status"]["wifi_ssid"], "**REDACTED**")
        self.assertEqual(diag["status"]["ssid"], "**REDACTED**")
        self.assertEqual(diag["status"]["wifi_wpa_psk"], "**REDACTED**")
        self.assertEqual(diag["status"]["wpa_psk"], "**REDACTED**")
        self.assertEqual(diag["entry"]["options"]["go2rtc_url"], "**REDACTED**")
        self.assertEqual(diag["camera_params"]["WebPwd"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"]["owner_password"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"]["login_token"], "**REDACTED**")
        self.assertEqual(diag["entry"]["data"]["ppp_fingerprint"], "**REDACTED**")

        serialized = str(diag)
        self.assertNotIn("HomeWiFi", serialized)
        self.assertNotIn("LegacySSID", serialized)
        self.assertNotIn("user:pass", serialized)

        # Ethernet-only camera with no SSID still omits wifi_ssid cleanly
        data.wifi_ssid = None
        diag_eth = await self.diag_mod.async_get_config_entry_diagnostics(None, entry)
        self.assertNotIn("wifi_ssid", diag_eth["state"])


def _load_init_module():
    """Import custom_components.okam_local.__init__ with minimal HA stubs."""
    stubs = _make_ha_stubs()
    vol_mod = types.ModuleType("voluptuous")
    vol_mod.Required = lambda k, **_kw: k
    vol_mod.Optional = lambda k, **_kw: k
    vol_mod.In = lambda vals: vals
    vol_mod.All = lambda *args: args
    vol_mod.Coerce = lambda t: t
    vol_mod.Range = lambda **_kw: None
    vol_mod.Length = lambda **_kw: None
    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_web = types.ModuleType("aiohttp.web")
    aiohttp_web.Request = object
    aiohttp_web.Response = object
    aiohttp_mod.web = aiohttp_web
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.Platform = SimpleNamespace(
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
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    stubs["homeassistant.config_entries"].SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
    stubs["homeassistant.core"].ServiceCall = object
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_cv.make_entity_service_schema = lambda schema: schema
    ha_cv.boolean = bool
    ha_cv.string = str
    ha_df = types.ModuleType("homeassistant.helpers.discovery_flow")
    ha_df.async_create_flow = MagicMock()
    ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_er.async_get = MagicMock()
    ha_er.async_entries_for_config_entry = MagicMock()
    stubs["homeassistant.helpers.event"].async_track_time_interval = MagicMock()

    local_det_mod = types.ModuleType("custom_components.okam_local.local_detection")
    local_det_mod.LocalDetectionManager = object
    disc_mod = types.ModuleType("custom_components.okam_local.okam.discovery")
    disc_mod.discover = MagicMock()
    disc_mod.discover_pppp_with_fingerprints = MagicMock(return_value=([], {}))
    disc_mod.discover_pppp_with_details = MagicMock(return_value=([], {}, {}))
    disc_mod.discover_hlp2p = MagicMock(return_value={})
    disc_mod.format_pppp_fingerprint_key = lambda fp: f"ppp:{fp.strip().lower()}" if (fp or "").strip() else ""
    disc_mod.merge_discovery = lambda p, h: (sorted(set(p) | set(h)), dict(h))
    disc_mod.merge_discovery_with_fingerprints = lambda p, h, f=None: (
        sorted(set(p) | set(h) | set(f or {})),
        dict(h),
        dict(f or {}),
    )
    disc_mod.filter_unconfigured_cameras = lambda hs, us, ch, cu: (
        [h for h in hs if h not in ch and us.get(h, "") not in cu],
        {h: u for h, u in us.items() if h not in ch and u not in cu},
    )
    disc_mod.filter_unconfigured_with_fingerprints = lambda hs, us, ch, cu, ppp_fingerprints=None, configured_host_fps=None: (
        [h for h in hs if h not in ch and us.get(h, "") not in cu],
        {h: u for h, u in us.items() if h not in ch and u not in cu},
        dict(ppp_fingerprints or {}),
    )
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32
    cipher_mod = types.ModuleType("custom_components.okam_local.okam.cipher")
    cipher_mod.DEFAULT_P2P_KEY = "vstarcam2019"
    cipher_mod.normalize_p2p_key = lambda k: (k or "").strip() or "vstarcam2019"
    session_mod = types.ModuleType("custom_components.okam_local.okam.session")
    session_mod.Credentials = object
    const_mod = stubs["custom_components.okam_local.const"]
    const_mod.CONF_NAME = "name"
    const_mod.DOMAIN = "okam_local"
    const_mod.MANUFACTURER = "O-KAM"
    const_mod.FLEET_DISCOVERY_THRESHOLD = 4
    const_mod.FLEET_DISCOVERY_UNIQUE_ID = "fleet_discovery"
    const_mod.DISCOVERY_FLEET = "fleet"
    const_mod.DISCOVERY_HOSTS = "hosts"
    const_mod.DISCOVERY_HLP2P_UIDS = "hlp2p_uids"
    const_mod.DISCOVERY_PPP_FINGERPRINTS = "ppp_fingerprints"
    const_mod.DISCOVERY_PPP_KEYS = "ppp_keys"
    const_mod.CONF_P2P_KEY = "p2p_key"
    const_mod.CONF_PPP_FINGERPRINT = "ppp_fingerprint"

    stubs.update(
        {
            "voluptuous": vol_mod,
            "aiohttp": aiohttp_mod,
            "aiohttp.web": aiohttp_web,
            "homeassistant.const": ha_const,
            "homeassistant.components.http": ha_http,
            "homeassistant.helpers.config_validation": ha_cv,
            "homeassistant.helpers.discovery_flow": ha_df,
            "homeassistant.helpers.entity_registry": ha_er,
            "custom_components.okam_local.local_detection": local_det_mod,
            "custom_components.okam_local.okam.cipher": cipher_mod,
            "custom_components.okam_local.okam.discovery": disc_mod,
            "custom_components.okam_local.okam.nvr": nvr_mod,
            "custom_components.okam_local.okam.session": session_mod,
        }
    )
    with patch.dict(sys.modules, stubs):
        return _load_module("custom_components.okam_local", "__init__.py")


class TestRetiredEntityRegistryCleanup(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.init_mod = _load_init_module()

    def _make_fake_registry(self, by_entry: dict[str, list[SimpleNamespace]]):
        removed: list[str] = []
        reg = SimpleNamespace(async_remove=removed.append)

        def _for_entry(_reg, entry_id: str):
            return [e for e in by_entry.get(entry_id, []) if e.entity_id not in removed]

        return reg, removed, _for_entry

    def test_removes_only_retired_suffixes_for_this_entry(self) -> None:
        by_entry = {
            "entry_1": [
                SimpleNamespace(entity_id="number.cam_hue", unique_id="VUID1_hue"),
                SimpleNamespace(entity_id="button.cam_zoom_in", unique_id="VUID1_zoom_in"),
                SimpleNamespace(entity_id="button.cam_zoom_out", unique_id="VUID1_zoom_out"),
                SimpleNamespace(entity_id="button.cam_zoom_stop", unique_id="VUID1_zoom_stop"),
                SimpleNamespace(entity_id="number.cam_brightness", unique_id="VUID1_brightness"),
                SimpleNamespace(entity_id="number.cam_contrast", unique_id="VUID1_contrast"),
                SimpleNamespace(entity_id="number.cam_saturation", unique_id="VUID1_saturation"),
                SimpleNamespace(entity_id="select.cam_anti_flicker", unique_id="VUID1_anti_flicker"),
                SimpleNamespace(
                    entity_id="select.cam_humanoid_sensitivity",
                    unique_id="VUID1_humanoid_sensitivity",
                ),
                SimpleNamespace(entity_id="sensor.cam_wifi_rssi", unique_id="VUID1_wifi_rssi"),
                SimpleNamespace(entity_id="switch.cam_humanoid_frame", unique_id="VUID1_humanoid_frame"),
                SimpleNamespace(entity_id="sensor.cam_none_uid", unique_id=None),
            ],
            "entry_2": [
                SimpleNamespace(entity_id="number.other_hue", unique_id="VUID2_hue"),
                SimpleNamespace(entity_id="button.other_zoom_in", unique_id="VUID2_zoom_in"),
            ],
        }
        reg, removed, for_entry = self._make_fake_registry(by_entry)
        with (
            patch.object(self.init_mod.er, "async_get", return_value=reg),
            patch.object(self.init_mod.er, "async_entries_for_config_entry", side_effect=for_entry),
        ):
            self.init_mod._remove_retired_entity_registry_entries(MagicMock(), "entry_1")

        self.assertEqual(
            removed,
            [
                "number.cam_hue",
                "button.cam_zoom_in",
                "button.cam_zoom_out",
                "button.cam_zoom_stop",
            ],
        )

    def test_empty_registry_is_noop(self) -> None:
        reg, removed, for_entry = self._make_fake_registry({})
        with (
            patch.object(self.init_mod.er, "async_get", return_value=reg),
            patch.object(self.init_mod.er, "async_entries_for_config_entry", side_effect=for_entry),
        ):
            self.init_mod._remove_retired_entity_registry_entries(MagicMock(), "entry_empty")
        self.assertEqual(removed, [])

    def test_registry_lookup_error_does_not_raise(self) -> None:
        with patch.object(self.init_mod.er, "async_get", side_effect=RuntimeError("boom")):
            self.init_mod._remove_retired_entity_registry_entries(MagicMock(), "entry_err")


class TestCoexistRegistryCleanup(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.init_mod = _load_init_module()

    async def test_coexist_setup_strips_owner_sensors_and_keeps_firmware(self) -> None:
        entries = [
            SimpleNamespace(domain="sensor", entity_id="sensor.cam_cpu", unique_id="VUID1_cpu"),
            SimpleNamespace(domain="sensor", entity_id="sensor.cam_mem", unique_id="VUID1_mem"),
            SimpleNamespace(domain="sensor", entity_id="sensor.cam_users", unique_id="VUID1_users"),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_firmware_version",
                unique_id="VUID1_firmware_version",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_wifi_network",
                unique_id="VUID1_wifi_network",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_wifi_rssi",
                unique_id="VUID1_wifi_rssi",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_main_bitrate",
                unique_id="VUID1_main_bitrate",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_main_fps",
                unique_id="VUID1_main_fps",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_sub_bitrate",
                unique_id="VUID1_sub_bitrate",
            ),
            SimpleNamespace(
                domain="sensor",
                entity_id="sensor.cam_sub_fps",
                unique_id="VUID1_sub_fps",
            ),
            SimpleNamespace(domain="sensor", entity_id="sensor.cam_none_uid", unique_id=None),
            SimpleNamespace(
                domain="number",
                entity_id="number.cam_ir_light_brightness",
                unique_id="VUID1_ir_light_brightness",
            ),
            SimpleNamespace(
                domain="select",
                entity_id="select.cam_clock_time_format",
                unique_id="VUID1_clock_time_format",
            ),
            SimpleNamespace(
                domain="select",
                entity_id="select.cam_default_preset",
                unique_id="VUID1_default_preset",
            ),
            SimpleNamespace(domain="camera", entity_id="camera.cam_main", unique_id="VUID1_main"),
            SimpleNamespace(domain="text", entity_id="text.cam_osd", unique_id="VUID1_osd"),
            SimpleNamespace(domain="button", entity_id="button.cam_ptz_up", unique_id="VUID1_ptz_up"),
            SimpleNamespace(domain="button", entity_id="button.cam_restart", unique_id="VUID1_restart"),
        ]
        removed: list[str] = []
        reg = SimpleNamespace(async_remove=removed.append)

        def _for_entry(_reg, entry_id: str):
            return [e for e in entries if e.entity_id not in removed]

        fake_coord = SimpleNamespace(
            is_coexist=True,
            platforms=[],
            detection_manager=None,
            async_config_entry_first_refresh=AsyncMock(),
        )
        entry = SimpleNamespace(
            entry_id="entry_cx",
            data={
                "host": "198.51.100.10",
                "owner_password": "pw",
                "user_id": "",
            },
            options={},
            async_on_unload=MagicMock(),
            add_update_listener=MagicMock(return_value=lambda: None),
        )
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_forward_entry_setups=AsyncMock()),
        )

        with (
            patch.object(self.init_mod, "Credentials", return_value=MagicMock()),
            patch.object(self.init_mod, "OkamCoordinator", return_value=fake_coord),
            patch.object(self.init_mod.er, "async_get", return_value=reg),
            patch.object(self.init_mod.er, "async_entries_for_config_entry", side_effect=_for_entry),
        ):
            ok = await self.init_mod.async_setup_entry(hass, entry)

        self.assertTrue(ok)
        self.assertEqual(
            removed,
            [
                "sensor.cam_wifi_network",
                "sensor.cam_wifi_rssi",
                "sensor.cam_main_bitrate",
                "sensor.cam_main_fps",
                "sensor.cam_sub_bitrate",
                "sensor.cam_sub_fps",
                "number.cam_ir_light_brightness",
                "select.cam_clock_time_format",
                "select.cam_default_preset",
                "button.cam_restart",
            ],
        )


if __name__ == "__main__":
    unittest.main()
