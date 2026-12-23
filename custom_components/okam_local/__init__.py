"""The O-KAM Local integration."""

from __future__ import annotations

import asyncio
import datetime
import logging
import time
from pathlib import Path

import voluptuous as vol
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_DETECTION_BASELINE,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_HOST,
    CONF_LOCAL_DETECTION,
    CONF_LOGIN_TOKEN,
    CONF_OWNER_PASSWORD,
    CONF_RTSP_PASSWORD,
    CONF_SIDEBAR_PANEL,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    DEFAULT_LOCAL_DETECTION,
    DEFAULT_SIDEBAR_PANEL,
    DOMAIN,
)
from .coordinator import OkamCoordinator
from .local_detection import LocalDetectionManager
from .okam.discovery import discover
from .okam.nvr import MAX_OSD_TEXT_LEN
from .okam.session import Credentials

PLATFORMS = [
    Platform.CAMERA,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.TEXT,
    Platform.BUTTON,
    Platform.SENSOR,
]
COEXIST_PLATFORMS = [
    Platform.CAMERA,
    Platform.TEXT,
    Platform.BUTTON,
    Platform.SENSOR,
]
_COEXIST_BUTTON_SUFFIXES = ("_ptz_up", "_ptz_down", "_ptz_left", "_ptz_right", "_ptz_stop")
_RETIRED_ENTITY_SUFFIXES = ("_hue", "_zoom_in", "_zoom_out", "_zoom_stop")

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "okam-local"
PANEL_TITLE = "O-KAM cameras"
PANEL_ICON = "mdi:cctv"
PANEL_COMPONENT_NAME = "okam-local-panel"
PANEL_JS_URL = f"/{DOMAIN}/okam-local-panel.js"
PANEL_JS_PATH = Path(__file__).resolve().parent / "www" / "okam-local-panel.js"
_PANEL_REGISTERED_KEY = "_okam_panel_registered"
_PANEL_STATIC_REGISTERED_KEY = "_okam_panel_static_registered"
_PANEL_LOCK_KEY = "_okam_panel_lock"

# Short-lived in-memory store for full-screen QR SVG pages: token -> (svg_bytes, expires_at)
QR_STORE: dict[str, tuple[bytes, float]] = {}
_QR_TTL_SECONDS = 1800.0


def _sidebar_panel_enabled(hass: HomeAssistant) -> bool:
    """Return True if any O-KAM config entry enables the sidebar panel."""
    config_entries = getattr(hass, "config_entries", None)
    if config_entries is None or not hasattr(config_entries, "async_entries"):
        return False
    return any(
        bool(entry.options.get(CONF_SIDEBAR_PANEL, DEFAULT_SIDEBAR_PANEL))
        for entry in config_entries.async_entries(DOMAIN)
    )


async def async_register_sidebar_panel(hass: HomeAssistant) -> bool:
    """Register the built-in O-KAM cameras sidebar panel once when opted in."""
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        if hass_data.get(_PANEL_REGISTERED_KEY):
            return True
        if not _sidebar_panel_enabled(hass):
            return False
        lock = hass_data.setdefault(_PANEL_LOCK_KEY, asyncio.Lock())
        async with lock:
            return await _async_register_sidebar_panel_locked(hass, hass_data)
    if not _sidebar_panel_enabled(hass):
        return False
    return await _async_register_sidebar_panel_locked(hass, None)


async def _async_register_sidebar_panel_locked(
    hass: HomeAssistant, hass_data: dict | None
) -> bool:
    if hass_data is not None and hass_data.get(_PANEL_REGISTERED_KEY):
        return True
    if not _sidebar_panel_enabled(hass):
        return False
    try:
        if not PANEL_JS_PATH.is_file():
            _LOGGER.warning(
                "Skipping %s sidebar panel: missing %s", PANEL_TITLE, PANEL_JS_PATH
            )
            return False
        http = getattr(hass, "http", None)
        if http is None:
            _LOGGER.warning("Skipping %s sidebar panel: hass.http unavailable", PANEL_TITLE)
            return False
        static_registered = (
            hass_data is not None and bool(hass_data.get(_PANEL_STATIC_REGISTERED_KEY))
        )
        if not static_registered:
            if hasattr(http, "async_register_static_paths"):
                from homeassistant.components.http import StaticPathConfig

                await http.async_register_static_paths(
                    [StaticPathConfig(PANEL_JS_URL, str(PANEL_JS_PATH), False)]
                )
            elif hasattr(http, "register_static_path"):
                http.register_static_path(
                    PANEL_JS_URL, str(PANEL_JS_PATH), cache_headers=False
                )
            else:
                _LOGGER.warning(
                    "Skipping %s sidebar panel: static path registration unavailable",
                    PANEL_TITLE,
                )
                return False
            if hass_data is not None:
                hass_data[_PANEL_STATIC_REGISTERED_KEY] = True

        from homeassistant.components import panel_custom

        await panel_custom.async_register_panel(
            hass,
            webcomponent_name=PANEL_COMPONENT_NAME,
            frontend_url_path=PANEL_URL_PATH,
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            module_url=PANEL_JS_URL,
            require_admin=False,
        )
    except Exception as err:  # noqa: BLE001 - optional UI must never block setup
        _LOGGER.warning("Could not register %s sidebar panel: %s", PANEL_TITLE, err)
        return False
    if hass_data is not None:
        hass_data[_PANEL_REGISTERED_KEY] = True
    return True


