# Open protocol research (unverified / work in progress)

This file is the **contributor and developer scratchpad** for protocol analysis notes,
unverified CGI parameters, and open protocol questions. Findings are documented through
firmware analysis and behavioral testing for interoperability; no proprietary firmware binaries
or copyrighted source code are distributed.

- **Do not treat items here as confirmed behavior.** Everything in this file is unverified
  against live hardware unless explicitly noted.
- Once an item is executed and confirmed on a real camera, move it to
  [`cgi-reference.md`](cgi-reference.md) with the firmware version and date (see `AGENTS.md` rule 4).
- User-facing planned features belong in the roadmap table in [`README.md`](../../README.md).

## 1. Alarm event delivery (blocks: camera-native motion/humanoid binary_sensor)

Motion arming works locally (`set_alarm.cgi`), zones are full-frame, speaker full - but waving
produced no on-device alarm audio and no event frames on the P2P control channel or media channel
(session had video open, armed). Firmware analysis of `encoder` (`ZH161.8.53.31`) confirms:
- No local P2P frame type carries motion or humanoid events; detection pushes only via MQTT/HTTP
  to `mqtt-gateway.eye4cloud.com:8883`.
- **`set_mqtt_iot_cfg.cgi` (`third_mqtt.c`, live-tested + firmware analysis 2026-12-16)**:
  accepts `enable`, `mqttUrl`, `port`, `hbTime`, writes `/system/param/MqttIotCfg.ini`, and
  accepts any self-signed TLS cert (`Allowing cert anyways` @ `0x4cc414`, returns `1`).
  **Blocker on `VE6...` cameras**: `Third_Mqtt_Init` (`0x4cd130`) checks `vuid[:3] == "BTA"` and
  exits (`invalid vuid`) on non-`BTA` devices, so `Third_Mqtt_Pth` never starts on `VE6...` units.
  Meanwhile stock `mqtt.c` (`mqtt-gateway.eye4cloud.com:8883`) only handles cloud downlinks/OTA,
  not motion alarms.
- **Actual alarm delivery (`pushToServerProc`)**: sends HTTP `multipart/form-data` (JPEG +
  `x:type`, `x:action`, `x:timeMS`, `x:channel`) to the push server from
  `https://authentication.eye4.cn/v5`. Open local leads to investigate: (a) the `"Pushed to NVR,
  but not to the server."` (`0x771c34`) NVR local alarm push path, and (b) whether
  `get_alarmlog.cgi` logs motion/humanoid events locally.
- In `libOnvif.so`, `CreatePullPointSubscription` is not compiled in at all (0 occurrences), and
  `GetEventProperties` returns a static topic set (`tns1:RuleEngine/CellMotionDetector/Motion`).
  `wsnt:Notify` templates exist (`0x1eec8`/`0x1f168`), but there is no subscription endpoint to
  attach to.

## 2. Clock sync (`set_datetime.cgi`) - live-verified 2026-12-16

Live-verified on `ZH161.8.53.31` (see `cgi-reference.md`). Firmware note (`DateNtpThread` @
`0x4f6268`): when `ntp_enable=1`, the camera tries `time.nuri.net` -> `time.windows.com` ->
`ntp.eye4.cn` -> `ntp2.eye4.cn` -> and only tries `ntp_svr` last; `ntp_enable=0` persists across
reboots (`CgiSave`) and short-circuits `NtpGetTime` (`0x4f6040`), so passing `ntp_enable=0` is
required for reliable local clock sync.

## 3. AP-mode & BLE provisioning (alternatives to QR)

- **AP mode (`IPC-<serial>`, `192.168.168.1/24`)**: Firmware analysis confirms `hostapd` on `ap0` +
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

Firmware analysis (`ZH161.8.53.31`, awaiting live confirmation where noted):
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

## 6. ONVIF `10080` (`libOnvif.so`) expanded capabilities (firmware analysis, unverified live)

Firmware analysis of `libOnvif.so` shows real gSOAP handlers wired to `onvif_set_cmd` (`0x799518` region)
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

## 7. `camera_control.cgi` full param table (firmware analysis, unverified live)

