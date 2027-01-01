# Cross-firmware, hardware & debug

## Status

Reference / errata. Static comparisons and community cross-refs, unverified on our units where noted. Contains one prominent erratum that must stay flagged until binary-verified.

## Open question

- Which factory-reset handler address is correct: `0x43b624` vs `0x4159d0` assignments?
- Is the CGI endpoint count 102 or 77?
- Does the detection/push chain behave identically live on `10.201.120.54` (static-equivalent only)?
- Strobe LED (`alarmLed`) on current units, and `BMW1` / `BW4-Plus` battery-camera behavior (including multi-key CS2 probing, `F1 42` -> `F1 43` readiness ack, and whether all eight `DAS-` `HLP2P` clusters share identical UDP `65530` wire framing/encryption beyond `10.201.120.54`)?

> **ERRATUM - dispatch-table anchors (do NOT change either doc's claim until binary-verified):** In the main 102-entry CGI dispatch table (`.data` @ `0x85f140`, stride 44), `0x43b624` is the `set_formatsd.cgi` table slot and `0x4159d0` is `restore_factory.cgi` (`CgiRestoreFactory`); verify before updating `AGENTS.md` rule 9. This conflicts with [../cgi-reference.md](../cgi-reference.md) and `AGENTS.md` rule 9, which say `0x43b624` = P2P `restore_factory.cgi` (keeps WiFi) and `0x4159d0` = HTTP `cgicontrol.c` handler (wipes WiFi). Keep flagged prominently until binary-verified; do not silently change either doc.

## Observations / what was tried

### Cross-firmware diff: `ZH161.8.53.31` vs `10.201.120.54` (`HLP2P`)

Static binary comparison between the `PPPP` firmware (`ZH161.8.53.31`) and the newer `HLP2P`
firmware (`10.201.120.54`, MIPS32):

- **CGI surface is 100% compatible**: all 102 CGI endpoints have identical IDs and order (handler
  addresses shifted by `+0x120`); `camera_control.cgi` jump table has the exact same 101 entries
  (`0-35` + `100`).
- **Endpoint-count drift (flag, do not change numbers yet):** this analysis counts 102 CGI endpoints, while [../cgi-reference.md](../cgi-reference.md) says "77 CGI endpoints compiled in". Reconcile by re-extraction before updating either number.
- **`libOnvif.so` is functionally identical**: only 2 bytes differ out of 452,436 (padding / unwind
  metadata). All ONVIF handlers carry over verbatim.
- **Minor behavior differences**:
  - `camera_control.cgi?param=3` (anti-flicker): masked to a byte without handler validation on
    both builds, but `10.201.120.54` persists it to flash via `0x482c64` + `0x434710`. Enum
    semantics (`0`=Auto, `1`=50 Hz, `2`=60 Hz) live-verified on `ZH161.8.53.31` 2026-12-22.
  - `trans_cmd_string.cgi` `cmd=2101` (telnet) and `cmd=4000` (reboot) have extra special-case
    checks on `10.201.120.54`, though `cmd=2101&command=1/2` was already live-verified working on
    `10.201.120.54` on 2026-12-16.
  - New 4G LTE (`ML307X`) and ISP/sensor watchdog (`reset_isp`/`reset_sensor`) code added in
    `10.201.120.54`; no impact on WiFi/LAN CGI control.

#### Detection & push-path static equivalence (`ZH161.8.53.31` vs `10.201.120.54`, live proof open on `10.201.120.54`)

Raw binary comparison shows identical logic (shifted VAs) on every checked gate. `ZH161.8.53.31` passed a live detection/push smoke test on 2026-12-19 (see [alarms-and-recording.md](alarms-and-recording.md)), while **per `AGENTS.md` rule 4, `10.201.120.54` remains static equivalence only until tested live**:

| Mechanism | `ZH161.8.53.31` VA | `10.201.120.54` VA | Static verdict |
| --- | --- | --- | --- |
| IVS producer gate (`enable==5` or `night_vision_mode==2`) | `0x60dbe0..0x60dc1c` | `0x6142e0..0x61431c` | Identical logic, shifted |
| Consumer gate (`AlarmMainThreadProc`, `{5,6}` plan 1 or 0) | `0x4f3f08..0x4f3f58` | `0x4f56e8..0x4f5738` | Identical logic, shifted |
| `cmd=2017&command=2` `mark=` gate + raw unclamped store | `0x41c7a4..0x41c7cc` / `0x41ca88..0x41ca9c` | `0x41c858..0x41c880` / `0x41cb3c..0x41cb50` | Identical logic, shifted |
| `/tmp/push.ini` reader (`fgets(0x100)`, last-byte chop, `11..127` gate, fallback) | `0x4fb454..0x4fb528` / `0x4fca74` | `0x4fcc48..0x4fcd1c` / `0x4fe27c` | Identical logic, shifted |
| Empty `sp+0x16b0` fallback URL pre-check | `0x4fcf3c` / `0x4fc9c4` / `0x4fcd1c` | `0x4fe744` / `0x4fe1cc` / `0x4fe524` | Identical logic, shifted |
| Boot-loader `pushServer_mqtt.ini` `FILE*` bug (both branches leak, loads `pushServer.ini`) | `0x52fec8..0x52ff7c` | `0x532108..0x5321bc` | Identical bug, shifted |
| MQTT `<` version-gated overwrite check | `0x4b9e80..0x4b9e94` | `0x4ba240..0x4ba254` | Identical logic, shifted |
| `curl_easy_setopt` table (12 calls; zero TLS options, no `Expect:` strip, timeouts) | `0x4fcaec..0x4fcd14` | `0x4fe2f4..0x4fe51c` | Exact same 12 options & constants |
| Multipart shape strings (`notice` / `x:action`) | `0x771c18` / `0x771be8` | `0x77889c` / `0x77886c` | Identical |
| 20% bbox anti-stationary filter (`*20 * 0x51eb851f >> 37`) | `0x60dfb0..0x60e00c` | `0x6146b0..0x61470c` | Identical magic & shifts |
| TCP 9002 `0xA815AA55` frame-header builders | 5 sites (`0x4ec000`, `0x4ecf44`, `0x4ed028`, `0x4ed8bc`, `0x4ed958`) | 6 sites (`0x4ed7d0`, `0x4ee7f8`, `0x4ef128`, +1 media site) | Equivalent trailer/header layout |

Not separately re-analyzed on `10.201.120.54` (verify live): `TimingPlanProc` bit layout (`0x7fd9f000`) and full `trans_cmd_string` dispatch census.

### Future hardware & community cross-reference notes (unverified on our units)

- **Strobe / police-style alarm LED (`alarmLed`, cross-ref `alejandr003/CamReverse`)**:
  `trans_cmd_string.cgi?cmd=2109&command=0&alarmLed=<0|1>&` toggles the flashing red/blue alarm LED
  on outdoor models that have one (readback `alarmLedStatus` in `cmd=2109&command=2`). Do not
  expose as an enabled-by-default switch until a capability flag is identified (or keep
  disabled-by-default) so cameras without a strobe LED don't get a dead entity.
  Discrepancy flagged: [../cgi-reference.md](../cgi-reference.md) lists `alarmLed` under live-verified `2109`, while this note says unverified on our units. Do not change the status in either doc until checked live.
- **Battery / no-RTSP (`BMW1`-class) cameras (cross-ref `feletoch/-O-KAM-local-control-research`)**:
  - Some battery models report `support_Plaintext_Pwd=0` / `DualAuthentication=0` and expose no
    local RTSP/ONVIF ports; live H.264 video and `snapshot.cgi` can be pulled over the P2P tunnel
    directly if we ever add battery-camera support.
  - `trans_cmd_string.cgi?cmd=2106` (`lowPower`, sleep/AOV wake) is active on `BMW1` battery
    firmware (dead code on mains-powered `ZH161`).
  - Deep-sleep wake on battery cameras cannot be done locally (requires vendor cloud
    `liteos-master.eye4.cn`), so local-only operation requires keeping the camera powered/awake.
- **Battery `BW4-Plus` (`20.121.102.41`, static analysis + partial live verification 2026-12-28):**
  - **Narrowly live-verified (2026-12-28 across three units; see [../cgi-reference.md](../cgi-reference.md)):** `get_status.cgi` emits `result= 0;` plus `var result="ok";`, cloud-derived `security` + `doubleCheck` password candidate authenticates and `eye4_authentication.cgi` succeeds, direct LAN classic `PPPP` `livestream.cgi?streamid=10&substream=2&` delivers channel-1 media frames (`0x00` then `0x01`, zero drops) in both app-open and motion-wake runs with clean `streamid=16&substream=0&` stop, and `snapshot.cgi` over P2P returns empty (`0` bytes, no JPEG) in both runs. All other items below remain static-only / unverified live.
  - Platform: MIPS32r2 LE Linux (Ingenic T23Z, uClibc, `vp_project` main app).
  - **Dual P2P stacks & multi-key CS2 cipher (selected by cloud; NOT live-verified on BW4-Plus):** both classic `PPPP` (`cs2p2p`, UDP `32108`) and `HLP2P`
    (`hl_p2p`, UDP `65530`/`65531` + LAN TCP `65528`) are compiled in. The `cs2p2p` XOR-table cipher algorithm is identical to older builds (`okam/cipher.py`), but O-KAM Pro 3.0.43 and BW4-Plus `20.121.102.41` ship **five** distinct CS2 cluster keys (`vstarcam2018`, `vstarcam2019`, `vstarcam2021`, `veepai2023`, `veepai2024`, plus dynamic keys via unauthenticated `POST https://authentication.eye4.cn/getInitstring`) and **eight** `DAS-` `HLP2P` clusters (with virtual UIDs resolved via unauthenticated `GET https://vuid.eye4.cn?vuid=<uid>`). `cs2p2p_Run_recv_LanSearch` silently drops `F1 30` probes encrypted with the wrong key. Both listener threads call `https://vuid-<area>.eye4.cn` and require HTTP `200` (`type=1` starts `PPPP`, `type=2` starts `HLP2P`) before initializing P2P. If a unit is assigned `HLP2P`, UDP `32108` is never bound. Client-side five-key probing in `discovery.py`/`OkamSession` and `vuid.eye4.cn`+`getInitstring` enrichment are implemented within existing timeout budgets, but remain **unverified live** on BW4-Plus or any non-`vstarcam2019` unit; whether all eight `DAS-` clusters share identical `HLP2P` UDP `65530` wire framing and encryption beyond the live-verified `10.201.120.54` build is also **unresolved / unverified live**.
  - **Readiness handshake note:** `cs2p2p` follows the standard `F1 42` (`P2pRdy`) / `F1 43` (`P2pRdyAck`) state machine; `OkamSession` now acknowledges received `F1 42` frames with encrypted `F1 43 00 00` (unverified live on BW4-Plus).
  - **Ephemeral `PPPP` listen socket:** even under `type=1`, `cs2p2p_Run_recv_LanSearch` only binds
    UDP `32108` during each 60 s `cs2p2p_PPPP_Listen_Do` window and closes it on every return
    (session accepted, timeout, error, or break).
  - **No local RTSP / ONVIF / NVR / external httpd:** no `libOnvif.so`, no `httpd`/`boa`, no
    `10554`/`10555`/`10080`/`9001`/`554` listeners; `get_params.cgi` hardcodes
    `onvif_support_enable=0`, and `"need achieve onvif param parse"` is unreferenced. `vp_session_web`
    is an internal socket (port `81`/`8081` or config). 86 CGIs total (81 in dispatch table + 5
    inline in `vp_cgi_parse`, incl. `snapshot.cgi`, `livestream.cgi`, `audiostream.cgi`; omits
    `get_rtsp.cgi`, `get_onvif.cgi`, `set_onvif.cgi`, `get_misc.cgi`, `get_alarmlog.cgi`,
    `get_log.cgi`). Inline `snapshot.cgi` was live-verified returning empty (`0` bytes, no JPEG)
    over P2P in both app-open and motion-wake runs (2026-12-28; see
    [../cgi-reference.md](../cgi-reference.md)), so still capture cannot rely on `snapshot.cgi`.
  - **Auth / `DualAuthentication` / `ExUser`:** `support_Plaintext_Pwd` is hardcoded `0` in
    `get_status.cgi`. Struct field `+0x1d8` is `ExUserSwitch` (written by `set_users.cgi` when
    `pwd_change_realtime` is sent; read by `get_status.cgi` to emit `DualAuthentication=0` or `2` +
    `ExUserSwitch=1`). `vp_cgi_check_user_and_pass` accepts only `admin` + Owner password (no
    `ExUser` code `254` login path). `eye4_authentication.cgi` checks Owner password directly.
  - **Wake & MQTT roles:** TCP `32320` (`liteos-master(-<area>).eye4.cn`) uses 4-byte BE length
    prefix + JSON + sorted-key HMAC-SHA1 Base64 signatures (same framing/signing scheme as the
    Android app's wakeup client, with distinct device-role vs client-role keys). After
    `getNodeInfo` (saved to `VP_EYE4_NODE`) and `register`, `wakeup_key`, `token`,
    `heartRate_sleep`, and `heartRate_activation` are offloaded to the AIC8800 WiFi SoC
    (`vp_lpc_keepalive`) so the main CPU can sleep; wake triggers a 40 s active window (or 3 s
    sleep delay after all P2P sessions close). `mqtt-gateway-lowpower(-1..4).eye4.cn` is the
    separate cloud control/binding/shadow/LPC MQTT broker. `cmd=2106` (`lowPower`) is active.
  - **Next live test (issue #2):** probe `HLP2P` (`UDP 65530` beacon/unicast + check TCP `65528`),
    retry `PPPP` (`32108`) across a fresh wake window (0-60 s) rather than only during active live
    view, check TCP `81`/`554`/`8081`/`9001`/`10080`/`10554`/`10555`/`65528`, confirm `DAS-`
    `HLP2P` stack assignment / genericity, and verify remaining unverified items (`substream=2` vs
    `substream=4` semantics, live video codec & `ffmpeg` decode on HA hosts, five-key CS2 probing /
    `F1 42` -> `F1 43` readiness ack, `PPPP` probe-session reuse, `current_users` buffer bug,
    `irled_pwm_ctrl`/`param=5`/`param=3`/`param=102` traps, and `cmd=2106`).
  - **P2P channel-1 snapshot cache & live-view proxy (implemented; direct LAN ch1 delivery/stop & empty `snapshot.cgi` live-verified 2026-12-28 on `20.121.102.41`; codec/`ffmpeg` HA decode, HA live-view playback & `substream` semantics still open):**
    - `okam/session.py` demuxes classic `PPPP` channel-1 (`d1 01`) `0xa815aa55` frames (32-byte
      header, skips AI metadata trailer when `ext_flag == 0x64`) with explicit bounds:
      `MEDIA_QUEUE_MAX_FRAMES=64`, `MEDIA_QUEUE_MAX_BYTES=4 MiB` (drop-oldest),
      `MEDIA_BUFFER_MAX_BYTES=4 MiB` (reassembly & OOO byte cap), `MEDIA_OOO_MAX_PACKETS=64`
      (dedupe + 16-bit seq wraparound + out-of-order reassembly; unbuffered overflow left unACKed
      so the camera retransmits), `MAX_MEDIA_FRAME_BYTES=8 MiB` (effective total
      `32 + length + ext_len <= 4 MiB`), DRW ACK on `d1 01`, bounded stale drain (`256` packets /
      `0.1 s`), and `0.8 s` control CGI retransmit under ch1 flood. When `capture=False`, ch1 DRW
      packets are ACKed without buffering.
    - `okam/livestream.py` sends `livestream.cgi?streamid=10&substream=2&` (enabling ch1 capture
      before sending) and `livestream.cgi?streamid=16&substream=0&` on teardown only when started,
      skips audio frames (`6 <= frame_type < 16`), inspects 3-byte/4-byte Annex-B start codes for
      both H.264 (SPS `7`, PPS `8`, IDR `5`, slice `1`) and single-layer HEVC (VPS `32`, SPS `33`,
      PPS `34`, IDR/CRA `19..21`, TRAIL `0..1`) with `frame_type in (0x10, 0x11)` tie-breaker,
      enforces `DEFAULT_SNAPSHOT_MAX_FRAMES=10` / `DEFAULT_SNAPSHOT_TIMEOUT=6.0 s` /
      `MAX_DECODE_INPUT_BYTES=4 MiB`, maintains `PreambleCache` (`MAX_PREAMBLE_BYTES=1 MiB`,
      `MAX_SCAN_BYTES=4 MiB`) for newest SPS/PPS/(VPS)+IDR units, builds safe `ffmpeg` MPEG-TS
      remux argv (`-c:v copy -f mpegts`, `shell=False`) with `terminate_muxer` (`2.0 s` term /
      `2.0 s` kill), and decodes Annex-B IDR bundles to JPEG via `ffmpeg`
      (`DEFAULT_FFMPEG_TIMEOUT=5.0 s`, clean `None` degradation when `ffmpeg` is absent).
    - `okam/liveview_proxy.py` runs an experimental stdlib `asyncio` loopback HTTP MPEG-TS server
      (`LoopbackLiveViewServer`, strictly `127.0.0.1:0`, `reuse_address=False`) backed by a
      refcounted `LiveViewSessionManager`:
      - Single dedicated `OkamSessionMediaSource` owned exclusively by the pump thread (never
        `coordinator._session`, never holding `coordinator._lock`), fanning out one shared
        `ffmpeg -c:v copy -f mpegts` subprocess across concurrent HTTP viewers (caching PAT/PMT
        for late joiners).
      - `stream_source()` is strictly lazy (no P2P session opens until an authorized HTTP `GET`
        arrives) and returns a stable HTTP Basic Auth URL
        `http://okam:<token>@127.0.0.1:<ephemeral>/stream/live.ts` so Home Assistant's `stream`
        credential redactor masks the token in logs automatically and Home Assistant's cached
        `Stream.source` stays valid across idle teardowns and internal pump restarts (the server
        also accepts a `?token=` query fallback).
      - One `secrets.token_urlsafe(32)` token is minted per `LoopbackLiveViewServer` lifetime on
        `start()`, verified in constant time via `hmac.compare_digest()`, does not expire while
        unused (`DEFAULT_UNUSED_TOKEN_TTL=0.0`, retained for signature compatibility only), stays
        valid across idle teardowns and pump restarts (with internal `_generation` counters used
        solely for pump/timer fencing), is cleared only on `LoopbackLiveViewServer.close()` (which
        cancels active client handler tasks before `wait_closed()` so entity removal does not block
        on open viewers, while `camera.py` also clears and stops any cached `self.stream`), and is
        never logged or exported (`diagnostics.py` redacts `stream_source`/`stream_url` and exports
        token-free `liveview` summary counters).
      - Explicit server and queue bounds: `DEFAULT_MAX_HTTP_CONNECTIONS=16`,
        `DEFAULT_MAX_ACTIVE_VIEWERS=8`, `MAX_HTTP_HEADER_BYTES=16 KiB`,
        `MAX_HTTP_TARGET_BYTES=512`, `HTTP_READ_TIMEOUT=5.0 s`, `HTTP_WRITE_TIMEOUT=5.0 s`,
        per-client drop-oldest `ClientQueue` (`DEFAULT_CLIENT_MAX_CHUNKS=16`,
        `DEFAULT_CLIENT_MAX_BYTES=512 KiB`), `DEFAULT_PREAMBLE_WAIT_TIMEOUT=5.0 s`,
        `MAX_ARCHIVED_CLIENT_STATS=32`, and `STDERR_TAIL_MAX_BYTES=4096`.
      - Idle teardown fires after `DEFAULT_LIVEVIEW_IDLE_SECONDS=20.0 s` with zero viewers and
        zero snapshot holders; in Home Assistant, the `stream` worker holds the HTTP connection
        open for ~5 minutes after frontend close before disconnecting, so the camera remains awake
        for that hold window plus the 20 s idle grace.
      - When live view is active, `camera.py` calls
        `grab_snapshot_bundle(timeout=2.0, allow_start=False)` to reuse the live session's
        `PreambleCache` without ever implicitly starting a live-view session for a snapshot; if
        inactive or stopped concurrently, it falls back to a short-lived dedicated PPPP grab.
    - `okam/snapshot_cache.py` & `okam/placeholders.py`: in-memory per-camera `SnapshotCache`
      (`DEFAULT_SNAPSHOT_CACHE_TTL=10.0 s`, `MAX_SNAPSHOT_CACHE_TTL=30.0 s`, single-flight
      coalescing via `asyncio.shield`, stale-on-error serving up to
      `DEFAULT_SNAPSHOT_GRACE_SECONDS=300.0 s` / 5 min, `DEFAULT_SNAPSHOT_CACHE_MAX_BYTES=16 MiB`
      LRU eviction; failures never cached; token-free `snapshot_cache` counters in diagnostics).
      Pure-stdlib `960x540` sleeping/waking placeholder PNGs (`placeholders.py`) serve as
      fallbacks in `resolve_for_state(..., allow_wake=False)`. Sleeping/waking low-power
      cameras now stay `available` in Home Assistant (cached still or placeholder) instead
      of going `unavailable`; only reported powered-off / low-battery-off / offline states
      are unavailable. An opt-in, experimental cloud wake client is implemented
      (`okam/wake.py` + `wake_store.py`, SHA-256-pinned SDK key fetch cached privately,
      single-flight coordinator orchestration, LAN-authoritative reachability probe,
      live-view pre-acquire hook, poll deferral while streaming, and one bounded
      mid-view re-wake per viewing session) but is not yet live-verified in-integration
      on hardware. Per-camera caches share one process-wide `96 MiB` budget
      (`DEFAULT_GLOBAL_MAX_TOTAL_BYTES`, cross-cache LRU).
    - `camera.py` gates on closed RTSP ports (`10554..10558`) plus `support_Plaintext_Pwd=0` or
      non-zero `support_low_power` (ignoring the stubbed `support_rtspTls=1`), creating a single
      `OkamP2PSnapshotCamera`, or two entities sharing one `LensHub` connection when a classic
      `PPPP` camera reports `support_mutil_sensor_stream >= 2` (or a second lens entity is already
      registered; dual-lens interleaving observed on one author O-KAM dual-lens PTZ+fixed battery
      camera without RTSP, firmware reported `0.0.0.0`, Home Assistant `2026.12.3`, tested
      2027-01-01 on `v0.3.7` base, with earlier checks on `v0.3.6`). Entities expose
      `CameraEntityFeature.STREAM` on classic `PPPP` when host `ffmpeg`
      is found, otherwise `CameraEntityFeature(0)`; serialized snapshot grabs via `asyncio.Lock`;
      stills never wake the camera, but tapping live view can wake it when cloud wake is
      opted in, and background polling pauses while a live view is streaming. `HLP2P` non-zero channel framing remains unverified, so `HLP2P`
      no-RTSP entities report `available=False` with no stream, and `session.py`/`livestream.py`/
      `liveview_proxy.py` refuse `HLP2P` channel-1 capture.
    - **Parameter deviation noted statically:** on `BW4-Plus` `vp_project` (`0x432fa8`,
      `cid=0x3002`, `resp=0x6037`), `0 <= substream < 4 || substream == 100` logs main stream
      (`chn=0`, vs `substream >= 4` for sub stream `chn=1`), whereas mains `10.201.120.x (build .45)`
      routes `0`/`1` to stream 1, `3`/`4` to stream 0, and skips `2`. `streamid=16` clears
      `0xee01`/`0xee02` regardless of `substream`. Channel-1 write path is confirmed in `BW4-Plus`
      (`0x4317c0` -> `channel=1`).
    - **Live status (2026-12-28 on `20.121.102.41`):** direct LAN PPPP channel-1 delivery
      (`frame_type` `0x00` then `0x01`, zero drops, clean stop) and empty `snapshot.cgi` (`0`
      bytes, no JPEG) are confirmed in both app-open and motion-wake runs (see
      [../cgi-reference.md](../cgi-reference.md)). **Still open:** live video codec (`h264` vs
      `hevc`), `substream=2` vs `substream=4` stream/resolution difference, `ffmpeg` JPEG decode
      and Home Assistant MPEG-TS live-view playback end-to-end on real hardware, and `HLP2P`
      channel-1 framing.

#### Static feature diff: `BW4-Plus` (`20.121.102.41` `vp_project`) vs mains (`10.201.120.x (build .45)` `encoder`)  -  unverified live

Binary comparison of CGI dispatch tables (stride 44: `102` entries in `10.201.120.x (build .45)` vs `81` in
`20.121.102.41`), `get_status.cgi` handlers, `camera_control.cgi`, `trans_cmd_string.cgi`, and
Ingenic ISP wrappers:

| Area | Verdict | Static diff summary |
| --- | --- | --- |
| CGI inventory | Different | `113` unique bare `*.cgi` strings in `10.201.120.x (build .45)` (`102` tabled + `11` non-tabled) vs `86` in `20.121.102.41` (`81` tabled + `5` inline); `62` shared. All `21` CGIs called by `okam_local` exist on `BW4-Plus` (`get_rtsp.cgi`, `get_onvif.cgi`, `set_onvif.cgi`, `get_misc.cgi`, `get_apwifi.cgi`, `get_alarmlog.cgi`, `get_log.cgi` are mains-only; `get_dashboard.cgi`, `set_led_status.cgi`, `get/set_led_conf.cgi`, battery/sensor CGIs are `BW4-Plus`-only). `irled_pwm_ctrl.cgi`, `set_debug_alarm.cgi`, `set_debug_at.cgi`, and `wifi_scan.cgi` differ in table `cid`/`resp_id`. |
| `get_status.cgi` flags & telemetry | Different | `BW4-Plus` emits `result= 0;\r\nvar result="ok";\r\n` (live-verified on `20.121.102.41` 2026-12-28 in [../cgi-reference.md](../cgi-reference.md); `get_params.cgi`, `set_users.cgi`, `set_ipc_binding_info.cgi` remain static-only), overwriting `result` to `"ok"` in keep-last key/value parsers; `okam_local` accepts `"0"` or `"ok"` via `is_ok_result()`. `BW4-Plus` also hardcodes `support_Plaintext_Pwd=0`, `sys_cpu=50`, `support_rtspTls=1` (no RTSP server exists), emits `sys_mem_used`/`sys_mem_free` in KiB (`sysinfo()` bytes `>> 10`), and has a buffer-offset bug where `current_users`/`max_support_users` (and `cameraMode`/`OEM_CODE`) overwrite each other instead of advancing the output cursor (static-only). `10.201.120.x (build .45)` does not emit `var result="ok";`, `support_Plaintext_Pwd`, or `app_version`, and emits `customer_code` (renamed `customerCode` on `BW4-Plus`). |
| Image params (`camera_control.cgi`) | Same core / traps | Both link the same Ingenic T23Z ISP layer (`IMP_ISP_Tuning_SetBrightness`/`SetContrast_internal`/`SetSaturation`/`SetSharpness_internal`/`SetBcshHue`, `contrastjudge` callback only). Brightness (`param=1`), contrast (`param=2`), saturation (`param=8`), hue (`param=9`), and reset (`param=7` -> `128`) all pass `value & 0xff` (`0..255`, no clamp). **Traps on `BW4-Plus`:** `param=5` (flip/mirror) silently ignores `1` and `2` (only `0` and `3` act); `param=3` (anti-flicker) rotates `0->1, 1->2, else->0` before calling the ISP helper (verify live); `param=102` (synthetic alarm probe) is absent (silent `ok`); `param=24`/`25` (mic/speaker) scale `0..31` by `31.0` and gate on hardware flags. |
| Night modes & starlight | Same 3 modes / no starlight | **No starlight / black-light mode** exists in either binary (`0` string hits). `BW4-Plus` `vp_capability_night_mode.c` implements only `night_vision_mode` `0` (IR/B&W), `1` (full color via white LED, optional schedule via `param=37`), and `2` (smart: IR -> 10 s white LED on detection), switching sensor FPS between `15` (day) and `10` (night). `cmd=4106` (`black_mode`) is stored/echoed with zero readers; `param=35` is an unimplemented stub. `support_full_color_night_vision_mode` is runtime config-driven on `BW4-Plus` (`wLed.Have==1 && wLed.PureWhiteLight==0` -> `wLed.Color==1`), whereas `10.201.120.x (build .45)` emits `1` whenever `wLed.Have==1 && wLed.PureWhiteLight==0`. |
| Lights, IR PWM & siren | Different / stubs | `set_whiteled_value.cgi` adds `ledtimes` (auto-off timer) on `BW4-Plus`; both hardcode `manual_light_status=0` in `get_status.cgi` when PWM is enabled (`get_whiteled_value.cgi` returns `light`). `irled_pwm_ctrl.cgi` write (`common=1`) is a **dead stub** on `BW4-Plus` (saves config, logs unimplemented error, omits `var value=` echo). `cmd=2109` `alarmLed` drives GPIO `25` when equipped; `get_led_conf.cgi`/`set_led_conf.cgi` are empty stubs; `set_led_status.cgi` toggles `red`/`blue` GPIOs. Both `siren` and white LED suppress output when battery `< 20%`. |
| PIR / AOV & PTZ | `BW4-Plus`-only / diff | `cmd=2106` (`lowPower`, PIR sensitivity/distance/interval, `SleepCheckInterval*`, `LingerCheckInterval*` with a bug writing `LingerCheckIntervalSDuration` to the switch field, `Smart_Electricity_*`, `AOV_mode_enable`, `PowerSwitch`, `DvModeSleepSwitch`, `pirPushSwitch*`, `batteryLevel`) and `cmd=2131` (`DevActiveTime`) are active on `BW4-Plus` and absent in `10.201.120.x (build .45)`. `decoder_control.cgi` on `BW4-Plus` does not read `onestep`, gates on privacy flag, supports dual-motor `channel`, and `haveMotor` is dynamic (`0..3`). `set_wifi.cgi` reads only `ssid`, `wpa_psk`, and `area` (ignores `authtype`). `set_alarm.cgi` ignores `alarm_audio`. |
| Auth & setup modes | Different | `BW4-Plus` cannot use Keep-App (`ExUser` code `254`): `support_Plaintext_Pwd=0`, no `ExUser` login branch, and `eye4_authentication.cgi` checks Owner password directly (ignoring `loginToken`, unlike `10.201.120.x (build .45)`). `set_users.cgi` and `set_ipc_binding_info.cgi` match adoption parameter requirements, but `set_users.cgi` never starts RTSP/ONVIF. |

*(Static confirmation of the erratum above: in `10.201.120.x (build .45)`'s dispatch table at `0x85f140`, `restore_factory.cgi` is `0x4159d0` and `set_formatsd.cgi` is `0x43b624`. Do not change `AGENTS.md` rule 9 or [../cgi-reference.md](../cgi-reference.md) until reconciled in a dedicated update.)*

### Device logs & debug artifacts (firmware analysis)

- **`get_log.cgi` (`0x42bcb8`)**: takes no query params; returns `var logcnt=N; var log_text="...";`
  from a 500-line x 128-byte rolling buffer stored in `/system/param/log0.txt` and `log1.txt`
  (tracked by `/system/param/logcnt.txt`). No telnet required; candidate for sanitized HA
  diagnostics export later.
- **Telnet debug files written by firmware**: `/tmp/dmesg.txt`, `/tmp/ps.txt`, `/tmp/cpumem.txt`,
  `/tmp/wifilog.txt` (`wpa_supplicant` output), `/tmp/ethdhcp.txt`, `/tmp/dhcpeth.txt`,
  `/tmp/mount.txt`, `/tmp/veepai_vuid.txt`, `/mnt/sda0/sd_dbg.txt`. Raw log stream is `/dev/logdev`.
- **`set_debug_mode.cgi` (`0x4319d8`)**: does **not** change log verbosity; toggles a
  `/proc/net/route` debug flag (`0x90f974`).

## Next test

- Binary-verify the `0x43b624` / `0x4159d0` dispatch slots and the 102 vs 77 endpoint count, then update [../cgi-reference.md](../cgi-reference.md) and `AGENTS.md` rule 9 in the same change.
- Run the second-firmware live detection/push proof on `10.201.120.54` (test plan in [alarms-and-recording.md](alarms-and-recording.md)).
- Live-check `alarmLed` strobe on a unit that has one; identify a capability flag before exposing any entity.
- `BMW1` and remaining `BW4-Plus` (`20.121.102.41`) battery notes stay static/community cross-refs until live-verified on real hardware (beyond the 2026-12-28 live results in [../cgi-reference.md](../cgi-reference.md), still pending: `substream=2` vs `substream=4` semantics, live video codec, `ffmpeg` JPEG decode & Home Assistant live-view MPEG-TS playback on real hardware, `HLP2P` ch1 framing, `BW4-Plus` stack assignment, five-key CS2 probing / `F1 42` -> `F1 43` readiness ack, wake-window UDP `32108` timing, `PPPP` probe-session reuse, `DAS-` `HLP2P` cluster genericity, `current_users` buffer bug, and `irled_pwm_ctrl`/`param=5`/`param=3`/`param=102`/`cmd=2106` behavior).
