"""P2P session: discovery, authentication handshake, CGI requests.

Transport facts this module encodes (all live-verified; see docs/protocol/):
- Discovery: encrypted `f1 30 00 00` to UDP/32108; camera replies from an
  ephemeral port, which becomes the peer for everything else.
- Channel opens with `f1 d1 00 06 d1 07 00 01 aa aa`; keepalive `f1 e0 00 00`.
- CGI requests ride `f1 d0` frames on channel 0; every received `f1 d0` frame
  must be acked with `f1 d1 00 06 d1 00 00 01 <seq>`.
- Responses fragment across multiple frames and duplicate 2-7x out of order:
  parse by content, never by order. `request()` collects frames until a
  `result=` body appears, then keeps a short grace window for fragments.
"""

from __future__ import annotations

import re
import socket
import struct
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import quote

from .cipher import (
    DEFAULT_P2P_KEY,
    P2PCipher,
    build_pppp_key_order,
    match_pppp_discovery_reply,
    normalize_p2p_key,
)
from .discovery import extract_pppp_fingerprint

P2P_PORT = 32108
SINGLE_SEND = frozenset({
    "set_wifi.cgi", "reboot.cgi", "restore_factory.cgi",
    "set_ipc_binding_info.cgi", "set_users.cgi",
})
MEDIA_CHANNEL = 1
MEDIA_MAGIC = b"\x55\xaa\x15\xa8"  # 0xa815aa55 LE
MEDIA_HEADER_SIZE = 32
MAX_MEDIA_FRAME_BYTES = 8 * 1024 * 1024
MEDIA_QUEUE_MAX_FRAMES = 64
MEDIA_QUEUE_MAX_BYTES = 4 * 1024 * 1024
MEDIA_BUFFER_MAX_BYTES = 4 * 1024 * 1024
MEDIA_OOO_MAX_PACKETS = 64


@dataclass(frozen=True)
class MediaFrame:
    """One parsed channel-1 media frame prefixed by the 32-byte 0xa815aa55 header."""

    frame_type: int
    ts_ms: int
    ts_sec: int
    seq: int
    length: int
    stream_marker: int
    payload: bytes
    ext_flag: int = 0
    ext_len: int = 0
    sensor_idx: int = 0

    @property
    def is_audio(self) -> bool:
        """True for firmware audio frame types (6 <= type < 16)."""
        return 6 <= self.frame_type < 16

    @property
    def is_video(self) -> bool:
        """True for video frame types (0..5, 16..17)."""
        return self.frame_type in (0, 1, 2, 3, 4, 5, 16, 17)

    @property
    def is_keyframe_hint(self) -> bool:
        """True when header type hints a keyframe (0 or 16)."""
        return self.frame_type in (0, 16)

    @property
    def is_h265_hint(self) -> bool:
        """True when header type matches H.265 markers (0x10 / 0x11)."""
        return self.frame_type in (0x10, 0x11)


@dataclass
class Credentials:
    host: str
    owner_password: str          # loginpas - factory default is 888888
    user_id: str
    login_token: str = ""
    device_password: str = "888888"   # pwd field - factory default, do not confuse
    vuid: str = ""
    transport_uid: str = ""      # HLP2P (V4) transport UID (e.g. VPTN-000123); blank = PPPP 32108
    p2p_key: str = DEFAULT_P2P_KEY  # CS2/PPPP cluster key name (default vstarcam2019)


@dataclass
class SessionConfig:
    discovery_timeout: float = 5.0
    request_timeout: float = 4.0   # tight: an offline camera must not hog the
    grace_window: float = 0.6     # executor thread pool for ~30s per poll
    retries: int = 2
    expected_fingerprint: str = ""


def encode_query(fields: dict[str, str] | list[tuple[str, str]]) -> str:
    pairs = fields.items() if isinstance(fields, dict) else fields
    return "".join(f"{k}={quote(str(v), safe='')}&" for k, v in pairs)


def parse_vars(text: str) -> dict[str, str]:
    """Parse `var key=value;` / `key=value;` pairs from a CGI response body."""
    out: dict[str, str] = {}
    for match in re.finditer(r"([\w]+)\s*=\s*(\"[^\"]*\"|[^;]+)", text):
        key, value = match.group(1), match.group(2).strip().rstrip(";").strip()
        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        out[key] = value
    return out


