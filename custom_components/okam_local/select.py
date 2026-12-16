"""Selects: night mode, guard position."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .coordinator import OkamCoordinator
from .entity import OkamEntity

NIGHT_MODES = {"0": "black & white", "1": "full color", "2": "smart"}
FLIP_MODES = {
    "0": "normal",
    "1": "vertical flip",
    "2": "horizontal mirror",
    "3": "flip & mirror",
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    async_add_entities(
        [
            OkamNightMode(coordinator, entry.entry_id, "night_mode"),
            OkamFlipMode(coordinator, entry.entry_id, "flip_mode"),
        ]
    )


class OkamNightMode(OkamEntity, SelectEntity):
    _attr_name = "Night mode"
    _attr_icon = "mdi:weather-night"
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
    _attr_name = "Image orientation"
    _attr_icon = "mdi:flip-vertical"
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
