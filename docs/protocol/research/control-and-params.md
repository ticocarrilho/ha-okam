# CGI control params & `trans_cmd`

## Status

Partially open. Verified `camera_control.cgi` params `1`/`2`/`3`/`5`/`8`/`10`/`14`/`24`/`25`/`33`/`34`, `trans_cmd_string.cgi` `cmd=4109`, and `irled_pwm_ctrl.cgi` live in [../cgi-reference.md](../cgi-reference.md). On `ZH161.8.53.31` (2026-12-22), `param=9` (hue) and `param=30/31/32` (zoom) had no effect and were removed from the integration. Remaining params, person sensitivity direction, stream-param inertness root cause, and patrol-stop semantics remain open.

## Open question

- Why do stream params return generic `ok` with no live encoder effect on `ZH161.8.53.31`?
- Do `decoder_control.cgi` patrol commands `26`/`27`/`28`/`29` stop as firmware analysis suggests, or as currently documented?
- `cmd=2126` `sensitive` direction semantics (`0..3`).
- Remaining `camera_control.cgi` params (`7,36,100`) and `trans_cmd` items (`4100`/`4101`/`4102`) - live behavior?
- `get_status.cgi` `sdtotal`/`sdfree` unit semantics remain unverified (both reported `0` on the test camera with no SD card), so SD capacity sensors are skipped until tested with a card inserted.
- Residual OSD note: which runtime sensor/resolution variable selects the OSD `switch` arm remains unknown (verified facts in [../cgi-reference.md](../cgi-reference.md)).

## Observations / what was tried

### `camera_control.cgi` full param table (firmware analysis, unverified live)

`CgiCameraControl` (`0x415448`) dispatches into `H264VideoControlProc` (`0x5ebe14`, 101-entry jump
table at `0x78ea00`). Live-verified params `5`, `10`, `14`, `24`, `25`, `33` are in [../cgi-reference.md](../cgi-reference.md); additional analyzed params awaiting live verification:

