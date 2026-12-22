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

import base64
import io
import logging
import secrets
from typing import Any
from urllib.parse import urlparse

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult, section
from homeassistant.helpers import selector
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import ensure_qr_view, store_qr_svg
from .const import (
    CONF_DETECTION_HOLD_SECONDS,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_PORT,
    CONF_EVENT_STRICT_PEER,
    CONF_GO2RTC_URL,
    CONF_HOST,
    CONF_LOCAL_DETECTION,
    CONF_LOGIN_TOKEN,
    CONF_NAME,
    CONF_OWNER_PASSWORD,
    CONF_RTSP_PASSWORD,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    DEFAULT_AREA,
    DEFAULT_DETECTION_HOLD_SECONDS,
    DEFAULT_DEVICE_PASSWORD,
    DEFAULT_EVENT_PORT,
    DEFAULT_EVENT_STRICT_PEER,
    DEFAULT_GO2RTC_URL,
    DEFAULT_LOCAL_DETECTION,
    DOMAIN,
)
from .okam import adopt as okam_adopt
from .okam.cloud_import import (
    CloudCameraRecord,
    OkamCloudAuthError,
    OkamCloudError,
    OkamCloudUserNotFound,
    fetch_cloud_cameras,
)
from .okam.commands import OkamClient
from .okam.discovery import (
    discover,
    discover_hlp2p,
    discover_subnet,
    parse_subnet_cidr,
)
from .okam.hlp2p import probe_hlp2p
from .okam.qr import build_wifi_qr_payload
from .okam.session import Credentials, OkamError, OkamSession, SessionConfig, parse_vars

_LOGGER = logging.getLogger(__name__)

# --- Form input limits -------------------------------------------------------
# Every typed/pasted field gets a hard cap so a bad paste (or hostile input)
# cannot push megabyte strings at the Eye4 account service or into camera
# config fields. Password caps are generous vs. anything these devices
# accept, but still finite. Applied at the voluptuous schema layer; the
# human-readable reason surfaces via the ``invalid_<field>`` error strings.

MAX_HOST_CHARS = 253  # DNS name max (RFC 1035)
MAX_NAME_CHARS = 64
MAX_PASSWORD_CHARS = 64  # RTSP / plaintext / cloud / owner / WiFi passwords
MAX_ACCOUNT_CHARS = 128  # cloud email or username
MAX_ID_CHARS = 64  # user_id, VUID
MAX_TOKEN_CHARS = 256  # login token
MAX_URL_CHARS = 512  # go2rtc URL


def _limited_text(max_chars: int, *, optional: bool = False) -> Any:
    """Voluptuous validator serializable by HA frontend: str with length cap."""
    return vol.All(str, vol.Length(min=0 if optional else 1, max=max_chars))


def _validate_text_length(
    value: str, max_chars: int, *, allow_empty: bool = False
) -> bool:
    """Runtime length and control-character guard (schemas are UI hints)."""
    if not value:
        return allow_empty
    return len(value) <= max_chars and all(
        ord(ch) >= 0x20 and ord(ch) != 0x7F for ch in value
    )


def _safe_discover(timeout: float = 2.0) -> list[str]:
    """Run LAN discovery without letting network OSErrors crash the wizard."""
    try:
        return discover(timeout)
    except OSError as err:
        _LOGGER.debug("LAN discovery failed: %s", err)
        return []


def _safe_discover_hlp2p(timeout: float = 2.0) -> dict[str, str]:
    """Run active HLP2P (UDP 65530) LAN discovery without crashing on OSError."""
    try:
        return discover_hlp2p(timeout)
    except OSError as err:
        _LOGGER.debug("HLP2P LAN discovery failed: %s", err)
        return {}


def _safe_discover_subnet(
    cidr: str, timeout: float = 1.5
) -> tuple[list[str], dict[str, str]]:
    """Scan a user-entered IPv4 subnet without crashing on OSError."""
    try:
        return discover_subnet(cidr, timeout=timeout)
    except OSError as err:
        _LOGGER.debug("Subnet discovery failed for %s: %s", cidr, err)
        return [], {}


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


