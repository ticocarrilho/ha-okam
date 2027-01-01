"""Recursive sentinel-secret redaction tests for diagnostics output."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

_INTEGRATION_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"
)


def _load_diagnostics_module():
    """Import custom_components.okam_local.diagnostics with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_diag = types.ModuleType("homeassistant.components.diagnostics")

    def _redact(data, to_redact):
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if k in to_redact else _redact(v, to_redact))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [_redact(item, to_redact) for item in data]
        return data

    ha_diag.async_redact_data = _redact
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]
    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object

    stubs = {
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.diagnostics": ha_diag,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.coordinator": coord_mod,
    }
    with patch.dict(sys.modules, stubs):
        const_spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local.const", _INTEGRATION_DIR / "const.py"
        )
        assert const_spec and const_spec.loader
        const_mod = importlib.util.module_from_spec(const_spec)
        sys.modules["custom_components.okam_local.const"] = const_mod
        const_spec.loader.exec_module(const_mod)

        diag_spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local.diagnostics",
            _INTEGRATION_DIR / "diagnostics.py",
        )
        assert diag_spec and diag_spec.loader
        diag_mod = importlib.util.module_from_spec(diag_spec)
        sys.modules["custom_components.okam_local.diagnostics"] = diag_mod
        diag_spec.loader.exec_module(diag_mod)
    return diag_mod, const_mod


