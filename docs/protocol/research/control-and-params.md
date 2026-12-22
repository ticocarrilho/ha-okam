# CGI control params & `trans_cmd`

## Status

Partially open. Verified `camera_control.cgi` params `1`/`2`/`3`/`5`/`8`/`10`/`14`/`24`/`25`/`33` live in [../cgi-reference.md](../cgi-reference.md). On `ZH161.8.53.31` (2026-12-22), `param=9` (hue) and `param=30/31/32` (zoom) had no effect and were removed from the integration. Remaining params, person sensitivity direction, stream-param inertness root cause, and patrol-stop semantics remain open.

## Open question

- Why do stream params return generic `ok` with no live encoder effect on `ZH161.8.53.31`?
- Do `decoder_control.cgi` patrol commands `26`/`27`/`28`/`29` stop as firmware analysis suggests, or as currently documented?
- `cmd=2126` `sensitive` direction semantics (`0..3`).
- Remaining `camera_control.cgi` params (`7,36,100`) and `trans_cmd` items (`4100`/`4101`/`4102`, `irled_pwm_ctrl`) - live behavior?
- Residual OSD note: which runtime sensor/resolution variable selects the OSD `switch` arm remains unknown (verified facts in [../cgi-reference.md](../cgi-reference.md)).

## Findings / what was tried

### `camera_control.cgi` full param table (firmware analysis, unverified live)

`CgiCameraControl` (`0x415448`) dispatches into `H264VideoControlProc` (`0x5ebe14`, 101-entry jump
table at `0x78ea00`). Live-verified params `5`, `10`, `14`, `24`, `25`, `33` are in [../cgi-reference.md](../cgi-reference.md); additional analyzed params awaiting live verification:

- Image/OSD (live-verified `param=1/2/3/8` in [../cgi-reference.md](../cgi-reference.md); readback keys in `CgiGetCameraParams` @ `0x42b0ec`):
  - `1` brightness (`vbright`, `sysparam+1761`, `lbu` `0..255`), `2` contrast (`vcontrast`, `sysparam+1764`, `lbu` `0..255`), `7` defaults (passes `128, 128, 128, 128`), `8` saturation (`vsaturation`, `sysparam+1763`, `lbu` `0..255`), all default `128` on `ZH161.8.53.31` (2026-12-22).
  - `9` hue (`vhue`, `sysparam+1762`, `lbu` `0..255`): tested live on `ZH161.8.53.31` (2026-12-22), no visual effect at `0` or `255`. Static analysis: `H264SetHue` (`0x5ea6c4`) calls `IMP_ISP_Tuning_SetBcshHue` (`0x6d6f7c`) and, when the sensor count `*(0x901aa4)` is `2`, `IMP_ISP_Tuning_SetBcshHue_Sec` (`0x6db738`). Both check the same ISP-open gate `ctx+172 == 2` (set to `2` on ISP open at `0x6cf83c`, cleared to `0` on close at `0x6ce738`) used by brightness/contrast/saturation. Unlike brightness/contrast/saturation (which use `VIDIOC_S_CTRL` `0xc008561c`), hue sends custom ioctl `0xc01056c6` with `{0, 0x08000101, value & 0xff, sensor_idx}` (`IMAGE_TUNING_CID_BCSH_HUE`); there is no `V4L2_CID_HUE` (`0x980903`) or ungated alternate hue path. Init (`0x5ea2c4 -> 0x5eb0fc`) calls the same `H264SetHue`. Removed from the integration; revisit only after a telnet ISP log check confirms whether the kernel driver rejects or ignores ioctl `0xc01056c6` (`0x08000101`).
  - Each setter (`H264SetBrightness` @ `0x5ea61c`, `H264SetHue` @ `0x5ea6c4`, `H264SetSaturation` @ `0x5ea76c`, `H264SetContrast` @ `0x5ea814`) masks `value & 0xff` and passes directly to `IMP_ISP_Tuning_Set*` with no `0..100` scaling; integration sliders use `0..255`.
  - `3` env/flicker (`H264SetEnvMode` @ `0x5ec02c` -> `0x5ea8bc`, global scalar `0xc0e948`, `sysparam+1759` signed byte, readback `mode` @ `0x42b450`; no range clamp or `50`/`60` branch in handler or `H264SetEnvMode`. Live-verified on `ZH161.8.53.31` 2026-12-22 (visual flicker check): `0`=Auto, `1`=50 Hz, `2`=60 Hz; readback `mode` present (`0` on one camera, `1` on another before the test). See [../cgi-reference.md](../cgi-reference.md).
- Image flip/mirror & OSD (firmware analysis, unverified live; live-verified basics in [../cgi-reference.md](../cgi-reference.md)):
  - `5` mirror/flip (`H264SetMirrFlip` @ `0x5ec084` -> `VideoMirrorFlipSet` @ `0x5ecd80`, readback `flip` @ `0x42b490`; exact enum: `0` normal, `1` vertical flip, `2` horizontal mirror, `3` both, `>=4` coerced to `0`).
  - `10` OSD (`H264OsdShow` @ `0x5ec2dc`, readback `OSDEnable` @ `0x42b410`; `0` off, any non-zero coerced to `1`).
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

- `trans_cmd_string.cgi`:
  - `2125` (`CgiSetHideMode` @ `0x421830`): `hide_led_disable` (`sysparam+0xef8`, status LED toggle; no numeric clamp; live-verified base in [../cgi-reference.md](../cgi-reference.md)).
  - `2126` (`CgiSetPdConfigParam` @ `0x41ae6c`): `sensitive` (`+0xee2`), `bHumanoidFrame` (`+0xee9`), `humanoid_zoom` (`+0xef7`, gated on `0xc1e87c == 2`; no numeric clamps). (`bHumanoidFrame`/`sensitive` base is live-verified; see [../cgi-reference.md](../cgi-reference.md). Person sensitivity `0..3` is implemented in owner mode as a neutral `Level 0..3` select; direction semantics remain unverified because static threshold maps differ per branch. Both `humanoid_sensitivity()` and `humanoid_frame()` preserve the peer field client-side by reading `pd_config_status` in the same session when not explicitly passed; firmware handling of single-field writes remains part of the live direction sweep.)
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
- Live-test `2126` `sensitive` direction (and `humanoid_zoom`), `param=7/36/100`, `2204`, `2017`/`4113`, `4100`/`4101`/`4102`, and `irled_pwm_ctrl.cgi` (`common=0/1`) at night where relevant. For `param=9` (hue), capture encoder/ISP log lines for `IMAGE_TUNING_CID_BCSH_HUE` to check whether the kernel driver rejects or ignores ioctl `0xc01056c6` (`0x08000101`). Zoom (`param=30/31/32`) has no consumer on `ZH161.8.53.31` (`0xc0e958` write-only, `decoder_control.cgi` `84` is no-op `0x513080`); re-test only on optical-zoom hardware or a different firmware build. Never call `cmd=4117`.
