"""Number entities: speaker and microphone volume sliders (0-31)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_DETECTION_HOLD_SECONDS, DEFAULT_DETECTION_HOLD_SECONDS
from .coordinator import OkamCoordinator
from .entity import OkamEntity

VOLUME_MIN = 0
VOLUME_MAX = 31
MOTION_HOLD_MIN = 10
MOTION_HOLD_MAX = 600


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    status = coordinator.data.status
    entities: list[NumberEntity] = []
    if status.get("haveHorn", "1") != "0":
        entities.append(
            OkamVolumeNumber(
                coordinator,
                entry.entry_id,
                suffix="speaker_volume",
                name="Speaker volume",
                icon="mdi:volume-high",
                param_key="outvolume",
                is_speaker=True,
            )
        )
    if status.get("haveMic", "1") != "0":
        entities.append(
            OkamVolumeNumber(
                coordinator,
                entry.entry_id,
                suffix="mic_volume",
                name="Microphone volume",
                icon="mdi:microphone",
                param_key="involume",
                is_speaker=False,
            )
        )
    if not coordinator.is_coexist:
        entities.append(OkamMotionHoldNumber(coordinator, entry.entry_id))
    if entities:
        async_add_entities(entities)


class OkamVolumeNumber(OkamEntity, NumberEntity):
    """Camera speaker or microphone volume slider (0-31)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = float(VOLUME_MIN)
    _attr_native_max_value = float(VOLUME_MAX)
    _attr_native_step = 1.0
    _attr_mode = NumberMode.SLIDER

    def __init__(
        self,
        coordinator: OkamCoordinator,
        entry_id: str,
        *,
        suffix: str,
        name: str,
        icon: str,
        param_key: str,
        is_speaker: bool,
    ) -> None:
        super().__init__(coordinator, entry_id, suffix)
        self._attr_name = name
        self._attr_icon = icon
        self._param_key = param_key
        self._is_speaker = is_speaker

    @property
    def native_value(self) -> float | None:
        raw = self.coordinator.data.camera_params.get(self._param_key)
        if raw is None:
            return None
        try:
            val = int(raw)
        except ValueError:
            return None
        return float(max(VOLUME_MIN, min(VOLUME_MAX, val)))

    async def async_set_native_value(self, value: float) -> None:
        level = max(VOLUME_MIN, min(VOLUME_MAX, int(round(value))))
        if self._is_speaker:
            await self.coordinator.async_command(
                lambda c, s: c.speaker_volume(s, level)
            )
        else:
            await self.coordinator.async_command(
                lambda c, s: c.mic_volume(s, level)
            )
        self.coordinator.data.camera_params[self._param_key] = str(level)
        self.async_write_ha_state()
        await self.coordinator.async_request_heavy_refresh()


class OkamMotionHoldNumber(OkamEntity, NumberEntity):
    """How long the Motion binary sensor stays ON after the latest alert."""

    _attr_name = "Motion hold time"
    _attr_icon = "mdi:timer-outline"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = float(MOTION_HOLD_MIN)
    _attr_native_max_value = float(MOTION_HOLD_MAX)
    _attr_native_step = 1.0
    _attr_native_unit_of_measurement = "s"
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: OkamCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "motion_hold_seconds")

    @property
    def native_value(self) -> float:
        raw = self.coordinator.config_entry.options.get(
            CONF_DETECTION_HOLD_SECONDS, DEFAULT_DETECTION_HOLD_SECONDS
        )
        return float(int(raw))

    async def async_set_native_value(self, value: float) -> None:
        seconds = max(MOTION_HOLD_MIN, min(MOTION_HOLD_MAX, int(round(value))))
        await self.coordinator.async_update_options_without_reload(
            {CONF_DETECTION_HOLD_SECONDS: seconds}
        )
        self.async_write_ha_state()
