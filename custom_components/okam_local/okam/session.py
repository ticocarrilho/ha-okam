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
import time
from dataclasses import dataclass
from urllib.parse import quote

from .cipher import (
    DEFAULT_P2P_KEY,
    P2PCipher,
    build_pppp_key_order,
    match_pppp_discovery_reply,
    normalize_p2p_key,
)

P2P_PORT = 32108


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

    # -- low level -----------------------------------------------------------

    def _send_p2p_rdy_ack(self, address: tuple[str, int]) -> None:
        """Acknowledge CS2 P2pRdy (F1 42) with P2pRdyAck (F1 43 00 00)."""
        if self.sock is not None:
            self.sock.sendto(self.cipher.encrypt(b"\xf1\x43\x00\x00"), address)

    def __enter__(self) -> "OkamSession":
        self._seen_error_rx.clear()
        if self.creds.transport_uid:
            from .hlp2p import Hlp2pSession

            self._hlp2p = Hlp2pSession(self.creds, self.config)
            self._hlp2p.__enter__()
            return self
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.25)
        try:
            key_order = build_pppp_key_order(self.p2p_key)
            candidates = [(key, P2PCipher(key)) for key in key_order]
            probes = [cipher.encrypt(b"\xf1\x30\x00\x00") for _, cipher in candidates]
            self.sock.sendto(probes[0], (self.creds.host, P2P_PORT))
            start = time.monotonic()
            deadline = start + self.config.discovery_timeout
            fallback_after = start + min(0.5, self.config.discovery_timeout * 0.4)
            fallback_active = False
            while time.monotonic() < deadline:
                try:
                    packet, address = self.sock.recvfrom(65535)
                except TimeoutError:
                    if (
                        not fallback_active
                        and time.monotonic() >= fallback_after
                        and len(probes) > 1
                    ):
                        fallback_active = True
                    if fallback_active:
                        for probe in probes:
                            self.sock.sendto(probe, (self.creds.host, P2P_PORT))
                    else:
                        self.sock.sendto(probes[0], (self.creds.host, P2P_PORT))
                    continue
                active_candidates = candidates if fallback_active else candidates[:1]
                matched = match_pppp_discovery_reply(packet, active_candidates)
                if matched is None:
                    continue
                matched_key, matched_cipher, plain = matched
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

    def __exit__(self, *exc) -> None:
        self._seen_error_rx.clear()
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

    def _ack(self, seq_bytes: bytes) -> None:
        if self.sock is None or self.peer is None:
            raise OkamError("session is not open")
        self.sock.sendto(
            self.cipher.encrypt(b"\xf1\xd1\x00\x06\xd1\x00\x00\x01" + seq_bytes),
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
        for attempt in range(1, self.config.retries + 1):
            try:
                return self._request_once(request, expect, grace=grace)
            except OkamError as err:
                errors.append(str(err))
        raise OkamError(f"request failed after {self.config.retries} attempts: {errors[-1]}")

    def _request_once(
        self, request: bytes, expect: str, grace: float | None = None
    ) -> str:
        grace_window = self.config.grace_window if grace is None else grace
        # drain any stale frames already queued before asking
        self.sock.settimeout(0.01)  # type: ignore[union-attr]
        try:
            while True:
                packet, address = self.sock.recvfrom(65535)  # type: ignore[union-attr]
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
                if not got_result and time.monotonic() - last_command > 0.8:
                    self._send_control(request, self._seq)
                    last_command = time.monotonic()
                continue
            last_rx = time.monotonic()
            plain = self.cipher.decrypt(packet)
            ptype = plain[:2]
            if ptype == b"\xf1\x41":
                self.peer = address
                self.sock.sendto(packet, address)  # type: ignore[union-attr]
                continue
            if ptype == b"\xf1\x42":
                self.peer = address
                self._send_p2p_rdy_ack(address)
                continue
            if ptype == b"\xf1\x43":
                self.peer = address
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
        plain = self.cipher.decrypt(packet)
        if plain[:2] == b"\xf1\x42":
            self.peer = address
            self._send_p2p_rdy_ack(address)
        elif plain[:2] == b"\xf1\x43":
            self.peer = address
        elif plain[:2] == b"\xf1\xd0" and plain[4:6] == b"\xd1\x00":
            seq_bytes = plain[6:8]
            self._ack(seq_bytes)
            body = plain[16:]
            text = body.decode("latin-1", "replace")
            if re.search(r"\bresult\s*=\s*(-\d+)", text):
                self._seen_error_rx.add((seq_bytes, body[:32]))
        return True
