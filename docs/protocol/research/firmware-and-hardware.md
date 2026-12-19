# Cross-firmware, hardware & debug

## Status

Reference / errata. Static comparisons and community cross-refs, unverified on our units where noted. Contains one prominent erratum that must stay flagged until binary-verified.

## Open question

- Which factory-reset handler address is correct: `0x43b624` vs `0x4159d0` assignments?
- Is the CGI endpoint count 102 or 77?
- Strobe LED (`alarmLed`) on current units, and `BMW1` battery-camera behavior?

> **ERRATUM - dispatch-table anchors (do NOT change either doc's claim until binary-verified):** In the main 102-entry CGI dispatch table (`.data` @ `0x85f140`, stride 44), `0x43b624` is the `set_formatsd.cgi` table slot and `0x4159d0` is `restore_factory.cgi` (`CgiRestoreFactory`); verify before updating `AGENTS.md` rule 9. This conflicts with [../cgi-reference.md](../cgi-reference.md) and `AGENTS.md` rule 9, which say `0x43b624` = P2P `restore_factory.cgi` (keeps WiFi) and `0x4159d0` = HTTP `cgicontrol.c` handler (wipes WiFi). Keep flagged prominently until binary-verified; do not silently change either doc.

## Findings / what was tried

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
  - `camera_control.cgi?param=3` (anti-flicker): still unvalidated/masked to a byte on both builds,
    but `10.201.120.54` persists it to flash via `0x482c64` + `0x434710`. Accepted enum values still
    need a live readback test.
  - `trans_cmd_string.cgi` `cmd=2101` (telnet) and `cmd=4000` (reboot) have extra special-case
    checks on `10.201.120.54`, though `cmd=2101&command=1/2` was already live-verified working on
    `10.201.120.54` on 2026-12-16.
  - New 4G LTE (`ML307X`) and ISP/sensor watchdog (`reset_isp`/`reset_sensor`) code added in
    `10.201.120.54`; no impact on WiFi/LAN CGI control.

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
- Live-check `alarmLed` strobe on a unit that has one; identify a capability flag before exposing any entity.
- `BMW1` battery notes remain community cross-refs until a battery unit is available for live testing.
