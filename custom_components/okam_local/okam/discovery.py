"""LAN discovery of O-KAM cameras (add-mode beacon / get_status probe)."""

from __future__ import annotations

import hashlib
import ipaddress
import select
import socket

from .cipher import P2PCipher

P2P_PORT = 32108
MAX_SUBNET_ADDRESSES = 256
PPP_FINGERPRINT_PREFIX = "ppp:"


def extract_pppp_fingerprint(plain: bytes) -> str | None:
    """Return truncated SHA-256 hex digest of the payload after header + vendor tag.

    Empirical shape guard (observed on ZH161.8.53.31: 24-byte reply with header
    ``f1 41 00 14``, 4-byte ASCII vendor tag ``VSTJ``, then 16 bytes of stable
    device-specific bytes + trailing zeros): accepts ``f1 41``, third byte
    ``0x00``, fourth byte equal to ``len(plain) - 4``, total length in
    ``16..40`` bytes, and at least one non-zero byte in ``plain[8:]``. All
    guards run on the raw ``plain`` bytes before hashing. The 4-byte vendor tag
    (``plain[4:8]``) is deliberately excluded so identity rests only on
    ``plain[8:]`` (may vary by vendor/batch). Returns the first 32 lowercase hex
    chars (128 bits) of ``sha256(plain[8:])`` regardless of reply length; raw
    bytes are never returned or stored.
    """
    if (
        16 <= len(plain) <= 40
        and plain[:2] == b"\xf1\x41"
        and plain[2] == 0
        and plain[3] == len(plain) - 4
        and any(plain[8:])
    ):
        return hashlib.sha256(plain[8:]).hexdigest()[:32]
    return None


def format_pppp_fingerprint_key(fingerprint: str) -> str:
    """Return namespaced identity key (``ppp:<hex>``) for a PPPP fingerprint."""
    fp = (fingerprint or "").strip().lower()
    if not fp:
        return ""
    if fp.startswith(PPP_FINGERPRINT_PREFIX):
        return fp
    return f"{PPP_FINGERPRINT_PREFIX}{fp}"


def discover_pppp_with_fingerprints(
    timeout: float = 2.0,
) -> tuple[list[str], dict[str, str]]:
    """Return `(sorted_hosts, ppp_fingerprints)` for PPPP discovery replies.

    Fingerprints are 32-char lowercase hex truncated SHA-256 digests of the
    payload after the 4-byte header and 4-byte vendor tag (``plain[8:]``) from
    decrypted ``f1 41`` replies passing `extract_pppp_fingerprint` (raw bytes
    are never stored). If a host sends multiple differing replies during one
    scan, the first-seen fingerprint is kept.
    """
    import time

    cipher = P2PCipher()
    found: set[str] = set()
    fingerprints: dict[str, str] = {}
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
                host = address[0]
                found.add(host)
                if host not in fingerprints:
                    fp = extract_pppp_fingerprint(plain)
                    if fp:
                        fingerprints[host] = fp
    return sorted(found), fingerprints


def discover(timeout: float = 2.0) -> list[str]:
    """Return LAN addresses of cameras that answer the P2P discovery beacon."""
    hosts, _fingerprints = discover_pppp_with_fingerprints(timeout)
    return hosts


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


def merge_discovery(
    pppp_hosts: list[str] | set[str],
    hlp2p_uids: dict[str, str],
) -> tuple[list[str], dict[str, str]]:
    """Merge PPPP hosts and HLP2P {ip: transport_uid} replies, deduping by UID.

    When the same non-empty transport UID is reported on multiple IPs, the
    first host in sorted order is kept.
    """
    all_hosts = sorted(set(pppp_hosts) | set(hlp2p_uids))
    seen_uids: set[str] = set()
    merged_hosts: list[str] = []
    merged_uids: dict[str, str] = {}
    for host in all_hosts:
        uid = (hlp2p_uids.get(host) or "").strip()
        if uid:
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            merged_uids[host] = uid
        merged_hosts.append(host)
    return merged_hosts, merged_uids


