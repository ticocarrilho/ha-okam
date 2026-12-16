# Open protocol research (unverified / work in progress)

This file is the **contributor and developer scratchpad** for firmware disassembly notes,
unverified CGI parameters, and open protocol questions.

- **Do not treat items here as confirmed behavior.** Everything in this file is unverified
  against live hardware unless explicitly noted.
- Once an item is executed and confirmed on a real camera, move it to
  [`cgi-reference.md`](cgi-reference.md) with the firmware version and date (see `AGENTS.md` rule 4).
- User-facing planned features belong in the roadmap table in [`README.md`](../../README.md).

## 1. Alarm event delivery (blocks: camera-native motion/humanoid binary_sensor)

Motion arming works locally (`set_alarm.cgi`), zones are full-frame, speaker full - but waving
produced no on-device alarm audio and no event frames on the P2P control channel or media channel
(session had video open, armed). Static disassembly of `encoder` (`ZH161.8.53.31`) confirms:
- No local P2P frame type carries motion or humanoid events; detection pushes only via MQTT/HTTP
  to `mqtt-gateway.eye4cloud.com:8883`.
- **Possible local MQTT unblock (`set_mqtt_iot_cfg.cgi` @ `0x445a50`, disassembled, unverified live)**:
  accepts `enable`, `mqttUrl`, `port`, `hbTime`, writes `/system/param/MqttIotCfg.ini`, and
  restarts the camera's MQTT client (`Host %s, Port %d, UseTLS %d`). Pointing `mqttUrl` at a local
  LAN broker (e.g. HA Mosquitto on port `1883`) and arming motion is the next live experiment to
  capture motion/person publish topics locally (TLS toggle behavior still unverified).
- In `libOnvif.so`, `CreatePullPointSubscription` is not compiled in at all (0 occurrences), and
  `GetEventProperties` returns a static topic set (`tns1:RuleEngine/CellMotionDetector/Motion`).
  `wsnt:Notify` templates exist (`0x1eec8`/`0x1f168`), but there is no subscription endpoint to
  attach to.

## 2. Clock sync (`set_datetime.cgi`)

Parameters extracted from firmware (`encoder` `0x438154-0x438300`): `now` (Unix timestamp `>= 1706500001`),
`tz` (POSIX offset seconds `-86400..86400`), optional `ntp_enable`, `ntp_svr`. Implemented in
`okam/commands.py` (`set_datetime`) and exposed as the **Sync clock** button, awaiting live
verification on hardware in Full Local mode before moving to `cgi-reference.md`.

## 3. AP-mode & BLE provisioning (alternatives to QR)

- **AP mode (`IPC-<serial>`, `192.168.168.1/24`)**: Disassembly confirms `hostapd` on `ap0` +
  `udhcpd` (pool `192.168.168.2-100`), AP web/CGI server on **port 81** (`0x5358a4`), and
  `set_apwifi.cgi` (`0x43c220`) accepting `apwifi_ssid`, `apwifi_key`, `apwifi_encrypt`,
  `apwifi_ipaddr`, `apwifi_mask`, `apwifi_startip`, `apwifi_endip`. Whether AP-mode onboarding
  leaves the `AppBind` gate (`0xbfa854`) at `area=0` (cloud-free) is still unverified; needs live
  or PCAP verification.
- **BLE provisioning (`nimbleapp.c`, `bleConfigStart` @ `0x4ad494`, GATT write @ `0x592e24`)**:
  Advertises `IPC-<UID>`. Length-prefixed 2-byte-magic write protocol (`0xF0 0xF0` handshake,
  `0xF0 0xF1` continuation chunk, `0xAA 0xAA` total-size marker, `0xFF` end-of-transfer; 136-byte
  reassembly buffer). Requires factory password `888888`. Payload carries an `Area` field; not
  yet verified whether `Area=0` stays cloud-free like QR `"RS"`.

## 4. `security` field in `binding_body` (resolved in firmware)

