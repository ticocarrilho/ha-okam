# O-KAM / EVERSECU (VStarCam ZH-firmware) Local API Reference

Cameras under test:
- EVERSECU dual-lens (fixed + PTZ), `VE680XXXXXXRDIC`, firmware `ZH161.8.53.31`, CPU Ingenic T23-N, classic `PPPP` transport (verified 2026-12-14).
- O-KAM / VeePai camera, firmware `10.201.120.54`, newer `HLP2P` (V4) transport (verified 2026-12-16, including cross-subnet / double-NAT).
- `BW4-Plus` battery camera, firmware `20.121.102.41`, classic `PPPP` transport (narrowly scoped community verification 2026-12-28 across three units: `get_status.cgi` double result header + auth, direct LAN channel-1 `livestream.cgi` media delivery/stop, and empty `snapshot.cgi`; other endpoints remain unverified on this build).

App: O-KAM Pro (`com.okampro.oksmart`). Observations documented through firmware analysis and
behavioral testing for interoperability; no proprietary firmware binaries or copyrighted source
code are distributed. Everything below was verified live against real devices unless marked otherwise.

## Transport

- **P2P control channel (classic `PPPP`)**: UDP. Discovery to port 32108 (`f1 30 00 00` encrypted); camera replies
  from an ephemeral port (17445/31822/21681... - any port works as peer). Frames are XOR-ciphered
  with the static `vstarcam2019` key + substitution table (documented by Brown Fine Security, MIT;
  implementation in `custom_components/okam_local/okam/cipher.py`).
  - **Discovery `f1 41` fingerprint (live-verified 2026-12-24 on `ZH161.8.53.31`, single PPPP camera):**
    the decrypted `f1 41` reply is 24 bytes: 4-byte header `f1 41 00 14` (`0x14` = 20 payload bytes),
    followed by a 4-byte ASCII vendor tag (`VSTJ` on the tested unit), zero padding, a
    device-specific middle field (binary bytes plus ASCII tail), and trailing zeros. The 20-byte
    post-header payload was byte-identical across 11 replies and after a full reboot, and does not
    plainly contain the camera's `vuid` text. The 4-byte vendor tag is present in the reply but is
    deliberately **not** part of the stored fingerprint: the integration fingerprints only the bytes
    after header + vendor tag (`sha256(plain[8:]).hexdigest()[:32]`, 32 lowercase hex chars
    / 128 bits regardless of reply length `16..40` bytes; raw payload bytes are never stored and
    the stored fingerprint is redacted in diagnostics), as
    the vendor tag may vary by vendor or production batch. Directed unicast UDP `32108` from a routed
    subnet returned the `f1 41` reply (broadcast discovery does not cross subnets, and ephemeral-port
    replies can still be dropped by stateful NAT/firewalls). A tested `HLP2P` camera did not answer
    the `PPPP` probe. **Assumed (not live-verified across multiple units):** uniqueness of the
    trailing bytes across distinct PPPP cameras is assumed because only one PPPP camera is
    available; any relationship to the vendor cloud UID is unverified. Do not treat the fingerprint
    as a transport UID or cloud UID.
- **P2P control channel (newer `HLP2P` / V4, live-verified 2026-12-16 on `10.201.120.54`)**: UDP.
  - **Discovery**: cameras broadcast a 17-byte `0x03` LAN beacon on UDP `65530` every 5 s, and also
    answer an active `0x00` discovery probe on UDP `65530` (both LAN broadcast and unicast across
    subnets/NAT) with a 22-byte `0x01` reply whose AES-128-CBC decrypted payload contains the
    camera's 12-byte ASCII transport UID (e.g. `VPTN...`). No cloud lookup is required.
  - **Session & CGI**: client initiates `0x05` handshake to UDP `65530` -> camera replies
    `0x05 <u16 LE dynamic port>` -> client opens session with `0x12` on that port and exchanges
    AES-128-CBC encrypted `0x0d` frames carrying the **exact same CGI layer** as `PPPP`
    (implementation in `custom_components/okam_local/okam/hlp2p.py`). Because both UDP `65530` and
    the dynamic port are client-initiated, `HLP2P` traverses NAT/double-NAT/VPNs without firewall
    rules.
- Control requests are HTTP-in-frames: `f1 d0 <len> d1 00 <seq> 01 0a <...> <GET /....cgi?...>`.
  CGI responses may fragment across multiple frames and are duplicated 2-7x; match by content, not order.
- Media/keepalive frame types seen: `f1 41` (discovery ack), `f1 42/f1 43` (channel ready),
  `f1 e0` (alive), `f1 d1` (frame ack).
- **CGI auth**: `loginuse=admin&loginpas=<owner_password>&user=admin&pwd=888888&userId=<uid>&`
  - `pwd=888888` (device P2P password) is REQUIRED for motor CGIs; with the owner password in
  `pwd`, motor commands return generic `ok` but do nothing. `vuid` field is optional.
