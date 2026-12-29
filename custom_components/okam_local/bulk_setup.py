"""Reusable multi-entry bulk setup engine for O-KAM Local config flows.

Shared by:
- Local bulk adoption of unbound cameras.
- QR assembly-line pairing sessions.
- Cloud account bulk import.

Uses only public Home Assistant APIs (`hass.config_entries.flow.async_init`
targeting an internal `bulk_entry` source step on `OkamConfigFlow`).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from .const import (
    CONF_DEVICE_PASSWORD,
    CONF_HOST,
    CONF_LOCAL_DETECTION,
    CONF_LOGIN_TOKEN,
    CONF_NAME,
    CONF_OWNER_PASSWORD,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_SIDEBAR_PANEL,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    DEFAULT_DEVICE_PASSWORD,
    DOMAIN,
)
from .okam.cipher import DEFAULT_P2P_KEY, normalize_p2p_key
from .okam.discovery import format_pppp_fingerprint_key
from .okam.session import Credentials

_LOGGER = logging.getLogger(__name__)

SOURCE_BULK_ENTRY = "bulk_entry"
DEFAULT_BULK_STAGGER_SECONDS = 0.5
DEFAULT_CLASSIFY_CONCURRENCY = 4

STATUS_ADDED = "added"
STATUS_ADDED_RTSP_PENDING = "added_rtsp_pending"
STATUS_ALREADY_ADDED = "already_added"
STATUS_FAILED = "failed"

# Strong references for shielded parallel bulk prepare+commit tasks so outer
# cancellation cannot drop a camera whose preparation already started.
_IN_FLIGHT_BULK_COMMITS: set[asyncio.Task[Any]] = set()

T = TypeVar("T")


class BulkPrepareError(Exception):
    """Raised when preparing a single camera fails with a plain user-facing reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BulkAlreadyAddedError(Exception):
    """Raised when a camera is already configured before preparation touches it."""


def payload_unique_id(
    creds: Credentials, host: str = "", ppp_fingerprint: str = ""
) -> str:
    """Return canonical dedupe unique_id: vuid, transport_uid, ppp:<fp>, or host."""
    return (
        (creds.vuid or "").strip()
        or (creds.transport_uid or "").strip()
        or format_pppp_fingerprint_key(ppp_fingerprint)
        or (creds.host or "").strip()
        or host.strip()
    )


def _next_name_index(clean_prefix: str, existing_names: Iterable[str] | None) -> int:
    """Return 1, or max_suffix + 1 when '<prefix> <N>' already exists (1-4 digits)."""
    if not existing_names:
        return 1
    pattern = re.compile(rf"^{re.escape(clean_prefix)}\s+(\d{{1,4}})$", re.IGNORECASE)
    highest = 0
    for name in existing_names:
        if not isinstance(name, str):
            continue
        match = pattern.match(name.strip())
        if match:
            highest = max(highest, int(match.group(1)))
    return highest + 1 if highest > 0 else 1


def format_camera_names(
    prefix: str,
    count: int,
    *,
    existing_names: Iterable[str] | None = None,
) -> list[str]:
    """Generate contiguous zero-padded names, continuing past existing '<prefix> N'."""
    clean = prefix.strip() or "O-KAM Camera"
    if count <= 0:
        return []
    start = _next_name_index(clean, existing_names)
    end = start + count - 1
    width = max(2, len(str(end)))
    return [f"{clean} {i:0{width}d}" for i in range(start, end + 1)]


def format_pppp_fingerprint_suffix(ppp_fingerprint: str) -> str:
    """Return a short 6-hex-char display tag for a stored PPPP fingerprint.

    Slices the first 6 normalized characters directly from the already-hashed
    (truncated SHA-256) fingerprint rather than re-hashing. Strips any leading
    ``ppp:`` namespace prefix defensively.
    """
    fp = (ppp_fingerprint or "").strip().lower().removeprefix("ppp:")
    if not fp:
        return ""
    return fp[:6]


def format_camera_label(
    host: str, transport_uid: str = "", ppp_fingerprint: str = ""
) -> str:
    """Format a checklist row label: IP plus HLP2P UID or short PPPP suffix."""
    uid = (transport_uid or "").strip()
    if uid:
        suffix = uid[-6:] if len(uid) > 6 else uid
        return f"{host} ({suffix})"
    suffix = format_pppp_fingerprint_suffix(ppp_fingerprint)
    if suffix:
        return f"{host} (ppp:{suffix})"
    return host


