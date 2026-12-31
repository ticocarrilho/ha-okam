# Local motion detection (experimental)

Local motion detection adds a `Motion` binary sensor driven by the camera's own person and motion detection.

## Controls

On an owner-mode camera device page you get:

- **Motion detection** (switch): arms or disarms motion detection on the camera.
- **Motion alerts** (select under **Configuration**): routes alerts to **Home Assistant** (local) or **O-KAM app**. Changes apply immediately without reloading the camera.
- **Motion hold time** (number under **Configuration**): sets how long `Motion` stays on after the latest alert (10 to 600 seconds, default 60 seconds). Changes apply immediately without reloading.
- **Last motion** (image): shows the snapshot from the latest motion alert. Kept in memory only and never saved to disk. Resets on Home Assistant restart or when switching **Motion alerts** back to **O-KAM app**.

## Enable it

> **Warning:** Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

Default routing depends on how you add the camera (all owner-mode setups can switch **Motion alerts** anytime under **Configuration** on the camera's device page without reloading):

- **Fully local setups:** default **Motion alerts** to **Home Assistant**.
- **Keep app + all controls setups:** default **Motion alerts** to **O-KAM app** so phone push alerts keep working.

Exact defaults by setup path:

| Setup path | Asked during setup? | Default destination | Session memory |
|---|---|---|---|
| **Full Local** - single 1-click adoption (Ethernet or after app *Delete Device*) | No (applied immediately after credential rotation) | **Home Assistant** | Not used |
| **Full Local** - QR pairing session | No (applied to all cameras paired in the session) | **Home Assistant** | Not used |
| **Full Local** - Bulk local adoption | Yes (**Motion alerts in Home Assistant** checkbox) | **Home Assistant** (checked) | Not used |
| **Keep app + all controls** - single 1-time login | Yes (**Where should motion alerts go?** step) | **O-KAM app** | Always defaults to **O-KAM app** (ignores and never overwrites session memory) |
| **Keep app + all controls** - Import cameras from O-KAM account | Yes (**Motion alerts** selector on checklist) | **O-KAM app** | Always defaults to **O-KAM app** |
| **Manual credentials (advanced)** (owner mode) | Yes (**Where should motion alerts go?** step) | **Home Assistant** | Remembers your last manual-setup choice during the current HA session |
| **Keep app + video & PTZ (no login)** | Not available (owner mode only) | - | - |

For setup walkthroughs, see the [Setup guide](setup-guide.md).

Requirements and defaults:

- Works only with an owner-login setup.
- Not available in Keep O-KAM App no-login mode.
- The vendor cloud is not required for the sensor to work.
- The `Motion` sensor stays present on owner-mode device pages and reports `off` with `status: disabled` while **Motion alerts** is set to **O-KAM app**.

## What happens when it is set to Home Assistant

- The camera sends detection events to Home Assistant instead of the vendor cloud.
- Home Assistant turns on **Motion detection** on the camera (keeping the siren off) if it was disarmed.
- The `Motion` sensor turns on when the camera detects a person or motion.
- The **Last motion** image updates with the snapshot included in the motion alert (if an alert arrives without an image, the previous snapshot is kept). It is cleared when Home Assistant restarts or when switching back to **O-KAM app**.
- The `Motion` sensor turns off after the hold time. The default hold time is 60 seconds, new alerts extend it, and the timer resets to off when Home Assistant restarts.
- Local setup waits until Home Assistant can save the original alert schedule and motion detection setting.
- Switching **Motion alerts** back to **O-KAM app** removes the local redirect and checks that the camera restored those settings. If the camera is offline or cannot confirm the change, the destination shows as unknown and the saved settings stay available. Check **Settings → System → Repairs**, then select **O-KAM app** again with the camera online. Phone alerts may be interrupted until this succeeds.
- Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

## Hold time

The hold time is configurable from 10 to 600 seconds using **Motion hold time** under **Configuration** on the camera's device page (without reloading). It controls how long `Motion` stays on after the latest camera alert.

## Technical notes

- On Home Assistant startup, cameras with **Motion alerts** set to **Home Assistant** start local detection in a staggered background task (deterministic 0-30 second delay, up to 3 cameras at a time), briefly reporting `status: starting` on the `Motion` sensor until setup finishes.
- The local alert redirect is stored in camera RAM, so it is cleared when the camera reboots. Home Assistant checks it automatically and restores it if missing. Failed setup or repair attempts retry after 60 seconds, then 5, 15, and 60 minutes. A repair warning appears after 3 consecutive failures.
- Setup, repair, and removal temporarily enable Telnet on the camera. Home Assistant attempts to disable it even after a timeout and checks for a refused connection. If closure cannot be confirmed, a persistent warning appears under **Settings → System → Repairs**. Keep the camera isolated from untrusted networks until you confirm Telnet is off.
- On plain-HTTP Home Assistant, camera events arrive on the normal Home Assistant port (8123). If Home Assistant uses HTTPS, the camera cannot use TLS, so Home Assistant opens a plain-HTTP listener on port 3002 by default. You can change that port under **Configure -> Camera settings -> Advanced** (or **Configure -> Advanced** when no menu is shown).
- A camera reboot can create a short gap before automatic repair finishes. During that gap, one test upload may still go to the vendor cloud before the local redirect is restored.
- For protocol-level details, see the [protocol reference](protocol/cgi-reference.md).

## Limitations

- This is a motion trigger, not true presence. It has no all-clear event.
- It may miss people standing still.
- Opening the stock O-KAM app can overwrite camera alarm settings. Home Assistant checks and repairs the local-detection setting automatically, but app behavior can vary by version.
- If you need stationary-person presence or Keep App no-login mode, use external RTSP detection such as Frigate. See the [RTSP & Frigate guide](rtsp-frigate.md).
