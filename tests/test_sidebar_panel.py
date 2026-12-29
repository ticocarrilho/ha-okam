"""Unit tests for built-in O-KAM cameras sidebar panel registration."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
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
    ha_exc.ConfigEntryNotReady = Exception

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
    disc_mod.discover_pppp_with_fingerprints = MagicMock(return_value=([], {}))
    disc_mod.discover_pppp_with_details = MagicMock(return_value=([], {}, {}))
    disc_mod.discover_hlp2p = MagicMock(return_value={})
    disc_mod.format_pppp_fingerprint_key = lambda fp: f"ppp:{fp.strip().lower()}" if (fp or "").strip() else ""
    disc_mod.merge_discovery = lambda p, h: (sorted(set(p) | set(h)), dict(h))
    disc_mod.merge_discovery_with_fingerprints = lambda p, h, f=None: (
        sorted(set(p) | set(h) | set(f or {})),
        dict(h),
        dict(f or {}),
    )
    disc_mod.filter_unconfigured_cameras = lambda hs, us, ch, cu: (
        [h for h in hs if h not in ch and us.get(h, "") not in cu],
        {h: u for h, u in us.items() if h not in ch and u not in cu},
    )
    disc_mod.filter_unconfigured_with_fingerprints = lambda hs, us, ch, cu, ppp_fingerprints=None, configured_host_fps=None: (
        [h for h in hs if h not in ch and us.get(h, "") not in cu],
        {h: u for h, u in us.items() if h not in ch and u not in cu},
        dict(ppp_fingerprints or {}),
    )
    nvr_mod = types.ModuleType("custom_components.okam_local.okam.nvr")
    nvr_mod.MAX_OSD_TEXT_LEN = 32
    cipher_mod = types.ModuleType("custom_components.okam_local.okam.cipher")
    cipher_mod.DEFAULT_P2P_KEY = "vstarcam2019"
    cipher_mod.normalize_p2p_key = lambda k: (k or "").strip() or "vstarcam2019"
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
        "custom_components.okam_local.okam.cipher": cipher_mod,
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
        self.assertIn("aspect-ratio: 16 / 9;", text)

    def test_panel_identify_flash_spotlight_and_inline_rename_no_siren(self) -> None:
        js_path = _INTEGRATION_DIR / "www" / "okam-local-panel.js"
        text = js_path.read_text(encoding="utf-8")
        # Flash spotlight via light service (~3s), restores prior state, guarded when absent, never siren
        self.assertIn("SPOTLIGHT_FLASH_MS = 3000", text)
        self.assertIn("_flashSpotlight", text)
        self.assertIn("_restoreSpotlightState", text)
        self.assertIn("priorBrightness", text)
        self.assertIn("Flash spotlight", text)
        self.assertIn('"light", "turn_on"', text)
        self.assertIn('"light", "turn_off"', text)
        self.assertIn("clearTimeout", text)
        self.assertNotIn("siren", text.lower())
        # Inline device rename via config/device_registry/update + registry refresh + admin/draft guards
        self.assertIn("config/device_registry/update", text)
        self.assertIn("name_by_user", text)
        self.assertIn("_saveDeviceName", text)
        self.assertIn("_isRenameInputFocused", text)
        self.assertIn("_renameDrafts", text)
        self.assertIn("is_admin", text)
        self.assertIn("Admin permission required to rename cameras.", text)
        self.assertIn("await this._loadRegistries();", text)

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

    def test_panel_js_per_entity_preview_stagger_lazy_visibility_and_inplace_patch(
        self,
    ) -> None:
        js_path = _INTEGRATION_DIR / "www" / "okam-local-panel.js"
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

class FakeEl {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.attrs = {};
    this.children = [];
    this.className = "";
    this.textContent = "";
    this.listeners = {};
    this.classList = {
      contains: (c) => this.className.split(/\s+/).includes(c),
    };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  appendChild(ch) { this.children.push(ch); return ch; }
  append(...chs) { for (const c of chs) this.appendChild(c); }
  replaceChildren(...chs) { this.children = [...chs]; }
  querySelectorAll(sel) {
    const out = [];
    const wantTag = sel.includes(".") ? sel.split(".")[0].toUpperCase() : sel.toUpperCase();
    const wantCls = sel.includes(".") ? sel.split(".")[1] : null;
    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      if (node.tagName === wantTag && (!wantCls || (node.className || "").split(/\s+/).includes(wantCls))) {
        out.push(node);
      }
      for (const ch of node.children || []) walk(ch);
    };
    for (const ch of this.children) walk(ch);
    return out;
  }
}

class FakeShadow extends FakeEl {
  constructor() { super("#shadow"); this.activeElement = null; }
}

class FakeHTMLElement {
  constructor() { this.shadowRoot = null; }
  attachShadow() { this.shadowRoot = new FakeShadow(); return this.shadowRoot; }
  dispatchEvent() {}
}

let lastObserver = null;
class FakeIO {
  constructor(cb, options) {
    this.cb = cb;
    this.options = options;
    this.observed = [];
    this.disconnected = false;
    lastObserver = this;
  }
  observe(el) { this.observed.push(el); }
  disconnect() { this.disconnected = true; this.observed = []; }
  emit(entries) { this.cb(entries); }
}

const defined = {};
const intervals = [];
const timeouts = [];
const windowListeners = {};
const sandbox = {
  HTMLElement: FakeHTMLElement,
  CustomEvent: class {},
  customElements: {
    get: (t) => defined[t],
    define: (t, cls) => { defined[t] = cls; },
  },
  document: {
    hidden: false,
    createElement: (t) => new FakeEl(t),
    createTextNode: (t) => ({ tagName: "#text", textContent: String(t), children: [] }),
  },
  window: {
    addEventListener: (ev, fn) => { (windowListeners[ev] ||= []).push(fn); },
    removeEventListener: (ev, fn) => {
      windowListeners[ev] = (windowListeners[ev] || []).filter((f) => f !== fn);
    },
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval: () => {},
    setTimeout: (fn, ms) => {
      const id = timeouts.length + 1;
      timeouts.push({ id, fn, ms, cleared: false });
      return id;
    },
    clearTimeout: (id) => {
      const entry = timeouts.find((t) => t.id === id);
      if (entry) entry.cleared = true;
    },
  },
  IntersectionObserver: FakeIO,
  Date: { now: () => fakeNow },
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  Set,
  Promise,
  encodeURIComponent,
};

let fakeNow = 100000;
const code = fs.readFileSync(process.argv[1], "utf8");
vm.runInNewContext(code, sandbox, { filename: process.argv[1] });

const Panel = defined["okam-local-panel"];
assert.ok(Panel, "panel element defined");

const textContentOf = (node) => {
  if (!node) return "";
  if (node.tagName === "#text") return node.textContent || "";
  return (node.textContent || "") + (node.children || []).map(textContentOf).join("");
};

const panel = new Panel();
const camA = "camera.cam_a_main";
const camB = "camera.cam_b_main";
const cpuA = "sensor.cam_a_cpu";
const memA = "sensor.cam_a_mem";
const makeStates = (picA, picB, extraA = {}) => ({
  [camA]: { state: "idle", attributes: { entity_picture: picA, ...extraA } },
  [camB]: { state: "idle", attributes: { entity_picture: picB } },
  "switch.cam_a_osd": { state: "off", attributes: {} },
  "switch.cam_b_osd": { state: "off", attributes: {} },
  [cpuA]: { state: "10", attributes: { unit_of_measurement: "%" } },
  [memA]: { state: "40", attributes: { unit_of_measurement: "%" } },
  "light.cam_a_spotlight": { state: "on", attributes: { brightness: 128 } },
  "button.cam_a_ptz_up": { state: "unknown", attributes: {} },
});

panel._devices = [
  {
    id: "dev_a",
    name: "Cam A",
    byKey: {
      osd: "switch.cam_a_osd",
      cpu: cpuA,
      mem: memA,
      spotlight: "light.cam_a_spotlight",
      ptz_up: "button.cam_a_ptz_up",
    },
    cameraEntityId: camA,
    anyEntityId: camA,
  },
  { id: "dev_b", name: "Cam B", byKey: { osd: "switch.cam_b_osd" }, cameraEntityId: camB, anyEntityId: camB },
];
panel._registryLoaded = true;
panel._updateTrackedEntityIds();
panel.connectedCallback();
assert.strictEqual(intervals.length, 1);
assert.strictEqual(intervals[0].ms, 1000, "check timer ticks every 1s");

const calls = [];
const callService = (domain, service, data) => {
  calls.push({ domain, service, data });
  return Promise.resolve();
};
const callWS = () => Promise.resolve({});

// Initial render: preview imgs start WITHOUT src (data-base-src only)
panel.hass = { states: makeStates("/api/cam_a?token=1", "/api/cam_b?token=1"), callService, callWS };
const imgs0 = panel.shadowRoot.querySelectorAll("img.preview-img");
assert.strictEqual(imgs0.length, 2);
for (const img of imgs0) {
  assert.strictEqual(img.getAttribute("loading"), "lazy");
  assert.strictEqual(img.getAttribute("src"), null, "IO-gated img must start without src");
  assert.ok(img.getAttribute("data-base-src"), "IO-gated img must have data-base-src");
  assert.ok(img.getAttribute("alt"), "IO-gated img must have alt");
}
const imgA0 = imgs0.find((i) => i.getAttribute("data-entity-id") === camA);
const imgB0 = imgs0.find((i) => i.getAttribute("data-entity-id") === camB);
assert.ok(lastObserver && lastObserver.observed.length === 2, "observer attached to both previews");
assert.strictEqual(lastObserver.options.rootMargin, "200px", "IO uses 200px rootMargin");

// Due timestamps are staggered independently (>= 10s from initial load at 2 devices)
const dueA = panel._previewDueAt(camA);
const dueB = panel._previewDueAt(camB);
assert.ok(dueA >= fakeNow + 10000 && dueA < fakeNow + 20000);
assert.ok(dueB >= fakeNow + 10000 && dueB < fakeNow + 20000);
assert.notStrictEqual(dueA, dueB, "stagger offsets differ for cam_a vs cam_b");

// In-place entity_picture patch on src-less offscreen img only updates data-base-src
let renderCalls = 0;
const origRender = panel._render.bind(panel);
panel._render = () => { renderCalls += 1; return origRender(); };
const prevOsdA = panel._hass.states["switch.cam_a_osd"];
const prevOsdB = panel._hass.states["switch.cam_b_osd"];
const prevCpuA = panel._hass.states[cpuA];
const prevMemA = panel._hass.states[memA];
const prevSpotA = panel._hass.states["light.cam_a_spotlight"];
const prevPtzUpA = panel._hass.states["button.cam_a_ptz_up"];

panel.hass = {
  states: {
    ...panel._hass.states,
    [camA]: { state: "idle", attributes: { entity_picture: "/api/cam_a?token=init2", access_token: "ti2" } },
  },
  callService,
};
assert.strictEqual(renderCalls, 0, "src-less img entity_picture patch must not render");
assert.strictEqual(imgA0.getAttribute("data-base-src"), "/api/cam_a?token=init2");
assert.strictEqual(imgA0.getAttribute("src"), null, "src-less img stays without src until visible");

// First intersection while tab hidden records visibility without assigning src
sandbox.document.hidden = true;
lastObserver.emit([
  { target: imgA0, isIntersecting: true },
  { target: imgB0, isIntersecting: false },
]);
assert.strictEqual(imgA0.getAttribute("src"), null, "hidden tab blocks IO initial src assign");
// Un-hiding tab + 1s tick assigns initial src immediately even before dueAt
sandbox.document.hidden = false;
panel._refreshPreviewImages();
const srcA0 = imgA0.getAttribute("src");
assert.ok(srcA0 && srcA0.includes("/api/cam_a?token=init2") && srcA0.includes("_okam_ts="));
assert.strictEqual(imgB0.getAttribute("src"), null, "non-intersecting camB still has no src");

// Direct IO intersection assigns initial src immediately using per-entity ts
const imgA0Ts = panel._previewTsByEntity.get(camA);
assert.ok(srcA0.includes(`_okam_ts=${imgA0Ts}`), "initial src uses per-entity ts");
lastObserver.emit([{ target: imgB0, isIntersecting: true }]);
const srcBInit = imgB0.getAttribute("src");
assert.ok(srcBInit && srcBInit.includes("/api/cam_b?token=1") && srcBInit.includes(`_okam_ts=${panel._previewTsByEntity.get(camB)}`));
// Hide camB again for visibility-gated refresh assertions
lastObserver.emit([{ target: imgB0, isIntersecting: false }]);

// Before due time -> neither refreshes
fakeNow += 5000;
panel._refreshPreviewImages();
assert.strictEqual(imgA0.getAttribute("src"), srcA0);
assert.strictEqual(imgB0.getAttribute("src"), srcBInit);

// At max(dueA, dueB) -> ONLY visible camA refreshes; hidden camB stays untouched
fakeNow = Math.max(dueA, dueB) + 1;
panel._refreshPreviewImages();
const srcA1 = imgA0.getAttribute("src");
assert.notStrictEqual(srcA1, srcA0);
assert.strictEqual(imgB0.getAttribute("src"), srcBInit);

// Per-image fetch stays >= 10s apart even when timer ticks 5s later
fakeNow += 5000;
panel._refreshPreviewImages();
assert.strictEqual(imgA0.getAttribute("src"), srcA1);

// document.hidden blocks refresh even when due and visible
fakeNow += 10000;
sandbox.document.hidden = true;
panel._refreshPreviewImages();
assert.strictEqual(imgA0.getAttribute("src"), srcA1);
sandbox.document.hidden = false;

// Now camA refreshes after becoming un-hidden
panel._refreshPreviewImages();
const srcA2 = imgA0.getAttribute("src");
assert.notStrictEqual(srcA2, srcA1);

// --- Closed-details sensor churn bypass ---
renderCalls = 0;
panel.hass = {
  states: {
    ...panel._hass.states,
    [cpuA]: { state: "25", attributes: { unit_of_measurement: "%" } },
    [memA]: { state: "55", attributes: { unit_of_measurement: "%" } },
  },
  callService,
};
assert.strictEqual(renderCalls, 0, "closed-details sensor-only change must skip _render");
assert.strictEqual(imgA0.getAttribute("src"), srcA2, "closed-details change must leave img src unchanged");

// Opening Details requests render and shows fresh values; repeated open toggle does not loop
const detailsEl0 = panel.shadowRoot.querySelectorAll("details.sub")[0];
assert.ok(detailsEl0, "details element exists");
detailsEl0.open = true;
for (const fn of detailsEl0.listeners.toggle || []) fn({ target: detailsEl0 });
assert.strictEqual(renderCalls, 1, "opening Details must render fresh values");
const detailsEl1 = panel.shadowRoot.querySelectorAll("details.sub")[0];
const detailsText1 = textContentOf(detailsEl1);
assert.ok(detailsText1.includes("25 %"), "fresh CPU value shown after opening Details");
assert.ok(detailsText1.includes("55 %"), "fresh mem value shown after opening Details");
// Re-fired browser toggle on newly rendered <details open> must not re-render
for (const fn of detailsEl1.listeners.toggle || []) fn({ target: { open: true } });
assert.strictEqual(renderCalls, 1, "already-open toggle event must not cause render loop");

// While Details is open, sensor change renders updated values
panel.hass = {
  states: {
    ...panel._hass.states,
    [cpuA]: { state: "33", attributes: { unit_of_measurement: "%" } },
  },
  callService,
};
assert.strictEqual(renderCalls, 2, "open-details sensor change must render");
const detailsEl2 = panel.shadowRoot.querySelectorAll("details.sub")[0];
assert.ok(textContentOf(detailsEl2).includes("33 %"), "open Details reflects updated CPU");

// Closing Details stops churn renders again
detailsEl2.open = false;
for (const fn of detailsEl2.listeners.toggle || []) fn({ target: detailsEl2 });
assert.strictEqual(renderCalls, 2, "closing Details does not require extra render");
panel.hass = {
  states: {
    ...panel._hass.states,
    [cpuA]: { state: "44", attributes: { unit_of_measurement: "%" } },
  },
  callService,
};
assert.strictEqual(renderCalls, 2, "sensor change after closing Details skips render again");

// Closed-details sensor appearing (absent -> present) must render so Details pane appears
const prevStatesWithMem = panel._hass.states;
const statesWithoutMem = { ...prevStatesWithMem };
delete statesWithoutMem[memA];
panel.hass = { states: statesWithoutMem, callService, callWS };
assert.strictEqual(renderCalls, 3, "removing a detail sensor renders");
panel.hass = { states: prevStatesWithMem, callService, callWS };
assert.strictEqual(renderCalls, 4, "adding a detail sensor renders");

// Mixed relevant + closed-details change renders
panel.hass = {
  states: {
    ...panel._hass.states,
    [cpuA]: { state: "45", attributes: { unit_of_measurement: "%" } },
    "switch.cam_a_osd": { state: "on", attributes: {} },
  },
  callService,
  callWS,
};
assert.strictEqual(renderCalls, 5, "mixed relevant + closed-details change must render");

// Mixed entity_picture-only + closed-details change renders (not silently dropped)
panel.hass = {
  states: {
    ...panel._hass.states,
    [cpuA]: { state: "46", attributes: { unit_of_measurement: "%" } },
    [camA]: { state: "idle", attributes: { entity_picture: "/api/cam_a?token=mix", access_token: "tmix" } },
  },
  callService,
  callWS,
};
assert.strictEqual(renderCalls, 6, "mixed pic-only + closed-details change must render");
assert.ok(
  imgA0.getAttribute("src").includes("/api/cam_a?token=mix"),
  "mixed pic-only + closed-details change updates visible preview src"
);

// --- In-place entity_picture + access_token patch on rebuilt imgs ---
const imgsRebuilt = panel.shadowRoot.querySelectorAll("img.preview-img");
const imgAR = imgsRebuilt.find((i) => i.getAttribute("data-entity-id") === camA);
const imgBR = imgsRebuilt.find((i) => i.getAttribute("data-entity-id") === camB);
// Re-emit IO after rebuild so imgAR has src and is visible, imgBR is offscreen
lastObserver.emit([
  { target: imgAR, isIntersecting: true },
  { target: imgBR, isIntersecting: false },
]);
const srcBR0 = imgBR.getAttribute("src");
renderCalls = 0;
fakeNow += 100;
panel.hass = {
  states: {
    ...panel._hass.states,
    [camA]: { state: "idle", attributes: { entity_picture: "/api/cam_a?token=2", access_token: "tok2" } },
    [camB]: { state: "idle", attributes: { entity_picture: "/api/cam_b?token=2", access_token: "tokb2" } },
    "switch.cam_a_osd": panel._hass.states["switch.cam_a_osd"],
    "switch.cam_b_osd": prevOsdB,
    [cpuA]: panel._hass.states[cpuA],
    [memA]: panel._hass.states[memA],
    "light.cam_a_spotlight": prevSpotA,
    "button.cam_a_ptz_up": prevPtzUpA,
  },
  callService,
  callWS,
};
assert.strictEqual(renderCalls, 0, "entity_picture+access_token update must not rebuild DOM");
assert.ok(imgAR.getAttribute("src").includes("/api/cam_a?token=2"), "visible camA src updated in-place");
assert.strictEqual(imgBR.getAttribute("data-base-src"), "/api/cam_b?token=2", "offscreen camB keeps fresh base src");
assert.strictEqual(imgBR.getAttribute("src"), srcBR0, "offscreen camB must not fetch immediately");

// When document.hidden is true, even visible camA updates data-base-src without mutating src
const srcA3 = imgAR.getAttribute("src");
sandbox.document.hidden = true;
fakeNow += 100;
panel.hass = {
  states: {
    ...panel._hass.states,
    [camA]: { state: "idle", attributes: { entity_picture: "/api/cam_a?token=3", access_token: "tok3" } },
  },
  callService,
  callWS,
};
sandbox.document.hidden = false;
assert.strictEqual(renderCalls, 0, "hidden-tab token rotation must not rebuild DOM");
assert.strictEqual(imgAR.getAttribute("data-base-src"), "/api/cam_a?token=3");
assert.strictEqual(imgAR.getAttribute("src"), srcA3, "hidden-tab must not mutate img src");

// --- Rename draft/focus deferral, flash spotlight restore, PTZ hold, admin gating ---
const renameInput = panel.shadowRoot.querySelectorAll("input.rename-input")[0];
assert.ok(renameInput, "admin sees rename input");
renameInput.value = "Front Porch";
for (const fn of renameInput.listeners.input || []) fn({ target: renameInput });
assert.strictEqual(panel._renameDrafts.get("dev_a"), "Front Porch");
panel.shadowRoot.activeElement = renameInput;
// Opening Details while rename input is focused defers render
const closedDetails = panel.shadowRoot.querySelectorAll("details.sub")[0];
closedDetails.open = true;
for (const fn of closedDetails.listeners.toggle || []) fn({ target: closedDetails });
assert.strictEqual(renderCalls, 0, "opening Details while renaming must defer render");
assert.strictEqual(panel._pendingRender, true, "deferred open sets _pendingRender");
panel.shadowRoot.activeElement = null;
panel._flushPendingRender();
assert.strictEqual(renderCalls, 1, "blur flush renders deferred open Details");
assert.strictEqual(
  panel.shadowRoot.querySelectorAll("input.rename-input")[0].value,
  "Front Porch",
  "rename draft survives incremental update"
);

// Non-admin hides rename UI
const nonAdminPanel = new Panel();
nonAdminPanel._devices = panel._devices;
nonAdminPanel._registryLoaded = true;
nonAdminPanel._updateTrackedEntityIds();
nonAdminPanel.connectedCallback();
nonAdminPanel.hass = { states: makeStates("/api/a?1", "/api/b?1"), user: { is_admin: false }, callService, callWS };
assert.strictEqual(nonAdminPanel.shadowRoot.querySelectorAll("input.rename-input").length, 0, "non-admin must not see rename input");
nonAdminPanel.disconnectedCallback();

// Flash spotlight toggles off an already-on light, then restores on + prior brightness
calls.length = 0;
panel._flashSpotlight("light.cam_a_spotlight");
assert.strictEqual(calls.length, 1);
assert.strictEqual(
  JSON.stringify(calls[0]),
  JSON.stringify({ domain: "light", service: "turn_off", data: { entity_id: "light.cam_a_spotlight" } })
);
const flashTimeout = timeouts.filter((t) => t.ms === 3000 && !t.cleared).pop();
assert.ok(flashTimeout, "3s flash restore timeout scheduled");
flashTimeout.fn();
assert.strictEqual(calls.length, 2);
assert.strictEqual(
  JSON.stringify(calls[1]),
  JSON.stringify({ domain: "light", service: "turn_on", data: { entity_id: "light.cam_a_spotlight", brightness: 128 } })
);

(async () => {
// PTZ hold starts ptz_move and window pointerup sends ptz_stop
calls.length = 0;
const ptzUpBtn = panel.shadowRoot.querySelectorAll("button.ctrl-btn").find((b) => textContentOf(b) === "Up");
assert.ok(ptzUpBtn, "PTZ Up button rendered");
for (const fn of ptzUpBtn.listeners.pointerdown || []) {
  fn({ preventDefault: () => {}, pointerId: 1, currentTarget: ptzUpBtn });
}
assert.strictEqual(
  JSON.stringify(calls[0]),
  JSON.stringify({ domain: "okam_local", service: "ptz_move", data: { entity_id: camA, direction: "up", panel_hold: true } })
);
for (const fn of windowListeners.pointerup || []) fn();
assert.strictEqual(
  JSON.stringify(calls[1]),
  JSON.stringify({ domain: "okam_local", service: "ptz_stop", data: { entity_id: camA, direction: "up" } })
);

await new Promise(setImmediate);
assert.strictEqual(panel._activePtz, null);
panel._activePtz = { entityId: camA, direction: "up" };
panel._hass.callService = () => Promise.reject(new Error("disconnected"));
await panel._stopActivePtz();
assert.strictEqual(panel._activePtz.direction, "up");
assert.ok(textContentOf(panel._stopWarning).includes("Retry Stop"));
panel._hass.callService = callService;
panel._stopWarning.remove = () => {};
await panel._stopActivePtz();
assert.strictEqual(panel._activePtz, null);
assert.strictEqual(panel._stopWarning, null);

// entity_picture disappearing triggers full _render() to remove preview img
renderCalls = 0;
fakeNow += 100;
panel.hass = {
  states: {
    ...panel._hass.states,
    [camA]: { state: "idle", attributes: { entity_picture: null, access_token: "tok4" } },
  },
  callService,
};
assert.strictEqual(renderCalls, 1, "removing entity_picture must rebuild DOM");
assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img").length, 1);

// Empty render disconnects observer and clears visible set
panel._devices = [];
panel._render();
assert.strictEqual(lastObserver.disconnected, true, "empty render disconnects observer");
assert.strictEqual(panel._visiblePreviews.size, 0, "empty render clears visible previews");

// --- Fleet-adaptive interval tiers (5 vs 15 vs 30 devices) + live tier change ---
const makeFleet = (count) => {
  const devs = [];
  const states = {};
  for (let i = 0; i < count; i += 1) {
    const cid = `camera.fleet_${i}_main`;
    devs.push({ id: `f_${i}`, name: `Fleet ${i}`, byKey: {}, cameraEntityId: cid, anyEntityId: cid });
    states[cid] = { state: "idle", attributes: { entity_picture: `/api/f${i}?t=1` } };
  }
  return { devs, states };
};

const runTierCheck = (count, expectedMs) => {
  const p = new Panel();
  const { devs, states } = makeFleet(count);
  p._devices = devs;
  p._registryLoaded = true;
  p._updateTrackedEntityIds();
  p.connectedCallback();
  const t0 = 500000;
  fakeNow = t0;
  p.hass = { states, callService };
  const cid = devs[0].cameraEntityId;
  const img = p.shadowRoot.querySelectorAll("img.preview-img").find((el) => el.getAttribute("data-entity-id") === cid);
  // Normalize basis to t0 with no stagger so exact tier boundary is tested cleanly
  p._bumpPreviewTimestamp(cid, t0, false);
  lastObserver.emit([{ target: img, isIntersecting: true }]);
  const src0 = img.getAttribute("src");
  assert.ok(src0, `fleet ${count}: IO assigns initial src`);
  fakeNow = t0 + expectedMs - 1;
  p._refreshPreviewImages();
  assert.strictEqual(img.getAttribute("src"), src0, `fleet ${count}: no fetch before ${expectedMs}ms`);
  fakeNow = t0 + expectedMs;
  p._refreshPreviewImages();
  assert.notStrictEqual(img.getAttribute("src"), src0, `fleet ${count}: fetches at ${expectedMs}ms`);
  p.disconnectedCallback();
};

runTierCheck(5, 10000);
runTierCheck(15, 20000);
runTierCheck(30, 30000);

// Live tier change uses CURRENT fleet interval from stored basis (no stale due storm)
const tierPanel = new Panel();
const fleet5 = makeFleet(5);
const fleet15 = makeFleet(15);
tierPanel._devices = fleet5.devs;
tierPanel._registryLoaded = true;
tierPanel._updateTrackedEntityIds();
tierPanel.connectedCallback();
fakeNow = 700000;
tierPanel.hass = { states: fleet5.states, callService };
const tc = fleet5.devs[0].cameraEntityId;
const tImg = tierPanel.shadowRoot.querySelectorAll("img.preview-img").find((el) => el.getAttribute("data-entity-id") === tc);
tierPanel._bumpPreviewTimestamp(tc, fakeNow, false);
lastObserver.emit([{ target: tImg, isIntersecting: true }]);
const tSrc0 = tImg.getAttribute("src");
// Grow fleet from 5 -> 15 devices (10s -> 20s tier) without resetting basis
tierPanel._devices = fleet15.devs;
fakeNow += 12000;
tierPanel._refreshPreviewImages();
assert.strictEqual(tImg.getAttribute("src"), tSrc0, "grown fleet must obey new 20s interval, not stale 10s due time");
fakeNow += 8000;
tierPanel._refreshPreviewImages();
const tSrc1 = tImg.getAttribute("src");
assert.notStrictEqual(tSrc1, tSrc0, "grown fleet fetches once 20s elapsed from basis");
// Shrink fleet from 15 -> 5 devices (20s -> 10s tier) without resetting basis
tierPanel._devices = fleet5.devs;
fakeNow += 9999;
tierPanel._refreshPreviewImages();
assert.strictEqual(tImg.getAttribute("src"), tSrc1, "shrunk fleet waits until 10s elapsed");
fakeNow += 1;
tierPanel._refreshPreviewImages();
assert.notStrictEqual(tImg.getAttribute("src"), tSrc1, "shrunk fleet fetches at new 10s interval");
tierPanel.disconnectedCallback();

// --- Regression checks: unrendered anyEntityId ignored, lazy scroll-in does not double-fetch, _render clears _pendingRender ---
const regPanel = new Panel();
const camMain = "camera.reg_ptz_main";
const camSub = "camera.reg_ptz_sub";
regPanel._devices = [
  {
    id: "dev_reg",
    name: "Reg Cam",
    byKey: { osd: "switch.reg_osd" },
    cameraEntityId: camMain,
    anyEntityId: camSub,
  },
];
regPanel._registryLoaded = true;
regPanel._updateTrackedEntityIds();
assert.ok(!regPanel._trackedEntityIds.includes(camSub), "unrendered anyEntityId must not be tracked");
regPanel.connectedCallback();
fakeNow = 900000;
regPanel.hass = {
  states: {
    [camMain]: { state: "idle", attributes: { entity_picture: "/api/reg_main?t=1" } },
    [camSub]: { state: "idle", attributes: { entity_picture: "/api/reg_sub?t=1" } },
    "switch.reg_osd": { state: "off", attributes: {} },
  },
  callService,
  callWS,
};
let regRenders = 0;
const origRegRender = regPanel._render.bind(regPanel);
regPanel._render = () => { regRenders += 1; return origRegRender(); };
// Sub-stream camera token rotation must NOT rebuild panel
regPanel.hass = {
  states: {
    ...regPanel._hass.states,
    [camSub]: { state: "idle", attributes: { entity_picture: "/api/reg_sub?t=2", access_token: "sub2" } },
  },
  callService,
  callWS,
};
assert.strictEqual(regRenders, 0, "unrendered anyEntityId change must not trigger render");

// Offscreen preview scrolled into view well past initial dueAt must NOT double-fetch on next 1s tick
const regImg = regPanel.shadowRoot.querySelectorAll("img.preview-img")[0];
assert.strictEqual(regImg.getAttribute("src"), null, "offscreen preview starts src-less");
fakeNow += 65000;
lastObserver.emit([{ target: regImg, isIntersecting: true }]);
const regSrcAfterScroll = regImg.getAttribute("src");
assert.ok(regSrcAfterScroll && regSrcAfterScroll.includes(`_okam_ts=${fakeNow}`), "late scroll-in bumps ts to now");
fakeNow += 1000;
regPanel._refreshPreviewImages();
assert.strictEqual(regImg.getAttribute("src"), regSrcAfterScroll, "1s tick right after lazy scroll-in must not double-fetch");

// Rebuilding while already visible restores src immediately (no blank wait) and _render clears _pendingRender
regPanel._pendingRender = true;
regPanel._render();
assert.strictEqual(regPanel._pendingRender, false, "_render must clear _pendingRender");
const regImgRebuilt = regPanel.shadowRoot.querySelectorAll("img.preview-img")[0];
assert.ok(regImgRebuilt.getAttribute("src"), "already-visible preview gets src immediately on rebuild");
regPanel._flushPendingRender();
assert.strictEqual(regRenders, 1, "flush after direct _render must not double-render");
regPanel.disconnectedCallback();

// Fallback when IntersectionObserver is unavailable -> assigns src immediately and refreshes when due
const panelNoIO = new Panel();
delete sandbox.IntersectionObserver;
panelNoIO._devices = [
  { id: "dev_a", name: "Cam A", byKey: { osd: "switch.cam_a_osd" }, cameraEntityId: camA, anyEntityId: camA },
  { id: "dev_b", name: "Cam B", byKey: { osd: "switch.cam_b_osd" }, cameraEntityId: camB, anyEntityId: camB },
];
panelNoIO._registryLoaded = true;
panelNoIO._updateTrackedEntityIds();
panelNoIO.connectedCallback();
panelNoIO.hass = { states: makeStates("/api/a?1", "/api/b?1"), callService };
const fbImgs = panelNoIO.shadowRoot.querySelectorAll("img.preview-img");
const fbSrc0 = fbImgs.map((i) => i.getAttribute("src"));
assert.ok(fbSrc0[0] && fbSrc0[1], "no-IO fallback assigns src immediately");
fakeNow += 25000;
panelNoIO._refreshPreviewImages();
const fbSrc1 = fbImgs.map((i) => i.getAttribute("src"));
assert.notStrictEqual(fbSrc1[0], fbSrc0[0], "fallback refreshes camA");
assert.notStrictEqual(fbSrc1[1], fbSrc0[1], "fallback refreshes camB");

const panelObserver = panel._previewObserver;
panel.disconnectedCallback();
assert.strictEqual(panelObserver.disconnected, true, "observer disconnected on unmount");
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        proc = subprocess.run(
            ["node", "-e", script, str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node panel harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_panel_js_incremental_per_card_patching(self) -> None:
        js_path = _INTEGRATION_DIR / "www" / "okam-local-panel.js"
        script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const PANEL_PATH = process.argv[1];

function createTestEnv({ withUnobserve = true, withIO = true } = {}) {
  let fakeNow = 100000;
  let lastObserver = null;
  const defined = {};
  const intervals = [];
  const timeouts = [];
  const windowListeners = {};

  function containsNode(root, target) {
    if (!root || !target) return false;
    if (root === target) return true;
    for (const ch of root.children || []) {
      if (containsNode(ch, target)) return true;
    }
    return false;
  }

  function findShadowRoot(node) {
    let cur = node;
    while (cur) {
      if (cur.tagName === "#shadow") return cur;
      cur = cur.parentNode || null;
    }
    return null;
  }

  function maybeBlurDetached(node) {
    const shadow = findShadowRoot(node);
    if (shadow && shadow.activeElement && containsNode(node, shadow.activeElement)) {
      shadow.activeElement = null;
      shadow.blurEvents += 1;
    }
  }

  class FakeEl {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase();
      this.attrs = {};
      this.children = [];
      this.parentNode = null;
      this.className = "";
      this.textContent = "";
      this.listeners = {};
      this.scrollTop = 0;
      this.mutationCount = 0;
      this.replaceChildrenCalls = 0;
      this.classList = {
        contains: (c) => (this.className || "").split(/\s+/).includes(c),
      };
    }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      this.mutationCount += 1;
    }
    removeAttribute(k) {
      delete this.attrs[k];
      this.mutationCount += 1;
    }
    getAttribute(k) {
      return Object.prototype.hasOwnProperty.call(this.attrs, k)
        ? this.attrs[k]
        : null;
    }
    addEventListener(ev, fn) {
      (this.listeners[ev] ||= []).push(fn);
    }
    appendChild(ch) {
      if (ch && ch.parentNode && ch.parentNode !== this && typeof ch.parentNode.removeChild === "function") {
        ch.parentNode.removeChild(ch);
      } else if (ch && ch.parentNode === this) {
        const idx = this.children.indexOf(ch);
        if (idx !== -1) this.children.splice(idx, 1);
      }
      if (ch && typeof ch === "object") ch.parentNode = this;
      this.children.push(ch);
      this.mutationCount += 1;
      return ch;
    }
    append(...chs) {
      for (const c of chs) this.appendChild(c);
    }
    removeChild(ch) {
      const idx = this.children.indexOf(ch);
      if (idx === -1) return ch;
      maybeBlurDetached(ch);
      this.children.splice(idx, 1);
      if (ch && typeof ch === "object") ch.parentNode = null;
      this.mutationCount += 1;
      return ch;
    }
    insertBefore(newNode, refNode) {
      if (newNode && newNode.parentNode) {
        if (newNode.parentNode === this) {
          const oldIdx = this.children.indexOf(newNode);
          if (oldIdx !== -1) this.children.splice(oldIdx, 1);
        } else if (typeof newNode.parentNode.removeChild === "function") {
          newNode.parentNode.removeChild(newNode);
        }
      }
      if (newNode && typeof newNode === "object") newNode.parentNode = this;
      if (refNode === null || refNode === undefined) {
        this.children.push(newNode);
      } else {
        const idx = this.children.indexOf(refNode);
        if (idx === -1) this.children.push(newNode);
        else this.children.splice(idx, 0, newNode);
      }
      this.mutationCount += 1;
      return newNode;
    }
    replaceChildren(...chs) {
      this.replaceChildrenCalls += 1;
      for (const old of this.children) {
        maybeBlurDetached(old);
        if (old && typeof old === "object") old.parentNode = null;
      }
      this.children = [];
      for (const c of chs) {
        if (c && typeof c === "object") {
          if (c.parentNode && c.parentNode !== this && typeof c.parentNode.removeChild === "function") {
            c.parentNode.removeChild(c);
          }
          c.parentNode = this;
        }
        this.children.push(c);
      }
      this.mutationCount += 1;
    }
    closest(sel) {
      const wantTag = sel.includes(".") ? sel.split(".")[0].toUpperCase() : sel.toUpperCase();
      const wantCls = sel.includes(".") ? sel.split(".")[1] : null;
      let cur = this;
      while (cur) {
        if (
          cur.tagName === wantTag &&
          (!wantCls || (cur.className || "").split(/\s+/).includes(wantCls))
        ) {
          return cur;
        }
        cur = cur.parentNode || null;
      }
      return null;
    }
    querySelectorAll(sel) {
      const out = [];
      const wantTag = sel.includes(".") ? sel.split(".")[0].toUpperCase() : sel.toUpperCase();
      const wantCls = sel.includes(".") ? sel.split(".")[1] : null;
      const walk = (node) => {
        if (!node || typeof node !== "object") return;
        if (
          node.tagName === wantTag &&
          (!wantCls || (node.className || "").split(/\s+/).includes(wantCls))
        ) {
          out.push(node);
        }
        for (const ch of node.children || []) walk(ch);
      };
      for (const ch of this.children) walk(ch);
      return out;
    }
  }

  class FakeShadow extends FakeEl {
    constructor() {
      super("#shadow");
      this.activeElement = null;
      this.blurEvents = 0;
    }
  }

  class FakeHTMLElement {
    constructor() {
      this.shadowRoot = null;
    }
    attachShadow() {
      this.shadowRoot = new FakeShadow();
      return this.shadowRoot;
    }
    dispatchEvent() {}
  }

  class FakeIO {
    constructor(cb, options) {
      this.cb = cb;
      this.options = options;
      this.observed = [];
      this.disconnected = false;
      this.observeCalls = 0;
      this.unobserveCalls = 0;
      this.disconnectCalls = 0;
      lastObserver = this;
    }
    observe(el) {
      this.observeCalls += 1;
      if (!this.observed.includes(el)) this.observed.push(el);
    }
    disconnect() {
      this.disconnectCalls += 1;
      this.disconnected = true;
      this.observed = [];
    }
    emit(entries) {
      this.cb(entries);
    }
  }
  if (withUnobserve) {
    FakeIO.prototype.unobserve = function unobserve(el) {
      this.unobserveCalls += 1;
      this.observed = this.observed.filter((x) => x !== el);
    };
  }

  const sandbox = {
    HTMLElement: FakeHTMLElement,
    CustomEvent: class {},
    customElements: {
      get: (t) => defined[t],
      define: (t, cls) => { defined[t] = cls; },
    },
    document: {
      hidden: false,
      createElement: (t) => new FakeEl(t),
      createTextNode: (t) => ({
        tagName: "#text",
        textContent: String(t),
        children: [],
        parentNode: null,
      }),
    },
    window: {
      addEventListener: (ev, fn) => { (windowListeners[ev] ||= []).push(fn); },
      removeEventListener: (ev, fn) => {
        windowListeners[ev] = (windowListeners[ev] || []).filter((f) => f !== fn);
      },
      setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
      clearInterval: () => {},
      setTimeout: (fn, ms) => {
        const id = timeouts.length + 1;
        timeouts.push({ id, fn, ms, cleared: false });
        return id;
      },
      clearTimeout: (id) => {
        const entry = timeouts.find((t) => t.id === id);
        if (entry) entry.cleared = true;
      },
    },
    Date: { now: () => fakeNow },
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    Promise,
    encodeURIComponent,
  };
  if (withIO) {
    sandbox.IntersectionObserver = FakeIO;
  }

  const code = fs.readFileSync(PANEL_PATH, "utf8");
  vm.runInNewContext(code, sandbox, { filename: PANEL_PATH });
  const Panel = defined["okam-local-panel"];
  assert.ok(Panel, "okam-local-panel element defined");

  return {
    Panel,
    sandbox,
    intervals,
    timeouts,
    windowListeners,
    getNow: () => fakeNow,
    setNow: (v) => { fakeNow = v; },
    advanceNow: (dt) => { fakeNow += dt; },
    getObserver: () => lastObserver,
  };
}

function textContentOf(node) {
  if (!node) return "";
  if (node.tagName === "#text") return node.textContent || "";
  return (node.textContent || "") + (node.children || []).map(textContentOf).join("");
}

function subtreeMutationSum(node) {
  if (!node || typeof node !== "object") return 0;
  let sum = node.mutationCount || 0;
  for (const ch of node.children || []) sum += subtreeMutationSum(ch);
  return sum;
}

function assertJsonEqual(actual, expected, msg) {
  assert.strictEqual(JSON.stringify(actual), JSON.stringify(expected), msg);
}

async function main() {
  const callService = () => Promise.resolve();
  const callWS = () => Promise.resolve({});

  // B1: Img node identity & src stability across same-card and unrelated-card updates + zero observer churn
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    panel._devices = [
      {
        id: "dev_a",
        name: "Cam A",
        byKey: {
          osd: "switch.cam_a_osd",
          local_motion: "binary_sensor.cam_a_motion",
          last_motion: "image.cam_a_last_motion",
        },
        cameraEntityId: "camera.cam_a_main",
        anyEntityId: "camera.cam_a_main",
      },
      {
        id: "dev_b",
        name: "Cam B",
        byKey: { osd: "switch.cam_b_osd", brightness: "number.cam_b_brightness" },
        cameraEntityId: "camera.cam_b_main",
        anyEntityId: "camera.cam_b_main",
      },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.cam_a_main": { state: "idle", attributes: { entity_picture: "/api/cam_a?t=1" } },
        "camera.cam_b_main": { state: "idle", attributes: { entity_picture: "/api/cam_b?t=1" } },
        "switch.cam_a_osd": { state: "off", attributes: {} },
        "binary_sensor.cam_a_motion": { state: "off", attributes: {} },
        "image.cam_a_last_motion": { state: "2026-01-01", attributes: { entity_picture: "/api/motion_a?t=1" } },
        "switch.cam_b_osd": { state: "off", attributes: {} },
        "number.cam_b_brightness": { state: "50", attributes: { min: 0, max: 100, step: 1 } },
      },
      callService,
      callWS,
    };

    const obs = env.getObserver();
    const cards0 = panel.shadowRoot.querySelectorAll("article.camera-block");
    const imgs0 = panel.shadowRoot.querySelectorAll("img.preview-img");
    const motionImgA0 = panel.shadowRoot.querySelectorAll("img.motion-img")[0];
    obs.emit([{ target: imgs0[0], isIntersecting: true }, { target: imgs0[1], isIntersecting: true }]);
    const srcA0 = imgs0[0].getAttribute("src");
    const srcB0 = imgs0[1].getAttribute("src");
    assert.ok(srcA0 && srcB0);

    let rebuilds = 0;
    const patches = [];
    const origRebuild = panel._rebuildStructure.bind(panel);
    const origPatch = panel._patchCard.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };
    panel._patchCard = (k, s) => { patches.push([k, s ? Array.from(s).sort() : null]); return origPatch(k, s); };

    const containerReplaceBefore = panel._container.replaceChildrenCalls;
    const cardAMutBefore = subtreeMutationSum(cards0[0]);
    const obsDisconnectBefore = obs.disconnectCalls;
    const obsObserveBefore = obs.observeCalls;

    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_b_osd": { state: "on", attributes: {} } },
      callService,
      callWS,
    };
    assert.strictEqual(rebuilds, 0, "B1: unrelated update must not rebuild");
    assert.deepStrictEqual(patches, [["dev_b", ["image"]]], "B1: only dev_b image patched");
    assert.strictEqual(panel._container.replaceChildrenCalls, containerReplaceBefore);
    assert.strictEqual(subtreeMutationSum(cards0[0]), cardAMutBefore, "B1: untouched Card A has 0 mutations");
    assert.strictEqual(obs.disconnectCalls, obsDisconnectBefore);
    assert.strictEqual(obs.observeCalls, obsObserveBefore);
    const cards1 = panel.shadowRoot.querySelectorAll("article.camera-block");
    const imgs1 = panel.shadowRoot.querySelectorAll("img.preview-img");
    assert.strictEqual(cards1[0], cards0[0]);
    assert.strictEqual(cards1[1], cards0[1]);
    assert.strictEqual(imgs1[0], imgs0[0]);
    assert.strictEqual(imgs1[1], imgs0[1]);
    assert.strictEqual(imgs1[0].getAttribute("src"), srcA0);
    assert.strictEqual(imgs1[1].getAttribute("src"), srcB0);

    patches.length = 0;
    const cardBMutBefore = subtreeMutationSum(cards0[1]);
    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_a_osd": { state: "on", attributes: {} } },
      callService,
      callWS,
    };
    assert.strictEqual(rebuilds, 0);
    assert.deepStrictEqual(patches, [["dev_a", ["image"]]]);
    assert.strictEqual(subtreeMutationSum(cards0[1]), cardBMutBefore, "B1: untouched Card B has 0 mutations");
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img")[0], imgs0[0]);
    assert.strictEqual(imgs0[0].getAttribute("src"), srcA0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.motion-img")[0], motionImgA0);
    panel.disconnectedCallback();
  }

  // B2: 30-camera fleet dirty-card-only patch counting and zero collateral mutations
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    const devs = [];
    const states = {};
    for (let i = 0; i < 30; i += 1) {
      const cid = `camera.cam_${i}_main`;
      const osd = `switch.cam_${i}_osd`;
      devs.push({ id: `dev_${i}`, name: `Cam ${String(i).padStart(2, "0")}`, byKey: { osd }, cameraEntityId: cid, anyEntityId: cid });
      states[cid] = { state: "idle", attributes: { entity_picture: `/api/cam_${i}?t=1` } };
      states[osd] = { state: "off", attributes: {} };
    }
    panel._devices = devs;
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = { states, callService };

    const cards0 = panel.shadowRoot.querySelectorAll("article.camera-block");
    const imgs0 = panel.shadowRoot.querySelectorAll("img.preview-img");
    assert.strictEqual(cards0.length, 30);
    env.getObserver().emit(imgs0.slice(0, 4).map((target) => ({ target, isIntersecting: true })));
    const visibleSrcs0 = imgs0.slice(0, 4).map((i) => i.getAttribute("src"));

    let rebuilds = 0;
    const patches = [];
    const origRebuild = panel._rebuildStructure.bind(panel);
    const origPatch = panel._patchCard.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };
    panel._patchCard = (k, s) => { patches.push([k, Array.from(s)]); return origPatch(k, s); };

    const mutBefore = cards0.map((c) => subtreeMutationSum(c));
    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_12_osd": { state: "on", attributes: {} } },
      callService,
    };
    assert.strictEqual(rebuilds, 0);
    assert.deepStrictEqual(patches, [["dev_12", ["image"]]]);
    for (let i = 0; i < 30; i += 1) {
      if (i !== 12) {
        assert.strictEqual(subtreeMutationSum(cards0[i]), mutBefore[i], `B2: card ${i} has 0 mutations`);
      }
      assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img")[i], imgs0[i]);
    }
    assert.deepStrictEqual(imgs0.slice(0, 4).map((i) => i.getAttribute("src")), visibleSrcs0);

    patches.length = 0;
    panel.hass = {
      states: {
        ...panel._hass.states,
        "switch.cam_3_osd": { state: "on", attributes: {} },
        "switch.cam_27_osd": { state: "on", attributes: {} },
      },
      callService,
    };
    assert.strictEqual(rebuilds, 0);
    assert.deepStrictEqual(patches.map((p) => p[0]).sort(), ["dev_27", "dev_3"]);
    panel.disconnectedCallback();
  }

  // B3: Rename & select focus + scroll stability across other-card updates + same-card deferral
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    panel._devices = [
      {
        id: "dev_a",
        name: "Cam A",
        byKey: { osd: "switch.cam_a_osd", anti_flicker: "select.cam_a_flicker", cpu: "sensor.cam_a_cpu" },
        cameraEntityId: "camera.cam_a_main",
        anyEntityId: "camera.cam_a_main",
      },
      { id: "dev_b", name: "Cam B", byKey: { osd: "switch.cam_b_osd" }, cameraEntityId: "camera.cam_b_main", anyEntityId: "camera.cam_b_main" },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.cam_a_main": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.cam_b_main": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "switch.cam_a_osd": { state: "off", attributes: {} },
        "select.cam_a_flicker": { state: "50_hz", attributes: { options: ["50_hz", "60_hz"] } },
        "sensor.cam_a_cpu": { state: "12", attributes: { unit_of_measurement: "%" } },
        "switch.cam_b_osd": { state: "off", attributes: {} },
      },
      callService,
      callWS,
    };

    const patches = [];
    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    const origPatch = panel._patchCard.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };
    panel._patchCard = (k, s) => { patches.push([k, s ? Array.from(s).sort() : null]); return origPatch(k, s); };

    const renameInputA = panel.shadowRoot.querySelectorAll("input.rename-input")[0];
    renameInputA.value = "Front Porch";
    for (const fn of renameInputA.listeners.input || []) fn({ target: renameInputA });
    panel.shadowRoot.activeElement = renameInputA;
    panel._container.scrollTop = 1420;

    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_b_osd": { state: "on", attributes: {} } },
      callService,
      callWS,
    };
    assert.strictEqual(rebuilds, 0);
    assert.deepStrictEqual(patches, [["dev_b", ["image"]]]);
    assert.strictEqual(panel.shadowRoot.activeElement, renameInputA);
    assert.strictEqual(panel.shadowRoot.blurEvents, 0);
    assert.strictEqual(renameInputA.value, "Front Porch");
    assert.strictEqual(panel._container.scrollTop, 1420);
    assert.strictEqual(panel._pendingRender, false);

    patches.length = 0;
    const detailsA = panel.shadowRoot.querySelectorAll("details.sub")[0];
    detailsA.open = true;
    for (const fn of detailsA.listeners.toggle || []) fn({ target: detailsA });
    assert.strictEqual(patches.length, 0);
    assert.strictEqual(panel._pendingRender, true);

    panel.hass = {
      states: {
        ...panel._hass.states,
        "switch.cam_a_osd": { state: "on", attributes: {} },
        "switch.cam_b_osd": { state: "off", attributes: {} },
      },
      callService,
      callWS,
    };
    assert.deepStrictEqual(patches, [["dev_b", ["image"]]]);
    assert.strictEqual(panel._pendingRender, true);
    assert.strictEqual(panel.shadowRoot.activeElement, renameInputA);

    patches.length = 0;
    panel.shadowRoot.activeElement = null;
    panel._flushPendingRender();
    assert.deepStrictEqual(patches, [["dev_a", ["details", "image"]]]);
    assert.strictEqual(panel._pendingRender, false);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("input.rename-input")[0], renameInputA);
    assert.strictEqual(renameInputA.value, "Front Porch");

    const selectA = panel.shadowRoot.querySelectorAll("select")[0];
    assert.strictEqual(selectA.getAttribute("data-device-key"), "dev_a");
    panel.shadowRoot.activeElement = selectA;
    patches.length = 0;
    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_b_osd": { state: "on", attributes: {} } },
      callService,
      callWS,
    };
    assert.deepStrictEqual(patches, [["dev_b", ["image"]]]);
    assert.strictEqual(panel.shadowRoot.activeElement, selectA);
    assert.strictEqual(panel.shadowRoot.blurEvents, 0);
    panel.disconnectedCallback();
  }

  // B4: Details open/close patches only that card + save_presets details state persists
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    panel._devices = [
      {
        id: "dev_a",
        name: "Cam A",
        byKey: {
          cpu: "sensor.cam_a_cpu",
          preset_set1: "button.cam_a_preset_set1",
          patrol_horizontal: "switch.cam_a_patrol_h",
        },
        cameraEntityId: "camera.cam_a_main",
        anyEntityId: "camera.cam_a_main",
      },
      {
        id: "dev_b",
        name: "Cam B",
        byKey: { cpu: "sensor.cam_b_cpu" },
        cameraEntityId: "camera.cam_b_main",
        anyEntityId: "camera.cam_b_main",
      },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.cam_a_main": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.cam_b_main": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "sensor.cam_a_cpu": { state: "15", attributes: { unit_of_measurement: "%" } },
        "sensor.cam_b_cpu": { state: "20", attributes: { unit_of_measurement: "%" } },
        "button.cam_a_preset_set1": { state: "unknown", attributes: {} },
        "switch.cam_a_patrol_h": { state: "off", attributes: {} },
      },
      callService,
    };

    const patches = [];
    const origPatch = panel._patchCard.bind(panel);
    panel._patchCard = (k, s) => { patches.push([k, Array.from(s)]); return origPatch(k, s); };

    const allDetails0 = panel.shadowRoot.querySelectorAll("details.sub");
    const savePresetsDetails = allDetails0.find((d) => textContentOf(d).includes("Save presets"));
    const cardBDetails = allDetails0.find((d) => textContentOf(d).includes("20 %"));
    savePresetsDetails.open = true;
    for (const fn of savePresetsDetails.listeners.toggle || []) fn({ target: savePresetsDetails });

    panel.hass = {
      states: { ...panel._hass.states, "switch.cam_a_patrol_h": { state: "on", attributes: {} } },
      callService,
    };
    assert.deepStrictEqual(patches, [["dev_a", ["ptz"]]]);
    const savePresetsAfter = panel.shadowRoot
      .querySelectorAll("details.sub")
      .find((d) => textContentOf(d).includes("Save presets"));
    assert.strictEqual(savePresetsAfter.getAttribute("open"), "");

    patches.length = 0;
    panel.hass = {
      states: { ...panel._hass.states, "sensor.cam_b_cpu": { state: "88", attributes: { unit_of_measurement: "%" } } },
      callService,
    };
    assert.strictEqual(patches.length, 0);
    const cardAEl = panel.shadowRoot.querySelectorAll("article.camera-block")[0];
    const cardAMutBefore = subtreeMutationSum(cardAEl);
    cardBDetails.open = true;
    for (const fn of cardBDetails.listeners.toggle || []) fn({ target: cardBDetails });
    assert.deepStrictEqual(patches, [["dev_b", ["details"]]]);
    assert.strictEqual(subtreeMutationSum(cardAEl), cardAMutBefore);
    assert.ok(textContentOf(cardBDetails).includes("88 %"));
    panel.disconnectedCallback();
  }

  // B5: Device add, remove, and reorder trigger structural rebuild and observer resync
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    const devA = { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd" }, cameraEntityId: "camera.a", anyEntityId: "camera.a" };
    const devB = { id: "dev_b", name: "Cam B", byKey: { osd: "switch.b_osd" }, cameraEntityId: "camera.b", anyEntityId: "camera.b" };
    const devC = { id: "dev_c", name: "Cam C", byKey: { osd: "switch.c_osd" }, cameraEntityId: "camera.c", anyEntityId: "camera.c" };

    panel._devices = [devA, devB];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "camera.c": { state: "idle", attributes: { entity_picture: "/api/c?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "switch.b_osd": { state: "off", attributes: {} },
        "switch.c_osd": { state: "off", attributes: {} },
      },
      callService,
    };

    const obs = env.getObserver();
    const imgs0 = panel.shadowRoot.querySelectorAll("img.preview-img");
    obs.emit(imgs0.map((target) => ({ target, isIntersecting: true })));

    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    panel._devices = [devA, devB, devC];
    panel._updateTrackedEntityIds();
    panel._render();
    assert.strictEqual(rebuilds, 1);
    assert.strictEqual(obs.observed.length, 3);

    panel._devices = [devA, devC];
    panel._updateTrackedEntityIds();
    panel._render();
    assert.strictEqual(rebuilds, 2);
    assert.strictEqual(obs.observed.length, 2);
    assert.strictEqual(panel._visiblePreviews.has("camera.b"), false);

    panel._devices = [devC, devA];
    panel._updateTrackedEntityIds();
    panel._render();
    assert.strictEqual(rebuilds, 3);
    assert.deepStrictEqual(
      panel.shadowRoot.querySelectorAll("article.camera-block").map((el) => el.getAttribute("data-device-key")),
      ["dev_c", "dev_a"]
    );

    panel._devices = [];
    panel._updateTrackedEntityIds();
    panel._render();
    assert.strictEqual(rebuilds, 4);
    assert.strictEqual(obs.disconnected, true);
    assert.strictEqual(panel._visiblePreviews.size, 0);
    panel.disconnectedCallback();
  }

  // B6: Registry reload same order preserves roots/imgs; rename resort rebuilds; unauthorized error patches single card
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    let devNameA = "Cam A";
    let rejectRename = false;
    const ws = (msg) => {
      if (msg.type === "config/device_registry/list") {
        return Promise.resolve([
          { id: "dev_a", name: "Cam A", name_by_user: devNameA },
          { id: "dev_b", name: "Cam B", name_by_user: "Cam B" },
        ]);
      }
      if (msg.type === "config/entity_registry/list") {
        return Promise.resolve([
          { platform: "okam_local", device_id: "dev_a", entity_id: "camera.a_main", unique_id: "u1_main" },
          { platform: "okam_local", device_id: "dev_a", entity_id: "switch.a_osd", unique_id: "u1_osd" },
          { platform: "okam_local", device_id: "dev_b", entity_id: "camera.b_main", unique_id: "u2_main" },
          { platform: "okam_local", device_id: "dev_b", entity_id: "switch.b_osd", unique_id: "u2_osd" },
        ]);
      }
      if (msg.type === "config/device_registry/update") {
        if (rejectRename) return Promise.reject({ code: "unauthorized" });
        if (msg.device_id === "dev_a") devNameA = msg.name_by_user;
        return Promise.resolve({});
      }
      return Promise.resolve({});
    };

    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.a_main": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.b_main": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "switch.b_osd": { state: "off", attributes: {} },
      },
      callService,
      callWS: ws,
    };
    await new Promise((r) => setImmediate(r));

    const rootA0 = panel.shadowRoot.querySelectorAll("article.camera-block")[0];
    const imgA0 = panel.shadowRoot.querySelectorAll("img.preview-img")[0];
    const rootB0 = panel.shadowRoot.querySelectorAll("article.camera-block")[1];
    env.getObserver().emit([{ target: imgA0, isIntersecting: true }]);
    const srcA0 = imgA0.getAttribute("src");

    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    await panel._saveDeviceName("dev_a", "Cam A2");
    assert.strictEqual(rebuilds, 0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block")[0], rootA0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img")[0], imgA0);
    assert.strictEqual(imgA0.getAttribute("src"), srcA0);
    assert.strictEqual(imgA0.getAttribute("alt"), "Cam A2 preview");
    assert.strictEqual(panel.shadowRoot.querySelectorAll("h2")[0].textContent, "Cam A2");

    // Unauthorized rename error updates only dev_a identify bar
    rejectRename = true;
    const cardBMutBefore = subtreeMutationSum(rootB0);
    await panel._saveDeviceName("dev_a", "Denied");
    assert.strictEqual(rebuilds, 0);
    assert.strictEqual(subtreeMutationSum(rootB0), cardBMutBefore);
    assert.ok(textContentOf(rootA0).includes("Admin permission required to rename cameras."));
    rejectRename = false;

    // Rename causing alphabetical resort triggers structural rebuild
    await panel._saveDeviceName("dev_a", "Zeta Cam");
    assert.strictEqual(rebuilds, 1);
    assert.deepStrictEqual(
      panel.shadowRoot.querySelectorAll("h2").map((el) => el.textContent),
      ["Cam B", "Zeta Cam"]
    );

    // Admin flag toggle hides/shows rename inputs in place without structural rebuild
    const cardsAfterSort = panel.shadowRoot.querySelectorAll("article.camera-block");
    panel.hass = { ...panel._hass, user: { is_admin: false } };
    assert.strictEqual(rebuilds, 1);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("input.rename-input").length, 0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block")[0], cardsAfterSort[0]);
    panel.hass = { ...panel._hass, user: { is_admin: true } };
    assert.strictEqual(rebuilds, 1);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("input.rename-input").length, 2);
    panel.disconnectedCallback();
  }

  // B7: Preview disappear/reappear patches single card + IO unobserve & fallback
  for (const withUnobserve of [true, false]) {
    const env = createTestEnv({ withUnobserve });
    const panel = new env.Panel();
    panel._devices = [
      { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd" }, cameraEntityId: "camera.a", anyEntityId: "camera.a" },
      { id: "dev_b", name: "Cam B", byKey: { osd: "switch.b_osd" }, cameraEntityId: "camera.b", anyEntityId: "camera.b" },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "switch.b_osd": { state: "off", attributes: {} },
      },
      callService,
    };
    const obs = env.getObserver();
    const imgA0 = panel.shadowRoot.querySelectorAll("img.preview-img")[0];
    const imgB0 = panel.shadowRoot.querySelectorAll("img.preview-img")[1];
    obs.emit([{ target: imgA0, isIntersecting: true }, { target: imgB0, isIntersecting: true }]);

    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    panel.hass = {
      states: { ...panel._hass.states, "camera.a": { state: "idle", attributes: { entity_picture: null } } },
      callService,
    };
    assert.strictEqual(rebuilds, 0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img").length, 1);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img")[0], imgB0);
    assert.strictEqual(obs.observed.length, 1);
    assert.strictEqual(obs.observed[0], imgB0);
    if (withUnobserve) assert.strictEqual(obs.unobserveCalls, 1);

    panel.hass = {
      states: { ...panel._hass.states, "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?2" } } },
      callService,
    };
    assert.strictEqual(rebuilds, 0);
    const imgsBack = panel.shadowRoot.querySelectorAll("img.preview-img");
    assert.strictEqual(imgsBack.length, 2);
    assert.strictEqual(imgsBack[1], imgB0);
    assert.strictEqual(obs.observed.length, 2);
    panel.disconnectedCallback();
  }

  // B8: Disconnect & reconnect re-attaches observer without rebuilding roots + restores spotlight flash
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    const calls = [];
    const trackingService = (domain, service, data) => {
      calls.push({ domain, service, data });
      return Promise.resolve();
    };
    panel._devices = [
      { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd", spotlight: "light.a_spot" }, cameraEntityId: "camera.a", anyEntityId: "camera.a" },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "light.a_spot": { state: "on", attributes: { brightness: 180 } },
      },
      callService: trackingService,
    };
    const root0 = panel.shadowRoot.querySelectorAll("article.camera-block")[0];
    const img0 = panel.shadowRoot.querySelectorAll("img.preview-img")[0];
    const obs1 = env.getObserver();
    obs1.emit([{ target: img0, isIntersecting: true }]);
    const src0 = img0.getAttribute("src");

    // Start spotlight flash then disconnect -> must clear timer and restore prior state+brightness
    panel._flashSpotlight("light.a_spot");
    calls.length = 0;
    panel.disconnectedCallback();
    assertJsonEqual(calls[0], { domain: "light", service: "turn_on", data: { entity_id: "light.a_spot", brightness: 180 } });
    assert.strictEqual(obs1.disconnected, true);
    assert.strictEqual(panel._previewObserver, null);
    assert.strictEqual(panel._visiblePreviews.size, 0);

    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    panel.connectedCallback();
    assert.strictEqual(rebuilds, 0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block")[0], root0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("img.preview-img")[0], img0);
    const obs2 = env.getObserver();
    assert.notStrictEqual(obs2, obs1);
    assert.strictEqual(obs2.observed.length, 1);
    obs2.emit([{ target: img0, isIntersecting: true }]);
    env.advanceNow(25000);
    panel._refreshPreviewImages();
    assert.notStrictEqual(img0.getAttribute("src"), src0);
    panel.disconnectedCallback();
  }

  // B9: Preview refresh stays strictly gated by visibility+due timers interleaved with control patches
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    panel._devices = [
      { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd" }, cameraEntityId: "camera.a", anyEntityId: "camera.a" },
      { id: "dev_b", name: "Cam B", byKey: { osd: "switch.b_osd" }, cameraEntityId: "camera.b", anyEntityId: "camera.b" },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    env.setNow(200000);
    panel.hass = {
      states: {
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "switch.b_osd": { state: "off", attributes: {} },
      },
      callService,
    };
    const imgs = panel.shadowRoot.querySelectorAll("img.preview-img");
    panel._bumpPreviewTimestamp("camera.a", 200000, false);
    panel._bumpPreviewTimestamp("camera.b", 200000, false);
    env.getObserver().emit([{ target: imgs[0], isIntersecting: true }, { target: imgs[1], isIntersecting: false }]);
    const srcA0 = imgs[0].getAttribute("src");
    assert.ok(srcA0);
    assert.strictEqual(imgs[1].getAttribute("src"), null);

    for (let i = 1; i <= 5; i += 1) {
      env.advanceNow(1000);
      panel.hass = {
        states: {
          ...panel._hass.states,
          "switch.a_osd": { state: i % 2 ? "on" : "off", attributes: {} },
          "switch.b_osd": { state: i % 2 ? "on" : "off", attributes: {} },
        },
        callService,
      };
      panel._refreshPreviewImages();
      assert.strictEqual(imgs[0].getAttribute("src"), srcA0);
      assert.strictEqual(imgs[1].getAttribute("src"), null);
    }
    env.setNow(210000);
    panel._refreshPreviewImages();
    assert.notStrictEqual(imgs[0].getAttribute("src"), srcA0);
    assert.strictEqual(imgs[1].getAttribute("src"), null);
    panel.disconnectedCallback();
  }

  // B10: Reconnect with rotated tokens does not fetch offscreen previews; PTZ disconnect does not leak observer
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    const calls = [];
    const trackingService = (domain, service, data) => {
      calls.push({ domain, service, data });
      return Promise.resolve();
    };
    panel._devices = [
      {
        id: "dev_a",
        name: "Cam A",
        byKey: { osd: "switch.a_osd", ptz_up: "button.a_ptz_up" },
        cameraEntityId: "camera.a",
        anyEntityId: "camera.a",
      },
      {
        id: "dev_b",
        name: "Cam B",
        byKey: { osd: "switch.b_osd" },
        cameraEntityId: "camera.b",
        anyEntityId: "camera.b",
      },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    env.setNow(300000);
    panel.hass = {
      states: {
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
        "switch.b_osd": { state: "off", attributes: {} },
        "button.a_ptz_up": { state: "unknown", attributes: {} },
      },
      callService: trackingService,
    };
    const imgs = panel.shadowRoot.querySelectorAll("img.preview-img");
    env.getObserver().emit([
      { target: imgs[0], isIntersecting: true },
      { target: imgs[1], isIntersecting: false },
    ]);
    const srcA0 = imgs[0].getAttribute("src");
    assert.ok(srcA0);
    assert.strictEqual(imgs[1].getAttribute("src"), null);

    // Hold PTZ + queue a pending structural rebuild, then disconnect -> ptz_stop fires without leaking an observer
    const ptzBtn = panel.shadowRoot.querySelectorAll("button.ctrl-btn").find((b) => textContentOf(b) === "Up");
    for (const fn of ptzBtn.listeners.pointerdown || []) {
      fn({ preventDefault: () => {}, pointerId: 1, currentTarget: ptzBtn });
    }
    panel._pendingRender = true;
    calls.length = 0;
    panel.disconnectedCallback();
    assertJsonEqual(calls[0], { domain: "okam_local", service: "ptz_stop", data: { entity_id: "camera.a", direction: "up" } });
    assert.strictEqual(panel._previewObserver, null, "disconnect during active PTZ must not recreate observer");

    // While disconnected, camera tokens rotate
    panel.hass = {
      states: {
        ...panel._hass.states,
        "camera.a": { state: "idle", attributes: { entity_picture: "/api/a?2", access_token: "t2" } },
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?2", access_token: "tb2" } },
      },
      callService: trackingService,
    };
    assert.strictEqual(imgs[0].getAttribute("src"), srcA0, "detached hass update must not mutate camA src");
    assert.strictEqual(imgs[1].getAttribute("src"), null, "detached hass update must not assign offscreen camB src");

    // Reconnect: _render() before observer re-attach must NOT assign src to offscreen camB or mutate camA src
    panel.connectedCallback();
    assert.strictEqual(imgs[0].getAttribute("src"), srcA0, "reconnect must not mutate camA src before IO");
    assert.strictEqual(imgs[0].getAttribute("data-base-src"), "/api/a?2");
    assert.strictEqual(imgs[1].getAttribute("src"), null, "reconnect must not eagerly fetch offscreen camB");
    assert.strictEqual(imgs[1].getAttribute("data-base-src"), "/api/b?2");

    // Mixed picOnly + unrelated switch on offscreen camB that already had a stale src must not push out dueAt
    const obs2 = env.getObserver();
    obs2.emit([{ target: imgs[0], isIntersecting: true }, { target: imgs[1], isIntersecting: true }]);
    panel._bumpPreviewTimestamp("camera.b", 300000, false);
    const srcB1 = imgs[1].getAttribute("src");
    assert.ok(srcB1 && srcB1.includes("/api/b?2"));
    obs2.emit([{ target: imgs[1], isIntersecting: false }]);
    env.setNow(320000);
    panel.hass = {
      states: {
        ...panel._hass.states,
        "camera.b": { state: "idle", attributes: { entity_picture: "/api/b?3", access_token: "tb3" } },
        "switch.a_osd": { state: "on", attributes: {} },
      },
      callService: trackingService,
    };
    assert.strictEqual(imgs[1].getAttribute("src"), srcB1, "offscreen camB src stays unchanged during mixed tick");
    assert.strictEqual(imgs[1].getAttribute("data-base-src"), "/api/b?3");
    // Scrolling camB back into view 1s later refreshes immediately (basis was not falsely bumped to 320000)
    obs2.emit([{ target: imgs[1], isIntersecting: true }]);
    env.setNow(321000);
    panel._refreshPreviewImages();
    assert.ok(imgs[1].getAttribute("src").includes("/api/b?3"), "offscreen camB refreshes promptly once visible again");
    panel.disconnectedCallback();
  }

  // B11: Camera entity swap (sub -> main) on existing device patches preview & observer without structural rebuild
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    panel._devices = [
      { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd" }, cameraEntityId: "camera.a_sub", anyEntityId: "camera.a_sub" },
    ];
    panel._registryLoaded = true;
    panel._updateTrackedEntityIds();
    panel.connectedCallback();
    panel.hass = {
      states: {
        "camera.a_sub": { state: "idle", attributes: { entity_picture: "/api/a_sub?1" } },
        "camera.a_main": { state: "idle", attributes: { entity_picture: "/api/a_main?1" } },
        "switch.a_osd": { state: "off", attributes: {} },
      },
      callService,
    };
    const root0 = panel.shadowRoot.querySelectorAll("article.camera-block")[0];
    const imgSub = panel.shadowRoot.querySelectorAll("img.preview-img")[0];
    const obs = env.getObserver();
    obs.emit([{ target: imgSub, isIntersecting: true }]);

    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    panel._devices = [
      { id: "dev_a", name: "Cam A", byKey: { osd: "switch.a_osd" }, cameraEntityId: "camera.a_main", anyEntityId: "camera.a_main" },
    ];
    panel._updateTrackedEntityIds();
    panel._markAllDirty();
    panel._render();

    assert.strictEqual(rebuilds, 0, "B11: swapping camera entity on existing device must not rebuild structure");
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block")[0], root0);
    const imgsAfter = panel.shadowRoot.querySelectorAll("img.preview-img");
    assert.strictEqual(imgsAfter.length, 1);
    assert.strictEqual(imgsAfter[0].getAttribute("data-entity-id"), "camera.a_main");
    assert.strictEqual(obs.observed.length, 1);
    assert.strictEqual(obs.observed[0], imgsAfter[0]);
    assert.strictEqual(panel._visiblePreviews.has("camera.a_sub"), false);
    panel.disconnectedCallback();
  }

  // A rejected subscription retries once without duplicating the other listener.
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    const calls = [];
    const connection = {
      subscribeEvents(cb, type) {
        calls.push(type);
        if (calls.length === 1) return Promise.reject(new Error("transient"));
        return () => {};
      }
    };
    let resolveDevices;
    const devices = new Promise(resolve => { resolveDevices = resolve; });
    panel.connectedCallback();
    panel.hass = { states: {}, connection, callWS: () => devices };
    await new Promise(r => setImmediate(r));
    for (const t of env.timeouts.filter(t => !t.cleared)) { t.cleared = true; t.fn(); }
    assert.deepStrictEqual(calls, ["device_registry_updated", "entity_registry_updated", "device_registry_updated"]);
    panel.disconnectedCallback();
    resolveDevices([]);
    await new Promise(r => setImmediate(r));
    assert.strictEqual(panel._registryLoaded, false);
  }

  // B12: External registry events debounce refetch, preserve targeted patching, and unsubscribe on disconnect
  {
    const env = createTestEnv();
    const panel = new env.Panel();
    let devices = [
      { id: "dev_a", name: "Cam A", name_by_user: "Cam A" },
    ];
    let entities = [
      { platform: "okam_local", device_id: "dev_a", entity_id: "camera.a_main", unique_id: "u1_main" },
      { platform: "okam_local", device_id: "dev_a", entity_id: "switch.a_osd", unique_id: "u1_osd" },
    ];
    let wsListCalls = 0;
    const callWS = (msg) => {
      if (msg.type === "config/device_registry/list") {
        wsListCalls += 1;
        return Promise.resolve(devices.map((d) => ({ ...d })));
      }
      if (msg.type === "config/entity_registry/list") {
        return Promise.resolve(entities.map((e) => ({ ...e })));
      }
      return Promise.resolve({});
    };
    const handlers = new Map();
    const unsubCounts = new Map();
    const connection = {
      subscribeEvents(cb, eventType) {
        handlers.set(eventType, cb);
        return Promise.resolve(() => {
          unsubCounts.set(eventType, (unsubCounts.get(eventType) || 0) + 1);
          handlers.delete(eventType);
        });
      },
    };
    const states = {
      "camera.a_main": { state: "idle", attributes: { entity_picture: "/api/a?1" } },
      "switch.a_osd": { state: "off", attributes: {} },
      "camera.b_main": { state: "idle", attributes: { entity_picture: "/api/b?1" } },
      "switch.b_osd": { state: "off", attributes: {} },
    };

    panel.connectedCallback();
    panel.hass = { states, callService, callWS, connection };
    await new Promise((r) => setImmediate(r));
    await new Promise((r) => setImmediate(r));

    assert.strictEqual(handlers.has("device_registry_updated"), true);
    assert.strictEqual(handlers.has("entity_registry_updated"), true);
    assert.strictEqual(wsListCalls, 1);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block").length, 1);

    const rootA0 = panel.shadowRoot.querySelectorAll("article.camera-block")[0];
    let rebuilds = 0;
    const origRebuild = panel._rebuildStructure.bind(panel);
    panel._rebuildStructure = (...a) => { rebuilds += 1; return origRebuild(...a); };

    const flushTimeouts = async () => {
      const pending = env.timeouts.filter((t) => !t.cleared);
      for (const t of pending) {
        t.cleared = true;
        t.fn();
      }
      await new Promise((r) => setImmediate(r));
      await new Promise((r) => setImmediate(r));
    };

    // Burst of unrelated updates should be ignored without refetching.
    handlers.get("device_registry_updated")({
      data: { action: "update", device_id: "other_dev" },
    });
    handlers.get("entity_registry_updated")({
      data: { action: "update", entity_id: "sensor.unrelated" },
    });
    await flushTimeouts();
    assert.strictEqual(wsListCalls, 1);

    // External rename on existing device debounces burst and updates header in place (no structural rebuild).
    devices = [{ id: "dev_a", name: "Cam A", name_by_user: "Cam A Renamed" }];
    handlers.get("device_registry_updated")({
      data: { action: "update", device_id: "dev_a" },
    });
    handlers.get("device_registry_updated")({
      data: { action: "update", device_id: "dev_a" },
    });
    assert.strictEqual(env.timeouts.filter((t) => !t.cleared).length, 1);
    await flushTimeouts();
    assert.strictEqual(wsListCalls, 2);
    assert.strictEqual(rebuilds, 0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block")[0], rootA0);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("h2")[0].textContent, "Cam A Renamed");

    // Externally added camera triggers debounced refetch and rebuilds cards.
    devices = [
      { id: "dev_a", name: "Cam A", name_by_user: "Cam A Renamed" },
      { id: "dev_b", name: "Cam B", name_by_user: "Cam B" },
    ];
    entities = [
      ...entities,
      { platform: "okam_local", device_id: "dev_b", entity_id: "camera.b_main", unique_id: "u2_main" },
      { platform: "okam_local", device_id: "dev_b", entity_id: "switch.b_osd", unique_id: "u2_osd" },
    ];
    handlers.get("device_registry_updated")({ data: { action: "create", device_id: "dev_b" } });
    handlers.get("entity_registry_updated")({ data: { action: "create", entity_id: "camera.b_main" } });
    assert.strictEqual(env.timeouts.filter((t) => !t.cleared).length, 1);
    await flushTimeouts();
    assert.strictEqual(wsListCalls, 3);
    assert.strictEqual(rebuilds, 1);
    assert.strictEqual(panel.shadowRoot.querySelectorAll("article.camera-block").length, 2);

    // Disconnect unsubscribes both registry listeners and cancels pending debounce.
    handlers.get("device_registry_updated")({ data: { action: "create", device_id: "dev_c" } });
    panel.disconnectedCallback();
    assert.strictEqual(unsubCounts.get("device_registry_updated"), 1);
    assert.strictEqual(unsubCounts.get("entity_registry_updated"), 1);
    assert.strictEqual(env.timeouts.filter((t) => !t.cleared).length, 0);
    await flushTimeouts();
    assert.strictEqual(wsListCalls, 3);
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        proc = subprocess.run(
            ["node", "-e", script, str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"Node incremental patching harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    async def test_boot_refresh_semaphore_bounds_concurrency_to_4(self) -> None:
        mod, _stubs = _load_init_module()
        hass = types.SimpleNamespace(
            data={},
            config_entries=types.SimpleNamespace(async_forward_entry_setups=AsyncMock()),
        )
        # Helper returns the same semaphore stored in hass.data and tolerates missing .data.
        sem1 = mod._get_boot_refresh_semaphore(hass)
        sem2 = mod._get_boot_refresh_semaphore(hass)
        self.assertIs(sem1, sem2)
        self.assertEqual(mod._BOOT_REFRESH_CONCURRENCY, 4)

        no_data_hass = types.SimpleNamespace()
        sem_fallback = mod._get_boot_refresh_semaphore(no_data_hass)
        self.assertIsInstance(sem_fallback, asyncio.Semaphore)

        active = 0
        peak = 0
        gate = asyncio.Event()
        started = 0

        async def _slow_refresh() -> None:
            nonlocal active, peak, started
            active += 1
            started += 1
            peak = max(peak, active)
            if started == 4:
                gate.set()
            await gate.wait()
            await asyncio.sleep(0.01)
            active -= 1

        fake_reg = types.SimpleNamespace(async_remove=MagicMock())

        def _make_entry(idx: int):
            return types.SimpleNamespace(
                entry_id=f"e-{idx}",
                data={
                    "host": f"198.51.100.{10 + idx}",
                    "owner_password": "pw",
                    "user_id": "",
                },
                options={},
                async_on_unload=MagicMock(),
                add_update_listener=MagicMock(return_value=lambda: None),
            )

        def _make_coord(*_args, **_kwargs):
            return types.SimpleNamespace(
                is_coexist=True,
                platforms=[],
                detection_manager=None,
                async_config_entry_first_refresh=_slow_refresh,
            )

        with (
            patch.object(mod, "Credentials", return_value=MagicMock()),
            patch.object(mod, "OkamCoordinator", side_effect=_make_coord),
            patch.object(mod.er, "async_get", return_value=fake_reg, create=True),
            patch.object(mod.er, "async_entries_for_config_entry", return_value=[], create=True),
        ):
            results = await asyncio.gather(
                *(mod.async_setup_entry(hass, _make_entry(i)) for i in range(10))
            )

        self.assertTrue(all(results))
        self.assertEqual(peak, 4)

    def test_copy_alignment_qr_html_and_coexist_service_errors(self) -> None:
        mod, _stubs = _load_init_module()
        self.assertIn(
            "Tap Stop session here or Submit in Home Assistant when done.",
            mod._QR_SESSION_HTML,
        )
        self.assertNotIn("Finish in Home Assistant", mod._QR_SESSION_HTML)
        strings = json.loads((_INTEGRATION_DIR / "strings.json").read_text(encoding="utf-8"))
        self.assertIn(
            "Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode)",
            strings["options"]["error"]["local_detection_owner_only"],
        )
        self.assertIn("Tap **Submit** when done", strings["config"]["step"]["qr_experimental"]["description"])
        self.assertNotIn("**Finish**", strings["config"]["step"]["qr_experimental"]["description"])
        self.assertNotIn("**Finish**", strings["config"]["step"]["qr_show"]["description"])
        init_text = (_INTEGRATION_DIR / "__init__.py").read_text(encoding="utf-8")
        for expected in (
            "Presets require Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode).",
            "Patrol requires Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode).",
            "Center/calibrate requires Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode).",
        ):
            self.assertIn(expected, init_text)

    async def test_boot_detection_jitter_semaphore_background_and_unload_safety(
        self,
    ) -> None:
        mod, _stubs = _load_init_module()
        hass = types.SimpleNamespace(
            data={},
            config_entries=types.SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
            async_create_task=lambda coro, name=None: asyncio.create_task(coro, name=name),
        )

        # Jitter is deterministic and bounded in [0, 30).
        e_a = types.SimpleNamespace(entry_id="entry-a", data={"host": "198.51.100.10"})
        j1 = mod._boot_detection_jitter_seconds(e_a, "VUID-1")
        j2 = mod._boot_detection_jitter_seconds(e_a, "VUID-1")
        self.assertEqual(j1, j2)
        self.assertGreaterEqual(j1, 0.0)
        self.assertLess(j1, mod._BOOT_DETECTION_JITTER_MAX_SECONDS)
        self.assertEqual(mod._BOOT_DETECTION_CONCURRENCY, 3)

        # Semaphore bounds concurrent mgr.async_start() calls to 3 across 10 entries;
        # entry.async_create_background_task is preferred when available.
        active = 0
        peak = 0
        started = 0
        release = asyncio.Event()
        three_started = asyncio.Event()
        bg_calls: list[str] = []
        created_tasks: list[asyncio.Task] = []
        fake_reg = types.SimpleNamespace(async_remove=MagicMock())

        class _FakeMgr:
            def __init__(self, _hass, _entry, _coord) -> None:
                self._stopped = False
                self.start_count = 0
                self.stop_count = 0
                self.uninstall_count = 0

            async def async_start(self) -> None:
                nonlocal active, peak, started
                self.start_count += 1
                active += 1
                started += 1
                peak = max(peak, active)
                if started == 3:
                    three_started.set()
                await release.wait()
                active -= 1

            async def async_stop(self) -> None:
                self._stopped = True
                self.stop_count += 1

            async def async_uninstall(self) -> None:
                self._stopped = True
                self.uninstall_count += 1

            def on_coordinator_update(self) -> None:
                return None

        def _make_owner_entry(idx: int, *, with_entry_bg: bool = True, options=None, extra_data=None):
            data = {
                "host": f"198.51.100.{20 + idx}",
                "owner_password": "pw",
                "user_id": "123",
                "vuid": f"VUID-{idx}",
            }
            if extra_data:
                data.update(extra_data)
            ns = types.SimpleNamespace(
                entry_id=f"det-{idx}",
                data=data,
                options=dict(options) if options is not None else {"local_detection": True},
                async_on_unload=MagicMock(),
                add_update_listener=MagicMock(return_value=lambda: None),
            )
            if with_entry_bg:
                def _entry_bg(_h, coro, name):
                    bg_calls.append(name)
                    task = asyncio.create_task(coro, name=name)
                    created_tasks.append(task)
                    return task

                ns.async_create_background_task = _entry_bg
            return ns

        def _make_owner_coord(*_args, **_kwargs):
            return types.SimpleNamespace(
                is_coexist=False,
                platforms=[],
                detection_manager=None,
                detection_start_task=None,
                async_config_entry_first_refresh=AsyncMock(),
                async_add_listener=MagicMock(return_value=lambda: None),
                close=MagicMock(),
            )

        with (
            patch.object(mod, "Credentials", side_effect=lambda **kw: types.SimpleNamespace(**kw)),
            patch.object(mod, "OkamCoordinator", side_effect=_make_owner_coord),
            patch.object(mod, "LocalDetectionManager", _FakeMgr),
            patch.object(mod, "_boot_detection_jitter_seconds", return_value=0.0),
            patch.object(mod.er, "async_get", return_value=fake_reg, create=True),
            patch.object(mod.er, "async_entries_for_config_entry", return_value=[], create=True),
        ):
            entries = [_make_owner_entry(i, with_entry_bg=(i < 5)) for i in range(10)]
            results = await asyncio.gather(*(mod.async_setup_entry(hass, e) for e in entries))
            self.assertTrue(all(results))
            # Setup returned immediately without blocking on mgr.async_start().
            self.assertEqual(len(bg_calls), 5)
            await asyncio.wait_for(three_started.wait(), timeout=2.0)
            self.assertEqual(peak, 3)
            # Unload an entry whose task is queued on semaphore before releasing.
            queued_entry = next(e for e in entries if e.runtime_data.detection_manager.start_count == 0)
            queued_mgr = queued_entry.runtime_data.detection_manager
            self.assertTrue(await mod.async_unload_entry(hass, queued_entry))
            self.assertEqual(queued_mgr.stop_count, 1)
            self.assertTrue(queued_mgr._stopped)
            release.set()
            await asyncio.gather(
                *(
                    e.runtime_data.detection_start_task
                    for e in entries
                    if e is not queued_entry and e.runtime_data.detection_start_task is not None
                ),
                return_exceptions=True,
            )
            self.assertEqual(peak, 3)
            # Queued unloaded manager was never resurrected.
            self.assertEqual(queued_mgr.start_count, 0)

        # Disabled + has_persisted_detection still awaits async_uninstall synchronously.
        disabled_entry = _make_owner_entry(
            99,
            options={"local_detection": False},
            extra_data={"event_token": "a" * 32},
        )
        with (
            patch.object(mod, "Credentials", side_effect=lambda **kw: types.SimpleNamespace(**kw)),
            patch.object(mod, "OkamCoordinator", side_effect=_make_owner_coord),
            patch.object(mod, "LocalDetectionManager", _FakeMgr),
            patch.object(mod.er, "async_get", return_value=fake_reg, create=True),
            patch.object(mod.er, "async_entries_for_config_entry", return_value=[], create=True),
        ):
            self.assertTrue(await mod.async_setup_entry(hass, disabled_entry))
        self.assertEqual(disabled_entry.runtime_data.detection_manager.uninstall_count, 1)
        self.assertIsNone(disabled_entry.runtime_data.detection_start_task)

        # Still-jittering task cancelled cleanly on unload without resurrection;
        # status is marked starting while pending and hass.async_create_background_task
        # is preferred over hass.async_create_task when entry helper is absent.
        hass_bg_calls: list[str] = []
        hass_with_bg = types.SimpleNamespace(
            data={},
            config_entries=types.SimpleNamespace(
                async_forward_entry_setups=AsyncMock(),
                async_unload_platforms=AsyncMock(return_value=True),
            ),
            async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
            async_create_background_task=lambda coro, name=None: (
                hass_bg_calls.append(name or "") or asyncio.create_task(coro, name=name)
            ),
            async_create_task=lambda coro, name=None: asyncio.create_task(coro, name=name),
        )

        class _StatusFakeMgr(_FakeMgr):
            def __init__(self, _hass, _entry, _coord) -> None:
                super().__init__(_hass, _entry, _coord)
                self.status = "disabled"

            @property
            def is_stopped(self) -> bool:
                return self._stopped

            def mark_starting(self) -> None:
                self.status = "starting"

        jitter_entry = _make_owner_entry(
            100, with_entry_bg=False, options={"local_detection": True}
        )
        with (
            patch.object(mod, "Credentials", side_effect=lambda **kw: types.SimpleNamespace(**kw)),
            patch.object(mod, "OkamCoordinator", side_effect=_make_owner_coord),
            patch.object(mod, "LocalDetectionManager", _StatusFakeMgr),
            patch.object(mod, "_boot_detection_jitter_seconds", return_value=30.0),
            patch.object(mod.er, "async_get", return_value=fake_reg, create=True),
            patch.object(mod.er, "async_entries_for_config_entry", return_value=[], create=True),
        ):
            self.assertTrue(await mod.async_setup_entry(hass_with_bg, jitter_entry))
            jitter_mgr = jitter_entry.runtime_data.detection_manager
            jitter_task = jitter_entry.runtime_data.detection_start_task
            self.assertEqual(jitter_mgr.status, "starting")
            self.assertEqual(hass_bg_calls, ["okam_boot_detection_det-100"])
            self.assertIsNotNone(jitter_task)
            self.assertFalse(jitter_task.done())
            self.assertTrue(await mod.async_unload_entry(hass_with_bg, jitter_entry))
            self.assertTrue(jitter_task.done())
            self.assertEqual(jitter_mgr.start_count, 0)
            self.assertEqual(jitter_mgr.stop_count, 1)


if __name__ == "__main__":
    unittest.main()
