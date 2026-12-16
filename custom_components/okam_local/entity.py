"""Shared entity base for O-KAM Local."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_NAME, DOMAIN, MANUFACTURER
from .coordinator import OkamCoordinator


class OkamEntity(CoordinatorEntity[OkamCoordinator]):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OkamCoordinator,
        entry_id: str,
        name_suffix: str,
    ) -> None:
        super().__init__(coordinator)
        vuid = coordinator.creds.vuid or coordinator.creds.host
        entry = coordinator.config_entry
        device_name = (
            (entry.title if entry and entry.title else None)
            or (entry.data.get(CONF_NAME) if entry else None)
            or f"O-KAM {vuid}"
        )
        self._attr_unique_id = f"{vuid}_{name_suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, vuid)},
            name=device_name,
            manufacturer=MANUFACTURER,
            model="O-KAM / EVERSECU camera",
        )
        self._entry_id = entry_id

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success
