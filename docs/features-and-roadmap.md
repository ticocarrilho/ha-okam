# Features and roadmap

Detailed capability inventory, experimental feature summaries, and large-fleet notes for **O-KAM Local** (`ha-okam`). For quick setup and compatibility, see the [README](../README.md) and [Setup guide](setup-guide.md).

## Implemented

| Feature | Status |
|---|---|
| Local takeover without the cloud (private local credentials and auto-generated local ID) | Implemented |
| Cloud-free QR WiFi pairing for 1+ cameras (confirmation step, auto-naming, live count, optional chimes, 30-minute auto-stop) | Experimental |
| Keep O-KAM app + Home Assistant coexistence (no-login Plaintext password for video & ONVIF PTZ, or 1-time O-KAM login for all local controls) | Implemented |
| Wired Ethernet cameras (auto-discovered; skips WiFi sensor on wired-only models) | Implemented |
| Automatic RTSP + ONVIF unlock on setup, plus Diagnostic **Enable RTSP / ONVIF** recovery button | Implemented |
| Automatic LAN discovery (15-minute scan; 1-3 single cards, 4+ batch card; hides configured cameras across DHCP IP changes), `/24` subnet scanner, and editable **Camera IP address** in Configure | Implemented |
| Dynamic camera entities (1-5 lenses, main + sub RTSP streams; built-in HA stream or optional external `go2rtc`) + optional **O-KAM cameras** sidebar panel (grouped controls, scroll-gated previews, inline rename, spotlight identify) | Implemented |
| Cameras without local RTSP: cached stills, experimental live view, and optional cloud wake on classic `PPPP` battery models (requires `ffmpeg`; see [Setup guide](setup-guide.md#cameras-without-local-rtsp-experimental)) | Experimental |
| PTZ controls: directional buttons, stop, horizontal/vertical patrol switches, center camera, presets 1-5 (auto-hidden on fixed cameras) | Implemented |
| Default preset selector (`Off` or `Preset 1` to `Preset 5`; returns after built-in idle delay; owner-mode PTZ cameras) | Implemented |
| PTZ automation services (`okam_local.ptz_move`, `ptz_stop`, `preset_goto`, `preset_set`, `patrol`, `center`) | Implemented |
| Spotlight: on/off and brightness | Implemented |
| Speaker and microphone volume sliders (`0-31`) | Implemented |
| Siren (adaptive fast polling for ~10 s auto-stop) | Implemented |
| Night vision (`Auto` / `Off` / `On`) and Night light mode (Infrared, White LED, Smart) | Implemented |
| Image rotation (Normal, Flip, Mirror, Flip & mirror) and **Show timestamp on video** | Implemented |
| Live text overlay (`Text on video` entity + `okam_local.set_osd` service; burns HA text onto video & SD recordings without reboot) | Implemented |
| **Hide status LED**, **Person tracking**, **Show person outline**, and **Motion detection** switches | Implemented |
| Multi-generation camera support (classic `PPPP` and newer NAT/cross-subnet friendly `HLP2P` models, with optional **Device ID** in manual IP setup) | Implemented |
| Diagnostic sensors (firmware, CPU, memory, active connections; plus WiFi network/signal and main/sub bitrate & fps in owner mode) and pre-sanitized **Download diagnostics** | Implemented |
| **Sync clock** button (for WAN-blocked cameras) | Implemented |
| Diagnostic **Restart camera** button, plus disabled-by-default **Factory reset** and **Telnet (developer)** controls | Implemented |
| Image tuning (Anti-flicker, Brightness, Contrast, Saturation; owner mode; rarely used controls hidden by default on device page) | Implemented |
| Clock time format (`24 hours` / `12 hours`; owner mode) | Implemented |
| Clock date format (YMD / MDY / DMY; owner mode; remembers HA choice, no camera readback) | Implemented |
| IR light brightness slider (`0-100%`; owner mode) | Implemented |
| Bulk local adoption of multiple unbound cameras (batch card or picker, IP + ID checklist, shared defaults, per-camera save, summary) | Experimental |
| Bulk import from O-KAM account (one 1-time login, read-only nickname checklist, auto-scans up to 3 configured subnets plus optional subnet input, shared defaults, per-camera save, summary) | Experimental |
| **Reset image settings** button (resets brightness, contrast, saturation; hidden by default under **Configuration**; owner mode) | Experimental |
| **Change WiFi network** (guided Configure flow with 2.4 GHz notice, cross-subnet option, auto-rediscovery, and manual IP/subnet recovery; owner-mode WiFi cameras) | Experimental |
| **Person sensitivity** (`Level 0` to `Level 3`; owner mode) | Experimental |
| Local motion alerts (**Motion alerts** `Home Assistant` / `O-KAM app` selector, `Motion` binary sensor, **Last motion** snapshot, **Motion hold time** 10-600 s default 60 s; owner mode) | Experimental |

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

Adds a `Motion` binary sensor and an in-memory **Last motion** snapshot directly from the camera, with no cloud round-trip (owner-mode setups only; not available in no-login mode). It works as a motion trigger rather than stationary presence; for true presence detection, use [RTSP & Frigate](rtsp-frigate.md).

- **Fully local setups** default **Motion alerts** to **Home Assistant** (no O-KAM app is paired).
- **Keep app + all controls setups** default **Motion alerts** to **O-KAM app** so phone push alerts continue. Switching **Motion alerts** to **Home Assistant** stops O-KAM phone push alerts while enabled.

For exact setup paths, hold time, automatic repair, and limitations, see the [Local motion detection guide](local-motion.md).

## Known limitations (large fleets)

- **Experimental live view:** defaults to 8 active viewers and 16 HTTP connections per proxy. Close unused streams before retrying.
- **Shared snapshot cache cap:** cached dashboard stills across all cameras share a 96 MiB memory cap (oldest-used stills evict first; frames larger than the cap pass through uncached).
- **Startup load (~20-30+ cameras):** Home Assistant limits first-refreshes to 4 cameras at once, spreads first polls deterministically (up to 25% of the poll interval, capped at 60 s), and staggers local motion startup (up to 3 cameras at once over 30 s, briefly showing `starting`). Total startup time still scales with camera count.
- **Unresponsive cameras:** a session watchdog aborts stuck connections so an offline camera cannot block polls or emergency PTZ stops (movement stays locked until a pending stop settles).
- **Sidebar panel load (~30+ cameras):**
  - **What you notice:** previews load only as you scroll near them and refresh slower on bigger fleets (10 s for up to 10 cameras, 20 s for 11-19, 30 s for 20+, paused when the tab is hidden). Collapsed **Details** sensors wait until opened, and changes on one camera update only that card without reloading other cameras' previews.
  - **Why load still builds on 30+ cameras:** Home Assistant still generates every visible snapshot, and its stream worker can hold stream connections open for a few minutes after you close live view or generate stills.
  - **What to do:** close or switch away from the **O-KAM cameras** panel when done, or configure external `go2rtc` ([go2rtc guide](go2rtc.md)) to reduce snapshot load.
- **Bulk account import speed:** camera matching runs in a progress step so login does not time out, but large batches of older classic `PPPP` cameras that do not advertise their ID take longer because each camera is checked individually.
