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
    this._activePtz = null;
    this._pendingRender = false;
    this._hasRendered = false;
    this._openDetails = new Set();
    this._registryLoaded = false;
    this._container = null;
    this._previewTsByEntity = new Map();
    this._previewLastBasisByEntity = new Map();
    this._detailsKeyByEntity = new Map();
    this._visiblePreviews = new Set();
    this._previewObserver = null;
    this._previewTimer = null;
    this._flashTimers = new Map();
    this._flashingEntities = new Set();
    this._savingDeviceIds = new Set();
    this._renameErrors = new Map();
    this._renameDrafts = new Map();
    this._blurFlushTimer = null;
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

  _isRenderDeferred() {
    return Boolean(
      this._dragging ||
        this._activePtz !== null ||
        this._isSelectFocused() ||
        this._isRenameInputFocused()
    );
  }

  _requestRender() {
    if (this._isRenderDeferred()) {
      this._pendingRender = true;
    } else {
      this._render();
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
    if (!this._previewObserver) return true;
    return this._visiblePreviews.has(entityId);
  }

  _syncPreviewObservers() {
    if (!this.shadowRoot) return;
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    if (typeof IntersectionObserver !== "function") {
      this._previewObserver = null;
      return;
    }
    if (!imgs.length) {
      if (this._previewObserver && typeof this._previewObserver.disconnect === "function") {
        this._previewObserver.disconnect();
      }
      this._visiblePreviews.clear();
      return;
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
    } else if (typeof this._previewObserver.disconnect === "function") {
      this._previewObserver.disconnect();
    }
    const activeIds = new Set();
    for (const img of imgs) {
      const eid = img.getAttribute("data-entity-id");
      if (eid) activeIds.add(eid);
      if (typeof this._previewObserver.observe === "function") {
        this._previewObserver.observe(img);
      }
    }
    for (const eid of Array.from(this._visiblePreviews)) {
      if (!activeIds.has(eid)) this._visiblePreviews.delete(eid);
    }
  }

  _updatePreviewImgInPlace(entityId, freshPic, now) {
    if (!this.shadowRoot || !isSafeImageUrl(freshPic)) return false;
    const hidden = typeof document !== "undefined" && Boolean(document.hidden);
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
    for (const img of imgs) {
      if (img.getAttribute("data-entity-id") !== entityId) continue;
      img.setAttribute("data-base-src", freshPic);
      if (!hidden && this._isPreviewVisible(entityId)) {
        const ts = this._bumpPreviewTimestamp(entityId, now, true);
        img.setAttribute("src", cacheBustedUrl(freshPic, ts));
      }
      return true;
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
      const now = Date.now();
      const prevStates = prev && prev.states;
      const nextStates = hass && hass.states;
      let canPatchInPlace = Boolean(
        this._hasRendered && this._registryLoaded && prevStates && nextStates
      );
      let onlyClosedDetails = Boolean(
        this._hasRendered && this._registryLoaded && prevStates && nextStates
      );
      const changedPicEntities = [];
      if (prevStates && nextStates) {
        const cameraIds = new Set(
          this._devices.map((d) => d.cameraEntityId).filter(Boolean)
        );
        const changedIds = [];
        for (const eid of this._trackedEntityIds) {
          if (prevStates[eid] !== nextStates[eid]) changedIds.push(eid);
        }
        if (!changedIds.length) {
          canPatchInPlace = false;
          onlyClosedDetails = false;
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
          } else if (isClosedDetail) {
            canPatchInPlace = false;
          } else {
            canPatchInPlace = false;
            onlyClosedDetails = false;
            if (isCam) {
              this._bumpPreviewTimestamp(eid, now);
            }
          }
        }
      } else {
        canPatchInPlace = false;
        onlyClosedDetails = false;
      }

      this._lastStatesRef = nextStates || null;
      if (onlyClosedDetails) {
        return;
      }
      if (canPatchInPlace && changedPicEntities.length > 0) {
        let allPatched = true;
        for (const [eid, pic] of changedPicEntities) {
          if (!this._updatePreviewImgInPlace(eid, pic, now)) {
            this._bumpPreviewTimestamp(eid, now);
            allPatched = false;
          }
        }
        if (allPatched) {
          return;
        }
      } else if (changedPicEntities.length > 0) {
        for (const [eid] of changedPicEntities) {
          this._bumpPreviewTimestamp(eid, now);
        }
      }

      this._requestRender();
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
      PREVIEW_CHECK_INTERVAL_MS
    );
  }

  disconnectedCallback() {
    if (this._previewTimer !== null) {
      window.clearInterval(this._previewTimer);
      this._previewTimer = null;
    }
    if (this._previewObserver && typeof this._previewObserver.disconnect === "function") {
      this._previewObserver.disconnect();
    }
    this._previewObserver = null;
    this._visiblePreviews.clear();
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
    this._stopActivePtz();
    this._dragging = false;
  }

  _refreshPreviewImages(nowOverride) {
    if (!this.shadowRoot) return;
    if (typeof document !== "undefined" && document.hidden) return;
    const imgs = this.shadowRoot.querySelectorAll("img.preview-img");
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
    for (const dev of this._devices) {
      const detailsIdKey = `${deviceKey(dev)}:details`;
      if (dev.cameraEntityId) ids.add(dev.cameraEntityId);
      for (const [key, eid] of Object.entries(dev.byKey)) {
        if (!eid) continue;
        ids.add(eid);
        if (DETAIL_KEYS.has(key)) {
          detailsKeyByEntity.set(eid, detailsIdKey);
        }
      }
    }
    this._trackedEntityIds = Array.from(ids);
    this._detailsKeyByEntity = detailsKeyByEntity;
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
    this._render();
    const timerId = window.setTimeout(() => {
      this._flashTimers.delete(entityId);
      this._flashingEntities.delete(entityId);
      this._restoreSpotlightState(entityId, wasOn, priorBrightness);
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
      this._render();
      return;
    }
    const dev = this._devices.find((d) => d.id === deviceId);
    if (dev && dev.name === trimmed) {
      this._renameDrafts.delete(deviceId);
      if (this._renameErrors.delete(deviceId)) {
        this._render();
      }
      return;
    }
    if (this._savingDeviceIds.has(deviceId)) return;
    this._savingDeviceIds.add(deviceId);
    this._renameErrors.delete(deviceId);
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
      this._render();
    }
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

  _renderDetails(idKey, summaryText, children, refreshOnOpen = false) {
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

  _renderPane(title, items) {
    const clean = items.flat().filter(Boolean);
    if (!clean.length) return null;
    return h("section", { className: "pane" }, h("h3", { textContent: title }), clean);
  }

  _flushPendingRender() {
    if (this._pendingRender && !this._isRenderDeferred()) {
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
    const devKey = deviceKey(dev);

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
    const detailRows = DETAIL_FIELDS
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
          this._renderDetails(`${devKey}:details`, "Details", detailRows, true)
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
    let previewBlock = null;
    if (isSafeImageUrl(camPic)) {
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
      previewBlock = h(
        "div",
        { className: "preview-wrap" },
        h("span", { className: "preview-label", textContent: "Preview" }),
        h("img", imgAttrs)
      );
    }

    const identifyItems = [];
    const canRename = Boolean(
      dev.id &&
        this._hass &&
        typeof this._hass.callWS === "function" &&
        (!this._hass.user || this._hass.user.is_admin !== false)
    );
    if (canRename) {
      const isSaving = this._savingDeviceIds.has(dev.id);
      const renameError = this._renameErrors.get(dev.id);
      const draftValue = this._renameDrafts.has(dev.id)
        ? this._renameDrafts.get(dev.id)
        : dev.name;
      const nameInput = h("input", {
        type: "text",
        className: "rename-input",
        value: draftValue,
        maxlength: 64,
        disabled: isSaving,
        "aria-label": `Rename ${dev.name}`,
        placeholder: "Camera name",
        onInput: (ev) => {
          if (ev.target.value === dev.name) {
            this._renameDrafts.delete(dev.id);
          } else {
            this._renameDrafts.set(dev.id, ev.target.value);
          }
        },
        onKeydown: (ev) => {
          if (ev.key === "Enter") {
            ev.preventDefault();
            this._saveDeviceName(dev.id, nameInput.value);
          }
        },
        onBlur: () => {
          if (this._blurFlushTimer !== null) {
            window.clearTimeout(this._blurFlushTimer);
          }
          // Defer flush briefly so tapping Save name while a render is pending
          // completes click before DOM rebuild.
          this._blurFlushTimer = window.setTimeout(() => {
            this._blurFlushTimer = null;
            this._flushPendingRender();
          }, 120);
        },
      });
      identifyItems.push(
        h(
          "div",
          { className: "rename-group" },
          nameInput,
          h(
            "button",
            {
              type: "button",
              className: "ctrl-btn rename-btn",
              disabled: isSaving,
              onMousedown: (ev) => ev.preventDefault(),
              onClick: () => this._saveDeviceName(dev.id, nameInput.value),
            },
            isSaving ? "Saving..." : "Save name"
          )
        )
      );
      if (renameError) {
        identifyItems.push(
          h("span", { className: "rename-error", textContent: renameError })
        );
      }
    }
    const spotlightId = b.spotlight;
    const spotlightSt = spotlightId ? this._stateObj(spotlightId) : null;
    if (spotlightSt) {
      const spotlightUnavailable = spotlightSt.state === "unavailable";
      const isFlashing = this._flashingEntities.has(spotlightId);
      identifyItems.push(
        h(
          "button",
          {
            type: "button",
            className: `ctrl-btn flash-btn${isFlashing ? " flashing" : ""}`,
            disabled: spotlightUnavailable || isFlashing,
            onClick: () => this._flashSpotlight(spotlightId),
          },
          isFlashing ? "Flashing..." : "Flash spotlight"
        )
      );
    }
    const identifyBar = identifyItems.length
      ? h("div", { className: "identify-bar" }, identifyItems)
      : null;

    const panes = [imagePane, nightPane, motionPane, ptzPane, detailsPane].filter(Boolean);
    if (!panes.length && !previewBlock) return null;

    return h(
      "article",
      { className: "camera-block" },
      header,
      identifyBar,
      previewBlock,
      panes.length ? h("div", { className: "panes" }, panes) : null
    );
  }

  _render() {
    if (!this._container) return;
    this._pendingRender = false;
    this._hasRendered = true;
    this._container.replaceChildren();
    if (!this._hass) {
      this._container.appendChild(h("div", { className: "notice", textContent: "Loading Home Assistant..." }));
      this._syncPreviewObservers();
      return;
    }
    if (this._loading && !this._devices.length) {
      this._container.appendChild(h("div", { className: "notice", textContent: "Loading cameras..." }));
      this._syncPreviewObservers();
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
      this._syncPreviewObservers();
      return;
    }
    this._container.append(...cards);
    this._syncPreviewObservers();
  }
}

if (!customElements.get(PANEL_TAG)) {
  customElements.define(PANEL_TAG, OkamLocalPanel);
}