`CgiSetIpcBindingInfo` (`0x43dce4-0x43dd7c`) requires all 4 keys (`authkey`, `security`, `A`, `D`)
to be present - omitting `security` fails. However, `0x4ffaac` copies `security` without
validating its value, so hardcoding `"0" * 32` (as `adopt.py` does) is safe and required. Note
also that `0x43de68` only parses `"U"` when `atoi(D) > 0`.

## 5. Auth internals, `ExUser` (`254`), & 1-time cloud credential import

No-login coexistence (`ExUser` code `254` via the O-KAM app's *Plaintext password* + local ONVIF
`10080` PTZ) is live-verified and gives live video (all lenses), ONVIF PTZ, and diagnostic sensors
while keeping the stock app untouched (see `cgi-reference.md`).

Static disassembly (`ZH161.8.53.31`, awaiting live confirmation where noted):
- **`GetUserPri` (`0x4806a0`)**: compares `loginpas` against `OwnerPwd` (`sysparam+0xc4fcfa`) ->
  returns `255` (Owner). Only if that fails, AND `DualAuthentication == 2` (`sysparam+0xf8e`), AND
  `userId` is empty, compares against `ExPwd` (`sysparam+0xc4fd3a`) -> returns `254` (ExUser).
- **`user1`/`user2`/`user3` are dead for P2P auth**: `set_users.cgi` (`0x437380`) stores them, but
  `GetUserPri` never compares against them. Also, once `DualAuthentication == 2`, `set_users.cgi`
  rejects changes (`"Set unavailablily because of double verify"`).
- **`eye4_authentication.cgi` (`0x43ce38`) never expires `loginToken`**: it only checks that
  `loginAccount` and `loginToken` are non-empty, then calls `P2pCheckAuth` (`0x458e08`). It does
  NOT read `/system/param/token.ini`, check expiry, or contact the cloud. Implication: once
  `owner_password` + `user_id` are imported, local control works indefinitely with any non-empty
  `loginToken`.
- **1-time cloud import (live-verified 2026-12-15)**: the unsigned WebViewer flow on
  `api-{dbArea}.eye4.cn` (`/user/summary` -> `/login/token` -> `/PC/device/show`)
  yields `owner_password` (via `security`/`doubleCheck` AES derivation),
  `user_id`, and `login_token` in one setup-time fetch. Verified end-to-end:
  derived credentials opened an Owner(255) P2P session on a paired camera
  (`get_camera_params` + light state read OK, no `result=-2`) while the stock
  app stayed paired. Implemented in `okam/cloud_import.py`, wired into
  `config_flow.py` (`keep_app_cloud`), and documented in `docs/protocol/cloud-import.md`.
  Caveat: repeated failed logins trigger a temporary account lock - never retry-loop.

## 6. ONVIF `10080` (`libOnvif.so`) expanded capabilities (disassembled, unverified live)

Disassembly of `libOnvif.so` shows real gSOAP handlers wired to `onvif_set_cmd` (`0x799518` region)
and `SendMotoCmd` (`0x510d50`):
- PTZ: `GotoPreset` (`0x1dfe0`), `SetPreset`, `RemovePreset` (`0x1dc08`), `GotoHomePosition`
  (`0x1da88`), `SetHomePosition`, `ContinuousMove` / `Stop` (`0x1e418`), `RelativeMove`
  (`0x1de58`), `AbsoluteMove` (`0x1dfe0`), `GetStatus` (`0x1e5a0`).
- Imaging / Device: `GetImagingSettings` (`0x1d68c`), `SetImagingSettings` (`0x1d48c`, SOAP fields
  confirmed in `.rodata`: `BacklightCompensation.Mode`, `Brightness`, `ColorSaturation`, `Contrast`,
  `Exposure.{Mode,Min/MaxExposureTime,Min/MaxGain}`, `IrCutFilter`, `Sharpness`,
  `WideDynamicRange.{Mode,Level}`, `WhiteBalance.Mode`; backend `onvif_set_cmd` @ `0x799518` also
  contains night-vision + person-detect strings, exact SOAP keys unverified),
  `SetSystemDateAndTime`, `GetDeviceInformation` (`0x22fd8`), `GetCapabilities` (`0x1f870`).
