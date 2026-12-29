"""Camera entities: RTSP streams per lens (main and sub) via HA's stream component.

The camera exposes two RTSP servers:
  10554 -> PTZ lens, 10555 -> fixed lens; /tcp/av0_0 (main), /tcp/av0_1 (sub).
Auth is the camera web password (rtsp_password in the config entry).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import shutil
from collections.abc import Callable
from urllib.parse import quote

from aiohttp import ClientError
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_GO2RTC_URL,
    CONF_HOST,
    CONF_RTSP_PASSWORD,
    DEFAULT_DEVICE_PASSWORD,
    DEFAULT_GO2RTC_URL,
    DEFAULT_LIVEVIEW_IDLE_SECONDS,
    DEFAULT_SNAPSHOT_CACHE_MAX_BYTES,
    DEFAULT_SNAPSHOT_CACHE_TTL,
    DEFAULT_SNAPSHOT_GRACE_SECONDS,
    DOMAIN,
    MAX_SNAPSHOT_CACHE_TTL,
)
from .coordinator import OkamCoordinator
from .entity import OkamEntity
from .okam.livestream import (
    DEFAULT_LIVESTREAM_SUBSTREAM,
    decode_annexb_to_jpeg,
    grab_p2p_snapshot_jpeg,
)
from .okam.liveview_proxy import (
    LiveViewSessionManager,
    LoopbackLiveViewServer,
    OkamSessionMediaSource,
)
from .okam.session import OkamError, SessionConfig
from .okam.snapshot_cache import CameraPowerState, SnapshotCache

_LOGGER = logging.getLogger(__name__)

RTSP_CANDIDATE_PORTS = (10554, 10555, 10556, 10557, 10558)
_P2P_SNAPSHOT_TIMEOUT = 6.0
_FFMPEG_PATH_UNSET = object()
_FFMPEG_PATH_KEY = "_okam_ffmpeg_path"


async def _async_resolve_ffmpeg_path(hass: HomeAssistant) -> str | None:
    """Resolve and cache the ffmpeg executable path off the event loop."""
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict) and _FFMPEG_PATH_KEY in hass_data:
        return hass_data[_FFMPEG_PATH_KEY]
    add_exec = getattr(hass, "async_add_executor_job", None)
    if callable(add_exec):
        result = add_exec(shutil.which, "ffmpeg")
        if inspect.isawaitable(result):
            path = await result
        else:
            path = shutil.which("ffmpeg")
    else:
        path = shutil.which("ffmpeg")
    if isinstance(hass_data, dict):
        hass_data[_FFMPEG_PATH_KEY] = path
    return path


def is_no_rtsp_camera(open_ports: list[int], status: dict[str, str]) -> bool:
    """Return True only when local RTSP is closed and status marks a no-RTSP model.

    Explicitly ignores `support_rtspTls` because BW4-Plus firmware hardcodes
    `support_rtspTls=1` despite having no RTSP server compiled in. Mains cameras
    that have not yet unlocked RTSP omit both `support_Plaintext_Pwd=0` and
    `support_low_power`, so they stay on the standard RTSP path.
    """
    if open_ports:
        return False
    if (status.get("support_Plaintext_Pwd") or "").strip() == "0":
        return True
    low_power = (status.get("support_low_power") or "").strip()
    return bool(low_power) and low_power != "0"


async def _probe_port(host: str, port: int, timeout: float = 0.6) -> int | None:
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=timeout
        )
    except (OSError, TimeoutError):
        return None
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return port


async def _probe_rtsp_ports(host: str) -> list[int]:
    results = await asyncio.gather(
        *(_probe_port(host, port) for port in RTSP_CANDIDATE_PORTS)
    )
    return [port for port in results if port is not None]


def build_lenses(
    open_ports: list[int], status: dict[str, str]
) -> list[tuple[str, str, int, str]]:
    """Build (suffix, name, port, path) entries for 1..N detected camera lenses."""
    ports = list(open_ports)
    if not ports:
        # RTSP not open yet (e.g. before Enable RTSP/ONVIF); infer from status
        multi = status.get("support_mutil_sensor_stream", "0")
        try:
            multi_n = int(multi)
        except ValueError:
            multi_n = 0
        if multi_n >= 2:
            ports = [10554 + i for i in range(min(multi_n, len(RTSP_CANDIDATE_PORTS)))]
        elif multi_n == 1:
            ports = [10554, 10555]
        else:
            ports = [10554]

    has_motor = status.get("haveMotor", "1") != "0"
    lenses: list[tuple[str, str, int, str]] = []
    if len(ports) == 1:
        p = ports[0]
        lenses.append(("ptz_main", "Main stream", p, "av0_0"))
        lenses.append(("ptz_sub", "Sub stream", p, "av0_1"))
        return lenses

    for idx, port in enumerate(ports, start=1):
        if idx == 1:
            label = "PTZ lens" if has_motor else "Lens 1"
            lenses.append(("ptz_main", f"{label} main", port, "av0_0"))
            lenses.append(("ptz_sub", f"{label} sub", port, "av0_1"))
        elif idx == 2:
            label = "Fixed lens" if has_motor else "Lens 2"
            lenses.append(("fixed_main", f"{label} main", port, "av0_0"))
            lenses.append(("fixed_sub", f"{label} sub", port, "av0_1"))
        else:
            lenses.append((f"lens{idx}_main", f"Lens {idx} main", port, "av0_0"))
            lenses.append((f"lens{idx}_sub", f"Lens {idx} sub", port, "av0_1"))
    return lenses


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities) -> None:
    coordinator: OkamCoordinator = entry.runtime_data
    host = entry.data[CONF_HOST]
    # options flow stores overrides in entry.options, not entry.data
    password = (entry.options.get(CONF_RTSP_PASSWORD)
                or entry.data.get(CONF_RTSP_PASSWORD)
                or DEFAULT_DEVICE_PASSWORD)
    # External go2rtc is OPT-IN: by default, HA's built-in stream engine plays
    # RTSP directly and generates stills. Set go2rtc_url in Configure only if
    # you run an external go2rtc instance and want frame.jpeg snapshots / restream.
    go2rtc_url = (
        entry.options.get(CONF_GO2RTC_URL)
        or entry.data.get(CONF_GO2RTC_URL)
        or DEFAULT_GO2RTC_URL
    ).strip().rstrip("/")
    vuid = entry.data.get("vuid") or host

    open_ports = await _probe_rtsp_ports(host)
    if is_no_rtsp_camera(open_ports, coordinator.data.status):
        coordinator.go2rtc_names = {}
        coordinator.go2rtc_enabled = False
        ir.async_delete_issue(hass, DOMAIN, f"go2rtc_recommended_{entry.entry_id}")
        ffmpeg_path = await _async_resolve_ffmpeg_path(hass)
        async_add_entities(
            [
                OkamP2PSnapshotCamera(
                    coordinator,
                    entry.entry_id,
                    "ptz_main",
                    "Main stream",
                    ffmpeg_path=ffmpeg_path,
                )
            ]
        )
        return

    lenses = build_lenses(open_ports, coordinator.data.status)

    session = async_get_clientsession(hass)
    g2_enabled = bool(go2rtc_url)
    names: dict[str, str] = {}
    encoded_pwd = quote(password, safe="")
    if go2rtc_url:
        for suffix, _name, port, path in lenses:
            name = f"okam_{vuid}_{suffix}"
            src = f"rtsp://admin:{encoded_pwd}@{host}:{port}/tcp/{path}"
            try:
                async with session.put(
                    f"{go2rtc_url}/api/streams",
                    params={"name": name, "src": src},
                    timeout=5,
                ) as resp:
                    if resp.status not in (200, 201, 204):
                        _LOGGER.warning(
                            "go2rtc registration failed for %s: HTTP %s",
                            name,
                            resp.status,
                        )
                        g2_enabled = False
                        continue
            except (ClientError, TimeoutError) as err:
                _LOGGER.warning(
                    "go2rtc registration error for %s: %s",
                    name,
                    type(err).__name__,
                )
                g2_enabled = False
                break
            names[suffix] = name
    coordinator.go2rtc_names = names if g2_enabled else {}
    coordinator.go2rtc_enabled = g2_enabled

    if not go2rtc_url or g2_enabled:
        # Clear any old warning when using native stream or when go2rtc works
        ir.async_delete_issue(hass, DOMAIN, f"go2rtc_recommended_{entry.entry_id}")
    else:
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"go2rtc_recommended_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="go2rtc_recommended",
            is_persistent=False,
        )

    async_add_entities(
        OkamCamera(
            coordinator,
            entry.entry_id,
            suffix,
            name,
            host,
            port,
            path,
            password,
            go2rtc_url=go2rtc_url if g2_enabled else "",
            go2rtc_name=names.get(suffix, "") if g2_enabled else "",
        )
        for suffix, name, port, path in lenses
    )


class OkamCamera(OkamEntity, Camera):
    _attr_icon = "mdi:video"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: OkamCoordinator, entry_id: str,
                 suffix: str, name: str, host: str, port: int, path: str,
                 password: str, go2rtc_url: str = "", go2rtc_name: str = "") -> None:
        OkamEntity.__init__(self, coordinator, entry_id, suffix)
        Camera.__init__(self)
        self._attr_name = name
        self._direct_url = f"rtsp://admin:{quote(password, safe='')}@{host}:{port}/tcp/{path}"
        self._go2rtc_url = go2rtc_url
        self._go2rtc_name = go2rtc_name
        self._stream_url = self._direct_url

    async def stream_source(self) -> str | None:
        return self._stream_url

    @property
    def use_stream_for_stills(self) -> bool:
        """Use go2rtc's frame API when available; otherwise fall back to HA's stream engine."""
        return not bool(self._go2rtc_url)

    async def async_camera_image(self, width: int | None = None,
                                 height: int | None = None) -> bytes | None:
        """Grab a JPEG through go2rtc's frame API (go2rtc pulls the RTSP)."""
        if not self._go2rtc_url:
            return None
        session = async_get_clientsession(self.hass)
        frame_src = self._go2rtc_name or self._direct_url
        label = self._go2rtc_name or self.entity_id or self._attr_name
        try:
            async with session.get(
                f"{self._go2rtc_url}/api/frame.jpeg",
                params={"src": frame_src},
                timeout=12,
            ) as resp:
                if resp.status != 200:
                    _LOGGER.warning(
                        "go2rtc frame grab failed for %s: HTTP %s",
                        label,
                        resp.status,
                    )
                    return None
                data = await resp.read()
        except Exception as err:  # noqa: BLE001 - report and degrade
            _LOGGER.warning(
                "go2rtc frame grab error for %s: %s",
                label,
                type(err).__name__,
            )
            return None
        return data if data[:2] == b"\xff\xd8" else None


