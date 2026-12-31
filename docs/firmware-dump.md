# Dump your camera firmware (backup for your own camera)

**Developer guide:** You do not need this to set up or use your camera in Home Assistant. Use these tools only if you want a personal firmware backup for research.

> **Personal backup and interoperability only:** Dumps contain proprietary vendor firmware
> (copyrighted, do not redistribute) and local secrets (WiFi credentials and tokens in
> `/system/param/`). This repository does not distribute or accept firmware dumps.

## Why

- Keep a personal backup of your own camera.
- Restore or reference it later if settings change.
- Identify the exact build your camera runs.
- Inspect your own device locally for interoperability or troubleshooting.

## Safety

- For your own camera only.
- Read-only steps; camera settings stay untouched.
- Telnet is temporary. On tested cameras it clears on reboot.
- Always switch telnet off after use and verify port `23` is closed.
- Slow over LAN (10 to 30 minutes); do not interrupt mid-transfer.
- Never share, upload, or attach a dump to issues (contains proprietary firmware and `/system/param/` secrets).

## How

### 1. Enable telnet

Camera CGIs run over the encrypted P2P channel, not HTTP port `80`.

1. In Home Assistant, turn on `Telnet (developer)` under **Diagnostic** (disabled by default; requires **Owner** access).
2. Or send `trans_cmd_string.cgi?cmd=2101&command=1&` through the integration's Owner-authenticated P2P path.

### 2. Telnet in

1. Connect to `<camera-ip>` on port `23`.
2. Log in with username `vstarcam2017` and password `20170912` (vendor login; opens a root shell).
3. List the flash partitions (`mtd` layout varies by model):

```text
cat /proc/mtd
```

4. Save that output with your backup.

### 3. Dump each partition in chunks

Telnet stalls on large writes, so keep each command at or below `512KB` (`bs=32768` x `count=8` = `262144` bytes).

1. Run the first chunk for a partition (example for `mtd6`):

```text
dd if=/dev/mtd6 bs=32768 skip=0 count=8 2>/dev/null | base64
```

2. Increase `skip` by `8` for each next chunk (`skip=0`, `skip=8`, `skip=16`, ...).
3. Save each chunk output to its own text file until `dd` returns no more data.
4. Decode each chunk locally:

```text
base64 -d chunk.txt > chunk.bin
```

5. Join the chunk `.bin` files in order into one partition `.bin` file.
6. Repeat steps 1 to 5 for every partition listed in `/proc/mtd`.

### 4. Verify with checksums

1. On the camera, compute checksums for the `mtd` partitions:

```text
md5sum /dev/mtd[0-9]
```

2. Save that output with your backup.
3. Run `md5sum` on each joined `.bin` file on your computer.
4. Confirm each local checksum matches the camera output.
5. If a checksum does not match, re-dump that partition.

### 5. Local inspection for interoperability (optional)

1. Skip this step if you only need a backup.
2. For personal interoperability inspection on your own computer, unpack the system partition `.bin` with `unsquashfs`.
3. Keep all extracted files private on your own computer.

### 6. Always disable telnet

1. In Home Assistant, turn `Telnet (developer)` OFF under **Diagnostic**.
2. Or send `trans_cmd_string.cgi?cmd=2101&command=2&` through the integration's Owner-authenticated P2P path.
3. Verify port `23` refuses connections:

```text
nc -zv <camera-ip> 23
```

4. If port `23` still answers, turn telnet off again or reboot the camera (on tested firmwares reboot clears telnet), then re-run `nc -zv <camera-ip> 23`.

## Keep your dump

- Store your dump privately on your own computer.
- Never post it publicly or attach it to issues.
- Never upload or share it.
- If you open a support issue, state only your model and firmware version.