def ensure_qr_view(hass: HomeAssistant) -> None:
    """Register the full-screen QR HTTP view once (safe before first config entry)."""
    if not hass.data.get("_okam_qr_view_registered"):
        hass.http.register_view(OkamQrView())
        hass.data["_okam_qr_view_registered"] = True


def store_qr_svg(token: str, svg_bytes: bytes) -> str:
    """Store a QR SVG temporarily in memory and return its local HA URL."""
    now = time.monotonic()
    for k, (_svg, exp) in list(QR_STORE.items()):
        if exp < now:
            QR_STORE.pop(k, None)
    QR_STORE[token] = (svg_bytes, now + _QR_TTL_SECONDS)
    return f"/api/{DOMAIN}/qr/{token}"


class OkamQrView(HomeAssistantView):
    """Serve a full-screen, high-contrast QR page for easy camera scanning."""

    url = f"/api/{DOMAIN}/qr/{{token}}"
    name = f"api:{DOMAIN}:qr"
    requires_auth = False

    async def get(self, request: web.Request, token: str) -> web.Response:
        clean = token.strip().strip("`").strip()
        entry = QR_STORE.get(clean)
        if entry is None or entry[1] < time.monotonic():
            _LOGGER.warning(
                "QR view miss for token=%r (stored=%d)", clean, len(QR_STORE)
            )
            QR_STORE.pop(clean, None)
            return web.Response(status=404, text="QR code expired. Generate a new one in Home Assistant.")
        svg_text = entry[0].decode("utf-8")
        html = (
            "<!doctype html><html><head>"
            "<meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>O-KAM WiFi QR Code</title>"
            "<style>"
            "*{box-sizing:border-box;}"
            "html,body{margin:0;padding:16px;min-height:100vh;background:#fff;"
            "display:flex;flex-direction:column;align-items:center;justify-content:center;"
            "font-family:system-ui,sans-serif;color:#111;}"
            ".qr{width:min(78vw,68vh,480px);height:min(78vw,68vh,480px);background:#fff;padding:12px;}"
            ".qr svg{width:100%;height:100%;display:block;}"
            "p{margin:16px 0 0;max-width:420px;font-size:15px;line-height:1.4;text-align:center;}"
            "</style></head><body>"
            f"<div class='qr'>{svg_text}</div>"
            "<p>Hold 15-25 cm in front of the camera lens until it chimes and says Wireless connected, then return to Home Assistant.</p>"
            "</body></html>"
        )
        return web.Response(text=html, content_type="text/html")

ATTR_DIRECTION = "direction"
ATTR_SPEED = "speed"
ATTR_ONESTEP = "onestep"
ATTR_PRESET = "preset"
ATTR_AXIS = "axis"
ATTR_ENABLE = "enable"
ATTR_TEXT = "text"
ATTR_SHOW_TEXT = "show_text"
ATTR_SHOW_DATE = "show_date"
ATTR_TEXT_POSITION = "text_position"
ATTR_DATE_POSITION = "date_position"

PTZ_MOVE_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_DIRECTION): vol.In(["up", "down", "left", "right"]),
        vol.Optional(ATTR_SPEED, default=10): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=10)
        ),
        vol.Optional(ATTR_ONESTEP, default=False): cv.boolean,
    }
)
PTZ_STOP_SCHEMA = cv.make_entity_service_schema(
    {vol.Optional(ATTR_DIRECTION, default="up"): vol.In(["up", "down", "left", "right"])}
)
PRESET_SCHEMA = cv.make_entity_service_schema(
    {vol.Required(ATTR_PRESET): vol.All(vol.Coerce(int), vol.Range(min=1, max=5))}
)
PATROL_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_AXIS): vol.In(["horizontal", "vertical"]),
        vol.Required(ATTR_ENABLE): cv.boolean,
    }
)
CENTER_SCHEMA = cv.make_entity_service_schema({})
SET_OSD_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Optional(ATTR_TEXT): vol.All(cv.string, vol.Length(max=MAX_OSD_TEXT_LEN)),
        vol.Optional(ATTR_SHOW_TEXT): cv.boolean,
        vol.Optional(ATTR_SHOW_DATE): cv.boolean,
        vol.Optional(ATTR_TEXT_POSITION): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=3)
        ),
        vol.Optional(ATTR_DATE_POSITION): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=3)
        ),
    }
)


