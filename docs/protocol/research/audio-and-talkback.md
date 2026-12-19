# Two-way audio & talk-back

## Status

Unverified live. Firmware analysis only; no live talk-back test yet. Two contradictions below must be resolved against the binary before any implementation.

## Open question

- What is the exact P2P channel 3 frame header (payload length field and running count offset)?
- Does `cmd=2109&command=1|2` really start/stop talk-back, or is `command=2` a status read?
- Does IMA-ADPCM talk-back work live over classic `PPPP`, and does `HLP2P` route to the same decoder?

## Findings / what was tried

### P2P talk-back channel 3 (firmware analysis)

`P2pTalkThread` (`0x46e810`) + `P2pTalkRecive` (`0x46db88`) accept audio on **P2P channel 3**
without a preceding CGI call (auto-starts on first frame with `flag=7`, auto-stops after ~3 s idle):

- 32-byte header: `+0x00` u32 magic `0xa815aa55`, `+0x04` u8 `type=8`, `+0x10` u32 `len`
  (`0x280` start frame / `0x100` steady-state), `+0x1b` u8 `flag=7` (start frame only), `+0x20`
  payload (`0x260` or `0xe0` bytes).
- **Codec is IMA-ADPCM (8 kHz mono), NOT G.711A**: `0x5e9de8` (`len=0x100`) uses the canonical
  IMA-ADPCM step table (`0x863a80`, `7..32767`), persistent per-channel predictor (`0xc1e918`) and
  step index (`0xc1e800`), odd index -> low nibble, even index -> high nibble. (`PCMA/8000/1` in
  SDP is only the RTSP receive path.)

### Additional notes (firmware analysis)

- `2135` (`CgiSetVoiceTypedef`): custom alarm voice config/playback (`voicetype`, `switch`, `filename`, `playtimes`, `url`, `urlJson`; readback via `web_get_alarm_voice.cgi` returning `playtimes`/`switch`/`name`).
- **Talk-back over P2P (channel 3, IMA-ADPCM, unverified live)**:
  - Talk thread `0x46e810` expects a **32-byte header**: magic `0xa815aa55` at `+0x00`, type `8` at `+0x04`, payload length at `+0x10` in `{0x100, 0x280}` (256 or 640 bytes IMA-ADPCM), running count at `+0x1c`.
  - Start/stop via `trans_cmd_string.cgi?cmd=2109&command=1|2` (`0x42063c`); auto-stops after a 3-tick idle gap. Whether `HLP2P` feeds the same talk-back decoder is still unverified.
- **Duplex talk-back hint (`callstatus.cgi`, cross-ref `alejandr003/CamReverse`)**:
  `callstatus.cgi?status=1&` / `status=0&` is used around full-duplex intercom sessions; exact P2P
  talk-back channel and frame header still need binary verification from `encoder`.

### Contradictions - do not resolve by guessing, verify against binary

> **CONTRADICTION (a) - header length:** The two analyses above disagree. The first says `+0x10` `len` is `0x280` (start) / `0x100` (steady) with payload at `+0x20` of `0x260` / `0xe0` bytes, and `+0x1b` u8 `flag=7`. The second says `+0x10` payload length is `{0x100, 0x280}` ("256 or 640 bytes IMA-ADPCM") and running count at `+0x1c`. Re-check `0x46e810` / `0x46db88` before sending any talk-back frame.

> **CONTRADICTION (b) - `cmd=2109&command=2` conflict:** One analysis claims `cmd=2109&command=1|2` starts/stops talk-back. [../cgi-reference.md](../cgi-reference.md) says `cmd=2109&command=2` **reads** `lightStatus`/`sirenStatus`/`alarmLedStatus`. **Warning: do not treat `cmd=2109&command=2` as talk-back stop** until live-tested; it may be a status read only.

## Next test

- Re-verify the channel 3 header layout at `0x46e810` / `0x46db88` (payload length, `+0x1b` flag vs `+0x1c` count).
- Live-test IMA-ADPCM frames on P2P channel 3, `cmd=2135` custom voice, and `callstatus.cgi?status=1/0` around a duplex session; confirm camera speaker output and auto-stop behavior.
- Note: `set_test_audio.cgi?audioType=100` plays `/mnt/sda0/testspk.wav` (firmware analysis, unverified live); live-verified chime labels are in [../cgi-reference.md](../cgi-reference.md).