`CgiCameraControl` (`0x415448`) dispatches into `H264VideoControlProc` (`0x5ebe14`, 101-entry jump
table at `0x78ea00`). Live-verified params are in `cgi-reference.md` (`5`, `10`, `14`, `24`, `25`, `33`);
additional analyzed params awaiting live verification:
- Image/OSD (readback keys in `CgiGetCameraParams` @ `0x42b0ec` observed via firmware analysis):
  - `1` brightness, `2` contrast, `7` defaults, `8` saturation, `9` hue.
  - `3` env/flicker (`H264SetEnvMode` @ `0x5ec02c`, global scalar `0xc0e948`, readback `mode` @ `0x42b450`; no range clamp in handler - value encoding `0/1/2` vs `50/60` needs live verification).
  - `5` mirror/flip (`H264SetMirrFlip` @ `0x5ec084` -> `VideoMirrorFlipSet` @ `0x5ecd80`, readback `flip` @ `0x42b490`; exact enum: `0`=normal, `1`=vertical flip, `2`=horizontal mirror, `3`=both, `>=4` coerced to `0`).
  - `10` OSD (`H264OsdShow` @ `0x5ec2dc`, readback `OSDEnable` @ `0x42b410`; `0`=off, any non-zero coerced to `1`).
- Stream: `6` / `12` / `17` FPS (main/sub/subsub; `12` clamped `[5,30]`), `13` / `19` / `20`
  bitrate (main/sub/subsub; `13` clamped `[128,4096]`), `21` / `22` / `23` rate mode.
- Zoom: `30` zoom out (`VIDEO_ZOOMSUB`), `31` zoom in (`VIDEO_ZOOMADD`), `32` zoom stop
  (`VIDEO_ZOOMSTOP`) via `MotoZoomControl`.
- Lens & PTZ speed: `36` active lens select (`set_sensor_use_flag` @ `0x452a24`, `0` fixed / `1`
  PTZ), `100` PTZ speed (`MotoSetSpeed`).

## 8. `decoder_control.cgi` patrol stop semantics (firmware analysis, needs live verify)

`CgiDecoderControl` (`0x4157f8`) has no command switch of its own; it forwards to `SendMotoCmd`
(`0x510d50`, jump table `0x775d9c`). Firmware analysis shows `26` and `29` both set `mode = 0` (same as
`19`/`25`), `28` and `31` set `mode = 3`, and stop logs map `29 -> stop moto preset_v`,
`27 -> stop moto preset`, default `-> stop moto preset_h`. Live-test `26`/`27`/`28`/`29` in Full
Local mode before changing `okam/commands.py` or `cgi-reference.md`.

## 9. Two-way audio / P2P talk-back (firmware analysis, unverified live)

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

## 11. Additional `trans_cmd_string.cgi` & CGI params (firmware analysis, unverified live)

- `trans_cmd_string.cgi`:
  - `2125` (`CgiSetHideMode` @ `0x421830`): `hide_led_disable` (`sysparam+0xef8`, status LED toggle; no numeric clamp).
  - `2126` (`CgiSetPdConfigParam` @ `0x41ae6c`): `sensitive` (`+0xee2`), `bHumanoidFrame` (`+0xee9`), `humanoid_zoom` (`+0xef7`, gated on `0xc1e87c == 2`; no numeric clamps).
  - `2135` (`CgiSetVoiceTypedef`): custom alarm voice config/playback (`voicetype`, `switch`, `filename`, `playtimes`, `url`, `urlJson`; readback via `web_get_alarm_voice.cgi` returning `playtimes`/`switch`/`name`).
  - `2204` (`CgiRecordResCmd`): TF record resolution.
  - `2017` / `4113`: local record / push schedules with day masks.
  - `4100` (`CgiPictureCorrection` @ `0x418540`): `command=0` triggers motor reset, `command=1`
    reads `picconrection_status`.
  - `4101` (`0x418724`, dual-lens linkage): `gblinkage_enable` (quirk: write stores `enable!=0 -> 2`
    and `enable==0 -> 1`, while getter emits `1` when stored value is `2` else `2`, so `0` reads
    back as `2`; treat `!= "1"` as off).
  - `4102` (`CgiDayRebootSet` @ `0x41889c`): `command`, `ctrl`, `reboot_time` (scheduled reboot).
  - **DANGEROUS `4117` (DO NOT CALL)**: runs `rm -rf /system/param/vuid*; rm -rf /system/param/factory.ini; rm -rf /mnt/sda0/vuidbak` (`0x74dfbc`), wiping device identity.
  - Dead/unhandled `trans_cmd` IDs (bare echo): `2000`, `2001`, `2002`, `2003`, `2005`, `2014`, `2015`, `2106`,
    `2134`, `2401`, `3000`, `3100`, `3200`.