- Image/OSD (live-verified `param=1/2/3/8` in [../cgi-reference.md](../cgi-reference.md); readback keys in `CgiGetCameraParams` @ `0x42b0ec`):
  - `1` brightness (`vbright`, `sysparam+1761`, `lbu` `0..255`), `2` contrast (`vcontrast`, `sysparam+1764`, `lbu` `0..255`), `7` defaults (static verification on `ZH161.8.53.31` `0x5ec1e0 -> 0x5ea9b8` and `10.201.120.54` `0x5f25e4 -> 0x5f0d48`: handler ignores `value` and calls brightness, hue, saturation, and contrast setters with literal `128, 128, 128, 128`; `CgiCameraControl` @ `0x415448` still requires both `param` and `value` query params so the integration sends `value=0`; live readback confirmation still pending), `8` saturation (`vsaturation`, `sysparam+1763`, `lbu` `0..255`), all default `128` on `ZH161.8.53.31` (2026-12-22).
  - `9` hue (`vhue`, `sysparam+1762`, `lbu` `0..255`): tested live on `ZH161.8.53.31` (2026-12-22), no visual effect at `0` or `255`. Static analysis: `H264SetHue` (`0x5ea6c4`) calls `IMP_ISP_Tuning_SetBcshHue` (`0x6d6f7c`) and, when the sensor count `*(0x901aa4)` is `2`, `IMP_ISP_Tuning_SetBcshHue_Sec` (`0x6db738`). Both check the same ISP-open gate `ctx+172 == 2` (set to `2` on ISP open at `0x6cf83c`, cleared to `0` on close at `0x6ce738`) used by brightness/contrast/saturation. Unlike brightness/contrast/saturation (which use `VIDIOC_S_CTRL` `0xc008561c`), hue sends custom ioctl `0xc01056c6` with `{0, 0x08000101, value & 0xff, sensor_idx}` (`IMAGE_TUNING_CID_BCSH_HUE`); there is no `V4L2_CID_HUE` (`0x980903`) or ungated alternate hue path. Init (`0x5ea2c4 -> 0x5eb0fc`) calls the same `H264SetHue`. Removed from the integration; revisit only after a telnet ISP log check confirms whether the kernel driver rejects or ignores ioctl `0xc01056c6` (`0x08000101`).
  - Each setter (`H264SetBrightness` @ `0x5ea61c`, `H264SetHue` @ `0x5ea6c4`, `H264SetSaturation` @ `0x5ea76c`, `H264SetContrast` @ `0x5ea814`) masks `value & 0xff` and passes directly to `IMP_ISP_Tuning_Set*` with no `0..100` scaling; integration sliders use `0..255`.
  - `3` env/flicker (`H264SetEnvMode` @ `0x5ec02c` -> `0x5ea8bc`, global scalar `0xc0e948`, `sysparam+1759` signed byte, readback `mode` @ `0x42b450`; no range clamp or `50`/`60` branch in handler or `H264SetEnvMode`. Live-verified on `ZH161.8.53.31` 2026-12-22 (visual flicker check): `0`=Auto, `1`=50 Hz, `2`=60 Hz; readback `mode` present (`0` on one camera, `1` on another before the test). See [../cgi-reference.md](../cgi-reference.md).
- Image flip/mirror & OSD (firmware analysis, unverified live; live-verified basics in [../cgi-reference.md](../cgi-reference.md)):
  - `5` mirror/flip (`H264SetMirrFlip` @ `0x5ec084` -> `VideoMirrorFlipSet` @ `0x5ecd80`, readback `flip` @ `0x42b490`; exact enum: `0` normal, `1` vertical flip, `2` horizontal mirror, `3` both, `>=4` coerced to `0`).
  - `10` OSD (`H264OsdShow` @ `0x5ec2dc`, readback `OSDEnable` @ `0x42b410`; `0` off, any non-zero coerced to `1`).
  - `34` date format (live-verified on `ZH161.8.53.31`, 2026-12-22, see [../cgi-reference.md](../cgi-reference.md); firmware details: `H264VideoControlProc` jump table `0x78ea00[34]` -> `0x5ec928`): writes `value & 0xff` verbatim to `sysparam+789` (`0x315`, `lbu`/`sb`) and calls `SysParamSave` (`0x530e18` -> `/system/param/system.ini`). No HTTP/CGI readback key exists in `get_camera_params.cgi` or `get_params.cgi`.
    - Exact `strftime` table in OSD renderer (`0x5f0980..0x5f0dd8`, format strings `0x78f2f4..0x78f4a8`): `0` (or default/other) = `%Y-%m-%d`, `1` = `%m-%d-%Y`, `2` = `%d-%m-%Y`. (When `osdConfig.weekEnable` at `0xc1e7a0+283` is non-zero, 5 or 8 spaces are inserted between date and time depending on `*(uint8_t*)(0xc1e7a0+126)`.)
    - **Encoding inversion warning:** P2P JSON command `0x1004` (`0x4deafc`, key `"dateformat"`, `0x4deb18..0x4debdc`) swaps `1` and `2`: `0 -> 0` (`%Y-%m-%d`), `1 -> 2` (`%d-%m-%Y`), `2 -> 1` (`%m-%d-%Y`).
- Stream: `6` / `12` / `17` FPS (main/sub/subsub; `12` clamped `[5,30]`), `13` / `19` / `20`
  bitrate (main/sub/subsub; `13` clamped `[128,4096]`, intended encoder value `value * 4/3`;
  too-small values land on `4096`, not `128`, due to `movz`/`movn` idiom),
  `21` / `22` / `23` rate mode.
- Zoom (`30/31/32`): `30` zoom out (`VIDEO_ZOOMSUB`), `31` zoom in (`VIDEO_ZOOMADD`), `32` zoom stop (`VIDEO_ZOOMSTOP`) via `MotoZoomControl`. Tested live on `ZH161.8.53.31` (2026-12-22): no effect with repeated presses. `get_status.cgi` reports `haveMotor=1` with no `haveZoom` or support-zoom capability flag on this model. Static analysis: `0xc0e958` (`-5800(0xc1)`) is write-only in the encoder binary (zero readers across the entire disassembly), so `param=30/31/32` cannot drive zoom on this firmware build. In `CgiDecoderControl` (`0x4157f8`), `param=` is dispatched only for commands `101..107` (`0x510b80`), not `84`; `SendMotoCmd` (`0x510d50`) dispatches via `.rodata` jump table `0x775df4` (`0..255`), where `8..19`, `21`, and `84` all point to the no-op return `0x513080`, `20` calls `GpioMotoDirCmd` (`0x511db8`, `210`/`211`), and `0x512fb4` (passing `cmd - 78` to motor helper `0x50d5e8`, `buf[0]=125, buf[1]=10, buf[21]=cmd-78`) is wired only to `78..81` (`cmd - 78 = 0..3`). `Zoom_proc` (`0x60bd6c`) is the IVS auto-zoom thread, not manual zoom. Removed from the integration; revisit only on optical-zoom hardware or a different firmware build.
- Lens & PTZ speed: `36` active lens select (`set_sensor_use_flag` @ `0x452a24`, `0` fixed / `1`
  PTZ), `100` PTZ speed (`MotoSetSpeed`).
- `param=30/31/32` (`VIDEO_ZOOMSUB`/`VIDEO_ZOOMADD`/`VIDEO_ZOOMSTOP`): write `0xc0e958` with no zoom readback key in `get_camera_params.cgi`; `30` writes `-1` for non-zero `value` else `0`, `31` writes `+1` for non-zero `value` else `0`, and `32` writes `seb(value)` directly (so stop uses `value=0`).

### Stream-param inertness

- **Stream-param inertness (live-verified 2026-12 on `ZH161.8.53.31`, see [../cgi-reference.md](../cgi-reference.md))**:
  these params return generic `ok` but produce no live encoder change and no persist, including
  `param=13` after a pause. Channel is always `0` for this CGI. **Open item, cause unverified:**
  why the command never reaches a live effect on this build. Candidate layers to check live, in
  order: (1) auth/verify level: a request that fails the verify check still answers `ok` and never
  enqueues (discriminator: the `CameraControl cmd ...` log line is absent); (2) a one-pending latch:
  after the first accepted command, later commands wait 3 s (`wait last cmd do`) and drop unless
  the pending command completes, so a stuck pending command blocks all later ones; (3) the video
  worker never dispatching, including its init gate staying off (discriminator: the worker log
  lines never appear). Do not document a single cause until a telnet log capture separates these.

### `decoder_control.cgi` patrol stop semantics (firmware analysis, needs live verify)

`CgiDecoderControl` (`0x4157f8`) has no command switch of its own; it forwards to `SendMotoCmd`
(`0x510d50`, jump table `0x775d9c`). Firmware analysis shows `26` and `29` both set `mode = 0` (same as
`19`/`25`), `28` and `31` set `mode = 3`, and stop logs map `29 -> stop moto preset_v`,
`27 -> stop moto preset`, default `-> stop moto preset_h`. Live-test `26`/`27`/`28`/`29` in Full
Local mode before changing `okam/commands.py` or [../cgi-reference.md](../cgi-reference.md).

### Additional `trans_cmd_string.cgi` & CGI params (firmware analysis, unverified live)

- `decoder_control.cgi`:
  - `command=84` (static jump-table decode on `ZH161.8.53.31`, unverified live): points to no-op return `0x513080` in `SendMotoCmd` (`0x775df4`); see also the zoom note above.
- `trans_cmd_string.cgi`:
  - `2101` (live-verified `command=1/2` telnet enable/disable on `10.201.120.54` 2026-12-16, see [../cgi-reference.md](../cgi-reference.md) and [firmware-and-hardware.md](firmware-and-hardware.md)): an earlier observation noted the response prepends a `\x00` byte (unverified across builds).
  - `2106`: dead code on mains-powered `ZH161` (active on `BMW1` / `BW4-Plus` battery cameras; see [firmware-and-hardware.md](firmware-and-hardware.md)).
  - `2108` (from firmware/docs, untested live): strobe / `Alarm_autoCountdown`.
  - `2123` (from firmware/docs, untested live): detection zones `md_reign%d`/`pd_reign%d` `0..17`.
  - `2125` (`CgiSetHideMode` @ `0x421830`): `hide_led_disable` (`sysparam+0xef8`, status LED toggle; no numeric clamp; live-verified base in [../cgi-reference.md](../cgi-reference.md)).
  - `2126` (`CgiSetPdConfigParam` @ `0x41ae6c`): `sensitive` (`+0xee2`), `bHumanoidFrame` (`+0xee9`), `humanoid_zoom` (`+0xef7`, gated on `0xc1e87c == 2`; no numeric clamps). (`bHumanoidFrame`/`sensitive` base is live-verified; see [../cgi-reference.md](../cgi-reference.md). Person sensitivity `0..3` is implemented in owner mode as a neutral `Level 0..3` select; direction semantics remain unverified because static threshold maps differ per branch. Both `humanoid_sensitivity()` and `humanoid_frame()` preserve the peer field client-side by reading `pd_config_status` in the same session when not explicitly passed; firmware handling of single-field writes remains part of the live direction sweep.)
  - `2134`: not dispatched in `CgiGeneralTransor` (bare echo, untested live).
  - `2135` (from firmware/docs, untested live): custom alarm voice (details in [audio-and-talkback.md](audio-and-talkback.md)).
  - `2161` (`command=0`, unverified as a working reader): returned echo only on `ZH161.8.53.31` (intended to read preset slots).
  - `2204` (`CgiRecordResCmd`, untested live): TF record resolution.
  - `2400` / `2401` (from firmware/docs, untested live): AI configs (`2401` returns bare echo on `ZH161`).
  - `2017` / `4113`: local record / push schedules with day masks (verified `2017` write in [../cgi-reference.md](../cgi-reference.md); `plan1` bit layout in [alarms-and-recording.md](alarms-and-recording.md)).
  - `4100` (`CgiPictureCorrection` @ `0x418540`): `command=0` triggers motor reset, `command=1`
    reads `picconrection_status`.
  - `4101` (`0x418724`, dual-lens linkage): `gblinkage_enable` (quirk: write stores `enable!=0 -> 2`
    and `enable==0 -> 1`, while getter emits `1` when stored value is `2` else `2`, so `0` reads
    back as `2`; treat `!= "1"` as off).
  - `4102` (`CgiDayRebootSet` @ `0x41889c`): `command`, `ctrl`, `reboot_time` (scheduled reboot).
  - `4109` (`0x421d4c -> 0x422538 -> 0x41f7c0 -> 0x418fe8`, live-verified on `ZH161.8.53.31`, 2026-12-22, see [../cgi-reference.md](../cgi-reference.md)): OSD 12/24-hour clock format, key `osd_12h_mode`, stored as signed byte at `sysparam+46` (`0x2e`, `lb`/`sb`), persisted asynchronously via `SysParamSaveNote` (`0x4345f0` -> background `SysParamSave` thread). `command=0&` reads back `osd_12h_mode=<0|1>;`; `command=1&osd_12h_mode=<0|1>&` writes and echoes it. Passes the same `320(s8)` privilege byte to `0x41f7c0` as `cmd=2125` (though `0x41f7c0` never reads `72(s8)`; auth gating is handled by the outer CGI/P2P dispatcher). `get_params.cgi` (`0x428e98`) emits hardcoded `12h_mode_support=1` (`0x42b070`) and `support_osd_adjustment=1` (`0x42b0a4`). In the OSD `strftime` renderer (`0x5f0980..0x5f0dd8`), `0` renders `%H:%M:%S` (24-hour) and `1` renders `%I:%M:%S %p` (12-hour). Quirk: when `weekEnable != 0` (`0x5f099c`), any non-zero byte triggers 12-hour format; when `weekEnable == 0` (`0x5f0ca4..0x5f0d7c`), only `1` triggers 12-hour format; always send `0` or `1`.
  - **DANGEROUS `4117` (DO NOT CALL)**: runs `rm -rf /system/param/vuid*; rm -rf /system/param/factory.ini; rm -rf /mnt/sda0/vuidbak` (`0x74dfbc`), wiping device identity.
  - Dead/unhandled `trans_cmd` IDs (bare echo): `2000`, `2001`, `2002`, `2003`, `2005`, `2014`, `2015`, `2106` (active on `BMW1` battery cameras; see [firmware-and-hardware.md](firmware-and-hardware.md)),
    `2134`, `2401`, `3000`, `3100`, `3200`.
- `irled_pwm_ctrl.cgi` (`0x43e32c`, implemented and live-verified on `ZH161.8.53.31`, 2026-12-22; see [../cgi-reference.md](../cgi-reference.md)):
  - `common=0` reads signed byte `sysparam+0xefc` (`0xc4edcc + 3836`) and formats `var value=%d;\r\n` via `0x432420` (response key: `value`, no `result=`).
  - `common=1&value=<0..100>` checks `0 <= value <= 100` (`slti 101`, `bltz`; values outside `0..100` are silently skipped without clamping). When the value differs from `sysparam+0xefc`, it writes `seb(value)`, calls `IR_Led_SetDute(value)` (`0x4838f8`, `white_led.c:391`, which sets `enable = (duty > 0) ? 1 : 0`, logs `input duty = %d%%, enable = %d`, and calls `IR_Led_PwmSet` @ `0x483750`), and calls `SysParamSaveNote()` (`0x4345f0`). Always echoes `var value=%d;\r\n` (no `result=`).
  - Other `common` values produce an empty response.
- `set_moto_run.cgi` (`0x416050`): takes no query params; moves at last speed set by
  `set_faccamcontrol.cgi?speed=N` (no absolute positioning).
- Capability flags in `get_status.cgi`: `haveWifi`, `haveMic`, `haveHorn`, `haveMotor`, and
  `support_WhiteLed_Ctrl` are computed from `HwConfig`; there is no `support_*` flag for physical
  status LED (`cmd=2125`).
- `param=100` (`MotoSetSpeed`): writes PTZ speed to 5 `sysparam` offsets (`+0x60a`, `+0x602..0x605`)
  and calls `CgiSave` (persists; readback `speed` in `get_camera_params.cgi`), but manual pan/tilt
  arms never read it (step timing lives in out-of-tree `motor_iic.ko`/`motor_spi.ko` + `HwConfig`
  calibration constants).

### Cloud / server blocking switches (firmware analysis, unverified live)

No on-device equivalent exists for per-server or global cloud-block toggles (all/P2P/relay/streaming):

- **No firewall or global cloud-disable flag:** rootfs ships no `iptables`/`nft` (only `ip`, `route`, `netstat`, `telnetd`), and no CGI or `sysparam` flag disables outbound cloud traffic as a whole.
- **Endpoints are split across separate `/system/param/` files and hardcoded fallbacks:** `P2pString.ini`, `vpp2p.ini`, `mqtt_host.ini`, `third_mqtt_host.ini`, `MqttIotCfg.ini` (`set_mqtt_iot_cfg.cgi`, forbidden without approval), `pushServer.ini` / `pushServer_mqtt.ini`, `thirdCloudPush.ini`, `guard_report_h001.ini`, `cloud_24h_param.ini`, and `auto_up.ini`, plus hardcoded `eye4.cn` hostnames (`ntp.eye4.cn`, `ntp2.eye4.cn`, `vsgm_m%d.eye4.cn`, `vsgm_r%d.eye4.cn`, `vsgg_r%d.eye4.cn`, `vptk_m%d.eye4.cn`, `vptk_r%d.eye4.cn`, and device-log HTTP endpoint on port `9103`).
- **`mqtt_black_file.ini` (`0x4b8c04..0x4b8e70`) is not a block switch:** it stores an internal MQTT reconnect-backoff timestamp (`blacked_time_tmp`, `blacked_countdown_time`).
- **P2P server (`P2pString.ini` @ `0x453828`/`0x45391c`, `vpp2p.ini` @ `0x4b8070`):** `vpp2p.ini` holds `uid=`, `pass=`, `init=`. No CGI disables WAN P2P while preserving local LAN P2P. When `P2pString.ini` is absent/empty, firmware falls back to hardcoded encrypted init strings (`0x757b8c..0x757fd0`). Overwriting with invalid/unreachable init strings risks breaking `PPPP_Initialize` / `VPP2P_Init` (which this integration itself relies on for local P2P control).
  - **Offline side effects:** on every 5th failed P2P heartbeat (`0x4569b4` via `0x456fd8`), `P2pCheckThread` rewrites `/etc/resolv.conf` to add `114.114.114.114` or `223.5.5.5` if missing; if `/etc/resolv.conf` yields zero `nameserver` entries, `P2pCheckThread` (`0x45723c..0x457308`) falls back in memory to `223.5.5.5`/`223.6.6.6` or `8.8.8.8`/`8.8.4.4` for its DNS probe without writing those to `/etc/resolv.conf`. It also tracks a 7200 s offline window in `/system/param/P2pNotOnlineRebootTime.bin` (`checkP2pNotOnlineRebootTime` @ `0x4567e0`, `SaveP2pNotOnlineRebootTime` @ `0x4568f0`, caller `0x45740c..0x45742c`; no reboot call was located directly in that branch).
  - `get_pnp_server.cgi` (`0x430a60`) / `set_pnp_server.cgi` (`0x43c3a4`) manage legacy `pnpserver`/`pnpport`/`pnpuser`/`pnppwd`/`sysver` fields, not CS2 `PPPP` or `vpp2p`. Likewise, `set_factory_param.cgi` (`0x43a744`) is a high-risk factory-provisioning CGI (MAC/`alarm_server`/`pnpserver`), and `shangyun_disable`/`vpp2p_disable` (`0x4bdde8`) are MQTT-shadow-only flags with no HTTP CGI (`shangyun_disable` also stops local P2P via `0x458368`).
- **Relay server:** no standalone relay toggle or config file. CS2 `PPPP` packs master and relay servers into the same `InitString`; DNS fallback constructs both master (`vsgm_m%d.eye4.cn`, `vptk_m%d.eye4.cn`) and relay (`vsgm_r%d.eye4.cn`, `vsgg_r%d.eye4.cn`, `vptk_r%d.eye4.cn`) names from hardcoded format strings (`0x758cf8..0x758d74`, xrefs `0x45788c..0x457cbc`).
- **Streaming server:** no standalone cloud streaming-server block toggle or host CGI. App/cloud live video rides over P2P; `cloud_24h_param.ini` (`0x4c2944`/`0x4c2acc`, `24HCloudVideo`) is populated via MQTT shadow (`shadow/%s/update`). `rtmp_ctrl.cgi` (`0x4318c4`) takes only `ctrl` and `stream` (no host URL). `webrtc_profile.ini` holds audio AEC/AGC/NS/VAD DSP settings only (no server addresses).
- **Network-level WAN blocking** (router firewall/VLAN rule) remains the only supported way to isolate the camera from cloud servers (see [../cgi-reference.md](../cgi-reference.md)).

## Next test

- Telnet log capture to separate the 3 stream-inertness layers above (verify-level drop vs one-pending latch vs video worker never dispatching).
- Live-test `decoder_control.cgi` `26`/`27`/`28`/`29` stop semantics in Full Local mode.
- Live-test `2126` `sensitive` direction (and `humanoid_zoom`), `param=7/36/100`, `2204`, `2017`/`4113`, and `4100`/`4101`/`4102`. For `param=9` (hue), capture encoder/ISP log lines for `IMAGE_TUNING_CID_BCSH_HUE` to check whether the kernel driver rejects or ignores ioctl `0xc01056c6` (`0x08000101`). Zoom (`param=30/31/32`) has no consumer on `ZH161.8.53.31` (`0xc0e958` write-only, `decoder_control.cgi` `84` is no-op `0x513080`); re-test only on optical-zoom hardware or a different firmware build. Never call `cmd=4117`.
