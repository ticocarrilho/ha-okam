/* Built-in sidebar panel for O-KAM Local (vanilla JS, zero build step). */

const DOMAIN = "okam_local";
const PANEL_TAG = "okam-local-panel";
const PREVIEW_REFRESH_MS = 10000;

function isSafeImageUrl(url) {
  return (
    typeof url === "string" &&
    ((url.startsWith("/") && !url.startsWith("//")) ||
      url.startsWith("https://") ||
      url.startsWith("http://"))
  );
}

function cameraRank(entityId, uniqueId) {
  const uid = uniqueId || "";
  if (
    uid.endsWith("_ptz_main") ||
    entityId.endsWith("_ptz_lens_main") ||
    entityId.endsWith("_lens_1_main") ||
    entityId.endsWith("_main_stream")
  ) {
    return 3;
  }
  if (uid.endsWith("_main") || entityId.endsWith("_main")) {
    return 2;
  }
  return 1;
}

function cacheBustedUrl(url, ts) {
  const hashIdx = url.indexOf("#");
  const base = hashIdx === -1 ? url : url.slice(0, hashIdx);
  const hash = hashIdx === -1 ? "" : url.slice(hashIdx);
  const sep = base.includes("?") ? "&" : "?";
  return `${base}${sep}_okam_ts=${encodeURIComponent(String(ts))}${hash}`;
}

// Known entity suffixes used by OkamEntity (unique_id = "<vuid>_<suffix>").
// Ordered longest-first for prefix fallback parsing when WS registry calls fail.
const ENTITY_SPECS = [
  { key: "reset_image_settings", domain: "button", label: "Reset image settings" },
  { key: "humanoid_sensitivity", domain: "select", label: "Person sensitivity" },
  { key: "motion_hold_seconds", domain: "number", label: "Motion hold time" },
  { key: "ir_light_brightness", domain: "number", label: "IR light brightness" },
  { key: "clock_time_format", domain: "select", label: "Clock time format" },
  { key: "clock_date_format", domain: "select", label: "Clock date format" },
  { key: "patrol_horizontal", domain: "switch", label: "Horizontal patrol" },
  { key: "firmware_version", domain: "sensor", label: "Firmware version" },
  { key: "patrol_vertical", domain: "switch", label: "Vertical patrol" },
  { key: "day_night_mode", domain: "select", label: "Night vision" },
  { key: "humanoid_frame", domain: "switch", label: "Show person outline" },
  { key: "default_preset", domain: "select", label: "Default preset" },
  { key: "motion_alerts", domain: "select", label: "Motion alerts" },
  { key: "anti_flicker", domain: "select", label: "Anti-flicker" },
  { key: "wifi_network", domain: "sensor", label: "WiFi network" },
  { key: "local_motion", domain: "binary_sensor", label: "Motion" },
  { key: "main_bitrate", domain: "sensor", label: "Main bitrate" },
  { key: "sub_bitrate", domain: "sensor", label: "Sub bitrate" },
  { key: "preset_set1", domain: "button", label: "Save 1" },
  { key: "preset_set2", domain: "button", label: "Save 2" },
  { key: "preset_set3", domain: "button", label: "Save 3" },
  { key: "preset_set4", domain: "button", label: "Save 4" },
  { key: "preset_set5", domain: "button", label: "Save 5" },
  { key: "last_motion", domain: "image", label: "Last motion" },
  { key: "night_mode", domain: "select", label: "Night light mode" },
  { key: "saturation", domain: "number", label: "Saturation" },
  { key: "brightness", domain: "number", label: "Brightness" },
  { key: "motion_arm", domain: "switch", label: "Motion detection" },
  { key: "flip_mode", domain: "select", label: "Image rotation" },
  { key: "spotlight", domain: "light", label: "Spotlight" },
  { key: "wifi_rssi", domain: "sensor", label: "WiFi signal" },
  { key: "ptz_right", domain: "button", label: "Right" },
  { key: "contrast", domain: "number", label: "Contrast" },
  { key: "hide_led", domain: "switch", label: "Hide status LED" },
  { key: "tracking", domain: "switch", label: "Person tracking" },
  { key: "ptz_down", domain: "button", label: "Down" },
  { key: "ptz_left", domain: "button", label: "Left" },
  { key: "ptz_stop", domain: "button", label: "Stop" },
  { key: "main_fps", domain: "sensor", label: "Main FPS" },
  { key: "preset1", domain: "button", label: "1" },
  { key: "preset2", domain: "button", label: "2" },
  { key: "preset3", domain: "button", label: "3" },
  { key: "preset4", domain: "button", label: "4" },
  { key: "preset5", domain: "button", label: "5" },
  { key: "sub_fps", domain: "sensor", label: "Sub FPS" },
  { key: "ptz_up", domain: "button", label: "Up" },
  { key: "center", domain: "button", label: "Center camera" },
  { key: "users", domain: "sensor", label: "Active connections" },
  { key: "cpu", domain: "sensor", label: "CPU load" },
  { key: "mem", domain: "sensor", label: "Memory used" },
  { key: "osd", domain: "switch", label: "Show timestamp on video" },
];

const SPEC_BY_KEY = new Map(ENTITY_SPECS.map((s) => [s.key, s]));

