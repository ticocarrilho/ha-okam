"""The O-KAM Local integration."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import inspect
import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path

import voluptuous as vol
from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import discovery_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    CONF_DETECTION_BASELINE,
    CONF_DEVICE_PASSWORD,
    CONF_EVENT_TOKEN,
    CONF_HOST,
    CONF_IS_LOW_POWER,
    CONF_LOCAL_DETECTION,
    CONF_LOGIN_TOKEN,
    CONF_OWNER_PASSWORD,
    CONF_P2P_KEY,
    CONF_PPP_FINGERPRINT,
    CONF_RESTORE_PENDING,
    CONF_RTSP_PASSWORD,
    CONF_SIDEBAR_PANEL,
    CONF_TRANSPORT_UID,
    CONF_USER_ID,
    CONF_VUID,
    DEFAULT_LOCAL_DETECTION,
    DEFAULT_SIDEBAR_PANEL,
    DISCOVERY_FLEET,
    DISCOVERY_HLP2P_UIDS,
    DISCOVERY_HOSTS,
    DISCOVERY_PPP_FINGERPRINTS,
    DISCOVERY_PPP_KEYS,
    DOMAIN,
    FLEET_DISCOVERY_THRESHOLD,
    FLEET_DISCOVERY_UNIQUE_ID,
)
from .coordinator import OkamCoordinator
from .local_detection import LocalDetectionManager
from .okam import recovery
from .okam.cipher import DEFAULT_P2P_KEY, normalize_p2p_key
from .okam.discovery import (
    discover,
    discover_hlp2p,
    discover_pppp_with_details,
    discover_pppp_with_fingerprints,
    filter_unconfigured_with_fingerprints,
    format_pppp_fingerprint_key,
    merge_discovery_with_fingerprints,
)
from .okam.nvr import MAX_OSD_TEXT_LEN
from .okam.session import Credentials
from .okam.snapshot_cache import CameraPowerState
from .qr_session import (
    QR_SESSION_TTL_SECONDS,
    STATE_RUNNING,
    get_qr_session,
    remove_qr_session,
)

PLATFORMS = [
    Platform.CAMERA,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.TEXT,
    Platform.BUTTON,
    Platform.SENSOR,
]
COEXIST_PLATFORMS = [
    Platform.CAMERA,
    Platform.TEXT,
    Platform.BUTTON,
    Platform.SENSOR,
]
_COEXIST_BUTTON_SUFFIXES = (
    "_ptz_up",
    "_ptz_down",
    "_ptz_left",
    "_ptz_right",
    "_ptz_stop",
    "_wake_camera",
)
_RETIRED_ENTITY_SUFFIXES = ("_hue", "_zoom_in", "_zoom_out", "_zoom_stop")

_LOGGER = logging.getLogger(__name__)

PANEL_URL_PATH = "okam-local"
PANEL_TITLE = "O-KAM cameras"
PANEL_ICON = "mdi:cctv"
PANEL_COMPONENT_NAME = "okam-local-panel"
PANEL_JS_URL = f"/{DOMAIN}/okam-local-panel.js"
PANEL_JS_PATH = Path(__file__).resolve().parent / "www" / "okam-local-panel.js"
_PANEL_REGISTERED_KEY = "_okam_panel_registered"
_PANEL_STATIC_REGISTERED_KEY = "_okam_panel_static_registered"
_PANEL_LOCK_KEY = "_okam_panel_lock"
_PANEL_JS_EXISTS_KEY = "_okam_panel_js_exists"
_BOOT_REFRESH_CONCURRENCY = 4
_BOOT_REFRESH_SEM_KEY = "_okam_boot_refresh_semaphore"
_FALLBACK_BOOT_REFRESH_SEM: asyncio.Semaphore | None = None
_BOOT_DETECTION_CONCURRENCY = 3
_BOOT_DETECTION_SEM_KEY = "_okam_boot_detection_semaphore"
_BOOT_DETECTION_JITTER_MAX_SECONDS = 30.0
_FALLBACK_BOOT_DETECTION_SEM: asyncio.Semaphore | None = None


def _get_boot_refresh_semaphore(hass: HomeAssistant) -> asyncio.Semaphore:
    """Return a dict-safe process-wide asyncio.Semaphore(4) for first refreshes."""
    global _FALLBACK_BOOT_REFRESH_SEM
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        sem = hass_data.get(_BOOT_REFRESH_SEM_KEY)
        if not isinstance(sem, asyncio.Semaphore):
            sem = asyncio.Semaphore(_BOOT_REFRESH_CONCURRENCY)
            hass_data[_BOOT_REFRESH_SEM_KEY] = sem
        return sem
    if _FALLBACK_BOOT_REFRESH_SEM is None:
        _FALLBACK_BOOT_REFRESH_SEM = asyncio.Semaphore(_BOOT_REFRESH_CONCURRENCY)
    return _FALLBACK_BOOT_REFRESH_SEM


def _get_boot_detection_semaphore(hass: HomeAssistant) -> asyncio.Semaphore:
    """Return a dict-safe asyncio.Semaphore(3) bounding boot detection starts."""
    global _FALLBACK_BOOT_DETECTION_SEM
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        sem = hass_data.get(_BOOT_DETECTION_SEM_KEY)
        if not isinstance(sem, asyncio.Semaphore):
            sem = asyncio.Semaphore(_BOOT_DETECTION_CONCURRENCY)
            hass_data[_BOOT_DETECTION_SEM_KEY] = sem
        return sem
    if _FALLBACK_BOOT_DETECTION_SEM is None:
        _FALLBACK_BOOT_DETECTION_SEM = asyncio.Semaphore(_BOOT_DETECTION_CONCURRENCY)
    return _FALLBACK_BOOT_DETECTION_SEM


def _boot_detection_jitter_seconds(entry: ConfigEntry, vuid: str = "") -> float:
    """Return a deterministic stagger in [0.0, _BOOT_DETECTION_JITTER_MAX_SECONDS)."""
    entry_id = getattr(entry, "entry_id", "")
    data = getattr(entry, "data", None)
    host = data.get(CONF_HOST, "") if isinstance(data, Mapping) else ""
    identity = str(vuid or entry_id or host)
    digest = hashlib.sha256(identity.encode("utf-8")).digest()
    bucket = int.from_bytes(digest[:4], "big") % 1000
    return (bucket / 1000.0) * _BOOT_DETECTION_JITTER_MAX_SECONDS


def _create_entry_background_task(
    hass: HomeAssistant, entry: ConfigEntry, coro, name: str
) -> asyncio.Task:
    """Schedule a background task via entry when supported, else hass background/task."""
    entry_bg = getattr(entry, "async_create_background_task", None)
    if callable(entry_bg):
        return entry_bg(hass, coro, name)
    hass_bg = getattr(hass, "async_create_background_task", None)
    if callable(hass_bg):
        try:
            return hass_bg(coro, name=name)
        except TypeError:
            return hass_bg(coro, name)
    hass_create = getattr(hass, "async_create_task", None)
    if callable(hass_create):
        try:
            return hass_create(coro, name=name)
        except TypeError:
            return hass_create(coro)
    return asyncio.create_task(coro, name=name)

# Short-lived in-memory store for full-screen QR SVG pages: token -> (svg_bytes, expires_at)
QR_STORE: dict[str, tuple[bytes, float]] = {}
_QR_TTL_SECONDS = QR_SESSION_TTL_SECONDS


def _sidebar_panel_enabled(hass: HomeAssistant) -> bool:
    """Return True if any O-KAM config entry enables the sidebar panel."""
    config_entries = getattr(hass, "config_entries", None)
    if config_entries is None or not hasattr(config_entries, "async_entries"):
        return False
    return any(
        bool(entry.options.get(CONF_SIDEBAR_PANEL, DEFAULT_SIDEBAR_PANEL))
        for entry in config_entries.async_entries(DOMAIN)
    )


async def async_register_sidebar_panel(hass: HomeAssistant) -> bool:
    """Register the built-in O-KAM cameras sidebar panel once when opted in."""
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        if hass_data.get(_PANEL_REGISTERED_KEY):
            return True
        if not _sidebar_panel_enabled(hass):
            return False
        lock = hass_data.setdefault(_PANEL_LOCK_KEY, asyncio.Lock())
        async with lock:
            return await _async_register_sidebar_panel_locked(hass, hass_data)
    if not _sidebar_panel_enabled(hass):
        return False
    return await _async_register_sidebar_panel_locked(hass, None)


async def _async_panel_js_exists(
    hass: HomeAssistant, hass_data: dict | None
) -> bool:
    """Check PANEL_JS_PATH off the event loop and cache the result per hass."""
    cache = (
        hass_data.setdefault(_PANEL_JS_EXISTS_KEY, {})
        if hass_data is not None
        else None
    )
    key = str(PANEL_JS_PATH)
    if cache is not None and key in cache:
        return bool(cache[key])
    add_exec = getattr(hass, "async_add_executor_job", None)
    if callable(add_exec):
        result = add_exec(PANEL_JS_PATH.is_file)
        if inspect.isawaitable(result):
            exists = bool(await result)
        else:
            exists = bool(PANEL_JS_PATH.is_file())
    else:
        exists = bool(PANEL_JS_PATH.is_file())
    if cache is not None:
        cache[key] = exists
    return exists


async def _async_register_sidebar_panel_locked(
    hass: HomeAssistant, hass_data: dict | None
) -> bool:
    if hass_data is not None and hass_data.get(_PANEL_REGISTERED_KEY):
        return True
    if not _sidebar_panel_enabled(hass):
        return False
    try:
        if not await _async_panel_js_exists(hass, hass_data):
            _LOGGER.warning(
                "Skipping %s sidebar panel: missing %s", PANEL_TITLE, PANEL_JS_PATH
            )
            return False
        http = getattr(hass, "http", None)
        if http is None:
            _LOGGER.warning("Skipping %s sidebar panel: hass.http unavailable", PANEL_TITLE)
            return False
        static_registered = (
            hass_data is not None and bool(hass_data.get(_PANEL_STATIC_REGISTERED_KEY))
        )
        if not static_registered:
            if hasattr(http, "async_register_static_paths"):
                from homeassistant.components.http import StaticPathConfig

                await http.async_register_static_paths(
                    [StaticPathConfig(PANEL_JS_URL, str(PANEL_JS_PATH), False)]
                )
            elif hasattr(http, "register_static_path"):
                http.register_static_path(
                    PANEL_JS_URL, str(PANEL_JS_PATH), cache_headers=False
                )
            else:
                _LOGGER.warning(
                    "Skipping %s sidebar panel: static path registration unavailable",
                    PANEL_TITLE,
                )
                return False
            if hass_data is not None:
                hass_data[_PANEL_STATIC_REGISTERED_KEY] = True

        from homeassistant.components import panel_custom

        await panel_custom.async_register_panel(
            hass,
            webcomponent_name=PANEL_COMPONENT_NAME,
            frontend_url_path=PANEL_URL_PATH,
            sidebar_title=PANEL_TITLE,
            sidebar_icon=PANEL_ICON,
            module_url=PANEL_JS_URL,
            require_admin=False,
        )
    except Exception as err:  # noqa: BLE001 - optional UI must never block setup
        _LOGGER.warning("Could not register %s sidebar panel: %s", PANEL_TITLE, err)
        return False
    if hass_data is not None:
        hass_data[_PANEL_REGISTERED_KEY] = True
    return True


def ensure_qr_view(hass: HomeAssistant) -> None:
    """Register the full-screen QR HTTP views once (safe before first config entry)."""
    if not hass.data.get("_okam_qr_view_registered"):
        hass.http.register_view(OkamQrView())
        hass.http.register_view(OkamQrStatusView())
        hass.data["_okam_qr_view_registered"] = True


def store_qr_svg(token: str, svg_bytes: bytes) -> str:
    """Store a QR SVG temporarily in memory and return its local HA URL."""
    now = time.monotonic()
    for k, (_svg, exp) in list(QR_STORE.items()):
        if exp < now:
            QR_STORE.pop(k, None)
    QR_STORE[token] = (svg_bytes, now + _QR_TTL_SECONDS)
    return f"/api/{DOMAIN}/qr/{token}"


def drop_qr_svg(token: str) -> None:
    """Immediately remove a QR SVG (encoding WiFi credentials) from memory."""
    if token:
        QR_STORE.pop(token, None)


_QR_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _clean_qr_token(token: str) -> str:
    return token.strip().strip("`").strip()


_QR_STATIC_HTML = """<!doctype html><html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>O-KAM WiFi QR Code</title>
<style>
*{box-sizing:border-box;}
html,body{margin:0;padding:16px;min-height:100vh;background:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;font-family:system-ui,sans-serif;color:#111;}
.qr{width:min(78vw,68vh,480px);height:min(78vw,68vh,480px);background:#fff;padding:12px;}
.qr svg{width:100%;height:100%;display:block;}
p{margin:16px 0 0;max-width:420px;font-size:15px;line-height:1.4;text-align:center;}
</style></head><body>
<div class="qr">__QR_SVG__</div>
<p>Hold 15-25 cm in front of the camera lens until it chimes and says Wireless connected, then return to Home Assistant.</p>
</body></html>"""

_QR_SESSION_HTML = """<!doctype html><html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>O-KAM WiFi Pairing Session</title>
<style>
*{box-sizing:border-box;}
html,body{margin:0;padding:16px;min-height:100vh;background:#fff;display:flex;flex-direction:column;align-items:center;justify-content:flex-start;font-family:system-ui,sans-serif;color:#111;}
.qr{width:min(74vw,52vh,440px);height:min(74vw,52vh,440px);background:#fff;padding:12px;flex-shrink:0;}
.qr.ended{height:auto;min-height:64px;display:flex;align-items:center;justify-content:center;border:1px dashed #ccc;border-radius:10px;color:#555;font-size:14px;text-align:center;}
.qr svg{width:100%;height:100%;display:block;}
.hint{margin:8px 0 12px;max-width:460px;font-size:14px;line-height:1.4;text-align:center;color:#333;}
.panel{width:min(92vw,460px);border:1px solid #d9d9d9;border-radius:10px;padding:12px 14px;background:#fafafa;}
.top{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;}
.badge{display:inline-block;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;background:#e6f4ea;color:#137333;}
.badge.stopping{background:#fef7e0;color:#b06000;}
.badge.stopped,.badge.expired{background:#f1f3f4;color:#5f6368;}
.timer{font-size:13px;font-variant-numeric:tabular-nums;color:#444;}
.counts{display:flex;gap:14px;margin:10px 0;font-size:15px;font-weight:600;}
.counts .ok{color:#137333;}
.counts .err{color:#c5221f;}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0;}
button{appearance:none;border:1px solid #ccc;border-radius:8px;padding:8px 12px;font-size:14px;font-weight:600;cursor:pointer;background:#fff;color:#111;}
button.stop{border-color:#c5221f;background:#c5221f;color:#fff;}
button:disabled{opacity:0.5;cursor:not-allowed;}
.note{margin:4px 0 8px;font-size:12px;color:#555;}
ul{list-style:none;margin:8px 0 0;padding:0;max-height:220px;overflow-y:auto;}
li{display:flex;justify-content:space-between;gap:8px;padding:6px 0;border-top:1px solid #e6e6e6;font-size:13px;}
li .meta{color:#555;}
li .st-added,.st-added_rtsp_pending{color:#137333;font-weight:600;}
li .st-failed{color:#c5221f;font-weight:600;}
li .st-already_added{color:#5f6368;font-weight:600;}
</style></head><body>
<div class="qr" id="qrBox">__QR_SVG__</div>
<p class="hint">Hold 15-25 cm in front of each camera lens until it chimes and says Wireless connected, then move to the next camera. Tap Stop session here or Submit in Home Assistant when done. Confirm your cameras in Home Assistant.</p>
<div class="panel">
  <div class="top">
    <span id="stateBadge" class="badge">Pairing</span>
    <span id="timerText" class="timer">30:00 left</span>
  </div>
  <div class="counts" aria-live="polite">
    <span class="ok">Ready for review: <span id="addedCount">0</span></span>
    <span class="err">Failed: <span id="failedCount">0</span></span>
  </div>
  <div class="actions">
    <button id="soundBtn" type="button">Enable sound alerts</button>
    <button id="stopBtn" class="stop" type="button">Stop session</button>
  </div>
  <p class="note">Optional: enable sound on this screen for discovery/error chimes (if your browser supports audio). Warning: this QR encodes your WiFi password; shred any printout after setup.</p>
  <ul id="resultList"></ul>
</div>
<script>
(function () {
  var statusUrl = __STATUS_URL_JSON__;
  var pollTimer = null;
  var pollInFlight = false;
  var stopRequested = false;
  var wakeLock = null;
  var audioCtx = null;
  var audioEnabled = false;
  var lastAdded = null;
  var lastFailed = null;
  var active = true;

  var qrBox = document.getElementById("qrBox");
  var stateBadge = document.getElementById("stateBadge");
  var timerText = document.getElementById("timerText");
  var addedCount = document.getElementById("addedCount");
  var failedCount = document.getElementById("failedCount");
  var soundBtn = document.getElementById("soundBtn");
  var stopBtn = document.getElementById("stopBtn");
  var resultList = document.getElementById("resultList");

  function hideQr(message) {
    if (!qrBox || qrBox.classList.contains("ended")) return;
    qrBox.textContent = message;
    qrBox.classList.add("ended");
  }

  function formatTime(secs) {
    var s = Math.max(0, Number(secs) || 0);
    var m = Math.floor(s / 60);
    var r = s % 60;
    return String(m).padStart(2, "0") + ":" + String(r).padStart(2, "0") + " left";
  }

  function ensureAudio() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return false;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended" && audioCtx.resume) {
        audioCtx.resume().catch(function () {});
      }
      audioEnabled = true;
      return true;
    } catch (_e) {
      return false;
    }
  }

  function playTone(freqs, stepMs, wave) {
    if (!audioEnabled || !audioCtx) return;
    try {
      var start = audioCtx.currentTime;
      freqs.forEach(function (freq, idx) {
        var osc = audioCtx.createOscillator();
        var gain = audioCtx.createGain();
        osc.type = wave || "sine";
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0.001, start + (idx * stepMs) / 1000);
        gain.gain.exponentialRampToValueAtTime(0.14, start + (idx * stepMs) / 1000 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.001, start + ((idx + 1) * stepMs) / 1000);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(start + (idx * stepMs) / 1000);
        osc.stop(start + ((idx + 1) * stepMs) / 1000 + 0.01);
      });
    } catch (_e) {}
  }

  function playAddedChime() {
    playTone([587.33, 880], 130, "sine");
  }

  function playErrorTone() {
    playTone([220, 175], 180, "sawtooth");
  }

  function requestWakeLock() {
    try {
      if (!active || !navigator.wakeLock || !navigator.wakeLock.request) return;
      if (document.visibilityState !== "visible") return;
      if (wakeLock && !wakeLock.released) return;
      navigator.wakeLock.request("screen").then(function (lock) {
        if (!active) {
          if (lock && lock.release) lock.release().catch(function () {});
          return;
        }
        wakeLock = lock;
        if (lock && lock.addEventListener) {
          lock.addEventListener("release", function () {
            if (wakeLock === lock) wakeLock = null;
          });
        }
      }).catch(function () {});
    } catch (_e) {}
  }

  function releaseWakeLock() {
    try {
      if (wakeLock && wakeLock.release) {
        wakeLock.release().catch(function () {});
      }
      wakeLock = null;
    } catch (_e) {}
  }

  function statusLabel(status) {
    if (status === "added") return "added";
    if (status === "added_rtsp_pending") return "added (video pending)";
    if (status === "already_added") return "already added";
    return "failed";
  }

  function renderResults(items) {
    resultList.textContent = "";
    (items || []).slice().reverse().forEach(function (item) {
      var li = document.createElement("li");
      var left = document.createElement("span");
      left.textContent = (item.name || item.host || "Camera") + " ";
      var meta = document.createElement("span");
      meta.className = "meta";
      meta.textContent = "(" + (item.host || "") + ")";
      left.appendChild(meta);
      var right = document.createElement("span");
      var st = String(item.status || "failed");
      right.className = "st-" + st;
      right.textContent = item.reason ? statusLabel(st) + ": " + item.reason : statusLabel(st);
      li.appendChild(left);
      li.appendChild(right);
      resultList.appendChild(li);
    });
  }

  function stopPolling(label, cssClass, qrMessage) {
    active = false;
    stopRequested = true;
    if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    releaseWakeLock();
    hideQr(qrMessage || "Pairing session ended.");
    stopBtn.disabled = true;
    stateBadge.textContent = label;
    stateBadge.className = "badge " + cssClass;
  }

  function applySnapshot(data) {
    if (!active) return;
    var added = Number(data.candidates) || 0;
    var failed = Number(data.failed) || 0;
    if (lastAdded !== null && added > lastAdded) playAddedChime();
    else if (lastFailed !== null && failed > lastFailed) playErrorTone();
    lastAdded = added;
    lastFailed = failed;

    addedCount.textContent = String(added);
    failedCount.textContent = String(failed);
    timerText.textContent = formatTime(data.seconds_remaining);
    renderResults(data.results);

    var st = String(data.state || "running");
    if (st === "stopping") {
      stopRequested = true;
      hideQr("Stopping session...");
      stateBadge.textContent = "Stopping...";
      stateBadge.className = "badge stopping";
      stopBtn.disabled = true;
    } else if (st === "stopped") {
      stopPolling("Stopped", "stopped", "Pairing session stopped.");
    } else if (st === "expired") {
      stopPolling("Expired", "expired", "Pairing session expired.");
    } else if (!stopRequested) {
      stateBadge.textContent = "Pairing";
      stateBadge.className = "badge";
      stopBtn.disabled = false;
    }
  }

  function pollStatus() {
    if (!active || pollInFlight) return;
    pollInFlight = true;
    fetch(statusUrl, { cache: "no-store" })
      .then(function (resp) {
        if (resp.status === 404) {
          timerText.textContent = "00:00 left";
          stopPolling("Expired", "expired", "Pairing session expired.");
          return null;
        }
        if (!resp.ok) return null;
        return resp.json();
      })
      .then(function (data) {
        pollInFlight = false;
        if (data && active) applySnapshot(data);
      })
      .catch(function () {
        pollInFlight = false;
      });
  }

  soundBtn.addEventListener("click", function () {
    if (ensureAudio()) {
      soundBtn.textContent = "Sound alerts on";
      soundBtn.disabled = true;
      playAddedChime();
    } else {
      soundBtn.textContent = "Sound unavailable";
      soundBtn.disabled = true;
    }
  });

  function handleStopFailure() {
    if (!active) return;
    stopRequested = false;
    stopBtn.disabled = false;
    stopBtn.textContent = "Retry stop";
    stateBadge.textContent = "Stop failed";
    stateBadge.className = "badge stopping";
  }

  stopBtn.addEventListener("click", function () {
    if (!active) return;
    stopRequested = true;
    stopBtn.disabled = true;
    stateBadge.textContent = "Stopping...";
    stateBadge.className = "badge stopping";
    fetch(statusUrl, { method: "POST", cache: "no-store" })
      .then(function (resp) {
        if (resp.status === 404) {
          timerText.textContent = "00:00 left";
          stopPolling("Expired", "expired", "Pairing session expired.");
          return null;
        }
        if (!resp.ok) {
          handleStopFailure();
          return null;
        }
        return resp.json();
      })
      .then(function (data) {
        if (data) applySnapshot(data);
      })
      .catch(function () {
        handleStopFailure();
      });
  });

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible" && active) {
      requestWakeLock();
    }
  });

  requestWakeLock();
  pollStatus();
  pollTimer = setInterval(pollStatus, 2000);
})();
</script>
</body></html>"""


def _render_qr_page_html(svg_text: str, status_url: str | None) -> str:
    """Build QR page HTML using plain replacement to avoid f-string brace hazards."""
    if not status_url:
        return _QR_STATIC_HTML.replace("__QR_SVG__", svg_text)
    safe_url_json = json.dumps(status_url).replace("<", "\\u003c")
    return _QR_SESSION_HTML.replace("__QR_SVG__", svg_text).replace(
        "__STATUS_URL_JSON__", safe_url_json
    )


def _active_qr_session(token: str):
    """Return active session if neither QR_SESSIONS nor QR_STORE has expired."""
    entry = QR_STORE.get(token)
    if entry is not None and entry[1] < time.monotonic():
        QR_STORE.pop(token, None)
        remove_qr_session(token)
        return None
    return get_qr_session(token)


class OkamQrView(HomeAssistantView):
    """Serve a full-screen, high-contrast QR page for easy camera scanning."""

    url = f"/api/{DOMAIN}/qr/{{token}}"
    name = f"api:{DOMAIN}:qr"
    requires_auth = False

    async def get(self, request: web.Request, token: str) -> web.Response:
        clean = _clean_qr_token(token)
        entry = QR_STORE.get(clean)
        if entry is None or entry[1] < time.monotonic():
            _LOGGER.warning(
                "QR view miss for token=%r (stored=%d)", clean, len(QR_STORE)
            )
            if entry is not None:
                QR_STORE.pop(clean, None)
                remove_qr_session(clean)
            return web.Response(
                status=404,
                text="QR code expired. Generate a new one in Home Assistant.",
                headers=_QR_SECURITY_HEADERS,
            )
        session = get_qr_session(clean)
        if session is not None and session.state != STATE_RUNNING:
            drop_qr_svg(clean)
            return web.Response(
                status=404,
                text="QR code expired. Generate a new one in Home Assistant.",
                headers=_QR_SECURITY_HEADERS,
            )
        svg_text = entry[0].decode("utf-8")
        status_url = f"/api/{DOMAIN}/qr/{clean}/status" if session is not None else None
        html = _render_qr_page_html(svg_text, status_url)
        return web.Response(
            text=html,
            content_type="text/html",
            headers=_QR_SECURITY_HEADERS,
        )


class OkamQrStatusView(HomeAssistantView):
    """Serve coarse live status JSON and accept Stop for an active QR session."""

    url = f"/api/{DOMAIN}/qr/{{token}}/status"
    name = f"api:{DOMAIN}:qr:status"
    requires_auth = False

    async def get(self, request: web.Request, token: str) -> web.Response:
        clean = _clean_qr_token(token)
        session = _active_qr_session(clean)
        if session is None:
            return web.json_response(
                {"error": "expired"},
                status=404,
                headers=_QR_SECURITY_HEADERS,
            )
        return web.json_response(
            session.status_snapshot(),
            headers=_QR_SECURITY_HEADERS,
        )

    async def post(self, request: web.Request, token: str) -> web.Response:
        clean = _clean_qr_token(token)
        session = _active_qr_session(clean)
        if session is None:
            return web.json_response(
                {"error": "expired"},
                status=404,
                headers=_QR_SECURITY_HEADERS,
            )
        drop_qr_svg(clean)
        session.request_stop()
        return web.json_response(
            session.status_snapshot(),
            headers=_QR_SECURITY_HEADERS,
        )

ATTR_DIRECTION = "direction"
ATTR_SPEED = "speed"
ATTR_ONESTEP = "onestep"
ATTR_PRESET = "preset"
ATTR_AXIS = "axis"
ATTR_ENABLE = "enable"
ATTR_TEXT = "text"
ATTR_SHOW_TEXT = "show_text"
ATTR_SHOW_DATE = "show_date"
ATTR_TEXT_POSITION = "text_position"
ATTR_DATE_POSITION = "date_position"

PTZ_MOVE_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_DIRECTION): vol.In(["up", "down", "left", "right"]),
        vol.Optional(ATTR_SPEED, default=10): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=10)
        ),
        vol.Optional(ATTR_ONESTEP, default=False): cv.boolean,
        vol.Optional("panel_hold", default=False): cv.boolean,
    }
)
PTZ_STOP_SCHEMA = cv.make_entity_service_schema(
    {vol.Optional(ATTR_DIRECTION, default="up"): vol.In(["up", "down", "left", "right"])}
)
PRESET_SCHEMA = cv.make_entity_service_schema(
    {vol.Required(ATTR_PRESET): vol.All(vol.Coerce(int), vol.Range(min=1, max=5))}
)
PATROL_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_AXIS): vol.In(["horizontal", "vertical"]),
        vol.Required(ATTR_ENABLE): cv.boolean,
    }
)
CENTER_SCHEMA = cv.make_entity_service_schema({})
SET_OSD_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Optional(ATTR_TEXT): vol.All(cv.string, vol.Length(max=MAX_OSD_TEXT_LEN)),
        vol.Optional(ATTR_SHOW_TEXT): cv.boolean,
        vol.Optional(ATTR_SHOW_DATE): cv.boolean,
        vol.Optional(ATTR_TEXT_POSITION): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=3)
        ),
        vol.Optional(ATTR_DATE_POSITION): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=3)
        ),
    }
)


def _coordinator_for(hass: HomeAssistant, call: ServiceCall) -> OkamCoordinator:
    """Resolve the coordinator that owns the targeted entity."""
    entity_ids = call.data.get("entity_id") or []
    if isinstance(entity_ids, str):
        entity_ids = [entity_ids]
    if not entity_ids:
        raise HomeAssistantError("No entity targeted for the O-KAM service")
    registry = er.async_get(hass)
    entry = registry.async_get(entity_ids[0])
    if entry is None or entry.config_entry_id is None:
        raise HomeAssistantError(f"Unknown O-KAM entity: {entity_ids[0]}")
    config_entry = hass.config_entries.async_get_entry(entry.config_entry_id)
    if config_entry is None:
        raise HomeAssistantError(f"Config entry missing for {entity_ids[0]}")
    coordinator = config_entry.runtime_data
    if not isinstance(coordinator, OkamCoordinator):
        raise HomeAssistantError(f"Entity {entity_ids[0]} is not an O-KAM camera")
    return coordinator


def _configured_identities(entries) -> tuple[set[str], set[str]]:
    """Return (configured_hosts, configured_uids) across existing & ignored entries.

    PPPP fingerprints are added to ``uids`` strictly under the ``ppp:`` namespace
    so they can never collide with genuine HLP2P transport UIDs or VUIDs.
    """
    hosts: set[str] = set()
    uids: set[str] = set()
    for entry in entries:
        host = (entry.data.get(CONF_HOST) or "").strip()
        if host:
            hosts.add(host)
        for key in (CONF_TRANSPORT_UID, CONF_VUID):
            uid = (entry.data.get(key) or "").strip()
            if uid:
                uids.add(uid)
        ppp_key = format_pppp_fingerprint_key(entry.data.get(CONF_PPP_FINGERPRINT) or "")
        if ppp_key:
            uids.add(ppp_key)
        entry_uid = (getattr(entry, "unique_id", None) or "").strip()
        if entry_uid and entry_uid != FLEET_DISCOVERY_UNIQUE_ID:
            uids.add(entry_uid)
            if (
                not host
                and getattr(entry, "source", None) == "ignore"
                and not entry_uid.startswith("ppp:")
            ):
                hosts.add(entry_uid)
    return hosts, uids


def _configured_host_fingerprints(entries) -> dict[str, str]:
    """Return {host: ppp_fingerprint} for entries that have a stored fingerprint."""
    out: dict[str, str] = {}
    for entry in entries:
        if getattr(entry, "source", None) == "ignore":
            continue
        if (entry.data.get(CONF_TRANSPORT_UID) or "").strip():
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        fp = (entry.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        if host and fp:
            out[host] = fp
    return out


def _backfill_ppp_fingerprints(
    hass: HomeAssistant,
    entries,
    ppp_fingerprints: dict[str, str],
) -> int:
    """Persist observed PPPP fingerprints for active entries missing one (no reload).

    - Skips ignored, disabled, HLP2P, unloaded, and unhealthy entries so we
      never poison an offline/unreachable entry with another camera's fingerprint
      or trigger an entry reload.
    - Backfills only when the stored fingerprint is empty (no-op when matching).
    - When a non-empty stored fingerprint differs at the same IP, logs a warning
      (without the fingerprint value) and leaves the stored fingerprint intact so
      the new camera at that IP can be discovered/configured and the old camera
      retains its DHCP deduplication identity.
    """
    if not ppp_fingerprints:
        return 0
    updated = 0
    for entry in entries:
        if getattr(entry, "source", None) == "ignore":
            continue
        if getattr(entry, "disabled_by", None) is not None:
            continue
        if (entry.data.get(CONF_TRANSPORT_UID) or "").strip():
            continue
        host = (entry.data.get(CONF_HOST) or "").strip()
        observed = (ppp_fingerprints.get(host) or "").strip().lower()
        if not host or not observed:
            continue
        stored = (entry.data.get(CONF_PPP_FINGERPRINT) or "").strip().lower()
        if stored == observed:
            continue
        if stored:
            _LOGGER.warning(
                "PPPP discovery fingerprint at %s differs from configured entry "
                "(another camera may now hold this IP); keeping stored fingerprint",
                host,
            )
            continue
        coordinator = getattr(entry, "runtime_data", None)
        if coordinator is None or not callable(
            getattr(coordinator, "update_entry_without_reload", None)
        ):
            continue
        if getattr(coordinator, "last_update_success", True) is False:
            continue
        if getattr(coordinator, "_last_poll_failed", False) is True:
            continue
        power_state = getattr(coordinator, "power_state", None)
        if power_state is not None and power_state != CameraPowerState.AWAKE:
            continue
        _LOGGER.debug(
            "Backfilling PPPP discovery fingerprint for configured camera at %s",
            host,
        )
        new_data = {**entry.data, CONF_PPP_FINGERPRINT: observed}
        coordinator.update_entry_without_reload(data=new_data)
        updated += 1
    return updated


def _safe_discover_pppp(timeout: float = 2.0) -> list[str]:
    try:
        return discover(timeout)
    except OSError as err:
        _LOGGER.debug("LAN PPPP discovery scan failed: %s", err)
        return []


def _safe_discover_pppp_with_fingerprints(
    timeout: float = 2.0,
) -> tuple[list[str], dict[str, str]]:
    try:
        return discover_pppp_with_fingerprints(timeout)
    except OSError as err:
        _LOGGER.debug("LAN PPPP discovery scan failed: %s", err)
        return [], {}


def _safe_discover_pppp_with_details(
    timeout: float = 2.0,
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    try:
        return discover_pppp_with_details(timeout)
    except OSError as err:
        _LOGGER.debug("LAN PPPP discovery scan failed: %s", err)
        return [], {}, {}


def _safe_discover_hlp2p(timeout: float = 2.0) -> dict[str, str]:
    try:
        return discover_hlp2p(timeout)
    except OSError as err:
        _LOGGER.debug("LAN HLP2P discovery scan failed: %s", err)
        return {}


async def _async_discover_cameras(hass: HomeAssistant, _now=None) -> None:
    """Run PPPP + HLP2P discovery, filter configured entries, and collapse floods."""
    (pppp_hosts, pppp_fps, pppp_keys), hlp2p_uids = await asyncio.gather(
        hass.async_add_executor_job(_safe_discover_pppp_with_details, 2.0),
        hass.async_add_executor_job(_safe_discover_hlp2p, 2.0),
    )
    merged_hosts, merged_uids, merged_fps = merge_discovery_with_fingerprints(
        pppp_hosts, hlp2p_uids, pppp_fps
    )
    entries = list(hass.config_entries.async_entries(DOMAIN))
    configured_hosts, configured_uids = _configured_identities(entries)
    configured_host_fps = _configured_host_fingerprints(entries)
    unknown_hosts, unknown_uids, unknown_fps = filter_unconfigured_with_fingerprints(
        merged_hosts,
        merged_uids,
        configured_hosts,
        configured_uids,
        ppp_fingerprints=merged_fps,
        configured_host_fps=configured_host_fps,
    )
    _backfill_ppp_fingerprints(hass, entries, merged_fps)
    if not unknown_hosts:
        return
    unknown_keys = {
        host: pppp_keys[host]
        for host in unknown_hosts
        if host not in unknown_uids and pppp_keys.get(host)
    }
    if len(unknown_hosts) >= FLEET_DISCOVERY_THRESHOLD:
        fleet_data = {
            DISCOVERY_FLEET: True,
            DISCOVERY_HOSTS: unknown_hosts,
            DISCOVERY_HLP2P_UIDS: unknown_uids,
        }
        if unknown_fps:
            fleet_data[DISCOVERY_PPP_FINGERPRINTS] = unknown_fps
        if unknown_keys:
            fleet_data[DISCOVERY_PPP_KEYS] = unknown_keys
        discovery_flow.async_create_flow(
            hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data=fleet_data,
        )
        return
    for host in unknown_hosts:
        uid = unknown_uids.get(host, "")
        fp = "" if uid else unknown_fps.get(host, "")
        p2p_key = "" if uid else unknown_keys.get(host, "")
        flow_data = {CONF_HOST: host}
        if uid:
            flow_data[CONF_TRANSPORT_UID] = uid
        elif fp:
            flow_data[CONF_PPP_FINGERPRINT] = fp
        if p2p_key and p2p_key != DEFAULT_P2P_KEY:
            flow_data[CONF_P2P_KEY] = p2p_key
        discovery_flow.async_create_flow(
            hass,
            DOMAIN,
            context={"source": SOURCE_INTEGRATION_DISCOVERY},
            data=flow_data,
        )


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the O-KAM services."""

    async def handle_ptz_move(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        direction = call.data[ATTR_DIRECTION]
        speed = call.data[ATTR_SPEED]
        onestep = call.data[ATTR_ONESTEP]
        await coordinator.async_ptz_service_move(
            direction, speed, onestep, panel_hold=call.data.get("panel_hold", False)
        )

    async def handle_ptz_stop(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        await coordinator.async_ptz_service_stop(call.data[ATTR_DIRECTION])

    async def handle_preset(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Presets require Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode)."
            )
        action = "goto" if call.service == "preset_goto" else "set"
        preset = call.data[ATTR_PRESET]
        await coordinator.async_command(lambda client, session: client.preset(
            session, action, preset), motor=action == "goto")

    async def handle_patrol(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Patrol requires Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode)."
            )
        axis = call.data[ATTR_AXIS]
        enable = call.data[ATTR_ENABLE]
        await coordinator.async_command(lambda client, session: client.patrol(
            session, axis, enable), motor=enable)

    async def handle_center(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        if coordinator.is_coexist:
            raise HomeAssistantError(
                "Center/calibrate requires Full Local or Keep app + all controls mode (unavailable in Keep app + video & PTZ no-login mode)."
            )
        await coordinator.async_command(lambda client, session: client.ptz_center(session), motor=True)

    async def handle_set_osd(call: ServiceCall) -> None:
        coordinator = _coordinator_for(hass, call)
        await coordinator.async_set_osd(
            text=call.data.get(ATTR_TEXT),
            show_text=call.data.get(ATTR_SHOW_TEXT),
            show_date=call.data.get(ATTR_SHOW_DATE),
            text_position=call.data.get(ATTR_TEXT_POSITION),
            date_position=call.data.get(ATTR_DATE_POSITION),
        )

    ensure_qr_view(hass)
    await async_register_sidebar_panel(hass)

    hass.services.async_register(
        DOMAIN, "ptz_move", handle_ptz_move, schema=PTZ_MOVE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "ptz_stop", handle_ptz_stop, schema=PTZ_STOP_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "preset_goto", handle_preset, schema=PRESET_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "preset_set", handle_preset, schema=PRESET_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "patrol", handle_patrol, schema=PATROL_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "center", handle_center, schema=CENTER_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, "set_osd", handle_set_osd, schema=SET_OSD_SCHEMA
    )

    async def _run_discovery(_now=None) -> None:
        await _async_discover_cameras(hass, _now)

    hass.async_create_task(_run_discovery())
    async_track_time_interval(
        hass, _run_discovery, datetime.timedelta(minutes=15)
    )
    return True


def _remove_retired_entity_registry_entries(hass: HomeAssistant, entry_id: str) -> None:
    """Remove entity registry entries for retired hue and zoom controls."""
    try:
        reg = er.async_get(hass)
        entries = list(er.async_entries_for_config_entry(reg, entry_id))
    except Exception as err:
        _LOGGER.debug("Skipping retired entity cleanup for %s: %s", entry_id, err)
        return
    for ent in entries:
        if ent.unique_id and ent.unique_id.endswith(_RETIRED_ENTITY_SUFFIXES):
            reg.async_remove(ent.entity_id)


async def _async_cleanup_failed_setup(
    hass: HomeAssistant, coordinator: OkamCoordinator
) -> None:
    """Stop background tasks/detection and close coordinator after failed setup."""
    start_task = getattr(coordinator, "detection_start_task", None)
    if start_task is not None:
        coordinator.detection_start_task = None
        if not start_task.done():
            start_task.cancel()
        try:
            await start_task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - preserve original setup exception
            _LOGGER.debug("Ignoring detection start task error during setup cleanup")
    mgr = getattr(coordinator, "detection_manager", None)
    if mgr is not None:
        coordinator.detection_manager = None
        try:
            await mgr.async_stop()
        except Exception:  # noqa: BLE001 - preserve original setup exception
            _LOGGER.debug("Ignoring detection manager stop error during setup cleanup")
    try:
        add_exec = getattr(hass, "async_add_executor_job", None)
        if callable(add_exec):
            res = add_exec(coordinator.close)
            if inspect.isawaitable(res):
                await res
            else:
                coordinator.close()
        else:
            coordinator.close()
    except Exception:  # noqa: BLE001 - preserve original setup exception
        _LOGGER.debug("Ignoring coordinator close error during setup cleanup")


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    setup_data, setup_options = entry.data, entry.options
    user_id = entry.data[CONF_USER_ID]
    is_coexist = not bool(user_id)
    owner_password = (
        entry.options.get(CONF_RTSP_PASSWORD)
        or entry.data[CONF_OWNER_PASSWORD]
        if is_coexist
        else entry.data[CONF_OWNER_PASSWORD]
    )
    creds = Credentials(
        host=entry.data[CONF_HOST],
        owner_password=owner_password,
        user_id=user_id,
        login_token=(
            entry.options.get(CONF_LOGIN_TOKEN)
            or entry.data.get(CONF_LOGIN_TOKEN, "")
        ),
        device_password=entry.data.get(CONF_DEVICE_PASSWORD, "888888"),
        vuid=entry.data.get(CONF_VUID, ""),
        transport_uid=entry.data.get(CONF_TRANSPORT_UID, ""),
        p2p_key=normalize_p2p_key(entry.data.get(CONF_P2P_KEY)),
    )
    coordinator = OkamCoordinator(hass, entry, creds)
    forwarded = False
    try:
        async with _get_boot_refresh_semaphore(hass):
            try:
                await coordinator.async_config_entry_first_refresh()
            except ConfigEntryNotReady:
                if (
                    not isinstance(entry.data, Mapping)
                    or entry.data.get(CONF_IS_LOW_POWER) is not True
                ):
                    raise
                _LOGGER.info(
                    "Low-power camera %s did not respond during startup; "
                    "continuing in sleeping state",
                    entry.title or creds.host,
                )
                coordinator.last_update_success = False
                if hasattr(coordinator, "_last_poll_failed"):
                    coordinator._last_poll_failed = True
                if hasattr(coordinator, "power_state"):
                    coordinator.power_state = CameraPowerState.SLEEPING

        pending = recovery.record_path(hass, creds.host)
        if pending is not None and not is_coexist:
            try:
                await hass.async_add_executor_job(
                    recovery.retire, pending, creds,
                    setup_data.get(CONF_PPP_FINGERPRINT, ""), setup_data.get(CONF_RTSP_PASSWORD, ""),
                    entry.entry_id, setup_data, setup_options,
                )
            except (OSError, recovery.RecoveryError):
                _LOGGER.warning("Could not retire a camera recovery record")
        entry.runtime_data = coordinator
        entry.async_on_unload(entry.add_update_listener(_async_update_listener))

        local_detection_enabled = (
            not coordinator.is_coexist
            and bool(entry.options.get(CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION))
        )
        platforms = list(COEXIST_PLATFORMS if coordinator.is_coexist else PLATFORMS)
        if not coordinator.is_coexist:
            platforms.extend([Platform.BINARY_SENSOR, Platform.IMAGE])
        coordinator.platforms = list(platforms)

        _remove_retired_entity_registry_entries(hass, entry.entry_id)
        await async_register_sidebar_panel(hass)

        reg = er.async_get(hass)
        if coordinator.is_coexist:
            # Remove stale full-local entities if this entry switched from full-local
            # to Keep-App coexistence mode so the device page has no ghost entities.
            for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
                uid = ent.unique_id or ""
                keep = (
                    ent.domain in ("camera", "text")
                    or (
                        ent.domain == "sensor"
                        and not uid.endswith(
                            (
                                "_wifi_network",
                                "_wifi_rssi",
                                "_main_bitrate",
                                "_main_fps",
                                "_sub_bitrate",
                                "_sub_fps",
                            )
                        )
                    )
                    or (
                        ent.domain == "button"
                        and uid.endswith(_COEXIST_BUTTON_SUFFIXES)
                    )
                )
                if not keep:
                    reg.async_remove(ent.entity_id)
        else:
            # Remove retired switch entities replaced by select entities.
            for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
                if ent.domain == "switch" and (ent.unique_id or "").endswith(
                    ("_ircut", "_local_detection")
                ):
                    reg.async_remove(ent.entity_id)

        has_persisted_detection = (
            CONF_EVENT_TOKEN in entry.data or CONF_DETECTION_BASELINE in entry.data
        )
        if not coordinator.is_coexist:
            mgr = LocalDetectionManager(hass, entry, coordinator)
            coordinator.detection_manager = mgr
            entry.async_on_unload(coordinator.async_add_listener(mgr.on_coordinator_update))
        elif has_persisted_detection:
            # Switched to coexist: clean up camera state.
            mgr = LocalDetectionManager(hass, entry, coordinator)
            await mgr.async_uninstall()

        forwarded = True
        await hass.config_entries.async_forward_entry_setups(entry, platforms)
        if coordinator.detection_manager is not None:
            if entry.data.get(CONF_RESTORE_PENDING):
                if await coordinator.detection_manager.async_uninstall():
                    await coordinator.async_update_options_without_reload({CONF_LOCAL_DETECTION: False})
            elif local_detection_enabled:
                mgr = coordinator.detection_manager
                if hasattr(mgr, "mark_starting"):
                    mgr.mark_starting()
                jitter = _boot_detection_jitter_seconds(entry, creds.vuid)

                def _should_start() -> bool:
                    stopped = getattr(mgr, "is_stopped", getattr(mgr, "_stopped", False))
                    return (
                        coordinator.detection_manager is mgr
                        and not stopped
                        and bool(
                            entry.options.get(
                                CONF_LOCAL_DETECTION, DEFAULT_LOCAL_DETECTION
                            )
                        )
                    )

                async def _async_start_detection_bg() -> None:
                    try:
                        if jitter > 0:
                            await asyncio.sleep(jitter)
                        if not _should_start():
                            return
                        async with _get_boot_detection_semaphore(hass):
                            if not _should_start():
                                return
                            await mgr.async_start()
                    except asyncio.CancelledError:
                        return
                    finally:
                        if coordinator.detection_start_task is asyncio.current_task():
                            coordinator.detection_start_task = None

                start_task = _create_entry_background_task(
                    hass,
                    entry,
                    _async_start_detection_bg(),
                    name=f"okam_boot_detection_{entry.entry_id}",
                )
                coordinator.detection_start_task = start_task

                def _cancel_detection_start() -> None:
                    if not start_task.done():
                        start_task.cancel()

                entry.async_on_unload(_cancel_detection_start)
            elif has_persisted_detection:
                await coordinator.detection_manager.async_uninstall()
    except BaseException:
        if forwarded:
            try:
                if await hass.config_entries.async_unload_platforms(entry, platforms):
                    coordinator.platforms = []
                else:
                    _LOGGER.error("Platform rollback was incomplete")
            except Exception:
                _LOGGER.exception("Failed to unload platforms during setup rollback")
        await _async_cleanup_failed_setup(hass, coordinator)
        raise
    return True


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload integration when options (e.g. RTSP password or go2rtc URL) change."""
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is not None and coordinator.consume_suppress_reload():
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator: OkamCoordinator = entry.runtime_data
    # Cancel any in-flight wake first so it cannot refresh or update
    # listeners while platforms unload underneath it.
    wake_task = getattr(coordinator, "_wake_task", None)
    if wake_task is not None and not wake_task.done():
        wake_task.cancel()
        try:
            await wake_task
        except asyncio.CancelledError:
            pass
        if getattr(coordinator, "_wake_task", None) is wake_task:
            coordinator._wake_task = None
    platforms = coordinator.platforms or PLATFORMS
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)
    if not unload_ok:
        return False
    stop_panel = getattr(coordinator, "async_stop_panel_on_unload", None)
    retry_panel_stop = stop_panel is not None and await stop_panel() is False
    start_task = getattr(coordinator, "detection_start_task", None)
    if start_task is not None:
        coordinator.detection_start_task = None
        if not start_task.done():
            start_task.cancel()
        try:
            await start_task
        except asyncio.CancelledError:
            pass
    if coordinator.detection_manager is not None:
        await coordinator.detection_manager.async_stop()
        coordinator.detection_manager = None
    if retry_panel_stop:
        return await coordinator.async_close_with_pending_stop()
    await hass.async_add_executor_job(coordinator.close)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Best-effort cleanup of `/tmp/push.ini` and baseline when entry is deleted."""
    # Drop a staged recovery record whose credentials match this entry: the
    # rotation was persisted, so keeping it would lock this IP into recovery
    # forever now that the entry is gone. A genuinely unpersisted rotation
    # (credentials differ) is kept for manual recovery.
    host = entry.data.get(CONF_HOST, "") if isinstance(entry.data, Mapping) else ""
    pending = recovery.record_path(hass, host) if host else None
    if pending is not None:
        options_login = (
            entry.options.get(CONF_LOGIN_TOKEN)
            if isinstance(entry.options, Mapping)
            else None
        )
        await hass.async_add_executor_job(
            recovery.discard_if_matches, pending,
            owner_password=(
                entry.data.get(CONF_OWNER_PASSWORD) if isinstance(entry.data, Mapping) else None
            ),
            login_token=options_login or (
                entry.data.get(CONF_LOGIN_TOKEN) if isinstance(entry.data, Mapping) else None
            ),
        )
    has_persisted_detection = (
        CONF_EVENT_TOKEN in entry.data or CONF_DETECTION_BASELINE in entry.data
    )
    if not has_persisted_detection:
        return
    user_id = entry.data.get(CONF_USER_ID, "")
    if not user_id:
        return
    creds = Credentials(
        host=entry.data[CONF_HOST],
        owner_password=entry.data[CONF_OWNER_PASSWORD],
        user_id=user_id,
        login_token=(
            entry.options.get(CONF_LOGIN_TOKEN)
            or entry.data.get(CONF_LOGIN_TOKEN, "")
        ),
        device_password=entry.data.get(CONF_DEVICE_PASSWORD, "888888"),
        vuid=entry.data.get(CONF_VUID, ""),
        transport_uid=entry.data.get(CONF_TRANSPORT_UID, ""),
        p2p_key=normalize_p2p_key(entry.data.get(CONF_P2P_KEY)),
    )
    coordinator = OkamCoordinator(hass, entry, creds)
    try:
        mgr = LocalDetectionManager(hass, entry, coordinator)
        await mgr.async_uninstall()
    finally:
        await hass.async_add_executor_job(coordinator.close)
