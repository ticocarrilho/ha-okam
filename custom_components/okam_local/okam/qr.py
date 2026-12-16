"""WiFi QR code payload builder for unpaired / factory-reset O-KAM cameras.

Decoded from firmware `parseQrcodeWifiInfoCjson` (ZH161.8.53.31):
- Plain JSON string (no base64/XOR wrapper), all values must be JSON strings.
- Uses the "Old App Config" shape (`type=1`, `flag=0xf`) so the firmware's
  `area` byte (offset 3986) stays 0, which completely skips the vendor cloud
  AppBind report AND the 120-second `BindTimeoutCheckPth` WiFi-wipe timer:
    BS: BSSID (12 hex chars without colons, or "" empty string)
    RS: 2.4 GHz WiFi SSID (sets type=1, flag |= 0x8)
    P:  WiFi password (flag |= 0x2)
    U:  local numeric user ID (flag |= 0x4)
"""

from __future__ import annotations

import json


def normalize_bssid(bssid: str) -> str:
    """Return 12 lowercase hex chars without separators, or empty string."""
    cleaned = bssid.strip().replace(":", "").replace("-", "").lower()
    if len(cleaned) == 12 and all(c in "0123456789abcdef" for c in cleaned):
        return cleaned
    return ""


def build_wifi_qr_payload(
    ssid: str,
    password: str,
    user_id: str,
    area: str = "",
    bssid: str = "",
) -> str:
    """Build the JSON string expected by the camera's QR WiFi scanner.

    Defaults to the cloud-free `RS` ("Old App Config") format (no `A` field) so
    the camera joins WiFi permanently without starting the 120s cloud-bind
    wipe timer. Pass a non-empty `area` only if the `S`+`A` format is needed.
    """
    if area:
        payload = {
            "BS": normalize_bssid(bssid),
            "S": ssid,
            "P": password,
            "U": str(user_id),
            "A": str(area),
        }
    else:
        payload = {
            "BS": normalize_bssid(bssid),
            "RS": ssid,
            "P": password,
            "U": str(user_id),
        }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
