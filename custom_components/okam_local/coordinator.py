"""Data update coordinator: polls status/params/light/siren/tracking each cycle.

Maintains a single persistent P2P session with a 20s idle TTL so we do not
exhaust the camera's 4-slot P2P table while still keeping polls fast. A
threading lock serializes session use per camera so entity commands never
race the poll.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_RTSP_PASSWORD, DEFAULT_DEVICE_PASSWORD, POLL_INTERVAL_SECONDS
from .okam.commands import OkamClient
from .okam.nvr import NvrError, OkamNvrClient, OsdConfig
from .okam.onvif import OnvifPtzClient
from .okam.session import Credentials, OkamError, OkamSession, SessionConfig

_LOGGER = logging.getLogger(__name__)
_SESSION_IDLE_TTL = 20.0  # camera drops idle P2P sessions well before 30s
_POLL_DEPHASE_MAX_SECONDS = 10.0


def _poll_offset_seconds(entry: ConfigEntry | None, creds: Credentials) -> float:
    """Return a stable, deterministic poll offset in [0.0, _POLL_DEPHASE_MAX_SECONDS).

    Derived from vuid/entry_id (falling back to transport_uid or host) so a fleet
    of cameras does not poll in lockstep while keeping intervals >= POLL_INTERVAL_SECONDS.
    """
    entry_id = getattr(entry, "entry_id", "") if entry is not None else ""
    identity = str(creds.vuid or entry_id or creds.transport_uid or creds.host)
    digest = hashlib.sha256(identity.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:4], "big") % 1000
    return (bucket / 1000.0) * _POLL_DEPHASE_MAX_SECONDS


def _parse_guard_preset(raw: str | None) -> str | None:
    """Parse a watch_preset / guard preset integer in firmware range 0..16."""
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
    except ValueError:
        return None
    return str(val) if 0 <= val <= 16 else None


@dataclass
class OkamData:
    status: dict[str, str] = field(default_factory=dict)
    camera_params: dict[str, str] = field(default_factory=dict)
    light_on: bool = False
    whiteled: int = 100
    ircut: str = "0"
    night_mode: str = "0"
    tracking_enable: str = "0"
    hide_led_disable: str = "0"
    humanoid_frame: str = "0"
    humanoid_sensitive: str | None = None
    clock_12h_mode: str | None = None
    guard_preset: str | None = None
    ir_led_brightness: str | None = None
    motion_armed: str = "0"
    siren_status: str = "0"
    wifi_rssi: int | None = None
    wifi_ssid: str | None = None
    osd: OsdConfig | None = None


class OkamCoordinator(DataUpdateCoordinator[OkamData]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        creds: Credentials,
    ) -> None:
        self._poll_offset_seconds = _poll_offset_seconds(entry, creds)
        self._base_update_interval = datetime.timedelta(
            seconds=POLL_INTERVAL_SECONDS + self._poll_offset_seconds
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"okam-{creds.host}",
            update_interval=self._base_update_interval,
        )
        self.creds = creds
        self.client = OkamClient(creds)
        self.data = OkamData()
        self._lock = threading.Lock()
        # Persistent P2P session: the camera keeps an internal session slot per
        # client (max 4, shared with the app) and slots leak for a while after
        # a socket closes. Reusing one session avoids exhausting the slots that
        # previously starved polls (28s latencies) and commands (no frames).
        self._session: OkamSession | None = None
        self._last_activity: float = 0.0
        self._poll_count = 0
        self._heavy = False
        self._force_heavy = False
        self._onvif: OnvifPtzClient | None = None
        self._ptz_stop_unsub = None
        self.ptz_busy = False
        self.go2rtc_names: dict[str, str] = {}
        self.go2rtc_enabled = False
        self.platforms: list = []
        self.detection_manager = None
        self.detection_start_task = None
        self.liveview_proxy = None
        self.snapshot_cache = None
        self._suppress_reload_count: int = 0

    def update_entry_without_reload(
        self,
        *,
        data: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> None:
        """Persist entry data/options without triggering the entry reload listener."""
        kwargs: dict[str, Any] = {}
        if data is not None:
            kwargs["data"] = data
        if options is not None:
            kwargs["options"] = options
        if not kwargs:
            return
        self._suppress_reload_count += 1
        changed = self.hass.config_entries.async_update_entry(
            self.config_entry, **kwargs
        )
        if changed is False:
            self._suppress_reload_count = max(0, self._suppress_reload_count - 1)

    async def async_update_options_without_reload(self, updates: dict[str, Any]) -> None:
        """Persist option updates without triggering the entry reload listener."""
        new_options = dict(self.config_entry.options)
        new_options.update(updates)
        self.update_entry_without_reload(options=new_options)

    def consume_suppress_reload(self) -> bool:
        """Atomically decrement and consume one pending reload suppression."""
        if self._suppress_reload_count > 0:
            self._suppress_reload_count -= 1
            return True
        return False

    @property
    def is_coexist(self) -> bool:
        """True when paired alongside the stock O-KAM app (ExUser / plaintext password)."""
        return not bool(self.creds.user_id)

    def _ensure_session(self) -> OkamSession:
        if self._session is not None and (
            time.monotonic() - self._last_activity > _SESSION_IDLE_TTL
        ):
            self._drop_session()
        if self._session is None:
            self._session = OkamSession(
                self.creds, SessionConfig(request_timeout=2.5, retries=2)
            )
            self._session.__enter__()
        return self._session

    def _drop_session(self) -> None:
        if self._session is not None:
            try:
                self._session.__exit__()
            finally:
                self._session = None

    def _call(self, fn):
        """Run fn(client, session) on the persistent session, reconnecting once."""
        for attempt in (1, 2):
            try:
                session = self._ensure_session()
                res = fn(self.client, session)
                self._last_activity = time.monotonic()
                return res
            except OkamError:
                self._drop_session()
                if attempt == 2:
                    raise

    def _fill_poll(self, data: OkamData) -> None:
        data.status = self._call(lambda client, s: client.get_status(s).raw)
        status_guard = _parse_guard_preset(data.status.get("watch_preset"))
        if self.is_coexist or not self._heavy:
            # Coexistence mode (ExUser 254) only permits get_status.cgi; light
            # polls also skip heavy details to keep the 30s cadence fast.
            data.camera_params = dict(self.data.camera_params)
            data.light_on = self.data.light_on
            data.siren_status = self.data.siren_status
            data.whiteled = self.data.whiteled
            data.tracking_enable = self.data.tracking_enable
            data.hide_led_disable = self.data.hide_led_disable
            data.humanoid_frame = self.data.humanoid_frame
            data.humanoid_sensitive = self.data.humanoid_sensitive
            data.clock_12h_mode = self.data.clock_12h_mode
            data.guard_preset = (
                self.data.guard_preset
                if self.is_coexist or status_guard is None
                else status_guard
            )
            data.ir_led_brightness = self.data.ir_led_brightness
            data.motion_armed = self.data.motion_armed
            data.wifi_rssi = self.data.wifi_rssi
            data.wifi_ssid = self.data.wifi_ssid
            data.osd = self.data.osd
            if self.is_coexist and self._heavy:
                try:
                    data.osd = OkamNvrClient(self.creds.host, timeout=2.0).get_osd()
                except NvrError:
                    pass
            return
        try:
            data.camera_params = self._call(
                lambda client, s: client.get_camera_params(s))
        except OkamError:
            data.camera_params = dict(self.data.camera_params)
        try:
            ls = self._call(lambda client, s: client.light_state(s))
            data.light_on = ls.on
            data.siren_status = ls.siren_status
        except OkamError:
            data.light_on = data.status.get("manual_light_status") == "1"
        try:
            data.whiteled = int(self._call(lambda client, s: client.request(
                s, "get_whiteled_value.cgi", [], expect="whiteled")
            ).get("whiteled", "100"))
        except (OkamError, ValueError):
            data.whiteled = 100
        try:
            data.tracking_enable = self._call(
                lambda client, s: client.tracking_status(s)).get("enable", "0")
        except OkamError:
            pass
        try:
            data.hide_led_disable = self._call(
                lambda client, s: client.hide_led_status(s)).get("hide_led_disable", "0")
        except OkamError:
            pass
        try:
            pd_cfg = self._call(lambda client, s: client.pd_config_status(s))
            data.humanoid_frame = pd_cfg.get("bHumanoidFrame", "0")
            if pd_cfg.get("sensitive"):
                data.humanoid_sensitive = pd_cfg["sensitive"]
            else:
                data.humanoid_sensitive = self.data.humanoid_sensitive
        except OkamError:
            data.humanoid_sensitive = self.data.humanoid_sensitive
        try:
            clock_fmt = self._call(
                lambda client, s: client.clock_time_format_status(s)
            )
            mode_val = clock_fmt.get("osd_12h_mode")
            data.clock_12h_mode = (
                mode_val if mode_val in ("0", "1") else self.data.clock_12h_mode
            )
        except OkamError:
            data.clock_12h_mode = self.data.clock_12h_mode
        if status_guard is not None:
            data.guard_preset = status_guard
        elif data.status.get("haveMotor", "1") != "0":
            try:
                guard = self._call(lambda client, s: client.get_guard_preset(s))
                data.guard_preset = (
                    str(guard)
                    if guard is not None and 0 <= guard <= 16
                    else self.data.guard_preset
                )
            except OkamError:
                data.guard_preset = self.data.guard_preset
        else:
            data.guard_preset = self.data.guard_preset
        try:
            ir_raw = self._call(
                lambda client, s: client.ir_led_brightness_status(s)
            )
            if ir_raw is not None:
                try:
                    ir_val = int(ir_raw)
                except (TypeError, ValueError):
                    ir_val = -1
                data.ir_led_brightness = (
                    str(ir_val)
                    if 0 <= ir_val <= 100
                    else self.data.ir_led_brightness
                )
            else:
                data.ir_led_brightness = self.data.ir_led_brightness
        except OkamError:
            data.ir_led_brightness = self.data.ir_led_brightness
        try:
            armed, ssid = self._call(lambda client, s: client.motion_and_wifi_params(s))
            data.motion_armed = armed if armed is not None else self.data.motion_armed
            data.wifi_ssid = ssid if ssid is not None else self.data.wifi_ssid
        except OkamError:
            data.motion_armed = self.data.motion_armed
            data.wifi_ssid = self.data.wifi_ssid
        if data.status.get("haveWifi") != "0":
            try:
                def _read_wifi_rssi(client: OkamClient, s: OkamSession) -> int | None:
                    rssi = client.wifi_rssi(s)
                    if rssi is None:
                        client.wifi_scan(s)
                        rssi = client.wifi_rssi(s)
                    return rssi

                rssi = self._call(_read_wifi_rssi)
                data.wifi_rssi = rssi if rssi is not None else self.data.wifi_rssi
            except OkamError:
                data.wifi_rssi = self.data.wifi_rssi
        try:
            data.osd = OkamNvrClient(self.creds.host, timeout=2.0).get_osd()
        except NvrError:
            data.osd = self.data.osd

    def _poll(self) -> OkamData:
        _LOGGER.debug("polling %s", self.creds.host)
        self._poll_count += 1
        # Heavy poll on first cycle, every 4th cycle, when explicitly requested
        # (e.g. after Night Mode change), or while the siren is sounding so we
        # detect the camera's ~10s auto-stop promptly.
        self._heavy = (
            self._force_heavy
            or (self._poll_count % 4 == 1)
            or (self.data.siren_status == "1")
        )
        self._force_heavy = False
        data = OkamData()
        with self._lock:
            self._fill_poll(data)
        data.ircut = data.camera_params.get("ircut", "0")
        data.night_mode = data.camera_params.get("night_vision_mode", "0")
        # adaptive polling: while the siren is sounding, poll fast so the
        # switch flips promptly when the camera auto-stops it (~10s, vendor
        # firmware). Otherwise normal 30s cadence.
        fast = datetime.timedelta(seconds=3)
        self.update_interval = (
            fast if data.siren_status == "1" else self._base_update_interval
        )
        _LOGGER.debug(
            "poll result for %s: light=%s whiteled=%s ircut=%s night=%s "
            "tracking=%s motion=%s siren=%s cpu=%s",
            self.creds.host, data.light_on, data.whiteled, data.ircut,
            data.night_mode, data.tracking_enable, data.motion_armed,
            data.siren_status, data.status.get("sys_cpu"),
        )
        return data

    async def _async_update_data(self) -> OkamData:
        try:
            return await self.hass.async_add_executor_job(self._poll)
        except OkamError as err:
            raise UpdateFailed(f"O-KAM camera unreachable: {err}") from err

    # -- command helpers for entities (run in executor) -----------------------

    def run(self, fn) -> None:
        """Run a client command on the persistent session (executor context)."""
        with self._lock:
            self._call(fn)

    def run_returning(self, fn):
        """Run fn(client, session) under the session lock and return its result."""
        with self._lock:
            return self._call(fn)

    async def async_call(self, fn):
        """Run fn(client, session) under the session lock from async context."""
        return await self.hass.async_add_executor_job(self.run_returning, fn)

    def close(self) -> None:
        self.cancel_ptz_timer()
        proxy = self.liveview_proxy
        self.liveview_proxy = None
        if proxy is not None:
            proxy.teardown_now()
        cache = self.snapshot_cache
        self.snapshot_cache = None
        if cache is not None:
            cache.clear()
        with self._lock:
            self._drop_session()

    def cancel_ptz_timer(self) -> None:
        if self._ptz_stop_unsub is not None:
            self._ptz_stop_unsub()
            self._ptz_stop_unsub = None

    def schedule_ptz_stop(self, delay: float, callback) -> None:
        self.cancel_ptz_timer()

        async def _run(_now) -> None:
            self._ptz_stop_unsub = None
            await callback()

        self._ptz_stop_unsub = async_call_later(self.hass, delay, _run)

    async def async_request_heavy_refresh(self) -> None:
        """Force the next refresh to run a heavy poll (params + light/siren)."""
        self._force_heavy = True
        await self.async_request_refresh()

    async def async_command(self, fn) -> None:
        """Run a camera command from async context, with HA-friendly errors."""
        try:
            await self.hass.async_add_executor_job(self.run, fn)
        except OkamError as err:
            raise HomeAssistantError(f"O-KAM command failed: {err}") from err

    def _onvif_client(self) -> OnvifPtzClient:
        if self._onvif is None:
            entry = self.config_entry
            pwd = (
                (entry.options.get(CONF_RTSP_PASSWORD) if entry else None)
                or (entry.data.get(CONF_RTSP_PASSWORD) if entry else None)
                or self.creds.owner_password
                or DEFAULT_DEVICE_PASSWORD
            )
            self._onvif = OnvifPtzClient(self.creds.host, pwd)
        return self._onvif

    async def async_onvif_move(self, direction: str, speed: float = 0.5) -> None:
        """Run ONVIF ContinuousMove (used in Keep-App coexistence mode)."""
        try:
            ok = await self.hass.async_add_executor_job(
                self._onvif_client().move, direction, speed
            )
        except (OSError, RuntimeError) as err:
            raise HomeAssistantError(f"ONVIF PTZ move failed: {err}") from err
        if not ok:
            raise HomeAssistantError("ONVIF PTZ move rejected by camera")

    async def async_onvif_stop(self) -> None:
        """Run ONVIF Stop (used in Keep-App coexistence mode)."""
        try:
            ok = await self.hass.async_add_executor_job(self._onvif_client().stop)
        except (OSError, RuntimeError) as err:
            raise HomeAssistantError(f"ONVIF PTZ stop failed: {err}") from err
        if not ok:
            raise HomeAssistantError("ONVIF PTZ stop rejected by camera")

    async def async_set_osd(
        self,
        *,
        text: str | None = None,
        show_text: bool | None = None,
        show_date: bool | None = None,
        text_position: int | None = None,
        date_position: int | None = None,
    ) -> OsdConfig:
        """Update live H.264 OSD overlay via TCP 9001 without rebooting."""
        nvr = OkamNvrClient(self.creds.host)

        def _apply() -> OsdConfig:
            base = self.data.osd
            if base is None:
                base = nvr.get_osd()
            next_alias = base.alias if text is None else text
            if show_text is None:
                next_name_enable = (
                    bool(next_alias.strip()) if text is not None else base.name_enable
                )
            else:
                next_name_enable = bool(show_text)
            updated = OsdConfig(
                alias=next_alias,
                name_enable=next_name_enable,
                date_enable=base.date_enable if show_date is None else bool(show_date),
                name_pos=base.name_pos if text_position is None else int(text_position),
                date_pos=base.date_pos if date_position is None else int(date_position),
            )
            nvr.set_osd(updated)
            return updated

        try:
            updated = await self.hass.async_add_executor_job(_apply)
        except NvrError as err:
            raise HomeAssistantError(f"O-KAM OSD update failed: {err}") from err
        self.data.osd = updated
        self.async_set_updated_data(self.data)
        return updated