@dataclass
class BulkCameraPayload:
    """Normalized per-camera payload passed into the bulk entry creator."""

    host: str
    name: str
    credentials: Credentials
    rtsp_password: str = DEFAULT_DEVICE_PASSWORD
    local_detection: bool = False
    sidebar_panel: bool = False
    rtsp_unlocked: bool = True
    ppp_fingerprint: str = ""
    on_save_failure: Callable[[], None] | None = None

    @property
    def unique_id(self) -> str:
        return payload_unique_id(self.credentials, self.host, self.ppp_fingerprint)

    def to_flow_data(self) -> dict[str, Any]:
        """Serialize to the input dict accepted by OkamConfigFlow.async_step_bulk_entry."""
        fp = (
            ""
            if (self.credentials.transport_uid or "").strip()
            else (self.ppp_fingerprint or "").strip().lower()
        )
        data: dict[str, Any] = {
            CONF_HOST: self.host,
            CONF_NAME: self.name,
            CONF_OWNER_PASSWORD: self.credentials.owner_password,
            CONF_USER_ID: self.credentials.user_id,
            CONF_LOGIN_TOKEN: self.credentials.login_token,
            CONF_DEVICE_PASSWORD: self.credentials.device_password,
            CONF_VUID: self.credentials.vuid,
            CONF_TRANSPORT_UID: self.credentials.transport_uid,
            CONF_RTSP_PASSWORD: self.rtsp_password,
            CONF_LOCAL_DETECTION: bool(self.local_detection),
            CONF_SIDEBAR_PANEL: bool(self.sidebar_panel),
        }
        if fp:
            data[CONF_PPP_FINGERPRINT] = fp
        p2p_key = normalize_p2p_key(self.credentials.p2p_key)
        if not (self.credentials.transport_uid or "").strip() and p2p_key != DEFAULT_P2P_KEY:
            data[CONF_P2P_KEY] = p2p_key
        return data


@dataclass
class BulkCameraResult:
    """Outcome for one camera processed by the bulk setup engine."""

    host: str
    name: str
    status: str
    reason: str = ""
    transport_uid: str = ""
    vuid: str = ""
    entry_id: str = ""


@dataclass
class BulkSummary:
    """Aggregated counts and plain display lines for the bulk summary screen."""

    added: int = 0
    rtsp_pending: int = 0
    already_added: int = 0
    failed: int = 0
    lines: list[str] = field(default_factory=list)

    @property
    def total_added(self) -> int:
        return self.added + self.rtsp_pending


def summarize_bulk_results(results: Sequence[BulkCameraResult]) -> BulkSummary:
    """Summarize per-camera outcomes into counts and mobile-friendly bullet lines.

    Orders actionable items first: failed, then added (live video pending),
    then added, then already in Home Assistant.
    """
    summary = BulkSummary()
    failed_lines: list[str] = []
    pending_lines: list[str] = []
    added_lines: list[str] = []
    already_lines: list[str] = []
    for res in results:
        label = res.name or res.host
        if res.status == STATUS_ADDED:
            summary.added += 1
            added_lines.append(f"- **{label}** ({res.host}) - added")
        elif res.status == STATUS_ADDED_RTSP_PENDING:
            summary.rtsp_pending += 1
            pending_lines.append(
                f"- **{label}** ({res.host}) - added (live video pending)"
            )
        elif res.status == STATUS_ALREADY_ADDED:
            summary.already_added += 1
            already_lines.append(
                f"- **{label}** ({res.host}) - already in Home Assistant"
            )
        else:
            summary.failed += 1
            detail = f" ({res.reason})" if res.reason else ""
            failed_lines.append(
                f"- **{label}** ({res.host}) - could not add yet{detail}"
            )
    summary.lines = failed_lines + pending_lines + added_lines + already_lines
    return summary


async def async_classify_hosts(
    hosts: Sequence[str],
    hlp2p_uids: dict[str, str],
    probe_fn: Callable[[str, str], Awaitable[tuple[str, str]]],
    *,
    max_concurrency: int = DEFAULT_CLASSIFY_CONCURRENCY,
) -> tuple[list[str], list[str], list[str], dict[str, str]]:
    """Classify unconfigured hosts into (unbound, owned, unreachable, updated_uids).

    Runs `probe_fn(host, known_tuid)` with bounded concurrency and preserves
    the input host ordering within each bucket.
    """
    sem = asyncio.Semaphore(max(1, max_concurrency))
    updated_uids = dict(hlp2p_uids)

    async def _probe_one(host: str) -> tuple[str, str, str]:
        known = updated_uids.get(host, "")
        async with sem:
            try:
                state, detected_tuid = await probe_fn(host, known)
            except Exception as err:  # noqa: BLE001 - treat probe failure as unreachable
                _LOGGER.debug("Classification probe failed for %s: %s", host, err)
                return host, "unreachable", known
        return host, state, detected_tuid or known

    outcomes = await asyncio.gather(*(_probe_one(h) for h in hosts))
    unbound: list[str] = []
    owned: list[str] = []
    unreachable: list[str] = []
    for host, state, tuid in outcomes:
        if tuid:
            updated_uids[host] = tuid
        if state == "unbound":
            unbound.append(host)
        elif state == "owned":
            owned.append(host)
        else:
            unreachable.append(host)
    return unbound, owned, unreachable, updated_uids


