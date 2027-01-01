"""Diagnostics support for O-KAM Local (pre-sanitized for safe bug reports)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_DETECTION_BASELINE,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_HOST,
    CONF_LOGIN_TOKEN,
    CONF_OWNER_PASSWORD,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
)
from .coordinator import OkamCoordinator

_REDACTED = "**REDACTED**"

_WAKE_DIAGNOSTICS_KEYS = (
    "attempts",
    "success",
    "lan_confirmed",
    "timeout",
    "refused",
    "failures",
    "last_cloud_state",
)

TO_REDACT: set[str] = {
    # Config entry secrets & identifiers
    CONF_HOST,
    CONF_OWNER_PASSWORD,
    CONF_USER_ID,
    CONF_LOGIN_TOKEN,
    CONF_DEVICE_PASSWORD,
    CONF_VUID,
    CONF_TRANSPORT_UID,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_DETECTION_BASELINE,
    "go2rtc_url",
    # Raw camera status / param keys that could expose identity or credentials
    "deviceid",
    "realdeviceid",
    "uid",
    "vuid",
    "mac",
    "wifi_mac",
    "eth_mac",
    "wifimac",
    "chip_id",
    "chipid",
    "ip",
    "gateway",
    "dns1",
    "dns2",
    "ssid",
    "wifi_ssid",
    "ap_ssid",
    "sta_ssid",
    "wifiSsid",
    "wifiSSID",
    "bssid",
    "wifi_bssid",
    "ap_bssid",
    "wifi_name",
    "wpa_psk",
    "wifi_wpa_psk",
    "pwd",
    "pwd1",
    "pwd2",
    "pwd3",
    "WebPwd",
    "OwnerPwd",
    "ExPwd",
    "loginpas",
    "loginToken",
    "authkey",
    "token",
    "key",
    "master",
    "push_url",
    "stream_source",
    "stream_url",
    "timingPlanInfo",
    # Wake client signing credentials, device identifier, and node address
    "AccessKey",
    "secretKey",
    "access_key",
    "secret_key",
    "wake_access_key",
    "wake_secret_key",
    "did",
    "wake_did",
    "node_ip",
    "wake_node_ip",
    "signature",
}

_LOWER_REDACT_KEYS: frozenset[str] = frozenset(k.lower() for k in TO_REDACT)


def _should_redact_key(key: Any) -> bool:
    if not isinstance(key, str):
        return False
    low = key.lower()
    return low in _LOWER_REDACT_KEYS or "ssid" in low or "bssid" in low


def _redact_recursive(value: Any) -> Any:
    """Recursively redact sensitive keys case-insensitively across nested data."""
    if isinstance(value, dict):
        return {
            k: (_REDACTED if _should_redact_key(k) else _redact_recursive(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact_recursive(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_recursive(item) for item in value]
    return value


def _redact_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
    """Apply Home Assistant redaction plus recursive case-insensitive SSID/secret redaction."""
    return _redact_recursive(async_redact_data(mapping, TO_REDACT))


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return pre-sanitized diagnostics for a config entry."""
    coordinator: OkamCoordinator = entry.runtime_data
    data = coordinator.data
    interval = coordinator.update_interval
    raw_power_state = getattr(coordinator, "power_state", None)
    power_state = (
        (
            str(raw_power_state.value)
            if hasattr(raw_power_state, "value")
            else str(raw_power_state)
        )
        if raw_power_state is not None
        else None
    )
    return {
        "entry": {
            "data": _redact_mapping(dict(entry.data)),
            "options": _redact_mapping(dict(entry.options)),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "power_state": power_state,
            "base_interval_seconds": (
                coordinator._base_update_interval.total_seconds()
                if hasattr(coordinator, "_base_update_interval") else None
            ),
            "update_interval_seconds": (
                interval.total_seconds() if interval is not None else None
            ),
            "go2rtc_enabled": coordinator.go2rtc_enabled,
        },
        "state": {
            "light_on": data.light_on,
            "whiteled": data.whiteled,
            "ircut": data.ircut,
            "night_mode": data.night_mode,
            "tracking_enable": data.tracking_enable,
            "motion_armed": data.motion_armed,
            "siren_status": data.siren_status,
        },
        "local_detection": (
            {
                "status": coordinator.detection_manager.state.status,
                "repair_failures": coordinator.detection_manager.state.repair_failures,
                "arm_mode_seen": coordinator.detection_manager.state.arm_mode_seen,
            }
            if coordinator.detection_manager is not None
            else {"status": "disabled"}
        ),
        "liveview": (
            _redact_mapping(coordinator.liveview_proxy.stats().as_diagnostics_dict())
            if getattr(coordinator, "liveview_proxy", None) is not None
            else {"status": "disabled"}
        ),
        "snapshot_cache": (
            _redact_mapping(coordinator.snapshot_cache.stats.as_dict())
            if getattr(coordinator, "snapshot_cache", None) is not None
            else {"status": "disabled"}
        ),
        "wake": (
            {
                key: coordinator.wake_stats.get(key)
                for key in _WAKE_DIAGNOSTICS_KEYS
            }
            if isinstance(getattr(coordinator, "wake_stats", None), Mapping)
            else {"status": "disabled"}
        ),
        "status": _redact_mapping(dict(data.status)),
        "camera_params": _redact_mapping(dict(data.camera_params)),
    }
