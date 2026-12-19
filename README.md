<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/dark_icon.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/icon.svg">
    <img src="assets/icon.svg" width="128" height="128" alt="ha-okam logo">
  </picture>

  <h1>ha-okam</h1>

  <p>
    <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom"></a>
    <a href="https://github.com/ticocarrilho/ha-okam/releases"><img src="https://img.shields.io/github/v/release/ticocarrilho/ha-okam" alt="GitHub Release"></a>
    <a href="https://github.com/ticocarrilho/ha-okam/actions/workflows/validate.yml"><img src="https://github.com/ticocarrilho/ha-okam/actions/workflows/validate.yml/badge.svg" alt="Validate"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  </p>

  <p><strong>Local, app-free control of O-KAM / EVERSECU (VStarCam-family) cameras in Home Assistant.</strong></p>
</div>

`ha-okam` speaks the camera's native LAN protocol directly: no O-KAM app, no cloud account,
no internet dependency, and no Wireshark or technical tools required. Adopt a camera and own it
forever.

## Why ha-okam?

- **Cloud-free local ownership**: discover a camera on your LAN and take control in a couple of
  clicks. Home Assistant mints private local credentials and unlocks local RTSP + ONVIF
  automatically (no reboot required).
- **Zero app needed after WiFi**: once adopted, you can uninstall the O-KAM app and optionally
  block the camera from the internet at your router.
- **Native Home Assistant experience**: automatic LAN discovery cards, live RTSP streams for all
  detected lenses (1 to 5+), PTZ buttons and automation services, spotlight, siren, night mode,
  tracking, and diagnostic sensors.

## Quick start

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ticocarrilho&repository=ha-okam&category=integration)

1. **Install** via HACS (click the button above, or add `https://github.com/ticocarrilho/ha-okam` as a custom Integration repository -> download **O-KAM Local** -> restart HA), or copy `custom_components/okam_local` into `<config>/custom_components/okam_local`.
2. **Add your camera**: go to **Settings -> Devices & services -> Add integration -> O-KAM Local** (once active, HA also shows automatic discovery cards for additional cameras on your LAN).
3. Follow the on-screen wizard.

For full step-by-step instructions (including moving an existing O-KAM app camera to fully local
control), see the **[Setup guide](docs/setup-guide.md)**.

| Your situation | What you do |
|---|---|
| Camera already paired to the O-KAM app | Choose **Keep O-KAM app + all HA controls (1-time login)** (full local controls while keeping the app), **Keep O-KAM app + HA (no login)** (video & ONVIF PTZ via *Plaintext password*), **or** **Go fully local** (in the app, *Delete Device* -> HA takes exclusive ownership). |
| Camera not on WiFi yet (fresh or factory-reset) | Go 100% app-free: in HA, choose **Camera not on WiFi yet -> Fully local QR**, hold the QR code up to the camera lens until it says "Wireless connected", then finish in HA. |
| Camera connected via Ethernet cable | Plug it into your LAN - no WiFi or QR needed. Home Assistant discovers it automatically for 1-click local setup. |

## Features & roadmap

### Implemented

