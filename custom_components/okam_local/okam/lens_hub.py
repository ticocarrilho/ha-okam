"""Share one P2P channel-1 session between the lenses of a dual-lens camera.

Battery dual-lens cameras have no RTSP and interleave the frames of both sensors on P2P channel 1; the 32-byte
frame header says which sensor each frame comes from. The hub owns the only
session and hands every lens just its own frames.
"""

from __future__ import annotations

import inspect
import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable

from .livestream import PreambleCache, classify_nal_codec
from .liveview_proxy import OkamSessionMediaSource
from .session import MEDIA_QUEUE_MAX_BYTES, MediaFrame, OkamError

_LOGGER = logging.getLogger(__name__)

OPEN_TIMEOUT = 15.0
JOIN_TIMEOUT = 5.0
QUEUE_MAX_FRAMES = 240
QUEUE_MAX_BYTES = MEDIA_QUEUE_MAX_BYTES
MAX_FRAMES_SEEN_KEYS = 32
SNAPSHOT_REUSE_SECONDS = 10.0
_SECONDARY_MARKERS = {0x84: 1, 0x85: 2, 0x86: 3}
_MARKER_BY_LENS = {0: 0x81, 1: 0x84, 2: 0x85, 3: 0x86}


def lens_of(frame: MediaFrame) -> int | None:
    """Return the sensor index (0 = first lens) a frame belongs to, or None if unknown."""
    lens = _SECONDARY_MARKERS.get(frame.stream_marker)
    if lens is not None:
        return lens
    if frame.stream_marker == 0x82:
        # Dual-sensor main: the index byte carries another value here.
        return 0
    if frame.stream_marker == 0x81 and 0 <= frame.sensor_idx < 4:
        return frame.sensor_idx
    return None


def _source_accepts_stop_event(source: object) -> bool:
    if isinstance(source, OkamSessionMediaSource) or getattr(
        source, "accepts_stop_event", False
    ):
        return True
    opener = getattr(source, "open_and_start", None)
    if opener is None:
        return False
    try:
        params = inspect.signature(opener).parameters
    except (TypeError, ValueError):
        return False
    param = params.get("stop_event")
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def _open_source(source: object, stop_event: threading.Event) -> None:
    if _source_accepts_stop_event(source):
        source.open_and_start(stop_event=stop_event)  # type: ignore[attr-defined]
    else:
        source.open_and_start()  # type: ignore[attr-defined]


class _TrackingPreambleCache(PreambleCache):
    """PreambleCache that tracks when IDRs and parameter sets actually arrive."""

    def __init__(self) -> None:
        super().__init__()
        self.idr_seq = 0
        self.param_seq = 0
        self.last_idr_at: float | None = None

    def _record_unit(
        self, unit: bytes, hdr_offset: int, *, frame_type_hint: int | None = None
    ) -> None:
        if len(unit) > self.max_bytes:
            return
        detected, kind = classify_nal_codec(
            unit, hdr_offset, frame_type_hint=frame_type_hint
        )
        if detected is None or kind is None:
            return
        accepted = (
            self.codec is None
            or detected == self.codec
            or kind in ("vps", "sps", "pps")
        )
        super()._record_unit(unit, hdr_offset, frame_type_hint=frame_type_hint)
        if accepted:
            if kind == "idr":
                self.idr_seq += 1
            elif kind in ("vps", "sps", "pps"):
                self.param_seq += 1


class _ConsumerQueue:
    """Bounded per-consumer frame queue enforcing both frame and byte caps."""

    def __init__(
        self,
        *,
        max_frames: int = QUEUE_MAX_FRAMES,
        max_bytes: int = QUEUE_MAX_BYTES,
    ) -> None:
        self.max_frames = max_frames
        self.max_bytes = max_bytes
        self.frames: deque[MediaFrame] = deque()
        self.queued_bytes = 0
        self.dropped_frames = 0
        self.dropped_bytes = 0

    def push(self, frame: MediaFrame) -> tuple[int, int]:
        size = len(frame.payload)
        if size > self.max_bytes:
            self.dropped_frames += 1
            self.dropped_bytes += size
            return 1, size
        dropped_frames = 0
        dropped_bytes = 0
        while self.frames and (
            len(self.frames) >= self.max_frames
            or self.queued_bytes + size > self.max_bytes
        ):
            old = self.frames.popleft()
            old_size = len(old.payload)
            self.queued_bytes -= old_size
            self.dropped_frames += 1
            self.dropped_bytes += old_size
            dropped_frames += 1
            dropped_bytes += old_size
        self.frames.append(frame)
        self.queued_bytes += size
        return dropped_frames, dropped_bytes

    def popleft(self) -> MediaFrame:
        frame = self.frames.popleft()
        self.queued_bytes -= len(frame.payload)
        return frame

    def __bool__(self) -> bool:
        return bool(self.frames)


