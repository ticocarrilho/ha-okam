# Setup guide

**Upgrade requirement** — This release requires Home Assistant Core **2026.2.3** or later. Upgrade Core before installing or updating O-KAM Local. If you need to stay on an earlier Core version, keep your existing integration version.

This guide explains every setup path in **O-KAM Local**, what each mode gives you, and what happens under the hood. No Wireshark, no SSH/telnet, and no manual tokens required.

---

## First: pick your mode

You can run your camera **100% locally** (no O-KAM app) or **keep the O-KAM app alongside Home Assistant**.

| Feature | Full Local | Keep App + All Controls (1-time login) | Keep App (No Login) |
|---|---|---|---|
| Live RTSP video (all lenses, main + sub) | Yes | Yes | Yes |
| PTZ move, stop, presets, default preset & patrol | Yes | Yes | ONVIF move/stop only |
| Spotlight, siren, night vision, night light mode, IR light brightness | Yes | Yes | No |
| Speaker & microphone volume sliders | Yes | Yes | No |
| Image rotation, anti-flicker, brightness/contrast/saturation, show timestamp on video, clock time & date formats, hide status LED | Yes | Yes | No |
| Live text overlay and corner positions (`Text on video` entity, `set_osd` service) | Yes | Yes | Yes |
| Person tracking, show person outline, person sensitivity, motion detection | Yes | Yes | No |
| Local motion detection (`Motion` binary sensor + `Last motion` image) | Yes (on by default for new setups) | Yes (opt-in; stops phone push while enabled) | No |
| Clock sync, restart, WiFi network & signal, main/sub stream bitrate & fps | Yes | Yes | Firmware version / CPU / memory / active connections only |
| O-KAM Pro mobile app still works | No (cloud removed) | Yes | Yes |
| O-KAM login needed | Never | Once at setup (never saved) | Never |
| Works 100% offline (WAN blocked) | Yes | Yes (after setup; app needs internet) | Needs internet for the phone app |

Text overlay works in no-login mode too. Person sensitivity (`Level 0` - `Level 3`, experimental, owner mode) adjusts how readily built-in person detection triggers; try the levels live to see which works best in your scene. Clock date format remembers the last choice made in Home Assistant (the camera does not report its current date format, so changes made in the O-KAM app will not update HA). Save a preset first (**Save preset 1-5**, hidden by default under **Configuration** on the device page) before picking it as **Default preset** (under **Configuration**) so the camera has a stored position to return to after sitting idle (fixed built-in delay).

