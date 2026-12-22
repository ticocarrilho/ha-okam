# Open protocol research (index)

Unverified protocol notes, firmware-analysis leads, and open questions live in topic files under
[`research/`](research/). Findings are documented through firmware analysis and behavioral testing
for interoperability; no proprietary firmware binaries or copyrighted source code are distributed.

- **Unverified by default:** do not treat topic files here as confirmed live behavior unless noted.
- **Single source of truth:** verified facts live only in [`cgi-reference.md`](cgi-reference.md)
  (or [`cloud-import.md`](cloud-import.md)) with firmware version and date (`AGENTS.md` rule 4).
  Topic files hold only open questions, what was tried, next live tests, and links to verified docs.
- **Contributing / agents:** update the matching topic file under `research/` (no new sections in
  this index; no numeric section IDs). Update the status table below in the same change.
- **User-facing roadmap:** planned HA features belong in [`README.md`](../../README.md), not here.

## Topics

| Topic | File | Status | Key open question / blocker |
|---|---|---|---|
| Alarm event delivery & SD recordings | [`research/alarms-and-recording.md`](research/alarms-and-recording.md) | Partially open | Local detection (`/tmp/push.ini`, Owner-only, experimental) implemented and smoke-verified on `ZH161.8.53.31` (2026-12-19: `command=11` live keys, sha-verified install, `action=40` probe, natural `action=41`, port 23 closed); open live tests: stock-app stomp, reboot blackout/mid-day survival, `sensitive`/30s lockout sweep, HTTPS sidecar, `motion_armed=0`, factory-reset empty `pushServer.ini`, fw `10.201.120.54`; TCP 9002 `+0x14` (`flag=1` wire visibility disputed) untested live |
| ONVIF `10080` capabilities | [`research/onvif.md`](research/onvif.md) | Partially open | Events dead on `VE6...` (`third_mqtt` + dead flag, no PullPoint/metadata, `CellMotion` only); test `GotoPreset`/`SetPreset`/`GotoHomePosition`/`SetImagingSettings`/`SetSystemDateAndTime` in Keep-App mode |
| Two-way audio & talk-back | [`research/audio-and-talkback.md`](research/audio-and-talkback.md) | Unverified live | Reconcile P2P ch3 header length & `cmd=2109` conflict; live-test IMA-ADPCM + `cmd=2135` + `callstatus.cgi` |
| CGI control params & `trans_cmd` | [`research/control-and-params.md`](research/control-and-params.md) | Partially open | `param=1/2/3/8/34`, `cmd=4109` (`osd_12h_mode`), and `irled_pwm_ctrl.cgi` live-verified in `cgi-reference.md`; hue (`9`, custom ioctl `0xc01056c6`) and zoom (`30/31/32`, write-only `0xc0e958`) have no effect on `ZH161.8.53.31`; no firmware cloud/P2P/relay/streaming block toggles (WAN block via router only); open: stream-param inertness cause, patrol stop `26-29`, `2126` `sensitive` direction, `sdtotal`/`sdfree` units, `4100`/`4101`/`4102` (`4117` forbidden!) |
| Provisioning, Wi-Fi & auth | [`research/provisioning-wifi-auth.md`](research/provisioning-wifi-auth.md) | Unverified live | AP/BLE `area=0` cloud-free check; `set_wifi.cgi` (`authtype=5`, `enable=0` SSID wipe); static `GetUserPri` notes |
| Cross-firmware, hardware & debug | [`research/firmware-and-hardware.md`](research/firmware-and-hardware.md) | Reference / errata | Detection/push static parity confirmed (`10.201.120.54` live proof open); **Erratum:** verify `0x43b624` vs `0x4159d0` (`AGENTS.md` rule 9); `102` vs `77` CGI count; strobe LED & `BMW1` notes; debug logs |

## Status legend

- **Open / unverified live:** firmware analysis or hypothesis awaiting live hardware test.
- **Partially open:** some items moved to `cgi-reference.md`; open sub-items remain linked.
- **Blocked:** known blocker on current test hardware; lead retained for other models/paths.
- **Reference / errata:** static comparisons, debug artifacts, or doc discrepancies to reconcile.
