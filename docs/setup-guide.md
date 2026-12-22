# Setup guide

This guide explains every setup path in **O-KAM Local**, what each mode gives you, and what happens under the hood. No Wireshark, no SSH/telnet, and no manual tokens required.

---

## First: pick your mode

You can run your camera **100% locally** (no O-KAM app) or **keep the O-KAM app alongside Home Assistant**.

| Feature | Full Local | Keep App + All Controls (1-time login) | Keep App (No Login) |
|---|---|---|---|
| Live RTSP video (all lenses, main + sub) | Yes | Yes | Yes |
| PTZ move, stop, presets & patrol | Yes | Yes | ONVIF move/stop only |
| Spotlight, siren, night vision, night light mode, IR light brightness | Yes | Yes | No |
| Speaker & microphone volume sliders | Yes | Yes | No |
| Image rotation, anti-flicker, brightness/contrast/saturation, show timestamp on video, clock time & date formats, hide status LED | Yes | Yes | No |
| Live text overlay and corner positions (`Text on video` entity, `set_osd` service) | Yes | Yes | Yes |
| Person tracking, show person outline, person sensitivity, motion detection | Yes | Yes | No |
| Local motion detection (`Motion` binary sensor + `Last motion` image, opt-in) | Yes (opt-in) | Yes (opt-in; stops phone push while enabled) | No |
| Clock sync, restart, WiFi network & signal, main/sub stream bitrate & fps | Yes | Yes | Firmware version / CPU / memory / active connections only |
| O-KAM Pro mobile app still works | No (cloud removed) | Yes | Yes |
| O-KAM login needed | Never | Once at setup (never saved) | Never |
| Works 100% offline (WAN blocked) | Yes | Yes (after setup; app needs internet) | Needs internet for the phone app |

Text overlay works in no-login mode too. Person sensitivity (`Level 0` - `Level 3`, owner mode) adjusts how readily built-in person detection triggers; try the levels live to see which works best in your scene. Clock date format remembers the last choice made in Home Assistant (the camera does not report its current date format, so changes made in the O-KAM app will not update HA).

---

## Which path is mine?