- `eye4_authentication.cgi?loginAccount=<uid>&loginToken=<token>` unlocks the full session;
  `result= 0; eye4_auth=1;` on success. **Required** once `DualAuthentication=2` (`ExUserSwitch=1`)
  is active - otherwise privileged CGIs (`trans_cmd_string.cgi`, `get_rtsp.cgi`, `get_onvif.cgi`)
  return `result=-2` (live-verified 2026-12-14 on `ZH161.8.53.31`). Also verified succeeding on
  `BW4-Plus` `20.121.102.41` alongside cloud-derived `security` + `doubleCheck` password
  authentication (live-verified 2026-12-28 across three units).
- **`livestream.cgi` direct LAN channel-1 media delivery (`BW4-Plus` `20.121.102.41`, live-verified 2026-12-28 across three units)**:
  - Over direct LAN classic `PPPP`, `livestream.cgi?streamid=10&substream=2&` delivers channel-1
    (`d1 01`) `0xa815aa55`-framed media packets in both app-open and motion-wake runs (no relay
    required on direct LAN), with zero dropped frames observed.
  - Observed `frame_type` (`hdr+0x04`) sequence on `20.121.102.41`: first media frame `0x00`,
    followed by `0x01` frames (recorded strictly as observed on this firmware; do not generalize
    to other `20.x` builds).
  - `livestream.cgi?streamid=16&substream=0&` cleanly stops channel-1 media delivery.
  - `substream=2` vs other substream selection semantics, codec/`ffmpeg` decode details,
    Home Assistant live-view playback, audio downlink (`audiostream.cgi`), and `HLP2P` non-zero
    channel framing remain unverified in
    [research/audio-and-talkback.md](research/audio-and-talkback.md) and
    [research/firmware-and-hardware.md](research/firmware-and-hardware.md).
- **QR WiFi provisioning (live-verified 2026-12-15 on `ZH161.8.53.31`)**:
  In add-mode (factory-reset or unpaired, requires `/system/param/vuid.ini`), `parseQrcodeWifiInfoCjson` parses a plain JSON string (no base64/XOR; all values must be JSON strings):
  - **Cloud-free "Old App" format (`type=1`, `flag=0xf`)**: `{"BS":"","RS":"<SSID>","P":"<PASSWORD>","U":"<user_id>"}` - keeps `area=0` (offset `3986`), which **skips** the vendor cloud AppBind call and the 120-second `BindTimeoutCheckPth` WiFi-wipe timer. Camera chimes, says "Wireless connected", and stays unbound on the LAN ready for local adoption.
  - **Multi-camera payload reuse (live-verified 2026-12-24):** showing one cloud-free `"RS"` QR payload (reusing the same `"U"` value) to multiple cameras connected each camera to WiFi without the app; end-to-end Home Assistant multi-camera QR pairing sessions remain experimental and unverified on a multi-camera HA setup.
  - **"New App" format (`type=2`, `flag=0xf`)**: `{"BS":"","S":"<SSID>","P":"<PASSWORD>","U":"<user_id>","A":"3"}` - sets `area=3`, triggers cloud AppBind report + 120-second `BindTimeoutCheckPth` countdown that wipes WiFi/password if the vendor cloud does not finish binding.
  - `BS` accepts 12 hex chars (formatted to `aa:bb:cc:dd:ee:ff`) or `""` (empty string still sets the required `0x1` bit).
- **ONVIF / RTSP unlock (`set_users.cgi` `DualAuthentication` / `ExUserSwitch` gate, live-verified 2026-12-14 on `ZH161.8.53.31`)**:
  After a factory reset, `system.ini` offsets `0xf8e` (`DualAuthentication` state) and `0xf8f` (`ExUserSwitch`) are `0`, so RTSP (`10554`/`10555`) and ONVIF (`10080`) do not start even if `set_onvif.cgi?onvifenable=1` is called. Unlocking them requires a 3-step `set_users.cgi` sequence (starts RTSP + ONVIF live without rebooting):
  1. `set_users.cgi?OwnerUser=admin&OwnerPwd=<owner_password>` -> transitions state `0 -> 1` (`DualAuthentication=1`).
  2. `set_users.cgi?ExUser=admin&ExPwd=<rtsp_password>&ExUserSwitch=1` -> sets `WebUser`/`WebPwd`, transitions state `1 -> 2`, sets `ExUserSwitch=1`.
  3. Repeat `set_users.cgi?ExUser=admin&ExPwd=<rtsp_password>&ExUserSwitch=1` in state `2` -> triggers `Onvif & Rtsp Init` immediately (`DualAuthentication=2`, opens TCP `10554`, `10555`, `10080`, and sets `ExUserSwitch=1` in `get_status.cgi`).
