"""Unit tests for the shared bulk setup engine and bulk local adoption flow.

All I/O is mocked and stagger sleeps are injected (no real sleeps, no camera traffic).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parents[1]
_INTEGRATION_DIR = _ROOT / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.adopt import AdoptionResult  # noqa: E402
from okam.session import Credentials, OkamError  # noqa: E402


class _AbortFlow(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _FakeEntry:
    def __init__(
        self,
        entry_id: str,
        title: str,
        data: dict,
        options: dict | None = None,
        unique_id: str | None = None,
        source: str = "user",
    ) -> None:
        self.entry_id = entry_id
        self.title = title
        self.data = dict(data)
        self.options = dict(options or {})
        self.unique_id = unique_id
        self.source = source


def _load_modules():
    """Load bulk_setup and config_flow with minimal fake-HA stubs."""
    vol_mod = types.ModuleType("voluptuous")

    class _Marker:
        def __init__(self, schema, default=None):
            self.schema = schema
            self.default = default

    vol_mod.Required = lambda key, default=None: _Marker(key, default)
    vol_mod.Optional = lambda key, default=None: _Marker(key, default)
    vol_mod.In = lambda container: container
    vol_mod.All = lambda *args: args
    vol_mod.Length = lambda min=0, max=0: (min, max)
    vol_mod.Coerce = lambda t: t
    vol_mod.Range = lambda min=None, max=None: (min, max)
    vol_mod.Schema = lambda mapping: types.SimpleNamespace(schema=mapping)

    ha = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")

    class _Flow:
        def __init__(self) -> None:
            self.context: dict = {}
            self._unique_id: str | None = None
            self.hass = None

        async def async_set_unique_id(self, unique_id: str, *, raise_on_progress: bool = True):
            self._unique_id = unique_id
            self.context["unique_id"] = unique_id
            if raise_on_progress:
                for progress in self._async_in_progress():
                    if progress.get("context", {}).get("unique_id") == unique_id:
                        raise _AbortFlow("already_in_progress")
            for entry in self._async_current_entries():
                if getattr(entry, "unique_id", None) == unique_id:
                    return entry
            return None

        def _abort_if_unique_id_configured(self) -> None:
            for entry in self._async_current_entries():
                if getattr(entry, "unique_id", None) == self._unique_id:
                    raise _AbortFlow("already_configured")

        def _async_current_entries(self):
            return list(self.hass.config_entries.async_entries("okam_local"))

        def _async_in_progress(self):
            return list(getattr(self.hass.config_entries, "in_progress", []))

        def async_show_form(
            self,
            *,
            step_id,
            data_schema=None,
            errors=None,
            description_placeholders=None,
        ):
            return {
                "type": "form",
                "step_id": step_id,
                "data_schema": data_schema,
                "errors": errors or {},
                "description_placeholders": description_placeholders or {},
            }

        def async_show_progress(
            self, *, step_id, progress_action, progress_task=None, description_placeholders=None
        ):
            return {
                "type": "progress",
                "step_id": step_id,
                "progress_action": progress_action,
                "progress_task": progress_task,
            }

        def async_show_progress_done(self, *, next_step_id):
            return {"type": "progress_done", "next_step_id": next_step_id}

        def async_create_entry(self, *, title, data, options=None):
            return {
                "type": "create_entry",
                "title": title,
                "data": dict(data),
                "options": dict(options or {}),
                "unique_id": self._unique_id,
            }

        def async_abort(self, *, reason, description_placeholders=None):
            return {
                "type": "abort",
                "reason": reason,
                "description_placeholders": description_placeholders or {},
            }

        def async_update_reload_and_abort(self, entry, *, title, data, options, reason):
            return {
                "type": "abort",
                "reason": reason,
                "title": title,
                "data": data,
                "options": options,
            }

    class _ConfigFlow(_Flow):
        def __init_subclass__(cls, domain=None, **kwargs):
            super().__init_subclass__(**kwargs)
            cls.domain = domain

    ha_ce.ConfigFlow = _ConfigFlow
    ha_ce.OptionsFlow = _Flow
    ha_ce.ConfigEntry = object
    ha_ce.SOURCE_IGNORE = "ignore"

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.callback = lambda fn: fn
    ha_def = types.ModuleType("homeassistant.data_entry_flow")
    ha_def.FlowResult = dict
    ha_def.section = lambda schema, options=None: types.SimpleNamespace(
        schema=schema, options=options or {}
    )
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_sel = types.ModuleType("homeassistant.helpers.selector")
    ha_sel.TextSelectorConfig = lambda **kwargs: types.SimpleNamespace(**kwargs)
    ha_sel.TextSelector = lambda config=None: types.SimpleNamespace(config=config)
    ha_sel.TextSelectorType = types.SimpleNamespace(PASSWORD="password")
    ha_sel.SelectSelectorConfig = lambda **kwargs: types.SimpleNamespace(**kwargs)
    ha_sel.SelectSelector = lambda config=None: types.SimpleNamespace(config=config)
    ha_sel.SelectSelectorMode = types.SimpleNamespace(LIST="list")
    ha_sel.SelectOptionDict = lambda **kwargs: dict(**kwargs)
    ha_net = types.ModuleType("homeassistant.helpers.network")
    ha_net.NoURLAvailableError = RuntimeError
    ha_net.get_url = MagicMock(return_value="http://198.51.100.1:8123")

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]
    pkg_okam.ensure_qr_view = MagicMock()
    pkg_okam.store_qr_svg = MagicMock(return_value="/api/okam_local/qr/test.svg")
    pkg_okam.drop_qr_svg = MagicMock()

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, _INTEGRATION_DIR / rel)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    stubs = {
        "voluptuous": vol_mod,
        "homeassistant": ha,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.data_entry_flow": ha_def,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.selector": ha_sel,
        "homeassistant.helpers.network": ha_net,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
    }
    with patch.dict(sys.modules, stubs):
        _load("custom_components.okam_local.const", "const.py")
        _load("custom_components.okam_local.okam", "okam/__init__.py")
        _load("custom_components.okam_local.okam.cipher", "okam/cipher.py")
        _load("custom_components.okam_local.okam.session", "okam/session.py")
        _load("custom_components.okam_local.okam.commands", "okam/commands.py")
        _load("custom_components.okam_local.okam.discovery", "okam/discovery.py")
        _load("custom_components.okam_local.okam.hlp2p", "okam/hlp2p.py")
        _load("custom_components.okam_local.okam.adopt", "okam/adopt.py")
        _load("custom_components.okam_local.okam.cloud_import", "okam/cloud_import.py")
        _load("custom_components.okam_local.okam.qr", "okam/qr.py")
        bulk_mod = _load("custom_components.okam_local.bulk_setup", "bulk_setup.py")
        _load("custom_components.okam_local.qr_session", "qr_session.py")
        cf_mod = _load("custom_components.okam_local.config_flow", "config_flow.py")
    return bulk_mod, cf_mod


def _make_fake_hass(cf_mod, entries=None, hass_data=None, in_progress=None):
    """Build a minimal fake HA supporting public config_entries.flow.async_init."""
    stored: list[_FakeEntry] = list(entries or [])
    events: list[str] = []

    async def _async_remove(entry_id: str):
        for idx, entry in enumerate(stored):
            if entry.entry_id == entry_id:
                stored.pop(idx)
                return

    async def _async_init(domain: str, *, context=None, data=None):
        assert domain == "okam_local"
        source = (context or {}).get("source")
        assert source == "bulk_entry"
        child = cf_mod.OkamConfigFlow()
        child.hass = hass
        child.context = dict(context or {})
        try:
            res = await child.async_step_bulk_entry(data)
        except _AbortFlow as err:
            return {"type": "abort", "reason": err.reason}
        if res["type"] == "create_entry":
            entry = _FakeEntry(
                entry_id=f"e-{len(stored) + 1}",
                title=res["title"],
                data=res["data"],
                options=res["options"],
                unique_id=res["unique_id"],
                source="bulk_entry",
            )
            stored.append(entry)
            events.append(f"create:{res['data']['host']}")
        return res

    hass = types.SimpleNamespace(
        data={} if hass_data is None else hass_data,
        async_add_executor_job=_exec,
        async_create_task=lambda coro: asyncio.create_task(coro),
        config_entries=types.SimpleNamespace(
            async_entries=lambda _domain: list(stored),
            async_remove=_async_remove,
            in_progress=list(in_progress or []),
            flow=types.SimpleNamespace(async_init=_async_init),
        ),
    )
    return hass, stored, events


async def _exec(fn, *args):
    return fn(*args)


def _schema_field(schema, key: str):
    for k, v in schema.schema.items():
        if k.schema == key:
            return k, v
    raise AssertionError(f"Key {key!r} not found in schema")


class TestBulkSetupHelpers(unittest.IsolatedAsyncioTestCase):
    def test_naming_contiguous_and_zero_padded(self) -> None:
        bulk_mod, _ = _load_modules()
        self.assertEqual(
            bulk_mod.format_camera_names("Yard", 3),
            ["Yard 01", "Yard 02", "Yard 03"],
        )
        names_100 = bulk_mod.format_camera_names("Cam", 100)
        self.assertEqual(names_100[0], "Cam 001")
        self.assertEqual(names_100[-1], "Cam 100")
        self.assertEqual(
            bulk_mod.format_camera_names("   ", 2),
            ["O-KAM Camera 01", "O-KAM Camera 02"],
        )
        self.assertEqual(bulk_mod.format_camera_names("Cam", 0), [])
        # Multi-batch continuation avoids colliding with existing titles
        self.assertEqual(
            bulk_mod.format_camera_names(
                "Camera",
                3,
                existing_names=["Camera 01", "Camera 02", "Front Door", "Camera 05"],
            ),
            ["Camera 06", "Camera 07", "Camera 08"],
        )
        # Ignores non-matching prefixes and >4 digit suffixes
        self.assertEqual(
            bulk_mod.format_camera_names(
                "Yard",
                2,
                existing_names=["Camera 09", "Yard 99999"],
            ),
            ["Yard 01", "Yard 02"],
        )

    def test_label_includes_transport_uid_suffix(self) -> None:
        bulk_mod, _ = _load_modules()
        self.assertEqual(
            bulk_mod.format_camera_label("198.51.100.10", "VPTN-ABCDEF123"),
            "198.51.100.10 (DEF123)",
        )
        self.assertEqual(
            bulk_mod.format_camera_label("198.51.100.11", ""),
            "198.51.100.11",
        )

    def test_payload_unique_id_precedence(self) -> None:
        bulk_mod, _ = _load_modules()
        c_vuid = Credentials(
            host="198.51.100.1",
            owner_password="p",
            user_id="1",
            vuid="V-1",
            transport_uid="T-1",
        )
        self.assertEqual(bulk_mod.payload_unique_id(c_vuid), "V-1")
        c_tuid = Credentials(
            host="198.51.100.2",
            owner_password="p",
            user_id="2",
            vuid="",
            transport_uid="T-2",
        )
        self.assertEqual(bulk_mod.payload_unique_id(c_tuid), "T-2")
        c_host = Credentials(
            host="198.51.100.3",
            owner_password="p",
            user_id="3",
            vuid="",
            transport_uid="",
        )
        self.assertEqual(bulk_mod.payload_unique_id(c_host), "198.51.100.3")

    async def test_classification_bounded_parallel(self) -> None:
        bulk_mod, _ = _load_modules()
        hosts = [f"198.51.100.{i}" for i in range(10, 22)]
        active = 0
        peak = 0

        async def _probe(host: str, tuid: str) -> tuple[str, str]:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            octet = int(host.rsplit(".", 1)[1])
            if octet % 3 == 0:
                return "owned", tuid
            if octet % 5 == 0:
                return "timeout", ""
            return "unbound", tuid or f"VPTN-{octet}"

        unbound, owned, unreachable, uids = await bulk_mod.async_classify_hosts(
            hosts, {"198.51.100.11": "PRESET-11"}, _probe, max_concurrency=3
        )
        self.assertLessEqual(peak, 3)
        self.assertGreaterEqual(peak, 2)
        self.assertEqual(
            unbound,
            [
                "198.51.100.11",
                "198.51.100.13",
                "198.51.100.14",
                "198.51.100.16",
                "198.51.100.17",
                "198.51.100.19",
            ],
        )
        self.assertEqual(
            owned,
            ["198.51.100.12", "198.51.100.15", "198.51.100.18", "198.51.100.21"],
        )
        self.assertEqual(unreachable, ["198.51.100.10", "198.51.100.20"])
        self.assertEqual(uids["198.51.100.11"], "PRESET-11")
        self.assertEqual(uids["198.51.100.13"], "VPTN-13")


class TestBulkEngineAndFlow(unittest.IsolatedAsyncioTestCase):
    async def test_interrupted_binding_recovers_only_on_confirmed_camera(self):
        _, cf = _load_modules()
        host = "192.0.2.75"
        hass, _, _ = _make_fake_hass(cf)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".storage").mkdir()
            hass.config = types.SimpleNamespace(path=root.joinpath)
            path = cf.recovery.record_path(hass, host)
            identity = cf.okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
            factory = MagicMock()
            factory.__enter__.return_value = factory
            factory.request.side_effect = ['result=0;deviceid="cam";', OSError("lost bind reply")]
            with (
                patch.object(cf.okam_adopt, "OkamSession", side_effect=[factory, OSError("offline")]),
                self.assertRaises(OSError),
            ):
                cf.okam_adopt.adopt(host, "1", "Hall", expected=identity, pending_path=path)
            record, saved = cf.recovery.load(path)
            self.assertEqual(record["previous_password"], cf.okam_adopt.factory_credentials(host).owner_password)
            for device in ("replacement", "cam"):
                retry = cf.OkamConfigFlow()
                retry.hass, retry.context = hass, {}
                prompt = await retry.async_step_manual({"host": host})
                self.assertEqual(prompt["step_id"], "recover_adoption")
                bound, verified = MagicMock(), MagicMock()
                bound.__enter__.return_value = bound
                verified.__enter__.return_value = verified
                bound.request.side_effect = [f'result=0;deviceid="{device}";', OSError("lost rotation reply")]
                verified.request.return_value = 'result=0;deviceid="cam";'
                probe = MagicMock()
                probe.__enter__.return_value = probe
                probe.request.side_effect = OSError("still bound")
                _side_effect = (
                    [cf.OkamError("password rejected"), bound, probe]
                    if device == "replacement"
                    else [cf.OkamError("password rejected"), bound, verified]
                )
                with patch.object(
                    cf.okam_adopt, "OkamSession",
                    side_effect=_side_effect,
                ) as login:
                    result = await retry.async_step_recover_adoption({})
                self.assertTrue(path.exists())
                attempts = [c.args[0] for c in login.call_args_list]
                self.assertEqual(attempts[0], saved)
                self.assertEqual(attempts[1].owner_password, record["previous_password"])
                # Token-authenticated attempts always carry the staged token;
                # the final read-only factory-state probe (empty token) only
                # runs after the token path fails and never writes.
                self.assertEqual(attempts[0].login_token, saved.login_token)
                self.assertEqual(attempts[1].login_token, saved.login_token)
                if device == "replacement":
                    # Read-only factory-state probe: factory credentials only.
                    self.assertEqual(attempts[2].login_token, "")
                    self.assertEqual(
                        attempts[2].owner_password,
                        cf.okam_adopt.factory_credentials(host).owner_password,
                    )
                calls = [c.args[0] for c in bound.request.call_args_list]
                if device == "replacement":
                    self.assertEqual(result["reason"], "recovery_unconfirmed")
                    self.assertEqual(calls, ["get_status.cgi"])
                    self.assertEqual(len(attempts), 3)
                    continue
                self.assertEqual(calls, ["get_status.cgi", "set_users.cgi"])
                self.assertEqual(dict(bound.request.call_args.args[1])["pwd3"], saved.owner_password)
                self.assertEqual(attempts[-1], saved)
                self.assertEqual(attempts[-1].login_token, saved.login_token)
                self.assertEqual(verified.request.call_args_list[0].args[0], "get_status.cgi")
                self.assertEqual(result["type"], "create_entry")
                self.assertEqual(result["data"]["owner_password"], saved.owner_password)
                self.assertEqual(result["data"]["login_token"], saved.login_token)

    async def test_recovered_entry_must_reach_disk_before_retirement(self):
        _, cf = _load_modules()
        host = "192.0.2.75"
        creds = cf.Credentials(host, "new", "1", login_token="example", vuid="cam")
        identity = cf.okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
        data = cf.OkamConfigFlow._credential_data(creds, "video", "Hall", "", "")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pending"
            core = path.with_name("core.config_entries")
            cf.recovery.stage(path, identity, creds, "Hall", "video")
            with patch.object(cf.recovery, "_PROCESS", "next-process"):
                def after_refresh():
                    cf.recovery.retire(path, creds, "", "video", "one", data, {})

                after_refresh()
                self.assertTrue(path.exists())
                for entry in (
                    {"entry_id": "other", "data": data},
                    {"entry_id": "one", "data": {**data, "owner_password": "old"}},
                    {"entry_id": "one", "data": data, "options": {"login_token": "old"}},
                ):
                    core.write_text(json.dumps({"data": {"entries": [entry]}}))
                    after_refresh()
                    self.assertTrue(path.exists())
                core.write_text(json.dumps({"data": {"entries": [{"entry_id": "one", "data": data}]}}))
                after_refresh()
                self.assertFalse(path.exists())

    async def test_recover_after_bulk_save_failure_requires_matching_live_identity(self):
        _, cf = _load_modules()
        host = "192.0.2.75"
        hass, stored, _ = _make_fake_hass(cf)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".storage").mkdir()
            hass.config = types.SimpleNamespace(path=root.joinpath)
            flow = cf.OkamConfigFlow()
            flow.hass = hass
            flow._bulk_targets = [(host, "Hall")]
            flow._observations[host] = cf.okam_adopt.AdoptionIdentity(host, device_ids=("cam",))
            with (
                patch.object(cf.okam_adopt, "OkamSession") as factory,
                patch.object(hass.config_entries.flow, "async_init", side_effect=OSError("disk")),
            ):
                session = factory.return_value.__enter__.return_value
                session.request.return_value = 'result=0;deviceid="cam";'
                await flow._async_run_bulk_adopt()
            self.assertEqual(flow._bulk_results[0].status, "failed")
            self.assertEqual(stored, [])
            path = cf.recovery.record_path(hass, host)
            _, saved = cf.recovery.load(path)
            self.assertTrue(saved.login_token)
            for device in ("replacement", "cam"):
                retry = cf.OkamConfigFlow()
                retry.hass, retry.context = hass, {}
                prompt = await retry.async_step_manual({"host": host})
                self.assertEqual(prompt["step_id"], "recover_adoption")
                self.assertNotIn(saved.login_token, str(prompt))
                with patch.object(cf.okam_adopt, "OkamSession") as login:
                    session = login.return_value.__enter__.return_value
                    session.request.return_value = f'result=0;deviceid="{device}";'
                    result = await retry.async_step_recover_adoption({})
                    self.assertEqual([c.args[0] for c in session.request.call_args_list], ["get_status.cgi"])
                self.assertTrue(path.exists())
                if device == "replacement":
                    self.assertEqual(result["reason"], "recovery_unconfirmed")
                else:
                    self.assertEqual(result["type"], "create_entry")
                    self.assertEqual(result["data"]["owner_password"], saved.owner_password)
                    self.assertEqual(result["data"]["login_token"], saved.login_token)

    async def test_bulk_storage_failure_pauses_before_second_rotation(self):
        _, cf = _load_modules()
        flow = cf.OkamConfigFlow()
        flow.hass, _, _ = _make_fake_hass(cf)
        flow._bulk_targets = [("192.0.2.1", "One"), ("192.0.2.2", "Two")]
        flow._bulk_sleep_fn = lambda _: asyncio.sleep(0)
        result = cf.okam_adopt.AdoptionResult(cf.Credentials("192.0.2.1", "new", "1", vuid="cam"))
        with (
            patch.object(cf.okam_adopt, "adopt", return_value=result) as rotate,
            patch.object(flow.hass.config_entries.flow, "async_init", side_effect=OSError("disk")),
        ):
            await flow._async_run_bulk_adopt()
        rotate.assert_called_once()
        self.assertEqual([r.status for r in flow._bulk_results], ["failed", "failed"])

    async def test_engine_persists_before_next_adopt_handles_failures_dedupe_and_rtsp_pending(
        self,
    ) -> None:
        bulk_mod, cf_mod = _load_modules()
        existing = _FakeEntry(
            "e-existing",
            "Existing",
            {"host": "198.51.100.14", "vuid": "V-14", "transport_uid": "T-14"},
            unique_id="V-14",
        )
        hass, stored, events = _make_fake_hass(cf_mod, entries=[existing])
        sleeps: list[float] = []

        async def _fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            events.append(f"sleep:{seconds}")

        targets = [
            ("198.51.100.11", "Yard 01"),  # normal success
            ("198.51.100.12", "Yard 02"),  # adopt fails -> batch continues
            ("198.51.100.13", "Yard 03"),  # rtsp_unlocked=False, empty vuid -> saved & pending
            ("198.51.100.14", "Yard 04"),  # already configured -> skipped
            ("198.51.100.15", "Yard 05"),  # rtsp_unlocked=False, empty vuid & tuid -> host uid
        ]

        async def _prepare(target):
            host, name = target
            events.append(f"adopt:{host}")
            if host == "198.51.100.12":
                raise bulk_mod.BulkPrepareError("could not adopt camera")
            if host == "198.51.100.13":
                creds = Credentials(
                    host=host,
                    owner_password="pw-13",
                    user_id="103",
                    login_token="tok-13",
                    vuid="",
                    transport_uid="T-13",
                )
                return bulk_mod.BulkCameraPayload(
                    host=host,
                    name=name,
                    credentials=creds,
                    rtsp_password="rtsp",
                    local_detection=True,
                    sidebar_panel=True,
                    rtsp_unlocked=False,
                )
            if host == "198.51.100.14":
                creds = Credentials(
                    host=host,
                    owner_password="pw-14",
                    user_id="104",
                    login_token="tok-14",
                    vuid="V-14",
                    transport_uid="T-14",
                )
                return bulk_mod.BulkCameraPayload(host=host, name=name, credentials=creds)
            if host == "198.51.100.15":
                creds = Credentials(
                    host=host,
                    owner_password="pw-15",
                    user_id="105",
                    login_token="tok-15",
                    vuid="",
                    transport_uid="",
                )
                return bulk_mod.BulkCameraPayload(
                    host=host,
                    name=name,
                    credentials=creds,
                    rtsp_unlocked=False,
                )
            creds = Credentials(
                host=host,
                owner_password="pw-11",
                user_id="101",
                login_token="tok-11",
                vuid="V-11",
                transport_uid="T-11",
            )
            return bulk_mod.BulkCameraPayload(
                host=host,
                name=name,
                credentials=creds,
                rtsp_password="rtsp",
                local_detection=True,
                sidebar_panel=False,
                rtsp_unlocked=True,
            )

        results = await bulk_mod.async_run_bulk_engine(
            hass,
            targets,
            prepare_fn=_prepare,
            host_fn=lambda t: t[0],
            name_fn=lambda t: t[1],
            stagger_seconds=0.25,
            max_concurrency=1,
            sleep_fn=_fake_sleep,
        )

        # Strict ordering: camera 11 entry persisted before camera 12 adopt starts, etc.
        self.assertEqual(
            events,
            [
                "adopt:198.51.100.11",
                "create:198.51.100.11",
                "sleep:0.25",
                "adopt:198.51.100.12",
                "sleep:0.25",
                "adopt:198.51.100.13",
                "create:198.51.100.13",
                "sleep:0.25",
                "adopt:198.51.100.14",
                "sleep:0.25",
                "adopt:198.51.100.15",
                "create:198.51.100.15",
            ],
        )
        self.assertEqual(sleeps, [0.25, 0.25, 0.25, 0.25])
        self.assertEqual(
            [r.status for r in results],
            [
                "added",
                "failed",
                "added_rtsp_pending",
                "already_added",
                "added_rtsp_pending",
            ],
        )
        by_host = {e.data["host"]: e for e in stored}
        self.assertEqual(by_host["198.51.100.11"].unique_id, "V-11")
        self.assertEqual(by_host["198.51.100.13"].unique_id, "T-13")
        self.assertTrue(by_host["198.51.100.13"].options["sidebar_panel"])
        self.assertEqual(by_host["198.51.100.15"].unique_id, "198.51.100.15")
        self.assertNotIn("198.51.100.12", by_host)

        summary = bulk_mod.summarize_bulk_results(results)
        self.assertEqual(summary.total_added, 3)
        self.assertEqual(summary.rtsp_pending, 2)
        self.assertEqual(summary.already_added, 1)
        self.assertEqual(summary.failed, 1)
        # Actionable ordering: failed first, then rtsp_pending, then added, then already_added.
        self.assertEqual(
            summary.lines,
            [
                "- **Yard 02** (198.51.100.12) - could not add yet (could not adopt camera)",
                "- **Yard 03** (198.51.100.13) - added (live video pending)",
                "- **Yard 05** (198.51.100.15) - added (live video pending)",
                "- **Yard 01** (198.51.100.11) - added",
                "- **Yard 04** (198.51.100.14) - already in Home Assistant",
            ],
        )

    async def test_engine_reusable_for_pre_prepared_payloads(self) -> None:
        """Future bulk flows (e.g. cloud import) can pass payloads directly."""
        bulk_mod, cf_mod = _load_modules()
        hass, stored, _ = _make_fake_hass(cf_mod)
        payloads = [
            bulk_mod.BulkCameraPayload(
                host="198.51.100.40",
                name="Cloud 01",
                credentials=Credentials(
                    host="198.51.100.40",
                    owner_password="pw-40",
                    user_id="400",
                    login_token="tok-40",
                    vuid="V-40",
                ),
                rtsp_password="rtsp",
                local_detection=False,
            ),
            bulk_mod.BulkCameraPayload(
                host="198.51.100.41",
                name="Cloud 02",
                credentials=Credentials(
                    host="198.51.100.41",
                    owner_password="pw-41",
                    user_id="401",
                    login_token="tok-41",
                    vuid="V-41",
                ),
                rtsp_password="rtsp",
                local_detection=True,
            ),
        ]

        async def _no_sleep(_s: float) -> None:
            pass

        results = await bulk_mod.async_run_bulk_engine(
            hass, payloads, stagger_seconds=0.0, sleep_fn=_no_sleep
        )
        self.assertEqual([r.status for r in results], ["added", "added"])
        self.assertEqual([e.title for e in stored], ["Cloud 01", "Cloud 02"])
        self.assertEqual(stored[0].options, {"local_detection": False})
        self.assertEqual(stored[1].options, {"local_detection": True})

    async def test_bulk_flow_checklist_owned_excluded_defaults_numbering_and_summary(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass_data = {
            cf_mod._SESSION_DEFAULTS_KEY: {
                "rtsp_password": "session-rtsp-pw",
                "motion_alerts": "o_kam_app",
            }
        }
        hass, stored, events = _make_fake_hass(cf_mod, hass_data=hass_data)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        async def _no_sleep(_s: float) -> None:
            pass

        flow._bulk_sleep_fn = _no_sleep

        def _fake_probe(host: str, tuid: str = "", observations=None) -> tuple[str, str]:
            if host == "198.51.100.22":
                return "owned", tuid
            return "unbound", tuid

        with (
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(
                    [
                        "198.51.100.20",
                        "198.51.100.21",
                        "198.51.100.22",
                        "198.51.100.23",
                    ],
                    {},
                    {},
                ),
            ),
            patch.object(
                cf_mod,
                "_safe_discover_hlp2p",
                return_value={"198.51.100.20": "VPTN-AAA111"},
            ),
            patch.object(cf_mod, "_probe_factory_state", side_effect=_fake_probe),
        ):
            # User step shows bulk option when 2+ discovered
            user_form = await flow.async_step_user()
            user_choices = _schema_field(user_form["data_schema"], "host")[1]
            self.assertIn("__bulk__", user_choices)

            # Selecting __bulk__ classifies and shows checklist without owned camera
            sel_form = await flow.async_step_user({"host": "__bulk__"})

        self.assertEqual(sel_form["step_id"], "bulk_select")
        cam_key, cam_sel = _schema_field(sel_form["data_schema"], "cameras")
        option_values = [o["value"] for o in cam_sel.config.options]
        option_labels = {o["value"]: o["label"] for o in cam_sel.config.options}
        self.assertEqual(
            option_values,
            ["198.51.100.20", "198.51.100.21", "198.51.100.23"],
        )
        # Pre-checked unbound only; owned camera excluded and noted in plain text
        self.assertEqual(cam_key.default, option_values)
        self.assertNotIn("198.51.100.22", option_values)
        self.assertEqual(option_labels["198.51.100.20"], "198.51.100.20 (AAA111)")
        self.assertEqual(option_labels["198.51.100.21"], "198.51.100.21")
        self.assertIn("1", sel_form["description_placeholders"]["owned_note"])
        self.assertIn("Import", sel_form["description_placeholders"]["owned_note"])

        # Defaults: session RTSP prefilled, local_detection True, sidebar_panel False, no motion_alerts dropdown
        self.assertEqual(
            _schema_field(sel_form["data_schema"], "rtsp_password")[0].default,
            "session-rtsp-pw",
        )
        self.assertTrue(
            _schema_field(sel_form["data_schema"], "local_detection")[0].default
        )
        self.assertFalse(
            _schema_field(sel_form["data_schema"], "sidebar_panel")[0].default
        )
        self.assertNotIn(
            "motion_alerts",
            [k.schema for k in sel_form["data_schema"].schema],
        )

        # Uncheck middle camera (.21) -> names must be contiguous "Barn 01", "Barn 02"
        adopt_calls: list[tuple[str, str]] = []

        def _fake_adopt(host, user_id, name, area, rtsp_pwd, config, tuid, *extra):
            adopt_calls.append((host, name))
            events.append(f"adopt:{host}")
            if host == "198.51.100.23":
                return AdoptionResult(
                    credentials=Credentials(
                        host=host,
                        owner_password="secret-23",
                        user_id=user_id,
                        login_token="tok-23",
                        vuid="",  # transient post-rotation blip
                        transport_uid=tuid,
                    ),
                    rtsp_unlocked=False,
                )
            return AdoptionResult(
                credentials=Credentials(
                    host=host,
                    owner_password="secret-20",
                    user_id=user_id,
                    login_token="tok-20",
                    vuid="VUID-20",
                    transport_uid=tuid,
                ),
                rtsp_unlocked=True,
            )

        with (
            patch.object(cf_mod.okam_adopt, "adopt", side_effect=_fake_adopt),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            prog = await flow.async_step_bulk_select(
                {
                    "cameras": ["198.51.100.20", "198.51.100.23"],
                    "name_prefix": "Barn",
                    "rtsp_password": "new-shared-rtsp",
                    "local_detection": True,
                    "sidebar_panel": False,
                }
            )
            self.assertEqual(prog["type"], "progress")
            self.assertEqual(prog["step_id"], "bulk_progress")
            self.assertEqual(prog["progress_action"], "bulk_adopting")
            await flow._bulk_task
            done = await flow.async_step_bulk_progress()
            self.assertEqual(done["type"], "progress_done")
            self.assertEqual(done["next_step_id"], "bulk_summary")

        # Contiguous numbering skipped unchecked .21
        self.assertEqual(
            adopt_calls,
            [("198.51.100.20", "Barn 01"), ("198.51.100.23", "Barn 02")],
        )
        # First entry persisted before second adopt began
        self.assertEqual(
            events,
            [
                "adopt:198.51.100.20",
                "create:198.51.100.20",
                "adopt:198.51.100.23",
                "create:198.51.100.23",
            ],
        )
        self.assertEqual(len(stored), 2)
        self.assertEqual(stored[0].title, "Barn 01")
        self.assertEqual(stored[0].options, {"local_detection": True})
        self.assertEqual(stored[1].title, "Barn 02")
        self.assertEqual(stored[1].unique_id, "198.51.100.23")
        # Session default updated with RTSP password only
        self.assertEqual(
            hass_data[cf_mod._SESSION_DEFAULTS_KEY]["rtsp_password"],
            "new-shared-rtsp",
        )

        # Summary shows counts + per-camera lines + live video pending hint
        summary_form = await flow.async_step_bulk_summary()
        self.assertEqual(summary_form["step_id"], "bulk_summary")
        ph = summary_form["description_placeholders"]
        self.assertEqual(ph["added_count"], "2")
        self.assertEqual(ph["rtsp_pending_count"], "1")
        self.assertEqual(ph["already_count"], "0")
        self.assertEqual(ph["failed_count"], "0")
        self.assertIn("Barn 01", ph["details"])
        self.assertIn("Barn 02", ph["details"])
        self.assertIn("live video pending", ph["details"])
        self.assertIn("Enable RTSP / ONVIF", ph["pending_hint"])

        # Tapping Done ends parent flow cleanly
        end = await flow.async_step_bulk_summary({})
        self.assertEqual(end["type"], "abort")
        self.assertEqual(end["reason"], "bulk_done")

    async def test_single_unbound_routes_to_streamlined_adopt_only_when_no_owned(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)

        # 1 unbound + 0 owned -> streamlined adopt_unbound shortcut.
        flow_only_unbound = cf_mod.OkamConfigFlow()
        flow_only_unbound.hass = hass
        flow_only_unbound.context = {}
        flow_only_unbound._discovered = ["198.51.100.30"]
        flow_only_unbound._discovery_done = True

        with patch.object(
            cf_mod,
            "_probe_factory_state",
            return_value=("unbound", ""),
        ):
            res_direct = await flow_only_unbound.async_step_bulk_scan()

        self.assertEqual(res_direct["type"], "form")
        self.assertEqual(res_direct["step_id"], "adopt_unbound")
        self.assertEqual(flow_only_unbound._selected_host, "198.51.100.30")

        # 1 unbound + 1 owned -> bulk_select with owned_note visible.
        flow_with_owned = cf_mod.OkamConfigFlow()
        flow_with_owned.hass = hass
        flow_with_owned.context = {}
        flow_with_owned._discovered = ["198.51.100.30", "198.51.100.31"]
        flow_with_owned._discovery_done = True

        with patch.object(
            cf_mod,
            "_probe_factory_state",
            side_effect=lambda h, t="", observations=None: (
                ("unbound", t) if h == "198.51.100.30" else ("owned", t)
            ),
        ):
            res_select = await flow_with_owned.async_step_bulk_scan()

        self.assertEqual(res_select["type"], "form")
        self.assertEqual(res_select["step_id"], "bulk_select")
        self.assertIn("1", res_select["description_placeholders"]["owned_note"])
        self.assertIn("Import", res_select["description_placeholders"]["owned_note"])

        # 1 unbound + 1 unreachable -> bulk_select with unreachable_note visible.
        flow_with_unreachable = cf_mod.OkamConfigFlow()
        flow_with_unreachable.hass = hass
        flow_with_unreachable.context = {}
        flow_with_unreachable._discovered = ["198.51.100.30", "198.51.100.32"]
        flow_with_unreachable._discovery_done = True

        with patch.object(
            cf_mod,
            "_probe_factory_state",
            side_effect=lambda h, t="", observations=None: (
                ("unbound", t) if h == "198.51.100.30" else ("timeout", "")
            ),
        ):
            res_unreach = await flow_with_unreachable.async_step_bulk_scan()

        self.assertEqual(res_unreach["type"], "form")
        self.assertEqual(res_unreach["step_id"], "bulk_select")
        self.assertIn("1", res_unreach["description_placeholders"]["unreachable_note"])

    async def test_bulk_select_requires_at_least_one_and_adopt_failure_continues(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, stored, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._bulk_unbound = ["198.51.100.50", "198.51.100.51"]
        flow._bulk_owned = []
        flow._bulk_unreachable = []

        async def _no_sleep(_s: float) -> None:
            pass

        flow._bulk_sleep_fn = _no_sleep

        err_form = await flow.async_step_bulk_select(
            {"cameras": [], "name_prefix": "Cam"}
        )
        self.assertEqual(err_form["step_id"], "bulk_select")
        self.assertEqual(err_form["errors"], {"cameras": "select_at_least_one"})

        def _fail_first(host, user_id, name, area, rtsp_pwd, config, tuid, *extra):
            if host == "198.51.100.50":
                raise OkamError("boom")
            return AdoptionResult(
                credentials=Credentials(
                    host=host,
                    owner_password="secret",
                    user_id=user_id,
                    login_token="tok",
                    vuid="V-51",
                ),
                rtsp_unlocked=True,
            )

        with (
            patch.object(cf_mod.okam_adopt, "adopt", side_effect=_fail_first),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            await flow.async_step_bulk_select(
                {
                    "cameras": ["198.51.100.50", "198.51.100.51"],
                    "name_prefix": "Cam",
                }
            )
            await flow._bulk_task
            done = await flow.async_step_bulk_progress()

        self.assertEqual(done["next_step_id"], "bulk_summary")
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].data["host"], "198.51.100.51")

    def test_strings_have_no_urls_and_en_matches(self) -> None:
        strings_raw = (_INTEGRATION_DIR / "strings.json").read_bytes()
        en_raw = (_INTEGRATION_DIR / "translations" / "en.json").read_bytes()
        self.assertEqual(strings_raw, en_raw)
        strings = json.loads(strings_raw)
        bulk_steps = {
            k: v
            for k, v in strings["config"]["step"].items()
            if k.startswith("bulk_") or k == "fleet_discovery_confirm"
        }
        serialized = json.dumps(bulk_steps)
        self.assertNotIn("http://", serialized)
        self.assertNotIn("https://", serialized)
        self.assertIn("bulk_adopting", strings["config"]["progress"])
        self.assertIn("bulk_done", strings["config"]["abort"])

    async def test_bulk_entry_tolerates_enum_result_type_in_progress_discovery_and_ignore_stub(
        self,
    ) -> None:
        import enum

        bulk_mod, cf_mod = _load_modules()

        class _LegacyResultType(str, enum.Enum):
            CREATE_ENTRY = "create_entry"
            ABORT = "abort"

        payload = bulk_mod.BulkCameraPayload(
            host="198.51.100.60",
            name="Gate 01",
            credentials=Credentials(
                host="198.51.100.60",
                owner_password="pw",
                user_id="601",
                login_token="tok",
                vuid="V-60",
                transport_uid="T-60",
            ),
        )

        async def _enum_init(_domain, *, context=None, data=None):
            return {"type": _LegacyResultType.CREATE_ENTRY}

        res_enum = await bulk_mod.async_create_bulk_entry(
            None, payload, flow_init_fn=_enum_init
        )
        self.assertEqual(res_enum.status, "added")

        # Sitting discovery card with matching unique_id must NOT abort bulk_entry
        ignored_stub = _FakeEntry(
            "e-ign",
            "Ignored",
            {},
            unique_id="V-61",
            source="ignore",
        )
        hass, stored, _ = _make_fake_hass(
            cf_mod,
            entries=[ignored_stub],
            in_progress=[
                {"context": {"unique_id": "V-60"}},
                {"context": {"unique_id": "V-61"}},
            ],
        )
        res1 = await bulk_mod.async_create_bulk_entry(hass, payload)
        self.assertEqual(res1.status, "added")

        payload2 = bulk_mod.BulkCameraPayload(
            host="198.51.100.61",
            name="Gate 02",
            credentials=Credentials(
                host="198.51.100.61",
                owner_password="pw2",
                user_id="602",
                login_token="tok2",
                vuid="V-61",
            ),
        )
        res2 = await bulk_mod.async_create_bulk_entry(hass, payload2)
        self.assertEqual(res2.status, "added")
        self.assertEqual([e.unique_id for e in stored], ["V-60", "V-61"])
        self.assertTrue(all(e.source != "ignore" for e in stored))

    async def test_sidebar_panel_written_only_to_first_succeeded_camera_and_race_skips_adopt(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        existing = _FakeEntry(
            "e-old",
            "Yard 01",
            {"host": "198.51.100.70"},
            unique_id="V-OLD",
        )
        hass, stored, _ = _make_fake_hass(cf_mod, entries=[existing])
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._bulk_unbound = [
            "198.51.100.71",  # fails adopt -> should not consume sidebar slot
            "198.51.100.72",  # configured in a race before adopt -> skip adopt
            "198.51.100.73",  # first success -> gets sidebar_panel=True
            "198.51.100.74",  # second success -> sidebar_panel omitted/False
        ]
        flow._bulk_owned = []
        flow._bulk_unreachable = []

        async def _no_sleep(_s: float) -> None:
            pass

        flow._bulk_sleep_fn = _no_sleep

        # Validation error preserves submitted selection instead of re-checking all
        err_form = await flow.async_step_bulk_select(
            {"cameras": ["198.51.100.73"], "name_prefix": "   "}
        )
        self.assertEqual(err_form["errors"], {"name_prefix": "invalid_input"})
        self.assertEqual(
            _schema_field(err_form["data_schema"], "cameras")[0].default,
            ["198.51.100.73"],
        )

        # Simulate another tab adding .72 before bulk run touches it
        adopted_hosts: list[str] = []

        def _fake_adopt(host, user_id, name, area, rtsp_pwd, config, tuid, *extra):
            adopted_hosts.append(host)
            if host == "198.51.100.71":
                stored.append(
                    _FakeEntry(
                        "e-race",
                        "Race Cam",
                        {"host": "198.51.100.72"},
                        unique_id="V-72",
                    )
                )
                raise OkamError("offline")
            return AdoptionResult(
                credentials=Credentials(
                    host=host,
                    owner_password="secret",
                    user_id=user_id,
                    login_token="tok",
                    vuid=f"V-{host.rsplit('.', 1)[1]}",
                ),
                rtsp_unlocked=True,
            )

        with (
            patch.object(cf_mod.okam_adopt, "adopt", side_effect=_fake_adopt),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            await flow.async_step_bulk_select(
                {
                    "cameras": list(flow._bulk_unbound),
                    "name_prefix": "Yard",
                    "sidebar_panel": True,
                }
            )
            await flow._bulk_task

        # .72 was never passed to adopt() because pre-adopt race check caught it
        self.assertNotIn("198.51.100.72", adopted_hosts)
        # Existing "Yard 01" pushed new batch to start at "Yard 02"
        by_host = {e.data["host"]: e for e in stored}
        self.assertEqual(by_host["198.51.100.73"].title, "Yard 04")
        self.assertTrue(by_host["198.51.100.73"].options.get("sidebar_panel"))
        self.assertEqual(by_host["198.51.100.74"].title, "Yard 05")
        self.assertFalse(by_host["198.51.100.74"].options.get("sidebar_panel", False))
        self.assertEqual(
            [r.status for r in flow._bulk_results],
            ["failed", "already_added", "added", "added"],
        )

    async def test_cancel_mid_adopt_persists_in_flight_camera_and_stops_rest(
        self,
    ) -> None:
        bulk_mod, cf_mod = _load_modules()
        hass, stored, events = _make_fake_hass(cf_mod)
        started_first = asyncio.Event()
        release_first = asyncio.Event()

        async def _prepare(target):
            host, name = target
            events.append(f"adopt:{host}")
            if host == "198.51.100.80":
                started_first.set()
                await release_first.wait()
            return bulk_mod.BulkCameraPayload(
                host=host,
                name=name,
                credentials=Credentials(
                    host=host,
                    owner_password="pw",
                    user_id="801",
                    login_token="tok",
                    vuid=f"V-{host.rsplit('.', 1)[1]}",
                ),
            )

        async def _no_sleep(_s: float) -> None:
            pass

        task = asyncio.create_task(
            bulk_mod.async_run_bulk_engine(
                hass,
                [("198.51.100.80", "Cam 01"), ("198.51.100.81", "Cam 02")],
                prepare_fn=_prepare,
                host_fn=lambda t: t[0],
                name_fn=lambda t: t[1],
                stagger_seconds=0.0,
                max_concurrency=1,
                sleep_fn=_no_sleep,
            )
        )
        await started_first.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        # Release the in-flight adoption and let its shielded commit finish
        release_first.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        self.assertEqual([e.data["host"] for e in stored], ["198.51.100.80"])
        self.assertEqual(events, ["adopt:198.51.100.80", "create:198.51.100.80"])


if __name__ == "__main__":
    unittest.main()
