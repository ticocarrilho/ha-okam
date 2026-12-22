"""Selects: day / night vision, night lighting, image orientation, motion alerts."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION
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


class OkamMotionAlertsSelect(OkamEntity, SelectEntity):
    """Route camera motion alerts to Home Assistant or the O-KAM app without reload."""

    _attr_name = "Motion alerts"
    _attr_icon = "mdi:bell-ring-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [MOTION_ALERTS_APP, MOTION_ALERTS_HA]

    def __init__(self, coordinator: OkamCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "motion_alerts")

    @property
    def current_option(self) -> str:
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
        await self.coordinator.async_update_options_without_reload(
            {CONF_LOCAL_DETECTION: enable}
        )
        mgr = self.coordinator.detection_manager
        if mgr is not None:
            if enable:
                await mgr.async_start()
            else:
                await mgr.async_uninstall()
        if hasattr(self.coordinator, "async_update_listeners"):
            self.coordinator.async_update_listeners()
        self.async_write_ha_state()
