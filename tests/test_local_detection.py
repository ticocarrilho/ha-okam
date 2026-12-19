"""Unit tests for Plan v2 local motion detection (mocked only, no camera contact)."""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import importlib.util
import json
import logging
import re
import shlex
import struct
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

_INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.event_parser import parse_event_parts  # noqa: E402
from okam.push_ini import (  # noqa: E402
    GUARD_REPORT_INI_PATH,
    PUSH_INI_PATH,
    PUSH_PLAN1_ALL_DAY,
    PUSH_PLAN_ENABLE_HUMANOID,
    PUSH_SERVER_INI_PATH,
    PUSH_SERVER_URL_OFFSET,
    TIMING_PLAN1_ENABLE_OFFSET,
    TIMING_PLAN1_WORD_OFFSET,
    MinimalTelnetClient,
    PushIniError,
    build_push_ini_bytes,
    build_push_url,
    install_push_ini,
    is_push_server_configured,
    parse_push_plan_vars,
    parse_timing_plan_baseline,
    remove_push_ini,
    run_guarded_telnet_cycle,
)
from okam.session import Credentials, OkamError  # noqa: E402

# ---------------------------------------------------------------------------
# Lightweight stubs so HA-dependent modules load in CI without HA or aiohttp.
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status: int = 200, body: bytes = b"", headers=None) -> None:
        self.status = status
        self.body = body
        self.headers = dict(headers or {})


class _FakePart:
    def __init__(self, name: str | None, data: bytes, chunk_size: int = 65536) -> None:
        self.name = name
        self._data = data
        self._pos = 0
        self._chunk_size = chunk_size

    async def read_chunk(self, size: int = 65536) -> bytes:
        if self._pos >= len(self._data):
            return b""
        step = min(size, self._chunk_size)
        chunk = self._data[self._pos : self._pos + step]
        self._pos += len(chunk)
        return chunk


class _FakeMultipartReader:
    def __init__(self, parts: list[tuple[str | None, bytes]], chunk_size: int = 65536) -> None:
        self._parts = list(parts)
        self._idx = 0
        self._chunk_size = chunk_size

    async def next(self):
        if self._idx >= len(self._parts):
            return None
        name, data = self._parts[self._idx]
        self._idx += 1
        return _FakePart(name, data, chunk_size=self._chunk_size)


class _FakeRequest:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        remote: str = "198.51.100.10",
        parts: list[tuple[str | None, bytes]] | None = None,
        multipart_error: Exception | None = None,
        chunk_size: int = 65536,
    ) -> None:
        self.headers = dict(headers or {})
        self.remote = remote
        self._parts = parts if parts is not None else []
        self._multipart_error = multipart_error
        self._chunk_size = chunk_size

    async def multipart(self):
        if self._multipart_error is not None:
            raise self._multipart_error
        return _FakeMultipartReader(self._parts, chunk_size=self._chunk_size)


def _load_ha_modules():
    """Load event_receiver and local_detection with minimal HA/aiohttp stubs."""
    aiohttp_mod = types.ModuleType("aiohttp")
    web_mod = types.ModuleType("aiohttp.web")
    web_mod.Response = _FakeResponse
    web_mod.Request = object
    web_mod.Application = object
    web_mod.AppRunner = object
    web_mod.TCPSite = object
    aiohttp_mod.web = web_mod

    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.HomeAssistantView = type("HomeAssistantView", (), {})
    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_ir = types.ModuleType("homeassistant.helpers.issue_registry")
    ha_ir.IssueSeverity = types.SimpleNamespace(WARNING="warning", ERROR="error")
    ha_ir.async_create_issue = MagicMock()
    ha_ir.async_delete_issue = MagicMock()
    ha_net = types.ModuleType("homeassistant.helpers.network")
    ha_net.NoURLAvailableError = RuntimeError
    ha_net.get_url = MagicMock(return_value="http://198.51.100.1:8123")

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
        "aiohttp": aiohttp_mod,
        "aiohttp.web": web_mod,
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.http": ha_http,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.issue_registry": ha_ir,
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
        _load("custom_components.okam_local.okam.event_parser", "okam/event_parser.py")
        _load("custom_components.okam_local.okam.push_ini", "okam/push_ini.py")
        ev_mod = _load("custom_components.okam_local.event_receiver", "event_receiver.py")
        ld_mod = _load("custom_components.okam_local.local_detection", "local_detection.py")
    return ev_mod, ld_mod, ha_ir


# ---------------------------------------------------------------------------
# Fake telnet & CGI helpers
# ---------------------------------------------------------------------------


class _FakeTelnet:
    def __init__(self, files: dict[str, bytes] | None = None, *, empty_read_once: bool = False, fail_write: Exception | None = None):
        self.files = dict(files or {})
        self.empty_read_once = empty_read_once
        self.fail_write = fail_write
        self.closed = False
        self.writes: list[tuple[str, bytes]] = []
        self.removes: list[str] = []

    def read_file(self, path: str) -> bytes | None:
        if self.empty_read_once:
            self.empty_read_once = False
            return b""
        return self.files.get(path)

    def write_file_atomic(self, path: str, payload: bytes) -> None:
        if self.fail_write is not None:
            raise self.fail_write
        self.files[path] = payload
        self.writes.append((path, payload))

    def remove_file(self, path: str) -> None:
        self.removes.append(path)
        self.files.pop(path, None)

    def file_exists(self, path: str) -> bool:
        return path in self.files

    def close(self) -> None:
        self.closed = True


class _FakeClient:
    def __init__(self, host: str = "198.51.100.10") -> None:
        self.creds = Credentials(host=host, owner_password="pw", user_id="123456")
        self.telnet_calls: list[bool] = []
        self.push_plan_reads = 0
        self.push_plan_response: dict[str, str] = {"result": "0", "motion_push_enable": "5", "motion_push_plan1": str(PUSH_PLAN1_ALL_DAY)}
        self.push_plan_writes: list[tuple[int, int]] = []
        self.probe_calls: list[int] = []
        self.fail_telnet_disable_times = 0
        self.on_probe = None

    def telnet(self, session, enable: bool) -> None:
        self.telnet_calls.append(enable)
        if not enable and self.fail_telnet_disable_times > 0:
            self.fail_telnet_disable_times -= 1
            raise OkamError("transient disable error")

    def get_push_plan(self, session) -> dict[str, str]:
        self.push_plan_reads += 1
        return dict(self.push_plan_response)

    def set_push_plan(self, session, enable: int, plan1: int) -> None:
        self.push_plan_writes.append((enable, plan1))
        self.push_plan_response = {
            "result": "0",
            "motion_push_enable": str(enable),
            "motion_push_plan1": str(plan1),
        }

    def trigger_alarm_probe(self, session, alarm_type: int = 10, idflag: int = 8103) -> None:
        self.probe_calls.append(alarm_type)
        if self.on_probe is not None:
            self.on_probe()


