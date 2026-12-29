"""Offline Core smoke test. Run explicitly with pytest-homeassistant-custom-component."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.json import json_bytes
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import okam_local as integration
from custom_components.okam_local.config_flow import OkamConfigFlow, QrPairingSession
from custom_components.okam_local.okam.adopt import AdoptionIdentity


@pytest.mark.asyncio
async def test_recovery_survives_setup_until_core_entry_is_readable(hass, tmp_path):
    creds = integration.Credentials("192.0.2.75", "new", "1", login_token="example", vuid="cam")
    entry = MockConfigEntry(
        domain="okam_local", state=ConfigEntryState.SETUP_IN_PROGRESS, unique_id="cam",
        data=OkamConfigFlow._credential_data(creds, "video", "Hall", "", ""),
        options={"local_detection": False},
    )
    entry.add_to_hass(hass)
    recovery = integration.recovery
    with (
        patch.object(hass.config, "config_dir", str(tmp_path)),
        patch.object(integration.OkamCoordinator, "_poll", return_value=integration.coordinator.OkamData()),
        patch.object(integration, "async_register_sidebar_panel"),
        patch.object(hass.config_entries, "async_forward_entry_setups"),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True),
    ):
        path = recovery.record_path(hass, creds.host)
        await hass.async_add_executor_job(path.parent.mkdir)
        await hass.async_add_executor_job(
            recovery.stage, path, AdoptionIdentity(creds.host, device_ids=("cam",)), creds, "Hall", "video"
        )
        with patch.object(recovery, "_PROCESS", "next-process"):
            assert await integration.async_setup_entry(hass, entry)
            assert await hass.async_add_executor_job(path.exists)
            assert await integration.async_unload_entry(hass, entry)
            payload = json_bytes({"data": hass.config_entries._data_to_save()})
            await hass.async_add_executor_job(path.with_name("core.config_entries").write_bytes, payload)
            assert await integration.async_setup_entry(hass, entry)
            assert not await hass.async_add_executor_job(path.exists)
            assert await integration.async_unload_entry(hass, entry)


@pytest.mark.asyncio
async def test_real_core_forms_setup_and_unload(hass, enable_custom_integrations):
    entry = MockConfigEntry(
        domain="okam_local",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        data={"host": "192.0.2.3", "owner_password": "example", "user_id": "1"},
        unique_id="camera",
        options={"local_detection": False},
    )
    entry.add_to_hass(hass)
    flow = OkamConfigFlow()
    flow.hass = hass
    flow.context = {}
    flow._discovery_done = True
    assert (await flow.async_step_user())["step_id"] == "user"
    assert (await flow.async_step_manual())["step_id"] == "manual"
    flow._selected_host = entry.data["host"]
    assert (await flow.async_step_adopt_unbound())["step_id"] == "adopt_unbound"
    assert (await flow.async_step_have_creds())["step_id"] == "have_creds"
    flow._qr_session = QrPairingSession("test", "Camera", "example")
    flow._qr_session.candidates[entry.data["host"]] = ("", "a" * 32)
    review = await flow.async_step_qr_confirm()
    assert review["step_id"] == "qr_confirm"
    assert review["data_schema"]({})["cameras"] == []
    with (
        patch.object(integration.OkamCoordinator, "_poll", return_value=integration.coordinator.OkamData()),
        patch.object(integration, "async_register_sidebar_panel"),
        patch.object(hass.config_entries, "async_forward_entry_setups") as forward,
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True) as unload,
    ):
        assert await integration.async_setup_entry(hass, entry)
        assert entry.runtime_data.config_entry is entry
        assert await integration.async_unload_entry(hass, entry)
        unload.assert_awaited_once_with(*forward.await_args.args)
        assert entry.runtime_data._closed
