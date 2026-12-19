"""Binary sensor platform: opt-in local motion detection (Owner mode only)."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION
from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Register the motion binary sensor only for non-coexist opt-in entries."""
    coordinator: OkamCoordinator = entry.runtime_data
    enabled = bool(entry.options.get(CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION))
    if coordinator.is_coexist or not enabled:
        return
    async_add_entities([OkamMotionBinarySensor(coordinator, entry.entry_id)])


class OkamMotionBinarySensor(OkamEntity, BinarySensorEntity):
    """Motion trigger sensor backed by local `/tmp/push.ini` HTTP events.

    Uses `MOTION` (not `occupancy`) because the camera emits trigger-only edge
    events with a 30s retrigger lockout (extendable to 300s) and suppresses
    stationary subjects via its on-device displacement filter.
    """

    _attr_device_class = BinarySensorDeviceClass.MOTION
    _attr_name = "Motion"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "local_motion")
        self._unsub_detection = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        mgr = self.coordinator.detection_manager
        if mgr is not None:
            self._unsub_detection = mgr.add_listener(self._handle_detection_update)

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_detection is not None:
            self._unsub_detection()
            self._unsub_detection = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_detection_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        mgr = self.coordinator.detection_manager
        return bool(mgr.is_detected) if mgr is not None else False

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        mgr = self.coordinator.detection_manager
        if mgr is None:
            return {
                "last_detected": None,
                "last_probe_ok": None,
                "last_repair_at": None,
                "repair_failures": 0,
                "arm_mode_seen": None,
                "status": "disabled",
            }
        st = mgr.state
        return {
            "last_detected": st.last_detected.isoformat() if st.last_detected else None,
            "last_probe_ok": st.last_probe_ok.isoformat() if st.last_probe_ok else None,
            "last_repair_at": st.last_repair_at.isoformat() if st.last_repair_at else None,
            "repair_failures": st.repair_failures,
            "arm_mode_seen": st.arm_mode_seen,
            "status": st.status,
        }
