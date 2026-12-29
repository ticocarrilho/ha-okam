# Provisioning, Wi-Fi & auth

## Status

Partially open. `set_wifi.cgi` `authtype=4` (WPA2-PSK AES) association with explicit integer keys (`ZH161.8.53.31`, 2026-12-23), multi-camera WiFi join via one cloud-free `"RS"` QR payload / `"U"` (2026-12-24), and single-camera `f1 41` PPPP discovery reply format/stability across reboot + routed unicast (`ZH161.8.53.31`, 2026-12-24) are live-verified in [../cgi-reference.md](../cgi-reference.md). PPPP fingerprint cross-device uniqueness/cloud-UID relation, PPPP unauthenticated probe-session reuse during cloud matching, AP/BLE cloud-free behavior, same-subnet HA auto-rediscovery end-to-end, open-network reconnect, `authtype=2/3/5`, `enable=0`, and static auth notes remain unverified live where noted.

## Open question

- Are the `f1 41` PPPP fingerprint bytes (`plain[8:]`) unique across two or more distinct physical PPPP cameras, and do they have any relationship to the vendor cloud UID?
- Does reusing one unauthenticated `PPPP` session across multiple candidate `get_status.cgi` probes (deferring `eye4_authentication.cgi` until match, reopening once on mid-session drop, with dedicated-session fallback on `result=-2`) behave reliably live during cloud matching (single and bulk)?
- Does AP-mode or BLE provisioning leave the `AppBind` gate at `area=0` (cloud-free) like QR `"RS"`?
- How do same-subnet HA auto-rediscovery end-to-end, `set_wifi.cgi` `authtype=2/3/5`, open-network reconnect, and `enable=0` behave live?

## Observations / what was tried

### Multi-camera cloud-free QR payload reuse (verified)

- Showing one cloud-free `"RS"` QR payload (reusing the same `"U"` value) to multiple cameras connected each camera to WiFi without the app (owner live test, 2026-12-24); end-to-end Home Assistant multi-camera QR pairing sessions remain experimental. See [../cgi-reference.md](../cgi-reference.md).

### AP-mode & BLE provisioning (alternatives to QR)

- **AP mode (`IPC-<serial>`, `192.168.168.1/24`)**: Firmware analysis confirms `hostapd` on `ap0` +
  `udhcpd` (pool `192.168.168.2-100`), AP web/CGI server on **port 81** (`0x5358a4`), and
  `set_apwifi.cgi` (`0x43c220`) accepting `apwifi_ssid`, `apwifi_key`, `apwifi_encrypt`,
  `apwifi_ipaddr`, `apwifi_mask`, `apwifi_startip`, `apwifi_endip`. Whether AP-mode onboarding
  leaves the `AppBind` gate (`0xbfa854`) at `area=0` (cloud-free) is still unverified; needs live
  or PCAP verification.
- **BLE provisioning (`nimbleapp.c`, `bleConfigStart` @ `0x4ad494`, GATT write @ `0x592e24`)**:
  Advertises `IPC-<UID>`. Length-prefixed 2-byte-magic write protocol (`0xF0 0xF0` handshake,
  `0xF0 0xF1` continuation chunk, `0xAA 0xAA` total-size marker, `0xFF` end-of-transfer; 136-byte
  reassembly buffer). Requires factory password `888888`. Payload carries an `Area` field; not
  yet verified whether `Area=0` stays cloud-free like QR `"RS"`.

### Auth internals (firmware analysis, `ZH161.8.53.31`, awaiting live confirmation where noted)

- **`GetUserPri` (`0x4806a0`)**: compares `loginpas` against `OwnerPwd` (`sysparam+0xc4fcfa`) ->
  returns `255` (Owner). Only if that fails, AND `DualAuthentication == 2` (`sysparam+0xf8e`), AND
  `userId` is empty, compares against `ExPwd` (`sysparam+0xc4fd3a`) -> returns `254` (ExUser).
- **`user1`/`user2`/`user3` are dead for P2P auth**: `set_users.cgi` (`0x437380`) stores them, but
  `GetUserPri` never compares against them. Also, once `DualAuthentication == 2`, `set_users.cgi`
  rejects changes (`"Set unavailablily because of double verify"`).
  Caveat: `user3`/`pwd3` are dead only in the `GetUserPri` auth comparison; they are still live in `set_users.cgi` password rotation during adoption (`adopt.py` sends `user3`/`pwd3` to rotate the owner password).
