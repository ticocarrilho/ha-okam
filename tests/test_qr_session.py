"""Unit tests for QR assembly-line pairing session, wizard, and views.

All I/O is mocked, sleeps/clocks are injected, and no live camera traffic runs.
"""

from __future__ import annotations

import asyncio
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

from okam.session import Credentials  # noqa: E402


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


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


class _FakeResponse:
    def __init__(self, body, status: int = 200, content_type: str = "text/plain", headers=None):
        self.status = status
        self.content_type = content_type
        self.headers = dict(headers or {})
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.json_data = body if not isinstance(body, str) else None


def _load_modules():
    """Load qr_session, bulk_setup, __init__, and config_flow with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    ha_ce = types.ModuleType("homeassistant.config_entries")

    class _AbortFlow(Exception):
        def __init__(self, reason: str) -> None:
            super().__init__(reason)
            self.reason = reason

    class _Flow:
        def __init__(self) -> None:
            self.context: dict = {}
            self._unique_id: str | None = None
            self.hass = None

        async def async_set_unique_id(self, unique_id: str, *, raise_on_progress: bool = True):
            self._unique_id = unique_id
            self.context["unique_id"] = unique_id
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
            return []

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

    ha_ce.SOURCE_INTEGRATION_DISCOVERY = "integration_discovery"
    ha_ce.SOURCE_IGNORE = "ignore"
    ha_ce.ConfigEntry = object
    ha_ce.ConfigFlow = _ConfigFlow
    ha_ce.OptionsFlow = _Flow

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
    ha_core.callback = lambda fn: fn
    ha_def = types.ModuleType("homeassistant.data_entry_flow")
    ha_def.FlowResult = dict
    ha_def.section = lambda schema, options=None: types.SimpleNamespace(
        schema=schema, options=options or {}
    )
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

    fake_web = types.SimpleNamespace(
        Request=object,
        Response=lambda text="", status=200, content_type="text/plain", headers=None: _FakeResponse(
            text, status=status, content_type=content_type, headers=headers
        ),
        json_response=lambda data, status=200, headers=None: _FakeResponse(
            data, status=status, content_type="application/json", headers=headers
        ),
    )
    aiohttp_mod = types.ModuleType("aiohttp")
    aiohttp_mod.web = fake_web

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

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]
    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object
    ld_mod = types.ModuleType("custom_components.okam_local.local_detection")
    ld_mod.LocalDetectionManager = object
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, _INTEGRATION_DIR / rel)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod

    stubs = {
        "aiohttp": aiohttp_mod,
        "voluptuous": vol_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.http": ha_http,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.const": ha_const,
        "homeassistant.core": ha_core,
        "homeassistant.data_entry_flow": ha_def,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.config_validation": ha_cv,
        "homeassistant.helpers.discovery_flow": ha_df,
        "homeassistant.helpers.entity_registry": ha_er,
        "homeassistant.helpers.event": ha_event,
        "homeassistant.helpers.selector": ha_sel,
        "homeassistant.helpers.network": ha_net,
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
        _load("custom_components.okam_local.okam.commands", "okam/commands.py")
        _load("custom_components.okam_local.okam.discovery", "okam/discovery.py")
        _load("custom_components.okam_local.okam.hlp2p", "okam/hlp2p.py")
        _load("custom_components.okam_local.okam.adopt", "okam/adopt.py")
        _load("custom_components.okam_local.okam.cloud_import", "okam/cloud_import.py")
        _load("custom_components.okam_local.okam.qr", "okam/qr.py")
        bulk_mod = _load("custom_components.okam_local.bulk_setup", "bulk_setup.py")
        qr_mod = _load("custom_components.okam_local.qr_session", "qr_session.py")
        spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local",
            _INTEGRATION_DIR / "__init__.py",
            submodule_search_locations=[str(_INTEGRATION_DIR)],
        )
        assert spec and spec.loader
        init_mod = importlib.util.module_from_spec(spec)
        sys.modules["custom_components.okam_local"] = init_mod
        spec.loader.exec_module(init_mod)
        cf_mod = _load("custom_components.okam_local.config_flow", "config_flow.py")
    return init_mod, qr_mod, bulk_mod, cf_mod


def _make_fake_hass(entries=None, hass_data=None):
    stored: list[_FakeEntry] = list(entries or [])
    events: list[str] = []
    registered_views: list = []

    async def _exec(fn, *args):
        return fn(*args)

    async def _flow_init(_domain, *, context, data):
        events.append(f"persist:{data['host']}")
        options = {}
        if data.get("sidebar_panel"):
            options["sidebar_panel"] = True
        stored.append(
            _FakeEntry(
                entry_id=f"e-{len(stored) + 1}",
                title=data["name"],
                data=data,
                options=options,
                unique_id=data.get("vuid") or data.get("transport_uid") or data["host"],
            )
        )
        return {"type": "create_entry", "title": data["name"]}

    http = types.SimpleNamespace(
        register_view=lambda view: registered_views.append(view)
    )
    return types.SimpleNamespace(
        data={} if hass_data is None else hass_data,
        http=http,
        async_add_executor_job=_exec,
        async_create_task=asyncio.create_task,
        config_entries=types.SimpleNamespace(
            async_entries=lambda _domain: list(stored),
            flow=types.SimpleNamespace(async_init=_flow_init),
        ),
        _stored=stored,
        _events=events,
        _registered_views=registered_views,
    )


def _schema_defaults(schema) -> dict[str, object]:
    return {k.schema: k.default for k in schema.schema}


def _make_payload(bulk_mod, host: str, name: str, tuid: str = "", rtsp: str = "rtsp-pw", rtsp_unlocked: bool = True):
    return bulk_mod.BulkCameraPayload(
        host=host,
        name=name,
        credentials=Credentials(
            host=host,
            owner_password=f"owner-{host}",
            user_id="123456",
            login_token=f"tok-{host}",
            device_password="888888",
            vuid=f"VUID-{tuid or host}",
            transport_uid=tuid,
        ),
        rtsp_password=rtsp,
        local_detection=True,
        rtsp_unlocked=rtsp_unlocked,
    )


class TestQrSessionEngine(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.init_mod, self.qr_mod, self.bulk_mod, self.cf_mod = _load_modules()
        self.qr_mod.QR_SESSIONS.clear()
        self.qr_mod._ACTIVE_QR_WATCHERS.clear()
        self.init_mod.QR_STORE.clear()

    async def asyncTearDown(self) -> None:
        self.qr_mod.QR_SESSIONS.clear()
        self.qr_mod._ACTIVE_QR_WATCHERS.clear()
        self.init_mod.QR_STORE.clear()

    def _configured_fn(self, hass):
        def _fn():
            hosts = {e.data["host"] for e in hass._stored if e.data.get("host")}
            uids = set()
            for e in hass._stored:
                for k in ("transport_uid", "vuid"):
                    if e.data.get(k):
                        uids.add(e.data[k])
            return hosts, uids

        return _fn

    async def test_watcher_only_stages_existing_and_late_arrivals_without_confirmation(self):
        hass = _make_fake_hass()
        session = self.qr_mod.QrPairingSession(token="review", name_prefix="Cam", rtsp_password="pw")
        old, intended, other = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        scans = iter(([old], [old, intended, other]))

        async def scan():
            hosts = next(scans)
            return hosts, {host: "uid-" + host[-1] for host in hosts}

        async def probe(host, uid):
            return "unbound", uid

        async def wait(_seconds):
            if intended in session.candidates:
                session.request_stop()

        session.sleep_fn = wait
        writes = MagicMock()
        await self.qr_mod.async_run_qr_session(
            session, hass, scan_fn=scan, probe_fn=probe, adopt_fn=writes,
            configured_identities_fn=self._configured_fn(hass), existing_names_fn=lambda: [],
        )
        self.assertEqual(set(session.candidates), {old, intended, other})
        writes.assert_not_called()
        self.assertEqual(hass._stored, [])

    async def test_watcher_adopts_only_new_unbound_unconfigured_and_ignores_owned(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass(
            entries=[
                _FakeEntry(
                    "e0",
                    "Cam 01",
                    {"host": "198.51.100.10", "transport_uid": "TUID-CFG"},
                )
            ]
        )
        probed: list[tuple[str, str]] = []
        adopted: list[tuple[str, str, str]] = []
        scans = 0

        async def _scan():
            nonlocal scans
            scans += 1
            return (
                ["198.51.100.10", "198.51.100.11", "198.51.100.20", "198.51.100.30", "198.51.100.40"],
                {
                    "198.51.100.11": "TUID-CFG",  # configured UID on new IP
                    "198.51.100.20": "TUID-OWNED",
                    "198.51.100.30": "TUID-NEW-1",
                    "198.51.100.40": "TUID-NEW-2",
                },
            )

        async def _probe(host, tuid):
            probed.append((host, tuid))
            if host == "198.51.100.20":
                return "owned", tuid
            return "unbound", tuid

        async def _adopt(host, name, tuid, rtsp):
            hass._events.append(f"adopt:{host}")
            adopted.append((host, name, tuid))
            return _make_payload(self.bulk_mod, host, name, tuid=tuid, rtsp=rtsp)

        session = self.qr_mod.QrPairingSession(
            token="tok-1",
            confirmed={'198.51.100.30': ('TUID-NEW-1', ''), '198.51.100.40': ('TUID-NEW-2', '')},
            name_prefix="Cam",
            rtsp_password="secret-rtsp-value",
            monotonic_fn=clock,
            stagger_seconds=0.0,
        )

        async def _sleep(_sec):
            if scans >= 2:
                session.request_stop()

        session.sleep_fn = _sleep
        await self.qr_mod.async_run_qr_session(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [e.title for e in hass._stored],
        )

        # Configured host/UID never probed; owned host probed once and ignored thereafter.
        self.assertEqual(
            probed,
            [
                ("198.51.100.20", "TUID-OWNED"),
                ("198.51.100.30", "TUID-NEW-1"),
                ("198.51.100.40", "TUID-NEW-2"),
            ],
        )
        # Naming continues past existing "Cam 01".
        self.assertEqual(
            adopted,
            [
                ("198.51.100.30", "Cam 02", "TUID-NEW-1"),
                ("198.51.100.40", "Cam 03", "TUID-NEW-2"),
            ],
        )
        # Entry persisted strictly before next camera adopt begins.
        self.assertEqual(
            hass._events,
            [
                "adopt:198.51.100.30",
                "persist:198.51.100.30",
                "adopt:198.51.100.40",
                "persist:198.51.100.40",
            ],
        )
        self.assertEqual(session.state, self.qr_mod.STATE_STOPPED)
        self.assertEqual(session.rtsp_password, "")

    async def test_dedupe_seen_by_transport_uid_even_if_ip_changes(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        scans = 0
        probed: list[str] = []

        async def _scan():
            nonlocal scans
            scans += 1
            if scans == 1:
                return ["198.51.100.20"], {"198.51.100.20": "TUID-MOVE"}
            return ["198.51.100.99"], {"198.51.100.99": "TUID-MOVE"}

        async def _probe(host, tuid):
            probed.append(host)
            return "owned", tuid

        async def _adopt(host, name, tuid, rtsp):
            raise AssertionError("owned must not adopt")

        session = self.qr_mod.QrPairingSession(
            token="tok-dedupe",
            name_prefix="Cam",
            rtsp_password="pw",
            monotonic_fn=clock,
            stagger_seconds=0.0,
        )

        async def _sleep(_sec):
            if scans >= 2:
                session.request_stop()

        session.sleep_fn = _sleep
        await self.qr_mod.async_run_qr_session(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [],
        )
        self.assertEqual(probed, ["198.51.100.20"])

    async def test_failed_cooldown_prevents_tight_loop_and_retries_after_cooldown(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        attempts: list[float] = []
        scans = 0

        async def _scan():
            nonlocal scans
            scans += 1
            return ["198.51.100.50"], {"198.51.100.50": "TUID-RETRY"}

        async def _probe(host, tuid):
            return "unbound", tuid

        async def _adopt(host, name, tuid, rtsp):
            attempts.append(clock.now)
            if len(attempts) == 1:
                raise self.bulk_mod.BulkPrepareError("could not adopt camera")
            return _make_payload(self.bulk_mod, host, name, tuid=tuid, rtsp=rtsp)

        session = self.qr_mod.QrPairingSession(
            token="tok-cool",
            confirmed={'198.51.100.50': ('TUID-RETRY', '')},
            name_prefix="Garage",
            rtsp_password="pw",
            monotonic_fn=clock,
            failed_cooldown_seconds=45.0,
            stagger_seconds=0.0,
        )

        async def _sleep(_sec):
            if scans == 1:
                clock.advance(10.0)  # still inside 45s cooldown -> must skip
            elif scans == 2:
                clock.advance(40.0)  # total 50s -> cooldown expired -> retry
            else:
                session.request_stop()

        session.sleep_fn = _sleep
        await self.qr_mod.async_run_qr_session(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [e.title for e in hass._stored],
        )

        self.assertEqual(attempts, [100.0, 150.0])
        snap = session.status_snapshot(clock())
        self.assertEqual(snap["added"], 1)
        self.assertEqual(snap["failed"], 0)
        self.assertEqual(len(snap["results"]), 1)
        self.assertEqual(snap["results"][0]["status"], "added")
        self.assertEqual(snap["results"][0]["name"], "Garage 01")

    async def test_deadline_auto_expires_and_idempotent_start(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        scan_count = 0

        async def _scan():
            nonlocal scan_count
            scan_count += 1
            return [], {}

        async def _probe(host, tuid):
            return "unreachable", tuid

        async def _adopt(host, name, tuid, rtsp):
            raise AssertionError("should not adopt")

        session = self.qr_mod.QrPairingSession(
            token="tok-exp",
            name_prefix="Cam",
            rtsp_password="pw",
            ttl_seconds=10.0,
            monotonic_fn=clock,
        )

        async def _sleep(_sec):
            clock.advance(12.0)

        session.sleep_fn = _sleep
        s1 = self.qr_mod.ensure_qr_session_started(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [],
        )
        # Second call for same token is idempotent and returns same session/task.
        s2 = self.qr_mod.ensure_qr_session_started(
            self.qr_mod.QrPairingSession(
                token="tok-exp",
                name_prefix="Other",
                rtsp_password="other",
                monotonic_fn=clock,
            ),
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [],
        )
        self.assertIs(s1, s2)
        assert s1.task is not None
        await s1.task
        self.assertEqual(s1.state, self.qr_mod.STATE_EXPIRED)
        self.assertEqual(s1.seconds_remaining(clock()), 0)
        self.assertEqual(s1.rtsp_password, "")
        self.assertEqual(scan_count, 1)

    async def test_bulk_and_qr_reassignment_before_bind(self):
        cf = self.cf_mod
        host = "192.0.2.34"
        flow = cf.OkamConfigFlow()
        flow.hass = _make_fake_hass()
        flow.context = {}
        flow._observations[host] = cf.okam_adopt.AdoptionIdentity(host, device_ids=("original",))
        flow._bulk_targets = [(host, "Hall")]
        flow._qr_token = "test-slot"
        session = MagicMock()
        session.__enter__.return_value = session
        session.request.return_value = 'result=0;deviceid="replacement";'
        with (
            patch.object(cf.okam_adopt, "OkamSession", return_value=session),
            patch.object(cf, "ensure_qr_session_started") as start,
        ):
            await flow._async_run_bulk_adopt()
            self.assertEqual(flow._bulk_results[0].status, "failed")
            flow._ensure_qr_session()
            with self.assertRaises(cf.BulkPrepareError):
                await start.call_args.kwargs["adopt_fn"](host, "Hall", "", "pw")
        self.assertEqual([c.args[0] for c in session.request.call_args_list], ["get_status.cgi"] * 2)
        self.assertFalse(flow.hass._stored)

    async def test_stop_shields_in_flight_camera_and_skips_remaining(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        entered_first = asyncio.Event()
        release_first = asyncio.Event()
        adopted: list[str] = []

        async def _scan():
            return ["198.51.100.30", "198.51.100.40"], {}

        async def _probe(host, tuid):
            return "unbound", tuid

        async def _adopt(host, name, tuid, rtsp):
            adopted.append(host)
            if host == "198.51.100.30":
                entered_first.set()
                await release_first.wait()
            return _make_payload(self.bulk_mod, host, name, rtsp=rtsp)

        session = self.qr_mod.QrPairingSession(
            token="tok-stop",
            confirmed={'198.51.100.30': ('', ''), '198.51.100.40': ('', '')},
            name_prefix="Yard",
            rtsp_password="pw",
            monotonic_fn=clock,
            stagger_seconds=0.0,
        )
        self.qr_mod.ensure_qr_session_started(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=self._configured_fn(hass),
            existing_names_fn=lambda: [e.title for e in hass._stored],
        )

        await asyncio.wait_for(entered_first.wait(), timeout=2.0)
        stop_task = asyncio.create_task(session.async_stop())
        await asyncio.sleep(0)
        self.assertEqual(session.state, self.qr_mod.STATE_STOPPING)
        stop_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await stop_task
        self.assertFalse(session.task.done())
        session.cleanup_timeout = 0.01
        with self.assertLogs(self.qr_mod._LOGGER, "WARNING"):
            with self.assertRaises(TimeoutError):
                await asyncio.wait_for(self.qr_mod.async_stop_active_qr_sessions(), 0.5)
        self.assertIn(id(session), self.qr_mod._ACTIVE_QR_WATCHERS)
        self.assertEqual(session.state, self.qr_mod.STATE_STOPPING)
        self.assertEqual(adopted, ["198.51.100.30"])
        stop_task = session._stop_task
        release_first.set()
        await asyncio.wait_for(stop_task, timeout=2.0)

        self.assertEqual(adopted, ["198.51.100.30"])
        self.assertEqual(len(hass._stored), 1)
        self.assertEqual(hass._stored[0].title, "Yard 01")
        self.assertEqual(session.state, self.qr_mod.STATE_STOPPED)
        self.assertEqual(session.status_snapshot()["added"], 1)


class TestQrViewsAndWizard(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.init_mod, self.qr_mod, self.bulk_mod, self.cf_mod = _load_modules()
        self.qr_mod.QR_SESSIONS.clear()
        self.qr_mod._ACTIVE_QR_WATCHERS.clear()
        self.init_mod.QR_STORE.clear()

    async def asyncTearDown(self) -> None:
        self.qr_mod.QR_SESSIONS.clear()
        self.qr_mod._ACTIVE_QR_WATCHERS.clear()
        self.init_mod.QR_STORE.clear()

    async def test_ensure_qr_view_registers_status_view_and_legacy_page_stays_static(self) -> None:
        hass = _make_fake_hass()
        self.init_mod.ensure_qr_view(hass)
        self.assertEqual(len(hass._registered_views), 2)

        self.init_mod.store_qr_svg("tok-legacy", b"<svg>LEGACY</svg>")
        view = self.init_mod.OkamQrView()
        resp = await view.get(MagicMock(), "tok-legacy")
        self.assertEqual(resp.status, 200)
        self.assertIn("<svg>LEGACY</svg>", resp.text)
        self.assertNotIn("wakeLock", resp.text)
        self.assertNotIn("stopBtn", resp.text)
        self.assertNotIn("pollStatus", resp.text)

    async def test_qr_page_with_session_has_wakelock_chimes_poll_and_stop(self) -> None:
        clock = _FakeClock()
        self.init_mod.store_qr_svg("tok-live", b"<svg>LIVE</svg>")
        session = self.qr_mod.QrPairingSession(
            token="tok-live",
            name_prefix="Cam",
            rtsp_password="SUPER-SECRET-RTSP-PW",
            monotonic_fn=clock,
        )
        self.qr_mod.register_qr_session(session)

        view = self.init_mod.OkamQrView()
        resp = await view.get(MagicMock(), "tok-live")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        self.assertEqual(resp.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("<svg>LIVE</svg>", resp.text)
        self.assertIn("wakeLock", resp.text)
        self.assertIn("AudioContext", resp.text)
        self.assertIn("playAddedChime", resp.text)
        self.assertIn("playErrorTone", resp.text)
        self.assertIn("pollStatus", resp.text)
        self.assertIn("/api/okam_local/qr/tok-live/status", resp.text)
        self.assertIn("stopBtn", resp.text)
        self.assertIn("Retry stop", resp.text)
        self.assertIn("hideQr", resp.text)
        self.assertIn("pollInFlight", resp.text)
        self.assertIn("stopRequested", resp.text)
        self.assertIn("textContent", resp.text)
        self.assertNotIn("SUPER-SECRET-RTSP-PW", resp.text)

    async def test_status_endpoint_coarse_only_stop_post_and_expiry_404(self) -> None:
        clock = _FakeClock()
        self.init_mod.store_qr_svg("tok-stat", b"<svg/>")
        session = self.qr_mod.QrPairingSession(
            token="tok-stat",
            name_prefix="Cam",
            rtsp_password="SUPER-SECRET-RTSP-PW",
            ttl_seconds=60.0,
            monotonic_fn=clock,
        )
        session.record_result(
            self.bulk_mod.BulkCameraResult(
                host="198.51.100.30",
                name="Cam 01",
                status="added",
                transport_uid="SECRET-TUID",
                vuid="SECRET-VUID",
            ),
            "SECRET-TUID",
        )
        session.record_result(
            self.bulk_mod.BulkCameraResult(
                host="198.51.100.31",
                name="Cam 02",
                status="failed",
                reason="could not adopt camera",
            ),
            "198.51.100.31",
        )
        self.qr_mod.register_qr_session(session)

        status_view = self.init_mod.OkamQrStatusView()
        resp = await status_view.get(MagicMock(), "tok-stat")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        payload = resp.json_data
        raw = json.dumps(payload)
        self.assertEqual(
            set(payload.keys()),
            {
                "state",
                "candidates",
                "added",
                "rtsp_pending",
                "already_added",
                "failed",
                "seconds_remaining",
                "results",
            },
        )
        self.assertEqual(payload["added"], 1)
        self.assertEqual(payload["failed"], 1)
        self.assertEqual(
            set(payload["results"][0].keys()),
            {"name", "host", "status", "reason"},
        )
        self.assertNotIn("SUPER-SECRET-RTSP-PW", raw)
        self.assertNotIn("SECRET-TUID", raw)
        self.assertNotIn("SECRET-VUID", raw)
        self.assertNotIn("tok-stat", raw)

        # POST stop signals stop immediately and drops QR SVG (encoding WiFi password).
        stop_resp = await status_view.post(MagicMock(), "tok-stat")
        self.assertEqual(stop_resp.status, 200)
        self.assertTrue(session.stop_event.is_set())
        self.assertEqual(stop_resp.json_data["state"], "stopping")
        self.assertNotIn("tok-stat", self.init_mod.QR_STORE)

        # GET QR view immediately returns 404 (SVG purged), without breaking status grace polling.
        qr_view = self.init_mod.OkamQrView()
        qr_after_stop = await qr_view.get(MagicMock(), "tok-stat")
        self.assertEqual(qr_after_stop.status, 404)
        self.assertEqual(qr_after_stop.headers.get("Cache-Control"), "no-store")
        self.assertEqual(qr_after_stop.headers.get("Referrer-Policy"), "no-referrer")
        status_still_readable = await status_view.get(MagicMock(), "tok-stat")
        self.assertEqual(status_still_readable.status, 200)
        self.assertEqual(status_still_readable.json_data["state"], "stopping")

        # Transitioning to stopped shortens status visibility to stopped_grace_seconds.
        session.stopped_grace_seconds = 10.0
        await session.async_stop()
        stopped_get = await status_view.get(MagicMock(), "tok-stat")
        self.assertEqual(stopped_get.status, 200)
        self.assertEqual(stopped_get.json_data["state"], "stopped")
        self.assertEqual(stopped_get.json_data["seconds_remaining"], 0)

        # After grace period expires, both GET and POST return 404.
        clock.advance(12.0)
        expired_get = await status_view.get(MagicMock(), "tok-stat")
        expired_post = await status_view.post(MagicMock(), "tok-stat")
        self.assertEqual(expired_get.status, 404)
        self.assertEqual(expired_post.status, 404)
        self.assertEqual(expired_get.headers.get("Referrer-Policy"), "no-referrer")

    async def test_wizard_qr_defaults_no_wifi_persist_and_zero_added_summary(self) -> None:
        hass_data: dict = {}
        self.cf_mod._set_session_default(
            types.SimpleNamespace(data=hass_data), "rtsp_password", "prefill-rtsp"
        )
        hass = _make_fake_hass(hass_data=hass_data)
        flow = self.cf_mod.OkamConfigFlow()
        flow.hass = hass

        form = await flow.async_step_qr_experimental()
        defaults = _schema_defaults(form["data_schema"])
        self.assertEqual(defaults["name_prefix"], "Camera")
        self.assertEqual(defaults["rtsp_password"], "prefill-rtsp")
        self.assertFalse(defaults["sidebar_panel"])

        built_payloads: list[str] = []

        def _fake_payload(ssid, password, user_id):
            built_payloads.append(
                json.dumps({"RS": ssid, "P": password, "U": user_id})
            )
            return built_payloads[-1]

        async def _stop_immediately(_sec):
            if flow._qr_session is not None:
                flow._qr_session.request_stop()

        flow._qr_sleep_fn = _stop_immediately

        with (
            patch.object(self.cf_mod, "build_wifi_qr_payload", side_effect=_fake_payload),
            patch.object(self.cf_mod, "_render_qr_svgs", return_value=("data:x", b"<svg/>")),
            patch.object(self.cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(self.cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            res_show = await flow.async_step_qr_experimental(
                {
                    "wifi_ssid": "My24G",
                    "wifi_password": "top-secret-wifi-pass",
                    "name_prefix": "Porch",
                    "rtsp_password": "new-session-rtsp",
                    "sidebar_panel": True,
                }
            )
            self.assertEqual(res_show["type"], "form")
            self.assertEqual(res_show["step_id"], "qr_show")
            assert flow._qr_session is not None
            self.assertTrue(flow._qr_session.sidebar_panel)
            # WiFi password must never enter hass.data or status snapshot.
            self.assertNotIn("top-secret-wifi-pass", json.dumps(hass_data))
            self.assertNotIn("top-secret-wifi-pass", json.dumps(flow._qr_session.status_snapshot()))
            # RTSP password updated in session defaults (memory only).
            self.assertEqual(
                hass_data[self.cf_mod._SESSION_DEFAULTS_KEY]["rtsp_password"],
                "new-session-rtsp",
            )
            # Re-rendering qr_show keeps the same session task (idempotent).
            first_session = flow._qr_session
            await flow.async_step_qr_show()
            self.assertIs(flow._qr_session, first_session)

            # Submit = Finish -> stops session, drops SVG/flow secrets, shows zero-added summary.
            qr_token = flow._qr_token
            self.assertIn(qr_token, self.init_mod.QR_STORE)
            res_summary = await flow.async_step_qr_show({})
            self.assertNotIn(qr_token, self.init_mod.QR_STORE)
            self.assertEqual(flow._qr_image_uri, "")
            self.assertEqual(flow._qr_rtsp_password, "")

        self.assertEqual(res_summary["type"], "form")
        self.assertEqual(res_summary["step_id"], "qr_summary")
        ph = res_summary["description_placeholders"]
        self.assertEqual(ph["added_count"], "0")
        self.assertIn("2.4 GHz", ph["zero_added_hint"])
        self.assertIn("pairing mode", ph["zero_added_hint"])
        self.assertIn("Enter IP address", ph["zero_added_hint"])

        # Done aborts cleanly with qr_done.
        res_done = await flow.async_step_qr_summary({})
        self.assertEqual(res_done["type"], "abort")
        self.assertEqual(res_done["reason"], "qr_done")

    async def test_wizard_qr_summary_reuses_bulk_lines_for_rtsp_pending_and_failed(self) -> None:
        hass = _make_fake_hass()
        flow = self.cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow._qr_session = self.qr_mod.QrPairingSession(
            token="tok-sum",
            name_prefix="Cam",
            rtsp_password="pw",
        )
        flow._qr_session.record_result(
            self.bulk_mod.BulkCameraResult(
                host="198.51.100.30",
                name="Cam 01",
                status="added_rtsp_pending",
            ),
            "198.51.100.30",
        )
        flow._qr_session.record_result(
            self.bulk_mod.BulkCameraResult(
                host="198.51.100.31",
                name="Cam 02",
                status="failed",
                reason="could not adopt camera",
            ),
            "198.51.100.31",
        )
        res = await flow.async_step_qr_summary()
        ph = res["description_placeholders"]
        self.assertEqual(ph["added_count"], "1")
        self.assertEqual(ph["rtsp_pending_count"], "1")
        self.assertEqual(ph["failed_count"], "1")
        self.assertIn("live video pending", ph["details"])
        self.assertIn("could not adopt camera", ph["details"])
        self.assertIn("Enable RTSP / ONVIF", ph["pending_hint"])
        self.assertEqual(ph["zero_added_hint"], "")

    async def test_concurrent_render_waits_for_first_adoption_to_persist(self):
        hass = _make_fake_hass()
        first, second = self.cf_mod.OkamConfigFlow(), self.cf_mod.OkamConfigFlow()
        first.hass = second.hass = hass
        barrier = asyncio.Barrier(2)
        adopting, release, replacing = asyncio.Event(), asyncio.Event(), asyncio.Event()
        registered = []
        real_start = self.qr_mod.ensure_qr_session_started
        real_stop = self.qr_mod.async_stop_active_qr_sessions

        async def render(fn, *args):
            self.assertIs(fn, self.cf_mod._render_qr_svgs)
            index = await barrier.wait()
            if index:
                await adopting.wait()
            return "data:x", b"<svg/>"

        async def scan():
            return ["198.51.100.88"], {"198.51.100.88": "TUID-OVERLAP"}

        async def probe(host, tuid):
            return "unbound", tuid

        async def adopt(host, name, tuid, rtsp):
            hass._events.append("prepare")
            adopting.set()
            await release.wait()
            return _make_payload(self.bulk_mod, host, name, tuid=tuid, rtsp=rtsp)

        async def stop():
            if registered:
                replacing.set()
            await real_stop()

        def start(session, hass, **kwargs):
            session.confirmed = {"198.51.100.88": ("TUID-OVERLAP", "")}
            registered.append(session.token)
            hass._events.append("register")
            return real_start(session, hass, scan_fn=scan, probe_fn=probe, adopt_fn=adopt,
                              configured_identities_fn=lambda: (set(), set()),
                              existing_names_fn=lambda: [])

        hass.async_add_executor_job = render
        with (
            patch.object(self.cf_mod, "ensure_qr_session_started", start),
            patch.object(self.cf_mod, "async_stop_active_qr_sessions", stop),
            patch.object(self.cf_mod, "build_wifi_qr_payload", return_value="{}"),
        ):
            data = {"wifi_ssid": "Net", "name_prefix": "Cam", "wifi_password": "pw"}
            tasks = [asyncio.create_task(flow.async_step_qr_experimental(data))
                     for flow in (first, second)]
            try:
                await asyncio.wait_for(replacing.wait(), 2)
                self.assertEqual(hass._events, ["register", "prepare"])
                self.assertEqual(len(self.qr_mod._ACTIVE_QR_WATCHERS), 1)
                self.assertFalse(second._qr_token)
                self.assertFalse(tasks[1].done())
            finally:
                release.set()
                await asyncio.wait_for(asyncio.gather(*tasks), 2)
                await real_stop()
            self.assertEqual(hass._events[:4],
                             ["register", "prepare", "persist:198.51.100.88", "register"])

    async def test_starting_new_qr_session_stops_abandoned_session_and_drops_svg(self) -> None:
        hass = _make_fake_hass()
        flow1 = self.cf_mod.OkamConfigFlow()
        flow1.hass = hass
        flow2 = self.cf_mod.OkamConfigFlow()
        flow2.hass = hass

        scan_gate = asyncio.Event()

        async def _wait_until_stopped(_sec):
            scan_gate.set()
            await asyncio.sleep(0.05)

        flow1._qr_sleep_fn = _wait_until_stopped
        flow2._qr_sleep_fn = _wait_until_stopped

        with (
            patch.object(self.cf_mod, "build_wifi_qr_payload", return_value="{}"),
            patch.object(self.cf_mod, "_render_qr_svgs", return_value=("data:x", b"<svg/>")),
            patch.object(self.cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(self.cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            await flow1.async_step_qr_experimental(
                {
                    "wifi_ssid": "Net1",
                    "wifi_password": "pw1",
                    "name_prefix": "OldCam",
                    "rtsp_password": "rtsp1",
                }
            )
            await asyncio.wait_for(scan_gate.wait(), timeout=2.0)
            s1 = flow1._qr_session
            tok1 = flow1._qr_token
            assert s1 is not None
            self.assertEqual(s1.state, self.qr_mod.STATE_RUNNING)
            self.assertIn(tok1, self.init_mod.QR_STORE)

            # User closes flow1 dialog without Finish and starts flow2 -> flow1 stops & SVG dropped.
            await flow2.async_step_qr_experimental(
                {
                    "wifi_ssid": "Net2",
                    "wifi_password": "pw2",
                    "name_prefix": "NewCam",
                    "rtsp_password": "rtsp2",
                }
            )
            self.assertEqual(s1.state, self.qr_mod.STATE_STOPPED)
            self.assertNotIn(tok1, self.init_mod.QR_STORE)
            self.assertIn(flow2._qr_token, self.init_mod.QR_STORE)

            # Clean up flow2.
            await flow2.async_step_qr_show({})
            self.assertNotIn(flow2._qr_token, self.init_mod.QR_STORE)

    async def test_qr_sidebar_panel_first_success_after_failure_passes_on(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        scans = 0

        async def _scan():
            nonlocal scans
            scans += 1
            return (
                ["198.51.100.41", "198.51.100.42", "198.51.100.43"],
                {
                    "198.51.100.41": "TUID-FAIL",
                    "198.51.100.42": "TUID-OK-1",
                    "198.51.100.43": "TUID-OK-2",
                },
            )

        async def _probe(host, tuid):
            return "unbound", tuid

        async def _adopt(host, name, tuid, rtsp):
            if host == "198.51.100.41":
                raise self.bulk_mod.BulkPrepareError("adopt failed")
            return _make_payload(self.bulk_mod, host, name, tuid=tuid, rtsp=rtsp)

        session = self.qr_mod.QrPairingSession(
            token="tok-sidebar",
            confirmed={'198.51.100.41': ('TUID-FAIL', ''), '198.51.100.42': ('TUID-OK-1', ''), '198.51.100.43': ('TUID-OK-2', '')},
            name_prefix="Cam",
            rtsp_password="pw",
            sidebar_panel=True,
            monotonic_fn=clock,
            stagger_seconds=0.0,
        )

        async def _sleep(_sec):
            session.request_stop()

        session.sleep_fn = _sleep
        await self.qr_mod.async_run_qr_session(
            session,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=lambda: (set(), set()),
            existing_names_fn=lambda: [],
        )

        by_host = {e.data["host"]: e for e in hass._stored}
        self.assertNotIn("198.51.100.41", by_host)
        self.assertTrue(by_host["198.51.100.42"].options.get("sidebar_panel"))
        self.assertFalse(by_host["198.51.100.43"].options.get("sidebar_panel", False))
        # Also verify sidebar_panel does not pollute status_snapshot.
        self.assertNotIn("sidebar_panel", session.status_snapshot())

    async def test_expired_session_during_adoption_blocks_replacement_until_commit(self) -> None:
        clock = _FakeClock()
        hass = _make_fake_hass()
        stopped_svg = False
        adopt_entered = asyncio.Event()
        adopt_release = asyncio.Event()
        events: list[str] = []

        async def _scan():
            return ["198.51.100.88"], {"198.51.100.88": "TUID-OVERLAP"}

        async def _probe(host, tuid):
            return "unbound", tuid

        async def _adopt(host, name, tuid, rtsp):
            events.append("adopt_start")
            adopt_entered.set()
            await adopt_release.wait()
            events.append("adopt_commit")
            return _make_payload(self.bulk_mod, host, name, tuid=tuid, rtsp=rtsp)

        def _on_stop():
            nonlocal stopped_svg
            stopped_svg = True

        s1 = self.qr_mod.QrPairingSession(
            token="tok-expire-adopt",
            confirmed={'198.51.100.88': ('TUID-OVERLAP', '')},
            name_prefix="Cam",
            rtsp_password="secret",
            ttl_seconds=10.0,
            monotonic_fn=clock,
            on_stop=_on_stop,
        )
        self.qr_mod.ensure_qr_session_started(
            s1,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=lambda: (set(), set()),
            existing_names_fn=lambda: [],
        )
        await asyncio.wait_for(adopt_entered.wait(), timeout=2.0)

        # Expire while adoption is still paused inside the shielded commit path.
        clock.advance(11.0)
        self.assertIsNone(self.qr_mod.get_qr_session(s1.token))
        self.assertNotIn(s1.token, self.qr_mod.QR_SESSIONS)
        self.assertEqual(s1.state, self.qr_mod.STATE_EXPIRED)
        self.assertEqual(s1.rtsp_password, "")
        self.assertTrue(stopped_svg)
        self.assertIn(id(s1), self.qr_mod._ACTIVE_QR_WATCHERS)

        # Calling ensure_qr_session_started with the same token must not overlap.
        s_dup = self.qr_mod.QrPairingSession(
            token=s1.token,
            name_prefix="Cam",
            rtsp_password="secret2",
            ttl_seconds=10.0,
            monotonic_fn=clock,
        )
        returned = self.qr_mod.ensure_qr_session_started(
            s_dup,
            hass,
            scan_fn=_scan,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=lambda: (set(), set()),
            existing_names_fn=lambda: [],
        )
        self.assertIs(returned, s1)

        # Replacement path (async_stop_active_qr_sessions) must wait until s1 commits.
        replacement_ready = asyncio.Event()

        async def _stop_then_replace():
            await self.qr_mod.async_stop_active_qr_sessions()
            events.append("replacement_start")
            replacement_ready.set()

        rep_task = asyncio.create_task(_stop_then_replace())
        await asyncio.sleep(0.03)
        self.assertFalse(replacement_ready.is_set())
        self.assertEqual(events, ["adopt_start"])

        adopt_release.set()
        await asyncio.wait_for(rep_task, timeout=2.0)
        self.assertEqual(events, ["adopt_start", "adopt_commit", "replacement_start"])
        self.assertNotIn(id(s1), self.qr_mod._ACTIVE_QR_WATCHERS)
        self.assertEqual(len(hass._stored), 1)


if __name__ == "__main__":
    unittest.main()
