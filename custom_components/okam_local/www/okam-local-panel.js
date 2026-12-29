/* Built-in sidebar panel for O-KAM Local (vanilla JS, zero build step). */

const DOMAIN = "okam_local";
const PANEL_TAG = "okam-local-panel";
const PREVIEW_REFRESH_MS = 10000;
const PREVIEW_REFRESH_MEDIUM_MS = 20000;
const PREVIEW_REFRESH_LARGE_MS = 30000;
const PREVIEW_MEDIUM_FLEET_MIN = 11;
const PREVIEW_LARGE_FLEET_MIN = 20;
const PREVIEW_IO_ROOT_MARGIN = "200px";
const PREVIEW_CHECK_INTERVAL_MS = 1000;
const REGISTRY_REFRESH_DEBOUNCE_MS = 250;
const SPOTLIGHT_FLASH_MS = 3000;

function previewRefreshIntervalMs(deviceCount) {
  const count = Number(deviceCount) || 0;
  if (count >= PREVIEW_LARGE_FLEET_MIN) return PREVIEW_REFRESH_LARGE_MS;
  if (count >= PREVIEW_MEDIUM_FLEET_MIN) return PREVIEW_REFRESH_MEDIUM_MS;
  return PREVIEW_REFRESH_MS;
}

function previewStaggerOffsetMs(entityId, intervalMs = PREVIEW_REFRESH_MS) {
  const text = String(entityId || "");
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619) >>> 0;
  }
  const mod = intervalMs > 0 ? intervalMs : PREVIEW_REFRESH_MS;
  return hash % mod;
}

function deviceKey(dev) {
  return dev.id || dev.name;
}

function isEntityPictureOnlyChange(prevSt, nextSt) {
  if (!prevSt || !nextSt) return false;
  if (prevSt.state !== nextSt.state) return false;
  const prevAttrs = prevSt.attributes;
  const nextAttrs = nextSt.attributes;
  if (!prevAttrs || !nextAttrs) return false;
  if (prevAttrs.entity_picture === nextAttrs.entity_picture) return false;
  const keys = new Set([
    ...Object.keys(prevAttrs),
    ...Object.keys(nextAttrs),
  ]);
  for (const key of keys) {
    if (key === "entity_picture" || key === "access_token") continue;
    if (prevAttrs[key] !== nextAttrs[key]) return false;
  }
  return true;
}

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

