# Provisioning, Wi-Fi & auth

## Status

Unverified live (AP/BLE cloud-free behavior, `set_wifi.cgi` params). Static auth notes await live confirmation where noted.

## Open question

- Does AP-mode or BLE provisioning leave the `AppBind` gate at `area=0` (cloud-free) like QR `"RS"`?
- `set_wifi.cgi` `authtype`/`enable=0` behavior - live-verified?

## Findings / what was tried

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

### Change Wi-Fi (`set_wifi.cgi`) analyzed params (unverified live)

`set_wifi.cgi` (`0x437a78`) + `get_wifi_scan_result.cgi` (for an SSID picker) can support changing
a camera's Wi-Fi network from HA, with auto-rediscovery by `vuid` if the IP changes on the same
subnet. Analyzed params (unverified live): `ssid`, `wpa_psk`, `mode`, `authtype`, `encrypt`,
`keyformat`, `defkey`, `key1`-`key4`, `channel`, `enable`, `wps_enable`, `wps_pin`, `poweronen`.
Critical `authtype` enum (`0x519130`, jump table `0x7798d0`): `0`=OPEN/NONE, `1`=WEP,
`2`/`3`=WPAPSK/AES, `4`=WPA2PSK **with no PSK written** (will not associate!), **`5`=WPA2PSK +
`WPAPSK=%s`** (required for normal WPA2), `>=6`=OPEN/NONE.
Disabling Wi-Fi on an Ethernet camera (`set_wifi.cgi?enable=0&`, unverified live):

- Does **not** touch `eth0`, `ipaddr`, `gateway`, or `dhcp` (all wired config lives in
  `set_network.cgi` @ `0x43a174`), and does not require `ssid`.
- **Wipes the saved SSID**: `enable=0` zeroes the 64-byte SSID buffer (`memset(0xc500c4, 0, 0x40)`)
  and persists `enable=0` to `/system/param/network.ini` (`NetWorkSave` @ `0x53541c`), so
  re-enabling later requires re-supplying full `ssid` + `wpa_psk` (bare `enable=1` is rejected).
- Does not `killall wpa_supplicant` immediately, so a reboot (`reboot.cgi`) is likely needed after
  `set_wifi.cgi?enable=0&` to stop an already-running Wi-Fi reconnect loop.

Caveats that make this a low-priority, explicit confirmed Reconfigure flow (not a casual entity):
password typos, picking a 5 GHz SSID on a 2.4 GHz-only camera, or switching to a different VLAN
will drop the camera offline until a physical reset.

## Next test

- Live or PCAP verification that AP-mode onboarding and BLE `Area=0` stay cloud-free (`area=0`, no `BindTimeoutCheckPth` wipe).
- Live-test `set_wifi.cgi` `authtype=5` change and `enable=0` SSID-wipe behavior on a disposable/Ethernet camera only (never batch; explicit approval required).
