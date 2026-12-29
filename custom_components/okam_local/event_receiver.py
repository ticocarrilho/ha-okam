"""HTTP event receiver for local camera push notifications.

Shares one `EventDispatcher` across:
  - `OkamEventView` (`HomeAssistantView`, `requires_auth=False`) on HA's plain-HTTP
    `:8123` listener when `hass.http.ssl_certificate` is not set and the internal
    base URL is not HTTPS.
  - `SidecarEventServer` (reference-counted plain-HTTP `aiohttp.web` listener,
    default port `3002`, configurable in Options) when HA serves HTTPS, because
    the camera firmware passes zero `CURLOPT_SSL_*` options.

Security invariants:
  - Proxy-forwarded headers (`X-Forwarded-For`, `CF-Connecting-IP`, `Forwarded`)
    are unconditionally rejected with 403.
  - Per-camera 128-bit hex token matched with constant-time `hmac.compare_digest`.
  - Optional strict peer IP check (`request.remote == expected_host`).
  - Hard 2 MiB body cap enforced on `Content-Length` and while streaming.
  - Raw headers, tokens, keys, and multipart bodies are NEVER logged at any level.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import DOMAIN, EVENT_MAX_BODY_BYTES, EVENT_READ_TIMEOUT_SECONDS
from .okam.event_parser import (
    JPEG_MAGIC,
    MAX_JPEG_BYTES,
    MAX_META_PART_BYTES,
    EventAccumulator,
    ParsedEvent,
)

_LOGGER = logging.getLogger(__name__)

EVENT_ROUTE_TEMPLATE = f"/api/{DOMAIN}/event/{{token}}"
PROXY_HEADERS = ("x-forwarded-for", "cf-connecting-ip", "forwarded")
_STREAM_CHUNK_BYTES = 64 * 1024

_DATA_DISPATCHER = f"{DOMAIN}_event_dispatcher"
_DATA_VIEW_REGISTERED = f"{DOMAIN}_event_view_registered"
_DATA_SIDECARS = f"{DOMAIN}_event_sidecars"
_DATA_SIDECAR_LOCK = f"{DOMAIN}_event_sidecar_lock"

EventCallback = Callable[[ParsedEvent], None]


@dataclass(frozen=True)
class TokenRegistration:
    """Registered event endpoint callback for one config entry."""

    entry_id: str
    token: str
    expected_host: str
    strict_peer: bool
    on_event: EventCallback


def resolve_source_ip(target_host: str) -> str:
    """Determine HA's LAN source IP used to reach `target_host` (no packets sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(0.5)
        sock.connect((target_host, 80))
        return sock.getsockname()[0]
    finally:
        sock.close()


def ha_uses_https(hass: HomeAssistant) -> bool:
    """Return True when HA's HTTP listener serves TLS or internal URL is https://."""
    http = getattr(hass, "http", None)
    if http is not None and getattr(http, "ssl_certificate", None):
        return True
    try:
        base_url = get_url(hass, prefer_external=False)
    except NoURLAvailableError:
        return False
    return str(base_url).lower().startswith("https://")


def _empty_response(status: int) -> web.Response:
    return web.Response(status=status, body=b"", headers={"Content-Length": "0"})


def _has_proxy_header(headers) -> bool:
    for name in headers:
        if name.lower() in PROXY_HEADERS:
            return True
    return False


