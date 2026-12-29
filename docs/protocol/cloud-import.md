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
- `200` returns a JSON list of camera records: `{uid, nickname, password, security, doubleCheck, model, version, ...}` (at debug level, only the sorted JSON field names present across returned records are logged - never field values). A region returning `200` with an empty list counts as a successful region.
- Records from successful regions are aggregated (each keeping its own `user_id` and `login_token`) and deduplicated by `(uid.strip(), user_id)`, keeping the first occurrence (lowest `dbArea`).
- **Outcome rules:**
  - If at least one region succeeds, return the aggregated records and silently ignore failures from other hits (debug logs only, never logging account or password).
  - If zero regions succeed and any hit failed authentication (`401`), raise `OkamCloudAuthError` (token `401` message takes precedence over device-list `401`).
  - If zero regions succeed and all hits failed transport/HTTP/device-list errors, raise `OkamCloudError` with aggregated per-region failures.
- When `securityPwd` or `security` is present (hex string), derive the camera's local `owner_password`:

```python
key = MD5(f"{doubleCheck}_+Vstarcam++20200715")  # 16 raw bytes (or userid fallback)
owner_password = AES_128_CBC_decrypt(
    bytes.fromhex(security), key=key, iv=b"\x00" * 16
)  # PKCS#7 unpadded UTF-8 (same transform for securityPwd)
```

- Ordered deduplicated candidate extraction (`CloudCameraRecord.candidate_passwords()`, with `owner_password` set to the first candidate for backward compatibility; never logged):
  1. `securityPwd` decrypted with `doubleCheck`, then `userid` (when different), preferring alphanumeric (`^[A-Za-z0-9]+$`) results.
  2. `security` decrypted with `doubleCheck`, then `userid` (when different), preferring alphanumeric results.
  3. Raw `password` when non-empty and not `"888888"`.
  4. Any printable ASCII non-alphanumeric decrypted fallbacks (length `<= 64`).
  5. `"888888"` when `password == "888888"` or when no other candidate exists (records with empty `uid` are still skipped; records with empty `security` and `password` are no longer dropped).
  - The legacy `encryptionPwd` / `deviceKey` (`decryptOld`) stage seen in the stock app is explicitly deferred pending exact key-input derivation confirmation.

### 4. Unauthenticated transport classification (`vuid.eye4.cn` + `getInitstring`)

> **Status:** Implementation behavior; **pending live BW4 verification** (not promoted to `cgi-reference.md`). Whether all `DAS-` clusters share identical `HLP2P` UDP `65530` wire framing and encryption beyond the live-verified `10.201.120.54` unit is also unresolved / unverified live.

After `/PC/device/show` succeeds and records are aggregated, `fetch_cloud_cameras()` enriches records using two unauthenticated Eye4 endpoints (no account password or token is sent; all failures are non-fatal and fall back to existing discovery behavior / default key `vstarcam2019`):

1. **Virtual UID resolution** (only when `uid` matches `^[A-Za-z]+\d{7,}.*[A-Za-z]$`):
   ```http
   GET https://vuid.eye4.cn?vuid=<uid>
   Accept: application/json
   ```
   Reads `{"uid": "<transport_uid>"}` when `200` and valid; otherwise keeps the original `uid`.
2. **Initstring transport classification** (using the first 4 characters `prefix4` of the resolved UID, which must be alphanumeric):
   ```http
   POST https://authentication.eye4.cn/getInitstring
   Content-Type: application/json; charset=utf-8
   Accept: application/json

   {"uid":["<prefix4>"]}
   ```
   Expects a JSON list `[initstring, ...]`. `classify_initstring()` inspects only the format/suffix (never logging the full UID, raw initstring, or encoded IPs):
   - Starts with `DAS-` -> `hlp2p` (stores `transport_uid` when it matches the `HLP2P` UID pattern; leaves `p2p_key` empty; genericity across all `DAS-` clusters beyond the tested `10.201.120.54` build is unverified live).
   - `<uppercase_alpha_prefix>:<key>` (non-URL, at least 8 uppercase ASCII letters before the last `:`, ASCII key matching `[A-Za-z0-9._-]{1,64}` with at least one letter) -> `cs2` (stores the suffix after the last `:` as `p2p_key`; leaves `transport_uid` empty).
   - Contains `-$$` -> `ilnk` (leaves both fields empty).
   - Empty, malformed, HTTP error, timeout, or unrecognized -> `unknown` (leaves both fields empty; session/discovery defaults to `vstarcam2019`).

Enrichment is bounded within one `fetch_cloud_cameras()` call:

- Both `getInitstring` (by `prefix4`) and `vuid.eye4.cn` (by raw virtual UID) use single-flight deduplication and per-fetch caching across concurrent workers; transport/timeout/parse failures (`OkamCloudError`) mark the host dead rather than caching a negative result.
- Per-request timeout for both `vuid.eye4.cn` and `authentication.eye4.cn` is capped at `min(timeout, 3.0)` seconds (region summary, token, and device-list calls keep the caller's `timeout`).
- Concurrency is capped at `max_workers=4` with a shared wall-clock budget (default `7.0` seconds from enrichment start, configurable via `enrichment_budget`). On expiry, unfinished records keep defaults (`p2p_key=""` / `transport_uid=""`) and the executor shuts down without waiting (`wait=False, cancel_futures=True`).
- The first transport/timeout/parse failure (`OkamCloudError`) for an enrichment host (`vuid.eye4.cn` or `authentication.eye4.cn`) marks that host dead for the remainder of that fetch so subsequent calls to it are skipped immediately (debug log only).

The manual single-IP setup step (`async_step_manual`) also accepts an optional `device_uid` field; when a single IP (not a subnet) and a non-blank valid-length `device_uid` are supplied, it calls `resolve_cloud_transport(device_uid, timeout=min(3.0, ...))` non-fatally before probing. Blank UIDs, subnet entries, and invalid/failed lookups make no blocking change to the offline manual path.

Debug logs emit only `prefix4`, transport class, and CS2 key name (never full UIDs, encoded server lists, or IP addresses). Non-default CS2 `p2p_key` values are persisted as non-secret cluster key names in config entry data (`p2p_key`); absent `p2p_key` defaults to `vstarcam2019`.

### Response & error semantics

| Step | Response / condition | Per-region handling | Aggregate outcome (`fetch_cloud_cameras`) |
|---|---|---|---|
| 1. `/user/summary` | `200` JSON dict with `userid` + valid `dbArea` (or missing/`""` `dbArea` -> probed `area`) | Collects `(str(userid), int(dbArea))` hit | Deduped and sorted ascending by `(dbArea, userid)` |
| 1. `/user/summary` | `404` or `200` JSON dict without `userid` | Marks account absent (`saw_absent=True`) | If 0 hits across all 5 regions -> `OkamCloudUserNotFound` |
| 1. `/user/summary` | Transport/timeout/JSON error, non-`200` (other than `404`), non-dict `200`, or boolean/non-int `dbArea` | Logged at debug (no account IDs), skipped | If 0 hits and no region reported absent -> `OkamCloudError` (area-ordered errors) |
| 2. `/login/token` | `200` JSON dict with non-empty `token` | Proceeds to `/PC/device/show` for this hit |  -  |
| 2. `/login/token` | `401` | Marks `token_auth_error=True`, never retried, continues | Ignored if `>=1` other region succeeds; if 0 succeed -> `OkamCloudAuthError` (takes precedence over device-list `401`) |
| 2. `/login/token` | **`404`**, other non-`200`, transport/timeout/JSON error, non-dict, or missing `token` | Logged at debug, recorded in `region_errors`, continues (does **not** raise `OkamCloudUserNotFound`) | Ignored if `>=1` other region succeeds; if 0 succeed and no `401` -> `OkamCloudError` |
| 3. `/PC/device/show` | `200` JSON list (including empty `[]`) | Marks `succeeded=True`, appends records deduped by `(uid.strip(), user_id)` (lowest `dbArea` wins) | Returns aggregated records (enriched via step 4, ignoring any failed hits) |
| 3. `/PC/device/show` | `401` | Marks `device_auth_error=True`, continues | Ignored if `>=1` other region succeeds; if 0 succeed (and no token `401`) -> `OkamCloudAuthError` |
| 3. `/PC/device/show` | Transport/timeout/JSON error, non-`200` (other than `401`), or non-list body | Logged at debug, recorded in `region_errors`, continues | Ignored if `>=1` other region succeeds; if 0 succeed and no `401` -> `OkamCloudError` |
| 4. `vuid.eye4.cn` + `getInitstring` | Transport/timeout/parse error (`OkamCloudError`), non-`200`, malformed/unrecognized payload, or `7.0` s budget expiry | Non-fatal; `3.0` s/req cap, dead-host skip on `OkamCloudError` (not cached), single-flight cache for HTTP responses | Never fails `fetch_cloud_cameras`; unfinished or unrecognized records keep `p2p_key=""` and `transport_uid=""` |

## Local verification (post-import)

### Camera identity checks

These are integration safeguards. Authentication confirms that credentials work.
It cannot identify a camera on its own. Check both status identifiers and the
LAN transport UID against the entire account, including already claimed records.
An identifier attributable to another record vetoes the match even when a
different field agrees. An exact transport match can identify a camera with
missing status IDs. Legacy models can report different, nonempty device IDs
that belong to no competing record.

Bulk discovery reads credentials and status without changing the camera. Before
saving or unlocking a selected camera, compare the complete set of nonempty
status IDs with the staged set, ignoring order and duplicates. A change or
disappearance cancels the import. If both sets are empty, require a matching
transport UID confirmed again on the LAN. Single-camera setup uses the same
evidence requirement before enabling streaming. An account with one camera
gets no exception. With no evidence, keep the probe read-only and skip automatic
entry creation. Check the camera address and retry discovery or use manual IP
setup. Re-pairing requires each stored identity field to agree with its own
counterpart. Only a legacy entry with no stable identifiers can match by host
alone. Save and verify the credentials before reactivating a disabled entry.

- **Single-camera import (`keep_app_cloud`):** Home Assistant matches the imported camera record against the selected LAN IP. When a LAN `PPPP` cluster key is already known and no `HLP2P` `transport_uid` is known, it tries `PPPP` first immediately (avoiding `HLP2P` probe delay on short-wake battery cameras), then falls back to `HLP2P` (LAN unicast `probe_hlp2p`, then any cloud-resolved `transport_uid`) only if `PPPP` fails. Otherwise it prioritizes records matching any discovered `HLP2P` `transport_uid` (checking both `uid` and cloud-resolved `transport_uid`), tries cloud-resolved `transport_uid` if no LAN `HLP2P` reply was seen, and falls back to `PPPP`. Both `PPPP` paths reuse one unauthenticated `PPPP` probe session (seeded from the latched host `p2p_key` or the first candidate's cloud `p2p_key`; implementation behavior, unverified live) with deferred `eye4_authentication.cgi` on match, reopening once on mid-session drop/timeout to retry the current candidate and switching to dedicated authenticated sessions on `result=-2` (preserving the resolved `p2p_key` and continuing iteration across remaining candidates/passwords). For each candidate record, it tries `candidate_passwords()` in order, stores the winning password, and syncs the resolved `transport_uid` or `p2p_key` back to flow discovery state. It accepts parsed `get_status.cgi` `result` values of `"0"` or `"ok"` (case-insensitive, trimmed; rejecting negative/error/missing values  -  `get_status.cgi` `result= 0;` + `var result="ok";`, `security` + `doubleCheck` candidate auth, and `eye4_authentication.cgi` were live-verified on `BW4-Plus` `20.121.102.41` on 2026-12-28; see [`cgi-reference.md`](cgi-reference.md)) and reads `WebPwd` from `get_params.cgi`. After identity confirmation, if `ExUserSwitch != 1` and `support_Plaintext_Pwd != 0`, it calls `enable_rtsp_onvif()` (using the optional RTSP password input, else detected `WebPwd`, else `888888`); otherwise it preserves the camera's existing `WebPwd` (or skips the unsupported unlock writes).
- **Bulk account import (`cloud_login` / `cloud_match_progress` / `cloud_select`):** Matching is strictly **read-only** first across LAN discovery (`PPPP` + `HLP2P`), any user-entered subnet, and - when non-ignored configured cameras already exist - up to 3 `/24` subnets derived from those entries (ranked by unique plausible IPv4 host count descending with ascending numeric tie-break, skipping Home Assistant's primary `/24` and any duplicate user-entered `/24`, and scanned concurrently with a 1.5 s cap; zero-entry first imports perform no learned-subnet scan). Identity merges follow first-seen precedence (LAN broadcast -> user-entered subnet -> ranked learned subnets). Home Assistant skips the pass-1 unicast `HLP2P` probe for hosts that already have a latched `PPPP` key and no `HLP2P` `transport_uid` (falling back to unicast `HLP2P` once in pass 2 only if `PPPP` fails, e.g., after DHCP IP reuse); otherwise it prioritizes direct `HLP2P` `transport_uid` matches (matching either `uid` or cloud-resolved `transport_uid`, probing `HLP2P` unicast if missing) and falls back to read-only `get_status.cgi` + `get_params.cgi` checks across unclaimed account records for remaining hosts, never calling `enable_rtsp_onvif()` or any `set_*` CGI until the user confirms the checklist. Client-side matching efficiency guards (implementation behavior; `PPPP` probe-session reuse is not yet live-verified): dynamic claimed-UID pruning skips already-claimed records across concurrent hosts, transport-unreachable errors (never auth rejections) cache dead transports per host, `HLP2P` uses per-candidate authenticated sessions, and `PPPP` reuses one unauthenticated probe session per host (seeded from the latched host `p2p_key` or the first candidate's cloud `p2p_key` when absent) with deferred `eye4_authentication.cgi` on match, reopening once on mid-session drop/timeout to retry the current candidate and switching to dedicated authenticated sessions on `result=-2` (preserving any discovered host `p2p_key` and continuing iteration across remaining candidates/passwords on auth rejections). Each `(cam, transport)` tuple tries `candidate_passwords()` in order (auth rejections continue on the same session; `result=-2` triggers dedicated fallback) and stores the winning password in the staged match. Authentication (`get_status.cgi` `result` `"0"` or `"ok"`, rejecting negative/error/missing values  -  live-verified on `BW4-Plus` `20.121.102.41` on 2026-12-28; see [`cgi-reference.md`](cgi-reference.md)) is required alongside the identity checks above. After confirmation, only selected cameras with `ExUserSwitch != 1` and `support_Plaintext_Pwd != 0` call `enable_rtsp_onvif()` (using the optional RTSP override, else detected `WebPwd`, else `888888`); otherwise existing `WebPwd` is preserved (or unsupported unlock writes are skipped). Staged cloud credentials are cleared from flow memory when the flow finishes, fails, or cancels.