- **Stock-app coexistence (`ExUser` code `254`, live-verified 2026-12-15 on `ZH161.8.53.31`)**:
  When paired to the O-KAM Pro app with **Device Settings -> Plaintext password settings -> Enable clear text password** turned on, the app sets `DualAuthentication=2` and `ExPwd=<plaintext_password>`. Sending `loginuse=admin&loginpas=<ExPwd>` with **empty/omitted `userId`** authenticates as `ExUser` (code `254`), unlocking `get_status.cgi`, RTSP (`10554`/`10555`), and ONVIF (`10080`) without removing the stock app. Privileged CGIs (`trans_cmd_string.cgi`, `camera_control.cgi`, `get_camera_params.cgi`, `get_wifi_scan_result.cgi`) still require Owner (`255`) + `eye4_authentication.cgi` and return `result=-2` for `ExUser`.
- **ONVIF**: serves on **TCP 10080**
  (`hsoap/2.8`): device/media/ptz/event/image services under `/onvif/*_service(s)`.
  Auth = WS-UsernameToken Digest, user `admin`, password = `WebPwd` (`ExPwd`).
- **RTSP**: port 10554 = PTZ lens, port **10555** = fixed lens; `/tcp/av0_0` (main) and
  `/tcp/av0_1` (sub). Digest auth, realm `RTSPD`, user `admin`, password = `WebPwd` (`ExPwd`).
- **Local NVR command channel (TCP `9001`, live-verified 2026-12-17 on both `ZH161.8.53.31` and `10.201.120.54`)**:
  - 20-byte little-endian header: `<IIIII` (`magic=0x5a6b7c8d`, `cmd`, `payload_len`, `ssrc`, `zlib.crc32(hdr[:16])`).
  - Login `cmd=0x1000` XOR-encrypted with static 16-byte key (`462ae3bb62a646e1c5f4b6a1f96f6eaa`), payload `{"key":0,"user":"admin","passwd":"123456"}`, returns `{"key":<int>}`.
  - Post-login payloads use a 16-byte repeating XOR key derived as `MD5("tVsipKer(c:%08x.s:%08x)" % (0, key))`.
  - `cmd=0x2017` (`get_osd`) returns `{"alias":"","DateEnable":1,"NameEnable":0,"eDatePos":0,"eNamePos":3}`; `cmd=0x2018` (`set_osd`) updates live H.264 OSD overlay text, visibility, and corner positions on all lenses immediately without reboot (`alias` is string; `NameEnable`/`DateEnable`/`eNamePos`/`eDatePos` must be JSON integers). Firmware analysis (2026-12-18) also shows the same values accepted nested as `{"osdConfig":{"dateEnable":<int>,"weekEnable":<int>,"datePos":<int>,"nameEnable":<int>,"namePos":<int>,"nameAlias":"<str>"}}`, while `get_osd` emits the flat form. Values above `3` take the default corner arm instead of being rejected.
  - `cmd=0x1011` (`get_status`) returns `{"bTalk":0,"bPtzReset":0,"bPtzTour":0}`.
  - Corner indexes are not portable across units (observed live 2026-12-17: index `1` is top-left on `ZH161.8.53.31` but bottom-right on `10.201.120.54`). Firmware analysis of both encoder binaries (2026-12-18) found the same OSD renderer in both: there is no enum-to-region table, the index selects a `switch` arm, and the arm then picks a resolution-code table driven by runtime sensor/resolution state. So the mismatch is runtime state, not a different enum order. Do not assume a fixed corner per index. Index `4` always takes the default arm and is closest to stable. Indexes `0` and `2` share one code path. Setting `datePos` equal to `namePos` is refused.
- Telnet backdoor: `trans_cmd_string.cgi?cmd=2101&command=1` enables (until reboot),
  login `vstarcam2017`/`20170912` = root. `command=2` disables. Port 23.
  See [Firmware dump guide](../firmware-dump.md) to dump your camera firmware.
- Unknown CGI → `var cgi="not support"`. Unknown trans_cmd cmd → bare `var cmd=<N>;` echo.

## Credentials lifecycle

- Pairing (app add-device) writes `/system/param/{token.ini,userid.ini,DevResetTokenBak.ini}`
  ONCE. Re-pair rotates `loginpas` (owner password) and mints a new `login_token`. No periodic
  refresh observed. Alarm-push token (token.ini) has deadline ≈2028.
- Factory reset: P2P `restore_factory.cgi` (`0x43b624`) keeps WiFi, answers P2P, and returns
  `result=-1/-3; vuid=<uid>` until re-paired. Note: the separate HTTP `cgicontrol.c` handler
  (`0x4159d0`) explicitly deletes `network.ini` and wipes WiFi.
