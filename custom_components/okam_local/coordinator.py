"""Data update coordinator: polls status/params/light/siren/tracking each cycle.

Maintains a single persistent P2P session with a 20s idle TTL so we do not
exhaust the camera's 4-slot P2P table while still keeping polls fast. A
threading lock serializes session use per camera so entity commands never
race the poll.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import threading
import time
from contextlib import contextmanager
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
PTZ_STOP_TIMEOUT = 2.0
_SESSION_OPERATION_TIMEOUT = 25.0
_POLL_DEPHASE_MAX_SECONDS = min(60.0, POLL_INTERVAL_SECONDS / 4)


def _poll_offset_seconds(entry: ConfigEntry | None, creds: Credentials) -> float:
    """Return a stable, deterministic poll offset in [0.0, _POLL_DEPHASE_MAX_SECONDS).

    Derived from entry_id/vuid (falling back to transport_uid or host) so a fleet
    of cameras does not poll in lockstep while keeping intervals >= POLL_INTERVAL_SECONDS.
    """
    entry_id = getattr(entry, "entry_id", "") if entry is not None else ""
    identity = str(entry_id or creds.vuid or creds.transport_uid or creds.host)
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
class _SessionWatch:
    deadline: float
    abort_gen: int
    triggered: bool = False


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
            seconds=POLL_INTERVAL_SECONDS
        )
        # Offset only the first scheduled refresh after setup. Recurring polls
        # then keep their configured period without accumulating phase drift.
        self._initial_interval = self._base_update_interval + datetime.timedelta(
            seconds=self._poll_offset_seconds
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"okam-{creds.host}",
            update_interval=self._initial_interval,
        )
        self.creds = creds
        self.client = OkamClient(creds)
        self.data = OkamData()
        self._lock = threading.Lock()
        self._closed = False
        self._jobs: set[asyncio.Task] = set()
        self._osd_gate = asyncio.Lock()
        self._osd_version = 0
        self._async_gate: asyncio.Lock | None = None
        self._async_gate_loop: asyncio.AbstractEventLoop | None = None
        # Persistent P2P session: the camera keeps an internal session slot per
        # client (max 4, shared with the app) and slots leak for a while after
        # a socket closes. Reusing one session avoids exhausting the slots that
        # previously starved polls (28s latencies) and commands (no frames).
        self._session_lock = threading.Lock()
        self._session: OkamSession | None = None
        self._abort_gen = 0
        self._stuck_count = 0
        self._active_watch: _SessionWatch | None = None
        self._last_activity: float = 0.0
        self._poll_count = 0
        self._heavy = False
        self._force_heavy = False
        self._onvif: OnvifPtzClient | None = None
        self._ptz_stop_unsub = None
        self._emergency_gate = asyncio.Lock()
        self.ptz_busy = False
        self._timed_out_stops: set[asyncio.Task] = set()
        self._stop_generation = 0
        self.ptz_stops: set[asyncio.Task] = set()
        self._pending_stops: dict[tuple[str, str], asyncio.Task] = {}
        self.ptz_owner: object | None = None
        self.ptz_stop_needed = False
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

    @property
    def closed(self) -> bool:
        """True once close() has marked this coordinator closed."""
        return self._closed

    @property
    def session_stuck(self) -> bool:
        """True while at least one session watchdog has fired and awaits unwind."""
        with self._session_lock:
            return self._stuck_count > 0

    def _abort_active_session(self) -> None:
        with self._session_lock:
            self._abort_gen += 1
            session = self._session
        abort_fn = getattr(session, "abort", None)
        if callable(abort_fn):
            abort_fn()

    def _is_watch_aborted_locked(self, watch: _SessionWatch | None) -> bool:
        if watch is None:
            return False
        return (
            watch.triggered
            or self._abort_gen != watch.abort_gen
            or time.monotonic() >= watch.deadline
        )

    def _is_watch_aborted(self, watch: _SessionWatch | None) -> bool:
        if watch is None:
            return False
        with self._session_lock:
            return self._is_watch_aborted_locked(watch)

    def _get_async_gate(self) -> asyncio.Lock:
        """Return a per-entry asyncio.Lock bound to the active event loop."""
        loop = asyncio.get_running_loop()
        if self._async_gate is None or self._async_gate_loop is not loop:
            self._async_gate = asyncio.Lock()
            self._async_gate_loop = loop
        return self._async_gate

    def _ensure_session(self, watch: _SessionWatch | None = None) -> OkamSession:
        if self._closed:
            raise OkamError("O-KAM coordinator is closed")
        if self._is_watch_aborted(watch):
            raise OkamError("Camera session operation timed out")
        if self._session is not None and (
            time.monotonic() - self._last_activity > _SESSION_IDLE_TTL
        ):
            self._drop_session()
        if self._session is None:
            session = OkamSession(
                self.creds, SessionConfig(request_timeout=2.5, retries=2)
            )
            with self._session_lock:
                if self._closed or self._is_watch_aborted_locked(watch):
                    raise OkamError(
                        "O-KAM coordinator is closed"
                        if self._closed
                        else "Camera session operation timed out"
                    )
                self._session = session  # Publish before discovery so abort can wake it.
            try:
                session.__enter__()
            except BaseException:
                with self._session_lock:
                    if self._session is session:
                        self._session = None
                raise
            if self._closed or self._is_watch_aborted(watch):
                self._drop_session()
                raise OkamError(
                    "O-KAM coordinator is closed"
                    if self._closed
                    else "Camera session operation timed out"
                )
        return self._session

    def _drop_session(self) -> None:
        with self._session_lock:
            session = self._session
            self._session = None
        if session is not None:
            session.__exit__()

    @contextmanager
    def _watch_session(self, timeout: float):
        # Start the watchdog before acquiring _lock so an emergency stop or slow
        # poll cannot block indefinitely behind a stuck session holding _lock.
        guard = threading.Lock()
        finished = False
        with self._session_lock:
            watch = _SessionWatch(
                deadline=time.monotonic() + timeout,
                abort_gen=self._abort_gen,
            )

        def abort() -> None:
            with guard:
                if finished:
                    return
                watch.triggered = True
                with self._session_lock:
                    self._stuck_count += 1
                    self._abort_gen += 1
                    session = self._session
            _LOGGER.warning(
                "Persistent camera session stuck after %.2fs, aborting", timeout
            )
            abort_fn = getattr(session, "abort", None)
            if callable(abort_fn):
                abort_fn()

        timer = threading.Timer(timeout, abort)
        timer.daemon = True
        timer.start()
        try:
            yield watch
        finally:
            with guard:
                finished = True
                timer.cancel()
                triggered = watch.triggered
            if triggered:
                with self._session_lock:
                    self._stuck_count = max(0, self._stuck_count - 1)
                raise OkamError("Camera session operation timed out") from None

    def _call(self, fn, timeout=None):
        if self._active_watch is not None and timeout is None:
            return self._call_with_retry(fn, self._active_watch)
        with self._watch_session(
            timeout if timeout is not None else _SESSION_OPERATION_TIMEOUT
        ) as watch:
            try:
                return self._call_with_retry(fn, watch)
            finally:
                if self._is_watch_aborted(watch):
                    self._drop_session()

    def _call_with_retry(self, fn, watch: _SessionWatch | None = None):
        """Run fn(client, session) on the persistent session, reconnecting once."""
        for attempt in (1, 2):
            if self._closed:
                raise OkamError("O-KAM coordinator is closed")
            if self._is_watch_aborted(watch):
                raise OkamError("Camera session operation timed out")
            try:
                session = self._ensure_session(watch)
                if self._is_watch_aborted(watch):
                    raise OkamError("Session expired")
                res = fn(self.client, session)
                self._last_activity = time.monotonic()
                return res
            except OkamError:
                self._drop_session()
                if self._closed or self._is_watch_aborted(watch) or attempt == 2:
                    raise

    def _check_poll_not_aborted(self) -> None:
        if self._closed:
            raise OkamError("O-KAM coordinator is closed")
        if self._is_watch_aborted(self._active_watch):
            raise OkamError("Camera session operation timed out")

    def _poll_nvr_timeout(self) -> float:
        self._check_poll_not_aborted()
        if self._active_watch is None:
            return 2.0
        remaining = self._active_watch.deadline - time.monotonic()
        if remaining <= 0:
            raise OkamError("Camera session operation timed out")
        return min(2.0, remaining)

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
                    data.osd = OkamNvrClient(
                        self.creds.host, timeout=self._poll_nvr_timeout()
                    ).get_osd()
                except NvrError:
                    pass
            return
        try:
            data.camera_params = self._call(
                lambda client, s: client.get_camera_params(s))
        except OkamError:
            self._check_poll_not_aborted()
            data.camera_params = dict(self.data.camera_params)
        try:
            ls = self._call(lambda client, s: client.light_state(s))
            data.light_on = ls.on
            data.siren_status = ls.siren_status
        except OkamError:
            self._check_poll_not_aborted()
            data.light_on = data.status.get("manual_light_status") == "1"
        try:
            data.whiteled = int(self._call(lambda client, s: client.request(
                s, "get_whiteled_value.cgi", [], expect="whiteled")
            ).get("whiteled", "100"))
        except (OkamError, ValueError):
            self._check_poll_not_aborted()
            data.whiteled = 100
        try:
            data.tracking_enable = self._call(
                lambda client, s: client.tracking_status(s)).get("enable", "0")
        except OkamError:
            self._check_poll_not_aborted()
        try:
            data.hide_led_disable = self._call(
                lambda client, s: client.hide_led_status(s)).get("hide_led_disable", "0")
        except OkamError:
            self._check_poll_not_aborted()
        try:
            pd_cfg = self._call(lambda client, s: client.pd_config_status(s))
            data.humanoid_frame = pd_cfg.get("bHumanoidFrame", "0")
            if pd_cfg.get("sensitive"):
                data.humanoid_sensitive = pd_cfg["sensitive"]
            else:
                data.humanoid_sensitive = self.data.humanoid_sensitive
        except OkamError:
            self._check_poll_not_aborted()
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
            self._check_poll_not_aborted()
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
                self._check_poll_not_aborted()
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
            self._check_poll_not_aborted()
            data.ir_led_brightness = self.data.ir_led_brightness
        try:
            armed, ssid = self._call(lambda client, s: client.motion_and_wifi_params(s))
            data.motion_armed = armed if armed is not None else self.data.motion_armed
            data.wifi_ssid = ssid if ssid is not None else self.data.wifi_ssid
        except OkamError:
            self._check_poll_not_aborted()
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
                self._check_poll_not_aborted()
                data.wifi_rssi = self.data.wifi_rssi
        try:
            data.osd = OkamNvrClient(
                self.creds.host, timeout=self._poll_nvr_timeout()
            ).get_osd()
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
        with self._watch_session(_SESSION_OPERATION_TIMEOUT) as watch:
            with self._lock:
                if self._closed:
                    raise OkamError("O-KAM coordinator is closed")
                if self._is_watch_aborted(watch):
                    self._drop_session()
                    raise OkamError("Camera session operation timed out")
                self._active_watch = watch
                try:
                    self._fill_poll(data)
                finally:
                    self._active_watch = None
                    if self._is_watch_aborted(watch):
                        self._drop_session()
        data.ircut = data.camera_params.get("ircut", "0")
        data.night_mode = data.camera_params.get("night_vision_mode", "0")
        _LOGGER.debug(
            "poll result for %s: light=%s whiteled=%s ircut=%s night=%s "
            "tracking=%s motion=%s siren=%s cpu=%s",
            self.creds.host, data.light_on, data.whiteled, data.ircut,
            data.night_mode, data.tracking_enable, data.motion_armed,
            data.siren_status, data.status.get("sys_cpu"),
        )
        return data

    def _apply_update_interval(self, data: OkamData) -> None:
        # Adaptive polling: while the siren is sounding, poll fast so the
        # switch flips promptly when the camera auto-stops it (~10s, vendor
        # firmware). Otherwise normal 30s cadence after the first staggered run.
        fast = datetime.timedelta(seconds=3)
        if data.siren_status == "1":
            self.update_interval = fast
        elif self._poll_count == 1:
            self.update_interval = self._initial_interval
        else:
            self.update_interval = self._base_update_interval

    async def _admit(self, gate, operation):
        """Wait cancellably, then transfer the lock to the executor job owner."""
        if self._closed:
            raise OkamError("O-KAM coordinator is closed")
        await gate.acquire()

        async def run():
            try:
                if self._closed:
                    raise OkamError("O-KAM coordinator is closed")
                return await operation()
            finally:
                gate.release()

        def finished(task):
            self._jobs.discard(task)
            if not task.cancelled():
                task.exception()

        task = asyncio.create_task(run())
        self._jobs.add(task)
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _async_update_data(self) -> OkamData:
        try:
            version = self._osd_version
            data = await self._admit(
                self._get_async_gate(), lambda: self.hass.async_add_executor_job(self._poll)
            )
            self._apply_update_interval(data)
            # HA adopts the returned snapshot synchronously on this event loop.
            if version != self._osd_version:
                data.osd = self.data.osd
                if "OSDEnable" in self.data.camera_params:
                    data.camera_params["OSDEnable"] = self.data.camera_params["OSDEnable"]
            return data
        except OkamError as err:
            raise UpdateFailed(f"O-KAM camera unreachable: {err}") from err

    # -- command helpers for entities (run in executor) -----------------------

    def run(self, fn, timeout=None) -> None:
        """Run a client command on the persistent session (executor context)."""
        with self._watch_session(
            timeout if timeout is not None else _SESSION_OPERATION_TIMEOUT
        ) as watch:
            with self._lock:
                if self._is_watch_aborted(watch):
                    self._drop_session()
                    raise OkamError("Camera session operation timed out")
                try:
                    self._call_with_retry(fn, watch)
                finally:
                    if self._is_watch_aborted(watch):
                        self._drop_session()

    def run_returning(self, fn, timeout=None):
        """Run fn(client, session) under the session lock and return its result."""
        with self._watch_session(
            timeout if timeout is not None else _SESSION_OPERATION_TIMEOUT
        ) as watch:
            with self._lock:
                if self._is_watch_aborted(watch):
                    self._drop_session()
                    raise OkamError("Camera session operation timed out")
                try:
                    return self._call_with_retry(fn, watch)
                finally:
                    if self._is_watch_aborted(watch):
                        self._drop_session()

    async def async_call(self, fn):
        """Run fn(client, session) under the session lock from async context."""
        return await self._admit(
            self._get_async_gate(),
            lambda: self.hass.async_add_executor_job(self.run_returning, fn),
        )

    def close(self) -> None:
        self._closed = True
        self.cancel_ptz_timer()
        proxy = self.liveview_proxy
        self.liveview_proxy = None
        if proxy is not None:
            proxy.teardown_now()
        cache = self.snapshot_cache
        self.snapshot_cache = None
        if cache is not None:
            cache.clear()
        if self._lock.acquire(blocking=False):
            try:
                self._drop_session()
            finally:
                self._lock.release()
        else:
            self._abort_active_session()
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

    def check_motor_start(self, *, nudge=False, owned=False):
        if self.ptz_stuck:
            raise HomeAssistantError("PTZ stop still pending. Retry Stop and wait for completion.")
        if self.ptz_stops or (self.ptz_busy and not owned):
            if nudge:
                return False
            raise HomeAssistantError("PTZ busy. Wait for stop completion and retry.")
        return True

    async def async_command(self, fn, *, motor=False, owned=False) -> None:
        """Run a camera command from async context, with HA-friendly errors."""
        def dispatch():
            if motor:
                self.check_motor_start(owned=owned)
            return self.hass.async_add_executor_job(self.run, fn)

        if motor:
            self.check_motor_start(owned=owned)
        try:
            await self._admit(self._get_async_gate(), dispatch)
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
        if self._closed:
            raise HomeAssistantError("O-KAM coordinator is closed")
        self.check_motor_start(owned=True)
        try:
            ok = await self.hass.async_add_executor_job(
                self._onvif_client().move, direction, speed
            )
        except (OSError, RuntimeError) as err:
            raise HomeAssistantError(f"ONVIF PTZ move failed: {err}") from err
        if not ok:
            raise HomeAssistantError("ONVIF PTZ move rejected by camera")

    async def async_ptz_service_move(self, direction, speed, onestep):
        """Keep admission until the actual move and any racing stop settle."""
        self.check_motor_start()
        self.ptz_busy = True
        self.ptz_owner = object()
        generation = self._stop_generation

        async def move():
            try:
                if self.is_coexist:
                    await self.async_onvif_move(direction, speed=max(0.1, speed / 10.0))
                else:
                    await self.async_command(lambda client, session: client.ptz_move(
                        session, direction, speed, onestep=onestep), motor=True, owned=True)
            finally:
                try:
                    if self._stop_generation != generation or self.ptz_stop_needed:
                        self.ptz_stop_needed = False
                        await self.async_ptz_service_stop(direction)
                finally:
                    self.ptz_busy = False

        task = asyncio.create_task(move())
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        await asyncio.shield(task)

    async def async_ptz_service_stop(self, direction):
        if self.is_coexist:
            await self.async_onvif_stop()
        else:
            await self.async_p2p_stop(
                lambda client, session: client.ptz_stop(session, direction), direction
            )

    @property
    def ptz_stuck(self) -> bool:
        return bool(self._timed_out_stops)

    async def _owned_stop(self, transport, operation, direction="all"):
        """A timed-out waiter never releases a dispatched stop's ownership."""
        self._stop_generation += 1
        # Python cannot kill a hung executor thread. Keep ownership until actual
        # completion. Emergency Stop remains available on its own P2P key.
        key = (transport, direction)
        task = self._pending_stops.get(key)
        if task is not None and not task.done():
            return await self._wait_for_stop(task)
        marked_stuck = False
        timer = None

        async def _run_stop():
            nonlocal marked_stuck
            try:
                return await operation()
            finally:
                if timer is not None:
                    timer.cancel()
                current = asyncio.current_task()
                if self._pending_stops.get(key) is current:
                    del self._pending_stops[key]
                self.ptz_stops.discard(current)
                self._timed_out_stops.discard(current)
                if marked_stuck:
                    marked_stuck = False
                    with self._session_lock:
                        self._stuck_count = max(0, self._stuck_count - 1)

        task = asyncio.create_task(_run_stop())
        self._pending_stops[key] = task
        self.ptz_stops.add(task)

        def warn_if_pending():
            nonlocal marked_stuck
            if not task.done():
                self._timed_out_stops.add(task)
                _LOGGER.warning(
                    "PTZ stop timed out over %s. Movement blocked until completion.", transport
                )
                if transport == "P2P":
                    if not marked_stuck:
                        marked_stuck = True
                        with self._session_lock:
                            self._stuck_count += 1
                    self._abort_active_session()

        timer = asyncio.get_running_loop().call_later(PTZ_STOP_TIMEOUT, warn_if_pending)
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await self._wait_for_stop(task)

    async def _wait_for_stop(self, task):
        done, _ = await asyncio.wait([task], timeout=PTZ_STOP_TIMEOUT)
        if not done:
            raise HomeAssistantError("PTZ stop pending. Retry Stop and wait for completion.")
        return task.result()

    async def async_p2p_stop(self, fn, direction="all"):
        async def emergency():
            try:
                await self._admit(
                    self._emergency_gate, lambda: self.hass.async_add_executor_job(
                        self.run, fn, PTZ_STOP_TIMEOUT
                    )
                )
            except OkamError as err:
                raise HomeAssistantError("P2P stop failed") from err

        await self._owned_stop("P2P", emergency, direction)

    async def async_onvif_stop(self) -> None:
        await self._owned_stop("ONVIF", self._send_onvif_stop)

    async def _send_onvif_stop(self) -> None:
        """Run ONVIF Stop (used in Keep-App coexistence mode)."""
        try:
            ok = await self.hass.async_add_executor_job(
                self._onvif_client().stop, PTZ_STOP_TIMEOUT
            )
        except (OSError, RuntimeError) as err:
            raise HomeAssistantError(f"ONVIF PTZ stop failed: {err}") from err
        if not ok:
            raise HomeAssistantError("ONVIF PTZ stop rejected by camera")

    async def async_set_timestamp(self, enabled: bool) -> None:
        async def publish():
            await self.hass.async_add_executor_job(
                self.run, lambda client, session: client.osd(session, enabled)
            )
            self._osd_version += 1
            self.data.camera_params["OSDEnable"] = "1" if enabled else "0"
            self.async_set_updated_data(self.data)

        try:
            await self._admit(self._get_async_gate(), publish)
        except OkamError as err:
            raise HomeAssistantError("Timestamp update failed") from err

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

        async def apply_and_publish():
            updated = await self.hass.async_add_executor_job(_apply)
            self._osd_version += 1
            self.data.osd = updated
            self.async_set_updated_data(self.data)
            return updated

        try:
            return await self._admit(self._osd_gate, apply_and_publish)
        except (NvrError, OkamError) as err:
            raise HomeAssistantError(f"O-KAM OSD update failed: {err}") from err