class _FakeEntry:
    def __init__(self, entry_id: str = "entry-1", data=None, options=None) -> None:
        self.entry_id = entry_id
        self.data = dict(data or {})
        self.options = dict(options or {})


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict = {}
        self.http = types.SimpleNamespace(ssl_certificate=None, server_port=8123, register_view=MagicMock())
        self.config_entries = types.SimpleNamespace(async_update_entry=self._update_entry)
        self._tasks: list[asyncio.Task] = []
        self._background_task_names: list[str] = []

    def _update_entry(self, entry: _FakeEntry, *, data=None, options=None) -> None:
        if data is not None:
            entry.data = dict(data)
        if options is not None:
            entry.options = dict(options)

    def async_create_task(self, coro, name: str | None = None):
        task = asyncio.create_task(coro, name=name)
        self._tasks.append(task)
        return task

    def async_create_background_task(self, coro, name: str):
        self._background_task_names.append(name)
        task = asyncio.create_task(coro, name=name)
        self._tasks.append(task)
        return task


class _FakeCoordinator:
    def __init__(self, client: _FakeClient, *, is_coexist: bool = False) -> None:
        self.creds = client.creds
        self.client = client
        self.is_coexist = is_coexist
        self.last_update_success = True
        self.data = types.SimpleNamespace(status={"alarm_motion_armed": "1"})

    async def async_call(self, fn):
        return fn(self.client, object())


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestEventParser(unittest.TestCase):
    def test_cloud_arm_natural_event_and_fake_gzip_jpeg(self) -> None:
        notice = json.dumps({"type": "10", "action": "41", "did": "CAM123"}).encode()
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 50
        ev = parse_event_parts([("notice", notice), ("file", jpeg)])
        self.assertEqual(ev.arm_mode, "cloud")
        self.assertEqual(ev.event_type, "10")
        self.assertEqual(ev.action, "41")
        self.assertFalse(ev.is_probe)
        self.assertTrue(ev.has_jpeg)
        self.assertEqual(ev.file_size, len(jpeg))

    def test_cloud_arm_synthetic_probe_action_40(self) -> None:
        notice = json.dumps({"type": 10, "action": 40}).encode()
        ev = parse_event_parts([("notice", notice)])
        self.assertEqual(ev.arm_mode, "cloud")
        self.assertEqual(ev.action, "40")
        self.assertTrue(ev.is_probe)

    def test_nvr_arm_dual_schema_and_secret_parts_ignored(self) -> None:
        parts = [
            ("x:type", b"10"),
            ("x:action", b"41"),
            ("x:date", b"2026-12-19"),
            ("x:timeMS", b"123456"),
            ("x:channel", b"0"),
            ("x:payload", b"{}"),
            ("x:file_id", b"abc"),
            ("key", b"SUPER_SECRET_KEY"),
            ("token", b"SUPER_SECRET_TOKEN" * 20),
            ("file", b"\xff\xd8\xff\xd9"),
        ]
        ev = parse_event_parts(parts)
        self.assertEqual(ev.arm_mode, "nvr")
        self.assertEqual(ev.event_type, "10")
        self.assertEqual(ev.action, "41")
        self.assertFalse(ev.is_probe)
        self.assertTrue(ev.has_jpeg)
        self.assertEqual(ev.file_size, 4)
        self.assertNotIn("SUPER_SECRET", repr(ev))

    def test_nvr_arm_probe_action_40(self) -> None:
        ev = parse_event_parts([("x:type", b"10"), ("x:action", b"40")])
        self.assertEqual(ev.arm_mode, "nvr")
        self.assertTrue(ev.is_probe)

    def test_malformed_inputs_never_crash(self) -> None:
        self.assertEqual(parse_event_parts([]).arm_mode, "unknown")
        ev1 = parse_event_parts([("notice", b"{not-json")])
        self.assertEqual(ev1.arm_mode, "cloud")
        self.assertIsNone(ev1.action)
        self.assertFalse(ev1.is_probe)

        ev2 = parse_event_parts([("notice", b"[1,2,3]"), ("file", b"")])
        self.assertIsNone(ev2.action)
        self.assertFalse(ev2.has_jpeg)
        self.assertEqual(ev2.file_size, 0)

        ev3 = parse_event_parts([("weird", b"hello"), ("file", b"NOTJPEG")])
        self.assertEqual(ev3.arm_mode, "unknown")
        self.assertFalse(ev3.has_jpeg)


