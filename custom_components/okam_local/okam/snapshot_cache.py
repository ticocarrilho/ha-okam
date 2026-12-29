"""In-memory per-camera snapshot cache with TTL, single-flight coalescing, and grace."""

from __future__ import annotations

import asyncio
import struct
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from functools import wraps

from .event_parser import is_jpeg_magic
from .placeholders import (
    DEFAULT_PLACEHOLDER_HEIGHT,
    DEFAULT_PLACEHOLDER_WIDTH,
    render_placeholder_png,
)

DEFAULT_TTL_SECONDS = 10.0
MAX_TTL_SECONDS = 30.0
DEFAULT_GRACE_SECONDS = 300.0  # 5 minutes stale-on-error window
DEFAULT_MAX_TOTAL_BYTES = 16 * 1024 * 1024  # 16 MiB cap
DEFAULT_GLOBAL_MAX_CONCURRENT_GRABS = 2
DEFAULT_GLOBAL_MAX_TOTAL_BYTES = 96 * 1024 * 1024  # 96 MiB across cameras

_JPEG_SOF_MARKERS = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)
_JPEG_STANDALONE_MARKERS = frozenset(
    {0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9}
)


class CameraPowerState(StrEnum):
    """Normalized power states for no-RTSP and battery cameras."""

    AWAKE = "awake"
    SLEEPING = "sleeping"
    DEEP_SLEEP = "deep_sleep"
    MICRO_POWER = "micro_power"
    AOV_SLEEP = "aov_sleep"
    WAKING = "waking"
    OFFLINE = "offline"
    POWERED_OFF = "powered_off"
    LOW_BATTERY_OFF = "low_battery_off"
    UNKNOWN = "unknown"


SLEEPING_STATES = frozenset(
    {
        CameraPowerState.SLEEPING,
        CameraPowerState.DEEP_SLEEP,
        CameraPowerState.MICRO_POWER,
        CameraPowerState.AOV_SLEEP,
    }
)
UNREACHABLE_STATES = frozenset(
    {
        CameraPowerState.OFFLINE,
        CameraPowerState.POWERED_OFF,
        CameraPowerState.LOW_BATTERY_OFF,
    }
)