- `set_test_audio.cgi?audioType=<N>`: built-in audio/chime playback (`0-7` = built-in wavs including `resetok`/`wificonfig`/`linksuccess`/`humanDetect`/`motionDetect`, `100` = `/mnt/sda0/testspk.wav`).
- **Talk-back over P2P (channel 3, IMA-ADPCM, unverified live)**:
  - Talk thread `0x46e810` expects a **32-byte header**: magic `0xa815aa55` at `+0x00`, type `8` at `+0x04`, payload length at `+0x10` in `{0x100, 0x280}` (256 or 640 bytes IMA-ADPCM), running count at `+0x1c`.
  - Start/stop via `trans_cmd_string.cgi?cmd=2109&command=1|2` (`0x42063c`); auto-stops after a 3-tick idle gap. Whether `HLP2P` feeds the same talk-back decoder is still unverified.
- `irled_pwm_ctrl.cgi` (`0x43e32c`): `common=0` reads IR LED PWM (`sysparam+0xefc`);
  `common=1&value=<1..100>` sets IR LED brightness (`IR_Led_SetDute`).
- `set_moto_run.cgi` (`0x416050`): takes no query params; moves at last speed set by
  `set_faccamcontrol.cgi?speed=N` (no absolute positioning).
- `camera_control.cgi` additional analyzed params (unverified live):
  - `param=100` (`MotoSetSpeed`): writes PTZ speed to 5 `sysparam` offsets (`+0x60a`, `+0x602..0x605`)
    and calls `CgiSave` (persists; readback `speed` in `get_camera_params.cgi`), but manual pan/tilt
    arms never read it (step timing lives in out-of-tree `motor_iic.ko`/`motor_spi.ko` + `HwConfig`
    calibration constants).
  - Capability flags in `get_status.cgi`: `haveWifi`, `haveMic`, `haveHorn`, `haveMotor`, and
    `support_WhiteLed_Ctrl` are computed from `HwConfig`; there is no `support_*` flag for physical
    status LED (`cmd=2125`).
  - `param=12` (FPS): clamped to `[5, 30]`. `param=13` (bitrate): clamped to `[128, 4096]`
    (note: too-small values land on `4096`, not `128`, due to `movz`/`movn` idiom).
  - `param=30/31/32` (`VIDEO_ZOOMSUB`/`VIDEO_ZOOMADD`/`VIDEO_ZOOMSTOP`): unvalidated writes to
    `0xc0e958`; no zoom readback key in `get_camera_params.cgi`.
  - `decoder_control.cgi` `command=101..105` do **not** exist (`SendMotoCmd` maxes out at 77;
    silently acks `ok`).

## 12. Change Wi-Fi (`set_wifi.cgi`) roadmap caveats & analyzed params

`set_wifi.cgi` (`0x437a78`) + `get_wifi_scan_result.cgi` (for an SSID picker) can support changing
a camera's Wi-Fi network from HA, with auto-rediscovery by `vuid` if the IP changes on the same
subnet. Analyzed params (unverified live): `ssid`, `wpa_psk`, `mode`, `authtype`, `encrypt`,
`keyformat`, `defkey`, `key1`-`key4`, `channel`, `enable`, `wps_enable`, `wps_pin`, `poweronen`.
Critical `authtype` enum (`0x519130`, jump table `0x7798d0`): `0`=OPEN/NONE, `1`=WEP,
`2`/`3`=WPAPSK/AES, `4`=WPA2PSK **with no PSK written** (will not associate!), **`5`=WPA2PSK +
`WPAPSK=%s`** (required for normal WPA2), `>=6`=OPEN/NONE.
Disabling Wi-Fi on an Ethernet camera (`set_wifi.cgi?enable=0&`, unverified live):
- Does **not** touch `eth0`, `ipaddr`, `gateway`, or `dhcp` (all wired config lives in
  `set_network.cgi` @ `0x43a174`), and does not require `ssid`.
- **Wipes the saved SSID**: `enable=0` zeroes the 64-byte SSID buffer (`memset(0xc500c4, 0, 0x40)`)
  and persists `enable=0` to `/system/param/network.ini` (`NetWorkSave` @ `0x53541c`), so
  re-enabling later requires re-supplying full `ssid` + `wpa_psk` (bare `enable=1` is rejected).
- Does not `killall wpa_supplicant` immediately, so a reboot (`reboot.cgi`) is likely needed after
  `set_wifi.cgi?enable=0&` to stop an already-running Wi-Fi reconnect loop.
- **Planned HA feature (after live verification)**: expose as a **disabled-by-default Diagnostic
  button** (`Disable WiFi (Ethernet only)`, same safety pattern as Factory reset / Telnet) plus a
  troubleshooting note in `docs/setup-guide.md` Path B for cameras moved from Wi-Fi to Ethernet.
  Never expose enabled-by-default because it wipes the SSID on Wi-Fi-only cameras.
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

