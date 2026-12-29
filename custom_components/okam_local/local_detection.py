"""Experimental local camera motion detection manager (Owner mode only).

Coordinates:
  - Per-camera secret URL token generation/persistence (never logged).
  - HTTP endpoint registration (`HomeAssistantView` on plain HTTP HA, or
    plain-HTTP sidecar listener on HTTPS HA).
  - Baseline capture before changes (`motion_push_plan_enable`, `motion_push_plan1`,
    and `motion_armed`), auto-arming `motion_armed=1` (with `alarm_audio=0`) on
    setup when needed, and restoring `motion_armed=0` on disable if that was
    the saved baseline.
  - Guarded `/tmp/push.ini` install/remove via `coordinator._lock` / `_session`.
  - Hold timer (`hold_seconds`, default 60 s, retrigger extends, resets OFF on
    HA restart) with `< 1 s` burst deduplication for event counters/logs.
  - Dual-axis health-repair background task:
      Axis A (latch stomp): every 12 min + startup + reconnect, reads
        `cmd=2017&command=11&mark=212&type=2&`; re-asserts `enable=5` only when
        readback parses confidently and `!= 5`. Logs once at debug and skips
        if readback format is unparseable.
      Axis B (`/tmp/push.ini` loss / HA-IP change): every 7 min (staggered) +
        startup + reconnect, sends 1x `camera_control.cgi?param=102&type=10`.
        Requires 2 consecutive misses before guarded telnet reinstall (recomputing
        HA source IP toward `creds.host`). Exponential backoff 60s -> 5m -> 15m -> 1h
        on failed setup/repairs; raises a repair issue after 3 failures.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_DETECTION_BASELINE,
    CONF_DETECTION_HOLD_SECONDS,
    CONF_EVENT_PORT,
    CONF_EVENT_STRICT_PEER,
    CONF_EVENT_TOKEN,
    CONF_RESTORE_PENDING,
    DEFAULT_DETECTION_HOLD_SECONDS,
    DEFAULT_EVENT_PORT,
    DEFAULT_EVENT_STRICT_PEER,
    DETECTION_AXIS_A_INTERVAL_SECONDS,
    DETECTION_AXIS_B_INTERVAL_SECONDS,
    DETECTION_AXIS_B_MISS_THRESHOLD,
    DETECTION_REPAIR_BACKOFF_SECONDS,
    DETECTION_REPAIR_ISSUE_THRESHOLD,
    DOMAIN,
    EVENT_DEDUPE_WINDOW_SECONDS,
    EVENT_PROBE_TIMEOUT_SECONDS,
)
from .event_receiver import EndpointHandle, async_register_event_endpoint, resolve_source_ip
from .okam.event_parser import ParsedEvent
from .okam.push_ini import (
    PUSH_PLAN1_ALL_DAY,
    PUSH_PLAN_ENABLE_HUMANOID,
    TelnetClosureError,
    TelnetTransport,
    build_push_url,
    check_push_server_configured_telnet,
    install_push_ini,
    parse_push_plan_vars,
    read_timing_plan_baseline_telnet,
    remove_push_ini,
)
from .okam.session import OkamError

_LOGGER = logging.getLogger(__name__)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def repair_issue_id(entry_id: str) -> str:
    return f"local_detection_repair_{entry_id}"


def backoff_delay_for_failures(failures: int) -> float:
    """Return exponential backoff delay (60s -> 5m -> 15m -> 1h) for failure count >= 1."""
    if failures <= 0:
        return 0.0
    idx = min(failures - 1, len(DETECTION_REPAIR_BACKOFF_SECONDS) - 1)
    return DETECTION_REPAIR_BACKOFF_SECONDS[idx]


def initial_jitter_seconds(entry_id: str, max_jitter: float = 90.0) -> float:
    """Deterministic per-entry stagger so multi-camera probes do not burst together."""
    digest = hashlib.sha256(entry_id.encode("utf-8")).digest()
    frac = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
    return frac * max_jitter


@dataclass
class DetectionState:
    """Observable runtime state exposed via binary sensor attributes."""

    is_detected: bool = False
    last_detected: datetime.datetime | None = None
    last_probe_ok: datetime.datetime | None = None
    last_repair_at: datetime.datetime | None = None
    repair_failures: int = 0
    arm_mode_seen: str | None = None
    status: str = "disabled"
    consecutive_misses: int = 0
    event_count: int = 0


class LocalDetectionManager:
    """Owns event receiver, hold timer, setup, health-repair, and uninstall."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator: Any,
        *,
        telnet_factory: Callable[[str], TelnetTransport] | None = None,
        port_check: Callable[[str, int], bool] | None = None,
        source_ip_fn: Callable[[str], str] = resolve_source_ip,
        monotonic_fn: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime.datetime] = _utcnow,
        probe_timeout: float = EVENT_PROBE_TIMEOUT_SECONDS,
        axis_a_interval: float = DETECTION_AXIS_A_INTERVAL_SECONDS,
        axis_b_interval: float = DETECTION_AXIS_B_INTERVAL_SECONDS,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._telnet_factory = telnet_factory
        self._port_check = port_check
        self._source_ip_fn = source_ip_fn
        self._monotonic = monotonic_fn
        self._now = now_fn
        self._probe_timeout = probe_timeout
        self._axis_a_interval = axis_a_interval
        self._axis_b_interval = axis_b_interval

        self.state = DetectionState()
        self._last_image_bytes: bytes | None = None
        self._last_image_updated: datetime.datetime | None = None
        self._listeners: list[Callable[[], None]] = []
        self._endpoint: EndpointHandle | None = None
        self._hold_handle: asyncio.TimerHandle | None = None
        self._health_task: asyncio.Task[None] | None = None
        self._probe_event = asyncio.Event()
        self._last_event_mono: float = -1e9
        self._next_repair_allowed_mono: float = 0.0
        self._needs_install_repair = False
        self._axis_a_unparseable_logged = False
        self._prev_available: bool | None = None
        self._reconnect_task: asyncio.Task[None] | None = None
        self._stop_unsub: Callable[[], None] | None = None
        self._stopped = False
        self._lifecycle_lock = asyncio.Lock()

    # -- options helpers -----------------------------------------------------

    @property
    def hold_seconds(self) -> int:
        raw = self.entry.options.get(
            CONF_DETECTION_HOLD_SECONDS, DEFAULT_DETECTION_HOLD_SECONDS
        )
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = DEFAULT_DETECTION_HOLD_SECONDS
        return max(10, min(600, val))

    @property
    def event_port(self) -> int:
        raw = self.entry.options.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT)
        try:
            val = int(raw)
        except (TypeError, ValueError):
            val = DEFAULT_EVENT_PORT
        return max(1024, min(65535, val))

    @property
    def strict_peer(self) -> bool:
        return bool(
            self.entry.options.get(CONF_EVENT_STRICT_PEER, DEFAULT_EVENT_STRICT_PEER)
        )

    @property
    def is_detected(self) -> bool:
        return self.state.is_detected

    @property
    def is_stopped(self) -> bool:
        return self._stopped

    def mark_starting(self) -> None:
        """Mark detection status as starting while a background boot start is pending."""
        if not self._stopped and self.state.status == "disabled":
            self.state.status = "starting"
            self._notify()

    @property
    def last_image_bytes(self) -> bytes | None:
        return self._last_image_bytes

    @property
    def last_image_updated(self) -> datetime.datetime | None:
        return self._last_image_updated

    # -- entity listener registration ----------------------------------------

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def _unsub() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)

        return _unsub

    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # -- token & baseline persistence (entry.data; never logged) -------------

    def _update_entry_data(self, new_data: dict[str, Any]) -> None:
        if hasattr(self.coordinator, "update_entry_without_reload"):
            self.coordinator.update_entry_without_reload(data=new_data)
        else:
            self.hass.config_entries.async_update_entry(self.entry, data=new_data)

    def _get_or_create_token(self) -> str:
        existing = self.entry.data.get(CONF_EVENT_TOKEN)
        if isinstance(existing, str) and len(existing) == 32:
            return existing
        token = secrets.token_hex(16)  # 128-bit random hex
        new_data = dict(self.entry.data)
        new_data[CONF_EVENT_TOKEN] = token
        self._update_entry_data(new_data)
        return token

    def _save_baseline(self, baseline: dict[str, int]) -> None:
        new_data = dict(self.entry.data)
        new_data[CONF_DETECTION_BASELINE] = dict(baseline)
        self._update_entry_data(new_data)

    def _clear_persisted_state(self) -> None:
        if (
            CONF_EVENT_TOKEN not in self.entry.data
            and CONF_DETECTION_BASELINE not in self.entry.data
            and CONF_RESTORE_PENDING not in self.entry.data
        ):
            return
        new_data = dict(self.entry.data)
        new_data.pop(CONF_EVENT_TOKEN, None)
        new_data.pop(CONF_RESTORE_PENDING, None)
        new_data.pop(CONF_DETECTION_BASELINE, None)
        self._update_entry_data(new_data)

    def _build_current_url(self, token: str, listen_port: int) -> str:
        source_ip = self._source_ip_fn(self.coordinator.creds.host)
        return build_push_url(source_ip, listen_port, token)

    # -- inbound event handling & hold timer ---------------------------------

    def handle_event(self, event: ParsedEvent) -> None:
        """Process a sanitized ParsedEvent from the HTTP receiver."""
        if event.arm_mode in ("cloud", "nvr"):
            self.state.arm_mode_seen = event.arm_mode

        now_dt = self._now()
        if event.is_probe:
            # action=="40" is a synthetic probe: NEVER trip the motion sensor.
            self.state.last_probe_ok = now_dt
            self._probe_event.set()
            self._notify()
            return

        now_mono = self._monotonic()
        is_burst_dup = (now_mono - self._last_event_mono) < EVENT_DEDUPE_WINDOW_SECONDS
        self._last_event_mono = now_mono
        if not is_burst_dup:
            self.state.event_count += 1
            _LOGGER.debug(
                "Local motion event (arm=%s type=%s action=%s jpeg=%s bytes=%d)",
                event.arm_mode,
                event.event_type,
                event.action,
                event.has_jpeg,
                event.file_size,
            )
        if event.jpeg_bytes:
            self._last_image_bytes = event.jpeg_bytes
            self._last_image_updated = now_dt
        self.state.last_detected = now_dt
        self.state.is_detected = True
        self._schedule_hold_clear()
        self._notify()

    def _schedule_hold_clear(self) -> None:
        self._cancel_hold_timer()
        loop = asyncio.get_running_loop()
        self._hold_handle = loop.call_later(self.hold_seconds, self._on_hold_expired)

    def _cancel_hold_timer(self) -> None:
        if self._hold_handle is not None:
            self._hold_handle.cancel()
            self._hold_handle = None

    def _on_hold_expired(self) -> None:
        self._hold_handle = None
        if self.state.is_detected:
            self.state.is_detected = False
            self._notify()

    # -- lifecycle -----------------------------------------------------------

    async def async_start(self) -> None:
        """Register HTTP endpoint, install `/tmp/push.ini`, and start health loop."""
        async with self._lifecycle_lock:
            if self._endpoint is not None or self._health_task is not None:
                return
            if self.entry.data.get(CONF_RESTORE_PENDING):
                return
            self._stopped = False
            self._needs_install_repair = False
            self._next_repair_allowed_mono = 0.0
            self.state.repair_failures = 0
            self.state.consecutive_misses = 0
            # Always reset OFF on HA startup/restart.
            self.state.is_detected = False
            self._cancel_hold_timer()

            if self.coordinator.is_coexist:
                self.state.status = "error_coexist"
                _LOGGER.warning(
                    "Local motion detection requires Owner mode (disabled in Keep-App mode)"
                )
                self._notify()
                return

            self.state.status = "starting"
            self._notify()
            token = self._get_or_create_token()
            try:
                try:
                    endpoint = await async_register_event_endpoint(
                        self.hass,
                        entry_id=self.entry.entry_id,
                        token=token,
                        sidecar_port=self.event_port,
                        expected_host=self.coordinator.creds.host,
                        strict_peer=self.strict_peer,
                        on_event=self.handle_event,
                    )
                except OSError as err:
                    self.state.status = "error_sidecar_bind"
                    _LOGGER.error(
                        "Failed to bind plain-HTTP event sidecar on port %d: %s",
                        self.event_port,
                        err,
                    )
                    self._notify()
                    return

                self._endpoint = endpoint
                try:
                    push_url = self._build_current_url(token, endpoint.port)
                except (OSError, ValueError) as err:
                    self.state.status = "error_url_too_long"
                    _LOGGER.error("Local motion detection disabled: %s", err)
                    await self._unregister_endpoint()
                    self._notify()
                    return

                bus = getattr(self.hass, "bus", None)
                if bus is not None and self._stop_unsub is None:
                    async def _async_on_ha_stop(_event: Any) -> None:
                        self._stop_unsub = None
                        await self.async_stop()

                    self._stop_unsub = bus.async_listen_once(
                        EVENT_HOMEASSISTANT_STOP, _async_on_ha_stop
                    )

                await self._async_initial_setup(push_url)

                if self._stopped or self.state.status in (
                    "error_empty_push_server",
                    "error_url_too_long",
                ):
                    return

                self._prev_available = bool(self.coordinator.last_update_success)
                self._health_task = self.hass.async_create_background_task(
                    self._async_health_loop(),
                    name=f"okam_local_detection_{self.entry.entry_id}",
                )
            except asyncio.CancelledError:
                await self._async_stop_locked()
                raise

    async def _unregister_endpoint(self) -> None:
        if self._endpoint is not None:
            ep = self._endpoint
            self._endpoint = None
            await ep.async_unregister()

    async def _async_stop_locked(self) -> None:
        """Stop timers, health task, and endpoint. Caller must hold _lifecycle_lock."""
        self._stopped = True
        unsub = self._stop_unsub
        self._stop_unsub = None
        if unsub is not None:
            unsub()
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass
            self._reconnect_task = None
        if self._health_task is not None:
            self._health_task.cancel()
            try:
                await self._health_task
            except asyncio.CancelledError:
                pass
            self._health_task = None
        self._cancel_hold_timer()
        self.state.is_detected = False
        self._last_image_bytes = None
        self._last_image_updated = None
        await self._unregister_endpoint()
        self._notify()

    async def async_stop(self) -> None:
        """Stop timers, health task, and endpoint (normal unload/HA shutdown)."""
        async with self._lifecycle_lock:
            await self._async_stop_locked()

    def _warn(self, key: str) -> None:
        ir.async_create_issue(
            self.hass, DOMAIN, f"{key}_{self.entry.entry_id}",
            is_fixable=False, is_persistent=True, severity=ir.IssueSeverity.WARNING,
            translation_key=key,
            translation_placeholders={"camera": getattr(self.entry, "title", self.entry.entry_id)},
        )

    async def _camera_call(self, fn):
        # Report closure failures even if the requesting task was cancelled
        # while the executor was finishing the disable cycle.
        loop = asyncio.get_running_loop()

        def guarded(client, session):
            try:
                return fn(client, session)
            except TelnetClosureError:
                loop.call_soon_threadsafe(self._warn, "telnet_closure")
                raise

        try:
            return await self.coordinator.async_call(guarded)
        except TelnetClosureError as err:
            raise OkamError("Telnet closure unconfirmed") from err

    async def async_uninstall(self) -> bool:
        """Keep recovery data and a visible pending state until verified."""
        async with self._lifecycle_lock:
            baseline = self.entry.data.get(CONF_DETECTION_BASELINE)
            restore = baseline is not None or bool(self.entry.data.get(CONF_EVENT_TOKEN))
            if restore:
                self._update_entry_data({**self.entry.data, CONF_RESTORE_PENDING: True})
            await self._async_stop_locked()
            if restore:
                try:
                    if self.coordinator.is_coexist:
                        raise OkamError("Owner controls required to restore phone alerts")
                    await self._camera_call(
                        lambda client, session: self._uninstall_sync(client, session, baseline)
                    )
                except (OkamError, OSError, TypeError, ValueError):
                    self.state.status = "restore_pending"
                    self._warn("restore_pending")
                    self._notify()
                    return False
            self._clear_persisted_state()
            ir.async_delete_issue(self.hass, DOMAIN, f"restore_pending_{self.entry.entry_id}")
            self._delete_repair_issue()
            self.state.status = "disabled"
            self._notify()
            return True

    def _uninstall_sync(
        self, client, session, baseline: dict[str, Any] | None
    ) -> None:
        res = remove_push_ini(
            client,
            session,
            telnet_factory=self._telnet_factory,
            port_check=self._port_check,
        )
        if not res.ok or not res.port23_closed:
            raise OkamError("Could not confirm alert redirect removal")
        if baseline is None:
            # Endpoint registration may have failed before any camera writes.
            return
        if not self._valid_baseline(baseline):
            raise OkamError("Incomplete alert settings")
        enable = baseline["motion_push_plan_enable"]
        plan = baseline["motion_push_plan1"]
        armed = str(baseline["motion_armed"])
        client.set_push_plan(session, enable, plan)
        if client.motion_armed_status(session) != armed:
            client.motion_arming(session, armed == "1")
        if (parse_push_plan_vars(client.get_push_plan(session)) != (enable, plan)
                or client.motion_armed_status(session) != armed):
            raise OkamError("Camera did not confirm restored alert settings")
        if hasattr(self.coordinator.data, "motion_armed"):
            self.coordinator.data.motion_armed = armed

    @staticmethod
    def _valid_baseline(value):
        return (
            isinstance(value, dict)
            and value.get("motion_armed") in (0, 1)
            and isinstance(value.get("motion_push_plan_enable"), int)
            and isinstance(value.get("motion_push_plan1"), int)
        )

    async def _ensure_baseline(self):
        if CONF_DETECTION_BASELINE not in self.entry.data:
            baseline = await self._async_capture_baseline()
            if self._valid_baseline(baseline):
                self._save_baseline(baseline)
        return self._valid_baseline(self.entry.data.get(CONF_DETECTION_BASELINE))

    # -- setup & baseline capture --------------------------------------------

    async def _async_initial_setup(self, push_url: str) -> None:
        # 1. Capture baseline BEFORE any camera write (if not already stored).
        if not await self._ensure_baseline():
            delay = self._record_repair_failure("degraded")
            _LOGGER.warning("Original alert settings unavailable. Retrying in %.0fs", delay)
            return

        # 2. Install `/tmp/push.ini` + assert push plan `enable=5`.
        try:
            install_res = await self._camera_call(
                lambda client, session: self._install_and_assert_sync(
                    client, session, push_url
                )
            )
        except (OkamError, OSError) as err:
            delay = self._record_repair_failure("degraded")
            _LOGGER.warning(
                "Local detection setup failed: %s (next retry in %.0fs)", err, delay
            )
            return

        if not install_res.ok or not install_res.port23_closed:
            delay = self._record_repair_failure("error_telnet")
            _LOGGER.error(
                "Failed to install /tmp/push.ini: %s (next retry in %.0fs)",
                install_res.error,
                delay,
            )
            return

        self.state.last_repair_at = self._now()

        # 3. Single synthetic self-test expecting action=40 within ~12 s.
        arrived = await self._async_send_and_wait_probe()
        if arrived:
            self._reset_repair_state()
            self._notify()
            return

        # 4. Silent self-test -> check H4 pre-check (empty pushServer.ini / guard_report).
        try:
            configured = await self._camera_call(
                lambda client, session: check_push_server_configured_telnet(
                    client,
                    session,
                    telnet_factory=self._telnet_factory,
                    port_check=self._port_check,
                )
            )
        except (OkamError, OSError):
            configured = None

        if configured is False:
            self.state.status = "error_empty_push_server"
            self._needs_install_repair = False
            self._next_repair_allowed_mono = 0.0
            _LOGGER.error(
                "Camera pushServer.ini and guard_report_h001.ini appear empty; "
                "firmware skips /tmp/push.ini on factory-reset cloud-free units. "
                "Stopping auto-repair retries."
            )
            self._notify()
        else:
            delay = self._record_repair_failure("degraded")
            _LOGGER.warning(
                "Local detection self-test probe (action=40) did not arrive within %.0fs "
                "(next retry in %.0fs)",
                self._probe_timeout,
                delay,
            )

    async def _async_capture_baseline(self) -> dict[str, int] | None:
        def _read_baseline(client, session) -> dict[str, int] | None:
            # The poll cache can contain a default or an older value.
            raw_armed = client.motion_armed_status(session)
            if raw_armed not in ("0", "1"):
                return None
            motion_armed = int(raw_armed)
            # Prefer cmd=2017&command=11 readback if parseable.
            try:
                vars_ = client.get_push_plan(session)
                parsed = parse_push_plan_vars(vars_)
            except OkamError:
                parsed = None
            if parsed is not None and parsed[1] is not None:
                enable, plan1 = parsed
                return {
                    "motion_push_plan_enable": enable,
                    "motion_push_plan1": plan1,
                    "motion_armed": motion_armed,
                }
            # Fallback: guarded telnet read of timingPlanInfo.ini (ints only).
            t_base = read_timing_plan_baseline_telnet(
                client,
                session,
                telnet_factory=self._telnet_factory,
                port_check=self._port_check,
            )
            if t_base is None:
                return None
            t_base["motion_armed"] = motion_armed
            return t_base

        try:
            return await self._camera_call(_read_baseline)
        except (OkamError, OSError) as err:
            _LOGGER.warning("Could not capture push-plan baseline: %s", err)
            return None

    def _install_and_assert_sync(self, client, session, push_url: str):
        res = install_push_ini(
            client,
            session,
            push_url,
            telnet_factory=self._telnet_factory,
            port_check=self._port_check,
        )
        if res.ok and res.port23_closed:
            client.set_push_plan(
                session, PUSH_PLAN_ENABLE_HUMANOID, PUSH_PLAN1_ALL_DAY
            )
            if getattr(self.coordinator.data, "motion_armed", None) != "1":
                client.motion_arming(session, True)
                if hasattr(self.coordinator.data, "motion_armed"):
                    self.coordinator.data.motion_armed = "1"
        return res

    # -- coordinator reconnect hook ------------------------------------------

    def on_coordinator_update(self) -> None:
        """Trigger immediate Axis A + Axis B checks on unavailable -> available."""
        curr = bool(self.coordinator.last_update_success)
        prev = self._prev_available
        self._prev_available = curr
        if (
            not self._stopped
            and prev is False
            and curr is True
            and self._endpoint is not None
            and self.state.status != "error_empty_push_server"
            and (self._reconnect_task is None or self._reconnect_task.done())
        ):
            self._reconnect_task = self.hass.async_create_task(
                self._async_reconnect_check(),
                name=f"okam_local_reconnect_{self.entry.entry_id}",
            )

    async def _async_reconnect_check(self) -> None:
        await self.async_run_axis_a_check()
        await self.async_run_axis_b_check()

    # -- dual-axis health-repair ---------------------------------------------

    def _is_repair_retry_pending(self) -> bool:
        return (
            self._needs_install_repair
            and self._next_repair_allowed_mono > 0.0
            and self.state.status
            not in ("error_empty_push_server", "error_url_too_long")
        )

    async def _async_health_loop(self) -> None:
        jitter = initial_jitter_seconds(self.entry.entry_id)
        next_a = self._monotonic() + self._axis_a_interval
        next_b = self._monotonic() + self._axis_b_interval + jitter
        while not self._stopped:
            now = self._monotonic()
            candidates = [next_a - now, next_b - now]
            if self._is_repair_retry_pending():
                candidates.append(self._next_repair_allowed_mono - now)
            sleep_for = max(1.0, min(candidates))
            try:
                await asyncio.sleep(sleep_for)
            except asyncio.CancelledError:
                raise
            if self._stopped:
                break
            now = self._monotonic()
            if now >= next_a:
                await self.async_run_axis_a_check()
                next_a = self._monotonic() + self._axis_a_interval
            retry_due = (
                self._is_repair_retry_pending()
                and now >= self._next_repair_allowed_mono
            )
            if now >= next_b or retry_due:
                await self.async_run_axis_b_check()
                next_b = self._monotonic() + self._axis_b_interval

    async def async_run_axis_a_check(self) -> bool:
        """Axis A: detect & repair `motion_push_plan_enable != 5` stomp cheaply.

        Returns True if a re-assert write was issued, False otherwise.
        """
        if self._stopped or self.coordinator.is_coexist or not await self._ensure_baseline():
            return False

        def _check_and_repair(client, session) -> bool:
            vars_ = client.get_push_plan(session)
            parsed = parse_push_plan_vars(vars_)
            if parsed is None:
                if not self._axis_a_unparseable_logged:
                    self._axis_a_unparseable_logged = True
                    _LOGGER.debug(
                        "cmd=2017&command=11 readback format unparseable; "
                        "skipping Axis A auto-assert"
                    )
                return False
            enable, _plan1 = parsed
            if enable != PUSH_PLAN_ENABLE_HUMANOID:
                _LOGGER.info(
                    "Motion push plan enable was %d (expected %d); re-asserting",
                    enable,
                    PUSH_PLAN_ENABLE_HUMANOID,
                )
                client.set_push_plan(
                    session, PUSH_PLAN_ENABLE_HUMANOID, PUSH_PLAN1_ALL_DAY
                )
                return True
            return False

        try:
            return bool(await self._camera_call(_check_and_repair))
        except (OkamError, OSError) as err:
            _LOGGER.debug("Axis A push-plan check failed: %s", err)
            return False

    async def _async_send_and_wait_probe(self) -> bool:
        self._probe_event.clear()
        try:
            await self._camera_call(
                lambda client, session: client.trigger_alarm_probe(session, 10)
            )
        except (OkamError, OSError) as err:
            _LOGGER.debug("Axis B probe send failed: %s", err)
            return False
        try:
            await asyncio.wait_for(
                self._probe_event.wait(), timeout=self._probe_timeout
            )
            return True
        except TimeoutError:
            return False

    async def async_run_axis_b_check(self) -> str:
        """Axis B: probe `/tmp/push.ini` delivery; reinstall after 2 consecutive misses.

        When a prior setup/repair failure set `_needs_install_repair` and backoff
        has elapsed, skips probing and attempts reinstall immediately.

        Returns one of: `"ok"`, `"skipped_backoff"`, `"miss"`, `"repaired"`,
        `"repair_failed"`, `"error_url_too_long"`, `"disabled"`.
        """
        if (
            self._stopped
            or self.coordinator.is_coexist
            or self._endpoint is None
            or self.state.status == "error_empty_push_server"
        ):
            return "disabled"

        now_mono = self._monotonic()
        if now_mono < self._next_repair_allowed_mono:
            return "skipped_backoff"

        if not await self._ensure_baseline():
            self._record_repair_failure("degraded")
            return "repair_failed"

        if not self._needs_install_repair:
            arrived = await self._async_send_and_wait_probe()
            if arrived:
                self._reset_repair_state()
                self._notify()
                return "ok"

            self.state.consecutive_misses += 1
            if self.state.consecutive_misses < DETECTION_AXIS_B_MISS_THRESHOLD:
                self._notify()
                return "miss"

        # Needs-install-repair (backoff elapsed) or 2 consecutive misses ->
        # recompute HA source IP and reinstall `/tmp/push.ini`.
        token = self.entry.data.get(CONF_EVENT_TOKEN, "")
        try:
            push_url = self._build_current_url(token, self._endpoint.port)
        except (OSError, ValueError) as err:
            self.state.status = "error_url_too_long"
            _LOGGER.error("Cannot repair /tmp/push.ini: %s", err)
            self._notify()
            return "error_url_too_long"

        try:
            res = await self._camera_call(
                lambda client, session: install_push_ini(
                    client,
                    session,
                    push_url,
                    telnet_factory=self._telnet_factory,
                    port_check=self._port_check,
                )
            )
        except (OkamError, OSError) as err:
            res_ok = False
            res_err = str(err)
        else:
            res_ok = res.ok and res.port23_closed
            res_err = res.error or "unknown error"

        if res_ok:
            self.state.last_repair_at = self._now()
            self._reset_repair_state()
            self._notify()
            return "repaired"

        delay = self._record_repair_failure("degraded")
        _LOGGER.warning(
            "Local detection /tmp/push.ini repair failed (%d/%d): %s (next retry in %.0fs)",
            self.state.repair_failures,
            DETECTION_REPAIR_ISSUE_THRESHOLD,
            res_err,
            delay,
        )
        return "repair_failed"

    def _record_repair_failure(self, status: str) -> float:
        self.state.repair_failures += 1
        self.state.status = status
        self._needs_install_repair = True
        delay = backoff_delay_for_failures(self.state.repair_failures)
        self._next_repair_allowed_mono = self._monotonic() + delay
        if self.state.repair_failures >= DETECTION_REPAIR_ISSUE_THRESHOLD:
            self._create_repair_issue()
        self._notify()
        return delay

    def _reset_repair_state(self) -> None:
        self.state.consecutive_misses = 0
        self.state.repair_failures = 0
        self._next_repair_allowed_mono = 0.0
        self._needs_install_repair = False
        self.state.status = "active"
        self._delete_repair_issue()

    def _create_repair_issue(self) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            repair_issue_id(self.entry.entry_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="local_detection_repair_failed",
        )

    def _delete_repair_issue(self) -> None:
        ir.async_delete_issue(self.hass, DOMAIN, repair_issue_id(self.entry.entry_id))
