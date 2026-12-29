"""Local TCP 9001 NVR command client (OSD overlay & status).

Protocol verified live on ZH161.8.53.31 (PPPP) and 10.201.120.54 (HLP2P):
- 20-byte header: <IIIII (magic=0x5a6b7c8d, cmd, payload_len, ssrc, crc32(hdr[:16]))
- Login (cmd 0x1000) XOR-encrypted with static 16-byte key, returns {"key": <int>}
- Post-login frames XOR-encrypted with MD5("tVsipKer(c:%08x.s:%08x)" % (0, key))
- get_osd = 0x2017, set_osd = 0x2018
"""

from __future__ import annotations

import hashlib
import json
import socket
import struct
import time
import zlib
from dataclasses import dataclass

NVR_PORT = 9001
NVR_MAGIC = 0x5A6B7C8D
NVR_MAX_PACKET = 0x4000
NVR_LOGIN_KEY = bytes.fromhex("462ae3bb62a646e1c5f4b6a1f96f6eaa")

CMD_LOGIN = 0x1000
CMD_GET_STATUS = 0x1011
CMD_GET_OSD = 0x2017
CMD_SET_OSD = 0x2018

MAX_OSD_TEXT_LEN = 48


class NvrError(RuntimeError):
    """Raised when a TCP 9001 NVR command fails."""


@dataclass
class OsdConfig:
    """On-screen display overlay configuration burned into the H.264 stream."""

    alias: str = ""
    name_enable: bool = False
    date_enable: bool = True
    name_pos: int = 3
    date_pos: int = 0

    @classmethod
    def from_payload(cls, data: dict) -> OsdConfig:
        return cls(
            alias=str(data.get("alias", "")),
            name_enable=bool(int(data.get("NameEnable", 0))),
            date_enable=bool(int(data.get("DateEnable", 1))),
            name_pos=int(data.get("eNamePos", 3)),
            date_pos=int(data.get("eDatePos", 0)),
        )

    def to_payload(self) -> dict[str, str | int]:
        return {
            "alias": self.alias[:MAX_OSD_TEXT_LEN],
            "NameEnable": 1 if self.name_enable else 0,
            "DateEnable": 1 if self.date_enable else 0,
            "eNamePos": max(0, min(3, int(self.name_pos))),
            "eDatePos": max(0, min(3, int(self.date_pos))),
        }


def xor_crypt(data: bytes, key: bytes) -> bytes:
    """Apply repeating-key XOR cipher (identical in both directions)."""
    klen = len(key)
    return bytes(b ^ key[i % klen] for i, b in enumerate(data))


def derive_session_key(key_int: int, device_id: int = 0) -> bytes:
    """Derive the 16-byte post-login XOR key from the login reply integer."""
    seed = b"tVsipKer(c:%08x.s:%08x)" % (device_id & 0xFFFFFFFF, key_int & 0xFFFFFFFF)
    return hashlib.md5(seed).digest()


def build_frame(cmd: int, body: bytes, key: bytes, ssrc: int = 0) -> bytes:
    """Build a framed, CRC32-protected, XOR-encrypted TCP 9001 packet."""
    enc = xor_crypt(body, key)
    if len(enc) + 20 >= NVR_MAX_PACKET:
        raise NvrError(f"NVR payload too large: {len(enc)} bytes")
    hdr16 = struct.pack("<IIII", NVR_MAGIC, cmd, len(enc), ssrc & 0xFFFFFFFF)
    crc = zlib.crc32(hdr16) & 0xFFFFFFFF
    return hdr16 + struct.pack("<I", crc) + enc


def _recv_exact(sock: socket.socket, n: int, deadline: float | None) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("NVR frame deadline expired")
            sock.settimeout(remaining)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise NvrError("NVR connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(sock: socket.socket, *, deadline: float | None = None) -> tuple[int, int, bytes]:
    """Read and validate one TCP 9001 frame; returns (cmd, ssrc, encrypted_body)."""
    hdr = _recv_exact(sock, 20, deadline)
    magic, cmd, plen, ssrc, crc = struct.unpack("<IIIII", hdr)
    if magic != NVR_MAGIC:
        raise NvrError(f"Bad NVR magic: 0x{magic:08x}")
    if (zlib.crc32(hdr[:16]) & 0xFFFFFFFF) != crc:
        raise NvrError("NVR header CRC mismatch")
    if plen + 20 >= NVR_MAX_PACKET:
        raise NvrError(f"Invalid NVR payload length: {plen}")
    body = _recv_exact(sock, plen, deadline) if plen else b""
    return cmd, ssrc, body


def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("NVR operation deadline expired")
    return remaining


class OkamNvrClient:
    """Short-lived TCP 9001 client for local NVR commands (OSD overlay)."""

    def __init__(self, host: str, port: int = NVR_PORT, timeout: float = 3.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout

    def _run(self, cmd: int, payload: dict | None = None) -> tuple[int, bytes]:
        try:
            deadline = time.monotonic() + self.timeout
            with socket.create_connection(
                (self.host, self.port), timeout=_remaining_timeout(deadline)
            ) as sock:
                sock.settimeout(_remaining_timeout(deadline))
                login_body = b'{"key":0,"user":"admin","passwd":"123456"}'
                sock.sendall(build_frame(CMD_LOGIN, login_body, NVR_LOGIN_KEY))
                _, login_ssrc, login_enc = read_frame(sock, deadline=deadline)
                if login_ssrc != 0:
                    raise NvrError(f"NVR login rejected (ssrc={login_ssrc})")
                login_json = json.loads(xor_crypt(login_enc, NVR_LOGIN_KEY).decode("utf-8"))
                session_key = derive_session_key(int(login_json["key"]))

                body = (
                    json.dumps(payload, separators=(",", ":")).encode("utf-8")
                    if payload is not None
                    else b""
                )
                sock.settimeout(_remaining_timeout(deadline))
                sock.sendall(build_frame(cmd, body, session_key))
                _, resp_ssrc, resp_enc = read_frame(sock, deadline=deadline)
                return resp_ssrc, xor_crypt(resp_enc, session_key)
        except (OSError, ValueError, KeyError) as err:
            raise NvrError(f"NVR {self.host}:{self.port} failed: {err}") from err

    def get_osd(self) -> OsdConfig:
        """Read current live OSD configuration (cmd 0x2017)."""
        ssrc, raw = self._run(CMD_GET_OSD)
        if ssrc != 0 or not raw:
            raise NvrError(f"get_osd failed (ssrc={ssrc})")
        try:
            return OsdConfig.from_payload(json.loads(raw.decode("utf-8")))
        except (ValueError, UnicodeDecodeError) as err:
            raise NvrError(f"Invalid get_osd JSON: {err}") from err

    def set_osd(self, osd: OsdConfig) -> None:
        """Update live H.264 OSD overlay without rebooting (cmd 0x2018)."""
        ssrc, _ = self._run(CMD_SET_OSD, osd.to_payload())
        if ssrc != 0:
            raise NvrError(f"set_osd rejected (ssrc={ssrc})")
