"""Validate WiFi recovery targets and rediscover a migrated camera."""

from __future__ import annotations

import ipaddress
import re
import threading
import time

from .flow_validation import MAX_HOST_CHARS, _validate_text_length
from .okam.discovery import (
    parse_subnet_cidr,
)
from .okam.session import (
    Credentials,
)

WIFI_REDISCOVERY_TIMEOUT_SECONDS = 90.0
WIFI_REDISCOVERY_INITIAL_WAIT_SECONDS = 5.0
WIFI_REDISCOVERY_RETRY_WAIT_SECONDS = 3.0
WIFI_RECOVERY_TIMEOUT_SECONDS = 60.0
WIFI_RECOVERY_SUBNET_DISCOVERY_TIMEOUT_SECONDS = 3.0


def _is_plausible_camera_ipv4(host: str) -> bool:
    """Return True if host is a valid unicast non-loopback IPv4 address."""
    try:
        addr = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return not (
        addr.is_unspecified
        or addr.packed[0] == 0
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
    )


def _prioritize_candidates(
    hosts: list[str], hlp2p_uids: dict[str, str], target_tuid: str
) -> list[str]:
    """Order candidate hosts with matching HLP2P transport UID first."""
    if not target_tuid:
        return hosts
    matching = [h for h in hosts if hlp2p_uids.get(h) == target_tuid]
    others = [h for h in hosts if hlp2p_uids.get(h) != target_tuid]
    return matching + others


_THREE_OCTET_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.?$")


def _normalize_declared_subnet(raw: str) -> str:
    """Normalize a user-supplied subnet string to canonical IPv4 CIDR.

    Accepts CIDRs up to /24, wildcard 'x.x.x.*', bare plausible IPv4 hosts
    (normalized to /24), and three-octet prefixes ('x.x.x' or 'x.x.x.').
    """
    text = raw.strip()
    if not text or not _validate_text_length(text, MAX_HOST_CHARS):
        raise ValueError("invalid subnet")
    if "/" not in text and not text.endswith(".*"):
        match = _THREE_OCTET_RE.match(text)
        if match:
            text = f"{match.group(1)}.{match.group(2)}.{match.group(3)}.0/24"
        else:
            try:
                addr = ipaddress.IPv4Address(text)
            except ValueError as err:
                raise ValueError("invalid subnet") from err
            if not _is_plausible_camera_ipv4(str(addr)):
                raise ValueError("invalid subnet")
            text = f"{addr}/24"
    net = parse_subnet_cidr(text)
    if not _is_plausible_camera_ipv4(str(net.network_address)):
        raise ValueError("invalid subnet")
    return str(net)


def _parse_wifi_recovery_target(raw: str) -> tuple[str, bool] | None:
    """Parse a recovery target into (normalized_target, is_subnet), or None.

    Accepts either a single plausible IPv4 address (checked directly first) or
    an IPv4 subnet accepted by _normalize_declared_subnet (up to /24, including
    'x.x.x.*', 'x.x.x', 'x.x.x.', and bare hosts when called via subnet paths).
    """
    text = raw.strip()
    if not _validate_text_length(text, MAX_HOST_CHARS):
        return None
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        pass
    else:
        normalized = str(addr)
        if not _is_plausible_camera_ipv4(normalized):
            return None
        return normalized, False
    try:
        net = _normalize_declared_subnet(text)
    except ValueError:
        return None
    return net, True


def _recover_camera_host(
    creds: Credentials,
    target: str,
    *,
    is_subnet: bool,
    timeout: float = WIFI_RECOVERY_TIMEOUT_SECONDS,
    cancel_event: threading.Event | None = None,
    monotonic_fn=time.monotonic,
    _verify_camera_host,
    _safe_discover_subnet,
) -> str | None:
    """Verify a single IPv4 or scan a subnet to recover a camera after WiFi change.

    Never returns an unverified or implausible IPv4 address.
    """

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if not is_subnet:
        if _cancelled() or not _is_plausible_camera_ipv4(target):
            return None
        return target if _verify_camera_host(creds, target) else None

    deadline = monotonic_fn() + timeout
    if _cancelled() or monotonic_fn() >= deadline:
        return None
    sub_hosts, sub_hlp2p = _safe_discover_subnet(
        target, timeout=WIFI_RECOVERY_SUBNET_DISCOVERY_TIMEOUT_SECONDS
    )
    if _cancelled() or monotonic_fn() >= deadline:
        return None
    ordered = _prioritize_candidates(sub_hosts, sub_hlp2p, creds.transport_uid)
    for host in ordered:
        if _cancelled() or monotonic_fn() >= deadline:
            break
        if not _is_plausible_camera_ipv4(host):
            continue
        if _verify_camera_host(creds, host):
            return host
    return None


