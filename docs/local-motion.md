# Local motion detection (experimental)

Local motion detection adds a `Motion` binary sensor driven by the camera's own person and motion detection.

## Controls

On an owner-mode camera device page you get:

- **Motion detection** (switch): arms or disarms motion detection on the camera.
- **Motion alerts** (select under **Configuration**): routes alerts to **Home Assistant** (local) or **O-KAM app**. Changes apply immediately without reloading the camera.
- **Motion hold time** (number under **Configuration**): sets how long `Motion` stays on after the latest alert (10 to 600 seconds, default 60 seconds). Changes apply immediately without reloading.
- **Last motion** (image): shows the snapshot from the latest motion alert. Kept in memory only and never saved to disk. Resets on Home Assistant restart or when switching **Motion alerts** back to **O-KAM app**.

## Enable it

You can route motion alerts to Home Assistant in either of two ways:

- On the camera's device page in Home Assistant, set **Motion alerts** under **Configuration** to **Home Assistant**. Changes apply immediately without reloading the camera.
- During the initial setup wizard, choose **Home Assistant** or **O-KAM app** on the **Where should motion alerts go?** step (owner-login setups only; defaults to **O-KAM app** for Keep App cloud-import setups and **Home Assistant** for local setups).

Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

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
- Switching **Motion alerts** back to **O-KAM app** removes the local redirect and restores your saved camera settings (including restoring **Motion detection** to off if it was off before you switched to Home Assistant).
- Your phone will stop getting O-KAM push alerts while **Motion alerts** is set to **Home Assistant**.

## Hold time

The hold time is configurable from 10 to 600 seconds using **Motion hold time** under **Configuration** on the camera's device page (without reloading). It controls how long `Motion` stays on after the latest camera alert.

## Technical notes

- The local alert redirect is stored in camera RAM, so it is cleared when the camera reboots. Home Assistant checks it automatically and restores it if missing. Failed setup or repair attempts retry after 60 seconds, then 5, 15, and 60 minutes. A repair warning appears after 3 consecutive failures.
- Setup, repair, and removal run in brief, automatically closed maintenance sessions on the camera.
- On plain-HTTP Home Assistant, camera events arrive on the normal Home Assistant port (8123). If Home Assistant uses HTTPS, the camera cannot use TLS, so Home Assistant opens a plain-HTTP listener on port 3002 by default. You can change that port under **Configure -> Advanced**.
- A camera reboot can create a short gap before automatic repair finishes. During that gap, one test upload may still go to the vendor cloud before the local redirect is restored.
- For protocol-level details, see the [protocol reference](protocol/cgi-reference.md).

## Limitations

- This is a motion trigger, not true presence. It has no all-clear event.
- It may miss people standing still.
- Opening the stock O-KAM app can overwrite camera alarm settings. Home Assistant checks and repairs the local-detection setting automatically, but exact app behavior is still being tested.
- If you need stationary-person presence or Keep App no-login mode, use external RTSP detection such as Frigate. See the [RTSP & Frigate guide](rtsp-frigate.md).