- **`eye4_authentication.cgi` (`0x43ce38`) never expires `loginToken`**: it only checks that
  `loginAccount` and `loginToken` are non-empty, then calls `P2pCheckAuth` (`0x458e08`). It does
  NOT read `/system/param/token.ini`, check expiry, or contact the cloud. Implication: once
  `owner_password` + `user_id` are imported, local control works indefinitely with any non-empty
  `loginToken`.

Cloud credential import is documented in [../cloud-import.md](../cloud-import.md).

### Change Wi-Fi (`set_wifi.cgi`) analyzed params (implemented; association live-verified, open sub-items below)

`set_wifi.cgi` (`0x437a78`) + `wifi_scan.cgi` + `get_wifi_scan_result.cgi` are implemented in the
integration's guided **Configure -> Change WiFi network** flow (owner mode, Wi-Fi cameras only),
awaiting full same-subnet live verification.

Static disassembly of `CgiSetWifi` (`0x437a78`, `ZH161.8.53.31`) shows:

- **Query keys read (in order):** `poweronen`, `enable`, `wps_enable`, `wps_pin` (unused), `ssid`
  (max 64 bytes -> `0xc50084`), `wpa_psk` (max 64 bytes -> `0xc500c4`; rejects length `1..7` with
  `-1`, allows empty string `""` or `>= 8`), `key1`..`key4` (only `key1` non-empty copies to
  `0xc500c4`), `mode`, `channel`, `encrypt`, `authtype`, `keyformat`, `defkey`, `key1_bits`..
  `key4_bits` (unused).
- **Stack-variable reuse quirk:** `CgiSetWifi` initializes one local int (`28($fp)`) to `0` and
  reuses it for every `get_int_param` (`0x432da4`) call. Because `0x432da4` leaves `*out` unchanged
  when a key is missing, omitting an int key silently copies the **previous** int key's value
  (for example, omitting `wps_enable`/`mode`/`channel`/`encrypt` after `enable=1` writes `1` into
  them). Callers should send every stored int key explicitly:
  `poweronen=0`, `enable=1`, `wps_enable=0`, `ssid`, `wpa_psk`, `mode=0`, `channel=0`,
  `encrypt=0`, `authtype`, `keyformat=0`, `defkey=0`.
- **Reconnect trigger (`0x438004`):** after sending the CGI ack and saving via `NetWorkSave`
  (`0x53541c`), firmware calls `WpaConnectStart(0)` (`0x4dbb8c`) only when `enable == 1`,
  `ssid[0] != 0`, and `strlen(wpa_psk) >= 8`. For open networks (`wpa_psk=""`), config is saved to
  `network.ini`, but `WpaConnectStart(0)` is skipped (needs live test).
- **`authtype` enum (`0x519130`, jump table `0x7798d0`, `MT7601USTA.dat` writer):**
  `0`=OPEN/NONE, `1`=WEPAUTO/WEP, `2`=WPAPSK/AES, `3`=WPAPSK/TKIP, `4`=WPA2PSK/AES (branches to
  `0x519a7c -> 0x5193fc` which writes `EncrypType=AES` and falls through to `WPAPSK=%s`),
  `5`=WPA2PSK/TKIP + `WPAPSK=%s`, `>=6`=OPEN/NONE. Meanwhile the `nl80211` `/tmp/wpa_supplicant.conf`
  writer (`0x51e9e4`) writes only `ssid` and `psk`, ignoring `authtype`.
  Discrepancy noted: earlier notes warned `authtype=4` wrote no PSK, whereas `0x519a7c ->
  0x5193fc` does fall through to `WPAPSK=%s` in `ZH161.8.53.31` (same jump-table structure in
  `10.201.120.54`). The integration mirrors the firmware scan semantics: scan `4` (AES) is sent
  as `authtype=4` and scan `5` (TKIP present) as `authtype=5`; unknown/manual WPA2 defaults to
  `4` (AES). `authtype=4` (WPA2-PSK AES) association was live-confirmed on `ZH161.8.53.31`
  (2026-12-23: target router DHCP lease, voice prompt, and reachable ICMP/TCP; see
  [../cgi-reference.md](../cgi-reference.md)), while cross-subnet PPPP rediscovery received no
  reply (likely inter-subnet NAT/firewall or UDP `32108` filtering; see below). Still pending live: same-subnet end-to-end HA auto-rediscovery,
  `authtype=2/3/5`, open-network reconnect, and `enable=0`. Sending `5` (TKIP) to an AES-only AP is
  expected to fail association on `mt7601Usta.ko` cameras.
