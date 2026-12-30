"""HLP2P (VeePai P2P v4) local UDP transport on port 65530.

Newer O-KAM / VeePai cameras use HLP2P (UDP 65530 handshake -> dynamic peer
port -> AES-128-CBC encrypted `0x0d` frames) instead of the older PPPP
(`32108` / `vstarcam2019`) transport. The inner CGI layer (`get_status.cgi`,
`decoder_control.cgi`, `camera_control.cgi`, `trans_cmd_string.cgi`, etc.) is
100% identical to PPPP, and because UDP 65530 + dynamic port are both
client-initiated, HLP2P traverses NAT / double-NAT / VPNs without firewall rules.
"""

from __future__ import annotations

import hashlib
import os
import re
import socket
import struct
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .session import SINGLE_SEND, Credentials, OkamError, SessionConfig, encode_query

HLP2P_PORT = 65530
_HLP2P_SDK_VER = struct.pack("<I", 0x01352841)
_HLP2P_APP_ID = 10000011
_HLP2P_TAIL = bytes.fromhex("caa2632f")

# Static HLP2P key/IV schedule derived from MD5(b"\x00" * 61) + "10000011"
_H1 = hashlib.md5(b"\x00" * 61).hexdigest().upper().encode("ascii")
_H2 = (
    hashlib.md5(_H1[:3] + _H1[:14] + _H1[:17] + _H1[:20] + _H1[:24])
    .hexdigest()
    .upper()
    .encode("ascii")
)
_HLP2P_IV = _H2[:16]
_HLP2P_SALT_45C = _H2[16:24]
_HLP2P_SALT_465 = _H2[24:32]
_HLP2P_KEY_418 = hashlib.md5(str(_HLP2P_APP_ID).encode("ascii") + _HLP2P_SALT_45C).digest()

_TRANSPORT_UID_RE = re.compile(r"^([A-Z]{4})-?(\d{5,8})(?:-?[A-Z0-9]+)?$")


def _aes_enc(key: bytes, plaintext: bytes) -> bytes:
    enc = Cipher(algorithms.AES(key), modes.CBC(_HLP2P_IV)).encryptor()
    return enc.update(plaintext) + enc.finalize()


def _aes_dec(key: bytes, ciphertext: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.CBC(_HLP2P_IV)).decryptor()
    return dec.update(ciphertext) + dec.finalize()


def parse_transport_uid(uid: str) -> tuple[bytes, int] | None:
    """Parse a transport UID like 'VPTN-000123-ABCDE' or 'VPTN000123' -> (b'VPTN', 123)."""
    m = _TRANSPORT_UID_RE.match(uid.strip().upper())
    if not m:
        return None
    return m.group(1).encode("ascii"), int(m.group(2))


def decode_beacon(packet: bytes) -> tuple[str, bytes, int] | None:
    """Decode a 17-byte HLP2P UDP 65530 LAN beacon -> ('VPTN-000123', b'VPTN', 123)."""
    if len(packet) != 17 or packet[0] != 0x03:
        return None
    pt = _aes_dec(_HLP2P_KEY_418, packet[1:17])
    app_id, _zero, pfx, num = struct.unpack("<II4sI", pt)
    if app_id != _HLP2P_APP_ID:
        return None
    try:
        pfx_str = pfx.decode("ascii")
    except UnicodeDecodeError:
        return None
    if not pfx_str.isalpha():
        return None
    return f"{pfx_str}-{num:06d}", pfx, num


def build_discovery_probe() -> bytes:
    """Build a 17-byte HLP2P `0x00` active discovery probe for UDP 65530."""
    tok = struct.unpack("<I", os.urandom(4))[0]
    pt = struct.pack("<IIII", _HLP2P_APP_ID, tok, 0, 0)
    return b"\x00" + _aes_enc(_HLP2P_KEY_418, pt)


def decode_discovery_reply(packet: bytes) -> str | None:
    """Decode a 22-byte HLP2P `0x01` discovery reply -> 'VPTN-000123'."""
    if len(packet) < 17 or packet[0] != 0x01:
        return None
    pt = _aes_dec(_HLP2P_KEY_418, packet[1:17])
    app_id = struct.unpack("<I", pt[:4])[0]
    if app_id != _HLP2P_APP_ID:
        return None
    try:
        uid_part = pt[4:16].decode("ascii").strip("\x00")
    except UnicodeDecodeError:
        return None
    parsed = parse_transport_uid(uid_part)
    if parsed is None:
        return None
    pfx, num = parsed
    return f"{pfx.decode('ascii')}-{num:06d}"


def probe_hlp2p(host: str, *, timeout: float = 1.5) -> str | None:
    """Unicast HLP2P `0x00` probe to `<host>:65530` -> transport UID or None.

    Works across routed subnets, VLANs, double-NAT, and VPNs with zero cloud calls.
    """
    probe = build_discovery_probe()
    deadline = time.monotonic() + timeout
    try:
        target = socket.gethostbyname(host)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(0.35)
            while time.monotonic() < deadline:
                sock.sendto(probe, (target, HLP2P_PORT))
                try:
                    pkt, _addr = sock.recvfrom(2048)
                except TimeoutError:
                    continue
                if _addr[0] != target:
                    continue
                uid = decode_discovery_reply(pkt)
                if uid:
                    return uid
    except OSError:
        return None
    return None