async def async_create_bulk_entry(
    hass: Any,
    payload: BulkCameraPayload,
    *,
    flow_init_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> BulkCameraResult:
    """Create and persist a single config entry via public flow async_init."""
    init_fn = flow_init_fn or hass.config_entries.flow.async_init
    try:
        res = await init_fn(
            DOMAIN,
            context={"source": SOURCE_BULK_ENTRY},
            data=payload.to_flow_data(),
        )
    except Exception as err:  # noqa: BLE001 - isolate per-camera failure
        if getattr(err, "reason", None) == "already_configured":
            return BulkCameraResult(
                host=payload.host,
                name=payload.name,
                status=STATUS_ALREADY_ADDED,
                transport_uid=payload.credentials.transport_uid,
                vuid=payload.credentials.vuid,
            )
        _LOGGER.warning("Bulk entry creation failed for %s", payload.host)
        return BulkCameraResult(
            host=payload.host,
            name=payload.name,
            status=STATUS_FAILED,
            reason="could not save camera entry",
            transport_uid=payload.credentials.transport_uid,
            vuid=payload.credentials.vuid,
        )

    raw_type = res.get("type", "") if isinstance(res, dict) else ""
    res_type = str(raw_type.value if hasattr(raw_type, "value") else raw_type)
    if res_type == "create_entry":
        status = STATUS_ADDED if payload.rtsp_unlocked else STATUS_ADDED_RTSP_PENDING
        return BulkCameraResult(
            host=payload.host,
            name=payload.name,
            status=status,
            entry_id=getattr(res.get("result"), "entry_id", "") or res.get("entry_id", ""),
            transport_uid=payload.credentials.transport_uid,
            vuid=payload.credentials.vuid,
        )
    if res_type == "abort":
        raw_reason = res.get("reason", "")
        reason = str(raw_reason.value if hasattr(raw_reason, "value") else raw_reason)
        if reason == "already_configured":
            return BulkCameraResult(
                host=payload.host,
                name=payload.name,
                status=STATUS_ALREADY_ADDED,
                transport_uid=payload.credentials.transport_uid,
                vuid=payload.credentials.vuid,
            )
        plain = (
            "invalid camera details"
            if reason == "invalid_input"
            else "could not save camera entry"
        )
        return BulkCameraResult(
            host=payload.host,
            name=payload.name,
            status=STATUS_FAILED,
            reason=plain,
            transport_uid=payload.credentials.transport_uid,
            vuid=payload.credentials.vuid,
        )
    return BulkCameraResult(
        host=payload.host,
        name=payload.name,
        status=STATUS_FAILED,
        reason="unexpected setup result",
        transport_uid=payload.credentials.transport_uid,
        vuid=payload.credentials.vuid,
    )


async def async_run_bulk_engine(
    hass: Any,
    items: Sequence[T],
    *,
    prepare_fn: Callable[[T], Awaitable[BulkCameraPayload]] | None = None,
    name_fn: Callable[[T], str] | None = None,
    host_fn: Callable[[T], str] | None = None,
    uid_fn: Callable[[T], str] | None = None,
    stagger_seconds: float = DEFAULT_BULK_STAGGER_SECONDS,
    max_concurrency: int = 1,
    sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    flow_init_fn: Callable[..., Awaitable[dict[str, Any]]] | None = None,
    on_result: Callable[[BulkCameraResult], None] | None = None,
) -> list[BulkCameraResult]:
    """Process a batch of cameras, persisting each entry atomically one by one.

    When `max_concurrency <= 1` (the default, used by local bulk adoption),
    each camera's entry is persisted completely before the next camera's
    `prepare_fn` begins. When `max_concurrency > 1`, `prepare_fn` calls are
    bounded by a semaphore while entry creation remains serialized and
    staggered under a lock; any camera that has already started `prepare_fn`
    is shielded so outer cancellation still persists its prepared entry, while
    queued cameras that have not started are not touched.
    """
    if not items:
        return []

    def _item_host(item: T) -> str:
        if host_fn is not None:
            return host_fn(item)
        if isinstance(item, BulkCameraPayload):
            return item.host
        return ""

    def _item_name(item: T) -> str:
        if name_fn is not None:
            return name_fn(item)
        if isinstance(item, BulkCameraPayload):
            return item.name
        return ""

    def _item_uid(item: T) -> str:
        if uid_fn is not None:
            return uid_fn(item)
        if isinstance(item, BulkCameraPayload):
            return item.credentials.transport_uid
        return ""

    def _record(res: BulkCameraResult) -> BulkCameraResult:
        if on_result is not None:
            on_result(res)
        return res

    async def _prepare(item: T) -> BulkCameraPayload | BulkCameraResult:
        if prepare_fn is None:
            if not isinstance(item, BulkCameraPayload):
                raise TypeError(
                    "prepare_fn is required when items are not BulkCameraPayload instances"
                )
            return item
        try:
            return await prepare_fn(item)
        except BulkAlreadyAddedError:
            return BulkCameraResult(
                host=_item_host(item),
                name=_item_name(item),
                status=STATUS_ALREADY_ADDED,
                transport_uid=_item_uid(item),
            )
        except BulkPrepareError as err:
            return BulkCameraResult(
                host=_item_host(item),
                name=_item_name(item),
                status=STATUS_FAILED,
                reason=err.reason,
                transport_uid=_item_uid(item),
            )
        except Exception as err:  # noqa: BLE001 - isolate per-camera failure
            _LOGGER.warning("Bulk prepare failed for %s: %s", _item_host(item), err)
            return BulkCameraResult(
                host=_item_host(item),
                name=_item_name(item),
                status=STATUS_FAILED,
                reason="could not prepare camera",
                transport_uid=_item_uid(item),
            )

    async def _prepare_and_commit(item: T) -> BulkCameraResult:
        prepared = await _prepare(item)
        if isinstance(prepared, BulkCameraResult):
            return _record(prepared)
        res = await async_create_bulk_entry(
            hass, prepared, flow_init_fn=flow_init_fn
        )
        if prepared.on_save_failure and res.status not in (STATUS_ADDED, STATUS_ADDED_RTSP_PENDING):
            prepared.on_save_failure()
        return _record(res)

    if max_concurrency <= 1:
        results: list[BulkCameraResult] = []
        in_flight: set[asyncio.Task[BulkCameraResult]] = set()
        for idx, item in enumerate(items):
            if idx > 0 and stagger_seconds > 0:
                await sleep_fn(stagger_seconds)
            # Shield each started camera so cancelling the outer progress task
            # mid-adoption finishes persisting this camera's credentials while
            # stopping before any remaining cameras are touched.
            commit_task = asyncio.create_task(_prepare_and_commit(item))
            in_flight.add(commit_task)
            commit_task.add_done_callback(in_flight.discard)
            res = await asyncio.shield(commit_task)
            results.append(res)
        return results

    sem = asyncio.Semaphore(max_concurrency)
    create_lock = asyncio.Lock()
    created_any = False
    cancelled = False

    async def _commit_prepared(prepared: BulkCameraPayload) -> BulkCameraResult:
        nonlocal created_any
        async with create_lock:
            if created_any and stagger_seconds > 0 and not cancelled:
                await sleep_fn(stagger_seconds)
            created_any = True
            res = await async_create_bulk_entry(
                hass, prepared, flow_init_fn=flow_init_fn
            )
        return _record(res)

    async def _run_started(item: T) -> BulkCameraResult:
        prepared = await _prepare(item)
        if isinstance(prepared, BulkCameraResult):
            return _record(prepared)
        return await _commit_prepared(prepared)

    async def _run_one(item: T) -> BulkCameraResult:
        async with sem:
            if cancelled:
                return _record(
                    BulkCameraResult(
                        host=_item_host(item),
                        name=_item_name(item),
                        status=STATUS_FAILED,
                        reason="cancelled before camera preparation",
                        transport_uid=_item_uid(item),
                    )
                )
            commit_task = asyncio.create_task(_run_started(item))
            _IN_FLIGHT_BULK_COMMITS.add(commit_task)
            commit_task.add_done_callback(_IN_FLIGHT_BULK_COMMITS.discard)
            return await asyncio.shield(commit_task)

    tasks = [asyncio.create_task(_run_one(item)) for item in items]
    try:
        return list(await asyncio.gather(*tasks))
    except asyncio.CancelledError:
        cancelled = True
        for task in tasks:
            if not task.done():
                task.cancel()
        raise
