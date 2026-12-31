# Adding your camera to Frigate / a DVR (RTSP guide)

> **Advanced guide:** Read this only if you use Frigate, go2rtc, or another video recorder. Normal Home Assistant live view works without these steps.

These cameras expose **one RTSP server per lens**, starting on port `10554` (`10554` for a
single-lens camera; `10554`, `10555`, `10556`... on multi-lens models). O-KAM Local auto-detects
how many lenses your camera has. This works with the stock app too, and everything below is fully
local and pairs with this integration.

## The streams

**Lens 1 (main / PTZ lens) - port `10554`**

- Main stream (record):
  ```text
  rtsp://<user>:<pass>@<ip>:10554/tcp/av0_0
  ```
- Sub stream (live view / detect):
  ```text
  rtsp://<user>:<pass>@<ip>:10554/tcp/av0_1
  ```

**Lens 2 (multi-lens models, e.g. fixed lens) - port `10555`**

- Main stream (record):
  ```text
  rtsp://<user>:<pass>@<ip>:10555/tcp/av0_0
  ```
- Sub stream (live view / detect):
  ```text
  rtsp://<user>:<pass>@<ip>:10555/tcp/av0_1
  ```

**Lens 3+ (3+ lens models) - port `10556+`**

- Main stream (record):
  ```text
  rtsp://<user>:<pass>@<ip>:10556/tcp/av0_0
  ```
- Sub stream (live view / detect):
  ```text
  rtsp://<user>:<pass>@<ip>:10556/tcp/av0_1
  ```

Credentials and stream choice:

- **User:** `admin`
- **Password:** the camera's web/RTSP password (the same RTSP password the integration asks for; factory default is `888888`). If the camera was set up with the app and the password was changed, use the custom password you set in the O-KAM app (Plaintext password) or in **Configure**.
- **Main stream (`av0_0`):** high resolution (H.264, ~1024 kbps). Use for recording.
- **Sub stream (`av0_1`):** low resolution (~384 kbps). Use for live view and motion detection; cheaper to decode with lower latency.

## Quick sanity check (no DVR needed)

Open the URL in VLC: Media → Open Network Stream → paste the rtsp URL. If you see video,
you are good. Do this once per lens so you know which port shows which view.

## Frigate config

Each lens is added as its own Frigate camera (single-lens cameras only need the first block on port `10554`; multi-lens cameras add `10555`, `10556`, etc.):

```yaml
cameras:
  ptz_lens:                  # the lens that pans/tilts (port 10554)
    ffmpeg:
      inputs:
        - path: rtsp://admin:888888@CAMERA_IP:10554/tcp/av0_0
          roles: [record]
        - path: rtsp://admin:888888@CAMERA_IP:10554/tcp/av0_1
          roles: [detect]
    detect:
      enabled: true
      width: 640
      height: 360
      fps: 5

  fixed_lens:                # the fixed lens (port 10555)
    ffmpeg:
      inputs:
        - path: rtsp://admin:888888@CAMERA_IP:10555/tcp/av0_0
          roles: [record]
        - path: rtsp://admin:888888@CAMERA_IP:10555/tcp/av0_1
          roles: [detect]
    detect:
      enabled: true
      width: 640
      height: 360
      fps: 5
```

Adjust `detect` width/height/fps to your taste; the sub stream is 640x360 by default on this
firmware. Keep detection on the sub stream and recording on the main stream.

## PTZ + Frigate autotracking (ONVIF)

ONVIF (TCP port `10080`) is unlocked automatically when you adopt a camera through this
integration, or on demand via the **Enable RTSP / ONVIF** button in the device's **Diagnostic**
card (disabled by default; no reboot required). Once enabled, Frigate can connect to ONVIF (`admin` + your RTSP
password) for native PTZ control and **autotracking** on the PTZ lens.

Note: on tested firmware (`ZH161.8.53.31`), ONVIF `ContinuousMove` works, while `RelativeMove`
and `AbsoluteMove` are non-functional stubs - configure Frigate autotracking to use continuous
move mode.

## Other DVRs

Any NVR/DVR that accepts RTSP (Synology, Blue Iris, ZoneMinder, go2rtc...) works the same way:
add the URLs above with the tcp transport hint if your DVR supports it
(`rtsp_transport: tcp` in Frigate/go2rtc avoids UDP packet loss artifacts).