- Query strings must end with a trailing `&` (firmware parser `0x432fcc`, used by
  `set_ipc_binding_info.cgi`, fails with `"not find &"` otherwise).
- `set_ipc_binding_info.cgi` (`CgiSetIpcBindingInfo` @ `0x43dce4-0x43dd7c`): sent as the `binding_body` query key (JSON body with keys `authkey`, `security`, `A`, `D`, plus optional `U`/`name`); requires all 4 keys (`authkey`, `security`, `A`, `D`) to be present - omitting `security` fails. However, `0x4ffaac` copies `security` without validating its value, so hardcoding `"0" * 32` is safe and required. Note also that `0x43de68` only parses `"U"` when `atoi(D) > 0`.

## decoder_control.cgi (PTZ) - `?command=<N>&onestep=<0|1>&`

Verified on `ZH161.8.53.31` (2026-12-14 baseline; individual items note newer dates below).

| N | action | N | action |
|---|---|---|---|
| 0/1 | up / stop-up | 4/5 | left / stop-left |
| 2/3 | down / stop-down | 6/7 | right / stop-right |
| 22/23 | guard cruise on/off | 25 | calibrate/center |
| 26/27 | vertical patrol on/off | 28/29 | horizontal patrol on/off |
| 30/31 | preset 1 set/goto | 32/33 ... 38/39 | presets 2-5 set/goto (firmware supports 16 slots: `30..61`) |
| 62-66 | delete presets 1-5 (`62..77` for 16 slots) | | |

- Static-only motor command `84` (unverified live) is tracked in [research/control-and-params.md](research/control-and-params.md).

- `onestep` is strictly required by `CgiDecoderControl` (`0x4157f8`); omitting it silently skips
  `SendMotoCmd` while returning `ok`. `onestep=0`: continuous until stop; `onestep=1`: single step.
- `motor_speed` is ignored by `CgiDecoderControl` (`0x4157f8`); `decoder_control` `command=101..105`
  do not exist (`SendMotoCmd` maxes out at 77). `camera_control.cgi?param=100` writes and reads
  back `speed` in `get_camera_params.cgi`, but live physical testing (2026-12-16, `speed=1` vs
  `speed=10`) showed no visible change in manual pan/tilt speed. Travel: `H_Motor_step=6800`,
  `V_Motor_step=2252` (from `get_misc.cgi`).
- Default / guard preset:
  - Readback (live-verified on `ZH161.8.53.31`, 2026-12-23, including readback after the live
    write below):
    `get_sensor_preset.cgi?cmd=1&` returns the P2P wrapper prefix `result= 0;\r\n` followed by
    `var cmd=1;\r\n`, `var sensorid=<uninitialized>;\r\n` (observed as `0` on this probe from
    uninitialized stack word `32(s8)` in handler `0x6338e4`), and `var presetid=<N>;\r\n` (from
    `0xc51c14+28`, `0` = off). Missing `cmd` or `cmd!=1` appends `var result=-1;\r\n`.
    `get_status.cgi` (`0x4288e0` via getter `0x6336ac`) also emits the same slot value as
    `watch_preset`, so the integration reads `watch_preset` from `get_status.cgi` directly and
    falls back to `get_sensor_preset.cgi?cmd=1&` only if `watch_preset` is absent on a PTZ camera.
  - Write (live-verified on `ZH161.8.53.31`, 2026-12-23; handler details from static analysis
    of `0x633bac` and `P2pCgiParamFunction` `0x45b424`): `set_sensor_preset.cgi?sensorid=255&presetid=<1-5|0=off>&` accepts `sensorid` `255` or
    `254` and `presetid` `0..16` (otherwise appends `var result=-1;\r\n`), writes `0xc51c14+28`,
    and saves the 128-byte struct to `/system/param/sensor.ini` (`0x632684`). The integration UI
    exposes `0` (off) and `1..5` to match the 5 exposed preset slots. No timeout parameter exists;
    handler `0x633bac` emits 0 bytes on success, leaving the P2P wrapper's `result= 0;\r\n`
    prefix as the full response. Under `DualAuthentication=2`, `P2pCgiParamFunction` (`0x45b578`)
    blocks both `get_sensor_preset.cgi` and `set_sensor_preset.cgi` with `result=-2` for `ExUser`
    (`254`), so owner auth is required. Deleting a preset (`0x632728`) clears `0xc51c14+28` to
    `0` if it matches the deleted slot (`1..15`). Live write confirmed 2026-12-23: selecting a
    preset as the default in Home Assistant persisted it in the guard slot (read back as
    `watch_preset=1` for Preset 1) and the camera physically returned to that preset after
    being moved away and left idle (see below).
  - Return-after-idle behavior (physical return live-verified on `ZH161.8.53.31`, 2026-12-23:
    with a preset saved and selected as the default, moving the camera away and leaving it idle
    made it drive back to the chosen preset on its own; the exact delay was not timed in that
    test. Timing, counters, and deferral conditions below are from static analysis of
    `alarmTiming`, `checkPtzFreeTime`, and `gotoWatchPreset` in `sensorManage.c`): the
    `sleep(1)` loop
    (`0x63319c`) increments idle counter `40(s8)` when the motor is idle and privacy mode is off
    (resetting it to `0` at `0x63367c` otherwise) and triggers when `slti v0, v0, 30` fails
    (`0x633420`, fixed 31-second idle check). Return is deferred by `checkPtzFreeTime` (`0x6328e0`)
    while the motor is moving, HTTP/JPEG streaming is active, person or zoom tracking is active,
    or a P2P live video viewer (`P2pLiveStream`) is connected within `121` seconds of the last PTZ
    command (`0x510cd0`); a post-boot motor countdown (`0x418370 > 0`) also defers return. When
    tracking `enable` (`sysparam+3811`) is on, `g_moto_run_num >= 31`, `>= 43200` s (12 h) have
    elapsed, and no P2P clients are connected, it runs `GpioMotoGoto0` recalibration before
    calling `gotoWatchPreset` (`0x632b10`). `gotoWatchPreset` skips moving if the target slot is
    not saved (`watchPreset %d not used`) or the camera is already at that position. This is
    separate from guard cruise (`decoder_control.cgi` commands `22`/`23`). Note: the mobile app
    UI describes a 1-minute return delay, whereas this firmware build hardcodes the 30/31-second
    idle counter (and 121-second P2P live-viewer hold).
  - Full slot read (`cmd=2161`): unverified / echo-only; see [research/control-and-params.md](research/control-and-params.md).

