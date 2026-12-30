"""Config flow: the setup wizard.

Flows:
  1. Scan LAN for cameras (P2P discovery) or enter an IP manually.
  2. Probe the selected camera with factory credentials (silent):
       - factory creds work  -> camera is unbound -> 1-click local setup
       - factory creds fail  -> camera is paired to O-KAM app
              -> user picks: "Keep O-KAM app + HA" (ExUser plaintext password),
                             "Go fully local" (guided app-delete -> 1-click setup),
                             or "Enter local credentials manually" (advanced).
  3. Camera not on WiFi yet  -> "Fully local QR code" (cloud-free RS payload)
                             or "Set up in O-KAM app first" (loops back to scan).
"""

from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import logging
import re
import secrets
import threading
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult, section
from homeassistant.helpers import selector
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import cloud_matching, drop_qr_svg, ensure_qr_view, store_qr_svg, wifi_migration
from .bulk_setup import (
    DEFAULT_BULK_STAGGER_SECONDS,
    DEFAULT_CLASSIFY_CONCURRENCY,
    STATUS_ADDED,
    STATUS_ADDED_RTSP_PENDING,
    STATUS_ALREADY_ADDED,
    BulkAlreadyAddedError,
    BulkCameraPayload,
    BulkCameraResult,
    BulkPrepareError,
    async_classify_hosts,
    async_create_bulk_entry,
    async_run_bulk_engine,
    format_camera_label,
    format_camera_names,
    format_pppp_fingerprint_suffix,
    summarize_bulk_results,
)
from .cloud_matching import _assess_cloud_match_identity as _assess_cloud_match_identity
from .cloud_matching import _cloud_candidate_creds as _cloud_candidate_creds
from .cloud_matching import _CloudIdentityConflict as _CloudIdentityConflict
from .cloud_matching import _dedupe_unmatched_cloud_nicknames as _dedupe_unmatched_cloud_nicknames
from .cloud_matching import _extract_live_device_ids as _extract_live_device_ids
from .cloud_matching import _is_auth_rejection as _is_auth_rejection
from .cloud_matching import _is_eye4_auth_required_error as _is_eye4_auth_required_error
from .cloud_matching import _is_transport_unreachable_error as _is_transport_unreachable_error
from .cloud_matching import _prioritize_cloud_candidates as _prioritize_cloud_candidates
from .cloud_matching import _read_status_and_webpwd as _read_status_and_webpwd
from .cloud_matching import _record_matches_transport_uid as _record_matches_transport_uid
from .cloud_matching import _sanitize_cloud_nickname as _sanitize_cloud_nickname
from .cloud_matching import _StagedCloudCamera as _StagedCloudCamera
from .cloud_matching import _uid_matches_transport_uid as _uid_matches_transport_uid
from .const import (
    CONF_DETECTION_HOLD_SECONDS,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_PORT,
    CONF_EVENT_STRICT_PEER,
    CONF_GO2RTC_URL,
    CONF_HOST,
    CONF_IS_LOW_POWER,
    CONF_LOCAL_DETECTION,
    CONF_LOGIN_TOKEN,
    CONF_NAME,
    CONF_OWNER_PASSWORD,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RTSP_PASSWORD,
    CONF_SIDEBAR_PANEL,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    CONF_WAKE_ENABLED,
    DEFAULT_AREA,
    DEFAULT_DETECTION_HOLD_SECONDS,
    DEFAULT_DEVICE_PASSWORD,
    DEFAULT_EVENT_PORT,
    DEFAULT_EVENT_STRICT_PEER,
    DEFAULT_GO2RTC_URL,
    DEFAULT_LOCAL_DETECTION,
    DEFAULT_SIDEBAR_PANEL,
    DEFAULT_WAKE_ENABLED,
    DISCOVERY_FLEET,
    DISCOVERY_HLP2P_UIDS,
    DISCOVERY_HOSTS,
    DISCOVERY_PPP_FINGERPRINTS,
    DISCOVERY_PPP_KEYS,
    DOMAIN,
    FLEET_DISCOVERY_UNIQUE_ID,
)
from .credential_store import _credentials_saved as _credentials_saved
from .credential_store import _entry_creds as _entry_creds
from .credential_store import _resolve_camera_entry as _resolve_camera_entry
from .credential_store import _save_credentials as _save_credentials
from .flow_validation import MAX_HOST_CHARS, MAX_NAME_CHARS, _validate_text_length
from .okam import adopt as okam_adopt
from .okam import recovery
from .okam.cipher import DEFAULT_P2P_KEY, normalize_p2p_key
from .okam.cloud_import import (
    CloudCameraRecord,
    OkamCloudAuthError,
    OkamCloudError,
    OkamCloudUserNotFound,
    fetch_cloud_cameras,
    resolve_cloud_transport,
)
from .okam.commands import (
    WIFI_AUTHTYPE_OPEN,
    WIFI_AUTHTYPE_WPA2_AES,
    OkamClient,
    WifiNetwork,
    wifi_security_label,
)
from .okam.discovery import (
    discover,
    discover_hlp2p,
    discover_pppp_with_details,
    discover_pppp_with_fingerprints,
    discover_subnet,
    discover_subnet_with_details,
    discover_subnet_with_fingerprints,
    filter_unconfigured_cameras,
    filter_unconfigured_with_fingerprints,
    format_pppp_fingerprint_key,
    local_primary_subnet,
    merge_discovery,
    merge_discovery_with_fingerprints,
    parse_subnet_cidr,
)
from .okam.hlp2p import probe_hlp2p
from .okam.qr import build_wifi_qr_payload
from .okam.session import (
    Credentials,
    OkamError,
    OkamSession,
    SessionConfig,
    is_ok_result,
    parse_vars,
)
from .okam.snapshot_cache import CameraPowerState
from .qr_session import (
    DEFAULT_QR_ADOPT_STAGGER_SECONDS,
    QR_SESSION_TTL_SECONDS,
    QR_STARTUP_LOCK,
    QrPairingSession,
    async_stop_active_qr_sessions,
    ensure_qr_session_started,
)
from .wifi_migration import _THREE_OCTET_RE as _THREE_OCTET_RE
from .wifi_migration import (
    WIFI_RECOVERY_SUBNET_DISCOVERY_TIMEOUT_SECONDS as WIFI_RECOVERY_SUBNET_DISCOVERY_TIMEOUT_SECONDS,
)
from .wifi_migration import WIFI_RECOVERY_TIMEOUT_SECONDS as WIFI_RECOVERY_TIMEOUT_SECONDS
from .wifi_migration import (
    WIFI_REDISCOVERY_INITIAL_WAIT_SECONDS as WIFI_REDISCOVERY_INITIAL_WAIT_SECONDS,
)
from .wifi_migration import (
    WIFI_REDISCOVERY_RETRY_WAIT_SECONDS as WIFI_REDISCOVERY_RETRY_WAIT_SECONDS,
)
from .wifi_migration import WIFI_REDISCOVERY_TIMEOUT_SECONDS as WIFI_REDISCOVERY_TIMEOUT_SECONDS
from .wifi_migration import _is_plausible_camera_ipv4 as _is_plausible_camera_ipv4
from .wifi_migration import _normalize_declared_subnet as _normalize_declared_subnet
from .wifi_migration import _parse_wifi_recovery_target as _parse_wifi_recovery_target
from .wifi_migration import _prioritize_candidates as _prioritize_candidates

_LOGGER = logging.getLogger(__name__)

# --- Form input limits -------------------------------------------------------
# Every typed/pasted field gets a hard cap so a bad paste (or hostile input)
# cannot push megabyte strings at the Eye4 account service or into camera
# config fields. Password caps are generous vs. anything these devices
# accept, but still finite. Applied at the voluptuous schema layer; the
# human-readable reason surfaces via the ``invalid_<field>`` error strings.


MAX_PASSWORD_CHARS = 64  # RTSP / plaintext / cloud / owner / WiFi passwords
MAX_ACCOUNT_CHARS = 128  # cloud email or username
MAX_ID_CHARS = 64  # user_id, VUID
MAX_TOKEN_CHARS = 256  # login token
MAX_URL_CHARS = 512  # go2rtc URL
DEFAULT_BULK_NAME_PREFIX = "Camera"
MAX_BULK_PREFIX_CHARS = MAX_NAME_CHARS - 6  # reserve room for " 01" .. " 999"
BULK_ADOPT_STAGGER_SECONDS = DEFAULT_BULK_STAGGER_SECONDS
MAX_LEARNED_SUBNETS = 3  # bound extra concurrent unicast scans (~1.5 s) in cloud matching
_MANUAL_TRANSPORT_RESOLVE_TIMEOUT = 3.0


def _limited_text(max_chars: int, *, optional: bool = False) -> Any:
    """Voluptuous validator serializable by HA frontend: str with length cap."""
    return vol.All(str, vol.Length(min=0 if optional else 1, max=max_chars))


_SESSION_DEFAULTS_KEY = "_okam_session_defaults"
_ALLOWED_SESSION_DEFAULT_KEYS = frozenset(
    {"rtsp_password", "motion_alerts", "manual_target"}
)


def _get_session_defaults(hass: Any) -> dict[str, str]:
    """Return in-memory wizard defaults from hass.data (never persisted to disk)."""
    hass_data = getattr(hass, "data", None)
    if not isinstance(hass_data, dict):
        return {}
    raw = hass_data.get(_SESSION_DEFAULTS_KEY)
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if k in _ALLOWED_SESSION_DEFAULT_KEYS and isinstance(v, str)
    }


def _set_session_default(hass: Any, key: str, value: str) -> None:
    """Store an allowlisted wizard default in hass.data (never cloud/WiFi secrets)."""
    if key not in _ALLOWED_SESSION_DEFAULT_KEYS:
        raise ValueError(f"Refusing to cache disallowed session default key: {key!r}")
    hass_data = getattr(hass, "data", None)
    if not isinstance(hass_data, dict):
        return
    store = hass_data.setdefault(_SESSION_DEFAULTS_KEY, {})
    if isinstance(store, dict):
        store[key] = value


def _is_valid_ppp_fingerprint(value: str) -> bool:
    """True when empty or a 32-char lowercase hex SHA-256 fingerprint (128 bits)."""
    if not value:
        return True
    return len(value) == 32 and all(ch in "0123456789abcdef" for ch in value)


def _is_valid_p2p_key(value: str) -> bool:
    """True when empty (default key) or a plausible ASCII CS2/PPPP key name."""
    if not value:
        return True
    return bool(
        re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value)
        and any(ch.isalpha() for ch in value)
    )


def _configured_identities(entries: Any) -> tuple[set[str], set[str]]:
    """Return (configured_hosts, configured_uids) across existing config entries.

    PPPP fingerprints are added to ``uids`` strictly under the ``ppp:`` namespace
    so they can never collide with genuine HLP2P transport UIDs or VUIDs.
    """
    hosts: set[str] = set()
    uids: set[str] = set()
    ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
    for entry in entries:
        if getattr(entry, "source", None) == ignore_source:
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        if host:
            hosts.add(host)
        for key in (CONF_TRANSPORT_UID, CONF_VUID):
            uid = (entry.data.get(key) or "").strip()
            if uid:
                uids.add(uid)
        ppp_key = format_pppp_fingerprint_key(entry.data.get(CONF_PPP_FINGERPRINT) or "")
        if ppp_key:
            uids.add(ppp_key)
        entry_uid = (getattr(entry, "unique_id", None) or "").strip()
        if entry_uid and entry_uid != FLEET_DISCOVERY_UNIQUE_ID:
            uids.add(entry_uid)
    return hosts, uids


