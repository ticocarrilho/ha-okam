<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/dark_icon.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/icon.svg">
    <img src="assets/icon.svg" width="64" height="64" alt="ha-okam logo">
  </picture>
  <h1>ha-okam</h1>
  <p>
    <a href="https://github.com/hacs/integration"><img src="https://img.shields.io/badge/HACS-Custom-41BDF5.svg" alt="HACS Custom"></a>
    <a href="https://github.com/ticocarrilho/ha-okam/releases"><img src="https://img.shields.io/github/v/release/ticocarrilho/ha-okam" alt="GitHub Release"></a>
    <a href="https://github.com/ticocarrilho/ha-okam/actions/workflows/validate.yml"><img src="https://github.com/ticocarrilho/ha-okam/actions/workflows/validate.yml/badge.svg" alt="Validate"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  </p>
</div>

Control your O-KAM and EVERSECU (VStarCam-family) cameras from Home Assistant over your home network, whether you keep the O-KAM phone app or remove it and run offline.

## Will my camera work?

- **Plug-in cameras (best fit):** mains-powered WiFi or wired Ethernet O-KAM, EVERSECU, and VStarCam-family models, including single-lens, pan-tilt-zoom (PTZ), and multi-lens cameras.
- **Battery cameras (limited support):** sleeping cameras stay visible with their last saved image or a sleeping placeholder and never wake from dashboards. Optional experimental cloud wake can wake supported battery cameras when you tap live view or press **Wake camera**, and live view without standard local video streaming (RTSP) is experimental ([battery camera guide](docs/setup-guide.md#cameras-without-local-rtsp-experimental)).
- **Unlisted models:** other VStarCam-family models often work because lenses, motors, and WiFi are detected automatically, though features vary by firmware. Try adding yours and share a report with the camera compatibility issue template.

## Quick start

Requires Home Assistant Core **2026.2.3** or later. Upgrade Core before installing or updating O-KAM Local.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ticocarrilho&repository=ha-okam&category=integration)

1. Install through HACS (Home Assistant Community Store): click the button above, or add `https://github.com/ticocarrilho/ha-okam` as a custom Integration repository and download **O-KAM Local**.
2. Restart Home Assistant.
3. Go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and follow the setup wizard.

Prefer to install without HACS? See [Manual install](docs/setup-guide.md#manual-install) in the [Setup guide](docs/setup-guide.md).

## Keep the O-KAM app or go fully local?

Choose whether to keep using the O-KAM app on your phone alongside Home Assistant or use Home Assistant alone:

- **[Keep app + all controls (1-time login)](docs/setup-guide.md#option-c1-keep-app--all-controls-1-time-login-recommended):** keep the O-KAM app and unlock all Home Assistant controls. Sign in once (your password is never saved). Phone push alerts keep working unless you switch motion alerts to Home Assistant.
- **[Keep app + video & PTZ (no login)](docs/setup-guide.md#option-c2-keep-app--video--ptz-no-login):** keep the O-KAM app with no O-KAM login. Gives live video and pan-tilt-zoom using a local password set in the app, without spotlight, siren, night settings, presets, tracking, or local motion.
- **[Fully local (removes app)](docs/setup-guide.md#path-d-already-in-the-o-kam-app---go-fully-local):** remove the O-KAM app and run 100% locally with all controls and no vendor account.
  - **Warning:** Tapping **Delete Device** ends O-KAM app access, cloud viewing, and O-KAM phone alerts. Do **not** hold the camera reset button unless you want to erase its WiFi settings.

Setting up a fresh camera (QR code WiFi or Ethernet) or many cameras at once? Start with [Which path is mine?](docs/setup-guide.md#which-path-is-mine) in the Setup guide.

## What you can do

- **Watch every lens locally:** camera views, controls, and sensors appear automatically for single and multi-lens cameras, plus an optional **O-KAM cameras** sidebar view.
- **Move cameras and control lights:** pan, tilt, presets, patrol, spotlight, siren, night vision, and speaker or microphone volume.
- **Get local motion alerts:** person tracking and experimental camera-driven motion alerts straight to Home Assistant, with live text overlays on video.
- **Manage and maintain:** WiFi signal and health sensors, clock sync, experimental WiFi network changes, and diagnostics with private info removed.

See [Features and roadmap](docs/features-and-roadmap.md) for the full feature list and large-fleet limits.

## Common problems

- **Camera not found:** check power, 2.4 GHz WiFi or Ethernet, and network reachability; for another network (VLAN or subnet), enter the camera IP or `/24` subnet manually (a `/24` subnet covers addresses like `192.168.1.x` on your network; [cross-subnet setup](docs/setup-guide.md#cameras-on-a-different-subnet-vlan-or-vpn-eg-tailscale)).
- **Password rejected:** in **Keep app + video & PTZ (no login)** mode, confirm **Enable clear text password** is turned on and saved in the O-KAM app ([no-login steps](docs/setup-guide.md#option-c2-keep-app--video--ptz-no-login)).
- **Live video missing or unavailable:** sleeping battery cameras stay on cached stills until awake or woken ([battery cameras](docs/setup-guide.md#cameras-without-local-rtsp-experimental)); if local video is off, enable and press **Enable RTSP / ONVIF** under **Diagnostic** ([next steps](docs/setup-guide.md#next-steps)).
- **Snapshots failing while controls work:** configure an external `go2rtc` URL (an optional video helper that can supply snapshots) under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced**) ([go2rtc guide](docs/go2rtc.md)).
- **Reporting a bug:** use **Download diagnostics** on the camera's device page and review it for private info before attaching it ([debug logging](docs/debug-logging.md)).

## More guides

- **Setup and recovery:** [Setup guide](docs/setup-guide.md), [Local motion detection](docs/local-motion.md), [Debug logging](docs/debug-logging.md)
- **Battery cameras:** [Cameras without local RTSP](docs/setup-guide.md#cameras-without-local-rtsp-experimental), [Optional cloud wake](docs/setup-guide.md#optional-cloud-wake-for-battery-cameras-experimental)
- **Optional video and recording:** [go2rtc snapshots & WebRTC](docs/go2rtc.md), [RTSP & Frigate guide](docs/rtsp-frigate.md)
- **Reference:** [Features and roadmap](docs/features-and-roadmap.md)
- **Advanced:** [Block cameras from the internet](docs/wan-blocking.md)
- **Developers only:** [Firmware backup](docs/firmware-dump.md), [Protocol reference](docs/protocol/cgi-reference.md), [Cloud import notes](docs/protocol/cloud-import.md), [Open research](docs/protocol/research.md)

## Tested hardware

Maintainer-owned hardware used for development and verification:

- **EVERSECU dual-lens camera** (fixed + PTZ lens, firmware `ZH161.8.53.31`, classic `PPPP` UDP `32108` transport), paired with the O-KAM Pro app.
- **O-KAM / VeePai camera** (firmware `10.201.120.54`, newer `HLP2P` / V4 UDP `65530` transport), including cross-subnet / double-NAT routing.

Community-reported hardware:

- **O-KAM BW4-Plus battery camera** (firmware `20.121.102.41`, classic `PPPP` transport): awake connection and direct LAN frame delivery reported. Battery sleep/wake remains experimental and opt-in.
- **Abiso dual-lens battery camera** (model tentatively `QW8` from a buyer photo of the label on the Amazon listing; owner's label is blurry; fixed + PTZ lens, classic `PPPP` transport, no RTSP, firmware `20.222.109.16`, MCU `10.12.78`, Ingenic/`os02n10` from diagnostics): 2304x1296 snapshots reported on both lenses. No FCC ID visible beyond logo; no firmware dump available.

## Contributing and disclaimer

Hardware reports, translations, protocol research, and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

The author is a professional software engineer who actively maintains this integration, with minimal dependencies monitored for security updates. AI tools assist with development, and the author reviews and tests the code. It is not affiliated with, endorsed by, or connected to Ok Smart, VeePai, VStarCam, or EVERSECU.

## Credits and license

- **Brown Fine Security** - P2P substitution table and cipher algorithm ([vstarcam-p2p-decrypt](https://github.com/BrownFineSecurity/vstarcam-p2p-decrypt), MIT). Their copyright and permission notice are preserved in `custom_components/okam_local/okam/cipher.py` and [LICENSE](LICENSE).
- **[alejandr003/CamReverse](https://github.com/alejandr003/CamReverse)** - independent O-KAM reverse-engineering reference.
- **[feletoch/-O-KAM-local-control-research](https://github.com/feletoch/-O-KAM-local-control-research)** - independent O-KAM local control reference.
- **thingino-firmware community** - compiled-in CGI endpoint discovery method.
- **VStarCam / veesky official CGI documentation** - command semantics cross-reference.

Licensed under MIT - see [LICENSE](LICENSE).