const FALLBACK_SUFFIX_MAP = [
  ["show_timestamp_on_video", "osd"],
  ["hide_status_led", "hide_led"],
  ["horizontal_patrol", "patrol_horizontal"],
  ["vertical_patrol", "patrol_vertical"],
  ["person_sensitivity", "humanoid_sensitivity"],
  ["show_person_outline", "humanoid_frame"],
  ["person_tracking", "tracking"],
  ["motion_detection", "motion_arm"],
  ["motion_hold_time", "motion_hold_seconds"],
  ["night_vision", "day_night_mode"],
  ["night_light_mode", "night_mode"],
  ["image_rotation", "flip_mode"],
  ["center_camera", "center"],
  ["save_preset_1", "preset_set1"],
  ["save_preset_2", "preset_set2"],
  ["save_preset_3", "preset_set3"],
  ["save_preset_4", "preset_set4"],
  ["save_preset_5", "preset_set5"],
  ["preset_1", "preset1"],
  ["preset_2", "preset2"],
  ["preset_3", "preset3"],
  ["preset_4", "preset4"],
  ["preset_5", "preset5"],
  ["active_connections", "users"],
  ["cpu_load", "cpu"],
  ["memory_used", "mem"],
  ["motion", "local_motion"],
  ["main_stream_bitrate", "main_bitrate"],
  ["main_stream_fps", "main_fps"],
  ["sub_stream_bitrate", "sub_bitrate"],
  ["sub_stream_fps", "sub_fps"],
  ["wifi_signal", "wifi_rssi"],
];

const OPTION_LABELS = {
  "50_hz": "50 Hz",
  "60_hz": "60 Hz",
  always_day: "Off (always day)",
  always_night: "On (always night)",
  infrared: "Infrared (B&W)",
  white_led: "White LED (full color)",
  smart: "Smart (LED on motion)",
  normal: "Normal",
  vertical_flip: "Flip vertically",
  horizontal_mirror: "Mirror horizontally",
  flip_mirror: "Flip & mirror",
  "24_hours": "24 hours",
  "12_hours": "12 hours",
  year_month_day: "Year-month-day",
  month_day_year: "Month-day-year",
  day_month_year: "Day-month-year",
};

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "className") el.className = v;
      else if (k === "textContent") el.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") {
        el.addEventListener(k.slice(2).toLowerCase(), v);
      } else if (v === true) {
        el.setAttribute(k, "");
      } else {
        el.setAttribute(k, String(v));
      }
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.appendChild(
      typeof child === "string" || typeof child === "number"
        ? document.createTextNode(String(child))
        : child
    );
  }
  return el;
}