- **`ap_security` scan parser (`0x51f750`):** `0`=`WEP-NONE`, `1`=`WPA-PSK WEP`,
  `2`=`WPA-PSK AES`, `3`=`WPA-PSK TKIP`, `4`=`WPA2-PSK AES` (when `WPA2` + `CCMP` and no `TKIP`),
  `5`=`WPA2-PSK TKIP` (whenever `WPA2` + `TKIP`, even alongside `CCMP`).
- **Rediscovery limit (`Hlp2pSession` & `get_status.cgi`):** `Hlp2pSession` dials `creds.host:65530`
  directly (no cloud/gateway UID lookup) and `get_status.cgi` emits no `ip` or `ipaddr` key on
  `ZH161`, so automatic post-change rediscovery is limited to old IP, LAN broadcast, HA's primary
  `/24` subnet, and any `/24` target subnet the user declares before confirming. Declared-subnet
  handling normalizes CIDR (up to `/24`), wildcard (`x.x.x.*`), bare IPv4 hosts (normalized to
  their `/24` network), and three-octet prefixes (with or without a trailing dot) to canonical
  `/24` CIDR. If rediscovery times out, the manual recovery step checks an exact IPv4 directly
  first (without scanning) or normalizes subnet forms and reuses `discover_subnet` +
  `get_status.cgi` verification without resending `set_wifi.cgi`.
- **`get_params.cgi` readback keys (`0x429710`..`0x4299d8`):** `wifi_enable`, `wifi_ssid`,
  `wifi_mode`, `wifi_encrypt`, `wifi_authtype`, `wifi_defkey`, `wifi_keyformat`,
  `wifi_key1`..`wifi_key4` (empty), `wifi_key1_bits`..`wifi_key4_bits` (`0`). No `var ip=` or
  `ipaddr` key is emitted by `get_status.cgi`.
- **`enable=0` behavior (`0x437bb4`..`0x437be4`, unverified live):**
  - Does **not** touch `eth0`, `ipaddr`, `gateway`, or `dhcp` (all wired config lives in
    `set_network.cgi` @ `0x43a174`), and does not require `ssid`.
  - Zeroes the PSK buffer at `0xc500c4` (`memset(0xc500c4, 0, strlen(0xc500c4))`; offset `+0x40`
    after `ssid` at `0xc50084`) and persists `enable=0` to `/system/param/network.ini`
    (`NetWorkSave` @ `0x53541c`). Re-enabling requires supplying full `ssid` + `wpa_psk`.
  - Does not `killall wpa_supplicant` immediately, so a reboot (`reboot.cgi`) is likely needed
    after `set_wifi.cgi?enable=0&` to stop an already-running Wi-Fi reconnect loop.

Caveats: password typos, picking a 5 GHz SSID on a 2.4 GHz-only camera, or switching to a different
VLAN unreachable from Home Assistant will drop the camera offline until a physical reset.

### Cross-subnet PPPP behavior after Change WiFi (`ZH161.8.53.31`)

A `ZH161.8.53.31` PPPP test camera moved via Change WiFi onto a separate `/24` subnet (1 router
hop away from the probing host) became unreachable over PPPP from the original subnet while
remaining reachable over ICMP and TCP. Static analysis and read-only live probes separate the
transport facts cleanly:

**Static analysis (`ZH161.8.53.31` firmware):**

