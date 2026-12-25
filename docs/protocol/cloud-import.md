# O-KAM / Eye4 One-Time Cloud Credential Import

Reference for the optional **1-time O-KAM login** setup path (`custom_components/okam_local/okam/cloud_import.py`).
This lets Home Assistant extract a camera's local Owner credentials once during setup so HA gets full local control while the O-KAM mobile app keeps working.

## Privacy & lifecycle

- **No vendor API keys or request signing** are required (uses the unsigned WebViewer endpoints).
- The user's O-KAM email and account password are **used once in memory and never saved**.
- After setup, Home Assistant talks **100% locally** over LAN P2P UDP and RTSP and never contacts the cloud again.
- Camera firmware (`eye4_authentication.cgi`, `0x43ce38` on `ZH161.8.53.31`) does not check `loginToken` expiry or call the cloud; local credentials remain valid until the camera is deleted and re-paired in the O-KAM app.

## Endpoints (`api-{1..5}.eye4.cn`)

All requests send header `client_version: 10.0.1`. Accounts usually live on one regional host (`dbArea` in `1..5`), though the same username can be registered in multiple regions with separate `userid`s and camera lists.

### 1. Resolve all account regions & `userid`s

```http
POST https://api-{1..5}.eye4.cn/user/summary
Content-Type: application/x-www-form-urlencoded

name=<email-or-username>&oemid=VSTC
```

- All five regions are probed **concurrently** and waited on to completion (no early exit) so duplicate-username hits across regions are all collected.
- `404` or a `200` JSON object without `userid` marks the account absent on that region.
- Per-region transport/timeout/JSON errors, unexpected HTTP statuses, non-object `200` bodies, and invalid `dbArea` values are logged at debug level (without account identifiers) and skipped so probing continues across the remaining regions.
- `200` returns `{"userid": <int>, "dbArea": <int>, ...}`. `dbArea` guards: missing (`None`) or empty (`""`) falls back to the probed region index (`1..5`); booleans (`true`/`false`) and non-integer values are rejected as `invalid dbArea` (logged at debug without account identifiers and skipped as a per-region error). All valid hits are deduplicated by `(str(userid), int(dbArea))` and processed in deterministic ascending `dbArea` order (tie-broken by `str(userid)`).
- If zero hits are found: raises `OkamCloudError` (with per-region errors aggregated in area order) when no region produced a usable absent response; otherwise raises `OkamCloudUserNotFound`.

### 2. Fetch `login_token` (once per hit)

```http
GET https://api-{dbArea}.eye4.cn/login/token?userid=<userid>&password=<md5hex(password)>&type=PC
```

- Called **once** for each discovered `(userid, dbArea)` hit in ascending `dbArea` order (never retried).
- `200` returns `{"token": "<login_token>"}`.
- `401` means wrong password or a temporary rate-limit lockout after repeated failures; marks that region auth-failed and continues to the next hit. **Never retry-loop on `401`.**
- Transport errors, `404`, non-`200` statuses, and missing tokens mark that region failed and continue to the next hit.

### 3. Fetch device list & derive `owner_password` (once per token-ok hit)

```http
GET https://api-{dbArea}.eye4.cn/PC/device/show?userid=<userid>&pwd=<md5hex(password)>
```

- Called **once** for each hit whose `/login/token` succeeded.
- `401` marks that region auth-failed and continues; transport errors, non-`200` statuses, or non-list JSON bodies mark that region failed and continue.
- `200` returns a JSON list of camera records: `{uid, nickname, password, security, doubleCheck, model, version, ...}` (at debug level, only the sorted JSON field names present across returned records are logged—never field values). A region returning `200` with an empty list counts as a successful region.
- Records from successful regions are aggregated (each keeping its own `user_id` and `login_token`) and deduplicated by `(uid.strip(), user_id)`, keeping the first occurrence (lowest `dbArea`).
- **Outcome rules:**
  - If at least one region succeeds, return the aggregated records and silently ignore failures from other hits (debug logs only, never logging account or password).
  - If zero regions succeed and any hit failed authentication (`401`), raise `OkamCloudAuthError` (token `401` message takes precedence over device-list `401`).
  - If zero regions succeed and all hits failed transport/HTTP/device-list errors, raise `OkamCloudError` with aggregated per-region failures.
- When `security` is present (hex string), derive the camera's local `owner_password`:

```python
key = MD5(f"{doubleCheck}_+Vstarcam++20200715")  # 16 raw bytes
owner_password = AES_128_CBC_decrypt(
    bytes.fromhex(security), key=key, iv=b"\x00" * 16
)  # PKCS#7 unpadded UTF-8
```

- If `security` is empty (or fails hex/AES/UTF-8 decryption), fall back to the record's `password` field; records with no usable `owner_password` or empty `uid` are skipped.

