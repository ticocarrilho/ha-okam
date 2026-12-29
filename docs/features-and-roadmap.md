# Features and roadmap

Detailed capability inventory, experimental feature summaries, and large-fleet notes for **O-KAM Local** (`ha-okam`). For quick setup and compatibility, see the [README](../README.md) and [Setup guide](setup-guide.md).

## Implemented

| Feature | Status |
|---|---|
| Local takeover without the cloud (mints private credentials, auto-generates local ID) | Implemented |
| Fully local WiFi setup (cloud-free QR pairing session for 1 or more cameras, explicit camera confirmation before adoption, auto-naming, live count, optional chimes, 30-minute auto-stop) | Experimental |
| Keep O-KAM app + Home Assistant coexistence (no-login Plaintext password for video & ONVIF PTZ, or optional 1-time O-KAM login for full local controls while keeping the app) | Implemented |
| Ethernet / wired LAN cameras (plug in, auto-discovered; skips WiFi sensor on wired-only models) | Implemented |
| Automatic RTSP + ONVIF unlock on adoption (+ Diagnostic **Enable RTSP / ONVIF** recovery button) | Implemented |
| Automatic LAN discovery cards (15-minute background scan once active; 1-3 new cameras as single cards, 4+ collapsed into one batch card; hides already-configured cameras, including across DHCP IP changes via discovery fingerprint; older classic-transport entries backfill automatically when online at their saved IP) + cross-subnet `/24` unicast scanner + editable **Camera IP address** in Configure (verified before saving; all modes) | Implemented |
| Dynamic camera entities (1-5 lenses auto-detected, main + sub RTSP streams; native HA stream by default, external `go2rtc` opt-in) + opt-in **O-KAM cameras** sidebar panel with grouped panes, scroll-gated fleet-adaptive still previews, inline camera rename, and 3-second spotlight flash identify | Implemented |
| Snapshots and live view for cameras without local RTSP (cached on-demand dashboard stills and experimental live view on classic-transport models; requires `ffmpeg` on the Home Assistant host and degrades cleanly if absent; camera stays awake for a few minutes after closing live view; sleeping battery cameras stay visible with cached stills or a placeholder, and optional cloud wake on classic `PPPP` battery cameras can wake them when you tap live view or press **Wake camera** (not supported on newer `HLP2P` models)) | Experimental |
| PTZ controls: directional buttons, stop, horizontal/vertical patrol switches (live status), center camera, save/recall presets 1-5 (auto-hidden on fixed cameras) | Implemented |
| Default preset selector (`Off` / `Preset 1`-`Preset 5`; returns the camera to this preset after moving, fixed built-in delay; Full Local or Keep app + all controls mode, PTZ cameras only) | Implemented |
| PTZ services for automations (`okam_local.ptz_move`, `ptz_stop`, `preset_goto`, `preset_set`, `patrol`, `center`) | Implemented |
| Spotlight: on/off + brightness | Implemented |
| Speaker & microphone volume sliders (`0-31`) | Implemented |
| Siren (with adaptive fast polling for the camera's ~10 s auto-stop) | Implemented |
| Night vision (Auto / Off (always day) / On (always night)) + Night light mode (Infrared (B&W) / White LED (full color) / Smart (LED on motion)) | Implemented |
| Image rotation (Normal / Flip vertically / Mirror horizontally / Flip & mirror) + Show timestamp on video | Implemented |
| Dynamic live text overlay (`Text on video` entity + `okam_local.set_osd` service, burns HA sensor text onto video & SD recordings without reboot) | Implemented |
| Hide status LED + Person tracking, Show person outline & Motion detection switches | Implemented |
| Multiple camera protocol generations supported automatically (including NAT/cross-subnet friendly newer models; additional newer models that timed out during setup may now be found and adopted, with an optional **Device ID** field in manual IP setup; setup probing may take slightly longer on unresponsive hosts) | Implemented |
| Diagnostic sensors (firmware version, CPU load, memory used, active connections, WiFi network & signal dBm, main/sub stream bitrate & fps; WiFi & stream sensors in owner mode) + pre-sanitized **Download diagnostics** | Implemented |
| Clock sync button (for WAN-blocked cameras) | Implemented |
| Diagnostic Restart camera button + disabled-by-default Factory reset & Developer telnet controls | Implemented |
| Image tuning (Anti-flicker, Brightness, Contrast, Saturation; Full Local or Keep app + all controls mode; rarely used controls are hidden by default and can be enabled from the device page) | Implemented |
| Clock time format (24 hours / 12 hours; owner mode) | Implemented |
| Clock date format (Year-month-day / Month-day-year / Day-month-year; owner mode, remembers last HA choice; no camera readback so app changes do not sync) | Implemented |
| IR light brightness slider (0-100%; owner mode) | Implemented |
| Bulk local adoption of multiple unbound cameras (batch discovery card or picker option, pre-checked checklist with IP + ID suffix, shared prefix/RTSP/motion/sidebar defaults, per-camera immediate save, and summary report) | Experimental |
| Bulk import from O-KAM account (one 1-time login for multiple paired cameras, read-only matching with nickname checklist, optional subnet scan plus auto-scan of up to 3 already-configured camera subnets; enter the subnet on a first import or new VLAN, shared motion/RTSP/sidebar defaults, per-camera immediate save, and summary report) | Experimental |
| Reset image settings button (resets brightness, contrast, and saturation to default; hidden by default under **Configuration**; Full Local or Keep app + all controls mode) | Experimental |
| Change WiFi network (guided Configure flow with 2.4 GHz notice, different-subnet declaration, reachability confirmation, auto-rediscovery, and manual IP/subnet recovery; Full Local or Keep app + all controls mode, WiFi cameras only) | Experimental |
| Person sensitivity (`Level 0` - `Level 3`; owner mode) | Experimental |
| Motion alerts (`Home Assistant` / `O-KAM app` selector) + Motion sensor (`binary_sensor.<camera>_motion`) + **Last motion** snapshot image (`image.<camera>_last_motion`, default on for new Full Local setups, opt-in for Keep app + all controls, owner mode only) | Experimental |

## Planned & in research

| Feature | Status |
|---|---|
| Expanded Keep-App ONVIF controls (presets, home, clock sync, imaging without cloud login) | Research |
| Speaker / media player (TTS & talk-back, plus built-in chimes & custom alarm voices) | Protocol known |
| Dual-lens linkage & person auto-zoom | Research |
| Hue slider (on hardware where supported) | Research |
| Optical zoom controls (on cameras with optical zoom hardware) | Research |
| FPS / bitrate / rate-mode selects | Research |
| SD-card recording browser | Research |
| Disable Wi-Fi for Ethernet cameras (diagnostic button, off by default since it erases saved Wi-Fi) | Planned |

## Local motion detection (experimental)

Adds a `Motion` binary sensor and an in-memory **Last motion** snapshot image driven by the camera's own person/motion detection. Events go straight from the camera to Home Assistant, with no cloud round-trip.

Turn **Motion detection** on/off as a single switch, and pick where alerts go with **Motion alerts** (`Home Assistant` or `O-KAM app`) under **Configuration** on your camera's device page (applies immediately without reloading). Newly adopted **Full Local** cameras (single adoption, QR pairing sessions, and bulk local adoption) route motion alerts to **Home Assistant** by default (no O-KAM app is paired); **Keep app + all controls** setups (single 1-time login and bulk account import) default to **O-KAM app** so your phone keeps getting push alerts, and let you opt in to **Home Assistant** during setup or later on the device page. Local alerts need an owner-login setup (not available in Keep O-KAM App no-login mode).

- **Trigger, not presence:** the sensor turns on when the camera detects motion and stays on for a hold time (default 60 s, configurable 10-600 s with **Motion hold time** on the device page). It may miss people standing still.
- **Alert destination:** choosing `Home Assistant` turns on **Motion detection** (keeping the siren off). Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**. Switching back to `O-KAM app` restores your original camera settings.
- **Self-repairing:** if the camera reboots or its settings change, Home Assistant reinstalls the redirect automatically.
- **Need true presence?** Use RTSP-based detection, e.g. Frigate (see the [RTSP & Frigate guide](rtsp-frigate.md)).

Full details and known limitations: [Local motion detection guide](local-motion.md).

## Known limitations (large fleets)

- **Experimental live view** defaults to 8 active viewers and 16 HTTP connections per proxy. Close unused streams before retrying.
- **Shared snapshot cache memory cap:** cached dashboard stills across all cameras share a 96 MiB process-wide memory cap (evicting least-recently-used cached stills first; individual frames larger than the cap are delivered directly without being retained in memory).
- **Startup load (~20-30+ cameras):** Home Assistant bounds concurrent camera first-refreshes to 4 at a time, spreads out each camera's first scheduled refresh by a deterministic offset (up to 25% of the poll interval, capped at 60 seconds, then steady polling with no drift), and staggers background local motion detection startup (up to 3 cameras at a time across the first 30 seconds, briefly reporting status `starting`). This smooths out startup spikes rather than eliminating them: total startup time still scales with camera count.
- **Unresponsive camera sessions:** persistent camera sessions are bounded by a watchdog timeout that aborts a stuck session if a camera stops responding, preventing polls or emergency PTZ stops from hanging indefinitely while keeping movement locked until a pending stop settles.
- **Sidebar panel preview load (~30+ cameras):** the optional **O-KAM cameras** sidebar panel loads each preview only as you scroll near it, refreshes only visible cameras on staggered intervals that lengthen automatically with fleet size (10 s up to 10 cameras, 20 s for 11-19, 30 s for 20+, pausing when the tab is hidden), skips updates for sensors inside a collapsed **Details** section (refreshing them when expanded), and patches picture-only updates in place. Other state changes on a camera update only that camera's affected section in place without rebuilding the rest of the panel or causing collateral preview re-fetches on other cameras (only structural changes such as adding, removing, or reordering cameras, or status notices, rebuild the panel). The changed camera itself still updates, Home Assistant still has to generate each visible snapshot, and Home Assistant's stream worker can keep stream connections open for a few minutes after closing live view or generating stills; close or switch away from the panel when done (external `go2rtc` can also reduce snapshot overhead).
- **Bulk account import matching speed:** read-only camera matching runs in a progress step so login does not time out, though importing a large batch of older-generation cameras that do not advertise their device ID on the LAN can still take noticeably longer because Home Assistant checks each camera individually.
