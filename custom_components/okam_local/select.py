"""Selects: day / night vision, night lighting, image orientation, anti-flicker, clock formats, person sensitivity, default preset, motion alerts."""

from __future__ import annotations

import asyncio

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CONF_LOCAL_DETECTION, CONF_RESTORE_PENDING, DEFAULT_LOCAL_DETECTION
from .coordinator import OkamCoordinator
from .entity import OkamEntity

DAY_NIGHT_MODES = {"1": "auto", "0": "always_day", "2": "always_night"}
NIGHT_MODES = {"0": "infrared", "1": "white_led", "2": "smart"}
FLIP_MODES = {
    "0": "normal",
    "1": "vertical_flip",
    "2": "horizontal_mirror",
    "3": "flip_mirror",
}
# Firmware has no clamp or 50/60 switch in H264SetEnvMode; 0/1/2 enum mapping
# live-verified on ZH161.8.53.31 (2026-12-22).
ANTI_FLICKER_MODES = {
    "0": "auto",
    "1": "50_hz",
    "2": "60_hz",
}
CLOCK_TIME_FORMATS = {
    "0": "24_hours",
    "1": "12_hours",
}
# CGI camera_control param=34 mapping (differs from P2P JSON 0x1004 which swaps 1 and 2).
CLOCK_DATE_FORMATS = {
    "0": "year_month_day",
    "1": "month_day_year",
    "2": "day_month_year",
}
# Firmware direction semantics for cmd=2126 `sensitive` (0..3) are awaiting
# live verification; keep labels neutral without guessing low-vs-high order.
HUMANOID_SENSITIVITY_LEVELS = {
    "0": "level_0",
    "1": "level_1",
    "2": "level_2",
    "3": "level_3",
}
GUARD_PRESETS = {
    "0": "off",
    "1": "preset_1",
    "2": "preset_2",
    "3": "preset_3",
    "4": "preset_4",
    "5": "preset_5",
}
MOTION_ALERTS_APP = "O-KAM app"
MOTION_ALERTS_HA = "Home Assistant"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    selects: list[SelectEntity] = [
        OkamDayNightMode(coordinator, entry.entry_id, "day_night_mode"),
        OkamNightMode(coordinator, entry.entry_id, "night_mode"),
        OkamFlipMode(coordinator, entry.entry_id, "flip_mode"),
    ]
    if not coordinator.is_coexist:
        selects.append(OkamAntiFlickerMode(coordinator, entry.entry_id, "anti_flicker"))
        selects.append(
            OkamClockTimeFormat(coordinator, entry.entry_id, "clock_time_format")
        )
        selects.append(
            OkamClockDateFormat(coordinator, entry.entry_id, "clock_date_format")
        )
        selects.append(
            OkamHumanoidSensitivity(coordinator, entry.entry_id, "humanoid_sensitivity")
        )
        if coordinator.data.status.get("haveMotor", "1") != "0":
            selects.append(
                OkamDefaultPreset(coordinator, entry.entry_id, "default_preset")
            )
        selects.append(OkamMotionAlertsSelect(coordinator, entry.entry_id))
    async_add_entities(selects)


class OkamDayNightMode(OkamEntity, SelectEntity):
    _attr_name = "Night vision"
    _attr_translation_key = "day_night_mode"
    _attr_icon = "mdi:theme-light-dark"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(DAY_NIGHT_MODES.values())

    @property
    def current_option(self) -> str | None:
        return DAY_NIGHT_MODES.get(self.coordinator.data.ircut)

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in DAY_NIGHT_MODES.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported day / night mode: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.ir_cut_mode(session, int(mode)),
        )
        self.coordinator.data.ircut = mode
        self.coordinator.data.camera_params["ircut"] = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamNightMode(OkamEntity, SelectEntity):
    _attr_name = "Night light mode"
    _attr_translation_key = "night_mode"
    _attr_icon = "mdi:weather-night"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(NIGHT_MODES.values())

    @property
    def current_option(self) -> str | None:
        return NIGHT_MODES.get(self.coordinator.data.night_mode)

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in NIGHT_MODES.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported night mode: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.night_mode(session, int(mode)),
        )
        self.coordinator.data.night_mode = mode
        self.coordinator.data.camera_params["night_vision_mode"] = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamFlipMode(OkamEntity, SelectEntity):
    _attr_name = "Image rotation"
    _attr_translation_key = "flip_mode"
    _attr_icon = "mdi:flip-vertical"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(FLIP_MODES.values())

    @property
    def current_option(self) -> str | None:
        return FLIP_MODES.get(self.coordinator.data.camera_params.get("flip", ""))

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in FLIP_MODES.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported flip mode: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.flip_mode(session, int(mode)),
        )
        self.coordinator.data.camera_params["flip"] = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamAntiFlickerMode(OkamEntity, SelectEntity):
    _attr_name = "Anti-flicker"
    _attr_translation_key = "anti_flicker"
    _attr_icon = "mdi:sine-wave"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_options = list(ANTI_FLICKER_MODES.values())

    @property
    def current_option(self) -> str | None:
        return ANTI_FLICKER_MODES.get(self.coordinator.data.camera_params.get("mode", ""))

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in ANTI_FLICKER_MODES.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported anti-flicker mode: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.anti_flicker_mode(session, int(mode)),
        )
        self.coordinator.data.camera_params["mode"] = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamClockTimeFormat(OkamEntity, SelectEntity):
    """OSD 12/24-hour clock format (trans_cmd_string cmd=4109, osd_12h_mode)."""

    _attr_name = "Clock time format"
    _attr_translation_key = "clock_time_format"
    _attr_icon = "mdi:clock-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_options = list(CLOCK_TIME_FORMATS.values())

    @property
    def current_option(self) -> str | None:
        return CLOCK_TIME_FORMATS.get(self.coordinator.data.clock_12h_mode or "")

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in CLOCK_TIME_FORMATS.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported clock time format: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.clock_time_format(session, int(mode)),
        )
        self.coordinator.data.clock_12h_mode = mode
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamClockDateFormat(OkamEntity, RestoreEntity, SelectEntity):
    """OSD date format (camera_control param=34).

    The camera exposes no HTTP/CGI readback for date format, so state is
    assumed from the last option selected or restored by Home Assistant;
    camera-side changes made in the stock app are not reflected.
    """

    _attr_name = "Clock date format"
    _attr_translation_key = "clock_date_format"
    _attr_icon = "mdi:calendar-today"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_assumed_state = True
    _attr_options = list(CLOCK_DATE_FORMATS.values())

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)
        self._selected_option: str | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state in self._attr_options:
            self._selected_option = last_state.state

    @property
    def current_option(self) -> str | None:
        return self._selected_option

    async def async_select_option(self, option: str) -> None:
        mode = next((k for k, v in CLOCK_DATE_FORMATS.items() if v == option), None)
        if mode is None:
            raise HomeAssistantError(f"Unsupported clock date format: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.clock_date_format(session, int(mode)),
        )
        self._selected_option = option
        self.async_write_ha_state()


