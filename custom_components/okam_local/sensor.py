"""Diagnostic sensors: firmware, CPU, memory, users, WiFi network/signal, stream stats."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, UnitOfDataRate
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
        OkamFirmwareVersionSensor(coordinator, entry.entry_id, "firmware_version"),
    ]
    if not coordinator.is_coexist:
        if coordinator.data.status.get("haveWifi", "1") != "0":
            sensors.extend(
                [
                    OkamWifiNetworkSensor(coordinator, entry.entry_id, "wifi_network"),
                    OkamWifiSignalSensor(coordinator, entry.entry_id, "wifi_rssi"),
                ]
            )
        sensors.extend(
            [
                OkamCameraParamIntSensor(
                    coordinator,
                    entry.entry_id,
                    "main_bitrate",
                    "Main stream bitrate",
                    "enc_bitrate",
                    UnitOfDataRate.KILOBITS_PER_SECOND,
                    "mdi:speedometer",
                    SensorDeviceClass.DATA_RATE,
                ),
                OkamCameraParamIntSensor(
                    coordinator,
                    entry.entry_id,
                    "main_fps",
                    "Main stream fps",
                    "enc_framerate",
                    "fps",
                    "mdi:filmstrip",
                ),
                OkamCameraParamIntSensor(
                    coordinator,
                    entry.entry_id,
                    "sub_bitrate",
                    "Sub stream bitrate",
                    "sub_enc_bitrate",
                    UnitOfDataRate.KILOBITS_PER_SECOND,
                    "mdi:speedometer",
                    SensorDeviceClass.DATA_RATE,
                ),
                OkamCameraParamIntSensor(
                    coordinator,
                    entry.entry_id,
                    "sub_fps",
                    "Sub stream fps",
                    "sub_enc_framerate",
                    "fps",
                    "mdi:filmstrip",
                ),
            ]
        )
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


class OkamFirmwareVersionSensor(OkamEntity, SensorEntity):
    """Camera firmware version string (from get_status.cgi app_version)."""

    _attr_name = "Firmware version"
    _attr_icon = "mdi:chip"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        raw = self.coordinator.data.status.get("app_version")
        if not isinstance(raw, str):
            return None
        val = raw.strip()
        return val or None


class OkamCameraParamIntSensor(OkamEntity, SensorEntity):
    """Non-negative integer diagnostic sensor read from camera_params."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: OkamCoordinator,
        entry_id: str,
        suffix: str,
        name: str,
        key: str,
        unit: str | None,
        icon: str | None = None,
        device_class: SensorDeviceClass | None = None,
    ) -> None:
        super().__init__(coordinator, entry_id, suffix)
        self._attr_name = name
        self._key = key
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon
        if device_class is not None:
            self._attr_device_class = device_class

    @property
    def native_value(self) -> int | None:
        raw = self.coordinator.data.camera_params.get(self._key)
        if raw is None:
            return None
        try:
            val = int(raw)
        except (ValueError, TypeError):
            return None
        return val if val >= 0 else None


class OkamWifiNetworkSensor(OkamEntity, SensorEntity):
    """Connected WiFi network name / SSID (from get_params.cgi wifi_ssid)."""

    _attr_name = "WiFi network"
    _attr_icon = "mdi:access-point-network"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        raw = self.coordinator.data.wifi_ssid
        if not isinstance(raw, str):
            return None
        return raw.strip() or None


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