def _rediscover_after_wifi_change(
    creds: Credentials,
    *,
    old_host: str,
    timeout: float = WIFI_REDISCOVERY_TIMEOUT_SECONDS,
    primary_subnet: str | None = None,
    declared_subnet: str | None = None,
    cancel_event: threading.Event | None = None,
    sleep_fn=None,
    monotonic_fn=time.monotonic,
    _verify_camera_host,
    _safe_discover_subnet,
    _safe_discover,
    _safe_discover_hlp2p,
    local_primary_subnet,
) -> str | None:
    """Rediscover a camera after set_wifi and verify credentials + vuid.

    Phases per pass (bounded by `timeout` seconds):
      (a) Try old IP get_status.
      (b) LAN broadcast discovery (PPPP + HLP2P).
      (c) Unicast /24 scan of HA's primary subnet (if known).
      (c2) Unicast /24 scan of user-declared target subnet (if given and distinct).
    Never returns an unverified IP.
    """
    if sleep_fn is None:
        sleep_fn = cancel_event.wait if cancel_event is not None else time.sleep

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    deadline = monotonic_fn() + timeout
    if primary_subnet is None:
        primary_subnet = local_primary_subnet()
    if declared_subnet:
        try:
            declared_subnet = _normalize_declared_subnet(declared_subnet)
        except ValueError:
            declared_subnet = None

    initial_wait = min(WIFI_REDISCOVERY_INITIAL_WAIT_SECONDS, max(0.0, deadline - monotonic_fn()))
    if initial_wait > 0 and not _cancelled():
        sleep_fn(initial_wait)

    while monotonic_fn() < deadline and not _cancelled():
        tried: set[str] = {old_host}

        # (a) Old IP
        if _verify_camera_host(creds, old_host):
            return old_host

        if monotonic_fn() >= deadline or _cancelled():
            break

        # (b) LAN broadcast discovery
        pppp_hosts = _safe_discover(2.0)
        if monotonic_fn() >= deadline or _cancelled():
            break
        hlp2p_uids = _safe_discover_hlp2p(1.5)
        if monotonic_fn() >= deadline or _cancelled():
            break
        bcast_hosts = _prioritize_candidates(
            sorted(set(pppp_hosts) | set(hlp2p_uids)),
            hlp2p_uids,
            creds.transport_uid,
        )
        for host in bcast_hosts:
            if monotonic_fn() >= deadline or _cancelled():
                break
            if host in tried:
                continue
            tried.add(host)
            if not _is_plausible_camera_ipv4(host):
                continue
            if _verify_camera_host(creds, host):
                return host

        if monotonic_fn() >= deadline or _cancelled():
            break

        # (c) Unicast /24 scan of HA primary subnet
        if primary_subnet:
            sub_hosts, sub_hlp2p = _safe_discover_subnet(primary_subnet, timeout=1.5)
            ordered_sub = _prioritize_candidates(
                sub_hosts, sub_hlp2p, creds.transport_uid
            )
            for host in ordered_sub:
                if monotonic_fn() >= deadline or _cancelled():
                    break
                if host in tried:
                    continue
                tried.add(host)
                if not _is_plausible_camera_ipv4(host):
                    continue
                if _verify_camera_host(creds, host):
                    return host

        if monotonic_fn() >= deadline or _cancelled():
            break

        # (c2) Unicast /24 scan of user-declared target subnet
        if declared_subnet and declared_subnet != primary_subnet:
            dec_hosts, dec_hlp2p = _safe_discover_subnet(declared_subnet, timeout=1.5)
            ordered_dec = _prioritize_candidates(
                dec_hosts, dec_hlp2p, creds.transport_uid
            )
            for host in ordered_dec:
                if monotonic_fn() >= deadline or _cancelled():
                    break
                if host in tried:
                    continue
                tried.add(host)
                if not _is_plausible_camera_ipv4(host):
                    continue
                if _verify_camera_host(creds, host):
                    return host

        remaining = deadline - monotonic_fn()
        if remaining <= 0 or _cancelled():
            break
        sleep_fn(min(WIFI_REDISCOVERY_RETRY_WAIT_SECONDS, remaining))

    return None


async def async_apply_wifi(
    hass, creds, ssid, password, authtype, declared_subnet, cancel_event,
    *, send_once, rediscover,
) -> tuple[str, str | None]:
    """Send credentials once, then verify the new host even after a lost reply."""
    status = await hass.async_add_executor_job(send_once, creds, ssid, password, authtype)
    if status == "rejected":
        return "rejected", None
    host = await hass.async_add_executor_job(
        lambda: rediscover(
            creds,
            old_host=creds.host,
            timeout=WIFI_REDISCOVERY_TIMEOUT_SECONDS,
            declared_subnet=declared_subnet,
            cancel_event=cancel_event,
        )
    )
    if not host or not _is_plausible_camera_ipv4(host):
        return "timeout", None
    return "done", host
