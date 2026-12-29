# ONVIF `10080` capabilities

## Status

Partially open. Events are dead on `VE6...` units (static + live-consistent below). Firmware analysis shows real gSOAP handlers wired for presets, home, imaging, and clock, but those expanded ops have not been live-tested in Keep-App mode.

## Open question

- Which ONVIF ops beyond `ContinuousMove`/`Stop` actually work live on `ZH161.8.53.31` in Keep-App mode?

## Observations / what was tried

- `RelativeMove`/`AbsoluteMove`/`GetStatus` and snapshot delivery are already covered in [../cgi-reference.md](../cgi-reference.md) (Broken/fake section); do not re-test expecting them to work.

ONVIF events are dead on `VE6...` units for real motion/humanoid triggers (static + live-consistent):

- **No PullPoint or metadata stream:** `CreatePullPointSubscription`, `PullMessages`, `PauseSubscription`, `ResumeSubscription`, `SetEventProperties`, and `GetEventBrokers` are absent from `libOnvif.so` (0 occurrences), and capabilities XML explicitly declares `WSPullPointSupport="false"`, `WSSubscriptionPolicySupport="false"`, `RuleSupport="false"`, and `AnalyticsModuleSupport="false"`. There is no `vnd.onvif.metadata` RTSP stream (`Metadata` hits are WS-Discovery `MetadataVersion` only).
- **Single topic, simulated heartbeats only:** `GetEventProperties` exposes only `tns1:RuleEngine/CellMotionDetector/Motion` (`IsMotion` boolean; zero `Human`/`Person`/`Object` or `VideoAnalytics` topics). Unauthenticated WS-BaseNotification `Subscribe`/`Renew`/`Unsubscribe` delivers `wsnt:Notify` POSTs (~10.1s simulated heartbeats, `simulate_enable=1`, `simulate_interval=10`), but live armed/held-presence runs produced `0` `IsMotion=true` notifications (all `false`).
- **`VE6...` dead gates:** `build_Notify_xml` reads `MotionAlarmStatus`, set only by `OnvifMotionAlarmHappen`/`Last`/`Stop`. `OnvifMotionAlarmHappen` (`0x411ca0`, sole caller `0x4f3874` in `AlarmMotionProc`) requires either `0x4d19ac()` (`0xbf8580`, written only by `third_mqtt_message_cb`, which `Third_Mqtt_Init` `0x4cd130` kills on non-`BTA` VUIDs) or `0xbfa384` (dead setter `0x4f334c`, zero callers). `AlarmMainThreadProc` (humanoid path, `0x4f4114`) never calls `OnvifMotionAlarmHappen`/`Last` - it only calls `OnvifMotionAlarmStop` (`0x4f42c8`). See [alarms-and-recording.md](alarms-and-recording.md).

Firmware analysis of `libOnvif.so` shows real gSOAP handlers wired to `onvif_set_cmd` (`0x799518` region)
and `SendMotoCmd` (`0x510d50`):

- PTZ: `GotoPreset` (`0x1dfe0`), `SetPreset`, `RemovePreset` (`0x1dc08`), `GotoHomePosition`
  (`0x1da88`), `SetHomePosition`, `ContinuousMove` / `Stop` (`0x1e418`), `RelativeMove`
  (`0x1de58`), `AbsoluteMove` (`0x1dfe0`), `GetStatus` (`0x1e5a0`).
- Imaging / Device: `GetImagingSettings` (`0x1d68c`), `SetImagingSettings` (`0x1d48c`, SOAP fields
  confirmed in `.rodata`: `BacklightCompensation.Mode`, `Brightness`, `ColorSaturation`, `Contrast`,
  `Exposure.{Mode,Min/MaxExposureTime,Min/MaxGain}`, `IrCutFilter`, `Sharpness`,
  `WideDynamicRange.{Mode,Level}`, `WhiteBalance.Mode`; backend `onvif_set_cmd` @ `0x799518` also
  contains night-vision + person-detect strings, exact SOAP keys unverified),
  `SetSystemDateAndTime`, `GetDeviceInformation` (`0x22fd8`), `GetCapabilities` (`0x1f870`).

Untested live: `GotoPreset`/`SetPreset`/`RemovePreset`, `GotoHomePosition`/`SetHomePosition`, `SetImagingSettings`, `SetSystemDateAndTime`, `GetImagingSettings` (readback).

- `GetSnapshotUri` (`0x22534`, firmware analysis, unverified live) returns `http://%s:%d/snapshot.cgi` on a stale ephemeral port; `snapshot.cgi` is not in the P2P tunnel dispatcher.

## Next test

Live-test `GotoPreset`, `SetPreset`, `GotoHomePosition`, `SetSystemDateAndTime`, and
`SetImagingSettings` in Keep-App mode to see which callbacks are wired on `ZH161.8.53.31`.