- **No source-IP or subnet lock in PPPP discovery/accept:**
  - `cs2p2p_setup_listen_port(32108)` (`0x5698dc`) binds UDP `0.0.0.0:32108` (`INADDR_ANY`) with
    `SO_REUSEADDR` and `SO_BROADCAST`.
  - `cs2p2p_Run_recv_LanSearch` (`0x5584ec`) reads packets via `cs2p2p_PPPP_Proto_Recv_ALL`
    (`0x56b504` -> `cs2p2p_over_time_receive` `0x56a154` -> `recvfrom`), matches command byte
    `0x30` (`f1 30`), and calls `cs2p2p_PPPP_Proto_Send_PunchPkt` (`0x56ba5c` -> `cs2p2p_SendMessage`
    `0x569a10`) directly back to the packet's source `sockaddr_in`. No `netmask` or `network.ini`
    comparison runs on the receive or reply path.
  - `cs2p2p_IPIsTheSame` (`0x5538e0`) runs only inside `cs2p2p_Run_recv_DRW` (`0x556b84..0x556c10`)
    and `cs2p2p_AddrIsTheSame` (`0x5538f4`) runs only in active-session/protocol/SuperDevice peer
    matching (`cs2p2p_Run_recv_DRW`, `cs2p2p_Run_recv_Proto`, `cs2p2p_Run_SuperDevice`), never in
    `cs2p2p_Run_recv_LanSearch`.
- **Ephemeral-port reply breaks stateful NAT/firewalls:** at `0x558618..0x558620`, `Run_recv_LanSearch`
  transmits the `f1 41` reply using `gSession[0].sock` (bound in `cs2p2p_PPPP_Listen_Do` @ `0x55de78`
  via `cs2p2p_TryBind` @ `0x5696ec` using `10000 + rand() % 20000` -> `10000..29999`), not the
  `32108` listener socket. Stateful NAT or firewalls between subnets that expect UDP replies from
  source port `32108` drop these responses.
- **LAN vs WAN mode selection:** `P2pListenThread` (`0x454c68`, stub `0x411c80`) calls
  `PPPP_Listen` with `UDP_Port=0`, `TimeOut_Sec=60`, and mode arg `1` (`0` skips `Send_Hello` and
  `Send_DevLgn` at `0x55e178`/`0x55e248`; `1` enables UDP WAN hello/login; `2` also allocates TCP
  `443` relay sessions at `0x55e338`). `gFlag_Run_recv_LanSearch` (`0x55e06c`) is enabled
  unconditionally once `TryBind` succeeds. `cs2p2p_PPPP__DoNetWorkDetect` (`0x554fb0`) returns `0`
  even when DNS/WAN fails (`0x555828`), so offline WAN does not block LAN listening. No CGI or
  `sysparam` toggles LAN-only vs WAN mode (cloud relay endpoints live in the same `InitString` and
  DNS fallbacks documented in [control-and-params.md](control-and-params.md)).
- **No HLP2P server in `ZH161.8.53.31` (this build only; newer builds such as `10.201.120.54` use HLP2P):**
  zero references to `hlp2p`, `HLP2P`, app ID `10000011` (`0x0098968b`), or the HLP2P tail marker
  (`0xcaa2632f`) appear in this firmware binary, and there is no UDP `65530` listener. The only
  `lui` `0xfffa` immediates (`0x52b1d8`, `0x5e8314`) are `0xfffa3942` hash round constants
  (remaining `0xfffa` occurrences are signed `-6` immediates or branch offsets; zero `0xfffa`/`0xfaff`
  port loads).
- **Post-`set_wifi.cgi` DHCP and P2P startup:** after DHCP succeeds (`0x51b88c..0x51b980`),
  firmware updates `ipaddr`, `netmask`, `gateway`, `dns1`, and `dns2` in the `network.ini` struct
  (`0x534ee4`, when HTTP port is not `81`). `P2pListenThread` waits on `SIOCGIFADDR` (`0x8915`)
  and `SIOCGIFHWADDR` (`0x8927`) returning a non-zero address (`0x51500c`), and PPPP sockets bind
  `INADDR_ANY`, so stale IP binding does not explain steady-state silence after a power cycle.
- **Relay client scope (not implemented):** firmware carries CS2 UDP relay (`Send_Rly*`) and TCP
  `443` relay (`TCPSend_TCPRlyReq*`, `TCPSend_DevLgn*`) paths, initialized via
  `{"InitString":"%s","MaxNumSess":5,"QuickListen":1,"SessAliveSec":20}` (`0x758828`) with DNS
  fallbacks under `*.eye4.cn`. Implementing a Python WAN relay client would be high-effort and
  would depend on vendor cloud relay servers, conflicting with local-only operation.

**Read-only live probes (across 1 router hop to the target `/24`, 2026-12-23):**