class _Run:
    """One opened camera session, owned by its own reader thread."""

    def __init__(self, hub: LensHub) -> None:
        self.hub = hub
        self.cond = threading.Condition()
        self.queues: dict[LensSource, _ConsumerQueue] = {}
        self.preambles: dict[int, _TrackingPreambleCache] = {}
        self.ready = False
        self.closing = False
        self.done = False
        self.error: Exception | None = None
        self.stop = threading.Event()
        self.thread = threading.Thread(
            target=self._loop, name="okam-lens-hub", daemon=True
        )

    def _loop(self) -> None:
        source = None
        try:
            source = self.hub.source_factory()
            _open_source(source, self.stop)
            with self.cond:
                if self.stop.is_set() or self.closing:
                    self.closing = True
                    self.cond.notify_all()
                    return
                self.ready = True
                self.cond.notify_all()
            while not self.stop.is_set():
                frame = source.read_media_frame(timeout=0.25)
                if frame is not None and not frame.is_audio and frame.payload:
                    self._dispatch(frame)
        except Exception as err:  # noqa: BLE001 - record and surface to waiters
            with self.cond:
                self.error = err
                self.closing = True
                self.stop.set()
                self.cond.notify_all()
            _LOGGER.debug("lens hub session ended: %s", type(err).__name__)
        finally:
            with self.cond:
                self.closing = True
                self.stop.set()
                self.cond.notify_all()
            try:
                if source is not None:
                    source.stop_and_close()
            finally:
                with self.cond:
                    self.done = True
                    self.cond.notify_all()

    def _dispatch(self, frame: MediaFrame) -> None:
        lens = lens_of(frame)
        if lens is None:
            self.hub.record_unknown_frame()
            return
        self.hub.record_frame(
            f"marker={frame.stream_marker:#04x} index={frame.sensor_idx} lens={lens}"
        )
        dropped_frames = 0
        dropped_bytes = 0
        with self.cond:
            preamble = self.preambles.get(lens)
            if preamble is None:
                preamble = _TrackingPreambleCache()
                self.preambles[lens] = preamble
            prev_idr = preamble.idr_seq
            prev_param = preamble.param_seq
            preamble.feed_frame(frame.payload, frame_type_hint=frame.frame_type)
            if preamble.idr_seq != prev_idr:
                preamble.last_idr_at = time.monotonic()
            bundle_update: tuple[float, bytes, str] | None = None
            if (
                (preamble.idr_seq != prev_idr or preamble.param_seq != prev_param)
                and preamble.is_keyframe_ready
                and preamble.last_idr_at is not None
            ):
                data = preamble.preamble_bytes()
                if data:
                    bundle_update = (
                        preamble.last_idr_at,
                        data,
                        preamble.codec or "h264",
                    )
            for consumer, queue in self.queues.items():
                if consumer.lens == lens:
                    df, db = queue.push(frame)
                    dropped_frames += df
                    dropped_bytes += db
            if bundle_update is not None or dropped_frames:
                self.hub.record_dispatch_updates(
                    lens,
                    bundle_update,
                    dropped_frames,
                    dropped_bytes,
                )
            self.cond.notify_all()


