# AGENTS.md - guidance for AI agents working in this repository

This project controls real cameras over a custom protocol. The rules below exist because
several of them were learned the hard way (a batched probe once factory-reset a camera).

## Commands
- Tests: `pytest`
- Lint: `ruff check`

Both must be green before finishing any task.

## Hard rules

1. **Credentials never in code or commits.** Device passwords, tokens, API keys, and captured
   traffic stay in user-managed files or runtime config. The public repo must contain no real
   IPs, MACs, UIDs, keys, or captures. Sanitize before anything leaves the machine.
2. **Destructive commands are never batched and never run without explicit human approval.**
   The forbidden-without-approval list: `reboot.cgi`, `restore_factory.cgi`, `set_formatsd.cgi`,
   `into_factory_mode.cgi`, `upgrade_firmware.cgi`, `upgrade_htmls.cgi`, `set_ipc_binding_info.cgi`
   (on cameras not designated for it), `set_users.cgi` (on cameras not designated for it),
   `set_wifi.cgi`, `set_network.cgi`, `set_mqtt_iot_cfg.cgi`, and `trans_cmd_string.cgi?cmd=4117`
   (deletes `/system/param/vuid*` and `factory.ini`).
3. **Never test against a camera you do not own or lack explicit permission to control.**
   Protocol experiments can alter device state; assume every camera is someone's production
   device. Keep a full flash backup before risky experiments on any camera.
4. **Verify before claiming.** Every protocol statement in `docs/protocol/` must have been
   executed live. Unverified items belong in `docs/protocol/research/` (indexed by
   `docs/protocol/research.md`), explicitly marked.
   "It returned ok" is not verification for *motor* commands - these cameras ack generic ok for
   actions they silently ignore. Physical confirmation or a state readback is required.

## Protocol rules (learned, encoded here so agents don't re-learn)

5. **CGI auth shape & trailing `&`:** `loginuse=admin&loginpas=<owner_password>&user=admin&pwd=888888&userId=<uid>&`.
   The `pwd` field must be the device P2P password (`888888` factory default), NOT the owner
   password - motor CGIs silently no-op otherwise while returning generic `ok`. Every CGI query
   string MUST end with a trailing `&` (firmware `0x432fcc` fails with `"not find &"` otherwise).
   Also in `decoder_control.cgi`, `onestep` is strictly required (`0x4157f8` silently skips
   `SendMotoCmd` without it) and `motor_speed` is ignored.
   In `set_ipc_binding_info.cgi`, `"security"` MUST be present (hardcoded `"0"*32` is fine;
   omitting it fails `0x43dce4`).
6. **Responses fragment and duplicate.** CGI responses arrive across multiple UDP frames and are
   duplicated 2-7x, out of order. Parse by content, never by order. Match request-to-response by
   sequence number only when the frame layout has been confirmed for that endpoint.
7. **Telnet streams stall around 4 MB per write.** Transfers from the camera over telnet must be
   chunked (512 KB or less per `dd | base64`).
8. **The stock app stomps camera-side alarm config on every connect** (`set_alarm` with its own
   saved values). Anything the integration asserts may be overwritten by an app session.
9. **Two different factory resets:** P2P software `restore_factory.cgi` (`0x43b624`) keeps WiFi;
   hardware button reset (and the separate HTTP `cgicontrol.c` handler `0x4159d0`) wipes WiFi too.
   Never assume which one a user did.
10. **RTSP/ONVIF unlock & `DualAuthentication=2`:** after factory reset, `system.ini` offsets
    `0xf8e`/`0xf8f` are `0`. Unlocking RTSP (`10554`/`10555`) + ONVIF (`10080`) without reboot
    requires 3 `set_users.cgi` calls (`OwnerUser`/`OwnerPwd`, then `ExUser`/`ExPwd`/`ExUserSwitch=1`
    twice). Once `DualAuthentication=2` is active, every session MUST call `eye4_authentication.cgi`
    (`login_token`) or privileged CGIs return `result=-2`.
