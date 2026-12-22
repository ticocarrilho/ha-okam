"""Image platform: in-memory last motion snapshot (Owner mode only)."""

from __future__ import annotations

import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Register the last motion image entity for Owner-mode entries."""
    coordinator: OkamCoordinator = entry.runtime_data
    if coordinator.is_coexist:
        return
    async_add_entities([OkamLastMotionImage(hass, coordinator, entry.entry_id)])


class OkamLastMotionImage(OkamEntity, ImageEntity):
    """In-memory JPEG snapshot from the latest local motion event."""

    _attr_name = "Last motion"
    _attr_content_type = "image/jpeg"

    def __init__(
        self, hass: HomeAssistant, coordinator: OkamCoordinator, entry_id: str
    ) -> None:
        OkamEntity.__init__(self, coordinator, entry_id, "last_motion")
        ImageEntity.__init__(self, hass)
        self._unsub_detection = None
        self._last_written_image_at: datetime.datetime | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        mgr = self.coordinator.detection_manager
        if mgr is not None:
            self._last_written_image_at = mgr.last_image_updated
            self._unsub_detection = mgr.add_listener(self._handle_detection_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_detection is not None:
            self._unsub_detection()
            self._unsub_detection = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_detection_update(self) -> None:
        mgr = self.coordinator.detection_manager
        curr = mgr.last_image_updated if mgr is not None else None
        if curr != self._last_written_image_at:
            self._last_written_image_at = curr
            self.async_write_ha_state()

    @property
    def image_last_updated(self) -> datetime.datetime | None:
        mgr = self.coordinator.detection_manager
        return mgr.last_image_updated if mgr is not None else None

    async def async_image(self) -> bytes | None:
        mgr = self.coordinator.detection_manager
        return mgr.last_image_bytes if mgr is not None else None
