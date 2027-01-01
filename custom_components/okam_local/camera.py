"""Camera entities: RTSP streams per lens (main and sub) via HA's stream component.

The camera exposes two RTSP servers:
  10554 -> PTZ lens, 10555 -> fixed lens; /tcp/av0_0 (main), /tcp/av0_1 (sub).
Auth is the camera web password (rtsp_password in the config entry).
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import inspect
import logging
import shutil
import time
from collections.abc import Callable, Mapping
from urllib.parse import quote

from aiohttp import ClientError
from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_GO2RTC_URL,
    CONF_HOST,
    CONF_IS_LOW_POWER,
    CONF_IS_NO_RTSP,
    CONF_RTSP_PASSWORD,
    DEFAULT_AUTO_REWAKE_COOLDOWN_SECONDS,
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
from .okam.lens_hub import LensHub, LensSource
from .okam.livestream import (
    DEFAULT_LIVESTREAM_SUBSTREAM,
    decode_annexb_to_jpeg,
    grab_p2p_snapshot_jpeg,
)
from .okam.liveview_proxy import (
    SLEEP_EXIT_REASONS,
    LiveViewSessionManager,
    LoopbackLiveViewServer,
    OkamSessionMediaSource,
)
from .okam.session import Credentials, OkamError, SessionConfig
from .okam.snapshot_cache import (
    SLEEPING_STATES,
    UNREACHABLE_STATES,
    CameraPowerState,
    SnapshotCache,
)

_LOGGER = logging.getLogger(__name__)

# Sensor index of each lens in the P2P frame header.
LENS_BY_SUFFIX = {"ptz_main": 0, "fixed_main": 1}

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


def is_no_rtsp_camera(
    open_ports: list[int],
    status: dict[str, str],
    *,
    persisted_is_no_rtsp: bool = False,
    persisted_is_low_power: bool = False,
) -> bool:
    """Return True only when local RTSP is closed and status marks a no-RTSP model.

    Explicitly ignores `support_rtspTls` because BW4-Plus firmware hardcodes
    `support_rtspTls=1` despite having no RTSP server compiled in. Mains cameras
    that have not yet unlocked RTSP omit both `support_Plaintext_Pwd=0` and
    `support_low_power`, so they stay on the standard RTSP path. When `status`
    is empty (for example after booting while asleep), falls back to persisted
    classification flags from `entry.data`.
    """
    if open_ports:
        return False
    raw_pt = status.get("support_Plaintext_Pwd")
    if isinstance(raw_pt, str) and raw_pt.strip() == "0":
        return True
    raw_lp = status.get("support_low_power")
    if isinstance(raw_lp, str):
        low_power = raw_lp.strip()
        if bool(low_power) and low_power != "0":
            return True
    if not status and (persisted_is_no_rtsp or persisted_is_low_power):
        return True
    return False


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


def p2p_lens_count(hass: HomeAssistant, coordinator: OkamCoordinator) -> int:
    """Number of lenses a no-RTSP camera interleaves on P2P channel 1 (1 or 2).

    The status can be missing when Home Assistant starts while the camera sleeps,
    so a second lens that was already registered counts as well.
    """
    status = coordinator.data.status or {}
    try:
        declared = int(str(status.get("support_mutil_sensor_stream", "0")).strip())
    except ValueError:
        declared = 0
    if declared >= 2:
        return 2
    vuid = coordinator.creds.vuid or coordinator.creds.host
    known = er.async_get(hass).async_get_entity_id(
        "camera", DOMAIN, f"{vuid}_fixed_main"
    )
    return 2 if known else 1


def build_p2p_source(creds: Credentials) -> OkamSessionMediaSource:
    """Dedicated short-lived live-view session of a no-RTSP camera."""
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
    entry_data = entry.data if isinstance(getattr(entry, "data", None), Mapping) else {}
    persisted_no_rtsp = entry_data.get(CONF_IS_NO_RTSP) is True
    persisted_low_power = entry_data.get(CONF_IS_LOW_POWER) is True
    if is_no_rtsp_camera(
        open_ports,
        coordinator.data.status,
        persisted_is_no_rtsp=persisted_no_rtsp,
        persisted_is_low_power=persisted_low_power,
    ):
        if coordinator.data.status and hasattr(coordinator, "persist_classification"):
            raw_lp = coordinator.data.status.get("support_low_power")
            low_power_raw = raw_lp.strip() if isinstance(raw_lp, str) else ""
            coordinator.persist_classification(
                is_no_rtsp=True,
                is_low_power=(
                    True if (low_power_raw and low_power_raw != "0") else None
                ),
            )
        coordinator.go2rtc_names = {}
        coordinator.go2rtc_enabled = False
        ir.async_delete_issue(hass, DOMAIN, f"go2rtc_recommended_{entry.entry_id}")
        ffmpeg_path = await _async_resolve_ffmpeg_path(hass)
        if (
            not coordinator.creds.transport_uid
            and p2p_lens_count(hass, coordinator) == 2
        ):
            hub = LensHub(lambda: build_p2p_source(coordinator.creds))
            coordinator.liveview_proxy = hub
            cache = None
            cameras = []
            status = coordinator.data.status or {}
            has_motor = status.get("haveMotor", "1") != "0"
            for suffix, name in (
                ("ptz_main", "PTZ lens main" if has_motor else "Lens 1 main"),
                ("fixed_main", "Fixed lens main" if has_motor else "Lens 2 main"),
            ):
                camera = OkamP2PSnapshotCamera(
                    coordinator,
                    entry.entry_id,
                    suffix,
                    name,
                    snapshot_cache=cache,
                    ffmpeg_path=ffmpeg_path,
                    hub=hub,
                    lens=LENS_BY_SUFFIX[suffix],
                )
                cache = camera.shared_snapshot_cache
                cameras.append(camera)
            async_add_entities(cameras)
            return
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
                async with asyncio.timeout(5):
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
                            break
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


_GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS = 8.5
_GO2RTC_FRAME_TIMEOUT_SECONDS = 3.0
_GO2RTC_REREGISTER_TIMEOUT_SECONDS = 2.0
_GO2RTC_REREGISTER_COOLDOWN_SECONDS = 30.0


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
        self._reregister_task: asyncio.Task[object] | None = None
        self._last_reregister_attempt: float | None = None
        self._removed = False
        self._snapshot_tasks: set[asyncio.Task[object]] = set()
        self._removal_cancelled_tasks: set[asyncio.Task[object]] = set()
        self._fresh_keyframe_stream: object | None = None
        self._needs_fresh_keyframe = False
        self._fresh_keyframe_gen = 0

    async def stream_source(self) -> str | None:
        if self._removed:
            return None
        return self._stream_url

    @property
    def use_stream_for_stills(self) -> bool:
        """Use go2rtc's frame API when available; otherwise fall back to HA's stream engine."""
        return not bool(self._go2rtc_url)

    async def _async_stop_stream(self, stream: object) -> None:
        """Stop only this entity's stream and clean providers without mutating shared prefs."""
        label = self._go2rtc_name or self.entity_id or self._attr_name
        # HA 2026.2.3 Stream.stop() skips stopping the worker when
        # dynamic_stream_settings.preload_stream is True, and CameraPreferences
        # shares that dataclass instance across reloads. Detach a copy before
        # disabling preload so shared preferences remain intact.
        dynamic_settings = getattr(stream, "dynamic_stream_settings", None)
        if getattr(dynamic_settings, "preload_stream", False) is True:
            if dataclasses.is_dataclass(dynamic_settings) and not isinstance(
                dynamic_settings, type
            ):
                detached = dataclasses.replace(dynamic_settings, preload_stream=False)
            else:
                detached = copy.copy(dynamic_settings)
                if detached is not dynamic_settings:
                    detached.preload_stream = False
            if detached is not dynamic_settings:
                stream.dynamic_stream_settings = detached

        remove_provider = getattr(stream, "remove_provider", None)
        outputs_fn = getattr(stream, "outputs", None)
        providers: list[object] = []
        if callable(outputs_fn):
            try:
                outputs = outputs_fn()
                if isinstance(outputs, Mapping):
                    providers = list(outputs.values())
            except Exception as err:  # noqa: BLE001 - best-effort cleanup
                _LOGGER.debug(
                    "stream outputs lookup during removal failed for %s: %s",
                    label,
                    type(err).__name__,
                )

        removed_any = False
        remove_failed = False
        if callable(remove_provider) and providers:
            for provider in providers:
                try:
                    res = remove_provider(provider)
                    if inspect.isawaitable(res):
                        await res
                    removed_any = True
                except Exception as err:  # noqa: BLE001 - best-effort cleanup
                    remove_failed = True
                    _LOGGER.debug(
                        "stream provider removal failed for %s: %s",
                        label,
                        type(err).__name__,
                    )

        # Stream.remove_provider() calls stop() when the last provider is removed.
        # Call stop() directly when there were no providers, provider cleanup failed,
        # or outputs remain attached.
        has_remaining_outputs = False
        if callable(outputs_fn):
            try:
                has_remaining_outputs = bool(outputs_fn())
            except Exception:  # noqa: BLE001 - best-effort cleanup
                has_remaining_outputs = True
        stop = getattr(stream, "stop", None)
        if callable(stop) and (
            not removed_any or remove_failed or has_remaining_outputs
        ):
            try:
                res = stop()
                if inspect.isawaitable(res):
                    await res
            except Exception as err:  # noqa: BLE001 - best-effort cleanup
                _LOGGER.debug(
                    "stream stop during removal failed for %s: %s",
                    label,
                    type(err).__name__,
                )

    async def _async_fallback_stream_image(
        self,
        width: int | None,
        height: int | None,
        label: str,
        deadline: float,
    ) -> bytes | None:
        """Grab a still through HA's stream engine (direct RTSP decode).

        Used when the go2rtc frame API fails: HA's camera stills dispatch
        never retries the other path, so returning None there is a hard
        500. Decoding the direct RTSP URL via the entity's own stream
        degrades gracefully instead. Never raises non-cancellation errors.
        """
        if self._removed:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _LOGGER.warning(
                "stream still fallback skipped for %s: no snapshot budget left",
                label,
            )
            return None
        late_stream_to_stop: object | None = None
        tried_create = False
        try:
            async with asyncio.timeout(remaining):
                stream = getattr(self, "stream", None)
                created = False
                if not stream:
                    # Camera.async_create_stream() already serializes creation
                    # with self._create_stream_lock in Home Assistant Core.
                    create = getattr(self, "async_create_stream", None)
                    if create is None:
                        return None
                    tried_create = True
                    stream = await create()
                    created = stream is not None
                    if self._removed:
                        if stream is not None and getattr(self, "stream", None) is stream:
                            self.stream = None
                            late_stream_to_stop = stream
                        return None
                if not stream or self._removed:
                    return None
                get_image = getattr(stream, "async_get_image", None)
                if get_image is None:
                    return None
                # Stream.async_get_image() adds the HLS output before the first
                # keyframe arrives, and KeyFrameConverter keeps its previous JPEG.
                # Persist the fresh-keyframe requirement on the entity across
                # concurrent calls and timeouts until a wait returns a valid JPEG.
                if stream is not self._fresh_keyframe_stream:
                    self._fresh_keyframe_stream = stream
                    self._needs_fresh_keyframe = False
                outputs_fn = getattr(stream, "outputs", None)
                has_active_output = bool(outputs_fn()) if callable(outputs_fn) else True
                is_available = getattr(stream, "available", True) is not False
                must_wait = created or not has_active_output or not is_available
                if must_wait:
                    self._needs_fresh_keyframe = True
                    self._fresh_keyframe_gen += 1
                wait_for_keyframe = self._needs_fresh_keyframe
                wait_gen = self._fresh_keyframe_gen
                data = await get_image(
                    width=width,
                    height=height,
                    wait_for_next_keyframe=wait_for_keyframe,
                )
                if self._removed:
                    return None
                if data is None and not wait_for_keyframe:
                    # Active output exists but no frame has been decoded yet;
                    # wait for the next keyframe within the remaining deadline.
                    self._needs_fresh_keyframe = True
                    self._fresh_keyframe_gen += 1
                    wait_for_keyframe = True
                    wait_gen = self._fresh_keyframe_gen
                    data = await get_image(
                        width=width,
                        height=height,
                        wait_for_next_keyframe=True,
                    )
                    if self._removed:
                        return None
                if isinstance(data, bytearray):
                    data = bytes(data)
                valid = isinstance(data, bytes) and data[:2] == b"\xff\xd8"
                if (
                    valid
                    and wait_for_keyframe
                    and self._fresh_keyframe_stream is stream
                    and self._fresh_keyframe_gen == wait_gen
                ):
                    self._needs_fresh_keyframe = False
                return data if valid else None
        except Exception as err:  # noqa: BLE001 - fallback must never raise
            _LOGGER.warning(
                "stream still fallback failed for %s: %s", label, type(err).__name__
            )
            return None
        finally:
            if late_stream_to_stop is None and self._removed and tried_create:
                current_stream = getattr(self, "stream", None)
                if current_stream is not None:
                    self.stream = None
                    late_stream_to_stop = current_stream
            if late_stream_to_stop is not None:
                await self._async_stop_stream(late_stream_to_stop)

    async def _async_reregister_go2rtc(self, label: str, session=None) -> None:
        """Best-effort go2rtc re-registration after a failed frame grab.

        A go2rtc restart drops registered streams (frame grab -> 404);
        re-registering lets later stills succeed without an entry reload.
        Never raises non-cancellation errors, never logs credential material.
        """
        if self._removed or not self._go2rtc_url or not self._go2rtc_name:
            return
        try:
            if session is None:
                session = async_get_clientsession(self.hass)
            async with asyncio.timeout(_GO2RTC_REREGISTER_TIMEOUT_SECONDS):
                async with session.put(
                    f"{self._go2rtc_url}/api/streams",
                    params={"name": self._go2rtc_name, "src": self._direct_url},
                    timeout=_GO2RTC_REREGISTER_TIMEOUT_SECONDS,
                ) as resp:
                    if resp.status not in (200, 201, 204):
                        _LOGGER.debug(
                            "go2rtc re-registration for %s returned HTTP %s",
                            label,
                            resp.status,
                        )
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - best-effort only
            _LOGGER.debug(
                "go2rtc re-registration for %s failed: %s", label, type(err).__name__
            )

    def _schedule_reregister_go2rtc(self, label: str, session=None) -> None:
        """Schedule a throttled, single-flight background go2rtc re-registration."""
        if self._removed or not self._go2rtc_url or not self._go2rtc_name:
            return
        existing = self._reregister_task
        if existing is not None and not existing.done():
            return
        now = time.monotonic()
        if (
            self._last_reregister_attempt is not None
            and (now - self._last_reregister_attempt)
            < _GO2RTC_REREGISTER_COOLDOWN_SECONDS
        ):
            return
        self._last_reregister_attempt = now

        def _on_done(done_task: asyncio.Task[object]) -> None:
            if self._reregister_task is done_task:
                self._reregister_task = None
            if not done_task.cancelled():
                done_task.exception()

        task = asyncio.create_task(
            self._async_reregister_go2rtc(label, session=session)
        )
        self._reregister_task = task
        task.add_done_callback(_on_done)

    def _on_snapshot_task_done(self, done_task: asyncio.Task[object]) -> None:
        self._snapshot_tasks.discard(done_task)
        if not done_task.cancelled():
            done_task.exception()

    async def _async_camera_image_impl(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        if self._removed or not self._go2rtc_url:
            return None
        deadline = time.monotonic() + _GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS
        session = async_get_clientsession(self.hass)
        frame_src = self._go2rtc_name or self._direct_url
        label = self._go2rtc_name or self.entity_id or self._attr_name
        go2rtc_answered = False
        go2rtc_status: int | None = None
        frame_timeout = min(
            _GO2RTC_FRAME_TIMEOUT_SECONDS, max(0.0, deadline - time.monotonic())
        )
        try:
            async with asyncio.timeout(frame_timeout):
                async with session.get(
                    f"{self._go2rtc_url}/api/frame.jpeg",
                    params={"src": frame_src},
                    timeout=frame_timeout,
                ) as resp:
                    go2rtc_answered = True
                    go2rtc_status = resp.status
                    if resp.status != 200:
                        _LOGGER.warning(
                            "go2rtc frame grab failed for %s: HTTP %s",
                            label,
                            resp.status,
                        )
                    else:
                        raw = await resp.read()
                        if self._removed:
                            return None
                        if isinstance(raw, bytearray):
                            raw = bytes(raw)
                        if isinstance(raw, bytes) and raw[:2] == b"\xff\xd8":
                            self._last_reregister_attempt = None
                            return raw
                        _LOGGER.warning(
                            "go2rtc frame grab returned non-JPEG for %s (%d bytes)",
                            label,
                            len(raw) if isinstance(raw, (bytes, bytearray)) else 0,
                        )
        except Exception as err:  # noqa: BLE001 - report and degrade
            _LOGGER.warning(
                "go2rtc frame grab error for %s: %s",
                label,
                type(err).__name__,
            )
        if self._removed:
            return None
        # go2rtc path failed. If go2rtc answered over HTTP (and not an auth
        # error), heal its stream registration in the background without
        # burning the snapshot deadline.
        if go2rtc_answered and go2rtc_status not in (401, 403):
            self._schedule_reregister_go2rtc(label, session=session)
        return await self._async_fallback_stream_image(
            width, height, label, deadline=deadline
        )

    async def async_camera_image(self, width: int | None = None,
                                 height: int | None = None) -> bytes | None:
        """Grab a JPEG through go2rtc's frame API (go2rtc pulls the RTSP).

        On any go2rtc failure, fall back immediately to HA's stream engine
        within a shared deadline shorter than HA's 10s snapshot timeout. When
        go2rtc answered over HTTP (excluding auth failures 401/403), schedule
        a throttled background re-registration so later stills can recover.
        """
        if self._removed or not self._go2rtc_url:
            return None
        caller_task = asyncio.current_task()
        initial_cancelling = (
            caller_task.cancelling() if caller_task is not None else 0
        )
        task = asyncio.create_task(self._async_camera_image_impl(width, height))
        self._snapshot_tasks.add(task)
        task.add_done_callback(self._on_snapshot_task_done)
        try:
            return await task
        except asyncio.CancelledError:
            external_cancel = (
                caller_task is not None
                and caller_task.cancelling() > initial_cancelling
            )
            if not external_cancel and task in self._removal_cancelled_tasks:
                return None
            if not task.done():
                task.cancel()
            raise
        finally:
            self._removal_cancelled_tasks.discard(task)

    async def async_will_remove_from_hass(self) -> None:
        """Cancel in-flight go2rtc work and preserve base HA teardown."""
        self._removed = True
        self._fresh_keyframe_stream = None
        self._needs_fresh_keyframe = False
        current = asyncio.current_task()
        tasks: list[asyncio.Task[object]] = []
        task = self._reregister_task
        self._reregister_task = None
        if task is not None and task is not current and not task.done():
            task.cancel()
            tasks.append(task)
        for snap_task in list(self._snapshot_tasks):
            if snap_task is not current and not snap_task.done():
                self._removal_cancelled_tasks.add(snap_task)
                snap_task.cancel()
                tasks.append(snap_task)
        self._snapshot_tasks.clear()
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            try:
                stream = getattr(self, "stream", None)
                if stream is not None:
                    self.stream = None
                    await self._async_stop_stream(stream)
            finally:
                await super().async_will_remove_from_hass()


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
        hub: LensHub | None = None,
        lens: int = 0,
    ) -> None:
        OkamEntity.__init__(self, coordinator, entry_id, suffix)
        Camera.__init__(self)
        self._attr_name = name
        self._entry_id = entry_id
        self._cache_key = f"{entry_id}_{suffix}"
        self._snapshot_lock = asyncio.Lock()
        self._hub = hub
        self._lens = lens
        if self._hub is not None:
            self._hub.register_entity(self._lens)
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
        self._mono_clock: Callable[[], float] = clock or time.monotonic
        self._auto_rewake_cooldown = DEFAULT_AUTO_REWAKE_COOLDOWN_SECONDS
        self._last_auto_rewake_at: float | None = None
        self._auto_rewake_session_used = False
        self._auto_rewake_idle_mark = 0
        self._auto_rewake_inflight_gen: int | None = None
        self._auto_rewake_task: asyncio.Task[object] | None = None

    def _is_low_power(self) -> bool:
        data = getattr(self.coordinator, "data", None)
        status = getattr(data, "status", None) if data is not None else None
        if isinstance(status, Mapping):
            raw_lp = status.get("support_low_power")
            if isinstance(raw_lp, str):
                stripped = raw_lp.strip()
                if stripped and stripped != "0":
                    return True
        if getattr(self.coordinator, "is_low_power", None) is True:
            return True
        entry = getattr(self.coordinator, "config_entry", None)
        entry_data = getattr(entry, "data", None)
        return isinstance(entry_data, Mapping) and (
            entry_data.get(CONF_IS_LOW_POWER) is True
        )

    @property
    def available(self) -> bool:
        """Keep sleeping/waking low-power cameras tappable; HLP2P stays unavailable."""
        if self.coordinator.creds.transport_uid:
            return False
        power_state = self._resolve_power_state()
        if power_state in UNREACHABLE_STATES:
            return False
        if bool(super().available):
            return True
        return self._is_low_power() and (
            power_state in SLEEPING_STATES or power_state == CameraPowerState.WAKING
        )

    @property
    def shared_snapshot_cache(self) -> SnapshotCache:
        """Snapshot cache, shared so that both lenses stay within one size limit."""
        return self._snapshot_cache

    async def _async_before_liveview_acquire(self) -> float | bool | None:
        """Run single-flight wake on live-view request before acquiring a viewer."""
        if self.coordinator.creds.transport_uid:
            return False
        if not self._is_low_power():
            return None
        # Battery cameras sleep again seconds after their last session
        # closes, but power_state only refreshes on the next poll (~30 s).
        # With cloud wake enabled, verify with the LAN fast probe instead
        # of trusting a potentially stale AWAKE state; when wake is off,
        # keep the cheap short-circuit so nothing extra happens.
        is_enabled = getattr(self.coordinator, "_is_wake_enabled", None)
        if (
            self._resolve_power_state() == CameraPowerState.AWAKE
            and not (callable(is_enabled) and is_enabled())
        ):
            return None
        ensure_awake = getattr(self.coordinator, "async_ensure_awake", None)
        if not callable(ensure_awake):
            return None
        from .coordinator import WakeStatus

        outcome = await ensure_awake()
        if outcome.status == WakeStatus.ALREADY_AWAKE:
            return None
        if outcome.status == WakeStatus.WOKEN:
            return max(0.0, float(outcome.remaining_seconds))
        if outcome.status == WakeStatus.TIMEOUT:
            _LOGGER.warning(
                "Live view aborted for %s: %s",
                getattr(self, "entity_id", None) or self._attr_name,
                outcome.message or "Camera did not wake before timeout",
            )
        else:
            _LOGGER.debug(
                "Live view wake skipped/failed for %s: status=%s",
                getattr(self, "entity_id", None) or self._attr_name,
                outcome.status.value,
            )
        return False

    async def _async_handle_midview_sleep(self, reason: str, gen: int) -> None:
        """Attempt at most one bounded cloud re-wake when a camera sleeps mid-view.

        Always returns so the caller closes the dead HTTP response cleanly (EOF)
        without splicing ffmpeg mid-response. Coalesces concurrent viewers from
        the same dead generation onto one task, enforces a one-per-session cap
        plus a per-camera cooldown, and refuses unreachable/disabled states.
        """
        if reason not in SLEEP_EXIT_REASONS:
            return
        if self.coordinator.creds.transport_uid or not self._is_low_power():
            return
        if self._hub is not None and self._hub.other_lens_streaming(self._lens):
            return
        if self._resolve_power_state() not in UNREACHABLE_STATES:
            self.coordinator.power_state = CameraPowerState.SLEEPING
        existing = self._auto_rewake_task
        if (
            self._auto_rewake_inflight_gen == gen
            and existing is not None
            and not existing.done()
        ):
            await asyncio.shield(existing)
            return
        is_enabled = getattr(self.coordinator, "_is_wake_enabled", None)
        if not callable(is_enabled) or not is_enabled():
            return
        if self._resolve_power_state() in UNREACHABLE_STATES:
            return
        manager = self._liveview_manager
        if manager is not None:
            idle_count = manager.stats().idle_teardowns
            if idle_count != self._auto_rewake_idle_mark:
                self._auto_rewake_idle_mark = idle_count
                self._auto_rewake_session_used = False
        if self._auto_rewake_session_used:
            return
        now = self._mono_clock()
        if (
            self._last_auto_rewake_at is not None
            and (now - self._last_auto_rewake_at) < self._auto_rewake_cooldown
        ):
            return
        ensure_awake = getattr(self.coordinator, "async_ensure_awake", None)
        if not callable(ensure_awake):
            return

        self._auto_rewake_session_used = True
        self._last_auto_rewake_at = now
        self._auto_rewake_inflight_gen = gen
        entity_label = getattr(self, "entity_id", None) or self._attr_name
        _LOGGER.debug(
            "Mid-view sleep (%s) for %s; attempting bounded auto re-wake",
            reason,
            entity_label,
        )

        async def _run_rewake() -> None:
            try:
                await ensure_awake()
            except Exception as err:  # noqa: BLE001 - never block clean EOF
                _LOGGER.warning(
                    "Mid-view auto re-wake failed for %s: %s",
                    entity_label,
                    type(err).__name__,
                )

        def _on_rewake_done(done_task: asyncio.Task[object]) -> None:
            if self._auto_rewake_task is done_task:
                self._auto_rewake_task = None
                self._auto_rewake_inflight_gen = None
            if not done_task.cancelled():
                done_task.exception()

        task = asyncio.create_task(_run_rewake())
        self._auto_rewake_task = task
        task.add_done_callback(_on_rewake_done)
        await asyncio.shield(task)

    def _ensure_liveview_server(self) -> tuple[LiveViewSessionManager, LoopbackLiveViewServer]:
        if self._liveview_manager is None:
            creds = self.coordinator.creds

            def _make_source() -> OkamSessionMediaSource | LensSource:
                if self._hub is not None:
                    return self._hub.source(self._lens)
                return build_p2p_source(creds)

            self._liveview_manager = LiveViewSessionManager(
                _make_source,
                transport_uid=creds.transport_uid,
                ffmpeg_path=self._ffmpeg_path,
                resolve_ffmpeg=False,
                idle_timeout=DEFAULT_LIVEVIEW_IDLE_SECONDS,
            )
            if self._hub is not None:
                self._hub.managers[self._lens] = self._liveview_manager
                self.coordinator.liveview_proxy = self._hub
            else:
                self.coordinator.liveview_proxy = self._liveview_manager
        if self._liveview_server is None:
            self._liveview_server = LoopbackLiveViewServer(
                self._liveview_manager,
                before_acquire=self._async_before_liveview_acquire,
                on_sleep_disconnect=self._async_handle_midview_sleep,
            )
            if self._hub is not None:
                self._hub.servers[self._lens] = self._liveview_server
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
            if self._is_low_power():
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
                if manager.is_streaming:
                    return None
                # Stream stopped between check and grab; fall back to short-lived grab.
                pass
        hub = self._hub
        server = self._liveview_server
        if (server is not None and server.is_acquiring) or (
            hub is not None and hub.is_acquiring
        ):
            # Avoid competing short-lived discovery while live view wakes and acquires.
            return None
        if hub is not None:
            def _grab_from_hub() -> bytes | None:
                if not shutil.which("ffmpeg"):
                    _LOGGER.debug(
                        "ffmpeg binary not found on PATH; skipping P2P snapshot grab"
                    )
                    return None
                annexb, codec = hub.grab(self._lens, _P2P_SNAPSHOT_TIMEOUT)
                return decode_annexb_to_jpeg(annexb, codec=codec)

            return await self.hass.async_add_executor_job(_grab_from_hub)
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
                    if (
                        isinstance(err, OkamError)
                        and self._is_low_power()
                        and "no discovery response" in str(err)
                    ):
                        # Expected on low-power cameras during a stale AWAKE poll or
                        # wake/acquire race; keep at debug level.
                        _LOGGER.debug(
                            "P2P snapshot failed for %s: %s",
                            self.entity_id or self._attr_name,
                            err,
                        )
                    else:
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
            if self._hub is not None:
                self._hub.servers.pop(self._lens, None)
            await server.close()
        rewake_task = self._auto_rewake_task
        self._auto_rewake_task = None
        self._auto_rewake_inflight_gen = None
        if rewake_task is not None and not rewake_task.done():
            rewake_task.cancel()
            try:
                await rewake_task
            except asyncio.CancelledError:
                pass
        manager = self._liveview_manager
        self._liveview_manager = None
        if manager is not None:
            if self._hub is not None:
                self._hub.managers.pop(self._lens, None)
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
        if self._hub is not None:
            is_last = self._hub.unregister_entity(self._lens)
            if is_last:
                if self.coordinator.liveview_proxy is self._hub:
                    self.coordinator.liveview_proxy = None
                await self.hass.async_add_executor_job(self._hub.teardown_now)
                if self.coordinator.snapshot_cache is self._snapshot_cache:
                    self.coordinator.snapshot_cache = None
                self._snapshot_cache.clear()
            else:
                self._snapshot_cache.invalidate(self._cache_key)
            return
        if self.coordinator.snapshot_cache is self._snapshot_cache:
            self.coordinator.snapshot_cache = None
        self._snapshot_cache.clear()
