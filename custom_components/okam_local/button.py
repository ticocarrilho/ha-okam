"""Buttons: PTZ presets, patrols, center/calibrate."""

from __future__ import annotations

import asyncio

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.util import dt as dt_util

from .coordinator import OkamCoordinator
from .entity import OkamEntity

# How long the motor is driven per nudge. Measured on ZH161: steps ~= 520/s
# after a ~0.3s start-up, so 0.3s gave ~105 steps and 0.75s gives ~330.
PTZ_NUDGE_HOLD = 0.75
# Only race a P2P move when ONVIF has not answered by then. Benchmarked on the
# same camera: ONVIF move median 0.03s (11/12 fast), P2P move median 0.38s and
# several runs where the motor swept the whole range, so P2P is a last resort.
PTZ_HEDGE_AFTER = 1.0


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
    buttons.append(OkamResetImageSettings(coordinator, entry.entry_id, "reset_image_settings"))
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
    _attr_name = "Center camera"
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
    _attr_entity_registry_enabled_default = False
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
    """Short, guarded PTZ nudge (~0.4 seconds) that awaits completion.

    Ignores rapid repeat taps while a nudge is already in progress so impatient
    clicks do not queue up multiple delayed moves. For continuous press-and-hold
    movement, use the `okam_local.ptz_move` and `okam_local.ptz_stop` services.
    """

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, direction: str) -> None:
        super().__init__(coordinator, entry_id, f"ptz_{direction}")
        self._attr_name = f"PTZ {direction}"
        self._attr_icon = PTZ_ICONS[direction]
        self._direction = direction

    async def _redundant_stop(self, direction: str) -> None:
        """Stop over ONVIF and P2P at once, then ONVIF again.

        Measured on a ZH161 camera: the ONVIF Stop alone took 0.16s to 1.5s,
        and the motor keeps running until it lands (about 500 steps/s), which
        caused overshoot. Racing a second path plus one repeat bounds that.
        """

        def _p2p_stop(client, session) -> None:
            client.ptz_stop(session, direction)

        tasks = [self.coordinator.async_onvif_stop()]
        if not self.coordinator.is_coexist:
            tasks.append(self.coordinator.async_command(_p2p_stop))
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=2.0
            )
        except TimeoutError:
            pass
        try:
            await asyncio.sleep(0.15)
            await self.coordinator.async_onvif_stop()
        except Exception:  # noqa: BLE001 - best-effort repeat
            pass

    async def async_press(self) -> None:
        if self.coordinator.ptz_busy:
            return
        self.coordinator.ptz_busy = True
        direction = self._direction
        coord = self.coordinator

        def _p2p_move(client, session) -> None:
            client.ptz_move(session, direction, speed=10)

        async def _move_hedged() -> list[asyncio.Task]:
            """Start the move on ONVIF; if it is slow, race a P2P move.

            The camera's ONVIF server occasionally takes 0.5s to 5s to accept a
            move. Returns the move tasks so late arrivals can be re-stopped.
            """
            tasks = [asyncio.ensure_future(coord.async_onvif_move(direction, speed=0.5))]
            done, _ = await asyncio.wait(tasks, timeout=PTZ_HEDGE_AFTER)
            onvif_ok = bool(done) and tasks[0].exception() is None
            if not onvif_ok and not coord.is_coexist:
                tasks.append(asyncio.ensure_future(coord.async_command(_p2p_move)))
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                if any(t.exception() is None for t in done):
                    return tasks
            raise HomeAssistantError("PTZ move failed on every path")

        tasks: list[asyncio.Task] = []
        try:
            tasks = await _move_hedged()
            try:
                await asyncio.sleep(PTZ_NUDGE_HOLD)
            finally:
                late = [t for t in tasks if not t.done()]
                await self._redundant_stop(direction)
                if late:
                    # A slow move can land after our stop and would run the
                    # motor on. Wait for it, then stop again.
                    await asyncio.wait(late, timeout=6.0)
                    await self._redundant_stop(direction)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            for t in tasks:
                if t.done() and not t.cancelled():
                    t.exception()  # mark retrieved
            self.coordinator.ptz_busy = False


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


class OkamResetImageSettings(OkamEntity, ButtonEntity):
    """Reset brightness, contrast, saturation, and hue back to default (128)."""

    _attr_name = "Reset image settings"
    _attr_icon = "mdi:restore"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.reset_image_settings(session)
        )
        self.coordinator.data.camera_params["vbright"] = "128"
        self.coordinator.data.camera_params["vcontrast"] = "128"
        self.coordinator.data.camera_params["vsaturation"] = "128"
        self.async_write_ha_state()
        self.coordinator.async_update_listeners()
        await self.coordinator.async_request_heavy_refresh()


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