class TestDiagnosticsRedaction(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.diag_mod, cls.const_mod = _load_diagnostics_module()

    async def test_recursive_sentinel_secrets_never_leak(self) -> None:
        sentinels: list[str] = []

        def _sentinel(label: str) -> str:
            val = f"SENTINEL_{label}_SECRET_987654"
            sentinels.append(val)
            return val

        entry_data = {
            key: _sentinel(f"data_{key}")
            for key in sorted(self.diag_mod.TO_REDACT)
        }
        entry_data[self.const_mod.CONF_P2P_KEY] = _sentinel("custom_key")
        entry_data["name"] = "Front Porch"

        entry_options = {
            self.const_mod.CONF_GO2RTC_URL: _sentinel("options_go2rtc_url"),
            self.const_mod.CONF_RTSP_PASSWORD: _sentinel("options_rtsp_pwd"),
            self.const_mod.CONF_LOGIN_TOKEN: _sentinel("options_login_token"),
            "nested": {
                "wifi_ssid": _sentinel("nested_opt_wifi_ssid"),
                "StaSSID": _sentinel("nested_opt_stassid"),
                "wifi_bssid": _sentinel("nested_opt_bssid"),
                "safe_flag": True,
            },
        }

        status = {
            "wifi_ssid": _sentinel("status_wifi_ssid"),
            "ssid": _sentinel("status_ssid"),
            "ap_ssid": _sentinel("status_ap_ssid"),
            "sta_ssid": _sentinel("status_sta_ssid"),
            "wifiSsid": _sentinel("status_wifiSsid"),
            "wifiSSID": _sentinel("status_wifiSSID"),
            "cur_SSID_0": _sentinel("status_cur_ssid_0"),
            "bssid": _sentinel("status_bssid"),
            "wifi_bssid": _sentinel("status_wifi_bssid"),
            "wifi_wpa_psk": _sentinel("status_wifi_wpa_psk"),
            "nested_list": [
                {"SSID_value": _sentinel("status_list_ssid"), "ok": 1},
                {"OWNERPWD": _sentinel("status_list_ownerpwd")},
            ],
            "haveWifi": "1",
        }
        camera_params = {
            "WebPwd": _sentinel("params_webpwd"),
            "ExPwd": _sentinel("params_expwd"),
            "deep": {"nested_ap": {"ssid_name": _sentinel("params_deep_ssid")}},
            "vbright": "128",
        }

        plain_state_ssid = _sentinel("state_plain_wifi_ssid")
        data = types.SimpleNamespace(
            light_on=False,
            whiteled=0,
            ircut="0",
            night_mode="0",
            tracking_enable="0",
            motion_armed="0",
            siren_status="0",
            wifi_ssid=plain_state_ssid,
            status=status,
            camera_params=camera_params,
        )
        coord = types.SimpleNamespace(
            data=data,
            last_update_success=True,
            power_state=types.SimpleNamespace(value="sleeping"),
            update_interval=None,
            _base_update_interval=types.SimpleNamespace(total_seconds=lambda: 30),
            go2rtc_enabled=True,
            detection_manager=None,
            liveview_proxy=types.SimpleNamespace(
                stats=lambda: types.SimpleNamespace(
                    as_diagnostics_dict=lambda: {
                        "stream_url": _sentinel("liveview_stream_url"),
                        "token": _sentinel("liveview_token"),
                        "active_generation": 1,
                    }
                )
            ),
            snapshot_cache=types.SimpleNamespace(
                stats=types.SimpleNamespace(
                    as_dict=lambda: {
                        "hits": 2,
                        "wifi_ssid": _sentinel("snapshot_wifi_ssid"),
                    }
                )
            ),
        )
        entry = types.SimpleNamespace(
            data=entry_data,
            options=entry_options,
            runtime_data=coord,
        )

        payload = await self.diag_mod.async_get_config_entry_diagnostics(None, entry)
        self.assertEqual(payload["coordinator"]["base_interval_seconds"], 30)
        self.assertEqual(payload["coordinator"]["power_state"], "sleeping")
        coord.power_state = None
        payload_none = await self.diag_mod.async_get_config_entry_diagnostics(None, entry)
        self.assertIsNone(payload_none["coordinator"]["power_state"])
        serialized = json.dumps(payload, sort_keys=True)

        self.assertIn(self.const_mod.CONF_GO2RTC_URL, self.diag_mod.TO_REDACT)
        self.assertIn("wifi_ssid", self.diag_mod.TO_REDACT)
        self.assertNotIn("wifi_ssid", payload["state"])
        self.assertEqual(payload["entry"]["data"]["name"], "Front Porch")
        self.assertEqual(payload["status"]["haveWifi"], "1")
        self.assertEqual(payload["camera_params"]["vbright"], "128")
        self.assertEqual(payload["liveview"]["active_generation"], 1)
        self.assertEqual(payload["snapshot_cache"]["hits"], 2)
        self.assertEqual(payload["entry"]["options"]["nested"]["safe_flag"], True)

        for secret in sentinels:
            self.assertNotIn(secret, serialized, f"Secret leaked: {secret}")

    async def test_wifimac_and_chip_id_redacted(self) -> None:
        redacted = "**REDACTED**"
        sentinels = {
            "mac": "SENTINEL_MAC_112233",
            "wifimac": "SENTINEL_WIFIMAC_445566",
            "WifiMac": "SENTINEL_WIFIMAC_CASE_778899",
            "chip_id": "SENTINEL_CHIP_ID_AABBCC",
            "chipId": "SENTINEL_CHIPID_CASE_DDEEFF",
            "nested_wifimac": "SENTINEL_NESTED_WIFIMAC_123456",
            "nested_chip_id": "SENTINEL_NESTED_CHIP_ID_654321",
        }
        status = {
            "mac": sentinels["mac"],
            "wifimac": sentinels["wifimac"],
            "chip_id": sentinels["chip_id"],
            "haveWifi": "1",
            "nested": {
                "WifiMac": sentinels["WifiMac"],
                "chipId": sentinels["chipId"],
                "safe_key": "keep_me",
            },
        }
        camera_params = {
            "vbright": "128",
            "device_info": {
                "wifimac": sentinels["nested_wifimac"],
                "chip_id": sentinels["nested_chip_id"],
                "sensor": "os02n10",
            },
        }
        data = types.SimpleNamespace(
            light_on=False,
            whiteled=0,
            ircut="0",
            night_mode="0",
            tracking_enable="0",
            motion_armed="0",
            siren_status="0",
            status=status,
            camera_params=camera_params,
        )
        coord = types.SimpleNamespace(
            data=data,
            last_update_success=True,
            power_state=None,
            update_interval=None,
            go2rtc_enabled=False,
            detection_manager=None,
        )
        entry = types.SimpleNamespace(
            data={"name": "Garden"},
            options={},
            runtime_data=coord,
        )

        payload = await self.diag_mod.async_get_config_entry_diagnostics(None, entry)

        self.assertEqual(payload["status"]["mac"], redacted)
        self.assertEqual(payload["status"]["wifimac"], redacted)
        self.assertEqual(payload["status"]["chip_id"], redacted)
        self.assertEqual(payload["status"]["nested"]["WifiMac"], redacted)
        self.assertEqual(payload["status"]["nested"]["chipId"], redacted)
        self.assertEqual(payload["camera_params"]["device_info"]["wifimac"], redacted)
        self.assertEqual(payload["camera_params"]["device_info"]["chip_id"], redacted)

        self.assertEqual(payload["status"]["haveWifi"], "1")
        self.assertEqual(payload["status"]["nested"]["safe_key"], "keep_me")
        self.assertEqual(payload["camera_params"]["vbright"], "128")
        self.assertEqual(payload["camera_params"]["device_info"]["sensor"], "os02n10")
        self.assertEqual(payload["entry"]["data"]["name"], "Garden")

        serialized = json.dumps(payload, sort_keys=True)
        for label, secret in sentinels.items():
            self.assertNotIn(secret, serialized, f"{label} leaked: {secret}")


if __name__ == "__main__":
    unittest.main()