- Next: live-test `GotoPreset`, `SetPreset`, `GotoHomePosition`, `SetSystemDateAndTime`, and
  `SetImagingSettings` in Keep-App mode to see which callbacks are wired on `ZH161.8.53.31`.

## 7. `camera_control.cgi` full param table (disassembled, unverified live)

`CgiCameraControl` (`0x415448`) dispatches into `H264VideoControlProc` (`0x5ebe14`, 101-entry jump
table at `0x78ea00`). Live-verified params are in `cgi-reference.md` (`14`, `24`, `25`, `33`);
additional disassembled params awaiting live verification:
- Image/OSD: `1` brightness, `2` contrast, `3` env/flicker (anti-flicker / mains
  frequency, 50 Hz vs 60 Hz - value encoding unknown: `0/1`? literal `50/60`?
  per-sensor or global? readback key in `get_camera_params.cgi` unknown; needs a
  live test under flickering light before any select is shipped), `5` mirror/flip (`H264SetMirrFlip`),
  `7` defaults, `8` saturation, `9` hue, `10` OSD (`H264OsdShow`).
- Stream: `6` / `12` / `17` FPS (main/sub/subsub; `12` clamped `[5,30]`), `13` / `19` / `20`
  bitrate (main/sub/subsub; `13` clamped `[128,4096]`), `21` / `22` / `23` rate mode.
- Zoom: `30` zoom out (`VIDEO_ZOOMSUB`), `31` zoom in (`VIDEO_ZOOMADD`), `32` zoom stop
  (`VIDEO_ZOOMSTOP`) via `MotoZoomControl`.
- Lens & PTZ speed: `36` active lens select (`set_sensor_use_flag` @ `0x452a24`, `0` fixed / `1`
  PTZ), `100` PTZ speed (`MotoSetSpeed`).

## 8. `decoder_control.cgi` patrol stop semantics (disassembled, needs live verify)

`CgiDecoderControl` (`0x4157f8`) has no command switch of its own; it forwards to `SendMotoCmd`
(`0x510d50`, jump table `0x775d9c`). Disassembly shows `26` and `29` both set `mode = 0` (same as
`19`/`25`), `28` and `31` set `mode = 3`, and stop logs map `29 -> stop moto preset_v`,
`27 -> stop moto preset`, default `-> stop moto preset_h`. Live-test `26`/`27`/`28`/`29` in Full
Local mode before changing `okam/commands.py` or `cgi-reference.md`.

## 9. Two-way audio / P2P talk-back (disassembled, unverified live)

`P2pTalkThread` (`0x46e810`) + `P2pTalkRecive` (`0x46db88`) accept audio on **P2P channel 3**
without a preceding CGI call (auto-starts on first frame with `flag=7`, auto-stops after ~3 s idle):
- 32-byte header: `+0x00` u32 magic `0xa815aa55`, `+0x04` u8 `type=8`, `+0x10` u32 `len`
  (`0x280` start frame / `0x100` steady-state), `+0x1b` u8 `flag=7` (start frame only), `+0x20`
  payload (`0x260` or `0xe0` bytes).
- **Codec is IMA-ADPCM (8 kHz mono), NOT G.711A**: `0x5e9de8` (`len=0x100`) uses the canonical
  IMA-ADPCM step table (`0x863a80`, `7..32767`), persistent per-channel predictor (`0xc1e918`) and
  step index (`0xc1e800`), odd index -> low nibble, even index -> high nibble. (`PCMA/8000/1` in
  SDP is only the RTSP receive path.)

## 10. SD-card recordings (`get_record_file.cgi` & `record_fastplay.cgi`)

- `get_record_file.cgi` (`0x42d240`): takes `GetType=date|file`, `date`, `dirname`, optional
  `file`, `PageSize`, `PageIndex`; returns JS arrays (`record_datenum`, `record_filenum`,
  `record_name0`, `record_size0`, `sdtotal`, `sdfree`, `record_sd_status`). Safe over P2P.
