"""Typed command wrappers over the session.

Most methods map to live-verified CGI calls (docs/protocol/cgi-reference.md);
person sensitivity direction remains awaiting live verification
(docs/protocol/research/control-and-params.md).
PTZ methods are fire-and-verify via acks; motor commands require the device
password in the `pwd` field (Credentials.device_password), not the owner password.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .session import Credentials, OkamSession, parse_vars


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
