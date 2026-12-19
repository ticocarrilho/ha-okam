# ONVIF `10080` capabilities

## Status

Unverified live. Firmware analysis shows real gSOAP handlers wired, but expanded ops (presets, home, imaging, clock) have not been live-tested in Keep-App mode.

## Open question

- Which ONVIF ops beyond `ContinuousMove`/`Stop` actually work live on `ZH161.8.53.31` in Keep-App mode?

## Findings / what was tried

- `RelativeMove`/`AbsoluteMove`/`GetStatus` and snapshot delivery are already covered in [../cgi-reference.md](../cgi-reference.md) (Broken/fake section); do not re-test expecting them to work.

In `libOnvif.so`, `CreatePullPointSubscription` is not compiled in at all (0 occurrences), and
`GetEventProperties` returns a static topic set (`tns1:RuleEngine/CellMotionDetector/Motion`).
`wsnt:Notify` templates exist (`0x1eec8`/`0x1f168`), but there is no subscription endpoint to
attach to.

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
