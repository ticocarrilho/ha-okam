"""Camera entities: RTSP streams per lens (main and sub) via HA's stream component.

The camera exposes two RTSP servers:
  10554 -> PTZ lens, 10555 -> fixed lens; /tcp/av0_0 (main), /tcp/av0_1 (sub).
Auth is the camera web password (rtsp_password in the config entry).
"""

from __future__ import annotations

import asyncio
import logging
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
    DOMAIN,
)
from .coordinator import OkamCoordinator
from .entity import OkamEntity

_LOGGER = logging.getLogger(__name__)

RTSP_CANDIDATE_PORTS = (10554, 10555, 10556, 10557, 10558)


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
                        _LOGGER.warning("go2rtc registration failed for %s: %s", name, resp.status)
                        g2_enabled = False
            except (ClientError, TimeoutError) as err:
                _LOGGER.warning("go2rtc unreachable at %s: %s", go2rtc_url, err)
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
        OkamCamera(coordinator, entry.entry_id, suffix, name, host, port, path,
                   password, go2rtc_url=go2rtc_url if g2_enabled else "")
        for suffix, name, port, path in lenses
    )


class OkamCamera(OkamEntity, Camera):
    _attr_icon = "mdi:video"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: OkamCoordinator, entry_id: str,
                 suffix: str, name: str, host: str, port: int, path: str,
                 password: str, go2rtc_url: str = "") -> None:
        OkamEntity.__init__(self, coordinator, entry_id, suffix)
        Camera.__init__(self)
        self._attr_name = name
        self._direct_url = f"rtsp://admin:{quote(password, safe='')}@{host}:{port}/tcp/{path}"
        self._go2rtc_url = go2rtc_url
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
        try:
            async with session.get(
                f"{self._go2rtc_url}/api/frame.jpeg",
                params={"src": self._direct_url},
                timeout=12,
            ) as resp:
                if resp.status != 200:
                    _LOGGER.warning("go2rtc frame grab failed: %s", resp.status)
                    return None
                data = await resp.read()
        except Exception as err:  # noqa: BLE001 - report and degrade
            _LOGGER.warning("go2rtc frame grab error: %r", err)
            return None
        return data if data[:2] == b"\xff\xd8" else None
