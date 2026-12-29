"""Time-boxed QR assembly-line pairing session engine.

Keeps session state and the background LAN watcher loop separate from HTTP views
and config-flow code to avoid circular imports. Reuses the shared bulk setup
engine (`bulk_setup.py`) for shielded per-camera persistence and merged
discovery helpers (`okam/discovery.py`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from .bulk_setup import (
    DEFAULT_BULK_STAGGER_SECONDS,
    STATUS_ADDED,
    STATUS_ADDED_RTSP_PENDING,
    STATUS_ALREADY_ADDED,
    STATUS_FAILED,
    BulkAlreadyAddedError,
    BulkCameraPayload,
    BulkCameraResult,
    BulkPrepareError,
    async_run_bulk_engine,
    format_camera_names,
    summarize_bulk_results,
)
from .okam.discovery import (
    filter_unconfigured_with_fingerprints,
    format_pppp_fingerprint_key,
)

_LOGGER = logging.getLogger(__name__)

QR_SESSION_TTL_SECONDS = 1800.0
STOPPED_SESSION_GRACE_SECONDS = 60.0
DEFAULT_SCAN_INTERVAL_SECONDS = 3.0
FAILED_RETRY_COOLDOWN_SECONDS = 45.0
DEFAULT_QR_ADOPT_STAGGER_SECONDS = DEFAULT_BULK_STAGGER_SECONDS

STATE_RUNNING = "running"
STATE_STOPPING = "stopping"
STATE_STOPPED = "stopped"
STATE_EXPIRED = "expired"

ScanFn = Callable[[], Awaitable[tuple[list[str], dict[str, str]]]]
ScanWithFingerprintsFn = Callable[
    [], Awaitable[tuple[list[str], dict[str, str], dict[str, str]]]
]
ProbeFn = Callable[[str, str], Awaitable[tuple[str, str]]]
AdoptFn = Callable[[str, str, str, str], Awaitable[BulkCameraPayload]]
ConfiguredFn = Callable[[], tuple[set[str], set[str]]]
ConfiguredHostFpsFn = Callable[[], dict[str, str]]
BackfillFn = Callable[[dict[str, str]], None]
ExistingNamesFn = Callable[[], Iterable[str]]
SleepFn = Callable[[float], Awaitable[Any]]
MonotonicFn = Callable[[], float]


def identity_key(
    host: str, transport_uid: str = "", ppp_fingerprint: str = ""
) -> str:
    """Return canonical session identity: transport_uid, ppp:<fp>, or host."""
    uid = (transport_uid or "").strip()
    return uid or format_pppp_fingerprint_key(ppp_fingerprint) or (host or "").strip()


@dataclass
class QrPairingSession:
    """In-memory state for a single time-boxed QR pairing session.

    NOTE: `rtsp_password` is kept in memory only while the session is running,
    is cleared when the session stops or expires, and is NEVER exposed through
    `status_snapshot()`.
    """

    token: str
    name_prefix: str
    rtsp_password: str
    local_detection: bool = True
    sidebar_panel: bool = False
    ttl_seconds: float = QR_SESSION_TTL_SECONDS
    stopped_grace_seconds: float = STOPPED_SESSION_GRACE_SECONDS
    scan_interval_seconds: float = DEFAULT_SCAN_INTERVAL_SECONDS
    failed_cooldown_seconds: float = FAILED_RETRY_COOLDOWN_SECONDS
    stagger_seconds: float = DEFAULT_QR_ADOPT_STAGGER_SECONDS
    monotonic_fn: MonotonicFn = time.monotonic
    sleep_fn: SleepFn | None = None
    on_stop: Callable[[], None] | None = None
    created_at: float = field(init=False)
    expires_at: float = field(init=False)
    state: str = STATE_RUNNING
    results: list[BulkCameraResult] = field(default_factory=list)
    candidates: dict[str, tuple[str, str]] = field(default_factory=dict)
    confirmed: dict[str, tuple[str, str]] = field(default_factory=dict)
    single_pass: bool = False
    seen_identities: set[str] = field(default_factory=set)
    failed_cooldowns: dict[str, float] = field(default_factory=dict)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    cleanup_timeout: float = 15.0
    _stop_task: asyncio.Task[None] | None = field(default=None, init=False)
    _result_index_by_key: dict[str, int] = field(default_factory=dict, repr=False)
    _sidebar_assigned: bool = field(default=False, repr=False)

    def __post_init__(self) -> None:
        self.created_at = self.monotonic_fn()
        self.expires_at = self.created_at + self.ttl_seconds

    def is_expired(self, now: float | None = None) -> bool:
        """Return True when the session deadline has passed."""
        current = self.monotonic_fn() if now is None else now
        return current >= self.expires_at

    def seconds_remaining(self, now: float | None = None) -> int:
        """Return whole seconds left before auto-expiry (0 when stopped/expired)."""
        if self.state in (STATE_STOPPED, STATE_EXPIRED):
            return 0
        current = self.monotonic_fn() if now is None else now
        return max(0, int(self.expires_at - current))

    def clear_secrets(self) -> None:
        """Drop transient in-memory credentials once the session exits."""
        self.rtsp_password = ""

    def _invoke_on_stop(self) -> None:
        """Run the one-shot cleanup hook (e.g. drop QR SVG from memory)."""
        cb = self.on_stop
        self.on_stop = None
        if cb is not None:
            try:
                cb()
            except Exception as err:  # noqa: BLE001 - cleanup must never fail stop
                _LOGGER.debug("QR session stop hook failed: %s", err)

    def _mark_stopped(self, now: float | None = None) -> None:
        """Transition to stopped and cap status visibility to a short grace window."""
        self.state = STATE_STOPPED
        current = self.monotonic_fn() if now is None else now
        self.expires_at = min(self.expires_at, current + self.stopped_grace_seconds)
        self.clear_secrets()
        self._invoke_on_stop()

    def _mark_expired(self) -> None:
        """Transition to expired, drop secrets/SVG, and prune from registry."""
        self.state = STATE_EXPIRED
        self.clear_secrets()
        self._invoke_on_stop()
        if QR_SESSIONS.get(self.token) is self:
            QR_SESSIONS.pop(self.token, None)

    def request_stop(self) -> None:
        """Signal the watcher loop to stop after any in-flight camera persists."""
        self.stop_event.set()
        if self.state == STATE_RUNNING:
            self.state = STATE_STOPPING
        self._invoke_on_stop()

    async def async_stop(self) -> None:
        """Stop the session and wait for any in-flight shielded camera to persist."""
        self.request_stop()
        if self.task is asyncio.current_task():
            return
        if self._stop_task is None:
            self._stop_task = asyncio.create_task(self._finish_stop())
        done, _ = await asyncio.wait([self._stop_task], timeout=self.cleanup_timeout)
        if not done:
            _LOGGER.warning("QR cleanup pending. Wait for camera storage and retry pairing.")
            raise TimeoutError("QR pairing cleanup pending")
        await self._stop_task

    async def _finish_stop(self) -> None:
        try:
            if self.task is not None:
                await asyncio.shield(self.task)
        finally:
            self._finish_cleanup()

    def _finish_cleanup(self) -> None:
        if self.task is None or self.task.done():
            _ACTIVE_QR_WATCHERS.pop(id(self), None)
        if self.state in (STATE_RUNNING, STATE_STOPPING):
            self._mark_stopped()
        else:
            self.clear_secrets()
            self._invoke_on_stop()

    def record_result(self, res: BulkCameraResult, ident: str) -> None:
        """Store a coarse camera outcome, replacing any prior attempt for the same ID."""
        key = ident or identity_key(res.host, res.transport_uid)
        coarse = BulkCameraResult(
            host=res.host,
            name=res.name,
            status=res.status,
            reason=res.reason,
            transport_uid=res.transport_uid,
            vuid=res.vuid,
        )
        prev_idx = self._result_index_by_key.get(key)
        if prev_idx is None and res.host in self._result_index_by_key:
            prev_idx = self._result_index_by_key[res.host]
        if prev_idx is not None:
            self.results[prev_idx] = coarse
            self._result_index_by_key[key] = prev_idx
        else:
            self._result_index_by_key[key] = len(self.results)
            self.results.append(coarse)
        if res.host:
            self._result_index_by_key[res.host] = self._result_index_by_key[key]

    def status_snapshot(self, now: float | None = None) -> dict[str, Any]:
        """Return coarse, secret-free JSON status suitable for polling the QR page."""
        summary = summarize_bulk_results(self.results)
        return {
            "state": self.state,
            "candidates": len(self.candidates),
            "added": summary.total_added,
            "rtsp_pending": summary.rtsp_pending,
            "already_added": summary.already_added,
            "failed": summary.failed,
            "seconds_remaining": self.seconds_remaining(now),
            "results": [
                {
                    "name": res.name,
                    "host": res.host,
                    "status": res.status,
                    "reason": res.reason,
                }
                for res in self.results
            ],
        }


# Active pairing sessions keyed by the same high-entropy token used by QR_STORE.
# Tracks token visibility for HTTP polling and status lookups only.
QR_SESSIONS: dict[str, QrPairingSession] = {}

# Internal registry of sessions whose background watcher task is still live.
# Expired sessions are removed from QR_SESSIONS immediately, but remain here
# until any in-flight shielded adoption commit completes and the task exits.
QR_STARTUP_LOCK = asyncio.Lock()
_ACTIVE_QR_WATCHERS: dict[int, QrPairingSession] = {}


def _track_active_watcher(session: QrPairingSession) -> None:
    if session.task is not None and not session.task.done():
        _ACTIVE_QR_WATCHERS[id(session)] = session


def _prune_finished_watchers() -> None:
    for key, session in list(_ACTIVE_QR_WATCHERS.items()):
        if session.task is None or session.task.done():
            _ACTIVE_QR_WATCHERS.pop(key, None)


def prune_expired_sessions(now: float | None = None) -> None:
    """Expire and hide sessions past their deadline while preserving live watchers."""
    for token, session in list(QR_SESSIONS.items()):
        current = session.monotonic_fn() if now is None else now
        if session.is_expired(current):
            _track_active_watcher(session)
            session.request_stop()
            session._mark_expired()
            QR_SESSIONS.pop(token, None)
    _prune_finished_watchers()


def register_qr_session(session: QrPairingSession) -> None:
    """Register a pairing session by token after pruning expired entries."""
    prune_expired_sessions()
    QR_SESSIONS[session.token] = session
    _track_active_watcher(session)


def get_qr_session(token: str, now: float | None = None) -> QrPairingSession | None:
    """Return an active (non-expired) session for `token`, or None if missing/expired."""
    session = QR_SESSIONS.get(token)
    if session is None:
        return None
    current = session.monotonic_fn() if now is None else now
    if session.is_expired(current):
        _track_active_watcher(session)
        session.request_stop()
        session._mark_expired()
        QR_SESSIONS.pop(token, None)
        return None
    return session


def remove_qr_session(token: str) -> QrPairingSession | None:
    """Remove and return a session from the registry (clears transient secrets)."""
    session = QR_SESSIONS.pop(token, None)
    if session is not None:
        _track_active_watcher(session)
        session.clear_secrets()
        session._invoke_on_stop()
    return session


async def async_stop_active_qr_sessions(exclude_token: str | None = None) -> None:
    """Stop all active pairing sessions and await any live expired watchers."""
    prune_expired_sessions()
    seen: dict[int, QrPairingSession] = {}
    for token, session in list(QR_SESSIONS.items()):
        if token != exclude_token:
            seen[id(session)] = session
    for session in list(_ACTIVE_QR_WATCHERS.values()):
        if session.token != exclude_token:
            seen[id(session)] = session
    await asyncio.gather(*(session.async_stop() for session in seen.values()))
    _prune_finished_watchers()


def _on_cooldown(
    session: QrPairingSession, host: str, ident: str, now: float
) -> bool:
    for key in (ident, host):
        if not key:
            continue
        until = session.failed_cooldowns.get(key)
        if until is not None and until > now:
            return True
    return False


def _set_cooldown(
    session: QrPairingSession, host: str, ident: str, now: float
) -> None:
    until = now + session.failed_cooldown_seconds
    if ident:
        session.failed_cooldowns[ident] = until
    if host:
        session.failed_cooldowns[host] = until


def _clear_cooldown(session: QrPairingSession, host: str, ident: str) -> None:
    session.failed_cooldowns.pop(ident, None)
    session.failed_cooldowns.pop(host, None)


def _mark_seen(
    session: QrPairingSession,
    host: str,
    transport_uid: str = "",
    vuid: str = "",
    ppp_fingerprint: str = "",
) -> None:
    ident = identity_key(host, transport_uid, ppp_fingerprint)
    if ident:
        session.seen_identities.add(ident)
    fp_key = format_pppp_fingerprint_key(ppp_fingerprint)
    if fp_key:
        session.seen_identities.add(fp_key)
    if host:
        session.seen_identities.add(host)
    if vuid:
        session.seen_identities.add(vuid)


async def _wait_or_stop(
    stop_event: asyncio.Event, timeout: float, sleep_fn: SleepFn | None
) -> None:
    if timeout <= 0 or stop_event.is_set():
        return
    if sleep_fn is not None:
        await sleep_fn(timeout)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=timeout)
    except TimeoutError:
        pass


async def async_run_qr_session(
    session: QrPairingSession,
    hass: Any,
    *,
    scan_fn: ScanFn,
    probe_fn: ProbeFn,
    adopt_fn: AdoptFn,
    configured_identities_fn: ConfiguredFn,
    existing_names_fn: ExistingNamesFn,
    flow_init_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    scan_with_fingerprints_fn: ScanWithFingerprintsFn | None = None,
    configured_host_fps_fn: ConfiguredHostFpsFn | None = None,
    backfill_fn: BackfillFn | None = None,
) -> None:
    """Stage ready cameras for review. Only explicitly confirmed identities may be adopted.

    - Scans both PPPP and HLP2P via `scan_fn`.
    - Filters configured entries and already-seen/owned/adopted identities.
    - Probes factory state only for new hosts not in retry cooldown.
    - Adopts unbound cameras sequentially (`max_concurrency=1`) through
      `async_run_bulk_engine`, which persists each entry immediately and shields
      the in-flight camera from cancellation.
    - Owned hosts are ignored and marked seen; failed hosts enter retry cooldown.
    """
    adopted_any = False
    current_task = asyncio.current_task()
    if session.task is None and current_task is not None:
        session.task = current_task
    _ACTIVE_QR_WATCHERS[id(session)] = session
    try:
        while not session.stop_event.is_set():
            now = session.monotonic_fn()
            if session.is_expired(now):
                session.state = STATE_EXPIRED
                break

            try:
                if scan_with_fingerprints_fn is not None:
                    merged_hosts, merged_uids, merged_fps = (
                        await scan_with_fingerprints_fn()
                    )
                else:
                    merged_hosts, merged_uids = await scan_fn()
                    merged_fps = {}
            except Exception as err:  # noqa: BLE001 - keep watching on transient scan error
                _LOGGER.debug("QR pairing scan failed: %s", err)
                merged_hosts, merged_uids, merged_fps = [], {}, {}

            if session.stop_event.is_set():
                break
            now = session.monotonic_fn()
            if session.is_expired(now):
                session.state = STATE_EXPIRED
                break

            configured_hosts, configured_uids = configured_identities_fn()
            configured_host_fps = (
                configured_host_fps_fn() if configured_host_fps_fn is not None else {}
            )
            candidates, candidate_uids, candidate_fps = (
                filter_unconfigured_with_fingerprints(
                    merged_hosts,
                    merged_uids,
                    configured_hosts,
                    configured_uids,
                    ppp_fingerprints=merged_fps,
                    configured_host_fps=configured_host_fps,
                )
            )
            if backfill_fn is not None and merged_fps:
                backfill_fn(merged_fps)

            for host in candidates:
                if session.stop_event.is_set():
                    break
                now = session.monotonic_fn()
                if session.is_expired(now):
                    session.state = STATE_EXPIRED
                    break

                known_tuid = candidate_uids.get(host, "")
                known_fp = "" if known_tuid else candidate_fps.get(host, "")
                ident = identity_key(host, known_tuid, known_fp)
                if ident in session.seen_identities or host in session.seen_identities:
                    continue
                if _on_cooldown(session, host, ident, now):
                    continue

                try:
                    state, detected_tuid = await probe_fn(host, known_tuid)
                except Exception as err:  # noqa: BLE001 - transient probe error -> cooldown
                    _LOGGER.debug("QR pairing probe failed for %s: %s", host, err)
                    _set_cooldown(session, host, ident, session.monotonic_fn())
                    continue

                if session.stop_event.is_set():
                    break
                now = session.monotonic_fn()
                if session.is_expired(now):
                    session.state = STATE_EXPIRED
                    break

                effective_tuid = detected_tuid or known_tuid
                effective_fp = "" if effective_tuid else known_fp
                effective_fp_key = format_pppp_fingerprint_key(effective_fp)
                effective_ident = identity_key(host, effective_tuid, effective_fp)
                configured_hosts, configured_uids = configured_identities_fn()
                configured_host_fps = (
                    configured_host_fps_fn()
                    if configured_host_fps_fn is not None
                    else {}
                )
                stored_host_fp = (configured_host_fps.get(host) or "").strip().lower()
                host_configured = host in configured_hosts and not (
                    effective_fp and stored_host_fp and effective_fp != stored_host_fp
                )
                if (
                    host_configured
                    or (effective_tuid and effective_tuid in configured_uids)
                    or (effective_fp_key and effective_fp_key in configured_uids)
                    or effective_ident in session.seen_identities
                ):
                    _mark_seen(session, host, effective_tuid, ppp_fingerprint=effective_fp)
                    continue
                if effective_ident != ident and _on_cooldown(
                    session, host, effective_ident, now
                ):
                    continue

                if state == "owned":
                    _mark_seen(session, host, effective_tuid, ppp_fingerprint=effective_fp)
                    _clear_cooldown(session, host, effective_ident)
                    continue
                if state != "unbound":
                    _set_cooldown(session, host, effective_ident, now)
                    continue

                if session.confirmed.get(host) != (effective_tuid, effective_fp):
                    session.candidates[host] = (effective_tuid, effective_fp)
                    _mark_seen(session, host, effective_tuid, ppp_fingerprint=effective_fp)
                    continue

                if adopted_any and session.stagger_seconds > 0:
                    remaining = max(0.0, session.expires_at - session.monotonic_fn())
                    wait_for = min(session.stagger_seconds, remaining)
                    await _wait_or_stop(session.stop_event, wait_for, session.sleep_fn)
                    if session.stop_event.is_set():
                        break
                    if session.is_expired(session.monotonic_fn()):
                        session.state = STATE_EXPIRED
                        break

                # Re-check configured entries right before adopting.
                configured_hosts, configured_uids = configured_identities_fn()
                configured_host_fps = (
                    configured_host_fps_fn()
                    if configured_host_fps_fn is not None
                    else {}
                )
                stored_host_fp = (configured_host_fps.get(host) or "").strip().lower()
                host_configured = host in configured_hosts and not (
                    effective_fp and stored_host_fp and effective_fp != stored_host_fp
                )
                if (
                    host_configured
                    or (effective_tuid and effective_tuid in configured_uids)
                    or (effective_fp_key and effective_fp_key in configured_uids)
                ):
                    _mark_seen(session, host, effective_tuid, ppp_fingerprint=effective_fp)
                    continue

                all_names = list(existing_names_fn())
                all_names.extend(
                    r.name
                    for r in session.results
                    if r.name and r.status in (STATUS_ADDED, STATUS_ADDED_RTSP_PENDING)
                )
                cam_name = format_camera_names(
                    session.name_prefix, 1, existing_names=all_names
                )[0]
                adopted_any = True

                async def _prepare(
                    target: tuple[str, str, str],
                    _rtsp: str = session.rtsp_password,
                    _fp: str = effective_fp,
                    _fp_key: str = effective_fp_key,
                ) -> BulkCameraPayload:
                    t_host, t_name, t_uid = target
                    cur_hosts, cur_uids = configured_identities_fn()
                    cur_host_fps = (
                        configured_host_fps_fn()
                        if configured_host_fps_fn is not None
                        else {}
                    )
                    cur_stored_fp = (cur_host_fps.get(t_host) or "").strip().lower()
                    t_host_configured = t_host in cur_hosts and not (
                        _fp and cur_stored_fp and _fp != cur_stored_fp
                    )
                    if (
                        t_host_configured
                        or (t_uid and t_uid in cur_uids)
                        or (_fp_key and _fp_key in cur_uids)
                    ):
                        raise BulkAlreadyAddedError(t_host)
                    payload = await adopt_fn(t_host, t_name, t_uid, _rtsp)
                    want_sidebar = bool(
                        session.sidebar_panel and not session._sidebar_assigned
                    )
                    want_fp = "" if payload.credentials.transport_uid else _fp
                    if payload.sidebar_panel != want_sidebar or (
                        want_fp and not payload.ppp_fingerprint
                    ):
                        payload = replace(
                            payload,
                            sidebar_panel=want_sidebar,
                            ppp_fingerprint=payload.ppp_fingerprint or want_fp,
                        )
                    return payload

                def _on_result(
                    res: BulkCameraResult,
                    _host: str = host,
                    _tuid: str = effective_tuid,
                    _fp: str = effective_fp,
                    _ident: str = effective_ident,
                ) -> None:
                    session.record_result(res, _ident)
                    if (
                        session.sidebar_panel
                        and not session._sidebar_assigned
                        and res.status in (STATUS_ADDED, STATUS_ADDED_RTSP_PENDING)
                    ):
                        session._sidebar_assigned = True
                    if res.status in (
                        STATUS_ADDED,
                        STATUS_ADDED_RTSP_PENDING,
                        STATUS_ALREADY_ADDED,
                    ):
                        _mark_seen(
                            session, _host, _tuid, res.vuid, ppp_fingerprint=_fp
                        )
                        _clear_cooldown(session, _host, _ident)
                    elif res.status == STATUS_FAILED:
                        _set_cooldown(session, _host, _ident, session.monotonic_fn())

                try:
                    await async_run_bulk_engine(
                        hass,
                        [(host, cam_name, effective_tuid)],
                        prepare_fn=_prepare,
                        host_fn=lambda t: t[0],
                        name_fn=lambda t: t[1],
                        uid_fn=lambda t: t[2],
                        stagger_seconds=0.0,
                        max_concurrency=1,
                        sleep_fn=session.sleep_fn or asyncio.sleep,
                        flow_init_fn=flow_init_fn,
                        on_result=_on_result,
                    )
                except BulkPrepareError:
                    # Handled inside async_run_bulk_engine; kept as defensive guard.
                    _set_cooldown(session, host, effective_ident, session.monotonic_fn())

            if session.single_pass or session.stop_event.is_set() or session.state == STATE_EXPIRED:
                break
            remaining = max(0.0, session.expires_at - session.monotonic_fn())
            if remaining <= 0:
                session.state = STATE_EXPIRED
                break
            await _wait_or_stop(
                session.stop_event,
                min(session.scan_interval_seconds, remaining),
                session.sleep_fn,
            )
    except asyncio.CancelledError:
        session.state = STATE_STOPPED
        raise
    finally:
        now = session.monotonic_fn()
        if session.state == STATE_EXPIRED or session.is_expired(now):
            session._mark_expired()
        else:
            session._mark_stopped(now)
        _ACTIVE_QR_WATCHERS.pop(id(session), None)


def ensure_qr_session_started(
    session: QrPairingSession,
    hass: Any,
    *,
    scan_fn: ScanFn,
    probe_fn: ProbeFn,
    adopt_fn: AdoptFn,
    configured_identities_fn: ConfiguredFn,
    existing_names_fn: ExistingNamesFn,
    flow_init_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    scan_with_fingerprints_fn: ScanWithFingerprintsFn | None = None,
    configured_host_fps_fn: ConfiguredHostFpsFn | None = None,
    backfill_fn: BackfillFn | None = None,
) -> QrPairingSession:
    """Register and start the background watcher task once (idempotent)."""
    existing = get_qr_session(session.token)
    if existing is not None:
        if existing.task is not None and not existing.task.done():
            return existing
        if (
            existing.state in (STATE_STOPPING, STATE_STOPPED, STATE_EXPIRED)
            or existing.stop_event.is_set()
        ):
            return existing
        session = existing
    else:
        for watcher in list(_ACTIVE_QR_WATCHERS.values()):
            if (
                watcher.token == session.token
                and watcher.task is not None
                and not watcher.task.done()
            ):
                return watcher
        register_qr_session(session)

    _ACTIVE_QR_WATCHERS[id(session)] = session
    try:
        session.task = hass.async_create_task(
            async_run_qr_session(
                session,
                hass,
                scan_fn=scan_fn,
                probe_fn=probe_fn,
                adopt_fn=adopt_fn,
                configured_identities_fn=configured_identities_fn,
                existing_names_fn=existing_names_fn,
                flow_init_fn=flow_init_fn,
                scan_with_fingerprints_fn=scan_with_fingerprints_fn,
                configured_host_fps_fn=configured_host_fps_fn,
                backfill_fn=backfill_fn,
            )
        )
    except Exception:
        _ACTIVE_QR_WATCHERS.pop(id(session), None)
        raise
    _track_active_watcher(session)
    return session
