"""LAN discovery of O-KAM cameras (add-mode beacon / get_status probe)."""

from __future__ import annotations

import socket

from .cipher import P2PCipher

P2P_PORT = 32108


def discover(timeout: float = 2.0) -> list[str]:
    """Return LAN addresses of cameras that answer the P2P discovery beacon."""
    import time

    cipher = P2PCipher()
    found: set[str] = set()
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        last_send = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now - last_send >= 0.5:
                sock.sendto(
                    cipher.encrypt(b"\xf1\x30\x00\x00"),
                    ("255.255.255.255", P2P_PORT),
                )
                last_send = now
            try:
                packet, address = sock.recvfrom(2048)
            except TimeoutError:
                continue
            plain = cipher.decrypt(packet)
            if plain[:2] in (b"\xf1\x41", b"\xf1\x42", b"\xf1\x43"):
                found.add(address[0])
    return sorted(found)
