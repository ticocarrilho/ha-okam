# Alarm event delivery & SD recordings

## Status

Blocked / open. Motion arming works locally, but no local event delivery path has been found on `ZH161.8.53.31`. SD-card listing is documented; separate-session playback architecture is still open.

## Open question

- Can a local-only alarm push (via the NVR path at `0x771c34`) deliver motion/humanoid events without vendor cloud MQTT?
- Does `record_fastplay.cgi` playback require a separate P2P session from live control/video?

## Findings / what was tried

### Alarm event delivery (blocks: camera-native motion/humanoid binary_sensor)

Motion arming works locally (`set_alarm.cgi`), zones are full-frame, speaker full - but waving
produced no on-device alarm audio and no event frames on the P2P control channel or media channel
(session had video open, armed). Firmware analysis of `encoder` (`ZH161.8.53.31`) confirms:

- No local P2P frame type carries motion or humanoid events; detection pushes only via MQTT/HTTP
  to `mqtt-gateway.eye4cloud.com:8883`.
- **`set_mqtt_iot_cfg.cgi` (`third_mqtt.c`, live-tested + firmware analysis 2026-12-16)**:
  accepts `enable`, `mqttUrl`, `port`, `hbTime`, writes `/system/param/MqttIotCfg.ini`, and
  accepts any self-signed TLS cert (`Allowing cert anyways` @ `0x4cc414`, returns `1`).
  **Blocker on `VE6...` cameras**: `Third_Mqtt_Init` (`0x4cd130`) checks `vuid[:3] == "BTA"` and
  exits (`invalid vuid`) on non-`BTA` devices, so `Third_Mqtt_Pth` never starts on `VE6...` units.
  Meanwhile stock `mqtt.c` (`mqtt-gateway.eye4cloud.com:8883`) only handles cloud downlinks/OTA,
  not motion alarms.
- **Actual alarm delivery (`pushToServerProc`)**: sends HTTP `multipart/form-data` (JPEG +
  `x:type`, `x:action`, `x:timeMS`, `x:channel`) to the push server from
  `https://authentication.eye4.cn/v5`. Open local lead to investigate: the `"Pushed to NVR,
  but not to the server."` (`0x771c34`) NVR local alarm push path.

Pollable state readback is live-verified absent; see [../cgi-reference.md](../cgi-reference.md) (set_alarm section).

### SD-card recordings (`get_record_file.cgi` & `record_fastplay.cgi`)

- `get_record_file.cgi` (`0x42d240`): takes `GetType=date|file`, `date`, `dirname`, optional
  `file`, `PageSize`, `PageIndex`; returns JS arrays (`record_datenum`, `record_filenum`,
  `record_name0`, `record_size0`, `sdtotal`, `sdfree`, `record_sd_status`). Safe over P2P.
- `record_fastplay.cgi` (`0x4255f8`): spawns playback thread (`0x466dac`) that reuses the same
  per-`sit` P2P session table (`0xc2f834`) used by live video/talk-back, which explains why it
  deafens the control tunnel if called on the same session.

## Next test

- Trace the `"Pushed to NVR, but not to the server."` path (`0x771c34`) to see if a local NVR-style alarm push can be enabled without cloud MQTT; retest `third_mqtt` on a `BTA`-prefix unit if one becomes available.
- Live-test `get_record_file.cgi` params over P2P, and test `record_fastplay.cgi` playback on a separate session from control/live video.