def parse_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Parse `(width, height)` from a JPEG SOF segment, or return `None`."""
    n = len(data)
    if n < 4 or not is_jpeg_magic(data):
        return None
    i = 2
    while i < n - 1:
        if data[i] != 0xFF:
            return None
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            return None
        marker = data[i]
        i += 1
        if marker in _JPEG_STANDALONE_MARKERS:
            if marker == 0xD9:
                return None
            continue
        if marker == 0xDA:
            return None
        if i + 2 > n:
            return None
        seg_len = struct.unpack_from(">H", data, i)[0]
        if seg_len < 2 or i + seg_len > n:
            return None
        if marker in _JPEG_SOF_MARKERS:
            if seg_len < 7 or i + 7 > n:
                return None
            height, width = struct.unpack_from(">HH", data, i + 3)
            if width > 0 and height > 0:
                return (width, height)
            return None
        i += seg_len
    return None


SnapshotGrabber = Callable[[], Awaitable[bytes | None]]


@dataclass(frozen=True)
class SnapshotEntry:
    """Cached snapshot entry for one camera."""

    camera_id: str
    data: bytes = field(repr=False)
    fetched_at: float
    content_type: str = "image/jpeg"
    width: int | None = None
    height: int | None = None
    source: str = "p2p_live"

    @property
    def byte_size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class SnapshotResult:
    """Result returned by `SnapshotCache` lookups."""

    data: bytes | None = field(repr=False)
    content_type: str | None
    source: str
    stale: bool = False
    age_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    coalesced: bool = False
    error: str | None = None


@dataclass
class CacheStats:
    """Sanitized counters for diagnostics (no image bytes or identifiers)."""

    hits: int = 0
    stale_hits: int = 0
    misses: int = 0
    coalesced_waiters: int = 0
    grabs_started: int = 0
    grabs_succeeded: int = 0
    grabs_failed: int = 0
    evictions: int = 0
    oversized_rejected: int = 0
    placeholders_served: int = 0
    total_bytes: int = 0
    entry_count: int = 0
    _aggregate_provider: Callable[[], dict[str, int]] | None = field(
        default=None, repr=False, compare=False
    )

    def as_dict(self) -> dict[str, int]:
        """Return a JSON-serializable copy of cache counters."""
        data = {
            "hits": self.hits,
            "stale_hits": self.stale_hits,
            "misses": self.misses,
            "coalesced_waiters": self.coalesced_waiters,
            "grabs_started": self.grabs_started,
            "grabs_succeeded": self.grabs_succeeded,
            "grabs_failed": self.grabs_failed,
            "evictions": self.evictions,
            "oversized_rejected": self.oversized_rejected,
            "placeholders_served": self.placeholders_served,
            "total_bytes": self.total_bytes,
            "entry_count": self.entry_count,
        }
        if self._aggregate_provider is not None:
            data.update(self._aggregate_provider())
        return data


class GlobalSnapshotBudget:
    """Process-wide concurrency bound and aggregate stats across cache instances."""

    def __init__(
        self, max_concurrent_grabs: int = DEFAULT_GLOBAL_MAX_CONCURRENT_GRABS,
        *, max_total_bytes: int = DEFAULT_GLOBAL_MAX_TOTAL_BYTES,
    ) -> None:
        if max_concurrent_grabs <= 0:
            raise ValueError("max_concurrent_grabs must be positive")
        self.max_concurrent_grabs = int(max_concurrent_grabs)
        if max_total_bytes <= 0:
            raise ValueError("max_total_bytes must be positive")
        self.max_total_bytes = max_total_bytes
        self.evictions = 0
        self._sequence = 0
        self._lock = threading.RLock()
        self._sems: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._caches: weakref.WeakSet[SnapshotCache] = weakref.WeakSet()
        self.active_grabs = 0
        self.peak_active_grabs = 0
        self.queued_waiters = 0
        self.wait_events = 0
        self.grabs_started = 0
        self.grabs_succeeded = 0
        self.grabs_failed = 0

    def register_cache(self, cache: SnapshotCache) -> None:
        with self._lock:
            self._caches.add(cache)

    def _make_room(self, size: int) -> None:
        """Called under the shared lock. Only each local LRU can be oldest."""
        caches = list(self._caches)
        total = sum(c._total_bytes for c in caches)
        while total + size > self.max_total_bytes:
            victim = min(
                (c for c in caches if c._entries),
                key=lambda c: c._access[next(iter(c._entries))],
            )
            removed = victim._remove_entry(next(iter(victim._entries)))
            total -= removed.byte_size
            victim.stats.evictions += 1
            victim._sync_stats_sizes()
            self.evictions += 1

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with self._lock:
            sem = self._sems.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(self.max_concurrent_grabs)
                self._sems[loop] = sem
            return sem

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        sem = self._get_semaphore()
        waited = False
        if sem.locked():
            waited = True
            with self._lock:
                self.queued_waiters += 1
                self.wait_events += 1
        try:
            await sem.acquire()
        finally:
            if waited:
                with self._lock:
                    self.queued_waiters = max(0, self.queued_waiters - 1)
        with self._lock:
            self.active_grabs += 1
            if self.active_grabs > self.peak_active_grabs:
                self.peak_active_grabs = self.active_grabs
            self.grabs_started += 1
        try:
            yield
        finally:
            with self._lock:
                self.active_grabs = max(0, self.active_grabs - 1)
            sem.release()

    def record_result(self, *, succeeded: bool) -> None:
        with self._lock:
            if succeeded:
                self.grabs_succeeded += 1
            else:
                self.grabs_failed += 1

    def stats_dict(self) -> dict[str, int]:
        with self._lock:
            caches = list(self._caches)
            global_total_bytes = sum(c._total_bytes for c in caches)
            global_entry_count = sum(len(c._entries) for c in caches)
            return {
                "global_max_concurrent_grabs": self.max_concurrent_grabs,
                "global_active_grabs": self.active_grabs,
                "global_peak_active_grabs": self.peak_active_grabs,
                "global_queued_waiters": self.queued_waiters,
                "global_wait_events": self.wait_events,
                "global_grabs_started": self.grabs_started,
                "global_grabs_succeeded": self.grabs_succeeded,
                "global_grabs_failed": self.grabs_failed,
                "global_total_bytes": global_total_bytes,
                "global_max_total_bytes": self.max_total_bytes,
                "global_evictions": self.evictions,
                "global_entry_count": global_entry_count,
            }


_DEFAULT_GLOBAL_BUDGET = GlobalSnapshotBudget()


def get_default_snapshot_budget() -> GlobalSnapshotBudget:
    """Return the shared default process-wide snapshot concurrency budget."""
    return _DEFAULT_GLOBAL_BUDGET


class _InFlightGrab:
    def __init__(
        self, task: asyncio.Task[tuple[SnapshotEntry | None, str | None]]
    ) -> None:
        self.task = task


def _locked(method):
    """Serialize cache access across event loops, never across an await."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._budget._lock:
            return method(self, *args, **kwargs)

    return wrapped


