"""Text entities for O-KAM Local (live H.264 OSD overlay text)."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import OkamCoordinator
from .entity import OkamEntity
from .okam.nvr import MAX_OSD_TEXT_LEN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    if coordinator.data.osd is None:
        return
    async_add_entities([OkamOsdText(coordinator, entry.entry_id)])


class OkamOsdText(OkamEntity, TextEntity):
    """Live text burned onto the camera's H.264 video stream via TCP 9001 OSD."""

    _attr_name = "Text on video"
    _attr_icon = "mdi:subtitles-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min = 0
    _attr_native_max = MAX_OSD_TEXT_LEN

    def __init__(self, coordinator: OkamCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "osd_text")

    @property
    def native_value(self) -> str | None:
        osd = self.coordinator.data.osd
        if osd is None:
            return None
        return osd.alias if osd.name_enable else ""

    async def async_set_value(self, value: str) -> None:
        clean = value.strip()
        await self.coordinator.async_set_osd(
            text=clean,
            show_text=bool(clean),
        )
