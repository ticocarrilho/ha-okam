"""Loopback HTTP MPEG-TS live-view proxy for no-RTSP classic PPPP cameras.

Session ownership model:
- Each active stream generation uses ONE dedicated `OkamSession` owned
  exclusively by a single pump thread (never `coordinator._session`, never
  holding `coordinator._lock`).
- All concurrent HTTP clients share ONE `ffmpeg -c:v copy -f mpegts` subprocess
  fanning out via per-client bounded queues (drop-oldest).
- `stream_source()` is strictly lazy: no P2P session opens until the first
  authorized GET arrives at `http://okam:<token>@127.0.0.1:<ephemeral>/stream/live.ts`.
- One token is generated per `LoopbackLiveViewServer` lifetime via
  `secrets.token_urlsafe(32)`, checked in constant time with
  `hmac.compare_digest()`, kept stable across idle teardowns and internal pump
  restarts (because Home Assistant caches `Stream.source`), cleared only when
  the server closes, and never logged or exported in diagnostics. HTTP Basic
  Auth allows Home Assistant's `stream` credential redactor to mask the token
  in logs automatically.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import logging
import secrets
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

from .commands import OkamClient
from .livestream import (
    DEFAULT_FFMPEG_KILL_TIMEOUT,
    DEFAULT_FFMPEG_TERM_TIMEOUT,
    DEFAULT_LIVESTREAM_SUBSTREAM,
    FfmpegMissingError,
    Hlp2pUnsupportedError,
    PreambleCache,
    build_ffmpeg_mux_cmd,
    terminate_muxer,
)
from .session import Credentials, MediaFrame, OkamError, OkamSession, SessionConfig

_LOGGER = logging.getLogger(__name__)

DEFAULT_CLIENT_MAX_CHUNKS = 16
DEFAULT_CLIENT_MAX_BYTES = 512 * 1024
DEFAULT_IDLE_TIMEOUT = 20.0
# Retained for signature compatibility only; server-lifetime tokens do not expire.
DEFAULT_UNUSED_TOKEN_TTL = 0.0
DEFAULT_PREAMBLE_WAIT_TIMEOUT = 5.0
DEFAULT_VIDEO_INACTIVITY_TIMEOUT = 10.0
DEFAULT_CLIENT_WAIT_TIMEOUT = 0.5
DEFAULT_MAX_ACTIVE_VIEWERS = 8
DEFAULT_MAX_HTTP_CONNECTIONS = 16
MAX_ARCHIVED_CLIENT_STATS = 32
STREAM_READ_CHUNK = 16 * 1024
TS_PACKET_SIZE = 188
TS_SYNC_BYTE = 0x47
MAX_HTTP_HEADER_BYTES = 16 * 1024
MAX_HTTP_TARGET_BYTES = 512
HTTP_READ_TIMEOUT = 5.0
HTTP_WRITE_TIMEOUT = 5.0
STDERR_TAIL_MAX_BYTES = 4096
BASIC_AUTH_USER = "okam"
STREAM_PATH = "/stream/live.ts"
SLEEP_EXIT_REASONS = ("preamble_timeout", "video_inactivity_timeout")

_END = object()


# ---------------------------------------------------------------------------
# Injectable clock protocol for deterministic idle teardown tests
# ---------------------------------------------------------------------------


class TimerHandle(Protocol):
    def cancel(self) -> None: ...


class Clock(Protocol):
    def now(self) -> float: ...
    def schedule(self, delay: float, callback: Callable[[], None]) -> TimerHandle: ...


class _RealTimerHandle:
    def __init__(self, timer: threading.Timer) -> None:
        self._timer = timer

    def cancel(self) -> None:
        self._timer.cancel()


class RealClock:
    """Monotonic wall clock backed by `threading.Timer`."""

    def now(self) -> float:
        return time.monotonic()

    def schedule(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        timer = threading.Timer(max(0.0, delay), callback)
        timer.daemon = True
        timer.start()
        return _RealTimerHandle(timer)


# ---------------------------------------------------------------------------
# Media source protocol & single-owner dedicated OkamSession adapter
# ---------------------------------------------------------------------------


class MediaSource(Protocol):
    """Single-thread-owned channel-1 media source."""

    @property
    def transport_uid(self) -> str: ...

    def open_and_start(self) -> None: ...

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None: ...

    def stop_and_close(self) -> None: ...


class OkamSessionMediaSource:
    """Dedicated short-lived PPPP `OkamSession` owned solely by the pump thread."""

    def __init__(
        self,
        creds: Credentials,
        *,
        config: SessionConfig | None = None,
        substream: int = DEFAULT_LIVESTREAM_SUBSTREAM,
    ) -> None:
        self._creds = creds
        self._config = config or SessionConfig(
            discovery_timeout=3.0, request_timeout=3.0, grace_window=0.2, retries=1
        )
        self._substream = substream
        self._session: OkamSession | None = None
        self._client = OkamClient(creds)
        self._started = False

    @property
    def transport_uid(self) -> str:
        return self._creds.transport_uid

    def open_and_start(self, stop_event: threading.Event | None = None) -> None:
        if self._creds.transport_uid:
            raise Hlp2pUnsupportedError(
                "HLP2P channel-1 live view is not yet verified"
            )
        if stop_event is not None and stop_event.is_set():
            return
        session = OkamSession(self._creds, self._config)
        session.__enter__()
        self._session = session
        try:
            if stop_event is not None and stop_event.is_set():
                self.stop_and_close()
                return
            session.set_media_capture(True)
            self._client.start_livestream(session, substream=self._substream)
            self._started = True
        except Exception:
            self._started = False
            self.stop_and_close()
            raise

    def read_media_frame(self, timeout: float = 0.05) -> MediaFrame | None:
        if self._session is None:
            return None
        return self._session.read_media_frame(timeout=timeout)

    def stop_and_close(self) -> None:
        session = self._session
        started = self._started
        self._session = None
        self._started = False
        if session is None:
            return
        try:
            if started:
                try:
                    self._client.stop_livestream(session)
                except (OkamError, OSError) as err:
                    _LOGGER.debug("livestream stop failed during teardown: %s", err)
            try:
                session.set_media_capture(False)
            except (OkamError, OSError):
                pass
        finally:
            try:
                session.__exit__()
            except (OkamError, OSError) as err:
                _LOGGER.debug("livestream session close failed: %s", err)


# ---------------------------------------------------------------------------
# PAT/PMT extraction for late-joining MPEG-TS clients
# ---------------------------------------------------------------------------


def _parse_pmt_pid_from_pat(packet: bytes) -> int | None:
    """Return the first non-zero program PMT PID from a 188-byte PAT packet."""
    if len(packet) != TS_PACKET_SIZE or packet[0] != TS_SYNC_BYTE:
        return None
    if not (packet[1] & 0x40):  # payload_unit_start_indicator
        return None
    afc = (packet[3] >> 4) & 0x03
    if afc not in (1, 3):
        return None
    pos = 4
    if afc == 3:
        adapt_len = packet[pos]
        pos += 1 + adapt_len
        if pos >= TS_PACKET_SIZE:
            return None
    pointer = packet[pos]
    pos += 1 + pointer
    if pos + 8 > TS_PACKET_SIZE or packet[pos] != 0x00:  # table_id == PAT
        return None
    section_len = ((packet[pos + 1] & 0x0F) << 8) | packet[pos + 2]
    sec_end = min(TS_PACKET_SIZE, pos + 3 + section_len - 4)
    entry = pos + 8
    while entry + 4 <= sec_end:
        prog_num = (packet[entry] << 8) | packet[entry + 1]
        pid = ((packet[entry + 2] & 0x1F) << 8) | packet[entry + 3]
        if prog_num != 0 and pid != 0:
            return pid
        entry += 4
    return None


def extract_ts_headers(
    data: bytes, pat_pkt: bytes, pmt_pkt: bytes, pmt_pid: int | None
) -> tuple[bytes, bytes, int | None]:
    """Scan aligned 188-byte TS packets for PAT (0x0000) and PMT headers."""
    pos = 0
    n = len(data)
    while pos + TS_PACKET_SIZE <= n:
        if data[pos] != TS_SYNC_BYTE:
            nxt = data.find(bytes([TS_SYNC_BYTE]), pos + 1)
            if nxt < 0:
                break
            pos = nxt
            continue
        pkt = data[pos : pos + TS_PACKET_SIZE]
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == 0x0000:
            pat_pkt = pkt
            found_pmt = _parse_pmt_pid_from_pat(pkt)
            if found_pmt is not None:
                pmt_pid = found_pmt
        elif pmt_pid is not None and pid == pmt_pid:
            pmt_pkt = pkt
        pos += TS_PACKET_SIZE
    return pat_pkt, pmt_pkt, pmt_pid


# ---------------------------------------------------------------------------
# Per-client bounded queues & slow-client drop policy
# ---------------------------------------------------------------------------


@dataclass
class ClientStats:
    """Sanitized per-client delivery counters."""

    client_id: str
    enqueued_chunks: int = 0
    delivered_chunks: int = 0
    delivered_bytes: int = 0
    dropped_chunks: int = 0
    dropped_bytes: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "enqueued_chunks": self.enqueued_chunks,
            "delivered_chunks": self.delivered_chunks,
            "delivered_bytes": self.delivered_bytes,
            "dropped_chunks": self.dropped_chunks,
            "dropped_bytes": self.dropped_bytes,
        }


class ClientQueue:
    """Bounded per-client chunk/byte queue with drop-oldest backpressure."""

    def __init__(
        self,
        client_id: str,
        *,
        max_chunks: int = DEFAULT_CLIENT_MAX_CHUNKS,
        max_bytes: int = DEFAULT_CLIENT_MAX_BYTES,
    ) -> None:
        self.client_id = client_id
        self.max_chunks = max_chunks
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._items: list[bytes | object] = []
        self._queued_bytes = 0
        self._closed = False
        self._notify_cb: Callable[[], None] | None = None
        self.end_reason: str | None = None
        self.end_gen: int = 0
        self.stats = ClientStats(client_id=client_id)

    def set_notify_callback(self, callback: Callable[[], None] | None) -> None:
        """Register a non-blocking wakeup callback invoked on push or close."""
        with self._lock:
            self._notify_cb = callback
            should_fire = callback is not None and (bool(self._items) or self._closed)
        if should_fire and callback is not None:
            callback()

    def push(self, chunk: bytes) -> int:
        """Non-blocking push. Returns number of chunks dropped."""
        cb: Callable[[], None] | None
        with self._cond:
            if self._closed:
                return 0
            size = len(chunk)
            if size > self.max_bytes:
                self.stats.dropped_chunks += 1
                self.stats.dropped_bytes += size
                return 1
            dropped = 0
            while self._items and (
                len(self._items) >= self.max_chunks
                or self._queued_bytes + size > self.max_bytes
            ):
                old = self._items.pop(0)
                if isinstance(old, bytes):
                    self._queued_bytes -= len(old)
                    self.stats.dropped_chunks += 1
                    self.stats.dropped_bytes += len(old)
                    dropped += 1
            self._items.append(chunk)
            self._queued_bytes += size
            self.stats.enqueued_chunks += 1
            cb = self._notify_cb
            self._cond.notify_all()
        if cb is not None:
            cb()
        return dropped

    def get_nowait(self) -> bytes | object | None:
        """Pop the next chunk or `_END`, or return `None` if currently empty."""
        with self._lock:
            if not self._items:
                return _END if self._closed else None
            item = self._items.pop(0)
            if isinstance(item, bytes):
                self._queued_bytes -= len(item)
                self.stats.delivered_chunks += 1
                self.stats.delivered_bytes += len(item)
            return item

    def get(self, timeout: float = 0.5) -> bytes | object | None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._cond:
            while not self._items and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(timeout=remaining)
            if not self._items:
                return _END
            item = self._items.pop(0)
            if isinstance(item, bytes):
                self._queued_bytes -= len(item)
                self.stats.delivered_chunks += 1
                self.stats.delivered_bytes += len(item)
            return item

    def close(self) -> None:
        cb: Callable[[], None] | None
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._items.append(_END)
            cb = self._notify_cb
            self._cond.notify_all()
        if cb is not None:
            cb()

    def snapshot_stats(self) -> ClientStats:
        with self._lock:
            return ClientStats(
                client_id=self.stats.client_id,
                enqueued_chunks=self.stats.enqueued_chunks,
                delivered_chunks=self.stats.delivered_chunks,
                delivered_bytes=self.stats.delivered_bytes,
                dropped_chunks=self.stats.dropped_chunks,
                dropped_bytes=self.stats.dropped_bytes,
            )


class ViewerSubscription:
    """Refcounted viewer handle over a `ClientQueue`."""

    def __init__(
        self, manager: LiveViewSessionManager, client_queue: ClientQueue
    ) -> None:
        self._manager = manager
        self.queue = client_queue
        self._released = False

    def __iter__(self):
        while not self._released:
            item = self.queue.get(timeout=0.2)
            if item is None:
                continue
            if item is _END:
                return
            assert isinstance(item, bytes)
            yield item

    def close(self) -> None:
        if not self._released:
            self._released = True
            self.queue.set_notify_callback(None)
            self.queue.close()
            self._manager.release_viewer(self.queue.client_id)


# ---------------------------------------------------------------------------
# Refcounted live-view session manager (single P2P session + shared muxer)
# ---------------------------------------------------------------------------


@dataclass
class SessionStats:
    """Sanitized proxy counters (no tokens, URLs, IPs, or UIDs)."""

    active_generation: int
    active_viewers: int
    streaming: bool
    ffmpeg_available: bool
    codec: str | None
    preamble_ready: bool
    audio_frames_skipped: int
    video_frames_fed: int
    ts_bytes_out: int
    total_dropped_chunks: int
    total_dropped_bytes: int
    ffmpeg_restarts: int
    idle_teardowns: int
    last_error: str | None
    client_stats: dict[str, ClientStats] = field(default_factory=dict)

    def as_diagnostics_dict(self) -> dict[str, object]:
        """Return a token-free JSON-serializable summary for diagnostics."""
        return {
            "active_generation": self.active_generation,
            "active_viewers": self.active_viewers,
            "streaming": self.streaming,
            "ffmpeg_available": self.ffmpeg_available,
            "codec": self.codec,
            "preamble_ready": self.preamble_ready,
            "audio_frames_skipped": self.audio_frames_skipped,
            "video_frames_fed": self.video_frames_fed,
            "ts_bytes_out": self.ts_bytes_out,
            "total_dropped_chunks": self.total_dropped_chunks,
            "total_dropped_bytes": self.total_dropped_bytes,
            "ffmpeg_restarts": self.ffmpeg_restarts,
            "idle_teardowns": self.idle_teardowns,
            "last_error": self.last_error,
        }


PopenFactory = Callable[[list[str]], object]


def _default_popen(cmd: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        shell=False,
    )


class LiveViewSessionManager:
    """Single refcounted P2P ch1 -> preamble cache -> ffmpeg MPEG-TS fan-out."""

    def __init__(
        self,
        source_factory: Callable[[], MediaSource],
        *,
        transport_uid: str = "",
        ffmpeg_path: str | None = None,
        resolve_ffmpeg: bool = True,
        popen_factory: PopenFactory | None = None,
        clock: Clock | None = None,
        idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
        unused_token_ttl: float = DEFAULT_UNUSED_TOKEN_TTL,
        max_viewers: int = DEFAULT_MAX_ACTIVE_VIEWERS,
        client_max_chunks: int = DEFAULT_CLIENT_MAX_CHUNKS,
        client_max_bytes: int = DEFAULT_CLIENT_MAX_BYTES,
        preamble_wait_timeout: float = DEFAULT_PREAMBLE_WAIT_TIMEOUT,
        video_inactivity_timeout: float = DEFAULT_VIDEO_INACTIVITY_TIMEOUT,
        term_timeout: float = DEFAULT_FFMPEG_TERM_TIMEOUT,
        kill_timeout: float = DEFAULT_FFMPEG_KILL_TIMEOUT,
    ) -> None:
        self._source_factory = source_factory
        self._transport_uid = transport_uid
        if ffmpeg_path is not None:
            self._ffmpeg_path: str | None = ffmpeg_path or None
        elif resolve_ffmpeg:
            self._ffmpeg_path = shutil.which("ffmpeg")
        else:
            self._ffmpeg_path = None
        self._popen_factory: PopenFactory = popen_factory or _default_popen
        self._clock: Clock = clock or RealClock()
        self.idle_timeout = float(idle_timeout)
        self.unused_token_ttl = float(unused_token_ttl)
        self.max_viewers = max(1, int(max_viewers))
        self.client_max_chunks = int(client_max_chunks)
        self.client_max_bytes = int(client_max_bytes)
        self.preamble_wait_timeout = float(preamble_wait_timeout)
        self.video_inactivity_timeout = float(video_inactivity_timeout)
        self._term_timeout = float(term_timeout)
        self._kill_timeout = float(kill_timeout)

        self._lock = threading.RLock()
        self._generation = 0
        self._token: str | None = None
        self._subscribers: dict[str, ClientQueue] = {}
        self._archived_stats: OrderedDict[str, ClientStats] = OrderedDict()
        self._evicted_dropped_chunks = 0
        self._evicted_dropped_bytes = 0
        self._idle_timer: TimerHandle | None = None
        self._snapshot_holders = 0
        self._preamble = PreambleCache()
        self._pat_pkt = b""
        self._pmt_pkt = b""
        self._pmt_pid: int | None = None
        self._first_ts_header = b""
        self._muxer: object | None = None
        self._stop_event = threading.Event()
        self._pump_thread: threading.Thread | None = None
        self._out_thread: threading.Thread | None = None
        self._err_thread: threading.Thread | None = None
        self._streaming = False
        self._audio_skipped = 0
        self._video_fed = 0
        self._ts_bytes_out = 0
        self._ffmpeg_restarts = 0
        self._idle_teardowns = 0
        self._last_error: str | None = None
        self._stderr_tail = bytearray()
        self._warned_missing_ffmpeg = False

    def __repr__(self) -> str:
        # Never expose active generation token in repr or logs.
        with self._lock:
            return (
                f"<LiveViewSessionManager gen={self._generation} "
                f"streaming={self._streaming} viewers={len(self._subscribers)}>"
            )

    @property
    def is_streaming(self) -> bool:
        with self._lock:
            return self._streaming

    @property
    def ffmpeg_available(self) -> bool:
        return bool(self._ffmpeg_path)

    @property
    def is_full(self) -> bool:
        with self._lock:
            return len(self._subscribers) >= self.max_viewers

    def _assert_supported(self) -> None:
        if self._transport_uid:
            raise Hlp2pUnsupportedError(
                "HLP2P channel-1 live view is not yet verified"
            )
        if not self._ffmpeg_path:
            if not self._warned_missing_ffmpeg:
                self._warned_missing_ffmpeg = True
                _LOGGER.warning(
                    "Live view unavailable: ffmpeg binary was not found on PATH"
                )
            raise FfmpegMissingError("ffmpeg binary is required for live view")

    def _archive_client_stats_locked(self, client_id: str, stats: ClientStats) -> None:
        self._archived_stats.pop(client_id, None)
        self._archived_stats[client_id] = stats
        while len(self._archived_stats) > MAX_ARCHIVED_CLIENT_STATS:
            _old_id, evicted = self._archived_stats.popitem(last=False)
            self._evicted_dropped_chunks += evicted.dropped_chunks
            self._evicted_dropped_bytes += evicted.dropped_bytes

    def prepare_stream_token(self) -> tuple[int, str]:
        """Return `(generation, token)` for `stream_source()` without opening P2P.

        The token is generated once and stays stable across idle teardowns and
        internal pump restarts until `clear_token()` is called on server close.
        """
        with self._lock:
            self._assert_supported()
            if self._token is None:
                self._token = secrets.token_urlsafe(32)
            return self._generation, self._token

    def clear_token(self) -> None:
        """Invalidate the stable stream token (called only on server close)."""
        with self._lock:
            self._token = None

    def verify_token(self, token: str | None, generation: int | None = None) -> bool:
        """Constant-time check against the stable server-lifetime token.

        `generation` is accepted for compatibility only and is not part of URL
        validity so cached stream URLs stay valid across pump restarts.
        """
        del generation
        with self._lock:
            if not token or self._token is None:
                return False
            return hmac.compare_digest(token, self._token)

    def _cancel_idle_timer_locked(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle_timer_locked(self) -> None:
        self._cancel_idle_timer_locked()
        if self._subscribers or self._snapshot_holders > 0 or not self._streaming:
            return
        gen = self._generation
        self._idle_timer = self._clock.schedule(
            self.idle_timeout,
            lambda: self._teardown_if_idle(gen),
        )

    def _reset_ts_headers_locked(self) -> None:
        self._pat_pkt = b""
        self._pmt_pkt = b""
        self._pmt_pid = None
        self._first_ts_header = b""

    def _cached_join_header_locked(self) -> bytes:
        if self._pat_pkt and self._pmt_pkt:
            return self._pat_pkt + self._pmt_pkt
        if self._pat_pkt:
            return self._pat_pkt
        return self._first_ts_header

    def _ensure_started_locked(self, *, startup_timeout: float | None = None) -> None:
        self._assert_supported()
        self._cancel_idle_timer_locked()
        if self._streaming:
            return
        self._generation += 1
        if self._token is None:
            self._token = secrets.token_urlsafe(32)
        self._preamble.reset()
        self._reset_ts_headers_locked()
        self._stderr_tail.clear()
        self._last_error = None
        self._stop_event = threading.Event()
        self._streaming = True
        stop_ev = self._stop_event
        gen = self._generation
        effective_startup = (
            self.preamble_wait_timeout
            if startup_timeout is None
            else max(self.preamble_wait_timeout, float(startup_timeout))
        )
        self._pump_thread = threading.Thread(
            target=self._pump_loop,
            args=(gen, stop_ev, effective_startup),
            name=f"okam-liveview-pump-{gen}",
            daemon=True,
        )
        self._pump_thread.start()

    def _start_muxer_locked(self, codec: str, gen: int, stop_ev: threading.Event):
        assert self._ffmpeg_path is not None
        cmd = build_ffmpeg_mux_cmd(self._ffmpeg_path, codec)
        proc = self._popen_factory(cmd)
        self._muxer = proc
        self._ffmpeg_restarts += 1
        self._out_thread = threading.Thread(
            target=self._muxer_stdout_loop,
            args=(gen, proc, stop_ev),
            name=f"okam-liveview-out-{gen}",
            daemon=True,
        )
        self._out_thread.start()
        stderr = getattr(proc, "stderr", None)
        if stderr is not None:
            self._err_thread = threading.Thread(
                target=self._muxer_stderr_loop,
                args=(gen, stderr, stop_ev),
                name=f"okam-liveview-err-{gen}",
                daemon=True,
            )
            self._err_thread.start()
        return proc

    def _pump_loop(
        self,
        gen: int,
        stop_ev: threading.Event,
        startup_timeout: float | None = None,
    ) -> None:
        source: MediaSource | None = None
        muxer: object | None = None
        effective_startup = (
            self.preamble_wait_timeout
            if startup_timeout is None
            else max(0.0, float(startup_timeout))
        )
        startup_deadline = time.monotonic() + effective_startup
        last_video_at: float | None = None

        def _check_stop_or_deadline(now: float) -> bool:
            if stop_ev.is_set():
                return True
            if muxer is None:
                if now >= startup_deadline:
                    with self._lock:
                        if self._generation == gen and not stop_ev.is_set():
                            self._last_error = "preamble_timeout"
                    return True
                return False
            if muxer.poll() is not None:  # type: ignore[attr-defined]
                with self._lock:
                    if self._generation == gen and not stop_ev.is_set():
                        self._last_error = "muxer_exited"
                return True
            if (
                self.video_inactivity_timeout > 0
                and last_video_at is not None
                and (now - last_video_at) >= self.video_inactivity_timeout
            ):
                with self._lock:
                    if self._generation == gen and not stop_ev.is_set():
                        self._last_error = "video_inactivity_timeout"
                return True
            return False

        try:
            if stop_ev.is_set():
                return
            source = self._source_factory()
            if source.transport_uid:
                raise Hlp2pUnsupportedError(
                    "HLP2P channel-1 live view is not yet verified"
                )
            if isinstance(source, OkamSessionMediaSource) or getattr(
                source, "accepts_stop_event", False
            ):
                source.open_and_start(stop_event=stop_ev)
            else:
                source.open_and_start()
            while not stop_ev.is_set():
                now = time.monotonic()
                if _check_stop_or_deadline(now):
                    break
                if muxer is None:
                    remaining = startup_deadline - now
                    read_timeout = min(0.05, max(0.005, remaining))
                elif self.video_inactivity_timeout > 0 and last_video_at is not None:
                    remaining = self.video_inactivity_timeout - (now - last_video_at)
                    read_timeout = min(0.05, max(0.005, remaining))
                else:
                    read_timeout = 0.05
                frame = source.read_media_frame(timeout=read_timeout)
                if _check_stop_or_deadline(time.monotonic()):
                    break
                if frame is None:
                    continue
                if frame.is_audio or not frame.payload:
                    if frame.is_audio:
                        with self._lock:
                            self._audio_skipped += 1
                    continue
                with self._lock:
                    if self._generation != gen or not self._streaming:
                        return
                    self._preamble.feed_frame(
                        frame.payload, frame_type_hint=frame.frame_type
                    )
                    if muxer is None:
                        if not self._preamble.is_keyframe_ready:
                            continue
                        codec = self._preamble.codec or "h264"
                        params = self._preamble.parameter_sets()
                        muxer = self._start_muxer_locked(codec, gen, stop_ev)
                        last_video_at = time.monotonic()
                        if params and not frame.payload.startswith(params):
                            initial = [params, frame.payload]
                        else:
                            initial = [frame.payload]
                    else:
                        initial = [frame.payload]
                stdin = getattr(muxer, "stdin", None)
                if stdin is None:
                    break
                for chunk in initial:
                    if stop_ev.is_set():
                        return
                    # Pipe writes can block in native code. Teardown terminates
                    # the muxer before bounded joins. An unkillable OS process
                    # can still leave this daemon pump blocked after teardown.
                    stdin.write(chunk)
                    stdin.flush()
                    last_video_at = time.monotonic()
                    with self._lock:
                        self._video_fed += 1
        except (BrokenPipeError, OSError, ValueError) as err:
            if not stop_ev.is_set():
                with self._lock:
                    if self._generation == gen:
                        self._last_error = f"muxer_io_{type(err).__name__}"
        except OkamError as err:
            if not stop_ev.is_set():
                with self._lock:
                    if self._generation == gen:
                        self._last_error = f"p2p_{type(err).__name__}"
            _LOGGER.debug("live-view pump stopped: %s", err)
        finally:
            if muxer is not None:
                stdin = getattr(muxer, "stdin", None)
                if stdin is not None:
                    try:
                        stdin.close()
                    except OSError:
                        pass
            if source is not None:
                source.stop_and_close()
            # If the pump exited on error, timeout, or camera close without
            # explicit teardown, clear streaming state, reap ffmpeg, and
            # unblock all waiting viewers while preserving the server token so
            # cached Home Assistant stream URLs can reconnect cleanly.
            muxer_to_term: object | None = None
            subs_to_close: list[ClientQueue] = []
            pump_error: str | None = None
            with self._lock:
                if self._generation == gen and self._streaming:
                    self._cancel_idle_timer_locked()
                    self._streaming = False
                    muxer_to_term = self._muxer
                    self._muxer = None
                    pump_error = self._last_error
                    subs_to_close = list(self._subscribers.values())
                    self._subscribers.clear()
                    for cq in subs_to_close:
                        self._archive_client_stats_locked(
                            cq.client_id, cq.snapshot_stats()
                        )
                    self._preamble.reset()
                    self._reset_ts_headers_locked()
            for cq in subs_to_close:
                cq.end_reason = pump_error
                cq.end_gen = gen
                cq.close()
            if muxer_to_term is not None:
                terminate_muxer(
                    muxer_to_term,
                    term_timeout=self._term_timeout,
                    kill_timeout=self._kill_timeout,
                )

    def _muxer_stdout_loop(
        self, gen: int, proc: object, stop_ev: threading.Event
    ) -> None:
        stdout = getattr(proc, "stdout", None)
        if stdout is None:
            return
        try:
            while not stop_ev.is_set():
                piece = stdout.read(STREAM_READ_CHUNK)
                if not piece:
                    break
                with self._lock:
                    if self._generation != gen:
                        return
                    self._ts_bytes_out += len(piece)
                    if not self._first_ts_header:
                        self._first_ts_header = piece[:TS_PACKET_SIZE]
                    self._pat_pkt, self._pmt_pkt, self._pmt_pid = extract_ts_headers(
                        piece, self._pat_pkt, self._pmt_pkt, self._pmt_pid
                    )
                    subscribers = tuple(self._subscribers.values())
                for cq in subscribers:
                    cq.push(piece)
        finally:
            try:
                stdout.close()
            except OSError:
                pass
            with self._lock:
                if self._generation == gen:
                    subscribers = tuple(self._subscribers.values())
                else:
                    subscribers = ()
            for cq in subscribers:
                cq.close()

    def _muxer_stderr_loop(
        self, gen: int, stderr: object, stop_ev: threading.Event
    ) -> None:
        try:
            while not stop_ev.is_set():
                chunk = stderr.read(1024)  # type: ignore[attr-defined]
                if not chunk:
                    break
                with self._lock:
                    if self._generation != gen:
                        return
                    self._stderr_tail.extend(chunk)
                    if len(self._stderr_tail) > STDERR_TAIL_MAX_BYTES:
                        del self._stderr_tail[
                            : len(self._stderr_tail) - STDERR_TAIL_MAX_BYTES
                        ]
        except (OSError, ValueError):
            pass
        finally:
            try:
                stderr.close()  # type: ignore[attr-defined]
            except OSError:
                pass

    def acquire_viewer(
        self,
        client_id: str | None = None,
        *,
        startup_timeout: float | None = None,
    ) -> ViewerSubscription:
        cid = client_id or secrets.token_hex(4)
        with self._lock:
            self._assert_supported()
            if len(self._subscribers) >= self.max_viewers:
                raise OkamError("live-view viewer limit reached")
            self._ensure_started_locked(startup_timeout=startup_timeout)
            cq = ClientQueue(
                cid,
                max_chunks=self.client_max_chunks,
                max_bytes=self.client_max_bytes,
            )
            join_header = self._cached_join_header_locked()
            if join_header:
                cq.push(join_header)
            self._subscribers[cid] = cq
            return ViewerSubscription(self, cq)

    def release_viewer(self, client_id: str) -> None:
        with self._lock:
            cq = self._subscribers.pop(client_id, None)
            if cq is not None:
                self._archive_client_stats_locked(client_id, cq.snapshot_stats())
            if not self._subscribers and self._snapshot_holders == 0:
                self._schedule_idle_timer_locked()

    def grab_snapshot_bundle(
        self, timeout: float = 2.0, *, allow_start: bool = True
    ) -> tuple[bytes, str]:
        """Share the active P2P session to grab cached or next SPS/PPS/(VPS)+IDR bundle."""
        with self._lock:
            if not self._streaming:
                if not allow_start:
                    raise OkamError("live-view session is not active")
                self._ensure_started_locked()
            self._snapshot_holders += 1
        try:
            deadline = time.monotonic() + max(0.0, timeout)
            while time.monotonic() < deadline:
                with self._lock:
                    if self._preamble.is_keyframe_ready:
                        bundle = self._preamble.preamble_bytes()
                        if bundle:
                            return bundle, self._preamble.codec or "h264"
                    if not self._streaming:
                        break
                time.sleep(0.01)
            raise OkamError("timed out waiting for keyframe bundle")
        finally:
            with self._lock:
                self._snapshot_holders = max(0, self._snapshot_holders - 1)
                if not self._subscribers and self._snapshot_holders == 0:
                    self._schedule_idle_timer_locked()

    def _detach_teardown_state_locked(
        self,
    ) -> tuple[
        list[tuple[str, ClientQueue]],
        object | None,
        threading.Thread | None,
        threading.Thread | None,
        threading.Thread | None,
    ]:
        self._cancel_idle_timer_locked()
        self._streaming = False
        self._stop_event.set()
        muxer = self._muxer
        self._muxer = None
        pump_t = self._pump_thread
        out_t = self._out_thread
        err_t = self._err_thread
        self._pump_thread = None
        self._out_thread = None
        self._err_thread = None
        subs = list(self._subscribers.items())
        self._subscribers.clear()
        for cid, cq in subs:
            self._archive_client_stats_locked(cid, cq.snapshot_stats())
        self._preamble.reset()
        self._reset_ts_headers_locked()
        return subs, muxer, pump_t, out_t, err_t

    def _finish_teardown(
        self,
        subs: list[tuple[str, ClientQueue]],
        muxer: object | None,
        pump_t: threading.Thread | None,
        out_t: threading.Thread | None,
        err_t: threading.Thread | None,
    ) -> None:
        for _cid, cq in subs:
            cq.close()
        if muxer is not None:
            terminate_muxer(
                muxer,
                term_timeout=self._term_timeout,
                kill_timeout=self._kill_timeout,
            )
        if pump_t is not None and pump_t is not threading.current_thread():
            pump_t.join(timeout=3.0)
        if out_t is not None and out_t is not threading.current_thread():
            out_t.join(timeout=2.0)
        if err_t is not None and err_t is not threading.current_thread():
            err_t.join(timeout=1.0)

    def _teardown_if_idle(self, expected_gen: int) -> None:
        with self._lock:
            if expected_gen != self._generation:
                return
            if self._subscribers or self._snapshot_holders > 0 or not self._streaming:
                return
            self._idle_teardowns += 1
            detached = self._detach_teardown_state_locked()
        self._finish_teardown(*detached)

    def teardown_now(self) -> None:
        """Stop stream, terminate ffmpeg, and close session without clearing the server token."""
        with self._lock:
            detached = self._detach_teardown_state_locked()
        self._finish_teardown(*detached)

    def stats(self) -> SessionStats:
        """Return sanitized proxy counters (never includes tokens or URLs)."""
        with self._lock:
            client_stats = dict(self._archived_stats)
            for cid, cq in self._subscribers.items():
                client_stats[cid] = cq.snapshot_stats()
            total_dropped = self._evicted_dropped_chunks + sum(
                item.dropped_chunks for item in client_stats.values()
            )
            total_dropped_bytes = self._evicted_dropped_bytes + sum(
                item.dropped_bytes for item in client_stats.values()
            )
            return SessionStats(
                active_generation=self._generation,
                active_viewers=len(self._subscribers),
                streaming=self._streaming,
                ffmpeg_available=bool(self._ffmpeg_path),
                codec=self._preamble.codec,
                preamble_ready=self._preamble.is_keyframe_ready,
                audio_frames_skipped=self._audio_skipped,
                video_frames_fed=self._video_fed,
                ts_bytes_out=self._ts_bytes_out,
                total_dropped_chunks=total_dropped,
                total_dropped_bytes=total_dropped_bytes,
                ffmpeg_restarts=self._ffmpeg_restarts,
                idle_teardowns=self._idle_teardowns,
                last_error=self._last_error,
                client_stats=client_stats,
            )


# ---------------------------------------------------------------------------
# Asyncio loopback HTTP MPEG-TS server (127.0.0.1 ephemeral port only)
# ---------------------------------------------------------------------------


async def _write_http_error(
    writer: asyncio.StreamWriter,
    status: int,
    reason: str,
    *,
    extra_headers: str = "",
) -> None:
    response = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"{extra_headers}"
        "Cache-Control: no-store\r\n"
        "X-Content-Type-Options: nosniff\r\n"
        "Content-Length: 0\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(response)
    await asyncio.wait_for(writer.drain(), timeout=HTTP_WRITE_TIMEOUT)


def _client_disconnected(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> bool:
    if writer.is_closing() or reader.at_eof():
        return True
    transport = writer.transport
    return transport is not None and transport.is_closing()


async def _wait_for_client_disconnect(reader: asyncio.StreamReader) -> bool:
    try:
        while True:
            data = await reader.read(1)
            if not data:
                return True
    except (OSError, ConnectionError, asyncio.IncompleteReadError):
        return True


def _extract_basic_auth_token(headers: dict[str, str]) -> str | None:
    """Extract token from `Authorization: Basic <base64(okam:<token>)>`."""
    raw = headers.get("authorization")
    if not raw:
        return None
    parts = raw.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(parts[1].strip(), validate=True).decode("latin-1")
    except (binascii.Error, ValueError):
        return None
    user, sep, pwd = decoded.partition(":")
    if not sep or not hmac.compare_digest(user, BASIC_AUTH_USER):
        return None
    return pwd


class LoopbackLiveViewServer:
    """Stdlib asyncio HTTP server bound strictly to `127.0.0.1:0`."""

    def __init__(
        self,
        manager: LiveViewSessionManager,
        *,
        max_connections: int = DEFAULT_MAX_HTTP_CONNECTIONS,
        before_acquire: Callable[[], Awaitable[float | bool | None]] | None = None,
        on_sleep_disconnect: Callable[[str, int], Awaitable[None]] | None = None,
    ) -> None:
        self.manager = manager
        self.max_connections = max(1, int(max_connections))
        self._before_acquire = before_acquire
        self._on_sleep_disconnect = on_sleep_disconnect
        self._server: asyncio.AbstractServer | None = None
        self._port: int | None = None
        self._start_lock = asyncio.Lock()
        self._active_connections = 0
        self._acquiring = 0
        self._client_tasks: set[asyncio.Task[None]] = set()

    @property
    def port(self) -> int:
        if self._port is None:
            raise RuntimeError("LoopbackLiveViewServer has not been started")
        return self._port

    @property
    def is_running(self) -> bool:
        return self._server is not None

    @property
    def is_acquiring(self) -> bool:
        return self._acquiring > 0

    async def start(self) -> int:
        """Bind to `127.0.0.1:0` and mint the server-lifetime token without opening P2P."""
        async with self._start_lock:
            if self._server is not None and self._port is not None:
                return self._port
            server = await asyncio.start_server(
                self._handle_client,
                "127.0.0.1",
                0,
                reuse_address=False,
                limit=MAX_HTTP_HEADER_BYTES,
            )
            sockets = server.sockets
            if not sockets:
                server.close()
                await server.wait_closed()
                raise RuntimeError("failed to bind loopback socket")
            try:
                self.manager.prepare_stream_token()
            except Exception:
                server.close()
                try:
                    await server.wait_closed()
                except OSError:
                    pass
                raise
            self._server = server
            self._port = int(sockets[0].getsockname()[1])
            return self._port

    def stream_source(self) -> str:
        """Return stable lazy loopback MPEG-TS URL with HTTP Basic Auth (never opens P2P)."""
        port = self.port
        _gen, token = self.manager.prepare_stream_token()
        return f"http://{BASIC_AUTH_USER}:{token}@127.0.0.1:{port}{STREAM_PATH}"

    async def close(self) -> None:
        async with self._start_lock:
            server = self._server
            self._server = None
            self._port = None
            self.manager.clear_token()
            tasks = tuple(self._client_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        if server is not None:
            server.close()
            close_clients = getattr(server, "close_clients", None)
            if callable(close_clients):
                close_clients()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=2.0)
            except TimeoutError:
                abort_clients = getattr(server, "abort_clients", None)
                if callable(abort_clients):
                    abort_clients()
                try:
                    await asyncio.wait_for(server.wait_closed(), timeout=1.0)
                except (OSError, TimeoutError):
                    pass
            except OSError:
                pass
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=1.0
                )
            except TimeoutError:
                pass

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._client_tasks.add(task)
        sub: ViewerSubscription | None = None
        disconnect_task: asyncio.Task[bool] | None = None
        counted = False
        try:
            if not self.is_running:
                return
            if self._active_connections >= self.max_connections:
                await _write_http_error(writer, 503, "Service Unavailable")
                return
            self._active_connections += 1
            counted = True

            raw_head = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=HTTP_READ_TIMEOUT
            )
            if len(raw_head) > MAX_HTTP_HEADER_BYTES:
                await _write_http_error(writer, 431, "Request Header Fields Too Large")
                return
            lines = raw_head.split(b"\r\n")
            if not lines:
                await _write_http_error(writer, 400, "Bad Request")
                return
            req_parts = lines[0].decode("latin-1", "replace").split(" ")
            if len(req_parts) < 2:
                await _write_http_error(writer, 400, "Bad Request")
                return
            method, target = req_parts[0], req_parts[1]
            if method != "GET":
                await _write_http_error(writer, 405, "Method Not Allowed")
                return
            if len(target) > MAX_HTTP_TARGET_BYTES:
                await _write_http_error(writer, 414, "URI Too Long")
                return

            headers: dict[str, str] = {}
            for raw_line in lines[1:]:
                if not raw_line:
                    continue
                if b":" in raw_line:
                    k, v = raw_line.split(b":", 1)
                    headers[k.decode("latin-1", "replace").strip().lower()] = v.decode(
                        "latin-1", "replace"
                    ).strip()

            parsed = urlsplit(target)
            path_ok = parsed.path == STREAM_PATH

            token = _extract_basic_auth_token(headers)
            if token is None:
                query = parse_qs(parsed.query)
                token = query.get("token", [None])[0]

            if not path_ok or not self.manager.verify_token(token):
                await _write_http_error(
                    writer,
                    401,
                    "Unauthorized",
                    extra_headers='WWW-Authenticate: Basic realm="okam"\r\n',
                )
                return
            if self.manager.is_full:
                await _write_http_error(writer, 503, "Service Unavailable")
                return
            startup_timeout: float | None = None
            # Event-loop counter stays positive across _before_acquire and
            # acquire_viewer so snapshot grabs can skip competing discovery.
            self._acquiring += 1
            try:
                if self._before_acquire is not None:
                    try:
                        extra_startup = await self._before_acquire()
                    except (Hlp2pUnsupportedError, FfmpegMissingError, OkamError):
                        await _write_http_error(writer, 503, "Service Unavailable")
                        return
                    if extra_startup is False:
                        await _write_http_error(writer, 503, "Service Unavailable")
                        return
                    if (
                        isinstance(extra_startup, (int, float))
                        and not isinstance(extra_startup, bool)
                        and extra_startup > 0
                    ):
                        startup_timeout = (
                            self.manager.preamble_wait_timeout + float(extra_startup)
                        )
                if _client_disconnected(reader, writer):
                    return
                try:
                    sub = self.manager.acquire_viewer(startup_timeout=startup_timeout)
                except (Hlp2pUnsupportedError, FfmpegMissingError, OkamError):
                    await _write_http_error(writer, 503, "Service Unavailable")
                    return
            finally:
                self._acquiring = max(0, self._acquiring - 1)

            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: video/mp2t\r\n"
                b"Cache-Control: no-store\r\n"
                b"X-Content-Type-Options: nosniff\r\n"
                b"Connection: close\r\n\r\n"
            )
            await asyncio.wait_for(writer.drain(), timeout=HTTP_WRITE_TIMEOUT)

            loop = asyncio.get_running_loop()
            wake = asyncio.Event()

            def _wake() -> None:
                try:
                    loop.call_soon_threadsafe(wake.set)
                except RuntimeError:
                    pass

            sub.queue.set_notify_callback(_wake)
            disconnect_task = asyncio.create_task(_wait_for_client_disconnect(reader))
            end_item_received = False
            while True:
                if disconnect_task.done() or _client_disconnected(reader, writer):
                    break
                item = sub.queue.get_nowait()
                if item is _END:
                    end_item_received = True
                    break
                if item is None:
                    wake.clear()
                    # Re-check after clearing to avoid missed wakeup race.
                    item = sub.queue.get_nowait()
                    if item is _END:
                        end_item_received = True
                        break
                    if item is None:
                        if disconnect_task.done() or _client_disconnected(reader, writer):
                            break
                        wake_task = asyncio.create_task(wake.wait())
                        try:
                            done, _pending = await asyncio.wait(
                                (wake_task, disconnect_task),
                                timeout=DEFAULT_CLIENT_WAIT_TIMEOUT,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                        finally:
                            if not wake_task.done():
                                wake_task.cancel()
                                try:
                                    await wake_task
                                except asyncio.CancelledError:
                                    pass
                        if disconnect_task in done or _client_disconnected(reader, writer):
                            break
                        continue
                assert isinstance(item, bytes)
                writer.write(item)
                await asyncio.wait_for(writer.drain(), timeout=HTTP_WRITE_TIMEOUT)
            if (
                end_item_received
                and sub.queue.end_reason in SLEEP_EXIT_REASONS
                and self._on_sleep_disconnect is not None
                and not disconnect_task.done()
                and not _client_disconnected(reader, writer)
            ):
                await self._on_sleep_disconnect(
                    sub.queue.end_reason, sub.queue.end_gen
                )
        except (
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            BrokenPipeError,
            ConnectionError,
            OSError,
            TimeoutError,
            asyncio.CancelledError,
        ):
            return
        finally:
            if disconnect_task is not None:
                if not disconnect_task.done():
                    disconnect_task.cancel()
                try:
                    await disconnect_task
                except (asyncio.CancelledError, OSError, ConnectionError):
                    pass
            if task is not None:
                self._client_tasks.discard(task)
            if counted:
                self._active_connections = max(0, self._active_connections - 1)
            if sub is not None:
                sub.close()
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
            except (OSError, TimeoutError, RuntimeError):
                pass
