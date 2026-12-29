# Alarm event delivery & SD recordings

## Status

Partially open. On `ZH161.8.53.31`, the `/tmp/push.ini` override, `motion_push_plan_enable=5` latch, `cmd=2017&command=11` readback keys (`motion_push_enable` and `motion_push_plan1`), synthetic probes (`param=102&type=10`, `set_debug_alarm.cgi?type=2`), both multipart wire shapes, and natural humanoid `action=41` events are live-verified (see [../cgi-reference.md](../cgi-reference.md)). On 2026-12-19, the Home Assistant integration code also passed a live smoke test on `ZH161.8.53.31` (guarded telnet `/tmp/push.ini` install sha256-verified, `param=102&type=10` probe delivered `action=40` with sensor staying off, natural `action=41` event arrived, and TCP port 23 verified closed afterward). Cross-firmware static equivalence for `10.201.120.54` is verified (see [firmware-and-hardware.md](firmware-and-hardware.md)); live proof on that firmware is still open. Several live edge-case tests remain open below. SD-card listing is documented; separate-session playback remains open.

## Open question

- What exact integer value does the stock O-KAM app write in `cmd=2017&command=2`, and does `cmd=2017&command=11&mark=212&type=2&` (`motion_push_enable`) reliably reflect stomps?
- Does a live TCP 9002 capture confirm `+0x14` transitions `0 -> 4 -> 1` (resolving the `flag=1` wire-visibility dispute below)?
- Does `TimingPlanProc` activate `plan1=2144989184` immediately after a mid-day reboot, what is the measured auto-reinstall blackout duration, and does a pre-repair `param=102&type=10` probe pop a cloud notification?
- What is the live latency sweep across `cmd=2126` `sensitive={0,1,2,3}`, and does the static 30s retrigger lockout (`0x8607f0=30`) suppress repeat pushes?
- Does `aiohttp` / `HomeAssistantView` on `:8123` parse both `notice` and `x:*` schemas cleanly during TCP 9001 `get_osd` polls, and does the plain-HTTP sidecar fallback (default `:3002`) work live when HA runs HTTPS?
- Does natural humanoid detection require `motion_armed=1` alongside `enable=5`?
- Is `pushServer.ini` empty on a never-bound factory-reset camera (which would silently disable `/tmp/push.ini` via the `sp+0x16b0` pre-check)?
- Does the full detection/push chain work live on `10.201.120.54` (currently static-equivalent only)?
- Does `record_fastplay.cgi` playback require a separate P2P session from live control/video?

## Observations / what was tried

### Detection chain mechanics (`ZH161.8.53.31`; static cross-ref `10.201.120.54`)

Live-verified endpoints and wire shapes are in [../cgi-reference.md](../cgi-reference.md). Cross-firmware VAs are in [firmware-and-hardware.md](firmware-and-hardware.md).

- **IVS producer & consumer gates `[static ZH161+fw54, enable=5 live ZH161]`:**
  - Producer detect-fire gate (`0x60dbe0..0x60dc1c`): requires `GetTimingPlanEnable(1) == 5` **or** `night_vision_mode == 2` (`0x53467c`). `enable=6` is discarded at the producer (`0x60e590`) - live-confirmed silent across 150s + 120s armed windows on `ZH161.8.53.31`.
  - Consumer gate (`AlarmMainThreadProc`, `0x4f3f08..0x4f3f58`): accepts `{5, 6}` on plan 1 or plan 0. Thus `night_vision_mode == 2` alone does **not** bypass the `enable` latch, and `enable=5` is the unique value passing both producer and consumer (`enable=1` passes loop-head `{1,5}` and legacy motion only; `enable=2` is unused as a plan-1/plan-0 trigger).