- **PPPP test camera (`ZH161.8.53.31`, after power cycle):** ICMP echo `3/3` (`TTL=63`,
  `14.0-47.8 ms`); TCP `10554`, `10555`, and `10080` all `OPEN`; UDP `32108` (`f1 30` discovery)
  no reply (`3 x 1.0 s`); UDP `65530` (`0x00` HLP2P discovery) no reply (`3 x 1.0 s`); PPPP session
  (`get_status.cgi`) failed `2/2` with no discovery response (~`3.0 s` each).
- **Separate HLP2P device on the same target `/24` (discovery only, no auth):** ICMP echo `3/3`
  (`TTL=63`, `4.0-16.9 ms`); TCP `10554`, `10555`, and `10080` all `OPEN`; UDP `32108` no reply
  (`3 x 1.0 s`); UDP `65530` returned a valid 22-byte `0x01` reply from source port `65530` in
  `5.13 ms` (UID did not match the PPPP camera, as expected).

**Verdict (ranked causes):**

1. **Inter-subnet stateful NAT/firewall dropping PPPP ephemeral-port UDP replies (most likely, not yet isolated).**
   ICMP and TCP `10554`/`10555`/`10080` succeed to the camera, proving it is booted and routed,
   while disassembly shows `f1 41` replies leave from `10000..29999` (`cs2p2p_TryBind`) rather
   than `32108`. HLP2P succeeds to the neighbor device because it replies from source port `65530`.
2. **UDP `32108` filtering or wireless/AP client isolation on the target router/VLAN** (possible
   alternative or contributing factor; both produce identical cross-subnet silence and cannot be
   separated from stateful NAT mismatch without a same-subnet probe or packet capture on the router).
3. **Ruled out as primary cause:** firmware subnet lock (absent in disassembly), stale IP bind
   after `set_wifi.cgi` (`INADDR_ANY` bind plus clean power cycle), dead camera / wrong DHCP
   lease (ICMP + RTSP + ONVIF all respond on the leased address), and missing HLP2P fallback on
   `ZH161` (no HLP2P server exists in this firmware).

## Next test

- **PPPP discovery fingerprint (updated 2026-12-24):** DHCP deduplication is now implemented in the
  integration using a truncated SHA-256 digest of the `f1 41` payload after the 4-byte header and
  4-byte vendor tag (`sha256(plain[8:]).hexdigest()[:32]`, 32 lowercase hex chars / 128 bits
  regardless of reply length `16..40` bytes; raw bytes are never stored, and the vendor tag is
  present in the reply but deliberately excluded because it may vary by vendor/batch). Stored
  separately as
  `ppp_fingerprint` (redacted in diagnostics), namespaced as `ppp:<hex>` in
  identity checks, and backfilled once when empty on a matching IP sighting of a healthy active entry
  (never overwrites an existing stored fingerprint; never placed in `transport_uid`). Directed unicast from a routed LAN host returned
  identical `f1 41` replies across 11 probes and after reboot (see `cgi-reference.md`). Open:
  - Cross-device uniqueness across two or more distinct physical PPPP cameras (currently assumed
    from a single unit).
  - Relationship, if any, between the PPPP fingerprint bytes and the vendor cloud UID (currently
    unknown; cloud matching remains auth-ground-truth only).
- **PPPP probe-session reuse during cloud matching (single and bulk; unverified live):** client implementation reuses one unauthenticated `PPPP` session per host across candidate `get_status.cgi` probes (deferring `eye4_authentication.cgi` until match, reopening once on mid-session drop/timeout, and falling back to dedicated authenticated sessions on `result=-2`). Live-check on real PPPP cameras under `DualAuthentication=2` to confirm whether cameras accept multi-candidate `get_status.cgi` probes on one session or drop/require per-candidate sessions.
- Capture or probe UDP `32108` from a host on the same target `/24` subnet to confirm whether the
  router/NAT is dropping `f1 41` ephemeral-port replies or if `P2pListenThread` is blocked on-device.
- Live or PCAP verification that AP-mode onboarding and BLE `Area=0` stay cloud-free (`area=0`, no `BindTimeoutCheckPth` wipe).
- Live-test `set_wifi.cgi` via the Change WiFi flow on a same-subnet AP to confirm end-to-end HA auto-rediscovery and saved-host update (`authtype=4` association itself was already confirmed on the cross-subnet test), then open-network reconnect behavior without `WpaConnectStart`, `authtype=2/3/5` if available, and `enable=0` behavior on a disposable/Ethernet camera only (never batch; explicit approval required).