def _is_auth_rejection(err: Exception) -> bool:
    """Return True if an OkamError indicates the camera rejected credentials."""
    msg = str(err)
    return any(code in msg for code in ("result=-1", "result=-2", "result=-3"))


def _probe_factory_state(host: str, transport_uid: str = "") -> tuple[str, str]:
    """Silently classify a camera: ('unbound'|'owned'|'unreachable'|'timeout', transport_uid)."""
    factory = okam_adopt.factory_credentials(host)
    factory.transport_uid = transport_uid
    params = [
        ("loginuse", "admin"),
        ("loginpas", factory.owner_password),
        ("user", "admin"),
        ("pwd", factory.device_password),
        ("userId", factory.user_id),
    ]

    def _run_probe(creds: Credentials, disc_timeout: float) -> str:
        with OkamSession(creds, SessionConfig(discovery_timeout=disc_timeout)) as session:
            return session.request("get_status.cgi", params)

    try:
        body = _run_probe(factory, 2.0)
    except OkamError as err:
        if _is_auth_rejection(err):
            return "owned", transport_uid
        # If classic PPPP (32108) did not answer, try HLP2P (V4 / UDP 65530) unicast probe
        if not transport_uid:
            detected_tuid = probe_hlp2p(host, timeout=1.5)
            if detected_tuid:
                factory.transport_uid = detected_tuid
                try:
                    body = _run_probe(factory, 2.5)
                except OkamError as err2:
                    if _is_auth_rejection(err2):
                        return "owned", detected_tuid
                    return "owned", detected_tuid
                if "result= 0" in body or "result=0" in body:
                    return "unbound", detected_tuid
                return "owned", detected_tuid
        text = str(err).lower()
        if "no discovery response" in text or "timed out" in text or "timeout" in text:
            return "timeout", ""
        return "unreachable", ""
    if "result= 0" in body or "result=0" in body:
        return "unbound", transport_uid
    return "owned", transport_uid


class OkamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        return OkamOptionsFlow(config_entry)

    def __init__(self) -> None:
        self._discovered: list[str] = []
        self._hlp2p_uids: dict[str, str] = {}
        self._selected_host: str | None = None
        self._state: str = "unbound"
        self._new_creds: Credentials | None = None
        self._camera_name: str = "O-KAM Camera"
        self._rtsp_password: str = "888888"
        self._is_keep_app_cloud: bool = False
        self._local_detection: bool = False
        self._entry_data: dict[str, Any] | None = None
        self._entry_title: str = ""
        self._qr_image_uri: str = ""
        self._qr_fullscreen_url: str = ""

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> FlowResult:
        """Handle a camera discovered on the LAN (creates a HA discovery card)."""
        host = discovery_info[CONF_HOST]
        # Set temporary unique_id=host so HA remembers "Ignore" clicks;
        # async_step_finish updates unique_id to vuid once the camera is set up.
        await self.async_set_unique_id(host)
        self._abort_if_unique_id_configured()
        for entry in self._async_current_entries():
            if entry.data.get(CONF_HOST) == host:
                return self.async_abort(reason="already_configured")
        for flow in self._async_in_progress():
            if flow.get("context", {}).get("title_placeholders", {}).get("host") == host:
                return self.async_abort(reason="already_in_progress")
        self._selected_host = host
        self.context["title_placeholders"] = {"host": host}
        return await self.async_step_discovery_confirm()

    async def _async_probe_and_route(self, host: str) -> FlowResult | None:
        """Probe host and route to adopt_unbound or owned_choice; None if unreachable."""
        known_tuid = self._hlp2p_uids.get(host, "")
        self._state, detected_tuid = await self.hass.async_add_executor_job(
            _probe_factory_state, host, known_tuid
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
        if not self._discovered:
            pppp_hosts = await self.hass.async_add_executor_job(_safe_discover, 2.0)
            self._hlp2p_uids = await self.hass.async_add_executor_job(
                _safe_discover_hlp2p, 1.5
            )
            self._discovered = sorted(set(pppp_hosts) | set(self._hlp2p_uids))
        options = [(h, h) for h in self._discovered] + [
            ("__manual__", "Enter IP address or scan subnet"),
            ("__new_camera__", "Camera not on WiFi yet (fresh or factory-reset)"),
        ]
        schema = vol.Schema({vol.Required(CONF_HOST): vol.In(dict(options))})
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            raw_host = user_input[CONF_HOST].strip()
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
                    found_hosts, found_hlp2p = await self.hass.async_add_executor_job(
                        _safe_discover_subnet, raw_host, 1.5
                    )
                    if not found_hosts:
                        errors["base"] = "no_cameras_in_subnet"
                    else:
                        self._hlp2p_uids.update(found_hlp2p)
                        self._discovered = sorted(set(self._discovered) | set(found_hosts))
                        return await self.async_step_user()
            else:
                host = _sanitize_host(raw_host)
                if not host or not _validate_text_length(host, MAX_HOST_CHARS):
                    errors["base"] = "cannot_connect"
                else:
                    self._selected_host = host
                    routed = await self._async_probe_and_route(self._selected_host)
                    if routed is not None:
                        return routed
                    errors["base"] = (
                        "camera_timeout" if self._state == "timeout" else "cannot_connect"
                    )
        schema = vol.Schema(
            {vol.Required(CONF_HOST): _limited_text(MAX_HOST_CHARS)}
        )
        return self.async_show_form(step_id="manual", data_schema=schema, errors=errors)

    # -- unbound camera: one-click adoption ------------------------------------

    async def async_step_adopt_unbound(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="O-KAM Camera"): _limited_text(
                    MAX_NAME_CHARS
                ),
                vol.Optional(
                    CONF_RTSP_PASSWORD, default=DEFAULT_DEVICE_PASSWORD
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
            try:
                result = await self.hass.async_add_executor_job(
                    okam_adopt.adopt,
                    self._selected_host,
                    user_id,
                    user_input[CONF_NAME],
                    DEFAULT_AREA,
                    rtsp_pwd,
                    None,
                    self._hlp2p_uids.get(self._selected_host or "", ""),
                )
            except (OkamError, RuntimeError) as err:
                errors["base"] = "adopt_failed"
                _LOGGER.warning("adoption failed: %s", err)
            else:
                if not result.rtsp_unlocked:
                    _LOGGER.warning(
                        "Camera %s adopted, but live RTSP/ONVIF unlock had a transient error; "
                        "enable and press 'Enable RTSP / ONVIF' in Diagnostics if streams do not load",
                        self._selected_host,
                    )
                self._new_creds = result.credentials
                self._camera_name = user_input[CONF_NAME]
                self._rtsp_password = rtsp_pwd
                return await self.async_step_finish()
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
            else:
                desired_rtsp = user_input.get(CONF_RTSP_PASSWORD, "").strip()

                def _try_candidate(
                    cam: CloudCameraRecord, transport_uid: str
                ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                    creds = Credentials(
                        host=host,
                        owner_password=cam.owner_password,
                        user_id=cam.user_id,
                        login_token=cam.login_token,
                        device_password=DEFAULT_DEVICE_PASSWORD,
                        vuid=cam.uid,
                        transport_uid=transport_uid,
                    )
                    client = OkamClient(creds)
                    try:
                        with OkamSession(
                            creds,
                            SessionConfig(discovery_timeout=2.5, request_timeout=4.0),
                        ) as session:
                            status = client.get_status(session)
                            status_vars = status.raw
                            if status_vars.get("result") not in ("0", " 0"):
                                return None
                            live_vuid = (
                                status_vars.get("realdeviceid")
                                or status_vars.get("deviceid")
                                or cam.uid
                            )
                            creds.vuid = live_vuid
                            detected_rtsp = ""
                            try:
                                params_vars = client.request(
                                    session, "get_params.cgi", [], expect="result="
                                )
                                detected_rtsp = params_vars.get("WebPwd", "").strip()
                            except OkamError:
                                pass
                            # Auto-enable RTSP/ONVIF if not yet enabled on the camera
                            if status_vars.get("ExUserSwitch") != "1":
                                unlock_pwd = desired_rtsp or detected_rtsp or DEFAULT_DEVICE_PASSWORD
                                try:
                                    client.enable_rtsp_onvif(session, rtsp_password=unlock_pwd)
                                    detected_rtsp = unlock_pwd
                                except OkamError as err:
                                    _LOGGER.warning(
                                        "Auto-enabling RTSP/ONVIF on %s failed: %s", host, err
                                    )
                            return cam, creds, detected_rtsp
                    except OkamError:
                        return None

                known_tuid = self._hlp2p_uids.get(host, "")

                def _match_camera(
                    candidates: list[CloudCameraRecord],
                ) -> tuple[CloudCameraRecord, Credentials, str] | None:
                    # 1. Use already-detected HLP2P transport UID (or probe locally over UDP 65530)
                    t_uid = known_tuid or (probe_hlp2p(host, timeout=1.5) or "")
                    if t_uid:
                        for cam in candidates:
                            hit = _try_candidate(cam, t_uid)
                            if hit is not None:
                                return hit
                    # 2. Try classic PPPP (UDP 32108)
                    for cam in candidates:
                        hit = _try_candidate(cam, "")
                        if hit is not None:
                            return hit
                    return None

                matched = await self.hass.async_add_executor_job(_match_camera, cams)
                if matched is None:
                    errors["base"] = "cloud_camera_not_matched"
                else:
                    cam, creds, detected_rtsp = matched
                    self._new_creds = creds
                    self._is_keep_app_cloud = True
                    self._camera_name = (
                        user_input.get(CONF_NAME, "").strip()
                        or cam.nickname
                        or "O-KAM Camera"
                    )
                    self._rtsp_password = (
                        desired_rtsp
                        or detected_rtsp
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
            )

            def _check_ex() -> str:
                with OkamSession(creds, SessionConfig(discovery_timeout=4.0, request_timeout=4.0)) as session:
                    return session.request(
                        "get_status.cgi",
                        [
                            ("loginuse", "admin"),
                            ("loginpas", ex_pwd),
                            ("user", "admin"),
                            ("pwd", DEFAULT_DEVICE_PASSWORD),
                        ],
                        expect="deviceid",
                    )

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
            state, detected_tuid = await self.hass.async_add_executor_job(
                _probe_factory_state,
                self._selected_host or "",
                self._hlp2p_uids.get(self._selected_host or "", ""),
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
                vol.Optional(CONF_RTSP_PASSWORD, default="888888"): _limited_text(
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
                login_token=user_input[CONF_LOGIN_TOKEN],
                device_password=DEFAULT_DEVICE_PASSWORD,
                vuid=user_input[CONF_VUID],
                transport_uid=self._hlp2p_uids.get(self._selected_host or "", ""),
            )
            def _check() -> str:
                with OkamSession(creds) as session:
                    return session.request(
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

            try:
                body = await self.hass.async_add_executor_job(_check)
            except OkamError as err:
                errors["base"] = "auth_failed" if _is_auth_rejection(err) else "cannot_connect"
                _LOGGER.warning("credential check failed: %s", err)
            else:
                if "result= 0" in body or "result=0" in body:
                    if not creds.vuid:
                        vars_ = parse_vars(body)
                        creds.vuid = vars_.get("realdeviceid", "") or vars_.get("deviceid", "")
                    self._new_creds = creds
                    self._camera_name = user_input[CONF_NAME]
                    self._rtsp_password = user_input.get(CONF_RTSP_PASSWORD) or DEFAULT_DEVICE_PASSWORD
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
            self._discovered = await self.hass.async_add_executor_job(_safe_discover, 3.0)
            return await self.async_step_user()
        return self.async_show_form(step_id="stock_app_instructions")

    async def async_step_qr_experimental(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Collect 2.4 GHz WiFi credentials and generate the camera QR code."""
        errors: dict[str, str] = {}
        schema = vol.Schema(
            {
                vol.Required("wifi_ssid"): _limited_text(32),
                vol.Optional("wifi_password", default=""): _limited_text(
                    MAX_PASSWORD_CHARS, optional=True
                ),
            }
        )
        if user_input is not None:
            ssid = user_input["wifi_ssid"].strip()
            wifi_pwd = user_input.get("wifi_password", "")
            if (
                not ssid
                or len(ssid.encode("utf-8")) > 32
                or not _validate_text_length(ssid, 32)
                or not _validate_text_length(
                    wifi_pwd, MAX_PASSWORD_CHARS, allow_empty=True
                )
            ):
                errors["wifi_ssid"] = "invalid_ssid"
            else:
                user_id = str(secrets.randbelow(900_000) + 100_000)
                payload = build_wifi_qr_payload(
                    ssid=ssid,
                    password=user_input.get("wifi_password", ""),
                    user_id=user_id,
                )
                self._qr_image_uri, svg_full = await self.hass.async_add_executor_job(
                    _render_qr_svgs, payload
                )
                ensure_qr_view(self.hass)
                rel_url = store_qr_svg(secrets.token_urlsafe(16), svg_full)
                try:
                    base_url = get_url(self.hass, prefer_external=False)
                    self._qr_fullscreen_url = f"{base_url}{rel_url}"
                except NoURLAvailableError:
                    self._qr_fullscreen_url = rel_url
                return await self.async_step_qr_show()
        return self.async_show_form(
            step_id="qr_experimental", data_schema=schema, errors=errors
        )

    async def async_step_qr_show(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Display the generated QR code; when user continues, discover & adopt."""
        errors: dict[str, str] = {}
        schema = vol.Schema(
            {
                vol.Required("next_step", default="continue"): vol.In(
                    {
                        "continue": "Camera connected - find it now",
                        "edit_wifi": "Edit WiFi name / password",
                        "manual": "Enter camera IP manually",
                        "stock_app": "Switch to O-KAM app setup",
                    }
                )
            }
        )
        if user_input is not None:
            action = user_input.get("next_step", "continue")
            if action == "edit_wifi":
                return await self.async_step_qr_experimental()
            if action == "manual":
                return await self.async_step_manual()
            if action == "stock_app":
                return await self.async_step_stock_app_instructions()

            found = await self.hass.async_add_executor_job(_safe_discover, 3.0)
            _LOGGER.info("qr_show LAN discovery found: %s", found)
            configured = {
                entry.data.get(CONF_HOST) for entry in self._async_current_entries()
            }
            # Check unconfigured hosts first, then any configured host that was reset
            ordered = [h for h in found if h not in configured] + [
                h for h in found if h in configured
            ]
            for host in ordered:
                state, detected_tuid = await self.hass.async_add_executor_job(
                    _probe_factory_state, host
                )
                if detected_tuid:
                    self._hlp2p_uids[host] = detected_tuid
                _LOGGER.info("qr_show probe %s -> %s", host, state)
                if state == "unbound":
                    self._selected_host = host
                    return await self.async_step_adopt_unbound()
            errors["base"] = "qr_not_found_yet"
        return self.async_show_form(
            step_id="qr_show",
            data_schema=schema,
            description_placeholders={
                "qr_image": self._qr_image_uri,
                "qr_url": self._qr_fullscreen_url,
            },
            errors=errors,
        )

    # -- entry creation -----------------------------------------------------------

    async def async_step_finish(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        assert self._new_creds is not None
        vuid = self._new_creds.vuid
        uid = vuid or self._new_creds.host
        data = {
            CONF_HOST: self._new_creds.host,
            CONF_OWNER_PASSWORD: self._new_creds.owner_password,
            CONF_USER_ID: self._new_creds.user_id,
            CONF_LOGIN_TOKEN: self._new_creds.login_token,
            CONF_VUID: self._new_creds.vuid,
            CONF_TRANSPORT_UID: self._new_creds.transport_uid,
            CONF_DEVICE_PASSWORD: self._new_creds.device_password,
            CONF_RTSP_PASSWORD: self._rtsp_password,
            CONF_NAME: self._camera_name,
        }
        existing = await self.async_set_unique_id(uid)
        if existing is not None:
            # Camera was reset/re-paired: re-enable if disabled, clear stale
            # credential overrides from options, and update creds in place.
            if existing.disabled_by is not None:
                await self.hass.config_entries.async_set_disabled_by(
                    existing.entry_id, None
                )
            clean_options = {
                k: v
                for k, v in existing.options.items()
                if k not in (CONF_RTSP_PASSWORD, CONF_LOGIN_TOKEN)
            }
            return self.async_update_reload_and_abort(
                existing,
                title=self._camera_name,
                data=data,
                options=clean_options,
                reason="reconfigured",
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
            self._local_detection = user_input.get("motion_alerts") == "home_assistant"
            assert self._entry_data is not None
            return self.async_create_entry(
                title=self._entry_title,
                data=self._entry_data,
                options={CONF_LOCAL_DETECTION: self._local_detection},
            )
        default_dest = "o_kam_app" if self._is_keep_app_cloud else "home_assistant"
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


class OkamOptionsFlow(config_entries.OptionsFlow):
    """Edit RTSP password, optional go2rtc URL, and (full-local) login token."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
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
        uses_https = bool(
            getattr(getattr(self.hass, "http", None), "ssl_certificate", None)
        )

        if user_input is not None:
            adv = user_input.get("advanced") or {}
            g2_url = adv.get(CONF_GO2RTC_URL, "").strip().rstrip("/")
            if not _validate_text_length(g2_url, MAX_URL_CHARS, allow_empty=True):
                errors["base"] = "invalid_input"
            elif g2_url and not g2_url.startswith(("http://", "https://")):
                errors["base"] = "invalid_url"
            else:
                new_pwd = user_input.get(CONF_RTSP_PASSWORD, "").strip() or current
                if not _validate_text_length(new_pwd, MAX_PASSWORD_CHARS):
                    errors["base"] = "invalid_input"
                # Reject local detection opt-in on coexist (ExUser 254) entries.
                if not errors and is_coexist and user_input.get(CONF_LOCAL_DETECTION):
                    errors["base"] = "local_detection_owner_only"
                # In full-local mode, push an updated RTSP password to the camera
                # so streams don't immediately break on reload.
                if not errors and not is_coexist and new_pwd != current:
                    creds = Credentials(
                        host=self._entry.data[CONF_HOST],
                        owner_password=self._entry.data[CONF_OWNER_PASSWORD],
                        user_id=self._entry.data[CONF_USER_ID],
                        login_token=(
                            adv.get(CONF_LOGIN_TOKEN)
                            or current_token
                        ),
                        device_password=self._entry.data.get(
                            CONF_DEVICE_PASSWORD, DEFAULT_DEVICE_PASSWORD
                        ),
                        vuid=self._entry.data.get(CONF_VUID, ""),
                        transport_uid=self._entry.data.get(CONF_TRANSPORT_UID, ""),
                    )

                    def _push_rtsp_pwd() -> None:
                        with OkamSession(creds) as session:
                            OkamClient(creds).enable_rtsp_onvif(
                                session, rtsp_password=new_pwd
                            )

                    try:
                        await self.hass.async_add_executor_job(_push_rtsp_pwd)
                    except OkamError as err:
                        _LOGGER.warning("Failed to push new RTSP password: %s", err)
                        errors["base"] = "cannot_connect"

            if not errors:
                cleaned: dict[str, Any] = {
                    CONF_RTSP_PASSWORD: new_pwd,
                    CONF_GO2RTC_URL: g2_url,
                }
                if not is_coexist:
                    new_token = adv.get(CONF_LOGIN_TOKEN, "").strip()
                    if new_token and not _validate_text_length(
                        new_token, MAX_TOKEN_CHARS
                    ):
                        errors["base"] = "invalid_input"
                    else:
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
                if not errors:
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
        fields: dict[Any, Any] = {
            vol.Optional(CONF_RTSP_PASSWORD, default=current): _limited_text(
                MAX_PASSWORD_CHARS, optional=True
            ),
            vol.Required("advanced"): section(
                vol.Schema(adv_fields), {"collapsed": True}
            ),
        }
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(fields), errors=errors
        )
