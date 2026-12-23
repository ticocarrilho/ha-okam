"""Unit tests for built-in O-KAM cameras sidebar panel registration."""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_ROOT = Path(__file__).resolve().parents[1]
_INTEGRATION_DIR = _ROOT / "custom_components" / "okam_local"


def _load_init_module(panel_custom_mod=None, *, include_static_path_config: bool = True):
    """Import custom_components.okam_local.__init__ with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    if include_static_path_config:
        class _StaticPathConfig:
            def __init__(self, url_path: str, path: str, cache_headers: bool = True) -> None:
                self.url_path = url_path
                self.path = path
                self.cache_headers = cache_headers

        ha_http.StaticPathConfig = _StaticPathConfig
    if panel_custom_mod is not None:
        ha_comp.panel_custom = panel_custom_mod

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

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_cv = types.ModuleType("homeassistant.helpers.config_validation")
    ha_cv.make_entity_service_schema = lambda s: s
    ha_cv.boolean = bool
    ha_cv.string = str
    ha_df = types.ModuleType("homeassistant.helpers.discovery_flow")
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
    const_spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local.const", _INTEGRATION_DIR / "const.py"
    )
    assert const_spec and const_spec.loader
    const_mod = importlib.util.module_from_spec(const_spec)
    const_spec.loader.exec_module(const_mod)

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object
    ld_mod = types.ModuleType("custom_components.okam_local.local_detection")
    ld_mod.LocalDetectionManager = object
    okam_pkg = types.ModuleType("custom_components.okam_local.okam")
    okam_pkg.__path__ = [str(_INTEGRATION_DIR / "okam")]
    disc_mod = types.ModuleType("custom_components.okam_local.okam.discovery")
    disc_mod.discover = MagicMock(return_value=[])
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32
    sess_mod = types.ModuleType("custom_components.okam_local.okam.session")
    sess_mod.Credentials = object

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
        "custom_components.okam_local.const": const_mod,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.local_detection": ld_mod,
        "custom_components.okam_local.okam": okam_pkg,
        "custom_components.okam_local.okam.discovery": disc_mod,
        "custom_components.okam_local.okam.nvr": nvr_mod,
        "custom_components.okam_local.okam.session": sess_mod,
    }
    if panel_custom_mod is not None:
        stubs["homeassistant.components.panel_custom"] = panel_custom_mod

    spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local",
        _INTEGRATION_DIR / "__init__.py",
        submodule_search_locations=[str(_INTEGRATION_DIR)],
    )
    assert spec and spec.loader
    with patch.dict(sys.modules, stubs):
        mod = importlib.util.module_from_spec(spec)
        stubs["custom_components.okam_local"] = mod
        spec.loader.exec_module(mod)
    return mod, stubs


def _make_hass(http, entries: list | None = None):
    if entries is None:
        entries = [types.SimpleNamespace(options={"sidebar_panel": True})]
    config_entries = types.SimpleNamespace(async_entries=lambda _domain: list(entries))
    return types.SimpleNamespace(data={}, http=http, config_entries=config_entries)


class TestSidebarPanelRegistration(unittest.IsolatedAsyncioTestCase):
    def test_panel_js_asset_exists_and_matches_tag(self) -> None:
        js_path = _INTEGRATION_DIR / "www" / "okam-local-panel.js"
        self.assertTrue(js_path.is_file())
        text = js_path.read_text(encoding="utf-8")
        self.assertIn("okam-local-panel", text)
        self.assertIn("customElements.define", text)
        self.assertIn("config/entity_registry/list", text)
        self.assertIn("config/device_registry/list", text)
        self.assertIn("reset_image_settings", text)
        self.assertIn("ptz_move", text)
        self.assertIn("ptz_stop", text)
        self.assertIn("preview-img", text)
        self.assertIn("entity_picture", text)
        self.assertIn("cacheBustedUrl", text)
        self.assertIn("PREVIEW_REFRESH_MS", text)
        self.assertIn("isSafeImageUrl", text)
        self.assertIn("cameraRank", text)
        self.assertIn("clearInterval", text)
        self.assertIn('"Preview"', text)

    async def test_skips_registration_when_no_entries_or_not_opted_in(self) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock()
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)

        for entries in ([], [types.SimpleNamespace(options={})], [types.SimpleNamespace(options={"sidebar_panel": False})]):
            http = types.SimpleNamespace(register_static_path=MagicMock())
            hass = _make_hass(http, entries=entries)
            with patch.dict(sys.modules, stubs):
                ok = await mod.async_register_sidebar_panel(hass)
            self.assertFalse(ok)
            self.assertFalse(hass.data.get("_okam_panel_registered", False))
            http.register_static_path.assert_not_called()
            panel_custom.async_register_panel.assert_not_awaited()

    async def test_registers_with_legacy_register_static_path_and_guards_double_register(
        self,
    ) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock()
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)

        http = types.SimpleNamespace(register_static_path=MagicMock())
        hass = _make_hass(http)

        with patch.dict(sys.modules, stubs):
            first = await mod.async_register_sidebar_panel(hass)
            second = await mod.async_register_sidebar_panel(hass)

        self.assertTrue(first)
        self.assertTrue(second)
        http.register_static_path.assert_called_once_with(
            "/okam_local/okam-local-panel.js",
            str(_INTEGRATION_DIR / "www" / "okam-local-panel.js"),
            cache_headers=False,
        )
        panel_custom.async_register_panel.assert_awaited_once_with(
            hass,
            webcomponent_name="okam-local-panel",
            frontend_url_path="okam-local",
            sidebar_title="O-KAM cameras",
            sidebar_icon="mdi:cctv",
            module_url="/okam_local/okam-local-panel.js",
            require_admin=False,
        )

    async def test_registers_with_async_register_static_paths_when_available(self) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock()
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)

        http = types.SimpleNamespace(async_register_static_paths=AsyncMock())
        hass = _make_hass(http)

        with patch.dict(sys.modules, stubs):
            ok = await mod.async_register_sidebar_panel(hass)

        self.assertTrue(ok)
        http.async_register_static_paths.assert_awaited_once()
        configs = http.async_register_static_paths.call_args.args[0]
        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0].url_path, "/okam_local/okam-local-panel.js")
        self.assertEqual(
            configs[0].path, str(_INTEGRATION_DIR / "www" / "okam-local-panel.js")
        )
        self.assertFalse(configs[0].cache_headers)
        panel_custom.async_register_panel.assert_awaited_once()

    async def test_fails_soft_when_panel_custom_missing(self) -> None:
        mod, stubs = _load_init_module(panel_custom_mod=None)
        http = types.SimpleNamespace(register_static_path=MagicMock())
        hass = _make_hass(http)

        with (
            patch.dict(sys.modules, {**stubs, "homeassistant.components.panel_custom": None}),
            patch.object(mod._LOGGER, "warning") as warn_mock,
        ):
            ok = await mod.async_register_sidebar_panel(hass)

        self.assertFalse(ok)
        self.assertFalse(hass.data.get("_okam_panel_registered", False))
        warn_mock.assert_called()

    async def test_fails_soft_when_register_panel_raises(self) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock(side_effect=RuntimeError("boom"))
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)
        http = types.SimpleNamespace(register_static_path=MagicMock())
        hass = _make_hass(http)

        with (
            patch.dict(sys.modules, stubs),
            patch.object(mod._LOGGER, "warning") as warn_mock,
        ):
            ok = await mod.async_register_sidebar_panel(hass)

        self.assertFalse(ok)
        self.assertFalse(hass.data.get("_okam_panel_registered", False))
        warn_mock.assert_called()

    async def test_retry_after_panel_failure_does_not_re_register_static_path(
        self,
    ) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock(
            side_effect=[RuntimeError("transient"), None]
        )
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)
        http = types.SimpleNamespace(async_register_static_paths=AsyncMock())
        hass = _make_hass(http)

        with (
            patch.dict(sys.modules, stubs),
            patch.object(mod._LOGGER, "warning"),
        ):
            first = await mod.async_register_sidebar_panel(hass)
            second = await mod.async_register_sidebar_panel(hass)

        self.assertFalse(first)
        self.assertTrue(second)
        http.async_register_static_paths.assert_awaited_once()
        self.assertEqual(panel_custom.async_register_panel.await_count, 2)


    async def test_registers_when_one_of_multiple_entries_opts_in(self) -> None:
        panel_custom = types.ModuleType("homeassistant.components.panel_custom")
        panel_custom.async_register_panel = AsyncMock()
        mod, stubs = _load_init_module(panel_custom_mod=panel_custom)
        http = types.SimpleNamespace(async_register_static_paths=AsyncMock())
        hass = _make_hass(
            http,
            entries=[
                types.SimpleNamespace(options={"sidebar_panel": False}),
                types.SimpleNamespace(options={"sidebar_panel": True}),
            ],
        )
        with patch.dict(sys.modules, stubs):
            ok = await mod.async_register_sidebar_panel(hass)
        self.assertTrue(ok)
        http.async_register_static_paths.assert_awaited_once()
        panel_custom.async_register_panel.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
