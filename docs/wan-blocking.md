# Making your camera fully local (WAN blocking guide)

> **Advanced optional step:** Read this only if you use **Fully local (removes app)** mode and want to cut the camera off from the internet at your router. Normal local control works without blocking.

Blocking internet access stops the camera from reaching vendor cloud servers, while everything local (Home Assistant, RTSP video, and ONVIF) keeps working. The trade-off is that viewing from outside your home in the O-KAM app and vendor phone push alerts stop working.

Even after local setup, the camera still tries to contact vendor cloud servers on its own. While connected, the vendor cloud can send commands to the camera; blocking internet access removes that path.

## What blocking breaks vs. keeps

**Keeps working (everything local):**
- This integration (control, PTZ, lights, siren, settings, adoption)
- RTSP video streams (Frigate, VLC, any NVR)
- ONVIF (if you enabled it)
- Local auth and adoption of new cameras on the same LAN

**Stops working (by design):**
- Viewing the camera from outside your LAN via the stock app
- App push notifications
- Cloud alarm-photo uploads
- Firmware "upgrade" prompts from the vendor (arguably a feature)
- Optional cloud wake for battery cameras (needs `liteos-master*.eye4.cn` reachable from both Home Assistant and the camera)

> ⚠️ Note: if the camera is *also* still registered in the stock app and that phone is outside
> your LAN, the app may show the camera but fail to connect. That is expected.

## The endpoints to block

Block these domains (used by the camera and the app for binding, lookups, push and alarms):

```
api.eye4.cn
verification.eye4.cn
node-manage.eye4.cn
```

Optional (app-side noise; harmless to block):
```
*.eye4.cn        (catch-all, if your blocker supports wildcards; skip on both Home Assistant and any battery camera using optional cloud wake, or liteos-master*.eye4.cn will be blocked)
*.eye4cloud.com
veepai.com
```

### ⚠️ DNS blocking ≠ IP blocking

DNS blocks only work if the device resolves those names through a resolver that honors your
block. The camera's firmware resolves cloud names via DNS (no hardcoded cloud IPs have been
confirmed in the firmware so far), **but we cannot guarantee the absence of fallback IPs** in
all firmware versions.

**How to verify your block actually works:** run a packet capture (tcpdump on the router, or
PCAPdroid on a phone sharing the camera's network) while the camera boots and operates, and
confirm there is no outbound traffic to internet IPs from the camera. If you see traffic to
hardcoded IPs, firewall them individually (your router's firewall rules, by destination IP/port).

## Method 1 - OpenWrt

DHCP/DNS → Addresses (or SSH):

```sh
uci add_list dhcp.@dnsmasq[0].address='/api.eye4.cn/verification.eye4.cn/node-manage.eye4.cn/'
uci commit dhcp
/etc/init.d/dnsmasq restart
```

Empty address = NXDOMAIN = blocked. Verify: `nslookup api.eye4.cn 127.0.0.1` → NXDOMAIN, while
`nslookup www.baidu.com` still resolves.

## Method 2 - pfSense/OPNsense

DNS Resolver (Unbound): add a **Domain Override** for each domain pointing to a dead address, or
use a blocklist; alternatively a firewall alias with the domains is not supported directly - use
DNSBL via pfBlockerNG (pfSense) and add the domains above. Verify the same way (nslookup from a
LAN client).

## Method 3 - Pi-hole / AdGuard Home (works with any stock router)

Add the domains to the blocklist and set the camera's DNS (via your router's DHCP settings) to
the Pi-hole/AdGuard host. This is the most user-friendly option if your router has no DNS
controls: most stock routers let you change the LAN DHCP **DNS server** even when they have no
per-domain blocking.

## Method 4 - stock router "parental control" / site block

Many stock firmwares (TP-Link, Asus, FRITZ!Box…) can block specific domains, either globally or
per-device. Block the three domains for the camera's MAC/IP.

## Method 5 - the blunt option

Firewall the camera's MAC/IP from all WAN traffic. This also breaks the camera's generic
internet health check (it pings public sites before attempting binding) and internet NTP - the
integration does not need the health check, and you can use the **Sync clock** button in the
device's **Configuration** card to sync time from Home Assistant. If you also own cameras still
on the stock app, prefer a per-domain method so they keep working.

---

## Security notes (please read)

Disclosed in the interest of anyone running these cameras on a trusted network:

1. **Telnet backdoor.** The firmware contains a vendor backdoor: a specific local command
   enables a telnet root shell (hardcoded vendor credentials, publicly documented by security
   researchers) until the next reboot. It is **not enabled by default** and this integration
   leaves it off unless you opt into experimental local motion detection (which briefly opens
   and closes it during setup and recovery); an optional **Telnet (developer)** switch exists
   under Diagnostics, disabled by default in HA's entity registry. Practical mitigations: keep cameras on a trusted LAN, block WAN, and be
   aware any LAN device could enable it with the right traffic. We document it because owners
   deserve to know what their camera firmware contains.
2. **The camera protocol is obfuscation, not security.** The P2P encryption is a static
   substitution cipher with a publicly documented key - anyone on your LAN can decrypt the
   camera's control traffic (including credentials). Treat the camera like an untrusted device
   on your LAN: a separate VLAN/IoT segment is ideal. If you place classic `PPPP` cameras on a
   separate subnet or VLAN, allow routed traffic without stateful NAT blocking ephemeral reply
   ports (see the [Setup guide](setup-guide.md#cameras-on-a-different-subnet-vlan-or-vpn-eg-tailscale)).
3. **Factory-default credentials are well known** (`888888` device password family, documented
   device password fields). The integration rotates credentials during adoption for this reason.