## 14. Cross-firmware diff: `ZH161.8.53.31` vs `10.201.120.54` (`HLP2P`)

Static binary comparison between the `PPPP` firmware (`ZH161.8.53.31`) and the newer `HLP2P`
firmware (`10.201.120.54`, MIPS32):

- **CGI surface is 100% compatible**: all 102 CGI endpoints have identical IDs and order (handler
  addresses shifted by `+0x120`); `camera_control.cgi` jump table has the exact same 101 entries
  (`0-35` + `100`).
- **`libOnvif.so` is functionally identical**: only 2 bytes differ out of 452,436 (padding / unwind
  metadata). All ONVIF handlers carry over verbatim.
- **Minor behavior differences**:
  - `camera_control.cgi?param=3` (anti-flicker): still unvalidated/masked to a byte on both builds,
    but `10.201.120.54` persists it to flash via `0x482c64` + `0x434710`. Accepted enum values still
    need a live readback test.
  - `trans_cmd_string.cgi` `cmd=2101` (telnet) and `cmd=4000` (reboot) have extra special-case
    checks on `10.201.120.54`, though `cmd=2101&command=1/2` was already live-verified working on
    `10.201.120.54` on 2026-12-16.
  - New 4G LTE (`ML307X`) and ISP/sensor watchdog (`reset_isp`/`reset_sensor`) code added in
    `10.201.120.54`; no impact on WiFi/LAN CGI control.

## 15. Future hardware & community cross-reference notes (unverified on our units)

- **Strobe / police-style alarm LED (`alarmLed`, cross-ref `alejandr003/CamReverse`)**:
  `trans_cmd_string.cgi?cmd=2109&command=0&alarmLed=<0|1>&` toggles the flashing red/blue alarm LED
  on outdoor models that have one (readback `alarmLedStatus` in `cmd=2109&command=2`). Do not
  expose as an enabled-by-default switch until a capability flag is identified (or keep
  disabled-by-default) so cameras without a strobe LED don't get a dead entity.
- **Duplex talk-back hint (`callstatus.cgi`, cross-ref `alejandr003/CamReverse`)**:
  `callstatus.cgi?status=1&` / `status=0&` is used around full-duplex intercom sessions; exact P2P
  talk-back channel and frame header still need binary verification from `encoder`.
- **Battery / no-RTSP (`BMW1`-class) cameras (cross-ref `feletoch/-O-KAM-local-control-research`)**:
  - Some battery models report `support_Plaintext_Pwd=0` / `DualAuthentication=0` and expose no
    local RTSP/ONVIF ports; live H.264 video and `snapshot.cgi` can be pulled over the P2P tunnel
    directly if we ever add battery-camera support.
  - `trans_cmd_string.cgi?cmd=2106` (`lowPower`, sleep/AOV wake) is active on `BMW1` battery
    firmware (dead code on mains-powered `ZH161`).
  - Deep-sleep wake on battery cameras cannot be done locally (requires vendor cloud
    `liteos-master.eye4.cn`), so local-only operation requires keeping the camera powered/awake.

## 16. Device logs & debug artifacts (firmware analysis)

- **`get_log.cgi` (`0x42bcb8`)**: takes no query params; returns `var logcnt=N; var log_text="...";`
  from a 500-line x 128-byte rolling buffer stored in `/system/param/log0.txt` and `log1.txt`
  (tracked by `/system/param/logcnt.txt`). No telnet required; candidate for sanitized HA
  diagnostics export later.
- **Telnet debug files written by firmware**: `/tmp/dmesg.txt`, `/tmp/ps.txt`, `/tmp/cpumem.txt`,
  `/tmp/wifilog.txt` (`wpa_supplicant` output), `/tmp/ethdhcp.txt`, `/tmp/dhcpeth.txt`,
  `/tmp/mount.txt`, `/tmp/veepai_vuid.txt`, `/mnt/sda0/sd_dbg.txt`. Raw log stream is `/dev/logdev`.
- **`set_debug_mode.cgi` (`0x4319d8`)**: does **not** change log verbosity; toggles a
  `/proc/net/route` debug flag (`0x90f974`).

## 17. TCP 9001 OSD corner index mapping differs by firmware (observed live, cause unverified)

- Observed live on 2026-12-17 with the TCP 9001 `set_osd` command: corner index `1` rendered top-left on `ZH161.8.53.31` and bottom-right on `10.201.120.54`, with the same integration code and values.
- Static trace pending (not yet run): map `eNamePos`/`eDatePos` to region coordinates in both encoder binaries and explain the difference before any fixed corner meanings are documented in `cgi-reference.md`.
- Until that trace is done, treat corner indexes as firmware-specific.