- `record_fastplay.cgi` (`0x4255f8`): spawns playback thread (`0x466dac`) that reuses the same
  per-`sit` P2P session table (`0xc2f834`) used by live video/talk-back, which explains why it
  deafens the control tunnel if called on the same session.

## 11. Additional `trans_cmd_string.cgi` & CGI params (disassembled, unverified live)

- `trans_cmd_string.cgi`:
  - `2125` (`CgiSetHideMode` @ `0x421830`): `hide_led_disable` (status LED toggle).
  - `2126` (`CgiSetPdConfigParam` @ `0x41ae6c`): `sensitive`, `bHumanoidFrame`, `humanoid_zoom`.
  - `2131`: custom alarm voice playback (`filename`, `playtimes`).
  - `2017` / `4113`: local record / push schedules with day masks.
  - `4100` / `4101` (`CgiPictureCorrection` @ `0x418540` / `0x418724`): `gblinkage_enable`
    (`1`=enable, `2`=disable).
  - `4102` (`CgiDayRebootSet` @ `0x41889c`): `command`, `ctrl`, `reboot_time` (scheduled reboot).
  - **DANGEROUS `4117` (DO NOT CALL)**: runs `rm -rf /system/param/vuid*; rm -rf /system/param/factory.ini; rm -rf /mnt/sda0/vuidbak` (`0x74dfbc`), wiping device identity.
  - Dead/unhandled `trans_cmd` IDs (bare echo): `2000`, `2001`, `2005`, `2014`, `2015`, `2106`,
    `2134`, `2401`, `3000`, `3100`, `3200`.
- `irled_pwm_ctrl.cgi` (`0x43e32c`): `common=0` reads IR LED PWM (`sysparam+0xefc`);
  `common=1&value=<1..100>` sets IR LED brightness (`IR_Led_SetDute`).
- `set_moto_run.cgi` (`0x416050`): takes no query params; moves at last speed set by
  `set_faccamcontrol.cgi?speed=N` (no absolute positioning).

## 12. Change Wi-Fi (`set_wifi.cgi`) roadmap caveats & disassembled params

`set_wifi.cgi` (`0x437a78`) + `get_wifi_scan_result.cgi` (for an SSID picker) can support changing
a camera's Wi-Fi network from HA, with auto-rediscovery by `vuid` if the IP changes on the same
subnet. Disassembled params (unverified live): `ssid`, `wpa_psk`, `mode`, `authtype`, `encrypt`,
`keyformat`, `defkey`, `key1`-`key4`, `channel`, `enable`, `wps_enable`, `wps_pin`, `poweronen`.
Critical `authtype` enum (`0x519130`, jump table `0x7798d0`): `0`=OPEN/NONE, `1`=WEP,
`2`/`3`=WPAPSK/AES, `4`=WPA2PSK **with no PSK written** (will not associate!), **`5`=WPA2PSK +
`WPAPSK=%s`** (required for normal WPA2), `>=6`=OPEN/NONE.
Caveats that make this a low-priority, explicit confirmed Reconfigure flow (not a casual entity):
password typos, picking a 5 GHz SSID on a 2.4 GHz-only camera, or switching to a different VLAN
will drop the camera offline until a physical reset.

## 13. CGI table anchor note & `snapshot` delivery

- In the main 102-entry CGI dispatch table (`.data` @ `0x85f140`, stride 44), `0x43b624` is the
  `set_formatsd.cgi` table slot and `0x4159d0` is `restore_factory.cgi` (`CgiRestoreFactory`);
  verify before updating `AGENTS.md` rule 9.
- `snapshot.cgi` is not in the P2P tunnel dispatcher; ONVIF `GetSnapshotUri` (`0x22534`) returns
  `http://%s:%d/snapshot.cgi` on a stale ephemeral port. Low priority (Frigate/HA can snapshot from
  RTSP).