## camera_control.cgi - `?param=<P>&value=<V>&`

| P | meaning | values |
|---|---|---|
| 1 | brightness | `0`-`255`, default `128` (readback `vbright`, verified 2026-12-22 on `ZH161.8.53.31`) |
| 2 | contrast | `0`-`255`, default `128` (readback `vcontrast`, verified 2026-12-22 on `ZH161.8.53.31`) |
| 3 | anti-flicker / environment mode | `0` Auto, `1` 50 Hz, `2` 60 Hz (readback `mode`, verified 2026-12-22 on `ZH161.8.53.31`, visual flicker check) |
| 5 | flip / mirror | `0` normal, `1` vertical flip, `2` horizontal mirror, `3` both (readback `flip`, verified 2026-12-16) |
| 8 | saturation | `0`-`255`, default `128` (readback `vsaturation`, verified 2026-12-22 on `ZH161.8.53.31`) |
| 10 | OSD timestamp | `0` off, `1` on (readback `OSDEnable`, verified 2026-12-16) |
| 14 | IR-cut / day-night mode | `0` day (IR off), `1` auto, `2` night (IR on) (readback `ircut`, verified 2026-12-21 on `ZH161.8.53.31`) |
| 24 / 25 | mic / speaker volume | 0-31 (readback `involume`/`outvolume`) |
| 33 | night mode | 0 B&W, 1 full-color, 2 smart (readback `night_vision_mode`) |
| 34 | OSD date format | `0` `%Y-%m-%d`, `1` `%m-%d-%Y`, `2` `%d-%m-%Y` (no HTTP/CGI readback; `value=1` visually verified 2026-12-22 on `ZH161.8.53.31` rendering `12-22-2026`, confirming CGI order over the P2P JSON `0x1004` swap; `0` and `2` from firmware `strftime` table, see [research/control-and-params.md](research/control-and-params.md)) |