class LensSource:
    """`MediaSource` of a single lens, backed by the shared session."""

    accepts_stop_event = True

    def __init__(self, hub: LensHub, lens: int) -> None:
        self.hub = hub
        self.lens = lens
        self._run: _Run | None = None

    @property
    def transport_uid(self) -> str:
        return self.hub.transport_uid

    def open_and_start(
        self,
        stop_event: threading.Event | None = None,
        *,
        allow_retry: bool = True,
        deadline: float | None = None,
    ) -> None:
        if stop_event is not None and stop_event.is_set():
            return
        run, joined = self.hub.attach(self)
        try:
            self._wait_ready(run, deadline=deadline, stop_event=stop_event)
        except OkamError:
            self.hub.detach(self, run)
            if (
                not allow_retry
                or not joined
                or self.hub.is_closed
                or (stop_event is not None and stop_event.is_set())
            ):
                raise
            with run.cond:
                dying = run.done or run.closing or run.stop.is_set()
            if not dying:
                raise
            # The session another lens was opening failed or closed; try once on our own.
            run, _joined = self.hub.attach(self)
            try:
                self._wait_ready(run, deadline=deadline, stop_event=stop_event)
            except OkamError:
                self.hub.detach(self, run)
                raise
        if stop_event is not None and stop_event.is_set():
            self.hub.detach(self, run)
            return
        self._run = run

    @staticmethod
    def _wait_ready(
        run: _Run,
        *,
        deadline: float | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        limit = time.monotonic() + OPEN_TIMEOUT
        if deadline is not None:
            limit = min(limit, deadline)
        with run.cond:
            while (
                not run.ready
                and not run.done
                and not run.closing
                and not run.stop.is_set()
            ):
                if stop_event is not None and stop_event.is_set():
                    return
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    raise OkamError("shared live-view session did not open in time")
                wait_for = min(remaining, 0.05) if stop_event is not None else remaining
                run.cond.wait(wait_for)
            if stop_event is not None and stop_event.is_set():
                return
            if run.done or run.closing or run.stop.is_set():
                if run.error is None:
                    raise OkamError("shared live-view session closed")
                detail = (
                    str(run.error)
                    if isinstance(run.error, OkamError)
                    else type(run.error).__name__
                )
                raise OkamError(
                    f"shared live-view session failed: {detail}"
                ) from run.error

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        run = self._run
        if run is None:
            return None
        with run.cond:
            queue = run.queues.get(self)
            if queue is None:
                return None
            if (
                not queue
                and not run.done
                and not run.closing
                and not run.stop.is_set()
            ):
                run.cond.wait(max(0.0, timeout))
            if queue:
                return queue.popleft()
            if run.done or run.closing or run.stop.is_set():
                raise OkamError("shared live-view session closed")
        return None

    def stop_and_close(self) -> None:
        run = self._run
        self._run = None
        if run is not None:
            self.hub.detach(self, run)


class LensHub:
    """Reference-counted owner of the one session shared by all lenses."""

    def __init__(
        self,
        source_factory: Callable[[], object],
        *,
        transport_uid: str = "",
        queue_max_frames: int = QUEUE_MAX_FRAMES,
        queue_max_bytes: int = QUEUE_MAX_BYTES,
    ) -> None:
        self.source_factory = source_factory
        self.transport_uid = transport_uid
        self._queue_max_frames = queue_max_frames
        self._queue_max_bytes = queue_max_bytes
        self.managers: dict[int, object] = {}
        self.servers: dict[int, object] = {}
        self.frames_seen: Counter[str] = Counter()
        self.frames_seen_overflow = 0
        self.unknown_frames_dropped = 0
        self.queue_dropped_frames = 0
        self.queue_dropped_bytes = 0
        self.bundles: dict[int, tuple[float, bytes, str]] = {}
        # Lock order: _lock -> run.cond -> _stats_lock (_stats_lock is always a leaf).
        self._lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._run: _Run | None = None
        self._closed = False
        self._entities: set[int] = set()

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def register_entity(self, lens: int) -> None:
        with self._lock:
            self._entities.add(lens)

    def unregister_entity(self, lens: int) -> bool:
        """Remove an entity registration; return True when no entities or live resources remain."""
        with self._lock:
            self._entities.discard(lens)
            return not self._entities and not self.managers and not self.servers

    def record_frame(self, key: str) -> None:
        with self._stats_lock:
            if key in self.frames_seen or len(self.frames_seen) < MAX_FRAMES_SEEN_KEYS:
                self.frames_seen[key] += 1
            else:
                self.frames_seen_overflow += 1

    def record_unknown_frame(self) -> None:
        with self._stats_lock:
            self.unknown_frames_dropped += 1

    def record_dispatch_updates(
        self,
        lens: int,
        bundle_update: tuple[float, bytes, str] | None,
        dropped_frames: int,
        dropped_bytes: int,
    ) -> None:
        with self._stats_lock:
            if bundle_update is not None:
                self.bundles[lens] = bundle_update
            if dropped_frames:
                self.queue_dropped_frames += dropped_frames
                self.queue_dropped_bytes += dropped_bytes

    def source(self, lens: int) -> LensSource:
        return LensSource(self, lens)

    def _new_queue(self) -> _ConsumerQueue:
        return _ConsumerQueue(
            max_frames=self._queue_max_frames,
            max_bytes=self._queue_max_bytes,
        )

    def _seed_consumer_locked(
        self, run: _Run, consumer: LensSource, queue: _ConsumerQueue
    ) -> None:
        preamble = run.preambles.get(consumer.lens)
        if preamble is None or not preamble.is_keyframe_ready:
            return
        data = preamble.preamble_bytes()
        if not data:
            return
        codec = preamble.codec or "h264"
        seed = MediaFrame(
            frame_type=0x10 if codec == "hevc" else 0,
            ts_ms=0,
            ts_sec=0,
            seq=0,
            length=len(data),
            stream_marker=_MARKER_BY_LENS.get(consumer.lens, 0x81),
            payload=data,
            sensor_idx=consumer.lens,
        )
        df, db = queue.push(seed)
        if df:
            self.record_dispatch_updates(consumer.lens, None, df, db)

    def attach(self, consumer: LensSource) -> tuple[_Run, bool]:
        """Register a consumer; the flag tells whether it joined a running session."""
        while True:
            with self._lock:
                if self._closed:
                    raise OkamError("shared live-view session is closed")
                run = self._run
                if run is not None:
                    with run.cond:
                        if not (run.done or run.closing or run.stop.is_set()):
                            queue = self._new_queue()
                            self._seed_consumer_locked(run, consumer, queue)
                            run.queues[consumer] = queue
                            return run, True
                else:
                    run = _Run(self)
                    self._run = run
                    run.queues[consumer] = self._new_queue()
                    run.thread.start()
                    return run, False
            # Release self._lock before joining a dying run thread.
            if run.thread is not threading.current_thread():
                run.thread.join(JOIN_TIMEOUT)
            if run.thread.is_alive():
                raise OkamError("previous live-view session is still closing")
            with self._lock:
                if self._run is run:
                    self._run = None

    def detach(self, consumer: LensSource, run: _Run) -> None:
        with self._lock:
            with run.cond:
                run.queues.pop(consumer, None)
                last = not run.queues
                if last:
                    run.closing = True
                    run.stop.set()
                    run.cond.notify_all()

    def _get_bundle(self, lens: int) -> tuple[float, bytes, str] | None:
        with self._stats_lock:
            return self.bundles.get(lens)

    def grab(self, lens: int, timeout: float) -> tuple[bytes, str]:
        """Return the newest keyframe bundle of one lens, opening a session if needed."""
        if self.is_closed:
            raise OkamError("shared live-view session is closed")
        asked_at = time.monotonic()
        deadline = asked_at + max(0.0, timeout)
        recent = self._get_bundle(lens)
        if recent and asked_at - recent[0] < SNAPSHOT_REUSE_SECONDS:
            return recent[1], recent[2]
        consumer = LensSource(self, lens)
        try:
            try:
                consumer.open_and_start(allow_retry=False, deadline=deadline)
            except OkamError:
                if self.is_closed:
                    raise OkamError("shared live-view session is closed")
                found = self._get_bundle(lens)
                if found and found[0] >= asked_at:
                    return found[1], found[2]
                raise
            while True:
                if self.is_closed:
                    raise OkamError("shared live-view session is closed")
                found = self._get_bundle(lens)
                if found and found[0] >= asked_at:
                    return found[1], found[2]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    consumer.read_media_frame(timeout=min(0.2, remaining))
                except OkamError:
                    if self.is_closed:
                        raise OkamError("shared live-view session is closed")
                    found = self._get_bundle(lens)
                    if found and found[0] >= asked_at:
                        return found[1], found[2]
                    raise
        finally:
            consumer.stop_and_close()
        found = self._get_bundle(lens)
        if found and found[0] >= asked_at:
            return found[1], found[2]
        raise OkamError("timed out waiting for a keyframe of this lens")

    # -- the parts of LiveViewSessionManager used by coordinator/diagnostics --

    @property
    def is_streaming(self) -> bool:
        with self._lock:
            managers = tuple(self.managers.values())
        return any(m.is_streaming for m in managers)

    @property
    def is_acquiring(self) -> bool:
        """Whether live view of any lens is waking the camera or opening the session."""
        with self._lock:
            servers = tuple(self.servers.values())
        return any(s.is_acquiring for s in servers)

    def other_lens_streaming(self, lens: int) -> bool:
        """Whether another lens registered on this hub is currently streaming."""
        with self._lock:
            managers = tuple(self.managers.items())
        return any(other != lens and m.is_streaming for other, m in managers)

    def teardown_now(self) -> None:
        with self._lock:
            self._closed = True
            managers = tuple(self.managers.values())
            run = self._run
            if run is not None:
                with run.cond:
                    run.closing = True
                    run.stop.set()
                    run.cond.notify_all()
        for manager in managers:
            manager.teardown_now()
        if run is not None:
            with run.cond:
                run.closing = True
                run.stop.set()
                run.cond.notify_all()
            if run.thread is not threading.current_thread():
                run.thread.join(JOIN_TIMEOUT)

    def stats(self) -> LensHub:
        return self

    def as_diagnostics_dict(self) -> dict[str, object]:
        with self._lock:
            managers = tuple(self.managers.items())
        with self._stats_lock:
            frames_seen = dict(self.frames_seen)
            frames_seen_overflow = self.frames_seen_overflow
            unknown_frames_dropped = self.unknown_frames_dropped
            queue_dropped_frames = self.queue_dropped_frames
            queue_dropped_bytes = self.queue_dropped_bytes
        return {
            "frames_by_lens": frames_seen,
            "frames_seen_overflow": frames_seen_overflow,
            "unknown_frames_dropped": unknown_frames_dropped,
            "queue_dropped_frames": queue_dropped_frames,
            "queue_dropped_bytes": queue_dropped_bytes,
            "lenses": {
                str(lens): manager.stats().as_diagnostics_dict()
                for lens, manager in managers
            },
        }
