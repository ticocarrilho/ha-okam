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
| Two-way audio & talk-back | [`research/audio-and-talkback.md`](research/audio-and-talkback.md) | Unverified live | Uplink (ch3) and downlink (ch1 muxed with video, `0xa815aa55` 32 B header) mapped statically: downlink requires `audiostream.cgi?streamid=7&` (`slot+5556=1`, likely with `livestream.cgi?streamid=10&substream=<N>&` for `slot+72=1`), emits 160 ms G.711 A-law (`type=7` 8 kHz `1280` B or `type=12` 16 kHz `2560` B; legacy `type=6` ADPCM `512` B); no firmware half-duplex mute during ch3 talk (app enforces one-way option); open: live `PPPP` uplink/downlink tests (`substream=1` audio carriage), HLP2P `0x0d` ch1/ch3 wire wrapping, idle sample rate (8 vs 16 kHz), AEC behavior, `cmd=2135` live test |
| CGI control params & `trans_cmd` | [`research/control-and-params.md`](research/control-and-params.md) | Partially open | `param=1/2/3/8/34`, `cmd=4109` (`osd_12h_mode`), and `irled_pwm_ctrl.cgi` live-verified in `cgi-reference.md`; hue (`9`, custom ioctl `0xc01056c6`) and zoom (`30/31/32`, write-only `0xc0e958`) have no effect on `ZH161.8.53.31`; no firmware cloud/P2P/relay/streaming block toggles (WAN block via router only); open: `param=7` live readback, stream-param inertness cause, patrol stop `26-29`, `2126` `sensitive` direction, `sdtotal`/`sdfree` units, `4100`/`4101`/`4102` (`4117` forbidden!) |
| Provisioning, Wi-Fi & auth | [`research/provisioning-wifi-auth.md`](research/provisioning-wifi-auth.md) | Partially open | `set_wifi.cgi` `authtype=4` association (`ZH161.8.53.31`, 2026-12-23), multi-camera WiFi join via one cloud-free `"RS"` QR payload / `"U"` (owner live test, 2026-12-24), and `f1 41` PPPP discovery reply format/stability across reboot + routed unicast (`ZH161.8.53.31`, single unit, 2026-12-24) verified in `cgi-reference.md`; PPPP DHCP dedupe implemented via namespaced `ppp_fingerprint`; static + live cross-subnet PPPP probe: no firmware subnet lock (`INADDR_ANY:32108`), `f1 41` replies from ephemeral port `10000..29999` (likely dropped by stateful NAT/firewall or UDP `32108` filter while ICMP/TCP/HLP2P `65530` pass), no HLP2P server in `ZH161.8.53.31`; open: PPPP fingerprint cross-device uniqueness + cloud UID relation, PPPP probe-session reuse during cloud matching, same-subnet UDP `32108` confirmation, AP/BLE `area=0` cloud-free check, same-subnet HA auto-rediscovery end-to-end, `authtype=2/3/5`, open-network reconnect, `enable=0` |
| Cross-firmware, hardware & debug | [`research/firmware-and-hardware.md`](research/firmware-and-hardware.md) | Reference / errata | Detection/push static parity confirmed (`10.201.120.54` live proof open); **Erratum:** verify `0x43b624` vs `0x4159d0` (`AGENTS.md` rule 9); `102` vs `77` CGI count; strobe LED, `BMW1`, & static-only `BW4-Plus` (`20.121.102.41` vs mains `10.201.120.x (build .45)` diff: dual `PPPP`/`HLP2P`, 5-key CS2 / 8 `DAS-` `HLP2P` cluster genericity unverified live, no RTSP/ONVIF/starlight, `irled_pwm_ctrl`/`param=5`/`param=102` traps, `get_status` `var result="ok"` & `current_users` bug unverified live, `cmd=2106` active, Owner-only auth) notes; debug logs |

## Status legend

- **Open / unverified live:** firmware analysis or hypothesis awaiting live hardware test.
- **Partially open:** some items moved to `cgi-reference.md`; open sub-items remain linked.
- **Blocked:** known blocker on current test hardware; lead retained for other models/paths.
- **Reference / errata:** static comparisons, debug artifacts, or doc discrepancies to reconcile.