def _configured_host_fingerprints(entries: Any) -> dict[str, str]:
    """Return {host: ppp_fingerprint} for non-ignored PPPP entries with stored FP."""
    out: dict[str, str] = {}
    ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
    for entry in entries:
        if getattr(entry, "source", None) == ignore_source:
            continue
        if (entry.data.get(CONF_TRANSPORT_UID) or "").strip():
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        fp = (entry.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        if host and fp:
            out[host] = fp
    return out


def _derive_learned_subnets(
    hosts: Any,
    *,
    exclude_subnets: Any = (),
    max_subnets: int = MAX_LEARNED_SUBNETS,
) -> list[str]:
    """Return unique IPv4 ``/24`` CIDRs derived from host strings.

    Skips invalid/non-IPv4/non-unicast hosts and any ``/24`` subnet present in
    ``exclude_subnets`` (normalized via ``parse_subnet_cidr`` when valid;
    narrower inputs like a bare IP ``/32`` or ``/25`` do not exclude a full
    ``/24``). Orders subnets by unique plausible host count descending,
    tie-broken by numeric ``IPv4Network`` ascending, then caps at
    ``max_subnets``.
    """
    if max_subnets <= 0:
        return []
    excluded: set[str] = set()
    for raw_sub in exclude_subnets:
        text = str(raw_sub or "").strip()
        if not text:
            continue
        try:
            excluded.add(str(parse_subnet_cidr(text)))
        except ValueError:
            continue
    hosts_by_subnet: dict[ipaddress.IPv4Network, set[str]] = {}
    for raw_host in hosts:
        host = str(raw_host or "").strip()
        if not host or not _is_plausible_camera_ipv4(host):
            continue
        net = ipaddress.ip_network(f"{host}/24", strict=False)
        if str(net) in excluded:
            continue
        hosts_by_subnet.setdefault(net, set()).add(host)
    ordered = sorted(
        hosts_by_subnet,
        key=lambda net: (-len(hosts_by_subnet[net]), net),
    )
    return [str(net) for net in ordered[:max_subnets]]


def _backfill_ppp_fingerprints(
    hass: Any,
    entries: Any,
    ppp_fingerprints: dict[str, str],
) -> int:
    """Persist observed PPPP fingerprints for active entries missing one (no reload).

    - Skips ignored, disabled, HLP2P, unloaded, and unhealthy entries so we
      never poison an offline/unreachable entry with another camera's fingerprint
      or trigger an entry reload.
    - Backfills only when the stored fingerprint is empty (no-op when matching).
    - When a non-empty stored fingerprint differs at the same IP, logs a warning
      (without the fingerprint value) and leaves the stored fingerprint intact so
      the new camera at that IP can be discovered/configured and the old camera
      retains its DHCP deduplication identity.
    """
    if not ppp_fingerprints:
        return 0
    ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
    updated = 0
    for entry in entries:
        if getattr(entry, "source", None) == ignore_source:
            continue
        if getattr(entry, "disabled_by", None) is not None:
            continue
        if (entry.data.get(CONF_TRANSPORT_UID) or "").strip():
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        observed = (ppp_fingerprints.get(host) or "").strip().lower()
        if not host or not observed:
            continue
        stored = (entry.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        if stored == observed:
            continue
        if stored:
            _LOGGER.warning(
                "PPPP discovery fingerprint at %s differs from configured entry "
                "(another camera may now hold this IP); keeping stored fingerprint",
                host,
            )
            continue
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is None or not callable(
            getattr(coordinator, "update_entry_without_reload", None)
        ):
            continue
        if getattr(coordinator, "last_update_success", True) is False:
            continue
        if getattr(coordinator, "_last_poll_failed", False) is True:
            continue
        power_state = getattr(coordinator, "power_state", None)
        if power_state is not None and power_state != CameraPowerState.AWAKE:
            continue
        _LOGGER.debug(
            "Backfilling PPPP discovery fingerprint for configured camera at %s",
            host,
        )
        new_data = {**entry.data, CONF_PPP_FINGERPRINT: observed}
        coordinator.update_entry_without_reload(data=new_data)
        updated += 1
    return updated


def _count_matched_configured_entries(
    entries: Any,
    disc_hosts: list[str],
    disc_uids: dict[str, str],
    cloud_uids: list[str],
    extra_uids: set[str] | None = None,
    ppp_fingerprints: dict[str, str] | None = None,
) -> int:
    """Count distinct non-ignored config entries matched by LAN or cloud identities."""
    ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
    host_set = {h.strip() for h in disc_hosts if h and h.strip()}
    uid_set = {u.strip() for u in disc_uids.values() if u and u.strip()}
    uid_set.update(u.strip() for u in cloud_uids if u and u.strip())
    if ppp_fingerprints:
        for fp in ppp_fingerprints.values():
            fp_key = format_pppp_fingerprint_key(fp)
            if fp_key:
                uid_set.add(fp_key)
    if extra_uids:
        uid_set.update(u.strip() for u in extra_uids if u and u.strip())
    raw_fps = {
        k.strip(): v.strip().lower()
        for k, v in (ppp_fingerprints or {}).items()
        if k and v
    }
    matched_entries = 0
    for entry in entries:
        if getattr(entry, "source", None) == ignore_source:
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        stored_fp = (entry.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        scan_fp = raw_fps.get(host, "")
        if (
            host
            and host in host_set
            and not (scan_fp and stored_fp and scan_fp != stored_fp)
        ):
            matched_entries += 1
            continue
        entry_uids: set[str] = set()
        for key in (CONF_TRANSPORT_UID, CONF_VUID):
            val = (entry.data.get(key) or "").strip()
            if val:
                entry_uids.add(val)
        ppp_key = format_pppp_fingerprint_key(entry.data.get(CONF_PPP_FINGERPRINT) or "")
        if ppp_key:
            entry_uids.add(ppp_key)
        entry_uid = (getattr(entry, "unique_id", None) or "").strip()
        if entry_uid and entry_uid != FLEET_DISCOVERY_UNIQUE_ID:
            entry_uids.add(entry_uid)
        if entry_uids & uid_set:
            matched_entries += 1
    return matched_entries


async def _async_discover_merged(
    hass: Any, pppp_timeout: float = 2.0, hlp2p_timeout: float = 1.5
) -> tuple[list[str], dict[str, str]]:
    """Run PPPP and HLP2P discovery concurrently and return merged, deduped results."""
    pppp_hosts, hlp2p_uids = await asyncio.gather(
        hass.async_add_executor_job(_safe_discover, pppp_timeout),
        hass.async_add_executor_job(_safe_discover_hlp2p, hlp2p_timeout),
    )
    return merge_discovery(pppp_hosts, hlp2p_uids)


async def _async_discover_merged_with_fingerprints(
    hass: Any, pppp_timeout: float = 2.0, hlp2p_timeout: float = 1.5
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Run PPPP + HLP2P discovery concurrently and return merged hosts, UIDs, and FPs."""
    (pppp_hosts, pppp_fps), hlp2p_uids = await asyncio.gather(
        hass.async_add_executor_job(
            _safe_discover_pppp_with_fingerprints, pppp_timeout
        ),
        hass.async_add_executor_job(_safe_discover_hlp2p, hlp2p_timeout),
    )
    return merge_discovery_with_fingerprints(pppp_hosts, hlp2p_uids, pppp_fps)


async def _async_discover_merged_with_details(
    hass: Any, pppp_timeout: float = 2.0, hlp2p_timeout: float = 1.5
) -> tuple[list[str], dict[str, str], dict[str, str], dict[str, str]]:
    """Run PPPP + HLP2P discovery concurrently returning hosts, UIDs, FPs, and PPPP keys."""
    (pppp_hosts, pppp_fps, pppp_keys), hlp2p_uids = await asyncio.gather(
        hass.async_add_executor_job(_safe_discover_pppp_with_details, pppp_timeout),
        hass.async_add_executor_job(_safe_discover_hlp2p, hlp2p_timeout),
    )
    merged_hosts, merged_uids, merged_fps = merge_discovery_with_fingerprints(
        pppp_hosts, hlp2p_uids, pppp_fps
    )
    merged_keys = {
        host: pppp_keys[host]
        for host in merged_hosts
        if host not in merged_uids and pppp_keys.get(host)
    }
    return merged_hosts, merged_uids, merged_fps, merged_keys


def _safe_discover(timeout: float = 2.0) -> list[str]:
    """Run LAN discovery without letting network OSErrors crash the wizard."""
    try:
        return discover(timeout)
    except OSError as err:
        _LOGGER.debug("LAN discovery failed: %s", err)
        return []


def _safe_discover_pppp_with_fingerprints(
    timeout: float = 2.0,
) -> tuple[list[str], dict[str, str]]:
    """Run PPPP LAN discovery returning `(hosts, ppp_fingerprints)` safely."""
    try:
        return discover_pppp_with_fingerprints(timeout)
    except OSError as err:
        _LOGGER.debug("LAN discovery failed: %s", err)
        return [], {}


def _safe_discover_pppp_with_details(
    timeout: float = 2.0,
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Run PPPP LAN discovery returning `(hosts, ppp_fingerprints, ppp_keys)` safely."""
    try:
        return discover_pppp_with_details(timeout)
    except OSError as err:
        _LOGGER.debug("LAN discovery failed: %s", err)
        return [], {}, {}


def _safe_discover_hlp2p(timeout: float = 2.0) -> dict[str, str]:
    """Run active HLP2P (UDP 65530) LAN discovery without crashing on OSError."""
    try:
        return discover_hlp2p(timeout)
    except OSError as err:
        _LOGGER.debug("HLP2P LAN discovery failed: %s", err)
        return {}


def _safe_resolve_cloud_transport(
    device_uid: str, timeout: float = _MANUAL_TRANSPORT_RESOLVE_TIMEOUT
) -> tuple[str, str, str]:
    """Resolve optional manual Device ID non-fatally (never logs the full UID)."""
    try:
        return resolve_cloud_transport(device_uid, timeout=min(3.0, timeout))
    except (OkamError, OSError, ValueError) as err:
        _LOGGER.debug(
            "Manual Device ID transport resolve failed: %s", type(err).__name__
        )
        return "unknown", "", ""


def _safe_discover_subnet(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str]]:
    """Scan a user-entered IPv4 subnet without crashing on OSError."""
    try:
        return discover_subnet(cidr, timeout=timeout)
    except OSError as err:
        _LOGGER.debug("Subnet discovery failed for %s: %s", cidr, err)
        return [], {}


def _safe_discover_subnet_with_fingerprints(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Scan a user-entered IPv4 subnet returning `(hosts, hlp2p_uids, ppp_fps)`."""
    try:
        return discover_subnet_with_fingerprints(cidr, timeout=timeout)
    except OSError as err:
        _LOGGER.debug("Subnet discovery failed for %s: %s", cidr, err)
        return [], {}, {}


def _safe_discover_subnet_with_details(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str], dict[str, str], dict[str, str]]:
    """Scan a user-entered IPv4 subnet returning `(hosts, hlp2p_uids, ppp_fps, ppp_keys)`."""
    try:
        return discover_subnet_with_details(cidr, timeout=timeout)
    except OSError as err:
        _LOGGER.debug("Subnet discovery failed for %s: %s", cidr, err)
        return [], {}, {}, {}


def _is_subnet_input(raw: str) -> bool:
    """True when the user entered a CIDR ('192.168.20.0/24') or '192.168.20.*'."""
    text = raw.strip()
    if "://" in text:
        return False
    return "/" in text or text.endswith(".*")


def _sanitize_host(raw: str) -> str:
    """Extract a clean host/IP from user input (handles spaces, URLs, ip:port)."""
    text = raw.strip()
    if "://" in text:
        parsed = urlparse(text)
        if parsed.hostname:
            return parsed.hostname
    # Strip trailing path or :port (while preserving bare IPv6 if ever given)
    text = text.split("/", 1)[0].strip()
    if text.count(":") == 1:
        text = text.split(":", 1)[0].strip()
    return text


def _render_qr_svgs(payload: str) -> tuple[str, bytes]:
    """Build inline data-URI SVG and full-screen SVG bytes (runs in executor)."""
    import segno

    qr_obj = segno.make(payload, error="l")
    buf_inline = io.BytesIO()
    qr_obj.save(
        buf_inline, kind="svg", scale=14, border=2, dark="#000000", light="#ffffff"
    )
    b64 = base64.b64encode(buf_inline.getvalue()).decode("ascii")
    inline_uri = f"data:image/svg+xml;base64,{b64}"

    buf_full = io.BytesIO()
    qr_obj.save(
        buf_full,
        kind="svg",
        omitsize=True,
        border=2,
        dark="#000000",
        light="#ffffff",
    )
    return inline_uri, buf_full.getvalue()


def _probe_factory_state_with_key(
    host: str,
    transport_uid: str = "",
    p2p_key: str = DEFAULT_P2P_KEY,
    observations: dict | None = None,
) -> tuple[str, str, str]:
    """Classify a camera: ('unbound'|'owned'|'unreachable'|'timeout', transport_uid, p2p_key)."""
    factory = okam_adopt.factory_credentials(host, p2p_key=p2p_key)
    factory.transport_uid = transport_uid
    params = [
        ("loginuse", "admin"),
        ("loginpas", factory.owner_password),
        ("user", "admin"),
        ("pwd", factory.device_password),
        ("userId", factory.user_id),
    ]

    latched_key = normalize_p2p_key(p2p_key)

    def _run_probe(creds: Credentials, disc_timeout: float) -> tuple[str, str]:
        nonlocal latched_key
        with OkamSession(creds, SessionConfig(discovery_timeout=disc_timeout)) as session:
            latched_key = normalize_p2p_key(getattr(session, "p2p_key", creds.p2p_key))
            body = session.request("get_status.cgi", params)
            if observations is not None:
                fingerprint = getattr(session, "ppp_fingerprint", "")
                observations[host] = okam_adopt.AdoptionIdentity(
                    host, creds.transport_uid, fingerprint if isinstance(fingerprint, str) else "",
                    _extract_live_device_ids(parse_vars(body)),
                )
            return body, latched_key

    try:
        body, found_key = _run_probe(factory, 2.0)
    except OkamError as err:
        if _is_auth_rejection(err):
            return "owned", transport_uid, "" if transport_uid else latched_key
        # If classic PPPP (32108) did not answer, try HLP2P (V4 / UDP 65530) unicast probe
        if not transport_uid:
            detected_tuid = probe_hlp2p(host, timeout=1.5)
            if detected_tuid:
                factory.transport_uid = detected_tuid
                try:
                    body, _found_key = _run_probe(factory, 2.5)
                except OkamError as err2:
                    if _is_auth_rejection(err2):
                        return "owned", detected_tuid, ""
                    return "owned", detected_tuid, ""
                if "result= 0" in body or "result=0" in body:
                    return "unbound", detected_tuid, ""
                return "owned", detected_tuid, ""
        text = str(err).lower()
        if "no discovery response" in text or "timed out" in text or "timeout" in text:
            return "timeout", "", ""
        return "unreachable", "", ""
    if "result= 0" in body or "result=0" in body:
        return "unbound", transport_uid, "" if transport_uid else found_key
    return "owned", transport_uid, "" if transport_uid else found_key


def _probe_factory_state(host: str, transport_uid: str = "", observations=None) -> tuple[str, str]:
    """Silently classify a camera: ('unbound'|'owned'|'unreachable'|'timeout', transport_uid)."""
    state, detected_tuid, _detected_key = _probe_factory_state_with_key(
        host, transport_uid, observations=observations
    )
    return state, detected_tuid



# Strong references for shielded single-camera adoption and detached persistence
# tasks so cancelling the config-flow request cannot discard rotated credentials.
_IN_FLIGHT_ADOPTIONS: set[asyncio.Task[Any]] = set()


def _open_cloud_probe_session(*args, **kwargs):
    return cloud_matching._open_cloud_probe_session(
        *args,
        OkamSession=OkamSession,
        **kwargs,
    )


def _probe_cloud_candidate_on_session(*args, **kwargs):
    return cloud_matching._probe_cloud_candidate_on_session(
        *args,
        OkamClient=OkamClient,
        **kwargs,
    )


def _try_cloud_candidate_readonly_or_raise(*args, **kwargs):
    return cloud_matching._try_cloud_candidate_readonly_or_raise(
        *args,
        OkamClient=OkamClient,
        OkamSession=OkamSession,
        **kwargs,
    )


async def _async_match_cloud_cameras(*args, **kwargs):
    return await cloud_matching._async_match_cloud_cameras(
        *args,
        _open_cloud_probe_session=_open_cloud_probe_session,
        _probe_cloud_candidate_on_session=_probe_cloud_candidate_on_session,
        _try_cloud_candidate_readonly_or_raise=_try_cloud_candidate_readonly_or_raise,
        _safe_probe_hlp2p=_safe_probe_hlp2p,
        **kwargs,
    )


def _recover_camera_host(*args, **kwargs):
    return wifi_migration._recover_camera_host(
        *args,
        _verify_camera_host=_verify_camera_host,
        _safe_discover_subnet=_safe_discover_subnet,
        **kwargs,
    )


def _rediscover_after_wifi_change(*args, **kwargs):
    return wifi_migration._rediscover_after_wifi_change(
        *args,
        _verify_camera_host=_verify_camera_host,
        _safe_discover_subnet=_safe_discover_subnet,
        _safe_discover=_safe_discover,
        _safe_discover_hlp2p=_safe_discover_hlp2p,
        local_primary_subnet=local_primary_subnet,
        **kwargs,
    )


def _try_cloud_candidate_readonly(
    host: str,
    cam: CloudCameraRecord,
    transport_uid: str,
    p2p_key: str = "",
) -> _StagedCloudCamera | None:
    """Authenticate one cloud record against one LAN host without mutation."""
    try:
        return _try_cloud_candidate_readonly_or_raise(
            host, cam, transport_uid, p2p_key=p2p_key
        )
    except (OkamError, OSError):
        return None


def _safe_probe_hlp2p(host: str, timeout: float = 1.5) -> str:
    """Unicast HLP2P probe returning stripped transport UID, or ''."""
    try:
        return (probe_hlp2p(host, timeout=timeout) or "").strip()
    except OSError:
        return ""


class OkamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return OkamOptionsFlow(config_entry)

    def __init__(self) -> None:
        self._discovered: list[str] = []
        self._hlp2p_uids: dict[str, str] = {}
        self._ppp_fingerprints: dict[str, str] = {}
        self._ppp_keys: dict[str, str] = {}
        self._discovery_done: bool = False
        self._selected_host: str | None = None
        self._state: str = "unbound"
        self._new_creds: Credentials | None = None
        self._camera_name: str = "O-KAM Camera"
        self._rtsp_password: str = "888888"
        self._is_keep_app_cloud: bool = False
        self._manual_host = ""
        self._observations: dict[str, okam_adopt.AdoptionIdentity] = {}
        self._adopted_unbound: bool = False
        self._verified_adoption = None
        self._adoption_entry = None
        self._pending_recovery = None
        self._rotation_paused = False
        self._adopted_finish_committed: bool = False
        self._repair_entry = None
        self._local_detection: bool = False
        self._entry_data: dict[str, Any] | None = None
        self._entry_title: str = ""
        self._qr_image_uri: str = ""
        self._qr_fullscreen_url: str = ""
        self._qr_token: str = ""
        self._qr_name_prefix: str = DEFAULT_BULK_NAME_PREFIX
        self._qr_rtsp_password: str = DEFAULT_DEVICE_PASSWORD
        self._qr_sidebar_panel: bool = DEFAULT_SIDEBAR_PANEL
        self._qr_session: QrPairingSession | None = None
        self._qr_confirmed: dict[str, tuple[str, str]] = {}
        self._qr_sleep_fn = None
        self._bulk_unbound: list[str] = []
        self._bulk_owned: list[str] = []
        self._bulk_unreachable: list[str] = []
        self._bulk_targets: list[tuple[str, str]] = []
        self._bulk_rtsp_password: str = DEFAULT_DEVICE_PASSWORD
        self._bulk_local_detection: bool = True
        self._bulk_sidebar_panel: bool = DEFAULT_SIDEBAR_PANEL
        self._bulk_name_prefix: str = DEFAULT_BULK_NAME_PREFIX
        self._bulk_task = None
        self._bulk_started: bool = False
        self._bulk_results: list[BulkCameraResult] = []
        self._bulk_sleep_fn = None
        self._cloud_match_candidates: list[CloudCameraRecord] = []
        self._cloud_match_subnet: str = ""
        self._cloud_match_task = None
        self._cloud_match_started: bool = False
        self._cloud_match_progress: dict[str, int | float] = {
            "done": 0,
            "total": 0,
            "fraction": 0.0,
        }
        self._cloud_match_next_step: str = "cloud_none_matched"
        self._cloud_matched: list[_StagedCloudCamera] = []
        self._cloud_targets: list[_StagedCloudCamera] = []
        self._cloud_unmatched_cloud: list[str] = []
        self._cloud_unmatched_hosts: list[tuple[str, str]] = []
        self._cloud_already_count: int = 0
        self._cloud_motion_alerts: str = "o_kam_app"
        self._cloud_rtsp_override: str = ""
        self._cloud_sidebar_panel: bool = DEFAULT_SIDEBAR_PANEL
        self._cloud_task = None
        self._cloud_started: bool = False
        self._cloud_results: list[BulkCameraResult] = []
        self._cloud_sleep_fn = None

    def _clear_cloud_credentials(self) -> None:
        """Drop staged cloud credentials and overrides from flow memory."""
        self._cloud_match_candidates = []
        self._cloud_match_subnet = ""
        self._cloud_matched = []
        self._cloud_targets = []
        self._cloud_rtsp_override = ""

    def _reset_cloud_state(self) -> None:
        """Clear all staged cloud bulk-import state."""
        self._clear_cloud_credentials()
        self._cloud_match_task = None
        self._cloud_match_started = False
        self._cloud_match_progress = {"done": 0, "total": 0, "fraction": 0.0}
        self._cloud_match_next_step = "cloud_none_matched"
        self._cloud_unmatched_cloud = []
        self._cloud_unmatched_hosts = []
        self._cloud_already_count = 0
        self._cloud_motion_alerts = "o_kam_app"
        self._cloud_sidebar_panel = DEFAULT_SIDEBAR_PANEL
        self._cloud_task = None
        self._cloud_started = False
        self._cloud_results = []

    def _filter_discovered(
        self, hosts: list[str], hlp2p_uids: dict[str, str]
    ) -> tuple[list[str], dict[str, str]]:
        """Drop cameras matching any configured entry's host, transport_uid, or vuid."""
        configured_hosts, configured_uids = _configured_identities(
            self._async_current_entries()
        )
        merged_hosts, merged_uids = merge_discovery(hosts, hlp2p_uids)
        return filter_unconfigured_cameras(
            merged_hosts, merged_uids, configured_hosts, configured_uids
        )

    def _filter_discovered_with_fingerprints(
        self,
        hosts: list[str],
        hlp2p_uids: dict[str, str],
        ppp_fingerprints: dict[str, str] | None = None,
    ) -> tuple[list[str], dict[str, str], dict[str, str]]:
        """Drop cameras matching configured host, HLP2P UID, vuid, or PPPP fingerprint."""
        entries = list(self._async_current_entries())
        configured_hosts, configured_uids = _configured_identities(entries)
        configured_host_fps = _configured_host_fingerprints(entries)
        merged_hosts, merged_uids, merged_fps = merge_discovery_with_fingerprints(
            hosts, hlp2p_uids, ppp_fingerprints
        )
        return filter_unconfigured_with_fingerprints(
            merged_hosts,
            merged_uids,
            configured_hosts,
            configured_uids,
            ppp_fingerprints=merged_fps,
            configured_host_fps=configured_host_fps,
        )

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> FlowResult:
        """Handle a camera (or fleet batch) discovered on the LAN."""
        if discovery_info.get(DISCOVERY_FLEET):
            raw_hosts = list(discovery_info.get(DISCOVERY_HOSTS) or [])
            raw_uids = dict(discovery_info.get(DISCOVERY_HLP2P_UIDS) or {})
            raw_fps = dict(discovery_info.get(DISCOVERY_PPP_FINGERPRINTS) or {})
            raw_keys = dict(discovery_info.get(DISCOVERY_PPP_KEYS) or {})
            filtered_hosts, filtered_uids, filtered_fps = (
                self._filter_discovered_with_fingerprints(
                    raw_hosts, raw_uids, raw_fps
                )
            )
            if not filtered_hosts:
                return self.async_abort(reason="already_configured")
            await self.async_set_unique_id(FLEET_DISCOVERY_UNIQUE_ID)
            self._abort_if_unique_id_configured()
            for flow in self._async_in_progress():
                if flow.get("context", {}).get("unique_id") == FLEET_DISCOVERY_UNIQUE_ID:
                    return self.async_abort(reason="already_in_progress")
            self._discovered = filtered_hosts
            self._hlp2p_uids = filtered_uids
            self._ppp_fingerprints = filtered_fps
            self._ppp_keys = {
                h: str(k).strip()
                for h, k in raw_keys.items()
                if h in filtered_hosts
                and h not in filtered_uids
                and _is_valid_p2p_key(str(k).strip())
            }
            self._discovery_done = True
            count = len(filtered_hosts)
            self.context["title_placeholders"] = {
                "host": f"{count} cameras",
            }
            return await self.async_step_fleet_discovery_confirm()

        host = discovery_info[CONF_HOST]
        tuid = (discovery_info.get(CONF_TRANSPORT_UID) or "").strip()
        ppp_fp = (
            ""
            if tuid
            else (discovery_info.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        )
        p2p_key = "" if tuid else str(discovery_info.get(CONF_P2P_KEY) or "").strip()
        ppp_fp_key = format_pppp_fingerprint_key(ppp_fp)
        flow_uid = tuid or ppp_fp_key or host
        if tuid:
            self._hlp2p_uids[host] = tuid
        else:
            if ppp_fp:
                self._ppp_fingerprints[host] = ppp_fp
            if p2p_key and _is_valid_p2p_key(p2p_key):
                self._ppp_keys[host] = p2p_key
        # Set temporary unique_id=transport_uid (or namespaced ppp:<fp>, or host)
        # so HA remembers "Ignore" clicks; async_step_finish updates unique_id to vuid.
        await self.async_set_unique_id(flow_uid)
        self._abort_if_unique_id_configured()
        entries = list(self._async_current_entries())
        ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
        if any(
            getattr(entry, "source", None) == ignore_source
            and not (entry.data.get(CONF_HOST) or "").strip()
            and (getattr(entry, "unique_id", None) or "").strip() == host
            for entry in entries
        ):
            return self.async_abort(reason="already_configured")
        configured_hosts, configured_uids = _configured_identities(entries)
        configured_host_fps = _configured_host_fingerprints(entries)
        stored_host_fp = (configured_host_fps.get(host) or "").strip().lower()
        host_configured = host in configured_hosts and not (
            ppp_fp and stored_host_fp and ppp_fp != stored_host_fp
        )
        if (
            host_configured
            or (tuid and tuid in configured_uids)
            or (ppp_fp_key and ppp_fp_key in configured_uids)
        ):
            return self.async_abort(reason="already_configured")
        for flow in self._async_in_progress():
            ctx = flow.get("context", {})
            if ctx.get("unique_id") == flow_uid:
                return self.async_abort(reason="already_in_progress")
            if ctx.get("title_placeholders", {}).get("host") == host:
                return self.async_abort(reason="already_in_progress")
            if tuid and ctx.get("transport_uid") == tuid:
                return self.async_abort(reason="already_in_progress")
            if ppp_fp and ctx.get("ppp_fingerprint") == ppp_fp:
                return self.async_abort(reason="already_in_progress")
        self._selected_host = host
        self.context["title_placeholders"] = {"host": host}
        if tuid:
            self.context["transport_uid"] = tuid
        elif ppp_fp:
            self.context["ppp_fingerprint"] = ppp_fp
        return await self.async_step_discovery_confirm()

    async def async_step_fleet_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm entering bulk setup for a batch of discovered cameras."""
        self._discovered, self._hlp2p_uids, self._ppp_fingerprints = (
            self._filter_discovered_with_fingerprints(
                self._discovered, self._hlp2p_uids, self._ppp_fingerprints
            )
        )
        if not self._discovered:
            return self.async_abort(reason="already_configured")
        if user_input is not None:
            self._discovery_done = True
            return await self.async_step_bulk_scan()
        return self.async_show_form(
            step_id="fleet_discovery_confirm",
            description_placeholders={"count": str(len(self._discovered))},
        )

    async def _async_probe_and_route(self, host: str) -> FlowResult | None:
        """Probe host and route to adopt_unbound or owned_choice; None if unreachable."""
        known_tuid = self._hlp2p_uids.get(host, "")
        known_key = "" if known_tuid else self._ppp_keys.get(host, "")
        if known_key and known_key != DEFAULT_P2P_KEY:
            self._state, detected_tuid, detected_key = (
                await self.hass.async_add_executor_job(
                    _probe_factory_state_with_key, host, known_tuid, known_key, self._observations
                )
            )
            if detected_key and not detected_tuid:
                self._ppp_keys[host] = detected_key
        else:
            self._state, detected_tuid = await self.hass.async_add_executor_job(
                _probe_factory_state, host, known_tuid, self._observations
            )
        if detected_tuid:
            self._hlp2p_uids[host] = detected_tuid
        if self._state == "unbound":
            return await self.async_step_adopt_unbound()
        if self._state == "owned":
            return await self.async_step_owned_choice()
        return None

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm setup of a discovered camera."""
        errors: dict[str, str] = {}
        host = self._selected_host or ""
        if user_input is not None:
            routed = await self._async_probe_and_route(host)
            if routed is not None:
                return routed
            errors["base"] = (
                "camera_timeout" if self._state == "timeout" else "cannot_connect"
            )
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"host": host},
            errors=errors,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._selected_host = user_input[CONF_HOST]
            if self._selected_host == "__bulk__":
                return await self.async_step_bulk_scan()
            if self._selected_host == "__cloud_import__":
                return await self.async_step_cloud_login()
            if self._selected_host == "__new_camera__":
                return await self.async_step_not_found()
            if self._selected_host == "__manual__":
                return await self.async_step_manual()
            routed = await self._async_probe_and_route(self._selected_host)
            if routed is not None:
                return routed
            errors["base"] = (
                "camera_timeout" if self._state == "timeout" else "cannot_connect"
            )
        if not self._discovery_done:
            (
                self._discovered,
                self._hlp2p_uids,
                self._ppp_fingerprints,
                self._ppp_keys,
            ) = await _async_discover_merged_with_details(self.hass, 2.0, 1.5)
            self._discovery_done = True
        entries = list(self._async_current_entries())
        observed_fps = dict(self._ppp_fingerprints)
        self._discovered, self._hlp2p_uids, self._ppp_fingerprints = (
            self._filter_discovered_with_fingerprints(
                self._discovered, self._hlp2p_uids, self._ppp_fingerprints
            )
        )
        _backfill_ppp_fingerprints(self.hass, entries, observed_fps)
        options: list[tuple[str, str]] = []
        if len(self._discovered) >= 2:
            options.append(
                (
                    "__bulk__",
                    f"Set up multiple ready cameras ({len(self._discovered)} found)",
                )
            )
        options.append(
            (
                "__cloud_import__",
                "Import cameras from O-KAM account (one login for all)",
            )
        )
        options.extend((h, h) for h in self._discovered)
        options.extend(
            [
                ("__manual__", "Enter IP address or scan subnet"),
                ("__new_camera__", "Camera not on WiFi yet (fresh or factory-reset)"),
            ]
        )
        schema = vol.Schema({vol.Required(CONF_HOST): vol.In(dict(options))})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        default_target = _get_session_defaults(self.hass).get("manual_target", "")
        default_device_uid = ""
        if user_input is not None:
            raw_host = user_input[CONF_HOST].strip()
            raw_device_uid = str(user_input.get("device_uid") or "").strip()
            default_target = raw_host
            default_device_uid = raw_device_uid
            if _is_subnet_input(raw_host):
                try:
                    parse_subnet_cidr(raw_host)
                except ValueError as err:
                    errors["base"] = (
                        "subnet_too_large"
                        if "too large" in str(err)
                        else "invalid_subnet"
                    )
                else:
                    _set_session_default(self.hass, "manual_target", raw_host)
                    (
                        found_hosts,
                        found_hlp2p,
                        found_fps,
                        found_keys,
                    ) = await self.hass.async_add_executor_job(
                        _safe_discover_subnet_with_details, raw_host, 1.5
                    )
                    if not found_hosts:
                        errors["base"] = "no_cameras_in_subnet"
                    else:
                        sub_hosts, sub_uids, sub_fps = (
                            merge_discovery_with_fingerprints(
                                found_hosts, found_hlp2p, found_fps
                            )
                        )
                        entries = list(self._async_current_entries())
                        configured_hosts, configured_uids = _configured_identities(
                            entries
                        )
                        configured_host_fps = _configured_host_fingerprints(entries)
                        new_sub_hosts, new_sub_uids, new_sub_fps = (
                            filter_unconfigured_with_fingerprints(
                                sub_hosts,
                                sub_uids,
                                configured_hosts,
                                configured_uids,
                                ppp_fingerprints=sub_fps,
                                configured_host_fps=configured_host_fps,
                            )
                        )
                        _backfill_ppp_fingerprints(self.hass, entries, sub_fps)
                        if not new_sub_hosts:
                            errors["base"] = "subnet_all_configured"
                        else:
                            merged_hosts, merged_uids, merged_fps = (
                                merge_discovery_with_fingerprints(
                                    list(self._discovered) + new_sub_hosts,
                                    {**self._hlp2p_uids, **new_sub_uids},
                                    {**self._ppp_fingerprints, **new_sub_fps},
                                )
                            )
                            (
                                self._discovered,
                                self._hlp2p_uids,
                                self._ppp_fingerprints,
                            ) = filter_unconfigured_with_fingerprints(
                                merged_hosts,
                                merged_uids,
                                configured_hosts,
                                configured_uids,
                                ppp_fingerprints=merged_fps,
                                configured_host_fps=configured_host_fps,
                            )
                            self._ppp_keys = {
                                h: k
                                for h, k in {**self._ppp_keys, **found_keys}.items()
                                if h in self._discovered and h not in self._hlp2p_uids
                            }
                            self._discovery_done = True
                            return await self.async_step_user()
            else:
                host = _sanitize_host(raw_host)
                if not host or not _validate_text_length(host, MAX_HOST_CHARS):
                    errors["base"] = "cannot_connect"
                else:
                    _set_session_default(self.hass, "manual_target", host)
                    self._selected_host = self._manual_host = host
                    path = recovery.record_path(self.hass, host)
                    if path is not None:
                        try:
                            self._pending_recovery = await self.hass.async_add_executor_job(
                                recovery.load, path
                            )
                        except recovery.RecoveryError:
                            return self.async_abort(reason="credential_save_failed")
                        if self._pending_recovery:
                            record, saved = self._pending_recovery
                            try:
                                target = _resolve_camera_entry(
                                    self.hass, saved, record["identity"].get("fingerprint", "")
                                )
                            except ValueError:
                                return self.async_abort(reason="camera_identity_conflict")
                            if not target or not _credentials_saved(target, {
                                CONF_OWNER_PASSWORD: saved.owner_password,
                                CONF_LOGIN_TOKEN: saved.login_token,
                                CONF_USER_ID: saved.user_id,
                            }):
                                return await self.async_step_recover_adoption()
                            self._pending_recovery = None
                    if raw_device_uid and _validate_text_length(
                        raw_device_uid, MAX_ID_CHARS
                    ):
                        tclass, p2p_key, transport_uid = (
                            await self.hass.async_add_executor_job(
                                _safe_resolve_cloud_transport,
                                raw_device_uid,
                                _MANUAL_TRANSPORT_RESOLVE_TIMEOUT,
                            )
                        )
                        if (
                            tclass == "cs2"
                            and p2p_key
                            and _is_valid_p2p_key(p2p_key)
                        ):
                            self._ppp_keys[host] = p2p_key
                            self._hlp2p_uids.pop(host, None)
                        elif (
                            tclass == "hlp2p"
                            and transport_uid
                            and _validate_text_length(transport_uid, MAX_ID_CHARS)
                        ):
                            self._hlp2p_uids[host] = transport_uid
                            self._ppp_keys.pop(host, None)
                    routed = await self._async_probe_and_route(self._selected_host)
                    if routed is not None:
                        return routed
                    errors["base"] = (
                        "camera_timeout" if self._state == "timeout" else "cannot_connect"
                    )
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=default_target): _limited_text(
                    MAX_HOST_CHARS
                ),
                vol.Optional("device_uid", default=default_device_uid): _limited_text(
                    MAX_ID_CHARS, optional=True
                ),
            }
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)

    # -- bulk local adoption (unbound cameras only) -----------------------------

    async def async_step_bulk_entry(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Internal entry-creation step invoked via hass.config_entries.flow.async_init."""
        if not user_input:
            return self.async_abort(reason="invalid_input")
        host = str(user_input.get(CONF_HOST) or "").strip()
        name = str(user_input.get(CONF_NAME) or "").strip()
        owner_pwd = str(user_input.get(CONF_OWNER_PASSWORD) or "")
        user_id = str(user_input.get(CONF_USER_ID) or "")
        login_token = str(user_input.get(CONF_LOGIN_TOKEN) or "")
        device_pwd = str(user_input.get(CONF_DEVICE_PASSWORD) or DEFAULT_DEVICE_PASSWORD)
        vuid = str(user_input.get(CONF_VUID) or "").strip()
        transport_uid = str(user_input.get(CONF_TRANSPORT_UID) or "").strip()
        ppp_fp = (
            ""
            if transport_uid
            else str(user_input.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        )
        p2p_key = (
            ""
            if transport_uid
            else str(user_input.get(CONF_P2P_KEY) or "").strip()
        )
        rtsp_pwd = str(user_input.get(CONF_RTSP_PASSWORD) or DEFAULT_DEVICE_PASSWORD)
        if not host or not name or not owner_pwd:
            return self.async_abort(reason="invalid_input")
        if (
            not _validate_text_length(host, MAX_HOST_CHARS)
            or not _validate_text_length(name, MAX_NAME_CHARS)
            or not _validate_text_length(owner_pwd, MAX_PASSWORD_CHARS)
            or not _validate_text_length(user_id, MAX_ID_CHARS, allow_empty=True)
            or not _validate_text_length(login_token, MAX_TOKEN_CHARS, allow_empty=True)
            or not _validate_text_length(device_pwd, MAX_PASSWORD_CHARS)
            or not _validate_text_length(vuid, MAX_ID_CHARS, allow_empty=True)
            or not _validate_text_length(transport_uid, MAX_ID_CHARS, allow_empty=True)
            or not _is_valid_ppp_fingerprint(ppp_fp)
            or not _is_valid_p2p_key(p2p_key)
            or not _validate_text_length(rtsp_pwd, MAX_PASSWORD_CHARS, allow_empty=True)
        ):
            return self.async_abort(reason="invalid_input")
        ppp_fp_key = format_pppp_fingerprint_key(ppp_fp)
        uid = vuid or transport_uid or ppp_fp_key or host
        # Do not let an untouched discovery card for the same camera abort
        # entry creation after adoption has already rotated credentials.
        existing = await self.async_set_unique_id(uid, raise_on_progress=False)
        ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
        if existing is not None:
            if getattr(existing, "source", None) == ignore_source:
                remove_fn = getattr(
                    getattr(self.hass, "config_entries", None), "async_remove", None
                )
                if callable(remove_fn):
                    await remove_fn(existing.entry_id)
            else:
                return self.async_abort(reason="already_configured")
        else:
            self._abort_if_unique_id_configured()
        entries = list(self._async_current_entries())
        configured_hosts, configured_uids = _configured_identities(entries)
        configured_host_fps = _configured_host_fingerprints(entries)
        stored_host_fp = (configured_host_fps.get(host) or "").strip().lower()
        host_configured = host in configured_hosts and not (
            ppp_fp and stored_host_fp and ppp_fp != stored_host_fp
        )
        if (
            host_configured
            or (transport_uid and transport_uid in configured_uids)
            or (ppp_fp_key and ppp_fp_key in configured_uids)
            or (vuid and vuid in configured_uids)
        ):
            return self.async_abort(reason="already_configured")
        data = {
            CONF_HOST: host,
            CONF_OWNER_PASSWORD: owner_pwd,
            CONF_USER_ID: user_id,
            CONF_LOGIN_TOKEN: login_token,
            CONF_VUID: vuid,
            CONF_TRANSPORT_UID: transport_uid,
            CONF_DEVICE_PASSWORD: device_pwd,
            CONF_RTSP_PASSWORD: rtsp_pwd,
            CONF_NAME: name,
        }
        if ppp_fp:
            data[CONF_PPP_FINGERPRINT] = ppp_fp
        if p2p_key and p2p_key != DEFAULT_P2P_KEY and _is_valid_p2p_key(p2p_key):
            data[CONF_P2P_KEY] = p2p_key
        options: dict[str, Any] = {}
        if user_id:
            options[CONF_LOCAL_DETECTION] = bool(
                user_input.get(CONF_LOCAL_DETECTION, False)
            )
        if user_input.get(CONF_SIDEBAR_PANEL):
            options[CONF_SIDEBAR_PANEL] = True
        return self.async_create_entry(title=name, data=data, options=options)

    async def async_step_bulk_scan(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Scan both transports if needed and classify unconfigured hosts."""
        if not self._discovery_done:
            (
                self._discovered,
                self._hlp2p_uids,
                self._ppp_fingerprints,
                self._ppp_keys,
            ) = await _async_discover_merged_with_details(self.hass, 2.0, 1.5)
            self._discovery_done = True
        entries = list(self._async_current_entries())
        observed_fps = dict(self._ppp_fingerprints)
        self._discovered, self._hlp2p_uids, self._ppp_fingerprints = (
            self._filter_discovered_with_fingerprints(
                self._discovered, self._hlp2p_uids, self._ppp_fingerprints
            )
        )
        _backfill_ppp_fingerprints(self.hass, entries, observed_fps)
        if not self._discovered:
            return self.async_abort(reason="already_configured")

        async def _probe(host: str, known_tuid: str) -> tuple[str, str]:
            return await self.hass.async_add_executor_job(
                _probe_factory_state, host, known_tuid, self._observations
            )

        unbound, owned, unreachable, updated_uids = await async_classify_hosts(
            self._discovered,
            self._hlp2p_uids,
            _probe,
            max_concurrency=DEFAULT_CLASSIFY_CONCURRENCY,
        )
        self._hlp2p_uids = updated_uids
        self._bulk_unbound = unbound
        self._bulk_owned = owned
        self._bulk_unreachable = unreachable
        if not unbound:
            return await self.async_step_bulk_none_unbound()
        if len(unbound) == 1 and not owned and not unreachable:
            self._selected_host = unbound[0]
            return await self.async_step_adopt_unbound()
        return await self.async_step_bulk_select()

    async def async_step_bulk_none_unbound(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Explain that no unbound cameras were found for bulk local adoption."""
        if user_input is not None:
            if user_input.get("next_step") == "cloud_import":
                return await self.async_step_cloud_login()
            return await self.async_step_user()
        default_choice = "cloud_import" if self._bulk_owned else "back"
        schema = vol.Schema(
            {
                vol.Required("next_step", default=default_choice): vol.In(
                    {
                        "cloud_import": "Import cameras from O-KAM account (one login for all)",
                        "back": "Back to camera list",
                    }
                )
            }
        )
        return self.async_show_form(
            step_id="bulk_none_unbound",
            data_schema=schema,
            description_placeholders={
                "owned_count": str(len(self._bulk_owned)),
                "unreachable_count": str(len(self._bulk_unreachable)),
            },
        )

    async def async_step_bulk_select(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select unbound cameras and shared defaults before touching any camera."""
        errors: dict[str, str] = {}
        default_rtsp = _get_session_defaults(self.hass).get(
            "rtsp_password", DEFAULT_DEVICE_PASSWORD
        )
        default_selected = list(self._bulk_unbound)
        default_prefix = self._bulk_name_prefix
        default_local_det = self._bulk_local_detection
        default_sidebar = self._bulk_sidebar_panel

        if user_input is not None:
            raw_selected = user_input.get("cameras") or []
            if isinstance(raw_selected, str):
                raw_selected = [raw_selected]
            allowed = set(self._bulk_unbound)
            seen: set[str] = set()
            selected: list[str] = []
            for host in raw_selected:
                if host in allowed and host not in seen:
                    seen.add(host)
                    selected.append(host)
            prefix = str(user_input.get("name_prefix") or "").strip()
            rtsp_pwd = str(user_input.get(CONF_RTSP_PASSWORD) or "")
            local_det = bool(user_input.get(CONF_LOCAL_DETECTION, True))
            sidebar_panel = bool(user_input.get(CONF_SIDEBAR_PANEL, False))

            default_selected = selected
            default_prefix = prefix or DEFAULT_BULK_NAME_PREFIX
            default_rtsp = rtsp_pwd
            default_local_det = local_det
            default_sidebar = sidebar_panel

            if not selected:
                errors["cameras"] = "select_at_least_one"
            elif not _validate_text_length(prefix, MAX_BULK_PREFIX_CHARS):
                errors["name_prefix"] = "invalid_input"
            elif not _validate_text_length(
                rtsp_pwd, MAX_PASSWORD_CHARS, allow_empty=True
            ):
                errors[CONF_RTSP_PASSWORD] = "invalid_input"
            else:
                effective_rtsp = rtsp_pwd or DEFAULT_DEVICE_PASSWORD
                _set_session_default(self.hass, "rtsp_password", effective_rtsp)
                ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
                existing_titles = [
                    getattr(e, "title", "")
                    for e in self._async_current_entries()
                    if getattr(e, "source", None) != ignore_source
                ]
                names = format_camera_names(
                    prefix, len(selected), existing_names=existing_titles
                )
                self._bulk_name_prefix = prefix
                self._bulk_targets = list(zip(selected, names))
                self._bulk_rtsp_password = effective_rtsp
                self._bulk_local_detection = local_det
                self._bulk_sidebar_panel = sidebar_panel
                self._bulk_results = []
                self._bulk_started = False
                self._bulk_task = None
                return await self.async_step_bulk_progress()

        camera_options = [
            selector.SelectOptionDict(
                value=host,
                label=format_camera_label(
                    host,
                    self._hlp2p_uids.get(host, ""),
                    self._ppp_fingerprints.get(host, ""),
                ),
            )
            for host in self._bulk_unbound
        ]
        schema = vol.Schema(
            {
                vol.Required("cameras", default=default_selected): (
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=camera_options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                ),
                vol.Required("name_prefix", default=default_prefix): _limited_text(
                    MAX_BULK_PREFIX_CHARS
                ),
                vol.Optional(
                    CONF_RTSP_PASSWORD, default=default_rtsp
                ): _limited_text(MAX_PASSWORD_CHARS, optional=True),
                vol.Optional(
                    CONF_LOCAL_DETECTION, default=default_local_det
                ): bool,
                vol.Optional(
                    CONF_SIDEBAR_PANEL, default=default_sidebar
                ): bool,
            }
        )
        owned_note = (
            f"\n- **{len(self._bulk_owned)}** paired camera(s) are not listed. "
            "Use Import or manual single setup for those."
            if self._bulk_owned
            else ""
        )
        unreachable_note = (
            f"\n- **{len(self._bulk_unreachable)}** camera(s) did not answer and were skipped."
            if self._bulk_unreachable
            else ""
        )
        return self.async_show_form(
            step_id="bulk_select",
            data_schema=schema,
            description_placeholders={
                "unbound_count": str(len(self._bulk_unbound)),
                "owned_note": owned_note,
                "unreachable_note": unreachable_note,
            },
            errors=errors,
        )

    async def async_step_recover_adoption(self, user_input=None):
        """Verify the staged login and finish an interrupted password change."""
        record, creds = self._pending_recovery
        if user_input and getattr(self, "_discard_recovery", False):
            # Confirmed: the camera is still factory-fresh (or was replaced /
            # reset), so the staged record was never applied. Drop it and let
            # the user set the camera up normally.
            path = recovery.record_path(self.hass, self._selected_host)
            if path is not None:
                await self.hass.async_add_executor_job(path.unlink, missing_ok=True)
            self._pending_recovery = None
            self._discard_recovery = False
            return await self.async_step_manual()
        if user_input is None:
            return self.async_show_form(
                step_id="recover_adoption", data_schema=vol.Schema({}),
                description_placeholders={"host": self._selected_host},
            )
        try:
            identity = okam_adopt.AdoptionIdentity(**record["identity"])
        except TypeError:
            return self.async_abort(reason="credential_save_failed")
        if (identity.host != self._selected_host or creds.host != identity.host
                or not (identity.device_ids or identity.transport_uid or identity.fingerprint)):
            return self.async_abort(reason="camera_identity_conflict")
        try:
            result = await self.hass.async_add_executor_job(
                okam_adopt.recover_adoption, creds, identity, record
            )
        except recovery.RecoveryError:
            # The camera never left factory state, so the staged record was
            # never used. Let the user confirm the discard instead of
            # blocking this IP in recovery forever.
            self._discard_recovery = True
            return self.async_show_form(
                step_id="recover_adoption", data_schema=vol.Schema({}),
                description_placeholders={"host": self._selected_host},
            )
        except (OkamError, OSError):
            return self.async_abort(reason="recovery_unconfirmed")
        self._verified_adoption = identity
        self._adopted_unbound = True
        self._new_creds = result.credentials
        self._camera_name = record["name"]
        self._rtsp_password = record["rtsp_password"]
        return await self.async_step_finish()

    def _pause_rotation(self):
        self._rotation_paused = True

    def _adoption_identity(self, host, tuid, fingerprint, *, manual=False):
        observed = self._observations.get(host, okam_adopt.AdoptionIdentity(host))
        if (
            (observed.transport_uid and observed.transport_uid != tuid)
            or (fingerprint and observed.fingerprint and fingerprint != observed.fingerprint)
        ):
            raise OkamError("Camera identity changed during selection")
        identity = replace(
            observed, transport_uid=tuid, fingerprint=fingerprint or observed.fingerprint,
            manual=manual,
        )
        if self._rotation_paused:
            raise recovery.RecoveryError("Check camera storage before continuing")
        target = Credentials(
            host, "", "", transport_uid=tuid,
            vuid=identity.device_ids[0] if identity.device_ids else "",
        )
        try:
            existing = _resolve_camera_entry(self.hass, target, identity.fingerprint)
        except ValueError:
            raise OkamError("Conflicting camera identity") from None
        if getattr(existing, "source", None) == "ignore":
            existing = None
        if existing and not manual:
            raise OkamError("Camera already configured")
        if manual:
            if host in self._observations and not (identity.device_ids or tuid or identity.fingerprint):
                raise OkamError("Camera identity unavailable")
            self._adoption_entry = existing
        return identity

    async def _async_run_bulk_adopt(self) -> None:
        """Adopt selected unbound cameras one by one, persisting each immediately."""
        sleep_fn = (
            self._bulk_sleep_fn
            if self._bulk_sleep_fn is not None
            else asyncio.sleep
        )
        rtsp_pwd = self._bulk_rtsp_password
        local_det = self._bulk_local_detection
        want_sidebar = self._bulk_sidebar_panel
        sidebar_assigned = False

        async def _prepare(target: tuple[str, str]) -> BulkCameraPayload:
            host, name = target
            known_tuid = self._hlp2p_uids.get(host, "")
            known_fp = (
                ""
                if known_tuid
                else (self._ppp_fingerprints.get(host, "") or "").strip().lower()
            )
            known_fp_key = format_pppp_fingerprint_key(known_fp)
            entries = list(self._async_current_entries())
            configured_hosts, configured_uids = _configured_identities(entries)
            configured_host_fps = _configured_host_fingerprints(entries)
            stored_host_fp = (configured_host_fps.get(host) or "").strip().lower()
            host_configured = host in configured_hosts and not (
                known_fp and stored_host_fp and known_fp != stored_host_fp
            )
            if (
                host_configured
                or (known_tuid and known_tuid in configured_uids)
                or (known_fp_key and known_fp_key in configured_uids)
            ):
                raise BulkAlreadyAddedError(host)
            known_p2p_key = "" if known_tuid else self._ppp_keys.get(host, "")
            user_id = str(secrets.randbelow(900_000_000) + 100_000_000)
            try:
                identity = self._adoption_identity(host, known_tuid, known_fp)
                result = await self.hass.async_add_executor_job(
                    okam_adopt.adopt, host, user_id, name, DEFAULT_AREA,
                    rtsp_pwd, None, known_tuid, known_p2p_key or DEFAULT_P2P_KEY, identity,
                    recovery.record_path(self.hass, host),
                )
            except recovery.RecoveryError as err:
                self._rotation_paused = True
                raise BulkPrepareError("Check storage and retry by manual IP") from err
            except (OkamError, OSError, RuntimeError) as err:
                _LOGGER.warning("Bulk adoption failed for %s: %s", host, err)
                raise BulkPrepareError("could not adopt camera") from err
            if not result.rtsp_unlocked:
                _LOGGER.warning(
                    "Bulk camera %s adopted and credentials will be saved, "
                    "but post-rotation verification or RTSP/ONVIF unlock is pending",
                    host,
                )
            return BulkCameraPayload(
                host=host,
                name=name,
                credentials=result.credentials,
                rtsp_password=rtsp_pwd,
                local_detection=local_det,
                sidebar_panel=want_sidebar and not sidebar_assigned,
                rtsp_unlocked=result.rtsp_unlocked,
                on_save_failure=self._pause_rotation,
                ppp_fingerprint=(
                    ""
                    if result.credentials.transport_uid
                    else identity.fingerprint
                ),
            )

        def _on_result(res: BulkCameraResult) -> None:
            nonlocal sidebar_assigned
            if want_sidebar and not sidebar_assigned and res.status in (
                STATUS_ADDED,
                STATUS_ADDED_RTSP_PENDING,
            ):
                sidebar_assigned = True
            self._bulk_results.append(res)

        await async_run_bulk_engine(
            self.hass,
            self._bulk_targets,
            prepare_fn=_prepare,
            host_fn=lambda t: t[0],
            name_fn=lambda t: t[1],
            uid_fn=lambda t: self._hlp2p_uids.get(t[0], ""),
            stagger_seconds=BULK_ADOPT_STAGGER_SECONDS,
            max_concurrency=1,
            sleep_fn=sleep_fn,
            on_result=_on_result,
        )

    async def async_step_bulk_progress(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Run bulk adoption as a background progress task."""
        if self._bulk_task is None:
            if self._bulk_started:
                return self.async_show_progress_done(next_step_id="bulk_summary")
            if not self._bulk_targets:
                return self.async_abort(reason="invalid_input")
            self._bulk_started = True
            self._bulk_task = self.hass.async_create_task(
                self._async_run_bulk_adopt()
            )
        if not self._bulk_task.done():
            return self.async_show_progress(
                step_id="bulk_progress",
                progress_action="bulk_adopting",
                progress_task=self._bulk_task,
            )
        task = self._bulk_task
        self._bulk_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOGGER.error("Unexpected error during bulk adoption: %s", exc)
        return self.async_show_progress_done(next_step_id="bulk_summary")

    async def async_step_bulk_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show plain per-camera results and end the parent wizard cleanly."""
        summary = summarize_bulk_results(self._bulk_results)
        if user_input is not None:
            return self.async_abort(
                reason="bulk_done",
                description_placeholders={
                    "added": str(summary.total_added),
                    "already": str(summary.already_added),
                    "failed": str(summary.failed),
                },
            )
        pending_hint = (
            "\n\n- For **live video pending** cameras, open the camera's device page, "
            "enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it."
            if summary.rtsp_pending > 0
            else ""
        )
        return self.async_show_form(
            step_id="bulk_summary",
            description_placeholders={
                "added_count": str(summary.total_added),
                "rtsp_pending_count": str(summary.rtsp_pending),
                "already_count": str(summary.already_added),
                "failed_count": str(summary.failed),
                "details": "\n".join(summary.lines) or "- No cameras processed.",
                "pending_hint": pending_hint,
            },
        )

    # -- cloud account bulk import (paired cameras, read-only match first) -----

    async def async_step_cloud_login(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """One-time O-KAM login to match and stage multiple paired cameras."""
        self._clear_cloud_credentials()
        errors: dict[str, str] = {}
        cached_manual = _get_session_defaults(self.hass).get("manual_target", "")
        default_account = ""
        default_subnet = cached_manual if _is_subnet_input(cached_manual) else ""

        if user_input is not None:
            self._reset_cloud_state()
            account = str(user_input.get("cloud_account") or "").strip()
            password = str(user_input.get("cloud_password") or "")
            raw_subnet = str(user_input.get("subnet") or "").strip()
            default_account = account
            default_subnet = raw_subnet

            if not _validate_text_length(
                account, MAX_ACCOUNT_CHARS
            ) or not _validate_text_length(password, MAX_PASSWORD_CHARS):
                errors["base"] = "invalid_input"
            elif not _validate_text_length(
                raw_subnet, MAX_HOST_CHARS, allow_empty=True
            ):
                errors["subnet"] = "invalid_subnet"
            elif raw_subnet:
                try:
                    parse_subnet_cidr(raw_subnet)
                except ValueError as err:
                    errors["subnet"] = (
                        "subnet_too_large"
                        if "too large" in str(err)
                        else "invalid_subnet"
                    )
                else:
                    _set_session_default(self.hass, "manual_target", raw_subnet)

            if not errors:
                cams: list[CloudCameraRecord] | None = None
                try:
                    cams = await self.hass.async_add_executor_job(
                        fetch_cloud_cameras, account, password
                    )
                except OkamCloudUserNotFound:
                    errors["base"] = "cloud_user_not_found"
                except OkamCloudAuthError:
                    errors["base"] = "cloud_auth_failed"
                except OkamCloudError as err:
                    _LOGGER.warning("O-KAM cloud bulk import failed: %s", err)
                    errors["base"] = "cloud_connect_failed"
                finally:
                    # Drop local password reference immediately after fetch.
                    password = ""

                if cams is not None:
                    self._cloud_match_candidates = list(cams)
                    self._cloud_match_subnet = raw_subnet
                    self._cloud_match_task = None
                    self._cloud_match_started = False
                    self._cloud_match_progress = {
                        "done": 0,
                        "total": 0,
                        "fraction": 0.0,
                    }
                    self._cloud_match_next_step = "cloud_none_matched"
                    return await self.async_step_cloud_match_progress()

        schema = vol.Schema(
            {
                vol.Required("cloud_account", default=default_account): _limited_text(
                    MAX_ACCOUNT_CHARS
                ),
                vol.Required("cloud_password"): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional("subnet", default=default_subnet): _limited_text(
                    MAX_HOST_CHARS, optional=True
                ),
            }
        )
        return self.async_show_form(
            step_id="cloud_login", data_schema=schema, errors=errors
        )

    async def _async_run_cloud_match(self) -> None:
        """Scan LAN and match staged cloud records read-only in the background."""
        cams = list(self._cloud_match_candidates)
        raw_subnet = self._cloud_match_subnet

        def _on_progress(done: int, total: int) -> None:
            frac = 1.0 if total <= 0 else max(0.0, min(1.0, done / total))
            self._cloud_match_progress["done"] = done
            self._cloud_match_progress["total"] = total
            self._cloud_match_progress["fraction"] = frac

        try:
            disc_hosts, disc_uids, disc_fps, disc_keys = (
                await _async_discover_merged_with_details(self.hass, 2.0, 1.5)
            )
            if raw_subnet:
                (
                    sub_hosts,
                    sub_uids,
                    sub_fps,
                    sub_keys,
                ) = await self.hass.async_add_executor_job(
                    _safe_discover_subnet_with_details, raw_subnet, 1.5
                )
                disc_hosts, disc_uids, disc_fps = merge_discovery_with_fingerprints(
                    list(disc_hosts) + sub_hosts,
                    {**sub_uids, **disc_uids},
                    {**sub_fps, **disc_fps},
                )
                disc_keys = {**sub_keys, **disc_keys}
            entries = list(self._async_current_entries())
            ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")
            entry_hosts = [
                (entry.data.get(CONF_HOST) or "").strip()
                for entry in entries
                if getattr(entry, "source", None) != ignore_source
            ]
            if _derive_learned_subnets(
                entry_hosts,
                exclude_subnets=[raw_subnet] if raw_subnet else (),
                max_subnets=1,
            ):
                exclude_subnets = [raw_subnet] if raw_subnet else []
                primary_subnet = await self.hass.async_add_executor_job(
                    local_primary_subnet
                )
                if primary_subnet:
                    exclude_subnets.append(primary_subnet)
                learned_subnets = _derive_learned_subnets(
                    entry_hosts, exclude_subnets=exclude_subnets
                )
                if learned_subnets:
                    learned_results = await asyncio.gather(
                        *(
                            self.hass.async_add_executor_job(
                                _safe_discover_subnet_with_details,
                                learned_subnet,
                                1.5,
                            )
                            for learned_subnet in learned_subnets
                        )
                    )
                    for l_hosts, l_uids, l_fps, l_keys in learned_results:
                        disc_hosts, disc_uids, disc_fps = (
                            merge_discovery_with_fingerprints(
                                list(disc_hosts) + l_hosts,
                                {**l_uids, **disc_uids},
                                {**l_fps, **disc_fps},
                            )
                        )
                        disc_keys = {**l_keys, **disc_keys}
            configured_hosts, configured_uids = _configured_identities(entries)
            configured_host_fps = _configured_host_fingerprints(entries)
            unconf_hosts, unconf_uids, unconf_fps = (
                filter_unconfigured_with_fingerprints(
                    disc_hosts,
                    disc_uids,
                    configured_hosts,
                    configured_uids,
                    ppp_fingerprints=disc_fps,
                    configured_host_fps=configured_host_fps,
                )
            )
            _backfill_ppp_fingerprints(self.hass, entries, disc_fps)
            unconf_cams = [
                c for c in cams if c.uid.strip() not in configured_uids
            ]
            if not unconf_hosts or not unconf_cams:
                _on_progress(0, 0)
                matched: list[_StagedCloudCamera] = []
                unmatched_cloud = _dedupe_unmatched_cloud_nicknames(unconf_cams)
                unmatched_hosts = []
                for h in sorted(set(unconf_hosts)):
                    raw_tuid = (unconf_uids.get(h) or "").strip()
                    if raw_tuid:
                        suffix = raw_tuid[-6:] if len(raw_tuid) > 6 else raw_tuid
                    else:
                        fp_tag = format_pppp_fingerprint_suffix(unconf_fps.get(h) or "")
                        suffix = f"ppp:{fp_tag}" if fp_tag else ""
                    unmatched_hosts.append((h, suffix))
                updated_uids = dict(unconf_uids)
            else:
                matched, unmatched_cloud, unmatched_hosts, updated_uids = (
                    await _async_match_cloud_cameras(
                        self.hass,
                        unconf_hosts,
                        unconf_uids,
                        unconf_cams,
                        account_records=cams,
                        max_concurrency=DEFAULT_CLASSIFY_CONCURRENCY,
                        progress_cb=_on_progress,
                        ppp_fingerprints=unconf_fps,
                        ppp_keys=disc_keys,
                    )
                )
            extra_matched_uids: set[str] = set()
            filtered_matched: list[_StagedCloudCamera] = []
            for hit in matched:
                if not hit.transport_uid and not hit.ppp_fingerprint:
                    hit.ppp_fingerprint = (
                        unconf_fps.get(hit.host) or ""
                    ).strip().lower()
                hit_uids = {
                    u
                    for u in (
                        hit.live_vuid.strip(),
                        hit.transport_uid.strip(),
                        hit.cloud_uid.strip(),
                        format_pppp_fingerprint_key(hit.ppp_fingerprint),
                    )
                    if u
                }
                if hit_uids & configured_uids:
                    extra_matched_uids.update(hit_uids)
                    continue
                filtered_matched.append(hit)
            unmatched_hosts = [
                (h, suffix)
                for h, suffix in unmatched_hosts
                if not (
                    (updated_uids.get(h) or "").strip()
                    and (updated_uids.get(h) or "").strip() in configured_uids
                )
            ]
            self._cloud_already_count = _count_matched_configured_entries(
                entries,
                disc_hosts,
                {**disc_uids, **updated_uids},
                [c.uid for c in cams],
                extra_matched_uids,
                ppp_fingerprints=disc_fps,
            )
            self._hlp2p_uids = {**self._hlp2p_uids, **updated_uids}
            self._ppp_fingerprints = {**self._ppp_fingerprints, **disc_fps}
            self._ppp_keys = {**self._ppp_keys, **disc_keys}
            self._cloud_matched = filtered_matched
            self._cloud_unmatched_cloud = unmatched_cloud
            self._cloud_unmatched_hosts = unmatched_hosts
            self._cloud_match_next_step = (
                "cloud_select" if filtered_matched else "cloud_none_matched"
            )
        except asyncio.CancelledError:
            self._clear_cloud_credentials()
            raise
        except Exception:
            self._clear_cloud_credentials()
            raise
        finally:
            self._cloud_match_candidates = []
            self._cloud_match_subnet = ""

    async def async_step_cloud_match_progress(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Run LAN scan and read-only cloud matching as a background progress step."""
        if self._cloud_match_task is None:
            if self._cloud_match_started:
                return self.async_show_progress_done(
                    next_step_id=self._cloud_match_next_step
                )
            self._cloud_match_started = True
            self._cloud_match_task = self.hass.async_create_task(
                self._async_run_cloud_match()
            )

            def _on_match_done(task: asyncio.Task) -> None:
                self._cloud_match_candidates = []
                self._cloud_match_subnet = ""
                if task.cancelled() or task.exception() is not None:
                    self._clear_cloud_credentials()

            self._cloud_match_task.add_done_callback(_on_match_done)

        if not self._cloud_match_task.done():
            return self.async_show_progress(
                step_id="cloud_match_progress",
                progress_action="cloud_matching",
                progress_task=self._cloud_match_task,
            )
        task = self._cloud_match_task
        self._cloud_match_task = None
        if task.cancelled():
            self._clear_cloud_credentials()
            return self.async_show_progress_done(next_step_id="cloud_none_matched")
        exc = task.exception()
        if exc is not None:
            _LOGGER.error("Unexpected error during cloud camera matching: %s", exc)
            self._clear_cloud_credentials()
            return self.async_show_progress_done(next_step_id="cloud_none_matched")
        return self.async_show_progress_done(next_step_id=self._cloud_match_next_step)

    async def async_step_cloud_none_matched(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Plain guidance when no cloud cameras matched LAN hosts."""
        if user_input is not None:
            choice = user_input.get("next_step")
            self._reset_cloud_state()
            if choice == "manual":
                return await self.async_step_manual()
            if choice == "user":
                return await self.async_step_user()
            return await self.async_step_cloud_login()

        already_note = (
            f"\n- Already in Home Assistant: **{self._cloud_already_count}**"
            if self._cloud_already_count
            else ""
        )
        unmatched_cloud_note = (
            f"\n- Not found on this network: {', '.join(self._cloud_unmatched_cloud)}"
            if self._cloud_unmatched_cloud
            else ""
        )
        unmatched_hosts_note = (
            f"\n- Cameras that did not match this account: **{len(self._cloud_unmatched_hosts)}**"
            if self._cloud_unmatched_hosts
            else ""
        )
        schema = vol.Schema(
            {
                vol.Required("next_step", default="retry_login"): vol.In(
                    {
                        "retry_login": "Try again (subnet or another account)",
                        "manual": "Enter camera IP or scan subnet",
                        "user": "Back to camera list",
                    }
                )
            }
        )
        return self.async_show_form(
            step_id="cloud_none_matched",
            data_schema=schema,
            description_placeholders={
                "already_note": already_note,
                "unmatched_cloud_note": unmatched_cloud_note,
                "unmatched_hosts_note": unmatched_hosts_note,
            },
        )

    async def async_step_cloud_select(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Checklist of matched cloud cameras plus shared defaults before any write."""
        if not self._cloud_matched:
            return await self.async_step_cloud_none_matched()

        errors: dict[str, str] = {}
        default_selected = [entry.host for entry in self._cloud_matched]
        default_motion = "o_kam_app"
        default_rtsp = ""
        default_sidebar = self._cloud_sidebar_panel

        if user_input is not None:
            raw_selected = user_input.get("cameras") or []
            if isinstance(raw_selected, str):
                raw_selected = [raw_selected]
            by_host = {entry.host: entry for entry in self._cloud_matched}
            seen: set[str] = set()
            selected: list[str] = []
            for host in raw_selected:
                if host in by_host and host not in seen:
                    seen.add(host)
                    selected.append(host)
            motion_alerts = str(user_input.get("motion_alerts") or "o_kam_app")
            if motion_alerts not in ("home_assistant", "o_kam_app"):
                motion_alerts = "o_kam_app"
            rtsp_override = str(user_input.get("rtsp_password_override") or "").strip()
            sidebar_panel = bool(user_input.get(CONF_SIDEBAR_PANEL, False))

            default_selected = selected
            default_motion = motion_alerts
            default_rtsp = rtsp_override
            default_sidebar = sidebar_panel

            if not selected:
                errors["cameras"] = "select_at_least_one"
            elif not _validate_text_length(
                rtsp_override, MAX_PASSWORD_CHARS, allow_empty=True
            ):
                errors["rtsp_password_override"] = "invalid_input"
            else:
                if rtsp_override:
                    _set_session_default(self.hass, "rtsp_password", rtsp_override)
                self._cloud_targets = [by_host[h] for h in selected]
                # Drop unselected staged credentials immediately.
                self._cloud_matched = []
                self._cloud_motion_alerts = motion_alerts
                self._cloud_rtsp_override = rtsp_override
                self._cloud_sidebar_panel = sidebar_panel
                self._cloud_results = []
                self._cloud_started = False
                self._cloud_task = None
                return await self.async_step_cloud_progress()

        camera_options = [
            selector.SelectOptionDict(
                value=entry.host,
                label=(
                    f"{entry.nickname} ({entry.host}, ppp:{format_pppp_fingerprint_suffix(entry.ppp_fingerprint)})"
                    if entry.ppp_fingerprint and not entry.transport_uid
                    else f"{entry.nickname} ({entry.host})"
                ),
            )
            for entry in self._cloud_matched
        ]
        schema = vol.Schema(
            {
                vol.Required("cameras", default=default_selected): (
                    selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=camera_options,
                            multiple=True,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    )
                ),
                vol.Required("motion_alerts", default=default_motion): vol.In(
                    {
                        "o_kam_app": "O-KAM app",
                        "home_assistant": "Home Assistant",
                    }
                ),
                vol.Optional("rtsp_password_override", default=default_rtsp): (
                    _limited_text(MAX_PASSWORD_CHARS, optional=True)
                ),
                vol.Optional(CONF_SIDEBAR_PANEL, default=default_sidebar): bool,
            }
        )
        already_note = (
            f"\n- **{self._cloud_already_count}** camera(s) already in Home Assistant are hidden."
            if self._cloud_already_count
            else ""
        )
        unmatched_cloud_note = (
            f"\n- Not found on this network: {', '.join(self._cloud_unmatched_cloud)}."
            if self._cloud_unmatched_cloud
            else ""
        )
        unmatched_hosts_note = (
            f"\n- **{len(self._cloud_unmatched_hosts)}** camera(s) on your network did not match this account."
            if self._cloud_unmatched_hosts
            else ""
        )
        return self.async_show_form(
            step_id="cloud_select",
            data_schema=schema,
            description_placeholders={
                "matched_count": str(len(self._cloud_matched)),
                "already_note": already_note,
                "unmatched_cloud_note": unmatched_cloud_note,
                "unmatched_hosts_note": unmatched_hosts_note,
            },
            errors=errors,
        )

    async def _async_run_cloud_import(self) -> None:
        """Apply RTSP/ONVIF unlock (only if needed) and save selected cloud cameras."""
        sleep_fn = (
            self._cloud_sleep_fn
            if self._cloud_sleep_fn is not None
            else asyncio.sleep
        )
        targets = list(self._cloud_targets)
        local_det = self._cloud_motion_alerts == "home_assistant"
        rtsp_override = self._cloud_rtsp_override
        want_sidebar = self._cloud_sidebar_panel
        sidebar_assigned = False

        def _apply_one(staged: _StagedCloudCamera) -> tuple[Credentials, str, bool]:
            creds = Credentials(
                host=staged.host,
                owner_password=staged.owner_password,
                user_id=staged.user_id,
                login_token=staged.login_token,
                device_password=DEFAULT_DEVICE_PASSWORD,
                vuid=staged.live_vuid or staged.cloud_uid,
                transport_uid=staged.transport_uid,
                p2p_key=normalize_p2p_key(
                    staged.p2p_key or self._ppp_keys.get(staged.host, "")
                ),
            )
            client = OkamClient(creds)
            with OkamSession(
                creds,
                SessionConfig(discovery_timeout=2.5, request_timeout=4.0),
            ) as session:
                harvested = _read_status_and_webpwd(
                    client, session, staged.live_vuid or staged.cloud_uid
                )
                if harvested is None:
                    raise BulkPrepareError("camera rejected saved credentials")
                status_vars, live_vuid, live_rtsp = harvested
                new_live_ids = _extract_live_device_ids(status_vars)
                expected_ids = staged.live_device_ids
                if expected_ids is None:
                    expected_ids = (staged.live_vuid,) if staged.live_vuid else ()
                if not new_live_ids and not (
                    staged.verified_transport and staged.transport_uid
                    and _safe_probe_hlp2p(staged.host) == staged.transport_uid
                ):
                    raise BulkPrepareError("camera identity unavailable. Retry by manual IP")
                if set(expected_ids) != set(new_live_ids):
                    raise BulkPrepareError("camera identity changed since scan")
                creds.vuid = live_vuid
                detected_rtsp = live_rtsp or staged.detected_rtsp_password
                rtsp_unlocked = True
                if (
                    status_vars.get("ExUserSwitch") != "1"
                    and status_vars.get("support_Plaintext_Pwd") != "0"
                ):
                    unlock_pwd = (
                        rtsp_override or detected_rtsp or DEFAULT_DEVICE_PASSWORD
                    )
                    try:
                        client.enable_rtsp_onvif(session, rtsp_password=unlock_pwd)
                    except OkamError as err:
                        _LOGGER.warning(
                            "Auto-enabling RTSP/ONVIF on %s failed: %s",
                            staged.host,
                            err,
                        )
                        rtsp_unlocked = False
                    entry_rtsp = unlock_pwd
                else:
                    entry_rtsp = (
                        detected_rtsp or rtsp_override or DEFAULT_DEVICE_PASSWORD
                    )
                return creds, entry_rtsp, rtsp_unlocked

        async def _prepare(staged: _StagedCloudCamera) -> BulkCameraPayload:
            staged_fp = (
                ""
                if staged.transport_uid
                else (staged.ppp_fingerprint or "").strip().lower()
            )
            staged_fp_key = format_pppp_fingerprint_key(staged_fp)
            entries = list(self._async_current_entries())
            configured_hosts, configured_uids = _configured_identities(entries)
            configured_host_fps = _configured_host_fingerprints(entries)
            stored_host_fp = (configured_host_fps.get(staged.host) or "").strip().lower()
            host_configured = staged.host in configured_hosts and not (
                staged_fp and stored_host_fp and staged_fp != stored_host_fp
            )
            if (
                host_configured
                or (staged.transport_uid and staged.transport_uid in configured_uids)
                or (staged_fp_key and staged_fp_key in configured_uids)
                or (staged.live_vuid and staged.live_vuid in configured_uids)
                or (staged.cloud_uid and staged.cloud_uid in configured_uids)
            ):
                raise BulkAlreadyAddedError(staged.host)
            try:
                creds, entry_rtsp, rtsp_unlocked = (
                    await self.hass.async_add_executor_job(_apply_one, staged)
                )
            except BulkPrepareError:
                raise
            except OkamError as err:
                _LOGGER.warning(
                    "Cloud bulk import failed for %s: %s", staged.host, err
                )
                reason = (
                    "camera rejected saved credentials"
                    if _is_auth_rejection(err)
                    else "could not reach camera"
                )
                raise BulkPrepareError(reason) from err
            except (OSError, RuntimeError) as err:
                _LOGGER.warning(
                    "Cloud bulk import failed for %s: %s", staged.host, err
                )
                raise BulkPrepareError("could not reach camera") from err
            return BulkCameraPayload(
                host=staged.host,
                name=staged.nickname,
                credentials=creds,
                rtsp_password=entry_rtsp,
                local_detection=local_det,
                sidebar_panel=want_sidebar and not sidebar_assigned,
                rtsp_unlocked=rtsp_unlocked,
                ppp_fingerprint="" if creds.transport_uid else staged_fp,
            )

        def _on_result(res: BulkCameraResult) -> None:
            nonlocal sidebar_assigned
            if want_sidebar and not sidebar_assigned and res.status in (
                STATUS_ADDED,
                STATUS_ADDED_RTSP_PENDING,
            ):
                sidebar_assigned = True
            self._cloud_results.append(res)

        try:
            await async_run_bulk_engine(
                self.hass,
                targets,
                prepare_fn=_prepare,
                host_fn=lambda s: s.host,
                name_fn=lambda s: s.nickname,
                uid_fn=lambda s: s.transport_uid,
                stagger_seconds=BULK_ADOPT_STAGGER_SECONDS,
                max_concurrency=1,
                sleep_fn=sleep_fn,
                on_result=_on_result,
            )
        finally:
            self._clear_cloud_credentials()

    async def async_step_cloud_progress(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Run cloud bulk import as a background progress task."""
        if self._cloud_task is None:
            if self._cloud_started:
                return self.async_show_progress_done(next_step_id="cloud_summary")
            if not self._cloud_targets:
                self._clear_cloud_credentials()
                return self.async_abort(reason="invalid_input")
            self._cloud_started = True
            self._cloud_task = self.hass.async_create_task(
                self._async_run_cloud_import()
            )
            self._cloud_task.add_done_callback(
                lambda _task: self._clear_cloud_credentials()
            )
        if not self._cloud_task.done():
            return self.async_show_progress(
                step_id="cloud_progress",
                progress_action="cloud_importing",
                progress_task=self._cloud_task,
            )
        task = self._cloud_task
        self._cloud_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOGGER.error("Unexpected error during cloud bulk import: %s", exc)
        return self.async_show_progress_done(next_step_id="cloud_summary")

    async def async_step_cloud_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show plain per-camera results and clear staged cloud credentials."""
        self._clear_cloud_credentials()
        summary = summarize_bulk_results(self._cloud_results)
        if user_input is not None:
            self._reset_cloud_state()
            return self.async_abort(
                reason="cloud_import_done",
                description_placeholders={
                    "added": str(summary.total_added),
                    "already": str(summary.already_added),
                    "failed": str(summary.failed),
                },
            )
        pending_hint = (
            "\n\n- For **live video pending** cameras, open the camera's device page, "
            "enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it."
            if summary.rtsp_pending > 0
            else ""
        )
        return self.async_show_form(
            step_id="cloud_summary",
            description_placeholders={
                "added_count": str(summary.total_added),
                "rtsp_pending_count": str(summary.rtsp_pending),
                "already_count": str(summary.already_added),
                "failed_count": str(summary.failed),
                "details": "\n".join(summary.lines) or "- No cameras processed.",
                "pending_hint": pending_hint,
            },
        )

    # -- unbound camera: one-click adoption ------------------------------------

    async def async_step_adopt_unbound(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        default_rtsp = _get_session_defaults(self.hass).get(
            "rtsp_password", DEFAULT_DEVICE_PASSWORD
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="O-KAM Camera"): _limited_text(
                    MAX_NAME_CHARS
                ),
                vol.Optional(
                    CONF_RTSP_PASSWORD, default=default_rtsp
                ): _limited_text(MAX_PASSWORD_CHARS, optional=True),
            }
        )
        if user_input is not None:
            user_id = str(secrets.randbelow(900_000_000) + 100_000_000)
            rtsp_pwd = user_input.get(CONF_RTSP_PASSWORD) or DEFAULT_DEVICE_PASSWORD
            if not _validate_text_length(
                user_input[CONF_NAME], MAX_NAME_CHARS
            ) or not _validate_text_length(rtsp_pwd, MAX_PASSWORD_CHARS):
                errors["base"] = "invalid_input"
                return self.async_show_form(
                    step_id="adopt_unbound",
                    data_schema=schema,
                    description_placeholders={"host": self._selected_host or ""},
                    errors=errors,
                )
            host = self._selected_host or ""
            camera_name = user_input[CONF_NAME]
            known_tuid = self._hlp2p_uids.get(host, "")
            host_key = self._ppp_keys.get(host, "")
            ppp_fp = (
                ""
                if known_tuid
                else (self._ppp_fingerprints.get(host, "") or "").strip().lower()
            )
            hass = self.hass
            try:
                identity = self._adoption_identity(
                    host, known_tuid, ppp_fp, manual=host == self._manual_host,
                )
            except OkamError:
                return self.async_abort(reason="camera_identity_conflict")
            ppp_fp = identity.fingerprint
            selected_entry = self._adoption_entry
            state = {"cancelled": False, "persisted": False}

            async def _persist_detached(result: Any) -> None:
                creds = result.credentials
                if not result.rtsp_unlocked:
                    _LOGGER.warning(
                        "Camera %s adopted, but post-rotation "
                        "verification or RTSP/ONVIF unlock had a transient error; "
                        "enable and press 'Enable RTSP / ONVIF' in Diagnostics if streams do not load",
                        host,
                    )
                _set_session_default(hass, "rtsp_password", rtsp_pwd)
                eff_fp = "" if creds.transport_uid else ppp_fp
                raw_cred_key = (creds.p2p_key or "").strip()
                if creds.transport_uid:
                    eff_key = ""
                elif raw_cred_key and raw_cred_key != DEFAULT_P2P_KEY:
                    eff_key = raw_cred_key
                else:
                    eff_key = normalize_p2p_key(host_key or raw_cred_key)
                ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")

                def resolve_entry():
                    target = _resolve_camera_entry(hass, creds, eff_fp)
                    if selected_entry is not None and target is not selected_entry:
                        raise ValueError("Selected camera entry changed")
                    return target

                async def find_entry():
                    for attempt in range(2):
                        try:
                            entry = resolve_entry()
                        except ValueError:
                            if attempt:
                                raise
                            await asyncio.sleep(0)
                            continue
                        if getattr(entry, "source", None) == ignore_source:
                            await hass.config_entries.async_remove(entry.entry_id)
                            return resolve_entry()
                        return entry

                existing = self._repair_entry or await find_entry()

                async def update_existing(existing, attempts=2):
                    data = self._credential_data(creds, rtsp_pwd, camera_name, eff_fp, eff_key)
                    if not eff_fp and not creds.transport_uid:
                        prev_fp = (
                            existing.data.get(CONF_PPP_FINGERPRINT) or ""
                        ).strip().lower()
                        if prev_fp:
                            data[CONF_PPP_FINGERPRINT] = prev_fp
                    if (
                        CONF_P2P_KEY not in data
                        and not creds.transport_uid
                        and host not in self._ppp_keys
                    ):
                        prev_key = str(existing.data.get(CONF_P2P_KEY) or "").strip()
                        if (
                            prev_key
                            and prev_key != DEFAULT_P2P_KEY
                            and _is_valid_p2p_key(prev_key)
                        ):
                            data[CONF_P2P_KEY] = prev_key
                    clean_options = {
                        k: v
                        for k, v in existing.options.items()
                        if k not in (CONF_RTSP_PASSWORD, CONF_LOGIN_TOKEN)
                    }
                    clean_options.setdefault(CONF_LOCAL_DETECTION, True)
                    await _save_credentials(
                        hass, existing, resolve_entry, camera_name, data, clean_options, attempts
                    )

                payload_creds = (
                    replace(creds, p2p_key=eff_key)
                    if not creds.transport_uid and eff_key != creds.p2p_key
                    else creds
                )
                payload = BulkCameraPayload(
                    host=creds.host,
                    name=camera_name,
                    credentials=payload_creds,
                    rtsp_password=rtsp_pwd,
                    local_detection=True,
                    rtsp_unlocked=result.rtsp_unlocked,
                    ppp_fingerprint=eff_fp,
                )
                for attempt in range(2):
                    if existing is not None:
                        await update_existing(existing)
                        return
                    saved = await async_create_bulk_entry(hass, payload)
                    if saved.status in (STATUS_ADDED, STATUS_ADDED_RTSP_PENDING):
                        created_id = getattr(saved, "entry_id", "")
                        if created_id:
                            entry = next((candidate for candidate in
                                          hass.config_entries.async_entries(DOMAIN)
                                          if candidate.entry_id == created_id), None)
                        else:
                            entry = resolve_entry()
                        data = self._credential_data(creds, rtsp_pwd, camera_name, eff_fp, eff_key)
                        if entry is None:
                            raise RuntimeError("Camera entry missing")
                        try:
                            matches = resolve_entry() is entry
                        except ValueError:
                            matches = False
                        if not matches or not _credentials_saved(entry, data):
                            await update_existing(entry, attempts=1)
                        return
                    if saved.status == STATUS_ALREADY_ADDED or attempt == 0:
                        await asyncio.sleep(0)
                    existing = await find_entry()
                if existing is not None:
                    await update_existing(existing)
                    return
                raise RuntimeError("No matching saved camera entry")

            async def _persist_detached_safe(result: Any) -> None:
                try:
                    await _persist_detached(result)
                except Exception:  # noqa: BLE001 - best-effort detached save
                    _LOGGER.error(
                        "Cannot confirm rotated credentials for %s after adoption. "
                        "Check the camera entry and storage errors before pairing again.",
                        host,
                    )

            def _spawn_persist_detached(result: Any) -> asyncio.Task[None]:
                task = asyncio.create_task(_persist_detached_safe(result))
                _IN_FLIGHT_ADOPTIONS.add(task)
                task.add_done_callback(_IN_FLIGHT_ADOPTIONS.discard)
                return task

            async def _run_adopt_shielded() -> tuple[str, Any]:
                try:
                    result = await hass.async_add_executor_job(
                        okam_adopt.adopt, host, user_id, camera_name, DEFAULT_AREA,
                        rtsp_pwd, None, known_tuid, host_key or DEFAULT_P2P_KEY, identity,
                        recovery.record_path(hass, host),
                    )
                except (OkamError, OSError, RuntimeError) as err:
                    return ("error", err)
                if state["cancelled"] and not state["persisted"]:
                    state["persisted"] = True
                    await _persist_detached_safe(result)
                return ("ok", result)

            adopt_task = asyncio.create_task(_run_adopt_shielded())
            _IN_FLIGHT_ADOPTIONS.add(adopt_task)
            adopt_task.add_done_callback(_IN_FLIGHT_ADOPTIONS.discard)
            try:
                status, payload_or_err = await asyncio.shield(adopt_task)
            except asyncio.CancelledError:
                state["cancelled"] = True
                if adopt_task.done() and not adopt_task.cancelled():
                    if adopt_task.exception() is None:
                        st, val = adopt_task.result()
                        if st == "ok" and not state["persisted"]:
                            state["persisted"] = True
                            _spawn_persist_detached(val)
                raise

            if status == "error":
                if isinstance(payload_or_err, recovery.RecoveryError):
                    return self.async_abort(reason="credential_save_failed")
                errors["base"] = "adopt_failed"
                _LOGGER.warning("adoption failed: %s", payload_or_err)
            else:
                result = payload_or_err
                if not result.rtsp_unlocked:
                    _LOGGER.warning(
                        "Camera %s adopted, but post-rotation "
                        "verification or RTSP/ONVIF unlock had a transient error; "
                        "enable and press 'Enable RTSP / ONVIF' in Diagnostics if streams do not load",
                        host,
                    )
                _set_session_default(hass, "rtsp_password", rtsp_pwd)
                self._verified_adoption = identity
                self._new_creds = result.credentials
                self._camera_name = camera_name
                self._rtsp_password = rtsp_pwd
                self._local_detection = True
                self._adopted_unbound = True
                self._adopted_finish_committed = False
                self._repair_entry = None
                try:
                    finished = await self.async_step_finish()
                except (asyncio.CancelledError, Exception):
                    if not self._adopted_finish_committed:
                        _spawn_persist_detached(result)
                    raise
                if finished.get("type") == "create_entry" or finished.get("reason") == "reconfigured":
                    state["persisted"] = True
                elif finished.get("reason") != "credential_save_failed":
                    # Failed repairs already exhausted the retry on the original entry.
                    _spawn_persist_detached(result)
                return finished
        return self.async_show_form(
            step_id="adopt_unbound",
            data_schema=schema,
            description_placeholders={"host": self._selected_host or ""},
            errors=errors,
        )

    # -- owned camera: keep-app vs fully-local -----------------------------------

    async def async_step_owned_choice(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        schema = vol.Schema(
            {
                vol.Required("mode"): vol.In(
                    {
                        "keep_app_cloud": "Keep app + all controls (1-time login)",
                        "keep_app": "Keep app + video & PTZ (no login)",
                        "fully_local": "Fully local (removes app)",
                        "have_creds": "Manual credentials (advanced)",
                    }
                )
            }
        )
        if user_input is not None:
            if user_input["mode"] == "keep_app_cloud":
                return await self.async_step_keep_app_cloud()
            if user_input["mode"] == "keep_app":
                return await self.async_step_keep_app()
            if user_input["mode"] == "fully_local":
                return await self.async_step_owned_local_instructions()
            if user_input["mode"] == "have_creds":
                return await self.async_step_have_creds()
        return self.async_show_form(step_id="owned_choice", data_schema=schema)

    async def async_step_keep_app_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """One-time O-KAM login to import local Owner credentials (keeps stock app)."""
        errors: dict[str, str] = {}
        schema = vol.Schema(
            {
                vol.Required("cloud_account"): _limited_text(MAX_ACCOUNT_CHARS),
                vol.Required("cloud_password"): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_NAME, default=""): _limited_text(
                    MAX_NAME_CHARS, optional=True
                ),
                vol.Optional(CONF_RTSP_PASSWORD, default=""): _limited_text(
                    MAX_PASSWORD_CHARS, optional=True
                ),
            }
        )
        if user_input is not None:
            account = user_input["cloud_account"].strip()
            password = user_input["cloud_password"]
            opt_name = user_input.get(CONF_NAME, "").strip()
            opt_rtsp = user_input.get(CONF_RTSP_PASSWORD, "").strip()
            if (
                not _validate_text_length(account, MAX_ACCOUNT_CHARS)
                or not _validate_text_length(password, MAX_PASSWORD_CHARS)
                or not _validate_text_length(opt_name, MAX_NAME_CHARS, allow_empty=True)
                or not _validate_text_length(opt_rtsp, MAX_PASSWORD_CHARS, allow_empty=True)
            ):
                errors["base"] = "invalid_input"
                return self.async_show_form(
                    step_id="keep_app_cloud",
                    data_schema=schema,
                    description_placeholders={"host": self._selected_host or ""},
                    errors=errors,
                )
            host = self._selected_host or ""
            cams: list[CloudCameraRecord] | None = None
            try:
                cams = await self.hass.async_add_executor_job(
                    fetch_cloud_cameras, account, password
                )
            except OkamCloudUserNotFound:
                errors["base"] = "cloud_user_not_found"
            except OkamCloudAuthError:
                errors["base"] = "cloud_auth_failed"
            except OkamCloudError as err:
                _LOGGER.warning("O-KAM cloud import failed: %s", err)
                errors["base"] = "cloud_connect_failed"
            finally:
                password = ""
            if cams is not None:
                identity_unavailable = False
                desired_rtsp = user_input.get(CONF_RTSP_PASSWORD, "").strip()

                known_tuid = self._hlp2p_uids.get(host, "")
                known_p2p_key = self._ppp_keys.get(host, "")

                def _should_enable_rtsp(status_vars: dict[str, str]) -> bool:
                    return (
                        status_vars.get("ExUserSwitch") != "1"
                        and status_vars.get("support_Plaintext_Pwd") != "0"
                    )

                def _finish_matched(
                    cam: CloudCameraRecord,
                    creds: Credentials,
                    session: OkamSession,
                    status_vars: dict[str, str],
                    live_vuid: str,
                    detected_rtsp: str,
                    transport_uid: str,
                ) -> tuple[CloudCameraRecord, Credentials, str]:
                    nonlocal identity_unavailable
                    if (
                        _assess_cloud_match_identity(
                            cam, transport_uid, status_vars, cams or ()
                        )
                        == "conflict"
                    ):
                        raise _CloudIdentityConflict()
                    if not _extract_live_device_ids(status_vars) and not (
                        transport_uid and _record_matches_transport_uid(cam, transport_uid)
                        and _safe_probe_hlp2p(host) == transport_uid
                    ):
                        identity_unavailable = True
                        raise _CloudIdentityConflict()
                    creds.vuid = live_vuid
                    if not transport_uid:
                        creds.p2p_key = normalize_p2p_key(
                            getattr(session, "p2p_key", creds.p2p_key)
                        )
                    # Auto-enable RTSP/ONVIF only when supported and not yet enabled
                    if _should_enable_rtsp(status_vars):
                        unlock_pwd = desired_rtsp or detected_rtsp or DEFAULT_DEVICE_PASSWORD
                        try:
                            OkamClient(creds).enable_rtsp_onvif(
                                session, rtsp_password=unlock_pwd
                            )
                            detected_rtsp = unlock_pwd
                        except OkamError as err:
                            _LOGGER.warning(
                                "Auto-enabling RTSP/ONVIF on %s failed: %s", host, err
                            )
                    return cam, creds, detected_rtsp

                def _try_candidate(
                    cam: CloudCameraRecord, transport_uid: str
                ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                    p2p_key = normalize_p2p_key(cam.p2p_key or known_p2p_key)
                    for candidate_pwd in cam.candidate_passwords():
                        creds = _cloud_candidate_creds(
                            host,
                            cam,
                            transport_uid,
                            p2p_key=p2p_key,
                            owner_password=candidate_pwd,
                        )
                        client = OkamClient(creds)
                        try:
                            with OkamSession(
                                creds,
                                SessionConfig(discovery_timeout=2.5, request_timeout=4.0),
                            ) as session:
                                harvested = _read_status_and_webpwd(
                                    client,
                                    session,
                                    cam.uid,
                                    identity_check=lambda sv: _assess_cloud_match_identity(
                                        cam, transport_uid, sv, cams or ()
                                    ),
                                )
                                if harvested is None:
                                    continue
                                status_vars, live_vuid, detected_rtsp = harvested
                                return _finish_matched(
                                    cam,
                                    creds,
                                    session,
                                    status_vars,
                                    live_vuid,
                                    detected_rtsp,
                                    transport_uid,
                                )
                        except _CloudIdentityConflict:
                            return None
                        except OkamError as err:
                            if not _is_auth_rejection(err):
                                return None
                    return None

                def _try_pppp_pool(
                    candidates: list[CloudCameraRecord],
                ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                    initial_p2p_key = normalize_p2p_key(
                        known_p2p_key
                        or next((c.p2p_key for c in candidates if c.p2p_key), "")
                    )
                    resolved_p2p_key = known_p2p_key
                    session: OkamSession | None = None
                    use_dedicated = False

                    def _close_probe() -> None:
                        nonlocal session
                        if session is not None:
                            closing = session
                            session = None
                            try:
                                closing.__exit__(None, None, None)
                            except (OkamError, OSError):
                                pass

                    def _try_dedicated_pwd(
                        cam: CloudCameraRecord, candidate_pwd: str
                    ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                        creds = _cloud_candidate_creds(
                            host,
                            cam,
                            "",
                            p2p_key=normalize_p2p_key(
                                resolved_p2p_key or cam.p2p_key or known_p2p_key
                            ),
                            owner_password=candidate_pwd,
                        )
                        client = OkamClient(creds)
                        with OkamSession(
                            creds,
                            SessionConfig(discovery_timeout=2.5, request_timeout=4.0),
                        ) as ded_session:
                            harvested = _read_status_and_webpwd(
                                client,
                                ded_session,
                                cam.uid,
                                identity_check=lambda sv: _assess_cloud_match_identity(
                                    cam, "", sv, cams or ()
                                ),
                            )
                            if harvested is None:
                                return None
                            status_vars, live_vuid, detected_rtsp = harvested
                            return _finish_matched(
                                cam,
                                creds,
                                ded_session,
                                status_vars,
                                live_vuid,
                                detected_rtsp,
                                "",
                            )

                    def _probe_pwd_on_open_session(
                        cam: CloudCameraRecord,
                        candidate_pwd: str,
                        open_session: OkamSession,
                    ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                        nonlocal resolved_p2p_key
                        session_key = normalize_p2p_key(
                            getattr(open_session, "p2p_key", initial_p2p_key)
                        )
                        resolved_p2p_key = session_key
                        creds = _cloud_candidate_creds(
                            host,
                            cam,
                            "",
                            p2p_key=session_key,
                            owner_password=candidate_pwd,
                        )
                        client = OkamClient(creds)
                        harvested = _read_status_and_webpwd(
                            client,
                            open_session,
                            cam.uid,
                            authenticate_creds=creds,
                            identity_check=lambda sv: _assess_cloud_match_identity(
                                cam, "", sv, cams or ()
                            ),
                        )
                        if harvested is None:
                            return None
                        status_vars, live_vuid, detected_rtsp = harvested
                        return _finish_matched(
                            cam,
                            creds,
                            open_session,
                            status_vars,
                            live_vuid,
                            detected_rtsp,
                            "",
                        )

                    try:
                        for cam in candidates:
                            for candidate_pwd in cam.candidate_passwords():
                                if use_dedicated:
                                    try:
                                        hit = _try_dedicated_pwd(cam, candidate_pwd)
                                    except _CloudIdentityConflict:
                                        break
                                    except (OkamError, OSError) as err:
                                        if _is_transport_unreachable_error(err):
                                            return None
                                        continue
                                    if hit is not None:
                                        return hit
                                    continue
                                if session is None:
                                    try:
                                        session = _open_cloud_probe_session(
                                            host, "", initial_p2p_key
                                        )
                                    except (OkamError, OSError):
                                        return None
                                try:
                                    hit = _probe_pwd_on_open_session(
                                        cam, candidate_pwd, session
                                    )
                                except _CloudIdentityConflict:
                                    break
                                except (OkamError, OSError) as err:
                                    if _is_eye4_auth_required_error(err):
                                        _close_probe()
                                        use_dedicated = True
                                        try:
                                            hit = _try_dedicated_pwd(cam, candidate_pwd)
                                        except _CloudIdentityConflict:
                                            break
                                        except (OkamError, OSError) as fb_err:
                                            if _is_transport_unreachable_error(fb_err):
                                                return None
                                            continue
                                        if hit is not None:
                                            return hit
                                        continue
                                    if _is_auth_rejection(err):
                                        continue
                                    if _is_transport_unreachable_error(err):
                                        _close_probe()
                                        return None
                                    # Mid-session drop/timeout: reopen once and retry
                                    # this candidate before moving on.
                                    _close_probe()
                                    try:
                                        session = _open_cloud_probe_session(
                                            host, "", resolved_p2p_key or initial_p2p_key
                                        )
                                    except (OkamError, OSError) as reopen_err:
                                        if _is_transport_unreachable_error(reopen_err):
                                            return None
                                        continue
                                    try:
                                        hit = _probe_pwd_on_open_session(
                                            cam, candidate_pwd, session
                                        )
                                    except _CloudIdentityConflict:
                                        break
                                    except (OkamError, OSError) as retry_err:
                                        if _is_eye4_auth_required_error(retry_err):
                                            _close_probe()
                                            use_dedicated = True
                                            try:
                                                hit = _try_dedicated_pwd(
                                                    cam, candidate_pwd
                                                )
                                            except _CloudIdentityConflict:
                                                break
                                            except (OkamError, OSError) as fb_err:
                                                if _is_transport_unreachable_error(
                                                    fb_err
                                                ):
                                                    return None
                                                continue
                                            if hit is not None:
                                                return hit
                                            continue
                                        if not _is_auth_rejection(retry_err):
                                            _close_probe()
                                        if _is_transport_unreachable_error(retry_err):
                                            return None
                                        continue
                                if hit is not None:
                                    return hit
                        return None
                    finally:
                        _close_probe()

                def _match_camera(
                    candidates: list[CloudCameraRecord],
                ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                    # If PPPP key is already known and HLP2P UID is absent, try PPPP first
                    # to avoid burning battery sleep time on HLP2P probes.
                    if known_p2p_key and not known_tuid:
                        hit = _try_pppp_pool(candidates)
                        if hit is not None:
                            return hit
                        t_uid = probe_hlp2p(host, timeout=1.5) or ""
                        if t_uid:
                            for cam in _prioritize_cloud_candidates(candidates, t_uid):
                                hit = _try_candidate(cam, t_uid)
                                if hit is not None:
                                    return hit
                        for cam in candidates:
                            if cam.transport_uid:
                                hit = _try_candidate(cam, cam.transport_uid)
                                if hit is not None:
                                    return hit
                        return None
                    # 1. Use already-detected HLP2P transport UID (or probe locally over UDP 65530)
                    t_uid = known_tuid or (probe_hlp2p(host, timeout=1.5) or "")
                    if t_uid:
                        for cam in _prioritize_cloud_candidates(candidates, t_uid):
                            hit = _try_candidate(cam, t_uid)
                            if hit is not None:
                                return hit
                    # 2. Try cloud-resolved HLP2P transport UID when LAN probe didn't return one
                    for cam in candidates:
                        if cam.transport_uid:
                            hit = _try_candidate(cam, cam.transport_uid)
                            if hit is not None:
                                return hit
                    # 3. Try classic PPPP (UDP 32108)
                    return _try_pppp_pool(candidates)

                matched = await self.hass.async_add_executor_job(_match_camera, cams)
                if matched is None:
                    errors["base"] = (
                        "identity_unavailable" if identity_unavailable else "cloud_camera_not_matched"
                    )
                else:
                    cam, creds, detected_rtsp = matched
                    if host:
                        if creds.transport_uid:
                            self._hlp2p_uids[host] = creds.transport_uid
                            self._ppp_keys.pop(host, None)
                        else:
                            self._ppp_keys[host] = normalize_p2p_key(creds.p2p_key)
                    if desired_rtsp:
                        _set_session_default(self.hass, "rtsp_password", desired_rtsp)
                    self._new_creds = creds
                    self._is_keep_app_cloud = True
                    self._camera_name = (
                        user_input.get(CONF_NAME, "").strip()
                        or cam.nickname
                        or "O-KAM Camera"
                    )
                    self._rtsp_password = (
                        detected_rtsp
                        or desired_rtsp
                        or DEFAULT_DEVICE_PASSWORD
                    )
                    return await self.async_step_finish()
        return self.async_show_form(
            step_id="keep_app_cloud",
            data_schema=schema,
            description_placeholders={"host": self._selected_host or ""},
            errors=errors,
        )

    async def async_step_keep_app(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Connect alongside the stock O-KAM app using its Plaintext/RTSP password."""
        errors: dict[str, str] = {}
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="O-KAM Camera"): _limited_text(
                    MAX_NAME_CHARS
                ),
                vol.Required(CONF_RTSP_PASSWORD): _limited_text(MAX_PASSWORD_CHARS),
            }
        )
        if user_input is not None:
            ex_pwd = user_input[CONF_RTSP_PASSWORD]
            if not _validate_text_length(
                user_input[CONF_NAME], MAX_NAME_CHARS
            ) or not _validate_text_length(ex_pwd, MAX_PASSWORD_CHARS):
                errors["base"] = "invalid_input"
                return self.async_show_form(
                    step_id="keep_app", data_schema=schema, errors=errors
                )
            creds = Credentials(
                host=self._selected_host or "",
                owner_password=ex_pwd,
                user_id="",  # empty userId selects ExUser (code 254) auth
                login_token="",
                device_password=DEFAULT_DEVICE_PASSWORD,
                transport_uid=self._hlp2p_uids.get(self._selected_host or "", ""),
                p2p_key=normalize_p2p_key(
                    self._ppp_keys.get(self._selected_host or "", "")
                ),
            )

            def _check_ex() -> str:
                with OkamSession(creds, SessionConfig(discovery_timeout=4.0, request_timeout=4.0)) as session:
                    resp = session.request(
                        "get_status.cgi",
                        [
                            ("loginuse", "admin"),
                            ("loginpas", ex_pwd),
                            ("user", "admin"),
                            ("pwd", DEFAULT_DEVICE_PASSWORD),
                        ],
                        expect="deviceid",
                    )
                    if not creds.transport_uid:
                        creds.p2p_key = normalize_p2p_key(
                            getattr(session, "p2p_key", creds.p2p_key)
                        )
                    return resp

            try:
                body = await self.hass.async_add_executor_job(_check_ex)
            except OkamError as err:
                errors["base"] = "auth_failed" if _is_auth_rejection(err) else "cannot_connect"
                _LOGGER.warning("keep_app credential check failed: %s", err)
            else:
                if "result= 0" in body or "result=0" in body:
                    vars_ = parse_vars(body)
                    creds.vuid = vars_.get("realdeviceid", "") or vars_.get("deviceid", "")
                    self._new_creds = creds
                    self._camera_name = user_input[CONF_NAME]
                    self._rtsp_password = ex_pwd
                    return await self.async_step_finish()
                errors["base"] = "auth_failed"
        return self.async_show_form(step_id="keep_app", data_schema=schema, errors=errors)

    async def async_step_owned_local_instructions(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """User performs app -> Delete Device (wifi is kept), then we re-probe."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = self._selected_host or ""
            known_tuid = self._hlp2p_uids.get(host, "")
            known_key = "" if known_tuid else self._ppp_keys.get(host, "")
            if known_key and known_key != DEFAULT_P2P_KEY:
                state, detected_tuid, detected_key = (
                    await self.hass.async_add_executor_job(
                        _probe_factory_state_with_key,
                        host,
                        known_tuid,
                        known_key, self._observations,
                    )
                )
                if detected_key and not detected_tuid and host:
                    self._ppp_keys[host] = detected_key
            else:
                state, detected_tuid = await self.hass.async_add_executor_job(
                    _probe_factory_state,
                    host,
                    known_tuid, self._observations,
                )
            if detected_tuid and self._selected_host:
                self._hlp2p_uids[self._selected_host] = detected_tuid
            _LOGGER.info("owned_local re-probe state: %s", state)
            if state == "unbound":
                return await self.async_step_adopt_unbound()
            errors["base"] = "still_owned" if state == "owned" else "cannot_connect"
        return self.async_show_form(step_id="owned_local_instructions", errors=errors)

    # -- existing credentials (re-install / already adopted camera) --------------

    async def async_step_have_creds(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        default_rtsp = _get_session_defaults(self.hass).get(
            "rtsp_password", DEFAULT_DEVICE_PASSWORD
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="O-KAM Camera"): _limited_text(
                    MAX_NAME_CHARS
                ),
                vol.Required(CONF_OWNER_PASSWORD): _limited_text(MAX_PASSWORD_CHARS),
                vol.Required(CONF_USER_ID): _limited_text(MAX_ID_CHARS),
                vol.Optional(CONF_LOGIN_TOKEN, default=""): _limited_text(
                    MAX_TOKEN_CHARS, optional=True
                ),
                vol.Optional(CONF_VUID, default=""): _limited_text(
                    MAX_ID_CHARS, optional=True
                ),
                vol.Optional(CONF_RTSP_PASSWORD, default=default_rtsp): _limited_text(
                    MAX_PASSWORD_CHARS, optional=True
                ),
            }
        )
        if user_input is not None:
            values_ok = (
                _validate_text_length(user_input[CONF_NAME], MAX_NAME_CHARS)
                and _validate_text_length(
                    user_input[CONF_OWNER_PASSWORD], MAX_PASSWORD_CHARS
                )
                and _validate_text_length(user_input[CONF_USER_ID], MAX_ID_CHARS)
                and _validate_text_length(
                    user_input.get(CONF_LOGIN_TOKEN, ""),
                    MAX_TOKEN_CHARS,
                    allow_empty=True,
                )
                and _validate_text_length(
                    user_input.get(CONF_VUID, ""), MAX_ID_CHARS, allow_empty=True
                )
                and _validate_text_length(
                    user_input.get(CONF_RTSP_PASSWORD, ""),
                    MAX_PASSWORD_CHARS,
                    allow_empty=True,
                )
            )
            if not values_ok:
                errors["base"] = "invalid_input"
                return self.async_show_form(
                    step_id="have_creds", data_schema=schema, errors=errors
                )
            creds = Credentials(
                host=self._selected_host or "",
                owner_password=user_input[CONF_OWNER_PASSWORD],
                user_id=user_input[CONF_USER_ID],
                login_token=user_input.get(CONF_LOGIN_TOKEN, ""),
                device_password=DEFAULT_DEVICE_PASSWORD,
                vuid=user_input.get(CONF_VUID, "").strip(),
                transport_uid=self._hlp2p_uids.get(self._selected_host or "", ""),
                p2p_key=normalize_p2p_key(
                    self._ppp_keys.get(self._selected_host or "", "")
                ),
            )
            def _check():
                with OkamSession(creds) as session:
                    resp = session.request(
                        "get_status.cgi",
                        [
                            ("loginuse", "admin"),
                            ("loginpas", creds.owner_password),
                            ("user", "admin"),
                            ("pwd", creds.device_password),
                            ("userId", creds.user_id),
                        ],
                        expect="deviceid",
                    )
                    if not creds.transport_uid:
                        creds.p2p_key = normalize_p2p_key(
                            getattr(session, "p2p_key", creds.p2p_key)
                        )
                    return resp, getattr(session, "ppp_fingerprint", "")

            try:
                body, fingerprint = await self.hass.async_add_executor_job(_check)
            except OkamError as err:
                errors["base"] = "auth_failed" if _is_auth_rejection(err) else "cannot_connect"
                _LOGGER.warning("credential check failed: %s", err)
            else:
                status = parse_vars(body)
                if is_ok_result(status):
                    ids = _extract_live_device_ids(status)
                    if not ids or (creds.vuid and creds.vuid not in ids):
                        return self.async_show_form(
                            step_id="have_creds", data_schema=schema,
                            errors={"base": "identity_unavailable" if not ids else "identity_mismatch"},
                        )
                    creds.vuid = creds.vuid or ids[0]
                    if not creds.transport_uid and isinstance(fingerprint, str) and fingerprint:
                        self._ppp_fingerprints[creds.host] = fingerprint
                    self._new_creds = creds
                    self._camera_name = user_input[CONF_NAME]
                    self._rtsp_password = user_input.get(CONF_RTSP_PASSWORD) or DEFAULT_DEVICE_PASSWORD
                    _set_session_default(self.hass, "rtsp_password", self._rtsp_password)
                    return await self.async_step_finish()
                errors["base"] = "auth_failed"
        return self.async_show_form(step_id="have_creds", data_schema=schema, errors=errors)

    # -- nothing found: camera not on WiFi yet -----------------------------------

    async def async_step_not_found(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        schema = vol.Schema(
            {
                vol.Required("path"): vol.In(
                    {
                        "qr_local": "Fully local - show QR code (no app)",
                        "stock_app": "Set up in O-KAM app first",
                        "back": "Back to camera list",
                    }
                )
            }
        )
        if user_input is not None:
            if user_input["path"] == "back":
                return await self.async_step_user()
            if user_input["path"] == "stock_app":
                return await self.async_step_stock_app_instructions()
            return await self.async_step_qr_experimental()
        return self.async_show_form(step_id="not_found", data_schema=schema)

    async def async_step_stock_app_instructions(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Guide user to pair in O-KAM app, then loop back to LAN discovery."""
        if user_input is not None:
            (
                found_hosts,
                found_uids,
                found_fps,
                found_keys,
            ) = await _async_discover_merged_with_details(self.hass, 3.0, 2.0)
            entries = list(self._async_current_entries())
            (
                self._discovered,
                self._hlp2p_uids,
                self._ppp_fingerprints,
            ) = self._filter_discovered_with_fingerprints(
                found_hosts, found_uids, found_fps
            )
            self._ppp_keys = {
                h: k
                for h, k in found_keys.items()
                if h in self._discovered and h not in self._hlp2p_uids
            }
            _backfill_ppp_fingerprints(self.hass, entries, found_fps)
            self._discovery_done = True
            return await self.async_step_user()
        return self.async_show_form(step_id="stock_app_instructions")

    async def async_step_qr_experimental(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Collect 2.4 GHz WiFi credentials and pairing defaults before showing QR."""
        errors: dict[str, str] = {}
        default_ssid = ""
        default_prefix = self._qr_name_prefix
        default_rtsp = _get_session_defaults(self.hass).get(
            "rtsp_password", DEFAULT_DEVICE_PASSWORD
        )
        default_sidebar = self._qr_sidebar_panel
        if user_input is not None:
            ssid = str(user_input.get("wifi_ssid") or "").strip()
            wifi_pwd = str(user_input.get("wifi_password") or "")
            prefix = str(user_input.get("name_prefix") or "").strip()
            rtsp_pwd = str(user_input.get(CONF_RTSP_PASSWORD) or "")
            sidebar_panel = bool(user_input.get(CONF_SIDEBAR_PANEL, False))
            default_ssid = ssid
            default_prefix = prefix or DEFAULT_BULK_NAME_PREFIX
            default_rtsp = rtsp_pwd
            default_sidebar = sidebar_panel
            if (
                not ssid
                or len(ssid.encode("utf-8")) > 32
                or not _validate_text_length(ssid, 32)
            ):
                errors["wifi_ssid"] = "invalid_ssid"
            elif not _validate_text_length(
                wifi_pwd, MAX_PASSWORD_CHARS, allow_empty=True
            ):
                errors["wifi_password"] = "invalid_input"
            elif not _validate_text_length(prefix, MAX_BULK_PREFIX_CHARS):
                errors["name_prefix"] = "invalid_input"
            elif not _validate_text_length(
                rtsp_pwd, MAX_PASSWORD_CHARS, allow_empty=True
            ):
                errors[CONF_RTSP_PASSWORD] = "invalid_input"
            else:
                effective_rtsp = rtsp_pwd or DEFAULT_DEVICE_PASSWORD
                _set_session_default(self.hass, "rtsp_password", effective_rtsp)
                user_id = str(secrets.randbelow(900_000) + 100_000)
                payload = build_wifi_qr_payload(
                    ssid=ssid,
                    password=wifi_pwd,
                    user_id=user_id,
                )
                self._qr_image_uri, svg_full = await self.hass.async_add_executor_job(
                    _render_qr_svgs, payload
                )
                # Rendering can overlap. Replacement and publication must be atomic.
                async with QR_STARTUP_LOCK:
                    try:
                        await async_stop_active_qr_sessions()
                        if self._qr_session is not None:
                            await self._qr_session.async_stop()
                            self._qr_session = None
                    except TimeoutError:
                        return self.async_abort(reason="qr_cleanup_pending")
                    if self._qr_token:
                        drop_qr_svg(self._qr_token)
                    token = secrets.token_urlsafe(16)
                    ensure_qr_view(self.hass)
                    rel_url = store_qr_svg(token, svg_full)
                    try:
                        base_url = get_url(self.hass, prefer_external=False)
                        self._qr_fullscreen_url = f"{base_url}{rel_url}"
                    except NoURLAvailableError:
                        self._qr_fullscreen_url = rel_url
                    self._qr_confirmed = {}
                    self._qr_token = token
                    self._qr_name_prefix = prefix
                    self._qr_rtsp_password = effective_rtsp
                    self._qr_sidebar_panel = sidebar_panel
                    return await self.async_step_qr_show()
        schema = vol.Schema(
            {
                vol.Required("wifi_ssid", default=default_ssid): _limited_text(32),
                vol.Optional("wifi_password", default=""): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Required("name_prefix", default=default_prefix): _limited_text(
                    MAX_BULK_PREFIX_CHARS
                ),
                vol.Optional(
                    CONF_RTSP_PASSWORD, default=default_rtsp
                ): _limited_text(MAX_PASSWORD_CHARS, optional=True),
                vol.Optional(
                    CONF_SIDEBAR_PANEL, default=default_sidebar
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="qr_experimental", data_schema=schema, errors=errors
        )

    def _ensure_qr_session(self) -> QrPairingSession | None:
        """Start the background QR pairing watcher once for the current token."""
        if not self._qr_token:
            return None
        if self._qr_session is not None and self._qr_session.token == self._qr_token:
            return self._qr_session

        ignore_source = getattr(config_entries, "SOURCE_IGNORE", "ignore")

        async def _scan() -> tuple[list[str], dict[str, str]]:
            return await _async_discover_merged(self.hass, 2.0, 1.5)

        async def _scan_with_fps() -> tuple[list[str], dict[str, str], dict[str, str]]:
            if session.confirmed:
                return (
                    list(session.confirmed),
                    {h: uid for h, (uid, _) in session.confirmed.items() if uid},
                    {h: fp for h, (_, fp) in session.confirmed.items() if fp},
                )
            hosts, uids, fps, keys = await _async_discover_merged_with_details(
                self.hass, 2.0, 1.5
            )
            self._ppp_keys.update(keys)
            self._ppp_fingerprints.update(fps)
            return hosts, uids, fps

        async def _probe(host: str, known_tuid: str) -> tuple[str, str]:
            if session.confirmed:
                # Revalidate the frozen selection inside adopt's write session.
                return "unbound", known_tuid
            return await self.hass.async_add_executor_job(
                _probe_factory_state, host, known_tuid, self._observations
            )

        async def _adopt(
            host: str, name: str, known_tuid: str, rtsp_pwd: str
        ) -> BulkCameraPayload:
            known_p2p_key = "" if known_tuid else self._ppp_keys.get(host, "")
            user_id = str(secrets.randbelow(900_000_000) + 100_000_000)
            try:
                identity = self._adoption_identity(
                    host, known_tuid, session.confirmed.get(host, ("", ""))[1],
                )
                result = await self.hass.async_add_executor_job(
                    okam_adopt.adopt, host, user_id, name, DEFAULT_AREA,
                    rtsp_pwd, None, known_tuid, known_p2p_key or DEFAULT_P2P_KEY, identity,
                    recovery.record_path(self.hass, host),
                )
            except recovery.RecoveryError as err:
                self._rotation_paused = True
                raise BulkPrepareError("Check storage and retry by manual IP") from err
            except (OkamError, OSError, RuntimeError) as err:
                _LOGGER.warning("QR pairing adoption failed for %s: %s", host, err)
                raise BulkPrepareError("could not adopt camera") from err
            if not result.rtsp_unlocked:
                _LOGGER.warning(
                    "QR pairing camera %s adopted and credentials will be saved, "
                    "but post-rotation verification or RTSP/ONVIF unlock is pending",
                    host,
                )
            return BulkCameraPayload(
                host=host,
                name=name,
                credentials=result.credentials,
                rtsp_password=rtsp_pwd,
                local_detection=True,
                sidebar_panel=False,
                ppp_fingerprint=identity.fingerprint,
                on_save_failure=self._pause_rotation,
                rtsp_unlocked=result.rtsp_unlocked,
            )

        def _configured() -> tuple[set[str], set[str]]:
            return _configured_identities(self._async_current_entries())

        def _configured_host_fps() -> dict[str, str]:
            return _configured_host_fingerprints(self._async_current_entries())

        def _backfill(observed_fps: dict[str, str]) -> None:
            _backfill_ppp_fingerprints(
                self.hass, list(self._async_current_entries()), observed_fps
            )

        def _existing_names() -> list[str]:
            return [
                getattr(e, "title", "")
                for e in self._async_current_entries()
                if getattr(e, "source", None) != ignore_source
            ]

        qr_token = self._qr_token
        session = QrPairingSession(
            token=qr_token,
            confirmed=dict(self._qr_confirmed),
            single_pass=bool(self._qr_confirmed),
            name_prefix=self._qr_name_prefix,
            rtsp_password=self._qr_rtsp_password,
            local_detection=True,
            sidebar_panel=self._qr_sidebar_panel,
            ttl_seconds=QR_SESSION_TTL_SECONDS,
            stagger_seconds=DEFAULT_QR_ADOPT_STAGGER_SECONDS,
            sleep_fn=self._qr_sleep_fn,
            on_stop=lambda: drop_qr_svg(qr_token),
        )
        self._qr_session = ensure_qr_session_started(
            session,
            self.hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=_configured,
            existing_names_fn=_existing_names,
            scan_with_fingerprints_fn=_scan_with_fps,
            configured_host_fps_fn=_configured_host_fps,
            backfill_fn=_backfill,
        )
        return self._qr_session

    async def async_step_qr_show(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Start the pairing session, display the QR code, and stop on Submit."""
        if user_input is not None:
            if self._qr_token:
                drop_qr_svg(self._qr_token)
            self._qr_image_uri = ""
            if self._qr_session is not None:
                try:
                    await self._qr_session.async_stop()
                except TimeoutError:
                    return self.async_abort(reason="qr_cleanup_pending")
                if self._qr_session.candidates:
                    return await self.async_step_qr_confirm()
            self._qr_rtsp_password = ""
            return await self.async_step_qr_summary()
        session = self._ensure_qr_session()
        snap = (
            session.status_snapshot()
            if session is not None
            else {"added": 0, "failed": 0, "seconds_remaining": 0}
        )
        return self.async_show_form(
            step_id="qr_show",
            description_placeholders={
                "qr_image": self._qr_image_uri,
                "qr_url": self._qr_fullscreen_url,
                "added_count": str(snap.get("candidates", 0)),
                "failed_count": str(snap["failed"]),
                "minutes_left": str(max(1, (int(snap["seconds_remaining"]) + 59) // 60))
                if snap["seconds_remaining"] > 0
                else "0",
            },
        )

    async def async_step_qr_confirm(self, user_input=None) -> FlowResult:
        """Only the authenticated config flow can authorize ownership changes."""
        assert self._qr_session is not None
        candidates = self._qr_session.candidates
        if user_input is not None:
            chosen = user_input.get("cameras", [])
            if not isinstance(chosen, list) or not chosen or any(h not in candidates for h in chosen):
                return self.async_abort(reason="invalid_input")
            self._qr_confirmed = {h: candidates[h] for h in chosen}
            async with QR_STARTUP_LOCK:
                try:
                    await async_stop_active_qr_sessions()
                except TimeoutError:
                    return self.async_abort(reason="qr_cleanup_pending")
                self._qr_token = secrets.token_urlsafe(32)
                self._qr_session = None
                self._ensure_qr_session()
                self._qr_rtsp_password = ""
            return await self.async_step_qr_progress()

        options = [
            selector.SelectOptionDict(value=h, label=format_camera_label(h, uid, fp))
            for h, (uid, fp) in candidates.items()
        ]
        return self.async_show_form(
            step_id="qr_confirm",
            data_schema=vol.Schema({
                vol.Required("cameras", default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options, multiple=True, mode=selector.SelectSelectorMode.LIST
                    )
                ),
            }),
        )

    async def async_step_qr_progress(self, user_input=None) -> FlowResult:
        assert self._qr_session is not None
        task = self._qr_session.task
        if task is not None and not task.done():
            return self.async_show_progress(
                step_id="qr_progress", progress_action="bulk_adopting", progress_task=task
            )
        return self.async_show_progress_done(next_step_id="qr_summary")

    async def async_step_qr_summary(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show QR pairing session results using the shared bulk summary format."""
        results = self._qr_session.results if self._qr_session is not None else []
        summary = summarize_bulk_results(results)
        if user_input is not None:
            return self.async_abort(
                reason="qr_done",
                description_placeholders={
                    "added": str(summary.total_added),
                    "already": str(summary.already_added),
                    "failed": str(summary.failed),
                },
            )
        pending_hint = (
            "\n\n- For **live video pending** cameras, open the camera's device page, "
            "enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it."
            if summary.rtsp_pending > 0
            else ""
        )
        zero_added_hint = (
            "\n\n**Next steps if no camera joined:**\n"
            "- Confirm you used a **2.4 GHz** WiFi network (5 GHz is not supported).\n"
            "- Confirm the camera is in pairing mode (hold the physical reset button if it was paired before).\n"
            "- On Docker/VLANs or if re-adding a reset camera, choose **Add integration** -> **O-KAM Local** -> **Enter IP address or scan subnet**."
            if summary.total_added == 0
            else ""
        )
        return self.async_show_form(
            step_id="qr_summary",
            description_placeholders={
                "added_count": str(summary.total_added),
                "rtsp_pending_count": str(summary.rtsp_pending),
                "already_count": str(summary.already_added),
                "failed_count": str(summary.failed),
                "details": "\n".join(summary.lines)
                or "- No cameras were paired in this session.",
                "pending_hint": pending_hint,
                "zero_added_hint": zero_added_hint,
            },
        )

    # -- entry creation -----------------------------------------------------------

    @staticmethod
    def _credential_data(creds, rtsp_password, name, ppp_fp, p2p_key):
        """Build the same credential fields for interactive and detached saves."""
        data = {
            CONF_HOST: creds.host,
            CONF_OWNER_PASSWORD: creds.owner_password,
            CONF_USER_ID: creds.user_id,
            CONF_LOGIN_TOKEN: creds.login_token,
            CONF_VUID: creds.vuid,
            CONF_TRANSPORT_UID: creds.transport_uid,
            CONF_DEVICE_PASSWORD: creds.device_password,
            CONF_RTSP_PASSWORD: rtsp_password,
            CONF_NAME: name,
        }
        if ppp_fp:
            data[CONF_PPP_FINGERPRINT] = ppp_fp
        if p2p_key and p2p_key != DEFAULT_P2P_KEY and _is_valid_p2p_key(p2p_key):
            data[CONF_P2P_KEY] = p2p_key
        return data

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        assert self._new_creds is not None
        vuid = self._new_creds.vuid
        ppp_fp = (
            ""
            if self._new_creds.transport_uid
            else (self._ppp_fingerprints.get(self._new_creds.host, "") or "").strip().lower()
        )
        if self._verified_adoption is not None:
            ppp_fp = self._verified_adoption.fingerprint
        raw_cred_key = (self._new_creds.p2p_key or "").strip()
        raw_disc_key = (self._ppp_keys.get(self._new_creds.host, "") or "").strip()
        if self._new_creds.transport_uid:
            p2p_key = ""
        elif raw_cred_key and raw_cred_key != DEFAULT_P2P_KEY:
            p2p_key = raw_cred_key
        else:
            p2p_key = normalize_p2p_key(raw_disc_key or raw_cred_key)
        ppp_fp_key = format_pppp_fingerprint_key(ppp_fp)
        uid = vuid or self._new_creds.transport_uid or ppp_fp_key or self._new_creds.host
        data = self._credential_data(
            self._new_creds, self._rtsp_password, self._camera_name, ppp_fp, p2p_key
        )
        existing = await self.async_set_unique_id(
            uid, raise_on_progress=not self._adopted_unbound
        )
        def resolve_entry():
            target = _resolve_camera_entry(self.hass, self._new_creds, ppp_fp)
            if self._adoption_entry is not None and target is not self._adoption_entry:
                raise ValueError("Selected camera entry changed")
            return target

        try:
            target = resolve_entry()
            if existing is not None and existing is not target:
                raise ValueError("Entry changed during pairing")
            existing = target
            if getattr(existing, "source", None) == getattr(config_entries, "SOURCE_IGNORE", "ignore"):
                await self.hass.config_entries.async_remove(existing.entry_id)
                existing = resolve_entry()
        except ValueError:
            return self.async_abort(reason="camera_identity_conflict")
        if existing is not None:
            if not ppp_fp and not self._new_creds.transport_uid:
                prev_fp = (existing.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
                if prev_fp:
                    data[CONF_PPP_FINGERPRINT] = prev_fp
            if (
                CONF_P2P_KEY not in data
                and not self._new_creds.transport_uid
                and self._new_creds.host not in self._ppp_keys
            ):
                prev_key = str(existing.data.get(CONF_P2P_KEY) or "").strip()
                if prev_key and prev_key != DEFAULT_P2P_KEY and _is_valid_p2p_key(prev_key):
                    data[CONF_P2P_KEY] = prev_key
            clean_options = {
                k: v
                for k, v in existing.options.items()
                if k not in (CONF_RTSP_PASSWORD, CONF_LOGIN_TOKEN)
            }
            if self._adopted_unbound:
                clean_options.setdefault(CONF_LOCAL_DETECTION, True)
                self._repair_entry = existing
            try:
                await _save_credentials(
                    self.hass, existing, resolve_entry, self._camera_name, data, clean_options
                )
            except (ValueError, RuntimeError):
                return self.async_abort(reason="credential_save_failed")
            self._adopted_finish_committed = True
            return self.async_abort(reason="reconfigured")
        if self._adopted_unbound:
            # Unbound adoption already rotated the camera password; create the entry
            # immediately so abandoning a follow-up screen can never lock the camera out.
            return self.async_create_entry(
                title=self._camera_name,
                data=data,
                options={CONF_LOCAL_DETECTION: True},
            )
        if self._new_creds.user_id:
            self._entry_data = data
            self._entry_title = self._camera_name
            return await self.async_step_local_motion()
        return self.async_create_entry(title=self._camera_name, data=data)

    async def async_step_local_motion(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Choose where camera motion alerts should go on initial setup."""
        if user_input is not None:
            choice = user_input.get("motion_alerts", "")
            if not self._is_keep_app_cloud and choice in ("home_assistant", "o_kam_app"):
                _set_session_default(self.hass, "motion_alerts", choice)
            self._local_detection = choice == "home_assistant"
            assert self._entry_data is not None
            return self.async_create_entry(
                title=self._entry_title,
                data=self._entry_data,
                options={CONF_LOCAL_DETECTION: self._local_detection},
            )
        if self._is_keep_app_cloud:
            default_dest = "o_kam_app"
        else:
            cached = _get_session_defaults(self.hass).get("motion_alerts")
            default_dest = (
                cached if cached in ("home_assistant", "o_kam_app") else "home_assistant"
            )
        schema = vol.Schema(
            {
                vol.Required("motion_alerts", default=default_dest): vol.In(
                    {
                        "home_assistant": "Home Assistant",
                        "o_kam_app": "O-KAM app",
                    }
                )
            }
        )
        return self.async_show_form(step_id="local_motion", data_schema=schema)


def _can_change_wifi(entry: config_entries.ConfigEntry) -> bool:
    """True only for owner-mode cameras that report WiFi support."""
    if not bool(entry.data.get(CONF_USER_ID)):
        return False
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return False
    status = getattr(getattr(coordinator, "data", None), "status", None)
    if not isinstance(status, dict):
        return False
    return status.get("haveWifi") != "0"


def _scan_wifi_networks(creds: Credentials) -> list[WifiNetwork] | None:
    """Trigger one WiFi scan and return parsed APs, or None on error."""
    try:
        with OkamSession(
            creds, SessionConfig(discovery_timeout=3.0, request_timeout=5.0, retries=2)
        ) as session:
            return OkamClient(creds).scan_wifi_networks(session)
    except (OkamError, OSError) as err:
        _LOGGER.debug("WiFi scan failed for %s: %s", creds.host, err)
        return None


def _send_set_wifi_once(
    creds: Credentials, ssid: str, psk: str, authtype: int
) -> str:
    """Send set_wifi.cgi exactly once.

    Returns 'sent' on ack or mid-send disconnect, or 'rejected' if session
    setup fails, params are invalid, or the camera explicitly rejects the
    request. Never retries set_wifi itself.
    """
    session = OkamSession(
        creds, SessionConfig(discovery_timeout=3.0, request_timeout=4.0, retries=1)
    )
    try:
        session.__enter__()
    except (OkamError, OSError) as err:
        _LOGGER.warning("Could not open session for set_wifi on %s: %s", creds.host, err)
        return "rejected"

    try:
        try:
            OkamClient(creds).set_wifi(session, ssid, psk, authtype)
        except OkamError as err:
            if _is_auth_rejection(err):
                _LOGGER.warning("Camera rejected set_wifi request: %s", err)
                return "rejected"
            # Camera often drops the P2P session immediately as it switches networks.
            _LOGGER.debug("Session closed during set_wifi (expected on switch): %s", err)
        except OSError as err:
            _LOGGER.debug("Socket closed during set_wifi (expected on switch): %s", err)
        except ValueError as err:
            _LOGGER.warning("Invalid set_wifi parameters: %s", err)
            return "rejected"
        return "sent"
    finally:
        try:
            session.__exit__(None, None, None)
        except (OkamError, OSError):
            pass


def _status_matches_vuid(status: dict[str, str], expected_vuid: str) -> bool:
    """Check get_status result (0 or ok) and matching vuid when one is stored."""
    if not is_ok_result(status):
        return False
    if not expected_vuid:
        return True
    live_vuid = status.get("realdeviceid") or status.get("deviceid") or ""
    return live_vuid == expected_vuid


def _verify_camera_host(creds: Credentials, host: str) -> bool:
    """Verify host answers get_status with the stored credentials and vuid."""
    probe = replace(creds, host=host)
    try:
        with OkamSession(
            probe, SessionConfig(discovery_timeout=2.0, request_timeout=2.5, retries=1)
        ) as session:
            status = OkamClient(probe).get_status(session).raw
    except (OkamError, OSError):
        return False
    return _status_matches_vuid(status, creds.vuid)


class OkamOptionsFlow(config_entries.OptionsFlow):
    """Edit camera settings or run the guided Change WiFi flow."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._wifi_scan_aps: dict[str, WifiNetwork] = {}
        self._wifi_scan_unavailable: bool = False
        self._wifi_ssid: str = ""
        self._wifi_authtype: int = WIFI_AUTHTYPE_WPA2_AES
        self._wifi_needs_password: bool = True
        self._wifi_password: str = ""
        self._wifi_different_subnet: bool = False
        self._wifi_target_subnet: str = ""
        self._wifi_task = None
        self._wifi_send_started: bool = False
        self._wifi_cancel_event: threading.Event | None = None
        self._wifi_result: str = ""
        self._wifi_new_host: str = ""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            return await self._handle_settings_step(user_input)
        if _can_change_wifi(self._entry):
            return self.async_show_menu(
                step_id="init",
                menu_options=["settings", "wifi_select"],
            )
        return await self._handle_settings_step(None)

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._handle_settings_step(user_input)

    async def _handle_settings_step(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        errors: dict[str, str] = {}
        is_coexist = not bool(self._entry.data.get(CONF_USER_ID))
        current = (
            self._entry.options.get(CONF_RTSP_PASSWORD)
            or self._entry.data.get(CONF_RTSP_PASSWORD, DEFAULT_DEVICE_PASSWORD)
        )
        current_g2 = self._entry.options.get(CONF_GO2RTC_URL, DEFAULT_GO2RTC_URL)
        current_token = (
            self._entry.options.get(CONF_LOGIN_TOKEN)
            or self._entry.data.get(CONF_LOGIN_TOKEN, "")
        )
        current_local_det = bool(
            self._entry.options.get(CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION)
        )
        current_hold = int(
            self._entry.options.get(
                CONF_DETECTION_HOLD_SECONDS, DEFAULT_DETECTION_HOLD_SECONDS
            )
        )
        current_port = int(
            self._entry.options.get(CONF_EVENT_PORT, DEFAULT_EVENT_PORT)
        )
        current_strict_peer = bool(
            self._entry.options.get(CONF_EVENT_STRICT_PEER, DEFAULT_EVENT_STRICT_PEER)
        )
        current_sidebar_panel = bool(
            self._entry.options.get(CONF_SIDEBAR_PANEL, DEFAULT_SIDEBAR_PANEL)
        )
        # Strict identity checks, matching every other consumer: a legacy
        # string "false" must not expose or enable cloud wake.
        is_low_power = self._entry.data.get(CONF_IS_LOW_POWER) is True
        current_wake_enabled = (
            self._entry.options.get(CONF_WAKE_ENABLED, DEFAULT_WAKE_ENABLED) is True
        )
        current_host = str(self._entry.data.get(CONF_HOST, ""))
        default_host = current_host
        uses_https = bool(
            getattr(getattr(self.hass, "http", None), "ssl_certificate", None)
        )

        if user_input is not None:
            adv = user_input.get("advanced") or {}
            g2_url = adv.get(CONF_GO2RTC_URL, "").strip().rstrip("/")
            new_pwd = user_input.get(CONF_RTSP_PASSWORD, "").strip() or current
            new_token = adv.get(CONF_LOGIN_TOKEN, "").strip()
            target_host = current_host
            host_changed = False

            if CONF_HOST in user_input:
                raw_host = user_input.get(CONF_HOST)
                candidate_host = raw_host.strip() if isinstance(raw_host, str) else ""
                default_host = raw_host if isinstance(raw_host, str) else current_host
                if candidate_host != current_host:
                    if (
                        not candidate_host
                        or not _validate_text_length(candidate_host, MAX_HOST_CHARS)
                        or not _is_plausible_camera_ipv4(candidate_host)
                    ):
                        errors[CONF_HOST] = "invalid_camera_ip"
                    else:
                        target_host = candidate_host
                        host_changed = True

            if not _validate_text_length(g2_url, MAX_URL_CHARS, allow_empty=True):
                errors["base"] = "invalid_input"
            elif g2_url and not g2_url.startswith(("http://", "https://")):
                errors["base"] = "invalid_url"
            elif not _validate_text_length(new_pwd, MAX_PASSWORD_CHARS):
                errors["base"] = "invalid_input"
            elif not is_coexist and new_token and not _validate_text_length(
                new_token, MAX_TOKEN_CHARS
            ):
                errors["base"] = "invalid_input"
            elif is_coexist and user_input.get(CONF_LOCAL_DETECTION):
                # Reject local detection opt-in on coexist (ExUser 254) entries.
                errors["base"] = "local_detection_owner_only"

            # Verify new camera IP first (before any password push or save).
            if not errors and host_changed:
                verify_creds = _entry_creds(self._entry, host_override=target_host)
                if is_coexist and new_pwd != current:
                    verify_creds = replace(verify_creds, owner_password=new_pwd)
                elif not is_coexist and new_token and new_token != current_token:
                    verify_creds = replace(verify_creds, login_token=new_token)
                verified = await self.hass.async_add_executor_job(
                    _verify_camera_host, verify_creds, target_host
                )
                if not verified:
                    errors[CONF_HOST] = "camera_ip_unreachable"

            # In full-local mode, push an updated RTSP password to the camera
            # (using the new host if both changed) so streams don't break on reload.
            if not errors and not is_coexist and new_pwd != current:
                creds = Credentials(
                    host=target_host,
                    owner_password=self._entry.data[CONF_OWNER_PASSWORD],
                    user_id=self._entry.data[CONF_USER_ID],
                    login_token=(adv.get(CONF_LOGIN_TOKEN) or current_token),
                    device_password=self._entry.data.get(
                        CONF_DEVICE_PASSWORD, DEFAULT_DEVICE_PASSWORD
                    ),
                    vuid=self._entry.data.get(CONF_VUID, ""),
                    transport_uid=self._entry.data.get(CONF_TRANSPORT_UID, ""),
                    p2p_key=normalize_p2p_key(self._entry.data.get(CONF_P2P_KEY)),
                )

                def _push_rtsp_pwd() -> None:
                    with OkamSession(creds) as session:
                        OkamClient(creds).enable_rtsp_onvif(
                            session, rtsp_password=new_pwd
                        )

                try:
                    await self.hass.async_add_executor_job(_push_rtsp_pwd)
                except (OkamError, OSError) as err:
                    _LOGGER.warning("Failed to push new RTSP password: %s", err)
                    errors["base"] = "cannot_connect"

            if not errors:
                cleaned: dict[str, Any] = {
                    CONF_RTSP_PASSWORD: new_pwd,
                    CONF_GO2RTC_URL: g2_url,
                    CONF_SIDEBAR_PANEL: bool(
                        user_input.get(CONF_SIDEBAR_PANEL, current_sidebar_panel)
                    ),
                }
                if not is_coexist:
                    cleaned[CONF_LOGIN_TOKEN] = new_token
                    cleaned[CONF_LOCAL_DETECTION] = current_local_det
                    cleaned[CONF_DETECTION_HOLD_SECONDS] = current_hold
                    cleaned[CONF_EVENT_PORT] = (
                        int(adv.get(CONF_EVENT_PORT, current_port))
                        if uses_https
                        else current_port
                    )
                    cleaned[CONF_EVENT_STRICT_PEER] = bool(
                        adv.get(CONF_EVENT_STRICT_PEER, current_strict_peer)
                    )
                if is_low_power:
                    cleaned[CONF_WAKE_ENABLED] = bool(
                        adv.get(CONF_WAKE_ENABLED, current_wake_enabled)
                    )
                elif CONF_WAKE_ENABLED in self._entry.options:
                    cleaned[CONF_WAKE_ENABLED] = current_wake_enabled
                if host_changed:
                    merged = dict(self._entry.data)
                    merged[CONF_HOST] = target_host
                    coordinator = getattr(self._entry, "runtime_data", None)
                    options_changed = cleaned != dict(self._entry.options)
                    if (
                        options_changed
                        and coordinator is not None
                        and hasattr(coordinator, "update_entry_without_reload")
                    ):
                        coordinator.update_entry_without_reload(data=merged)
                    else:
                        self.hass.config_entries.async_update_entry(
                            self._entry, data=merged
                        )
                    # The staged recovery record is keyed by the old IP; drop
                    # it when the persisted credentials already match so the
                    # old address is not locked into recovery forever.
                    old_path = recovery.record_path(self.hass, current_host)
                    if old_path is not None:
                        await self.hass.async_add_executor_job(
                            recovery.discard_if_matches, old_path,
                            owner_password=merged.get(CONF_OWNER_PASSWORD),
                            login_token=merged.get(CONF_LOGIN_TOKEN),
                        )
                return self.async_create_entry(title="", data=cleaned)

        adv_fields: dict[Any, Any] = {
            vol.Optional(CONF_GO2RTC_URL, default=current_g2): _limited_text(
                MAX_URL_CHARS, optional=True
            ),
        }
        if not is_coexist:
            adv_fields[vol.Optional(CONF_LOGIN_TOKEN, default=current_token)] = _limited_text(
                MAX_TOKEN_CHARS, optional=True
            )
            if uses_https:
                adv_fields[vol.Optional(CONF_EVENT_PORT, default=current_port)] = vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                )
            adv_fields[vol.Optional(CONF_EVENT_STRICT_PEER, default=current_strict_peer)] = (
                bool
            )
        if is_low_power:
            adv_fields[vol.Optional(CONF_WAKE_ENABLED, default=current_wake_enabled)] = (
                bool
            )
        fields: dict[Any, Any] = {
            vol.Required(CONF_HOST, default=default_host): _limited_text(
                MAX_HOST_CHARS
            ),
            vol.Optional(CONF_RTSP_PASSWORD, default=current): _limited_text(
                MAX_PASSWORD_CHARS, optional=True
            ),
            vol.Optional(CONF_SIDEBAR_PANEL, default=current_sidebar_panel): bool,
            vol.Required("advanced"): section(
                vol.Schema(adv_fields), {"collapsed": True}
            ),
        }
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(fields), errors=errors
        )

    # -- guided Change WiFi flow (owner mode + WiFi cameras only) --------------

    async def async_step_wifi_select(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if self._wifi_send_started:
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        if not _can_change_wifi(self._entry):
            return await self._handle_settings_step(None)
        if user_input is not None:
            picked = user_input.get("wifi_ssid", "")
            if picked == "__manual__":
                return await self.async_step_wifi_manual()
            ap = self._wifi_scan_aps.get(picked)
            if ap is None or ap.authtype is None:
                return await self.async_step_wifi_manual()
            self._wifi_ssid = ap.ssid
            self._wifi_authtype = ap.authtype
            self._wifi_needs_password = ap.needs_password
            self._wifi_password = ""
            return await self.async_step_wifi_subnet()

        creds = _entry_creds(self._entry)
        scanned = await self.hass.async_add_executor_job(_scan_wifi_networks, creds)
        supported = [ap for ap in (scanned or []) if ap.authtype is not None]
        if not supported:
            self._wifi_scan_unavailable = True
            return await self.async_step_wifi_manual()

        self._wifi_scan_aps = {ap.ssid: ap for ap in supported}
        options: dict[str, str] = {}
        for ap in supported:
            rssi_part = f"{ap.rssi} dBm" if ap.rssi is not None else "signal n/a"
            options[ap.ssid] = f'"{ap.ssid}" ({rssi_part}, {wifi_security_label(ap.authtype)})'
        options["__manual__"] = "Enter network manually (hidden)"
        schema = vol.Schema({vol.Required("wifi_ssid"): vol.In(options)})
        return self.async_show_form(step_id="wifi_select", data_schema=schema)

    async def async_step_wifi_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if self._wifi_send_started or not _can_change_wifi(self._entry):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        errors: dict[str, str] = {}
        if self._wifi_scan_unavailable and user_input is None:
            errors["base"] = "wifi_scan_unavailable"
            self._wifi_scan_unavailable = False
        default_ssid = self._wifi_ssid
        default_security = str(
            self._wifi_authtype
            if self._wifi_authtype in (WIFI_AUTHTYPE_OPEN, WIFI_AUTHTYPE_WPA2_AES)
            else WIFI_AUTHTYPE_WPA2_AES
        )
        if user_input is not None:
            # Preserve leading/trailing spaces: they are legal SSID bytes.
            raw_ssid = user_input.get("wifi_ssid", "")
            raw_sec = str(user_input.get("wifi_security", default_security))
            if isinstance(raw_ssid, str):
                default_ssid = raw_ssid
            if raw_sec in (str(WIFI_AUTHTYPE_OPEN), str(WIFI_AUTHTYPE_WPA2_AES)):
                default_security = raw_sec
            if (
                not isinstance(raw_ssid, str)
                or not raw_ssid
                or not raw_ssid.strip()
                or "\ufffd" in raw_ssid
                or len(raw_ssid.encode("utf-8")) > 32
                or not _validate_text_length(raw_ssid, 32)
            ):
                errors["wifi_ssid"] = "invalid_ssid"
            else:
                try:
                    authtype = int(raw_sec)
                except ValueError:
                    authtype = WIFI_AUTHTYPE_WPA2_AES
                if authtype not in (WIFI_AUTHTYPE_OPEN, WIFI_AUTHTYPE_WPA2_AES):
                    authtype = WIFI_AUTHTYPE_WPA2_AES
                self._wifi_ssid = raw_ssid
                self._wifi_authtype = authtype
                self._wifi_needs_password = authtype != WIFI_AUTHTYPE_OPEN
                self._wifi_password = ""
                return await self.async_step_wifi_subnet()
        schema = vol.Schema(
            {
                vol.Required("wifi_ssid", default=default_ssid): _limited_text(32),
                vol.Required("wifi_security", default=default_security): vol.In(
                    {
                        str(WIFI_AUTHTYPE_WPA2_AES): "WPA2-PSK",
                        str(WIFI_AUTHTYPE_OPEN): "Open (no password)",
                    }
                ),
            }
        )
        return self.async_show_form(
            step_id="wifi_manual", data_schema=schema, errors=errors
        )

    async def async_step_wifi_subnet(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if (
            self._wifi_send_started
            or not self._wifi_ssid
            or not _can_change_wifi(self._entry)
        ):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        errors: dict[str, str] = {}
        show_subnet_field = self._wifi_different_subnet or bool(self._wifi_target_subnet)
        default_diff = show_subnet_field
        default_subnet = self._wifi_target_subnet
        if user_input is not None:
            diff_subnet = bool(user_input.get("different_subnet", False))
            raw_subnet = user_input.get("wifi_target_subnet", "")
            default_diff = diff_subnet
            if not diff_subnet:
                self._wifi_different_subnet = False
                self._wifi_target_subnet = ""
                if self._wifi_needs_password:
                    return await self.async_step_wifi_password()
                return await self.async_step_wifi_confirm()
            was_shown = show_subnet_field
            self._wifi_different_subnet = True
            show_subnet_field = True
            if isinstance(raw_subnet, str):
                default_subnet = raw_subnet
            text = raw_subnet.strip() if isinstance(raw_subnet, str) else ""
            if not text and not was_shown:
                # Phase-1 toggle ON: reveal the subnet field on re-render.
                pass
            else:
                try:
                    canonical = _normalize_declared_subnet(text)
                except ValueError as err:
                    self._wifi_target_subnet = ""
                    errors["wifi_target_subnet"] = (
                        "subnet_too_large"
                        if "too large" in str(err)
                        else "invalid_subnet"
                    )
                else:
                    self._wifi_target_subnet = canonical
                    if self._wifi_needs_password:
                        return await self.async_step_wifi_password()
                    return await self.async_step_wifi_confirm()
        schema_fields: dict[Any, Any] = {
            vol.Required("different_subnet", default=default_diff): bool,
        }
        if show_subnet_field:
            schema_fields[
                vol.Optional("wifi_target_subnet", default=default_subnet)
            ] = _limited_text(MAX_HOST_CHARS, optional=True)
        return self.async_show_form(
            step_id="wifi_subnet",
            data_schema=vol.Schema(schema_fields),
            description_placeholders={"ssid": self._wifi_ssid},
            errors=errors,
        )

    async def async_step_wifi_password(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if (
            self._wifi_send_started
            or not self._wifi_ssid
            or not _can_change_wifi(self._entry)
        ):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        errors: dict[str, str] = {}
        if self._wifi_needs_password:
            field_key: Any = vol.Required("wifi_password")
        else:
            field_key = vol.Optional("wifi_password", default="")
        schema = vol.Schema(
            {
                field_key: selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                )
            }
        )
        if user_input is not None:
            pwd = user_input.get("wifi_password", "")
            if not self._wifi_needs_password:
                self._wifi_password = ""
                return await self.async_step_wifi_confirm()
            if (
                not isinstance(pwd, str)
                or len(pwd) < 8
                or len(pwd) > 63
                or not all(0x20 <= ord(ch) <= 0x7E for ch in pwd)
            ):
                errors["wifi_password"] = "invalid_wifi_password"
                self._wifi_password = ""
            else:
                self._wifi_password = pwd
                return await self.async_step_wifi_confirm()
        return self.async_show_form(
            step_id="wifi_password",
            data_schema=schema,
            description_placeholders={
                "ssid": self._wifi_ssid,
                "security": wifi_security_label(self._wifi_authtype),
            },
            errors=errors,
        )

    async def async_step_wifi_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if not _can_change_wifi(self._entry):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        if self._wifi_send_started:
            if self._wifi_result == "done":
                return await self.async_step_wifi_done()
            if self._wifi_result == "timeout":
                return await self.async_step_wifi_timeout()
            return self.async_abort(reason="wifi_send_failed")
        if not self._wifi_ssid or (self._wifi_needs_password and not self._wifi_password):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        errors: dict[str, str] = {}
        schema = vol.Schema({vol.Required("confirm_reachable", default=False): bool})
        if user_input is not None:
            if not user_input.get("confirm_reachable"):
                errors["confirm_reachable"] = "confirm_reachable_required"
            else:
                return await self.async_step_wifi_apply()
        subnet_line = (
            f"\n- **Target subnet:** {self._wifi_target_subnet}"
            if self._wifi_target_subnet
            else ""
        )
        return self.async_show_form(
            step_id="wifi_confirm",
            data_schema=schema,
            description_placeholders={
                "ssid": self._wifi_ssid,
                "security": wifi_security_label(self._wifi_authtype),
                "host": self._entry.data[CONF_HOST],
                "subnet_line": subnet_line,
            },
            errors=errors,
        )

    def _apply_verified_wifi_host(self, new_host: str, old_host: str) -> None:
        """Record the verified post-change host and update CONF_HOST if changed."""
        self._wifi_new_host = new_host
        if new_host != old_host:
            merged = dict(self._entry.data)
            merged[CONF_HOST] = new_host
            self.hass.config_entries.async_update_entry(self._entry, data=merged)
        self._wifi_result = "done"

    async def _async_wifi_apply_task(self) -> None:
        psk = self._wifi_password
        # Clear password from flow state immediately before any checks or I/O.
        self._wifi_password = ""
        if self._wifi_send_started:
            return
        if not _can_change_wifi(self._entry):
            self._wifi_result = "rejected"
            return
        self._wifi_send_started = True

        creds = _entry_creds(self._entry)
        old_host = creds.host
        ssid = self._wifi_ssid
        authtype = self._wifi_authtype
        declared_subnet = self._wifi_target_subnet or None
        cancel_event = threading.Event()
        self._wifi_cancel_event = cancel_event
        try:
            result, new_host = await wifi_migration.async_apply_wifi(
                self.hass, creds, ssid, psk, authtype, declared_subnet, cancel_event,
                send_once=_send_set_wifi_once, rediscover=_rediscover_after_wifi_change,
            )
        except asyncio.CancelledError:
            cancel_event.set()
            self._wifi_result = "cancelled"
            raise
        finally:
            if self._wifi_cancel_event is cancel_event:
                self._wifi_cancel_event = None
        if new_host is None:
            self._wifi_result = result
            return
        self._apply_verified_wifi_host(new_host, old_host)

    async def async_step_wifi_apply(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if self._wifi_task is None:
            if not _can_change_wifi(self._entry):
                self._wifi_password = ""
                return self.async_abort(reason="wifi_send_failed")
            if self._wifi_send_started:
                result = self._wifi_result
                if result == "done":
                    return self.async_show_progress_done(next_step_id="wifi_done")
                if result == "rejected":
                    return self.async_show_progress_done(next_step_id="wifi_send_failed")
                return self.async_show_progress_done(next_step_id="wifi_timeout")
            if not self._wifi_ssid or (
                self._wifi_needs_password and not self._wifi_password
            ):
                self._wifi_password = ""
                return self.async_abort(reason="wifi_send_failed")
            self._wifi_task = self.hass.async_create_task(
                self._async_wifi_apply_task()
            )
        if not self._wifi_task.done():
            return self.async_show_progress(
                step_id="wifi_apply",
                progress_action="wifi_applying",
                progress_task=self._wifi_task,
            )
        task = self._wifi_task
        self._wifi_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                _LOGGER.error("Unexpected error during WiFi change: %s", exc)
        result = self._wifi_result
        if result == "done":
            return self.async_show_progress_done(next_step_id="wifi_done")
        if result == "rejected":
            return self.async_show_progress_done(next_step_id="wifi_send_failed")
        return self.async_show_progress_done(next_step_id="wifi_timeout")

    async def async_step_wifi_done(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if (
            not self._wifi_send_started
            or self._wifi_result != "done"
            or not self._wifi_new_host
        ):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        return self.async_abort(
            reason="wifi_changed",
            description_placeholders={"host": self._wifi_new_host},
        )

    async def async_step_wifi_send_failed(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if user_input is not None:
            return self.async_abort(reason="wifi_send_failed")
        return self.async_show_form(step_id="wifi_send_failed")

    async def async_step_wifi_timeout(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if (
            not self._wifi_send_started
            or self._wifi_result != "timeout"
            or not _can_change_wifi(self._entry)
        ):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        if user_input is not None:
            return await self.async_step_wifi_recovery()
        return self.async_show_form(
            step_id="wifi_timeout",
            description_placeholders={
                "ssid": self._wifi_ssid,
                "host": self._entry.data[CONF_HOST],
            },
        )

    async def async_step_wifi_recovery(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        if (
            not self._wifi_send_started
            or self._wifi_result != "timeout"
            or not _can_change_wifi(self._entry)
        ):
            self._wifi_password = ""
            return self.async_abort(reason="wifi_send_failed")
        errors: dict[str, str] = {}
        default_target = self._wifi_target_subnet
        if user_input is not None:
            raw_target = user_input.get("wifi_recovery_target", "")
            if not isinstance(raw_target, str):
                errors["wifi_recovery_target"] = "invalid_recovery_target"
            else:
                default_target = raw_target
                parsed = _parse_wifi_recovery_target(raw_target)
                if parsed is None:
                    errors["wifi_recovery_target"] = "invalid_recovery_target"
                else:
                    target, is_subnet = parsed
                    creds = _entry_creds(self._entry)
                    cancel_event = threading.Event()
                    self._wifi_cancel_event = cancel_event
                    try:
                        found_host = await self.hass.async_add_executor_job(
                            lambda: _recover_camera_host(
                                creds,
                                target,
                                is_subnet=is_subnet,
                                timeout=WIFI_RECOVERY_TIMEOUT_SECONDS,
                                cancel_event=cancel_event,
                            )
                        )
                    except asyncio.CancelledError:
                        cancel_event.set()
                        raise
                    finally:
                        if self._wifi_cancel_event is cancel_event:
                            self._wifi_cancel_event = None
                    if found_host and _is_plausible_camera_ipv4(found_host):
                        self._apply_verified_wifi_host(found_host, creds.host)
                        return await self.async_step_wifi_done()
                    errors["wifi_recovery_target"] = "wifi_recovery_not_found"
        schema = vol.Schema(
            {
                vol.Required("wifi_recovery_target", default=default_target): _limited_text(
                    MAX_HOST_CHARS
                )
            }
        )
        return self.async_show_form(
            step_id="wifi_recovery",
            data_schema=schema,
            description_placeholders={
                "ssid": self._wifi_ssid,
                "host": self._entry.data[CONF_HOST],
            },
            errors=errors,
        )
