"""Buttons: PTZ presets, patrols, center/calibrate."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.util import dt as dt_util

from .const import CONF_IS_LOW_POWER
from .coordinator import OkamCoordinator
from .entity import OkamEntity

WAKE_TIMEOUT_SECONDS = 20.0

# How long the motor is driven per nudge. Measured on ZH161: steps ~= 520/s
# after a ~0.3s start-up, so 0.3s gave ~105 steps and 0.75s gives ~330.
PTZ_NUDGE_HOLD = 0.75
# Only race a P2P move when ONVIF has not answered by then. Benchmarked on the
# same camera: ONVIF move median 0.03s (11/12 fast), P2P move median 0.38s and
# several runs where the motor swept the whole range, so P2P is a last resort.
PTZ_HEDGE_AFTER = 1.0
# How long to wait for a slow in-flight move command to land before returning.
# Workers that outlive cleanup retain a completion callback.
PTZ_LATE_WAIT = 6.0
PTZ_STOP_WAIT = 2.0
_LOGGER = logging.getLogger(__name__)

# Strong references for shielded PTZ stop cleanup tasks so double cancellation
# cannot garbage-collect an in-flight stop before it finishes.
_PENDING_PTZ_MOVES: set[asyncio.Task] = set()
_PENDING_PTZ_STOPS: set[asyncio.Task[None]] = set()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    has_motor = coordinator.data.status.get("haveMotor", "1") != "0"
    buttons: list[ButtonEntity] = []
    entry_data = entry.data if isinstance(getattr(entry, "data", None), Mapping) else {}
    is_low_power = entry_data.get(CONF_IS_LOW_POWER) is True
    if coordinator.is_coexist:
        # Keep-App mode: ONVIF ContinuousMove/Stop works over TCP 10080
        if has_motor:
            buttons += [
                OkamPTZMove(coordinator, entry.entry_id, d)
                for d in ("up", "down", "left", "right")
            ]
            buttons.append(OkamPTZStop(coordinator, entry.entry_id, "ptz_stop"))
        if is_low_power:
            buttons.append(OkamWakeCamera(coordinator, entry.entry_id, "wake_camera"))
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
    if is_low_power:
        buttons.append(OkamWakeCamera(coordinator, entry.entry_id, "wake_camera"))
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
            lambda client, session: client.preset(session, "goto", self._index), motor=True)


class OkamCenter(OkamEntity, ButtonEntity):
    _attr_name = "Center camera"
    _attr_icon = "mdi:image-filter-center-focus"

    async def async_press(self) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.ptz_center(session), motor=True)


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

        async def repeat():
            await asyncio.sleep(0.15)
            return await self.coordinator.async_onvif_stop()

        tasks = [self.coordinator.async_onvif_stop(), repeat()]
        transports = "ONVIF"
        if not self.coordinator.is_coexist:
            tasks.append(self.coordinator.async_p2p_stop(_p2p_stop, direction))
            transports += "/P2P"
        results = await asyncio.gather(*tasks, return_exceptions=True)
        if all(isinstance(result, BaseException) or result is False for result in results):
            _LOGGER.warning("PTZ stop failed for %s over %s", direction, transports)

    async def async_press(self) -> None:
        if not self.coordinator.check_motor_start(nudge=True):
            return
        self.coordinator.ptz_busy = True
        direction = self._direction
        coord = self.coordinator
        generation = coord._stop_generation

        def _p2p_move(client, session) -> None:
            if generation != coord._stop_generation:
                raise HomeAssistantError("Movement cancelled by Stop.")
            client.ptz_move(session, direction, speed=10)

        tasks: list[asyncio.Task] = []
        owner = coord.ptz_owner = object()
        coord.ptz_stop_needed = False
        cleanup_finished = False

        def _register_move(coro) -> asyncio.Task:
            task = asyncio.ensure_future(coro)
            tasks.append(task)
            _PENDING_PTZ_MOVES.add(task)
            task.add_done_callback(_on_late_move_done)
            return task

        loop = asyncio.get_running_loop()

        async def _stop_until_quiet(deadline: float) -> None:
            # Another worker can finish while a stop is in flight.
            while True:
                coord.ptz_stop_needed = False
                # Timeout only the waiter. Keep the generation closed to new
                # nudges until all dispatched executor calls actually finish.
                batch = asyncio.create_task(self._redundant_stop(direction))
                _PENDING_PTZ_STOPS.add(batch)
                batch.add_done_callback(_PENDING_PTZ_STOPS.discard)
                coord.ptz_stops.add(batch)
                batch.add_done_callback(coord.ptz_stops.discard)
                remaining = max(0, deadline - loop.time())
                await asyncio.wait([batch], timeout=min(PTZ_STOP_WAIT, remaining))
                if not coord.ptz_stop_needed:
                    return

        async def _stop_if_idle():
            # A newer active nudge owns its own final stop.
            if coord.ptz_busy:
                return
            coord.ptz_busy = True
            try:
                await _stop_until_quiet(loop.time() + PTZ_STOP_WAIT)
            finally:
                coord.ptz_busy = False

        def _on_late_move_done(task: asyncio.Task) -> None:
            _PENDING_PTZ_MOVES.discard(task)
            if task.cancelled():
                return
            task.exception()
            if not cleanup_finished:
                return
            coord.ptz_stop_needed = True
            if coord.ptz_owner is not owner and coord.ptz_busy:
                return
            stop_task = asyncio.create_task(_stop_if_idle())
            _PENDING_PTZ_STOPS.add(stop_task)
            stop_task.add_done_callback(_PENDING_PTZ_STOPS.discard)

        async def _move_hedged() -> None:
            """Start the move on ONVIF; if it is slow, race a P2P move.

            Registers each move task in ``tasks`` at creation time so any
            cancellation or failure still stops dispatched moves.
            """
            onvif_task = _register_move(coord.async_onvif_move(direction, speed=0.5))
            done, _ = await asyncio.wait([onvif_task], timeout=PTZ_HEDGE_AFTER)
            onvif_ok = (
                bool(done)
                and not onvif_task.cancelled()
                and onvif_task.exception() is None
            )
            if not onvif_ok and not coord.is_coexist and generation == coord._stop_generation:
                _register_move(coord.async_command(_p2p_move, motor=True, owned=True))
            pending = set(tasks)
            while pending:
                done, pending = await asyncio.wait(
                    pending, return_when=asyncio.FIRST_COMPLETED
                )
                if any(
                    not t.cancelled() and t.exception() is None for t in done
                ):
                    return
            raise HomeAssistantError("PTZ move failed on every path")

        async def _cleanup() -> None:
            nonlocal cleanup_finished
            try:
                if tasks:
                    late = [t for t in tasks if not t.done()]
                    deadline = loop.time() + PTZ_STOP_WAIT
                    if late:
                        deadline += PTZ_LATE_WAIT
                    await _stop_until_quiet(deadline)
                    if late:
                        # A slow move can land after our stop and would run the
                        # motor on. Wait for it, then stop again.
                        _, pending = await asyncio.wait(
                            late, timeout=min(PTZ_LATE_WAIT, max(0, deadline - loop.time()))
                        )
                        while True:
                            await _stop_until_quiet(deadline)
                            # A move may land during the repeat stop itself.
                            remaining = {t for t in pending if not t.done()}
                            if remaining == pending:
                                break
                            pending = remaining
            finally:
                cleanup_finished = True
                coord.ptz_busy = False

        try:
            async with asyncio.timeout(12.0):
                await _move_hedged()
            await asyncio.sleep(PTZ_NUDGE_HOLD)
        finally:
            if tasks:
                cleanup_task = asyncio.create_task(_cleanup())
                _PENDING_PTZ_STOPS.add(cleanup_task)
                cleanup_task.add_done_callback(_PENDING_PTZ_STOPS.discard)
                await asyncio.shield(cleanup_task)
            else:
                coord.ptz_busy = False


class OkamPTZStop(OkamEntity, ButtonEntity):
    _attr_name = "PTZ stop"
    _attr_icon = "mdi:stop-circle"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    async def async_press(self) -> None:
        if self.coordinator.is_coexist:
            await self.coordinator.async_onvif_stop()
            return

        def stop_all(client, session):
            for direction in ("up", "down", "left", "right"):
                client.ptz_stop(session, direction)
            client.patrol(session, "horizontal", False)
            client.patrol(session, "vertical", False)

        await self.coordinator.async_p2p_stop(stop_all)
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
            lambda client, session: client.reboot(session), replay=False)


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
            lambda client, session: client.restore_factory(session), replay=False)


class OkamWakeCamera(OkamEntity, ButtonEntity):
    """Explicit opt-in cloud wake button for low-power battery cameras.

    Stays visible and tappable while sleeping (and even before opt-in is enabled)
    so users can discover the option directly or retry after charging a camera.
    Passive stills and dashboards never call this button.
    """

    _attr_translation_key = "wake_camera"
    _attr_icon = "mdi:power-standby"

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        from .coordinator import WakeStatus

        outcome = await self.coordinator.async_ensure_awake(
            timeout=WAKE_TIMEOUT_SECONDS
        )
        if outcome.status in (WakeStatus.ALREADY_AWAKE, WakeStatus.WOKEN):
            return
        raise HomeAssistantError(outcome.message or "Cloud wake request failed.")
