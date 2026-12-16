"""Spotlight as a light entity (on/off via cmd=2109, brightness via whiteled)."""

from __future__ import annotations

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    async_add_entities([OkamSpotlight(coordinator, entry.entry_id, "spotlight")])


class OkamSpotlight(OkamEntity, LightEntity):
    _attr_name = "Spotlight"
    _attr_icon = "mdi:spotlight"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.light_on)

    @property
    def brightness(self) -> int:
        # whiteled is 0-100 native; HA brightness is 0-255
        return round(self.coordinator.data.whiteled * 255 / 100)

    async def async_turn_on(self, **kwargs) -> None:
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        percent = round(brightness * 100 / 255) if brightness is not None else None

        def run(client, session):
            if percent is not None:
                client.spotlight_brightness(session, percent)
            client.light_on(session)

        await self.coordinator.async_command(run)
        self.coordinator.data.light_on = True  # optimistic; poll confirms
        if percent is not None:
            self.coordinator.data.whiteled = percent
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.light_off(session))
        self.coordinator.data.light_on = False  # optimistic; poll confirms
        self.async_write_ha_state()
