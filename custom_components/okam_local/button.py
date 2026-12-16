"""Buttons: PTZ presets, patrols, center/calibrate."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.util import dt as dt_util

from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    has_motor = coordinator.data.status.get("haveMotor", "1") != "0"
    buttons: list[ButtonEntity] = []
    if coordinator.is_coexist:
        # Keep-App mode: ONVIF ContinuousMove/Stop works over TCP 10080
        if has_motor:
            buttons += [
                OkamPTZMove(coordinator, entry.entry_id, d)
                for d in ("up", "down", "left", "right")
            ]
            buttons.append(OkamPTZStop(coordinator, entry.entry_id, "ptz_stop"))
        async_add_entities(buttons)
        return
    if has_motor:
        buttons.append(OkamCenter(coordinator, entry.entry_id, "center"))
        buttons += [OkamPreset(coordinator, entry.entry_id, i) for i in range(1, 6)]
        buttons += [OkamPresetSet(coordinator, entry.entry_id, i) for i in range(1, 6)]
        buttons += [
            OkamPTZMove(coordinator, entry.entry_id, d)
            for d in ("up", "down", "left", "right")
        ]
        buttons.append(OkamPTZStop(coordinator, entry.entry_id, "ptz_stop"))
    buttons.append(OkamEnableRtspOnvif(coordinator, entry.entry_id, "enable_rtsp_onvif"))
    buttons.append(OkamSyncClock(coordinator, entry.entry_id, "sync_clock"))
    buttons.append(OkamReboot(coordinator, entry.entry_id, "reboot"))
    buttons.append(OkamFactoryReset(coordinator, entry.entry_id, "factory_reset"))
    async_add_entities(buttons)


class OkamPreset(OkamEntity, ButtonEntity):
    _attr_icon = "mdi:map-marker"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, index: int) -> None:
        super().__init__(coordinator, entry_id, f"preset{index}")
        self._attr_name = f"Preset {index}"
        self._index = index

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.preset(session, "goto", self._index))


class OkamCenter(OkamEntity, ButtonEntity):
    _attr_name = "Center / calibrate"
    _attr_icon = "mdi:image-filter-center-focus"

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.ptz_center(session))


class OkamPresetSet(OkamEntity, ButtonEntity):
    """Save the camera's current position into preset slot N.

    Placed in the Configuration card (EntityCategory.CONFIG) on purpose:
    it overwrites stored positions, so it must not sit next to the daily-use
    goto buttons where a mis-tap would silently replace a saved angle.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:content-save"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, index: int) -> None:
        super().__init__(coordinator, entry_id, f"preset_set{index}")
        self._attr_name = f"Save preset {index}"
        self._index = index

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.preset(session, "set", self._index))


PTZ_ICONS = {
    "up": "mdi:arrow-up-bold",
    "down": "mdi:arrow-down-bold",
    "left": "mdi:arrow-left-bold",
    "right": "mdi:arrow-right-bold",
}


class OkamPTZMove(OkamEntity, ButtonEntity):
    """Start a PTZ move; the camera stops it automatically after ~3 seconds.

    Press = 3-second nudge (safe, no runaway motion). The PTZ stop button
    stops immediately if needed before the auto-stop fires.
    """

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, direction: str) -> None:
        super().__init__(coordinator, entry_id, f"ptz_{direction}")
        self._attr_name = f"PTZ {direction}"
        self._attr_icon = PTZ_ICONS[direction]
        self._direction = direction

    async def async_press(self) -> None:
        direction = self._direction

        if self.coordinator.is_coexist:
            await self.coordinator.async_onvif_move(direction, speed=0.5)
            self.coordinator.schedule_ptz_stop(2.0, self.coordinator.async_onvif_stop)
            return

        async def stop_later() -> None:
            await self.coordinator.async_command(
                lambda client, session: client.ptz_stop(session, direction))

        await self.coordinator.async_command(
            lambda client, session: client.ptz_move(session, direction, speed=10))
        # auto-stop 3 seconds later; another PTZ press or PTZ stop cancels early
        self.coordinator.schedule_ptz_stop(3.0, stop_later)


class OkamPTZStop(OkamEntity, ButtonEntity):
    _attr_name = "PTZ stop"
    _attr_icon = "mdi:stop-circle"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        self.coordinator.cancel_ptz_timer()
        if self.coordinator.is_coexist:
            await self.coordinator.async_onvif_stop()
            return

        def stop_all(client, session):
            for direction in ("up", "down", "left", "right"):
                client.ptz_stop(session, direction)
            client.patrol(session, "horizontal", False)
            client.patrol(session, "vertical", False)

        await self.coordinator.async_command(stop_all)
        self.coordinator.data.status["preset_cruise_status_h"] = "0"
        self.coordinator.data.status["preset_cruise_status_v"] = "0"
        self.coordinator.async_update_listeners()


class OkamEnableRtspOnvif(OkamEntity, ButtonEntity):
    """Unlock/heal local RTSP (10554/10555) and ONVIF (10080) without rebooting.

    Disabled by default because adoption already unlocks RTSP/ONVIF automatically;
    enable from Diagnostics if you ever need to re-sync RTSP credentials or heal.
    """

    _attr_name = "Enable RTSP / ONVIF"
    _attr_icon = "mdi:cctv"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        entry = self.coordinator.config_entry
        rtsp_pwd = (
            (entry.options.get("rtsp_password") if entry else None)
            or (entry.data.get("rtsp_password") if entry else None)
            or self.coordinator.creds.device_password
        )
        await self.coordinator.async_command(
            lambda client, session: client.enable_rtsp_onvif(
                session, rtsp_password=rtsp_pwd
            )
        )
        # Re-probe RTSP lens ports now that RTSP/ONVIF are open
        await self.hass.config_entries.async_reload(self._entry_id)


class OkamSyncClock(OkamEntity, ButtonEntity):
    """Sync the camera's clock and timezone to Home Assistant (for WAN-blocked cameras)."""

    _attr_name = "Sync clock"
    _attr_icon = "mdi:clock-check"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        now = dt_util.now()
        utc_ts = int(now.timestamp())
        offset = now.utcoffset()
        tz_posix = -int(offset.total_seconds()) if offset is not None else 0
        await self.coordinator.async_command(
            lambda client, session: client.set_datetime(
                session,
                unix_timestamp=utc_ts,
                tz_offset_seconds=tz_posix,
                ntp_enable=False,
            )
        )


class OkamReboot(OkamEntity, ButtonEntity):
    """Restart the camera. Drops streams and control for about a minute."""

    _attr_name = "Restart camera"
    _attr_icon = "mdi:restart"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.reboot(session))


class OkamFactoryReset(OkamEntity, ButtonEntity):
    """Software factory reset (keeps WiFi, clears owner credentials).

    Disabled by default in the entity registry to prevent accidental resets.
    """

    _attr_name = "Factory reset (keeps WiFi)"
    _attr_icon = "mdi:restore-alert"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.restore_factory(session))
