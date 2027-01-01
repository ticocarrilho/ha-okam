# Two-way audio & talk-back

## Status

Partially open (audio uplink/downlink unverified live). Static firmware analysis and Android app package inspection only for talk-back and audio downlink; no live talk-back or audio-downlink test yet. Direct LAN classic `PPPP` channel-1 `livestream.cgi` video delivery (`0x00`/`0x01` frames, clean stop) was live-verified on `BW4-Plus` `20.121.102.41` on 2026-12-28 (see [../cgi-reference.md](../cgi-reference.md)); `substream` semantics, codec decode details, audio downlink, and `HLP2P` non-zero channel framing remain unverified live. The two previously recorded uplink contradictions have been resolved against the MIPS32 `encoder` binary (addresses below), and the P2P audio downlink path (camera microphone to client) is mapped below. Do not move unverified entries to [../cgi-reference.md](../cgi-reference.md) until live-verified on hardware.

## Open questions

- Does IMA-ADPCM (`len=0x100`, no `flag=7`) or G.711 A-law (`flag=7` + `len=0x280`) talk-back play cleanly on the speaker live over classic `PPPP`?
- What is the exact HLP2P wire-level `0x0d` encapsulation for channel 1 (downlink media) and channel 3 (talk-back uplink)? Firmware routes both HLP2P channels through the same session multiplexer (`0x5e53b0`/`0x5e540c`), but the exact wire header channel byte and encryption wrapping for non-zero channels were not traced end-to-end.
- On real hardware, is the downlink audio frame type `7` (8 kHz G.711 A-law, `1280` B) or `12` (16 kHz G.711 A-law, `2560` B), and is the speaker AO sample rate `8000 Hz` or `16000 Hz` during normal idle operation? Static trace shows `0x483990()` (`/etc/new_audio_20240705` or `hw_cfg` `+292 == 1`) selects both `16000 Hz` vs `8000 Hz` at startup (`0x5f8e40..0x5f8ee0`) and frame type `12` vs `7` in `AudioEncodeThreadProcess` (`0x5f5c30..0x5f5d10`).
- Live downlink check: does `audiostream.cgi?streamid=7&` alone emit audio frames on channel 1, or is `livestream.cgi?streamid=10&substream=<N>&` also required to activate the channel-1 sender loop (wait-for-keyframe latch and `slot+72` gate)? Also verify live whether `substream=1` (ring buffer stream 1) carries audio alongside sub-stream video as statically predicted, or whether `substream=3` (stream 0) behaves differently.
- Does `StreamLiveAudioCheckProc` (`0x450b44`) ever see an active slot in `0xc1e910` during normal operation (forcing `0x9095d0 = 1` and type `6` IMA-ADPCM instead of G.711 A-law), and if so, what are the ADPCM predictor/step-index fields (`hdr+0x1c`/`+0x1e` vs internal reset)?
- Does the stock camera firmware enable hardware/software AEC (`IMP_AI_EnableAec` / `webrtc_profile.ini`) when speaker output runs concurrently with mic capture, or is echo/howling suppressed only by the app's one-way intercom option?
- What runtime conditions set `0xc0ea70` (`0x5f69d0`, `*(int8_t*)(0xc0ea1c + 84)`) to non-zero? No direct writer is visible in `encoder` static analysis (`0xc19db8` is resolved below as the Privacy Mode flag).
- Do `cmd=2135` custom alarm voice download/playback and `callstatus.cgi` behave as expected live?

## Resolved observations (static firmware analysis)

### 1. P2P channel 3 frame header & dual-codec state machine

`P2pTalkThread` (`0x46e810`) and `P2pTalkRecive` (`0x46db88`) accept audio directly on **P2P channel 3** with **no CGI gate**. Sending valid frames auto-starts audio output (`EnableAudioAO` `0x5f5284` + `0x5f5394`, sets `p2ptalk` at `0x987d24 = 1`) and auto-stops after **3 seconds** (integer seconds via `0x483cfc / 1000`, so roughly 3.0 to 3.99 s) of idle across all 4 slots when `webTalk` (`0x9885f0`) is `0` (`0x46ec20..0x46ec90`).

Per-session table: base `0xc2f834`, 4 slots, stride `8640` (`0x21c0`). Relevant fields:
- `slot+0`: socket handle (`-1` when unused)
- `slot+14` (`int16`): buffered byte count currently held in the receive buffer
- `slot+4473` (`+4472 + 1`): start of receive buffer
- `slot+5564` (`int32`): codec mode latch (`0` = IMA-ADPCM default, `1` = G.711 A-law latched). Cleared to `0` on session open by `memset(slot, 0, 8640)` in `P2pPushSocket` (`0x4541a0`, `memset` at `0x454248`).
- `slot+8620` (`int32`): `callstatus.cgi` busy flag (NOT checked by talk-back)
- `slot+8632` (`int32`): transport selector (`0` = classic `PPPP`, `1` = `HLP2P`)

Exact 32-byte header layout (previous contradiction resolved):