class EventDispatcher:
    """Token-authenticated streaming multipart handler shared by view and sidecar."""

    def __init__(
        self,
        *,
        max_body_bytes: int = EVENT_MAX_BODY_BYTES,
        read_timeout: float = EVENT_READ_TIMEOUT_SECONDS,
    ) -> None:
        self._registrations: dict[str, TokenRegistration] = {}
        self._max_body_bytes = max_body_bytes
        self._read_timeout = read_timeout

    def register(self, registration: TokenRegistration) -> None:
        self._registrations[registration.entry_id] = registration

    def unregister(self, entry_id: str) -> None:
        self._registrations.pop(entry_id, None)

    def _match_token(self, presented: str) -> TokenRegistration | None:
        """Constant-time lookup across all registered tokens (no early exit)."""
        if not presented:
            return None
        matched: TokenRegistration | None = None
        for reg in list(self._registrations.values()):
            if hmac.compare_digest(presented, reg.token):
                matched = reg
        return matched

    async def handle_request(self, request: web.Request, token: str) -> web.Response:
        # 1. Never accept proxied / internet-forwarded requests.
        if _has_proxy_header(request.headers):
            _LOGGER.debug("Rejected local event request carrying proxy header")
            return _empty_response(403)

        # 2. Constant-time per-camera token check.
        reg = self._match_token(token)
        if reg is None:
            return _empty_response(404)

        # 3. Optional strict TCP peer check (off by default for Docker NAT setups).
        if reg.strict_peer and reg.expected_host:
            if request.remote != reg.expected_host:
                _LOGGER.debug("Rejected local event request from unexpected peer")
                return _empty_response(403)

        # 4. Enforce Content-Length cap upfront when present.
        raw_cl = request.headers.get("Content-Length")
        if raw_cl is not None:
            try:
                content_length = int(raw_cl.strip())
            except ValueError:
                return _empty_response(400)
            if content_length < 0:
                return _empty_response(400)
            if content_length > self._max_body_bytes:
                _LOGGER.debug("Rejected oversized local event request")
                return _empty_response(413)

        # 5. Stream multipart body with strict byte cap & timeout.
        #    Note: aiohttp handles Expect: 100-continue automatically by default;
        #    no blocking I/O occurs before reading starts.
        try:
            event = await asyncio.wait_for(
                self._read_multipart(request),
                timeout=self._read_timeout,
            )
        except _BodyTooLarge:
            _LOGGER.debug("Rejected oversized local event stream")
            return _empty_response(413)
        except TimeoutError:
            _LOGGER.debug("Timed out reading local event multipart body")
            return _empty_response(408)
        except Exception as err:  # noqa: BLE001
            # Never log err text if it might echo request bytes/headers.
            _LOGGER.debug("Malformed local event request (%s)", type(err).__name__)
            return _empty_response(400)

        # 6. Deliver sanitized event summary to the owning entry.
        try:
            reg.on_event(event)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "Local event callback failed (%s)", type(err).__name__
            )
        return _empty_response(200)

    async def _read_multipart(self, request: web.Request) -> ParsedEvent:
        reader = await request.multipart()
        acc = EventAccumulator()
        total_bytes = 0
        while True:
            part = await reader.next()
            if part is None:
                break
            part_name = getattr(part, "name", None)
            name_lower = (part_name or "").strip().lower()
            if acc.needs_content(name_lower):
                buf = bytearray()
                while True:
                    chunk = await part.read_chunk(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > self._max_body_bytes:
                        raise _BodyTooLarge
                    remaining = MAX_META_PART_BYTES - len(buf)
                    if remaining > 0:
                        buf.extend(chunk[:remaining])
                acc.add_meta_part(name_lower, bytes(buf))
            else:
                acc.mark_part_seen(name_lower)
                prefix = bytearray()
                size = 0
                capture_allowed = name_lower not in (
                    "token",
                    "key",
                ) and not name_lower.startswith("x:")
                jpeg_buf: bytearray | None = bytearray() if capture_allowed else None
                while True:
                    chunk = await part.read_chunk(_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > self._max_body_bytes:
                        raise _BodyTooLarge
                    if len(prefix) < 2:
                        need = 2 - len(prefix)
                        prefix.extend(chunk[:need])
                    if jpeg_buf is not None:
                        if (
                            (len(prefix) == 1 and prefix[0] != JPEG_MAGIC[0])
                            or (len(prefix) >= 2 and bytes(prefix) != JPEG_MAGIC)
                            or size + len(chunk) > MAX_JPEG_BYTES
                        ):
                            jpeg_buf = None
                        else:
                            jpeg_buf.extend(chunk)
                    size += len(chunk)
                if name_lower == "file" or (
                    capture_allowed and bytes(prefix) == JPEG_MAGIC
                ):
                    acc.record_file_stats(
                        prefix=bytes(prefix),
                        size=size,
                        jpeg_bytes=(
                            bytes(jpeg_buf)
                            if (bytes(prefix) == JPEG_MAGIC and jpeg_buf is not None)
                            else None
                        ),
                    )
        return acc.build()


class _BodyTooLarge(Exception):
    """Internal signal when streaming multipart body exceeds the byte cap."""


class OkamEventView(HomeAssistantView):
    """Plain-HTTP HomeAssistantView receiver for camera push notifications."""

    url = EVENT_ROUTE_TEMPLATE
    name = f"api:{DOMAIN}:event"
    requires_auth = False

    def __init__(self, dispatcher: EventDispatcher) -> None:
        self._dispatcher = dispatcher

    async def post(self, request: web.Request, token: str) -> web.Response:
        return await self._dispatcher.handle_request(request, token)


@dataclass
class _SidecarEntry:
    runner: web.AppRunner
    site: web.TCPSite
    refs: set[str]


def get_event_dispatcher(hass: HomeAssistant) -> EventDispatcher:
    dispatcher = hass.data.get(_DATA_DISPATCHER)
    if dispatcher is None:
        dispatcher = EventDispatcher()
        hass.data[_DATA_DISPATCHER] = dispatcher
    return dispatcher


def _ensure_event_view(hass: HomeAssistant, dispatcher: EventDispatcher) -> None:
    if not hass.data.get(_DATA_VIEW_REGISTERED):
        hass.http.register_view(OkamEventView(dispatcher))
        hass.data[_DATA_VIEW_REGISTERED] = True


def _get_sidecar_lock(hass: HomeAssistant) -> asyncio.Lock:
    lock = hass.data.get(_DATA_SIDECAR_LOCK)
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        hass.data[_DATA_SIDECAR_LOCK] = lock
    return lock


async def _acquire_sidecar(
    hass: HomeAssistant, dispatcher: EventDispatcher, port: int, entry_id: str
) -> None:
    async with _get_sidecar_lock(hass):
        sidecars: dict[int, _SidecarEntry] = hass.data.setdefault(_DATA_SIDECARS, {})
        existing = sidecars.get(port)
        if existing is not None:
            existing.refs.add(entry_id)
            return

        app = web.Application(client_max_size=EVENT_MAX_BODY_BYTES)

        async def _post(request: web.Request) -> web.Response:
            return await dispatcher.handle_request(request, request.match_info["token"])

        app.router.add_post(EVENT_ROUTE_TEMPLATE, _post)
        runner = web.AppRunner(app, access_log=None)
        try:
            await runner.setup()
            site = web.TCPSite(runner, host="0.0.0.0", port=port)
            await site.start()
        except BaseException:
            await runner.cleanup()
            raise
        sidecars[port] = _SidecarEntry(runner=runner, site=site, refs={entry_id})
        _LOGGER.info("Started plain-HTTP sidecar event receiver on port %d", port)


async def _release_sidecar(hass: HomeAssistant, port: int, entry_id: str) -> None:
    async with _get_sidecar_lock(hass):
        sidecars: dict[int, _SidecarEntry] = hass.data.get(_DATA_SIDECARS, {})
        existing = sidecars.get(port)
        if existing is None:
            return
        existing.refs.discard(entry_id)
        if existing.refs:
            return
        sidecars.pop(port, None)
        await existing.runner.cleanup()
        _LOGGER.info("Stopped plain-HTTP sidecar event receiver on port %d", port)


@dataclass
class EndpointHandle:
    """Handle returned when registering a camera's local event endpoint."""

    use_sidecar: bool
    port: int
    async_unregister: Callable[[], Awaitable[None]]


async def async_register_event_endpoint(
    hass: HomeAssistant,
    *,
    entry_id: str,
    token: str,
    sidecar_port: int,
    expected_host: str,
    strict_peer: bool,
    on_event: EventCallback,
) -> EndpointHandle:
    """Register the per-camera event endpoint on :8123 (HTTP) or sidecar (HTTPS)."""
    dispatcher = get_event_dispatcher(hass)
    use_sidecar = ha_uses_https(hass)

    if use_sidecar:
        await _acquire_sidecar(hass, dispatcher, sidecar_port, entry_id)
        listen_port = sidecar_port
    else:
        _ensure_event_view(hass, dispatcher)
        http_port = getattr(getattr(hass, "http", None), "server_port", None)
        listen_port = int(http_port) if http_port else 8123

    dispatcher.register(
        TokenRegistration(
            entry_id=entry_id,
            token=token,
            expected_host=expected_host,
            strict_peer=strict_peer,
            on_event=on_event,
        )
    )

    async def _unregister() -> None:
        dispatcher.unregister(entry_id)
        if use_sidecar:
            await _release_sidecar(hass, sidecar_port, entry_id)

    return EndpointHandle(
        use_sidecar=use_sidecar,
        port=listen_port,
        async_unregister=_unregister,
    )
