"""Unit tests for WiFi scan parsing, set_wifi wire params, and Change WiFi flow."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.commands import (  # noqa: E402
    WIFI_AUTHTYPE_OPEN,
    WIFI_AUTHTYPE_WPA2,
    WIFI_AUTHTYPE_WPA2_AES,
    WIFI_AUTHTYPE_WPA_AES,
    WIFI_AUTHTYPE_WPA_TKIP,
    OkamClient,
    map_wifi_security,
    parse_wifi_scan_results,
    wifi_security_label,
)
from okam.discovery import local_primary_subnet  # noqa: E402
from okam.session import Credentials, encode_query  # noqa: E402


class _FakeEntry:
    def __init__(self, entry_id: str, data: dict, options: dict | None = None, runtime_data=None):
        self.entry_id = entry_id
        self.data = dict(data)
        self.options = dict(options or {})
        self.runtime_data = runtime_data


def _load_config_flow():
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
        def __init__(self):
            self.context = {}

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

        def async_show_menu(self, *, step_id, menu_options):
            # Mirror HA: the menu result's step_id must have a step handler.
            handler = getattr(self, f"async_step_{step_id}", None)
            if handler is None or not callable(handler):
                raise AssertionError(
                    f"Handler doesn't support step {step_id}"
                )
            for option in menu_options:
                opt_handler = getattr(self, f"async_step_{option}", None)
                if opt_handler is None or not callable(opt_handler):
                    raise AssertionError(
                        f"Handler doesn't support step {option}"
                    )
            return {
                "type": "menu",
                "step_id": step_id,
                "menu_options": list(menu_options),
            }

        def async_show_progress(self, *, step_id, progress_action, progress_task):
            return {
                "type": "progress",
                "step_id": step_id,
                "progress_action": progress_action,
                "progress_task": progress_task,
            }

        def async_show_progress_done(self, *, next_step_id):
            return {"type": "progress_done", "next_step_id": next_step_id}

        def async_create_entry(self, *, title, data, options=None):
            return {"type": "create_entry", "title": title, "data": data, "options": options}

        def async_abort(self, *, reason, description_placeholders=None):
            return {
                "type": "abort",
                "reason": reason,
                "description_placeholders": description_placeholders or {},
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
        return _load("custom_components.okam_local.config_flow", "config_flow.py")


class TestWifiHelpers(unittest.TestCase):
    def test_map_wifi_security_matrix(self) -> None:
        self.assertEqual(map_wifi_security(0), (WIFI_AUTHTYPE_OPEN, False))
        self.assertEqual(map_wifi_security(2), (WIFI_AUTHTYPE_WPA_AES, True))
        self.assertEqual(map_wifi_security(3), (WIFI_AUTHTYPE_WPA_TKIP, True))
        # Scan security mirrors firmware authtype: 4=AES, 5=TKIP; unknown defaults to AES.
        self.assertEqual(map_wifi_security(4), (WIFI_AUTHTYPE_WPA2_AES, True))
        self.assertEqual(map_wifi_security(5), (WIFI_AUTHTYPE_WPA2, True))
        self.assertEqual(map_wifi_security(None), (WIFI_AUTHTYPE_WPA2_AES, True))
        self.assertEqual(map_wifi_security(99), (WIFI_AUTHTYPE_WPA2_AES, True))
        with self.assertRaises(ValueError):
            map_wifi_security(1)

        self.assertEqual(wifi_security_label(WIFI_AUTHTYPE_OPEN), "Open")
        self.assertEqual(wifi_security_label(WIFI_AUTHTYPE_WPA2_AES), "WPA2-PSK (AES)")
        self.assertEqual(wifi_security_label(WIFI_AUTHTYPE_WPA2), "WPA2-PSK (TKIP)")

    def test_parse_wifi_scan_results_empty_and_zero(self) -> None:
        self.assertEqual(parse_wifi_scan_results("result= 0; var ap_number=0;"), [])
        self.assertEqual(parse_wifi_scan_results("result= 0;"), [])

    def test_parse_wifi_scan_results_dedupe_quotes_and_sort(self) -> None:
        body = (
            "result= 0; var ap_number=9; "
            'ap_ssid[0] ="MeshNet"; ap_security[0]="5"; ap_rssi[0]="-72"; '
            'ap_ssid[1]="StrongOpen"; ap_security[1]=0; ap_rssi[1]=-41; '
            'ap_ssid[2] = "MeshNet"; ap_security[2]=4; ap_rssi[2]=-48; '
            'ap_ssid[3]=""; ap_security[3]=5; ap_rssi[3]=-30; '
            'ap_ssid[4]="OldWep"; ap_security[4]=1; ap_rssi[4]=-60; '
            'ap_ssid[5]="Quote \\"Net\\"; a=1"; ap_security[5]=5; ap_rssi[5]=-55; '
            'ap_ssid[6]="Unesc "Q"; b=2"; ap_security[6]=5; ap_rssi[6]=-56; '
            'ap_ssid[7]="Bad\nNet"; ap_security[7]=5; ap_rssi[7]=-20; '
            'ap_ssid[8]="Bad\ufffdUtf"; ap_security[8]=5; ap_rssi[8]=-19; '
            'ap_ssid[9]="SpaceNet "; ap_security[9]=5; ap_rssi[9]=-52; '
            'ap_ssid[10]="SpaceNet"; ap_security[10]=5; ap_rssi[10]=-58; '
        )
        aps = parse_wifi_scan_results(body)
        self.assertEqual(
            [ap.ssid for ap in aps],
            [
                "StrongOpen",
                "MeshNet",
                "SpaceNet ",
                'Quote "Net"; a=1',
                'Unesc "Q"; b=2',
                "SpaceNet",
                "OldWep",
            ],
        )
        self.assertEqual(aps[0].authtype, WIFI_AUTHTYPE_OPEN)
        self.assertFalse(aps[0].needs_password)
        self.assertEqual(aps[1].rssi, -48)
        self.assertEqual(aps[1].authtype, WIFI_AUTHTYPE_WPA2_AES)
        self.assertTrue(aps[1].needs_password)
        # Literal backslash in an unescaped firmware SSID survives (only \" and \\ unescape).
        bs_aps = parse_wifi_scan_results(
            'result=0; var ap_number=1; ap_ssid[0]="Back\\slash"; ap_security[0]=4; ap_rssi[0]=-50;'
        )
        self.assertEqual([ap.ssid for ap in bs_aps], ["Back\\slash"])

        # WEP marked unsupported (authtype=None)
        self.assertIsNone(aps[6].authtype)
        self.assertTrue(aps[6].needs_password)

    def test_local_primary_subnet_filtering_and_fallback(self) -> None:
        fake_sock = MagicMock()
        fake_sock.__enter__.return_value = fake_sock
        fake_sock.getsockname.return_value = ("198.51.100.25", 0)
        with patch("okam.discovery.socket.socket", return_value=fake_sock):
            self.assertEqual(local_primary_subnet(), "198.51.100.0/24")

        # Loopback / link-local / 0/8 / multicast / reserved fall back to getaddrinfo
        fake_sock.getsockname.return_value = ("127.0.0.1", 0)
        with (
            patch("okam.discovery.socket.socket", return_value=fake_sock),
            patch(
                "okam.discovery.socket.getaddrinfo",
                return_value=[
                    (2, 1, 6, "", ("0.1.2.3", 0)),
                    (2, 1, 6, "", ("169.254.1.5", 0)),
                    (2, 1, 6, "", ("224.0.0.1", 0)),
                    (2, 1, 6, "", ("240.0.0.1", 0)),
                    (2, 1, 6, "", ("203.0.113.9", 0)),
                ],
            ),
        ):
            self.assertEqual(local_primary_subnet(), "203.0.113.0/24")

        # OSError on both returns None
        fake_sock.connect.side_effect = OSError("no route")
        with (
            patch("okam.discovery.socket.socket", return_value=fake_sock),
            patch("okam.discovery.socket.getaddrinfo", side_effect=OSError("no dns")),
        ):
            self.assertIsNone(local_primary_subnet())

    def test_set_wifi_wire_params_wpa2_and_open(self) -> None:
        creds = Credentials(
            host="198.51.100.10",
            owner_password="owner_secret",
            user_id="123456",
            device_password="888888",
        )
        client = OkamClient(creds)
        session = MagicMock()
        session.request.return_value = "result=0;"

        client.set_wifi(session, "ExampleNet", "supersecret", authtype=WIFI_AUTHTYPE_WPA2)
        path, params = session.request.call_args.args
        self.assertEqual(path, "set_wifi.cgi")
        pdict = dict(params)
        self.assertEqual(pdict["poweronen"], "0")
        self.assertEqual(pdict["enable"], "1")
        self.assertEqual(pdict["wps_enable"], "0")
        self.assertEqual(pdict["ssid"], "ExampleNet")
        self.assertEqual(pdict["wpa_psk"], "supersecret")
        self.assertEqual(pdict["mode"], "0")
        self.assertEqual(pdict["channel"], "0")
        self.assertEqual(pdict["encrypt"], "0")
        self.assertEqual(pdict["authtype"], "5")
        self.assertEqual(pdict["keyformat"], "0")
        self.assertEqual(pdict["defkey"], "0")
        self.assertNotEqual(pdict["enable"], "0")

        session.request.reset_mock()
        client.set_wifi(session, "ExampleNet", "supersecret", authtype=WIFI_AUTHTYPE_WPA2_AES)
        _, aes_params = session.request.call_args.args
        self.assertEqual(dict(aes_params)["authtype"], "4")

        session.request.reset_mock()
        client.set_wifi(session, "OpenGuest", "", authtype=WIFI_AUTHTYPE_OPEN)
        _, open_params = session.request.call_args.args
        odict = dict(open_params)
        self.assertEqual(odict["authtype"], "0")
        self.assertEqual(odict["wpa_psk"], "")
        self.assertEqual(odict["enable"], "1")

    def test_set_wifi_validation_rejects_unsafe_inputs(self) -> None:
        creds = Credentials(
            host="198.51.100.10",
            owner_password="owner_secret",
            user_id="123456",
        )
        client = OkamClient(creds)
        session = MagicMock()

        with self.assertRaises(ValueError):
            client.set_wifi(session, "ExampleNet", "supersecret", authtype=99)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "ExampleNet", "supersecret", authtype=1)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "ExampleNet", "short", authtype=WIFI_AUTHTYPE_WPA2)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "OpenGuest", "notempty", authtype=WIFI_AUTHTYPE_OPEN)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "Bad\nSSID", "supersecret", authtype=WIFI_AUTHTYPE_WPA2)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "x" * 33, "supersecret", authtype=WIFI_AUTHTYPE_WPA2)
        with self.assertRaises(ValueError):
            client.set_wifi(session, "ExampleNet", "café1234", authtype=WIFI_AUTHTYPE_WPA2)
        session.request.assert_not_called()

    def test_set_wifi_wire_encoding_special_chars_and_utf8(self) -> None:
        creds = Credentials(
            host="198.51.100.10",
            owner_password="owner_secret",
            user_id="123456",
            device_password="888888",
        )
        client = OkamClient(creds)
        session = MagicMock()
        session.request.return_value = "result=0;"

        special_ssid = "cafe\u0301 & =;+#%\" 测 "
        special_psk = "pw&=;+#%\"' 123"
        client.set_wifi(session, special_ssid, special_psk, authtype=WIFI_AUTHTYPE_WPA2)
        path, params = session.request.call_args.args
        self.assertEqual(path, "set_wifi.cgi")
        pdict = dict(params)
        self.assertEqual(pdict["ssid"], special_ssid)
        self.assertEqual(pdict["wpa_psk"], special_psk)

        encoded = encode_query(params)
        self.assertTrue(encoded.endswith("&"))
        self.assertIn(
            "ssid=cafe%CC%81%20%26%20%3D%3B%2B%23%25%22%20%E6%B5%8B%20&",
            encoded,
        )
        self.assertIn(
            "wpa_psk=pw%26%3D%3B%2B%23%25%22%27%20123&",
            encoded,
        )
        self.assertNotIn("+", encoded)

    def test_scan_wifi_networks_polls_until_cache_updates(self) -> None:
        creds = Credentials(
            host="198.51.100.10",
            owner_password="owner_secret",
            user_id="123456",
        )
        client = OkamClient(creds)
        session = MagicMock()
        one_entry = (
            "result=0; var ap_number=1; "
            'ap_ssid[0]="Home"; ap_security[0]=4; ap_rssi[0]=-50;'
        )
        three_entries = (
            "result=0; var ap_number=3; "
            'ap_ssid[0]="Home"; ap_security[0]=4; ap_rssi[0]=-52; '
            'ap_ssid[1]="Far"; ap_security[1]=4; ap_rssi[1]=-80; '
            'ap_ssid[2]="Near"; ap_security[2]=5; ap_rssi[2]=-60;'
        )
        # before (stale 1-entry cache), wifi_scan trigger, poll (still stale), poll (fresh).
        session.request.side_effect = [
            one_entry,
            "result=0;",
            one_entry,
            three_entries,
        ]
        with patch("okam.commands.time.sleep", return_value=None):
            aps = client.scan_wifi_networks(session)
        self.assertEqual([ap.ssid for ap in aps], ["Home", "Near", "Far"])
        self.assertEqual(session.request.call_count, 4)

        # Pre-existing multi-entry stale cache waits until cache updates or settle expires
        four_entries = (
            three_entries
            + ' ap_ssid[3]="BrandNew"; ap_security[3]=4; ap_rssi[3]=-45;'
        )
        session.request.reset_mock()
        session.request.side_effect = [
            three_entries,
            "result=0;",
            three_entries,
            four_entries,
        ]
        clock = [0.0]

        def _sleep(sec: float) -> None:
            clock[0] += sec

        with (
            patch("okam.commands.time.sleep", side_effect=_sleep),
            patch("okam.commands.time.monotonic", side_effect=lambda: clock[0]),
        ):
            fresh = client.scan_wifi_networks(session)
        self.assertEqual([ap.ssid for ap in fresh], ["BrandNew", "Home", "Near", "Far"])
        self.assertEqual(session.request.call_count, 4)

        # Genuinely single-AP scan terminates at 12s deadline and returns that 1 AP
        session.request.reset_mock()
        session.request.side_effect = lambda path, *_a, **_kw: (
            "result=0;" if path == "wifi_scan.cgi" else one_entry
        )
        clock[0] = 0.0
        with (
            patch("okam.commands.time.sleep", side_effect=_sleep),
            patch("okam.commands.time.monotonic", side_effect=lambda: clock[0]),
        ):
            only_one = client.scan_wifi_networks(session)
        self.assertEqual([ap.ssid for ap in only_one], ["Home"])
        self.assertGreaterEqual(clock[0], 12.0)


class TestChangeWifiOptionsFlow(unittest.IsolatedAsyncioTestCase):
    def _owner_wifi_entry(self, *, host="198.51.100.10", vuid="VUID-1", transport_uid=""):
        coord = types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "1"}))
        return _FakeEntry(
            entry_id="cam-1",
            data={
                "host": host,
                "owner_password": "pw",
                "user_id": "123456",
                "login_token": "tok",
                "vuid": vuid,
                "transport_uid": transport_uid,
                "device_password": "888888",
            },
            runtime_data=coord,
        )

    def _make_hass(self, entry):
        async def _exec(fn, *args):
            return fn(*args)

        def _update_entry(target, *, data=None, options=None):
            if data is not None:
                target.data = dict(data)
            if options is not None:
                target.options = dict(options)
            return True

        return types.SimpleNamespace(
            http=types.SimpleNamespace(ssl_certificate=None),
            async_add_executor_job=_exec,
            async_create_task=asyncio.create_task,
            config_entries=types.SimpleNamespace(async_update_entry=_update_entry),
        )

    async def test_entry_gating_coexist_and_wired_hidden(self) -> None:
        cf = _load_config_flow()

        # Coexist mode with WiFi -> no Change WiFi menu
        coexist = _FakeEntry(
            entry_id="c1",
            data={"host": "198.51.100.11", "owner_password": "pw", "user_id": ""},
            runtime_data=types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "1"})),
        )
        flow = cf.OkamOptionsFlow(coexist)
        flow.hass = self._make_hass(coexist)
        res = await flow.async_step_init()
        self.assertEqual(res["type"], "form")
        self.assertEqual(res["step_id"], "init")

        # Owner mode, wired camera (haveWifi == "0") -> no Change WiFi menu
        wired = _FakeEntry(
            entry_id="w1",
            data={"host": "198.51.100.12", "owner_password": "pw", "user_id": "123"},
            runtime_data=types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "0"})),
        )
        wflow = cf.OkamOptionsFlow(wired)
        wflow.hass = self._make_hass(wired)
        wres = await wflow.async_step_init()
        self.assertEqual(wres["type"], "form")
        self.assertEqual(wres["step_id"], "init")

        # Owner mode + WiFi -> menu includes wifi_select
        owner = self._owner_wifi_entry()
        oflow = cf.OkamOptionsFlow(owner)
        oflow.hass = self._make_hass(owner)
        ores = await oflow.async_step_init()
        self.assertEqual(ores["type"], "menu")
        self.assertEqual(ores["step_id"], "init")
        self.assertEqual(ores["menu_options"], ["settings", "wifi_select"])
        # HA looks up menu labels under the menu step (init), not a separate key.
        import json

        strings = json.loads(
            (
                _INTEGRATION_DIR / "strings.json"
            ).read_text(encoding="utf-8")
        )
        init_step = strings["options"]["step"]["init"]
        self.assertEqual(
            init_step["menu_options"],
            {"settings": "Camera settings", "wifi_select": "Change WiFi network"},
        )
        self.assertNotIn("init_menu", strings["options"]["step"])

    async def test_wake_option_requires_strict_true_flags(self) -> None:
        cf = _load_config_flow()

        def _advanced_schema(entry):
            flow = cf.OkamOptionsFlow(entry)
            flow.hass = self._make_hass(entry)
            return flow

        # Legacy string "false" must NOT expose the wake option, and a
        # string wake option must display as unchecked (strict `is True`).
        for low_power, wake_opt, expect_field, expect_default in (
            ("false", True, False, None),
            (True, "false", True, False),
            (True, True, True, True),
            (True, 1, True, False),
        ):
            entry = self._owner_wifi_entry()
            entry.data["is_low_power"] = low_power
            entry.options["wake_enabled"] = wake_opt
            flow = _advanced_schema(entry)
            res = await flow.async_step_settings()
            self.assertEqual(res["type"], "form")
            self.assertEqual(res["step_id"], "init")
            markers = {m.schema: m for m in res["data_schema"].schema}
            # Fake `section()` wraps the schema value: section.schema is the
            # vol.Schema namespace whose .schema is the fields dict.
            _adv_marker = markers["advanced"]
            _section = res["data_schema"].schema[_adv_marker]
            advanced = _section.schema.schema
            # Fake markers key the dict by identity, so match on .schema.
            wake_markers = [k for k in advanced if getattr(k, "schema", k) == "wake_enabled"]
            self.assertEqual(bool(wake_markers), expect_field, (low_power, wake_opt))
            if expect_field:
                self.assertIs(wake_markers[0].default, expect_default)

    async def test_scan_pick_confirm_checkbox_and_password_cleared(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry()
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        scanned = [
            cf.WifiNetwork("StrongNet", 5, -45, 5, True),
            cf.WifiNetwork("OpenNet", 0, -60, 0, False),
            cf.WifiNetwork("OldWep", 1, -55, None, True),
        ]
        with patch.object(cf, "_scan_wifi_networks", return_value=scanned):
            sel = await flow.async_step_wifi_select()
        self.assertEqual(sel["step_id"], "wifi_select")
        opts = next(iter(sel["data_schema"].schema.values()))
        self.assertIn("StrongNet", opts)
        self.assertIn("OpenNet", opts)
        self.assertNotIn("OldWep", opts)
        self.assertIn("__manual__", opts)

        # Open network routes through wifi_subnet (off -> straight to confirm)
        open_res = await flow.async_step_wifi_select({"wifi_ssid": "OpenNet"})
        self.assertEqual(open_res["step_id"], "wifi_subnet")
        open_confirm = await flow.async_step_wifi_subnet({"different_subnet": False})
        self.assertEqual(open_confirm["step_id"], "wifi_confirm")
        self.assertEqual(open_confirm["description_placeholders"]["subnet_line"], "")

        # Secured network routes through wifi_subnet -> wifi_password and validates length
        sub_step = await flow.async_step_wifi_select({"wifi_ssid": "StrongNet"})
        self.assertEqual(sub_step["step_id"], "wifi_subnet")
        pwd_step = await flow.async_step_wifi_subnet({"different_subnet": False})
        self.assertEqual(pwd_step["step_id"], "wifi_password")
        bad_pwd = await flow.async_step_wifi_password({"wifi_password": "short"})
        self.assertEqual(bad_pwd["errors"], {"wifi_password": "invalid_wifi_password"})
        self.assertEqual(flow._wifi_password, "")

        confirm_step = await flow.async_step_wifi_password({"wifi_password": "validpassword"})
        self.assertEqual(confirm_step["step_id"], "wifi_confirm")
        self.assertNotIn("validpassword", str(confirm_step["description_placeholders"]))

        # Checkbox required before proceeding
        blocked = await flow.async_step_wifi_confirm({"confirm_reachable": False})
        self.assertEqual(blocked["errors"], {"confirm_reachable": "confirm_reachable_required"})

        # Checked confirm launches progress task, swallows disconnect, updates host
        with (
            patch.object(cf, "_send_set_wifi_once", return_value="sent") as send_mock,
            patch.object(cf, "_rediscover_after_wifi_change", return_value="198.51.100.42"),
        ):
            prog = await flow.async_step_wifi_confirm({"confirm_reachable": True})
            self.assertEqual(prog["type"], "progress")
            await prog["progress_task"]
            done = await flow.async_step_wifi_apply()
        self.assertEqual(done["type"], "progress_done")
        self.assertEqual(done["next_step_id"], "wifi_done")
        send_mock.assert_called_once()
        self.assertEqual(flow._wifi_password, "")
        self.assertEqual(entry.data["host"], "198.51.100.42")
        self.assertNotIn("validpassword", str(entry.data))
        self.assertNotIn("validpassword", str(entry.options))

        # Re-entering wifi_apply after completion must NOT re-send set_wifi
        with patch.object(cf, "_send_set_wifi_once") as second_send:
            reenter = await flow.async_step_wifi_apply()
        self.assertEqual(reenter["type"], "progress_done")
        self.assertEqual(reenter["next_step_id"], "wifi_done")
        second_send.assert_not_called()

    async def test_apply_time_gating_blocks_coexist_wired_and_missing_runtime(self) -> None:
        cf = _load_config_flow()
        cases = [
            _FakeEntry(
                entry_id="coexist",
                data={"host": "198.51.100.11", "owner_password": "pw", "user_id": ""},
                runtime_data=types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "1"})),
            ),
            _FakeEntry(
                entry_id="wired",
                data={"host": "198.51.100.12", "owner_password": "pw", "user_id": "123"},
                runtime_data=types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "0"})),
            ),
            _FakeEntry(
                entry_id="no-rt",
                data={"host": "198.51.100.13", "owner_password": "pw", "user_id": "123"},
                runtime_data=None,
            ),
        ]
        for entry in cases:
            flow = cf.OkamOptionsFlow(entry)
            flow.hass = self._make_hass(entry)
            flow._wifi_ssid = "NewNet"
            flow._wifi_password = "validpassword"
            with patch.object(cf, "_send_set_wifi_once") as send_mock:
                res_confirm = await flow.async_step_wifi_confirm({"confirm_reachable": True})
                self.assertEqual(res_confirm["type"], "abort")
                self.assertEqual(res_confirm["reason"], "wifi_send_failed")
                res_apply = await flow.async_step_wifi_apply()
                self.assertEqual(res_apply["type"], "abort")
                self.assertEqual(res_apply["reason"], "wifi_send_failed")
                await flow._async_wifi_apply_task()
                send_mock.assert_not_called()
            self.assertEqual(flow._wifi_password, "")

    async def test_implausible_host_and_cancellation_leave_entry_untouched(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10")
        before = dict(entry.data)
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        flow._wifi_ssid = "NewNet"
        flow._wifi_password = "validpassword"

        with (
            patch.object(cf, "_send_set_wifi_once", return_value="sent"),
            patch.object(cf, "_rediscover_after_wifi_change", return_value="127.0.0.1"),
        ):
            prog = await flow.async_step_wifi_confirm({"confirm_reachable": True})
            await prog["progress_task"]
            done = await flow.async_step_wifi_apply()
        self.assertEqual(done["next_step_id"], "wifi_timeout")
        self.assertEqual(entry.data, before)

        # Verify retries=1 passed to OkamSession (no session-level double-send)
        seen_configs = []
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = None
        fake_client = MagicMock()

        def _make_session(_creds, cfg):
            seen_configs.append(cfg)
            return fake_session

        with (
            patch.object(cf, "OkamSession", side_effect=_make_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
        ):
            cf._send_set_wifi_once(
                Credentials(host="198.51.100.10", owner_password="pw", user_id="123"),
                "NewNet",
                "validpassword",
                5,
            )
        self.assertEqual(len(seen_configs), 1)
        self.assertEqual(seen_configs[0].retries, 1)

    async def test_scan_failure_falls_back_to_manual(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry()
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        with patch.object(cf, "_scan_wifi_networks", return_value=None):
            res = await flow.async_step_wifi_select()
        self.assertEqual(res["step_id"], "wifi_manual")
        self.assertEqual(res["errors"], {"base": "wifi_scan_unavailable"})

    async def test_manual_ssid_preserves_spaces_and_checks_utf8_bytes_and_ascii_pwd(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry()
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        # All-whitespace rejected
        ws = await flow.async_step_wifi_manual({"wifi_ssid": "   ", "wifi_security": "5"})
        self.assertEqual(ws["errors"], {"wifi_ssid": "invalid_ssid"})

        # U+FFFD replacement char rejected up-front and preserves user inputs on error
        bad_fffd = await flow.async_step_wifi_manual(
            {"wifi_ssid": "Bad\ufffdNet", "wifi_security": "0"}
        )
        self.assertEqual(bad_fffd["errors"], {"wifi_ssid": "invalid_ssid"})
        bad_defaults = {m.schema: m.default for m in bad_fffd["data_schema"].schema}
        self.assertEqual(bad_defaults["wifi_ssid"], "Bad\ufffdNet")
        self.assertEqual(bad_defaults["wifi_security"], "0")

        # 33 UTF-8 bytes (11 3-byte chars) rejected; 32 UTF-8 bytes (10 3-byte + 2 ASCII) accepted
        too_long = await flow.async_step_wifi_manual({"wifi_ssid": "测" * 11, "wifi_security": "5"})
        self.assertEqual(too_long["errors"], {"wifi_ssid": "invalid_ssid"})

        exact_32 = "测" * 10 + "ab"
        self.assertEqual(len(exact_32.encode("utf-8")), 32)
        ok_32 = await flow.async_step_wifi_manual({"wifi_ssid": exact_32, "wifi_security": "5"})
        self.assertEqual(ok_32["step_id"], "wifi_subnet")
        self.assertEqual(flow._wifi_ssid, exact_32)

        # Trailing space in SSID is preserved through manual entry -> subnet -> password -> confirm quotes
        spaced = await flow.async_step_wifi_manual({"wifi_ssid": "My Net ", "wifi_security": "5"})
        self.assertEqual(spaced["step_id"], "wifi_subnet")
        self.assertEqual(flow._wifi_ssid, "My Net ")
        pwd_after_sub = await flow.async_step_wifi_subnet({"different_subnet": False})
        self.assertEqual(pwd_after_sub["step_id"], "wifi_password")

        # Non-ASCII and non-string passwords rejected
        non_ascii = await flow.async_step_wifi_password({"wifi_password": "café1234"})
        self.assertEqual(non_ascii["errors"], {"wifi_password": "invalid_wifi_password"})
        self.assertEqual(flow._wifi_password, "")
        non_str = await flow.async_step_wifi_password({"wifi_password": None})
        self.assertEqual(non_str["errors"], {"wifi_password": "invalid_wifi_password"})
        self.assertEqual(flow._wifi_password, "")

        # ASCII password accepted and confirm receives exact unstripped SSID
        confirm = await flow.async_step_wifi_password({"wifi_password": "valid pw!"})
        self.assertEqual(confirm["step_id"], "wifi_confirm")
        self.assertEqual(confirm["description_placeholders"]["ssid"], "My Net ")

    async def test_timeout_leaves_entry_host_unchanged(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10")
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        flow._wifi_ssid = "NewNet"
        flow._wifi_authtype = 5
        flow._wifi_password = "validpassword"

        with (
            patch.object(cf, "_send_set_wifi_once", return_value="sent") as send_mock,
            patch.object(cf, "_rediscover_after_wifi_change", return_value=None),
        ):
            prog = await flow.async_step_wifi_confirm({"confirm_reachable": True})
            await prog["progress_task"]
            done = await flow.async_step_wifi_apply()
        self.assertEqual(done["next_step_id"], "wifi_timeout")
        send_mock.assert_called_once()
        self.assertEqual(entry.data["host"], "198.51.100.10")

    async def test_send_set_wifi_once_swallows_only_mid_send_disconnect(self) -> None:
        cf = _load_config_flow()
        creds = Credentials(host="198.51.100.10", owner_password="pw", user_id="123")
        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = None
        fake_client = MagicMock()
        fake_client.set_wifi.side_effect = cf.OkamError("no response frames received")

        with (
            patch.object(cf, "OkamSession", return_value=fake_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
        ):
            status = cf._send_set_wifi_once(creds, "NewNet", "validpassword", 5)
        self.assertEqual(status, "sent")
        self.assertEqual(fake_client.set_wifi.call_count, 1)

        # Pre-send session open failure must NOT be treated as 'sent'
        fake_client.set_wifi.reset_mock()
        fake_client.set_wifi.side_effect = None
        fake_session.__enter__.side_effect = cf.OkamError("no discovery response")
        with (
            patch.object(cf, "OkamSession", return_value=fake_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
        ):
            open_fail = cf._send_set_wifi_once(creds, "NewNet", "validpassword", 5)
        self.assertEqual(open_fail, "rejected")
        fake_client.set_wifi.assert_not_called()

        fake_session.__enter__.side_effect = None
        fake_client.set_wifi.side_effect = cf.OkamError("camera rejected request (result=-2)")
        with (
            patch.object(cf, "OkamSession", return_value=fake_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
        ):
            rejected = cf._send_set_wifi_once(creds, "NewNet", "validpassword", 5)
        self.assertEqual(rejected, "rejected")

    def test_rediscovery_phase_ordering_and_subnet_timeout(self) -> None:
        cf = _load_config_flow()
        creds = Credentials(
            host="198.51.100.10",
            owner_password="pw",
            user_id="123",
            vuid="VUID-TARGET",
            transport_uid="VPTN-000123",
        )
        events: list[str] = []
        clock = [0.0]

        def _now() -> float:
            return clock[0]

        def _sleep(sec: float) -> None:
            clock[0] += sec

        def _verify(_c, host: str) -> bool:
            events.append(f"verify:{host}")
            return host == "198.51.100.30"

        def _bcast_pppp(_t: float) -> list[str]:
            events.append("bcast_pppp")
            return ["198.51.100.20"]

        def _bcast_hlp2p(_t: float) -> dict[str, str]:
            events.append("bcast_hlp2p")
            return {}

        def _subnet(cidr: str, timeout: float = 1.5):
            events.append(f"subnet:{cidr}")
            return ["198.51.100.20", "198.51.100.30"], {"198.51.100.30": "VPTN-000123"}

        with (
            patch.object(cf, "_verify_camera_host", side_effect=_verify),
            patch.object(cf, "_safe_discover", side_effect=_bcast_pppp),
            patch.object(cf, "_safe_discover_hlp2p", side_effect=_bcast_hlp2p),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            found = cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=30.0,
                primary_subnet="198.51.100.0/24",
                sleep_fn=_sleep,
                monotonic_fn=_now,
            )

        self.assertEqual(found, "198.51.100.30")
        # Exact phase order: (a) old IP -> (b) broadcast -> (c) subnet (skipping already-tried)
        self.assertEqual(
            events,
            [
                "verify:198.51.100.10",
                "bcast_pppp",
                "bcast_hlp2p",
                "verify:198.51.100.20",
                "subnet:198.51.100.0/24",
                "verify:198.51.100.30",
            ],
        )

        # Camera moved to an unreachable different subnet -> rediscovery times out (None)
        with (
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", return_value=([], {})),
        ):
            clock[0] = 0.0
            missing = cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=10.0,
                primary_subnet="198.51.100.0/24",
                sleep_fn=_sleep,
                monotonic_fn=_now,
            )
        self.assertIsNone(missing)

    def test_rediscovery_matches_vuid_and_rejects_wrong_camera(self) -> None:
        cf = _load_config_flow()
        self.assertTrue(
            cf._status_matches_vuid({"result": "0", "realdeviceid": "VUID-1"}, "VUID-1")
        )
        self.assertFalse(
            cf._status_matches_vuid({"result": "0", "realdeviceid": "VUID-OTHER"}, "VUID-1")
        )
        self.assertFalse(cf._status_matches_vuid({"result": "0"}, "VUID-1"))

    async def test_declared_subnet_toggle_validation_persistence_and_phase_c2(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(
            host="198.51.100.10", vuid="VUID-TARGET", transport_uid="VPTN-000123"
        )
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        def _schema_keys(res) -> list[str]:
            return [m.schema for m in res["data_schema"].schema]

        def _schema_defaults(res) -> dict[str, object]:
            return {m.schema: m.default for m in res["data_schema"].schema}

        # Enter manual secured network -> routes to wifi_subnet (phase 1: toggle only)
        step = await flow.async_step_wifi_manual(
            {"wifi_ssid": "MainRouter", "wifi_security": "4"}
        )
        self.assertEqual(step["step_id"], "wifi_subnet")
        self.assertEqual(_schema_keys(step), ["different_subnet"])
        self.assertFalse(_schema_defaults(step)["different_subnet"])

        # Toggle off ignores whatever text is in wifi_target_subnet
        off_res = await flow.async_step_wifi_subnet(
            {"different_subnet": False, "wifi_target_subnet": "203.0.113.0/24"}
        )
        self.assertEqual(off_res["step_id"], "wifi_password")
        self.assertEqual(flow._wifi_target_subnet, "")
        self.assertFalse(flow._wifi_different_subnet)

        # Phase 1 toggle ON with empty/omitted subnet reveals the field without errors
        reveal = await flow.async_step_wifi_subnet({"different_subnet": True})
        self.assertEqual(reveal["step_id"], "wifi_subnet")
        self.assertEqual(reveal["errors"], {})
        self.assertEqual(_schema_keys(reveal), ["different_subnet", "wifi_target_subnet"])
        self.assertTrue(_schema_defaults(reveal)["different_subnet"])
        self.assertTrue(flow._wifi_different_subnet)

        # Phase 2: invalid inputs rejected and keep the field visible (nothing sent)
        with patch.object(cf, "_send_set_wifi_once") as send_mock:
            for bad, expected_err in [
                ("", "invalid_subnet"),
                ("127.0.0.1", "invalid_subnet"),
                ("0.0.0.0", "invalid_subnet"),
                ("not-a-subnet", "invalid_subnet"),
                ("203.0.999", "invalid_subnet"),
                ("203.0.0.0/16", "subnet_too_large"),
            ]:
                err_res = await flow.async_step_wifi_subnet(
                    {"different_subnet": True, "wifi_target_subnet": bad}
                )
                self.assertEqual(err_res["step_id"], "wifi_subnet")
                self.assertEqual(err_res["errors"], {"wifi_target_subnet": expected_err})
                self.assertEqual(
                    _schema_keys(err_res), ["different_subnet", "wifi_target_subnet"]
                )
                self.assertTrue(_schema_defaults(err_res)["different_subnet"])
                self.assertEqual(entry.data["host"], "198.51.100.10")
            send_mock.assert_not_called()

        # Phase 2: bare IP normalizes to /24 and persists through password -> confirm
        pwd_res = await flow.async_step_wifi_subnet(
            {"different_subnet": True, "wifi_target_subnet": "203.0.113.1"}
        )
        self.assertEqual(pwd_res["step_id"], "wifi_password")
        self.assertEqual(flow._wifi_target_subnet, "203.0.113.0/24")

        confirm_res = await flow.async_step_wifi_password({"wifi_password": "validpassword"})
        self.assertEqual(confirm_res["step_id"], "wifi_confirm")
        self.assertIn(
            "203.0.113.0/24", confirm_res["description_placeholders"]["subnet_line"]
        )

        # Confirm passes declared_subnet into rediscovery and updates host
        seen_declared: list[str | None] = []

        def _fake_rediscover(_creds, *, old_host, timeout, declared_subnet=None, cancel_event=None):
            seen_declared.append(declared_subnet)
            return "203.0.113.120"

        with (
            patch.object(cf, "_send_set_wifi_once", return_value="sent") as send_mock,
            patch.object(cf, "_rediscover_after_wifi_change", side_effect=_fake_rediscover),
        ):
            prog = await flow.async_step_wifi_confirm({"confirm_reachable": True})
            await prog["progress_task"]
            done = await flow.async_step_wifi_apply()
        self.assertEqual(done["next_step_id"], "wifi_done")
        self.assertEqual(seen_declared, ["203.0.113.0/24"])
        self.assertEqual(entry.data["host"], "203.0.113.120")
        send_mock.assert_called_once()

        # Direct single-submit with toggle ON + valid subnet still works in one call
        dflow = cf.OkamOptionsFlow(entry)
        dflow.hass = self._make_hass(entry)
        await dflow.async_step_wifi_manual({"wifi_ssid": "MainRouter", "wifi_security": "4"})
        direct_res = await dflow.async_step_wifi_subnet(
            {"different_subnet": True, "wifi_target_subnet": "203.0.113.*"}
        )
        self.assertEqual(direct_res["step_id"], "wifi_password")
        self.assertEqual(dflow._wifi_target_subnet, "203.0.113.0/24")

    def test_subnet_normalization_matrix_and_consumers(self) -> None:
        cf = _load_config_flow()
        for raw, expected in [
            ("203.0.113.0/24", "203.0.113.0/24"),
            ("203.0.113.5/24", "203.0.113.0/24"),
            ("203.0.113.*", "203.0.113.0/24"),
            ("203.0.113.1", "203.0.113.0/24"),
            ("203.0.113", "203.0.113.0/24"),
            ("203.0.113.", "203.0.113.0/24"),
            ("  203.0.113.42  ", "203.0.113.0/24"),
        ]:
            self.assertEqual(cf._normalize_declared_subnet(raw), expected, raw)

        for bad in [
            "",
            "   ",
            "not-a-subnet",
            "203.0",
            "203.0.113.999",
            "203.0.999",
            "127.0.0.1",
            "127.0.0.*",
            "127.0.0",
            "127.0.0.",
            "127.0.0.0/24",
            "169.254.1.*",
            "169.254.1",
            "169.254.1.0/24",
            "224.0.0.*",
            "224.0.0",
            "0.0.0.0",
            "0.0.0.*",
            "0.0.0",
            "0.1.2.*",
            "255.255.255.*",
            "203.0.113..*",
        ]:
            with self.assertRaises(ValueError, msg=bad):
                cf._normalize_declared_subnet(bad)

        with self.assertRaises(ValueError) as ctx:
            cf._normalize_declared_subnet("203.0.0.0/16")
        self.assertIn("too large", str(ctx.exception))

        # Recovery target keeps single-IP-first for exact IPv4, normalizes subnet forms
        self.assertEqual(
            cf._parse_wifi_recovery_target("203.0.113.50"), ("203.0.113.50", False)
        )
        self.assertEqual(
            cf._parse_wifi_recovery_target("203.0.113.0/24"), ("203.0.113.0/24", True)
        )
        self.assertEqual(
            cf._parse_wifi_recovery_target("203.0.113.*"), ("203.0.113.0/24", True)
        )
        self.assertEqual(
            cf._parse_wifi_recovery_target("203.0.113"), ("203.0.113.0/24", True)
        )
        self.assertEqual(
            cf._parse_wifi_recovery_target("203.0.113."), ("203.0.113.0/24", True)
        )
        self.assertIsNone(cf._parse_wifi_recovery_target("203.0.0.0/16"))
        self.assertIsNone(cf._parse_wifi_recovery_target("127.0.0.1"))
        self.assertIsNone(cf._parse_wifi_recovery_target("127.0.0.*"))
        self.assertIsNone(cf._parse_wifi_recovery_target("169.254.1"))
        self.assertIsNone(cf._parse_wifi_recovery_target("224.0.0.0/24"))

        # Phase c2 normalizes declared_subnet and skips double-scan when equal to primary
        creds = Credentials(
            host="198.51.100.10", owner_password="pw", user_id="123", vuid="VUID-TARGET"
        )
        scanned: list[str] = []
        clock = [0.0]

        def _subnet(cidr: str, timeout: float = 1.5):
            scanned.append(cidr)
            return [], {}

        with (
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=6.0,
                primary_subnet="198.51.100.0/24",
                declared_subnet="203.0.113.1",
                sleep_fn=lambda s: clock.__setitem__(0, clock[0] + s),
                monotonic_fn=lambda: clock[0],
            )
        self.assertEqual(scanned, ["198.51.100.0/24", "203.0.113.0/24"])

        scanned.clear()
        clock[0] = 0.0
        with (
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=6.0,
                primary_subnet="198.51.100.0/24",
                declared_subnet="198.51.100.1",
                sleep_fn=lambda s: clock.__setitem__(0, clock[0] + s),
                monotonic_fn=lambda: clock[0],
            )
        self.assertEqual(scanned, ["198.51.100.0/24"])

    async def test_wifi_subnet_two_phase_empty_submit_reveals_field(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry()
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        await flow.async_step_wifi_manual({"wifi_ssid": "MainRouter", "wifi_security": "4"})

        # First submit with toggle ON + empty string reveals field without error
        reveal = await flow.async_step_wifi_subnet(
            {"different_subnet": True, "wifi_target_subnet": ""}
        )
        self.assertEqual(reveal["step_id"], "wifi_subnet")
        self.assertEqual(reveal["errors"], {})
        self.assertEqual(
            [m.schema for m in reveal["data_schema"].schema],
            ["different_subnet", "wifi_target_subnet"],
        )

        # Second submit with empty string fails validation and keeps field visible
        empty_err = await flow.async_step_wifi_subnet(
            {"different_subnet": True, "wifi_target_subnet": ""}
        )
        self.assertEqual(empty_err["step_id"], "wifi_subnet")
        self.assertEqual(empty_err["errors"], {"wifi_target_subnet": "invalid_subnet"})
        self.assertEqual(
            [m.schema for m in empty_err["data_schema"].schema],
            ["different_subnet", "wifi_target_subnet"],
        )

        # Phase 2 with omitted optional key still validates (not silent re-render)
        omitted_err = await flow.async_step_wifi_subnet({"different_subnet": True})
        self.assertEqual(omitted_err["step_id"], "wifi_subnet")
        self.assertEqual(omitted_err["errors"], {"wifi_target_subnet": "invalid_subnet"})

        # Phase 2 validation error preserves the user's typed text
        bad_err = await flow.async_step_wifi_subnet(
            {"different_subnet": True, "wifi_target_subnet": "127.0.0.*"}
        )
        self.assertEqual(bad_err["errors"], {"wifi_target_subnet": "invalid_subnet"})
        self.assertEqual(
            {m.schema: m.default for m in bad_err["data_schema"].schema}[
                "wifi_target_subnet"
            ],
            "127.0.0.*",
        )

        # User can still toggle OFF after reveal to clear and proceed
        off_after_reveal = await flow.async_step_wifi_subnet({"different_subnet": False})
        self.assertEqual(off_after_reveal["step_id"], "wifi_password")
        self.assertFalse(flow._wifi_different_subnet)
        self.assertEqual(flow._wifi_target_subnet, "")

    async def test_settings_camera_ip_field_and_password_push_order(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(
            host="198.51.100.10", vuid="VUID-1", transport_uid="VPTN-000123"
        )
        entry.data["rtsp_password"] = "oldrtsp"
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        # Form renders host top-level before advanced, prefilled from entry.data
        form = await flow.async_step_settings()
        self.assertEqual(form["step_id"], "init")
        keys = [m.schema for m in form["data_schema"].schema]
        defaults = {m.schema: m.default for m in form["data_schema"].schema}
        self.assertIn("host", keys)
        self.assertLess(keys.index("host"), keys.index("advanced"))
        self.assertEqual(defaults["host"], "198.51.100.10")

        # Unchanged IP is a no-op (no verify, no update_entry)
        with (
            patch.object(cf, "_verify_camera_host") as verify_mock,
            patch.object(
                flow.hass.config_entries,
                "async_update_entry",
                wraps=flow.hass.config_entries.async_update_entry,
            ) as update_mock,
        ):
            saved = await flow.async_step_settings(
                {"host": "198.51.100.10", "rtsp_password": "oldrtsp", "advanced": {}}
            )
        self.assertEqual(saved["type"], "create_entry")
        verify_mock.assert_not_called()
        update_mock.assert_not_called()

        # Invalid IP rejected without verify or saving host/options
        with patch.object(cf, "_verify_camera_host") as verify_mock:
            for bad in ["", "not-an-ip", "127.0.0.1", "0.0.0.0"]:
                res = await flow.async_step_settings(
                    {"host": bad, "rtsp_password": "newrtsp", "advanced": {}}
                )
                self.assertEqual(res["type"], "form")
                self.assertEqual(res["errors"], {"host": "invalid_camera_ip"})
                self.assertEqual(entry.data["host"], "198.51.100.10")
                self.assertEqual(entry.options, {})
            verify_mock.assert_not_called()

        # Unverified IP rejected; password push not run; entry data & options untouched
        with (
            patch.object(cf, "_verify_camera_host", return_value=False) as verify_mock,
            patch.object(cf, "OkamSession") as sess_mock,
        ):
            res = await flow.async_step_settings(
                {"host": "203.0.113.50", "rtsp_password": "newrtsp", "advanced": {}}
            )
        self.assertEqual(res["type"], "form")
        self.assertEqual(res["errors"], {"host": "camera_ip_unreachable"})
        verify_mock.assert_called_once()
        self.assertEqual(verify_mock.call_args.args[0].host, "203.0.113.50")
        self.assertEqual(verify_mock.call_args.args[1], "203.0.113.50")
        sess_mock.assert_not_called()
        self.assertEqual(entry.data["host"], "198.51.100.10")
        self.assertEqual(entry.options, {})

        # Partial failure: IP verified, but RTSP password push fails (OkamError or OSError) ->
        # host NOT saved, options NOT saved
        for err in (cf.OkamError("set_users failed"), OSError("network unreachable")):
            with (
                patch.object(cf, "_verify_camera_host", return_value=True),
                patch.object(cf, "OkamSession", side_effect=err),
            ):
                push_fail = await flow.async_step_settings(
                    {"host": "203.0.113.50", "rtsp_password": "newrtsp", "advanced": {}}
                )
            self.assertEqual(push_fail["type"], "form")
            self.assertEqual(push_fail["errors"], {"base": "cannot_connect"})
            self.assertEqual(entry.data["host"], "198.51.100.10")
            self.assertEqual(entry.options, {})

        # Real HA round-trip: submitting step_id="init" form routes via async_step_init(user_input)
        with patch.object(cf, "_verify_camera_host", return_value=True):
            via_init = await flow.async_step_init(
                {"host": "198.51.100.10", "rtsp_password": "oldrtsp", "advanced": {}}
            )
        self.assertEqual(via_init["type"], "create_entry")

        # Verified IP + RTSP password change: verify FIRST, push password to NEW host,
        # merge entry.data preserving all other keys, and save options
        events: list[str] = []
        original_data = dict(entry.data)

        def _verify(creds, host):
            events.append(f"verify:{creds.host}:{host}")
            return True

        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = None
        fake_client = MagicMock()

        def _make_session(creds):
            events.append(f"push_session:{creds.host}")
            return fake_session

        with (
            patch.object(cf, "_verify_camera_host", side_effect=_verify),
            patch.object(cf, "OkamSession", side_effect=_make_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
        ):
            ok = await flow.async_step_settings(
                {"host": "203.0.113.50", "rtsp_password": "newrtsp", "advanced": {}}
            )
        self.assertEqual(ok["type"], "create_entry")
        self.assertEqual(ok["data"]["rtsp_password"], "newrtsp")
        self.assertEqual(
            events,
            ["verify:203.0.113.50:203.0.113.50", "push_session:203.0.113.50"],
        )
        fake_client.enable_rtsp_onvif.assert_called_once_with(
            fake_session, rtsp_password="newrtsp"
        )
        expected_data = dict(original_data)
        expected_data["host"] = "203.0.113.50"
        self.assertEqual(entry.data, expected_data)

        # Loaded entry with update_entry_without_reload avoids duplicate reloads when options also change
        coord_calls: list[dict] = []

        class _FakeCoord:
            def __init__(self, target_entry):
                self._entry = target_entry

            def update_entry_without_reload(self, *, data=None, options=None):
                coord_calls.append({"data": data, "options": options})
                if data is not None:
                    self._entry.data = dict(data)

        loaded = _FakeEntry(
            entry_id="l1",
            data={
                "host": "198.51.100.10",
                "owner_password": "pw",
                "user_id": "123",
                "rtsp_password": "old",
            },
            options={},
        )
        loaded.runtime_data = _FakeCoord(loaded)
        lflow = cf.OkamOptionsFlow(loaded)
        lflow.hass = self._make_hass(loaded)
        with (
            patch.object(cf, "_verify_camera_host", return_value=True),
            patch.object(
                lflow.hass.config_entries,
                "async_update_entry",
                wraps=lflow.hass.config_entries.async_update_entry,
            ) as update_mock,
        ):
            lres = await lflow.async_step_settings(
                {"host": "203.0.113.51", "rtsp_password": "old", "advanced": {}}
            )
        self.assertEqual(lres["type"], "create_entry")
        self.assertEqual(len(coord_calls), 1)
        self.assertEqual(coord_calls[0]["data"]["host"], "203.0.113.51")
        update_mock.assert_not_called()

        # Coexist entry: allows IP change using stored ExUser creds (no user_id)
        coexist = _FakeEntry(
            entry_id="c1",
            data={
                "host": "198.51.100.11",
                "owner_password": "old_ex_pw",
                "user_id": "",
                "rtsp_password": "old_ex_pw",
                "vuid": "VUID-COEX",
            },
            options={"rtsp_password": "latest_ex_pw", "go2rtc_url": ""},
        )
        cflow = cf.OkamOptionsFlow(coexist)
        cflow.hass = self._make_hass(coexist)
        with patch.object(cf, "_verify_camera_host", return_value=True) as verify_mock:
            cres = await cflow.async_step_settings(
                {"host": "203.0.113.60", "rtsp_password": "latest_ex_pw", "advanced": {}}
            )
        self.assertEqual(cres["type"], "create_entry")
        self.assertEqual(verify_mock.call_args.args[0].user_id, "")
        self.assertEqual(verify_mock.call_args.args[0].owner_password, "latest_ex_pw")
        self.assertEqual(verify_mock.call_args.args[0].host, "203.0.113.60")
        self.assertEqual(coexist.data["host"], "203.0.113.60")
        self.assertEqual(coexist.data["owner_password"], "old_ex_pw")
        self.assertEqual(coexist.data["vuid"], "VUID-COEX")

    def test_rediscovery_phase_c2_scans_declared_subnet_and_skips_when_none(self) -> None:
        cf = _load_config_flow()
        creds = Credentials(
            host="198.51.100.10",
            owner_password="pw",
            user_id="123",
            vuid="VUID-TARGET",
            transport_uid="VPTN-000123",
        )
        events: list[str] = []
        clock = [0.0]

        def _now() -> float:
            return clock[0]

        def _sleep(sec: float) -> None:
            events.append("sleep")
            clock[0] += sec

        def _subnet(cidr: str, timeout: float = 1.5):
            events.append(f"subnet:{cidr}")
            if cidr == "203.0.113.0/24":
                return (
                    ["203.0.113.20", "203.0.113.120"],
                    {"203.0.113.120": "VPTN-000123"},
                )
            return [], {}

        def _verify(_c, host: str) -> bool:
            events.append(f"verify:{host}")
            return host == "203.0.113.120"

        with (
            patch.object(cf, "_verify_camera_host", side_effect=_verify),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            found = cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=30.0,
                primary_subnet="198.51.100.0/24",
                declared_subnet="203.0.113.0/24",
                sleep_fn=_sleep,
                monotonic_fn=_now,
            )

        self.assertEqual(found, "203.0.113.120")
        # Phase order: initial sleep -> old IP -> primary subnet -> declared subnet (c2)
        self.assertEqual(
            events,
            [
                "sleep",
                "verify:198.51.100.10",
                "subnet:198.51.100.0/24",
                "subnet:203.0.113.0/24",
                "verify:203.0.113.120",
            ],
        )

        # Toggle off (declared_subnet=None) never scans the extra subnet
        events.clear()
        clock[0] = 0.0
        with (
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=6.0,
                primary_subnet="198.51.100.0/24",
                declared_subnet=None,
                sleep_fn=_sleep,
                monotonic_fn=_now,
            )
        self.assertIn("subnet:198.51.100.0/24", events)
        self.assertNotIn("subnet:203.0.113.0/24", events)

        # Declared subnet equal to primary subnet is not scanned twice in one pass
        events.clear()
        clock[0] = 0.0
        with (
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_safe_discover", return_value=[]),
            patch.object(cf, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf, "_safe_discover_subnet", side_effect=_subnet),
        ):
            cf._rediscover_after_wifi_change(
                creds,
                old_host="198.51.100.10",
                timeout=6.0,
                primary_subnet="198.51.100.0/24",
                declared_subnet="198.51.100.0/24",
                sleep_fn=_sleep,
                monotonic_fn=_now,
            )
        self.assertEqual(events.count("subnet:198.51.100.0/24"), 1)

    async def test_wifi_recovery_single_ip_success_and_single_send(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10", vuid="VUID-1")
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        flow._wifi_ssid = "MainRouter"
        flow._wifi_authtype = 4
        flow._wifi_password = "validpassword"

        fake_session = MagicMock()
        fake_session.__enter__.return_value = fake_session
        fake_session.__exit__.return_value = None
        fake_client = MagicMock()

        with (
            patch.object(cf, "OkamSession", return_value=fake_session),
            patch.object(cf, "OkamClient", return_value=fake_client),
            patch.object(cf, "_rediscover_after_wifi_change", return_value=None),
        ):
            prog = await flow.async_step_wifi_confirm({"confirm_reachable": True})
            await prog["progress_task"]
            done = await flow.async_step_wifi_apply()
            self.assertEqual(done["next_step_id"], "wifi_timeout")

            timeout_form = await flow.async_step_wifi_timeout()
            self.assertEqual(timeout_form["step_id"], "wifi_timeout")
            rec_form = await flow.async_step_wifi_timeout({})
            self.assertEqual(rec_form["step_id"], "wifi_recovery")

            with (
                patch.object(cf, "_safe_discover_subnet") as sub_mock,
                patch.object(cf, "_verify_camera_host", return_value=True) as verify_mock,
            ):
                # Invalid input rejected first, then failed check, then success
                bad = await flow.async_step_wifi_recovery(
                    {"wifi_recovery_target": "127.0.0.1"}
                )
                self.assertEqual(bad["step_id"], "wifi_recovery")
                self.assertEqual(
                    bad["errors"], {"wifi_recovery_target": "invalid_recovery_target"}
                )
                self.assertEqual(entry.data["host"], "198.51.100.10")

                verify_mock.return_value = False
                not_found = await flow.async_step_wifi_recovery(
                    {"wifi_recovery_target": "203.0.113.55"}
                )
                self.assertEqual(not_found["step_id"], "wifi_recovery")
                self.assertEqual(
                    not_found["errors"],
                    {"wifi_recovery_target": "wifi_recovery_not_found"},
                )
                self.assertEqual(entry.data["host"], "198.51.100.10")

                verify_mock.return_value = True
                ok = await flow.async_step_wifi_recovery(
                    {"wifi_recovery_target": "203.0.113.120"}
                )
                sub_mock.assert_not_called()

        self.assertEqual(ok["type"], "abort")
        self.assertEqual(ok["reason"], "wifi_changed")
        self.assertEqual(ok["description_placeholders"], {"host": "203.0.113.120"})
        self.assertEqual(entry.data["host"], "203.0.113.120")
        self.assertEqual(fake_client.set_wifi.call_count, 1)

    async def test_wifi_recovery_cidr_prioritize_and_all_rejected(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(
            host="198.51.100.10", vuid="VUID-TARGET", transport_uid="VPTN-000123"
        )
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        flow._wifi_ssid = "MainRouter"
        flow._wifi_send_started = True
        flow._wifi_result = "timeout"

        verified_order: list[str] = []

        def _verify(_c, host: str) -> bool:
            verified_order.append(host)
            return host == "203.0.113.120"

        with (
            patch.object(
                cf,
                "_safe_discover_subnet",
                return_value=(
                    ["203.0.113.10", "127.0.0.1", "203.0.113.120"],
                    {"203.0.113.120": "VPTN-000123"},
                ),
            ) as sub_mock,
            patch.object(cf, "_verify_camera_host", side_effect=_verify),
        ):
            ok = await flow.async_step_wifi_recovery(
                {"wifi_recovery_target": "203.0.113.*"}
            )
        sub_mock.assert_called_once_with("203.0.113.0/24", timeout=3.0)
        self.assertEqual(verified_order, ["203.0.113.120"])
        self.assertEqual(ok["type"], "abort")
        self.assertEqual(ok["reason"], "wifi_changed")
        self.assertEqual(entry.data["host"], "203.0.113.120")

        # All candidates rejected leaves host untouched and shows error
        entry2 = self._owner_wifi_entry(host="198.51.100.10", vuid="VUID-TARGET")
        flow2 = cf.OkamOptionsFlow(entry2)
        flow2.hass = self._make_hass(entry2)
        flow2._wifi_ssid = "MainRouter"
        flow2._wifi_send_started = True
        flow2._wifi_result = "timeout"
        with (
            patch.object(
                cf,
                "_safe_discover_subnet",
                return_value=(["203.0.113.10", "203.0.113.20"], {}),
            ),
            patch.object(cf, "_verify_camera_host", return_value=False),
            patch.object(cf, "_send_set_wifi_once") as send_mock,
        ):
            res = await flow2.async_step_wifi_recovery(
                {"wifi_recovery_target": "203.0.113.0/24"}
            )
            send_mock.assert_not_called()
        self.assertEqual(res["step_id"], "wifi_recovery")
        self.assertEqual(
            res["errors"], {"wifi_recovery_target": "wifi_recovery_not_found"}
        )
        self.assertEqual(entry2.data["host"], "198.51.100.10")

    async def test_wifi_recovery_invalid_targets_and_deadline_cancel(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10")
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)
        flow._wifi_send_started = True
        flow._wifi_result = "timeout"

        with (
            patch.object(cf, "_safe_discover_subnet") as sub_mock,
            patch.object(cf, "_verify_camera_host") as verify_mock,
        ):
            for bad in ["", "   ", "not-an-ip", "127.0.0.1", "0.0.0.0", "203.0.0.0/16", "::1"]:
                res = await flow.async_step_wifi_recovery({"wifi_recovery_target": bad})
                self.assertEqual(res["step_id"], "wifi_recovery")
                self.assertEqual(
                    res["errors"], {"wifi_recovery_target": "invalid_recovery_target"}
                )
            sub_mock.assert_not_called()
            verify_mock.assert_not_called()
        self.assertEqual(entry.data["host"], "198.51.100.10")

        # Bounded deadline stops scanning remaining candidates
        clock = [0.0]
        checked: list[str] = []

        def _slow_verify(_c, host: str) -> bool:
            checked.append(host)
            clock[0] += 35.0
            return False

        creds = Credentials(host="198.51.100.10", owner_password="pw", user_id="123")
        with (
            patch.object(
                cf,
                "_safe_discover_subnet",
                return_value=(["203.0.113.1", "203.0.113.2", "203.0.113.3"], {}),
            ),
            patch.object(cf, "_verify_camera_host", side_effect=_slow_verify),
        ):
            found = cf._recover_camera_host(
                creds,
                "203.0.113.0/24",
                is_subnet=True,
                timeout=60.0,
                monotonic_fn=lambda: clock[0],
            )
        self.assertIsNone(found)
        self.assertEqual(checked, ["203.0.113.1", "203.0.113.2"])

    async def test_wifi_recovery_unreachable_before_send(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10")
        flow = cf.OkamOptionsFlow(entry)
        flow.hass = self._make_hass(entry)

        with patch.object(cf, "_send_set_wifi_once") as send_mock:
            res_timeout = await flow.async_step_wifi_timeout()
            self.assertEqual(res_timeout["type"], "abort")
            self.assertEqual(res_timeout["reason"], "wifi_send_failed")

            res_rec = await flow.async_step_wifi_recovery(
                {"wifi_recovery_target": "203.0.113.120"}
            )
            self.assertEqual(res_rec["type"], "abort")
            self.assertEqual(res_rec["reason"], "wifi_send_failed")
            send_mock.assert_not_called()

        # Also blocked if entry loses WiFi/owner eligibility after send
        coexist = _FakeEntry(
            entry_id="c1",
            data={"host": "198.51.100.11", "owner_password": "pw", "user_id": ""},
            runtime_data=types.SimpleNamespace(data=types.SimpleNamespace(status={"haveWifi": "1"})),
        )
        cflow = cf.OkamOptionsFlow(coexist)
        cflow.hass = self._make_hass(coexist)
        cflow._wifi_send_started = True
        cflow._wifi_result = "timeout"
        res_coexist = await cflow.async_step_wifi_recovery(
            {"wifi_recovery_target": "203.0.113.120"}
        )
        self.assertEqual(res_coexist["type"], "abort")
        self.assertEqual(res_coexist["reason"], "wifi_send_failed")

    async def test_direct_step_entry_and_back_navigation_gating(self) -> None:
        cf = _load_config_flow()
        entry = self._owner_wifi_entry(host="198.51.100.10")

        # Direct API entry to wifi_subnet/password/confirm/apply/done without picking SSID aborts
        with patch.object(cf, "_send_set_wifi_once") as send_mock:
            for step_fn, payload in [
                ("async_step_wifi_subnet", {"different_subnet": False}),
                ("async_step_wifi_password", {"wifi_password": "validpassword"}),
                ("async_step_wifi_confirm", {"confirm_reachable": True}),
                ("async_step_wifi_apply", None),
                ("async_step_wifi_done", None),
            ]:
                flow = cf.OkamOptionsFlow(entry)
                flow.hass = self._make_hass(entry)
                res = await getattr(flow, step_fn)(payload)
                self.assertEqual(res["type"], "abort")
                self.assertEqual(res["reason"], "wifi_send_failed")

            # Missing required password on confirm/apply also aborts without sending
            flow_nopwd = cf.OkamOptionsFlow(entry)
            flow_nopwd.hass = self._make_hass(entry)
            flow_nopwd._wifi_ssid = "MainRouter"
            flow_nopwd._wifi_needs_password = True
            self.assertEqual(
                (await flow_nopwd.async_step_wifi_confirm({"confirm_reachable": True}))[
                    "reason"
                ],
                "wifi_send_failed",
            )
            self.assertEqual(
                (await flow_nopwd.async_step_wifi_apply())["reason"],
                "wifi_send_failed",
            )
            send_mock.assert_not_called()

        # Rejected send cannot enter wifi_timeout or wifi_recovery
        rflow = cf.OkamOptionsFlow(entry)
        rflow.hass = self._make_hass(entry)
        rflow._wifi_ssid = "MainRouter"
        rflow._wifi_password = "validpassword"
        with patch.object(cf, "_send_set_wifi_once", return_value="rejected") as send_mock:
            prog = await rflow.async_step_wifi_confirm({"confirm_reachable": True})
            await prog["progress_task"]
            done = await rflow.async_step_wifi_apply()
            self.assertEqual(done["next_step_id"], "wifi_send_failed")
            self.assertEqual(
                (await rflow.async_step_wifi_timeout())["reason"], "wifi_send_failed"
            )
            self.assertEqual(
                (
                    await rflow.async_step_wifi_recovery(
                        {"wifi_recovery_target": "203.0.113.120"}
                    )
                )["reason"],
                "wifi_send_failed",
            )
            # Re-entering confirm/subnet after send_started does not double-send
            self.assertEqual(
                (await rflow.async_step_wifi_confirm({"confirm_reachable": True}))[
                    "reason"
                ],
                "wifi_send_failed",
            )
            self.assertEqual(
                (await rflow.async_step_wifi_subnet({"different_subnet": False}))[
                    "reason"
                ],
                "wifi_send_failed",
            )
            send_mock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