| Offset | Size | Field | Receiver validation (`0x46db88`) |
|---|---|---|---|
| `+0x00` | 4 | magic (`0xa815aa55` LE by convention) | **NOT checked** by `P2pTalkRecive` (including during rescan, so payload bytes matching `+0x04=8` and `+0x10=expected_len` can false-sync if framing desyncs). Still recommended (`0xa815aa55` LE, used elsewhere in `encoder`) for sender compatibility. |
| `+0x04` | 1 | `type` | Must equal `8` (`lb v1, 4(v0)` at `0x46dfa8`, `0x46e0f0`, `0x46e368`). |
| `+0x10` | 4 | `len` (payload bytes after the 32-byte header) | Checked against `expected_len` (`0x46e050`): `256` (`0x100`) when `slot+5564 == 0`, `640` (`0x280`) when `slot+5564 == 1`. **NOT** `0x260`/`0xe0`. |
| `+0x1b` | 1 | `flag` | If `type == 8 && flag == 7 && slot+5564 == 0` (`0x46dfa4..0x46e030`), latches `slot+5564 = 1` (G.711 A-law mode) and returns **without** clearing `slot+14` or decoding. |
| `+0x1c` | 4 | `cleanAdpcmFlag` (two `int16` halves OR'd at `0x46e3c4..0x46e3dc`, converted to `bool` `0|1`) | **NOT** validated as a running counter. Passed as `a3` to `0x5f67b8` -> `0x5f6630`. For `len=256`, `a3 == 0` calls `0x5e9978(slot)` to **reset** IMA-ADPCM predictor and step index to `0` before decoding each frame; any non-zero value preserves state across frames. Ignored for `len=640`/`320`. |
| `+0x20` | `len` | audio payload | Passed directly to `0x5f67b8(slot, hdr+32, len, a3)` (`0x46e3b4..0x46e3f0`). Total wire frame size is `32 + 256 = 288` bytes (IMA-ADPCM) or `32 + 640 = 672` bytes (G.711 A-law). |

**Why the earlier notes contradicted each other:**
- In G.711 A-law mode, the first frame sent on the wire is `672` bytes (`32`-byte header with `len=0x280`, `flag=7` + `640`-byte G.711 A-law payload). On the first read, `slot+5564` is still `0`, so `P2pTalkRecive` reads `288` bytes, sees `type == 8 && flag == 7`, sets `slot+5564 = 1`, and returns while keeping the `288` bytes in `slot+4473` (`slot+14` stays `288`). On the next iteration, `expected_total` is `672`, so it reads the remaining `672 - 288 = 384` bytes and decodes the full `640`-byte payload.
- If a sender wants **IMA-ADPCM mode** (`288`-byte frames, `len=0x100`), it **must not** set `flag=7` at `+0x1b`, or it permanently latches that session slot into G.711 A-law (`672`-byte) mode until reconnect.

**Drop / resync / error behavior:**
- Read timeout is `100000 us` (`0x186a0`). `P2PCheckBuff` (`0x46ea4c..0x46eb20`) calls `P2pPopSocket(sock)` (`0x4544d0`) on **any** negative return (`< 0`, no `-3` exception). `PPPP_Read`/`HLP2P_Read` (`0x46de20..0x46def4`) continues on `ret >= 0` or `ret == -3` (timeout) and calls `P2pPopSocket(sock)` on any other negative return, which **tears down the entire P2P session** (control, video, and talk).
- If `hdr[4] != 8` or `hdr[16] != expected_len`, `P2pTalkRecive` logs `"type = %d len = %d"` (`0x75a9a4`) and scans byte-by-byte (`0x46e0a8..0x46e2f0`) for the next `buf[offset+4] == 8 && u32(buf[offset+16]) == expected_len` (without checking magic), shifting the remaining bytes through a `1024`-byte stack temporary (`s8+64..s8+1088`; `memset` at `0x46e118` only zeroes the first `288` bytes before `memcpy` overwrites `buffered - offset` bytes, bounded by `<= 672` in 640-byte mode).
- Two global gates must both be `0` to decode audio:
  - `0xc19db8` (`0x632fc0`, checked at `0x46e378`): **Privacy Mode flag**, set to `1`/`0` via `0x632f70` by `CgiPositionTurn` (`0x430558`, `posturn=1|3`, touches `/system/param/privacy_pos`) and `alarmTiming` (`0x633100`). Audio decode is dropped while the camera is in privacy position.
  - `0xc0ea70` (`0x5f69d0`, checked at `0x5f67d8`, `*(int8_t*)(0xc0ea1c + 84)`): writer/trigger not identified statically.

### 2. Codec sender requirements (`0x5f6630`, `0x5e9de8`, `0x5f39bc`)

`0x5f6630` dispatches purely by payload length:
- `len == 256` (`0x100`): **IMA-ADPCM** (`0x5e9de8`). Produces `512` signed 16-bit PCM samples (`1024` bytes = `64 ms` at 8 kHz mono). Logs `"cleanAdpcmFlag = %d"` every 20 frames.
- `len == 640` (`0x280`) or `320` (`0x140`): **G.711 A-law** (`0x5f39bc` -> `0x5f37f0`, `xori 0x55`). Produces `640` samples (`1280` bytes = `80 ms` at 8 kHz mono) for `len=640`, or `320` samples (`640` bytes = `40 ms`) for `len=320`.

Decoded PCM is handed to `0x5f630c`, which buffers and writes in `320`-byte chunks (`160` int16 samples = `20 ms` at 8 kHz mono) to AO (`0x6fc8a4`). Audio init (`0x5f3b58`) sets 16-bit mono, `160` samples/frame (`320` if `0x483990() == 1`); callers pass `8000` Hz (`0x5f84f4`, `0x5f8ee0`) or `16000` Hz (`0x5f8610`, `0x5f8e90`) depending on `0x483990()` (`/etc/new_audio_20240705` or `hw_cfg` `+292`). `P2pTalkRecive` never switches AO sample rate itself.

Exact **IMA-ADPCM (`0x5e9de8`)** requirements (max 12 channels, `slot < 12`; matching encoder is `0x5e99fc`, reset is `0x5e9978`):
- State arrays (per slot, `int16_t[12]`): decoder `predictor` at `0xc0e900`, decoder `step_index` at `0xc0e918` (encoder at `0xc0e8d0`/`0xc0e8e8`). Note: earlier notes misstated these as `0xc1e918`/`0xc1e800`.
- Tables: `index_table` at `0x863a60` (low 8 entries `{-1, -1, -1, -1, 2, 4, 6, 8}`, indexed by `nibble & 7`); canonical 89-entry `step_table` at `0x863a80` (`7..32767`).
- **Nibble order (`0x5e9e50..0x5e9eac`): high nibble first** (even sample index `i & 1 == 0` reads `(byte >> 4) & 0x0f`; odd sample index `i & 1 == 1` reads `byte & 0x0f`). This is MSB-first packing, **opposite** of standard WAV/DVI-ADPCM. A sender using standard low-nibble-first libraries must swap nibbles in every byte.
- **Step formula (`0x5e9ee0..0x5e9f70`)**: `diff = (step * (nibble & 7)) / 4 + step / 8`, negated if `nibble & 8`.
- **Predictor wrap (`0x5e9f8c..0x5e9fd0`)**: stored as `int16_t` with **no saturation clamp** (`seh`), so senders should avoid clipping inputs near `+/-32768`. Step index is clamped to `[0, 88]` (`0x5ea05c..0x5ea0d0`).
- **Preamble / state continuity**: no in-payload predictor/index preamble is parsed. All `256` payload bytes are packed nibbles (`512` samples). Set header `+0x1c..+0x1f` to `0` on the first frame (or every frame if encoding each frame independently from `(0, 0)`), and non-zero (e.g. a running frame count starting at `1`) on subsequent frames to maintain continuous predictor/step-index state across frames.
- **Final frame padding**: receiver requires exact `256` bytes (IMA-ADPCM) or `640` bytes (G.711 A-law). Pad the last chunk with silence (IMA-ADPCM zero-slope / repeated zero-PCM encoded nibbles, or G.711 A-law `0xd5`/`0x55`) to fill the full frame.

Other callers of `0x5f67b8` in firmware: `0x482074` (web-talk path, fixed `len=256`, passes `*(u16*)(+0x1c) | *(u16*)(+0x1e)` boolean) and `0x4e9480` (passes `hdr+0x10`, `a3=0`).

### 3. `cmd=2109` semantics (previous contradiction resolved)

`trans_cmd_string.cgi` dispatches `cmd=2109` (`0x421b6c` -> `0x421fe0`) to `0x42063c`. All three sub-commands are accounted for:
- `command=0`: writes/reads `light` (`system.ini` offset `3829`), `siren`, and `alarmLed`, and echoes `lightStatus`, `sirenStatus`, `alarmLedStatus`. Notably, `siren=1` checks `webTalk == 0 && p2ptalk == 0` (`0x420904..0x42091c`) before playing `/system/www/alarm.pcm` (`0x5f7e50`); if either talk flag is active, `siren=1` is skipped and `siren` is echoed as `0`.
- `command=1`: read-only status (`light`, `siren`, `alarmLed`). No writes, no talk action.
- `command=2`: read-only status (`lightStatus`, `sirenStatus`, `alarmLedStatus`). Matches [../cgi-reference.md](../cgi-reference.md).
- Any other `command`: logs an error and returns `0`.

**Verdict:** No `cmd=2109` sub-command starts or stops talk-back. The earlier claim that `command=1|2` starts/stops talk-back is false; talk-back is purely frame-driven on channel 3.

### 4. `callstatus.cgi` semantics (`CgiCallStatus`, `0x43147c`)

`callstatus.cgi?status=<N>&` manages a multi-viewer call/busy state flag, **not** talk-back gating:
- `status=0`: clears global `0x90992c` via `0x44f88c(0)` (polled every 3 s by `0x44f8e8`).
- `status=1` or `2`: if the calling slot already has `slot+8620 == 1`, or no active slot (`0..3`) has `slot+8620 == 1`, sets `slot+8620 = 1` and stores `status + 1` (`2` or `3`) in global `0x909924` via `0x44e1f0`. Otherwise returns `status=4` (busy).
- `status=3`: clears `slot+8620 = 0` and stores `4` in `0x909924` (if calling slot held it, or no slot holds it).

Neither `P2pTalkThread`, `P2pTalkRecive`, nor `0x5f67b8` reads `slot+8620` or `0x909924`. Talk-back does **not** require `callstatus.cgi` before or after frames (it is only read by the separate call/ringing state thread at `0x44e34c` / `0x44eed4..0x44f19c`).

### 5. `HLP2P` vs classic `PPPP` transport routing

Both transports feed the **exact same** `P2pTalkThread` / `P2pTalkRecive` / `0x5f67b8` pipeline on channel `3`, switched by `slot+8632`:
- `PPPP` (`slot+8632 == 0`, set by `P2pPushSocket` call at `0x454f78`): `P2PCheckBuff` calls `0x411b70`; `P2pTalkRecive` calls `0x411bd0` -> `0x56844c` -> `cs2p2p_PPPP_Read` (`0x565084`) with `channel = 3`.
- `HLP2P` (`slot+8632 == 1`, set by `P2pPushSocket` call at `0x4b8a84`): `P2PCheckBuff` calls `0x5e54b4` -> `0x5e2754`; `P2pTalkRecive` calls `0x5e540c` -> `0x5e2b60` -> `0x5cc274` with `channel = 3` (reading from the session's per-channel ring buffer at `session+656[3]`).

Wire-level framing:
- Classic `PPPP`: DRW frame on channel 3 (`f1 d0 <len_be16> d1 03 <seq_be16> <talk_frame>`), encrypted with the session cipher, with **no** `01 0a 00 00 <len>` CGI prefix, and using a channel-3 sequence counter separate from channel 0 (`_seq`).
- `HLP2P`: firmware definitely calls channel 3 via `0x5cc274`, but the exact wire-level `0x0d` header byte and encryption wrapping for channel 3 remain to be confirmed (control CGI in `hlp2p.py` `_wrap_0d` hardcodes `pkt[3:5] == 0` with `0xfa`-prefixed AES-CBC).

### 6. Session exclusivity & concurrency

- `P2pTalkThread` (`0x46e810`) and `P2pVideoNewFramebuffThread` (`0x46d0d4`) are created together in `0x46ecd0` via `VstcCreateThread` (`0x4a3440`). `VstcCreateThread` ignores its priority and stack-size arguments and always calls `pthread_create` detached with a `1 MB` stack (`0x100000`) and default OS priority.
- All 4 session slots share one `P2pTalkThread` loop polling every `10 ms`. Video (`P2pVideoNewFramebuffThread`) and control (channel 0) run on separate channels of the same session slot, so talk-back does not block control CGIs or RTSP/H.264 video.
- **Speaker mutual exclusion:** `cmd=2109&siren=1` is blocked while `p2ptalk` (`0x987d24`) or `webTalk` (`0x9885f0`) is `1`. Any active talk session owns the AO device until the 3-second idle timeout clears `p2ptalk`.
- **Error blast radius:** because a non-timeout error on channel 3 triggers `P2pPopSocket(sock)` (`0x4544d0`), reusing the coordinator's single control session for talk carries the risk that a bad channel-3 read error drops the shared session (requiring reconnect). Also note that H.264 live video typically uses RTSP (`10554`/`10555`), which is completely independent of P2P channel 3.

### 7. Custom alarm voice (`cmd=2135` & `web_get_alarm_voice.cgi`)

- `trans_cmd_string.cgi?cmd=2135` (`0x421c70` -> `0x4221f4`) calls `CgiSetVoiceTypedef` (`0x41b5d8`). Confirmed params: `voicetype`, `switch`, `filename`, `playtimes` (default `5` if omitted at `0x41bf80`), `url`, `urlJson`, `play` (`playtest`). Persists to `/system/param/VoiceTypedef.ini` (in-memory table at `0xbfb510`); deletes `/tmp/humanDetect.g711a` / `/tmp/motionDetect.g711a` when replacing.
- `web_get_alarm_voice.cgi` (`0x431f54..0x432114`): takes `voicetype`, returns `voicetype`, `playtimes`, `switch`, `name`.
- Both remain unverified live.

### 8. P2P audio downlink (camera microphone to client)

#### Channel map & streaming triggers

There is **no separate live audio channel** in the P2P media table (`0xc2f834`, 4 slots, stride `8640`). Live video and live audio are multiplexed onto **P2P channel 1** by `P2pVideoNewFramebuffThread` (`0x46d0d4`), which calls `0x46b5b4` (`0x469cc4` / `0x46ab34`) or `0x46d048` (`0x46b640` / `0x46c550`). All four senders write via `0x453e20(slot, ch=1, buf, len)` and check send buffer space via `0x454884(slot, ch=1, &buf_size, 0, is_hlp2p)`.

Channel assignments observed across all `0x453e20` / `0x454884` callers:
- Channel `0`: control CGI (`0x42176c`, `0x4592c0`, `0x459448`, `0x45ce78`).
- Channel `1`: live video and live audio multiplexed with 32-byte `0xa815aa55` headers (`0x469cc4`, `0x46ab34`, `0x46b640`, `0x46c550`).
- Channel `3`: talk-back uplink, client to camera speaker (`P2pTalkThread` `0x46e810` / `P2pTalkRecive` `0x46db88`).
- Channels `4`, `6`, `7`: non-live paths (`0x463c90`/`0x465f30` on `4`, `0x4251b0`/`0x4252ec` on `6`, `0x454148` on `7`; exact roles not mapped here).

Streaming start/stop CGIs (matched identically in `encoder` and the stock Android app):
- `livestream.cgi` (`0x45bb8c` -> `0x46717c`): parses `streamid`, `audio`, `res`, and `substream`.
  - `streamid=10` (`0x468e60`): sets `slot+72 = 1` (enables the slot in `P2pVideoNewFramebuffThread`) and `slot+76 = substream`.
  - `streamid=16` (`0x468ff4`): clears `slot+72 = 0` and `slot+73 = 0`.
  - App strings also reference `streamid=4&filename=`, `streamid=5&ntsamp=`, and `streamid=17&`.
- `audiostream.cgi` (`0x45bc04` -> `P2pAudioStream` `0x4692a8`): parses `streamid` and `adpcm_ver`, checks Privacy Mode (`0x632fc0`, returns `0` when active).
  - `streamid=7` (`0x4696a0`): sets `slot+5556 = 1`, `slot+9 = 1`, writes `3` to `0x9019f0` and `/system/param/adpcmFormat.ini` via `0x5f3b24(3)` + `0x5f3a98()`. **This is the flag checked by all four channel-1 senders** (`0x46a600`, `0x46b294`, `0x46bfcc`, `0x46ccf0`): any ring-buffer frame with `6 <= type < 16` is skipped whenever `slot+5556 == 0 || sensor_idx != 0` (so dual-sensor cameras emit audio only from sensor 0). Neither `slot+9` nor `0x9019f0` is read by the channel-1 senders (`0x9019f0` is only read in the legacy ADPCM encoder path when `0x9095d0 == 1`).
  - `streamid=4` or `5` (`0x469528`, `0x4695e4`): sets `slot+11 = 1`, `slot+9 = 1`, calls `0x5f3b24(3)` + `0x5f3a98()`.
  - Other `streamid` (e.g. `1` with `adpcm_ver=1`): sets `slot+11 = 1`, `slot+9 = 1`, calls `0x5f3b24(adpcm_ver == 1 ? 3 : 1)` + `0x5f3a98()`.
  - `streamid=16` (`0x46975c`): clears `slot+11 = 0`, `slot+9 = 0`, `slot+5556 = 0`.

Note on gating: `P2pVideoNewFramebuffThread` only scans slots where `slot+0 != -1 && slot+72 != 0` (`0x46d368..0x46d410`, `0x46d5dc..0x46d614`), and the senders wait for a keyframe (`type == 0` or `type == 16`, `0x46a220..0x46a270`) before emitting frames. By `substream` (`slot+76`), `0x46d938..0x46d954` on mains (`ZH161` / `10.201.120.x (build .45)`) routes `0`/`1` through `0x46d048` (ring buffer stream 1) and `3`/`4` through `0x46b5b4` (ring buffer stream 0), skipping `2`; secondary sensors (`sensor_idx != 0` on multi-sensor units) also check `slot+73 != 0` (`0x46a2ac`). **Cross-firmware `substream` deviation:** on `BW4-Plus` (`20.121.102.41` `vp_project` `0x432fa8`), `0 <= substream < 4 || substream == 100` routes to main (`chn=0`) and `substream >= 4` routes to sub (`chn=1`), so `okam/livestream.py` defaults to `substream=2` for no-RTSP snapshot grabs (`substream=2` vs `substream=4` live behavior remains unverified; see [firmware-and-hardware.md](firmware-and-hardware.md)). Because `AudioEncodeThreadProcess` pushes audio frames to both ring buffer stream 0 and stream 1, `substream=1` is statically capable of carrying audio on mains once a video keyframe latches, while `audiostream.cgi?streamid=7&` alone has no static sender path without `slot+72 != 0` from `livestream.cgi?streamid=10` (both to be confirmed live).

Transport switch (`slot+8632`):
- Classic `PPPP` (`0`): `0x453e20` calls `0x411cb0` -> `0x568434` (write); `0x454884` calls `0x411b70` -> `0x568464` (check buffer).
- `HLP2P` (`1`): `0x453e20` calls `0x5e53b0` -> `0x5e2e9c` -> `0x5ccb4c` (write); `0x454884` calls `0x5e54b4` -> `0x5e2754` (check buffer). Same channel-1 index on both transports; HLP2P wire-level `0x0d` framing and encryption for non-zero channels remain unverified statically.

#### Downlink 32-byte media frame header

Built on stack before each channel-1 write (`0x46a2c4..0x46a3c8` main extend, `0x46b130..0x46b234` main, `0x46bc80..0x46bd84` sub extend, `0x46cb8c..0x46cc90` sub). Every frame header is immediately followed by `len` payload bytes (and optional AI metadata when `hdr+0x17 == 100`).

| Offset | Size | Field | Source / notes |
|---|---|---|---|
| `+0x00` | 4 | magic | `0xa815aa55` LE (`lui 0xa815; ori 0xaa55`). |
| `+0x04` | 1 | `type` | `frame_desc+16` (arg 5, `sp+16`, of `0x490454`): `0`/`16` = video keyframe, `1..5` = other video frames, `6` = IMA-ADPCM audio, `7` = G.711 A-law 8 kHz audio, `10` = raw PCM debug audio, `12` = G.711 A-law 16 kHz audio. Audio vs video is distinguished solely by this byte (`6 <= type < 16` = audio filter in sender). |
| `+0x06` | 2 | `ts_ms` | `frame_desc+40`, `tv_usec / 1000` (`0..999` ms, `0x490cd8..0x490cf0`). |
| `+0x08` | 4 | `ts_sec` | `frame_desc+36`, seconds from `0x486c98` (`gettimeofday()`, raw epoch if `hw_cfg+278 == 1`, else minus boot offset at `0xc4edcc+544`). Combined with `ts_ms`, gives millisecond wall/monotonic timestamps shared across audio and video for A/V sync. |
| `+0x0c` | 4 | `seq` | `frame_desc+28`, per-stream frame counter (`frame_no`). |
| `+0x10` | 4 | `len` | `frame_desc+12`, payload byte length following the 32-byte header (plus AI metadata extension length `ext_len` when `+0x17 == 100`). |
| `+0x14` | 1 | `stream_marker` | `0x469c38(sensor_idx)`: `0->0x81`, `1->0x84`, `2->0x85`, `3->0x86`; `0x82` on dual-sensor main (`hw_cfg+216==2 && hw_cfg+290==0 && sensor_idx==0`). |
| `+0x15` | 1 | `arg` | `frame_desc+20` (`0` for audio). |
| `+0x16` | 1 | `reserved` | Always `0xff`. |
| `+0x17` | 1 | `ext_flag` | `0x64` (`100`) if AI metadata is attached (`frame_desc+856 > 0`), else `0`. |
| `+0x18` | 2 | `ext_len` | AI metadata extension length when `+0x17 == 100`. |
| `+0x1a` | 1 | `substream` | `sensor_idx` (or `frame_desc+32` on dual-sensor main when `sensor_idx == 0`). |
| `+0x1b` | 1 | `flag` | Used on uplink ch3 (`flag == 7` latches G.711A); on downlink ch1, `0` unless `hw_cfg+274 == 1 && frame_desc+856 > 0` (`!(0xc4edcc+1760)`, stored at `+0x19` instead when `frame_desc+856 <= 0`). |
| `+0x1c` | 2 | `meta_a` | Copied from `frame_desc+24`. |
| `+0x1e` | 2 | `meta_b` | Copied from `frame_desc+24`. |

Live check (2027-01-01, author hardware only: one O-KAM dual-lens PTZ+fixed battery camera without RTSP, classic `PPPP`, `support_mutil_sensor_stream=2`, firmware reported as `0.0.0.0`, Home Assistant `2026.12.3`, `v0.3.7` base; earlier checks on `v0.3.6`): a single `livestream.cgi` session interleaved both lenses on channel 1 (both live views together, 189 frames per lens, no dropped chunks). PTZ lens frames carried marker `0x81` and `+0x1a = 0`; fixed lens frames carried marker `0x84` and `+0x1a = 1`. `substream` semantics, markers `0x82`/`0x85`/`0x86`, `sensor_idx >= 4`, audio frames, and AI trailers were not verified on this unit.

Note: `0x453030` builds a separate 32-byte `0xa815aa55` header for a different session table at `0xc270b4` (not the `0xc2f834` P2P table).

#### Downlink audio codec, capture pipeline & timing

`AudioEncodeThreadProcess` (`0x5f55a4`, `prctl` name at `0x5f5634`, spawned by `startAudioCaptureThread` `0x5f8b70`) pulls mono 16-bit PCM frames from Ingenic AI (`0x6f71e0` poll, `0x6f56fc` get frame) and writes encoded frames into the shared ring buffer (`0x490454`) for both stream 0 and stream 1:
- **Default path (`0x9095d0 == 0`):** encodes PCM with **G.711 A-law** (`0x5f38cc` -> `0x5f36b4`, A-law companding with `0xd5` / `0x55` sign-XOR).
  - If `0x483990() == 0` (**8 kHz mono**): accumulates `1280` encoded bytes (`1280` samples = **`160 ms`** per frame), pushes with **`type = 7`** (`0x5f5cb0..0x5f5d08`).
  - If `0x483990() == 1` (**16 kHz mono**): accumulates `2560` encoded bytes (`2560` samples = **`160 ms`** per frame), pushes with **`type = 12`** (`0x5f5c48..0x5f5ca0`).
- **Legacy IMA-ADPCM path (`0x9095d0 == 1`):** set by `StreamLiveAudioCheckProc` (`0x450b44`) only when at least one slot in the separate table at `0xc1e910` (4 slots, stride `8640`) is `!= -1`. Accumulates `2048` bytes of PCM (`1024` int16 samples = `128 ms` at 8 kHz or `64 ms` at 16 kHz), encodes via `0x5e99fc` into **`512` bytes**, and pushes with **`type = 6`** (`0x5f5e44..0x5f5ed8`). Checks `0x9019f0` (`adpcmFormat.ini`): `0`/`1` resets encoder (`0x5e9850(3)`), `2` sets `(1, 1)`, `3` queries state via `0x5e98d8(3, ...)`. (Those two `int16` values sit on the stack at `s8+176`/`s8+178` and are not passed to `0x490454` in the traced block.)
- **Debug raw PCM path (`type = 10`):** pushed only when `0x422c54() == 1` (`0x5f57b4..0x5f5838`).
- **AI/AO & `webrtc_profile.ini`:** `libimp.a` is statically linked into `encoder` (no `libimp.so` in `NEEDED`); strings for `IMP_AI_EnableAec`, `IMP_AI_EnableAecRefFrame`, `IMP_AI_EnableAgc`, `IMP_AI_EnableNs`, `IMP_AI_EnableHpf`, and `IMP_AI_Set_WebrtcProfileIni_Path` are present. The loader at `0x43f030` prefers `/tmp/webrtc_profile.ini`, then `/system/param/webrtc_profile.ini`, over `/system/system/webrtc_profile.ini` (`/etc/webrtc_profile.ini`). No direct `IMP_AI_EnableAec` call site was located via simple symbol xref in the stripped disassembly; exact runtime AEC enablement remains to be checked live.

#### Full-duplex vs half-duplex gating

- **No firmware mute of downlink audio during talk-back:** `p2ptalk` (`0x987d24`) is referenced only in `P2pTalkRecive`/`P2pTalkThread` (`0x46e44c..0x46ec68`) and the siren exclusion check in `cmd=2109` (`0x42091c`). `webTalk` (`0x9885f0`) is referenced only in `0x481920..0x481fd0` and `cmd=2109`. Neither flag is checked by `AudioEncodeThreadProcess` (`0x5f5634`) or `P2pVideoNewFramebuffThread` (`0x46d0d4`).
- `AudioEncodeThreadProcess` checks `0x988630` (a broad system pause/shutdown flag referenced across 70+ functions) and `0x5f86c0()` (which returns `1` only when AI sample rate `0xc19284 == 44100 Hz`), NOT talk-back state. No AO-active or talk-active gate exists in `AudioEncodeThreadProcess`.
- Therefore **firmware allows concurrent AO playback (ch3 talk-back) and AI capture/streaming (ch1 downlink)** on the same or separate P2P slots.
- `callstatus.cgi` (`slot+8620`) is **not** read by `P2pVideoNewFramebuffThread`, `P2pAudioStream`, or `P2pTalkRecive`; it only tracks the call/busy UI flag for `0x44e34c` / `0x44eed4`.
- Half-duplex ("one-way intercom") vs full-duplex is enforced on the **client side** (see below): the stock app provides `okam_device_setting_talk_intercom_option` with the description `"Only one-way intercom, but the intercom sound is clearer"`.

#### Stock Android app observations

- **Java/Kotlin layer:** UI and P2P orchestration live inside the Flutter Dart AOT binary (`libapp.so`, stripped of Dart symbols; strings/symbol-lite evidence only). The Java bridge is `com.veepai.AppPlayerApi` (loading `libOKSMARTPLAY.so`), which exposes:
  - `createPlayer`, `setPlayerSource(..., AppPlayerSourceType, ...)`, `start`, `stop`, `pause`, `resume`.
  - `startVoice(long handle)` / `stopVoice(long handle)` (audio playback).
  - `startVoiceRecord(long handle, int recordType)` / `stopVoiceRecord(long handle)` using `AppPlayerRecordType` (`AppPlayerRecordADPCM`, `AppPlayerRecordG711`, `AppPlayerRecordPCM`).
  - `setSoundTouch(long handle, int mode)`.
- **Native P2P library (`libOKSMARTPPCS.so`):** exports both `PPPP` and `HLP2P` APIs (`HLP2P_Read`, `HLP2P_Check_Buffer`, `HLP2P_Clear_Buffer`, `CSession_Data_Read`, `CSession_Data_Write`).
- **Observed app strings:** `libapp.so` confirms the exact CGI sequence (`livestream.cgi?streamid=10&substream=`, `livestream.cgi?streamid=16&substream=0&`, `audiostream.cgi?streamid=7&`, `audiostream.cgi?streamid=1&adpcm_ver=1&`, `audiostream.cgi?streamid=16&`, `callstatus.cgi?status=`), talk handlers (`startVoice`, `stopVoice`, `stopTalkOnLongPress`, `_openAudioSession`, `_closeAudioSession`, `sys_intercom`), and no `rtsp://` live-preview URLs in `libapp.so` or the app Java classes (only `getSupportRtspTls` / `setSupportRtspTls` / `support_rtspTls` capability flags; `rtsp` hits in Java are generic ExoPlayer/AndroidX library code). Flutter snapshot strings also include `okam_device_setting_talk_intercom_option` and `"Only one-way intercom, but the intercom sound is clearer"`. Live preview and intercom in the stock app use P2P (`AppPlayerLiveSource`), not RTSP.

#### Integration stack gap & slot budget

- Current Python transport code in [session.py](../../../custom_components/okam_local/okam/session.py) demuxes and ACKs classic `PPPP` channel `1` (`d1 01`) `0xa815aa55` frames (skipping optional AI metadata trailers when `ext_flag == 0x64`) with strict bounds:
  - `MEDIA_QUEUE_MAX_FRAMES = 64` and `MEDIA_QUEUE_MAX_BYTES = 4 MiB` (drop-oldest on overflow), `MEDIA_BUFFER_MAX_BYTES = 4 MiB` (reassembly buffer and out-of-order byte cap), `MEDIA_OOO_MAX_PACKETS = 64` (out-of-order cache with 16-bit sequence wraparound; unbuffered future packets beyond the cap are left unACKed so the camera retransmits), and `MAX_MEDIA_FRAME_BYTES = 8 MiB` (with effective `32 + length + ext_len <= 4 MiB`).
  - Stale drains before CGI sends are bounded (`256` packets / `0.1 s`), and control CGIs retransmit every `0.8 s` while channel-1 media is active so `streamid=16` stop commands still complete under video load. When `capture=False`, channel-1 DRW packets are ACKed without buffering.
- [livestream.py](../../../custom_components/okam_local/okam/livestream.py) pairs with `session.py` and `commands.py` (`start_livestream` / `stop_livestream`) for on-demand no-RTSP snapshot grabs:
  - Sends `livestream.cgi?streamid=10&substream=2&` (enabling capture before sending so an immediate initial keyframe is not lost) and `livestream.cgi?streamid=16&substream=0&` on teardown only when started.
  - Skips audio frames (`6 <= frame_type < 16`) and inspects 3-byte/4-byte Annex-B NAL start codes for both H.264 (SPS `7`, PPS `8`, IDR `5`, slice `1`) and single-layer HEVC (VPS `32`, SPS `33`, PPS `34`, IDR/CRA `19..21`, TRAIL `0..1`), scoring `(has_idr, key_or_param, valid)` with `frame_type in (0x10, 0x11)` used only as a tie-breaker.
  - Caps snapshot capture at `DEFAULT_SNAPSHOT_MAX_FRAMES = 10`, `DEFAULT_SNAPSHOT_TIMEOUT = 6.0 s`, and `MAX_DECODE_INPUT_BYTES = 4 MiB`, then optionally decodes the Annex-B IDR bundle to JPEG via `ffmpeg` (`DEFAULT_FFMPEG_TIMEOUT = 5.0 s`), returning `None` cleanly if `ffmpeg` is absent or decoding fails.
  - Direct LAN PPPP channel-1 delivery (`0x00` then `0x01` frames, zero drops, clean stop) is live-verified on `BW4-Plus` `20.121.102.41` (2026-12-28; see [../cgi-reference.md](../cgi-reference.md)); live codec/`ffmpeg` decode on HA hosts, Home Assistant live-view playback, `substream` selection semantics, and audio downlink remain unverified live.
- [liveview_proxy.py](../../../custom_components/okam_local/okam/liveview_proxy.py) and [snapshot_cache.py](../../../custom_components/okam_local/okam/snapshot_cache.py) extend classic `PPPP` channel-1 capture with an experimental loopback HTTP MPEG-TS live-view proxy (`127.0.0.1:0`, Basic Auth server-lifetime token on `/stream/live.ts`, single dedicated `OkamSession` + shared `ffmpeg -c:v copy -f mpegts` muxer, `allow_start=False` snapshot reuse while streaming) and a 10 s / 5 min stale-grace snapshot cache (full bounds in [firmware-and-hardware.md](firmware-and-hardware.md)). Audio frames (`6 <= frame_type < 16`) are skipped by both snapshot and live-view video paths; audio downlink (`audiostream.cgi`) and talk-back remain unshipped.
- Remaining transport gaps:
  - `OkamSession` (`session.py`) does not yet handle channel `3` talk-back uplink.
  - `Hlp2pSession` ([hlp2p.py](../../../custom_components/okam_local/okam/hlp2p.py)) still handles control channel `0` only (`_wrap_0d` hardcodes `pkt[3:5] == 0`, and `request()` ignores `pkt[3] != 0` before `_send_ack()`). `session.py`, `livestream.py`, and `liveview_proxy.py` refuse channel-1 media capture on `HLP2P` (`transport_uid` set) until non-zero channel framing is verified.
- Because the camera supports **4 P2P slots** (`0xc2f834`, stride `8640`) and non-timeout read errors on talk/media tear down the whole slot (`P2pPopSocket`), snapshot capture, live-view proxy, and future audio streaming/intercom use a **dedicated media session** separate from the coordinator's control polling slot (4-slot budget: coordinator + dedicated media/intercom + stock app + 1 spare).

#### Latency note (downlink frame size floor)

Because `AudioEncodeThreadProcess` batches **`160 ms`** of G.711 A-law per frame (`1280` B at 8 kHz or `2560` B at 16 kHz) before pushing to the ring buffer, the **camera encoder itself introduces ~160 ms minimum packetization delay** on downlink audio (128 ms in legacy 8 kHz IMA-ADPCM mode). That is still far below typical RTSP buffering (1 to 3 s), because P2P delivers frames immediately over UDP without RTSP/TCP/HLS mux jitter buffers. End-to-end delivery options trade off latency vs complexity:
- **Custom HA WebSocket / WebAudio card (est. ~250 to 450 ms downlink, ~150 to 250 ms uplink):** lowest latency path, though `250 ms` downlink assumes immediate playout with a sub-frame (<160 ms) jitter buffer; holding one full 160 ms jitter frame puts typical downlink around `320 to 450 ms`.
- **go2rtc / WebRTC bridge (est. ~280 to 450 ms direct RTP; ~400 to 780 ms via ffmpeg pipe):** works with standard WebRTC cards, though ffmpeg adds demux/probe buffering (`120 to 330 ms`) unless input probing is minimized.
- **HA Assist pipeline:** not suitable for live two-way intercom (turn-based STT/intent/TTS rather than continuous full-duplex audio).

## Next live tests

- On a designated test camera only (user present, modest volume; never test with Siren unprompted; include a `Ctrl-C`/abort handler that closes the session with `f1 f0 00 00` and wait >4 s for auto-stop):
  1. Single dedicated session, classic `PPPP` channel 3, G.711 A-law (`flag=7`, `len=0x280`, 640 B payload, 80 ms pacing): send a short low-amplitude sine (~1 s, 12-13 frames, silence-padded final frame), verify speaker output, duration/pitch (1.0 s = 8 kHz AO, 0.5 s / 2x pitch = 16 kHz AO), and ~3 s auto-stop.
  2. Fresh session (reconnect required to clear `slot+5564`), classic `PPPP` channel 3, IMA-ADPCM (NO `flag=7`, `len=0x100`, 256 B payload, MSB-first nibbles, `+0x1c=0` on frame 0 then `+0x1c=1..N`, 64 ms pacing): send a short low-amplitude sine (~1 s, 16 frames, well below full-scale to avoid int16 wrap), verify clarity vs garbling.
  3. On a concurrent session, confirm `get_status.cgi` polls, spotlight/PTZ commands, and RTSP video stay healthy during and after talk-back (and test `Keep-App` / `ExUser` coexistence if applicable). Only test `cmd=2109&siren=1` mutual exclusion with explicit user approval, since a missed timing window will sound the siren.
  4. Test `HLP2P` channel 3 wire framing on an HLP2P unit once `PPPP` is verified.
  5. Separately test `web_get_alarm_voice.cgi?voicetype=0&` (read-only) and `cmd=2135` custom voice playback.
  6. Downlink audio capture (classic `PPPP`, dedicated media session, read-only, quiet room, no siren):
     - **Test A (`audiostream` alone):** send `audiostream.cgi?streamid=7&` alone for 3 s, ACK any `f1 d0` frames on ch1, and log whether any `0xa815aa55` media frames arrive without `livestream.cgi`.
     - **Test B (`substream=1` vs `substream=0`/`3`):** if none arrive, send `livestream.cgi?streamid=10&substream=1&` (sub-stream, lower bandwidth) alongside `audiostream.cgi?streamid=7&`; verify whether `substream=1` carries audio or requires `substream=0`/`3` (stream 0). Record a histogram of `hdr+0x04` `type` values (`0`/`16` video keyframe, `7` G.711A 8 kHz `1280` B, `12` G.711A 16 kHz `2560` B, `6` ADPCM `512` B), payload sizes, and `ts_sec`/`ts_ms` cadence (~160 ms), then decode audio to WAV and check clarity.
     - **Test C (simultaneous ch3 + ch1, quiet room):** send a brief low-amplitude ch3 uplink tone while capturing ch1 downlink to check concurrent streaming stability and firmware AEC / echo behavior.
     - **Test D (`HLP2P` raw header logging):** on an HLP2P unit, trigger `audiostream.cgi?streamid=7&` + `livestream.cgi?streamid=10&substream=1&` and capture/log raw `0x0d` packet headers (`pkt[0:14]`, including channel byte `pkt[3]`/`pkt[4]`, `pkt[5:]`, and encrypted payload framing) to map non-zero HLP2P channel wrapping.
     - Always run `audiostream.cgi?streamid=16&` + `livestream.cgi?streamid=16&substream=0&` + `f1 f0 00 00` teardown in a `finally`/SIGINT abort handler.
- Note: `set_test_audio.cgi?audioType=100` plays `/mnt/sda0/testspk.wav` (firmware analysis, unverified live); live-verified chime labels are in [../cgi-reference.md](../cgi-reference.md).

## Future implementation plan (deferred)

Saved for later; not scheduled. Order is deliberate: prove each direction live before building on it.

1. **Uplink live proof (PPPP):** G.711 A-law tone burst on channel 3 from a dedicated short-lived session (see Next live tests 1-3). Settles speaker output, AO sample rate (8 vs 16 kHz by pitch/duration), and session behaviour. IMA-ADPCM variant only after G.711 passes.
2. **Downlink live capture (PPPP):** Tests A/B above. Settles whether `audiostream.cgi?streamid=7` needs `livestream.cgi?streamid=10` alongside, which substream carries audio, and the live codec/rate (`type` 7 vs 12 vs 6).
3. **One-way playback service:** `okam_local.play_audio` domain service (media-source URL / file / TTS entity + text, later a `tone` shorthand) sending G.711 A-law bursts from a dedicated session guarded by a per-camera lock, with bounded duration, silence-padded final frame, clean `f1 f0 00 00` teardown, and keepalives on long bursts. Telephone-grade 8 kHz mono quality is the expected ceiling; set that expectation in docs. No `media_player` entity in the initial playback service (state/volume semantics would be artificial for burst playback).
4. **Intercom surface (only after 1-3 pass):** custom Lovelace card + Home Assistant WebSocket binary audio (browser mic uplink on channel 3, camera downlink from channel 1, WebAudio playout, hold-to-talk half-duplex first). Expected latency roughly 320-450 ms downlink (160 ms camera packetization floor) and 150-250 ms uplink, versus 1-3 s for the RTSP path. The go2rtc bridge is the fallback if a standard WebRTC card must be reused (roughly 280-780 ms depending on ffmpeg probing). HA Assist/conversation pipelines are not suitable for continuous intercom.
5. **HLP2P afterwards:** HLP2P channel 1/3 wire framing can be traced statically from the `10.201.120.54` firmware at any time; live proof needs that physical camera on the bench (Test D). Do not block PPPP work on it.

Slot budget reminder for all phases: the camera has 4 P2P session slots shared with the coordinator session and any stock-app session. Media/talk work must use dedicated sessions with guaranteed teardown, never the coordinator's control session.