- **`cmd=2017&command=2` store & `plan1` bit layout `[static ZH161; fw54 TimingPlanProc unverified]`:**
  - Handler (`0x41c7a4..0x41c7cc`, `0x41ca88..0x41ca9c`) requires `mark=` presence (the literal `212` is not compared in this window) and stores `motion_push_plan_enable` raw with **no clamp or range check**.
  - `motion_push_plan1 = 2144989184` (`0x7fd9f000`): `start = word & 0x7ff = 0` (`00:00`), `end = (word >> 12) & 0x7ff = 1439` (`23:59`; off-check compares `end + 1 = 1440`), `days = (word >> 24) & 0x7f = 0x7f` (all 7 days), `bit11 = 0`, `bit23 = 1`.
  - `TimingPlanProc` checks exact edges (`0x488f7c..0x489024`, `tm_sec < 3`) **and** runs a true range check (`0x48928c..0x489320`: `start_min <= cur_min <= end_min`, `day_mask & word`) on every 1s tick, so mid-day activation should not wait for `00:00` `[static ZH161; live reboot test open]`.
- **Synthetic vs natural triggers & dual multipart arms `[live ZH161, static ZH161+fw54]`:**
  - `camera_control.cgi?param=102&type=10` emits `action=40` bypassing the IVS `enable==5` producer gate; `set_debug_alarm.cgi?type=2&` and natural humanoid events emit `action=41`.
  - Same binary emits **two multipart schemas** based on `IsNvrClient()` (flipped transiently by TCP 9001 `get_osd` polls): cloud arm (`notice` JSON + HTTP `token:`/`master:` headers) and NVR arm (`x:*` parts + `key`/`token` form parts). Raw JPEG (`FF D8`) is mislabeled `Content-Type: application/gzip` on both arms.
  - **Sanitization warning:** the cloud arm sends the camera's cloud `token:` HTTP header directly to the push URL (`0x4fcbbc..0x4fcbd4`), and the NVR arm sends `token` (682 B) + `key` (38 B) form parts. Never log raw headers or multipart bodies, even at debug level.
