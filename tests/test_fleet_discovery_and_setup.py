"""Unit tests for unified discovery, fleet collapse, adoption ordering,
poll de-phasing, and in-memory session defaults (mocked only, no camera I/O).
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_ROOT = Path(__file__).resolve().parents[1]
_INTEGRATION_DIR = _ROOT / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.adopt import AdoptionResult  # noqa: E402
from okam.discovery import filter_unconfigured_cameras, merge_discovery  # noqa: E402
from okam.session import Credentials  # noqa: E402


class _FakeEntry:
    def __init__(
        self,
        entry_id: str,
        data: dict,
        options: dict | None = None,
        disabled_by: str | None = None,
        unique_id: str | None = None,
        source: str = "user",
    ) -> None:
        self.entry_id = entry_id
        self.data = dict(data)
        self.options = dict(options or {})
        self.disabled_by = disabled_by
        self.unique_id = unique_id
        self.source = source


def _load_init_mod():
    """Load custom_components.okam_local.__init__ with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
    ha_ce.ConfigEntry = object
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.Platform = types.SimpleNamespace(
        CAMERA="camera",
        LIGHT="light",
        NUMBER="number",
        SWITCH="switch",
        SELECT="select",
        TEXT="text",
        BUTTON="button",
        SENSOR="sensor",
        BINARY_SENSOR="binary_sensor",
        IMAGE="image",
    )
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_core.ServiceCall = object
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = Exception
    ha_exc.ConfigEntryNotReady = Exception
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_cv.make_entity_service_schema = lambda s: s
    ha_cv.boolean = bool
    ha_cv.string = str
    ha_df = types.ModuleType("homeassistant.helpers.discovery_flow")
    ha_df.async_create_flow = MagicMock()
    ha_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_track_time_interval = MagicMock()

    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.web = MagicMock()
    vol_mod = types.ModuleType("voluptuous")
    vol_mod.Required = lambda x: x
    vol_mod.Optional = lambda x, default=None: x
    vol_mod.In = lambda x: x
    vol_mod.All = lambda *a: a
    vol_mod.Coerce = lambda x: x
    vol_mod.Range = lambda **kw: kw
    vol_mod.Length = lambda **kw: kw

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, _INTEGRATION_DIR / rel)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object
    ld_mod = types.ModuleType("custom_components.okam_local.local_detection")
    ld_mod.LocalDetectionManager = object
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32

    stubs: dict[str, types.ModuleType] = {
        "aiohttp": aiohttp_mod,
        "voluptuous": vol_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.http": ha_http,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.config_validation": ha_cv,
        "homeassistant.helpers.discovery_flow": ha_df,
        "homeassistant.helpers.entity_registry": ha_er,
        "homeassistant.helpers.event": ha_event,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.local_detection": ld_mod,
        "custom_components.okam_local.okam.nvr": nvr_mod,
    }
    with patch.dict(sys.modules, stubs):
        _load("custom_components.okam_local.const", "const.py")
        _load("custom_components.okam_local.okam", "okam/__init__.py")
        _load("custom_components.okam_local.okam.cipher", "okam/cipher.py")
        _load("custom_components.okam_local.okam.session", "okam/session.py")
        _load("custom_components.okam_local.okam.discovery", "okam/discovery.py")
        _load("custom_components.okam_local.bulk_setup", "bulk_setup.py")
        _load("custom_components.okam_local.qr_session", "qr_session.py")
        spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local",
            _INTEGRATION_DIR / "__init__.py",
            submodule_search_locations=[str(_INTEGRATION_DIR)],
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules["custom_components.okam_local"] = mod
        spec.loader.exec_module(mod)
    return mod, ha_df


