"""Typed command wrappers over the session.

Most methods map to live-verified CGI calls (docs/protocol/cgi-reference.md);
person sensitivity direction remains awaiting live verification
(docs/protocol/research/control-and-params.md).
PTZ methods are fire-and-verify via acks; motor commands require the device
password in the `pwd` field (Credentials.device_password), not the owner password.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from .session import Credentials, OkamSession, parse_vars


@dataclass(frozen=True)
class WifiNetwork:
    """One deduplicated WiFi access point returned by get_wifi_scan_result.cgi."""

    ssid: str
    security: int | None
    rssi: int | None
    authtype: int | None
    needs_password: bool


WIFI_AUTHTYPE_OPEN = 0
WIFI_AUTHTYPE_WPA_AES = 2
WIFI_AUTHTYPE_WPA_TKIP = 3
WIFI_AUTHTYPE_WPA2_AES = 4
WIFI_AUTHTYPE_WPA2 = 5
# Authtype 1 (WEP) is never sent.
ALLOWED_WIFI_AUTHTYPES = (
    WIFI_AUTHTYPE_OPEN,
    WIFI_AUTHTYPE_WPA_AES,
    WIFI_AUTHTYPE_WPA_TKIP,
    WIFI_AUTHTYPE_WPA2_AES,
    WIFI_AUTHTYPE_WPA2,
)

_WIFI_SECURITY_LABELS = {
    WIFI_AUTHTYPE_OPEN: "Open",
    WIFI_AUTHTYPE_WPA_AES: "WPA-PSK (AES)",
    WIFI_AUTHTYPE_WPA_TKIP: "WPA-PSK (TKIP)",
    WIFI_AUTHTYPE_WPA2_AES: "WPA2-PSK (AES)",
    WIFI_AUTHTYPE_WPA2: "WPA2-PSK (TKIP)",
}


def map_wifi_security(security: int | None) -> tuple[int, bool]:
    """Map a scan `ap_security` integer to `(authtype, needs_password)`.

    Mirrors the firmware scan semantics: 4 is WPA2-PSK/AES and 5 is
    WPA2-PSK/TKIP. Unknown/missing security defaults to WPA2-PSK/AES.
    Raises ValueError for WEP (1), which is unsupported.
    """
    if security == 0:
        return (WIFI_AUTHTYPE_OPEN, False)
    if security == 1:
        raise ValueError("WEP WiFi networks are not supported")
    if security == 2:
        return (WIFI_AUTHTYPE_WPA_AES, True)
    if security == 3:
        return (WIFI_AUTHTYPE_WPA_TKIP, True)
    if security == 5:
        return (WIFI_AUTHTYPE_WPA2, True)
    return (WIFI_AUTHTYPE_WPA2_AES, True)


def wifi_security_label(authtype: int | None) -> str:
    """Return a short human-readable label for a safe WiFi authtype."""
    return _WIFI_SECURITY_LABELS.get(authtype, "WPA2-PSK")


def _extract_indexed_values(body: str, prefix: str) -> dict[int, str]:
    """Extract `prefix[i] = value` entries allowing optional quotes and spaces."""
    pattern = re.compile(
        rf'\b{re.escape(prefix)}\[(\d+)\]\s*=\s*'
        r'(?:"((?:[^"\\]|\\.|"(?!\s*(?:;\s*(?:$|ap_[a-z0-9_]+\[\d+\]|var\b|result\b)|,|\r|\n|$)))*)"'
        r'|([^;\s,]+))'
    )
    out: dict[int, str] = {}
    for match in pattern.finditer(body):
        idx = int(match.group(1))
        if match.group(2) is not None:
            # Preserve leading/trailing spaces inside quoted strings (e.g. SSIDs).
            # Only unescape \" and \\ so literal backslashes in unescaped SSIDs survive.
            out[idx] = re.sub(r'\\(["\\])', r"\1", match.group(2))
        else:
            out[idx] = match.group(3).strip()
    return out


def _parse_optional_int(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        return int(raw.strip().strip('"'))
    except ValueError:
        return None


def parse_wifi_scan_results(body: str) -> list[WifiNetwork]:
    """Parse `get_wifi_scan_result.cgi` body into deduped, RSSI-sorted APs.

    Handles quoted or bare values, extra spaces around `=`, duplicate or
    out-of-order frames, and empty scans (`ap_number=0`). Empty SSIDs are
    dropped, duplicate SSIDs keep the strongest RSSI, and results are sorted
    strongest first.
    """
    if re.search(r"\bap_number\s*=\s*0\b", body):
        return []
    ssids = _extract_indexed_values(body, "ap_ssid")
    securities = _extract_indexed_values(body, "ap_security")
    rssis = _extract_indexed_values(body, "ap_rssi")

    best: dict[str, WifiNetwork] = {}
    for idx, ssid in ssids.items():
        if (
            not ssid
            or not ssid.strip()
            or "\ufffd" in ssid
            or _has_control_chars(ssid)
            or len(ssid.encode("utf-8")) > 32
        ):
            continue
        sec = _parse_optional_int(securities.get(idx))
        rssi = _parse_optional_int(rssis.get(idx))
        try:
            authtype, needs_password = map_wifi_security(sec)
        except ValueError:
            authtype = None
            needs_password = True
        candidate = WifiNetwork(
            ssid=ssid,
            security=sec,
            rssi=rssi,
            authtype=authtype,
            needs_password=needs_password,
        )
        prev = best.get(ssid)
        if prev is None:
            best[ssid] = candidate
            continue
        prev_rssi = prev.rssi
        if rssi is not None and (prev_rssi is None or rssi > prev_rssi):
            best[ssid] = candidate

    return sorted(
        best.values(),
        key=lambda ap: (ap.rssi is None, -(ap.rssi if ap.rssi is not None else -999), ap.ssid),
    )


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _is_printable_ascii(value: str) -> bool:
    return all(0x20 <= ord(ch) <= 0x7E for ch in value)


@dataclass
class LightState:
    on: bool
    brightness: int
    siren_status: str = "0"
    alarm_led: str = "0"


@dataclass
class DeviceStatus:
    raw: dict[str, str]

    @property
    def alarm_armed(self) -> bool:
        return (
            self.raw.get("alarm_motion_armed", self.raw.get("alarm_status", "0"))
            == "1"
        )

    @property
    def current_users(self) -> int:
        try:
            return int(self.raw.get("current_users", "0"))
        except ValueError:
            return 0


class OkamClient:
    """High-level typed commands. Instantiate per camera, reuse the session."""

    def __init__(self, creds: Credentials):
        self.creds = creds

    def _base(self) -> list[tuple[str, str]]:
        c = self.creds
        params = [
            ("loginuse", "admin"),
            ("loginpas", c.owner_password),
            ("user", "admin"),
            ("pwd", c.device_password),
        ]
        # Omitting userId activates ExUser (code 254) auth when using the stock
        # app's Plaintext password (ExPwd) in coexistence mode.
        if c.user_id:
            params.append(("userId", c.user_id))
        return params

    def request(
        self,
        session: OkamSession,
        path: str,
        extra: list[tuple[str, str]],
        expect: str = "result=",
        grace: float | None = None,
    ) -> dict[str, str]:
        if grace is None:
            body = session.request(path, self._base() + extra, expect=expect)
        else:
            body = session.request(
                path, self._base() + extra, expect=expect, grace=grace
            )
        return parse_vars(body)

    # -- status --------------------------------------------------------------

    def get_status(self, session: OkamSession) -> DeviceStatus:
        return DeviceStatus(self.request(
            session, "get_status.cgi", [], expect="deviceid"))

    def get_camera_params(self, session: OkamSession) -> dict[str, str]:
        return self.request(session, "get_camera_params.cgi", [],
                            expect="cameratype")

    def motion_and_wifi_params(
        self, session: OkamSession
    ) -> tuple[str | None, str | None]:
        """Read only alarm_motion_armed and wifi_ssid from get_params.cgi.

        All other keys (including wifi_wpa_psk, wpa_psk, and WebPwd) are
        discarded immediately.
        """
        params = self.request(
            session, "get_params.cgi", [], expect="alarm_motion_armed"
        )
        armed_raw = params.get("alarm_motion_armed")
        armed = armed_raw if armed_raw in ("0", "1") else None
        ssid_raw = params.get("wifi_ssid")
        ssid = ssid_raw if ssid_raw else None
        return armed, ssid

    def motion_armed_status(self, session: OkamSession) -> str | None:
        """Read only alarm_motion_armed from get_params.cgi, discarding all other keys."""
        armed, _ = self.motion_and_wifi_params(session)
        return armed

    def wifi_rssi(self, session: OkamSession) -> int | None:
        """Return current WiFi RSSI in dBm from get_wifi_scan_result.cgi.

        Returns None when the scan cache is empty (ap_number=0 / no ap_rssi).
        """
        body = session.request(
            "get_wifi_scan_result.cgi", self._base(), expect="result="
        )
        if re.search(r"\bap_number\s*=\s*0\b", body):
            return None
        match = re.search(r"ap_rssi\[0\]\s*=\s*(-?\d+)", body)
        return int(match.group(1)) if match else None

    def wifi_scan(self, session: OkamSession) -> None:
        """Trigger a WiFi AP scan (populates get_wifi_scan_result.cgi cache)."""
        self.request(session, "wifi_scan.cgi", [], expect="result=")

    def get_wifi_scan_results(self, session: OkamSession) -> list[WifiNetwork]:
        """Read and parse cached AP scan results from get_wifi_scan_result.cgi."""
        body = session.request(
            "get_wifi_scan_result.cgi", self._base(), expect="result="
        )
        return parse_wifi_scan_results(body)

    def scan_wifi_networks(self, session: OkamSession) -> list[WifiNetwork]:
        """Trigger one WiFi scan and return deduplicated, strongest-first APs.

        The firmware runs the scan asynchronously and rewrites its cache a
        few seconds later, so poll the cache until the result set changes
        (bounded) instead of reading the stale cached list immediately.
        """
        before = self.get_wifi_scan_results(session)
        before_sig = tuple(
            sorted((ap.ssid, ap.security, ap.rssi) for ap in before)
        )
        self.wifi_scan(session)
        start = time.monotonic()
        min_settle = start + 3.0
        deadline = start + 12.0
        latest = before
        while time.monotonic() < deadline:
            time.sleep(1.0)
            latest = self.get_wifi_scan_results(session)
            sig = tuple(sorted((ap.ssid, ap.security, ap.rssi) for ap in latest))
            if sig != before_sig or (
                len(latest) > 1 and time.monotonic() >= min_settle
            ):
                return latest
        return latest

    def set_wifi(
        self,
        session: OkamSession,
        ssid: str,
        psk: str,
        authtype: int = WIFI_AUTHTYPE_WPA2_AES,
    ) -> None:
        """Update camera WiFi credentials via set_wifi.cgi.

        Sends the evidenced minimal safe parameter set for CgiSetWifi
        (0x437a78): every stored integer key is set explicitly because the
        firmware reuses one stack int variable across missing keys. Never sends
        enable=0 (clears saved PSK buffer) or WEP. Authtype mirrors the scan
        security (4=WPA2-PSK/AES, 5=WPA2-PSK/TKIP). Caller should expect the
        active P2P session to drop after this request and must not retry it
        automatically.
        """
        if (
            isinstance(authtype, bool)
            or not isinstance(authtype, int)
            or authtype not in ALLOWED_WIFI_AUTHTYPES
        ):
            raise ValueError(f"unsupported WiFi authtype: {authtype!r}")
        if (
            not ssid
            or not ssid.strip()
            or "\ufffd" in ssid
            or len(ssid.encode("utf-8")) > 32
            or _has_control_chars(ssid)
        ):
            raise ValueError("SSID must be 1..32 UTF-8 bytes without control characters")
        if authtype == WIFI_AUTHTYPE_OPEN:
            if psk:
                raise ValueError("open WiFi network requires an empty password")
            send_psk = ""
        else:
            if (
                len(psk) < 8
                or len(psk) > 63
                or not _is_printable_ascii(psk)
            ):
                raise ValueError(
                    "WiFi password must be 8..63 printable ASCII characters"
                )
            send_psk = psk
        params = [
            ("poweronen", "0"),
            ("enable", "1"),
            ("wps_enable", "0"),
            ("ssid", ssid),
            ("wpa_psk", send_psk),
            ("mode", "0"),
            ("channel", "0"),
            ("encrypt", "0"),
            ("authtype", str(authtype)),
            ("keyformat", "0"),
            ("defkey", "0"),
        ]
        self.request(session, "set_wifi.cgi", params, expect="result=")

    # -- light / siren (cmd=2109) ---------------------------------------------

    def light_on(self, session: OkamSession) -> None:
        self.request(session, "trans_cmd_string.cgi",
                     [("cmd", "2109"), ("command", "0"), ("light", "1")])

    def light_off(self, session: OkamSession) -> None:
        self.request(session, "trans_cmd_string.cgi",
                     [("cmd", "2109"), ("command", "0"), ("light", "0")])

    def light_state(self, session: OkamSession) -> LightState:
        vars_ = self.request(session, "trans_cmd_string.cgi",
                             [("cmd", "2109"), ("command", "2")],
                             expect="lightStatus")
        return LightState(
            on=vars_.get("lightStatus") == "1",
            brightness=100,  # real brightness lives in get_whiteled_value.cgi
            siren_status=vars_.get("sirenStatus", "0"),
            alarm_led=vars_.get("alarmLedStatus", "0"),
        )

    def siren(self, session: OkamSession, on: bool) -> None:
        self.request(session, "trans_cmd_string.cgi",
                     [("cmd", "2109"), ("command", "0"), ("siren", "1" if on else "0")])

    # -- imaging (camera_control) ----------------------------------------------

    def ir_cut_mode(self, session: OkamSession, mode: int) -> None:
        """0 = day (IR off), 1 = auto, 2 = night (IR on)."""
        if not 0 <= mode <= 2:
            raise ValueError("IR-cut mode must be 0..2")
        self.request(session, "camera_control.cgi",
                     [("param", "14"), ("value", str(mode))])

    def ir_cut(self, session: OkamSession, on: bool) -> None:
        """Backward-compatible wrapper: True = auto (1), False = day/IR off (0)."""
        self.ir_cut_mode(session, 1 if on else 0)

    def night_mode(self, session: OkamSession, mode: int) -> None:
        """0 = B&W, 1 = full-color, 2 = smart."""
        self.request(session, "camera_control.cgi", [("param", "33"), ("value", str(mode))])

    def flip_mode(self, session: OkamSession, mode: int) -> None:
        """0 = normal, 1 = vertical flip, 2 = horizontal mirror, 3 = both."""
        if not 0 <= mode <= 3:
            raise ValueError("flip mode must be 0..3")
        self.request(session, "camera_control.cgi", [("param", "5"), ("value", str(mode))])

    def osd(self, session: OkamSession, enable: bool) -> None:
        """Toggle on-screen timestamp overlay (param=10)."""
        self.request(session, "camera_control.cgi", [("param", "10"), ("value", "1" if enable else "0")])

    def clock_time_format_status(self, session: OkamSession) -> dict[str, str]:
        """Read OSD 12/24-hour clock format (cmd=4109, command=0 -> osd_12h_mode)."""
        return self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "4109"), ("command", "0")],
            expect="osd_12h_mode",
        )

    def clock_time_format(self, session: OkamSession, mode: int) -> None:
        """Set OSD 12/24-hour clock format (cmd=4109; 0=24-hour, 1=12-hour).

        Only 0 and 1 are accepted because firmware treats other non-zero values
        inconsistently depending on weekEnable.
        """
        if isinstance(mode, bool) or not isinstance(mode, int) or mode not in (0, 1):
            raise ValueError("clock time format must be 0 or 1")
        self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "4109"), ("command", "1"), ("osd_12h_mode", str(mode))],
        )

    def clock_date_format(self, session: OkamSession, mode: int) -> None:
        """Set OSD date format (param=34; 0=Y-m-d, 1=m-d-Y, 2=d-m-Y).

        No HTTP/CGI readback exists for this setting.
        """
        if isinstance(mode, bool) or not isinstance(mode, int) or mode not in (0, 1, 2):
            raise ValueError("clock date format must be 0..2")
        self.request(
            session,
            "camera_control.cgi",
            [("param", "34"), ("value", str(mode))],
        )

    def anti_flicker_mode(self, session: OkamSession, mode: int) -> None:
        """Set environment/anti-flicker mode (param=3; 0=Auto, 1=50 Hz, 2=60 Hz)."""
        if not 0 <= mode <= 2:
            raise ValueError("anti-flicker mode must be 0..2")
        self.request(
            session, "camera_control.cgi", [("param", "3"), ("value", str(mode))]
        )

    def _image_param(self, session: OkamSession, param: int, value: int, label: str) -> None:
        if not 0 <= value <= 255:
            raise ValueError(f"{label} must be 0..255")
        self.request(
            session,
            "camera_control.cgi",
            [("param", str(param)), ("value", str(value))],
        )

    def brightness(self, session: OkamSession, value: int) -> None:
        """Set image brightness (param=1, 0..255, firmware default 128)."""
        self._image_param(session, 1, value, "brightness")

    def contrast(self, session: OkamSession, value: int) -> None:
        """Set image contrast (param=2, 0..255, firmware default 128)."""
        self._image_param(session, 2, value, "contrast")

    def saturation(self, session: OkamSession, value: int) -> None:
        """Set image saturation (param=8, 0..255, firmware default 128)."""
        self._image_param(session, 8, value, "saturation")

    def reset_image_settings(self, session: OkamSession) -> None:
        """Reset brightness, contrast, saturation, and hue to 128 (param=7).

        The firmware handler ignores the value and applies 128 to all four
        parameters; value=0 is sent because CgiCameraControl requires both
        param and value in the query string.
        """
        self.request(
            session,
            "camera_control.cgi",
            [("param", "7"), ("value", "0")],
        )

    def speaker_volume(self, session: OkamSession, level: int) -> None:
        self.request(session, "camera_control.cgi", [("param", "25"), ("value", str(level))])

    def mic_volume(self, session: OkamSession, level: int) -> None:
        self.request(session, "camera_control.cgi", [("param", "24"), ("value", str(level))])

    def spotlight_brightness(self, session: OkamSession, percent: int) -> None:
        self.request(session, "set_whiteled_value.cgi", [("whiteled", str(percent))])

    def ir_led_brightness_status(self, session: OkamSession) -> str | None:
        """Read IR LED PWM duty percentage (irled_pwm_ctrl.cgi?common=0 -> value)."""
        return self.request(
            session,
            "irled_pwm_ctrl.cgi",
            [("common", "0")],
            expect="value=",
        ).get("value")

    def ir_led_brightness(self, session: OkamSession, percent: int) -> None:
        """Set IR LED PWM duty percentage (irled_pwm_ctrl.cgi, 0..100).

        Firmware checks 0 <= value <= 100 without clamping (0 disables PWM,
        1..100 enables PWM) and echoes `var value=<N>;` without `result=`.
        """
        if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
            raise ValueError("IR LED brightness must be 0..100")
        self.request(
            session,
            "irled_pwm_ctrl.cgi",
            [("common", "1"), ("value", str(percent))],
            expect="value=",
        )

    # -- PTZ (decoder_control) ---------------------------------------------------

    def ptz_move(self, session: OkamSession, direction: str, speed: int = 10,
                 onestep: bool = False) -> None:
        """Move PTZ motor. Note: `onestep` is strictly required by firmware
        (`0x4157f8`); `motor_speed` is sent for compatibility though ZH firmware
        reads speed from SystemParam instead."""
        cmd = {"up": 0, "down": 2, "left": 4, "right": 6}.get(direction)
        if cmd is None:
            raise ValueError(f"invalid direction: {direction}")
        self.request(session, "decoder_control.cgi", [
            ("command", str(cmd)), ("onestep", "1" if onestep else "0"),
            ("motor_speed", str(speed)),
        ], grace=0.05)

    def ptz_stop(self, session: OkamSession, direction: str) -> None:
        cmd = {"up": 1, "down": 3, "left": 5, "right": 7}.get(direction)
        if cmd is None:
            raise ValueError(f"invalid direction: {direction}")
        self.request(session, "decoder_control.cgi",
                     [("command", str(cmd)), ("onestep", "0")], grace=0.05)

    def ptz_center(self, session: OkamSession) -> None:
        self.request(session, "decoder_control.cgi", [("command", "25"), ("onestep", "0")])

    def patrol(self, session: OkamSession, axis: str, on: bool) -> None:
        cmds = {("horizontal", True): 28, ("horizontal", False): 29,
                ("vertical", True): 26, ("vertical", False): 27}
        cmd = cmds.get((axis, bool(on)))
        if cmd is None:
            raise ValueError(f"invalid patrol axis: {axis}")
        self.request(session, "decoder_control.cgi",
                     [("command", str(cmd)), ("onestep", "0")])

    def preset(self, session: OkamSession, action: str, index: int) -> None:
        """action: set | goto | delete - index 1..5.

        set N = 28+2N (30..38), goto N = 29+2N (31..39),
        delete N = 61+N (62..66).
        """
        if not 1 <= index <= 5:
            raise ValueError("preset index must be 1..5")
        if action == "delete":
            cmd = 61 + index
        else:
            base = {"set": 28, "goto": 29}.get(action)
            if base is None:
                raise ValueError(f"invalid preset action: {action}")
            cmd = base + 2 * index
        self.request(session, "decoder_control.cgi",
                     [("command", str(cmd)), ("onestep", "0")])

    def get_guard_preset(self, session: OkamSession) -> int | None:
        """Read default/guard preset slot (get_sensor_preset.cgi?cmd=1 -> presetid).

        Returns 0 when off, 1..16 for a configured slot, or None when the camera
        reports result=-1 or omits a valid presetid.
        """
        vars_ = self.request(
            session,
            "get_sensor_preset.cgi",
            [("cmd", "1")],
            expect="presetid",
        )
        if vars_.get("result") == "-1":
            return None
        raw = vars_.get("presetid")
        if raw is None:
            return None
        try:
            preset_id = int(raw)
        except ValueError:
            return None
        return preset_id if 0 <= preset_id <= 16 else None

    def set_guard_preset(self, session: OkamSession, preset_id: int) -> None:
        """Set default/guard preset slot (set_sensor_preset.cgi, sensorid=255, 0..5).

        0 disables the guard preset; 1..5 selects the corresponding preset slot.
        The return-after-idle delay is fixed in firmware (no timeout parameter).
        """
        if (
            isinstance(preset_id, bool)
            or not isinstance(preset_id, int)
            or not 0 <= preset_id <= 5
        ):
            raise ValueError("guard preset must be an integer 0..5")
        self.request(
            session,
            "set_sensor_preset.cgi",
            [("sensorid", "255"), ("presetid", str(preset_id))],
        )

    def reboot(self, session: OkamSession) -> None:
        """Reboot the camera (RTSP/encoder restart). Destructive-adjacent: expose
        only as a deliberate, clearly-labeled control."""
        self.request(session, "reboot.cgi", [])

    def restore_factory(self, session: OkamSession) -> None:
        """P2P software factory reset (`restore_factory.cgi`, handler `0x43b624`).
        Keeps WiFi and clears owner binding/credentials (note: the separate HTTP
        handler `0x4159d0` wipes WiFi). Destructive: expose only disabled-by-default."""
        self.request(session, "restore_factory.cgi", [])

    def enable_rtsp_onvif(
        self,
        session: OkamSession,
        rtsp_password: str = "888888",
        rtsp_user: str = "admin",
    ) -> None:
        """Unlock local RTSP (10554/10555) and ONVIF (10080) without rebooting.

        Drives the firmware's 3-state DualAuthentication / ExUserSwitch gate in
        set_users.cgi (0 -> 1 via OwnerUser/OwnerPwd, 1 -> 2 via ExUser/ExPwd/
        ExUserSwitch=1, and 2 -> live Onvif & Rtsp Init on the repeat call).
        """
        self.request(
            session,
            "set_users.cgi",
            [("OwnerUser", "admin"), ("OwnerPwd", self.creds.owner_password)],
        )
        ex_params = [
            ("ExUser", rtsp_user),
            ("ExPwd", rtsp_password),
            ("ExUserSwitch", "1"),
        ]
        self.request(session, "set_users.cgi", ex_params)
        self.request(session, "set_users.cgi", ex_params)

    def telnet(self, session: OkamSession, enable: bool) -> None:
        """Enable or disable the camera's temporary telnet daemon (cmd=2101).

        Telnet is not persistent and clears automatically on reboot. Intended
        for local development/debugging only; keep disabled in normal use.
        """
        self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "2101"), ("command", "1" if enable else "2")],
            expect="2101",
        )

    def set_datetime(
        self,
        session: OkamSession,
        unix_timestamp: int,
        tz_offset_seconds: int = 0,
        ntp_enable: bool | None = None,
        ntp_server: str | None = None,
    ) -> None:
        """Set camera clock via set_datetime.cgi (useful when WAN/NTP is blocked).

        `tz_offset_seconds` follows POSIX sign convention (-86400..86400, e.g.
        UTC-3 -> +10800). `unix_timestamp` must be >= 1706500001 (firmware gate).
        """
        params: list[tuple[str, str]] = [
            ("now", str(int(unix_timestamp))),
            ("tz", str(int(tz_offset_seconds))),
        ]
        if ntp_enable is not None:
            params.append(("ntp_enable", "1" if ntp_enable else "0"))
        if ntp_server is not None:
            params.append(("ntp_svr", ntp_server))
        self.request(session, "set_datetime.cgi", params)

    # -- AI ----------------------------------------------------------------------

    def tracking(self, session: OkamSession, enable: bool) -> None:
        self.request(session, "trans_cmd_string.cgi",
                     [("cmd", "2127"), ("command", "0"), ("enable", "1" if enable else "0")])

    def tracking_status(self, session: OkamSession) -> dict[str, str]:
        return self.request(session, "trans_cmd_string.cgi",
                            [("cmd", "2127"), ("command", "1")],
                            expect="enable")

    def hide_led(self, session: OkamSession, hide: bool) -> None:
        """Hide or show the camera's status LED (cmd=2125)."""
        self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "2125"), ("command", "0"), ("hide_led_disable", "1" if hide else "0")],
        )

    def hide_led_status(self, session: OkamSession) -> dict[str, str]:
        return self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "2125"), ("command", "1")],
            expect="hide_led_disable",
        )

    def humanoid_frame(
        self, session: OkamSession, enable: bool, sensitive: int | None = None
    ) -> None:
        """Toggle the on-stream humanoid detection bounding box (cmd=2126).

        When `sensitive` is None, reads `pd_config_status` in the same session
        and includes `sensitive` in the write when present so toggling the
        outline cannot reset the camera's stored sensitivity.
        """
        params: list[tuple[str, str]] = [
            ("cmd", "2126"),
            ("command", "0"),
            ("bHumanoidFrame", "1" if enable else "0"),
        ]
        if sensitive is None:
            current = self.pd_config_status(session)
            current_sens = current.get("sensitive")
            if current_sens is not None and current_sens != "":
                params.append(("sensitive", str(current_sens)))
        else:
            if not 0 <= sensitive <= 3:
                raise ValueError("humanoid sensitivity must be 0..3")
            params.append(("sensitive", str(sensitive)))
        self.request(session, "trans_cmd_string.cgi", params)

    def humanoid_sensitivity(
        self, session: OkamSession, level: int, frame: bool | None = None
    ) -> None:
        """Set person detection sensitivity (cmd=2126, 0..3).

        Includes bHumanoidFrame in the same write so updating sensitivity cannot
        silently clear the detection outline setting. When `frame` is None, the
        current state is read from the camera in the same session first.
        """
        if not 0 <= level <= 3:
            raise ValueError("humanoid sensitivity must be 0..3")
        if frame is None:
            current = self.pd_config_status(session)
            frame_val = "1" if current.get("bHumanoidFrame") == "1" else "0"
        else:
            frame_val = "1" if frame else "0"
        self.request(
            session,
            "trans_cmd_string.cgi",
            [
                ("cmd", "2126"),
                ("command", "0"),
                ("sensitive", str(level)),
                ("bHumanoidFrame", frame_val),
            ],
        )

    def pd_config_status(self, session: OkamSession) -> dict[str, str]:
        return self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "2126"), ("command", "1")],
            expect="bHumanoidFrame",
        )

    def motion_arming(self, session: OkamSession, enable: bool, sensitivity: int = 2) -> None:
        self.request(session, "set_alarm.cgi",
                     [("alarm_audio", "0"), ("motion_armed", "1" if enable else "0"),
                      ("motion_sensitivity", str(sensitivity))])

    # -- push plan & synthetic alarm probe (Owner mode only) -------------------

    def get_push_plan(self, session: OkamSession) -> dict[str, str]:
        """Read motion push schedule via trans_cmd_string cmd=2017&command=11."""
        return self.request(
            session,
            "trans_cmd_string.cgi",
            [("cmd", "2017"), ("command", "11"), ("mark", "212"), ("type", "2")],
            expect="result=",
        )

    def set_push_plan(self, session: OkamSession, enable: int, plan1: int) -> None:
        """Write motion push plan enable + plan1 via cmd=2017&command=2.

        `mark=212` is required by firmware; `enable=5` enables humanoid IVS
        producer + consumer gates on ZH161.8.53.31.
        """
        self.request(
            session,
            "trans_cmd_string.cgi",
            [
                ("cmd", "2017"),
                ("command", "2"),
                ("mark", "212"),
                ("motion_push_plan_enable", str(int(enable))),
                ("motion_push_plan1", str(int(plan1))),
            ],
            expect="result=",
        )

    def trigger_alarm_probe(
        self, session: OkamSession, alarm_type: int = 10, idflag: int = 8103
    ) -> None:
        """Trigger a synthetic push event via camera_control.cgi?param=102.

        `alarm_type=10` emits action=40 (probe) through the camera's push
        worker, verifying /tmp/push.ini delivery without touching IVS state.
        """
        self.request(
            session,
            "camera_control.cgi",
            [
                ("param", "102"),
                ("value", "1"),
                ("idflag", str(int(idflag))),
                ("type", str(int(alarm_type))),
                ("sensor", "0"),
            ],
            expect="result=",
        )

    # -- P2P livestream (channel 1, 0xa815aa55 framing) ----------------------

    def start_livestream(
        self, session: OkamSession, substream: int = 2
    ) -> dict[str, str]:
        """Start channel-1 livestream (`livestream.cgi?streamid=10&substream=<N>&`).

        Enables bounded media capture before sending the request so an immediate
        initial keyframe arriving ahead of the CGI reply is not lost.
        """
        session.set_media_capture(True)
        try:
            return self.request(
                session,
                "livestream.cgi",
                [("streamid", "10"), ("substream", str(int(substream)))],
                expect="result=",
            )
        except Exception:
            session.set_media_capture(False)
            raise

    def stop_livestream(self, session: OkamSession) -> dict[str, str]:
        """Stop channel-1 livestream (`livestream.cgi?streamid=16&substream=0&`)."""
        try:
            return self.request(
                session,
                "livestream.cgi",
                [("streamid", "16"), ("substream", "0")],
                expect="result=",
            )
        finally:
            session.set_media_capture(False)