class Hlp2pSession:
    """One HLP2P (V4) UDP session: 65530 handshake -> 0x12 open -> AES-CBC CGI."""

    def __init__(
        self,
        credentials: Credentials,
        config: SessionConfig | None = None,
    ) -> None:
        self.creds = credentials
        self.config = config or SessionConfig()
        self.sock: socket.socket | None = None
        self.peer: tuple[str, int] | None = None
        self._seq = 0
        self._sess_key: bytes = b""

    def _session_key(self, cid: int) -> bytes:
        s_buf = (str(cid).encode("ascii") + b"\x00" * 8)[:8]
        return hashlib.md5(s_buf + _HLP2P_KEY_418 + _HLP2P_SALT_465).digest()

    def __enter__(self) -> "Hlp2pSession":
        parsed = parse_transport_uid(self.creds.transport_uid or self.creds.vuid)
        if parsed is None:
            raise OkamError(
                f"HLP2P requires a valid transport UID (got {self.creds.transport_uid!r})"
            )
        vuid_pfx, vuid_num = parsed
        token = struct.unpack("<I", os.urandom(4))[0]
        cid = struct.unpack("<I", os.urandom(4))[0] & 0x0FFFFFFF
        if cid == 0:
            cid = 1
        self._sess_key = self._session_key(cid)

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(0.35)
        try:
            target = socket.gethostbyname(self.creds.host)
            # 1. UDP 65530 handshake -> dynamic peer port
            p05_pt = struct.pack("<II4sI", _HLP2P_APP_ID, token, vuid_pfx, vuid_num)
            p05 = b"\x05" + _aes_enc(_HLP2P_KEY_418, p05_pt) + _HLP2P_SDK_VER
            peer_port: int | None = None
            deadline = time.monotonic() + self.config.discovery_timeout
            while time.monotonic() < deadline:
                self.sock.sendto(p05, (target, HLP2P_PORT))
                try:
                    pkt, _addr = self.sock.recvfrom(4096)
                except TimeoutError:
                    continue
                if _addr[0] == target and len(pkt) == 3 and pkt[0] == 0x05:
                    peer_port = struct.unpack("<H", pkt[1:3])[0]
                    break
            if peer_port is None:
                raise OkamError(f"no HLP2P discovery response from {self.creds.host}")
            self.peer = (target, peer_port)

            # 2. Session open (0x12) on assigned peer port
            p12 = (
                b"\x12"
                + struct.pack("<4sIII", vuid_pfx, vuid_num, token, cid)
                + _HLP2P_SDK_VER
                + _HLP2P_TAIL
            )
            opened = False
            open_deadline = time.monotonic() + min(3.0, self.config.discovery_timeout)
            while time.monotonic() < open_deadline:
                self.sock.sendto(p12, self.peer)
                try:
                    pkt, _addr = self.sock.recvfrom(4096)
                except TimeoutError:
                    continue
                if _addr == self.peer and pkt and pkt[0] == 0x12:
                    opened = True
                    break
            if not opened:
                raise OkamError(f"HLP2P session open failed on {self.creds.host}:{peer_port}")

            # 3. Initial keepalive + Eye4 auth if token present
            self.sock.sendto(b"\x0b\x00\x00", self.peer)
            self._authenticate_eye4()
            return self
        except OkamError:
            self.sock.close()
            self.sock = None
            raise
        except OSError as err:
            self.sock.close()
            self.sock = None
            raise OkamError(f"cannot reach {self.creds.host}: {err}") from err
        except Exception:
            self.sock.close()
            self.sock = None
            raise

    def __exit__(self, *exc) -> None:
        if self.sock:
            if self.peer:
                try:
                    self.sock.sendto(b"\x0a", self.peer)
                except OSError:
                    pass
            self.sock.close()
            self.sock = None

    def _authenticate_eye4(self) -> None:
        if not self.creds.login_token or not self.creds.user_id:
            return
        self.request(
            "eye4_authentication.cgi",
            [
                ("loginuse", "admin"),
                ("loginpas", self.creds.owner_password),
                ("user", "admin"),
                ("pwd", self.creds.device_password),
                ("userId", self.creds.user_id),
                ("loginAccount", self.creds.user_id),
                ("loginToken", self.creds.login_token),
            ],
            expect="result=",
        )

    def _wrap_0d(self, raw: bytes) -> bytes:
        seq = self._seq
        self._seq = (self._seq + 1) & 0xFFFF
        inner = b"\xfa" + struct.pack("!I", len(raw)) + raw
        pad_len = ((len(inner) // 16) + 1) * 16
        ct = _aes_enc(self._sess_key, inner.ljust(pad_len, b"\x00"))
        hdr = (
            b"\x0d"
            + struct.pack("!HH", seq, 0)
            + struct.pack("!HH", seq, len(ct) + 9)
            + b"\x00\x00\x00\x01\x01"
        )
        return hdr + ct

    def _send_ack(self, pkt_seq: int) -> None:
        if self.sock and self.peer:
            ack = b"\x0d" + struct.pack("!HBH", pkt_seq, 0x08, 0) + b"\x00\x00\x00\x00\x00"
            try:
                self.sock.sendto(ack, self.peer)
            except OSError:
                pass

    def _decrypt_reassembled(self, blob: bytes) -> str | None:
        if len(blob) < 17 or blob[0] != 0x01:
            return None
        ct = blob[1:]
        if len(ct) % 16 != 0:
            ct = ct[: (len(ct) // 16) * 16]
        if not ct:
            return None
        pt = _aes_dec(self._sess_key, ct)
        if pt[0] != 0xFA:
            return None
        plen = struct.unpack("!I", pt[1:5])[0]
        raw = pt[5 : 5 + plen]
        # Strip optional 8-byte CGI header (01 0a 00 00 <len>)
        if len(raw) >= 8 and raw[:2] == b"\x01\x0a":
            raw = raw[8:]
        elif b"var " in raw[:24] or b"result=" in raw[:24]:
            idx = raw.find(b"var ")
            if idx == -1 or (b"result=" in raw[:idx]):
                idx = raw.find(b"result=")
            if idx > 0:
                raw = raw[idx:]
        return raw.decode("latin1", errors="replace")

    def request(
        self,
        path: str,
        params: dict[str, str] | list[tuple[str, str]],
        expect: str = "result=",
        grace: float | None = None,
    ) -> str:
        """Send a CGI request over HLP2P and return the reassembled response body."""
        if self.sock is None or self.peer is None:
            raise OkamError("HLP2P session is not open")
        grace_window = (
            min(0.3, self.config.grace_window) if grace is None else grace
        )
        req_bytes = f"GET /{path.lstrip('/')}?{encode_query(params)}".encode("utf-8")
        hdr_8 = b"\x01\x0a\x00\x00" + struct.pack("<I", len(req_bytes))

        # Drain any stale frames before issuing the new request
        try:
            self.sock.settimeout(0.01)
            drain_deadline = time.monotonic() + 0.1
            while time.monotonic() < drain_deadline:
                try:
                    self.sock.recvfrom(65535)
                except TimeoutError:
                    break

            self.sock.settimeout(0.25)
            attempts = (
                1
                if path.lstrip("/").partition("?")[0] in SINGLE_SEND
                else self.config.retries
            )
            for attempt in range(attempts):
                f_hdr = self._wrap_0d(hdr_8)
                f_req = self._wrap_0d(req_bytes)
                self.sock.sendto(b"\x0b\x00\x00", self.peer)
                self.sock.sendto(f_hdr, self.peer)
                self.sock.sendto(f_req, self.peer)

                deadline = time.monotonic() + self.config.request_timeout
                grace_until: float | None = None
                frags: dict[int, tuple[int, dict[int, bytes]]] = {}
                decoded_chunks: list[str] = []
                seen_fseq: set[int] = set()

                while time.monotonic() < deadline:
                    if grace_until is not None and time.monotonic() >= grace_until:
                        break
                    if grace_until is not None and grace_window < 0.25:
                        self.sock.settimeout(max(0.02, grace_window))
                    try:
                        pkt, _addr = self.sock.recvfrom(65535)
                    except TimeoutError:
                        continue
                    if _addr != self.peer or not pkt:
                        continue
                    if pkt[0] == 0x0B:
                        self.sock.sendto(b"\x0c", self.peer)
                        continue
                    if pkt[0] != 0x0D or len(pkt) < 14:
                        continue
                    # Control channel only (pkt[3] == 0)
                    if pkt[3] != 0:
                        continue
                    pkt_seq = struct.unpack("!H", pkt[1:3])[0]
                    self._send_ack(pkt_seq)
                    fseq = struct.unpack("!H", pkt[5:7])[0]
                    frag_idx = struct.unpack("!H", pkt[9:11])[0]
                    frag_cnt = struct.unpack("!H", pkt[11:13])[0]
                    if frag_cnt == 0 or frag_idx >= frag_cnt or fseq in seen_fseq:
                        continue
                    entry = frags.setdefault(fseq, (frag_cnt, {}))
                    entry[1][frag_idx] = pkt[13:]
                    if len(entry[1]) == frag_cnt:
                        seen_fseq.add(fseq)
                        blob = b"".join(entry[1][i] for i in range(frag_cnt))
                        text = self._decrypt_reassembled(blob)
                        if text and text not in decoded_chunks:
                            decoded_chunks.append(text)
                            combined = "\n".join(decoded_chunks)
                            if re.search(r"result=\s*-\d+", combined):
                                raise OkamError(f"{path} failed: {combined.strip()[:120]}")
                            if expect in combined:
                                grace_until = time.monotonic() + grace_window
                if decoded_chunks:
                    combined = "\n".join(decoded_chunks)
                    if expect in combined or "result=" in combined:
                        return combined
                if attempt + 1 < attempts:
                    continue
        except OSError as err:
            raise OkamError(f"HLP2P session socket error: {err}") from err
        raise OkamError(f"no HLP2P response for {path}")