function formatOption(opt) {
  if (OPTION_LABELS[opt]) return OPTION_LABELS[opt];
  return String(opt)
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function matchSuffix(text) {
  for (const spec of ENTITY_SPECS) {
    if (text.endsWith(`_${spec.key}`)) return spec.key;
  }
  for (const [alias, key] of FALLBACK_SUFFIX_MAP) {
    if (text.endsWith(`_${alias}`)) return key;
  }
  return null;
}

const STYLES = `
  :host {
    display: block;
    min-height: 100%;
    background: var(--primary-background-color, #fafafa);
    color: var(--primary-text-color, #212121);
    font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
    box-sizing: border-box;
  }
  .topbar {
    position: sticky;
    top: 0;
    z-index: 2;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 12px 16px;
    background: var(--app-header-background-color, var(--primary-color, #03a9f4));
    color: var(--app-header-text-color, #fff);
  }
  .topbar h1 {
    margin: 0;
    font-size: 1.15rem;
    font-weight: 500;
  }
  .topbar .menu-btn {
    background: transparent;
    border: none;
    color: inherit;
    font-size: 1.35rem;
    padding: 4px 8px;
    cursor: pointer;
    border-radius: 6px;
  }
  .topbar .refresh-btn {
    background: rgba(255, 255, 255, 0.16);
    border: 1px solid rgba(255, 255, 255, 0.35);
    color: inherit;
    padding: 6px 10px;
    border-radius: 6px;
    font-size: 0.85rem;
    cursor: pointer;
  }
  .content {
    padding: 12px;
    max-width: 1400px;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 16px;
  }
  .notice {
    padding: 16px;
    border-radius: var(--ha-card-border-radius, 12px);
    background: var(--card-background-color, #fff);
    border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
    color: var(--secondary-text-color, #616161);
    font-size: 0.95rem;
  }
  .camera-block {
    background: var(--card-background-color, #fff);
    border-radius: var(--ha-card-border-radius, 12px);
    border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color, #e0e0e0));
    overflow: hidden;
  }
  .camera-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--divider-color, #e0e0e0);
  }
  .camera-header h2 {
    margin: 0;
    font-size: 1.05rem;
    font-weight: 600;
  }
  .device-link {
    color: var(--primary-color, #03a9f4);
    text-decoration: none;
    font-size: 0.85rem;
    white-space: nowrap;
  }
  .preview-wrap {
    position: relative;
    background: #000;
    border-bottom: 1px solid var(--divider-color, #e0e0e0);
  }
  .preview-img {
    width: 100%;
    max-height: 360px;
    object-fit: cover;
    display: block;
    background: #000;
  }
  .preview-label {
    position: absolute;
    top: 8px;
    left: 8px;
    padding: 2px 8px;
    border-radius: 4px;
    background: rgba(0, 0, 0, 0.6);
    color: #fff;
    font-size: 0.75rem;
    font-weight: 500;
  }
  .panes {
    display: grid;
    grid-template-columns: 1fr;
    gap: 12px;
    padding: 12px;
  }
  @media (min-width: 720px) {
    .panes {
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
    }
  }
  .pane {
    border: 1px solid var(--divider-color, #e0e0e0);
    border-radius: 10px;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.04));
  }
  .pane h3 {
    margin: 0 0 2px;
    font-size: 0.88rem;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--secondary-text-color, #616161);
  }
  .row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    min-height: 38px;
  }
  .row.stacked {
    flex-direction: column;
    align-items: stretch;
    gap: 4px;
  }
  .row label, .row .label {
    font-size: 0.92rem;
    color: var(--primary-text-color, #212121);
  }
  .row .value {
    font-size: 0.88rem;
    color: var(--secondary-text-color, #616161);
    text-align: right;
  }
  .row .value.active {
    color: var(--state-active-color, var(--primary-color, #03a9f4));
    font-weight: 600;
  }
  input[type="range"] {
    width: 100%;
    min-height: 32px;
    accent-color: var(--primary-color, #03a9f4);
    margin: 0;
  }
  select {
    min-height: 38px;
    max-width: 60%;
    padding: 4px 8px;
    border-radius: 6px;
    border: 1px solid var(--divider-color, #bdbdbd);
    background: var(--card-background-color, #fff);
    color: var(--primary-text-color, #212121);
    font-size: 0.9rem;
  }
  button.ctrl-btn {
    min-height: 40px;
    padding: 6px 12px;
    border-radius: 8px;
    border: 1px solid var(--divider-color, #bdbdbd);
    background: var(--card-background-color, #fff);
    color: var(--primary-text-color, #212121);
    font-size: 0.9rem;
    cursor: pointer;
    touch-action: manipulation;
    user-select: none;
  }
  button.ctrl-btn:active {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
    border-color: var(--primary-color, #03a9f4);
  }
  button.toggle {
    min-width: 60px;
    min-height: 36px;
    padding: 4px 12px;
    border-radius: 999px;
    border: 1px solid var(--divider-color, #bdbdbd);
    background: var(--card-background-color, #fff);
    color: var(--secondary-text-color, #616161);
    font-size: 0.85rem;
    font-weight: 600;
    cursor: pointer;
  }
  button.toggle.on {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
    border-color: var(--primary-color, #03a9f4);
  }
  button.ctrl-btn:disabled,
  button.toggle:disabled,
  select:disabled,
  input[type="range"]:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .dpad {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 6px;
    max-width: 240px;
    margin: 2px auto;
  }
  .dpad .empty {
    visibility: hidden;
  }
  .btn-row {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .btn-row button.ctrl-btn {
    flex: 1 1 44px;
    min-width: 44px;
  }
  .motion-img {
    width: 100%;
    max-height: 240px;
    object-fit: cover;
    border-radius: 8px;
    border: 1px solid var(--divider-color, #e0e0e0);
    display: block;
    background: #000;
  }
  details.sub {
    border-top: 1px solid var(--divider-color, #e0e0e0);
    padding-top: 8px;
  }
  details.sub summary {
    cursor: pointer;
    font-size: 0.88rem;
    font-weight: 500;
    color: var(--secondary-text-color, #616161);
    padding: 4px 0;
  }
  details.sub .inner {
    padding-top: 8px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
`;

class OkamLocalPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._devices = [];
    this._trackedEntityIds = [];
    this._loading = false;
    this._loadError = null;
    this._lastStatesRef = null;
    this._dragging = false;
    this._activePtz = null;
    this._pendingRender = false;
    this._hasRendered = false;
    this._openDetails = new Set();
    this._registryLoaded = false;
    this._container = null;
    this._previewTs = Date.now();
    this._previewTimer = null;
    this._onWindowRelease = () => this._handleWindowRelease();
  }

  set narrow(value) {
    this._narrow = Boolean(value);
  }

  _isSelectFocused() {
    const active = this.shadowRoot && this.shadowRoot.activeElement;
    return Boolean(active && active.tagName === "SELECT");
  }

  _trackedStatesChanged(prevStates, nextStates) {
    if (!this._hasRendered || !this._registryLoaded) return true;
    if (!prevStates || !nextStates) return true;
    if (prevStates === nextStates) return false;
    if (!this._trackedEntityIds.length) return false;
    for (const eid of this._trackedEntityIds) {
      if (prevStates[eid] !== nextStates[eid]) return true;
    }
    return false;
  }

  // Home Assistant reassigns `panel.hass` whenever any entity state updates.
  // Re-render only when one of this panel's tracked camera entities changes,
  // and defer while dragging a slider, holding PTZ, or choosing from a select.
  set hass(hass) {
    const prev = this._hass;
    this._hass = hass;
    if (!this._registryLoaded && hass && !this._loading) {
      this._loadRegistries();
    }
    if (!prev || this._trackedStatesChanged(prev.states, hass ? hass.states : null)) {
      if (prev && prev.states && hass && hass.states) {
        for (const dev of this._devices) {
          if (
            dev.cameraEntityId &&
            prev.states[dev.cameraEntityId] !== hass.states[dev.cameraEntityId]
          ) {
            this._previewTs = Date.now();
            break;
          }
        }
      }
      this._lastStatesRef = hass ? hass.states : null;
      if (this._dragging || this._activePtz !== null || this._isSelectFocused()) {
        this._pendingRender = true;
      } else {
        this._render();
      }
    }
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    window.addEventListener("pointerup", this._onWindowRelease);
    window.addEventListener("pointercancel", this._onWindowRelease);
    window.addEventListener("blur", this._onWindowRelease);
    if (!this._container) {
      const style = document.createElement("style");
      style.textContent = STYLES;
      const topbar = h(
        "div",
        { className: "topbar" },
        h(
          "button",
          {
            className: "menu-btn",
            title: "Toggle menu",
            onClick: () =>
              this.dispatchEvent(
                new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true })
              ),
          },
          "\u2630"
        ),
        h("h1", { textContent: "O-KAM cameras" }),
        h(
          "button",
          {
            className: "refresh-btn",
            onClick: () => this._loadRegistries(),
          },
          "Refresh"
        )
      );
      this._container = h("div", { className: "content" });
      this.shadowRoot.append(style, topbar, this._container);
    }
    this._render();
    if (this._previewTimer !== null) {
      window.clearInterval(this._previewTimer);
    }
    this._previewTimer = window.setInterval(
      () => this._refreshPreviewImages(),
      PREVIEW_REFRESH_MS
    );
  }

  disconnectedCallback() {
    if (this._previewTimer !== null) {
      window.clearInterval(this._previewTimer);
      this._previewTimer = null;
    }
    window.removeEventListener("pointerup", this._onWindowRelease);
    window.removeEventListener("pointercancel", this._onWindowRelease);
    window.removeEventListener("blur", this._onWindowRelease);
    this._stopActivePtz();
    this._dragging = false;
  }

  _refreshPreviewImages() {
    if (!this.shadowRoot) return;
    if (typeof document !== "undefined" && document.hidden) return;
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    if (!imgs.length) return;
    this._previewTs = Date.now();
    for (const img of imgs) {
      const entityId = img.getAttribute("data-entity-id");
      const st = entityId ? this._stateObj(entityId) : null;
      const freshPic =
        st && typeof st.attributes.entity_picture === "string"
          ? st.attributes.entity_picture
          : null;
      const baseSrc = isSafeImageUrl(freshPic)
        ? freshPic
        : img.getAttribute("data-base-src");
      if (isSafeImageUrl(baseSrc)) {
        if (freshPic && freshPic === baseSrc) {
          img.setAttribute("data-base-src", baseSrc);
        }
        img.setAttribute("src", cacheBustedUrl(baseSrc, this._previewTs));
      }
    }
  }

  _handleWindowRelease() {
    if (this._activePtz !== null) {
      this._stopActivePtz();
    }
    if (this._dragging) {
      this._endDrag();
    }
  }

  _updateTrackedEntityIds() {
    const ids = new Set();
    for (const dev of this._devices) {
      if (dev.cameraEntityId) ids.add(dev.cameraEntityId);
      if (dev.anyEntityId) ids.add(dev.anyEntityId);
      for (const eid of Object.values(dev.byKey)) {
        if (eid) ids.add(eid);
      }
    }
    this._trackedEntityIds = Array.from(ids);
  }

  _groupRegistryEntries(devMap, entities) {
    const grouped = new Map();
    for (const ent of entities) {
      if (!ent || ent.platform !== DOMAIN) continue;
      const devId = ent.device_id || "unknown";
      if (!grouped.has(devId)) {
        const dev = devMap.get(devId);
        grouped.set(devId, {
          id: devId === "unknown" ? null : devId,
          name: (dev && (dev.name_by_user || dev.name)) || "O-KAM camera",
          byKey: {},
          cameraEntityId: null,
          cameraRank: 0,
          anyEntityId: ent.entity_id,
        });
      }
      const group = grouped.get(devId);
      if (!group.anyEntityId) group.anyEntityId = ent.entity_id;
      if (ent.entity_id.startsWith("camera.") && !ent.disabled_by) {
        const rank = cameraRank(ent.entity_id, ent.unique_id);
        if (!group.cameraEntityId || rank > group.cameraRank) {
          group.cameraEntityId = ent.entity_id;
          group.cameraRank = rank;
        }
      }
      const key =
        matchSuffix(ent.unique_id || "") ||
        (ent.translation_key && SPEC_BY_KEY.has(ent.translation_key)
          ? ent.translation_key
          : null) ||
        matchSuffix(ent.entity_id);
      if (key && SPEC_BY_KEY.has(key)) {
        const spec = SPEC_BY_KEY.get(key);
        if (ent.entity_id.startsWith(`${spec.domain}.`)) {
          group.byKey[key] = ent.entity_id;
        }
      }
    }
    return Array.from(grouped.values()).sort((a, b) => a.name.localeCompare(b.name));
  }

  async _loadRegistries() {
    const hass = this._hass;
    if (!hass || this._loading) return;
    this._loading = true;
    this._loadError = null;
    try {
      if (typeof hass.callWS !== "function") {
        throw new Error("WebSocket registry API unavailable");
      }
      const [devices, entities] = await Promise.all([
        hass.callWS({ type: "config/device_registry/list" }),
        hass.callWS({ type: "config/entity_registry/list" }),
      ]);
      const devMap = new Map(devices.map((d) => [d.id, d]));
      this._devices = this._groupRegistryEntries(devMap, entities);
      this._updateTrackedEntityIds();
      this._registryLoaded = true;
    } catch (_err) {
      // Non-admin users may not be permitted to call config/entity_registry/list;
      // prefer HA's built-in hass.entities / hass.devices display registry first.
      const displayEntities =
        hass.entities && typeof hass.entities === "object"
          ? Object.values(hass.entities).filter((e) => e && e.platform === DOMAIN)
          : [];
      if (displayEntities.length > 0) {
        const devMap = new Map(
          hass.devices && typeof hass.devices === "object"
            ? Object.entries(hass.devices)
            : []
        );
        this._devices = this._groupRegistryEntries(devMap, displayEntities);
        this._loadError = null;
      } else {
        this._devices = this._fallbackGroupFromStates();
        this._loadError = "Grouped by entity names (device registry unavailable).";
      }
      this._updateTrackedEntityIds();
      this._registryLoaded = true;
    } finally {
      this._loading = false;
      this._render();
    }
  }

  _fallbackGroupFromStates() {
    if (!this._hass || !this._hass.states) return [];
    const grouped = new Map();
    for (const entityId of Object.keys(this._hass.states)) {
      const dot = entityId.indexOf(".");
      if (dot === -1) continue;
      const dom = entityId.slice(0, dot);
      const objId = entityId.slice(dot + 1);
      const key = matchSuffix(objId);
      if (!key) continue;
      const spec = SPEC_BY_KEY.get(key);
      if (!spec || spec.domain !== dom) continue;
      // Strip matched suffix to derive a prefix group key.
      const idx = objId.lastIndexOf("_");
      let prefix = objId;
      for (const candidate of [key, ...FALLBACK_SUFFIX_MAP.filter(([, k]) => k === key).map(([a]) => a)]) {
        if (objId.endsWith(`_${candidate}`)) {
          prefix = objId.slice(0, objId.length - candidate.length - 1);
          break;
        }
      }
      if (!prefix || prefix === objId) prefix = idx > 0 ? objId.slice(0, idx) : "camera";
      if (!grouped.has(prefix)) {
        grouped.set(prefix, {
          id: null,
          name: prefix.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
          byKey: {},
          cameraEntityId: null,
          cameraRank: 0,
          anyEntityId: entityId,
        });
      }
      const group = grouped.get(prefix);
      group.byKey[key] = entityId;
    }
    // Attach matching camera entities for discovered O-KAM prefixes.
    for (const entityId of Object.keys(this._hass.states)) {
      if (!entityId.startsWith("camera.")) continue;
      const objId = entityId.slice("camera.".length);
      for (const [prefix, group] of grouped.entries()) {
        if (!objId.startsWith(`${prefix}_`)) continue;
        const rank = cameraRank(entityId, "");
        if (!group.cameraEntityId || rank > group.cameraRank) {
          group.cameraEntityId = entityId;
          group.cameraRank = rank;
        }
      }
    }
    // Keep only prefixes that look like actual O-KAM cameras (at least 2 matched entities).
    return Array.from(grouped.values())
      .filter((g) => Object.keys(g.byKey).length >= 2)
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  _callService(domain, service, data) {
    if (!this._hass) return;
    Promise.resolve(this._hass.callService(domain, service, data)).catch((err) => {
      // eslint-disable-next-line no-console
      console.warn(`okam-local-panel: ${domain}.${service} failed`, err);
    });
  }

  _stateObj(entityId) {
    return entityId && this._hass && this._hass.states
      ? this._hass.states[entityId]
      : null;
  }

  _renderNumberRow(entityId, label, unit) {
    const st = this._stateObj(entityId);
    if (!st) return null;
    const unavailable = st.state === "unavailable";
    const min = Number(st.attributes.min ?? 0);
    const max = Number(st.attributes.max ?? 100);
    const step = Number(st.attributes.step ?? 1);
    const raw = Number(st.state);
    const val = Number.isFinite(raw) ? raw : min;
    const suffix = unit || st.attributes.unit_of_measurement || "";
    const readout = h("span", {
      className: "value",
      textContent: Number.isFinite(raw)
        ? `${val}${suffix ? ` ${suffix}` : ""}`
        : unavailable
        ? "Unavailable"
        : "Not set",
    });
    const input = h("input", {
      type: "range",
      min,
      max,
      step,
      value: val,
      disabled: unavailable,
      onPointerdown: () => {
        if (!unavailable) this._dragging = true;
      },
      onPointerup: () => {
        this._endDrag();
      },
      onPointercancel: () => {
        this._endDrag();
      },
      onInput: (ev) => {
        readout.textContent = `${ev.target.value}${suffix ? ` ${suffix}` : ""}`;
      },
      onChange: (ev) => {
        this._callService("number", "set_value", {
          entity_id: entityId,
          value: Number(ev.target.value),
        });
        this._endDrag();
      },
    });
    return h(
      "div",
      { className: "row stacked" },
      h("div", { className: "row" }, h("label", { textContent: label }), readout),
      input
    );
  }

  _renderSelectRow(entityId, label) {
    const st = this._stateObj(entityId);
    if (!st) return null;
    const unavailable = st.state === "unavailable";
    const options = Array.isArray(st.attributes.options) ? st.attributes.options : [];
    const hasCurrent = options.includes(st.state);
    const optionEls = [];
    if (!hasCurrent) {
      optionEls.push(
        h("option", {
          value: "",
          selected: true,
          disabled: true,
          textContent: unavailable ? "Unavailable" : "Not set",
        })
      );
    }
    for (const opt of options) {
      optionEls.push(
        h("option", {
          value: opt,
          selected: opt === st.state,
          textContent: formatOption(opt),
        })
      );
    }
    const sel = h(
      "select",
      {
        disabled: unavailable,
        onChange: (ev) => {
          if (!ev.target.value) return;
          this._callService("select", "select_option", {
            entity_id: entityId,
            option: ev.target.value,
          });
          this._flushPendingRender();
        },
        onBlur: () => {
          this._flushPendingRender();
        },
      },
      optionEls
    );
    return h("div", { className: "row" }, h("label", { textContent: label }), sel);
  }

  _renderSwitchRow(entityId, label) {
    const st = this._stateObj(entityId);
    if (!st) return null;
    const unavailable = st.state === "unavailable";
    const isOn = st.state === "on";
    return h(
      "div",
      { className: "row" },
      h("span", { className: "label", textContent: label }),
      h(
        "button",
        {
          className: `toggle${isOn ? " on" : ""}`,
          disabled: unavailable,
          "aria-pressed": isOn ? "true" : "false",
          onClick: () =>
            this._callService("switch", isOn ? "turn_off" : "turn_on", {
              entity_id: entityId,
            }),
        },
        unavailable ? "Unavailable" : isOn ? "On" : "Off"
      )
    );
  }

  _renderButtonRow(entityId, label) {
    const st = this._stateObj(entityId);
    if (!st) return null;
    const unavailable = st.state === "unavailable";
    return h(
      "button",
      {
        className: "ctrl-btn",
        disabled: unavailable,
        onClick: () => this._callService("button", "press", { entity_id: entityId }),
      },
      label
    );
  }

  _renderSpotlight(entityId) {
    const st = this._stateObj(entityId);
    if (!st) return null;
    const unavailable = st.state === "unavailable";
    const isOn = st.state === "on";
    const items = [
      h(
        "div",
        { className: "row" },
        h("span", { className: "label", textContent: "Spotlight" }),
        h(
          "button",
          {
            className: `toggle${isOn ? " on" : ""}`,
            disabled: unavailable,
            "aria-pressed": isOn ? "true" : "false",
            onClick: () =>
              this._callService("light", isOn ? "turn_off" : "turn_on", {
                entity_id: entityId,
              }),
          },
          unavailable ? "Unavailable" : isOn ? "On" : "Off"
        )
      ),
    ];
    const modes = st.attributes.supported_color_modes || [];
    if (modes.includes("brightness")) {
      const hasBri =
        st.attributes.brightness !== null && st.attributes.brightness !== undefined;
      const bri = hasBri ? Number(st.attributes.brightness) : 0;
      const pct = Number.isFinite(bri) ? Math.round((bri / 255) * 100) : 0;
      const readout = h("span", {
        className: "value",
        textContent: unavailable ? "Unavailable" : hasBri ? `${pct} %` : "--",
      });
      items.push(
        h(
          "div",
          { className: "row stacked" },
          h(
            "div",
            { className: "row" },
            h("label", { textContent: "Spotlight brightness" }),
            readout
          ),
          h("input", {
            type: "range",
            min: 0,
            max: 100,
            step: 1,
            value: pct,
            disabled: unavailable,
            onPointerdown: () => {
              if (!unavailable) this._dragging = true;
            },
            onPointerup: () => {
              this._endDrag();
            },
            onPointercancel: () => {
              this._endDrag();
            },
            onInput: (ev) => {
              readout.textContent = `${ev.target.value} %`;
            },
            onChange: (ev) => {
              const p = Number(ev.target.value);
              this._callService("light", "turn_on", {
                entity_id: entityId,
                brightness: Math.round((p / 100) * 255),
              });
              this._endDrag();
            },
          })
        )
      );
    }
    return items;
  }

  _stopActivePtz() {
    if (!this._activePtz) return;
    const { entityId, direction } = this._activePtz;
    this._activePtz = null;
    this._callService(DOMAIN, "ptz_stop", {
      entity_id: entityId,
      direction,
    });
    this._flushPendingRender();
  }

  _renderPtzButton(targetEntityId, fallbackButtonId, direction, label) {
    const st = this._stateObj(fallbackButtonId);
    const unavailable = Boolean(st && st.state === "unavailable");
    const start = (ev) => {
      if (unavailable) return;
      ev.preventDefault();
      if (targetEntityId) {
        if (this._activePtz) this._stopActivePtz();
        if (typeof ev.currentTarget.setPointerCapture === "function") {
          try {
            ev.currentTarget.setPointerCapture(ev.pointerId);
          } catch (_err) {
            // Pointer capture optional; window listeners handle release fallback.
          }
        }
        this._activePtz = { entityId: targetEntityId, direction };
        this._callService(DOMAIN, "ptz_move", {
          entity_id: targetEntityId,
          direction,
        });
      } else if (fallbackButtonId) {
        this._callService("button", "press", { entity_id: fallbackButtonId });
      }
    };
    const stop = () => {
      this._stopActivePtz();
    };
    return h(
      "button",
      {
        className: "ctrl-btn",
        disabled: unavailable,
        onPointerdown: start,
        onPointerup: stop,
        onPointercancel: stop,
      },
      label
    );
  }

  _renderDetails(idKey, summaryText, children) {
    const clean = children.flat().filter(Boolean);
    if (!clean.length) return null;
    const details = h(
      "details",
      {
        className: "sub",
        open: this._openDetails.has(idKey),
        onToggle: (ev) => {
          if (ev.target.open) this._openDetails.add(idKey);
          else this._openDetails.delete(idKey);
        },
      },
      h("summary", { textContent: summaryText }),
      h("div", { className: "inner" }, clean)
    );
    return details;
  }

  _renderPane(title, items) {
    const clean = items.flat().filter(Boolean);
    if (!clean.length) return null;
    return h("section", { className: "pane" }, h("h3", { textContent: title }), clean);
  }

  _flushPendingRender() {
    if (
      this._pendingRender &&
      !this._dragging &&
      this._activePtz === null &&
      !this._isSelectFocused()
    ) {
      this._pendingRender = false;
      this._render();
    }
  }

  _endDrag() {
    this._dragging = false;
    this._flushPendingRender();
  }

  _renderDevice(dev) {
    const b = dev.byKey;
    const devKey = dev.id || dev.name;

    // 1. Image pane
    const imagePane = this._renderPane("Image", [
      this._renderNumberRow(b.brightness, "Brightness"),
      this._renderNumberRow(b.contrast, "Contrast"),
      this._renderNumberRow(b.saturation, "Saturation"),
      b.reset_image_settings
        ? this._renderButtonRow(b.reset_image_settings, "Reset image settings")
        : null,
      this._renderSelectRow(b.anti_flicker, "Anti-flicker"),
      this._renderSelectRow(b.flip_mode, "Image rotation"),
      this._renderSwitchRow(b.osd, "Show timestamp on video"),
      this._renderSelectRow(b.clock_time_format, "Clock time format"),
      this._renderSelectRow(b.clock_date_format, "Clock date format"),
    ]);

    // 2. Night and light pane
    const nightPane = this._renderPane("Night and light", [
      this._renderSelectRow(b.day_night_mode, "Night vision"),
      this._renderSelectRow(b.night_mode, "Night light mode"),
      this._renderNumberRow(b.ir_light_brightness, "IR light brightness", "%"),
      this._renderSpotlight(b.spotlight),
      this._renderSwitchRow(b.hide_led, "Hide status LED"),
    ]);

    // 3. Motion pane
    const motionItems = [];
    const motionState = this._stateObj(b.local_motion);
    if (motionState) {
      const detected = motionState.state === "on";
      motionItems.push(
        h(
          "div",
          { className: "row" },
          h("span", { className: "label", textContent: "Motion" }),
          h("span", {
            className: `value${detected ? " active" : ""}`,
            textContent:
              motionState.state === "unavailable"
                ? "Unavailable"
                : detected
                ? "Detected"
                : "Clear",
          })
        )
      );
    }
    const lastMotionState = this._stateObj(b.last_motion);
    const lastMotionPic =
      lastMotionState && typeof lastMotionState.attributes.entity_picture === "string"
        ? lastMotionState.attributes.entity_picture
        : null;
    if (isSafeImageUrl(lastMotionPic)) {
      motionItems.push(
        h("img", {
          className: "motion-img",
          src: lastMotionPic,
          alt: `${dev.name} last motion`,
          loading: "lazy",
        })
      );
    }
    motionItems.push(
      this._renderSelectRow(b.humanoid_sensitivity, "Person sensitivity"),
      this._renderSwitchRow(b.humanoid_frame, "Show person outline"),
      this._renderSwitchRow(b.tracking, "Person tracking"),
      this._renderSwitchRow(b.motion_arm, "Motion detection"),
      this._renderSelectRow(b.motion_alerts, "Motion alerts"),
      this._renderNumberRow(b.motion_hold_seconds, "Motion hold time", "s")
    );
    const motionPane = this._renderPane("Motion", motionItems);

    // 4. PTZ pane
    const ptzItems = [];
    const ptzTarget = dev.cameraEntityId || dev.anyEntityId;
    const ptzUp = b.ptz_up && this._stateObj(b.ptz_up) ? b.ptz_up : null;
    const ptzDown = b.ptz_down && this._stateObj(b.ptz_down) ? b.ptz_down : null;
    const ptzLeft = b.ptz_left && this._stateObj(b.ptz_left) ? b.ptz_left : null;
    const ptzRight = b.ptz_right && this._stateObj(b.ptz_right) ? b.ptz_right : null;
    const ptzStop = b.ptz_stop && this._stateObj(b.ptz_stop) ? b.ptz_stop : null;
    if (ptzUp || ptzDown || ptzLeft || ptzRight || ptzStop) {
      const stopSt = this._stateObj(ptzStop);
      ptzItems.push(
        h(
          "div",
          { className: "dpad" },
          h("div", { className: "empty" }),
          ptzUp ? this._renderPtzButton(ptzTarget, ptzUp, "up", "Up") : h("div", { className: "empty" }),
          h("div", { className: "empty" }),
          ptzLeft ? this._renderPtzButton(ptzTarget, ptzLeft, "left", "Left") : h("div", { className: "empty" }),
          ptzStop
            ? h(
                "button",
                {
                  className: "ctrl-btn",
                  disabled: Boolean(stopSt && stopSt.state === "unavailable"),
                  onClick: () => {
                    this._activePtz = null;
                    this._callService("button", "press", { entity_id: ptzStop });
                    this._flushPendingRender();
                  },
                },
                "Stop"
              )
            : h("div", { className: "empty" }),
          ptzRight ? this._renderPtzButton(ptzTarget, ptzRight, "right", "Right") : h("div", { className: "empty" }),
          h("div", { className: "empty" }),
          ptzDown ? this._renderPtzButton(ptzTarget, ptzDown, "down", "Down") : h("div", { className: "empty" }),
          h("div", { className: "empty" })
        )
      );
    }
    const presetBtns = [1, 2, 3, 4, 5]
      .map((i) => this._renderButtonRow(b[`preset${i}`], String(i)))
      .filter(Boolean);
    if (presetBtns.length) {
      ptzItems.push(h("div", { className: "label", textContent: "Presets" }));
      ptzItems.push(h("div", { className: "btn-row" }, presetBtns));
    }
    const saveBtns = [1, 2, 3, 4, 5]
      .map((i) => this._renderButtonRow(b[`preset_set${i}`], String(i)))
      .filter(Boolean);
    if (saveBtns.length) {
      ptzItems.push(
        this._renderDetails(`${devKey}:save_presets`, "Save presets", [
          h("div", { className: "btn-row" }, saveBtns),
        ])
      );
    }
    ptzItems.push(
      this._renderSwitchRow(b.patrol_horizontal, "Horizontal patrol"),
      this._renderSwitchRow(b.patrol_vertical, "Vertical patrol"),
      b.center ? this._renderButtonRow(b.center, "Center camera") : null,
      this._renderSelectRow(b.default_preset, "Default preset")
    );
    const ptzPane = this._renderPane("PTZ", ptzItems);

    // 5. Details pane (collapsed)
    const detailKeys = [
      ["firmware_version", "Firmware version"],
      ["wifi_network", "WiFi network"],
      ["wifi_rssi", "WiFi signal"],
      ["main_bitrate", "Main stream bitrate"],
      ["main_fps", "Main stream fps"],
      ["sub_bitrate", "Sub stream bitrate"],
      ["sub_fps", "Sub stream fps"],
      ["cpu", "CPU load"],
      ["mem", "Memory used"],
      ["users", "Active connections"],
    ];
    const detailRows = detailKeys
      .map(([k, label]) => {
        const st = this._stateObj(b[k]);
        if (!st) return null;
        const unit = st.attributes.unit_of_measurement || "";
        const val = `${st.state}${unit ? ` ${unit}` : ""}`;
        return h(
          "div",
          { className: "row" },
          h("span", { className: "label", textContent: label }),
          h("span", { className: "value", textContent: val })
        );
      })
      .filter(Boolean);
    const detailsPane = detailRows.length
      ? h(
          "section",
          { className: "pane" },
          this._renderDetails(`${devKey}:details`, "Details", detailRows)
        )
      : null;

    const header = h(
      "div",
      { className: "camera-header" },
      h("h2", { textContent: dev.name }),
      dev.id
        ? h("a", {
            className: "device-link",
            href: `/config/devices/device/${encodeURIComponent(dev.id)}`,
            textContent: "Live view & device",
          })
        : null
    );

    const camState = this._stateObj(dev.cameraEntityId);
    const camPic =
      camState && typeof camState.attributes.entity_picture === "string"
        ? camState.attributes.entity_picture
        : null;
    const previewBlock = isSafeImageUrl(camPic)
      ? h(
          "div",
          { className: "preview-wrap" },
          h("span", { className: "preview-label", textContent: "Preview" }),
          h("img", {
            className: "preview-img",
            "data-entity-id": dev.cameraEntityId,
            "data-base-src": camPic,
            src: cacheBustedUrl(camPic, this._previewTs),
            alt: `${dev.name} preview`,
          })
        )
      : null;

    const panes = [imagePane, nightPane, motionPane, ptzPane, detailsPane].filter(Boolean);
    if (!panes.length && !previewBlock) return null;

    return h(
      "article",
      { className: "camera-block" },
      header,
      previewBlock,
      panes.length ? h("div", { className: "panes" }, panes) : null
    );
  }

  _render() {
    if (!this._container) return;
    this._hasRendered = true;
    this._container.replaceChildren();
    if (!this._hass) {
      this._container.appendChild(h("div", { className: "notice", textContent: "Loading Home Assistant..." }));
      return;
    }
    if (this._loading && !this._devices.length) {
      this._container.appendChild(h("div", { className: "notice", textContent: "Loading cameras..." }));
      return;
    }
    if (this._loadError) {
      this._container.appendChild(h("div", { className: "notice", textContent: this._loadError }));
    }
    const cards = this._devices.map((d) => this._renderDevice(d)).filter(Boolean);
    if (!cards.length) {
      this._container.appendChild(
        h("div", {
          className: "notice",
          textContent: "No O-KAM Local cameras found. Add one under Settings -> Devices & services.",
        })
      );
      return;
    }
    this._container.append(...cards);
  }
}

if (!customElements.get(PANEL_TAG)) {
  customElements.define(PANEL_TAG, OkamLocalPanel);
}