def _load_config_flow_mod():
    """Load custom_components.okam_local.config_flow with minimal HA stubs."""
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

    class _AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    class _Flow:
        def __init__(self) -> None:
            self.context: dict = {}
            self._unique_id: str | None = None
            self._entries: list = []
            self._in_progress: list = []

        async def async_set_unique_id(self, unique_id: str, *, raise_on_progress: bool = True):
            self._unique_id = unique_id
            self.context["unique_id"] = unique_id
            for entry in self._entries:
                if getattr(entry, "unique_id", None) == unique_id:
                    return entry
            return None

        def _abort_if_unique_id_configured(self) -> None:
            for entry in self._entries:
                if getattr(entry, "unique_id", None) == self._unique_id:
                    raise _AbortFlow("already_configured")

        def _async_current_entries(self):
            return list(self._entries)

        def _async_in_progress(self):
            return list(self._in_progress)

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

        def async_create_entry(self, *, title, data, options=None):
            return {
                "type": "create_entry",
                "title": title,
                "data": data,
                "options": options,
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
        _load("custom_components.okam_local.bulk_setup", "bulk_setup.py")
        _load("custom_components.okam_local.qr_session", "qr_session.py")
        cf_mod = _load("custom_components.okam_local.config_flow", "config_flow.py")
    return cf_mod, _AbortFlow


def _load_coordinator_mod():
    """Load custom_components.okam_local.coordinator with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = Exception
    ha_exc.ConfigEntryNotReady = Exception
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_call_later = MagicMock()
    ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")

    class _FakeCoordinator:
        @classmethod
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, hass, logger, *, config_entry, name, update_interval):
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval

    ha_uc.DataUpdateCoordinator = _FakeCoordinator
    ha_uc.UpdateFailed = RuntimeError

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, _INTEGRATION_DIR / rel)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    stubs = {
        "homeassistant": ha,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.update_coordinator": ha_uc,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
    }
    with patch.dict(sys.modules, stubs):
        const_mod = _load("custom_components.okam_local.const", "const.py")
        _load("custom_components.okam_local.okam", "okam/__init__.py")
        _load("custom_components.okam_local.okam.cipher", "okam/cipher.py")
        _load("custom_components.okam_local.okam.session", "okam/session.py")
        _load("custom_components.okam_local.okam.commands", "okam/commands.py")
        _load("custom_components.okam_local.okam.nvr", "okam/nvr.py")
        _load("custom_components.okam_local.okam.onvif", "okam/onvif.py")
        coord_mod = _load("custom_components.okam_local.coordinator", "coordinator.py")
    return coord_mod, const_mod


async def _exec(fn, *args):
    return fn(*args)


def _schema_defaults(schema) -> dict[str, object]:
    return {k.schema: k.default for k in schema.schema}


def _schema_choices(schema, key: str) -> dict:
    for k, v in schema.schema.items():
        if k.schema == key:
            return dict(v)
    raise AssertionError(f"Key {key!r} not found in schema")


class TestDiscoveryMergeAndFilter(unittest.TestCase):
    def test_merge_and_dedupe_by_transport_uid(self) -> None:
        hosts, uids = merge_discovery(
            ["198.51.100.12", "198.51.100.10"],
            {
                "198.51.100.10": "VPTN-001",
                "198.51.100.11": "VPTN-001",  # duplicate UID on second IP
                "198.51.100.13": "VPTN-002",
            },
        )
        self.assertEqual(hosts, ["198.51.100.10", "198.51.100.12", "198.51.100.13"])
        self.assertEqual(
            uids,
            {"198.51.100.10": "VPTN-001", "198.51.100.13": "VPTN-002"},
        )

    def test_filter_skips_configured_by_host_and_uid(self) -> None:
        hosts, uids = filter_unconfigured_cameras(
            ["198.51.100.10", "198.51.100.11", "198.51.100.12", "198.51.100.13"],
            {
                "198.51.100.11": "VPTN-MOVED",  # configured at old IP
                "198.51.100.12": "VUID-KNOWN",  # matches entry vuid
                "198.51.100.13": "VPTN-NEW",
            },
            configured_hosts={"198.51.100.10"},
            configured_uids={"VPTN-MOVED", "VUID-KNOWN"},
        )
        self.assertEqual(hosts, ["198.51.100.13"])
        self.assertEqual(uids, {"198.51.100.13": "VPTN-NEW"})


class TestBackgroundDiscovery(unittest.IsolatedAsyncioTestCase):
    def _make_hass(self, entries):
        return types.SimpleNamespace(
            data={},
            async_add_executor_job=_exec,
            config_entries=types.SimpleNamespace(
                async_entries=lambda _domain: list(entries)
            ),
        )

    async def test_merges_both_transports_skips_configured_by_uid_and_keys_by_uid(
        self,
    ) -> None:
        init_mod, df_mod = _load_init_mod()
        df_mod.async_create_flow.reset_mock()
        entries = [
            _FakeEntry(
                "e1",
                {"host": "198.51.100.10", "transport_uid": "VPTN-OLD"},
            ),
            _FakeEntry(
                "e2",
                {"host": "198.51.100.99", "transport_uid": "VPTN-MOVED", "vuid": "V-2"},
            ),
        ]
        hass = self._make_hass(entries)
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(["198.51.100.10", "198.51.100.20"], {}, {}),
            ),
            patch.object(
                init_mod,
                "discover_hlp2p",
                return_value={
                    "198.51.100.21": "VPTN-MOVED",  # IP changed; must skip
                    "198.51.100.22": "VPTN-NEW",
                    "198.51.100.23": "VPTN-NEW",  # duplicate UID; must dedupe
                },
            ),
        ):
            await init_mod._async_discover_cameras(hass)

        self.assertEqual(df_mod.async_create_flow.call_count, 2)
        payloads = [call.kwargs["data"] for call in df_mod.async_create_flow.call_args_list]
        self.assertEqual(
            payloads,
            [
                {"host": "198.51.100.20"},
                {"host": "198.51.100.22", "transport_uid": "VPTN-NEW"},
            ],
        )

    async def test_three_unknown_create_individual_flows_four_collapse_to_fleet(
        self,
    ) -> None:
        init_mod, df_mod = _load_init_mod()
        hass = self._make_hass(
            [_FakeEntry("e1", {"host": "198.51.100.1", "vuid": "V-1"})]
        )

        # 3 unknown -> 3 individual flows
        df_mod.async_create_flow.reset_mock()
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(["198.51.100.1", "198.51.100.10", "198.51.100.11"], {}, {}),
            ),
            patch.object(
                init_mod,
                "discover_hlp2p",
                return_value={"198.51.100.12": "VPTN-12"},
            ),
        ):
            await init_mod._async_discover_cameras(hass)
        self.assertEqual(df_mod.async_create_flow.call_count, 3)
        for call in df_mod.async_create_flow.call_args_list:
            self.assertNotIn("fleet", call.kwargs["data"])

        # 4 unknown -> 1 fleet flow with configured filtered out
        df_mod.async_create_flow.reset_mock()
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(
                    [
                        "198.51.100.1",
                        "198.51.100.10",
                        "198.51.100.11",
                        "198.51.100.12",
                    ],
                    {},
                    {},
                ),
            ),
            patch.object(
                init_mod,
                "discover_hlp2p",
                return_value={"198.51.100.13": "VPTN-13"},
            ),
        ):
            await init_mod._async_discover_cameras(hass)
        self.assertEqual(df_mod.async_create_flow.call_count, 1)
        data = df_mod.async_create_flow.call_args.kwargs["data"]
        self.assertEqual(
            data,
            {
                "fleet": True,
                "hosts": [
                    "198.51.100.10",
                    "198.51.100.11",
                    "198.51.100.12",
                    "198.51.100.13",
                ],
                "hlp2p_uids": {"198.51.100.13": "VPTN-13"},
            },
        )

    async def test_one_transport_error_does_not_block_other(self) -> None:
        init_mod, df_mod = _load_init_mod()
        df_mod.async_create_flow.reset_mock()
        hass = self._make_hass([])
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                side_effect=OSError("no pppp"),
            ),
            patch.object(
                init_mod,
                "discover_hlp2p",
                return_value={"198.51.100.30": "VPTN-30"},
            ),
        ):
            await init_mod._async_discover_cameras(hass)
        self.assertEqual(df_mod.async_create_flow.call_count, 1)
        self.assertEqual(
            df_mod.async_create_flow.call_args.kwargs["data"],
            {"host": "198.51.100.30", "transport_uid": "VPTN-30"},
        )

    async def test_ignored_single_entries_do_not_inflate_fleet_discovery_threshold(
        self,
    ) -> None:
        init_mod, df_mod = _load_init_mod()
        df_mod.async_create_flow.reset_mock()
        hass = self._make_hass(
            [
                _FakeEntry("ign1", {}, unique_id="198.51.100.10", source="ignore"),
                _FakeEntry("ign2", {}, unique_id="198.51.100.11", source="ignore"),
                _FakeEntry("ign3", {}, unique_id="VPTN-12", source="ignore"),
            ]
        )
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(["198.51.100.10", "198.51.100.11", "198.51.100.40"], {}, {}),
            ),
            patch.object(
                init_mod,
                "discover_hlp2p",
                return_value={"198.51.100.12": "VPTN-12"},
            ),
        ):
            await init_mod._async_discover_cameras(hass)
        # 3 ignored + 1 new must yield 1 single card for the new camera, not a fleet card.
        self.assertEqual(df_mod.async_create_flow.call_count, 1)
        self.assertEqual(
            df_mod.async_create_flow.call_args.kwargs["data"],
            {"host": "198.51.100.40"},
        )


class TestConfigFlowPhase1(unittest.IsolatedAsyncioTestCase):
    def _make_flow(self, entries=None, hass_data=None):
        cf_mod, _ = _load_config_flow_mod()
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow._unique_id = None
        flow._in_progress = []
        flow._entries = list(entries or [])

        def update(entry, **values):
            vars(entry).update(values)

        async def reload(entry_id):
            return True

        flow.hass = types.SimpleNamespace(
            data={} if hass_data is None else hass_data,
            config_entries=types.SimpleNamespace(
                async_entries=lambda domain: flow._entries,
                async_update_entry=update, async_reload=reload,
            ),
            async_add_executor_job=_exec,
        )
        return cf_mod, flow

    async def test_integration_discovery_single_keys_by_uid_and_skips_configured(
        self,
    ) -> None:
        _, flow = self._make_flow(
            entries=[
                _FakeEntry(
                    "e1",
                    {"host": "198.51.100.5", "transport_uid": "VPTN-5", "vuid": "V-5"},
                )
            ]
        )
        # Same UID at a new IP must abort already_configured
        res = await flow.async_step_integration_discovery(
            {"host": "198.51.100.55", "transport_uid": "VPTN-5"}
        )
        self.assertEqual(res["type"], "abort")
        self.assertEqual(res["reason"], "already_configured")

        # Unknown camera with UID sets unique_id to transport_uid
        _, flow2 = self._make_flow()
        res2 = await flow2.async_step_integration_discovery(
            {"host": "198.51.100.60", "transport_uid": "VPTN-60"}
        )
        self.assertEqual(res2["type"], "form")
        self.assertEqual(res2["step_id"], "discovery_confirm")
        self.assertEqual(flow2._unique_id, "VPTN-60")
        self.assertEqual(flow2._hlp2p_uids["198.51.100.60"], "VPTN-60")

    async def test_fleet_discovery_confirm_filters_and_routes_to_user_picker(
        self,
    ) -> None:
        cf_mod, flow = self._make_flow(
            entries=[_FakeEntry("e1", {"host": "198.51.100.10", "vuid": "V-10"})]
        )
        res = await flow.async_step_integration_discovery(
            {
                "fleet": True,
                "hosts": [
                    "198.51.100.10",
                    "198.51.100.11",
                    "198.51.100.12",
                    "198.51.100.13",
                    "198.51.100.14",
                ],
                "hlp2p_uids": {"198.51.100.11": "VPTN-11"},
            }
        )
        self.assertEqual(res["type"], "form")
        self.assertEqual(res["step_id"], "fleet_discovery_confirm")
        self.assertEqual(res["description_placeholders"]["count"], "4")
        self.assertEqual(flow._unique_id, cf_mod.FLEET_DISCOVERY_UNIQUE_ID)

        # User adds another camera before clicking submit -> re-filtered
        # fleet_discovery_confirm routes into bulk_scan -> bulk_select
        # without re-running broadcast discovery.
        flow._entries.append(_FakeEntry("e2", {"host": "198.51.100.12"}))
        with (
            patch.object(cf_mod, "_safe_discover") as pppp_mock,
            patch.object(cf_mod, "_safe_discover_hlp2p") as hlp_mock,
            patch.object(
                cf_mod,
                "_probe_factory_state",
                side_effect=lambda h, t="", observations=None: ("unbound", t),
            ),
        ):
            res2 = await flow.async_step_fleet_discovery_confirm({})
        pppp_mock.assert_not_called()
        hlp_mock.assert_not_called()
        self.assertEqual(res2["type"], "form")
        self.assertEqual(res2["step_id"], "bulk_select")
        cam_field = next(
            v for k, v in res2["data_schema"].schema.items() if k.schema == "cameras"
        )
        values = [opt["value"] for opt in cam_field.config.options]
        self.assertIn("198.51.100.11", values)
        self.assertIn("198.51.100.13", values)
        self.assertIn("198.51.100.14", values)
        self.assertNotIn("198.51.100.10", values)
        self.assertNotIn("198.51.100.12", values)

    async def test_fleet_discovery_respects_ignore_in_progress_and_all_configured(
        self,
    ) -> None:
        cf_mod, abort_exc = _load_config_flow_mod()
        # Ignored fleet card has an entry with unique_id == FLEET_DISCOVERY_UNIQUE_ID
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow._unique_id = None
        flow._in_progress = []
        flow._entries = [
            _FakeEntry("ign-1", {}, unique_id=cf_mod.FLEET_DISCOVERY_UNIQUE_ID)
        ]
        flow.hass = types.SimpleNamespace(data={}, async_add_executor_job=_exec)
        with self.assertRaises(abort_exc) as ctx:
            await flow.async_step_integration_discovery(
                {
                    "fleet": True,
                    "hosts": [
                        "198.51.100.10",
                        "198.51.100.11",
                        "198.51.100.12",
                        "198.51.100.13",
                    ],
                    "hlp2p_uids": {},
                }
            )
        self.assertEqual(ctx.exception.reason, "already_configured")

        # Already in progress fleet card aborts already_in_progress
        _, flow_dup = self._make_flow()
        flow_dup._in_progress = [
            {"context": {"unique_id": cf_mod.FLEET_DISCOVERY_UNIQUE_ID}}
        ]
        res_dup = await flow_dup.async_step_integration_discovery(
            {
                "fleet": True,
                "hosts": [
                    "198.51.100.10",
                    "198.51.100.11",
                    "198.51.100.12",
                    "198.51.100.13",
                ],
                "hlp2p_uids": {},
            }
        )
        self.assertEqual(res_dup["type"], "abort")
        self.assertEqual(res_dup["reason"], "already_in_progress")

        # All cameras configured before clicking Submit on fleet_discovery_confirm -> abort
        _, flow_done = self._make_flow()
        hosts = [
            "198.51.100.10",
            "198.51.100.11",
            "198.51.100.12",
            "198.51.100.13",
        ]
        res_open = await flow_done.async_step_integration_discovery(
            {"fleet": True, "hosts": hosts, "hlp2p_uids": {}}
        )
        self.assertEqual(res_open["step_id"], "fleet_discovery_confirm")
        flow_done._entries = [
            _FakeEntry(f"e-{i}", {"host": h}) for i, h in enumerate(hosts)
        ]
        res_sub = await flow_done.async_step_fleet_discovery_confirm({})
        self.assertEqual(res_sub["type"], "abort")
        self.assertEqual(res_sub["reason"], "already_configured")

    async def test_qr_show_uses_both_transports_and_never_probes_configured(
        self,
    ) -> None:
        import asyncio

        cf_mod, flow = self._make_flow(
            entries=[
                _FakeEntry(
                    "e1",
                    {"host": "198.51.100.10", "transport_uid": "VPTN-CFG"},
                )
            ]
        )
        probed: list[tuple[str, str]] = []
        probed_done = asyncio.Event()

        def _fake_probe(host: str, tuid: str = "", observations=None) -> tuple[str, str]:
            probed.append((host, tuid))
            probed_done.set()
            return ("owned", tuid)

        async def _stop_after_scan(_sec):
            if flow._qr_session is not None:
                flow._qr_session.request_stop()

        flow.hass.async_create_task = asyncio.create_task
        flow._qr_token = "tok-fleet-qr"
        flow._qr_name_prefix = "Camera"
        flow._qr_rtsp_password = "888888"
        flow._qr_sleep_fn = _stop_after_scan

        with (
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.10"], {}, {}),
            ),
            patch.object(
                cf_mod,
                "_safe_discover_hlp2p",
                return_value={
                    "198.51.100.11": "VPTN-CFG",  # configured UID on new IP
                    "198.51.100.20": "VPTN-NEW",
                    "198.51.100.21": "VPTN-NEW",  # duplicate UID
                },
            ),
            patch.object(cf_mod, "_probe_factory_state", side_effect=_fake_probe),
        ):
            res_show = await flow.async_step_qr_show()
            self.assertEqual(res_show["type"], "form")
            self.assertEqual(res_show["step_id"], "qr_show")
            await asyncio.wait_for(probed_done.wait(), timeout=2.0)
            res = await flow.async_step_qr_show({})

        self.assertEqual(res["type"], "form")
        self.assertEqual(res["step_id"], "qr_summary")
        self.assertEqual(probed, [("198.51.100.20", "VPTN-NEW")])
        self.assertEqual(res["description_placeholders"]["added_count"], "0")

    async def test_stock_app_instructions_uses_both_transports_and_filters_configured(
        self,
    ) -> None:
        cf_mod, flow = self._make_flow(
            entries=[_FakeEntry("e1", {"host": "198.51.100.10", "vuid": "V-10"})]
        )
        with (
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.10", "198.51.100.20"], {}, {}),
            ),
            patch.object(
                cf_mod,
                "_safe_discover_hlp2p",
                return_value={"198.51.100.21": "VPTN-21"},
            ),
        ):
            res = await flow.async_step_stock_app_instructions({})

        self.assertEqual(res["type"], "form")
        self.assertEqual(res["step_id"], "user")
        choices = _schema_choices(res["data_schema"], "host")
        self.assertNotIn("198.51.100.10", choices)
        self.assertIn("198.51.100.20", choices)
        self.assertIn("198.51.100.21", choices)

    async def test_user_picker_excludes_configured_after_manual_subnet_scan(
        self,
    ) -> None:
        cf_mod, flow = self._make_flow(
            entries=[
                _FakeEntry(
                    "e1",
                    {"host": "192.168.20.10", "transport_uid": "VPTN-CFG"},
                )
            ]
        )
        with patch.object(
            cf_mod,
            "_safe_discover_subnet_with_details",
            return_value=(
                ["192.168.20.10", "192.168.20.11", "192.168.20.12"],
                {"192.168.20.11": "VPTN-CFG", "192.168.20.12": "VPTN-NEW"},
                {},
                {},
            ),
        ):
            res = await flow.async_step_manual({"host": "192.168.20.0/24"})

        self.assertEqual(res["type"], "form")
        self.assertEqual(res["step_id"], "user")
        choices = _schema_choices(res["data_schema"], "host")
        self.assertNotIn("192.168.20.10", choices)
        self.assertNotIn("192.168.20.11", choices)
        self.assertIn("192.168.20.12", choices)

        # Subnet containing ONLY configured cameras returns subnet_all_configured
        with patch.object(
            cf_mod,
            "_safe_discover_subnet_with_details",
            return_value=(["192.168.20.10"], {}, {}, {}),
        ):
            res2 = await flow.async_step_manual({"host": "192.168.20.0/24"})
        self.assertEqual(res2["type"], "form")
        self.assertEqual(res2["step_id"], "manual")
        self.assertEqual(res2["errors"], {"base": "subnet_all_configured"})

    async def test_adopt_unbound_creates_entry_immediately_without_local_motion(
        self,
    ) -> None:
        hass_data: dict = {}
        cf_mod, flow = self._make_flow(hass_data=hass_data)
        flow._selected_host = "198.51.100.40"
        adopted_creds = Credentials(
            host="198.51.100.40",
            owner_password="rand-owner-password",
            user_id="123456789",
            login_token="rand-token",
            device_password="888888",
            vuid="VUID-40",
            transport_uid="VPTN-40",
        )
        with patch.object(
            cf_mod.okam_adopt,
            "adopt",
            return_value=AdoptionResult(credentials=adopted_creds, rtsp_unlocked=True),
        ):
            res = await flow.async_step_adopt_unbound(
                {"name": "Porch", "rtsp_password": "custom-rtsp-pw"}
            )

        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["title"], "Porch")
        self.assertEqual(res["data"]["owner_password"], "rand-owner-password")
        self.assertEqual(res["data"]["vuid"], "VUID-40")
        self.assertEqual(res["options"], {"local_detection": True})

        # Verify strings copy mentions Home Assistant default and no O-KAM app paired
        strings = json.loads((_INTEGRATION_DIR / "strings.json").read_text())
        desc = strings["config"]["step"]["adopt_unbound"]["description"]
        self.assertIn("Home Assistant", desc)
        self.assertIn("device page", desc)
        self.assertNotIn("motion_alerts", strings["config"]["step"]["adopt_unbound"]["data"])

        # Reconfiguring a Keep-App no-login entry via adopt_unbound enables local_detection
        existing_coexist = _FakeEntry(
            "e-coexist",
            {"host": "198.51.100.40", "user_id": ""},
            options={},
            unique_id="VUID-40",
        )
        cf_mod2, flow_reconf = self._make_flow(entries=[existing_coexist])
        flow_reconf._selected_host = flow_reconf._manual_host = "198.51.100.40"
        flow_reconf._observations[flow_reconf._selected_host] = cf_mod.okam_adopt.AdoptionIdentity(
            flow_reconf._selected_host, device_ids=("VUID-40",)
        )
        with patch.object(
            cf_mod2.okam_adopt,
            "adopt",
            return_value=AdoptionResult(credentials=adopted_creds, rtsp_unlocked=True),
        ):
            res_reconf = await flow_reconf.async_step_adopt_unbound(
                {"name": "Porch", "rtsp_password": "custom-rtsp-pw"}
            )
        self.assertEqual(res_reconf["type"], "abort")
        self.assertEqual(res_reconf["reason"], "reconfigured")
        self.assertEqual(existing_coexist.options, {"local_detection": True})

        # Existing explicit local_detection=False is preserved on reconfigure
        existing_off = _FakeEntry(
            "e-off",
            {"host": "198.51.100.40", "user_id": "999"},
            options={"local_detection": False},
            unique_id="VUID-40",
        )
        cf_mod3, flow_off = self._make_flow(entries=[existing_off])
        flow_off._selected_host = flow_off._manual_host = "198.51.100.40"
        flow_off._observations[flow_off._selected_host] = cf_mod.okam_adopt.AdoptionIdentity(
            flow_off._selected_host, device_ids=("VUID-40",)
        )
        with patch.object(
            cf_mod3.okam_adopt,
            "adopt",
            return_value=AdoptionResult(credentials=adopted_creds, rtsp_unlocked=True),
        ):
            res_off = await flow_off.async_step_adopt_unbound(
                {"name": "Porch", "rtsp_password": "custom-rtsp-pw"}
            )
        self.assertEqual(res_off["reason"], "reconfigured")
        self.assertEqual(existing_off.options, {"local_detection": False})

    async def test_session_defaults_prefill_and_exclude_secrets(self) -> None:
        hass_data: dict = {}
        cf_mod, flow1 = self._make_flow(hass_data=hass_data)
        flow1._selected_host = "198.51.100.50"

        # Save manual target + rtsp password via adopt_unbound + motion_alerts via local_motion
        with patch.object(
            cf_mod,
            "_safe_discover_subnet_with_details",
            return_value=(["192.168.20.15"], {}, {}, {}),
        ):
            await flow1.async_step_manual({"host": "192.168.20.0/24"})

        adopted_creds = Credentials(
            host="198.51.100.50",
            owner_password="secret",
            user_id="111222333",
            login_token="tok",
            vuid="V-50",
        )
        with patch.object(
            cf_mod.okam_adopt,
            "adopt",
            return_value=AdoptionResult(credentials=adopted_creds, rtsp_unlocked=True),
        ):
            await flow1.async_step_adopt_unbound(
                {"name": "Gate", "rtsp_password": "shared-rtsp-pw"}
            )

        flow1._entry_data = {"host": "198.51.100.50"}
        flow1._entry_title = "Gate"
        await flow1.async_step_local_motion({"motion_alerts": "o_kam_app"})

        # Next wizard run prefills all three defaults
        cf_mod2, flow2 = self._make_flow(hass_data=hass_data)
        manual_form = await flow2.async_step_manual()
        self.assertEqual(
            _schema_defaults(manual_form["data_schema"])["host"], "192.168.20.0/24"
        )
        adopt_form = await flow2.async_step_adopt_unbound()
        self.assertEqual(
            _schema_defaults(adopt_form["data_schema"])["rtsp_password"],
            "shared-rtsp-pw",
        )
        creds_form = await flow2.async_step_have_creds()
        self.assertEqual(
            _schema_defaults(creds_form["data_schema"])["rtsp_password"],
            "shared-rtsp-pw",
        )
        motion_form = await flow2.async_step_local_motion()
        self.assertEqual(
            _schema_defaults(motion_form["data_schema"])["motion_alerts"], "o_kam_app"
        )

        # Disallowed secret keys are rejected outright
        with self.assertRaises(ValueError):
            cf_mod2._set_session_default(flow2.hass, "cloud_password", "nope")
        with self.assertRaises(ValueError):
            cf_mod2._set_session_default(flow2.hass, "wifi_password", "nope")

        # Cloud and WiFi flows never store passwords in hass.data
        flow2._selected_host = "198.51.100.51"
        with patch.object(
            cf_mod2, "fetch_cloud_cameras", side_effect=cf_mod2.OkamCloudAuthError("bad")
        ):
            await flow2.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "top-secret-cloud-pw"}
            )
        with (
            patch.object(cf_mod2, "build_wifi_qr_payload", return_value="{}"),
            patch.object(cf_mod2, "_render_qr_svgs", return_value=("data:x", b"<svg/>")),
            patch.object(flow2, "_ensure_qr_session", return_value=None),
        ):
            await flow2.async_step_qr_experimental(
                {
                    "wifi_ssid": "HomeNet",
                    "wifi_password": "top-secret-wifi-pw",
                    "name_prefix": "Camera",
                    "rtsp_password": "shared-rtsp-pw",
                }
            )

        serialized = json.dumps(hass_data)
        self.assertNotIn("top-secret-cloud-pw", serialized)
        self.assertNotIn("top-secret-wifi-pw", serialized)
        self.assertEqual(
            set(hass_data[cf_mod2._SESSION_DEFAULTS_KEY].keys()),
            {"manual_target", "rtsp_password", "motion_alerts"},
        )

    async def test_local_motion_default_matrix_keep_app_cloud(self) -> None:
        cases = (
            # (is_keep_app_cloud, cached_motion, expected_default)
            (True, "home_assistant", "o_kam_app"),
            (True, "o_kam_app", "o_kam_app"),
            (True, None, "o_kam_app"),
            (False, "o_kam_app", "o_kam_app"),
            (False, "home_assistant", "home_assistant"),
            (False, None, "home_assistant"),
        )
        for keep_app, cached, expected in cases:
            with self.subTest(keep_app=keep_app, cached=cached):
                hass_data = {}
                cf_mod, flow = self._make_flow(hass_data=hass_data)
                if cached is not None:
                    cf_mod._set_session_default(flow.hass, "motion_alerts", cached)
                flow._is_keep_app_cloud = keep_app
                form = await flow.async_step_local_motion()
                self.assertEqual(form["step_id"], "local_motion")
                self.assertEqual(
                    _schema_defaults(form["data_schema"])["motion_alerts"], expected
                )

        # Submitting keep_app_cloud local_motion must NOT poison session cache for have_creds.
        hass_data = {}
        cf_mod, flow_keep = self._make_flow(hass_data=hass_data)
        flow_keep._is_keep_app_cloud = True
        flow_keep._entry_data = {"host": "198.51.100.60"}
        flow_keep._entry_title = "Keep Cam"
        res_keep = await flow_keep.async_step_local_motion({"motion_alerts": "o_kam_app"})
        self.assertEqual(res_keep["type"], "create_entry")
        self.assertEqual(res_keep["options"], {"local_detection": False})
        self.assertNotIn("motion_alerts", cf_mod._get_session_defaults(flow_keep.hass))

        _, flow_manual = self._make_flow(hass_data=hass_data)
        flow_manual._is_keep_app_cloud = False
        manual_form = await flow_manual.async_step_local_motion()
        self.assertEqual(
            _schema_defaults(manual_form["data_schema"])["motion_alerts"],
            "home_assistant",
        )


class TestPollDephasing(unittest.TestCase):
    def test_poll_offset_deterministic_spread_and_minimum_interval(self) -> None:
        import asyncio

        coord_mod, const_mod = _load_coordinator_mod()
        min_interval = datetime.timedelta(seconds=const_mod.POLL_INTERVAL_SECONDS)

        async def _run_executor(fn, *args):
            return fn(*args)

        fake_hass = types.SimpleNamespace(async_add_executor_job=_run_executor)
        entry = _FakeEntry("entry-abc", {"host": "198.51.100.10"})
        creds = Credentials(
            host="198.51.100.10",
            owner_password="pw",
            user_id="123",
            vuid="VUID-ABC",
        )
        c1 = coord_mod.OkamCoordinator(fake_hass, entry, creds)
        c2 = coord_mod.OkamCoordinator(fake_hass, entry, creds)
        self.assertEqual(c1.update_interval, c2.update_interval)
        self.assertGreaterEqual(c1.update_interval, min_interval)

        other = coord_mod.OkamCoordinator(fake_hass, _FakeEntry("entry-xyz", {}), creds)
        self.assertNotEqual(c1._poll_offset_seconds, other._poll_offset_seconds)
        self.assertLess(c1._poll_offset_seconds, min(60, min_interval.total_seconds() / 4))

        # Executor _poll() must not mutate update_interval; async path applies it.
        with patch.object(c2, "_fill_poll", side_effect=lambda d: setattr(d, "siren_status", "1")):
            c2._poll()
            self.assertEqual(c2.update_interval, c1.update_interval)

        c2 = coord_mod.OkamCoordinator(fake_hass, entry, creds)
        with patch.object(c2, "_fill_poll"):
            asyncio.run(c2._async_update_data())
            self.assertEqual(c2.update_interval, c1.update_interval)
            asyncio.run(c2._async_update_data())
            self.assertEqual(c2.update_interval, min_interval)

        # 30 cameras should have well-distributed intervals >= POLL_INTERVAL_SECONDS
        intervals = set()
        for i in range(30):
            e = _FakeEntry(f"entry-{i}", {"host": f"198.51.100.{i + 10}"})
            cr = Credentials(
                host=f"198.51.100.{i + 10}",
                owner_password="pw",
                user_id="123",
                vuid=f"VUID-{i:03d}",
            )
            c = coord_mod.OkamCoordinator(fake_hass, e, cr)
            self.assertGreaterEqual(c.update_interval, min_interval)
            self.assertLess(
                c.update_interval,
                datetime.timedelta(seconds=const_mod.POLL_INTERVAL_SECONDS + 10.0),
            )
            intervals.add(c.update_interval)
        self.assertGreaterEqual(len(intervals), 25)

        # Siren fast-poll flips to 3s and returns to the base interval on the async path
        with patch.object(c1, "_fill_poll", side_effect=lambda d: setattr(d, "siren_status", "1")):
            asyncio.run(c1._async_update_data())
        self.assertEqual(c1.update_interval, datetime.timedelta(seconds=3))
        with patch.object(c1, "_fill_poll", side_effect=lambda d: setattr(d, "siren_status", "0")):
            asyncio.run(c1._async_update_data())
        self.assertEqual(c1.update_interval, c1._base_update_interval)


if __name__ == "__main__":
    unittest.main()