Stream params through this CGI are inert on `ZH161.8.53.31` (live-verified 2026-12): `param=13` (main bitrate, intent clamp `[128,4096]`, intended encoder value `value * 4/3`, so `2048` would be `2730` kbps), `param=12` (sub-stream FPS, intent clamp `[5,30]`), and the sibling stream params (`6`, `17`, `19`, `20`, `21`, `22`, `23`) return generic `ok` but produce no live encoder change and no persist (`system.ini` stayed byte-identical). Channel is always `0` for this CGI. The cause is an open item in [research/control-and-params.md](research/control-and-params.md#stream-param-inertness): a generic `ok` here is not proof the command ran. Send at most one `camera_control.cgi` change at a time. A second change sent while the first is still pending can be silently dropped after a 3 s wait (`wait last cmd do` in the camera log).

## trans_cmd_string.cgi - `?cmd=<N>&command=<C>&...`

- **2109**: `command=0&light=<0|1>` spotlight, `&siren=<0|1>` siren (auto-off ~10 s),
  `&alarmLed=<0|1>`; `command=2` read → `lightStatus/sirenStatus/alarmLedStatus`.
- **2125** (verified 2026-12-16): `command=0&hide_led_disable=<0|1>` status LED hide/show; `command=1` read -> `hide_led_disable`.
- **2126** (verified 2026-12-16): `command=0&bHumanoidFrame=<0|1>&sensitive=<N>` humanoid detection box & sensitivity; `command=1` read -> `sensitive, bHumanoidFrame`.
- **2127**: `command=0&enable=<0|1>` humanoid tracking; `command=1` read → `enable, track_status`.
- **4109** (verified 2026-12-22 on `ZH161.8.53.31`, readback + visual check): `command=0` read -> `osd_12h_mode` (`0` = 24-hour `%H:%M:%S`, `1` = 12-hour `%I:%M:%S %p`); `command=1&osd_12h_mode=<0|1>` write and echo. Verified read `0` -> write `1` -> readback `1`, overlay changed to 12-hour with AM/PM (`03:02:23 PM`). Always send `0` or `1` (see [research/control-and-params.md](research/control-and-params.md) for the `weekEnable` quirk).
- **2017** (write and readback keys verified on `ZH161.8.53.31` 2026-12-19): `command=2&mark=212&motion_push_plan_enable=5&motion_push_plan1=2144989184&` latches humanoid push enable (`0x05`) and all-day schedule (`0x7fd9f000`, 00:00-23:59 all 7 days) into `/system/param/timingPlanInfo.ini` (bytes `100..103` and `116..119`). `mark=` presence is required (not compared against `212` in that handler). On `ZH161.8.53.31`, `enable=5` produced a natural humanoid event (~68s into a single 120s armed walk-in window), while `enable=6` was silent across 150s + 120s armed windows. Readback `command=11&mark=212&type=2&` returns `motion_push_enable` (live readback key) and `motion_push_plan1`; the write side remains `motion_push_plan_enable`. Stock-app stomp behavior remains open in [research/alarms-and-recording.md](research/alarms-and-recording.md).
- **2101** (live-verified on `10.201.120.54` 2026-12-16; see [research/firmware-and-hardware.md](research/firmware-and-hardware.md)): `command=1/2` telnet enable/disable (reboot clears; `\x00`-prefix response observation and `10.201.120.54` extra checks tracked in research).
- Unverified / echo-only `trans_cmd_string.cgi` commands (`2161`, `2108`, `2123`, `2135`, `2204`, `4100`, `4101`, `2400`, `2401`, `2106`, `2134`) are tracked in [research/control-and-params.md](research/control-and-params.md).

## camera_control.cgi synthetic push probe & `/tmp/push.ini` multipart shapes (verified on `ZH161.8.53.31` 2026-12-18/19)

- **Override file:** `/tmp/push.ini` (volatile tmpfs, cleared on reboot) containing `http://<host>:<port>\n` (plain ASCII, single LF, post-chop `11..127` chars / raw `12..128`) redirects the camera's push worker to the LAN receiver; without it, uploads go to the vendor cloud. Guarded telnet install (sha256-verified, port 23 closed afterward), probe delivery, and natural `action=41` reception were re-verified on `ZH161.8.53.31` on 2026-12-19.
- **Natural `action=41` and `motion_armed` observation (2026-12-21, `ZH161.8.53.31`):** natural `action=41` remained silent while `motion_armed=0`, then fired 7 s after setting `motion_armed=1` (with `alarm_audio=0` and `enable=5` latched). See [research/alarms-and-recording.md](research/alarms-and-recording.md) for the open controlled re-test.
- **Synthetic probe:** `camera_control.cgi?param=102&value=1&idflag=8103&type=10&sensor=0&` enqueues a synthetic push upload (`action=40`, measured `+1.47s` on a plain-HTTP receiver answering `100 Continue`). Bypasses the IVS `enable==5` producer gate, so it tests transport only (not natural motion).
- **Synthetic humanoid trigger:** `set_debug_alarm.cgi?type=2&` (verified 2026-12-19 with `enable=5` latched) produced `action=41` + JPEG (`6,749 B` file part, ~1s).
- **Dual multipart POST shapes** (same binary; switched by `IsNvrClient()`):
  - **Cloud arm (`IsNvrClient()==0`, observed 2026-12-19):** `POST / HTTP/1.1` with `Expect: 100-continue`, `notice` JSON part (`{"type":"10","action":"40"|"41",...}`), `file` part (raw JPEG `FF D8` mislabeled `Content-Type: application/gzip`), and HTTP `token:`/`master:` headers (cloud token - **never log raw headers**).
  - **NVR arm (`IsNvrClient()==1`, observed 2026-12-18):** `POST / HTTP/1.1` with `Expect: 100-continue`, form parts `x:type`, `x:action`, `x:date`, `x:timeMS`, `x:channel`, `x:payload` (`{"guard_device": "1"}`), `x:file_id`, `key`, `token`, and `file` part (raw JPEG `FF D8` mislabeled `application/gzip`); no HTTP `token:`/`master:` headers.
- See [research/alarms-and-recording.md](research/alarms-and-recording.md) for static constraints (`sp+0x16b0` pre-check, zero TLS, `ExUser` block, latency/lockout, TCP 9002 notes, and open live tests).

## set_alarm.cgi (motion arming)

`set_alarm.cgi?motion_armed=<0|1>&motion_sensitivity=<level>` - readback via get_params
(`alarm_motion_armed`, `alarm_motion_sensitivity`). Foscam-style extras documented by vendor.

**`get_status.cgi` omits `alarm_motion_armed` (live-verified on `ZH161.8.53.31`, 2026-12-21).**

- `get_status.cgi` emits only `alarm_status` and `support_motionArea` (never `alarm_motion_armed`).
- Reading back `alarm_motion_armed` therefore requires `get_params.cgi` (extract only `alarm_motion_armed` and discard all other keys because `get_params.cgi` also returns `wpa_psk` and `WebPwd`).

**No pollable alarm/motion state readback on `ZH161.8.53.31` (live-verified 2026-12-18).**

- All `alarm_*` keys in `get_params.cgi` are config only. Under real motion, only `alarm_motion_armed` changed, and only because it was set by the test itself. Sensitivity and the other keys did not move.
- `get_alarmlog.cgi` stayed at the empty 30-byte `log_text=""` body through an armed window with real motion in frame. Do not present polling or diffing this log as a motion signal.
- `alarm_status` did not appear in `qrcode_str.cgi` over P2P in either armed or disarmed state. Firmware analysis also derives that key from arming config, not from live detection. Do not build a sensor on it.
- A camera-native motion/humanoid binary sensor is not implementable on this firmware from these polling endpoints. For the `/tmp/push.ini` push-override path, see the section above and [research/alarms-and-recording.md](research/alarms-and-recording.md).

## Other endpoints verified live

Verified on `ZH161.8.53.31` (2026-12-14 baseline unless an item specifies another date or firmware build, such as `BW4-Plus` `20.121.102.41` on 2026-12-28).

- `get_status.cgi` - full device status (incl. `app_version`, e.g. `ZH161.8.53.31`, `haveMotor`, `support_mutil_sensor_stream`,
  `current_users/max_support_users` (max 4), `preset_value` bitmask, `watch_preset`).
  - On `BW4-Plus` `20.121.102.41` (live-verified 2026-12-28 across three units), `get_status.cgi`
    returns `result= 0;` followed by `var result="ok";` (so keep-last parsers observe
    `result="ok"` rather than `"0"`), and authenticates with the cloud-derived `security` +
    `doubleCheck` password candidate.
- `get_camera_params.cgi` - imaging/encoder params + `ircut`, `involume/outvolume`,
  `night_vision_mode`, `OSDEnable`, `speed` (PTZ speed), `cameratype=3`.
- `get_params.cgi` - FULL config dump (network, wifi incl. `wifi_ssid` and `wifi_wpa_psk` / `wpa_psk` - never expose passwords, alarm config, `WebPwd`,
  users, `rtsp_auth_enable`, `port=10935` (web UI port - closed on this unit)). `wifi_ssid` presence verified 2026-12-22 on `ZH161.8.53.31`.
- `get_misc.cgi` - PTZ internals: patrol rates, soft limits, `H/V_Motor_step`.
- `set_datetime.cgi?now=<unix>&tz=<posix_offset>&ntp_enable=0&` (verified 2026-12-16) - sets
  camera clock and timezone; `ntp_enable=0` is required so the camera's NTP client does not
  immediately overwrite `now` via its built-in fallback NTP pool. Firmware note (`DateNtpThread` @ `0x4f6268`): when `ntp_enable=1`, the camera tries `time.nuri.net` -> `time.windows.com` -> `ntp.eye4.cn` -> `ntp2.eye4.cn` -> and only tries `ntp_svr` last; `ntp_enable=0` persists across reboots (`CgiSave`) and short-circuits `NtpGetTime` (`0x4f6040`).
- `get_whiteled_value.cgi` / `set_whiteled_value.cgi?whiteled=<0-100>` - spotlight brightness.
- `irled_pwm_ctrl.cgi` (verified 2026-12-22 on `ZH161.8.53.31`, visual night check: slider `0`/`50`/`100` changed IR illumination as expected) - IR LED PWM duty percentage (`sysparam+0xefc`, persisted). `common=0` reads `var value=%d;` (no `result=` token); `common=1&value=<0..100>` writes and echoes `var value=%d;` (no `result=` token). Values outside `0..100` are ignored without clamping (static details in [research/control-and-params.md](research/control-and-params.md)).
- `get_rtsp.cgi`, `get_onvif.cgi` / `set_onvif.cgi?onvifenable=<0|1>`, `get_pnp_server.cgi`,
  `get_record.cgi`, `get_alarmlog.cgi`, `get_log.cgi`, `get_wifi_scan_result.cgi` (AP list+RSSI;
  verified 2026-12-22 on `ZH161.8.53.31`: returns `ap_number=0` with empty arrays and no `ap_rssi`
  until `wifi_scan.cgi` is called once; after `wifi_scan.cgi`, whose own response already contains
  the populated body, returns `ap_number=1`, `ap_ssid[0]`, `ap_mac[0]`, `ap_dbm0[0]`, `ap_dbm1[0]`,
  and `ap_rssi[0]`, e.g. `-53`), `wifi_scan.cgi` (triggers scan and populates cache, verified
  2026-12-22 on `ZH161.8.53.31`),
  `get_apwifi.cgi` (AP-fallback hotspot config, 192.168.168.1/24), `check_user.cgi`,
  `web_get_alarm_voice.cgi` (custom alarm voice slot), `set_test_audio.cgi?audioType=<N>`
  (verified 2026-12-16: `0`="reset succeeded" prompt only, `1`/`2`="use app to configure wifi",
  `3`="wireless connection succeeded", `4`="network connection failed", `5`-`7`=silent,
  `100`=loud siren/test audio, did not stop within 5 s before manual power-off), `callstatus.cgi`, `qrcode_str.cgi`,
  `moto_step_correct.cgi`.
- `set_wifi.cgi` (WPA2-PSK AES association live-verified on `ZH161.8.53.31`, 2026-12-23): with all stored integer keys sent explicitly (`poweronen=0`, `enable=1`, `wps_enable=0`, `ssid`, `wpa_psk`, `mode=0`, `channel=0`, `encrypt=0`, `authtype=4`, `keyformat=0`, `defkey=0`), the camera associated onto the target router, obtained a DHCP lease, played the connected voice prompt, and answered ICMP and TCP (`10554`/`10555`/`10080`). Cross-subnet PPPP rediscovery (`UDP 32108`) received no reply (no post-move P2P readback; cause not yet isolated between inter-subnet NAT/firewall and UDP filtering); same-subnet HA auto-rediscovery end-to-end, `authtype=2/3/5`, open-network (`wpa_psk=""`) reconnect, and `enable=0` remain unverified in [research/provisioning-wifi-auth.md](research/provisioning-wifi-auth.md).
- **Broken/fake (advertised, non-functional)**: ONVIF RelativeMove (200 OK, no motion),
  AbsoluteMove, GetStatus position (always 0.0/0.0); ONVIF zoom spaces. `snapshot.cgi` is not in
  the P2P tunnel on `ZH161.8.53.31`, and on `BW4-Plus` `20.121.102.41` returned empty (`0` bytes,
  no JPEG) over P2P in both app-open and motion-wake runs (live-verified 2026-12-28 across three
  units); ONVIF GetSnapshotUri returns a stale ephemeral port.
- **Deliberately NOT probed**: `set_formatsd`, `into_factory_mode`, `restore_factory`,
  `upgrade_firmware`, `set_users`, `set_network`, `set_wifi` (`enable=0`), `set_ipc_binding_info` (used in adoption; not probed ad-hoc),
  `record_fastplay` (known to deafen the tunnel).

## Device internals (via telnet root)

- Main app: `/system/system/bin/encoder` (5.2 MB). 77 CGI endpoints compiled in (full list
  extracted). `libOnvif.so` present; ONVIF start gated by `onvifenable` (+HwCfg strings).
- Config: `/system/param/` - `token.ini` (push token, deadline ≈2028), `userid.ini`,
  `P2pString.ini` (contains `vstarcam2019` cipher key), `network.ini` (wifi creds + AP fallback),
  `mqtt_host.ini` (`mqtt-gateway.eye4cloud.com:8883`), `guard_report_h001.ini` (Qiniu alarm-photo
  upload config), `system.ini`, `motionPlanInfo.ini`, `timingPlanInfo.ini`.
- Flash: 8 MB SPI NOR - mtd0 boot, mtd1 kernel, mtd2 root, mtd3 system, mtd4 www, mtd5 param,
  mtd6 all. Backup via `dd if=/dev/mtdN | base64` over telnet; telnet stream stalls ~4 MB per
  write - use ≤512 KB chunks.

## Cloud dependencies (all severable for LAN-only operation)

`*.eye4.cn` / `eye4cloud.com` (vuid lookup, API, MQTT push, alarm photos→Qiniu, veepai logs).
None are needed for: RTSP video, P2P control (PTZ/lights/siren/AI), ONVIF, local auth.
Lost with WAN blocked: remote access, app push notifications, cloud alarm snapshots.