| Your camera right now | What you want | Go to |
|---|---|---|
| Not on WiFi yet (fresh or factory-reset) | 100% local, no O-KAM app | [Path A](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free) |
| Plugged in via Ethernet (not paired to app) | 100% local, no WiFi/QR needed | [Path B](#path-b-plugged-in-via-ethernet-not-paired-to-app---100-cloud-free) |
| Already in the O-KAM app | Keep using the app + add to HA | [Path C](#path-c-already-in-the-o-kam-app---keep-the-app--add-to-ha) |
| Already in the O-KAM app | Remove app/cloud, unlock all controls | [Path D](#path-d-already-in-the-o-kam-app---go-fully-local) |

*(Not on WiFi yet and want to **keep** the O-KAM app? Set up the camera in the O-KAM app first, then follow [Path C](#path-c-already-in-the-o-kam-app---keep-the-app--add-to-ha).)*

---

## Step 1: Install O-KAM Local in Home Assistant

### Via HACS (recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ticocarrilho&repository=ha-okam&category=integration)

1. Click the button above (or open **HACS** -> `...` -> **Custom repositories** and add `https://github.com/ticocarrilho/ha-okam` as an **Integration**).
2. Download **O-KAM Local** and restart Home Assistant.

### Manual install
Copy `custom_components/okam_local` into your Home Assistant `<config>/custom_components/okam_local` folder and restart Home Assistant.

---

## Step 2: Follow your path

### Path A: Not on WiFi yet (fresh or factory-reset) - 100% cloud-free

No O-KAM app or vendor account is ever needed.

1. Power on the camera and make sure it is in pairing mode (if it was previously paired, hold the physical reset button until it resets).
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local**.
3. Choose **Camera not on WiFi yet (fresh or factory-reset)** -> **Fully local - show QR code (no app)**.
4. Enter your **2.4 GHz** WiFi name and password (5 GHz is not supported by these cameras; leave password blank for open WiFi).
5. Turn your screen brightness up and hold the QR code 15-25 cm in front of the camera lens.
   - Tip: if the QR code is too small on your screen, copy the full-screen link shown below the QR and open it in a new browser tab.
6. The camera chimes and says *"Wireless connected"*. Wait ~15 seconds, then click **Submit** (if you are on Docker/VLANs where auto-discovery cannot see the camera, pick **Enter camera IP manually** under **Next step**).
7. HA detects the unbound camera and opens **Set up this camera** (1-click local setup): enter a camera name, leave the RTSP password as `888888` unless you want a custom one, and click **Submit**.

### Path B: Plugged in via Ethernet (not paired to app) - 100% cloud-free

No WiFi, no QR code, and no O-KAM app needed.

1. Plug the camera into your router or switch with an Ethernet cable and power it on.
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the discovered camera IP (once you have at least one camera added, HA also shows automatic discovery cards for additional cameras).
3. HA sees the camera is unbound and opens **Set up this camera** (1-click local setup): enter a camera name and click **Submit**.

### Path C: Already in the O-KAM app -> Keep the app + add to HA

You have two options that both keep the O-KAM mobile app working:

#### Option C1: Keep app + all controls (1-time login, recommended)

Unlocks **every** local control (spotlight, siren, speaker/mic volume, night vision, night light mode, presets, patrol, person tracking, clock sync, WiFi signal, and all lenses) while keeping the O-KAM app untouched.

1. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera (or click **Configure -> Submit** on a discovery card).
2. Choose **Keep app + all controls (1-time login)**.
3. Sign in once with your O-KAM email/username and password -> click **Submit**.
   - Your O-KAM password is **never saved**; HA extracts only the camera's local credentials and auto-enables live video and pan/tilt if needed.
   - *Signed up with Google or Apple (no password)?* Set an account password once in the O-KAM app under Account Settings, or use Option C2 below.

#### Option C2: Keep app + video & PTZ (no login)

No O-KAM login required; gives live video (all lenses), ONVIF pan/tilt, and CPU/memory/active connections sensors.

1. Open the O-KAM app on your phone:
   - Open your camera -> tap the **gear icon** -> **Device Settings**
   - Tap **Plaintext password settings**
   - Turn **Enable clear text password** ON
   - Enter a password (minimum 8 characters) -> tap **Submit**
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera.
3. Choose **Keep app + video & PTZ (no login)**.
4. Enter a camera name and the exact local password you set in step 1 -> click **Submit**.

### Path D: Already in the O-KAM app -> Go fully local

Use this to remove cloud/app ownership and unlock every control (PTZ, center camera, presets, patrol, spotlight, siren, night vision, person tracking, clock sync, WiFi signal).

1. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera (or click **Configure -> Submit** on a discovery card).
2. Choose **Fully local (removes app)**.
3. Open the O-KAM app one last time:
   - Camera settings -> **Delete Device**.
   - **Important**: delete it from the *app*, do not hold the physical reset button on the camera. App-delete keeps your WiFi credentials intact while making the camera unowned.
4. Wait ~15 seconds, then click **Submit** in Home Assistant.
5. HA sees the camera is now unbound and opens **Set up this camera** (1-click local setup): enter a camera name and click **Submit**.
6. You can now uninstall the O-KAM app.

---

## What does "1-click local setup" actually do? (Why no password?)

An unbound (factory-fresh or app-deleted) camera still uses the factory default password (`888888`), so Home Assistant does not need to ask you for one.

When you enter a camera name (and optionally a custom RTSP password, which defaults to `888888`) and click **Submit**, Home Assistant automatically:

1. **Connects with the factory default** (`888888`).
2. **Generates private local secrets** right inside Home Assistant: a random owner password, a random 64-byte login token, and a random numeric account ID (never sent to any cloud).
3. **Binds the camera to Home Assistant** and rotates the camera's owner password away from `888888` so nothing else on your LAN can take it over.
4. **Verifies the new credentials** and reads the camera's unique device ID.
5. **Unlocks local RTSP** (port `10554` for the main lens, plus `10555+` on multi-lens models) and **ONVIF** (`10080`) immediately, with no reboot required.
6. **Saves the credentials** in Home Assistant's config entry storage and creates all entities.

---

## Switching modes later

- **From Keep O-KAM App to Full Local**: go to **Settings -> Devices & services -> Add integration -> O-KAM Local**, pick the camera, choose **Fully local (removes app)**, tap **Delete Device** in the O-KAM app, and finish **Set up this camera**. Home Assistant updates the existing entry in place and unlocks all full-local entities.
- **From Full Local back to the O-KAM App**: enable and press **Factory reset (keeps WiFi)** in the device's **Diagnostic** card (disabled by default) or hold the physical reset button, then pair the camera in the O-KAM app. To keep it in HA too, re-add it via **Add integration -> O-KAM Local** in **Keep app + all controls (1-time login)** or **Keep app + video & PTZ (no login)** mode (or delete the old HA entry).

---

## Cameras on a different subnet, VLAN, or VPN (e.g. Tailscale)

Automatic LAN discovery uses UDP broadcast, which does not cross routers or VLANs. To add a camera on another subnet, choose **Enter IP address or scan subnet** in the setup wizard and enter either the camera's exact IP (for example `192.168.20.50`) or a `/24` subnet to scan it (for example `192.168.20.0/24` or `192.168.20.*`).

How the camera's control channel behaves across routers depends on which P2P transport your camera model uses:

- **Newer `HLP2P` cameras (UDP `65530`)**: both the initial handshake (`65530`) and the dynamic session port are initiated **outbound from Home Assistant to the camera**. They work through routed VLANs, double-NAT, and VPNs (such as Tailscale) automatically with no special firewall rules, as long as HA can reach the camera's IP on UDP `65530`, dynamic UDP ports, and TCP `10554`+ / `10080` (for RTSP/ONVIF).
- **Classic `PPPP` cameras (UDP `32108`)**: Home Assistant sends discovery to `<camera_ip>:32108`, but the camera **replies from a random ephemeral UDP source port** back to HA's port.
  - Because the reply comes from a different port than `32108`, **stateful firewalls or NAT (including VPN subnet-router SNAT/masquerading)** often drop the reply even when TCP RTSP (`10554`) works fine.
  - **Between routed VLANs (no NAT)**: allow UDP from `<ha_ip> -> <camera_ip>:32108` AND allow UDP from `<camera_ip>:any -> <ha_ip>:any`, plus TCP `10554`+ and `10080`.
  - **Across NAT / double-NAT / VPN SNAT**: either disable SNAT between the subnets (with a static return route on the camera's router) or forward incoming UDP from `<camera_ip>` on the router doing NAT to `<ha_ip>` **without remapping the destination port** (preserve the exact UDP port; do not map a port range to a port range).

---

## Optional: Local motion detection (experimental)

Set **Motion alerts** to **Home Assistant** under **Configuration** on the camera's device page if you want a `binary_sensor.<camera>_motion` entity and an in-memory `image.<camera>_last_motion` snapshot without external NVR software. Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

It needs an owner-login setup and is not available in Keep App no-login mode. Details, limitations, and turning it off: [Local motion detection](local-motion.md).

## Optional: Block the camera from the internet

In **Full Local** mode, the camera does not need internet access, though its firmware will still try to phone home. To make it 100% offline, block its cloud domains at your router, Pi-hole, or AdGuard Home - see the [WAN blocking guide](wan-blocking.md).

## Next steps

- **Frigate / NVR**: see the [RTSP & Frigate guide](rtsp-frigate.md).
- **Sub-second WebRTC live view**: see the [go2rtc guide](go2rtc.md) (built-in HA stream works out of the box; external `go2rtc` is opt-in under **Configure -> Advanced**).
- **Troubleshooting & bug reports**: see the [Debug logging guide](debug-logging.md). If streams do not load on an older setup, enable and press **Enable RTSP / ONVIF** in the device's **Diagnostic** card (disabled by default).