11. **Cloud-free QR WiFi provisioning:** use the `"RS"` ("Old App") JSON shape
    `{"BS":"","RS":"<SSID>","P":"<PWD>","U":"<uid>"}` with NO `"A"` key. Including `"A"` sets
    `area != 0`, which triggers a vendor cloud bind report and a 120s `BindTimeoutCheckPth` timer
    that wipes WiFi & password if the cloud does not finish binding.
12. **Stock-app coexistence (`ExUser` code `254`):** with the O-KAM app's *Plaintext password*
    enabled, sending `loginpas=<ExPwd>` with omitted/empty `userId` authenticates as `ExUser`
    (`254`), unlocking `get_status.cgi`, RTSP, and local ONVIF `10080` PTZ (`ContinuousMove`/`Stop`)
    without killing the stock app.
13. **Testing etiquette:** never test with Siren unprompted; use Spotlight or PTZ for live tests.
    The integration domain is `okam_local` (`custom_components/okam_local/`).

## Workflow

14. Update the matching topic file under `docs/protocol/research/` (and its row in
    `docs/protocol/research.md`) with open questions; do not append raw notes to the index file.
    Move items to `cgi-reference.md` only when live-verified, leaving a link instead of
    duplicating facts.
15. New protocol discoveries go to `docs/protocol/cgi-reference.md` with a "verified on"
    note (firmware version + date).
16. **Config flow texts must be mobile-friendly**: short sentences, one decision per screen,
    instructions as short bullet lists (users run this on phones).
17. **No-drift protocol (AI-assisted changes):** `docs/protocol/` is the canonical source
    for protocol facts. Rules 5-12 above are short agent-facing reminders of the
    highest-risk ones; when a fact changes, update the doc first, then this summary, and
    keep this file free of facts not in the docs. Never duplicate protocol facts into
    root-level files. Before finishing
    any task that renames, moves, or deletes anything: (a) grep the whole tree for references
    to the old name/path and fix them, (b) run `pytest` and `ruff check` and leave both green,
    (c) update the canonical doc in the same change. For structural renames or deletions (domains,
    file paths, removed config keys), add a regression check to
    `tests/test_manifest_and_translations.py` (see `test_no_local_references` for the tracked-file scanning pattern) so the old
    identifier cannot silently return; skip adding tests for routine UI copy edits.

## Public-doc hygiene (remote-visible files)

18. **Never reference local artifacts in anything that ships.** Files under `.git/findings/`
    (FINDINGS/HANDOFF), paths on the maintainer's machine (e.g. probe/dump directories),
    internal session names, and private notes must never be named in README, `docs/`,
    strings/services files, release notes, or commit messages. Those readers only have
    the public repo; a dangling local reference is a broken link and leaks workflow
    internals. Describe the work itself ("static trace pending"), never where the notes live.
19. **Never copy LLM session language into anything that ships.** Internal shorthand from
    agent work - plan/version codenames ("Plan v2", "v1 never..."), model nicknames,
    delegate/session names, "as implemented in the last run", or any wording that only
    makes sense inside one chat - must never appear in README, `docs/`, code comments or
    docstrings, strings/services files, release notes, or commit messages. Public readers
    have no conversation context; describe the thing itself (feature behavior, firmware,
    date, limit), never the session that produced it. Before finishing, grep tracked files
    for session jargon (`Plan v`, `v1`, `v2`, model nicknames, `FINDINGS`, `HANDOFF`) and
    remove anything a fresh reader cannot decode without our chats.
20. **README and release notes describe user-facing behavior only.** No firmware strings,
    test dates, probe/action codes, port checks, hex offsets, or "verified on / pending"
    status - except the Tested hardware section in README, which lists the hardware and
    firmware builds tested. Verification lives in `docs/protocol/` (verified items, with
    a "verified on" note) or `docs/protocol/research/` (open items). README may state a
    feature is "experimental", never why in test terms.
21. **Release notes structure:** What's new (user words, no protocol jargon) -> how to
    enable -> known limitations -> fixes -> upgrade notes (say "None" if no breaking
    changes). Anything that changes user-visible behavior is a Fix or Feature, not "Docs".
