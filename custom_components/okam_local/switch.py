"""Switches: siren, IR-cut, humanoid tracking, motion-alarm arming."""

from __future__ import annotations

import datetime

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory

from .coordinator import OkamCoordinator
from .entity import OkamEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    switches: list[SwitchEntity] = [
        OkamSiren(coordinator, entry.entry_id, "siren"),
        OkamIRCut(coordinator, entry.entry_id, "ircut"),
        OkamOsdSwitch(coordinator, entry.entry_id, "osd"),
        OkamHideLedSwitch(coordinator, entry.entry_id, "hide_led"),
        OkamTracking(coordinator, entry.entry_id, "tracking"),
        OkamHumanoidFrameSwitch(coordinator, entry.entry_id, "humanoid_frame"),
        OkamMotionArm(coordinator, entry.entry_id, "motion_arm"),
        OkamTelnet(coordinator, entry.entry_id, "telnet"),
    ]
    if coordinator.data.status.get("haveMotor", "1") != "0":
        switches += [
            OkamPatrolSwitch(coordinator, entry.entry_id, "horizontal"),
            OkamPatrolSwitch(coordinator, entry.entry_id, "vertical"),
        ]
    async_add_entities(switches)


class OkamSiren(OkamEntity, SwitchEntity):
    """Siren switch. The camera firmware auto-stops the siren after ~10s;
    the switch state reflects what the camera reports, not intent."""

    _attr_name = "Siren"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:bullhorn"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.siren_status == "1"

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "note": "the camera itself stops the siren after ~10 seconds "
                    "(vendor firmware); the switch mirrors what the camera reports"
        }

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.siren(session, True))
        self.coordinator.data.siren_status = "1"  # optimistic; poll confirms
        self.async_write_ha_state()
        # fast polling now, so the camera's ~10s auto-stop flips the switch
        # promptly instead of waiting for the next 30s poll
        self.coordinator.update_interval = datetime.timedelta(seconds=3)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.siren(session, False))
        self.coordinator.data.siren_status = "0"  # optimistic; poll confirms
        self.async_write_ha_state()


class OkamIRCut(OkamEntity, SwitchEntity):
    _attr_name = "IR cut filter"
    _attr_icon = "mdi:eye-circle"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.ircut == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.ir_cut(session, True))
        self.coordinator.data.ircut = "1"  # optimistic; poll confirms
        self.coordinator.data.camera_params["ircut"] = "1"
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.ir_cut(session, False))
        self.coordinator.data.ircut = "0"  # optimistic; poll confirms
        self.coordinator.data.camera_params["ircut"] = "0"
        self.async_write_ha_state()


class OkamTracking(OkamEntity, SwitchEntity):
    _attr_name = "Humanoid tracking"
    _attr_icon = "mdi:human-handsup"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.tracking_enable == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.tracking(session, True))
        self.coordinator.data.tracking_enable = "1"  # optimistic; poll confirms
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.tracking(session, False))
        self.coordinator.data.tracking_enable = "0"  # optimistic; poll confirms
        self.async_write_ha_state()


class OkamMotionArm(OkamEntity, SwitchEntity):
    _attr_name = "Motion alarm"
    _attr_icon = "mdi:motion-sensor"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.motion_armed == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.motion_arming(session, True))
        self.coordinator.data.motion_armed = "1"  # optimistic; poll confirms
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.motion_arming(session, False))
        self.coordinator.data.motion_armed = "0"  # optimistic; poll confirms
        self.async_write_ha_state()


class OkamTelnet(OkamEntity, SwitchEntity):
    """Developer telnet switch (cmd=2101). Disabled by default for safety.

    Telnet clears automatically on camera reboot. State is optimistic because
    the camera does not report telnet status in get_status.cgi.
    """

    _attr_name = "Telnet (developer)"
    _attr_icon = "mdi:console"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_assumed_state = True

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, suffix: str) -> None:
        super().__init__(coordinator, entry_id, suffix)
        self._is_on = False

    @property
    def is_on(self) -> bool:
        return self._is_on

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.telnet(session, True))
        self._is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.telnet(session, False))
        self._is_on = False
        self.async_write_ha_state()


class OkamPatrolSwitch(OkamEntity, SwitchEntity):
    """Horizontal or vertical PTZ patrol switch with live status readback."""

    def __init__(self, coordinator: OkamCoordinator, entry_id: str, axis: str) -> None:
        super().__init__(coordinator, entry_id, f"patrol_{axis}")
        self._axis = axis
        self._status_key = (
            "preset_cruise_status_h" if axis == "horizontal" else "preset_cruise_status_v"
        )
        self._attr_name = f"{axis.capitalize()} patrol"
        self._attr_icon = (
            "mdi:swap-horizontal" if axis == "horizontal" else "mdi:swap-vertical"
        )

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.status.get(self._status_key, "0") == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.patrol(session, self._axis, True)
        )
        self.coordinator.data.status[self._status_key] = "1"
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.patrol(session, self._axis, False)
        )
        self.coordinator.data.status[self._status_key] = "0"
        self.async_write_ha_state()


class OkamOsdSwitch(OkamEntity, SwitchEntity):
    """Toggle the camera's on-screen timestamp overlay (param=10)."""

    _attr_name = "OSD timestamp"
    _attr_icon = "mdi:clock-digital"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.camera_params.get("OSDEnable", "0") == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(lambda client, session: client.osd(session, True))
        self.coordinator.data.camera_params["OSDEnable"] = "1"
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(lambda client, session: client.osd(session, False))
        self.coordinator.data.camera_params["OSDEnable"] = "0"
        self.async_write_ha_state()


class OkamHideLedSwitch(OkamEntity, SwitchEntity):
    """Hide or show the camera's status LED (cmd=2125)."""

    _attr_name = "Hide status LED"
    _attr_icon = "mdi:led-off"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.hide_led_disable == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.hide_led(session, True)
        )
        self.coordinator.data.hide_led_disable = "1"
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.hide_led(session, False)
        )
        self.coordinator.data.hide_led_disable = "0"
        self.async_write_ha_state()


class OkamHumanoidFrameSwitch(OkamEntity, SwitchEntity):
    """Toggle the humanoid detection bounding box on the video stream (cmd=2126)."""

    _attr_name = "Humanoid detection box"
    _attr_icon = "mdi:vector-square"

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.humanoid_frame == "1"

    async def async_turn_on(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.humanoid_frame(session, True)
        )
        self.coordinator.data.humanoid_frame = "1"
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self.coordinator.async_command(
            lambda client, session: client.humanoid_frame(session, False)
        )
        self.coordinator.data.humanoid_frame = "0"
        self.async_write_ha_state()