> **Cameras without local RTSP (experimental):** some models do not run a local RTSP or ONVIF server. On supported classic-transport models, Home Assistant creates a camera entity with cached dashboard stills and experimental live view (requires `ffmpeg` on the Home Assistant host; sleeping battery cameras stay visible and can optionally wake when you tap live view or press **Wake camera**). See [Cameras without local RTSP (experimental)](#cameras-without-local-rtsp-experimental) below.

---

## Which path is mine?

| Your camera right now | What you want | Go to |
|---|---|---|
| Not on WiFi yet (fresh or factory-reset) | 100% local, no O-KAM app | [Path A](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free) |
| Plugged in via Ethernet (not paired to app) | 100% local, no WiFi/QR needed | [Path B](#path-b-plugged-in-via-ethernet-not-paired-to-app---100-cloud-free) |
| Several fresh / unbound cameras on your LAN | Adopt a batch together in one wizard | [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras) |
| Already in the O-KAM app | Keep using the app + add to HA | [Path C](#path-c-already-in-the-o-kam-app---keep-the-app--add-to-ha) |
| Several cameras already in the O-KAM app | Import a batch with one 1-time login | [Import many from your O-KAM account](#import-many-cameras-from-your-o-kam-account) |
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

> **Experimental:** Multi-camera QR pairing sessions are experimental; keep QR setup handy if a camera needs attention during setup.

No O-KAM app or vendor account is ever needed. The same **30-minute pairing session** works for 1 camera or an assembly line of many:

1. Power on each camera and make sure it is in pairing mode (if it was previously paired, hold the physical reset button until it resets).
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local**.
3. Choose **Camera not on WiFi yet (fresh or factory-reset)** -> **Fully local - show QR code (no app)** (or choose **Set up in O-KAM app first**, or go **Back to camera list** for manual IP/subnet setup).
4. Before the QR code is shown, enter:
   - Your **2.4 GHz** WiFi name and password (5 GHz is not supported by these cameras; leave password blank for open WiFi). The WiFi password stays in memory only while building the QR and is never saved by Home Assistant.
   - **Name prefix** (default `Camera`): cameras are named `Prefix 01`, `Prefix 02`, and so on (continuing past any existing cameras with that prefix); you can rename cameras later on each camera's device page.
   - **RTSP stream password**: prefilled from your current session default (or `888888`).
   - **Show O-KAM cameras sidebar panel**: off by default; when checked, enables the sidebar panel on the **first added camera** in the session (turn it off later under **Configure** and restart Home Assistant).
5. Turn screen brightness up and hold the QR code **15-25 cm** in front of each camera lens:
   - Wait for *Wireless connected*, then move to the next camera. Allow **15–20 seconds** after the last chime for discovery.
   - The full-screen link shows a countdown and a count of cameras ready for review. Optional sound alerts announce discoveries. The QR code contains your WiFi password. Shred any printout when done.
6. Tap **Submit** in Home Assistant to stop discovery and review the list. **Stop session** on the second screen ends discovery and invalidates the link. Return to Home Assistant and tap **Submit** to review. Closing the wizard without confirming leaves discovery running for up to 30 minutes and changes no camera ownership.
7. **Select only cameras you own.** The list can include wired cameras and other devices that were already on the network. Check each address against your router. If unsure, cancel setup. Tap **Submit** to change the selected cameras' passwords and give Home Assistant control. Motion alerts go to Home Assistant by default.
8. Review the summary and tap **Submit** to close the wizard.
   - If **0 cameras** joined: confirm you used **2.4 GHz** WiFi, confirm the camera is in pairing mode (hold the physical reset button if it was paired before), or choose **Add integration -> O-KAM Local -> Enter IP address or scan subnet** (useful on Docker/VLANs or when re-adding a reset camera).
   - If a camera shows **added (live video pending)**: open its device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.

### Path B: Plugged in via Ethernet (not paired to app) - 100% cloud-free

No WiFi, no QR code, and no O-KAM app needed.

1. Plug the camera into your router or switch with an Ethernet cable and power it on.
2. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the discovered camera IP (once active, HA also scans your LAN automatically in the background — see [Automatic LAN discovery](#automatic-lan-discovery) below).
3. HA sees the camera is unbound and opens **Set up this camera** (1-click local setup): enter a camera name (and optional RTSP stream password, default `888888`) and click **Submit**. Motion alerts are routed to **Home Assistant** by default (changeable anytime on the camera's device page).

*Adding multiple cameras?* Already-configured cameras are hidden from the picker (including after manual subnet scans). When multiple unbound cameras are ready, you can adopt them together using [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras) below; paired cameras stay on Import or manual single setup. Within a running Home Assistant session, the wizard remembers your last RTSP stream password, manual IP/subnet target, and (for manual-credentials setups) motion-alert choice in memory so you do not have to retype them for every camera (cleared on restart; **Keep app + all controls** always defaults to **O-KAM app**, and O-KAM account and WiFi passwords are never cached).

### Bulk local adoption (multiple unbound cameras)

> **Experimental:** Bulk local adoption is experimental. For cameras not on WiFi yet, use the experimental [Path A QR pairing session](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free).

Use this when you have two or more factory-fresh or app-deleted (unbound) cameras already on your network (for example via Ethernet or after WiFi setup):

1. Open the batch discovery card (shown automatically when 4 or more new cameras appear on your LAN), or go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and choose **Set up multiple ready cameras** (shown whenever 2 or more unconfigured cameras are found on your LAN or via a manual subnet scan).
2. Home Assistant checks which discovered cameras are unbound:
   - **0 unbound**: shows how many cameras were paired or did not answer, with options to jump straight into [Import many cameras from your O-KAM account](#import-many-cameras-from-your-o-kam-account) (default when paired cameras were found) or return to the camera list.
   - **1 unbound**: jumps straight into the single-camera 1-click local setup screen when no other paired or unreachable cameras were found; otherwise opens the checklist so you can see the skipped-camera notes.
   - **2 or more unbound**: opens the checklist with all unbound cameras pre-checked, labeled by IP address (plus the last 6 characters of the transport ID on newer `HLP2P` cameras, or a 6-character `ppp:<tag>` fingerprint tag on classic `PPPP` cameras, when known). Paired cameras are excluded with a plain count note; use Import or manual single setup for those.
3. Uncheck any cameras you want to skip, then set shared defaults before Home Assistant touches any camera:
   - **Name prefix** (default `Camera`): selected cameras get contiguous zero-padded names (`Prefix 01`, `Prefix 02`, ...). If you already have cameras with the same prefix from an earlier batch, numbering continues automatically after the highest existing number.
   - **RTSP stream password**: prefilled from your current session default (or `888888`).
   - **Motion alerts in Home Assistant**: on by default (no O-KAM app is paired).
   - **Show O-KAM cameras sidebar panel**: off by default; when checked, enables the sidebar panel on the **first added camera** in the batch (so you only need to uncheck one camera if you turn it off later).
4. Tap **Submit**. Home Assistant adopts and saves each camera one by one, finishing and saving each camera's credentials before starting the next:
   - Already-completed cameras stay saved even if your phone screen locks, you switch tabs, or you close the dialog.
   - A failure on one camera is isolated and reported in plain text without stopping the rest of the batch.
   - If a camera's credentials were rotated and saved but live video unlock hit a transient error, it appears as **added (live video pending)**; open that camera's device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.
5. Review the summary counts and per-camera results (failures and live-video-pending items listed first), then tap **Submit** to finish.

After bulk setup, you can enable the **O-KAM cameras** sidebar panel to preview each camera, blink its spotlight to see which physical unit it is, and rename it in place.

### Path C: Already in the O-KAM app -> Keep the app + add to HA

You have two options that both keep the O-KAM mobile app working:

#### Option C1: Keep app + all controls (1-time login, recommended)

Unlocks **every** local control (spotlight, siren, speaker/mic volume, night vision, night light mode, presets, patrol, person tracking, clock sync, WiFi signal, and all lenses) while keeping the O-KAM app untouched.

1. In Home Assistant, go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and pick the camera (or click **Configure -> Submit** on a discovery card).
2. Choose **Keep app + all controls (1-time login)**.
3. Sign in once with your O-KAM email/username and password (you can also set an optional camera name to override the O-KAM nickname, and on RTSP-capable models an optional RTSP password used only if local RTSP live video is not already enabled — cameras with local RTSP already enabled keep their current video password) -> click **Submit**.
   - Home Assistant must confirm the camera's identity before enabling local video and pan/tilt automatically.
   - Your O-KAM password is **never saved**; HA extracts only the camera's local credentials and auto-enables local RTSP live video and ONVIF pan/tilt on models that support them. Models without local RTSP skip that unlock step and use the experimental no-RTSP camera path instead (see [Cameras without local RTSP (experimental)](#cameras-without-local-rtsp-experimental)).
   - *Signed up with Google or Apple (no password)?* Set an account password once in the O-KAM app under Account Settings, or use Option C2 below (for RTSP-capable models that support Plaintext password settings).
4. On **Where should motion alerts go?**, pick **O-KAM app** (default, so your phone keeps getting push alerts) or **Home Assistant** (replaces O-KAM phone push alerts) -> click **Submit**. You can change this anytime under **Configuration** on the camera's device page.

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

### Import many cameras from your O-KAM account

> **Experimental:** Bulk import from an O-KAM account is experimental.

Use this when you have several cameras already paired to the O-KAM app and want to add them all with **one 1-time login** while keeping the app working:

1. Go to **Settings -> Devices & services -> Add integration -> O-KAM Local** and choose **Import cameras from O-KAM account (one login for all)**. (If bulk local setup finds only paired cameras, its screen also lets you continue straight into this flow.)
2. Enter your O-KAM email/username and password, plus an optional `/24` subnet (for example `192.168.20.0/24` or `192.168.20.*`) if your cameras are on another VLAN. Home Assistant automatically scans up to 3 `/24` subnets derived from cameras already configured in Home Assistant (most-populated subnets first, skipping Home Assistant's own primary subnet which broadcast already covers and any duplicate subnet you entered); still fill in the subnet field when no camera is configured yet on that subnet (for example, on a first-ever import or a new VLAN) or if your cameras span more than 3 subnets. Leave it blank if cameras are on the same network as Home Assistant or on one of those already-configured subnets.
   - Home Assistant must confirm the camera's identity before enabling local video and pan/tilt automatically.
   - Your O-KAM password is used **once in memory** and is **never saved**.
   - Home Assistant checks all O-KAM account regions together and combines cameras from every region that matches your email/username (if one region fails to respond or rejects the login while at least one other region succeeds, Home Assistant continues with the cameras from the region(s) that succeeded).
   - Home Assistant scans your network and matches cameras **read-only** in a progress step first — nothing on any camera is changed until you confirm the checklist.
   - **Matching speed note:** newer `HLP2P` cameras advertise their device ID on the LAN and match quickly, whereas large fleets of classic `PPPP` cameras can still take noticeably longer during matching (without timing out the login step) because Home Assistant must test unclaimed account records against each camera individually.
   - If **0 cameras** match, you get plain guidance (check power/online status, subnet field, and account region) with options to retry, enter a subnet/IP manually, or return to the camera list.
3. Review the checklist of matched cameras (all pre-checked, labeled with their O-KAM **nickname** and **IP address**, plus a short `ppp:<tag>` on classic `PPPP` cameras when known):
   - Uncheck any cameras you want to skip.
   - Already-added cameras are automatically excluded on re-run (with a count note).
   - Cameras on your account that were not found on this network are listed by nickname, and unmatched LAN cameras are noted by count.
4. Set shared defaults before Home Assistant updates any camera:
   - **Motion alerts**: defaults to **O-KAM app** so your phone keeps getting push alerts (switch to **Home Assistant** only if you want HA to replace phone push alerts).
   - **RTSP stream password (optional)**: used when enabling local RTSP live video on RTSP-capable cameras that do not have it yet (leave blank for `888888`, never prefilled); cameras with local RTSP already enabled keep their current video password, and models without local RTSP skip that unlock step.
   - **Show O-KAM cameras sidebar panel**: off by default; when checked, enables the panel on the **first added camera** in the batch.
5. Tap **Submit**. Home Assistant connects, enables local RTSP/ONVIF only for selected RTSP-capable cameras that do not have it yet, and saves each camera immediately before moving to the next:
   - Failures on individual cameras are isolated and shown in the summary without stopping the rest.
   - If a camera shows **added (live video pending)**, open its device page, enable **Enable RTSP / ONVIF** under **Diagnostic**, and press it.
6. Review the summary (by nickname, with failures and live-video-pending items listed first) and tap **Submit** to finish. Staged cloud credentials are cleared from memory when the flow finishes or cancels.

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
3. **Stores a private recovery copy** tied to the camera identity, then **binds the camera to Home Assistant** and rotates the camera's owner password away from `888888` so nothing else on your LAN can take it over.
4. **Verifies the new credentials** and reads the camera's unique device ID.
5. **Unlocks local RTSP** (port `10554` for the main lens, plus `10555+` on multi-lens models) and **ONVIF** (`10080`) immediately, with no reboot required, on models that support them (no-RTSP models skip this step).
6. **Saves the credentials immediately** in Home Assistant's config entry storage, creates all entities, and routes motion alerts to **Home Assistant** by default (changeable anytime on the camera's device page).

---

### Recover an interrupted setup

If setup loses contact or cannot save the camera entry, fix any storage problem and choose **Add integration → O-KAM Local → Enter IP address or scan subnet**. Enter the same address and confirm **Recover camera setup**. Home Assistant verifies the camera and retries the save without another password change. If verification fails, keep the recovery data and check the camera address. Protect your Home Assistant configuration and backups, which contain local credentials. The recovery copy is removed after a later Home Assistant restart loads matching credentials and successfully connects.

## Switching modes later

When you enter existing local credentials, the camera must report its identity. If you enter a device ID, it must match one of the IDs the camera reports.

- **From Keep O-KAM App to Full Local**: go to **Settings -> Devices & services -> Add integration -> O-KAM Local**, choose **Enter IP address or scan subnet** (already-configured cameras are hidden from the picker), enter the camera's IP address, choose **Fully local (removes app)**, tap **Delete Device** in the O-KAM app, and finish **Set up this camera**. Home Assistant updates the existing entry in place and unlocks all full-local entities.
- **From Full Local back to the O-KAM App**: enable and press **Factory reset (keeps WiFi)** in the device's **Diagnostic** card (disabled by default) or hold the physical reset button, then pair the camera in the O-KAM app. To keep it in HA too, either delete the old HA entry first and re-add normally, or go to **Add integration -> O-KAM Local**, choose **Enter IP address or scan subnet**, enter the camera's IP address, and pick **Keep app + all controls (1-time login)** or **Keep app + video & PTZ (no login)** to update the existing entry in place.

---

## Automatic LAN discovery

Once at least one camera is set up in Home Assistant (no background discovery runs before your first manual **Add integration**), O-KAM Local scans your LAN automatically on startup and every **15 minutes** across both camera protocol generations (classic `PPPP` and newer `HLP2P`):

- **1 to 3 new cameras:** Home Assistant creates an individual discovery card for each camera.
- **4 or more new cameras:** Home Assistant collapses them into **one combined batch card** (`O-KAM Local (N cameras)`) that opens [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras), keeping the Integrations page clean.
- **Deduplication:** already-configured cameras are matched by camera ID and IP address and hidden from discovery cards, the setup picker, and manual subnet scans.
- **Ignoring cards:** clicking **Ignore** on an individual camera card hides that camera from future discovery cards. Clicking **Ignore** on the combined batch card suppresses **all future batch cards** until you un-ignore it under **Settings -> Devices & services -> Show ignored integrations** (you can still run **Add integration -> O-KAM Local -> Set up multiple ready cameras** manually at any time).
- **DHCP IP changes on classic `PPPP` cameras:** newer `HLP2P` cameras report their unique transport ID in LAN discovery replies, so Home Assistant still recognizes an already-configured camera if its IP changes. Classic `PPPP` cameras are also deduplicated by a discovery fingerprint saved during setup (older entries backfill automatically when empty once a scan sees them online at their saved IP), though setting a DHCP reservation on your router is still recommended to keep camera IPs stable (and update **Camera IP address** in **Configure** if a camera moves).
- **Newer camera models:** discovery and setup automatically probe additional camera variants, so newer models that previously timed out during setup may now be found and adopted (probing may take slightly longer when a camera does not answer right away).

---

## Cameras on a different subnet, VLAN, or VPN (e.g. Tailscale)

Automatic LAN discovery uses UDP broadcast, which does not cross routers or VLANs. To add a camera on another subnet (or to add a camera by exact IP on your own LAN), choose **Enter IP address or scan subnet** in the setup wizard and enter either the camera's exact IP (for example `192.168.20.50`) or a `/24` subnet to scan it (for example `192.168.20.0/24` or `192.168.20.*`). Leave **Device ID (optional, for newer cameras)** blank normally (keeps manual setup 100% offline); fill it in from the camera label or the app's device info only when entering a single IP and setup times out on a newer model (ignored for `/24` subnet scans).

How the camera's control channel behaves across routers depends on which P2P transport your camera model uses:

- **Newer `HLP2P` cameras (UDP `65530`)**: both the initial handshake (`65530`) and the dynamic session port are initiated **outbound from Home Assistant to the camera**. They work through routed VLANs, double-NAT, and VPNs (such as Tailscale) automatically with no special firewall rules, as long as HA can reach the camera's IP on UDP `65530`, dynamic UDP ports, and TCP `10554`+ / `10080` (for RTSP/ONVIF).
- **Classic `PPPP` cameras (UDP `32108`)**: Home Assistant sends discovery to `<camera_ip>:32108`, but the camera **replies from a random ephemeral UDP source port** back to HA's port.
  - Because the reply comes from a different port than `32108`, **stateful firewalls or NAT (including VPN subnet-router SNAT/masquerading)** often drop the reply even when TCP RTSP (`10554`) and ONVIF (`10080`) appear open.
  - **Between routed VLANs (no NAT)**: allow UDP from `<ha_ip> -> <camera_ip>:32108` AND allow UDP from `<camera_ip>:any -> <ha_ip>:any`, plus TCP `10554`+ and `10080`.
  - **Across NAT / double-NAT / VPN SNAT**: either disable SNAT between the subnets (with a static return route on the camera's router) or forward incoming UDP from `<camera_ip>` on the router doing NAT to `<ha_ip>` **without remapping the destination port** (preserve the exact UDP port; do not map a port range to a port range).

---

## Change WiFi network

WiFi cameras set up in **Full Local** or **Keep app + all controls** mode can switch WiFi networks from **Configure -> Change WiFi network**. Ethernet-only and Keep app no-login cameras do not show this option.

1. Open your camera under **Settings -> Devices & services -> O-KAM Local** and tap **Configure**.
2. Tap **Change WiFi network** and pick a **2.4 GHz** network (or enter a hidden network manually).
3. If the new network is on a different router or subnet, turn on **New WiFi is on a different subnet**, tap **Submit** to reveal the field, and enter its `/24` subnet, wildcard, or an IP address on that subnet (for example `192.168.20.0/24`, `192.168.20.*`, or `192.168.20.50`) before continuing.
4. Enter the WiFi password (skipped automatically for open networks), then confirm that Home Assistant can reach the new network.
5. Home Assistant sends the change once per confirmation. Even if the reply is lost, it waits up to 90 seconds to find and verify the camera again (checking the old IP, LAN broadcast discovery, your primary `/24` subnet, and any target subnet you entered).

Keep in mind:

- This feature is experimental; keep QR setup handy if the camera does not reconnect.
- The camera disconnects and may return at a different IP address. Home Assistant updates the saved address only after verifying the camera responds with the same credentials.
- Open (no-password) networks save the new WiFi name, but the camera may need a power cycle to connect to it.
- If the new network is on a different subnet or VLAN and you did not declare it beforehand (or it still times out), enter the camera's new IP (from your router's DHCP client list) or its `/24` subnet (for example `192.168.20.0/24` or `192.168.20.*`) on the recovery screen to search and verify it without resending WiFi settings. You can also correct a stale IP later using **Camera IP address** (**Configure -> Camera settings** on online WiFi cameras in Full Local or Keep app + all controls mode, or directly under **Configure** on wired, no-login, or currently offline cameras; the new address is verified before saving). Setting a DHCP reservation on your router helps keep the address stable.
- **Classic `PPPP` cameras (UDP `32108`) across NAT or stateful firewalls:** moving a `PPPP` camera to a subnet separated by stateful NAT or a firewall can block Home Assistant rediscovery and local control (even if live RTSP video and ONVIF ports still appear reachable), because `PPPP` replies come from random ephemeral UDP ports. Check **[Cameras on a different subnet, VLAN, or VPN](#cameras-on-a-different-subnet-vlan-or-vpn-eg-tailscale)** above before moving a camera across routers.
- If the password was wrong, the camera stays offline until you hold its physical reset button and re-run **[Path A (QR setup)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free)** from **Add integration** (or re-pair in the O-KAM app if keeping the app). If the camera is still configured in Home Assistant, remove the old HA entry first or enter the camera's IP manually from **Add integration -> O-KAM Local -> Enter IP address or scan subnet**, since QR auto-discovery skips already-configured cameras.

---

## O-KAM cameras sidebar panel

The **O-KAM cameras** sidebar panel is optional and off by default. To enable it:

1. Open any camera under **Settings -> Devices & services -> O-KAM Local** and tap **Configure** (on online WiFi cameras in Full Local or Keep app + all controls mode, choose **Camera settings**), **or** check **Show O-KAM cameras sidebar panel** during [Path A (QR setup)](#path-a-not-on-wifi-yet-fresh-or-factory-reset---100-cloud-free), [Bulk local adoption](#bulk-local-adoption-multiple-unbound-cameras), or [Import many cameras from your O-KAM account](#import-many-cameras-from-your-o-kam-account) (which enables it on the first added camera in that batch or session).
2. Turn on **Show O-KAM cameras sidebar panel** and tap **Submit**.
3. Enabling reloads the camera entry and adds **O-KAM cameras** to the sidebar (it also loads automatically on Home Assistant startup while enabled on any camera).

Each directional hold in the panel requests a stop after five seconds, even if the browser disconnects. Release and press again to continue. If stopping fails, check the camera and use **Retry Stop**. Home Assistant blocks further movement until a stop succeeds. In no-login mode, use directional buttons for short moves. The single-step service option requires owner controls.

The panel groups each camera's controls into **Image**, **Night and light**, **Motion**, **PTZ**, and a collapsed **Details** section (omitting anything your camera model or setup mode does not expose). When the camera exposes an image, the top of each camera section shows a **still image preview** (not a live video stream) that loads only as you scroll near it and refreshes only visible cameras on staggered intervals that lengthen automatically for larger fleets (10 s for up to 10 cameras, 20 s for 11-19, 30 s for 20+) while the browser tab is visible. Updates to sensors inside a collapsed **Details** section are skipped until you expand **Details**, camera picture/token-only updates patch the preview in place, and other control state changes update only the affected camera's section in place while keeping each camera's card, preview image, and **Details** state intact—preventing collateral preview re-fetches on other cameras while the changed camera itself still updates (the panel only rebuilds on structural changes such as adding, removing, or reordering cameras, or changing status notices). Above the preview, each camera includes an identify bar:

- **Inline rename** (admin users only): edit the camera's display name and tap **Save name** (or press Enter) to update the Home Assistant device name in place (hidden for non-admin users).
- **Flash spotlight**: toggles the camera's spotlight for 3 seconds (turns it on if off, or off if already on) to identify the physical unit, then restores its previous on/off state and brightness (hidden on cameras without a spotlight entity; never uses the siren).

Controls that are hidden by default do not appear in the panel until you enable them on the camera's device page. Use **Live view & device** in a camera's header to open its device page, which remains the primary control surface and hosts live video streams.

To turn the panel off, disable **Show O-KAM cameras sidebar panel** on every camera where you turned it on (if you enabled it during bulk setup, that is only the first added camera in that batch), then restart Home Assistant (disabling takes effect after the next restart).

### Known limitations (large fleets)

- **Sidebar panel preview refresh load (~30+ cameras):** previews load only as you scroll near them and refresh only while visible on staggered intervals that lengthen automatically with fleet size (10 s up to 10 cameras, 20 s for 11-19, 30 s for 20+, pausing when the tab is hidden). Collapsed **Details** sensor updates are skipped (and refresh when expanded), picture/token-only updates patch the preview in place, and other state changes patch only the affected camera's section in place without rebuilding the panel or causing collateral preview re-fetches on other cameras. Even so, the changed camera still updates, Home Assistant still has to generate each visible snapshot while the panel is open, and Home Assistant's built-in stream worker can hold stream connections open for roughly 5 minutes after closing live view or generating stills (close or switch away from the panel when done; external `go2rtc` can also reduce snapshot overhead).
- **Home Assistant startup load (~20-30+ cameras):** Home Assistant bounds concurrent camera first-refreshes to 4 at a time, offsets each camera's first scheduled poll deterministically (up to 25% of the poll interval, capped at 60 seconds, then steady polling without drift) so cameras do not poll in lockstep, and staggers background local motion detection startup across the first 30 seconds (up to 3 cameras at a time, briefly reporting `starting` until ready). Stuck camera sessions are aborted automatically after a timeout so unresponsive cameras do not block polls or emergency PTZ stops indefinitely. This prevents a startup stampede rather than making startup instant: total startup time still scales with fleet size.
- **Shared snapshot cache cap:** cached dashboard stills across all cameras share a 96 MiB process-wide memory limit, evicting least-recently-used stills globally (oversize single frames are delivered directly without being cached).

### Hidden-by-default controls

To keep new setups clean, **Save preset 1-5**, **Anti-flicker**, **Clock time format**, **Clock date format**, **Reset image settings** (experimental), and **Hide status LED** are hidden by default under **Configuration** on the camera's device page (entities you already enabled stay enabled; **Default preset** and **Show timestamp on video** remain visible under **Configuration**). You can enable any hidden control from the camera's device page by opening the hidden/disabled entities list in the **Configuration** card footer, selecting the entity, and enabling it. Entity IDs and names are unchanged.

## Cameras without local RTSP (experimental)

Some O-KAM / VStarCam-family models do not expose local RTSP or ONVIF servers. When Home Assistant detects a no-RTSP camera on the classic `PPPP` transport, it creates a single camera entity instead of RTSP streams:

- **Experimental live view:** when `ffmpeg` is available on the Home Assistant host, opening the camera stream starts an on-demand local loopback stream on the Home Assistant host **while the camera is awake (or after waking it when optional cloud wake is enabled below)** (protected by a local stream address that stays the same while the camera entity is loaded in Home Assistant and stops working when the camera is removed or Home Assistant restarts; no background streaming for dashboard stills, and no stream opens until you view it). After you close live view, Home Assistant's stream worker can hold the local stream connection open for roughly **5 minutes** before disconnecting (after which the proxy closes the camera stream on idle), so the camera stays awake for a few minutes after you stop watching. Leave Home Assistant's **Preload stream** option turned off on battery cameras so Home Assistant does not keep the stream open continuously.
- **Cached on-demand stills:** dashboard cards reuse a cached still for **10 seconds** (coalescing concurrent refreshes into a single grab, or reusing the active stream while live view is open) to avoid repeatedly opening sessions against the camera, within a shared **96 MiB** process-wide snapshot cache cap across cameras (oversize frames are delivered directly without being cached). Failed grabs are never cached; instead, Home Assistant serves the last good still for up to **5 minutes** on transient errors without waking the camera (or returns no image if none is cached).
- **No wake on passive stills:** Home Assistant never wakes sleeping cameras from dashboard refreshes or passive stills. Battery cameras stay visible while sleeping (showing the last cached still or a sleeping placeholder) until awake, or until you opt in to cloud wake below (manual button or tapping live view).
- **Host `ffmpeg` requirement:** live view and JPEG snapshot conversion require `ffmpeg` on the Home Assistant host (included in standard Home Assistant OS and Container installations). If `ffmpeg` is missing, live view is disabled and snapshots degrade cleanly (no image is returned, without failing the integration).
- **Newer `HLP2P` models without RTSP:** snapshots and live view are currently unavailable on `HLP2P` no-RTSP cameras; the camera entity stays **unavailable** with no stream until that transport is supported.

While live view is open on a classic-transport no-RTSP camera, Home Assistant reduces background polling and serves snapshot requests from the active stream to avoid extra connections to the camera. If multiple viewers or the phone app cause a stall, closing and reopening live view recovers cleanly. If a battery camera falls asleep mid-view and cloud wake is enabled, Home Assistant automatically attempts one re-wake per live-view session (with a cooldown between attempts) and closes the ended stream cleanly so playback reconnects rather than looping retries.

### Optional: Cloud wake for battery cameras (experimental)

Battery cameras stay visible in Home Assistant while sleeping (showing the last cached still or a sleeping placeholder). Passive dashboard refreshes and still snapshots **never** wake the camera:

- **How to enable:** open the camera's **Configure -> Camera settings -> Advanced** settings (or **Configure -> Advanced** when no camera-settings menu is shown) and turn on **Allow cloud wake (battery cameras)** (off by default). The option and the **Wake camera** button appear after the camera has been recognized as a battery/low-power model on an awake connection. Cloud wake is only supported on classic `PPPP` battery cameras, not on newer `HLP2P` models.
- **Waking from live view or the button:** once enabled, tapping live view on a sleeping camera requests a wake, waits for the camera to answer on your local network, and then opens the stream. You can also press **Wake camera** on the device page to wake it manually; both share the same request so simultaneous taps do not send duplicate wakes. Cameras reported as powered off, offline, or in low-battery shutdown are never sent a wake request and show as **unavailable** (like offline mains cameras); **Wake camera** stays pressable so you can retry after charging. Tapping live view on a sleeping camera with cloud wake off returns an error without opening a stream.
- **Startup time and timeout:** a cold wake typically takes roughly **5-20 seconds** before the first video frame appears. If the camera does not respond in time, live view returns an error without opening a stream (you can tap again to retry).
- **Stills never wake:** dashboard cards and passive snapshot requests never wake sleeping cameras, even when cloud wake is enabled.
- **Battery impact:** each wake drains battery, and Home Assistant's stream worker holds a live stream connection open for roughly **5 minutes** after you close live view. Keep **Preload stream** off and avoid `camera_view: live` on dashboard cards for battery cameras.
- **Firewall / egress requirements:** when enabled, Home Assistant needs outbound TCP `32320` (and fallback TCP `12320` attempts) access to `liteos-master*.eye4.cn` and the assigned wake node, plus outbound TCP to the dynamic TCP port returned for the assigned wake node, and a one-time HTTPS `443` download of the vendor SDK archive (~42 MB) from `doraemon-hongkong.camera666.com` to fetch signing keys. If you block internet egress, leave cloud wake disabled.

## Optional: Local motion detection (experimental)

Newly adopted **Full Local** cameras (single 1-click adoption, QR pairing sessions, and bulk local adoption) set **Motion alerts** to **Home Assistant** by default, giving you a `binary_sensor.<camera>_motion` entity and an in-memory `image.<camera>_last_motion` snapshot without external NVR software. **Keep app + all controls** setups (single 1-time login and bulk account import) default to **O-KAM app** so your phone keeps getting push alerts; you can opt in to **Home Assistant** during setup or switch **Motion alerts** anytime under **Configuration** on the camera's device page. Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

It needs an owner-login setup and is not available in Keep App no-login mode. Details, limitations, and turning it off: [Local motion detection](local-motion.md).

## Optional: Block the camera from the internet

In **Full Local** mode, the camera does not need internet access, though its firmware will still try to phone home. To make it 100% offline, block its cloud domains at your router, Pi-hole, or AdGuard Home - see the [WAN blocking guide](wan-blocking.md).

## Next steps

- **Frigate / NVR**: see the [RTSP & Frigate guide](rtsp-frigate.md).
- **External snapshots and optional WebRTC setup:** Set **External go2rtc URL** under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** when no menu is shown). Home Assistant uses its built-in stream when a go2rtc snapshot fails. Live view still uses the camera's direct RTSP source. See the [go2rtc guide](go2rtc.md) for separate WebRTC setup.
- **Troubleshooting & bug reports**: see the [Debug logging guide](debug-logging.md). If streams do not load on an older setup, enable and press **Enable RTSP / ONVIF** in the device's **Diagnostic** card (disabled by default).