class OkamP2PSnapshotCamera(OkamEntity, Camera):
    """P2P channel-1 snapshot & experimental live-view camera for no-RTSP models."""

    _attr_icon = "mdi:camera"
    _attr_supported_features = CameraEntityFeature(0)

    def __init__(
        self,
        coordinator: OkamCoordinator,
        entry_id: str,
        suffix: str,
        name: str,
        *,
        snapshot_cache: SnapshotCache | None = None,
        clock: Callable[[], float] | None = None,
        ffmpeg_path: str | None | object = _FFMPEG_PATH_UNSET,
    ) -> None:
        OkamEntity.__init__(self, coordinator, entry_id, suffix)
        Camera.__init__(self)
        self._attr_name = name
        self._entry_id = entry_id
        self._cache_key = f"{entry_id}_{suffix}"
        self._snapshot_lock = asyncio.Lock()
        self._warned_hlp2p = False
        if ffmpeg_path is _FFMPEG_PATH_UNSET:
            self._ffmpeg_path = shutil.which("ffmpeg")
        else:
            self._ffmpeg_path = ffmpeg_path  # type: ignore[assignment]
        self._attr_supported_features = (
            CameraEntityFeature.STREAM
            if (not coordinator.creds.transport_uid and self._ffmpeg_path)
            else CameraEntityFeature(0)
        )
        self.content_type = "image/jpeg"
        self._snapshot_cache = snapshot_cache or SnapshotCache(
            ttl_seconds=DEFAULT_SNAPSHOT_CACHE_TTL,
            max_ttl_seconds=MAX_SNAPSHOT_CACHE_TTL,
            grace_seconds=DEFAULT_SNAPSHOT_GRACE_SECONDS,
            max_total_bytes=DEFAULT_SNAPSHOT_CACHE_MAX_BYTES,
            **(
                {"clock": clock}
                if clock is not None
                else {}
            ),
        )
        self.coordinator.snapshot_cache = self._snapshot_cache
        self._liveview_manager: LiveViewSessionManager | None = None
        self._liveview_server: LoopbackLiveViewServer | None = None

    @property
    def available(self) -> bool:
        """Mark unavailable on HLP2P until non-zero channel framing is verified."""
        return bool(super().available) and not bool(self.coordinator.creds.transport_uid)

    def _ensure_liveview_server(self) -> tuple[LiveViewSessionManager, LoopbackLiveViewServer]:
        if self._liveview_manager is None:
            creds = self.coordinator.creds

            def _make_source() -> OkamSessionMediaSource:
                return OkamSessionMediaSource(
                    creds,
                    config=SessionConfig(
                        discovery_timeout=3.0,
                        request_timeout=3.0,
                        grace_window=0.2,
                        retries=1,
                    ),
                    substream=DEFAULT_LIVESTREAM_SUBSTREAM,
                )

            self._liveview_manager = LiveViewSessionManager(
                _make_source,
                transport_uid=creds.transport_uid,
                ffmpeg_path=self._ffmpeg_path,
                resolve_ffmpeg=False,
                idle_timeout=DEFAULT_LIVEVIEW_IDLE_SECONDS,
            )
            self.coordinator.liveview_proxy = self._liveview_manager
        if self._liveview_server is None:
            self._liveview_server = LoopbackLiveViewServer(self._liveview_manager)
        return self._liveview_manager, self._liveview_server

    async def stream_source(self) -> str | None:
        """Return lazy loopback MPEG-TS URL for PPPP no-RTSP units when ffmpeg exists."""
        if self.coordinator.creds.transport_uid or not self._ffmpeg_path:
            return None
        _manager, server = self._ensure_liveview_server()
        if not server.is_running:
            await server.start()
        return server.stream_source()

    @property
    def use_stream_for_stills(self) -> bool:
        return False

    def _resolve_power_state(self) -> CameraPowerState:
        """Infer camera power state from existing coordinator data without waking it."""
        data = getattr(self.coordinator, "data", None)
        status = getattr(data, "status", None) if data is not None else None
        raw_state = getattr(self.coordinator, "power_state", None)
        if not raw_state and isinstance(status, dict):
            raw_state = status.get("power_state")
        if isinstance(raw_state, CameraPowerState):
            return raw_state
        if isinstance(raw_state, str) and raw_state:
            try:
                return CameraPowerState(raw_state.strip().lower())
            except ValueError:
                pass
        if not bool(getattr(self.coordinator, "last_update_success", True)):
            low_power = (
                (status.get("support_low_power") or "").strip()
                if isinstance(status, dict)
                else ""
            )
            if low_power and low_power != "0":
                return CameraPowerState.SLEEPING
            return CameraPowerState.OFFLINE
        return CameraPowerState.AWAKE

    async def _grab_jpeg_unlocked(self) -> bytes | None:
        """Grab one JPEG via the active live-view session or a short-lived PPPP session."""
        manager = self._liveview_manager
        if manager is not None and manager.is_streaming:
            def _grab_from_live() -> bytes | None:
                annexb, codec = manager.grab_snapshot_bundle(
                    timeout=2.0, allow_start=False
                )
                return decode_annexb_to_jpeg(annexb, codec=codec)

            try:
                return await self.hass.async_add_executor_job(_grab_from_live)
            except OkamError:
                # Stream stopped between check and grab; fall back to short-lived grab.
                pass
        return await self.hass.async_add_executor_job(
            lambda: grab_p2p_snapshot_jpeg(
                self.coordinator.creds,
                config=SessionConfig(
                    discovery_timeout=3.0,
                    request_timeout=3.0,
                    grace_window=0.2,
                    retries=1,
                ),
                timeout=_P2P_SNAPSHOT_TIMEOUT,
            )
        )

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Serve cached/stale JPEG, state placeholder PNG, or a single-flight PPPP grab."""
        if self.coordinator.creds.transport_uid:
            if not self._warned_hlp2p:
                self._warned_hlp2p = True
                _LOGGER.warning(
                    "P2P snapshot unavailable for %s: HLP2P channel-1 framing is not yet verified",
                    self.entity_id or self._attr_name,
                )
            return None

        power_state = self._resolve_power_state()

        async def _grab() -> bytes | None:
            async with self._snapshot_lock:
                try:
                    return await self._grab_jpeg_unlocked()
                except (OkamError, OSError, TimeoutError) as err:
                    _LOGGER.warning(
                        "P2P snapshot failed for %s: %s",
                        self.entity_id or self._attr_name,
                        err,
                    )
                    return None

        result = await self._snapshot_cache.resolve_for_state(
            self._cache_key,
            power_state,
            _grab,
            allow_wake=False,
        )
        if result.content_type is not None:
            self.content_type = result.content_type
        return result.data

    async def async_will_remove_from_hass(self) -> None:
        """Shut down loopback server and active live-view session on entity removal."""
        stream = getattr(self, "stream", None)
        if stream is not None:
            self.stream = None
            if hasattr(stream, "keepalive"):
                stream.keepalive = False
        server = self._liveview_server
        self._liveview_server = None
        if server is not None:
            await server.close()
        manager = self._liveview_manager
        self._liveview_manager = None
        if manager is not None:
            if self.coordinator.liveview_proxy is manager:
                self.coordinator.liveview_proxy = None
            await self.hass.async_add_executor_job(manager.teardown_now)
        if stream is not None:
            stop = getattr(stream, "stop", None)
            if callable(stop):
                try:
                    res = stop()
                    if inspect.isawaitable(res):
                        await res
                except Exception:  # noqa: BLE001 - best-effort stream cleanup on removal
                    pass
        if self.coordinator.snapshot_cache is self._snapshot_cache:
            self.coordinator.snapshot_cache = None
        self._snapshot_cache.clear()
