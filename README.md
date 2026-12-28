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
| Camera already paired to the O-KAM app | Choose **Import cameras from O-KAM account** (experimental, one login for multiple cameras), **Keep app + all controls (1-time login)** (single camera), **Keep app + video & PTZ (no login)** (video & ONVIF PTZ via *Plaintext password*), **or** **Fully local (removes app)** (in the app, *Delete Device* -> HA takes exclusive ownership). |
| Camera not on WiFi yet (fresh or factory-reset) | Go 100% app-free: in HA, choose **Camera not on WiFi yet -> Fully local - show QR code (no app)** (experimental pairing session for 1 or more cameras), hold the QR code up to each camera lens until it says "Wireless connected", then finish in HA. |
| Camera connected via Ethernet cable | Plug it into your LAN - no WiFi or QR needed. Pick it in **Add integration -> O-KAM Local** (once active, HA also discovers additional cameras automatically) for 1-click local setup. |

## Features & roadmap

### Implemented

| Feature | Status |
|---|---|
| Local takeover without the cloud (mints private credentials, auto-generates local ID) | ✅ implemented |
| Fully-local WiFi setup (cloud-free QR assembly-line pairing session for 1 or more cameras, auto-naming, live count, optional chimes, 30-minute auto-stop) | 🧪 experimental |
| Keep O-KAM app + HA coexistence (no-login Plaintext password for video & ONVIF PTZ, or optional 1-time O-KAM login for full local controls while keeping the app) | ✅ implemented |
| Ethernet / wired LAN cameras (plug in, auto-discovered; skips WiFi sensor on wired-only models) | ✅ implemented |
| Automatic RTSP + ONVIF unlock on adoption (+ Diagnostic **Enable RTSP / ONVIF** recovery button) | ✅ implemented |
| Automatic LAN discovery cards (15-minute background scan once active; 1-3 new cameras as single cards, 4+ collapsed into one batch card; hides already-configured cameras, including across DHCP IP changes via discovery fingerprint; older classic-transport entries backfill automatically when online at their saved IP) + cross-subnet `/24` unicast scanner + editable **Camera IP address** in Configure (verified before saving; all modes) | ✅ implemented |
| Dynamic camera entities (1-5 lenses auto-detected, main + sub RTSP streams; native HA stream by default, external `go2rtc` opt-in) + opt-in **O-KAM cameras** sidebar panel with grouped panes, scroll-gated fleet-adaptive still previews, inline camera rename, and 3-second spotlight flash identify | ✅ implemented |
| Snapshots and live view for cameras without local RTSP (cached on-demand dashboard stills and experimental live view **while the camera is awake** on classic-transport models; requires `ffmpeg` on the Home Assistant host and degrades cleanly if absent; camera stays awake for a few minutes after closing live view; no camera wake, and entities stay unavailable while asleep) | 🧪 experimental |
| PTZ controls - directional buttons, stop, horizontal/vertical patrol switches (live status), center camera, save/recall presets 1-5 (auto-hidden on fixed cameras) | ✅ implemented |
| Default preset selector (`Off` / `Preset 1`-`Preset 5`; returns the camera to this preset after moving, fixed built-in delay; Full Local or Keep app + all controls mode, PTZ cameras only) | ✅ implemented |
| PTZ services for automations (`okam_local.ptz_move`, `ptz_stop`, `preset_goto`, `preset_set`, `patrol`, `center`) | ✅ implemented |
| Spotlight - on/off + brightness | ✅ implemented |
| Speaker & microphone volume sliders (`0-31`) | ✅ implemented |
| Siren (with adaptive fast polling for the camera's ~10s auto-stop) | ✅ implemented |
| Night vision (Auto / Off (always day) / On (always night)) + Night light mode (Infrared (B&W) / White LED (full color) / Smart (LED on motion)) | ✅ implemented |
| Image rotation (Normal / Flip vertically / Mirror horizontally / Flip & mirror) + Show timestamp on video | ✅ implemented |
| Dynamic live text overlay (`Text on video` entity + `okam_local.set_osd` service, burns HA sensor text onto video & SD recordings without reboot) | ✅ implemented |
| Hide status LED + Person tracking, Show person outline & Motion detection switches | ✅ implemented |
| Multiple camera protocol generations supported automatically (including NAT/cross-subnet friendly newer models; additional newer models that timed out during setup may now be found and adopted, with an optional **Device ID** field in manual IP setup — setup probing may take slightly longer on unresponsive hosts) | ✅ implemented |
| Diagnostic sensors (firmware version, CPU load, memory used, active connections, WiFi network & signal dBm, main/sub stream bitrate & fps; WiFi & stream sensors in owner mode) + pre-sanitized **Download diagnostics** | ✅ implemented |
| Clock sync button (for WAN-blocked cameras) | ✅ implemented |
| Diagnostic Restart camera button + disabled-by-default Factory reset & Developer telnet controls | ✅ implemented |
| Image tuning (Anti-flicker, Brightness, Contrast, Saturation; Full Local or Keep app + all controls mode; rarely used controls are hidden by default and can be enabled from the device page) | ✅ implemented |
| Clock time format (24 hours / 12 hours; owner mode) | ✅ implemented |
| Clock date format (Year-month-day / Month-day-year / Day-month-year; owner mode, remembers last HA choice; no camera readback so app changes do not sync) | ✅ implemented |
| IR light brightness slider (0-100%; owner mode) | ✅ implemented |
| Bulk local adoption of multiple unbound cameras (batch discovery card or picker option, pre-checked checklist with IP + ID suffix, shared prefix/RTSP/motion/sidebar defaults, per-camera immediate save, and summary report) | 🧪 experimental |
| Bulk import from O-KAM account (one 1-time login for multiple paired cameras, read-only matching with nickname checklist, optional subnet scan plus auto-scan of up to 3 already-configured camera subnets — enter the subnet on a first import or new VLAN, shared motion/RTSP/sidebar defaults, per-camera immediate save, and summary report) | 🧪 experimental |
| Reset image settings button (resets brightness, contrast, and saturation to default; hidden by default under **Configuration**; Full Local or Keep app + all controls mode) | 🧪 experimental |
| Change WiFi network (guided Configure flow with 2.4 GHz notice, different-subnet declaration, reachability confirmation, auto-rediscovery, and manual IP/subnet recovery; Full Local or Keep app + all controls mode, WiFi cameras only) | 🧪 experimental |
| Person sensitivity (`Level 0` - `Level 3`; owner mode) | 🧪 experimental |
| Motion alerts (`Home Assistant` / `O-KAM app` selector) + Motion sensor (`binary_sensor.<camera>_motion`) + **Last motion** snapshot image (`image.<camera>_last_motion`, default on for new Full Local setups, opt-in for Keep app + all controls, owner mode only) | 🧪 experimental |

### Planned & in research

| Feature | Status |
|---|---|
| Expanded Keep-App ONVIF controls (presets, home, clock sync, imaging without cloud login) | 🧪 research |
| Speaker / media player (TTS & talk-back, plus built-in chimes & custom alarm voices) | 🔜 protocol known |
| Dual-lens linkage & person auto-zoom | 🧪 research |
| Hue slider (on hardware where supported) | 🧪 research |
| Optical zoom controls (on cameras with optical zoom hardware) | 🧪 research |
| FPS / bitrate / rate-mode selects | 🧪 research |
| SD-card recording browser | 🧪 research |
| Disable Wi-Fi for Ethernet cameras (diagnostic button, off by default since it erases saved Wi-Fi) | 🔜 planned |

Legend: ✅ implemented · 🔜 planned · 🧪 research in progress / experimental · 🔬 not started

### Local motion detection (experimental)

Adds a `Motion` binary sensor and an in-memory **Last motion** snapshot image driven by the camera's own person/motion detection. Events go straight from the camera to Home Assistant, with no cloud round-trip.

Turn **Motion detection** on/off as a single switch, and pick where alerts go with **Motion alerts** (`Home Assistant` or `O-KAM app`) under **Configuration** on your camera's device page (applies immediately without reloading). Newly adopted **Full Local** cameras (single adoption, QR pairing sessions, and bulk local adoption) route motion alerts to **Home Assistant** by default (no O-KAM app is paired); **Keep app + all controls** setups (single 1-time login and bulk account import) default to **O-KAM app** so your phone keeps getting push alerts, and let you opt in to **Home Assistant** during setup or later on the device page. Local alerts need an owner-login setup (not available in Keep O-KAM App no-login mode).

- **Trigger, not presence:** the sensor turns on when the camera detects motion and stays on for a hold time (default 60 s, configurable 10-600 s with **Motion hold time** on the device page). It may miss people standing still.
- **Alert destination:** choosing `Home Assistant` turns on **Motion detection** (keeping the siren off). Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**. Switching back to `O-KAM app` restores your original camera settings.
- **Self-repairing:** if the camera reboots or its settings change, Home Assistant reinstalls the redirect automatically.
- **Need true presence?** Use RTSP-based detection, e.g. Frigate (see the [RTSP & Frigate guide](docs/rtsp-frigate.md)).

Details and known limitations: [Local motion detection guide](docs/local-motion.md).

### Known limitations (large fleets)

- **Startup load (~20-30+ cameras):** Home Assistant bounds concurrent camera first-refreshes to 4 at a time and staggers background local motion detection startup (up to 3 cameras at a time across the first 30 seconds, briefly reporting status `starting`). This smooths out startup spikes rather than eliminating them: total startup time still scales with camera count.
- **Sidebar panel preview load (~30+ cameras):** the optional **O-KAM cameras** sidebar panel loads each preview only as you scroll near it, refreshes only visible cameras on staggered intervals that lengthen automatically with fleet size (10 s up to 10 cameras, 20 s for 11-19, 30 s for 20+, pausing when the tab is hidden), skips updates for sensors inside a collapsed **Details** section (refreshing them when expanded), and patches picture-only updates in place. Other state changes on a camera update only that camera's affected section in place without rebuilding the rest of the panel or causing collateral preview re-fetches on other cameras (only structural changes such as adding, removing, or reordering cameras—or status notices—rebuild the panel). The changed camera itself still updates, Home Assistant still has to generate each visible snapshot, and Home Assistant's stream worker can keep stream connections open for a few minutes after closing live view or generating stills—close or switch away from the panel when done (external `go2rtc` can also reduce snapshot overhead).
- **Bulk account import matching speed:** read-only camera matching runs in a progress step so login does not time out, though importing a large batch of older-generation cameras that do not advertise their device ID on the LAN can still take noticeably longer because Home Assistant checks each camera individually.

## Documentation

- [Setup guide](docs/setup-guide.md) - step-by-step cloud-free setup for new users
- [Local motion detection](docs/local-motion.md) - experimental camera-driven Motion sensor + Last motion snapshot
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
- **O-KAM BW4-Plus battery camera** (firmware `20.121.102.41`, classic `PPPP` transport) — community-reported for basic awake connection and direct LAN frame delivery only; experimental snapshot decoding and live view are untested on this model, and battery sleep/wake and full controls are **not** supported (entities become unavailable while the camera is asleep).

Other O-KAM / EVERSECU / VStarCam-family models (single-lens, wired, battery, different firmware) are **untested** (or only partially reported). The integration automatically detects pan/tilt motors, WiFi, lens count, and protocol generation, and degrades gracefully, but behavior may differ. If yours works (or doesn't), reporting the model + firmware via the camera-report issue template helps everyone.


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
