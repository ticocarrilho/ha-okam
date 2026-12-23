"""LAN discovery of O-KAM cameras (add-mode beacon / get_status probe)."""

from __future__ import annotations

import ipaddress
import select
import socket

from .cipher import P2PCipher

P2P_PORT = 32108
MAX_SUBNET_ADDRESSES = 256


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


def discover_hlp2p(timeout: float = 2.0) -> dict[str, str]:
    """Actively broadcast HLP2P (V4) `0x00` probes on UDP 65530 -> {ip: transport_uid}."""
    import time

    from .hlp2p import HLP2P_PORT, build_discovery_probe, decode_discovery_reply

    probe = build_discovery_probe()
    found: dict[str, str] = {}
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        last_send = 0.0
        while time.monotonic() < deadline:
            now = time.monotonic()
            if now - last_send >= 0.5:
                sock.sendto(probe, ("255.255.255.255", HLP2P_PORT))
                last_send = now
            try:
                packet, address = sock.recvfrom(2048)
            except TimeoutError:
                continue
            uid = decode_discovery_reply(packet)
            if uid:
                found[address[0]] = uid
    return found


def parse_subnet_cidr(raw: str) -> ipaddress.IPv4Network:
    """Parse a user-supplied IPv4 subnet like '192.168.20.0/24' or '192.168.20.*'."""
    text = raw.strip()
    if text.endswith(".*"):
        text = f"{text[:-2]}.0/24"
    net = ipaddress.ip_network(text, strict=False)
    if not isinstance(net, ipaddress.IPv4Network):
        raise ValueError("only IPv4 subnets are supported")
    if net.num_addresses > MAX_SUBNET_ADDRESSES:
        raise ValueError("subnet too large (max /24, 254 hosts)")
    return net


def discover_subnet(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str]]:
    """Unicast-probe an IPv4 subnet (up to /24) for PPPP (32108) and HLP2P (65530).

    Returns `(sorted_all_hosts, hlp2p_uids_by_host)`.
    """
    import time

    from .hlp2p import HLP2P_PORT, build_discovery_probe, decode_discovery_reply

    net = parse_subnet_cidr(cidr)
    cipher = P2PCipher()
    pppp_probe = cipher.encrypt(b"\xf1\x30\x00\x00")
    hlp2p_probe = build_discovery_probe()
    hosts = [str(ip) for ip in net.hosts()] or [str(net.network_address)]

    pppp_found: set[str] = set()
    hlp2p_found: dict[str, str] = {}

    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as pppp_sock,
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as hlp2p_sock,
    ):
        pppp_sock.setblocking(False)
        hlp2p_sock.setblocking(False)
        for ip in hosts:
            try:
                pppp_sock.sendto(pppp_probe, (ip, P2P_PORT))
            except OSError:
                pass
            try:
                hlp2p_sock.sendto(hlp2p_probe, (ip, HLP2P_PORT))
            except OSError:
                pass

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            readable, _, _ = select.select(
                [pppp_sock, hlp2p_sock], [], [], min(0.2, remaining)
            )
            for sock in readable:
                try:
                    packet, address = sock.recvfrom(2048)
                except OSError:
                    continue
                if sock is pppp_sock:
                    plain = cipher.decrypt(packet)
                    if plain[:2] in (b"\xf1\x41", b"\xf1\x42", b"\xf1\x43"):
                        pppp_found.add(address[0])
                else:
                    uid = decode_discovery_reply(packet)
                    if uid:
                        hlp2p_found[address[0]] = uid

    all_hosts = sorted(pppp_found | set(hlp2p_found))
    return all_hosts, hlp2p_found


def _usable_ipv4_subnet(raw_ip: str) -> str | None:
    try:
        addr = ipaddress.IPv4Address(raw_ip)
    except ValueError:
        return None
    if (
        addr.is_loopback
        or addr.is_unspecified
        or addr.packed[0] == 0
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
    ):
        return None
    return str(ipaddress.ip_network(f"{addr}/24", strict=False))


def local_primary_subnet() -> str | None:
    """Return this host's primary outbound IPv4 `/24` CIDR, or None."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            # UDP connect selects the outbound interface without sending packets.
            sock.connect(("192.0.2.1", 80))
            subnet = _usable_ipv4_subnet(sock.getsockname()[0])
            if subnet:
                return subnet
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            subnet = _usable_ipv4_subnet(str(info[4][0]))
            if subnet:
                return subnet
    except OSError:
        pass
    return None
