# CGI control params & `trans_cmd`

## Status

Partially open. Verified `camera_control.cgi` params `5`/`10` (and `14`/`24`/`25`/`33`) live in [../cgi-reference.md](../cgi-reference.md). Remaining params, stream-param inertness root cause, and patrol-stop semantics are firmware-analysis only, awaiting live tests.

## Open question

- Why do stream params return generic `ok` with no live encoder effect on `ZH161.8.53.31`?
- Do `decoder_control.cgi` patrol commands `26`/`27`/`28`/`29` stop as firmware analysis suggests, or as currently documented?
- Remaining `camera_control.cgi` params (`1,2,3,7,8,9,30,31,32,36,100`) and `trans_cmd` items (`4100`/`4101`/`4102`, `irled_pwm_ctrl`) - live behavior?
- Residual OSD note: which runtime sensor/resolution variable selects the OSD `switch` arm remains unknown (verified facts in [../cgi-reference.md](../cgi-reference.md)).

## Findings / what was tried

### `camera_control.cgi` full param table (firmware analysis, unverified live)

`CgiCameraControl` (`0x415448`) dispatches into `H264VideoControlProc` (`0x5ebe14`, 101-entry jump
table at `0x78ea00`). Live-verified params `5`, `10`, `14`, `24`, `25`, `33` are in [../cgi-reference.md](../cgi-reference.md); additional analyzed params awaiting live verification:

- Image/OSD (readback keys in `CgiGetCameraParams` @ `0x42b0ec` observed via firmware analysis):
  - `1` brightness, `2` contrast, `7` defaults, `8` saturation, `9` hue.
  - `3` env/flicker (`H264SetEnvMode` @ `0x5ec02c`, global scalar `0xc0e948`, readback `mode` @ `0x42b450`; no range clamp in handler - value encoding `0/1/2` vs `50/60` needs live verification).
- Image flip/mirror & OSD (firmware analysis, unverified live; live-verified basics in [../cgi-reference.md](../cgi-reference.md)):
  - `5` mirror/flip (`H264SetMirrFlip` @ `0x5ec084` -> `VideoMirrorFlipSet` @ `0x5ecd80`, readback `flip` @ `0x42b490`; exact enum: `0` normal, `1` vertical flip, `2` horizontal mirror, `3` both, `>=4` coerced to `0`).
  - `10` OSD (`H264OsdShow` @ `0x5ec2dc`, readback `OSDEnable` @ `0x42b410`; `0` off, any non-zero coerced to `1`).
- Stream: `6` / `12` / `17` FPS (main/sub/subsub; `12` clamped `[5,30]`), `13` / `19` / `20`
  bitrate (main/sub/subsub; `13` clamped `[128,4096]`, intended encoder value `value * 4/3`;
  too-small values land on `4096`, not `128`, due to `movz`/`movn` idiom),
  `21` / `22` / `23` rate mode.
- Zoom: `30` zoom out (`VIDEO_ZOOMSUB`), `31` zoom in (`VIDEO_ZOOMADD`), `32` zoom stop
  (`VIDEO_ZOOMSTOP`) via `MotoZoomControl`.
- Lens & PTZ speed: `36` active lens select (`set_sensor_use_flag` @ `0x452a24`, `0` fixed / `1`
  PTZ), `100` PTZ speed (`MotoSetSpeed`).
- `param=30/31/32` (`VIDEO_ZOOMSUB`/`VIDEO_ZOOMADD`/`VIDEO_ZOOMSTOP`): unvalidated writes to
  `0xc0e958`; no zoom readback key in `get_camera_params.cgi`.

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

- `trans_cmd_string.cgi`:
  - `2125` (`CgiSetHideMode` @ `0x421830`): `hide_led_disable` (`sysparam+0xef8`, status LED toggle; no numeric clamp; live-verified base in [../cgi-reference.md](../cgi-reference.md)).
  - `2126` (`CgiSetPdConfigParam` @ `0x41ae6c`): `sensitive` (`+0xee2`), `bHumanoidFrame` (`+0xee9`), `humanoid_zoom` (`+0xef7`, gated on `0xc1e87c == 2`; no numeric clamps). (`bHumanoidFrame`/`sensitive` base is live-verified; see [../cgi-reference.md](../cgi-reference.md).)
  - `2204` (`CgiRecordResCmd`): TF record resolution.
  - `2017` / `4113`: local record / push schedules with day masks (verified `2017` write in [../cgi-reference.md](../cgi-reference.md); `plan1` bit layout in [alarms-and-recording.md](alarms-and-recording.md)).
  - `4100` (`CgiPictureCorrection` @ `0x418540`): `command=0` triggers motor reset, `command=1`
    reads `picconrection_status`.
  - `4101` (`0x418724`, dual-lens linkage): `gblinkage_enable` (quirk: write stores `enable!=0 -> 2`
    and `enable==0 -> 1`, while getter emits `1` when stored value is `2` else `2`, so `0` reads
    back as `2`; treat `!= "1"` as off).
  - `4102` (`CgiDayRebootSet` @ `0x41889c`): `command`, `ctrl`, `reboot_time` (scheduled reboot).
  - **DANGEROUS `4117` (DO NOT CALL)**: runs `rm -rf /system/param/vuid*; rm -rf /system/param/factory.ini; rm -rf /mnt/sda0/vuidbak` (`0x74dfbc`), wiping device identity.
  - Dead/unhandled `trans_cmd` IDs (bare echo): `2000`, `2001`, `2002`, `2003`, `2005`, `2014`, `2015`, `2106` (active on `BMW1` battery cameras; see [firmware-and-hardware.md](firmware-and-hardware.md)),
    `2134`, `2401`, `3000`, `3100`, `3200`.
- `irled_pwm_ctrl.cgi` (`0x43e32c`): `common=0` reads IR LED PWM (`sysparam+0xefc`);
  `common=1&value=<1..100>` sets IR LED brightness (`IR_Led_SetDute`).
- `set_moto_run.cgi` (`0x416050`): takes no query params; moves at last speed set by
  `set_faccamcontrol.cgi?speed=N` (no absolute positioning).
- Capability flags in `get_status.cgi`: `haveWifi`, `haveMic`, `haveHorn`, `haveMotor`, and
  `support_WhiteLed_Ctrl` are computed from `HwConfig`; there is no `support_*` flag for physical
  status LED (`cmd=2125`).
- `param=100` (`MotoSetSpeed`): writes PTZ speed to 5 `sysparam` offsets (`+0x60a`, `+0x602..0x605`)
  and calls `CgiSave` (persists; readback `speed` in `get_camera_params.cgi`), but manual pan/tilt
  arms never read it (step timing lives in out-of-tree `motor_iic.ko`/`motor_spi.ko` + `HwConfig`
  calibration constants).

## Next test

- Telnet log capture to separate the 3 stream-inertness layers above (verify-level drop vs one-pending latch vs video worker never dispatching).
- Live-test `decoder_control.cgi` `26`/`27`/`28`/`29` stop semantics in Full Local mode.
- Live-test remaining params (`1,2,3,7,8,9,30,31,32,36,100`), `2126` `humanoid_zoom`, `2204`, `2017`/`4113`, `4100`/`4101`/`4102`, and `irled_pwm_ctrl.cgi` (`common=0/1`) at night where relevant. Never call `cmd=4117`.