| Feature | Status |
|---|---|
| Local takeover without the cloud (mints private credentials, auto-generates local ID) | ✅ implemented |
| Fully-local WiFi setup (cloud-free `RS` QR code in HA wizard) | ✅ implemented |
| Keep O-KAM app + HA coexistence (no-login Plaintext password for video & ONVIF PTZ, or optional 1-time O-KAM login for full local controls while keeping the app) | ✅ implemented |
| Ethernet / wired LAN cameras (plug in, auto-discovered; skips WiFi sensor when `haveWifi=0`) | ✅ implemented |
| Automatic RTSP + ONVIF unlock on adoption (+ Diagnostic **Enable RTSP / ONVIF** recovery button) | ✅ implemented |
| Automatic LAN discovery cards + cross-subnet `/24` unicast scanner | ✅ implemented |
| Dynamic camera entities (1-5 lenses auto-detected, main + sub RTSP streams; native HA stream by default, external `go2rtc` opt-in) | ✅ implemented |
| PTZ controls - directional buttons, stop, horizontal/vertical patrol switches (live status), center/calibrate, save/recall presets 1-5 (auto-hidden on fixed cameras) | ✅ implemented |
| PTZ services for automations (`okam_local.ptz_move`, `ptz_stop`, `preset_goto`, `preset_set`, `patrol`, `center`) | ✅ implemented |
| Spotlight - on/off + brightness | ✅ implemented |
| Speaker & microphone volume sliders (`0-31`) | ✅ implemented |
| Siren (with adaptive fast polling for the camera's ~10s auto-stop) | ✅ implemented |
| IR-cut + night mode (B&W / full-color / smart) | ✅ implemented |
| Image orientation (normal / vertical flip / horizontal mirror / both) + OSD timestamp | ✅ implemented |
| Dynamic live OSD text overlay (`OSD text` entity + `okam_local.set_osd` service via TCP `9001`, burns HA sensor text onto video & SD recordings without reboot) | ✅ implemented |
| Hide status LED + humanoid tracking, detection box & motion-alarm arming switches | ✅ implemented |
| Classic `PPPP` (UDP `32108`) & newer `HLP2P` / V4 (UDP `65530`) P2P transports (auto-detected, NAT/cross-subnet friendly on `HLP2P`) | ✅ implemented |
| Diagnostic sensors (CPU, memory, active sessions, WiFi signal dBm) + pre-sanitized **Download diagnostics** | ✅ implemented |
| Clock sync button (`set_datetime.cgi`, for WAN-blocked cameras) | ✅ implemented |
| Diagnostic Restart camera button + disabled-by-default Factory reset & Developer telnet controls | ✅ implemented |

### Planned & in research

| Feature | Status |
|---|---|
| Expanded Keep-App ONVIF controls (presets, home, clock sync, imaging via ONVIF `10080` without cloud) | 🧪 research |
| Speaker / media player (TTS & talk-back over P2P channel 3 IMA-ADPCM, plus built-in chimes & custom alarm voices via `set_test_audio.cgi` / `cmd=2135`) | 🔜 protocol known |
| Image & AI extras (50/60 Hz anti-flicker, brightness/contrast, dual-lens linkage, humanoid sensitivity / auto-zoom) | 🧪 research |
| Zoom controls (`camera_control.cgi` params `30`/`31`/`32`; `param=100` PTZ speed had no visible effect on manual pan/tilt) | 🧪 research |
| FPS / bitrate / rate-mode selects (`camera_control.cgi` params `6`, `12`, `13`, `17`, `19`-`23`) | 🧪 research |
| SD-card recording browser (`get_record_file.cgi`, separate session required for playback) | 🧪 research |
| Change Wi-Fi flow (`set_wifi.cgi` + SSID scan; opt-in confirmed flow with 2.4 GHz / password-typo / IP-change safeguards) | 🔜 planned (low priority) |
| Disable Wi-Fi for Ethernet cameras (diagnostic button, off by default since it erases saved Wi-Fi) | 🔜 planned |
| Alarm-event binary sensor (`Motion`, opt-in, Owner mode only, experimental) | 🧪 implemented (opt-in; live-verified on `ZH161.8.53.31` 2026-12-19, remaining tests open) |

Legend: ✅ implemented · 🔜 planned · 🧪 research in progress · 🔬 not started

### Local motion detection (opt-in, Owner mode only)

Disabled by default in **Configure** (blocked in Keep O-KAM App no-login / `ExUser` mode). Uses a temporary `/tmp/push.ini` HTTP redirect plus dual health-repair checks so events arrive locally without flashing camera storage. While enabled, vendor cloud push alerts are redirected to Home Assistant.

- **Motion trigger, not occupancy:** exposes `binary_sensor.<camera>_motion` (`device_class: motion`). The camera sends edge triggers only (no "all clear" event) and suppresses stationary subjects via its on-device displacement filter. Hold time defaults to `60s` (configurable `10-600s`; new alerts extend it) and resets OFF on HA restart.
- **30s retrigger lockout:** static firmware analysis indicates a 30-second retrigger lockout between alerts (extendable up to 300s during continuous activity; live double-wave verification pending).
- **Reboot blackout:** `/tmp/push.ini` lives in tmpfs and clears on camera reboot; blackout is typically ~1-2 minutes after reconnect (up to the 5-10 minute periodic probe interval on fast reboots). Before repair completes, a synthetic probe may send one upload to the vendor cloud.
- **Temporary telnet & retries:** setup, repair, and disable use brief guarded telnet cycles (`cmd=2101`), always closed immediately afterward with a port-23 check. Failed setups or repairs retry with backoff (`60s -> 5m -> 15m -> 1h`) and raise a repair warning after 3 consecutive failures.
- **Clean disable:** turning the option off removes `/tmp/push.ini`, restores the saved push-plan baseline, deletes the stored endpoint token, and closes telnet.
- **HTTPS fallback:** the camera firmware cannot speak TLS. If Home Assistant runs HTTPS, a plain-HTTP sidecar listener automatically binds on port `3002` (configurable in Configure; live HTTPS sidecar test pending).
- **Verification status:** live end-to-end smoke test passed on `ZH161.8.53.31` (2026-12-19: guarded install, probe `action=40` ignored by sensor, natural `action=41` received, port 23 closed). Second firmware (`10.201.120.54`), reboot blackout timing, stock-app overwrite behavior, and sensitivity/lockout sweeps remain open.
- **Want true stationary presence or Keep-App no-login coexistence?** Use external RTSP inference (for example Frigate on `/tcp/av0_1` - see the [RTSP & Frigate guide](docs/rtsp-frigate.md)).

## Documentation

- [Setup guide](docs/setup-guide.md) - step-by-step cloud-free setup for new users
- [WAN blocking guide](docs/wan-blocking.md) - keep the camera 100% offline
- [RTSP & Frigate guide](docs/rtsp-frigate.md) - RTSP streams (single & multi-lens), ONVIF, and NVR config
- [go2rtc guide](docs/go2rtc.md) - WebRTC low latency and snapshots
- [Debug logging](docs/debug-logging.md) - troubleshooting
- [Firmware dump guide](docs/firmware-dump.md) - back up your own camera firmware
- [Protocol reference](docs/protocol/cgi-reference.md) (live-verified), [cloud credential import](docs/protocol/cloud-import.md), & [open research](docs/protocol/research.md) (unverified contributor notes)

## Tested hardware (compatibility)

Development and live verification happened on the maintainer's own hardware:

- **EVERSECU dual-lens camera** (fixed + PTZ lens, firmware `ZH161.8.53.31`, classic `PPPP` UDP `32108` transport), paired with the O-KAM Pro app.
- **O-KAM / VeePai camera** (firmware `10.201.120.54`, newer `HLP2P` / V4 UDP `65530` transport), live-verified including cross-subnet / double-NAT routing.

Other O-KAM / EVERSECU / VStarCam-family models (single-lens, wired, battery, different firmware) are **untested**. The integration feature-detects (`haveMotor`, `haveWifi`, lens count, and `PPPP` vs `HLP2P` transport) and degrades gracefully, but behavior may differ. If yours works (or doesn't), reporting the model + firmware via the camera-report issue template helps everyone.


## Contributing

Hardware compatibility reports, translations, protocol research, and PRs are all welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) before opening an issue or pull request.

## Disclaimer

This project was developed with AI assistance, guided end-to-end by a software engineer by trade who
reviewed, tested, and verified protocol behavior against real hardware, applied engineering best
practices, and personally maintains the project. Every verified command in the protocol
documentation was executed and confirmed on a real device.

**Maintenance commitment:** this project is actively maintained. Dependencies are kept minimal and
monitored for security vulnerabilities and CVEs, and updates are released as needed.

This project is not affiliated with, endorsed by, or connected to Ok Smart, VeePai, VStarCam, or
EVERSECU. "O-KAM" and related names are used solely to identify camera compatibility.

## Credits

- **Brown Fine Security** - the P2P cipher table and algorithm ([vstarcam-p2p-decrypt], MIT).
  Their MIT license requires this attribution; their notices are preserved in the cipher module.
- **[alejandr003/CamReverse]** - independent O-KAM reverse-engineering, used as a cross-reference
  during research (all claims here were additionally verified against real hardware).
- **[feletoch/-O-KAM-local-control-research]** - independent O-KAM local control research and
  protocol documentation, used as a reference during development.
- **thingino-firmware community** - compiled-in CGI endpoint discovery method.
- VStarCam / veesky official CGI documentation - cross-reference for command semantics.

[vstarcam-p2p-decrypt]: https://github.com/BrownFineSecurity/vstarcam-p2p-decrypt
[alejandr003/CamReverse]: https://github.com/alejandr003/CamReverse
[feletoch/-O-KAM-local-control-research]: https://github.com/feletoch/-O-KAM-local-control-research

## License

MIT - see [LICENSE](LICENSE).