def is_ok_result(vars_: dict[str, str]) -> bool:
    """Return True when parsed CGI variables indicate a successful result.

    Classic mains firmware emits `result= 0;`. Newer fw20 / battery firmware
    (e.g. BW4-Plus 20.121.102.41) emits `result= 0;` followed by
    `var result="ok";`, which overwrites `vars_["result"]` to `"ok"`.
    Negative error codes (`-1`, `-2`, ...) and missing/failed values return False.
    """
    raw = (vars_.get("result") or "").strip().lower()
    return raw in ("0", "ok")


class OkamError(RuntimeError):
    pass


def probe_pppp_reachable(
    credentials: Credentials,
    timeout: float = 0.5,
    expected_fingerprint: str = "",
) -> bool:
    """Send a bounded encrypted PPPP discovery probe on UDP/32108.

    Reuses ``build_pppp_key_order`` and ``match_pppp_discovery_reply`` with the
    entry's configured key order (never unencrypted or hardcoded single-key probes).
    Returns ``False`` immediately for HLP2P entries (``transport_uid`` set) so
    they are never probed on UDP/32108.
    """
    if credentials.transport_uid:
        return False
    host = (credentials.host or "").strip()
    if not host or "\x00" in host:
        return False
    budget = max(0.05, float(timeout))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(min(0.25, budget))
        target = socket.gethostbyname(host)
        preferred_key = normalize_p2p_key(credentials.p2p_key)
        key_order = build_pppp_key_order(preferred_key)
        candidates = [(key, P2PCipher(key)) for key in key_order]
        probes = [cipher.encrypt(b"\xf1\x30\x00\x00") for _, cipher in candidates]
        start = time.monotonic()
        deadline = start + budget
        fallback_after = start + min(0.5, budget * 0.4)
        fallback_active = False
        last_probe = start
        probe_interval = 0.25

        def _send_probes(now_ts: float) -> None:
            nonlocal fallback_active, last_probe
            if not fallback_active and now_ts >= fallback_after and len(probes) > 1:
                fallback_active = True
            targets = probes if fallback_active else probes[:1]
            for probe in targets:
                sock.sendto(probe, (target, P2P_PORT))
            last_probe = now_ts

        sock.sendto(probes[0], (target, P2P_PORT))
        while (now := time.monotonic()) < deadline:
            remaining = deadline - now
            if remaining <= 0:
                break
            if (
                not fallback_active
                and now >= fallback_after
                and len(probes) > 1
            ) or now - last_probe >= probe_interval:
                _send_probes(now)
            sock.settimeout(max(0.01, min(0.25, remaining)))
            try:
                packet, address = sock.recvfrom(65535)
            except TimeoutError:
                now_after = time.monotonic()
                if now_after < deadline:
                    _send_probes(now_after)
                continue
            if address[0] != target:
                continue
            post_rx = time.monotonic()
            if (
                not fallback_active
                and post_rx >= fallback_after
                and len(probes) > 1
            ):
                _send_probes(post_rx)
            active_candidates = candidates if fallback_active else candidates[:1]
            matched = match_pppp_discovery_reply(packet, active_candidates)
            if matched is None:
                continue
            _matched_key, _matched_cipher, plain = matched
            if plain[:2] not in (b"\xf1\x41", b"\xf1\x42", b"\xf1\x43"):
                continue
            if expected_fingerprint:
                fp = extract_pppp_fingerprint(plain) or ""
                expected = expected_fingerprint.strip().lower()
                if expected.startswith("ppp:"):
                    expected = expected[4:]
                if fp != expected:
                    continue
            return True
        return False
    except (OSError, UnicodeError):
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