### Response & error semantics

| Step | Response / condition | Per-region handling | Aggregate outcome (`fetch_cloud_cameras`) |
|---|---|---|---|
| 1. `/user/summary` | `200` JSON dict with `userid` + valid `dbArea` (or missing/`""` `dbArea` -> probed `area`) | Collects `(str(userid), int(dbArea))` hit | Deduped and sorted ascending by `(dbArea, userid)` |
| 1. `/user/summary` | `404` or `200` JSON dict without `userid` | Marks account absent (`saw_absent=True`) | If 0 hits across all 5 regions -> `OkamCloudUserNotFound` |
| 1. `/user/summary` | Transport/timeout/JSON error, non-`200` (other than `404`), non-dict `200`, or boolean/non-int `dbArea` | Logged at debug (no account IDs), skipped | If 0 hits and no region reported absent -> `OkamCloudError` (area-ordered errors) |
| 2. `/login/token` | `200` JSON dict with non-empty `token` | Proceeds to `/PC/device/show` for this hit | — |
| 2. `/login/token` | `401` | Marks `token_auth_error=True`, never retried, continues | Ignored if `>=1` other region succeeds; if 0 succeed -> `OkamCloudAuthError` (takes precedence over device-list `401`) |
| 2. `/login/token` | **`404`**, other non-`200`, transport/timeout/JSON error, non-dict, or missing `token` | Logged at debug, recorded in `region_errors`, continues (does **not** raise `OkamCloudUserNotFound`) | Ignored if `>=1` other region succeeds; if 0 succeed and no `401` -> `OkamCloudError` |
| 3. `/PC/device/show` | `200` JSON list (including empty `[]`) | Marks `succeeded=True`, appends records deduped by `(uid.strip(), user_id)` (lowest `dbArea` wins) | Returns aggregated records (ignoring any failed hits) |
| 3. `/PC/device/show` | `401` | Marks `device_auth_error=True`, continues | Ignored if `>=1` other region succeeds; if 0 succeed (and no token `401`) -> `OkamCloudAuthError` |
| 3. `/PC/device/show` | Transport/timeout/JSON error, non-`200` (other than `401`), or non-list body | Logged at debug, recorded in `region_errors`, continues | Ignored if `>=1` other region succeeds; if 0 succeed and no `401` -> `OkamCloudError` |

## Local verification (post-import)

- **Single-camera import (`keep_app_cloud`):** Home Assistant matches the imported camera record against the selected LAN IP by opening a local `OkamSession` (`Owner` privilege `255`), calling `get_status.cgi`, and reading `WebPwd` from `get_params.cgi`. If `ExUserSwitch != 1`, it calls `enable_rtsp_onvif()` (using the optional RTSP password input, else detected `WebPwd`, else `888888`); if `ExUserSwitch == 1`, it preserves the camera's existing `WebPwd`.
- **Bulk account import (`cloud_login` / `cloud_match_progress` / `cloud_select`):** Matching is strictly **read-only** first across LAN discovery (`PPPP` + `HLP2P`), any user-entered subnet, and—when non-ignored configured cameras already exist—up to 3 `/24` subnets derived from those entries (ranked by unique plausible IPv4 host count descending with ascending numeric tie-break, skipping Home Assistant's primary `/24` and any duplicate user-entered `/24`, and scanned concurrently with a 1.5 s cap; zero-entry first imports perform no learned-subnet scan). Identity merges follow first-seen precedence (LAN broadcast -> user-entered subnet -> ranked learned subnets). Home Assistant prioritizes direct `HLP2P` `transport_uid` matches (probing `HLP2P` unicast if missing) and falls back to read-only `get_status.cgi` + `get_params.cgi` checks across unclaimed account records for remaining hosts, never calling `enable_rtsp_onvif()` or any `set_*` CGI until the user confirms the checklist. Client-side matching efficiency guards (implementation behavior; multi-camera `PPPP` probe reuse is not yet live-verified): dynamic claimed-UID pruning skips already-claimed records across concurrent hosts, transport-unreachable errors (never auth rejections) cache dead transports per host, `HLP2P` uses per-candidate authenticated sessions, and `PPPP` reuses one unauthenticated probe session per host with deferred `eye4_authentication.cgi` on match (falling back to dedicated authenticated sessions on `result=-2`). Authentication (`get_status.cgi` `result=0`) remains ground truth. After confirmation, only selected cameras with `ExUserSwitch != 1` call `enable_rtsp_onvif()` (using the optional RTSP override, else detected `WebPwd`, else `888888`); cameras with `ExUserSwitch == 1` preserve their existing `WebPwd`. Staged cloud credentials are cleared from flow memory when the flow finishes, fails, or cancels.