def merge_discovery_with_fingerprints(
    pppp_hosts: list[str] | set[str],
    hlp2p_uids: dict[str, str],
    ppp_fingerprints: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Merge PPPP hosts, HLP2P UIDs, and PPPP fingerprints with strict separation.

    - Dedupes by non-empty HLP2P ``transport_uid`` first (first sorted host kept).
    - For hosts without an HLP2P ``transport_uid``, dedupes by non-empty PPPP
      fingerprint (first sorted host kept).
    - PPPP fingerprints are NEVER placed into the returned HLP2P UID map.
    """
    raw_fps = ppp_fingerprints or {}
    all_hosts = sorted(set(pppp_hosts) | set(hlp2p_uids) | set(raw_fps))
    seen_uids: set[str] = set()
    seen_fps: set[str] = set()
    merged_hosts: list[str] = []
    merged_uids: dict[str, str] = {}
    merged_fps: dict[str, str] = {}
    for host in all_hosts:
        uid = (hlp2p_uids.get(host) or "").strip()
        fp = (raw_fps.get(host) or "").strip().lower()
        if uid:
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            merged_uids[host] = uid
        elif fp:
            if fp in seen_fps:
                continue
            seen_fps.add(fp)
        if fp:
            merged_fps[host] = fp
        merged_hosts.append(host)
    return merged_hosts, merged_uids, merged_fps


def filter_unconfigured_with_fingerprints(
    hosts: list[str],
    hlp2p_uids: dict[str, str],
    configured_hosts: set[str],
    configured_uids: set[str],
    ppp_fingerprints: dict[str, str] | None = None,
    configured_host_fps: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Drop discovered cameras matching configured host, HLP2P UID, or PPPP fingerprint.

    - A discovered host whose namespaced PPPP fingerprint (``ppp:<hex>``) is in
      ``configured_uids`` is filtered even at a new IP.
    - A discovered host that matches ``configured_hosts`` is NOT filtered when
      both the scan and the configured entry have non-empty PPPP fingerprints
      for that IP and they differ (different camera at the same IP).
    - Returned HLP2P UID map contains genuine HLP2P UIDs only.
    """
    raw_fps = ppp_fingerprints or {}
    stored_host_fps = configured_host_fps or {}
    out_hosts: list[str] = []
    out_uids: dict[str, str] = {}
    out_fps: dict[str, str] = {}
    seen_uids: set[str] = set()
    seen_fps: set[str] = set()
    for host in sorted(set(hosts)):
        uid = (hlp2p_uids.get(host) or "").strip()
        fp = (raw_fps.get(host) or "").strip().lower()
        fp_key = format_pppp_fingerprint_key(fp)
        if uid and uid in configured_uids:
            continue
        if fp_key and fp_key in configured_uids:
            continue
        if host in configured_hosts:
            stored_fp = (stored_host_fps.get(host) or "").strip().lower()
            if not (fp and stored_fp and fp != stored_fp):
                continue
        if uid:
            if uid in seen_uids:
                continue
            seen_uids.add(uid)
            out_uids[host] = uid
        elif fp:
            if fp in seen_fps:
                continue
            seen_fps.add(fp)
        if fp:
            out_fps[host] = fp
        out_hosts.append(host)
    return out_hosts, out_uids, out_fps


def filter_unconfigured_cameras(
    hosts: list[str],
    hlp2p_uids: dict[str, str],
    configured_hosts: set[str],
    configured_uids: set[str],
) -> tuple[list[str], dict[str, str]]:
    """Drop discovered cameras whose host or UID matches an existing entry."""
    out_hosts, out_uids, _out_fps = filter_unconfigured_with_fingerprints(
        hosts, hlp2p_uids, configured_hosts, configured_uids
    )
    return out_hosts, out_uids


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


def discover_subnet_with_fingerprints(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Unicast-probe an IPv4 subnet (up to /24) for PPPP (32108) and HLP2P (65530).

    Returns `(sorted_all_hosts, hlp2p_uids_by_host, ppp_fingerprints_by_host)`.
    If a host sends multiple differing PPPP ``f1 41`` replies during one scan,
    the first-seen fingerprint is kept.
    """
    import time

    from .hlp2p import HLP2P_PORT, build_discovery_probe, decode_discovery_reply

    net = parse_subnet_cidr(cidr)
    cipher = P2PCipher()
    pppp_probe = cipher.encrypt(b"\xf1\x30\x00\x00")
    hlp2p_probe = build_discovery_probe()
    hosts = [str(ip) for ip in net.hosts()] or [str(net.network_address)]

    pppp_found: set[str] = set()
    ppp_fingerprints: dict[str, str] = {}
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
                        host = address[0]
                        pppp_found.add(host)
                        if host not in ppp_fingerprints:
                            fp = extract_pppp_fingerprint(plain)
                            if fp:
                                ppp_fingerprints[host] = fp
                else:
                    uid = decode_discovery_reply(packet)
                    if uid:
                        hlp2p_found[address[0]] = uid

    all_hosts = sorted(pppp_found | set(hlp2p_found))
    return all_hosts, hlp2p_found, ppp_fingerprints


def discover_subnet(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str]]:
    """Unicast-probe an IPv4 subnet (up to /24) for PPPP (32108) and HLP2P (65530).

    Returns `(sorted_all_hosts, hlp2p_uids_by_host)`.
    """
    all_hosts, hlp2p_found, _ppp_fps = discover_subnet_with_fingerprints(
        cidr, timeout=timeout
    )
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
