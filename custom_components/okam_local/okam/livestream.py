"""P2P channel-1 livestream helpers for no-RTSP cameras (static-derived, pending live check).

Frame header layout (`0xa815aa55` LE, 32 bytes) and `livestream.cgi` parameters match
BW4-Plus (`20.121.102.41` `vp_project` `0x432fa8`) and `docs/protocol/research/audio-and-talkback.md`.
HLP2P non-zero channel framing is not yet verified, so live capture targets PPPP sessions only.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from dataclasses import dataclass

from .commands import OkamClient
from .event_parser import is_jpeg_magic
from .session import Credentials, OkamError, OkamSession, SessionConfig

_LOGGER = logging.getLogger(__name__)

LIVESTREAM_PATH = "livestream.cgi"
LIVESTREAM_START_STREAMID = 10
LIVESTREAM_STOP_STREAMID = 16
# Matches reference client default (`livestream.cgi?streamid=10&substream=2&`).
# Note: BW4-Plus `vp_project` routes `0 <= substream < 4 || substream == 100` to
# main stream (chn=0), whereas mains 10.201.120.x (build .45) routes 0/1 to sub,
# 3/4 to main, and skips 2.
DEFAULT_LIVESTREAM_SUBSTREAM = 2
DEFAULT_SNAPSHOT_TIMEOUT = 6.0
DEFAULT_SNAPSHOT_MAX_FRAMES = 10
DEFAULT_FFMPEG_TIMEOUT = 5.0
DEFAULT_FFMPEG_TERM_TIMEOUT = 2.0
DEFAULT_FFMPEG_KILL_TIMEOUT = 2.0
MAX_DECODE_INPUT_BYTES = 4 * 1024 * 1024
MAX_PREAMBLE_BYTES = 1024 * 1024
MAX_SCAN_BYTES = 4 * 1024 * 1024


class FfmpegMissingError(OkamError):
    """Raised when ffmpeg is unavailable on the host."""


class Hlp2pUnsupportedError(OkamError):
    """Raised when attempting unverified channel-1 media over HLP2P."""


@dataclass(frozen=True)
class AnnexBSnapshotBundle:
    """Raw Annex-B video frames collected from a bounded P2P livestream grab."""

    data: bytes
    codec: str  # "h264" | "hevc" | "unknown"
    frame_count: int
    keyframe_seen: bool
    audio_frames_skipped: int = 0


def find_start_codes(data: bytes) -> list[tuple[int, int]]:
    """Return list of `(start_offset, nal_header_offset)` for 3- and 4-byte Annex-B."""
    found: list[tuple[int, int]] = []
    n = len(data)
    i = 0
    while i < n - 2:
        if data[i] == 0 and data[i + 1] == 0:
            if data[i + 2] == 1:
                idx = i + 3
                if idx < n:
                    found.append((i, idx))
                i = idx
                continue
            if i + 3 < n and data[i + 2] == 0 and data[i + 3] == 1:
                idx = i + 4
                if idx < n:
                    found.append((i, idx))
                i = idx
                continue
        i += 1
    return found


def _iter_start_codes(payload: bytes):
    """Yield payload indices immediately after 3-byte or 4-byte Annex-B start codes."""
    for _start, hdr in find_start_codes(payload):
        yield hdr


def split_annexb_nals(payload: bytes) -> list[tuple[int, bytes]]:
    """Split an Annex-B frame payload into `(nal_header_rel_offset, full_unit_bytes)`."""
    codes = find_start_codes(payload)
    units: list[tuple[int, bytes]] = []
    for idx, (start, hdr) in enumerate(codes):
        end = codes[idx + 1][0] if idx + 1 < len(codes) else len(payload)
        if end > hdr:
            units.append((hdr - start, payload[start:end]))
    return units


def _nal_kind_h264(b0: int) -> str | None:
    if b0 & 0x80:
        return None
    nal_type = b0 & 0x1F
    if nal_type == 7:
        return "sps"
    if nal_type == 8:
        return "pps"
    if nal_type == 5:
        return "idr"
    if nal_type == 1:
        return "slice"
    return None


def _nal_kind_hevc(b0: int, b1: int) -> str | None:
    # Single-layer HEVC 2-byte NAL header: forbidden_zero_bit=0,
    # nuh_layer_id=0, nuh_temporal_id_plus1 >= 1.
    if (b0 & 0x81) != 0 or (b1 & 0xF8) != 0 or (b1 & 0x07) == 0:
        return None
    nal_type = (b0 >> 1) & 0x3F
    if nal_type == 32:
        return "vps"
    if nal_type == 33:
        return "sps"
    if nal_type == 34:
        return "pps"
    if nal_type in (19, 20, 21):
        return "idr"
    if nal_type in (0, 1):
        return "slice"
    return None


def _kind_score(kind: str | None) -> tuple[int, int, int]:
    if kind == "idr":
        return (1, 1, 1)
    if kind in ("vps", "sps", "pps"):
        return (0, 1, 1)
    if kind == "slice":
        return (0, 0, 1)
    return (0, 0, 0)


def classify_nal_codec(
    unit: bytes, hdr_offset: int, frame_type_hint: int | None = None
) -> tuple[str | None, str | None]:
    """Return `(codec, kind)` for one Annex-B NAL unit.

    `kind` is one of `"vps"`, `"sps"`, `"pps"`, `"idr"`, `"slice"`, or `None`.
    Uses the same single-layer HEVC vs H.264 priority scoring as `inspect_annexb()`.
    """
    if hdr_offset >= len(unit):
        return None, None
    b0 = unit[hdr_offset]
    h264_kind = _nal_kind_h264(b0)
    hevc_kind = (
        _nal_kind_hevc(b0, unit[hdr_offset + 1]) if hdr_offset + 1 < len(unit) else None
    )
    h264_score = _kind_score(h264_kind)
    hevc_score = _kind_score(hevc_kind)
    if h264_score == (0, 0, 0) and hevc_score == (0, 0, 0):
        return None, None
    prefer_hevc = frame_type_hint in (0x10, 0x11)
    if hevc_score > h264_score or (hevc_score == h264_score and prefer_hevc):
        return "hevc", hevc_kind
    return "h264", h264_kind


def _inspect_h264_nals(payload: bytes) -> tuple[bool, bool, bool]:
    valid = False
    key_or_param = False
    idr = False
    for idx in _iter_start_codes(payload):
        kind = _nal_kind_h264(payload[idx])
        if kind == "idr":
            valid = True
            key_or_param = True
            idr = True
        elif kind in ("sps", "pps"):
            valid = True
            key_or_param = True
        elif kind == "slice":
            valid = True
    return valid, key_or_param, idr


def _inspect_hevc_nals(payload: bytes) -> tuple[bool, bool, bool]:
    valid = False
    key_or_param = False
    idr = False
    n = len(payload)
    for idx in _iter_start_codes(payload):
        if idx + 1 >= n:
            continue
        kind = _nal_kind_hevc(payload[idx], payload[idx + 1])
        if kind in ("vps", "sps", "pps"):
            valid = True
            key_or_param = True
        elif kind == "idr":
            valid = True
            key_or_param = True
            idr = True
        elif kind == "slice":
            valid = True
    return valid, key_or_param, idr


def inspect_annexb(
    payload: bytes, frame_type: int | None = None
) -> tuple[bool, bool, bool, str | None]:
    """Inspect an Annex-B frame payload.

    Returns `(valid_video, keyframe_or_param, has_idr, codec)`.
    Uses `frame_type` only as a tie-breaking hint because `type == 16` is used
    for both H.265 frames on some builds and H.264 keyframes on others.
    """
    h264 = _inspect_h264_nals(payload)
    hevc = _inspect_hevc_nals(payload)
    h264_score = (int(h264[2]), int(h264[1]), int(h264[0]))
    hevc_score = (int(hevc[2]), int(hevc[1]), int(hevc[0]))
    if h264_score == (0, 0, 0) and hevc_score == (0, 0, 0):
        return False, False, False, None
    prefer_hevc = frame_type in (0x10, 0x11)
    if hevc_score > h264_score or (hevc_score == h264_score and prefer_hevc):
        return hevc[0], hevc[1], hevc[2], "hevc"
    return h264[0], h264[1], h264[2], "h264"


class PreambleCache:
    """Caches newest SPS/PPS/(VPS)/IDR units per stream generation."""

    def __init__(self, max_bytes: int = MAX_PREAMBLE_BYTES) -> None:
        self.max_bytes = max_bytes
        self.codec: str | None = None
        self.vps: bytes = b""
        self.sps: bytes = b""
        self.pps: bytes = b""
        self.idr: bytes = b""
        self._scan = bytearray()

    def reset(self) -> None:
        self.codec = None
        self.vps = b""
        self.sps = b""
        self.pps = b""
        self.idr = b""
        self._scan.clear()

    def feed_frame(self, payload: bytes, frame_type_hint: int | None = None) -> None:
        """Record NAL units from a complete 0xa815aa55 video frame payload."""
        if not payload or len(payload) > MAX_DECODE_INPUT_BYTES:
            return
        for hdr_offset, unit in split_annexb_nals(payload):
            self._record_unit(unit, hdr_offset, frame_type_hint=frame_type_hint)

    def feed_chunk(self, chunk: bytes, frame_type_hint: int | None = None) -> None:
        """Record NAL units from an arbitrary byte stream chunk (may split NALs)."""
        if not chunk:
            return
        self._scan.extend(chunk)
        if len(self._scan) > MAX_SCAN_BYTES:
            del self._scan[: len(self._scan) - MAX_SCAN_BYTES]
        codes = find_start_codes(bytes(self._scan))
        if len(codes) < 2:
            return
        for idx in range(len(codes) - 1):
            start, hdr = codes[idx]
            end = codes[idx + 1][0]
            if end > hdr:
                unit = bytes(self._scan[start:end])
                self._record_unit(unit, hdr - start, frame_type_hint=frame_type_hint)
        del self._scan[: codes[-1][0]]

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
        if self.codec is None:
            self.codec = detected
        elif detected != self.codec:
            # Prefer unambiguous parameter sets if an earlier slice tied ambiguously.
            if kind in ("vps", "sps", "pps"):
                self.codec = detected
                self.vps = self.sps = self.pps = self.idr = b""
            else:
                return
        if kind == "vps":
            self.vps = unit
        elif kind == "sps":
            self.sps = unit
        elif kind == "pps":
            self.pps = unit
        elif kind == "idr":
            self.idr = unit

    @property
    def is_ready(self) -> bool:
        """True once required parameter sets have been observed."""
        if self.codec == "hevc":
            return bool(self.vps and self.sps and self.pps)
        if self.codec == "h264":
            return bool(self.sps and self.pps)
        return False

    @property
    def is_keyframe_ready(self) -> bool:
        """True once required parameter sets AND an IDR unit have been observed."""
        return self.is_ready and bool(self.idr)

    def parameter_sets(self) -> bytes:
        if not self.is_ready:
            return b""
        data = (
            (self.vps + self.sps + self.pps)
            if self.codec == "hevc"
            else (self.sps + self.pps)
        )
        return data if len(data) <= self.max_bytes else b""

    def preamble_bytes(self) -> bytes:
        """Return parameter sets plus newest IDR (if captured), capped."""
        params = self.parameter_sets()
        if not params:
            return b""
        combined = params + self.idr
        if len(combined) <= self.max_bytes:
            return combined
        return params


def build_ffmpeg_mux_cmd(ffmpeg_path: str, codec: str) -> list[str]:
    """Build safe argv (no shell) to remux raw Annex-B video to MPEG-TS."""
    if not ffmpeg_path:
        raise FfmpegMissingError("ffmpeg binary path is empty")
    if codec not in ("h264", "hevc"):
        raise ValueError(f"unsupported codec for MPEG-TS mux: {codec!r}")
    return [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-fflags",
        "+genpts",
        "-use_wallclock_as_timestamps",
        "1",
        "-f",
        codec,
        "-i",
        "pipe:0",
        "-c:v",
        "copy",
        "-f",
        "mpegts",
        "-mpegts_flags",
        "+resend_headers",
        "-muxdelay",
        "0",
        "-muxpreload",
        "0",
        "pipe:1",
    ]


def terminate_muxer(
    proc: object,
    *,
    term_timeout: float = DEFAULT_FFMPEG_TERM_TIMEOUT,
    kill_timeout: float = DEFAULT_FFMPEG_KILL_TIMEOUT,
) -> tuple[bool, bool]:
    """Terminate subprocess with wait -> kill escalation. Returns `(terminated, killed)`."""
    terminated = False
    killed = False
    if proc.poll() is not None:  # type: ignore[attr-defined]
        return terminated, killed
    try:
        proc.terminate()  # type: ignore[attr-defined]
        terminated = True
        proc.wait(timeout=term_timeout)  # type: ignore[attr-defined]
    except subprocess.TimeoutExpired:
        proc.kill()  # type: ignore[attr-defined]
        killed = True
        try:
            proc.wait(timeout=kill_timeout)  # type: ignore[attr-defined]
        except subprocess.TimeoutExpired:
            pass
    except OSError:
        pass
    return terminated, killed


class LivestreamSession:
    """Context manager managing start/stop of channel-1 livestream on an OkamSession."""

    def __init__(
        self,
        session: OkamSession,
        client: OkamClient,
        *,
        substream: int = DEFAULT_LIVESTREAM_SUBSTREAM,
    ) -> None:
        self.session = session
        self.client = client
        self.substream = substream
        self.started = False

    def start(self, substream: int | None = None) -> dict[str, str]:
        """Start `livestream.cgi?streamid=10&substream=<N>&` and enable ch1 capture."""
        target = self.substream if substream is None else substream
        self.session.set_media_capture(True)
        try:
            res = self.client.start_livestream(self.session, substream=target)
        except Exception:
            self.session.set_media_capture(False)
            self.started = False
            raise
        self.started = True
        return res

    def stop(self) -> None:
        """Send `livestream.cgi?streamid=16&substream=0&` only if started."""
        if not self.started:
            self.session.set_media_capture(False)
            return
        self.started = False
        try:
            self.client.stop_livestream(self.session)
        finally:
            self.session.set_media_capture(False)

    def grab_snapshot(
        self,
        *,
        timeout: float = DEFAULT_SNAPSHOT_TIMEOUT,
        max_frames: int = DEFAULT_SNAPSHOT_MAX_FRAMES,
        require_keyframe: bool = True,
    ) -> AnnexBSnapshotBundle:
        """Collect raw Annex-B frames until the first complete IDR bundle or cap."""
        if not self.started:
            raise OkamError("livestream has not been started")
        if max_frames <= 0:
            raise ValueError("max_frames must be positive")
        deadline = time.monotonic() + max(0.0, timeout)
        chunks: list[bytes] = []
        total_bytes = 0
        codec: str | None = None
        frame_count = 0
        keyframe_seen = False
        idr_seen = False
        audio_skipped = 0

        while time.monotonic() < deadline and frame_count < max_frames:
            remaining = max(0.01, deadline - time.monotonic())
            frame = self.session.read_media_frame(timeout=remaining)
            if frame is None:
                continue
            if frame.is_audio:
                audio_skipped += 1
                continue
            valid, kp, has_idr, detected_codec = inspect_annexb(
                frame.payload, frame.frame_type
            )
            if not valid:
                continue
            if codec is None and detected_codec is not None:
                codec = detected_codec
            if require_keyframe and not keyframe_seen:
                if not (kp or frame.is_keyframe_hint):
                    continue
                keyframe_seen = True
            elif kp or frame.is_keyframe_hint:
                keyframe_seen = True
            if total_bytes + len(frame.payload) > MAX_DECODE_INPUT_BYTES:
                raise OkamError("livestream snapshot bundle exceeded size cap")
            chunks.append(frame.payload)
            total_bytes += len(frame.payload)
            frame_count += 1
            if has_idr:
                idr_seen = True
                break

        if not chunks:
            raise OkamError("no video frames received from livestream")
        if require_keyframe and not keyframe_seen:
            raise OkamError("no keyframe received from livestream")
        if require_keyframe and not idr_seen:
            raise OkamError("incomplete keyframe bundle from livestream")

        return AnnexBSnapshotBundle(
            data=b"".join(chunks),
            codec=codec or "unknown",
            frame_count=frame_count,
            keyframe_seen=keyframe_seen,
            audio_frames_skipped=audio_skipped,
        )

    def __enter__(self) -> "LivestreamSession":
        return self

    def __exit__(self, *exc) -> None:
        if not self.started:
            self.session.set_media_capture(False)
            return
        try:
            self.stop()
        except (OkamError, OSError) as err:
            _LOGGER.debug("livestream stop failed during session close: %s", err)


def decode_annexb_to_jpeg(
    annexb: bytes,
    *,
    codec: str = "h264",
    timeout: float = DEFAULT_FFMPEG_TIMEOUT,
) -> bytes | None:
    """Decode one Annex-B frame bundle to JPEG via ffmpeg if available."""
    if not annexb or len(annexb) > MAX_DECODE_INPUT_BYTES:
        if len(annexb) > MAX_DECODE_INPUT_BYTES:
            _LOGGER.debug(
                "ffmpeg snapshot decode skipped: input size %d exceeds %d-byte cap",
                len(annexb),
                MAX_DECODE_INPUT_BYTES,
            )
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        _LOGGER.debug("ffmpeg binary not found on PATH; cannot decode P2P snapshot")
        return None
    input_fmt = "hevc" if codec == "hevc" else "h264"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        input_fmt,
        "-i",
        "pipe:0",
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=annexb,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as err:
        _LOGGER.debug("ffmpeg snapshot decode failed: %s", err)
        return None
    if proc.returncode != 0 or not is_jpeg_magic(proc.stdout):
        if proc.returncode != 0:
            err_tail = (proc.stderr or b"")[:200].decode("utf-8", "replace").strip()
            _LOGGER.debug(
                "ffmpeg snapshot decode exited %d: %s", proc.returncode, err_tail
            )
        return None
    return proc.stdout


def grab_p2p_snapshot_bundle(
    creds: Credentials,
    *,
    config: SessionConfig | None = None,
    substream: int = DEFAULT_LIVESTREAM_SUBSTREAM,
    timeout: float = DEFAULT_SNAPSHOT_TIMEOUT,
    max_frames: int = DEFAULT_SNAPSHOT_MAX_FRAMES,
) -> AnnexBSnapshotBundle:
    """Open a short-lived PPPP session, grab one Annex-B IDR bundle, stop, and close."""
    if creds.transport_uid:
        raise OkamError("HLP2P channel-1 snapshot is not yet verified")
    cfg = config or SessionConfig(
        discovery_timeout=3.0, request_timeout=3.0, grace_window=0.2, retries=1
    )
    client = OkamClient(creds)
    with OkamSession(creds, cfg) as session:
        with LivestreamSession(session, client, substream=substream) as stream:
            stream.start()
            return stream.grab_snapshot(
                timeout=timeout, max_frames=max_frames, require_keyframe=True
            )


def grab_p2p_snapshot_jpeg(
    creds: Credentials,
    *,
    config: SessionConfig | None = None,
    substream: int = DEFAULT_LIVESTREAM_SUBSTREAM,
    timeout: float = DEFAULT_SNAPSHOT_TIMEOUT,
    max_frames: int = DEFAULT_SNAPSHOT_MAX_FRAMES,
    ffmpeg_timeout: float = DEFAULT_FFMPEG_TIMEOUT,
) -> bytes | None:
    """Grab one P2P snapshot bundle and decode it to JPEG via ffmpeg when available."""
    if not shutil.which("ffmpeg"):
        _LOGGER.debug("ffmpeg binary not found on PATH; skipping P2P snapshot grab")
        return None
    bundle = grab_p2p_snapshot_bundle(
        creds,
        config=config,
        substream=substream,
        timeout=timeout,
        max_frames=max_frames,
    )
    return decode_annexb_to_jpeg(
        bundle.data, codec=bundle.codec, timeout=ffmpeg_timeout
    )