// Sensor entities rendered inside each device's collapsed Details pane.
const DETAIL_FIELDS = [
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

const DETAIL_KEYS = new Set(DETAIL_FIELDS.map(([key]) => key));

const ALL_CARD_SECTIONS = [
  "header",
  "identify",
  "preview",
  "image",
  "night",
  "motion",
  "ptz",
  "details",
];

const PANE_ORDER = ["image", "night", "motion", "ptz", "details"];

const PANE_TITLES = {
  image: "Image",
  night: "Night and light",
  motion: "Motion",
  ptz: "PTZ",
};

const PANE_SECTION_BY_KEY = new Map([
  ["brightness", "image"],
  ["contrast", "image"],
  ["saturation", "image"],
  ["reset_image_settings", "image"],
  ["anti_flicker", "image"],
  ["flip_mode", "image"],
  ["osd", "image"],
  ["clock_time_format", "image"],
  ["clock_date_format", "image"],
  ["day_night_mode", "night"],
  ["night_mode", "night"],
  ["ir_light_brightness", "night"],
  ["spotlight", "night"],
  ["hide_led", "night"],
  ["local_motion", "motion"],
  ["last_motion", "motion"],
  ["humanoid_sensitivity", "motion"],
  ["humanoid_frame", "motion"],
  ["tracking", "motion"],
  ["motion_arm", "motion"],
  ["motion_alerts", "motion"],
  ["motion_hold_seconds", "motion"],
  ["ptz_up", "ptz"],
  ["ptz_down", "ptz"],
  ["ptz_left", "ptz"],
  ["ptz_right", "ptz"],
  ["ptz_stop", "ptz"],
  ["preset1", "ptz"],
  ["preset2", "ptz"],
  ["preset3", "ptz"],
  ["preset4", "ptz"],
  ["preset5", "ptz"],
  ["preset_set1", "ptz"],
  ["preset_set2", "ptz"],
  ["preset_set3", "ptz"],
  ["preset_set4", "ptz"],
  ["preset_set5", "ptz"],
  ["patrol_horizontal", "ptz"],
  ["patrol_vertical", "ptz"],
  ["center", "ptz"],
  ["default_preset", "ptz"],
  ...DETAIL_FIELDS.map(([key]) => [key, "details"]),
]);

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

function syncChildList(parent, desired) {
  const clean = desired.filter(Boolean);
  const existing = Array.from(parent.children || []);
  if (
    existing.length === clean.length &&
    existing.every((ch, idx) => ch === clean[idx])
  ) {
    return;
  }
  if (
    typeof parent.insertBefore !== "function" ||
    typeof parent.removeChild !== "function"
  ) {
    parent.replaceChildren(...clean);
    return;
  }
  const desiredSet = new Set(clean);
  for (const ch of existing) {
    if (!desiredSet.has(ch)) {
      parent.removeChild(ch);
    }
  }
  for (let i = 0; i < clean.length; i += 1) {
    const want = clean[i];
    const current = (parent.children || [])[i] || null;
    if (current !== want) {
      parent.insertBefore(want, current);
    }
  }
}

function setBoolAttr(el, name, enabled) {
  if (enabled) {
    el.setAttribute(name, "");
    el[name] = true;
  } else {
    if (typeof el.removeAttribute === "function") {
      el.removeAttribute(name);
    }
    el[name] = false;
  }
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
    width: 100%;
    aspect-ratio: 16 / 9;
    max-height: 360px;
    overflow: hidden;
    background: #000;
    border-bottom: 1px solid var(--divider-color, #e0e0e0);
  }
  .preview-img {
    width: 100%;
    height: 100%;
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
  .identify-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 10px 12px;
    border-bottom: 1px solid var(--divider-color, #e0e0e0);
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.04));
  }
  .rename-group {
    display: flex;
    flex: 1 1 220px;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  .rename-input {
    flex: 1 1 120px;
    min-width: 0;
    min-height: 38px;
    padding: 6px 10px;
    border-radius: 8px;
    border: 1px solid var(--divider-color, #bdbdbd);
    background: var(--card-background-color, #fff);
    color: var(--primary-text-color, #212121);
    font-size: 0.9rem;
  }
  .rename-error {
    color: var(--error-color, #db4437);
    font-size: 0.8rem;
  }
  button.flash-btn.flashing {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
    border-color: var(--primary-color, #03a9f4);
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
    this._draggingDeviceKey = null;
    this._activePtz = null;
    this._pendingRender = false;
    this._hasRendered = false;
    this._openDetails = new Set();
    this._registryLoaded = false;
    this._container = null;
    this._previewTsByEntity = new Map();
    this._previewLastBasisByEntity = new Map();
    this._detailsKeyByEntity = new Map();
    this._entityTargets = new Map();
    this._cardSlots = new Map();
    this._renderedStructure = null;
    this._dirtySectionsByDevice = new Map();
    this._visiblePreviews = new Set();
    this._observedPreviewImgs = new Map();
    this._previewObserver = null;
    this._previewTimer = null;
    this._flashTimers = new Map();
    this._flashingEntities = new Set();
    this._savingDeviceIds = new Set();
    this._renameErrors = new Map();
    this._renameDrafts = new Map();
    this._blurFlushTimer = null;
    this._isConnected = false;
    this._registryConnection = null;
    this._registrySubGen = 0;
    this._registryUnsubs = [];
    this._registryRetryTimers = new Set();
    this._registryRefreshTimer = null;
    this._pendingRegistryReload = false;
    this._onWindowRelease = () => this._handleWindowRelease();
  }

  set narrow(value) {
    this._narrow = Boolean(value);
  }

  _isSelectFocused() {
    const active = this.shadowRoot && this.shadowRoot.activeElement;
    return Boolean(active && active.tagName === "SELECT");
  }

  _isRenameInputFocused() {
    const active = this.shadowRoot && this.shadowRoot.activeElement;
    return Boolean(
      active &&
        active.tagName === "INPUT" &&
        active.classList &&
        active.classList.contains("rename-input")
    );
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

  _activeElementDeviceKey(el) {
    if (!el) return null;
    if (typeof el.getAttribute === "function") {
      const direct = el.getAttribute("data-device-key");
      if (direct) return direct;
    }
    if (typeof el.closest === "function") {
      const card = el.closest("article.camera-block");
      if (card && typeof card.getAttribute === "function") {
        return card.getAttribute("data-device-key");
      }
    }
    let cur = el.parentNode;
    while (cur) {
      if (typeof cur.getAttribute === "function") {
        const k = cur.getAttribute("data-device-key");
        if (k) return k;
      }
      cur = cur.parentNode;
    }
    return null;
  }

  _deferredDeviceKeys() {
    const keys = new Set();
    let global = false;
    if (this._dragging) {
      if (this._draggingDeviceKey) keys.add(this._draggingDeviceKey);
      else global = true;
    }
    if (this._activePtz !== null) {
      if (this._activePtz.deviceKey) keys.add(this._activePtz.deviceKey);
      else global = true;
    }
    if (this._isSelectFocused() || this._isRenameInputFocused()) {
      const k = this._activeElementDeviceKey(
        this.shadowRoot && this.shadowRoot.activeElement
      );
      if (k) keys.add(k);
      else global = true;
    }
    return { global, keys };
  }

  _isRenderDeferred() {
    return Boolean(
      this._dragging ||
        this._activePtz !== null ||
        this._isSelectFocused() ||
        this._isRenameInputFocused()
    );
  }

  _markDeviceDirty(devKey, sections = ALL_CARD_SECTIONS) {
    if (!devKey) return;
    let set = this._dirtySectionsByDevice.get(devKey);
    if (!set) {
      set = new Set();
      this._dirtySectionsByDevice.set(devKey, set);
    }
    for (const sec of sections) set.add(sec);
  }

  _markAllDirty(sections = ALL_CARD_SECTIONS) {
    for (const dev of this._devices) {
      this._markDeviceDirty(deviceKey(dev), sections);
    }
  }

  _markEntityDirty(entityId, extraSection = null) {
    const targets = this._entityTargets.get(entityId);
    if (!targets || !targets.length) return;
    for (const { devKey, section } of targets) {
      this._markDeviceDirty(
        devKey,
        extraSection ? [section, extraSection] : [section]
      );
    }
  }

  _recordEntityDirty(dirtyByDevice, entityId) {
    const targets = this._entityTargets.get(entityId);
    if (!targets) return;
    for (const { devKey, section } of targets) {
      let set = dirtyByDevice.get(devKey);
      if (!set) {
        set = new Set();
        dirtyByDevice.set(devKey, set);
      }
      set.add(section);
    }
  }

  _mergeDirtySections(dirtyByDevice) {
    for (const [devKey, sections] of dirtyByDevice.entries()) {
      this._markDeviceDirty(devKey, sections);
    }
  }

  _requestRender() {
    if (this._shouldStructuralRebuild()) {
      if (this._isRenderDeferred()) {
        this._pendingRender = true;
      } else {
        this._render();
      }
      return;
    }
    const { global, keys: deferredKeys } = this._deferredDeviceKeys();
    if (global) {
      this._pendingRender = true;
      return;
    }
    if (deferredKeys.size === 0) {
      this._render();
      return;
    }
    let hasReadyDirty = false;
    let hasDeferredDirty = false;
    for (const devKey of this._dirtySectionsByDevice.keys()) {
      if (deferredKeys.has(devKey)) {
        hasDeferredDirty = true;
      } else {
        hasReadyDirty = true;
      }
    }
    if (hasDeferredDirty) {
      this._pendingRender = true;
    }
    if (hasReadyDirty) {
      this._render({ skipDeviceKeys: deferredKeys });
    }
  }

  _isClosedDetailsEntity(entityId) {
    const detailsKey = this._detailsKeyByEntity.get(entityId);
    return Boolean(detailsKey && !this._openDetails.has(detailsKey));
  }

  _previewRefreshIntervalMs() {
    return previewRefreshIntervalMs(this._devices.length);
  }

  _previewDueAt(entityId) {
    const entry = this._previewLastBasisByEntity.get(entityId);
    if (!entry) return 0;
    const intervalMs = this._previewRefreshIntervalMs();
    const offset = entry.stagger ? previewStaggerOffsetMs(entityId, intervalMs) : 0;
    return entry.basis + intervalMs + offset;
  }

  _ensurePreviewEntry(entityId, now) {
    if (!this._previewTsByEntity.has(entityId)) {
      this._previewTsByEntity.set(entityId, now);
    }
    if (!this._previewLastBasisByEntity.has(entityId)) {
      this._previewLastBasisByEntity.set(entityId, { basis: now, stagger: true });
    }
    return this._previewTsByEntity.get(entityId);
  }

  _bumpPreviewTimestamp(entityId, now, stagger = false) {
    this._previewTsByEntity.set(entityId, now);
    this._previewLastBasisByEntity.set(entityId, { basis: now, stagger });
    return now;
  }

  _assignInitialPreviewSrc(img, entityId) {
    if (!img || typeof img.getAttribute !== "function") return;
    if (img.getAttribute("src")) return;
    if (typeof document !== "undefined" && document.hidden) return;
    const baseSrc = img.getAttribute("data-base-src");
    if (!isSafeImageUrl(baseSrc)) return;
    const now = Date.now();
    const ts =
      !this._previewLastBasisByEntity.has(entityId) || now >= this._previewDueAt(entityId)
        ? this._bumpPreviewTimestamp(entityId, now, true)
        : this._ensurePreviewEntry(entityId, now);
    img.setAttribute("src", cacheBustedUrl(baseSrc, ts));
  }

  _isPreviewVisible(entityId) {
    if (typeof IntersectionObserver !== "function") return true;
    if (!this._previewObserver) return false;
    return this._visiblePreviews.has(entityId);
  }

  _ensurePreviewObserver() {
    if (typeof IntersectionObserver !== "function") {
      this._previewObserver = null;
      return null;
    }
    if (!this._previewObserver) {
      this._previewObserver = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            const target = entry.target;
            const eid =
              target && typeof target.getAttribute === "function"
                ? target.getAttribute("data-entity-id")
                : null;
            if (!eid) continue;
            if (entry.isIntersecting) {
              this._visiblePreviews.add(eid);
              this._assignInitialPreviewSrc(target, eid);
            } else {
              this._visiblePreviews.delete(eid);
            }
          }
        },
        { rootMargin: PREVIEW_IO_ROOT_MARGIN }
      );
    }
    return this._previewObserver;
  }

  _observePreviewImg(entityId, img) {
    if (!entityId || !img) return;
    const obs = this._ensurePreviewObserver();
    if (!obs) return;
    const prevImg = this._observedPreviewImgs.get(entityId);
    if (prevImg === img) return;
    if (prevImg && typeof obs.unobserve === "function") {
      obs.unobserve(prevImg);
    }
    if (typeof obs.observe === "function") {
      obs.observe(img);
    }
    this._observedPreviewImgs.set(entityId, img);
  }

  _unobservePreviewImg(entityId, img) {
    if (entityId) {
      this._visiblePreviews.delete(entityId);
      if (this._observedPreviewImgs.get(entityId) === img) {
        this._observedPreviewImgs.delete(entityId);
      }
    }
    if (!this._previewObserver) return;
    if (img && typeof this._previewObserver.unobserve === "function") {
      this._previewObserver.unobserve(img);
      if (
        this._observedPreviewImgs.size === 0 &&
        typeof this._previewObserver.disconnect === "function"
      ) {
        this._previewObserver.disconnect();
      }
    } else {
      this._syncPreviewObservers();
    }
  }

  _syncPreviewObservers() {
    if (!this.shadowRoot) return;
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    if (typeof IntersectionObserver !== "function") {
      this._previewObserver = null;
      this._observedPreviewImgs.clear();
      return;
    }
    if (!imgs.length) {
      if (this._previewObserver && typeof this._previewObserver.disconnect === "function") {
        this._previewObserver.disconnect();
      }
      this._visiblePreviews.clear();
      this._observedPreviewImgs.clear();
      return;
    }
    const obs = this._ensurePreviewObserver();
    if (obs && typeof obs.disconnect === "function") {
      obs.disconnect();
    }
    this._observedPreviewImgs.clear();
    const activeIds = new Set();
    for (const img of imgs) {
      const eid = img.getAttribute("data-entity-id");
      if (eid) {
        activeIds.add(eid);
        this._observedPreviewImgs.set(eid, img);
      }
      if (obs && typeof obs.observe === "function") {
        obs.observe(img);
      }
    }
    for (const eid of Array.from(this._visiblePreviews)) {
      if (!activeIds.has(eid)) this._visiblePreviews.delete(eid);
    }
  }

  _findPreviewImg(entityId) {
    for (const slot of this._cardSlots.values()) {
      if (slot.previewImg && slot.previewEntityId === entityId) {
        return slot.previewImg;
      }
    }
    if (!this.shadowRoot) return null;
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    for (const img of imgs) {
      if (img.getAttribute("data-entity-id") === entityId) return img;
    }
    return null;
  }

  _updatePreviewImgInPlace(entityId, freshPic, now) {
    if (!this.shadowRoot || !isSafeImageUrl(freshPic)) return false;
    const hidden = typeof document !== "undefined" && Boolean(document.hidden);
    const img = this._findPreviewImg(entityId);
    if (!img) return false;
    img.setAttribute("data-base-src", freshPic);
    if (!hidden && this._isPreviewVisible(entityId)) {
      const ts = this._bumpPreviewTimestamp(entityId, now, true);
      img.setAttribute("src", cacheBustedUrl(freshPic, ts));
    }
    return true;
  }

  // Home Assistant reassigns `panel.hass` whenever any entity state updates.
  // Re-render only when one of this panel's tracked camera entities changes,
  // and defer while dragging a slider, holding PTZ, or choosing from a select.
  set hass(hass) {
    const prev = this._hass;
    this._hass = hass;
    if (this._isConnected) {
      this._ensureRegistrySubscriptions();
    }
    if (!this._registryLoaded && hass && !this._loading) {
      this._loadRegistries();
    } else if (
      this._registryLoaded &&
      prev &&
      hass &&
      this._hasExternalRegistryChange(prev, hass)
    ) {
      this._scheduleRegistryRefresh();
    }
    const adminChanged = Boolean(
      prev &&
        hass &&
        Boolean(!prev.user || prev.user.is_admin !== false) !==
          Boolean(!hass.user || hass.user.is_admin !== false)
    );
    if (
      !prev ||
      adminChanged ||
      this._trackedStatesChanged(prev.states, hass ? hass.states : null)
    ) {
      const now = Date.now();
      const hidden = typeof document !== "undefined" && Boolean(document.hidden);
      const prevStates = prev && prev.states;
      const nextStates = hass && hass.states;
      let canPatchInPlace = Boolean(
        !adminChanged && this._hasRendered && this._registryLoaded && prevStates && nextStates
      );
      let onlyClosedDetails = Boolean(
        !adminChanged && this._hasRendered && this._registryLoaded && prevStates && nextStates
      );
      const changedPicEntities = [];
      const dirtyByDevice = new Map();
      let needsFullDirty = Boolean(
        !this._hasRendered || !this._registryLoaded || !prevStates || !nextStates
      );
      if (adminChanged) {
        for (const dev of this._devices) {
          const dk = deviceKey(dev);
          let set = dirtyByDevice.get(dk);
          if (!set) {
            set = new Set();
            dirtyByDevice.set(dk, set);
          }
          set.add("identify");
        }
      }
      if (prevStates && nextStates) {
        const cameraIds = new Set(
          this._devices.map((d) => d.cameraEntityId).filter(Boolean)
        );
        const changedIds = [];
        for (const eid of this._trackedEntityIds) {
          if (prevStates[eid] !== nextStates[eid]) changedIds.push(eid);
        }
        if (!changedIds.length && !adminChanged) {
          canPatchInPlace = false;
          onlyClosedDetails = false;
          needsFullDirty = true;
        }
        for (const eid of changedIds) {
          const isCam = cameraIds.has(eid);
          const picOnly =
            isCam && isEntityPictureOnlyChange(prevStates[eid], nextStates[eid]);
          const isClosedDetail =
            !isCam &&
            Boolean(prevStates[eid] && nextStates[eid]) &&
            this._isClosedDetailsEntity(eid);
          if (picOnly) {
            onlyClosedDetails = false;
            const pic =
              nextStates[eid] && nextStates[eid].attributes
                ? nextStates[eid].attributes.entity_picture
                : null;
            changedPicEntities.push([eid, pic]);
            this._recordEntityDirty(dirtyByDevice, eid);
          } else if (isClosedDetail) {
            canPatchInPlace = false;
            this._recordEntityDirty(dirtyByDevice, eid);
          } else {
            canPatchInPlace = false;
            onlyClosedDetails = false;
            if (isCam && !hidden && this._isPreviewVisible(eid)) {
              this._bumpPreviewTimestamp(eid, now);
            }
            this._recordEntityDirty(dirtyByDevice, eid);
          }
        }
      } else {
        canPatchInPlace = false;
        onlyClosedDetails = false;
        needsFullDirty = true;
      }

      this._lastStatesRef = nextStates || null;
      if (onlyClosedDetails) {
        return;
      }
      if (canPatchInPlace && changedPicEntities.length > 0) {
        let allPatched = true;
        for (const [eid, pic] of changedPicEntities) {
          if (!this._updatePreviewImgInPlace(eid, pic, now)) {
            if (!hidden && this._isPreviewVisible(eid) && isSafeImageUrl(pic)) {
              this._bumpPreviewTimestamp(eid, now);
            }
            allPatched = false;
          }
        }
        if (allPatched) {
          return;
        }
      } else if (changedPicEntities.length > 0) {
        for (const [eid, pic] of changedPicEntities) {
          if (!hidden && this._isPreviewVisible(eid) && isSafeImageUrl(pic)) {
            this._bumpPreviewTimestamp(eid, now);
          }
        }
      }

      if (needsFullDirty) {
        this._markAllDirty();
      } else {
        this._mergeDirtySections(dirtyByDevice);
      }
      this._requestRender();
    }
  }

  get hass() {
    return this._hass;
  }

  connectedCallback() {
    this._isConnected = true;
    this._ensureRegistrySubscriptions();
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
    if (
      this._renderedStructure &&
      this._renderedStructure.mode === "cards" &&
      !this._previewObserver &&
      typeof IntersectionObserver === "function"
    ) {
      this._syncPreviewObservers();
    }
    if (this._previewTimer !== null) {
      window.clearInterval(this._previewTimer);
    }
    this._previewTimer = window.setInterval(
      () => this._refreshPreviewImages(),
      PREVIEW_CHECK_INTERVAL_MS
    );
  }

  disconnectedCallback() {
    this._isConnected = false;
    this._teardownRegistrySubscriptions();
    if (this._previewTimer !== null) {
      window.clearInterval(this._previewTimer);
      this._previewTimer = null;
    }
    if (this._previewObserver && typeof this._previewObserver.disconnect === "function") {
      this._previewObserver.disconnect();
    }
    this._previewObserver = null;
    this._visiblePreviews.clear();
    this._observedPreviewImgs.clear();
    if (this._blurFlushTimer !== null) {
      window.clearTimeout(this._blurFlushTimer);
      this._blurFlushTimer = null;
    }
    for (const [entityId, entry] of this._flashTimers.entries()) {
      window.clearTimeout(entry.timerId);
      this._restoreSpotlightState(entityId, entry.wasOn, entry.priorBrightness);
    }
    this._flashTimers.clear();
    this._flashingEntities.clear();
    window.removeEventListener("pointerup", this._onWindowRelease);
    window.removeEventListener("pointercancel", this._onWindowRelease);
    window.removeEventListener("blur", this._onWindowRelease);
    this._stopActivePtz(false);
    this._dragging = false;
    this._draggingDeviceKey = null;
  }

  _refreshPreviewImages(nowOverride) {
    if (!this.shadowRoot) return;
    if (typeof document !== "undefined" && document.hidden) return;
    let imgs = [];
    if (this._cardSlots.size > 0) {
      for (const slot of this._cardSlots.values()) {
        if (slot.previewImg) imgs.push(slot.previewImg);
      }
    } else {
      imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    }
    if (!imgs.length) return;
    const now = typeof nowOverride === "number" ? nowOverride : Date.now();
    for (const img of imgs) {
      const entityId = img.getAttribute("data-entity-id");
      if (!entityId) continue;
      if (!this._isPreviewVisible(entityId)) continue;
      this._ensurePreviewEntry(entityId, now);
      const dueAt = this._previewDueAt(entityId);
      const hasSrc = Boolean(img.getAttribute("src"));
      if (hasSrc && now < dueAt) continue;
      const st = this._stateObj(entityId);
      const freshPic =
        st && typeof st.attributes.entity_picture === "string"
          ? st.attributes.entity_picture
          : null;
      const baseSrc = isSafeImageUrl(freshPic)
        ? freshPic
        : img.getAttribute("data-base-src");
      if (isSafeImageUrl(baseSrc)) {
        const ts =
          hasSrc || now >= dueAt
            ? this._bumpPreviewTimestamp(entityId, now, !hasSrc)
            : this._ensurePreviewEntry(entityId, now);
        if (freshPic && freshPic === baseSrc) {
          img.setAttribute("data-base-src", baseSrc);
        }
        img.setAttribute("src", cacheBustedUrl(baseSrc, ts));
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
    const detailsKeyByEntity = new Map();
    const entityTargets = new Map();
    const addTarget = (eid, devKey, section) => {
      if (!eid || !devKey || !section) return;
      let list = entityTargets.get(eid);
      if (!list) {
        list = [];
        entityTargets.set(eid, list);
      }
      if (!list.some((t) => t.devKey === devKey && t.section === section)) {
        list.push({ devKey, section });
      }
    };
    for (const dev of this._devices) {
      const devKey = deviceKey(dev);
      const detailsIdKey = `${devKey}:details`;
      if (dev.cameraEntityId) {
        ids.add(dev.cameraEntityId);
        addTarget(dev.cameraEntityId, devKey, "preview");
      }
      for (const [key, eid] of Object.entries(dev.byKey)) {
        if (!eid) continue;
        ids.add(eid);
        const section = PANE_SECTION_BY_KEY.get(key);
        if (section) addTarget(eid, devKey, section);
        if (key === "spotlight") addTarget(eid, devKey, "identify");
        if (DETAIL_KEYS.has(key)) {
          detailsKeyByEntity.set(eid, detailsIdKey);
        }
      }
    }
    this._trackedEntityIds = Array.from(ids);
    this._detailsKeyByEntity = detailsKeyByEntity;
    this._entityTargets = entityTargets;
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

  _deviceSnapshotMap(devices) {
    const map = new Map();
    for (const dev of devices || []) {
      const dk = deviceKey(dev);
      const keys = Object.keys(dev.byKey || {})
        .sort()
        .map((k) => `${k}=${dev.byKey[k]}`)
        .join(",");
      map.set(dk, {
        id: dev.id || null,
        name: dev.name || "",
        cameraEntityId: dev.cameraEntityId || null,
        anyEntityId: dev.anyEntityId || null,
        keysSig: keys,
      });
    }
    return map;
  }

  _hasExternalRegistryChange(prev, next) {
    if (!prev || !next) return false;
    if (prev.devices !== next.devices && next.devices && typeof next.devices === "object") {
      for (const dev of this._devices) {
        if (!dev.id) continue;
        const pDev = prev.devices && prev.devices[dev.id];
        const nDev = next.devices[dev.id];
        if (!nDev) {
          if (pDev) return true;
          continue;
        }
        const pName = pDev ? pDev.name_by_user || pDev.name || "" : null;
        const nName = nDev.name_by_user || nDev.name || "";
        if (pName !== null && pName !== nName) return true;
        if (pDev && pDev.disabled_by !== nDev.disabled_by) return true;
      }
    }
    if (prev.entities !== next.entities && next.entities && typeof next.entities === "object") {
      const tracked = new Set(this._trackedEntityIds);
      const prevEnts = prev.entities && typeof prev.entities === "object" ? prev.entities : {};
      for (const eid of tracked) {
        const pEnt = prevEnts[eid];
        const nEnt = next.entities[eid];
        if (!nEnt && pEnt) return true;
        if (
          pEnt &&
          nEnt &&
          (pEnt.device_id !== nEnt.device_id ||
            pEnt.disabled_by !== nEnt.disabled_by ||
            pEnt.unique_id !== nEnt.unique_id ||
            pEnt.translation_key !== nEnt.translation_key)
        ) {
          return true;
        }
      }
      for (const [eid, nEnt] of Object.entries(next.entities)) {
        if (!nEnt || nEnt.platform !== DOMAIN) continue;
        if (!tracked.has(eid) && !prevEnts[eid]) return true;
      }
    }
    return false;
  }

  _handleRegistryEvent(eventType, event) {
    if (!this._isConnected) return;
    const data = event && event.data ? event.data : null;
    if (this._registryLoaded && data) {
      if (eventType === "device_registry_updated") {
        if (
          data.action === "update" &&
          data.device_id &&
          !this._devices.some((d) => d.id === data.device_id)
        ) {
          return;
        }
      } else if (eventType === "entity_registry_updated") {
        const tracked = new Set(this._trackedEntityIds);
        const eid = data.entity_id;
        const oldEid = data.old_entity_id;
        const entMeta =
          eid && this._hass && this._hass.entities ? this._hass.entities[eid] : null;
        if (data.action === "update") {
          if (
            !tracked.has(eid) &&
            !tracked.has(oldEid) &&
            (!entMeta || entMeta.platform !== DOMAIN)
          ) {
            return;
          }
        } else if (
          data.action === "create" &&
          entMeta &&
          entMeta.platform !== DOMAIN &&
          !tracked.has(eid)
        ) {
          return;
        }
      }
    }
    this._scheduleRegistryRefresh();
  }

  _scheduleRegistryRefresh() {
    if (!this._isConnected) return;
    if (this._registryRefreshTimer !== null) {
      window.clearTimeout(this._registryRefreshTimer);
    }
    this._registryRefreshTimer = window.setTimeout(() => {
      this._registryRefreshTimer = null;
      if (!this._isConnected || !this._hass) return;
      this._loadRegistries({ forceDirty: false });
    }, REGISTRY_REFRESH_DEBOUNCE_MS);
  }

  _ensureRegistrySubscriptions() {
    const conn = this._hass && this._hass.connection ? this._hass.connection : null;
    if (!conn || typeof conn.subscribeEvents !== "function") {
      if (this._registryConnection !== null) {
        this._teardownRegistrySubscriptions();
      }
      return;
    }
    if (this._registryConnection === conn) return;
    this._teardownRegistrySubscriptions();
    this._registryConnection = conn;
    const subGen = ++this._registrySubGen;
    const subscribe = (eventType, retry) => {
      const rejected = () => {
        if (!retry || !this._isConnected || subGen !== this._registrySubGen) return;
        const timer = window.setTimeout(() => {
          this._registryRetryTimers.delete(timer);
          if (this._isConnected && subGen === this._registrySubGen) subscribe(eventType, false);
        }, 1000);
        this._registryRetryTimers.add(timer);
      };
      let sub;
      try {
        sub = conn.subscribeEvents(
          (ev) => this._handleRegistryEvent(eventType, ev),
          eventType
        );
      } catch (_err) {
        rejected();
        return;
      }
      if (typeof sub === "function") {
        this._registryUnsubs.push(sub);
      } else if (sub && typeof sub.then === "function") {
        sub.then(
          (unsub) => {
            if (typeof unsub !== "function") return;
            if (!this._isConnected || this._registrySubGen !== subGen) {
              try {
                unsub();
              } catch (_err) {
                // Ignore disconnect errors during stale unsubscribe.
              }
            } else {
              this._registryUnsubs.push(unsub);
            }
          },
          rejected
        );
      }
    };
    subscribe("device_registry_updated", true);
    subscribe("entity_registry_updated", true);
  }

  _teardownRegistrySubscriptions() {
    for (const timer of this._registryRetryTimers) window.clearTimeout(timer);
    this._registryRetryTimers.clear();
    this._registrySubGen += 1;
    this._registryConnection = null;
    this._pendingRegistryReload = false;
    if (this._registryRefreshTimer !== null) {
      window.clearTimeout(this._registryRefreshTimer);
      this._registryRefreshTimer = null;
    }
    const unsubs = this._registryUnsubs.splice(0, this._registryUnsubs.length);
    for (const unsub of unsubs) {
      try {
        unsub();
      } catch (_err) {
        // Ignore errors when connection is already closed.
      }
    }
  }

  async _loadRegistries({ forceDirty = true } = {}) {
    const hass = this._hass;
    if (!hass) return;
    if (this._loading) {
      this._pendingRegistryReload = true;
      return;
    }
    const generation = this._registrySubGen;
    const wasLoaded = this._registryLoaded;
    const prevOrder = this._devices.map((d) => deviceKey(d));
    const prevSnap = this._deviceSnapshotMap(this._devices);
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
      if (generation !== this._registrySubGen) return;
      const devMap = new Map(devices.map((d) => [d.id, d]));
      this._devices = this._groupRegistryEntries(devMap, entities);
      this._updateTrackedEntityIds();
      this._registryLoaded = true;
    } catch (_err) {
      if (generation !== this._registrySubGen) return;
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
      if (generation !== this._registrySubGen) {
        if (this._isConnected && this._hass) this._scheduleRegistryRefresh();
        return;
      }
      const shouldReload = this._pendingRegistryReload;
      this._pendingRegistryReload = false;
      if (forceDirty || !wasLoaded) {
        this._markAllDirty();
        this._render();
      } else {
        const nextOrder = this._devices.map((d) => deviceKey(d));
        const nextSnap = this._deviceSnapshotMap(this._devices);
        const orderChanged =
          prevOrder.length !== nextOrder.length ||
          prevOrder.some((dk, idx) => dk !== nextOrder[idx]);
        if (orderChanged) {
          this._markAllDirty();
          this._render();
        } else {
          let anyChanged = false;
          for (const dk of nextOrder) {
            const p = prevSnap.get(dk);
            const n = nextSnap.get(dk);
            if (!p || !n || p.keysSig !== n.keysSig || p.cameraEntityId !== n.cameraEntityId || p.anyEntityId !== n.anyEntityId) {
              this._markDeviceDirty(dk);
              anyChanged = true;
            } else if (p.name !== n.name) {
              this._markDeviceDirty(dk, ["header", "identify", "preview"]);
              anyChanged = true;
            }
          }
          if (anyChanged) {
            this._render();
          }
        }
      }
      if (shouldReload && this._isConnected && this._hass) {
        this._scheduleRegistryRefresh();
      }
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

  _restoreSpotlightState(entityId, wasOn, priorBrightness) {
    if (wasOn) {
      const payload = { entity_id: entityId };
      if (priorBrightness !== null && priorBrightness !== undefined) {
        payload.brightness = priorBrightness;
      }
      this._callService("light", "turn_on", payload);
    } else {
      this._callService("light", "turn_off", { entity_id: entityId });
    }
  }

  _flashSpotlight(entityId) {
    const st = this._stateObj(entityId);
    if (!st || st.state === "unavailable") return;
    if (this._flashingEntities.has(entityId)) return;
    const wasOn = st.state === "on";
    const rawBri =
      wasOn && st.attributes && st.attributes.brightness !== null && st.attributes.brightness !== undefined
        ? Number(st.attributes.brightness)
        : NaN;
    const priorBrightness = Number.isFinite(rawBri) ? rawBri : null;
    this._flashingEntities.add(entityId);
    this._callService("light", wasOn ? "turn_off" : "turn_on", {
      entity_id: entityId,
    });
    this._markEntityDirty(entityId, "identify");
    this._render();
    const timerId = window.setTimeout(() => {
      this._flashTimers.delete(entityId);
      this._flashingEntities.delete(entityId);
      this._restoreSpotlightState(entityId, wasOn, priorBrightness);
      this._markEntityDirty(entityId, "identify");
      this._pendingRender = true;
      this._flushPendingRender();
    }, SPOTLIGHT_FLASH_MS);
    this._flashTimers.set(entityId, { timerId, wasOn, priorBrightness });
  }

  async _saveDeviceName(deviceId, rawName) {
    if (!deviceId || !this._hass || typeof this._hass.callWS !== "function") return;
    const trimmed = String(rawName || "").trim();
    if (!trimmed) {
      this._renameErrors.set(deviceId, "Enter a camera name.");
      this._markDeviceDirty(deviceId, ["identify"]);
      this._render();
      return;
    }
    const dev = this._devices.find((d) => d.id === deviceId);
    if (dev && dev.name === trimmed) {
      this._renameDrafts.delete(deviceId);
      if (this._renameErrors.delete(deviceId)) {
        this._markDeviceDirty(deviceId, ["identify"]);
        this._render();
      }
      return;
    }
    if (this._savingDeviceIds.has(deviceId)) return;
    this._savingDeviceIds.add(deviceId);
    this._renameErrors.delete(deviceId);
    this._markDeviceDirty(deviceId, ["identify"]);
    this._render();
    try {
      await this._hass.callWS({
        type: "config/device_registry/update",
        device_id: deviceId,
        name_by_user: trimmed,
      });
      this._savingDeviceIds.delete(deviceId);
      this._renameDrafts.delete(deviceId);
      if (dev) dev.name = trimmed;
      if (this._loading) {
        this._markDeviceDirty(deviceId, ["header", "identify", "preview"]);
        this._render();
      } else {
        await this._loadRegistries();
      }
    } catch (err) {
      // eslint-disable-next-line no-console
      console.warn("okam-local-panel: config/device_registry/update failed", err);
      this._savingDeviceIds.delete(deviceId);
      const isUnauthorized = Boolean(
        err && (err.code === "unauthorized" || err.code === "forbidden")
      );
      this._renameErrors.set(
        deviceId,
        isUnauthorized
          ? "Admin permission required to rename cameras."
          : "Could not rename camera."
      );
      this._markDeviceDirty(deviceId, ["identify"]);
      this._render();
    }
  }

  _stateObj(entityId) {
    return entityId && this._hass && this._hass.states
      ? this._hass.states[entityId]
      : null;
  }

  _renderNumberRow(entityId, label, unit, devKey = null) {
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
        if (!unavailable) {
          this._dragging = true;
          this._draggingDeviceKey = devKey || null;
        }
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

  _renderSelectRow(entityId, label, devKey = null) {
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
        "data-device-key": devKey || undefined,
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

  _renderSpotlight(entityId, devKey = null) {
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
              if (!unavailable) {
                this._dragging = true;
                this._draggingDeviceKey = devKey || null;
              }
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

  async _stopActivePtz(flush = true, stopButton = null) {
    const hold = this._activePtz;
    if (!hold && !stopButton) return;
    if (hold?.stopping && !stopButton) return;
    if (hold) hold.stopping = true;
    try {
      const result = stopButton
        ? this._hass.callService("button", "press", { entity_id: stopButton })
        : this._hass.callService(DOMAIN, "ptz_stop", {
            entity_id: hold.entityId,
            direction: hold.direction,
          });
      if (result?.then) await result;
      if (this._activePtz === hold) this._activePtz = null;
      this._stopWarning?.remove();
      this._stopWarning = null;
      if (flush) this._flushPendingRender();
    } catch (_err) {
      if (this._activePtz !== hold) return;
      if (hold) hold.stopping = false;
      this._stopWarning?.remove();
      this._stopWarning = h(
        "div", { role: "alert", className: "topbar",
          style: "position:fixed;bottom:1rem;left:1rem;right:1rem;z-index:10" },
        "Camera stop unconfirmed. Check the camera and retry. ",
        h("button", { className: "ctrl-btn", onClick: () =>
          this._stopActivePtz(true, stopButton) }, "Retry Stop")
      );
      this.shadowRoot.append(this._stopWarning);
    }
  }

  _renderPtzButton(targetEntityId, fallbackButtonId, direction, label, devKey = null) {
    const st = this._stateObj(fallbackButtonId);
    const unavailable = Boolean(st && st.state === "unavailable");
    const start = (ev) => {
      if (unavailable) return;
      ev.preventDefault();
      if (targetEntityId) {
        if (this._activePtz) {
          this._stopActivePtz();
          return;
        }
        if (typeof ev.currentTarget.setPointerCapture === "function") {
          try {
            ev.currentTarget.setPointerCapture(ev.pointerId);
          } catch (_err) {
            // Pointer capture optional; window listeners handle release fallback.
          }
        }
        this._activePtz = {
          entityId: targetEntityId,
          direction,
          deviceKey: devKey || null,
        };
        this._callService(DOMAIN, "ptz_move", {
          entity_id: targetEntityId,
          direction,
          panel_hold: true,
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

  _renderDetails(idKey, summaryText, children, refreshOnOpen = false, devKey = null) {
    const clean = children.flat().filter(Boolean);
    if (!clean.length) return null;
    const details = h(
      "details",
      {
        className: "sub",
        open: this._openDetails.has(idKey),
        onToggle: (ev) => {
          const isOpen = Boolean(ev.target && ev.target.open);
          const wasOpen = this._openDetails.has(idKey);
          if (isOpen) {
            this._openDetails.add(idKey);
            if (refreshOnOpen && !wasOpen) {
              if (devKey) {
                this._markDeviceDirty(devKey, ["details"]);
              } else {
                this._markAllDirty(["details"]);
              }
              this._requestRender();
            }
          } else {
            this._openDetails.delete(idKey);
          }
        },
      },
      h("summary", { textContent: summaryText }),
      h("div", { className: "inner" }, clean)
    );
    return details;
  }

  _flushPendingRender() {
    if (!this._pendingRender) return;
    if (this._shouldStructuralRebuild()) {
      if (!this._isRenderDeferred()) {
        this._pendingRender = false;
        this._render();
      }
      return;
    }
    const { global, keys: deferredKeys } = this._deferredDeviceKeys();
    if (global) return;
    if (deferredKeys.size === 0) {
      this._pendingRender = false;
      this._render();
      return;
    }
    let hasReadyDirty = false;
    for (const devKey of this._dirtySectionsByDevice.keys()) {
      if (!deferredKeys.has(devKey)) {
        hasReadyDirty = true;
        break;
      }
    }
    if (hasReadyDirty) {
      this._render({ skipDeviceKeys: deferredKeys });
    }
  }

  _endDrag() {
    this._dragging = false;
    this._draggingDeviceKey = null;
    this._flushPendingRender();
  }

  _deviceHasRenderableContent(dev) {
    const camState = this._stateObj(dev.cameraEntityId);
    const camPic =
      camState && typeof camState.attributes.entity_picture === "string"
        ? camState.attributes.entity_picture
        : null;
    if (isSafeImageUrl(camPic)) return true;
    const b = dev.byKey || {};
    for (const [key, eid] of Object.entries(b)) {
      if (!eid) continue;
      const st = this._stateObj(eid);
      if (!st) continue;
      if (key === "last_motion") {
        const pic =
          st.attributes && typeof st.attributes.entity_picture === "string"
            ? st.attributes.entity_picture
            : null;
        if (isSafeImageUrl(pic)) return true;
        continue;
      }
      return true;
    }
    return false;
  }

  _computeDesiredStructure() {
    if (!this._hass) {
      return { mode: "no-hass", loadError: "", devices: [], keys: [] };
    }
    if (this._loading && !this._devices.length) {
      return { mode: "loading", loadError: "", devices: [], keys: [] };
    }
    const renderable = this._devices.filter((d) =>
      this._deviceHasRenderableContent(d)
    );
    const loadError = this._loadError || "";
    if (!renderable.length) {
      return { mode: "empty", loadError, devices: [], keys: [] };
    }
    return {
      mode: "cards",
      loadError,
      devices: renderable,
      keys: renderable.map((d) => deviceKey(d)),
    };
  }

  _structureMatches(prev, next) {
    if (!prev || !next) return false;
    if (prev.mode !== next.mode) return false;
    if (prev.loadError !== next.loadError) return false;
    if (prev.keys.length !== next.keys.length) return false;
    for (let i = 0; i < prev.keys.length; i += 1) {
      if (prev.keys[i] !== next.keys[i]) return false;
    }
    return true;
  }

  _shouldStructuralRebuild(desired = null) {
    const next = desired || this._computeDesiredStructure();
    return !this._structureMatches(this._renderedStructure, next);
  }

  _buildImagePaneItems(dev) {
    const b = dev.byKey;
    const devKey = deviceKey(dev);
    return [
      this._renderNumberRow(b.brightness, "Brightness", undefined, devKey),
      this._renderNumberRow(b.contrast, "Contrast", undefined, devKey),
      this._renderNumberRow(b.saturation, "Saturation", undefined, devKey),
      b.reset_image_settings
        ? this._renderButtonRow(b.reset_image_settings, "Reset image settings")
        : null,
      this._renderSelectRow(b.anti_flicker, "Anti-flicker", devKey),
      this._renderSelectRow(b.flip_mode, "Image rotation", devKey),
      this._renderSwitchRow(b.osd, "Show timestamp on video"),
      this._renderSelectRow(b.clock_time_format, "Clock time format", devKey),
      this._renderSelectRow(b.clock_date_format, "Clock date format", devKey),
    ]
      .flat()
      .filter(Boolean);
  }

  _buildNightPaneItems(dev) {
    const b = dev.byKey;
    const devKey = deviceKey(dev);
    return [
      this._renderSelectRow(b.day_night_mode, "Night vision", devKey),
      this._renderSelectRow(b.night_mode, "Night light mode", devKey),
      this._renderNumberRow(b.ir_light_brightness, "IR light brightness", "%", devKey),
      this._renderSpotlight(b.spotlight, devKey),
      this._renderSwitchRow(b.hide_led, "Hide status LED"),
    ]
      .flat()
      .filter(Boolean);
  }

  _buildMotionPaneItems(dev) {
    const b = dev.byKey;
    const devKey = deviceKey(dev);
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
      this._renderSelectRow(b.humanoid_sensitivity, "Person sensitivity", devKey),
      this._renderSwitchRow(b.humanoid_frame, "Show person outline"),
      this._renderSwitchRow(b.tracking, "Person tracking"),
      this._renderSwitchRow(b.motion_arm, "Motion detection"),
      this._renderSelectRow(b.motion_alerts, "Motion alerts", devKey),
      this._renderNumberRow(b.motion_hold_seconds, "Motion hold time", "s", devKey)
    );
    return motionItems.flat().filter(Boolean);
  }

  _buildPtzPaneItems(dev) {
    const b = dev.byKey;
    const devKey = deviceKey(dev);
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
          ptzUp
            ? this._renderPtzButton(ptzTarget, ptzUp, "up", "Up", devKey)
            : h("div", { className: "empty" }),
          h("div", { className: "empty" }),
          ptzLeft
            ? this._renderPtzButton(ptzTarget, ptzLeft, "left", "Left", devKey)
            : h("div", { className: "empty" }),
          ptzStop
            ? h(
                "button",
                {
                  className: "ctrl-btn",
                  disabled: Boolean(stopSt && stopSt.state === "unavailable"),
                  onClick: () => {
                    this._stopActivePtz(true, ptzStop);
                  },
                },
                "Stop"
              )
            : h("div", { className: "empty" }),
          ptzRight
            ? this._renderPtzButton(ptzTarget, ptzRight, "right", "Right", devKey)
            : h("div", { className: "empty" }),
          h("div", { className: "empty" }),
          ptzDown
            ? this._renderPtzButton(ptzTarget, ptzDown, "down", "Down", devKey)
            : h("div", { className: "empty" }),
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
        this._renderDetails(
          `${devKey}:save_presets`,
          "Save presets",
          [h("div", { className: "btn-row" }, saveBtns)],
          false,
          devKey
        )
      );
    }
    ptzItems.push(
      this._renderSwitchRow(b.patrol_horizontal, "Horizontal patrol"),
      this._renderSwitchRow(b.patrol_vertical, "Vertical patrol"),
      b.center ? this._renderButtonRow(b.center, "Center camera") : null,
      this._renderSelectRow(b.default_preset, "Default preset", devKey)
    );
    return ptzItems.flat().filter(Boolean);
  }

  _buildDetailRows(dev) {
    const b = dev.byKey;
    return DETAIL_FIELDS.map(([k, label]) => {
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
    }).filter(Boolean);
  }

  _createPreviewElements(dev, camPic) {
    const now = Date.now();
    const hidden = typeof document !== "undefined" && Boolean(document.hidden);
    const eagerSrc =
      typeof IntersectionObserver !== "function" ||
      (!hidden && this._visiblePreviews.has(dev.cameraEntityId));
    const ts =
      eagerSrc &&
      this._previewLastBasisByEntity.has(dev.cameraEntityId) &&
      now >= this._previewDueAt(dev.cameraEntityId)
        ? this._bumpPreviewTimestamp(dev.cameraEntityId, now, true)
        : this._ensurePreviewEntry(dev.cameraEntityId, now);
    const imgAttrs = {
      className: "preview-img",
      "data-entity-id": dev.cameraEntityId,
      "data-base-src": camPic,
      loading: "lazy",
      alt: `${dev.name} preview`,
    };
    if (eagerSrc) {
      imgAttrs.src = cacheBustedUrl(camPic, ts);
    }
    const img = h("img", imgAttrs);
    const wrap = h(
      "div",
      { className: "preview-wrap" },
      h("span", { className: "preview-label", textContent: "Preview" }),
      img
    );
    return { wrap, img };
  }

  _createCardSlot(dev) {
    const devKey = deviceKey(dev);
    return {
      key: devKey,
      dev,
      root: h("article", {
        className: "camera-block",
        "data-device-key": devKey,
      }),
      headerEl: null,
      headerTitleEl: null,
      headerLinkEl: null,
      identifyEl: null,
      renameGroupEl: null,
      renameInputEl: null,
      renameBtnEl: null,
      renameErrorEl: null,
      flashBtnEl: null,
      previewWrap: null,
      previewImg: null,
      previewEntityId: null,
      panesEl: null,
      paneEls: {
        image: null,
        night: null,
        motion: null,
        ptz: null,
        details: null,
      },
      detailsEl: null,
      detailsInnerEl: null,
    };
  }

  _patchHeader(slot, dev) {
    if (!slot.headerEl) {
      slot.headerTitleEl = h("h2", { textContent: dev.name });
      slot.headerEl = h("div", { className: "camera-header" });
    } else if (slot.headerTitleEl.textContent !== dev.name) {
      slot.headerTitleEl.textContent = dev.name;
    }
    if (dev.id) {
      const href = `/config/devices/device/${encodeURIComponent(dev.id)}`;
      if (!slot.headerLinkEl) {
        slot.headerLinkEl = h("a", {
          className: "device-link",
          href,
          textContent: "Live view & device",
        });
      } else if (slot.headerLinkEl.getAttribute("href") !== href) {
        slot.headerLinkEl.setAttribute("href", href);
      }
    } else {
      slot.headerLinkEl = null;
    }
    syncChildList(slot.headerEl, [slot.headerTitleEl, slot.headerLinkEl]);
  }

  _patchIdentifyBar(slot, dev) {
    const canRename = Boolean(
      dev.id &&
        this._hass &&
        typeof this._hass.callWS === "function" &&
        (!this._hass.user || this._hass.user.is_admin !== false)
    );
    const spotlightId = dev.byKey.spotlight;
    const spotlightSt = spotlightId ? this._stateObj(spotlightId) : null;

    if (!canRename && !spotlightSt) {
      slot.identifyEl = null;
      slot.renameGroupEl = null;
      slot.renameInputEl = null;
      slot.renameBtnEl = null;
      slot.renameErrorEl = null;
      slot.flashBtnEl = null;
      return;
    }

    if (!slot.identifyEl) {
      slot.identifyEl = h("div", { className: "identify-bar" });
    }

    if (canRename) {
      const isSaving = this._savingDeviceIds.has(dev.id);
      const renameError = this._renameErrors.get(dev.id);
      const draftValue = this._renameDrafts.has(dev.id)
        ? this._renameDrafts.get(dev.id)
        : dev.name;
      if (!slot.renameInputEl) {
        const nameInput = h("input", {
          type: "text",
          className: "rename-input",
          value: draftValue,
          maxlength: 64,
          disabled: isSaving,
          "data-device-key": slot.key,
          "aria-label": `Rename ${dev.name}`,
          placeholder: "Camera name",
          onInput: (ev) => {
            const curDev = slot.dev;
            if (!curDev || !curDev.id) return;
            if (ev.target.value === curDev.name) {
              this._renameDrafts.delete(curDev.id);
            } else {
              this._renameDrafts.set(curDev.id, ev.target.value);
            }
          },
          onKeydown: (ev) => {
            if (ev.key === "Enter") {
              ev.preventDefault();
              if (slot.dev && slot.dev.id) {
                this._saveDeviceName(slot.dev.id, nameInput.value);
              }
            }
          },
          onBlur: () => {
            if (this._blurFlushTimer !== null) {
              window.clearTimeout(this._blurFlushTimer);
            }
            // Defer flush briefly so tapping Save name while a render is pending
            // completes click before DOM update.
            this._blurFlushTimer = window.setTimeout(() => {
              this._blurFlushTimer = null;
              this._flushPendingRender();
            }, 120);
          },
        });
        nameInput.value = draftValue;
        const saveBtn = h("button", {
          type: "button",
          className: "ctrl-btn rename-btn",
          disabled: isSaving,
          textContent: isSaving ? "Saving..." : "Save name",
          onMousedown: (ev) => ev.preventDefault(),
          onClick: () => {
            if (slot.dev && slot.dev.id) {
              this._saveDeviceName(slot.dev.id, nameInput.value);
            }
          },
        });
        slot.renameInputEl = nameInput;
        slot.renameBtnEl = saveBtn;
        slot.renameGroupEl = h("div", { className: "rename-group" }, nameInput, saveBtn);
      } else {
        setBoolAttr(slot.renameInputEl, "disabled", isSaving);
        const wantAria = `Rename ${dev.name}`;
        if (slot.renameInputEl.getAttribute("aria-label") !== wantAria) {
          slot.renameInputEl.setAttribute("aria-label", wantAria);
        }
        const isFocused = Boolean(
          this.shadowRoot && this.shadowRoot.activeElement === slot.renameInputEl
        );
        if (!isFocused) {
          if (slot.renameInputEl.value !== draftValue) {
            slot.renameInputEl.value = draftValue;
          }
          if (slot.renameInputEl.getAttribute("value") !== draftValue) {
            slot.renameInputEl.setAttribute("value", draftValue);
          }
        }
        setBoolAttr(slot.renameBtnEl, "disabled", isSaving);
        slot.renameBtnEl.textContent = isSaving ? "Saving..." : "Save name";
      }
      if (renameError) {
        if (!slot.renameErrorEl) {
          slot.renameErrorEl = h("span", {
            className: "rename-error",
            textContent: renameError,
          });
        } else {
          slot.renameErrorEl.textContent = renameError;
        }
      } else {
        slot.renameErrorEl = null;
      }
    } else {
      slot.renameGroupEl = null;
      slot.renameInputEl = null;
      slot.renameBtnEl = null;
      slot.renameErrorEl = null;
    }

    if (spotlightSt) {
      const spotlightUnavailable = spotlightSt.state === "unavailable";
      const isFlashing = this._flashingEntities.has(spotlightId);
      const wantClass = `ctrl-btn flash-btn${isFlashing ? " flashing" : ""}`;
      const wantText = isFlashing ? "Flashing..." : "Flash spotlight";
      if (!slot.flashBtnEl) {
        slot.flashBtnEl = h("button", {
          type: "button",
          className: wantClass,
          disabled: spotlightUnavailable || isFlashing,
          textContent: wantText,
          onClick: () => {
            const curId = slot.dev && slot.dev.byKey && slot.dev.byKey.spotlight;
            if (curId) this._flashSpotlight(curId);
          },
        });
      } else {
        slot.flashBtnEl.className = wantClass;
        setBoolAttr(slot.flashBtnEl, "disabled", spotlightUnavailable || isFlashing);
        slot.flashBtnEl.textContent = wantText;
      }
    } else {
      slot.flashBtnEl = null;
    }

    syncChildList(slot.identifyEl, [
      slot.renameGroupEl,
      slot.renameErrorEl,
      slot.flashBtnEl,
    ]);
  }

  _patchPreview(slot, dev, previewDirty) {
    const camState = this._stateObj(dev.cameraEntityId);
    const camPic =
      camState && typeof camState.attributes.entity_picture === "string"
        ? camState.attributes.entity_picture
        : null;
    const hasValidPic = isSafeImageUrl(camPic);

    if (!hasValidPic) {
      const change = slot.previewImg
        ? {
            removedEntityId: slot.previewEntityId,
            removedImg: slot.previewImg,
            addedEntityId: null,
            addedImg: null,
          }
        : null;
      slot.previewWrap = null;
      slot.previewImg = null;
      slot.previewEntityId = null;
      return change;
    }

    if (slot.previewImg && slot.previewEntityId === dev.cameraEntityId) {
      const wantAlt = `${dev.name} preview`;
      if (slot.previewImg.getAttribute("alt") !== wantAlt) {
        slot.previewImg.setAttribute("alt", wantAlt);
      }
      const prevBase = slot.previewImg.getAttribute("data-base-src");
      if (previewDirty || prevBase !== camPic) {
        slot.previewImg.setAttribute("data-base-src", camPic);
        const hidden = typeof document !== "undefined" && Boolean(document.hidden);
        if (!hidden && this._isPreviewVisible(dev.cameraEntityId)) {
          const now = Date.now();
          const ts = this._previewTsByEntity.has(dev.cameraEntityId)
            ? this._previewTsByEntity.get(dev.cameraEntityId)
            : this._bumpPreviewTimestamp(dev.cameraEntityId, now, true);
          const nextUrl = cacheBustedUrl(camPic, ts);
          if (slot.previewImg.getAttribute("src") !== nextUrl) {
            slot.previewImg.setAttribute("src", nextUrl);
          }
        }
      }
      return null;
    }

    const removedEntityId = slot.previewImg ? slot.previewEntityId : null;
    const removedImg = slot.previewImg || null;
    const { wrap, img } = this._createPreviewElements(dev, camPic);
    slot.previewWrap = wrap;
    slot.previewImg = img;
    slot.previewEntityId = dev.cameraEntityId;
    return {
      removedEntityId,
      removedImg,
      addedEntityId: dev.cameraEntityId,
      addedImg: img,
    };
  }

  _patchPane(slot, dev, paneName) {
    if (paneName === "details") {
      const detailRows = this._buildDetailRows(dev);
      if (!detailRows.length) {
        slot.paneEls.details = null;
        slot.detailsEl = null;
        slot.detailsInnerEl = null;
        return;
      }
      if (slot.paneEls.details && slot.detailsEl && slot.detailsInnerEl) {
        slot.detailsInnerEl.replaceChildren(...detailRows);
        return;
      }
      const idKey = `${slot.key}:details`;
      const inner = h("div", { className: "inner" }, detailRows);
      const details = h(
        "details",
        {
          className: "sub",
          open: this._openDetails.has(idKey),
          onToggle: (ev) => {
            const isOpen = Boolean(ev.target && ev.target.open);
            const wasOpen = this._openDetails.has(idKey);
            if (isOpen) {
              this._openDetails.add(idKey);
              if (!wasOpen) {
                this._markDeviceDirty(slot.key, ["details"]);
                this._requestRender();
              }
            } else {
              this._openDetails.delete(idKey);
            }
          },
        },
        h("summary", { textContent: "Details" }),
        inner
      );
      slot.detailsEl = details;
      slot.detailsInnerEl = inner;
      slot.paneEls.details = h("section", { className: "pane" }, details);
      return;
    }

    let items = [];
    if (paneName === "image") items = this._buildImagePaneItems(dev);
    else if (paneName === "night") items = this._buildNightPaneItems(dev);
    else if (paneName === "motion") items = this._buildMotionPaneItems(dev);
    else if (paneName === "ptz") items = this._buildPtzPaneItems(dev);

    if (!items.length) {
      slot.paneEls[paneName] = null;
      return;
    }
    const title = PANE_TITLES[paneName];
    if (slot.paneEls[paneName]) {
      slot.paneEls[paneName].replaceChildren(
        h("h3", { textContent: title }),
        ...items
      );
    } else {
      slot.paneEls[paneName] = h(
        "section",
        { className: "pane" },
        h("h3", { textContent: title }),
        items
      );
    }
  }

  _patchCardSlot(slot, dev, sections, manageObserver) {
    slot.dev = dev;
    const all = !sections;
    let previewChange = null;
    if (all || sections.has("header")) {
      this._patchHeader(slot, dev);
    }
    if (all || sections.has("identify")) {
      this._patchIdentifyBar(slot, dev);
    }
    if (all || sections.has("preview")) {
      previewChange = this._patchPreview(
        slot,
        dev,
        Boolean(sections && sections.has("preview"))
      );
    }
    let touchedPanes = false;
    for (const paneName of PANE_ORDER) {
      if (all || sections.has(paneName)) {
        this._patchPane(slot, dev, paneName);
        touchedPanes = true;
      }
    }
    if (touchedPanes) {
      const activePanes = PANE_ORDER.map((name) => slot.paneEls[name]).filter(Boolean);
      if (activePanes.length) {
        if (!slot.panesEl) {
          slot.panesEl = h("div", { className: "panes" });
        }
        syncChildList(slot.panesEl, activePanes);
      } else {
        slot.panesEl = null;
      }
    }
    syncChildList(slot.root, [
      slot.headerEl,
      slot.identifyEl,
      slot.previewWrap,
      slot.panesEl,
    ]);
    if (manageObserver && previewChange) {
      if (previewChange.removedImg) {
        this._unobservePreviewImg(
          previewChange.removedEntityId,
          previewChange.removedImg
        );
      }
      if (previewChange.addedImg) {
        this._observePreviewImg(previewChange.addedEntityId, previewChange.addedImg);
      }
    }
  }

  _patchCard(devKey, sections) {
    const slot = this._cardSlots.get(devKey);
    if (!slot) return false;
    const dev = this._devices.find((d) => deviceKey(d) === devKey);
    if (!dev) return false;
    this._patchCardSlot(slot, dev, sections, true);
    return true;
  }

  _rebuildStructure(desired) {
    this._cardSlots.clear();
    this._observedPreviewImgs.clear();
    this._dirtySectionsByDevice.clear();
    this._pendingRender = false;
    this._renderedStructure = {
      mode: desired.mode,
      loadError: desired.loadError,
      keys: desired.keys.slice(),
    };
    this._container.replaceChildren();
    if (desired.mode === "no-hass") {
      this._container.appendChild(
        h("div", { className: "notice", textContent: "Loading Home Assistant..." })
      );
      this._syncPreviewObservers();
      return;
    }
    if (desired.mode === "loading") {
      this._container.appendChild(
        h("div", { className: "notice", textContent: "Loading cameras..." })
      );
      this._syncPreviewObservers();
      return;
    }
    if (desired.loadError) {
      this._container.appendChild(
        h("div", { className: "notice", textContent: desired.loadError })
      );
    }
    if (desired.mode === "empty") {
      this._container.appendChild(
        h("div", {
          className: "notice",
          textContent:
            "No O-KAM Local cameras found. Add one under Settings -> Devices & services.",
        })
      );
      this._syncPreviewObservers();
      return;
    }
    const cards = [];
    for (const dev of desired.devices) {
      const slot = this._createCardSlot(dev);
      this._patchCardSlot(slot, dev, null, false);
      this._cardSlots.set(slot.key, slot);
      cards.push(slot.root);
    }
    this._container.append(...cards);
    this._syncPreviewObservers();
  }

  _render(options = null) {
    if (!this._container) return;
    this._hasRendered = true;
    const desired = this._computeDesiredStructure();
    if (this._shouldStructuralRebuild(desired)) {
      this._rebuildStructure(desired);
      return;
    }
    if (desired.mode !== "cards") {
      this._dirtySectionsByDevice.clear();
      this._pendingRender = false;
      return;
    }
    const skipDeviceKeys =
      options && options.skipDeviceKeys ? options.skipDeviceKeys : null;
    if (this._dirtySectionsByDevice.size === 0) {
      for (const devKey of desired.keys) {
        if (skipDeviceKeys && skipDeviceKeys.has(devKey)) continue;
        this._patchCard(devKey, null);
      }
      this._pendingRender = false;
      return;
    }
    const entries = Array.from(this._dirtySectionsByDevice.entries());
    for (const [devKey, sections] of entries) {
      if (skipDeviceKeys && skipDeviceKeys.has(devKey)) continue;
      this._dirtySectionsByDevice.delete(devKey);
      this._patchCard(devKey, sections);
    }
    this._pendingRender = this._dirtySectionsByDevice.size > 0;
  }
}

if (!customElements.get(PANEL_TAG)) {
  customElements.define(PANEL_TAG, OkamLocalPanel);
}