class OkamSession:
    """One UDP P2P session: discovery → handshake → sequential requests."""

    def __init__(self, credentials: Credentials, config: SessionConfig | None = None):
        self.creds = credentials
        self.config = config or SessionConfig()
        self.p2p_key = normalize_p2p_key(credentials.p2p_key)
        self.cipher = P2PCipher(self.p2p_key)
        self.sock: socket.socket | None = None
        self.peer: tuple[str, int] | None = None
        self._seq = -1
        self._seen_error_rx: set[tuple[bytes, bytes]] = set()
        self._hlp2p = None
        self._media_capture_enabled = False
        self._media_queue: deque[MediaFrame] = deque()
        self._media_queue_bytes = 0
        self._media_buf = bytearray()
        self._media_ooo: dict[int, bytes] = {}
        self._media_ooo_bytes = 0
        self._media_expected_seq: int | None = None
        self._media_packets_rx = 0
        self._media_duplicate_packets = 0
        self._media_dropped_frames = 0
        self._media_invalid_headers = 0

    # -- media state ---------------------------------------------------------

    @property
    def media_stats(self) -> dict[str, int]:
        """Sanitized bounded counters for channel-1 media demux."""
        return {
            "packets_rx": self._media_packets_rx,
            "duplicate_packets": self._media_duplicate_packets,
            "frames_queued": len(self._media_queue),
            "queued_bytes": self._media_queue_bytes,
            "dropped_frames": self._media_dropped_frames,
            "invalid_headers": self._media_invalid_headers,
            "ooo_buffered": len(self._media_ooo),
        }

    def clear_media_queue(self) -> None:
        """Drop all queued channel-1 frames and reset reassembly state."""
        self._media_queue.clear()
        self._media_queue_bytes = 0
        self._media_buf.clear()
        self._media_ooo.clear()
        self._media_ooo_bytes = 0
        self._media_expected_seq = None

    def set_media_capture(self, enabled: bool) -> None:
        """Enable or disable channel-1 media capture during requests and stale drains."""
        if enabled and (self._hlp2p is not None or self.creds.transport_uid):
            raise OkamError("HLP2P channel-1 media demux is not yet verified")
        self._media_capture_enabled = bool(enabled)
        if not enabled:
            self.clear_media_queue()

    def pop_media_frame(self) -> MediaFrame | None:
        """Pop the oldest queued channel-1 MediaFrame, or None if empty."""
        if not self._media_queue:
            return None
        frame = self._media_queue.popleft()
        self._media_queue_bytes -= len(frame.payload)
        return frame

    def _enqueue_media_frame(self, frame: MediaFrame) -> None:
        """Append a parsed MediaFrame while enforcing frame and byte caps."""
        plen = len(frame.payload)
        if plen > MEDIA_QUEUE_MAX_BYTES:
            self._media_dropped_frames += 1
            return
        while self._media_queue and (
            len(self._media_queue) >= MEDIA_QUEUE_MAX_FRAMES
            or self._media_queue_bytes + plen > MEDIA_QUEUE_MAX_BYTES
        ):
            dropped = self._media_queue.popleft()
            self._media_queue_bytes -= len(dropped.payload)
            self._media_dropped_frames += 1
        self._media_queue.append(frame)
        self._media_queue_bytes += plen

    def _parse_media_buffer(self) -> None:
        """Extract complete 0xa815aa55-framed packets from the reassembly buffer."""
        buf = self._media_buf
        while len(buf) >= MEDIA_HEADER_SIZE:
            idx = buf.find(MEDIA_MAGIC)
            if idx < 0:
                self._media_invalid_headers += 1
                # Retain trailing bytes that could start a split 4-byte magic.
                keep = min(len(buf), len(MEDIA_MAGIC) - 1)
                del buf[:-keep]
                return
            if idx > 0:
                self._media_invalid_headers += 1
                del buf[:idx]
                if len(buf) < MEDIA_HEADER_SIZE:
                    return
            length = struct.unpack_from("<I", buf, 16)[0]
            ext_flag = buf[23]
            ext_len = struct.unpack_from("<H", buf, 24)[0] if ext_flag == 0x64 else 0
            if length == 0 or length > MAX_MEDIA_FRAME_BYTES:
                self._media_invalid_headers += 1
                del buf[:1]
                continue
            total = MEDIA_HEADER_SIZE + length + ext_len
            if total > MEDIA_BUFFER_MAX_BYTES:
                self._media_dropped_frames += 1
                del buf[:1]
                continue
            if len(buf) < total:
                return
            header = bytes(buf[:MEDIA_HEADER_SIZE])
            payload = bytes(buf[MEDIA_HEADER_SIZE : MEDIA_HEADER_SIZE + length])
            del buf[:total]
            frame = MediaFrame(
                frame_type=header[4],
                ts_ms=struct.unpack_from("<H", header, 6)[0],
                ts_sec=struct.unpack_from("<I", header, 8)[0],
                seq=struct.unpack_from("<I", header, 12)[0],
                length=length,
                stream_marker=header[20],
                payload=payload,
                ext_flag=ext_flag,
                ext_len=ext_len,
                sensor_idx=header[26],
            )
            self._enqueue_media_frame(frame)

    def _append_media_bytes(self, data: bytes) -> None:
        if not data:
            return
        if len(data) > MEDIA_BUFFER_MAX_BYTES:
            self._media_buf.clear()
            self._media_dropped_frames += 1
            return
        if len(self._media_buf) + len(data) > MEDIA_BUFFER_MAX_BYTES:
            self._media_buf.clear()
            self._media_dropped_frames += 1
        self._media_buf.extend(data)
        self._parse_media_buffer()

    def _handle_media_drw(self, plain: bytes, address: tuple[str, int], *, capture: bool) -> None:
        """ACK and optionally reassemble a PPPP channel-1 (d1 01) DRW packet."""
        if address != self.peer:
            return
        if len(plain) < 8:
            self._media_invalid_headers += 1
            return
        declared = int.from_bytes(plain[2:4], "big")
        if declared < 4 or 4 + declared > len(plain):
            self._media_invalid_headers += 1
            return
        seq_bytes = plain[6:8]
        if not capture:
            self._ack(seq_bytes, channel=MEDIA_CHANNEL)
            return
        self._media_packets_rx += 1
        payload = plain[8 : 4 + declared]
        seq = int.from_bytes(seq_bytes, "big")
        if self._media_expected_seq is None:
            self._media_expected_seq = seq
        expected = self._media_expected_seq
        if seq == expected:
            self._ack(seq_bytes, channel=MEDIA_CHANNEL)
            self._append_media_bytes(payload)
            expected = (expected + 1) & 0xFFFF
            while expected in self._media_ooo:
                chunk = self._media_ooo.pop(expected)
                self._media_ooo_bytes -= len(chunk)
                self._append_media_bytes(chunk)
                expected = (expected + 1) & 0xFFFF
            self._media_expected_seq = expected
            return
        distance = (seq - expected) & 0xFFFF
        if distance == 0 or distance >= 0x8000 or seq in self._media_ooo:
            self._ack(seq_bytes, channel=MEDIA_CHANNEL)
            self._media_duplicate_packets += 1
            return
        if (
            len(self._media_ooo) < MEDIA_OOO_MAX_PACKETS
            and self._media_ooo_bytes + len(payload) <= MEDIA_BUFFER_MAX_BYTES
        ):
            self._ack(seq_bytes, channel=MEDIA_CHANNEL)
            self._media_ooo[seq] = payload
            self._media_ooo_bytes += len(payload)
        else:
            # Leave unbuffered future packets unACKed so the camera retransmits
            # them once the missing earlier seq arrives and drains _media_ooo.
            self._media_dropped_frames += 1

    def read_media_frame(self, timeout: float = 2.0) -> MediaFrame | None:
        """Return the next queued channel-1 MediaFrame, pumping UDP up to timeout."""
        if self._hlp2p is not None or self.creds.transport_uid:
            raise OkamError("HLP2P channel-1 media demux is not yet verified")
        queued = self.pop_media_frame()
        if queued is not None:
            return queued
        if self.sock is None:
            raise OkamError("use session as a context manager")
        deadline = time.monotonic() + max(0.0, timeout)
        try:
            while time.monotonic() < deadline:
                remaining = max(0.01, min(0.25, deadline - time.monotonic()))
                self.sock.settimeout(remaining)
                try:
                    packet, address = self.sock.recvfrom(65535)
                except TimeoutError:
                    continue
                if address != self.peer:
                    continue
                plain = self.cipher.decrypt(packet)
                ptype = plain[:2]
                if ptype == b"\xf1\x41":
                    self.sock.sendto(packet, address)
                    continue
                if ptype == b"\xf1\x42":
                    self._send_p2p_rdy_ack(address)
                    continue
                if ptype == b"\xf1\x43":
                    continue
                if ptype == b"\xf1\xe0":
                    self.sock.sendto(self.cipher.encrypt(b"\xf1\xe1\x00\x00"), address)
                    continue
                if ptype == b"\xf1\xf0":
                    raise OkamError("camera closed P2P session")
                if ptype == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
                    if len(plain) >= 8:
                        self._ack(plain[6:8], channel=0)
                    continue
                if ptype == b"\xf1\xd0" and plain[4:6] == b"\xd1\x01":
                    self._handle_media_drw(plain, address, capture=True)
                    queued = self.pop_media_frame()
                    if queued is not None:
                        return queued
        except OSError as err:
            raise OkamError(f"P2P media socket error: {err}") from err
        return self.pop_media_frame()

    # -- low level -----------------------------------------------------------

    def _send_p2p_rdy_ack(self, address: tuple[str, int]) -> None:
        """Acknowledge CS2 P2pRdy (F1 42) with P2pRdyAck (F1 43 00 00)."""
        if self.sock is not None:
            self.sock.sendto(self.cipher.encrypt(b"\xf1\x43\x00\x00"), address)

    def __enter__(self) -> "OkamSession":
        self.ppp_fingerprint = ""
        self._seen_error_rx.clear()
        self._media_capture_enabled = False
        self.clear_media_queue()
        self._media_packets_rx = 0
        self._media_duplicate_packets = 0
        self._media_dropped_frames = 0
        self._media_invalid_headers = 0
        if self.creds.transport_uid:
            from .hlp2p import Hlp2pSession

            self._hlp2p = Hlp2pSession(self.creds, self.config)
            self._hlp2p.__enter__()
            return self
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.25)
        try:
            target = socket.gethostbyname(self.creds.host)
            key_order = build_pppp_key_order(self.p2p_key)
            candidates = [(key, P2PCipher(key)) for key in key_order]
            probes = [cipher.encrypt(b"\xf1\x30\x00\x00") for _, cipher in candidates]
            self.sock.sendto(probes[0], (target, P2P_PORT))
            start = time.monotonic()
            deadline = start + self.config.discovery_timeout
            fallback_after = start + min(0.5, self.config.discovery_timeout * 0.4)
            fallback_active = False
            last_probe = start
            probe_interval = 0.25

            def _send_probes(now_ts: float) -> None:
                nonlocal fallback_active, last_probe
                if not fallback_active and now_ts >= fallback_after and len(probes) > 1:
                    fallback_active = True
                targets = probes if fallback_active else probes[:1]
                for probe in targets:
                    self.sock.sendto(probe, (target, P2P_PORT))
                last_probe = now_ts

            while (now := time.monotonic()) < deadline:
                if (
                    not fallback_active
                    and now >= fallback_after
                    and len(probes) > 1
                ) or now - last_probe >= probe_interval:
                    _send_probes(now)
                try:
                    packet, address = self.sock.recvfrom(65535)
                except TimeoutError:
                    _send_probes(time.monotonic())
                    continue
                if address[0] != target:
                    continue
                post_rx = time.monotonic()
                if (
                    not fallback_active
                    and post_rx >= fallback_after
                    and len(probes) > 1
                ):
                    _send_probes(post_rx)
                active_candidates = candidates if fallback_active else candidates[:1]
                matched = match_pppp_discovery_reply(packet, active_candidates)
                if matched is None:
                    continue
                matched_key, matched_cipher, plain = matched
                self.ppp_fingerprint = extract_pppp_fingerprint(plain) or ""
                if (self.config.expected_fingerprint
                        and self.ppp_fingerprint != self.config.expected_fingerprint):
                    raise OkamError("Camera identity changed before authentication")
                self.p2p_key = matched_key
                self.cipher = matched_cipher
                if plain[:2] == b"\xf1\x41":
                    self.peer = address
                    self.sock.sendto(packet, self.peer)
                    self._authenticate_eye4()
                    return self
                if plain[:2] == b"\xf1\x42":
                    self.peer = address
                    self._send_p2p_rdy_ack(self.peer)
                    self._authenticate_eye4()
                    return self
                if plain[:2] == b"\xf1\x43":
                    self.peer = address
                    self._authenticate_eye4()
                    return self
            raise OkamError(f"no discovery response from {self.creds.host}")
        except OkamError:
            self.__exit__()
            raise
        except OSError as err:
            self.__exit__()
            raise OkamError(f"cannot reach {self.creds.host}: {err}") from err
        except Exception:
            self.__exit__()
            raise

    def authenticate_eye4(self, creds: Credentials | None = None) -> None:
        """Unlock DualAuthentication=2 sessions when a login_token is present."""
        target = creds if creds is not None else self.creds
        if not target.login_token or not target.user_id:
            return
        self.request(
            "eye4_authentication.cgi",
            [
                ("loginuse", "admin"),
                ("loginpas", target.owner_password),
                ("user", "admin"),
                ("pwd", target.device_password),
                ("userId", target.user_id),
                ("loginAccount", target.user_id),
                ("loginToken", target.login_token),
            ],
            expect="result=",
        )

    def _authenticate_eye4(self) -> None:
        """Unlock DualAuthentication=2 sessions using the session's credentials."""
        self.authenticate_eye4(self.creds)

    def abort(self) -> None:
        """Interrupt UDP from another thread. Only the worker resets session state."""
        transport = self._hlp2p
        sock = transport.sock if transport is not None else self.sock
        if sock is not None:
            # UDP close may wake a receiver only at its next socket timeout.
            # Native hostname resolution before sendto cannot be interrupted.
            try:
                sock.close()
            except OSError:
                pass

    def __exit__(self, *exc) -> None:
        self.ppp_fingerprint = ""
        self._seen_error_rx.clear()
        self._media_capture_enabled = False
        self.clear_media_queue()
        if self._hlp2p is not None:
            self._hlp2p.__exit__(*exc)
            self._hlp2p = None
            return
        if self.sock:
            if self.peer is not None:
                try:
                    self.sock.sendto(
                        self.cipher.encrypt(b"\xf1\xf0\x00\x00"),
                        self.peer,
                    )
                except OSError:
                    pass
            self.sock.close()
            self.sock = None
            self.peer = None

    def _send_control(self, request: bytes, seq: int) -> None:
        if self.sock is None or self.peer is None:
            raise OkamError("session is not open")
        inner = b"\xd1\x00" + seq.to_bytes(2, "big")
        inner += b"\x01\x0a\x00\x00" + len(request).to_bytes(4, "little") + request
        frame = b"\xf1\xd0" + len(inner).to_bytes(2, "big") + inner
        self.sock.sendto(self.cipher.encrypt(b"\xf1\xe0\x00\x00"), self.peer)
        self.sock.sendto(
            self.cipher.encrypt(b"\xf1\xd1\x00\x06\xd1\x07\x00\x01\xaa\xaa"), self.peer
        )
        self.sock.sendto(self.cipher.encrypt(frame), self.peer)

    def _ack(self, seq_bytes: bytes, channel: int = 0) -> None:
        if self.sock is None or self.peer is None:
            raise OkamError("session is not open")
        self.sock.sendto(
            self.cipher.encrypt(
                b"\xf1\xd1\x00\x06\xd1" + bytes([channel]) + b"\x00\x01" + seq_bytes
            ),
            self.peer,
        )

    # -- request/response ----------------------------------------------------

    def request(
        self,
        path: str,
        params: dict[str, str] | list[tuple[str, str]],
        expect: str = "result=",
        grace: float | None = None,
    ) -> str:
        """Send one CGI request, return the accumulated response body text.

        `expect` is a token the response body must contain. On a long-lived
        session the camera keeps re-sending duplicates of earlier frames; a
        response lacking the expected token is not accepted, so stale ACKs
        cannot be mistaken for the current answer.
        """
        if self._hlp2p is not None:
            return self._hlp2p.request(path, params, expect=expect, grace=grace)
        if self.sock is None:
            raise OkamError("use session as a context manager")
        query = encode_query(params)
        request = f"GET /{path}?{query}".encode() if "?" not in path else \
            f"GET /{path}{query}".encode()
        errors: list[str] = []
        replay = path.lstrip("/").partition("?")[0] not in SINGLE_SEND
        attempts = self.config.retries if replay else 1
        try:
            for attempt in range(attempts):
                try:
                    return self._request_once(request, expect, grace=grace, replay=replay)
                except OkamError as err:
                    errors.append(str(err))
        except OSError as err:
            raise OkamError(f"P2P session socket error: {err}") from err
        raise OkamError(f"request failed after {attempts} attempts: {errors[-1]}")

    def _request_once(
        self, request: bytes, expect: str, grace: float | None = None, *, replay: bool = True
    ) -> str:
        grace_window = self.config.grace_window if grace is None else grace
        # drain any stale frames already queued before asking (bounded so an
        # active ch1 video stream cannot prevent sending the next CGI, e.g. stop)
        self.sock.settimeout(0.01)  # type: ignore[union-attr]
        drain_deadline = time.monotonic() + 0.1
        drained = 0
        try:
            while drained < 256 and time.monotonic() < drain_deadline:
                packet, address = self.sock.recvfrom(65535)  # type: ignore[union-attr]
                drained += 1
                if self._handle_stale(packet, address):
                    continue
        except (TimeoutError, BlockingIOError):
            pass
        self.sock.settimeout(0.25)  # type: ignore[union-attr]
        self._seq += 1
        self._send_control(request, self._seq)
        last_command = time.monotonic()
        deadline = time.monotonic() + self.config.request_timeout
        last_rx = time.monotonic()
        body_parts: list[str] = []
        seen: set[bytes] = set()
        got_result = False
        while time.monotonic() < deadline:
            if got_result and time.monotonic() - last_rx > grace_window:
                break
            if got_result and grace_window < 0.25:
                self.sock.settimeout(max(0.02, grace_window))  # type: ignore[union-attr]
            try:
                packet, address = self.sock.recvfrom(65535)  # type: ignore[union-attr]
            except TimeoutError:
                if replay and not got_result and time.monotonic() - last_command > 0.8:
                    self._send_control(request, self._seq)
                    last_command = time.monotonic()
                continue
            if address != self.peer:
                continue
            plain = self.cipher.decrypt(packet)
            ptype = plain[:2]
            if ptype == b"\xf1\xd0" and plain[4:6] == b"\xd1\x01":
                self._handle_media_drw(
                    plain, address, capture=self._media_capture_enabled
                )
                if replay and not got_result and time.monotonic() - last_command > 0.8:
                    self._send_control(request, self._seq)
                    last_command = time.monotonic()
                continue
            last_rx = time.monotonic()
            if ptype == b"\xf1\x41":
                self.sock.sendto(packet, address)  # type: ignore[union-attr]
                continue
            if ptype == b"\xf1\x42":
                self._send_p2p_rdy_ack(address)
                continue
            if ptype == b"\xf1\x43":
                continue
            if ptype == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
                seq_bytes = plain[6:8]
                self._ack(seq_bytes)
                body = plain[16:]
                key = body[:32]
                if key in seen:
                    continue
                seen.add(key)
                text = body.decode("latin-1", "replace")
                if "result=-2" in text or "result= -2" in text:
                    err_key = (seq_bytes, key)
                    if err_key in self._seen_error_rx:
                        continue
                    self._seen_error_rx.add(err_key)
                    raise OkamError(
                        "camera rejected request (result=-2; login_token / "
                        "eye4_authentication required)"
                    )
                neg = re.search(r"\bresult\s*=\s*(-\d+)", text)
                if neg:
                    err_key = (seq_bytes, key)
                    if err_key in self._seen_error_rx:
                        continue
                    self._seen_error_rx.add(err_key)
                    raise OkamError(f"camera rejected request (result={neg.group(1)})")
                if expect in text:
                    got_result = True
                body_parts.append(text)
                # adaptive grace: short single-frame answers (acks, toggles)
                # are complete - return immediately instead of waiting the
                # grace window; long fragmented responses keep waiting
                if got_result and len(body_parts) == 1 and len(text) < 400:
                    break
        if not body_parts:
            raise OkamError("no response frames received")
        joined = "".join(body_parts)
        if expect not in joined:
            raise OkamError(f"response missing expected token {expect!r}")
        return joined

    def _handle_stale(self, packet: bytes, address) -> bool:
        """Ack whatever arrives during drain; the frame itself is discarded."""
        if address != self.peer:
            return True
        plain = self.cipher.decrypt(packet)
        if plain[:2] == b"\xf1\x42":
            self._send_p2p_rdy_ack(address)
        elif plain[:2] == b"\xf1\xd0" and plain[4:6] == b"\xd1\x01":
            self._handle_media_drw(
                plain, address, capture=self._media_capture_enabled
            )
        elif plain[:2] == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
            seq_bytes = plain[6:8]
            self._ack(seq_bytes)
            body = plain[16:]
            text = body.decode("latin-1", "replace")
            if re.search(r"\bresult\s*=\s*(-\d+)", text):
                self._seen_error_rx.add((seq_bytes, body[:32]))
        return True