class OkamHumanoidSensitivity(OkamEntity, SelectEntity):
    """Person detection sensitivity level (cmd=2126, 0..3)."""

    _attr_name = "Person sensitivity"
    _attr_translation_key = "humanoid_sensitivity"
    _attr_icon = "mdi:gauge"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(HUMANOID_SENSITIVITY_LEVELS.values())

    @property
    def current_option(self) -> str | None:
        return HUMANOID_SENSITIVITY_LEVELS.get(
            self.coordinator.data.humanoid_sensitive or ""
        )

    async def async_select_option(self, option: str) -> None:
        level = next(
            (k for k, v in HUMANOID_SENSITIVITY_LEVELS.items() if v == option), None
        )
        if level is None:
            raise HomeAssistantError(f"Unsupported person sensitivity level: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.humanoid_sensitivity(session, int(level)),
        )
        self.coordinator.data.humanoid_sensitive = level
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamDefaultPreset(OkamEntity, SelectEntity):
    """Default/guard preset (set_sensor_preset.cgi, sensorid=255, 0=off or 1..5)."""

    _attr_name = "Default preset"
    _attr_translation_key = "default_preset"
    _attr_icon = "mdi:home-map-marker"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(GUARD_PRESETS.values())

    @property
    def current_option(self) -> str | None:
        return GUARD_PRESETS.get(self.coordinator.data.guard_preset or "")

    async def async_select_option(self, option: str) -> None:
        preset = next((k for k, v in GUARD_PRESETS.items() if v == option), None)
        if preset is None:
            raise HomeAssistantError(f"Unsupported default preset: {option}")
        await self.coordinator.async_command(
            lambda client, session: client.set_guard_preset(session, int(preset)),
        )
        self.coordinator.data.guard_preset = preset
        if "watch_preset" in self.coordinator.data.status:
            self.coordinator.data.status["watch_preset"] = preset
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()
            return
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamMotionAlertsSelect(OkamEntity, SelectEntity):
    """Route camera motion alerts to Home Assistant or the O-KAM app without reload."""

    _attr_name = "Motion alerts"
    _attr_icon = "mdi:bell-ring-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [MOTION_ALERTS_APP, MOTION_ALERTS_HA]

    def __init__(self, coordinator: OkamCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "motion_alerts")

    @property
    def current_option(self) -> str | None:
        if self.coordinator.config_entry.data.get(CONF_RESTORE_PENDING):
            return None
        mgr = self.coordinator.detection_manager
        if getattr(getattr(mgr, "state", None), "status", None) in (
            "degraded", "error_telnet", "error_empty_push_server", "restore_pending"
        ):
            return None
        enabled = bool(
            self.coordinator.config_entry.options.get(
                CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION
            )
        )
        return MOTION_ALERTS_HA if enabled else MOTION_ALERTS_APP

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            raise HomeAssistantError(f"Unsupported motion alerts option: {option}")
        enable = option == MOTION_ALERTS_HA
        pending = getattr(self.coordinator, "detection_start_task", None)
        if hasattr(self.coordinator, "detection_start_task"):
            self.coordinator.detection_start_task = None
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except asyncio.CancelledError:
                pass
        mgr = self.coordinator.detection_manager
        if mgr is not None:
            if not enable or self.coordinator.config_entry.data.get(CONF_RESTORE_PENDING):
                if await mgr.async_uninstall() is False:
                    self.async_write_ha_state()
                    raise HomeAssistantError("Phone alerts unconfirmed. Check the camera and retry.")
            if enable:
                await mgr.async_start()
        await self.coordinator.async_update_options_without_reload(
            {CONF_LOCAL_DETECTION: enable}
        )
        if hasattr(self.coordinator, "async_update_listeners"):
            self.coordinator.async_update_listeners()
        self.async_write_ha_state()
