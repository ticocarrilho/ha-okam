---
name: Camera compatibility report
about: Report how ha-okam works on your camera model and firmware
title: "[Camera]: <Model> (<Firmware>)"
labels: compatibility
---

## Camera details

- Brand / Model:
- Lens type (fixed / PTZ / dual-lens):
- Power type (mains / Ethernet / battery):
- Firmware version:
- Setup method (adopted locally / existing credentials / cloud import):
- Cloud import used? (optional: no / single camera / bulk import, and whether matching succeeded):
- Battery wake state (optional, battery models only: asleep / motion-wake / app-open / always awake):

## What works

- [ ] LAN discovery
- [ ] Local adoption (without app)
- [ ] Spotlight / brightness
- [ ] Siren
- [ ] PTZ (move, stop, center camera, patrols, presets)
- [ ] Night vision / Night light mode
- [ ] Image tuning / Person sensitivity (experimental)
- [ ] Person tracking / Motion detection switch
- [ ] RTSP / Camera stream
- [ ] Experimental LAN live view (classic transport, no-RTSP cameras, while awake)
- [ ] Diagnostic sensors (CPU, memory, active connections)

## Notes / quirks

<!-- Anything that behaved differently, failed, or needed workarounds.
     Remember to sanitize VUIDs, passwords, and tokens before pasting logs. -->