class TestPushIni(unittest.TestCase):
    def test_build_push_url_and_lf_only_bytes(self) -> None:
        tok = "a" * 32
        url = build_push_url("198.51.100.5", 8123, tok)
        self.assertTrue(url.startswith("http://198.51.100.5:8123/api/okam_local/event/"))
        raw = build_push_ini_bytes(url)
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn(b"\r", raw)
        self.assertEqual(raw[:-1].decode("ascii"), url)
        self.assertGreaterEqual(len(raw), 12)
        self.assertLessEqual(len(raw), 128)

    def test_rejects_https_crlf_and_length_bounds(self) -> None:
        with self.assertRaises(ValueError):
            build_push_ini_bytes("https://198.51.100.5:8123/api/okam_local/event/" + "a" * 32)
        with self.assertRaises(ValueError):
            build_push_ini_bytes("http://a")  # len 8 < 11
        with self.assertRaises(ValueError):
            build_push_ini_bytes("http://" + "x" * 121)  # len 128 > 127
        with self.assertRaises(ValueError):
            build_push_ini_bytes("http://198.51.100.5:8123/ok\r\n")
        with self.assertRaises(ValueError):
            build_push_url("2001:db8::" + "1" * 100, 8123, "a" * 32)

    def test_parse_push_plan_and_timing_baseline(self) -> None:
        # Live ZH161 cmd=2017&command=11 readback key shape
        self.assertEqual(
            parse_push_plan_vars({"motion_push_enable": "5", "motion_push_plan1": "2144989184"}),
            (5, 2144989184),
        )
        self.assertEqual(parse_push_plan_vars({"motion_push_enable": "1"}), (1, None))
        self.assertEqual(parse_push_plan_vars({"motion_push_enable": "0"}), (0, None))
        self.assertEqual(parse_push_plan_vars({"motion_push_enable": "255"}), (255, None))
        # Legacy/write-side key shape still supported
        self.assertEqual(
            parse_push_plan_vars({"motion_push_plan_enable": "5", "motion_push_plan1": "2144989184"}),
            (5, 2144989184),
        )
        self.assertEqual(parse_push_plan_vars({"motion_push_plan_enable": "1"}), (1, None))
        # Deterministic precedence: live key wins when both keys are present (even if invalid)
        self.assertEqual(
            parse_push_plan_vars(
                {
                    "motion_push_enable": "1",
                    "motion_push_plan_enable": "5",
                    "motion_push_plan1": "2144989184",
                }
            ),
            (1, 2144989184),
        )
        self.assertIsNone(
            parse_push_plan_vars(
                {"motion_push_enable": "bad", "motion_push_plan_enable": "5"}
            )
        )
        # Missing or None live key falls back to legacy key
        self.assertEqual(
            parse_push_plan_vars(
                {"motion_push_enable": None, "motion_push_plan_enable": "5"}  # type: ignore[dict-item]
            ),
            (5, None),
        )
        # Conservative None on missing / unparseable / out-of-range
        self.assertIsNone(parse_push_plan_vars({"result": "0"}))
        self.assertIsNone(parse_push_plan_vars({"motion_push_enable": "bad"}))
        self.assertIsNone(parse_push_plan_vars({"motion_push_enable": ""}))
        self.assertIsNone(parse_push_plan_vars({"motion_push_enable": "-1"}))
        self.assertIsNone(parse_push_plan_vars({"motion_push_enable": "256"}))
        self.assertIsNone(parse_push_plan_vars({"motion_push_plan_enable": "bad"}))

        buf = bytearray(800)
        struct.pack_into("<I", buf, TIMING_PLAN1_ENABLE_OFFSET, 1)
        struct.pack_into("<I", buf, TIMING_PLAN1_WORD_OFFSET, 123456)
        self.assertEqual(
            parse_timing_plan_baseline(bytes(buf)),
            {"motion_push_plan_enable": 1, "motion_push_plan1": 123456},
        )
        self.assertIsNone(parse_timing_plan_baseline(b"short"))

    def test_push_server_configured_precheck(self) -> None:
        self.assertIsNone(is_push_server_configured(None, None))
        empty_ps = b"\x00" * 0x188
        self.assertFalse(is_push_server_configured(empty_ps, b""))
        full_ps = bytearray(0x188)
        full_ps[PUSH_SERVER_URL_OFFSET : PUSH_SERVER_URL_OFFSET + 14] = b"http://example"
        self.assertTrue(is_push_server_configured(bytes(full_ps), None))
        self.assertTrue(is_push_server_configured(empty_ps, b"http://guard.local/"))

    def test_install_push_ini_fresh_cycle_retry_on_empty_readback(self) -> None:
        url = build_push_url("198.51.100.5", 8123, "b" * 32)
        expected = (url + "\n").encode("ascii")
        client = _FakeClient()
        shared_files: dict[str, bytes] = {}
        created: list[_FakeTelnet] = []

        def _factory(_host: str) -> _FakeTelnet:
            # First cycle returns empty readback artifact; second cycle sees exact bytes.
            tn = _FakeTelnet(shared_files, empty_read_once=(len(created) == 0))
            tn.files = shared_files
            created.append(tn)
            return tn

        res = install_push_ini(
            client,
            object(),
            url,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            sleep_fn=lambda _s: None,
        )
        self.assertTrue(res.ok)
        self.assertTrue(res.verified_on_retry_cycle)
        self.assertTrue(res.port23_closed)
        self.assertEqual(res.sha256, hashlib.sha256(expected).hexdigest())
        self.assertEqual(shared_files[PUSH_INI_PATH], expected)
        # 2 guarded cycles: enable+disable each time
        self.assertEqual(client.telnet_calls, [True, False, True, False])

    def test_install_push_ini_always_disables_telnet_on_failure(self) -> None:
        url = build_push_url("198.51.100.5", 8123, "c" * 32)
        client = _FakeClient()
        client.fail_telnet_disable_times = 1

        def _factory(_host: str) -> _FakeTelnet:
            return _FakeTelnet(fail_write=OSError("disk error"))

        res = install_push_ini(
            client,
            object(),
            url,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            sleep_fn=lambda _s: None,
        )
        self.assertFalse(res.ok)
        self.assertEqual(client.telnet_calls, [True, False, False])

    def test_guarded_cycle_reports_port23_open(self) -> None:
        client = _FakeClient()
        result, closed = run_guarded_telnet_cycle(
            client,
            object(),
            lambda _tn: "done",
            telnet_factory=lambda _h: _FakeTelnet(),
            port_check=lambda _h, _p: True,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(result, "done")
        self.assertFalse(closed)

    def test_remove_push_ini(self) -> None:
        client = _FakeClient()
        shared = {PUSH_INI_PATH: b"http://198.51.100.5:8123/api/okam_local/event/x\n"}

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet()
            tn.files = shared
            return tn

        res = remove_push_ini(
            client,
            object(),
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            sleep_fn=lambda _s: None,
        )
        self.assertTrue(res.ok)
        self.assertNotIn(PUSH_INI_PATH, shared)
        self.assertEqual(client.telnet_calls, [True, False])


class TestEventDispatcherSecurity(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ev_mod, cls.ld_mod, cls.ha_ir = _load_ha_modules()

    def _make_dispatcher(self, *, max_body_bytes: int = 2 * 1024 * 1024):
        events = []
        disp = self.ev_mod.EventDispatcher(max_body_bytes=max_body_bytes, read_timeout=2.0)
        disp.register(
            self.ev_mod.TokenRegistration(
                entry_id="e1",
                token="t" * 32,
                expected_host="198.51.100.10",
                strict_peer=False,
                on_event=events.append,
            )
        )
        return disp, events

    async def test_token_and_proxy_headers_rejected(self) -> None:
        disp, events = self._make_dispatcher()
        # Wrong token -> 404
        req_bad = _FakeRequest(parts=[("x:action", b"41")])
        resp = await disp.handle_request(req_bad, "x" * 32)
        self.assertEqual(resp.status, 404)
        self.assertEqual(resp.headers.get("Content-Length"), "0")

        # Proxy headers -> 403 (case-insensitive)
        for hdr in ("X-Forwarded-For", "cf-connecting-ip", "Forwarded"):
            req_p = _FakeRequest(headers={hdr: "203.0.113.99"}, parts=[("x:action", b"41")])
            resp_p = await disp.handle_request(req_p, "t" * 32)
            self.assertEqual(resp_p.status, 403)
        self.assertEqual(events, [])

    async def test_strict_peer_check(self) -> None:
        events = []
        disp = self.ev_mod.EventDispatcher()
        disp.register(
            self.ev_mod.TokenRegistration(
                entry_id="e1",
                token="s" * 32,
                expected_host="198.51.100.10",
                strict_peer=True,
                on_event=events.append,
            )
        )
        resp_bad = await disp.handle_request(_FakeRequest(remote="198.51.100.99"), "s" * 32)
        self.assertEqual(resp_bad.status, 403)
        resp_ok = await disp.handle_request(
            _FakeRequest(remote="198.51.100.10", parts=[("x:action", b"41")]), "s" * 32
        )
        self.assertEqual(resp_ok.status, 200)
        self.assertEqual(len(events), 1)

    async def test_body_cap_header_and_streaming(self) -> None:
        disp, events = self._make_dispatcher(max_body_bytes=1024)
        # Header cap
        req_cl = _FakeRequest(headers={"Content-Length": "2048"}, parts=[("x:action", b"41")])
        resp_cl = await disp.handle_request(req_cl, "t" * 32)
        self.assertEqual(resp_cl.status, 413)
        # Streaming cap without Content-Length
        req_stream = _FakeRequest(
            parts=[("x:action", b"41"), ("file", b"\xff\xd8" + b"A" * 1500)],
            chunk_size=256,
        )
        resp_stream = await disp.handle_request(req_stream, "t" * 32)
        self.assertEqual(resp_stream.status, 413)
        self.assertEqual(events, [])

    async def test_no_secret_headers_or_tokens_logged(self) -> None:
        disp, events = self._make_dispatcher()
        secret_hdr = "CLOUD_SECRET_HEADER_TOKEN_999"
        secret_form = b"NVR_SECRET_FORM_TOKEN_888"
        req = _FakeRequest(
            headers={"token": secret_hdr, "master": "1"},
            parts=[("token", secret_form), ("key", b"KEY_777"), ("notice", b'{"type":"10","action":"41"}')],
        )
        with self.assertLogs(self.ev_mod._LOGGER, level=logging.DEBUG) as cap:
            self.ev_mod._LOGGER.debug("marker")
            resp = await disp.handle_request(req, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers.get("Content-Length"), "0")
        self.assertEqual(len(events), 1)
        joined = "\n".join(cap.output)
        self.assertNotIn(secret_hdr, joined)
        self.assertNotIn("NVR_SECRET_FORM_TOKEN_888", joined)
        self.assertNotIn("KEY_777", joined)
        self.assertNotIn("t" * 32, joined)


class TestLocalDetectionManager(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ev_mod, cls.ld_mod, cls.ha_ir = _load_ha_modules()

    def setUp(self) -> None:
        self.ha_ir.async_create_issue.reset_mock()
        self.ha_ir.async_delete_issue.reset_mock()

    async def test_hold_timer_extend_dedupe_and_action40_filtering(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(options={"detection_hold_seconds": 10})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [100.0]
        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            monotonic_fn=lambda: clock[0],
            now_fn=lambda: datetime.datetime(2026, 12, 19, 12, 0, int(clock[0] % 60)),
        )
        mgr.hold_seconds  # noqa: B018
        # Patch hold_seconds to a fast real timer for asyncio test.
        with patch.object(self.ld_mod.LocalDetectionManager, "hold_seconds", new=0.06):
            # action=40 probe must NEVER trip sensor
            mgr.handle_event(parse_event_parts([("x:type", b"10"), ("x:action", b"40")]))
            self.assertFalse(mgr.is_detected)
            self.assertIsNotNone(mgr.state.last_probe_ok)
            self.assertEqual(mgr.state.arm_mode_seen, "nvr")

            # First motion event trips sensor and increments counter
            mgr.handle_event(parse_event_parts([("notice", b'{"type":"10","action":"41"}')]))
            self.assertTrue(mgr.is_detected)
            self.assertEqual(mgr.state.event_count, 1)
            self.assertEqual(mgr.state.arm_mode_seen, "cloud")

            # Burst dup <1s does NOT increment counter, DOES extend hold timer
            clock[0] += 0.3
            mgr.handle_event(parse_event_parts([("notice", b'{"type":"10","action":"41"}')]))
            self.assertEqual(mgr.state.event_count, 1)
            await asyncio.sleep(0.04)
            self.assertTrue(mgr.is_detected)

            # After retrigger window elapses, clears to OFF
            await asyncio.sleep(0.05)
            self.assertFalse(mgr.is_detected)

            # Non-burst retrigger (>1s) increments counter
            clock[0] += 2.0
            mgr.handle_event(parse_event_parts([("x:type", b"10"), ("x:action", b"41")]))
            self.assertEqual(mgr.state.event_count, 2)
            mgr._cancel_hold_timer()

    async def test_axis_a_read_reassert_and_unparseable_skip(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry()
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        mgr = self.ld_mod.LocalDetectionManager(hass, entry, coord)

        # Already 5 (live ZH161 key shape) -> no write
        client.push_plan_response = {"result": "0", "motion_push_enable": "5"}
        self.assertFalse(await mgr.async_run_axis_a_check())
        self.assertEqual(client.push_plan_writes, [])

        # Stomped to 1 (live ZH161 key shape) -> re-assert 5 + 2144989184
        client.push_plan_response = {"result": "0", "motion_push_enable": "1"}
        self.assertTrue(await mgr.async_run_axis_a_check())
        self.assertEqual(client.push_plan_writes, [(PUSH_PLAN_ENABLE_HUMANOID, PUSH_PLAN1_ALL_DAY)])

        # Legacy key stomped to 1 -> still re-asserts
        client.push_plan_writes.clear()
        client.push_plan_response = {"result": "0", "motion_push_plan_enable": "1"}
        self.assertTrue(await mgr.async_run_axis_a_check())
        self.assertEqual(client.push_plan_writes, [(PUSH_PLAN_ENABLE_HUMANOID, PUSH_PLAN1_ALL_DAY)])

        # Unparseable -> skip without writing
        client.push_plan_writes.clear()
        client.push_plan_response = {"result": "0"}
        self.assertFalse(await mgr.async_run_axis_a_check())
        self.assertEqual(client.push_plan_writes, [])

    async def test_capture_baseline_live_key_shape(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry()
        client = _FakeClient()
        client.push_plan_response = {
            "result": "0",
            "motion_push_enable": "1",
            "motion_push_plan1": "123456",
        }
        coord = _FakeCoordinator(client)
        mgr = self.ld_mod.LocalDetectionManager(hass, entry, coord)

        baseline = await mgr._async_capture_baseline()
        self.assertEqual(
            baseline,
            {
                "motion_push_plan_enable": 1,
                "motion_push_plan1": 123456,
                "motion_armed": 1,
            },
        )
        # Parsed from CGI readback without falling back to telnet.
        self.assertEqual(client.push_plan_reads, 1)
        self.assertEqual(client.telnet_calls, [])

    async def test_start_creates_health_loop_as_background_task(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(entry_id="cam-bg-1", data={"event_token": "a" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            source_ip_fn=lambda _h: "198.51.100.1",
        )
        fake_ep = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )
        with (
            patch.object(
                self.ld_mod,
                "async_register_event_endpoint",
                new=unittest.mock.AsyncMock(return_value=fake_ep),
            ),
            patch.object(mgr, "_async_initial_setup", new=unittest.mock.AsyncMock()),
        ):
            await mgr.async_start()
        try:
            self.assertEqual(
                hass._background_task_names,
                ["okam_local_detection_cam-bg-1"],
            )
            self.assertIsNotNone(mgr._health_task)
        finally:
            await mgr.async_stop()

    async def test_axis_b_two_miss_rule_recomputed_ip_and_backoff_issue(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "e" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [1000.0]
        src_ip = ["198.51.100.1"]
        shared: dict[str, bytes] = {}
        fail_install = [False]

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet(fail_write=OSError("boom") if fail_install[0] else None)
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: src_ip[0],
            monotonic_fn=lambda: clock[0],
            probe_timeout=0.02,
        )
        mgr._endpoint = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )

        # 1st miss -> NO telnet cycle
        self.assertEqual(await mgr.async_run_axis_b_check(), "miss")
        self.assertEqual(client.telnet_calls, [])

        # HA IP changed before 2nd miss -> reinstall uses NEW IP
        src_ip[0] = "198.51.100.55"
        self.assertEqual(await mgr.async_run_axis_b_check(), "repaired")
        self.assertIn(b"198.51.100.55", shared[PUSH_INI_PATH])
        self.assertTrue(shared[PUSH_INI_PATH].endswith(b"\n"))
        self.assertEqual(mgr.state.repair_failures, 0)

        # Now force 3 consecutive failed repairs -> backoff 60s -> 5m -> 15m + issue at #3
        # Simulate 1 prior miss before attempt 1; after attempt 1 fails,
        # _needs_install_repair stays True so retries 2 and 3 go straight to reinstall.
        fail_install[0] = True
        mgr.state.consecutive_misses = 1
        for attempt, expected_backoff in enumerate((60.0, 300.0, 900.0), start=1):
            self.assertEqual(await mgr.async_run_axis_b_check(), "repair_failed")
            self.assertEqual(mgr.state.repair_failures, attempt)
            self.assertTrue(mgr._needs_install_repair)
            # Immediately blocked by backoff
            self.assertEqual(await mgr.async_run_axis_b_check(), "skipped_backoff")
            clock[0] += expected_backoff + 1.0
        self.ha_ir.async_create_issue.assert_called_once()

        # Recovery reinstall clears failure count, backoff, needs_install_repair & deletes issue
        fail_install[0] = False
        self.assertEqual(await mgr.async_run_axis_b_check(), "repaired")
        self.assertEqual(mgr.state.repair_failures, 0)
        self.assertEqual(mgr.state.consecutive_misses, 0)
        self.assertEqual(mgr._next_repair_allowed_mono, 0.0)
        self.assertFalse(mgr._needs_install_repair)
        self.assertEqual(mgr.state.status, "active")
        self.ha_ir.async_delete_issue.assert_called()

    async def test_initial_setup_install_failure_fast_retry_no_two_miss_wait(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "a" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [500.0]
        shared: dict[str, bytes] = {}
        fail_write = [True]
        notified = [0]

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet(fail_write=OSError("telnet blip") if fail_write[0] else None)
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            monotonic_fn=lambda: clock[0],
            probe_timeout=0.02,
        )
        mgr.add_listener(lambda: notified.__setitem__(0, notified[0] + 1))
        mgr._endpoint = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )
        url = build_push_url("198.51.100.1", 8123, "a" * 32)

        with self.assertLogs(self.ld_mod._LOGGER, level=logging.ERROR) as cap:
            await mgr._async_initial_setup(url)

        self.assertEqual(mgr.state.status, "error_telnet")
        self.assertEqual(mgr.state.repair_failures, 1)
        self.assertEqual(mgr._next_repair_allowed_mono, 560.0)
        self.assertTrue(mgr._needs_install_repair)
        self.assertGreater(notified[0], 0)
        self.assertIn("60s", "\n".join(cap.output))

        # Immediate Axis B is blocked by backoff.
        self.assertEqual(await mgr.async_run_axis_b_check(), "skipped_backoff")

        # After 61s, Axis B goes straight to reinstall without 2 probe misses.
        fail_write[0] = False
        clock[0] += 61.0
        probe_calls_before = len(client.probe_calls)
        self.assertEqual(await mgr.async_run_axis_b_check(), "repaired")
        self.assertEqual(len(client.probe_calls), probe_calls_before)
        self.assertIn(PUSH_INI_PATH, shared)
        # Success after retry resets all state and clears issue.
        self.assertEqual(mgr.state.repair_failures, 0)
        self.assertEqual(mgr._next_repair_allowed_mono, 0.0)
        self.assertFalse(mgr._needs_install_repair)
        self.assertEqual(mgr.state.consecutive_misses, 0)
        self.assertEqual(mgr.state.status, "active")
        self.ha_ir.async_delete_issue.assert_called()

    async def test_initial_setup_exception_schedules_fast_retry(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "b" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [200.0]

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=lambda _h: _FakeTelnet(),
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            monotonic_fn=lambda: clock[0],
            probe_timeout=0.02,
        )
        url = build_push_url("198.51.100.1", 8123, "b" * 32)
        orig_async_call = coord.async_call

        async def _boom(fn):
            raise self.ld_mod.OkamError("camera busy")

        coord.async_call = _boom
        with self.assertLogs(self.ld_mod._LOGGER, level=logging.WARNING) as cap:
            await mgr._async_initial_setup(url)
        coord.async_call = orig_async_call

        self.assertEqual(mgr.state.status, "degraded")
        self.assertEqual(mgr.state.repair_failures, 1)
        self.assertEqual(mgr._next_repair_allowed_mono, 260.0)
        self.assertTrue(mgr._needs_install_repair)
        self.assertIn("60s", "\n".join(cap.output))

    async def test_backoff_sequence_60_300_900_3600_and_issue_at_3(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "c" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [1000.0]
        fail_install = [True]
        shared: dict[str, bytes] = {}

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet(fail_write=OSError("fail") if fail_install[0] else None)
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            monotonic_fn=lambda: clock[0],
            probe_timeout=0.02,
        )
        mgr._endpoint = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )
        url = build_push_url("198.51.100.1", 8123, "c" * 32)

        # Initial failure -> 60s
        await mgr._async_initial_setup(url)
        self.assertEqual(mgr.state.repair_failures, 1)
        self.assertEqual(mgr._next_repair_allowed_mono, 1060.0)
        self.ha_ir.async_create_issue.assert_not_called()

        # Subsequent Axis B retries step 300 -> 900 -> 3600 (and cap at 3600)
        for attempt, prev_delay, expected_delay in (
            (2, 60.0, 300.0),
            (3, 300.0, 900.0),
            (4, 900.0, 3600.0),
            (5, 3600.0, 3600.0),
        ):
            self.assertEqual(await mgr.async_run_axis_b_check(), "skipped_backoff")
            clock[0] += prev_delay + 1.0
            self.assertEqual(await mgr.async_run_axis_b_check(), "repair_failed")
            self.assertEqual(mgr.state.repair_failures, attempt)
            self.assertEqual(mgr._next_repair_allowed_mono, clock[0] + expected_delay)
            self.assertTrue(mgr._needs_install_repair)
            if attempt < 3:
                self.ha_ir.async_create_issue.assert_not_called()
            else:
                self.ha_ir.async_create_issue.assert_called()

    async def test_silent_selftest_non_h4_schedules_fast_retry(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "e" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [300.0]
        full_ps = bytearray(0x188)
        full_ps[PUSH_SERVER_URL_OFFSET : PUSH_SERVER_URL_OFFSET + 14] = b"http://example"
        shared = {PUSH_SERVER_INI_PATH: bytes(full_ps)}

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet()
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            monotonic_fn=lambda: clock[0],
            probe_timeout=0.02,
        )
        with self.assertLogs(self.ld_mod._LOGGER, level=logging.WARNING) as cap:
            await mgr._async_initial_setup(build_push_url("198.51.100.1", 8123, "e" * 32))

        self.assertEqual(mgr.state.status, "degraded")
        self.assertEqual(mgr.state.repair_failures, 1)
        self.assertEqual(mgr._next_repair_allowed_mono, 360.0)
        self.assertTrue(mgr._needs_install_repair)
        self.assertIn("60s", "\n".join(cap.output))

    async def test_health_loop_wakes_at_backoff_deadline(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "9" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        clock = [1000.0]
        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            monotonic_fn=lambda: clock[0],
            axis_a_interval=720.0,
            axis_b_interval=420.0,
        )
        mgr._needs_install_repair = True
        mgr._next_repair_allowed_mono = 1060.0
        mgr.state.status = "error_telnet"

        sleeps: list[float] = []
        axis_b_runs = [0]

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            clock[0] += delay

        async def _fake_axis_b() -> str:
            axis_b_runs[0] += 1
            mgr._stopped = True
            return "repaired"

        mgr.async_run_axis_b_check = _fake_axis_b  # type: ignore[method-assign]
        with patch.object(self.ld_mod.asyncio, "sleep", side_effect=_fake_sleep):
            await mgr._async_health_loop()

        self.assertEqual(sleeps, [60.0])
        self.assertEqual(axis_b_runs[0], 1)

    async def test_setup_detects_empty_push_server_h4(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "f" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        shared = {
            PUSH_SERVER_INI_PATH: b"\x00" * 0x188,
            GUARD_REPORT_INI_PATH: b"",
        }

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet()
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            probe_timeout=0.02,
        )
        mgr._endpoint = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )
        await mgr._async_initial_setup(build_push_url("198.51.100.1", 8123, "f" * 32))
        self.assertEqual(mgr.state.status, "error_empty_push_server")
        self.assertEqual(mgr.state.repair_failures, 0)
        self.assertEqual(mgr._next_repair_allowed_mono, 0.0)
        self.assertFalse(mgr._needs_install_repair)
        self.assertEqual(await mgr.async_run_axis_b_check(), "disabled")

    async def test_normal_axis_b_two_miss_path_unchanged(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "7" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        shared: dict[str, bytes] = {}

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet()
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
            source_ip_fn=lambda _h: "198.51.100.1",
            probe_timeout=0.02,
        )
        mgr._endpoint = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unittest.mock.AsyncMock()
        )
        self.assertFalse(mgr._needs_install_repair)
        self.assertEqual(await mgr.async_run_axis_b_check(), "miss")
        self.assertEqual(client.telnet_calls, [])
        self.assertEqual(mgr.state.consecutive_misses, 1)
        self.assertEqual(await mgr.async_run_axis_b_check(), "repaired")
        self.assertEqual(mgr.state.consecutive_misses, 0)
        self.assertFalse(mgr._needs_install_repair)

    async def test_uninstall_restores_saved_baseline_not_blind_zero(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(
            data={
                "event_token": "d" * 32,
                "detection_baseline": {
                    "motion_push_plan_enable": 1,
                    "motion_push_plan1": 999999,
                    "motion_armed": 0,
                },
            }
        )
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        shared = {PUSH_INI_PATH: b"http://198.51.100.1:8123/api/okam_local/event/d\n"}

        def _factory(_host: str) -> _FakeTelnet:
            tn = _FakeTelnet()
            tn.files = shared
            return tn

        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            telnet_factory=_factory,
            port_check=lambda _h, _p: False,
        )
        await mgr.async_uninstall()
        self.assertNotIn(PUSH_INI_PATH, shared)
        self.assertEqual(client.push_plan_writes, [(1, 999999)])
        self.assertNotIn("event_token", entry.data)
        self.assertNotIn("detection_baseline", entry.data)
        self.assertEqual(mgr.state.status, "disabled")

    async def test_coexist_gating_rejects_start(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry()
        client = _FakeClient()
        coord = _FakeCoordinator(client, is_coexist=True)
        mgr = self.ld_mod.LocalDetectionManager(hass, entry, coord)
        await mgr.async_start()
        self.assertEqual(mgr.state.status, "error_coexist")
        self.assertEqual(client.telnet_calls, [])


class _FakePtySocket:
    """Simulates ZH161 BusyBox telnetd: IAC, echo, 80-col \\r\\r\\n wrap, chunked recv."""

    _PROMPT = b"[vstarcam2017@veepai:~]# "

    def __init__(
        self,
        files: dict[str, bytes] | None = None,
        *,
        chunk_size: int = 17,
        fail_match: str | None = None,
        corrupt_base64_path: str | None = None,
        split_iac: bool = True,
    ) -> None:
        self.files = files if files is not None else {}
        self.chunk_size = chunk_size
        self.fail_match = fail_match
        self.corrupt_base64_path = corrupt_base64_path
        self._timeout = 0.5
        self._stage = "login"
        self._rx = bytearray()
        self.closed = False
        self.sent_iac: list[bytes] = []
        # Initial IAC negotiation (split across chunk boundaries when chunk_size is small).
        if split_iac:
            self._rx.extend(bytes([255, 253, 1, 255, 251, 3]) + b"veepai login: ")
        else:
            self._rx.extend(b"veepai login: ")

    def settimeout(self, t: float | None) -> None:
        self._timeout = t if t is not None else 0.5

    def gettimeout(self) -> float | None:
        return self._timeout

    def close(self) -> None:
        self.closed = True

    def _wrap_echo(self, line: str) -> bytes:
        full = self._PROMPT.decode("ascii") + line
        parts = [full[i : i + 80] for i in range(0, len(full), 80)]
        # Drop the prompt prefix that was already sent before the command.
        wrapped = "\r\r\n".join(parts)
        return wrapped[len(self._PROMPT) :].encode("ascii") + b"\r\n"

    def _exec_simple(self, cmd: str) -> bytes:
        cmd = cmd.strip()
        if not cmd:
            return b""
        if self.fail_match and self.fail_match in cmd:
            return b""
        m = re.fullmatch(r"echo\s+(.+)", cmd)
        if m:
            return (m.group(1).strip() + "\r\n").encode("ascii")
        m = re.fullmatch(r"printf\s+'([^']*)'(?:\s+(.*))?", cmd)
        if m and ">" not in cmd:
            fmt = m.group(1).replace("\\n", "\n")
            arg = (m.group(2) or "").strip()
            rendered = fmt % (arg,) if "%s" in fmt else fmt
            return rendered.replace("\n", "\r\n").encode("ascii")
        m = re.fullmatch(r"test\s+-f\s+(\S+)\s+&&\s+echo\s+(\S+)\s+\|\|\s+echo\s+(\S+)", cmd)
        if m:
            path = shlex.split(m.group(1))[0]
            out = m.group(2) if path in self.files else m.group(3)
            return (out + "\r\n").encode("ascii")
        m = re.fullmatch(r"base64\s+(\S+)\s+2>/dev/null", cmd)
        if m:
            path = shlex.split(m.group(1))[0]
            if self.corrupt_base64_path == path:
                return b"not!valid@base64\r\n"
            raw = self.files.get(path)
            if raw is None:
                return b""
            enc = base64.b64encode(raw).decode("ascii")
            lines = [enc[i : i + 76] for i in range(0, len(enc), 76)]
            return ("\r\n".join(lines) + "\r\n").encode("ascii")
        if "&&" in cmd:
            out = bytearray()
            for sub in cmd.split("&&"):
                sub = sub.strip()
                res, ok = self._exec_one_status(sub)
                out.extend(res)
                if not ok:
                    return bytes(out)
            return bytes(out)
        res, _ok = self._exec_one_status(cmd)
        return res

    def _exec_one_status(self, cmd: str) -> tuple[bytes, bool]:
        if self.fail_match and self.fail_match in cmd:
            return b"", False
        m = re.fullmatch(r"rm\s+-f\s+(.+)", cmd)
        if m:
            for tok in shlex.split(m.group(1)):
                self.files.pop(tok, None)
            return b"", True
        m = re.fullmatch(r"echo\s+(.+)", cmd)
        if m:
            return (m.group(1).strip() + "\r\n").encode("ascii"), True
        m = re.fullmatch(r":\s*>\s*(\S+)", cmd)
        if m:
            self.files[shlex.split(m.group(1))[0]] = b""
            return b"", True
        m = re.fullmatch(r"printf\s+'%s'\s+(\S+)\s+(>>|>)\s+(\S+)", cmd)
        if m:
            data = shlex.split(m.group(1))[0].encode("ascii")
            op = m.group(2)
            path = shlex.split(m.group(3))[0]
            if op == ">":
                self.files[path] = data
            else:
                self.files[path] = self.files.get(path, b"") + data
            return b"", True
        m = re.fullmatch(r"base64\s+-d\s+<\s+(\S+)\s+>\s+(\S+)", cmd)
        if m:
            src, dst = shlex.split(m.group(1))[0], shlex.split(m.group(2))[0]
            raw = self.files.get(src)
            if raw is None:
                return b"", False
            try:
                self.files[dst] = base64.b64decode(raw, validate=True)
            except ValueError:
                return b"", False
            return b"", True
        m = re.fullmatch(r"mv\s+(\S+)\s+(\S+)", cmd)
        if m:
            src, dst = shlex.split(m.group(1))[0], shlex.split(m.group(2))[0]
            if src not in self.files:
                return b"", False
            self.files[dst] = self.files.pop(src)
            return b"", True
        raise AssertionError(f"Unhandled fake PTY command: {cmd!r}")

    def sendall(self, data: bytes) -> None:
        if data.startswith(b"\xff"):
            self.sent_iac.append(data)
            return
        text = data.decode("ascii").rstrip("\n")
        if self._stage == "login":
            self._rx.extend((text + "\r\nPassword: ").encode("ascii"))
            self._stage = "password"
            return
        if self._stage == "password":
            self._rx.extend(b"\r\n" + self._PROMPT)
            self._stage = "shell"
            return
        self._rx.extend(self._wrap_echo(text))
        for seg in text.split(";"):
            self._rx.extend(self._exec_simple(seg))
        self._rx.extend(self._PROMPT)

    def recv(self, size: int) -> bytes:
        if not self._rx:
            raise TimeoutError
        take = min(size, self.chunk_size, len(self._rx))
        chunk = bytes(self._rx[:take])
        del self._rx[:take]
        return chunk


class TestMinimalTelnetClient(unittest.TestCase):
    def _connect(self, sock: _FakePtySocket) -> MinimalTelnetClient:
        client = MinimalTelnetClient("198.51.100.10")
        with patch("okam.push_ini.socket.create_connection", return_value=sock):
            client.connect()
        return client

    def test_echo_wrap_split_iac_and_stale_b64_do_not_corrupt(self) -> None:
        url = build_push_url("198.51.100.5", 8123, "a" * 32)
        payload = build_push_ini_bytes(url)
        # Pre-populate stale .tmp.b64 and a doubled /tmp/push.ini (exact live bug state).
        files = {
            PUSH_INI_PATH: payload + payload,
            f"{PUSH_INI_PATH}.tmp.b64": base64.b64encode(payload),
        }
        sock = _FakePtySocket(files, chunk_size=11, split_iac=True)
        tn = self._connect(sock)
        try:
            # Verify IAC negotiation refused DO/WILL options even across chunk splits.
            self.assertIn(bytes([255, 252, 1]), sock.sent_iac)  # WONT ECHO
            self.assertIn(bytes([255, 254, 3]), sock.sent_iac)  # DONT SUPPRESS-GO-AHEAD

            # Reading existing doubled file returns exact 2x bytes (no early echo match).
            old = tn.read_file(PUSH_INI_PATH)
            self.assertEqual(old, payload + payload)

            # Atomic write clears stale .tmp.b64 and produces exact single payload.
            tn.write_file_atomic(PUSH_INI_PATH, payload)
            self.assertEqual(files[PUSH_INI_PATH], payload)
            self.assertNotIn(f"{PUSH_INI_PATH}.tmp", files)
            self.assertNotIn(f"{PUSH_INI_PATH}.tmp.b64", files)

            # In-cycle readback matches byte-for-byte.
            self.assertEqual(tn.read_file(PUSH_INI_PATH), payload)
            self.assertTrue(tn.file_exists(PUSH_INI_PATH))

            # Missing file returns None cleanly.
            self.assertIsNone(tn.read_file("/tmp/does_not_exist.ini"))
            self.assertFalse(tn.file_exists("/tmp/does_not_exist.ini"))
        finally:
            tn.close()
        self.assertTrue(sock.closed)

    def test_multi_chunk_write_and_base64_prefix_payload(self) -> None:
        # Crafted payload whose base64 encoding literally starts with b"base64".
        payload = base64.b64decode(b"base64AA") + bytes(range(200))
        self.assertTrue(base64.b64encode(payload).startswith(b"base64"))
        files: dict[str, bytes] = {}
        sock = _FakePtySocket(files, chunk_size=19)
        tn = self._connect(sock)
        try:
            tn.write_file_atomic("/tmp/multi.bin", payload)
            self.assertEqual(files["/tmp/multi.bin"], payload)
            self.assertEqual(tn.read_file("/tmp/multi.bin"), payload)
        finally:
            tn.close()

    def test_read_file_rejects_corrupt_base64(self) -> None:
        sock = _FakePtySocket(
            {PUSH_INI_PATH: b"http://198.51.100.5:8123/ok\n"},
            corrupt_base64_path=PUSH_INI_PATH,
        )
        tn = self._connect(sock)
        try:
            self.assertIsNone(tn.read_file(PUSH_INI_PATH))
        finally:
            tn.close()

    def test_write_file_atomic_raises_on_failed_commit_and_cleans_temp(self) -> None:
        files: dict[str, bytes] = {}
        sock = _FakePtySocket(files, fail_match="mv ")
        tn = self._connect(sock)
        try:
            with self.assertRaises(PushIniError):
                tn.write_file_atomic(PUSH_INI_PATH, b"http://198.51.100.5:8123/ok\n")
            self.assertNotIn(f"{PUSH_INI_PATH}.tmp", files)
            self.assertNotIn(f"{PUSH_INI_PATH}.tmp.b64", files)
        finally:
            tn.close()


if __name__ == "__main__":
    unittest.main()
