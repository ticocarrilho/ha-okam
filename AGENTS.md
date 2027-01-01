# AGENTS.md - guidance for AI agents working in this repository

This project controls real cameras over a custom protocol. The rules below exist because
several of them were learned the hard way (a batched probe once factory-reset a camera).

## Orientation

Local-first Home Assistant integration for O-KAM / VStarCam cameras in `custom_components/okam_local/` (domain `okam_local`, entry point `__init__.py`).

- `coordinator.py`: polling, power state, and wake orchestration.
- `camera.py`: camera entities, streams, and stills.
- `config_flow.py`, `flow_validation.py`, `cloud_matching.py`, `qr_session.py`: setup, cloud-matching, and QR adoption flows.
- `credential_store.py`, `wake_store.py`, `okam/recovery.py`: credential persistence, wake key storage, and crash-safe ownership recovery records.
- Platforms (`entity.py`, `const.py`): `binary_sensor.py`, `sensor.py`, `light.py`, `switch.py`, `select.py`, `number.py`, `button.py`, `text.py`, `image.py`.
- `okam/`: pure-Python protocol package (`session.py`, `hlp2p.py`, `cipher.py`, `commands.py`, `discovery.py`, `onvif.py`, `nvr.py`, `wake.py`, `adopt.py`, `cloud_import.py`, `livestream.py`, `liveview_proxy.py`, `push_ini.py`, `qr.py`, `event_parser.py`, `snapshot_cache.py`, `placeholders.py`).
- Helpers: `local_detection.py` and `event_receiver.py` (local push motion), `diagnostics.py` (redacted diagnostics), `wifi_migration.py` (Wi-Fi migration/rediscovery), and `bulk_setup.py` (multi-entry setup).
- Tests: `tests/` (`pytest` suite) plus `tests/core_smoke.py` (offline Home Assistant Core smoke checks).
- Docs: user guides in `docs/*.md` (`docs/setup-guide.md` is the main user guide); canonical protocol facts in `docs/protocol/` (`docs/protocol/cgi-reference.md` for live-verified behavior, `docs/protocol/research.md` index for research).

Start by reading this file, then the `docs/protocol/` section relevant to your task, before touching protocol code.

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
   - **Designated camera:** a camera is designated for a destructive or credential-changing command
     only when the maintainer has explicitly named that specific device for that action in the
     current task conversation, or it is listed in a user-managed local file outside the repo that
     the maintainer points to. Never infer designation from discovery results, display name, IP, or
     a previous task. If designation is unclear, treat the camera as NOT designated and the command
     as forbidden without explicit human approval for that specific call.
   - **Preflight checklist:** before any destructive or credential-changing command, confirm target
     identity against maintainer-provided entry data, confirm approval covers this exact command and
     camera, confirm backup state per rule 3, and stop and ask if any item is unclear.
   - **Enforcement status:** these `AGENTS.md` rules are guidance only; a runtime or tooling guard
     that blocks forbidden commands is future hardening work, not present today.
3. **Never test against a camera you do not own or lack explicit permission to control.**
   Protocol experiments can alter device state; assume every camera is someone's production
   device. Keep a full flash backup before risky experiments on any camera.
4. **Verify before claiming.** Every protocol statement in `docs/protocol/` must have been
   executed live. Unverified items belong in `docs/protocol/research/` (indexed by
   `docs/protocol/research.md`), explicitly marked.
   "It returned ok" is not verification for *motor* commands - these cameras ack generic ok for
   actions they silently ignore. Physical confirmation or a state readback is required.

## Protocol rules (learned, encoded here so agents don't re-learn)

