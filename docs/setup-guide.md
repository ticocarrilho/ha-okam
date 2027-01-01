# Setup guide

**Upgrade requirement:** This release requires Home Assistant Core **2026.2.3** or later. Upgrade Core before installing or updating O-KAM Local. If you need to stay on an earlier Core version, keep your existing integration version.

This guide walks through every way to add your O-KAM or EVERSECU camera to Home Assistant. No network capture tools, SSH/telnet, or manual tokens are needed.

**Contents:** [Which path is mine?](#which-path-is-mine) | [Install](#step-1-install-o-kam-local-in-home-assistant) | [Battery cameras](#cameras-without-local-rtsp-experimental) | [WiFi changes](#change-wifi-network) | [Recovery](#recovery-and-switching-modes) | [Advanced topics](#advanced-topics)

---

## Which path is mine?

Pick the row that matches your camera right now:

| Your camera right now | What you want | Go to |
|---|---|---|
| Not on WiFi yet (new or reset) | **Fully local (removes app)**, no O-KAM app | [Path A (QR code)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free) |
| Plugged in with Ethernet (not in app) | **Fully local (removes app)**, no WiFi needed | [Path B (Ethernet)](#path-b-plugged-in-via-ethernet-not-paired-to-app---100-cloud-free) |
| Several new or unbound (not yet linked to an O-KAM account) cameras on network | Adopt a batch in one wizard | [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras) |
| Already in the O-KAM app | **Keep app + all controls** or **Keep app + video & PTZ** (PTZ: pan and tilt) | [Path C (keep app)](#path-c-already-in-the-o-kam-app---keep-the-app--add-to-ha) |
| Several cameras already in the O-KAM app | Import a batch with one 1-time login | [Import many from O-KAM account](#import-many-cameras-from-your-o-kam-account) |
| Already in the O-KAM app | **Fully local (removes app)** | [Path D (go fully local)](#path-d-already-in-the-o-kam-app---go-fully-local) |

Not on WiFi yet and want to **keep** the O-KAM app? Set up the camera in the O-KAM app first, then follow [Path C](#path-c-already-in-the-o-kam-app---keep-the-app--add-to-ha).

To see every feature included in each mode, jump to [Compare setup modes](#compare-setup-modes).

---

## Step 1: Install O-KAM Local in Home Assistant

### Via HACS (recommended)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ticocarrilho&repository=ha-okam&category=integration)

1. Click the button above, or open **HACS** -> `...` -> **Custom repositories** and add `https://github.com/ticocarrilho/ha-okam` as an **Integration**.
2. Download **O-KAM Local** and restart Home Assistant.

### Manual install

Copy `custom_components/okam_local` into your Home Assistant `<config>/custom_components/okam_local` folder and restart Home Assistant.

---

## Step 2: Follow your path

### Path A: Not on WiFi yet (fresh or factory-reset) - 100% cloud-free

> **Experimental:** Multi-camera QR pairing sessions are experimental. Keep QR setup handy if a camera needs attention during setup.

This path sets up cameras in **Fully local (removes app)** mode with no O-KAM app or vendor account. One **30-minute pairing session** works for a single camera or many cameras in a row.

1. Power on each camera and make sure it is in pairing mode. **Warning:** a physical reset erases saved WiFi settings; if the camera was paired before, hold the physical reset button until it resets.
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local**.
3. Choose **Camera not on WiFi yet (fresh or factory-reset)** -> **Fully local - show QR code (no app)**. You can also choose **Set up in O-KAM app first**, or go **Back to camera list** for manual IP/subnet setup.
4. Fill in the session settings before showing the QR code:
   - **2.4 GHz WiFi name and password:** 5 GHz WiFi is not supported. Leave the password blank for open WiFi. Your password stays in memory only while building the QR code and is never saved by Home Assistant.
   - **Name prefix** (default `Camera`): cameras are named `Prefix 01`, `Prefix 02`, and so on, continuing past any existing cameras with that prefix. You can rename cameras later on each device page.
   - **RTSP stream password:** password for local video streams (RTSP), prefilled from your current session default (or `888888`).
   - **Show O-KAM cameras sidebar panel:** off by default. If checked, enables the sidebar panel on the **first added camera** in the session (turn it off later under **Configure** and restart Home Assistant).
5. **Warning:** the QR code contains your WiFi password. Shred or delete any printout when done. Turn screen brightness up and hold the QR code **15-25 cm** in front of each camera lens:
   - Wait for *Wireless connected*, then move to the next camera. Allow **15-20 seconds** after the last chime for Home Assistant to find it.
   - The full-screen link shows a countdown, a count of cameras ready for review, and optional sound alerts.
6. Tap **Submit** in Home Assistant to stop discovery and review the list. Tapping **Stop session** on the second screen also ends discovery and invalidates the link; return to Home Assistant and tap **Submit** to review. Closing the wizard without confirming leaves discovery running for up to 30 minutes and changes no camera ownership.
7. **Warning - select only cameras you own.** The list can include wired cameras or other devices already on your network. Check each IP address against your router. If unsure, cancel setup. Tap **Submit** to change the selected cameras' passwords and hand control to Home Assistant. Motion alerts go to Home Assistant by default.
8. Review the summary and tap **Submit** to finish.
   - **If 0 cameras joined:** confirm you used **2.4 GHz** WiFi and the camera is in pairing mode. **Warning:** a physical reset erases saved WiFi settings; if the camera was paired before, hold the physical reset button until it resets. You can also choose **Add integration -> O-KAM Local -> Enter IP address or scan subnet** (helpful on Docker, separate VLANs, or when re-adding a reset camera).
   - **If a camera shows added (live video pending):** open its device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.

### Path B: Plugged in via Ethernet (not paired to app) - 100% cloud-free

No WiFi, no QR code, and no O-KAM app needed. This sets up the camera in **Fully local (removes app)** mode.

> **Warning - select only a camera you own.** The list can include other wired cameras or devices already on your network. Check the IP address against your router before picking or submitting a camera. If unsure, cancel setup.

1. Plug the camera into your router or switch with an Ethernet cable and power it on.
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the discovered camera IP. Once one camera is set up, Home Assistant also scans your home network automatically in the background (see [Automatic LAN discovery](#automatic-lan-discovery)).
3. Home Assistant detects that the camera is unbound and opens **Set up this camera** (1-click local setup). Enter a camera name and an optional RTSP video password (default `888888`), then tap **Submit**. Motion alerts go to **Home Assistant** by default and can be changed anytime on the device page.

**Adding multiple cameras?** Already-configured cameras are hidden from the picker and from manual subnet scans. For several unbound cameras at once, use [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras). Paired cameras stay on account import or manual single setup.

While Home Assistant stays running, the wizard remembers your last RTSP password, manual IP/subnet target, and (for manual-credential setups) motion-alert choice in memory so you do not have to retype them. These clear on restart. **Keep app + all controls (1-time login)** always defaults to **O-KAM app** alerts, and O-KAM account and WiFi passwords are never cached.

### Bulk local adoption (multiple unbound cameras)

> **Experimental:** Bulk local adoption is experimental. For cameras not on WiFi yet, use [Path A (QR code)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free).

Use this when two or more new or app-deleted (unbound) cameras are already on your home network, for example on Ethernet or after WiFi setup.

1. Open the batch discovery card (shown automatically when 4 or more new cameras appear), or go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and choose **Set up multiple ready cameras** (shown when 2 or more unconfigured cameras are found on your network or via a manual subnet scan).
2. Home Assistant checks which cameras are unbound:
   - **0 unbound:** shows how many cameras were paired or did not answer, with a shortcut to [Import many cameras from your O-KAM account](#import-many-cameras-from-your-o-kam-account) (default when paired cameras were found) or back to the camera list.
   - **1 unbound:** jumps straight to 1-click local setup if no other cameras were skipped; otherwise opens the checklist so you can see the skipped-camera notes.
   - **2 or more unbound:** opens a pre-checked list showing each camera's IP address plus a short ID tag when known (last 6 characters of the device ID on newer `HLP2P` cameras, or a 6-character `ppp:<tag>` fingerprint on classic `PPPP` cameras). Paired cameras are skipped with a plain count note.
3. **Select only cameras you own**, uncheck any you want to skip, and set shared defaults before Home Assistant changes any camera:
   - **Name prefix** (default `Camera`): creates numbered names (`Prefix 01`, `Prefix 02`, ...), continuing past any existing cameras with the same prefix.
   - **RTSP stream password:** prefilled from your current session default (or `888888`).
   - **Motion alerts in Home Assistant:** on by default (no O-KAM app is paired).
   - **Show O-KAM cameras sidebar panel:** off by default. If checked, enables the panel on the **first added camera** in the batch so you only need to turn it off in one place later.
4. Tap **Submit**. Home Assistant adopts and saves each camera one by one, finishing each save before starting the next:
   - Already-completed cameras stay saved even if your phone locks, you switch tabs, or you close the dialog.
   - A failure on one camera is reported cleanly without stopping the rest.
   - If a camera shows **added (live video pending)**, open its device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.
5. Review the summary (failures and live-video-pending items appear first) and tap **Submit** to finish.

After bulk setup, you can enable the **O-KAM cameras** sidebar panel to preview each camera, flash its spotlight to see which physical unit it is, and rename it in place.

### Path C: Already in the O-KAM app -> Keep the app + add to HA

Both options below keep the O-KAM phone app working alongside Home Assistant.

#### Option C1: Keep app + all controls (1-time login, recommended)

Unlocks every local control (spotlight, siren, speaker and mic volume, night vision, night light mode, presets, patrol, person tracking, clock sync, WiFi signal, and all lenses) while keeping the O-KAM app untouched.

1. Go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera (or tap **Configure -> Submit** on a discovery card).
2. Choose **Keep app + all controls (1-time login)**.
3. Sign in once with your O-KAM email or username and password, then tap **Submit**. You can also enter a custom camera name (overrides the O-KAM nickname) and, on RTSP-capable models, an optional RTSP video password used only if local RTSP is not already enabled (cameras with RTSP already on keep their current video password).
   - Home Assistant confirms the camera's identity before enabling local video (RTSP) and pan-tilt (ONVIF) automatically.
   - Your O-KAM password is **never saved**. Home Assistant extracts only the camera's local credentials.
   - Models without local RTSP skip the RTSP unlock and use the experimental no-RTSP path instead (see [Cameras without local RTSP (experimental)](#cameras-without-local-rtsp-experimental)).
   - *Signed up with Google or Apple (no password)?* Set an account password once in the O-KAM app under Account Settings, or use [Option C2](#option-c2-keep-app--video--ptz-no-login) on RTSP-capable models that support Plaintext password settings.
4. **Warning (phone alerts):** On **Where should motion alerts go?**, keep **O-KAM app** (default) if you want phone push alerts to continue. Choosing **Home Assistant** stops O-KAM phone push alerts while enabled. Tap **Submit**. You can change this anytime under **Configuration** on the camera's device page.

#### Option C2: Keep app + video & PTZ (no login)

No O-KAM login needed. Gives live video (all lenses), pan-tilt-zoom (ONVIF), live text overlay, and basic health sensors (firmware, CPU, memory, active connections). Does not include spotlight, siren, night settings, presets, tracking, or local motion.

1. In the O-KAM app on your phone:
   - Open your camera -> tap the **gear icon** -> **Device Settings**.
   - Tap **Plaintext password settings**.
   - Turn **Enable clear text password** ON.
   - Enter a password (at least 8 characters) -> tap **Submit**.
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera.
3. Choose **Keep app + video & PTZ (no login)**.
4. Enter a camera name and the exact local password you set in step 1 -> tap **Submit**.

### Import many cameras from your O-KAM account

> **Experimental:** Bulk import from an O-KAM account is experimental.

Use this when several cameras are already in the O-KAM app and you want to add them all in **Keep app + all controls (1-time login)** mode with one login.

1. Go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and choose **Import cameras from O-KAM account (one login for all)**. If bulk local setup finds only paired cameras, its screen also links straight here.
2. Enter your O-KAM email or username and password, plus an optional `/24` subnet (such as `192.168.20.0/24` or `192.168.20.*`) if cameras sit on another network (VLAN).
   - Home Assistant automatically scans up to 3 `/24` subnets from cameras you already configured (most-populated first, skipping Home Assistant's own primary subnet which broadcast already covers and any duplicate you entered). Fill in the subnet field on a first import, on a new VLAN, or if your cameras span more than 3 subnets.
   - Your O-KAM password is used **once in memory** and is **never saved**.
   - Home Assistant checks all O-KAM account regions together and combines matches (if one region fails while another succeeds, it continues with the regions that succeeded).
   - Matching runs **read-only** first. Nothing on any camera changes until you confirm the checklist. Home Assistant confirms each camera's identity before enabling local video and pan-tilt automatically.
   - *Speed note:* newer `HLP2P` cameras advertise their ID on the network and match fast. Large groups of classic `PPPP` cameras take longer because Home Assistant checks each camera one by one (without timing out login).
   - If **0 cameras** match, check power, online status, the subnet field, and your account region; you can retry, enter an IP/subnet manually, or return to the list.
3. Review the pre-checked list of matched cameras (shown with O-KAM **nickname**, **IP address**, and a short `ppp:<tag>` on classic `PPPP` cameras when known):
   - Uncheck any cameras you want to skip.
   - Already-added cameras are skipped automatically (with a count note).
   - Account cameras not found on this network are listed by nickname, and unmatched network cameras are noted by count.
4. Set shared defaults before Home Assistant changes any camera:
   - **Motion alerts:** defaults to **O-KAM app** so phone push alerts continue. **Warning:** switching to **Home Assistant** stops O-KAM phone push alerts while enabled.
   - **RTSP stream password (optional):** used only when enabling RTSP on capable cameras that do not have it yet (leave blank for `888888`, never prefilled). Cameras with RTSP already enabled keep their current video password, and no-RTSP models skip unlock.
   - **Show O-KAM cameras sidebar panel:** off by default. If checked, enables the panel on the **first added camera** in the batch.
5. Tap **Submit**. Home Assistant connects, unlocks RTSP/ONVIF only where needed, and saves each camera immediately before moving to the next:
   - Individual failures are isolated and reported without stopping the rest.
   - If a camera shows **added (live video pending)**, open its device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.
6. Review the summary (by nickname, failures and live-video-pending items first) and tap **Submit** to finish. Staged cloud credentials clear from memory when the flow finishes or cancels.

### Path D: Already in the O-KAM app -> Go fully local

Use this to switch a paired camera to **Fully local (removes app)** mode and unlock every control without the O-KAM app or cloud.

> **Warning:** Tapping **Delete Device** in the O-KAM app transfers control to Home Assistant and stops O-KAM app access, remote cloud viewing, and vendor phone push alerts. Do **not** hold the physical reset button on the camera unless you want to erase its WiFi settings.

1. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera (or tap **Configure -> Submit** on a discovery card).
2. Choose **Fully local (removes app)**.
3. Open the O-KAM app one last time: go to camera settings and tap **Delete Device**. App-delete keeps your WiFi credentials intact while making the camera unowned.
4. Wait about 15 seconds, then tap **Submit** in Home Assistant.
5. Home Assistant sees the camera is now unbound and opens **Set up this camera** (1-click local setup). Enter a camera name and tap **Submit**.
6. You can now uninstall the O-KAM app.

### What does "1-click local setup" actually do? (Why no password?)

An unbound (new or app-deleted) camera still uses the factory default password (`888888`), so Home Assistant does not ask you for one. When you enter a camera name (and optional RTSP video password, default `888888`) and tap **Submit**, Home Assistant automatically:

1. Connects using the factory default (`888888`).
2. Creates private local credentials inside Home Assistant (a random owner password, a random 64-byte login token, and a random numeric account ID), never sent to any cloud.
3. Saves a private recovery copy tied to the camera identity, binds the camera to Home Assistant, and replaces the default `888888` owner password so nothing else on your network can take it over.
4. Verifies the new credentials and reads the camera's unique device ID.
5. Unlocks local RTSP video (port `10554` for the main lens, plus `10555+` on multi-lens models) and ONVIF pan-tilt (`10080`) immediately without a reboot on models that support them (no-RTSP models skip this step).
6. Saves the credentials immediately in Home Assistant storage, creates all entities, and sets motion alerts to **Home Assistant** by default (changeable anytime on the device page).

---

## Compare setup modes

| Feature | Fully local (removes app) | Keep app + all controls (1-time login) | Keep app + video & PTZ (no login) |
|---|---|---|---|
| Live RTSP video (all lenses, main + sub) | Yes | Yes | Yes |
| PTZ move, stop, presets, default preset & patrol | Yes | Yes | ONVIF move/stop only |
| Spotlight, siren, night vision, night light mode, IR brightness | Yes | Yes | No |
| Speaker & microphone volume sliders | Yes | Yes | No |
| Rotation, anti-flicker, image tuning, timestamp, clock formats, hide LED | Yes | Yes | No |
| Live text overlay (`Text on video`, `set_osd` service) | Yes | Yes | Yes |
| Person tracking, person outline, person sensitivity, motion detection | Yes | Yes | No |
| Local motion alerts (`Motion` sensor + `Last motion` image) | Yes (on by default) | Yes (opt-in; stops phone push) | No |
| Clock sync, restart, WiFi & stream sensors | Yes | Yes | Firmware / CPU / memory / connections only |
| O-KAM app still works | No (cloud removed) | Yes | Yes |
| O-KAM login needed | Never | Once at setup (never saved) | Never |
| Works 100% offline (internet blocked) | Yes | Yes after setup (app needs internet) | Needs internet for the app |

A few control notes:

- **Live text overlay:** works in all three modes, including **Keep app + video & PTZ (no login)**.
- **Person sensitivity (`Level 0` - `Level 3`, experimental):** available in **Fully local (removes app)** and **Keep app + all controls (1-time login)** modes. Adjusts how easily built-in person detection triggers; test live in your scene.
- **Clock date format:** remembers your last choice in Home Assistant (the camera does not report its current date format, so changes made in the O-KAM app do not sync back).
- **Default preset:** save a preset first using **Save preset 1-5** (hidden by default under **Configuration** on the device page) before selecting it as **Default preset**, so the camera has a stored position to return to after its fixed built-in idle delay.

> **Cameras without local RTSP (experimental):** some models do not run a local RTSP or ONVIF server. On supported classic-transport models, Home Assistant creates a camera entity with cached dashboard stills and experimental live view (requires `ffmpeg` on the Home Assistant host). See [Cameras without local RTSP (experimental)](#cameras-without-local-rtsp-experimental).

---

## Change WiFi network

> **Experimental:** Changing WiFi from Home Assistant is experimental. Keep QR setup handy if the camera does not reconnect.

WiFi cameras set up in **Fully local (removes app)** or **Keep app + all controls (1-time login)** mode can switch WiFi networks from **Configure -> Change WiFi network**. Ethernet-only cameras and **Keep app + video & PTZ (no login)** cameras do not show this option.

**Before moving a classic `PPPP` camera across routers:** moving a classic `PPPP` camera (UDP `32108`) across stateful NAT or a firewall can block Home Assistant rediscovery and local control (even if RTSP/ONVIF still look open) because replies come from random UDP ports. Check [Cameras on a different subnet, VLAN, or VPN](#cameras-on-a-different-subnet-vlan-or-vpn-eg-tailscale) first.

1. Open your camera under **Settings -> Devices & services -> O-KAM Local** and tap **Configure**.
2. Tap **Change WiFi network** and pick a **2.4 GHz** network (or enter a hidden network manually; 5 GHz is not supported).
3. If the new network is on a different router or VLAN, turn on **New WiFi is on a different subnet**, tap **Submit** to reveal the field, and enter its `/24` subnet, wildcard, or an IP on that subnet (for example `192.168.20.0/24`, `192.168.20.*`, or `192.168.20.50`).
4. Enter the WiFi password (skipped for open networks). **Warning:** check the WiFi password carefully before confirming. A wrong password leaves the camera offline until a physical reset (which erases saved WiFi settings) and re-running [Path A (QR code)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free) or re-pairing in the O-KAM app. Once verified, confirm that Home Assistant can reach the new network.
5. Home Assistant sends the change once per confirmation and waits up to 90 seconds to rediscover and verify the camera (checking the old IP, network broadcast, your primary `/24` subnet, and any target subnet you entered).

Keep in mind:

- The camera disconnects and may return at a new IP. Home Assistant updates the saved IP only after verifying the camera responds with the same credentials. Setting a DHCP reservation on your router keeps IPs stable.
- Open (no-password) networks save the new WiFi name, but the camera may need a power cycle to connect.
- **If it times out on another subnet:**
  - Check your router's DHCP client list for the camera's new IP address.
  - Enter that IP or `/24` subnet on the recovery screen to search and verify without resending WiFi settings.
  - You can also update a stale IP later under **Camera IP address** (verified before saving): go to **Configure -> Camera settings** on online WiFi cameras in owner modes, or directly under **Configure** on wired, no-login, or offline cameras.
- **If the WiFi password was wrong:** the camera stays offline until you reset it. **Warning:** a physical reset erases saved WiFi settings; hold the camera's physical reset button until it resets. Then re-run [Path A (QR code)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free) from **Add integration** (or re-pair in the O-KAM app if keeping the app). Remove the old Home Assistant entry first, or enter the new IP via **Enter IP address or scan subnet**, because QR discovery skips already-configured cameras.

---

## Recovery and switching modes

### Recover an interrupted setup

If setup loses contact or cannot save the camera entry:

1. Fix any Home Assistant storage issue first.
2. Go to **Add integration -> O-KAM Local -> Enter IP address or scan subnet**, enter the same camera IP, and confirm **Recover camera setup**.
3. Home Assistant verifies the camera and retries the save without changing the password again.

If verification fails, keep the recovery data and double-check the camera IP. Protect your Home Assistant configuration and backups because they contain local credentials. The recovery copy is removed automatically after a later Home Assistant restart loads matching credentials and connects.

### Switching modes later

When entering existing local credentials manually, the camera must report its identity, and any device ID you enter must match one of the IDs the camera reports.

- **From Keep app to Fully local (removes app):**
  > **Warning:** Tapping **Delete Device** in the O-KAM app stops O-KAM app access, remote cloud viewing, and vendor phone alerts. Do not hold the physical reset button unless you want to erase WiFi settings.
  1. Go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and choose **Enter IP address or scan subnet** (already-configured cameras are hidden from the picker).
  2. Enter the camera's IP, choose **Fully local (removes app)**, tap **Delete Device** in the O-KAM app, and finish **Set up this camera**.
  3. Home Assistant updates the existing entry in place and unlocks all controls.
- **From Fully local (removes app) back to the O-KAM app:**
  1. To keep your saved WiFi settings, enable and press **Factory reset (keeps WiFi)** in the device's **Diagnostic** card (disabled by default). **Warning:** a physical reset erases saved WiFi settings; only if you cannot use the Diagnostic button (or want to wipe WiFi), hold the physical reset button until the camera resets.
  2. Pair the camera in the O-KAM app.
  3. To keep it in Home Assistant too, delete the old entry and re-add normally, or choose **Add integration -> O-KAM Local -> Enter IP address or scan subnet**, enter the IP, and choose **Keep app + all controls (1-time login)** or **Keep app + video & PTZ (no login)** to update the existing entry in place.

---

## Advanced topics

### Automatic LAN discovery

*Read this if you want to know how Home Assistant finds new cameras on your network or handles IP changes.*

After your first camera is added (no background scan runs before your first manual **Add integration**), O-KAM Local scans your network on startup and every **15 minutes** across both camera generations (classic `PPPP` and newer `HLP2P`):

- **1 to 3 new cameras:** creates one discovery card per camera.
- **4 or more new cameras:** collapses them into one batch card (`O-KAM Local (N cameras)`) that opens [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras).
- **Deduplication:** already-configured cameras are matched by ID and IP and hidden from discovery cards, the setup picker, and manual subnet scans.
- **Ignoring cards:** clicking **Ignore** on one camera hides that camera. Clicking **Ignore** on a batch card suppresses all future batch cards until you un-ignore it under **Settings -> Devices & services -> Show ignored integrations** (you can still run **Set up multiple ready cameras** manually anytime).
- **DHCP IP changes:** newer `HLP2P` cameras report their transport ID during discovery, and classic `PPPP` cameras use a saved discovery fingerprint (older entries backfill automatically when seen online at their saved IP). Setting a DHCP reservation on your router is still recommended; update **Camera IP address** in **Configure** if an IP changes.
- **Newer camera models:** discovery and setup probe additional camera variants automatically, which may take slightly longer when a camera does not answer right away.

### Cameras on a different subnet, VLAN, or VPN (e.g. Tailscale)

*Read this if your cameras are on a separate network (VLAN), router, or VPN from Home Assistant.*

- Automatic discovery uses local broadcast, which does not cross routers or VLANs.
- Choose **Enter IP address or scan subnet** in the wizard and enter an exact IP (for example `192.168.20.50`) or a `/24` subnet (`192.168.20.0/24` or `192.168.20.*`).
- Leave **Device ID (optional, for newer cameras)** blank normally so manual setup stays 100% offline.
- Fill in **Device ID** from the camera label or app device info only if a single-IP setup times out on a newer model (it is ignored for `/24` scans).

Firewall needs depend on your camera's protocol generation:

- **Newer `HLP2P` cameras (UDP `65530`):** Home Assistant opens both the handshake (`65530`) and session port outbound to the camera. These work across routed VLANs, double-NAT, and VPNs (such as Tailscale) automatically as long as Home Assistant can reach UDP `65530`, dynamic UDP ports, and TCP `10554`+ / `10080` (for RTSP/ONVIF).
- **Classic `PPPP` cameras (UDP `32108`):** Home Assistant sends to `<camera_ip>:32108`, but the camera replies from a random UDP source port. Stateful firewalls and NAT (including VPN subnet-router SNAT/masquerading) often drop those replies even when RTSP (`10554`) and ONVIF (`10080`) look open.
  - **Between routed VLANs (no NAT):** allow UDP `<ha_ip> -> <camera_ip>:32108` AND UDP `<camera_ip>:any -> <ha_ip>:any`, plus TCP `10554`+ and `10080`.
  - **Across NAT / double-NAT / VPN SNAT:** disable SNAT between subnets (with a static return route on the camera's router), or forward incoming UDP from `<camera_ip>` to `<ha_ip>` **without remapping the destination port** (preserve exact UDP ports; do not map a port range to a port range).

### O-KAM cameras sidebar panel

*Read this if you want one sidebar page in Home Assistant to preview, identify, rename, and control all your cameras.*

The **O-KAM cameras** sidebar panel is optional and off by default.

**How to enable:**

1. Open any camera under **Settings -> Devices & services -> O-KAM Local** and tap **Configure** (choose **Camera settings** on online WiFi cameras in owner modes), or check **Show O-KAM cameras sidebar panel** during [Path A](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free), [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras), or [Import many cameras](#import-many-cameras-from-your-o-kam-account) (enables it on the first added camera in that session).
2. Turn on **Show O-KAM cameras sidebar panel** and tap **Submit**. The camera reloads and adds **O-KAM cameras** to the sidebar (it also loads on Home Assistant startup while enabled on any camera).

**How the panel works:**

- **Grouped controls:** organizes each camera into **Image**, **Night and light**, **Motion**, **PTZ**, and a collapsed **Details** section, hiding anything your model or mode does not support. Controls that are hidden by default appear only after you enable them on the camera's device page. Use **Live view & device** in the header to open the device page and live video streams.
- **Identify bar:** admins get **Inline rename** (edit and tap **Save name** or press Enter; hidden for non-admins). Cameras with a spotlight also get **Flash spotlight** (toggles the spotlight for 3 seconds to spot the physical unit, then restores its prior state and brightness; never uses the siren).
- **Safe PTZ hold:** holding a direction button automatically requests a stop after 5 seconds even if the browser disconnects. Release and press again to keep moving. If stopping fails, check the camera and tap **Retry Stop**; Home Assistant blocks further movement until a stop succeeds. In **Keep app + video & PTZ (no login)** mode, use directional buttons for short moves (single-step service requires owner controls).
- **Smart still previews:**
  - **Load behavior:** each camera shows a still preview (not live video) that loads only as you scroll near it and refreshes only while visible in an active tab.
  - **Refresh intervals by fleet size:** refresh intervals stretch automatically as you add cameras (10 s for up to 10 cameras, 20 s for 11-19, 30 s for 20+).
  - **Minimal updates:** collapsed **Details** sensor updates are skipped until expanded, and preview picture or token updates patch in place. Other state changes update only that camera's section without rebuilding the panel or re-fetching other cameras' previews (only adding, removing, reordering cameras, or status notices rebuild the panel).

**How to turn it off:** disable **Show O-KAM cameras sidebar panel** on every camera where it is enabled (only the first added camera if turned on during bulk setup), then restart Home Assistant.

### Large fleets and performance

*Read this if you run 20 or more cameras in Home Assistant.*

- **Sidebar panel load (~30+ cameras):** the sidebar panel already throttles and limits preview refreshes (see [O-KAM cameras sidebar panel](#o-kam-cameras-sidebar-panel)). Even so, Home Assistant still generates each visible snapshot while the panel is open, and its built-in stream worker can hold stream connections open for about 5 minutes after closing live view or generating stills. Close or leave the panel when done, or use external `go2rtc` to reduce snapshot overhead.
- **Home Assistant startup load (~20-30+ cameras):** Home Assistant limits concurrent first-refreshes to 4 at a time, spreads each camera's first scheduled poll deterministically (up to 25% of the poll interval, capped at 60 seconds, then steady polling with no drift), and staggers local motion startup over the first 30 seconds (up to 3 at a time, briefly showing `starting`). A timeout aborts stuck camera sessions so unresponsive cameras cannot block polls or emergency PTZ stops indefinitely. This avoids a startup spike, though total startup time still scales with camera count.
- **Shared snapshot cache cap:** cached dashboard stills across all cameras share a 96 MiB process-wide memory limit, evicting least-recently-used stills globally (oversize single frames are served directly without caching).

### Hidden-by-default controls

*Read this if you cannot find Save preset 1-5, Anti-flicker, clock format, Reset image settings, or Hide status LED.*

- **Starts hidden:** to keep new setups tidy, **Save preset 1-5**, **Anti-flicker**, **Clock time format**, **Clock date format**, **Reset image settings** (experimental), and **Hide status LED** start hidden under **Configuration** on the camera's device page.
- **Stays visible:** entities you already enabled stay enabled, and **Default preset** and **Show timestamp on video** stay visible.
- **How to enable a hidden control:** open the hidden/disabled entities list in the **Configuration** card footer on the device page, select the entity, and enable it. Entity IDs and names do not change.

### Cameras without local RTSP (experimental)

*Read this if you have a battery camera or another model that does not provide a standard local video stream (RTSP).*

Some O-KAM / VStarCam-family cameras have no local RTSP or ONVIF server. On classic `PPPP` models without RTSP, Home Assistant creates a single camera entity, or two (**PTZ lens main** and **Fixed lens main**, or **Lens 1 main** and **Lens 2 main** on models without pan/tilt) when the camera reports a second lens. Both lenses share one camera connection. If the camera was asleep when it was first added, wake it and reload the integration once so the second lens can be detected:

- **Experimental live view:** when `ffmpeg` is available on the Home Assistant host (included in standard Home Assistant OS and Container installs), opening live view starts an on-demand local stream **while the camera is awake (or after waking it if cloud wake is enabled below)**. The local stream address stays valid while the camera entity is loaded and stops working if removed or on restart. No background stream runs for stills.
- **Post-view idle hold:** after you close live view, Home Assistant's stream worker can hold the local stream open for about **5 minutes** before the proxy closes the camera stream, so the camera stays awake for a few minutes after you stop watching. Keep Home Assistant's **Preload stream** turned off on battery cameras.
- **Cached on-demand stills:** dashboard cards reuse a cached still for **10 seconds** (combining simultaneous refreshes or reusing an active live stream), sharing the **96 MiB** process-wide cache cap (oversize frames are served directly without caching). Failed grabs are never cached; Home Assistant serves the last good still for up to **5 minutes** on brief errors without waking the camera (or returns no image if none is cached).
- **Missing `ffmpeg`:** if `ffmpeg` is not installed on the Home Assistant host, live view is disabled and snapshots return no image cleanly without breaking the integration.
- **Active-view behavior:** while live view is open, Home Assistant reduces background polling and serves snapshots from the active stream. If another viewer or the phone app stalls the stream, close and reopen live view. If a battery camera sleeps mid-view with cloud wake enabled, Home Assistant tries one automatic re-wake per session (with a cooldown) and closes the ended stream cleanly.
- **Newer `HLP2P` models without RTSP:** snapshots and live view are not supported yet; the camera entity stays **unavailable** with no stream.

#### Optional: Cloud wake for battery cameras (experimental)

*Read this if you have a classic-transport battery camera and want Home Assistant to wake it on demand.*

Sleeping battery cameras stay visible in Home Assistant with their last cached still or a sleeping placeholder. Dashboard refreshes and passive stills **never** wake the camera, even when cloud wake is enabled.

- **How to enable:** open **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** if no camera-settings menu appears) and turn on **Allow cloud wake (battery cameras)** (off by default). The option and **Wake camera** button appear after the camera is recognized as a battery/low-power model while awake. Works only on classic `PPPP` battery cameras, not newer `HLP2P` models.
- **Waking the camera:**
  - **Tap live view:** once enabled, tapping live view on a sleeping camera requests a wake, waits for the camera to answer on your home network, and opens the stream.
  - **Wake camera button:** you can also press **Wake camera** on the device page; both share one request so duplicate wakes are not sent.
  - **Never woken:** cameras reported as powered off, offline, or in low-battery shutdown are never sent a wake and show as **unavailable** (**Wake camera** stays pressable after charging).
  - **Cloud wake off:** with cloud wake turned off, tapping live view on a sleeping camera returns an error without opening a stream.
- **Startup time:** a cold wake typically takes **5-20 seconds** before video starts. If it times out, live view returns an error and you can tap again to retry.
- **Battery impact:** every wake uses battery, and Home Assistant holds a stream connection for about **5 minutes** after you close live view. Keep **Preload stream** off and avoid `camera_view: live` on dashboard cards for battery cameras.
- **Internet / firewall needs:** cloud wake requires outbound TCP `32320` (and fallback TCP `12320`) to `liteos-master*.eye4.cn` and the assigned wake node, outbound TCP to that wake node's dynamic port, and a one-time HTTPS `443` download of the vendor SDK archive (~42 MB) from `doraemon-hongkong.camera666.com` to fetch signing keys. If you block internet access for Home Assistant or the wake servers, leave cloud wake off.

### Optional: Local motion detection (experimental)

*Read this if you want motion alerts straight from the camera to Home Assistant without cloud servers or an NVR.*

In **Fully local (removes app)** mode (single 1-click setup, QR pairing, or bulk local adoption), **Motion alerts** defaults to **Home Assistant**, providing `binary_sensor.<camera>_motion` and an in-memory `image.<camera>_last_motion` snapshot.

In **Keep app + all controls (1-time login)** mode (single login or bulk account import), **Motion alerts** defaults to **O-KAM app** so phone push alerts continue. You can switch **Motion alerts** to **Home Assistant** during setup or anytime under **Configuration** on the camera's device page. **Warning:** your phone stops receiving O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

Local motion alerts are not available in **Keep app + video & PTZ (no login)** mode. See [Local motion detection](local-motion.md) for details, limits, and turning it off.

### Optional: Block the camera from the internet

*Read this if you use Fully local (removes app) mode and want to stop the camera from contacting cloud servers.*

In **Fully local (removes app)** mode, the camera does not need internet access, though its firmware still tries to reach cloud servers. Block its cloud domains at your router, Pi-hole, or AdGuard Home using the [WAN blocking guide](wan-blocking.md).

---

## Next steps

- **Frigate / NVR:** see the [RTSP & Frigate guide](rtsp-frigate.md).
- **External snapshots and optional WebRTC:** set **External go2rtc URL** under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** when no menu is shown). Home Assistant falls back to its built-in stream if a go2rtc snapshot fails, and live view still uses the camera's direct RTSP stream. See the [go2rtc guide](go2rtc.md).
- **Troubleshooting and bug reports:** see the [Debug logging guide](debug-logging.md). If streams do not load on an older setup, enable and press **Enable RTSP / ONVIF** in the device's **Diagnostic** card (disabled by default).