- **`curl_easy_setopt` table, `100 Continue`, and latency `[static ZH161+fw54; 1 live natural sample]`:**
  - Exact 12 `curl_easy_setopt` calls (`0x4fcaec..0x4fcd14`): `URL`, `VERBOSE=1`, `POST=1`, `WRITEFUNC`, `WRITEDATA`, `CONNECTTIMEOUT=30`, `TIMEOUT=10`, `NOSIGNAL=1`, `LOW_SPEED_LIMIT=65535`, `LOW_SPEED_TIME=30`, `HTTPHEADER`, `HTTPPOST`. **Zero `CURLOPT_SSL_*` options** (plain `http://` only) and **no `Expect:` strip** (so replying `100 Continue` promptly avoids libcurl's `+1.0s` stall). Retry delay `usleep(100000)`; no retry on HTTP failure.
  - Stage timings: IVS poll `usleep(20000)` (`30 ms` busy, `100 ms` SDK error), `AlarmMainThreadProc` `sleep(1)` (0-1.0s), JPEG + curl POST (~0.5-1.5s; synthetic `action=40` measured `+1.47s` with `100 Continue` answered). Static estimate is `~1-2s` best case / `~2-4s` typical.
  - **Single live natural sample (`ZH161.8.53.31`, 2026-12-19):** one 120s armed walk-across + stand/pause window at `sensitive=0` fired at **`~68s`** (`notice` JSON `type=10, action=41`, JPEG `10,216 B` file part, `10,951 B` total). Only one sample - not yet reconciled with the `1-4s` static estimate; controlled `sensitive={0,1,2,3}` sweep is open.
- **Anti-stationary filter (correction to old "`j >= 6` wait" framing) `[static ZH161+fw54]`:**
  - The loop at `0x60dc24..0x60e2c4` is **not** a 6-frame confirmation wait. It is a **6-slot stationary-box suppression filter** (`prev_x/y[0..5]`): frame 1 populates history without firing, and later detections are suppressed whenever the box center stays within `±20%` of bbox width/height (`*20 * 0x51eb851f >> 37`, no CGI knob) of any saved slot. Stationary or slow head-on people are suppressed indefinitely.
- **`sensitive` map `[static ZH161, live sweep open]`:**
  - `cmd=2126&command=0&sensitive=<v>` maps non-monotonically inside the monocular branch (`0 -> 0`, `1 -> 5`, `2 -> 4`, `3 -> 1`; `>3` defaults to `0`) and linearly in the binocular branch (`0 -> 0.4`, `1 -> 0.4`, `2 -> 0.45`, `3 -> 0.5`). Actual threshold meaning inside opaque vendor wrapper `0x70d774` is unverified live.
- **30s retrigger lockout `[static - single-source, unverified live]`:**
  - One static trace (`0x4f4114`, `0x4f3fa4`, `0x4f40ac..0x4f40e8`, `0x4f4304..0x4f433c`, `0x4f2d28`) found `*(0x8607f0) = 30` (extendable by `+30s` up to `300s` during continuous activity when `0x4776f0() == 2`), skipping repeat `InsertPush(0xf)` and TCP 9002 `0x4eed74(ch, 4)` while `*(0xbfa3a4) == 1`. Unverified live; requires a double-wave test (`+10s` vs `+40s`).

### `/tmp/push.ini` reader semantics `[static ZH161+fw54; valid LF form live ZH161]`

- **Unconditional last-byte chop & length gate:** `0x4fb454..0x4fb528` reads `/tmp/push.ini` via `fgets(0x100)` and unconditionally writes `\0` to the last byte (`sb $zero, -1($v0)` @ `0x4fb4c4`), then requires post-chop length `11..127` (`addiu -0xb; sltiu 0x75`, i.e., raw `12..128` bytes with a single trailing LF `\n`). Missing `\n` corrupts the URL; `\r\n` leaves `\r`.
- **Precedence & verbatim fallback:** `access("/tmp/push.ini", 0)` (`0x4fca74`); if absent or rejected by the builder, falls back to verbatim `strcpy(sp+0x1730, sp+0x16b0)` (`0x4fd008`). No writer exists in firmware, and `/tmp` is volatile tmpfs (cleared on every reboot).
- **Empty fallback URL pre-check (`sp+0x16b0`):** both firmwares check `lb 0x16b0($sp)` at cloud arm (`0x4fcf3c`), NVR arm (`0x4fc9c4`), and pre-perform (`0x4fcd1c`). If `pushServer.ini` (cloud arm) or `guard_report_h001.ini` (NVR arm) has an empty URL, `/tmp/push.ini` is **silently skipped** - a potential blocker on never-bound factory-reset cameras (live check open).

### `pushServer.ini` verdict: NO-GO as primary `[static ZH161+fw54; live reboot test open]`

- **Layout (392 B binary struct at `0xc4e234`, live read on `ZH161.8.53.31`):** `+0x00` (0x100 B) = cloud token (64-char secret on test unit), `+0x100` (0x80 B) = URL (27-char `http://...` on test unit), `+0x180` (u32) = deadline (`0`), `+0x184` (u32) = master (`3`). Historical notes that swapped `+0x00` and `+0x100` are superseded by the live dump and binary analysis.
- **Boot-loader `FILE*` bug (`0x52fec8..0x52ff7c`):** checks `access("/system/param/pushServer_mqtt.ini", F_OK)`. If present, `fopen(mqtt, "rb")` (`0x52ff10`) discards the returned `FILE*`; if absent, `fopen(ini, "rb")` (`0x52ff6c`) **also** discards its `FILE*` (jumps back to `0x52ff1c`). Both branches always load `/system/param/pushServer.ini` (`0x188` B) - leaking a `FILE*` on both branches (boot-only, operationally harmless).
- **Why NO-GO as primary (conditional fallback only):**
  1. **Reboot required to activate/deactivate/change IP:** loaded once at boot (`0x504364`); no reload CGI exists; direct writer `0x52fb98` is dead code.
  2. **TCP 9001 guard-arm blindness:** any active TCP 9001 session sets `IsNvrClient() == 1` (including the integration's periodic `get_osd` poll), diverting pushes away from `pushServer.ini` to `guard_report_h001.ini` (unlike `/tmp/push.ini`, which overrides both arms when `sp+0x16b0` is non-empty).
  3. **MQTT `<` version-gated in-memory overwrite:** `parseSetDataJson` (`0x4b9e80..0x4b9e94`) overwrites RAM `0xc4e234` + `pushServer_mqtt.ini` whenever incoming JSON `version > g_param_version.push` (`*(0xbf3078)`), diverting pushes until next reboot (disk `pushServer.ini` stays untouched; `authentication.eye4.cn/v5` does not touch it).
  4. **Four `rm -f /system/param/pushServer.ini` sites:** `0x415f40` (HTTP factory reset), `0x50a9ec` (factory-reset path), `0x43adc8` and `0x43b128` (`set_factory_param.cgi` changing `deviceVuid` or `deviceLogEnable`). No live creator in `encoder` is known.

### TCP 9002 `+0x14` event flag (correction + static dispute) `[static ZH161+fw54, unverified live]`

- **Correction to prior "no class label" claim (confirmed by two independent raw decodes):**
  - Header `+0x16` is constant `2` (`0x4ed8e4..0x4ed8e8`), which led earlier notes to say TCP 9002 drops the motion-vs-humanoid label.
  - Raw binary analysis of `ipc_nvr_stream_check_send_jpeg` (`0x4ed5fc`) and `ipc_nvr_set_report_event` (`0x4eed74`) shows the 32-byte `0xA815AA55` **alarm-JPEG trailer** (`0x4ed958`, `+0x10 = 0`) embeds u32 LE pending flag at offset **`+0x14`** (`*(0xbf9db8 + 0x20 + ch*4)`, loaded @ `0x4ed9a8`). Callers write `2` = motion (`0x4f3910`/`0x4f391c`), `4` = humanoid (`0x4f4248`), and `1` = alarm over/clear (`0x4f2db0`/`0x4f2dbc`/`0x4f2e9c`/`0x4f2ea8`).
- **`flag=1` timer-clear on the wire - DISPUTED in static analysis:**
  - Static analysis agrees `0x4ed7f4` (`sltiu $v0, $v0, 2; bnez skip`) and `0x4eefac` suppress `type=0x02` **alarm-JPEG** frames when `flag < 2`.
  - **Reading A:** regular media frame headers/trailers (`0x4ec000` -> `0x4ec058`, `0x4ed028` -> `0x4ed080`) also load `*(0xbf9db8 + 0x20 + ch*4)` into `+0x14`, so the timer-based `flag=1` clear (~31-32s after last trigger, extendable to `300s`) still rides on the wire in regular stream headers.
  - **Reading B:** focusing on the `type=0x02` JPEG sender gate (`0x4ed7f4`, `0x4eefac`), concludes `flag=1` is suppressed by the `flag >= 2` gates so **no** TCP 9002 frame carries a clear.
  - **Adjudication:** `flag=1` is absent from `type=0x02` JPEG frames; whether it appears in regular stream headers is **unverified live** and requires one TCP 9002 capture (`0 -> 4 -> 1?`).
- **Constraints:** still requires `IsNvrClient() != 0` (suppresses cloud push while connected + alters guard helpers at `0x536564`, `0x612558`, `0x6126d4`) and `motion_push_plan_enable=5`. Candidate zero-telnet future option if telnet is ever unavailable; untested live. Note an older string-scan review reported no TCP 9002 init path on `10.201.120.54`, while raw header-builder scans found 5 `0xA815AA55` sites on `ZH161.8.53.31` and 6 on `10.201.120.54` (see [firmware-and-hardware.md](firmware-and-hardware.md)).

### Closed / rejected paths (one-line summary)

- **`guard_report_h001.ini` / `guard_video_h001.ini`:** written only by `guard_h001_save` (`0x4d6cbc`, sole caller `0x4be98c` in cloud `mqtt.c` `"online_guard"` / `"notice"` / `"video"`); no LAN registration API over TCP 9001. *(Note: static readings disagreed on whether TCP 9001 `0x1013` is a stub or a one-shot `'killall telnetd;telnetd &'` exec; do not rely on it either way.)*
- **`set_mail.cgi` / `set_ftp.cgi` / `mailtest.cgi` / `ftptest.cgi`:** no-op stubs returning `0`; zero SMTP/FTP clients in either binary (`ftp` strings belong to local `/tmp/ALY_*.jpg` capture helper `0x4fafa4`).
- **`set_alarm.cgi?alarm_http_url=` (`AlarmHttpProc`, `0x4f56bc`):** dead code (spawner `0x4f5764` has zero callers; `sem_post` `0x4f54b0` has zero external callers).
- **`AlarmSendToDdnsServer` (`GET /api/alarm.asp`, `set_factory_param.cgi?server=`):** live (`0x4fd9c0`), but bitmask `0x0600020a` (`{1, 3, 9, 25, 26}`) excludes humanoid `EventType=15`.
- **ONVIF `10080` events & RTSP metadata:** dead on `VE6...` (`third_mqtt` + dead `0xbfa384` gates); only `CellMotionDetector/Motion`, no PullPoint/metadata - see [onvif.md](onvif.md).
- **`third_mqtt` (`set_mqtt_iot_cfg.cgi` -> `/system/param/MqttIotCfg.ini`):** `Third_Mqtt_Init` (`0x4cd130`) rejects non-`BTA` VUIDs (`invalid vuid`).
- **`trans_cmd_string.cgi` dispatch census (`0x4219a8..0x4227f0`):** no hidden push/webhook subscription command (`cmd=4117` forbidden - see `AGENTS.md` rule 2). *(Note: `set_cloud_push.cgi` / `get_pushswitch.cgi` appear in the CGI table and were not individually inspected, though exhaustive writer censuses for `pushServer.ini`/`guard_report_h001.ini` found zero CGI writers.)*
- **`/tmp/` override census:** `/tmp/push.ini` is the **only** `/tmp/` push/event override in `encoder` (all other `/tmp/*` entries are audio clips, WebRTC, debug flags, ISP knobs, or temp files).
- **`alarm_server` (`:810`) & `set_update_push_user.cgi`:** `alarm_server` writes separate global `0xc4e85c` (unused by natural motion/humanoid); `set_update_push_user.cgi` sets only a push-user flag (`0x4ffa20(0x63)`).
- **Pollable CGI state (`get_alarmlog.cgi`, `get_params.cgi` `alarm_*`, `qrcode_str.cgi`, `get_log.cgi`):** non-pollable live - see [../cgi-reference.md](../cgi-reference.md); IVS logs go to libc stderr, not `get_log.cgi`.
- **Fake local MQTT TLS broker / DNS redirect (`alarm-3.eye4.cn:3002`):** rejected (hijacks cloud control plane or requires router DNS ops; static readings also disagreed whether stock `mqtt.c` honors `"Allowing cert anyways"` `0x764448` vs that string belonging only to legacy/`third_mqtt.c` `0x4cc404`).
- **SD-record polling (`get_record_file.cgi`, `_010`/`_011`/`_024` suffixes):** last resort only (SD required, flush/poll latency, card wear).

### `ExUser` (`254`), stock-app latch, and `command=11` readback

- **`ExUser` (`254`) hard block:** `cmd=2017`, `cmd=2101`, and `camera_control.cgi?param=102` return `result=-2` in Keep-App no-login coexistence mode (see [../cgi-reference.md](../cgi-reference.md)). Local detection via `/tmp/push.ini` is **Owner-mode only**. Whether TCP 9001 `0x2008` (`set_intelligent`) works with `ExUser` credentials is untested live.
- **Stock-app latch value (unresolvable statically):** `libapp.so` is a stripped Flutter Dart AOT snapshot; string pool confirms `PlanCommand` builds `cmd=2017&command=2&mark=212&...&motion_push_plan_enable=` and `AlarmCommand` builds `set_alarm.cgi`, but the exact integer literals sent on connect/toggle cannot be recovered statically. Live stomp test is open.
- **`cmd=2017&command=11&mark=212&type=2&` readback (live-verified `ZH161.8.53.31` 2026-12-19):** returns `motion_push_enable` and `motion_push_plan1`. The parser in `okam/push_ini.py` accepts `motion_push_enable` first and falls back to legacy `motion_push_plan_enable` only when `motion_push_enable` is absent (if `motion_push_enable` is present but unparseable, it returns `None` rather than falling back). The write side (`cmd=2017&command=2`) remains `motion_push_plan_enable` (live-proven latch). Whether `command=11` reflects stock-app stomps and matches `10.201.120.54` remains open.

### Local detection as implemented in `okam_local` (experimental; smoke-verified `ZH161.8.53.31` 2026-12-19)

- **Scope & gating:** Owner mode only (blocked in Keep-App no-login / `ExUser` mode). Defaults ON (`Home Assistant`) for new unbound Full Local setups (single adoption, QR pairing sessions, and bulk local adoption) and OFF (`O-KAM app`) for Keep-App owner setups (single 1-time login and bulk account import).
- **Live smoke verification (`ZH161.8.53.31`, 2026-12-19):** guarded telnet `/tmp/push.ini` install succeeded and matched expected sha256; `camera_control.cgi?param=102&type=10` probe arrived (`action=40`, motion sensor stayed OFF); a natural `action=41` event arrived and tripped the sensor; TCP port 23 was verified closed afterward. Remaining edge-case and cross-firmware tests are listed in **Next test**.
- **Telnet install root cause and reliability fix:** earlier telnet installs could fail due to PTY echo marker desync (command echoes matching static frame markers) and appending to stale `.tmp.b64` files. The current installer uses per-call split-nonce `printf` framing, strict base64 validation on readback, removes both `.tmp` and `.tmp.b64` before writing, writes the first chunk with `>` and subsequent chunks with `>>`, commits atomically via `mv`, verifies sha256 (with one fresh-cycle re-read on truncated/empty in-cycle readback), and verifies TCP port 23 closed afterward.
- **Receiver:** plain-HTTP `HomeAssistantView` (`/api/okam_local/event/<token>` on `:8123`, per-camera 128-bit random token checked with `hmac.compare_digest`, proxy-header rejection, 2 MB cap, URL length `<=127` post-chop) or automatic plain-HTTP sidecar listener (default port `3002`, configurable; live HTTPS sidecar test open) when HA runs HTTPS. Never logs raw HTTP headers or multipart bodies.
- **Dual multipart parser:** accepts both cloud-arm (`notice` JSON) and NVR-arm (`x:*` parts) shapes, ignores misleading `Content-Type: application/gzip` on JPEG `file` part, and routes `action=40` exclusively to `last_probe_ok` (never triggers the sensor).
- **Entity semantics (honest limits):** `BinarySensorDeviceClass.MOTION` (not `occupancy`) with configurable hold timer (default `60s`, retrigger extends, resets OFF on HA restart). Edge trigger only - **no "all clear" event** and **stationary-person blind spot** (20% bbox displacement filter).
- **Dual-axis health-repair & fast retry:** runs as a Home Assistant background task (boot-time startup is staggered in a background task with 0-30 s deterministic jitter and a concurrency semaphore of 3, briefly reporting `status: starting` until active). Axis A checks `cmd=2017&command=11` (reading `motion_push_enable` first, legacy `motion_push_plan_enable` fallback; re-asserts write-side `motion_push_plan_enable=5` + `plan1=2144989184` if stomped). Axis B sends periodic `param=102&type=10` probes (staggered, requiring 2 consecutive misses before guarded telnet reinstall). Setup or repair failures retry with `60s -> 5m -> 15m -> 1h` backoff (`DETECTION_REPAIR_BACKOFF_SECONDS`) and raise a repair warning issue after 3 consecutive failures. Uninstall removes `/tmp/push.ini`, restores saved baseline values, disables telnet, and verifies TCP port 23 refused.
- **Operational caveats:** reboot clears `/tmp/push.ini`, creating a blackout window (~45-85s after reconnect, up to the 5-10 min periodic probe interval on fast reboots), and a probe sent before repair completes leaks one synthetic upload to the vendor cloud.
- **Out of scope:** HA-side RTSP inference (e.g., Frigate on `/tcp/av0_1`) is explicitly out of scope for this integration; it is referenced in user docs only as an external option for Keep-App coexistence or true stationary presence.

### SD-card recordings (`get_record_file.cgi` & `record_fastplay.cgi`)

- `get_record_file.cgi` (`0x42d240`): takes `GetType=date|file`, `date`, `dirname`, optional
  `file`, `PageSize`, `PageIndex`; returns JS arrays (`record_datenum`, `record_filenum`,
  `record_name0`, `record_size0`, `sdtotal`, `sdfree`, `record_sd_status`). Safe over P2P.
- `record_fastplay.cgi` (`0x4255f8`): spawns playback thread (`0x466dac`) that reuses the same
  per-`sit` P2P session table (`0xc2f834`) used by live video/talk-back, which explains why it
  deafens the control tunnel if called on the same session.

## Next test

All remaining live tests below are **specified only (not yet run)** and require explicit approval on a designated test camera with backups before writes, single-call discipline, no Siren, and verified restore + port-23-refused afterward:

1. **Stock-app latch / stomp (`ZH161.8.53.31`):** capture `cmd=2017&command=11`, `timingPlanInfo.ini` sha256, `get_params`, and `cmd=2126` before/after opening the O-KAM app (2 min idle, no toggles) and after toggling notifications OFF/ON.
2. **TCP 9002 `+0x14` capture (`ZH161.8.53.31`):** open TCP 9001 `0x1000` + `0x1002` with `enable=5` latched, trigger `set_debug_alarm.cgi?type=2&`, wait 40s idle; check whether `+0x14` transitions `0 -> 4 -> 1` (resolves `flag=1` dispute).
3. **Reboot survival + mid-day activation + blackout timing (`ZH161.8.53.31`, approval-gated `reboot.cgi`):** verify `/tmp/push.ini` clears, `timingPlanInfo.ini[100]` stays `0x05`, measure auto-reinstall blackout duration, record whether pre-repair `param=102&type=10` pops a cloud notification, and confirm mid-day natural walk-in resumes immediately.
4. **`sensitive={0,1,2,3}` sweep + lockout double-wave (`ZH161.8.53.31`):** 3 lateral walk-ins per `cmd=2126 sensitive={0,1,2,3}` plus repeat waves at `+10s` vs `+40s` to verify `0x8607f0=30`.
5. **Dual-schema `:8123` + HTTPS sidecar `:3002` (`ZH161.8.53.31`):** plain-HTTP `:8123` `param=102&type=10` and natural `action=41` smoke test passed on 2026-12-19; still measure latency and verify both `notice` and `x:*` parsing with TCP 9001 `get_osd` active vs idle, and run live HTTPS sidecar proof on `:3002`.
6. **`motion_armed=0` isolation (`ZH161.8.53.31`):** live observation on 2026-12-21 showed natural `action=41` stayed silent while `motion_armed=0` and fired 7 s after setting `motion_armed=1` (with `alarm_audio=0` and `enable=5` latched). A formal controlled 60 s lateral walk-in re-test with `enable=5` + `/tmp/push.ini` + `motion_armed=0` is optional.
7. **`cmd=2017&command=11` stomp readback (`ZH161.8.53.31`):** live readback keys (`motion_push_enable`, `motion_push_plan1`) confirmed 2026-12-19; still capture verbatim response under `enable=0` vs `enable=5` after a stock-app connect.
8. **Second-firmware live proof (`10.201.120.54`):** full flash backup first (`mtd0..mtd6`), verify `cmd=2101`, non-empty `pushServer.ini`, `enable=5` latch, `command=11` keys, `/tmp/push.ini`, synthetic probes, and one natural walk-in.
9. **Factory-reset empty-`pushServer.ini` check:** inspect a never-bound factory-reset unit (or factory-default param image) to confirm whether `pushServer.ini` is empty/absent (determines whether `/tmp/push.ini` is silently skipped by `sp+0x16b0`).
10. **SD-card recordings:** live-test `get_record_file.cgi` params over P2P, and test `record_fastplay.cgi` playback on a separate session from control/live video.
