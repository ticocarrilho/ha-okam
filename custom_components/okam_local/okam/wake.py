"""Async client for the Eye4 liteos-master low-power camera wake protocol.

Derived from the offline-tested wake client prototype and static protocol
analysis (O-KAM Pro device_wakeup_server.dart and BW4-Plus firmware heartbeat
handler). This in-integration module is not live-verified yet; it uses pure
Python standard library asyncio with zero Home Assistant dependencies and zero
hardcoded vendor signing credentials.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import enum
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import re
import secrets
import struct
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

_LOGGER = logging.getLogger(__name__)

DEFAULT_MASTER_HOST = "liteos-master.eye4.cn"
DEFAULT_FALLBACK_REGIONS: tuple[str, ...] = ("1", "2", "3", "4", "5")
WIFI_WAKE_PORT = 32320   # 0x7e40 (WIFI_WAKE_KEY; WiFi low-power cameras)
MOBILE_WAKE_PORT = 12320  # 0x3020 (MOBILE_WAKE_KEY; 4G/cellular cameras)
DEFAULT_WAKE_PORTS: tuple[int, ...] = (WIFI_WAKE_PORT, MOBILE_WAKE_PORT)

MAX_FRAME_BYTES = 1024 * 1024  # 1 MiB defensive upper bound per JSON frame
MAX_DART_SOURCE_BYTES = 1024 * 1024  # 1 MiB cap for extracted Dart source
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 5.0
DEFAULT_KEEPALIVE_INTERVAL = 4.0  # re-poll getStatus while waiting for awake push
DEFAULT_NODE_CACHE_TTL = 1800.0  # 30 min in-memory cache; evicted on node error

# Official vendor Flutter SDK archive metadata (SHA-256 pinned, runtime fetch only).
# Pinned from the standalone wake client prototype.
OFFICIAL_SDK_URL = "https://doraemon-hongkong.camera666.com/FlutterAppSDK_1772689345.zip"
OFFICIAL_SDK_SHA256 = "93bbfb33394a83bead75bbbaa9e1a9bbe6dd7356a34a642f8785b1ae5d9f730f"
OFFICIAL_SDK_WAKE_SUFFIX = "flutter-sdk-demo/lib/device_wakeup_server.dart"

_HASH_CHUNK_BYTES = 65536
_REGION_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,16}$")
_ACCESS_KEY_RE = re.compile(r"data\[['\"]AccessKey['\"]\]\s*=\s*['\"]([^'\"]+)['\"]")
_SECRET_KEY_RE = re.compile(r"secretKey\s*=\s*['\"]([^'\"]+)['\"]")


class WakeError(RuntimeError):
    """Base error for the low-power wake client."""


class WakeUnreachableError(WakeError):
    """Master directory or wake node could not be reached over TCP."""


class WakeNotRegisteredError(WakeError):
    """Master directory responded but reported the device has no wake node."""


class WakeProtocolError(WakeError):
    """Peer sent malformed framing, invalid JSON, or missing required fields."""


class WakeState(enum.StrEnum):
    """Normalized power states matching DeviceWakeupState in device_wakeup_server.dart."""

    AWAKE = "awake"
    SLEEPING = "sleeping"
    DEEP_SLEEP = "deep_sleep"
    MICRO_POWER = "micro_power"
    OFFLINE = "offline"
    POWERED_OFF = "powered_off"
    LOW_BATTERY_OFF = "low_battery_off"
    AOV_SLEEP = "aov_sleep"
    UNKNOWN = "unknown"


# Wire strings observed in NodeClient::_dataListen (getStatus.status, push events,
# and toDevice.deviceStatus payloads).
WIRE_STATE_MAP: dict[str, WakeState] = {
    "activation": WakeState.AWAKE,
    "online": WakeState.AWAKE,
    "sleep": WakeState.SLEEPING,
    "ULPC": WakeState.DEEP_SLEEP,
    "ULPC2": WakeState.MICRO_POWER,
    "offline": WakeState.OFFLINE,
    "power_off": WakeState.POWERED_OFF,
    "LBS": WakeState.LOW_BATTERY_OFF,
    "AOV": WakeState.AOV_SLEEP,
}

ASLEEP_STATES: frozenset[WakeState] = frozenset(
    {
        WakeState.SLEEPING,
        WakeState.DEEP_SLEEP,
        WakeState.MICRO_POWER,
        WakeState.AOV_SLEEP,
    }
)

# Events that never carry camera power state. Note: "toDevice" is intentionally
# excluded here because toDevice frames can carry deviceStatus pushes.
_CONTROL_EVENTS: frozenset[str] = frozenset({"register", "timeout"})


def redact_did(did: str) -> str:
    """Return a log-safe redacted camera DID (prefix + length only)."""
    if len(did) <= 4:
        return "*" * len(did)
    return f"{did[:4]}***(len={len(did)})"


def _format_exc_brief(err: BaseException) -> str:
    """Return a sanitized exception summary without embedded addresses."""
    errno = getattr(err, "errno", None)
    if isinstance(errno, int) and not isinstance(errno, bool):
        return f"{type(err).__name__}(errno={errno})"
    return type(err).__name__


def redact_ip(ip: str) -> str:
    """Return a log-safe redacted IPv4/IPv6 address."""
    parts = ip.split(".")
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return f"{parts[0]}.{parts[1]}.x.x"
    return "<redacted>"


_redact_did = redact_did
_redact_ip = redact_ip


@dataclasses.dataclass(frozen=True)
class WakeCredentials:
    """Client-role HMAC-SHA1 signing keys for liteos-master / wake node RPCs."""

    access_key: str = dataclasses.field(repr=False)
    secret_key: str = dataclasses.field(repr=False)

    def __post_init__(self) -> None:
        if not self.access_key or not self.secret_key:
            raise ValueError("access_key and secret_key must be non-empty")

    def __str__(self) -> str:
        return "WakeCredentials(<redacted>)"


@dataclasses.dataclass(frozen=True)
class NodeEndpoint:
    """Cached wake node host/port returned by master getDeviceInfo."""

    host: str
    port: int
    master_port: int
    resolved_at: float
    master_host: str = DEFAULT_MASTER_HOST


@dataclasses.dataclass(frozen=True)
class WakeStatusResult:
    """Result of a passive getStatus query (does not wake the camera).

    Distinguishes cloud-reported wake state (``cloud_awake``) from authoritative
    LAN reachability (``lan_reachable``; populated by future LAN probe plumbing,
    ``None`` when not probed).
    """

    did: str
    state: WakeState
    raw_state: str | None
    offline_time: int | None
    node: NodeEndpoint | None
    responsive_ports: tuple[int, ...]
    cloud_awake: bool = False
    lan_reachable: bool | None = None
    master_host: str = DEFAULT_MASTER_HOST
    frames: tuple[dict[str, Any], ...] = ()


@dataclasses.dataclass(frozen=True)
class WakeActionResult:
    """Result of an active toDevice(cmd='wakeup') request.

    Distinguishes cloud-reported wake state (``cloud_awake``) from authoritative
    LAN reachability (``lan_reachable``; ``None`` when not probed). The ``awake``
    property mirrors ``cloud_awake`` for compatibility with the prototype shape.
    """

    did: str
    wake_sent: bool
    cloud_awake: bool
    final_state: WakeState
    raw_states: tuple[str, ...]
    offline_time: int | None
    node: NodeEndpoint | None
    responsive_ports: tuple[int, ...]
    lan_reachable: bool | None = None
    master_host: str = DEFAULT_MASTER_HOST

    @property
    def awake(self) -> bool:
        """Mirror ``cloud_awake`` for compatibility with callers expecting ``.awake``."""
        return self.cloud_awake


def master_host_for_region(region: str | int | None = None) -> str:
    """Build the regional liteos-master hostname matching app/firmware logic.

    When region is None, empty, 0, or '0', uses default liteos-master.eye4.cn.
    Otherwise uses liteos-master-<region>.eye4.cn.
    """
    if region is None:
        return DEFAULT_MASTER_HOST
    value = str(region).strip()
    if not value or value == "0":
        return DEFAULT_MASTER_HOST
    if not _REGION_PATTERN.fullmatch(value):
        raise ValueError(f"invalid wake region identifier: {value!r}")
    return f"liteos-master-{value}.eye4.cn"


def canonical_sign_string(payload: Mapping[str, Any]) -> str:
    """Build canonical signing string: sorted keys (excluding signature) + str(val)."""
    return "".join(
        f"{key}{payload[key]}"
        for key in sorted(payload.keys())
        if key != "signature"
    )


def sign_payload(
    data: Mapping[str, Any],
    creds: WakeCredentials,
    *,
    timestamp: int | None = None,
    nonce: int | None = None,
) -> dict[str, Any]:
    """Return a copy of data augmented with AccessKey, timestamp, sign, and HMAC-SHA1 signature.

    Matches _encryptionMap / _encryption in device_wakeup_server.dart:
    - timestamp: UTC Unix seconds (int)
    - sign: random integer in [1000, 9998] (Dart Random().nextInt(8999) + 1000)
    - signature: base64(HMAC-SHA1(secret_key, canonical_sign_string(payload)))
    """
    payload = dict(data)
    payload.pop("signature", None)
    payload["AccessKey"] = creds.access_key
    payload["timestamp"] = int(time.time()) if timestamp is None else int(timestamp)
    payload["sign"] = (secrets.randbelow(8999) + 1000) if nonce is None else int(nonce)
    canonical = canonical_sign_string(payload)
    digest = hmac.new(
        creds.secret_key.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    payload["signature"] = base64.b64encode(digest).decode("ascii")
    return payload


def verify_signature(payload: Mapping[str, Any], creds: WakeCredentials) -> bool:
    """Verify HMAC-SHA1 signature and AccessKey on an incoming wake JSON message."""
    if payload.get("AccessKey") != creds.access_key:
        return False
    provided = payload.get("signature")
    if not isinstance(provided, str) or not provided:
        return False
    canonical = canonical_sign_string(payload)
    expected = base64.b64encode(
        hmac.new(
            creds.secret_key.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")
    return hmac.compare_digest(provided, expected)


def encode_frame(payload: Mapping[str, Any]) -> bytes:
    """Encode JSON object with 4-byte unsigned big-endian byte-length prefix."""
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if not body or len(body) > MAX_FRAME_BYTES:
        raise WakeProtocolError(f"encoded frame size out of bounds: {len(body)}")
    return struct.pack(">I", len(body)) + body


async def read_frame(
    reader: asyncio.StreamReader,
    *,
    timeout: float = DEFAULT_READ_TIMEOUT,
    max_bytes: int = MAX_FRAME_BYTES,
) -> dict[str, Any]:
    """Read one 4-byte BE length-prefixed UTF-8 JSON object from an asyncio stream.

    Note: header and body reads each allow up to ``timeout`` seconds independently.
    """
    header = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
    size = struct.unpack(">I", header)[0]
    if size <= 0 or size > max_bytes:
        raise WakeProtocolError(f"invalid wake frame size: {size}")
    raw = await asyncio.wait_for(reader.readexactly(size), timeout=timeout)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise WakeProtocolError("malformed JSON in wake frame") from err
    if not isinstance(parsed, dict):
        raise WakeProtocolError("wake frame JSON root is not an object")
    return parsed


def parse_state_from_frame(frame: Mapping[str, Any]) -> tuple[str | None, WakeState, int | None]:
    """Extract (raw_state_str, normalized_WakeState, offline_time) from a node frame.

    Handles:
    1. Direct reply:  {"event": "getStatus", "did": "...", "status": "sleep", "offlineTime": ...}
    2. Control push:  {"event": "toDevice", "did": "...", "deviceStatus": "activation"}
    3. Bare push:     {"event": "online", "did": "..."} (or sleep/ULPC/ULPC2/offline/power_off/LBS/AOV)

    Control acks without ``status``/``deviceStatus`` (including ``register``, ``timeout``,
    and bare ``toDevice`` acks) return ``(None, WakeState.UNKNOWN, ...)`` without crashing.
    """
    event = frame.get("event")
    offline_raw = frame.get("offlineTime")
    offline_time = (
        offline_raw
        if isinstance(offline_raw, int) and not isinstance(offline_raw, bool)
        else None
    )

    if isinstance(event, str) and event in _CONTROL_EVENTS:
        return None, WakeState.UNKNOWN, None

    # Check explicit state fields before discarding toDevice control events so
    # toDevice frames carrying deviceStatus (or status) are parsed properly.
    for field_name in ("status", "deviceStatus"):
        val = frame.get(field_name)
        if isinstance(val, str) and val:
            return val, WIRE_STATE_MAP.get(val, WakeState.UNKNOWN), offline_time

    if event == "toDevice":
        return None, WakeState.UNKNOWN, offline_time

    if isinstance(event, str) and event and event != "getStatus":
        return event, WIRE_STATE_MAP.get(event, WakeState.UNKNOWN), offline_time

    return None, WakeState.UNKNOWN, offline_time


def parse_wake_credentials_from_dart(source: str) -> WakeCredentials:
    """Extract client-role AccessKey and secretKey from official device_wakeup_server.dart."""
    access_match = _ACCESS_KEY_RE.search(source)
    secret_match = _SECRET_KEY_RE.search(source)
    if not access_match or not secret_match:
        raise WakeProtocolError("could not find AccessKey/secretKey in Dart wake source")
    return WakeCredentials(
        access_key=access_match.group(1),
        secret_key=secret_match.group(1),
    )


def _extract_credentials_from_zipfile(
    archive: zipfile.ZipFile,
    *,
    member_suffix: str = OFFICIAL_SDK_WAKE_SUFFIX,
    max_source_bytes: int = MAX_DART_SOURCE_BYTES,
) -> WakeCredentials:
    """Validate zip paths and extract wake keys from the single matching Dart member."""
    candidates: list[zipfile.ZipInfo] = []
    for member in archive.infolist():
        norm = member.filename.replace("\\", "/")
        posix = PurePosixPath(norm)
        if posix.is_absolute() or ".." in posix.parts or re.match(r"^[A-Za-z]:", norm):
            raise WakeProtocolError(f"unsafe path in SDK archive: {member.filename}")
        if norm.endswith(member_suffix):
            candidates.append(member)
    if not candidates:
        raise WakeProtocolError(f"{member_suffix} not found in SDK archive")

    payloads: set[bytes] = set()
    for member in candidates:
        if member.file_size > max_source_bytes:
            raise WakeProtocolError(
                f"{member_suffix} exceeds max allowed size ({max_source_bytes} bytes)"
            )
        with archive.open(member, "r") as stream:
            content = stream.read(max_source_bytes + 1)
        if len(content) > max_source_bytes:
            raise WakeProtocolError(
                f"{member_suffix} exceeds max allowed size ({max_source_bytes} bytes)"
            )
        payloads.add(content)

    if len(payloads) != 1:
        raise WakeProtocolError(f"SDK archive has conflicting copies of {member_suffix}")
    try:
        source = payloads.pop().decode("utf-8")
    except UnicodeDecodeError as err:
        raise WakeProtocolError(f"{member_suffix} is not valid UTF-8") from err
    return parse_wake_credentials_from_dart(source)


def extract_wake_credentials_from_zip(
    zip_bytes: bytes,
    *,
    expected_sha256: str | None = None,
    member_suffix: str = OFFICIAL_SDK_WAKE_SUFFIX,
) -> WakeCredentials:
    """Verify optional SHA-256, reject zip-slip paths, and parse wake keys from SDK zip bytes."""
    if expected_sha256 is not None:
        actual = hashlib.sha256(zip_bytes).hexdigest().lower()
        if not hmac.compare_digest(actual, expected_sha256.lower()):
            raise WakeProtocolError(
                f"SDK archive SHA-256 mismatch: expected {expected_sha256.lower()}, got {actual}"
            )
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            return _extract_credentials_from_zipfile(archive, member_suffix=member_suffix)
    except zipfile.BadZipFile as err:
        raise WakeProtocolError("SDK archive is not a valid zip file") from err


def extract_wake_credentials_from_zip_file(
    zip_path: str | Path,
    *,
    expected_sha256: str | None = None,
    member_suffix: str = OFFICIAL_SDK_WAKE_SUFFIX,
) -> WakeCredentials:
    """Verify optional SHA-256 by streaming from disk and parse wake keys from an SDK zip file."""
    path = Path(zip_path)
    if expected_sha256 is not None:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            while chunk := fh.read(_HASH_CHUNK_BYTES):
                digest.update(chunk)
        actual = digest.hexdigest().lower()
        if not hmac.compare_digest(actual, expected_sha256.lower()):
            raise WakeProtocolError(
                f"SDK archive SHA-256 mismatch: expected {expected_sha256.lower()}, got {actual}"
            )
    try:
        with zipfile.ZipFile(path) as archive:
            return _extract_credentials_from_zipfile(archive, member_suffix=member_suffix)
    except zipfile.BadZipFile as err:
        raise WakeProtocolError("SDK archive is not a valid zip file") from err


async def _close_writer(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


class LiteOsWakeClient:
    """Async client for Eye4 liteos-master directory + wake node protocol."""

    def __init__(
        self,
        credentials: WakeCredentials,
        *,
        master_host: str = DEFAULT_MASTER_HOST,
        fallback_hosts: Sequence[str] | None = None,
        ports: Sequence[int] = DEFAULT_WAKE_PORTS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
        keepalive_interval: float = DEFAULT_KEEPALIVE_INTERVAL,
        node_cache_ttl: float = DEFAULT_NODE_CACHE_TTL,
        clock: Callable[[], float] = time.monotonic,
        master_address_override: Callable[[str, int], tuple[str, int]] | None = None,
        node_address_override: Callable[[str, int], tuple[str, int]] | None = None,
    ) -> None:
        self._creds = credentials
        self._master_host = master_host
        if fallback_hosts is None:
            if master_host == DEFAULT_MASTER_HOST:
                self._fallback_hosts: tuple[str, ...] = tuple(
                    master_host_for_region(r) for r in DEFAULT_FALLBACK_REGIONS
                )
            else:
                self._fallback_hosts = ()
        else:
            self._fallback_hosts = tuple(fallback_hosts)
        self._ports = tuple(ports)
        if not self._ports:
            raise ValueError("ports must contain at least one TCP port")
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._keepalive_interval = keepalive_interval
        self._node_cache_ttl = node_cache_ttl
        self._clock = clock
        self._master_address_override = master_address_override
        self._node_address_override = node_address_override
        self._node_cache: dict[tuple[str, str, int], NodeEndpoint] = {}
        self._host_cache: dict[str, str] = {}

    @property
    def master_host(self) -> str:
        return self._master_host

    @property
    def fallback_hosts(self) -> tuple[str, ...]:
        return self._fallback_hosts

    @property
    def ports(self) -> tuple[int, ...]:
        return self._ports

    def get_cached_host(self, did: str) -> str | None:
        """Return the last matched master host cached for did, if any."""
        return self._host_cache.get(did)

    def get_cached_node(
        self, did: str, master_port: int, *, master_host: str | None = None
    ) -> NodeEndpoint | None:
        host = master_host or self._host_cache.get(did, self._master_host)
        key = (host, did, master_port)
        cached = self._node_cache.get(key)
        if cached is None:
            return None
        if self._clock() - cached.resolved_at >= self._node_cache_ttl:
            self._node_cache.pop(key, None)
            return None
        return cached

    def invalidate_cache(
        self,
        did: str,
        master_port: int | None = None,
        *,
        master_host: str | None = None,
    ) -> None:
        for key in list(self._node_cache):
            key_host, key_did, key_port = key
            if key_did != did:
                continue
            if master_host is not None and key_host != master_host:
                continue
            if master_port is not None and key_port != master_port:
                continue
            self._node_cache.pop(key, None)
        if master_port is None and master_host is None:
            self._host_cache.pop(did, None)
        elif master_port is None and self._host_cache.get(did) == master_host:
            self._host_cache.pop(did, None)

    def _candidate_hosts(self, did: str) -> list[str]:
        candidates: list[str] = []
        cached = self._host_cache.get(did)
        if cached:
            candidates.append(cached)
        for host in (self._master_host, *self._fallback_hosts):
            if host not in candidates:
                candidates.append(host)
        return candidates

    @staticmethod
    def _validate_did(did: str) -> str:
        if not isinstance(did, str):
            raise ValueError("did must be a non-empty string")
        cleaned = did.strip()
        if not cleaned or len(cleaned) > 256:
            raise ValueError("did must be 1..256 non-whitespace characters")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("did must not contain whitespace")
        if cleaned.lower().startswith("ppp:"):
            raise ValueError("did must not be a PPPP fingerprint")
        try:
            ipaddress.ip_address(cleaned)
        except ValueError:
            pass
        else:
            raise ValueError("did must not be an IP address")
        return cleaned

    async def get_device_info(
        self,
        did: str,
        *,
        master_port: int = WIFI_WAKE_PORT,
        master_host: str | None = None,
        use_cache: bool = True,
        timeout: float | None = None,
    ) -> NodeEndpoint | None:
        """Query liteos-master for the wake node assigned to did.

        Returns NodeEndpoint when ret == 1, or None when master reports ret != 1
        (device not registered on this master port). Raises WakeUnreachableError
        on TCP/timeout failure or WakeProtocolError on invalid response framing.
        """
        did = self._validate_did(did)
        host = master_host or self._master_host
        if use_cache:
            cached = self.get_cached_node(did, master_port, master_host=host)
            if cached is not None:
                return cached

        connect_host, connect_port = (
            self._master_address_override(host, master_port)
            if self._master_address_override is not None
            else (host, master_port)
        )
        connect_to = self._connect_timeout if timeout is None else min(self._connect_timeout, timeout)
        read_to = self._read_timeout if timeout is None else timeout
        read_deadline = self._clock() + read_to
        writer: asyncio.StreamWriter | None = None
        try:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(connect_host, connect_port),
                    timeout=connect_to,
                )
            except (OSError, TimeoutError) as err:
                raise WakeUnreachableError(
                    f"failed to connect to {host}:{master_port}: {_format_exc_brief(err)}"
                ) from err

            req = sign_payload({"event": "getDeviceInfo", "did": did}, self._creds)
            writer.write(encode_frame(req))

            try:
                await asyncio.wait_for(
                    writer.drain(),
                    timeout=max(0.1, read_deadline - self._clock()),
                )
                remaining = max(0.1, read_deadline - self._clock())
                resp = await asyncio.wait_for(
                    read_frame(reader, timeout=remaining),
                    timeout=remaining,
                )
            except (TimeoutError, asyncio.IncompleteReadError, OSError) as err:
                raise WakeUnreachableError(
                    f"master {host}:{master_port} closed/timed out: {_format_exc_brief(err)}"
                ) from err
        finally:
            await _close_writer(writer)

        if resp.get("event") != "getDeviceInfo":
            raise WakeProtocolError(f"unexpected master event: {resp.get('event')!r}")
        if resp.get("ret") != 1:
            self._node_cache.pop((host, did, master_port), None)
            return None

        node_ip = resp.get("node_ip")
        node_port = resp.get("node_port")
        if (
            not isinstance(node_ip, str)
            or not node_ip.strip()
            or not isinstance(node_port, int)
            or isinstance(node_port, bool)
            or not (1 <= node_port <= 65535)
        ):
            raise WakeProtocolError("master ret=1 response omitted valid node_ip/node_port")

        endpoint = NodeEndpoint(
            host=node_ip.strip(),
            port=node_port,
            master_port=master_port,
            resolved_at=self._clock(),
            master_host=host,
        )
        self._node_cache[(host, did, master_port)] = endpoint
        _LOGGER.debug(
            "Resolved wake node for %s via %s:%d -> %s:%d",
            redact_did(did),
            host,
            master_port,
            redact_ip(endpoint.host),
            endpoint.port,
        )
        return endpoint

    async def _node_exchange(
        self,
        node: NodeEndpoint,
        did: str,
        *,
        send_wakeup: bool,
        wait_for_awake: bool,
        timeout: float,
    ) -> tuple[list[dict[str, Any]], list[tuple[str, WakeState, int | None]]]:
        """Connect to wake node, register, optionally send wakeup, and wait until deadline.

        Never breaks early on a per-step read timeout while the overall deadline remains.
        Uses a persistent read task with ``asyncio.wait`` so periodic keepalive ``getStatus``
        re-polls never cancel a partially read frame, and handles clean peer EOF gracefully.
        """
        connect_host, connect_port = (
            self._node_address_override(node.host, node.port)
            if self._node_address_override is not None
            else (node.host, node.port)
        )
        writer: asyncio.StreamWriter | None = None
        read_task: asyncio.Task[dict[str, Any]] | None = None
        frames: list[dict[str, Any]] = []
        observed: list[tuple[str, WakeState, int | None]] = []
        deadline = self._clock() + timeout
        keepalive = self._keepalive_interval
        next_keepalive = self._clock() + keepalive if keepalive > 0 else float("inf")

        try:
            connect_to = min(self._connect_timeout, max(0.1, deadline - self._clock()))
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(connect_host, connect_port),
                    timeout=connect_to,
                )
            except (OSError, TimeoutError) as err:
                raise WakeUnreachableError(
                    f"failed to connect to wake node {redact_ip(node.host)}:{node.port}: "
                    f"{_format_exc_brief(err)}"
                ) from err

            outbound: list[dict[str, Any]] = [{"event": "register"}]
            if send_wakeup:
                outbound.append({"event": "toDevice", "did": did, "cmd": "wakeup"})
            outbound.append({"event": "getStatus", "did": did})

            for msg in outbound:
                writer.write(encode_frame(sign_payload(msg, self._creds)))
            try:
                await asyncio.wait_for(writer.drain(), timeout=max(0.1, deadline - self._clock()))
            except (OSError, TimeoutError) as err:
                raise WakeUnreachableError(
                    f"failed to send to wake node {redact_ip(node.host)}:{node.port}: "
                    f"{_format_exc_brief(err)}"
                ) from err

            while True:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                if read_task is None:
                    read_task = asyncio.create_task(read_frame(reader, timeout=remaining))

                wait_for = remaining
                if keepalive > 0:
                    wait_for = min(remaining, max(0.0, next_keepalive - self._clock()))

                done, _ = await asyncio.wait({read_task}, timeout=wait_for)
                if not done:
                    if self._clock() >= deadline:
                        break
                    if keepalive > 0:
                        try:
                            writer.write(
                                encode_frame(
                                    sign_payload({"event": "getStatus", "did": did}, self._creds)
                                )
                            )
                            await asyncio.wait_for(
                                writer.drain(),
                                timeout=max(0.1, deadline - self._clock()),
                            )
                        except (TimeoutError, ConnectionError, OSError):
                            break
                        next_keepalive = self._clock() + keepalive
                    continue

                try:
                    frame = read_task.result()
                except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                    break
                finally:
                    read_task = None

                frames.append(frame)
                frame_did = frame.get("did")
                if isinstance(frame_did, str) and frame_did and frame_did != did:
                    continue

                raw_state, norm_state, offline_time = parse_state_from_frame(frame)
                if raw_state is not None:
                    observed.append((raw_state, norm_state, offline_time))
                    if not send_wakeup:
                        break
                    if not wait_for_awake or norm_state == WakeState.AWAKE:
                        break
        finally:
            if read_task is not None and not read_task.done():
                read_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await read_task
            await _close_writer(writer)

        return frames, observed

    async def _run_on_master_port(
        self,
        did: str,
        master_host: str,
        master_port: int,
        *,
        send_wakeup: bool,
        wait_for_awake: bool,
        timeout: float,
    ) -> tuple[bool, NodeEndpoint | None, list[dict[str, Any]], list[tuple[str, WakeState, int | None]]]:
        """Resolve node (using cache with one refresh on stale node error) and exchange."""
        cached_hit = self.get_cached_node(did, master_port, master_host=master_host) is not None
        node = await self.get_device_info(
            did,
            master_port=master_port,
            master_host=master_host,
            use_cache=True,
            timeout=timeout,
        )
        if node is None:
            return False, None, [], []

        try:
            frames, observed = await self._node_exchange(
                node,
                did,
                send_wakeup=send_wakeup,
                wait_for_awake=wait_for_awake,
                timeout=timeout,
            )
            return True, node, frames, observed
        except WakeUnreachableError:
            if not cached_hit:
                raise
            _LOGGER.debug(
                "Cached wake node %s:%d unreachable for %s; refreshing from %s:%d",
                redact_ip(node.host),
                node.port,
                redact_did(did),
                master_host,
                master_port,
            )
            self.invalidate_cache(did, master_port, master_host=master_host)
            node = await self.get_device_info(
                did,
                master_port=master_port,
                master_host=master_host,
                use_cache=False,
                timeout=timeout,
            )
            if node is None:
                return False, None, [], []
            frames, observed = await self._node_exchange(
                node,
                did,
                send_wakeup=send_wakeup,
                wait_for_awake=wait_for_awake,
                timeout=timeout,
            )
            return True, node, frames, observed

    async def _get_status_on_host(
        self,
        did: str,
        master_host: str,
        target_ports: tuple[int, ...],
        timeout: float,
    ) -> WakeStatusResult:
        outcomes = await asyncio.gather(
            *(
                self._run_on_master_port(
                    did,
                    master_host,
                    port,
                    send_wakeup=False,
                    wait_for_awake=False,
                    timeout=timeout,
                )
                for port in target_ports
            ),
            return_exceptions=True,
        )

        responsive_ports: list[int] = []
        registered_any = False
        chosen_node: NodeEndpoint | None = None
        all_frames: list[dict[str, Any]] = []
        observations: list[tuple[str, WakeState, int | None, NodeEndpoint]] = []
        first_protocol_err: WakeProtocolError | None = None
        first_unreachable_err: WakeUnreachableError | None = None
        first_other_err: Exception | None = None

        for port, outcome in zip(target_ports, outcomes):
            if isinstance(outcome, WakeProtocolError):
                if first_protocol_err is None:
                    first_protocol_err = outcome
                continue
            if isinstance(outcome, WakeUnreachableError):
                if first_unreachable_err is None:
                    first_unreachable_err = outcome
                continue
            if isinstance(outcome, Exception):
                if first_other_err is None:
                    first_other_err = outcome
                continue
            responsive_ports.append(port)
            has_node, node, frames, observed = outcome
            all_frames.extend(frames)
            if has_node and node is not None:
                registered_any = True
                if chosen_node is None:
                    chosen_node = node
                for raw_s, norm_s, off_t in observed:
                    observations.append((raw_s, norm_s, off_t, node))

        if not responsive_ports:
            if first_protocol_err is not None:
                raise first_protocol_err
            raise WakeUnreachableError(
                f"no wake master port reachable on {master_host} ({target_ports})"
            )
        if not registered_any:
            if first_protocol_err is not None:
                raise first_protocol_err
            if first_unreachable_err is not None:
                raise first_unreachable_err
            if first_other_err is not None:
                raise first_other_err
            raise WakeNotRegisteredError(
                f"device {redact_did(did)} not registered on {master_host} ports {tuple(responsive_ports)}"
            )

        if not observations:
            return WakeStatusResult(
                did=did,
                state=WakeState.UNKNOWN,
                raw_state=None,
                offline_time=None,
                node=chosen_node,
                responsive_ports=tuple(responsive_ports),
                cloud_awake=False,
                lan_reachable=None,
                master_host=master_host,
                frames=tuple(all_frames),
            )

        selected = next((o for o in observations if o[1] == WakeState.AWAKE), observations[0])
        return WakeStatusResult(
            did=did,
            state=selected[1],
            raw_state=selected[0],
            offline_time=selected[2],
            node=selected[3],
            responsive_ports=tuple(responsive_ports),
            cloud_awake=(selected[1] == WakeState.AWAKE),
            lan_reachable=None,
            master_host=master_host,
            frames=tuple(all_frames),
        )

    async def _wake_on_host(
        self,
        did: str,
        master_host: str,
        target_ports: tuple[int, ...],
        timeout: float,
        wait_for_awake: bool,
    ) -> WakeActionResult:
        outcomes = await asyncio.gather(
            *(
                self._run_on_master_port(
                    did,
                    master_host,
                    port,
                    send_wakeup=True,
                    wait_for_awake=wait_for_awake,
                    timeout=timeout,
                )
                for port in target_ports
            ),
            return_exceptions=True,
        )

        responsive_ports: list[int] = []
        wake_sent = False
        chosen_node: NodeEndpoint | None = None
        raw_states: list[str] = []
        norm_states: list[WakeState] = []
        offline_time: int | None = None
        first_protocol_err: WakeProtocolError | None = None
        first_unreachable_err: WakeUnreachableError | None = None
        first_other_err: Exception | None = None

        for port, outcome in zip(target_ports, outcomes):
            if isinstance(outcome, WakeProtocolError):
                if first_protocol_err is None:
                    first_protocol_err = outcome
                continue
            if isinstance(outcome, WakeUnreachableError):
                if first_unreachable_err is None:
                    first_unreachable_err = outcome
                continue
            if isinstance(outcome, Exception):
                if first_other_err is None:
                    first_other_err = outcome
                continue
            responsive_ports.append(port)
            has_node, node, _frames, observed = outcome
            if has_node and node is not None:
                wake_sent = True
                if chosen_node is None:
                    chosen_node = node
                for raw_s, norm_s, off_t in observed:
                    raw_states.append(raw_s)
                    norm_states.append(norm_s)
                    if off_t is not None:
                        offline_time = off_t

        if not responsive_ports:
            if first_protocol_err is not None:
                raise first_protocol_err
            raise WakeUnreachableError(
                f"no wake master port reachable on {master_host} ({target_ports})"
            )
        if not wake_sent:
            if first_protocol_err is not None:
                raise first_protocol_err
            if first_unreachable_err is not None:
                raise first_unreachable_err
            if first_other_err is not None:
                raise first_other_err
            raise WakeNotRegisteredError(
                f"device {redact_did(did)} not registered on {master_host} ports {tuple(responsive_ports)}"
            )

        cloud_awake = WakeState.AWAKE in norm_states
        final_state = (
            WakeState.AWAKE if cloud_awake else (norm_states[-1] if norm_states else WakeState.UNKNOWN)
        )
        return WakeActionResult(
            did=did,
            wake_sent=True,
            cloud_awake=cloud_awake,
            final_state=final_state,
            raw_states=tuple(raw_states),
            offline_time=offline_time,
            node=chosen_node,
            responsive_ports=tuple(responsive_ports),
            lan_reachable=None,
            master_host=master_host,
        )

    async def get_status(
        self,
        did: str,
        *,
        timeout: float = 8.0,
        ports: Sequence[int] | None = None,
    ) -> WakeStatusResult:
        """Passively query camera power state without sending wakeup.

        Tries the configured master host (or cached matched host) first; on
        ``WakeNotRegisteredError``, falls back through ``fallback_hosts`` and
        caches the matched host.
        """
        did = self._validate_did(did)
        target_ports = tuple(ports) if ports is not None else self._ports
        last_not_registered: WakeNotRegisteredError | None = None

        for host in self._candidate_hosts(did):
            try:
                result = await self._get_status_on_host(did, host, target_ports, timeout)
            except WakeNotRegisteredError as err:
                if self._host_cache.get(did) == host:
                    self._host_cache.pop(did, None)
                last_not_registered = err
                _LOGGER.debug(
                    "Device %s not registered on %s; trying next regional master if available",
                    redact_did(did),
                    host,
                )
                continue
            self._host_cache[did] = host
            return result

        assert last_not_registered is not None
        raise last_not_registered

    async def wake(
        self,
        did: str,
        *,
        timeout: float = 12.0,
        wait_for_awake: bool = True,
        ports: Sequence[int] | None = None,
    ) -> WakeActionResult:
        """Send toDevice(cmd='wakeup') to the device's wake node and observe state transitions.

        Tries the configured master host (or cached matched host) first; on
        ``WakeNotRegisteredError``, falls back through ``fallback_hosts`` and
        caches the matched host.
        """
        did = self._validate_did(did)
        target_ports = tuple(ports) if ports is not None else self._ports
        last_not_registered: WakeNotRegisteredError | None = None

        for host in self._candidate_hosts(did):
            try:
                result = await self._wake_on_host(did, host, target_ports, timeout, wait_for_awake)
            except WakeNotRegisteredError as err:
                if self._host_cache.get(did) == host:
                    self._host_cache.pop(did, None)
                last_not_registered = err
                _LOGGER.debug(
                    "Device %s not registered on %s; trying next regional master if available",
                    redact_did(did),
                    host,
                )
                continue
            self._host_cache[did] = host
            return result

        assert last_not_registered is not None
        raise last_not_registered
