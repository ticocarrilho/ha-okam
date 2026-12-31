# Open protocol research (index)

**Developer documentation.** For camera setup, see the [Setup guide](../setup-guide.md).

Unverified protocol notes, firmware-analysis leads, and open questions live in topic files under
[`research/`](research/). Observations are documented through firmware analysis and behavioral testing
for interoperability; no proprietary firmware binaries or copyrighted source code are distributed.

- **Unverified by default:** do not treat topic files here as confirmed live behavior unless noted.
- **Single source of truth:** verified facts live only in [`cgi-reference.md`](cgi-reference.md)
  (or [`cloud-import.md`](cloud-import.md)) with firmware version and date (`AGENTS.md` rule 4).
  Topic files hold only open questions, what was tried, next live tests, and links to verified docs.
- **Contributing / agents:** update the matching topic file under `research/` (no new sections in
  this index; no numeric section IDs). Update the status table below in the same change.
- **User-facing roadmap:** planned HA features belong in [`features-and-roadmap.md`](../features-and-roadmap.md), not here.

## Topics

| Topic | File | Status | Key open question / blocker |
|---|---|---|---|
| Alarm event delivery & SD recordings | [`research/alarms-and-recording.md`](research/alarms-and-recording.md) | Partially open | Local detection (`/tmp/push.ini`, Owner-only, experimental) implemented and smoke-verified on `ZH161.8.53.31` (2026-12-19: `command=11` live keys, sha-verified install, `action=40` probe, natural `action=41`, port 23 closed); open live tests: stock-app stomp, reboot blackout/mid-day survival, `sensitive`/30s lockout sweep, HTTPS sidecar, `motion_armed=0`, factory-reset empty `pushServer.ini`, fw `10.201.120.54`; TCP 9002 `+0x14` (`flag=1` wire visibility disputed) untested live |
| ONVIF `10080` capabilities | [`research/onvif.md`](research/onvif.md) | Partially open | Events dead on `VE6...` (`third_mqtt` + dead flag, no PullPoint/metadata, `CellMotion` only); test `GotoPreset`/`SetPreset`/`GotoHomePosition`/`SetImagingSettings`/`SetSystemDateAndTime` in Keep-App mode |
| Two-way audio & talk-back | [`research/audio-and-talkback.md`](research/audio-and-talkback.md) | Partially open | Uplink (ch3) and audio downlink (ch1 muxed with video, `0xa815aa55` 32 B header) mapped statically (unverified live); direct LAN PPPP ch1 `livestream.cgi` video delivery (`0x00`/`0x01` frames, clean stop) live-verified on `BW4-Plus` `20.121.102.41` (2026-12-28, in `cgi-reference.md`), and `session.py`/`livestream.py`/`liveview_proxy.py`/`snapshot_cache.py` implement bounded PPPP ch1 demux + cached H.264/HEVC Annex-B snapshot grab + experimental loopback MPEG-TS live-view proxy via `ffmpeg` (`substream=2` default vs mains `0/1`/`3/4` deviation; audio frames skipped); open: live `PPPP` uplink/audio-downlink tests (`audiostream.cgi?streamid=7&`, `substream=1` audio carriage), live codec/`ffmpeg` decode, HA live-view playback & `substream` semantics, HLP2P `0x0d` ch1/ch3 wire wrapping, idle sample rate (8 vs 16 kHz), AEC behavior, `cmd=2135` live test |
| CGI control params & `trans_cmd` | [`research/control-and-params.md`](research/control-and-params.md) | Partially open | `param=1/2/3/8/34`, `cmd=4109` (`osd_12h_mode`), and `irled_pwm_ctrl.cgi` live-verified in `cgi-reference.md`; hue (`9`, custom ioctl `0xc01056c6`) and zoom (`30/31/32`, write-only `0xc0e958`) have no effect on `ZH161.8.53.31`; no firmware cloud/P2P/relay/streaming block toggles (WAN block via router only); moved unverified items from `cgi-reference.md`: motor cmd `84` (static-only no-op), `2101` (`\x00`-prefix observation; `10.201.120.54` telnet toggle live-verified), `2161` (echo-only), `2108`, `2123`, `2134` (not dispatched in `CgiGeneralTransor`), `2135`, `2204`, `2400`/`2401`, `2106` (dead on `ZH161`); open: `param=7` live readback, stream-param inertness cause, patrol stop `26-29`, `2126` `sensitive` direction, `sdtotal`/`sdfree` units, `4100`/`4101`/`4102` (`4117` forbidden!) |
| Provisioning, Wi-Fi & auth | [`research/provisioning-wifi-auth.md`](research/provisioning-wifi-auth.md) | Partially open | `set_wifi.cgi` `authtype=4` association (`ZH161.8.53.31`, 2026-12-23), multi-camera WiFi join via one cloud-free `"RS"` QR payload / `"U"` (owner live test, 2026-12-24), and `f1 41` PPPP discovery reply format/stability across reboot + routed unicast (`ZH161.8.53.31`, single unit, 2026-12-24) verified in `cgi-reference.md`; PPPP DHCP dedupe implemented via namespaced `ppp_fingerprint`; static + live cross-subnet PPPP probe: no firmware subnet lock (`INADDR_ANY:32108`), `f1 41` replies from ephemeral port `10000..29999` (likely dropped by stateful NAT/firewall or UDP `32108` filter while ICMP/TCP/HLP2P `65530` pass), no HLP2P server in `ZH161.8.53.31`; open: PPPP fingerprint cross-device uniqueness + cloud UID relation, PPPP probe-session reuse during cloud matching, same-subnet UDP `32108` confirmation, AP/BLE `area=0` cloud-free check, same-subnet HA auto-rediscovery end-to-end, `authtype=2/3/5`, open-network reconnect, `enable=0` |
| Cross-firmware, hardware & debug | [`research/firmware-and-hardware.md`](research/firmware-and-hardware.md) | Reference / errata | Detection/push static parity confirmed (`10.201.120.54` live proof open); **Erratum:** verify `0x43b624` vs `0x4159d0` (`AGENTS.md` rule 9); `102` vs `77` CGI count; strobe LED, `BMW1`, & `BW4-Plus` (`20.121.102.41` vs mains `10.201.120.x (build .45)` diff: `get_status` `result= 0;` + `var result="ok";`, `security`+`doubleCheck` auth + `eye4_auth`, direct LAN PPPP ch1 `livestream.cgi` `0x00`/`0x01` frames + clean stop, and empty `snapshot.cgi` live-verified 2026-12-28 in `cgi-reference.md`; `liveview_proxy.py`/`snapshot_cache.py` loopback proxy & cache bounds synced; still unverified live: 5-key CS2 / 8 `DAS-` `HLP2P` cluster genericity, `HLP2P` ch1 framing, `substream=2` vs `4` semantics, live codec, `ffmpeg` decode & HA live-view playback, `PPPP` probe-session reuse, `irled_pwm_ctrl`/`param=5`/`param=3`/`param=102` traps, `current_users` bug, `cmd=2106`) notes; debug logs |

## Status legend

- **Open / unverified live:** firmware analysis or hypothesis awaiting live hardware test.
- **Partially open:** some items moved to `cgi-reference.md`; open sub-items remain linked.
- **Blocked:** known blocker on current test hardware; lead retained for other models/paths.
- **Reference / errata:** static comparisons, debug artifacts, or doc discrepancies to reconcile.