class SnapshotCache:
    """In-memory per-camera snapshot cache with single-flight coalescing."""

    def __init__(
        self,
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_ttl_seconds: float = MAX_TTL_SECONDS,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        max_entry_bytes: int | None = None,
        global_budget: GlobalSnapshotBudget | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_ttl_seconds <= 0:
            raise ValueError("max_ttl_seconds must be positive")
        if ttl_seconds < 0 or ttl_seconds > max_ttl_seconds:
            raise ValueError(
                f"ttl_seconds must be within [0, {max_ttl_seconds}], got {ttl_seconds}"
            )
        if grace_seconds < 0:
            raise ValueError("grace_seconds must be non-negative")
        if max_total_bytes <= 0:
            raise ValueError("max_total_bytes must be positive")
        entry_cap = max_total_bytes if max_entry_bytes is None else max_entry_bytes
        if entry_cap <= 0 or entry_cap > max_total_bytes:
            raise ValueError("max_entry_bytes must be in (0, max_total_bytes]")

        self.ttl_seconds = float(ttl_seconds)
        self.max_ttl_seconds = float(max_ttl_seconds)
        self.grace_seconds = float(grace_seconds)
        self.max_total_bytes = int(max_total_bytes)
        self.max_entry_bytes = int(entry_cap)
        self._clock = clock

        self._entries: OrderedDict[str, SnapshotEntry] = OrderedDict()
        self._access: dict[str, int] = {}
        self._total_bytes = 0
        self._in_flight: dict[str, _InFlightGrab] = {}
        self._clear_generation = 0
        self._budget: GlobalSnapshotBudget = (
            _DEFAULT_GLOBAL_BUDGET if global_budget is None else global_budget
        )
        self._budget.register_cache(self)
        self.stats = CacheStats(_aggregate_provider=self._budget.stats_dict)

    def _touch(self, camera_id: str) -> None:
        self._entries.move_to_end(camera_id)
        self._budget._sequence += 1
        self._access[camera_id] = self._budget._sequence

    def _sync_stats_sizes(self) -> None:
        self.stats.total_bytes = self._total_bytes
        self.stats.entry_count = len(self._entries)

    def _remove_entry(self, camera_id: str) -> SnapshotEntry | None:
        removed = self._entries.pop(camera_id, None)
        if removed is not None:
            del self._access[camera_id]
            self._total_bytes -= removed.byte_size
        return removed

    def _evict_for(self, incoming_bytes: int, *, protect_id: str | None = None) -> None:
        while (
            self._total_bytes + incoming_bytes > self.max_total_bytes
            and self._entries
        ):
            oldest_key = next(iter(self._entries))
            if oldest_key == protect_id and len(self._entries) == 1:
                break
            if oldest_key == protect_id:
                self._touch(oldest_key)
                continue
            self._remove_entry(oldest_key)
            self.stats.evictions += 1

    def _build_entry(
        self,
        camera_id: str,
        data: bytes,
        *,
        content_type: str,
        source: str,
        width: int | None,
        height: int | None,
        fetched_at: float | None,
    ) -> SnapshotEntry:
        if width is None or height is None:
            dims = (
                parse_jpeg_dimensions(data) if content_type == "image/jpeg" else None
            )
            if dims is not None:
                width, height = dims
        timestamp = self._clock() if fetched_at is None else float(fetched_at)
        return SnapshotEntry(
            camera_id=camera_id,
            data=bytes(data),
            fetched_at=timestamp,
            content_type=content_type,
            width=width,
            height=height,
            source=source,
        )

    @_locked
    def _put_entry(
        self,
        camera_id: str,
        data: bytes,
        *,
        content_type: str = "image/jpeg",
        source: str = "p2p_live",
        width: int | None = None,
        height: int | None = None,
        fetched_at: float | None = None,
        require_jpeg: bool = True,
        allow_uncached_oversize: bool = False,
    ) -> SnapshotEntry | None:
        if not data:
            return None
        if require_jpeg and content_type == "image/jpeg" and not is_jpeg_magic(data):
            return None
        size = len(data)
        effective_cap = min(self.max_entry_bytes, self._budget.max_total_bytes)
        if size > effective_cap:
            self.stats.oversized_rejected += 1
            if allow_uncached_oversize:
                return self._build_entry(
                    camera_id,
                    data,
                    content_type=content_type,
                    source=source,
                    width=width,
                    height=height,
                    fetched_at=fetched_at,
                )
            return None

        entry = self._build_entry(
            camera_id,
            data,
            content_type=content_type,
            source=source,
            width=width,
            height=height,
            fetched_at=fetched_at,
        )
        self._remove_entry(camera_id)
        self._evict_for(entry.byte_size)
        self._budget._make_room(size)
        self._entries[camera_id] = entry
        self._touch(camera_id)
        self._total_bytes += entry.byte_size
        self._sync_stats_sizes()
        return entry

    def put(
        self,
        camera_id: str,
        data: bytes,
        *,
        content_type: str = "image/jpeg",
        source: str = "p2p_live",
        width: int | None = None,
        height: int | None = None,
        fetched_at: float | None = None,
        require_jpeg: bool = True,
    ) -> SnapshotEntry | None:
        """Store a valid snapshot entry, evicting LRU entries as needed."""
        return self._put_entry(
            camera_id,
            data,
            content_type=content_type,
            source=source,
            width=width,
            height=height,
            fetched_at=fetched_at,
            require_jpeg=require_jpeg,
            allow_uncached_oversize=False,
        )

    @_locked
    def invalidate(self, camera_id: str) -> bool:
        removed = self._remove_entry(camera_id)
        self._sync_stats_sizes()
        return removed is not None

    @_locked
    def clear(self) -> None:
        self._clear_generation += 1
        self._entries.clear()
        self._access.clear()
        self._total_bytes = 0
        self._sync_stats_sizes()

    @_locked
    def evict_expired(self) -> int:
        """Drop entries older than `grace_seconds`."""
        now = self._clock()
        stale_ids = [
            cam_id
            for cam_id, entry in self._entries.items()
            if (now - entry.fetched_at) > self.grace_seconds
        ]
        for cam_id in stale_ids:
            self._remove_entry(cam_id)
            self.stats.evictions += 1
        self._sync_stats_sizes()
        return len(stale_ids)

    @_locked
    def get_entry(self, camera_id: str) -> SnapshotEntry | None:
        entry = self._entries.get(camera_id)
        if entry is not None:
            self._touch(camera_id)
        return entry

    @_locked
    def get_cached(self, camera_id: str, *, allow_stale: bool = True) -> SnapshotResult:
        """Inspect cache without invoking any grabber or wake."""
        entry = self._entries.get(camera_id)
        if entry is None:
            return SnapshotResult(data=None, content_type=None, source="none")
        age = max(0.0, self._clock() - entry.fetched_at)
        if age < self.ttl_seconds:
            self._touch(camera_id)
            self.stats.hits += 1
            return SnapshotResult(
                data=entry.data,
                content_type=entry.content_type,
                source="cache_fresh",
                stale=False,
                age_seconds=age,
                width=entry.width,
                height=entry.height,
            )
        if allow_stale and age <= self.grace_seconds:
            self._touch(camera_id)
            self.stats.stale_hits += 1
            return SnapshotResult(
                data=entry.data,
                content_type=entry.content_type,
                source="cache_stale",
                stale=True,
                age_seconds=age,
                width=entry.width,
                height=entry.height,
            )
        return SnapshotResult(
            data=None, content_type=None, source="none", age_seconds=age
        )

    @_locked
    def _stale_fallback(self, camera_id: str, error: str | None) -> SnapshotResult:
        entry = self._entries.get(camera_id)
        if entry is not None:
            age = max(0.0, self._clock() - entry.fetched_at)
            if age <= self.grace_seconds:
                self._touch(camera_id)
                self.stats.stale_hits += 1
                return SnapshotResult(
                    data=entry.data,
                    content_type=entry.content_type,
                    source="cache_stale",
                    stale=True,
                    age_seconds=age,
                    width=entry.width,
                    height=entry.height,
                    error=error,
                )
        return SnapshotResult(data=None, content_type=None, source="none", error=error)

    async def get_or_fetch(
        self,
        camera_id: str,
        grabber: SnapshotGrabber | None,
        *,
        allow_grab: bool = True,
        require_jpeg: bool = True,
        source: str = "p2p_live",
        width: int | None = None,
        height: int | None = None,
    ) -> SnapshotResult:
        """Return fresh cache hit, coalesce concurrent grabs, or fall back to stale."""
        cached = self.get_cached(camera_id, allow_stale=False)
        if cached.data is not None:
            return cached

        if not allow_grab or grabber is None:
            return self._stale_fallback(camera_id, error=None)

        in_flight = self._in_flight.get(camera_id)
        is_waiter = in_flight is not None
        if in_flight is None:
            self.stats.misses += 1
            self.stats.grabs_started += 1

            grab_clear_gen = self._clear_generation

            async def _run_grab() -> tuple[SnapshotEntry | None, str | None]:
                try:
                    async with self._budget.acquire():
                        if self._clear_generation != grab_clear_gen:
                            return None, "cache cleared"
                        raw = await grabber()
                        if self._clear_generation != grab_clear_gen:
                            return None, "cache cleared"
                        if not raw:
                            self.stats.grabs_failed += 1
                            self._budget.record_result(succeeded=False)
                            return None, "empty snapshot"
                        if require_jpeg and not is_jpeg_magic(raw):
                            self.stats.grabs_failed += 1
                            self._budget.record_result(succeeded=False)
                            return None, "invalid jpeg magic"
                        entry = self._put_entry(
                            camera_id,
                            raw,
                            content_type="image/jpeg",
                            source=source,
                            width=width,
                            height=height,
                            require_jpeg=require_jpeg,
                            allow_uncached_oversize=True,
                        )
                        if entry is None:
                            self.stats.grabs_failed += 1
                            self._budget.record_result(succeeded=False)
                            return None, "snapshot rejected by cache cap"
                        self.stats.grabs_succeeded += 1
                        self._budget.record_result(succeeded=True)
                        return entry, None
                except Exception as exc:  # noqa: BLE001
                    self.stats.grabs_failed += 1
                    self._budget.record_result(succeeded=False)
                    return None, f"{type(exc).__name__}: {exc}"
                finally:
                    self._in_flight.pop(camera_id, None)

            task = asyncio.create_task(_run_grab())
            in_flight = _InFlightGrab(task)
            self._in_flight[camera_id] = in_flight
        else:
            self.stats.coalesced_waiters += 1

        entry, error = await asyncio.shield(in_flight.task)
        if entry is not None:
            age = max(0.0, self._clock() - entry.fetched_at)
            return SnapshotResult(
                data=entry.data,
                content_type=entry.content_type,
                source="live",
                stale=False,
                age_seconds=age,
                width=entry.width,
                height=entry.height,
                coalesced=is_waiter,
            )

        fallback = self._stale_fallback(camera_id, error=error)
        if is_waiter:
            return SnapshotResult(
                data=fallback.data,
                content_type=fallback.content_type,
                source=fallback.source,
                stale=fallback.stale,
                age_seconds=fallback.age_seconds,
                width=fallback.width,
                height=fallback.height,
                coalesced=True,
                error=fallback.error,
            )
        return fallback

    async def resolve_for_state(
        self,
        camera_id: str,
        power_state: CameraPowerState,
        grabber: SnapshotGrabber | None = None,
        *,
        allow_wake: bool = False,
        serve_stale_when_sleeping: bool = True,
        placeholder_width: int = DEFAULT_PLACEHOLDER_WIDTH,
        placeholder_height: int = DEFAULT_PLACEHOLDER_HEIGHT,
    ) -> SnapshotResult:
        """Apply snapshot serving policy without waking on passive refreshes."""
        if power_state == CameraPowerState.AWAKE:
            return await self.get_or_fetch(camera_id, grabber, allow_grab=True)

        if power_state == CameraPowerState.WAKING:
            self.stats.placeholders_served += 1
            png = render_placeholder_png(
                "waking", width=placeholder_width, height=placeholder_height
            )
            return SnapshotResult(
                data=png,
                content_type="image/png",
                source="placeholder_waking",
                width=placeholder_width,
                height=placeholder_height,
            )

        if power_state in SLEEPING_STATES:
            if allow_wake and grabber is not None:
                return await self.get_or_fetch(camera_id, grabber, allow_grab=True)
            cached = self.get_cached(camera_id, allow_stale=serve_stale_when_sleeping)
            if cached.data is not None:
                return cached
            self.stats.placeholders_served += 1
            png = render_placeholder_png(
                "sleeping", width=placeholder_width, height=placeholder_height
            )
            return SnapshotResult(
                data=png,
                content_type="image/png",
                source="placeholder_sleeping",
                width=placeholder_width,
                height=placeholder_height,
            )

        if power_state in UNREACHABLE_STATES:
            cached = self.get_cached(camera_id, allow_stale=serve_stale_when_sleeping)
            if cached.data is not None:
                return cached
            return SnapshotResult(data=None, content_type=None, source="none")

        cached = self.get_cached(camera_id, allow_stale=serve_stale_when_sleeping)
        if cached.data is not None:
            return cached
        self.stats.placeholders_served += 1
        png = render_placeholder_png(
            "sleeping", width=placeholder_width, height=placeholder_height
        )
        return SnapshotResult(
            data=png,
            content_type="image/png",
            source="placeholder_sleeping",
            width=placeholder_width,
            height=placeholder_height,
        )
