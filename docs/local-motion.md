# Local motion detection (experimental)

Local motion detection adds a `Motion` binary sensor driven by the camera's own person and motion detection. It is off by default.

## Enable it

In **Configure** for your camera, turn on **Local motion detection**. Saving reloads the camera.

- Works only with an owner-login setup.
- Not available in Keep O-KAM App no-login mode.
- The vendor cloud is not required for the sensor to work.

## What happens when it is on

- The camera sends detection events to Home Assistant instead of the vendor cloud.
- The `Motion` sensor turns on when the camera detects a person or motion.
- It turns off after the hold time. The default hold time is 60 seconds, new alerts extend it, and the timer resets to off when Home Assistant restarts.
- Turning the option off removes the local redirect and restores your saved camera settings.
- While it is on, vendor app push alerts may not arrive because camera alerts are redirected to Home Assistant.

## Hold time

The hold time is configurable from 10 to 600 seconds in Configure. It controls how long `Motion` stays on after the latest camera alert.

## Technical notes

- The redirect is stored in `/tmp/push.ini`, so it is lost when the camera reboots. Home Assistant checks for it and reinstalls it automatically. Failed setup or repair attempts retry after 60 seconds, then 5, 15, and 60 minutes. A warning appears after 3 consecutive failures.
- Setup, repair, and disable use brief telnet cycles. Telnet is closed immediately afterward, and Home Assistant verifies that the telnet port is closed.
- On plain-HTTP Home Assistant, camera events arrive on the normal Home Assistant port (8123). If Home Assistant uses HTTPS, the camera cannot use TLS, so Home Assistant opens a plain-HTTP sidecar listener on port 3002 by default. The port can be changed in Configure.
- A camera reboot can create a short gap before automatic repair finishes. During that gap, one test upload may still go to the vendor cloud before the local redirect is restored.
- The camera appears to have a 30-second alert lockout, extendable up to 300 seconds during continuous activity. This is from firmware analysis and has not been live-verified yet.

## Limitations

- This is a motion trigger, not true presence. It has no all-clear event.
- A person standing perfectly still may not keep the sensor on.
- Opening the stock O-KAM app can overwrite camera alarm settings. Home Assistant checks and repairs the local-detection setting automatically, but exact app behavior is still being tested.
- If you need stationary-person presence or Keep App no-login mode, use external RTSP detection such as Frigate. See the [RTSP & Frigate guide](rtsp-frigate.md).
