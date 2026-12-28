"""Diagnostics support for O-KAM Local (pre-sanitized for safe bug reports)."""

from __future__ import annotations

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
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
)
from .coordinator import OkamCoordinator

TO_REDACT: set[str] = {
    # Config entry secrets & identifiers
    CONF_HOST,
    CONF_OWNER_PASSWORD,
    CONF_USER_ID,
    CONF_LOGIN_TOKEN,
    CONF_DEVICE_PASSWORD,
    CONF_VUID,
    CONF_TRANSPORT_UID,
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_DETECTION_BASELINE,
    # Raw camera status / param keys that could expose identity or credentials
    "deviceid",
    "realdeviceid",
    "uid",
    "vuid",
    "mac",
    "wifi_mac",
    "eth_mac",
    "ip",
    "gateway",
    "dns1",
    "dns2",
    "ssid",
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
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return pre-sanitized diagnostics for a config entry."""
    coordinator: OkamCoordinator = entry.runtime_data
    data = coordinator.data
    interval = coordinator.update_interval
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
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
            "wifi_ssid": data.wifi_ssid,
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
            coordinator.liveview_proxy.stats().as_diagnostics_dict()
            if getattr(coordinator, "liveview_proxy", None) is not None
            else {"status": "disabled"}
        ),
        "snapshot_cache": (
            coordinator.snapshot_cache.stats.as_dict()
            if getattr(coordinator, "snapshot_cache", None) is not None
            else {"status": "disabled"}
        ),
        "status": async_redact_data(dict(data.status), TO_REDACT),
        "camera_params": async_redact_data(dict(data.camera_params), TO_REDACT),
    }
