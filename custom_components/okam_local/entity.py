"""Shared entity base for O-KAM Local."""

from __future__ import annotations

from collections.abc import Mapping

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_IS_LOW_POWER, CONF_NAME, DOMAIN, MANUFACTURER
from .coordinator import OkamCoordinator
from .okam.snapshot_cache import SLEEPING_STATES, UNREACHABLE_STATES, CameraPowerState


def _parse_power_state(coordinator: object) -> CameraPowerState | None:
    power_state = getattr(coordinator, "power_state", None)
    if isinstance(power_state, CameraPowerState):
        return power_state
    if isinstance(power_state, str) and power_state:
        try:
            return CameraPowerState(power_state.strip().lower())
        except ValueError:
            return None
    return None


def _is_sleeping_low_power(coordinator: object) -> bool:
    """Return True only when a confirmed low-power camera is sleeping or waking.

    Uses strict type checks so mock coordinators are never treated as low-power.
    """
    entry = getattr(coordinator, "config_entry", None)
    entry_data = getattr(entry, "data", None)
    persisted_lp = isinstance(entry_data, Mapping) and (
        entry_data.get(CONF_IS_LOW_POWER) is True
    )
    coord_lp = getattr(coordinator, "is_low_power", None)
    is_lp = (coord_lp is True) or persisted_lp
    if not is_lp:
        data = getattr(coordinator, "data", None)
        status = getattr(data, "status", None) if data is not None else None
        if isinstance(status, Mapping):
            raw_lp = status.get("support_low_power")
            if isinstance(raw_lp, str):
                stripped = raw_lp.strip()
                is_lp = bool(stripped) and stripped != "0"
    if not is_lp:
        return False

    power_state = getattr(coordinator, "power_state", None)
    if isinstance(power_state, CameraPowerState):
        return power_state in SLEEPING_STATES or power_state == CameraPowerState.WAKING
    if isinstance(power_state, str) and power_state:
        parsed = _parse_power_state(coordinator)
        if parsed is None:
            return False
        return parsed in SLEEPING_STATES or parsed == CameraPowerState.WAKING
    # Failed poll on a known low-power camera with no explicit cloud state maps
    # to SLEEPING so the Home Assistant tile stays tappable.
    return True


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
        power_state = _parse_power_state(self.coordinator)
        if power_state in UNREACHABLE_STATES:
            return False
        if self.coordinator.last_update_success:
            return True
        return _is_sleeping_low_power(self.coordinator)
