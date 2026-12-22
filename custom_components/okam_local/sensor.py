"""Diagnostic sensors: CPU, memory, users."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory

from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    sensors: list[SensorEntity] = [
        OkamSensor(coordinator, entry.entry_id, "cpu", "CPU load", "sys_cpu", "%", "mdi:cpu-64-bit"),
        OkamSensor(coordinator, entry.entry_id, "mem", "Memory used", "sys_mem_used", "%", "mdi:memory"),
        OkamSensor(coordinator, entry.entry_id, "users", "Active connections", "current_users", None, "mdi:account-multiple"),
    ]
    if not coordinator.is_coexist and coordinator.data.status.get("haveWifi", "1") != "0":
        sensors.append(OkamWifiSignalSensor(coordinator, entry.entry_id, "wifi_rssi"))
    async_add_entities(sensors)


class OkamSensor(OkamEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: OkamCoordinator, entry_id: str,
                 suffix: str, name: str, key: str, unit: str | None,
                 icon: str | None = None) -> None:
        super().__init__(coordinator, entry_id, suffix)
        self._attr_name = name
        self._key = key
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon

    @property
    def native_value(self) -> str | int | None:
        raw = self.coordinator.data.status.get(self._key)
        if raw is None:
            return None
        try:
            return int(raw)
        except ValueError:
            return raw


class OkamWifiSignalSensor(OkamEntity, SensorEntity):
    """WiFi signal strength in dBm (from get_wifi_scan_result.cgi)."""

    _attr_name = "WiFi signal"
    _attr_icon = "mdi:wifi"
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | None:
        return self.coordinator.data.wifi_rssi