5. **CGI auth, trailing `&`, PTZ, and binding:** wrong `pwd` (must be device P2P password,
   default `888888`, not owner password) makes motor CGIs silently no-op with generic `ok`;
   trailing `&` is required or firmware fails; `decoder_control.cgi` strictly requires `onestep`
   (otherwise `SendMotoCmd` is silently skipped) and ignores `motor_speed`;
   `set_ipc_binding_info.cgi` requires the `security` field
   ([Transport](docs/protocol/cgi-reference.md#transport),
   [Credentials lifecycle](docs/protocol/cgi-reference.md#credentials-lifecycle),
   [decoder_control.cgi](docs/protocol/cgi-reference.md#decoder_controlcgi-ptz---commandnonestep01)).
6. **Responses fragment and duplicate:** parse by content, never by order; sequence-match only when
   frame layout is confirmed for that endpoint
   ([Transport](docs/protocol/cgi-reference.md#transport)).
7. **Telnet stalls around 4 MB per write:** chunk camera transfers to 512 KB or less
   ([Device internals](docs/protocol/cgi-reference.md#device-internals-via-telnet-root)).
8. **Stock app stomps alarm config on connect:** app sessions overwrite camera-side `set_alarm`
   settings ([set_alarm.cgi](docs/protocol/cgi-reference.md#set_alarmcgi-motion-arming),
   [alarms-and-recording.md](docs/protocol/research/alarms-and-recording.md#exuser-254-stock-app-latch-and-command11-readback)).
9. **Two different factory resets:** P2P `restore_factory.cgi` keeps WiFi while hardware reset and
   HTTP `cgicontrol.c` wipe WiFi; never assume which one a user did
   ([Credentials lifecycle](docs/protocol/cgi-reference.md#credentials-lifecycle); erratum in
   [firmware-and-hardware.md](docs/protocol/research/firmware-and-hardware.md#open-question)).
10. **RTSP/ONVIF unlock & `DualAuthentication=2`:** live unlock takes 3 `set_users.cgi` calls
    (`OwnerUser`/`OwnerPwd`, then `ExUser`/`ExPwd`/`ExUserSwitch=1` twice; designated cameras only
    per rule 2); under `DualAuthentication=2`, sessions must call `eye4_authentication.cgi` or
    privileged CGIs return `result=-2` ([Transport](docs/protocol/cgi-reference.md#transport)).
11. **Cloud-free QR provisioning:** use the `"RS"` JSON shape with no `"A"` key, or cloud bind
    wipes WiFi and password ([Transport](docs/protocol/cgi-reference.md#transport)).
12. **Stock-app coexistence (`ExUser` code `254`):** with O-KAM *Plaintext password* enabled,
    `loginpas=<ExPwd>` and empty/omitted `userId` unlocks `get_status.cgi`, RTSP, and ONVIF PTZ
    without killing the stock app ([Transport](docs/protocol/cgi-reference.md#transport)).
13. **Testing etiquette:** never test with Siren unprompted; use Spotlight or PTZ for live tests.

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
    identifier cannot silently return; skip adding tests for routine UI copy edits. Prefer the
    automated tracked-file checks in `tests/test_manifest_and_translations.py` where they exist;
    manual grep is the fallback, and report candidates rather than silently editing on a blind grep
    hit.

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
    remove anything a fresh reader cannot decode without our chats. Generic version string hits are
    candidates for human judgment, not automatic violations.
20. **README and release notes describe user-facing behavior only.** No firmware strings,
    test dates, probe/action codes, port checks, hex offsets, or "verified on / pending"
    status - except the Tested hardware section in README, which lists the hardware and
    firmware builds tested. Verification lives in `docs/protocol/` (verified items, with
    a "verified on" note) or `docs/protocol/research/` (open items). README may state a
    feature is "experimental", never why in test terms.
21. **Release notes structure:** Copy `.github/release-notes/TEMPLATE.md` to
    `.github/release-notes/vX.Y.Z.md` when drafting, follow its guidance comments, and
    delete every one before finishing. Keep the five required level-2 headings in order
    with no title or preamble; `.github/release-notes/TEMPLATE.md` is the single source of
    detailed per-section shapes and conventions. Put prerequisites and breaking changes
    before benefits and before installation steps. Write for homeowners in plain language
    and present tense, leading with visible effect. Anything that changes user-visible
    behavior is a Fix or Feature, not "Docs". Validate locally with
    `python3 .github/scripts/validate_release_notes.py .github/release-notes/vX.Y.Z.md`.
