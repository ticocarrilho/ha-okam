# Debug logging & diagnostics

## Download pre-sanitized diagnostics (best for bug reports)

Home Assistant can export a snapshot of your camera's state, firmware fields, and integration
settings. Diagnostics redact known credential and identifier fields, including P2P keys
and WiFi names (`wifi_ssid`). Review the file before sharing.

1. Go to **Settings -> Devices & services -> O-KAM Local**.
2. Open your camera device (or click `...` on the integration entry) and choose **Download diagnostics**.
3. Attach the downloaded JSON file to your GitHub issue.

## Debug logs

To see what the integration is doing in real time (polls, command results, state values):

### Option 1: From the Home Assistant UI (easiest)

1. Go to **Settings -> Devices & services -> O-KAM Local**.
2. Click **Enable debug logging**.
3. Reproduce the issue (toggle a switch, open a stream, etc.).
4. Click **Disable debug logging** - Home Assistant automatically downloads a log file.

### Option 2: Via `configuration.yaml` (captures startup logs)

1. Add this to your `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.okam_local: debug
```

2. Restart Home Assistant.
3. Go to **Settings -> System -> Logs** and search for `okam`.

Poll summaries include the camera host and selected values such as light,
brightness, night vision, tracking, motion, siren and CPU status. Some commands
also log their results.

> **Before sharing logs or diagnostics**, remove IP addresses, MAC addresses,
> WiFi identifiers, camera IDs, passwords and tokens. Check the entire file.
