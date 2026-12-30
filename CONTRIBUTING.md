# Contributing to ha-okam

Thanks for wanting to help! This project aims to give O-KAM / EVERSECU (VStarCam-family) cameras reliable, fully local control in Home Assistant.

## Ways to contribute

- **Test on your hardware**: report which camera models and firmware versions work (or partially work) using the Camera Compatibility Report issue template.
- **Protocol research**: help investigate open questions in [docs/protocol/research.md](docs/protocol/research.md) (alarm event delivery, ONVIF capabilities, two-way audio, stream-param inertness, etc.).
- **Translations**: add or improve language files under `custom_components/okam_local/translations/`.
- **Code and docs**: bug fixes, new verified entities/commands, tests, and documentation improvements.

## Hard rules

1. **Sanitize everything before posting or committing.** Never include real VUIDs, passwords, tokens, MAC addresses, private IPs, or raw `.pcap` captures in commits, issues, or PRs. For Home Assistant bug reports, prefer **Download diagnostics** on the O-KAM Local integration page (it redacts secrets automatically). Mask sensitive values in any manual logs (for example `VE680XXXXXXRDIC`, `<password>`).
2. **Verify protocol claims on real hardware.** Any new CGI command added to `custom_components/okam_local/okam/commands.py` or [docs/protocol/cgi-reference.md](docs/protocol/cgi-reference.md) must have been executed live. Note the camera model, firmware version, and date tested. For PTZ/motor commands, a generic `ok` response is not proof (the camera silently ignores bad auth) - confirm physical movement or state readback. Put unverified observations in [docs/protocol/research.md](docs/protocol/research.md) (via the topic files under `docs/protocol/research/`).
3. **Never automate destructive commands without explicit user confirmation.** Do not invoke `restore_factory.cgi`, `set_formatsd.cgi`, `into_factory_mode.cgi`, `upgrade_firmware.cgi`, `reboot.cgi`, `set_wifi.cgi`, or `set_network.cgi` silently or in batch probes.

## Architecture and style conventions

- **Keep the protocol package decoupled from Home Assistant**: `custom_components/okam_local/okam/` must not import Home Assistant (`homeassistant.*`). Prefer Python stdlib and avoid unnecessary external dependencies.
- **Keep translations in sync**: any change to `custom_components/okam_local/strings.json` must also be reflected in `custom_components/okam_local/translations/en.json`.
- **Mobile-friendly config flow text**: keep setup wizard descriptions short, clear, and scannable (one decision per screen, short bullet lists).

## AI-assisted contributions

AI-assisted PRs are welcome as long as you personally reviewed every line of the diff and verified the behavior on real hardware (or with unit tests for pure logic). Unreviewed or unverified drive-by PRs will be closed.

## Local development

1. Symlink or copy `custom_components/okam_local` into your Home Assistant `<config>/custom_components/okam_local` directory and restart Home Assistant.
2. Enable debug logging to inspect polls, commands, and raw responses - see [docs/debug-logging.md](docs/debug-logging.md).
3. Run the test suite and linter before opening a PR:

   ```bash
   pytest
   ruff check
   ```

   Both checks must pass. You can also run targeted checks while iterating, for example `pytest tests/test_manifest_and_translations.py`.
   If you use `pre-commit`, install the repo's local hooks with `pre-commit install` (configured in `.pre-commit-config.yaml`).

   For the optional offline Home Assistant Core smoke test (`tests/core_smoke.py`), use a separate
   Python environment compatible with Home Assistant Core (Python 3.13) with
   `pytest-homeassistant-custom-component` installed (which provides `homeassistant`,
   `pytest-asyncio`, and `pytest`; tested with `homeassistant` 2026.2.3,
   `pytest-homeassistant-custom-component` 0.13.316, `pytest-asyncio` 1.3.0, and `pytest` 9.0.0;
   `PyTurboJPEG` is optional for the smoke test):

   ```bash
   python -m pytest -o asyncio_mode=auto tests/core_smoke.py
   ```
4. Keep PRs focused on one change at a time, and fill out the PR checklist when opening a pull request.

## Cutting a release

1. Bump `version` in `custom_components/okam_local/manifest.json` so it matches the tag without the leading `v`.
2. Add `.github/release-notes/vX.Y.Z.md` to the tagged tree with five sections in order: What's new, How to enable, Known limitations, Fixes, Upgrade notes. Write "None" under Upgrade notes if there are no breaking changes. Do not use em dash or en dash characters. Validate locally with `python3 .github/scripts/validate_release_notes.py .github/release-notes/vX.Y.Z.md`.
3. Push the tag. The release workflow first runs the same validation as CI on the tagged commit, confirms the tag matches the manifest version and no release already exists, creates a draft release from that notes file, reads the draft body back via the API and verifies it, and only then publishes. A missing notes file fails the workflow instead of autogenerating notes.