def _coordinator_for(hass: HomeAssistant, call: ServiceCall) -> OkamCoordinator:
    """Resolve the coordinator that owns the targeted entity."""
    entity_ids = call.data.get("entity_id") or []
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    if not entity_ids:
        raise HomeAssistantError("No entity targeted for the O-KAM service")
    registry = er.async_get(hass)
    entry = registry.async_get(entity_ids[0])
    if entry is None or entry.config_entry_id is None:
        raise HomeAssistantError(f"Unknown O-KAM entity: {entity_ids[0]}")
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry is None:
        raise HomeAssistantError(f"Config entry missing for {entity_ids[0]}")
    coordinator = config_entry.runtime_data
    if not isinstance(coordinator, OkamCoordinator):
        raise HomeAssistantError(f"Entity {entity_ids[0]} is not an O-KAM camera")
    return coordinator


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the O-KAM services."""

    async def handle_ptz_move(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        direction = call.data[ATTR_DIRECTION]
        speed = call.data[ATTR_SPEED]
        onestep = call.data[ATTR_ONESTEP]
        if coordinator.is_coexist:
            await coordinator.async_onvif_move(direction, speed=max(0.1, speed / 10.0))
            return
        await coordinator.async_command(lambda client, session: client.ptz_move(
            session, direction, speed, onestep=onestep))

    async def handle_ptz_stop(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            await coordinator.async_onvif_stop()
            return
        direction = call.data[ATTR_DIRECTION]
        await coordinator.async_command(lambda client, session: client.ptz_stop(
            session, direction))

    async def handle_preset(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Presets require Full Local mode (not available in Keep O-KAM App mode)."
            )
        action = "goto" if call.service == "preset_goto" else "set"
        preset = call.data[ATTR_PRESET]
        await coordinator.async_command(lambda client, session: client.preset(
            session, action, preset))

    async def handle_patrol(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Patrol requires Full Local mode (not available in Keep O-KAM App mode)."
            )
        axis = call.data[ATTR_AXIS]
        enable = call.data[ATTR_ENABLE]
        await coordinator.async_command(lambda client, session: client.patrol(
            session, axis, enable))

    async def handle_center(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Center/calibrate requires Full Local mode (not available in Keep O-KAM App mode)."
            )
        await coordinator.async_command(lambda client, session: client.ptz_center(session))

    async def handle_set_osd(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        await coordinator.async_set_osd(
            text=call.data.get(ATTR_TEXT),
            show_text=call.data.get(ATTR_SHOW_TEXT),
            show_date=call.data.get(ATTR_SHOW_DATE),
            text_position=call.data.get(ATTR_TEXT_POSITION),
            date_position=call.data.get(ATTR_DATE_POSITION),
        )

    ensure_qr_view(hass)
    await async_register_sidebar_panel(hass)

    hass.services.async_register(
        DOMAIN, "ptz_move", handle_ptz_move, schema=PTZ_MOVE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "ptz_stop", handle_ptz_stop, schema=PTZ_STOP_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "preset_goto", handle_preset, schema=PRESET_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "preset_set", handle_preset, schema=PRESET_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "patrol", handle_patrol, schema=PATROL_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "center", handle_center, schema=CENTER_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "set_osd", handle_set_osd, schema=SET_OSD_SCHEMA
    )

    async def _async_discover_cameras(_now=None) -> None:
        try:
            found = await hass.async_add_executor_job(discover, 2.0)
        except OSError as err:
            _LOGGER.debug("LAN discovery scan failed: %s", err)
            return
        configured = {
            entry.data.get(CONF_HOST)
            for entry in hass.config_entries.async_entries(DOMAIN)
        }
        for host in found:
            if host in configured:
                continue
            discovery_flow.async_create_flow(
                hass,
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={CONF_HOST: host},
            )

    hass.async_create_task(_async_discover_cameras())
    async_track_time_interval(
        hass, _async_discover_cameras, datetime.timedelta(minutes=15)
    )
    return True


def _remove_retired_entity_registry_entries(hass: HomeAssistant, entry_id: str) -> None:
    """Remove entity registry entries for retired hue and zoom controls."""
    try:
        reg = er.async_get(hass)
        entries = list(er.async_entries_for_config_entry(reg, entry_id))
    except Exception as err:
        _LOGGER.debug("Skipping retired entity cleanup for %s: %s", entry_id, err)
        return
    for ent in entries:
        if ent.unique_id and ent.unique_id.endswith(_RETIRED_ENTITY_SUFFIXES):
            reg.async_remove(ent.entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    user_id = entry.data[CONF_USER_ID]
    is_coexist = not bool(user_id)
    owner_password = (
        entry.options.get(CONF_RTSP_PASSWORD)
        or entry.data[CONF_OWNER_PASSWORD]
        if is_coexist
        else entry.data[CONF_OWNER_PASSWORD]
    )
    creds = Credentials(
        host=entry.data[CONF_HOST],
        owner_password=owner_password,
        user_id=user_id,
        login_token=(
            entry.options.get(CONF_LOGIN_TOKEN)
            or entry.data.get(CONF_LOGIN_TOKEN, "")
        ),
        device_password=entry.data.get(CONF_DEVICE_PASSWORD, "888888"),
        vuid=entry.data.get(CONF_VUID, ""),
        transport_uid=entry.data.get(CONF_TRANSPORT_UID, ""),
    )
    coordinator = OkamCoordinator(hass, entry, creds)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    local_detection_enabled = (
        not coordinator.is_coexist
        and bool(entry.options.get(CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION))
    )
    platforms = list(COEXIST_PLATFORMS if coordinator.is_coexist else PLATFORMS)
    if not coordinator.is_coexist:
        platforms.extend([Platform.BINARY_SENSOR, Platform.IMAGE])
    coordinator.platforms = list(platforms)

    _remove_retired_entity_registry_entries(hass, entry.entry_id)
    await async_register_sidebar_panel(hass)

    reg = er.async_get(hass)
    if coordinator.is_coexist:
        # Remove stale full-local entities if this entry switched from full-local
        # to Keep-App coexistence mode so the device page has no ghost entities.
        for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
            uid = ent.unique_id or ""
            keep = (
                ent.domain in ("camera", "text")
                or (
                    ent.domain == "sensor"
                    and not uid.endswith(
                        (
                            "_wifi_network",
                            "_wifi_rssi",
                            "_main_bitrate",
                            "_main_fps",
                            "_sub_bitrate",
                            "_sub_fps",
                        )
                    )
                )
                or (
                    ent.domain == "button"
                    and uid.endswith(_COEXIST_BUTTON_SUFFIXES)
                )
            )
            if not keep:
                reg.async_remove(ent.entity_id)
    else:
        # Remove retired switch entities replaced by select entities.
        for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
            if ent.domain == "switch" and (ent.unique_id or "").endswith(
                ("_ircut", "_local_detection")
            ):
                reg.async_remove(ent.entity_id)

    has_persisted_detection = (
        CONF_EVENT_TOKEN in entry.data or CONF_DETECTION_BASELINE in entry.data
    )
    if not coordinator.is_coexist:
        mgr = LocalDetectionManager(hass, entry, coordinator)
        coordinator.detection_manager = mgr
        entry.async_on_unload(coordinator.async_add_listener(mgr.on_coordinator_update))
    elif has_persisted_detection:
        # Switched to coexist: clean up camera state.
        mgr = LocalDetectionManager(hass, entry, coordinator)
        await mgr.async_uninstall()

    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    if coordinator.detection_manager is not None:
        if local_detection_enabled:
            await coordinator.detection_manager.async_start()
        elif has_persisted_detection:
            await coordinator.detection_manager.async_uninstall()
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration when options (e.g. RTSP password or go2rtc URL) change."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is not None and coordinator.consume_suppress_reload():
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator: OkamCoordinator = entry.runtime_data
    if coordinator.detection_manager is not None:
        await coordinator.detection_manager.async_stop()
        coordinator.detection_manager = None
    platforms = coordinator.platforms or PLATFORMS
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if unload_ok:
        await hass.async_add_executor_job(coordinator.close)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Best-effort cleanup of `/tmp/push.ini` and baseline when entry is deleted."""
    has_persisted_detection = (
        CONF_EVENT_TOKEN in entry.data or CONF_DETECTION_BASELINE in entry.data
    )
    if not has_persisted_detection:
        return
    user_id = entry.data.get(CONF_USER_ID, "")
    if not user_id:
        return
    creds = Credentials(
        host=entry.data[CONF_HOST],
        owner_password=entry.data[CONF_OWNER_PASSWORD],
        user_id=user_id,
        login_token=(
            entry.options.get(CONF_LOGIN_TOKEN)
            or entry.data.get(CONF_LOGIN_TOKEN, "")
        ),
        device_password=entry.data.get(CONF_DEVICE_PASSWORD, "888888"),
        vuid=entry.data.get(CONF_VUID, ""),
        transport_uid=entry.data.get(CONF_TRANSPORT_UID, ""),
    )
    coordinator = OkamCoordinator(hass, entry, creds)
    try:
        mgr = LocalDetectionManager(hass, entry, coordinator)
        await mgr.async_uninstall()
    finally:
        await hass.async_add_executor_job(coordinator.close)
