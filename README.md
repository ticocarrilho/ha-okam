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

  <p><strong>Local control for O-KAM and EVERSECU (VStarCam-family) cameras in Home Assistant.</strong></p>
</div>

`ha-okam` talks to compatible cameras directly over your local area network (LAN). Depending on
how you set up a camera, you can keep using the O-KAM app alongside Home Assistant or remove the
app and run locally without internet access.

## Will my camera work?

- **Best fit:** mains-powered WiFi or wired Ethernet O-KAM, EVERSECU, and VStarCam-family cameras
  (single-lens, pan-tilt-zoom (PTZ), or multi-lens).
- **Battery cameras:** limited support. Sleeping battery cameras stay visible with cached stills or a sleeping placeholder and never wake from dashboards. When opted in under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** when no camera-settings menu is shown), tapping live view or pressing **Wake camera** can request an experimental cloud wake on classic `PPPP` battery cameras (see the [Setup guide](docs/setup-guide.md#optional-cloud-wake-for-battery-cameras-experimental)); snapshot and live view without Real Time Streaming Protocol (RTSP) remain experimental.
  The live view proxy defaults to 8 active viewers and 16 HTTP connections.
- **Unlisted models:** other VStarCam-family models may work because the integration detects
  lenses, motors, and WiFi automatically, though behavior varies by firmware.

### Tested hardware

Maintainer-owned hardware used for development and verification:

- **EVERSECU dual-lens camera** (fixed + PTZ lens, firmware `ZH161.8.53.31`, classic `PPPP` UDP
  `32108` transport), paired with the O-KAM Pro app.
- **O-KAM / VeePai camera** (firmware `10.201.120.54`, newer `HLP2P` / V4 UDP `65530` transport),
  including cross-subnet / double-NAT routing.

Community-reported hardware:

- **O-KAM BW4-Plus battery camera** (firmware `20.121.102.41`, classic `PPPP` transport): awake
  connection and direct LAN frame delivery reported. Battery sleep/wake remains experimental
  and opt-in.

If you test another model or firmware, sharing a report with the camera compatibility issue
template helps other users.

## Quick start

Requires Home Assistant Core **2026.2.3** or later. Upgrade Core before updating O-KAM Local.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ticocarrilho&repository=ha-okam&category=integration)

1. **Install** through HACS (Home Assistant Community Store): click the button above, or add
   `https://github.com/ticocarrilho/ha-okam` as a custom Integration repository, download
   **O-KAM Local**, and restart Home Assistant. Alternatively, copy `custom_components/okam_local`
   into `<config>/custom_components/okam_local`.
2. **Add your camera:** go to **Settings -> Devices & services -> Add integration -> O-KAM Local**.
3. Follow the on-screen wizard. For step-by-step instructions, see the
   [Setup guide](docs/setup-guide.md).

### Choosing a setup mode

| Mode | Keep O-KAM app? | Password needed? | What stops working? |
|---|---|---|---|
| **Keep app + all controls (1-time login)** | Yes | One-time O-KAM login (not saved) | Nothing while push alerts stay on **O-KAM app**; phone push stops if switched to **Home Assistant** |
| **Keep app + video & PTZ (no login)** | Yes | Plaintext password set in the app | Full camera controls (spotlight, siren, night settings, presets, tracking, local motion) |
| **Fully local (removes app)** | No | None (creates local credentials) | O-KAM app access, remote cloud viewing, and vendor phone push alerts |
| **QR code WiFi pairing (experimental)** | No | Your 2.4 GHz WiFi password (in memory only) | Same as Fully local; Quick Response (QR) pairing skips the app for new or reset cameras. Confirm your cameras in Home Assistant before setup |

> **Warning (Fully local):** Removing a camera with **Delete Device** in the O-KAM app transfers
> control to Home Assistant and stops O-KAM app access and cloud alerts. Do **not** hold the
> physical reset button unless you want to erase WiFi settings.

Setting up many cameras at once? Use
[bulk local adoption](docs/setup-guide.md#bulk-local-adoption-multiple-unbound-cameras) for new
unbound cameras, or
[bulk import from your O-KAM account](docs/setup-guide.md#import-many-cameras-from-your-o-kam-account)
(experimental) for paired cameras.

## Highlights

- **Setup & local ownership:** LAN discovery cards, wired Ethernet support, optional cross-subnet
  scanning across a virtual LAN (VLAN), cloud-free QR pairing (experimental), and automatic RTSP
  and Open Network Video Interface Forum (ONVIF) unlock after camera identity confirmation.
- **Live video & sidebar panel:** automatic multi-lens camera entities, built-in Home Assistant
  streaming (optional external `go2rtc`), experimental LAN live view (with optional cloud wake) for
  cameras without local RTSP, and an opt-in **O-KAM cameras** sidebar panel.
- **PTZ, lighting & audio:** pan, tilt, stop, center, patrol switches, presets 1-5, default preset
  return, automation services, spotlight switch and brightness, siren, and microphone/speaker
  volume sliders.
- **Image, overlay & night settings:** night vision and night light modes, infrared (IR)
  brightness, flip/mirror, image tuning (anti-flicker, brightness, contrast, saturation), clock
  formats, and live text overlay on video.
- **Motion alerts & automation:** person tracking, person outline, motion detection switch, and
  experimental local motion alerts with a Motion sensor and Last motion snapshot (owner-login
  modes).
- **Diagnostics & maintenance:** firmware, CPU, memory, WiFi, stream sensors, clock sync, WiFi
  network change (experimental), restart, and pre-sanitized **Download diagnostics**.

For the complete implemented and planned feature tables, local motion details, and large-fleet
limitations, see [Features and roadmap](docs/features-and-roadmap.md).

## Troubleshooting

- **Camera not found:** confirm it is powered on, on 2.4 GHz WiFi or Ethernet, and reachable from
  Home Assistant. For another VLAN or subnet, enter the camera IP or `/24` subnet manually.
- **Password rejected:** in **Keep app + video & PTZ** mode, confirm **Enable clear text password**
  is turned on and saved in the O-KAM app.
- **Live video missing or unavailable:** sleeping battery cameras stay visible with cached stills
  or a placeholder; tap live view or press **Wake camera** (when cloud wake is enabled under
  **Configure -> Camera settings -> Advanced**, or **Configure -> Advanced** when no menu is shown), wake the camera manually, or check
  [Debug logging](docs/debug-logging.md). For cameras with RTSP disabled, try the diagnostic
  **Enable RTSP / ONVIF** button.
- **Snapshots or thumbnails failing (while controls work):** built-in stream snapshots depend on
  Home Assistant's stream engine. If RTSP snapshots fail, configure an external `go2rtc` instance
  under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** when no menu is
  shown) to serve snapshots via go2rtc (Home Assistant live view continues to use the camera's
  direct RTSP stream). See the [go2rtc guide](docs/go2rtc.md).
- **Reporting a bug:** use **Download diagnostics** on the device page and review the file
  for private information before attaching it to your issue. See [Debug logging](docs/debug-logging.md).

## Documentation

- [Setup guide](docs/setup-guide.md) - walkthroughs for every setup mode
- [Features and roadmap](docs/features-and-roadmap.md) - full inventory, local motion summary, and
  fleet limits
- [Local motion detection](docs/local-motion.md) - experimental camera-driven motion sensor
- [WAN blocking guide](docs/wan-blocking.md) - keep cameras offline at your router
- [RTSP & Frigate guide](docs/rtsp-frigate.md) - RTSP streams, ONVIF, and network video recorder
  (NVR) config
- [go2rtc guide](docs/go2rtc.md) - external snapshots and optional WebRTC
- [Debug logging](docs/debug-logging.md) - diagnostics and logs
- [Firmware dump guide](docs/firmware-dump.md) - back up your own camera firmware
- [Protocol reference](docs/protocol/cgi-reference.md),
  [cloud credential import](docs/protocol/cloud-import.md), and
  [open research](docs/protocol/research.md)

## Contributing & disclaimer

Hardware reports, translations, protocol research, and pull requests are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md).

This project is actively maintained with minimal dependencies monitored for security updates. It
was developed with AI assistance and reviewed, tested, and maintained by the author. It is not
affiliated with, endorsed by, or connected to Ok Smart, VeePai, VStarCam, or EVERSECU.

## Credits

- **Brown Fine Security** - P2P substitution table and cipher algorithm
  ([vstarcam-p2p-decrypt], MIT). Their copyright and permission notice are preserved in both
  `custom_components/okam_local/okam/cipher.py` and [LICENSE](LICENSE).
- **[alejandr003/CamReverse]** - independent O-KAM reverse-engineering reference.
- **[feletoch/-O-KAM-local-control-research]** - independent O-KAM local control reference.
- **thingino-firmware community** - compiled-in CGI endpoint discovery method.
- VStarCam / veesky official CGI documentation - command semantics cross-reference.

[vstarcam-p2p-decrypt]: https://github.com/BrownFineSecurity/vstarcam-p2p-decrypt
[alejandr003/CamReverse]: https://github.com/alejandr003/CamReverse
[feletoch/-O-KAM-local-control-research]: https://github.com/feletoch/-O-KAM-local-control-research

## License

MIT - see [LICENSE](LICENSE).
