"""Share one P2P channel-1 session between the lenses of a dual-lens camera.

Battery dual-lens cameras have no RTSP and interleave the frames of both sensors on P2P channel 1; the 32-byte
frame header says which sensor each frame comes from. The hub owns the only
session and hands every lens just its own frames.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable

from .livestream import PreambleCache
from .session import MediaFrame, OkamError

_LOGGER = logging.getLogger(__name__)

OPEN_TIMEOUT = 15.0
JOIN_TIMEOUT = 5.0
QUEUE_MAX_FRAMES = 240
SNAPSHOT_REUSE_SECONDS = 10.0
_SECONDARY_MARKERS = {0x84: 1, 0x85: 2, 0x86: 3}


def lens_of(frame: MediaFrame) -> int:
    """Return the sensor index (0 = first lens) a media frame belongs to."""
    lens = _SECONDARY_MARKERS.get(frame.stream_marker)
    if lens is not None:
        return lens
    if frame.stream_marker == 0x82:
        # Dual-sensor main: the index byte carries another value here.
        return 0
    return frame.sensor_idx if 0 < frame.sensor_idx < 4 else 0


class _Run:
    """One opened camera session, owned by its own reader thread."""

    def __init__(self, hub: LensHub) -> None:
        self.hub = hub
        self.cond = threading.Condition()
        self.queues: dict[LensSource, deque[MediaFrame]] = {}
        self.preambles: dict[int, PreambleCache] = {}
        self.ready = False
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
            source.open_and_start()
            with self.cond:
                self.ready = True
                self.cond.notify_all()
            while not self.stop.is_set():
                frame = source.read_media_frame(timeout=0.25)
                if frame is not None and not frame.is_audio and frame.payload:
                    self._dispatch(frame)
        except (OkamError, OSError, ValueError) as err:
            self.error = err
            _LOGGER.debug("lens hub session ended: %s", type(err).__name__)
        finally:
            try:
                if source is not None:
                    source.stop_and_close()
            finally:
                with self.cond:
                    self.done = True
                    self.cond.notify_all()

    def _dispatch(self, frame: MediaFrame) -> None:
        lens = lens_of(frame)
        with self.cond:
            self.hub.frames_seen[
                f"marker={frame.stream_marker:#04x} index={frame.sensor_idx} lens={lens}"
            ] += 1
            preamble = self.preambles.setdefault(lens, PreambleCache())
            preamble.feed_frame(frame.payload, frame_type_hint=frame.frame_type)
            if preamble.is_keyframe_ready:
                self.hub.bundles[lens] = (
                    time.monotonic(),
                    preamble.preamble_bytes(),
                    preamble.codec or "h264",
                )
            for consumer, queue in self.queues.items():
                if consumer.lens == lens:
                    if len(queue) >= QUEUE_MAX_FRAMES:
                        queue.popleft()
                    queue.append(frame)
            self.cond.notify_all()


class LensSource:
    """`MediaSource` of a single lens, backed by the shared session."""

    def __init__(self, hub: LensHub, lens: int) -> None:
        self.hub = hub
        self.lens = lens
        self._run: _Run | None = None

    @property
    def transport_uid(self) -> str:
        return self.hub.transport_uid

    def open_and_start(self) -> None:
        run, joined = self.hub.attach(self)
        try:
            self._wait_ready(run)
        except OkamError:
            self.hub.detach(self, run)
            if not joined or not run.done:
                raise
            # The session another lens was opening failed; try once on our own.
            run, _joined = self.hub.attach(self)
            try:
                self._wait_ready(run)
            except OkamError:
                self.hub.detach(self, run)
                raise
        self._run = run

    @staticmethod
    def _wait_ready(run: _Run) -> None:
        deadline = time.monotonic() + OPEN_TIMEOUT
        with run.cond:
            while not run.ready and not run.done:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OkamError("shared live-view session did not open in time")
                run.cond.wait(remaining)
            if run.done and not run.ready:
                detail = (
                    str(run.error)
                    if isinstance(run.error, OkamError)
                    else type(run.error).__name__
                )
                raise OkamError(f"shared live-view session failed: {detail}") from run.error

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        run = self._run
        if run is None:
            return None
        with run.cond:
            queue = run.queues.get(self)
            if queue is None:
                return None
            if not queue and not run.done:
                run.cond.wait(max(0.0, timeout))
            if queue:
                return queue.popleft()
            if run.done:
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
        self, source_factory: Callable[[], object], *, transport_uid: str = ""
    ) -> None:
        self.source_factory = source_factory
        self.transport_uid = transport_uid
        self.managers: dict[int, object] = {}
        self.servers: dict[int, object] = {}
        self.frames_seen: Counter[str] = Counter()
        self.bundles: dict[int, tuple[float, bytes, str]] = {}
        self._lock = threading.Lock()
        self._run: _Run | None = None

    def source(self, lens: int) -> LensSource:
        return LensSource(self, lens)

    def attach(self, consumer: LensSource) -> tuple[_Run, bool]:
        """Register a consumer; the flag tells whether it joined a running session."""
        with self._lock:
            run = self._run
            if run is not None and (run.done or run.stop.is_set()):
                # Never open a second session while the old one is closing.
                run.thread.join(JOIN_TIMEOUT)
                if run.thread.is_alive():
                    raise OkamError("previous live-view session is still closing")
                run = None
            joined = run is not None
            if run is None:
                run = _Run(self)
                self._run = run
                run.queues[consumer] = deque()
                run.thread.start()
            else:
                with run.cond:
                    run.queues[consumer] = deque()
            return run, joined

    def detach(self, consumer: LensSource, run: _Run) -> None:
        with self._lock:
            with run.cond:
                run.queues.pop(consumer, None)
                last = not run.queues
            if last:
                run.stop.set()

    def grab(self, lens: int, timeout: float) -> tuple[bytes, str]:
        """Return the newest keyframe bundle of one lens, opening a session if needed."""
        deadline = time.monotonic() + timeout
        asked_at = time.monotonic()
        recent = self.bundles.get(lens)
        if recent and asked_at - recent[0] < SNAPSHOT_REUSE_SECONDS:
            return recent[1], recent[2]
        consumer = LensSource(self, lens)
        try:
            consumer.open_and_start()
            while time.monotonic() < deadline:
                consumer.read_media_frame(timeout=0.2)
                found = self.bundles.get(lens)
                if found and found[0] >= asked_at:
                    return found[1], found[2]
        finally:
            consumer.stop_and_close()
        raise OkamError("timed out waiting for a keyframe of this lens")

    # -- the parts of LiveViewSessionManager used by coordinator/diagnostics --

    @property
    def is_streaming(self) -> bool:
        return any(m.is_streaming for m in tuple(self.managers.values()))

    @property
    def is_acquiring(self) -> bool:
        """Whether live view of any lens is waking the camera or opening the session."""
        return any(s.is_acquiring for s in tuple(self.servers.values()))

    def teardown_now(self) -> None:
        for manager in tuple(self.managers.values()):
            manager.teardown_now()

    def stats(self) -> LensHub:
        return self

    def as_diagnostics_dict(self) -> dict[str, object]:
        return {
            "frames_by_lens": dict(self.frames_seen),
            "lenses": {
                str(lens): manager.stats().as_diagnostics_dict()
                for lens, manager in tuple(self.managers.items())
            },
        }
