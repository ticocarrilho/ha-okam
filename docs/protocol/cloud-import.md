# O-KAM / Eye4 One-Time Cloud Credential Import

Reference for the optional **1-time O-KAM login** setup path (`custom_components/okam_local/okam/cloud_import.py`).
This lets Home Assistant extract a camera's local Owner credentials once during setup so HA gets full local control while the O-KAM mobile app keeps working.

## Privacy & lifecycle

- **No vendor API keys or request signing** are required (uses the unsigned WebViewer endpoints).
- The user's O-KAM email and account password are **used once in memory and never saved**.
- After setup, Home Assistant talks **100% locally** over LAN P2P UDP and RTSP and never contacts the cloud again.
- Camera firmware (`eye4_authentication.cgi`, `0x43ce38` on `ZH161.8.53.31`) does not check `loginToken` expiry or call the cloud; local credentials remain valid until the camera is deleted and re-paired in the O-KAM app.

## Endpoints (`api-{1..5}.eye4.cn`)

All requests send header `client_version: 10.0.1`. Accounts live on exactly one regional host (`dbArea` in `1..5`).

### 1. Resolve account region & `userid`

```http
POST https://api-{1..5}.eye4.cn/user/summary
Content-Type: application/x-www-form-urlencoded

name=<email-or-username>&oemid=VSTC
```

- `404` means the account is on a different regional host; try the next `api-N`.
- `200` returns `{"userid": <int>, "dbArea": <int>, ...}`. Pin all subsequent requests to `https://api-{dbArea}.eye4.cn`.

### 2. Fetch `login_token`

```http
GET https://api-{dbArea}.eye4.cn/login/token?userid=<userid>&password=<md5hex(password)>&type=PC
```

- `200` returns `{"token": "<login_token>"}`.
- `401` means wrong password or a temporary rate-limit lockout after repeated failures. **Never retry-loop on `401`.**

### 3. Fetch device list & derive `owner_password`

```http
GET https://api-{dbArea}.eye4.cn/PC/device/show?userid=<userid>&pwd=<md5hex(password)>
```

- `200` returns a JSON list of camera records: `{uid, nickname, password, security, doubleCheck, model, version, ...}`.
- When `security` is present (hex string), derive the camera's local `owner_password`:

```python
key = MD5(f"{doubleCheck}_+Vstarcam++20200715")  # 16 raw bytes
owner_password = AES_128_CBC_decrypt(
    bytes.fromhex(security), key=key, iv=b"\x00" * 16
)  # PKCS#7 unpadded UTF-8
```

- If `security` is empty, fall back to the record's `password` field.

## Local verification (post-import)

Home Assistant matches the imported camera record against the selected LAN IP by opening a local `OkamSession` (`Owner` privilege `255`), calling `get_status.cgi`, reading `WebPwd` from `get_params.cgi` if RTSP is already enabled, or calling `enable_rtsp_onvif()` if `ExUserSwitch != 1`.
