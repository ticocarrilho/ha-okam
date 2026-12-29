"""Unit tests for local motion detection (mocked only, no camera contact)."""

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
import subprocess
import sys
import types
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock, patch

_INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.event_parser import MAX_JPEG_BYTES, parse_event_parts  # noqa: E402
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
    check_push_server_configured_telnet,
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
    ha_const = types.ModuleType("homeassistant.const")
    ha_const.EVENT_HOMEASSISTANT_STOP = "homeassistant_stop"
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
        "homeassistant.const": ha_const,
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
        self.motion_arming_calls: list[tuple[bool, int]] = []
        self.initial_armed = "1"
        self.probe_calls: list[int] = []
        self.fail_telnet_disable_times = 0
        self.on_probe = None

    def motion_arming(self, session, enable: bool, sensitivity: int = 2) -> None:
        self.motion_arming_calls.append((bool(enable), int(sensitivity)))

    def motion_armed_status(self, session):
        return str(int(self.motion_arming_calls[-1][0])) if self.motion_arming_calls else self.initial_armed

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


class _FakeEventBus:
    def __init__(self) -> None:
        self._listeners: dict[str, list[object]] = {}

    def async_listen_once(self, event_type: str, callback):
        bucket = self._listeners.setdefault(event_type, [])
        bucket.append(callback)

        def _unsub() -> None:
            if callback in bucket:
                bucket.remove(callback)

        return _unsub

    async def async_fire(self, event_type: str) -> None:
        callbacks = self._listeners.pop(event_type, [])
        for cb in callbacks:
            await cb(types.SimpleNamespace(event_type=event_type))


class _FakeHass:
    def __init__(self) -> None:
        self.data: dict = {}
        self.bus = _FakeEventBus()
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
        self.assertIsNone(ev3.jpeg_bytes)

    def test_jpeg_bytes_retained_capped_and_hidden_from_repr(self) -> None:
        secret_jpeg = b"\xff\xd8\xff\xe0SECRET_SNAPSHOT_MARKER\xff\xd9"
        ev = parse_event_parts([("notice", b'{"type":"10","action":"41"}'), ("file", secret_jpeg)])
        self.assertTrue(ev.has_jpeg)
        self.assertEqual(ev.jpeg_bytes, secret_jpeg)
        self.assertEqual(ev.file_size, len(secret_jpeg))
        self.assertNotIn("SECRET_SNAPSHOT_MARKER", repr(ev))

        # Non-JPEG file part ignored
        ev_non_jpeg = parse_event_parts([("file", b"NOT_A_JPEG_BYTES")])
        self.assertFalse(ev_non_jpeg.has_jpeg)
        self.assertIsNone(ev_non_jpeg.jpeg_bytes)

        # Oversized JPEG (> MAX_JPEG_BYTES) still counts size and has_jpeg, but drops bytes
        big_jpeg = b"\xff\xd8" + b"\x00" * (MAX_JPEG_BYTES - 1)
        self.assertEqual(len(big_jpeg), MAX_JPEG_BYTES + 1)
        ev_big = parse_event_parts([("file", big_jpeg)])
        self.assertTrue(ev_big.has_jpeg)
        self.assertEqual(ev_big.file_size, len(big_jpeg))
        self.assertIsNone(ev_big.jpeg_bytes)

        # Exact MAX_JPEG_BYTES is retained
        exact_jpeg = b"\xff\xd8" + b"\x00" * (MAX_JPEG_BYTES - 2)
        ev_exact = parse_event_parts([("file", exact_jpeg)])
        self.assertTrue(ev_exact.has_jpeg)
        self.assertEqual(ev_exact.jpeg_bytes, exact_jpeg)

        # Secret/metadata parts starting with FF D8 are never retained
        ev_secret = parse_event_parts(
            [
                ("token", b"\xff\xd8SECRET_TOKEN"),
                ("key", b"\xff\xd8SECRET_KEY"),
                ("x:payload", b"\xff\xd8SECRET_PAYLOAD"),
            ]
        )
        self.assertFalse(ev_secret.has_jpeg)
        self.assertIsNone(ev_secret.jpeg_bytes)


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
        from okam.push_ini import TelnetClosureError

        with self.assertRaises(TelnetClosureError):
            run_guarded_telnet_cycle(
                client, object(), lambda _tn: "done",
                telnet_factory=lambda _h: _FakeTelnet(),
                port_check=lambda _h, _p: True, sleep_fn=lambda _s: None,
            )
        self.assertEqual(client.telnet_calls, [True, False])

    def test_lost_enable_still_disables_and_checks_closure(self):
        client = _FakeClient()
        client.telnet = MagicMock(side_effect=[OkamError("lost"), None])
        check = MagicMock(return_value=False)
        with self.assertRaisesRegex(OkamError, "lost"):
            run_guarded_telnet_cycle(client, object(), MagicMock(), port_check=check)
        self.assertEqual([c.args[1] for c in client.telnet.call_args_list], [True, False])
        check.assert_called_once_with(client.creds.host, 23)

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

    def test_helpers_propagate_okam_error_and_catch_os_and_push_ini_errors(self) -> None:
        url = build_push_url("198.51.100.5", 8123, "d" * 32)
        expected = (url + "\n").encode("ascii")

        class _DeadOnceClient(_FakeClient):
            def __init__(self) -> None:
                super().__init__()
                self.sessions_seen: list[object] = []

            def telnet(self, session, enable: bool) -> None:
                self.sessions_seen.append(session)
                if enable and session == "dead":
                    raise OkamError("no response frames received")
                super().telnet(session, enable)

        def _reconnect_once(fn):
            current = "dead"
            try:
                return fn(current)
            except OkamError:
                current = "fresh"
                return fn(current)

        # install_push_ini propagates OkamError and succeeds on fresh session
        c1 = _DeadOnceClient()
        shared1: dict[str, bytes] = {}
        res1 = _reconnect_once(
            lambda sess: install_push_ini(
                c1,
                sess,
                url,
                telnet_factory=lambda _h: _shared_tn(shared1),
                port_check=lambda _h, _p: False,
                sleep_fn=lambda _s: None,
            )
        )
        self.assertTrue(res1.ok)
        self.assertEqual(shared1[PUSH_INI_PATH], expected)
        self.assertIn("dead", c1.sessions_seen)
        self.assertIn("fresh", c1.sessions_seen)

        # remove_push_ini propagates OkamError and succeeds on fresh session
        c2 = _DeadOnceClient()
        shared2 = {PUSH_INI_PATH: expected}
        res2 = _reconnect_once(
            lambda sess: remove_push_ini(
                c2,
                sess,
                telnet_factory=lambda _h: _shared_tn(shared2),
                port_check=lambda _h, _p: False,
                sleep_fn=lambda _s: None,
            )
        )
        self.assertTrue(res2.ok)
        self.assertNotIn(PUSH_INI_PATH, shared2)
        self.assertIn("dead", c2.sessions_seen)
        self.assertIn("fresh", c2.sessions_seen)

        # check_push_server_configured_telnet propagates OkamError and succeeds on fresh session
        c3 = _DeadOnceClient()
        shared3 = {PUSH_SERVER_INI_PATH: b"\x00" * 0x188, GUARD_REPORT_INI_PATH: b""}
        res3 = _reconnect_once(
            lambda sess: check_push_server_configured_telnet(
                c3,
                sess,
                telnet_factory=lambda _h: _shared_tn(shared3),
                port_check=lambda _h, _p: False,
                sleep_fn=lambda _s: None,
            )
        )
        self.assertIs(res3, False)
        self.assertIn("dead", c3.sessions_seen)
        self.assertIn("fresh", c3.sessions_seen)

        # OSError and PushIniError still map to PushIniResult(ok=False) / None
        for err in (OSError("socket reset"), PushIniError("bad commit")):
            c_err = _FakeClient()
            self.assertFalse(
                install_push_ini(
                    c_err,
                    object(),
                    url,
                    telnet_factory=lambda _h, e=err: _FakeTelnet(fail_write=e),
                    port_check=lambda _h, _p: False,
                    sleep_fn=lambda _s: None,
                ).ok
            )
            self.assertFalse(
                remove_push_ini(
                    c_err,
                    object(),
                    telnet_factory=lambda _h, e=err: _failing_remove_tn(e),
                    port_check=lambda _h, _p: False,
                    sleep_fn=lambda _s: None,
                ).ok
            )
            self.assertIsNone(
                check_push_server_configured_telnet(
                    c_err,
                    object(),
                    telnet_factory=lambda _h, e=err: _failing_read_tn(e),
                    port_check=lambda _h, _p: False,
                    sleep_fn=lambda _s: None,
                )
            )

    def test_guarded_cycle_retries_connect_on_connection_refused(self) -> None:
        client = _FakeClient()
        attempts = [0]
        sleeps: list[float] = []

        def _flaky_factory(_host: str) -> _FakeTelnet:
            attempts[0] += 1
            if attempts[0] < 3:
                raise ConnectionRefusedError("refused")
            return _FakeTelnet()

        result, closed = run_guarded_telnet_cycle(
            client,
            object(),
            lambda _tn: "ok",
            telnet_factory=_flaky_factory,
            port_check=lambda _h, _p: False,
            sleep_fn=sleeps.append,
            connect_delay=0.6,
            connect_retries=5,
            connect_retry_delay=0.4,
        )
        self.assertEqual(result, "ok")
        self.assertTrue(closed)
        self.assertEqual(attempts[0], 3)
        self.assertEqual(sleeps, [0.6, 0.4, 0.4])
        self.assertEqual(client.telnet_calls, [True, False])

        # Exhausting retries re-raises ConnectionRefusedError and still disables telnet
        client2 = _FakeClient()
        attempts2 = [0]
        sleeps2: list[float] = []

        def _always_refused(_host: str) -> _FakeTelnet:
            attempts2[0] += 1
            raise ConnectionRefusedError("still refused")

        with self.assertRaises(ConnectionRefusedError):
            run_guarded_telnet_cycle(
                client2,
                object(),
                lambda _tn: "unreachable",
                telnet_factory=_always_refused,
                port_check=lambda _h, _p: False,
                sleep_fn=sleeps2.append,
                connect_delay=0.6,
                connect_retries=3,
                connect_retry_delay=0.4,
            )
        self.assertEqual(attempts2[0], 3)
        self.assertEqual(sleeps2, [0.6, 0.4, 0.4])
        self.assertEqual(client2.telnet_calls, [True, False])

    def test_guarded_cycle_uses_fresh_session_factory_on_disable_retry(self) -> None:
        lifecycle: list[tuple[str, object]] = []

        class _FreshSess:
            def __init__(self, label: str) -> None:
                self.label = label

            def __enter__(self):
                lifecycle.append(("enter", self.label))
                return self

            def __exit__(self, *exc):
                lifecycle.append(("exit", self.label))
                return None

        class _DisableFailInitialClient(_FakeClient):
            def __init__(self) -> None:
                super().__init__()
                self.calls: list[tuple[object, bool]] = []

            def telnet(self, session, enable: bool) -> None:
                self.calls.append((session, enable))
                if not enable and session == "initial":
                    raise OkamError("stale session")

        client = _DisableFailInitialClient()
        created = [0]

        def _fresh_factory():
            created[0] += 1
            return _FreshSess(f"fresh-{created[0]}")

        result, closed = run_guarded_telnet_cycle(
            client,
            "initial",
            lambda _tn: "done",
            telnet_factory=lambda _h: _FakeTelnet(),
            port_check=lambda _h, _p: False,
            sleep_fn=lambda _s: None,
            fresh_session_factory=_fresh_factory,
        )
        self.assertEqual(result, "done")
        self.assertTrue(closed)
        self.assertEqual(created[0], 1)
        self.assertEqual(lifecycle, [("enter", "fresh-1"), ("exit", "fresh-1")])
        self.assertEqual(client.calls[0], ("initial", True))
        self.assertEqual(client.calls[1], ("initial", False))
        self.assertEqual(client.calls[2][1], False)
        self.assertIsInstance(client.calls[2][0], _FreshSess)


def _shared_tn(shared: dict[str, bytes]) -> _FakeTelnet:
    tn = _FakeTelnet()
    tn.files = shared
    return tn


def _failing_remove_tn(err: Exception) -> _FakeTelnet:
    tn = _FakeTelnet()

    def _boom(_path: str) -> None:
        raise err

    tn.remove_file = _boom  # type: ignore[method-assign]
    return tn


def _failing_read_tn(err: Exception) -> _FakeTelnet:
    tn = _FakeTelnet()

    def _boom(_path: str) -> bytes | None:
        raise err

    tn.read_file = _boom  # type: ignore[method-assign]
    return tn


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

    async def test_multipart_jpeg_capture_split_chunk_secrets_and_cap(self) -> None:
        disp, events = self._make_dispatcher()
        cloud_jpeg = b"\xff\xd8\xff\xe0CLOUD_SNAP\xff\xd9"
        nvr_jpeg = b"\xff\xd8\xff\xe0NVR_SNAP\xff\xd9"

        # Cloud-arm POST retains JPEG bytes
        req_cloud = _FakeRequest(
            parts=[
                ("notice", b'{"type":"10","action":"41"}'),
                ("file", cloud_jpeg),
            ]
        )
        resp = await disp.handle_request(req_cloud, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertEqual(events[-1].arm_mode, "cloud")
        self.assertTrue(events[-1].has_jpeg)
        self.assertEqual(events[-1].jpeg_bytes, cloud_jpeg)

        # NVR-arm POST retains JPEG bytes and ignores secret parts
        req_nvr = _FakeRequest(
            parts=[
                ("x:type", b"10"),
                ("x:action", b"41"),
                ("token", b"\xff\xd8FAKE_TOKEN_SNAP"),
                ("key", b"\xff\xd8FAKE_KEY_SNAP"),
                ("x:payload", b"\xff\xd8FAKE_PAYLOAD_SNAP"),
                ("file", nvr_jpeg),
            ]
        )
        resp = await disp.handle_request(req_nvr, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertEqual(events[-1].arm_mode, "nvr")
        self.assertTrue(events[-1].has_jpeg)
        self.assertEqual(events[-1].jpeg_bytes, nvr_jpeg)

        # 1-byte chunk split across 0xFF and 0xD8 retains full JPEG
        req_split = _FakeRequest(
            parts=[("notice", b'{"type":"10","action":"41"}'), ("file", cloud_jpeg)],
            chunk_size=1,
        )
        resp = await disp.handle_request(req_split, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertTrue(events[-1].has_jpeg)
        self.assertEqual(events[-1].jpeg_bytes, cloud_jpeg)

        # Oversized JPEG (> MAX_JPEG_BYTES, still <= 2 MiB max_body_bytes) drops bytes
        # while still firing motion with has_jpeg=True
        big_jpeg = b"\xff\xd8" + b"\x11" * MAX_JPEG_BYTES
        req_big = _FakeRequest(
            parts=[("notice", b'{"type":"10","action":"41"}'), ("file", big_jpeg)],
            chunk_size=64 * 1024,
        )
        resp = await disp.handle_request(req_big, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertTrue(events[-1].has_jpeg)
        self.assertEqual(events[-1].file_size, len(big_jpeg))
        self.assertIsNone(events[-1].jpeg_bytes)

        # Only secret parts (even with FF D8 prefix) never retain bytes
        req_sec = _FakeRequest(
            parts=[
                ("x:type", b"10"),
                ("x:action", b"41"),
                ("token", b"\xff\xd8TOKEN_DATA"),
                ("key", b"\xff\xd8KEY_DATA"),
                ("x:payload", b"\xff\xd8PAYLOAD_DATA"),
            ]
        )
        resp = await disp.handle_request(req_sec, "t" * 32)
        self.assertEqual(resp.status, 200)
        self.assertFalse(events[-1].has_jpeg)
        self.assertIsNone(events[-1].jpeg_bytes)


class TestLocalDetectionManager(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ev_mod, cls.ld_mod, cls.ha_ir = _load_ha_modules()

    def setUp(self) -> None:
        self.ha_ir.async_create_issue.reset_mock()
        self.ha_ir.async_delete_issue.reset_mock()

    async def test_clear_persisted_state_clears_lone_restore_pending(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"detection_restore_pending": True, "host": "198.51.100.9"})
        coord = _FakeCoordinator(_FakeClient())
        def _apply_update(_mgr_self=None, **kw):
            data = kw.get("data")
            if data is not None:
                entry.data.clear()
                entry.data.update(data)
            return None

        coord.update_entry_without_reload = MagicMock(side_effect=_apply_update)
        mgr = self.ld_mod.LocalDetectionManager(hass, entry, coord)
        mgr._clear_persisted_state()
        self.assertNotIn("detection_restore_pending", entry.data)
        self.assertEqual(entry.data.get("host"), "198.51.100.9")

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

        self.assertTrue(await mgr._ensure_baseline())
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

        coord.data.motion_armed = "0"  # stale coordinator default, live camera is armed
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

    async def test_missing_baseline_blocks_install_and_health_writes(self):
        client = _FakeClient()
        mgr = self.ld_mod.LocalDetectionManager(_FakeHass(), _FakeEntry(), _FakeCoordinator(client))
        mgr._async_capture_baseline = unittest.mock.AsyncMock(return_value=None)
        await mgr._async_initial_setup("unused")
        self.assertEqual(mgr.state.status, "degraded")
        self.assertFalse(await mgr.async_run_axis_a_check())
        mgr._endpoint = MagicMock()
        mgr._next_repair_allowed_mono = 0
        self.assertEqual(await mgr.async_run_axis_b_check(), "repair_failed")
        self.assertFalse(client.telnet_calls or client.push_plan_writes or client.motion_arming_calls)

    async def test_ambiguous_removal_keeps_restore_pending_and_warns(self):
        for output in (b"", b"unexpected", b"__YES__\n__NO__", b"__STATUS_0__\n__STATUS_1__"):
            with self.subTest(output=output):
                await self._assert_removal_pending(lambda cmd: output)

    async def test_removal_failure_and_test_exit_two_keep_restore_pending(self):
        def failing_test(cmd):
            # Run only the file check, overriding the shell builtin to simulate an error.
            return subprocess.check_output(["sh", "-c", "test() { return 2; }; " + cmd])

        await self._assert_removal_pending(failing_test)

    async def _assert_removal_pending(self, check):
        baseline = {"motion_push_plan_enable": 1, "motion_push_plan1": 23, "motion_armed": 0}
        original = {"event_token": "a" * 32, "detection_baseline": baseline}
        self.ha_ir.async_create_issue.reset_mock()
        entry = _FakeEntry(data=original)
        client = _FakeClient()
        telnet = MinimalTelnetClient(client.creds.host)
        mgr = self.ld_mod.LocalDetectionManager(
            _FakeHass(), entry, _FakeCoordinator(client),
            telnet_factory=lambda _: telnet, port_check=lambda *_: False,
        )

        def shell(cmd):
            if cmd.startswith("rm -f "):
                return b"rm: permission denied"
            self.assertTrue(cmd.startswith("test -f "))
            return check(cmd)

        with (
            patch.object(telnet, "_run", side_effect=shell) as run,
            patch.object(self.ld_mod, "remove_push_ini", partial(remove_push_ini, sleep_fn=lambda _: None)),
        ):
            self.assertFalse(await mgr.async_uninstall())
        self.assertIn("rm -f", run.call_args_list[0].args[0])
        self.assertIn("test -f", run.call_args_list[1].args[0])
        self.assertEqual(client.telnet_calls, [True, False])
        self.assertFalse(client.push_plan_writes or client.motion_arming_calls)
        self.assertEqual(entry.data, {**original, "detection_restore_pending": True})
        self.assertEqual(mgr.state.status, "restore_pending")
        issue = self.ha_ir.async_create_issue.call_args.kwargs
        self.assertEqual(issue["translation_key"], "restore_pending")
        self.assertEqual(issue["severity"], self.ha_ir.IssueSeverity.WARNING)
        self.assertTrue(issue["is_persistent"])

    async def test_restore_offline_open_port_and_readback_failures_remain_pending(self):
        baseline = {"motion_push_plan_enable": 1, "motion_push_plan1": 23, "motion_armed": 0}
        entry = _FakeEntry(data={"event_token": "a" * 32, "detection_baseline": baseline})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        check = MagicMock(return_value=True)
        mgr = self.ld_mod.LocalDetectionManager(
            _FakeHass(), entry, coord, telnet_factory=lambda _: _FakeTelnet(), port_check=check,
        )
        with patch.object(coord, "async_call", side_effect=OSError()):
            self.assertFalse(await mgr.async_uninstall())
        self.assertEqual(entry.data["detection_baseline"], baseline)
        self.assertTrue(entry.data["detection_restore_pending"])
        self.assertFalse(await mgr.async_uninstall())
        await asyncio.sleep(0)
        self.assertTrue(any(c.kwargs.get("translation_key") == "telnet_closure"
                            and c.kwargs["is_persistent"]
                            for c in self.ha_ir.async_create_issue.call_args_list))
        self.assertFalse(client.push_plan_writes)
        check.return_value = False
        with patch.object(client, "get_push_plan", return_value={}):
            self.assertFalse(await mgr.async_uninstall())
        self.assertEqual(mgr.state.status, "restore_pending")
        self.assertEqual(entry.data["detection_baseline"], baseline)
        self.assertTrue(await mgr.async_uninstall())
        self.assertEqual(entry.data, {})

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
        self.assertEqual(client.motion_arming_calls, [(False, 2)])
        self.assertNotIn("event_token", entry.data)
        self.assertNotIn("detection_baseline", entry.data)
        self.assertEqual(mgr.state.status, "disabled")

    async def test_install_auto_arms_when_zero_and_skips_when_one(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(data={"event_token": "a" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        coord.data.motion_armed = "0"
        client.initial_armed = "0"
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
        res = mgr._install_and_assert_sync(
            client, object(), build_push_url("198.51.100.1", 8123, "a" * 32)
        )
        self.assertTrue(res.ok)
        self.assertEqual(client.motion_arming_calls, [(True, 2)])
        self.assertEqual(coord.data.motion_armed, "1")

        # Already armed ("1") -> does not re-call motion_arming.
        client.motion_arming_calls.clear()
        res2 = mgr._install_and_assert_sync(
            client, object(), build_push_url("198.51.100.1", 8123, "a" * 32)
        )
        self.assertTrue(res2.ok)
        self.assertEqual(client.motion_arming_calls, [])

    async def test_uninstall_does_not_disarm_when_baseline_was_one(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(
            data={
                "event_token": "d" * 32,
                "detection_baseline": {
                    "motion_push_plan_enable": 1,
                    "motion_push_plan1": 999999,
                    "motion_armed": 1,
                },
            }
        )
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        coord.data.motion_armed = "1"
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
        self.assertEqual(client.motion_arming_calls, [])
        self.assertEqual(coord.data.motion_armed, "1")

    async def test_in_place_on_off_on_lifecycle_no_duplicate_tasks(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(entry_id="cam-cycle-1", data={"event_token": "a" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        coord.data.motion_armed = "0"
        client.initial_armed = "0"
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
            probe_timeout=0.05,
        )
        unreg = unittest.mock.AsyncMock()
        fake_ep = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unreg
        )
        with (
            patch.object(
                self.ld_mod,
                "async_register_event_endpoint",
                new=unittest.mock.AsyncMock(return_value=fake_ep),
            ) as reg_mock,
            patch.object(
                mgr,
                "_async_send_and_wait_probe",
                new=unittest.mock.AsyncMock(return_value=True),
            ),
        ):
            # ON
            await mgr.async_start()
            first_task = mgr._health_task
            self.assertIsNotNone(first_task)
            self.assertEqual(mgr.state.status, "active")
            self.assertEqual(reg_mock.await_count, 1)
            self.assertEqual(entry.data.get("detection_baseline", {}).get("motion_armed"), 0)
            self.assertEqual(client.motion_arming_calls, [(True, 2)])
            self.assertEqual(coord.data.motion_armed, "1")

            # Duplicate async_start() while active is a no-op
            await mgr.async_start()
            self.assertEqual(reg_mock.await_count, 1)
            self.assertIs(mgr._health_task, first_task)

            # OFF (in-place uninstall)
            await mgr.async_uninstall()
            self.assertIsNone(mgr._health_task)
            self.assertIsNone(mgr._endpoint)
            self.assertEqual(mgr.state.status, "disabled")
            self.assertEqual(client.motion_arming_calls, [(True, 2), (False, 2)])
            self.assertEqual(coord.data.motion_armed, "0")
            unreg.assert_awaited_once()

            # ON again (clean restart without duplicate background tasks)
            mgr.state.repair_failures = 2
            mgr.state.consecutive_misses = 1
            await mgr.async_start()
            self.assertIsNotNone(mgr._health_task)
            self.assertEqual(mgr.state.status, "active")
            self.assertEqual(mgr.state.repair_failures, 0)
            self.assertEqual(mgr.state.consecutive_misses, 0)
            self.assertEqual(reg_mock.await_count, 2)
            self.assertEqual(len(hass._background_task_names), 2)
            self.assertEqual(client.motion_arming_calls, [(True, 2), (False, 2), (True, 2)])
            await mgr.async_stop()

    async def test_coexist_gating_rejects_start(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry()
        client = _FakeClient()
        coord = _FakeCoordinator(client, is_coexist=True)
        mgr = self.ld_mod.LocalDetectionManager(hass, entry, coord)
        await mgr.async_start()
        self.assertEqual(mgr.state.status, "error_coexist")
        self.assertEqual(client.telnet_calls, [])

    async def test_ha_stop_event_cancels_health_loop_and_cleans_up(self) -> None:
        hass = _FakeHass()
        entry = _FakeEntry(entry_id="cam-stop-1", data={"event_token": "b" * 32})
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        mgr = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            source_ip_fn=lambda _h: "198.51.100.1",
        )
        unreg = unittest.mock.AsyncMock()
        fake_ep = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unreg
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
            self.assertIsNotNone(mgr._health_task)
            self.assertIsNotNone(mgr._stop_unsub)
            self.assertEqual(len(hass.bus._listeners.get("homeassistant_stop", [])), 1)

            await hass.bus.async_fire("homeassistant_stop")
            self.assertTrue(mgr._stopped)
            self.assertIsNone(mgr._health_task)
            self.assertIsNone(mgr._stop_unsub)
            unreg.assert_awaited_once()

        # Direct async_stop() on normal unload also unsubscribes the stop listener.
        unreg2 = unittest.mock.AsyncMock()
        fake_ep2 = self.ev_mod.EndpointHandle(
            use_sidecar=False, port=8123, async_unregister=unreg2
        )
        mgr2 = self.ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            source_ip_fn=lambda _h: "198.51.100.1",
        )
        with (
            patch.object(
                self.ld_mod,
                "async_register_event_endpoint",
                new=unittest.mock.AsyncMock(return_value=fake_ep2),
            ),
            patch.object(mgr2, "_async_initial_setup", new=unittest.mock.AsyncMock()),
        ):
            await mgr2.async_start()
            self.assertEqual(len(hass.bus._listeners.get("homeassistant_stop", [])), 1)
            await mgr2.async_stop()
            self.assertIsNone(mgr2._stop_unsub)
            self.assertEqual(hass.bus._listeners.get("homeassistant_stop", []), [])
            unreg2.assert_awaited_once()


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
        match = re.fullmatch(r"test -f (\S+)", cmd)
        if match:
            self._test_status = 0 if shlex.split(match[1])[0] in self.files else 1
            return b""
        if cmd == "echo __STATUS_$?__":
            return f"__STATUS_{self._test_status}__\r\n".encode("ascii")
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


class TestDevicePageControlsAndReloadSuppression(unittest.IsolatedAsyncioTestCase):
    def _load_platform_modules(self):
        ha = types.ModuleType("homeassistant")
        ha_comp = types.ModuleType("homeassistant.components")
        ha_sw = types.ModuleType("homeassistant.components.switch")
        ha_sw.SwitchDeviceClass = types.SimpleNamespace(SWITCH="switch")
        ha_sw.SwitchEntity = type("SwitchEntity", (), {})
        ha_sel = types.ModuleType("homeassistant.components.select")
        ha_sel.SelectEntity = type("SelectEntity", (), {})
        ha_num = types.ModuleType("homeassistant.components.number")
        ha_num.NumberEntity = type("NumberEntity", (), {})
        ha_num.NumberMode = types.SimpleNamespace(SLIDER="slider", BOX="box")
        ha_ce = types.ModuleType("homeassistant.config_entries")
        ha_ce.ConfigEntry = object
        ha_core = types.ModuleType("homeassistant.core")
        ha_core.HomeAssistant = object
        ha_exc = types.ModuleType("homeassistant.exceptions")
        ha_exc.HomeAssistantError = RuntimeError
        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_entity = types.ModuleType("homeassistant.helpers.entity")
        ha_entity.EntityCategory = types.SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")
        ha_event = types.ModuleType("homeassistant.helpers.event")
        ha_event.async_call_later = MagicMock()
        ha_restore = types.ModuleType("homeassistant.helpers.restore_state")
        ha_restore.RestoreEntity = type("RestoreEntity", (), {})
        ha_uc = types.ModuleType("homeassistant.helpers.update_coordinator")

        class _FakeDUC:
            def __class_getitem__(cls, item):
                return cls

            def __init__(self, hass, logger, *, config_entry, name, update_interval):
                self.hass = hass
                self.config_entry = config_entry
                self.name = name
                self.update_interval = update_interval

        ha_uc.DataUpdateCoordinator = _FakeDUC
        ha_uc.UpdateFailed = RuntimeError

        pkg_cc = types.ModuleType("custom_components")
        pkg_okam = types.ModuleType("custom_components.okam_local")
        pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

        entity_mod = types.ModuleType("custom_components.okam_local.entity")

        class _FakeOkamEntity:
            def __init__(self, coordinator, entry_id: str, key: str) -> None:
                self.coordinator = coordinator
                self.entry_id = entry_id
                self.key = key
                self._state_writes = 0

            def async_write_ha_state(self) -> None:
                self._state_writes += 1

        entity_mod.OkamEntity = _FakeOkamEntity

        def _load(name: str, rel: str):
            spec = importlib.util.spec_from_file_location(name, _INTEGRATION_DIR / rel)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
            return mod

        stubs = {
            "homeassistant": ha,
            "homeassistant.components": ha_comp,
            "homeassistant.components.switch": ha_sw,
            "homeassistant.components.select": ha_sel,
            "homeassistant.components.number": ha_num,
            "homeassistant.config_entries": ha_ce,
            "homeassistant.core": ha_core,
            "homeassistant.exceptions": ha_exc,
            "homeassistant.helpers": ha_helpers,
            "homeassistant.helpers.entity": ha_entity,
            "homeassistant.helpers.event": ha_event,
            "homeassistant.helpers.restore_state": ha_restore,
            "homeassistant.helpers.update_coordinator": ha_uc,
            "custom_components": pkg_cc,
            "custom_components.okam_local": pkg_okam,
            "custom_components.okam_local.entity": entity_mod,
        }
        with patch.dict(sys.modules, stubs):
            _load("custom_components.okam_local.const", "const.py")
            _load("custom_components.okam_local.okam", "okam/__init__.py")
            _load("custom_components.okam_local.okam.cipher", "okam/cipher.py")
            _load("custom_components.okam_local.okam.session", "okam/session.py")
            _load("custom_components.okam_local.okam.commands", "okam/commands.py")
            _load("custom_components.okam_local.okam.nvr", "okam/nvr.py")
            _load("custom_components.okam_local.okam.onvif", "okam/onvif.py")
            coord_mod = _load("custom_components.okam_local.coordinator", "coordinator.py")
            sw_mod = _load("custom_components.okam_local.switch", "switch.py")
            sel_mod = _load("custom_components.okam_local.select", "select.py")
            num_mod = _load("custom_components.okam_local.number", "number.py")
        return coord_mod, sw_mod, sel_mod, num_mod

    async def test_reload_suppression_selects_names_and_hold_number(self) -> None:
        coord_mod, sw_mod, sel_mod, num_mod = self._load_platform_modules()
        hass = _FakeHass()
        entry = _FakeEntry(entry_id="e1", options={})
        entry.update_listeners = [lambda *_args: None]
        creds = Credentials(host="198.51.100.10", owner_password="pw", user_id="123456")
        coord = coord_mod.OkamCoordinator(hass, entry, creds)
        mgr = types.SimpleNamespace(
            async_start=unittest.mock.AsyncMock(),
            async_uninstall=unittest.mock.AsyncMock(),
        )
        coord.detection_manager = mgr
        coord.async_update_listeners = MagicMock()

        self.assertFalse(coord.consume_suppress_reload())
        await coord.async_update_options_without_reload({"foo": 1})
        self.assertEqual(entry.options, {"foo": 1})
        self.assertTrue(coord.consume_suppress_reload())
        # One-shot counter clears atomically on read.
        self.assertFalse(coord.consume_suppress_reload())

        # Empty update is a no-op and does not increment counter.
        coord.update_entry_without_reload()
        self.assertFalse(coord.consume_suppress_reload())

        # Consecutive options + data updates (e.g. option toggle + token + baseline)
        # are each suppressed independently.
        await coord.async_update_options_without_reload({"bar": 2})
        coord.update_entry_without_reload(data={"event_token": "a" * 32})
        coord.update_entry_without_reload(
            data={"event_token": "a" * 32, "detection_baseline": {"motion_armed": 0}}
        )
        self.assertTrue(coord.consume_suppress_reload())
        self.assertTrue(coord.consume_suppress_reload())
        self.assertTrue(coord.consume_suppress_reload())
        self.assertFalse(coord.consume_suppress_reload())

        # Unchanged update returning False rolls back the counter so a real
        # subsequent Configure reload is not swallowed.
        orig_update = hass.config_entries.async_update_entry
        hass.config_entries.async_update_entry = lambda _entry, **_kw: False
        coord.update_entry_without_reload(options={"bar": 2})
        hass.config_entries.async_update_entry = orig_update
        self.assertFalse(coord.consume_suppress_reload())

        # Manager persistence helpers route through update_entry_without_reload.
        entry.data.clear()
        _, ld_mod, _ = _load_ha_modules()
        mgr_real = ld_mod.LocalDetectionManager(hass, entry, coord)
        tok = mgr_real._get_or_create_token()
        self.assertEqual(len(tok), 32)
        mgr_real._save_baseline({"motion_push_plan_enable": 1, "motion_armed": 0})
        self.assertTrue(coord.consume_suppress_reload())
        self.assertTrue(coord.consume_suppress_reload())
        self.assertFalse(coord.consume_suppress_reload())
        mgr_real._clear_persisted_state()
        self.assertTrue(coord.consume_suppress_reload())
        self.assertFalse(coord.consume_suppress_reload())

        sel = sel_mod.OkamMotionAlertsSelect(coord, entry.entry_id)
        self.assertEqual(sel.current_option, "O-KAM app")
        with self.assertRaises(RuntimeError):
            await sel.async_select_option("invalid destination")
        pending_on = asyncio.create_task(asyncio.sleep(30))
        coord.detection_start_task = pending_on
        await sel.async_select_option("Home Assistant")
        self.assertTrue(entry.options["local_detection"])
        self.assertEqual(sel.current_option, "Home Assistant")
        self.assertTrue(coord.consume_suppress_reload())
        self.assertTrue(pending_on.cancelled() or pending_on.cancelling() > 0)
        self.assertIsNone(coord.detection_start_task)
        mgr.async_start.assert_awaited_once()
        self.assertEqual(coord.async_update_listeners.call_count, 1)
        with self.assertRaises(asyncio.CancelledError):
            await pending_on

        mgr.async_uninstall.return_value = False
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            await sel.async_select_option("O-KAM app")
        self.assertTrue(entry.options["local_detection"])
        mgr.async_uninstall.assert_awaited_once()
        mgr.async_uninstall.reset_mock()
        mgr.async_uninstall.return_value = True

        pending_off = asyncio.create_task(asyncio.sleep(30))
        coord.detection_start_task = pending_off
        await sel.async_select_option("O-KAM app")
        self.assertFalse(entry.options["local_detection"])
        self.assertEqual(sel.current_option, "O-KAM app")
        self.assertTrue(coord.consume_suppress_reload())
        self.assertTrue(pending_off.cancelled() or pending_off.cancelling() > 0)
        self.assertIsNone(coord.detection_start_task)
        mgr.async_uninstall.assert_awaited_once()
        self.assertEqual(coord.async_update_listeners.call_count, 2)
        with self.assertRaises(asyncio.CancelledError):
            await pending_off

        # Night vision select (3-state param=14)
        commands_called: list[int] = []

        async def _fake_async_command(fn):
            fake_cli = types.SimpleNamespace(
                ir_cut_mode=lambda _sess, mode: commands_called.append(mode)
            )
            fn(fake_cli, object())

        coord.async_command = _fake_async_command
        coord.async_request_heavy_refresh = unittest.mock.AsyncMock()
        coord.data.ircut = "1"
        dn = sel_mod.OkamDayNightMode(coord, entry.entry_id, "day_night_mode")
        self.assertEqual(dn._attr_name, "Night vision")
        self.assertEqual(dn._attr_translation_key, "day_night_mode")
        self.assertEqual(dn._attr_entity_category, "config")
        self.assertEqual(dn.current_option, "auto")
        await dn.async_select_option("always_day")
        self.assertEqual(coord.data.ircut, "0")
        self.assertEqual(coord.data.camera_params["ircut"], "0")
        self.assertEqual(dn.current_option, "always_day")
        await dn.async_select_option("always_night")
        self.assertEqual(coord.data.ircut, "2")
        self.assertEqual(coord.data.camera_params["ircut"], "2")
        self.assertEqual(dn.current_option, "always_night")
        await dn.async_select_option("auto")
        self.assertEqual(commands_called, [0, 2, 1])
        self.assertEqual(coord.async_request_heavy_refresh.await_count, 3)
        with self.assertRaises(RuntimeError):
            await dn.async_select_option("invalid")

        # Entity display names, categories, translation keys, and retired switch removal
        self.assertEqual(sw_mod.OkamMotionArm._attr_name, "Motion detection")
        self.assertEqual(sw_mod.OkamTracking._attr_name, "Person tracking")
        self.assertFalse(hasattr(sw_mod.OkamTracking, "_attr_entity_category"))
        self.assertEqual(sw_mod.OkamOsdSwitch._attr_name, "Show timestamp on video")
        self.assertEqual(sw_mod.OkamOsdSwitch._attr_entity_category, "config")
        self.assertTrue(getattr(sw_mod.OkamOsdSwitch, "_attr_entity_registry_enabled_default", True))
        self.assertEqual(sw_mod.OkamHideLedSwitch._attr_name, "Hide status LED")
        self.assertEqual(sw_mod.OkamHideLedSwitch._attr_entity_category, "config")
        self.assertFalse(sw_mod.OkamHideLedSwitch._attr_entity_registry_enabled_default)
        self.assertEqual(sw_mod.OkamHumanoidFrameSwitch._attr_name, "Show person outline")
        self.assertEqual(sw_mod.OkamHumanoidFrameSwitch._attr_entity_category, "config")
        self.assertEqual(num_mod.OkamVolumeNumber._attr_entity_category, "config")
        self.assertEqual(sel_mod.OkamNightMode._attr_name, "Night light mode")
        self.assertEqual(sel_mod.OkamNightMode._attr_translation_key, "night_mode")
        self.assertEqual(sel_mod.OkamNightMode._attr_entity_category, "config")
        self.assertEqual(
            sel_mod.NIGHT_MODES, {"0": "infrared", "1": "white_led", "2": "smart"}
        )
        self.assertEqual(sel_mod.OkamFlipMode._attr_name, "Image rotation")
        self.assertEqual(sel_mod.OkamFlipMode._attr_translation_key, "flip_mode")
        self.assertEqual(sel_mod.OkamFlipMode._attr_entity_category, "config")
        self.assertEqual(
            sel_mod.FLIP_MODES,
            {
                "0": "normal",
                "1": "vertical_flip",
                "2": "horizontal_mirror",
                "3": "flip_mirror",
            },
        )
        self.assertFalse(hasattr(sw_mod, "OkamIRCut"))
        self.assertFalse(hasattr(sw_mod, "OkamLocalDetectionSwitch"))

        num = num_mod.OkamMotionHoldNumber(coord, entry.entry_id)
        self.assertEqual(num.native_value, 60.0)
        await num.async_set_native_value(120.4)
        self.assertEqual(entry.options["detection_hold_seconds"], 120)
        self.assertEqual(num.native_value, 120.0)
        self.assertTrue(coord.consume_suppress_reload())

        # Clamps to 10..600
        await num.async_set_native_value(2.0)
        self.assertEqual(entry.options["detection_hold_seconds"], 10)
        self.assertTrue(coord.consume_suppress_reload())
        await num.async_set_native_value(999.0)
        self.assertEqual(entry.options["detection_hold_seconds"], 600)
        self.assertTrue(coord.consume_suppress_reload())

        # Platform setup skips motion alerts & hold number in coexist mode
        coexist_creds = Credentials(host="198.51.100.10", owner_password="pw", user_id="")
        coexist_coord = coord_mod.OkamCoordinator(hass, entry, coexist_creds)
        coexist_coord.data.status = {"haveMotor": "0", "haveHorn": "0", "haveMic": "0"}
        coexist_entry = types.SimpleNamespace(entry_id="e2", runtime_data=coexist_coord)
        added_sw: list = []
        added_sel: list = []
        added_num: list = []
        await sw_mod.async_setup_entry(hass, coexist_entry, added_sw.extend)
        await sel_mod.async_setup_entry(hass, coexist_entry, added_sel.extend)
        await num_mod.async_setup_entry(hass, coexist_entry, added_num.extend)
        self.assertFalse(
            any(type(x).__name__ in ("OkamIRCut", "OkamLocalDetectionSwitch") for x in added_sw)
        )
        self.assertFalse(
            any(isinstance(x, sel_mod.OkamMotionAlertsSelect) for x in added_sel)
        )
        self.assertEqual(added_num, [])


class TestConfigFlowQrAndOptions(unittest.IsolatedAsyncioTestCase):
    def _load_config_flow(self):
        class _Key:
            def __init__(self, key, default=None):
                self.schema = key
                self.default = default

        class _Schema:
            def __init__(self, schema):
                self.schema = schema

        class _Section:
            def __init__(self, schema, options=None):
                self.schema = schema
                self.options = options or {}

        vol_mod = types.ModuleType("voluptuous")
        vol_mod.Schema = _Schema
        vol_mod.Required = lambda key, default=None: _Key(key, default)
        vol_mod.Optional = lambda key, default=None: _Key(key, default)
        vol_mod.All = lambda *args: args
        vol_mod.Length = lambda **kw: kw
        vol_mod.In = lambda container: container
        vol_mod.Coerce = lambda t: t
        vol_mod.Range = lambda **kw: kw

        class _FakeConfigFlow:
            def __init_subclass__(cls, **kwargs):
                super().__init_subclass__()

            def async_show_form(self, *, step_id, data_schema=None, description_placeholders=None, errors=None):
                return {
                    "type": "form",
                    "step_id": step_id,
                    "data_schema": data_schema,
                    "description_placeholders": description_placeholders or {},
                    "errors": errors or {},
                }

        class _FakeOptionsFlow:
            def async_show_form(self, *, step_id, data_schema=None, errors=None):
                return {
                    "type": "form",
                    "step_id": step_id,
                    "data_schema": data_schema,
                    "errors": errors or {},
                }

            def async_create_entry(self, *, title, data):
                return {"type": "create_entry", "title": title, "data": data}

        ha = types.ModuleType("homeassistant")
        ha_ce = types.ModuleType("homeassistant.config_entries")
        ha_ce.ConfigFlow = _FakeConfigFlow
        ha_ce.OptionsFlow = _FakeOptionsFlow
        ha_ce.ConfigEntry = object
        ha_core = types.ModuleType("homeassistant.core")
        ha_core.callback = lambda fn: fn
        ha_def = types.ModuleType("homeassistant.data_entry_flow")
        ha_def.FlowResult = dict
        ha_def.section = lambda schema, options=None: _Section(schema, options)
        ha_helpers = types.ModuleType("homeassistant.helpers")
        ha_sel = types.ModuleType("homeassistant.helpers.selector")
        ha_sel.SelectOptionDict = lambda **kw: kw
        ha_sel.SelectSelector = lambda cfg: cfg
        ha_sel.SelectSelectorConfig = lambda **kw: kw
        ha_sel.SelectSelectorMode = types.SimpleNamespace(LIST="list")
        ha_sel.TextSelector = lambda cfg: cfg
        ha_sel.TextSelectorConfig = lambda **kw: kw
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
            cf_mod = _load("custom_components.okam_local.config_flow", "config_flow.py")
        return cf_mod

    async def test_qr_show_unpacks_probe_tuple_and_saves_tuid(self) -> None:
        cf_mod = self._load_config_flow()
        flow = cf_mod.OkamConfigFlow()
        adopted_tuids: list[str] = []
        created_payloads: list[dict] = []
        adopted_done = asyncio.Event()

        async def _exec(fn, *args):
            return fn(*args)

        async def _flow_init(_domain, *, context, data):
            created_payloads.append(dict(data))
            return {"type": "create_entry"}

        flow.hass = types.SimpleNamespace(
            data={},
            async_add_executor_job=_exec,
            async_create_task=asyncio.create_task,
            config_entries=types.SimpleNamespace(
                async_entries=lambda _: [], flow=types.SimpleNamespace(async_init=_flow_init)
            ),
        )
        flow._async_current_entries = lambda: []
        flow._qr_token = "tok-ld-1"
        flow._qr_name_prefix = "Hall"
        flow._qr_rtsp_password = "888888"

        def _fake_adopt(host, user_id, name, area, rtsp_pwd, cfg, tuid, *extra):
            adopted_tuids.append(tuid)
            adopted_done.set()
            from okam.adopt import AdoptionResult
            from okam.session import Credentials

            return AdoptionResult(
                credentials=Credentials(
                    host=host,
                    owner_password="pw",
                    user_id=user_id,
                    login_token="tok",
                    device_password="888888",
                    vuid="VUID-20",
                    transport_uid=tuid,
                ),
                rtsp_unlocked=True,
            )

        async def _stop_after_first(_sec):
            if flow._qr_session is not None:
                flow._qr_session.request_stop()

        flow._qr_sleep_fn = _stop_after_first

        with (
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.19", "198.51.100.20"], {}, {}),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
            patch.object(
                cf_mod,
                "_probe_factory_state",
                side_effect=lambda host, *_: (
                    "unbound", "HLP2P-TUID-TEST" if host.endswith(".20") else "OTHER"
                ),
            ),
            patch.object(cf_mod.okam_adopt, "adopt", side_effect=_fake_adopt),
        ):
            res_show = await flow.async_step_qr_show()
            self.assertEqual(res_show["type"], "form")
            self.assertEqual(res_show["step_id"], "qr_show")
            await flow._qr_session.task
            self.assertFalse(adopted_done.is_set())
            review = await flow.async_step_qr_show({})
            self.assertEqual(review["step_id"], "qr_confirm")
            self.assertEqual(next(iter(review["data_schema"].schema)).default, [])
            self.assertEqual(len(flow._qr_session.candidates), 2)
            self.assertFalse(adopted_done.is_set())
            flow.async_show_progress = lambda **kw: kw
            progress = await flow.async_step_qr_confirm({"cameras": ["198.51.100.20"]})
            await asyncio.wait_for(progress["progress_task"], timeout=2)
            self.assertTrue(adopted_done.is_set())
            res_summary = await flow.async_step_qr_summary()

        self.assertEqual(res_summary["type"], "form")
        self.assertEqual(res_summary["step_id"], "qr_summary")
        self.assertEqual(adopted_tuids, ["HLP2P-TUID-TEST"])
        self.assertEqual(len(created_payloads), 1)
        self.assertEqual(created_payloads[0]["transport_uid"], "HLP2P-TUID-TEST")
        self.assertEqual(created_payloads[0]["name"], "Hall 01")

    async def test_options_flow_advanced_section_and_preserves_motion_options(self) -> None:
        cf_mod = self._load_config_flow()

        async def _exec(fn, *args):
            return fn(*args)

        entry = _FakeEntry(
            entry_id="opt-1",
            data={
                "host": "198.51.100.10",
                "owner_password": "pw",
                "user_id": "123456",
                "login_token": "orig-tok",
                "rtsp_password": "old",
            },
            options={
                "local_detection": True,
                "detection_hold_seconds": 180,
                "event_port": 3005,
                "event_strict_peer": False,
            },
        )
        flow = cf_mod.OkamOptionsFlow(entry)
        flow.hass = types.SimpleNamespace(
            http=types.SimpleNamespace(ssl_certificate=None),
            async_add_executor_job=_exec,
        )

        # Form schema: rtsp_password top-level, advanced section collapsed,
        # no local_detection/detection_hold_seconds, no event_port without HTTPS.
        form = await flow.async_step_init()
        top_keys = {k.schema: v for k, v in form["data_schema"].schema.items()}
        self.assertIn("rtsp_password", top_keys)
        self.assertIn("sidebar_panel", top_keys)
        self.assertFalse(next(k.default for k in form["data_schema"].schema if k.schema == "sidebar_panel"))
        self.assertIn("advanced", top_keys)
        self.assertNotIn("local_detection", top_keys)
        self.assertNotIn("detection_hold_seconds", top_keys)
        adv_section = top_keys["advanced"]
        self.assertEqual(adv_section.options, {"collapsed": True})
        adv_keys = {k.schema for k in adv_section.schema.schema}
        self.assertEqual(adv_keys, {"go2rtc_url", "login_token", "event_strict_peer"})

        # With HTTPS enabled, event_port appears inside advanced.
        flow.hass.http.ssl_certificate = "/cert.pem"
        form_https = await flow.async_step_init()
        adv_keys_https = {
            k.schema
            for k in {k.schema: v for k, v in form_https["data_schema"].schema.items()}[
                "advanced"
            ].schema.schema
        }
        self.assertIn("event_port", adv_keys_https)

        # Invalid URL inside advanced reports error.
        bad = await flow.async_step_init(
            {"rtsp_password": "old", "advanced": {"go2rtc_url": "ftp://bad"}}
        )
        self.assertEqual(bad["errors"], {"base": "invalid_url"})

        # Valid submit unwraps advanced and preserves local_detection / hold.
        res = await flow.async_step_init(
            {
                "rtsp_password": "old",
                "advanced": {
                    "go2rtc_url": "http://127.0.0.1:1984/",
                    "login_token": "new-tok",
                    "event_port": 3010,
                    "event_strict_peer": True,
                },
            }
        )
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(
            res["data"],
            {
                "rtsp_password": "old",
                "go2rtc_url": "http://127.0.0.1:1984",
                "login_token": "new-tok",
                "local_detection": True,
                "detection_hold_seconds": 180,
                "event_port": 3010,
                "event_strict_peer": True,
                "sidebar_panel": False,
            },
        )

        # Opting in to sidebar_panel saves True in both owner and coexist modes.
        opt_in_owner = await flow.async_step_init(
            {
                "rtsp_password": "old",
                "sidebar_panel": True,
                "advanced": {"go2rtc_url": ""},
            }
        )
        self.assertEqual(opt_in_owner["type"], "create_entry")
        self.assertTrue(opt_in_owner["data"]["sidebar_panel"])

        # Coexist mode: advanced section contains only go2rtc_url, sidebar_panel allowed.
        coexist_entry = _FakeEntry(
            entry_id="opt-2",
            data={"host": "198.51.100.11", "owner_password": "pw", "user_id": ""},
            options={},
        )
        coexist_flow = cf_mod.OkamOptionsFlow(coexist_entry)
        coexist_flow.hass = types.SimpleNamespace(
            http=types.SimpleNamespace(ssl_certificate="/cert.pem"),
            async_add_executor_job=_exec,
        )
        c_form = await coexist_flow.async_step_init()
        c_adv_keys = {
            k.schema
            for k in {k.schema: v for k, v in c_form["data_schema"].schema.items()}[
                "advanced"
            ].schema.schema
        }
        self.assertEqual(c_adv_keys, {"go2rtc_url"})
        c_top_keys = {k.schema for k in c_form["data_schema"].schema}
        self.assertIn("sidebar_panel", c_top_keys)
        c_opt_in = await coexist_flow.async_step_init(
            {"sidebar_panel": True, "advanced": {"go2rtc_url": ""}}
        )
        self.assertEqual(c_opt_in["type"], "create_entry")
        self.assertTrue(c_opt_in["data"]["sidebar_panel"])


class TestLastMotionImageEntity(unittest.IsolatedAsyncioTestCase):
    def _load_image_module(self):
        ev_mod, ld_mod, _ha_ir = _load_ha_modules()

        ha = types.ModuleType("homeassistant")
        ha_comp = types.ModuleType("homeassistant.components")
        ha_img = types.ModuleType("homeassistant.components.image")

        class _FakeImageEntity:
            _attr_content_type = "image/jpeg"

            def __init__(self, hass, verify_ssl: bool = False) -> None:
                self.hass = hass
                self.verify_ssl = verify_ssl
                self.access_tokens: list[str] = ["tok-stub-1"]
                self.content_type = self._attr_content_type

            @property
            def image_last_updated(self) -> datetime.datetime | None:
                return None

            @property
            def state(self) -> str | None:
                updated = self.image_last_updated
                return updated.isoformat() if updated is not None else None

            @property
            def entity_picture(self) -> str | None:
                if not self.access_tokens:
                    return None
                return f"/api/image_proxy/image.cam?token={self.access_tokens[-1]}"

            async def async_added_to_hass(self) -> None:
                return None

            async def async_will_remove_from_hass(self) -> None:
                return None

        ha_img.ImageEntity = _FakeImageEntity
        ha_ce = types.ModuleType("homeassistant.config_entries")
        ha_ce.ConfigEntry = object
        ha_core = types.ModuleType("homeassistant.core")
        ha_core.HomeAssistant = object
        ha_core.callback = lambda fn: fn

        pkg_cc = types.ModuleType("custom_components")
        pkg_okam = types.ModuleType("custom_components.okam_local")
        pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

        entity_mod = types.ModuleType("custom_components.okam_local.entity")

        class _FakeOkamEntity:
            _attr_has_entity_name = True

            def __init__(self, coordinator, entry_id: str, suffix: str) -> None:
                self.coordinator = coordinator
                self._entry_id = entry_id
                vuid = coordinator.creds.vuid or coordinator.creds.host
                self._attr_unique_id = f"{vuid}_{suffix}"
                self._state_writes = 0

            @property
            def unique_id(self) -> str:
                return self._attr_unique_id

            @property
            def name(self) -> str | None:
                return getattr(self, "_attr_name", None)

            def async_write_ha_state(self) -> None:
                self._state_writes += 1

            async def async_added_to_hass(self) -> None:
                return None

            async def async_will_remove_from_hass(self) -> None:
                return None

        entity_mod.OkamEntity = _FakeOkamEntity

        coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
        coord_mod.OkamCoordinator = object

        stubs = {
            "homeassistant": ha,
            "homeassistant.components": ha_comp,
            "homeassistant.components.image": ha_img,
            "homeassistant.config_entries": ha_ce,
            "homeassistant.core": ha_core,
            "custom_components": pkg_cc,
            "custom_components.okam_local": pkg_okam,
            "custom_components.okam_local.entity": entity_mod,
            "custom_components.okam_local.coordinator": coord_mod,
        }
        with patch.dict(sys.modules, stubs):
            spec = importlib.util.spec_from_file_location(
                "custom_components.okam_local.image", _INTEGRATION_DIR / "image.py"
            )
            assert spec and spec.loader
            img_mod = importlib.util.module_from_spec(spec)
            sys.modules["custom_components.okam_local.image"] = img_mod
            spec.loader.exec_module(img_mod)
        return ev_mod, ld_mod, img_mod

    async def test_manager_snapshot_lifecycle_and_entity_behavior(self) -> None:
        _ev_mod, ld_mod, img_mod = self._load_image_module()
        hass = _FakeHass()
        entry = _FakeEntry(entry_id="img-1")
        client = _FakeClient()
        coord = _FakeCoordinator(client)
        coord.creds = Credentials(
            host="198.51.100.10", owner_password="pw", user_id="123456", vuid="VUID123"
        )
        t0 = datetime.datetime(2026, 12, 20, 10, 0, 0, tzinfo=datetime.timezone.utc)
        now = [t0]
        mgr = ld_mod.LocalDetectionManager(
            hass,
            entry,
            coord,
            now_fn=lambda: now[0],
            telnet_factory=lambda _h: _FakeTelnet(),
            port_check=lambda _h, _p: False,
        )
        coord.detection_manager = mgr

        added = []
        await img_mod.async_setup_entry(hass, types.SimpleNamespace(runtime_data=coord, entry_id="img-1"), added.extend)
        self.assertEqual(len(added), 1)
        ent = added[0]
        self.assertEqual(ent.unique_id, "VUID123_last_motion")
        self.assertEqual(ent.name, "Last motion")
        self.assertEqual(ent.content_type, "image/jpeg")
        self.assertEqual(ent.access_tokens, ["tok-stub-1"])
        self.assertIsNotNone(ent.entity_picture)
        self.assertIsNone(ent.state)
        self.assertIsNone(await ent.async_image())
        self.assertNotIn("last_image", repr(mgr.state))

        await ent.async_added_to_hass()
        snap1 = b"\xff\xd8\xff\xe0SNAP1\xff\xd9"
        snap2 = b"\xff\xd8\xff\xe0SNAP2\xff\xd9"

        with patch.object(ld_mod.LocalDetectionManager, "hold_seconds", new=0.05):
            # Probe with JPEG must NOT update snapshot or trigger image state write
            mgr.handle_event(
                parse_event_parts([("x:type", b"10"), ("x:action", b"40"), ("file", snap1)])
            )
            self.assertIsNone(mgr.last_image_bytes)
            self.assertIsNone(mgr.last_image_updated)
            self.assertEqual(ent._state_writes, 0)

            # Real motion with JPEG updates snapshot and writes image state once
            now[0] = t0 + datetime.timedelta(seconds=5)
            mgr.handle_event(
                parse_event_parts([("notice", b'{"type":"10","action":"41"}'), ("file", snap1)])
            )
            self.assertEqual(mgr.last_image_bytes, snap1)
            self.assertEqual(mgr.last_image_updated, now[0])
            self.assertEqual(await ent.async_image(), snap1)
            self.assertEqual(ent.state, now[0].isoformat())
            self.assertEqual(ent._state_writes, 1)

            # Hold expiry must NOT trigger redundant image state write
            await asyncio.sleep(0.08)
            self.assertFalse(mgr.is_detected)
            self.assertEqual(ent._state_writes, 1)
            self.assertEqual(await ent.async_image(), snap1)

            # Probe after real motion must NOT overwrite snapshot or write state
            now[0] = t0 + datetime.timedelta(seconds=10)
            mgr.handle_event(
                parse_event_parts([("x:type", b"10"), ("x:action", b"40"), ("file", snap2)])
            )
            self.assertEqual(mgr.last_image_bytes, snap1)
            self.assertEqual(ent._state_writes, 1)

            # Real motion without JPEG preserves previous snapshot
            now[0] = t0 + datetime.timedelta(seconds=15)
            mgr.handle_event(
                parse_event_parts([("notice", b'{"type":"10","action":"41"}')])
            )
            self.assertEqual(mgr.last_image_bytes, snap1)
            self.assertEqual(ent._state_writes, 1)

            # Stop clears snapshot and notifies image entity
            await mgr.async_stop()
            self.assertIsNone(mgr.last_image_bytes)
            self.assertIsNone(mgr.last_image_updated)
            self.assertIsNone(await ent.async_image())
            self.assertIsNone(ent.state)
            self.assertEqual(ent._state_writes, 2)

            # Real motion again then uninstall also clears snapshot
            now[0] = t0 + datetime.timedelta(seconds=20)
            mgr.handle_event(
                parse_event_parts([("notice", b'{"type":"10","action":"41"}'), ("file", snap2)])
            )
            self.assertEqual(mgr.last_image_bytes, snap2)
            await mgr.async_uninstall()
            self.assertIsNone(mgr.last_image_bytes)
            self.assertIsNone(mgr.last_image_updated)

        await ent.async_will_remove_from_hass()

    async def test_image_setup_skipped_in_coexist_mode(self) -> None:
        _ev_mod, _ld_mod, img_mod = self._load_image_module()
        hass = _FakeHass()
        coord = _FakeCoordinator(_FakeClient())
        coord.is_coexist = True
        added = []
        await img_mod.async_setup_entry(
            hass, types.SimpleNamespace(runtime_data=coord, entry_id="coex-1"), added.extend
        )
        self.assertEqual(added, [])

    async def test_async_start_cancelled_cleans_up_endpoint_and_restarts_cleanly(
        self,
    ) -> None:
        _, ld_mod, _ = self._load_image_module()
        hass = _FakeHass()
        entry = _FakeEntry(
            entry_id="cancel-1",
            data={"host": "198.51.100.77", "owner_password": "pw", "user_id": "1"},
            options={"local_detection": True},
        )
        coord = _FakeCoordinator(_FakeClient())
        mgr = ld_mod.LocalDetectionManager(
            hass, entry, coord, source_ip_fn=lambda _h: "198.51.100.2"
        )
        entered_setup = asyncio.Event()
        release_setup = asyncio.Event()
        unreg_calls = 0

        class _FakeEndpoint:
            port = 18080

            async def async_unregister(self) -> None:
                nonlocal unreg_calls
                unreg_calls += 1

        async def _blocking_setup(_url: str) -> None:
            entered_setup.set()
            await release_setup.wait()

        with (
            patch.object(
                ld_mod,
                "async_register_event_endpoint",
                unittest.mock.AsyncMock(return_value=_FakeEndpoint()),
            ),
            patch.object(mgr, "_async_initial_setup", side_effect=_blocking_setup),
        ):
            task = asyncio.create_task(mgr.async_start())
            await asyncio.wait_for(entered_setup.wait(), timeout=2.0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(unreg_calls, 1)
        self.assertIsNone(mgr._endpoint)
        self.assertIsNone(mgr._health_task)

        # Subsequent manual async_start() succeeds cleanly.
        release_setup.set()
        with (
            patch.object(
                ld_mod,
                "async_register_event_endpoint",
                unittest.mock.AsyncMock(return_value=_FakeEndpoint()),
            ),
            patch.object(mgr, "_async_initial_setup", unittest.mock.AsyncMock()),
        ):
            await mgr.async_start()
        self.assertIsNotNone(mgr._endpoint)
        self.assertIsNotNone(mgr._health_task)
        await mgr.async_stop()

    async def test_acquire_sidecar_serializes_concurrent_starts_and_cleans_on_cancel(
        self,
    ) -> None:
        ev_mod, _ld_mod, _img_mod = self._load_image_module()
        hass = _FakeHass()
        dispatcher = ev_mod.get_event_dispatcher(hass)

        starts = 0
        cleanups = 0
        in_start = asyncio.Event()
        release_start = asyncio.Event()

        class _FakeRunner:
            def __init__(self, _app, access_log=None) -> None:
                pass

            async def setup(self) -> None:
                return None

            async def cleanup(self) -> None:
                nonlocal cleanups
                cleanups += 1

        class _FakeSite:
            def __init__(self, _runner, host, port) -> None:
                self.port = port

            async def start(self) -> None:
                nonlocal starts
                starts += 1
                if starts > 1:
                    raise OSError("Address already in use")
                in_start.set()
                await release_start.wait()

        class _FakeApp:
            def __init__(self, **_kwargs) -> None:
                self.router = types.SimpleNamespace(add_post=lambda *_a, **_kw: None)

        with (
            patch.object(ev_mod.web, "Application", _FakeApp),
            patch.object(ev_mod.web, "AppRunner", _FakeRunner),
            patch.object(ev_mod.web, "TCPSite", _FakeSite),
        ):
            t1 = asyncio.create_task(ev_mod._acquire_sidecar(hass, dispatcher, 3002, "e1"))
            await asyncio.wait_for(in_start.wait(), timeout=2.0)
            t2 = asyncio.create_task(ev_mod._acquire_sidecar(hass, dispatcher, 3002, "e2"))
            t3 = asyncio.create_task(ev_mod._acquire_sidecar(hass, dispatcher, 3002, "e3"))
            await asyncio.sleep(0)
            release_start.set()
            await asyncio.gather(t1, t2, t3)

        self.assertEqual(starts, 1)
        self.assertEqual(cleanups, 0)
        self.assertEqual(hass.data[ev_mod._DATA_SIDECARS][3002].refs, {"e1", "e2", "e3"})

        await ev_mod._release_sidecar(hass, 3002, "e1")
        await ev_mod._release_sidecar(hass, 3002, "e2")
        self.assertEqual(cleanups, 0)
        await ev_mod._release_sidecar(hass, 3002, "e3")
        self.assertEqual(cleanups, 1)
        self.assertNotIn(3002, hass.data[ev_mod._DATA_SIDECARS])

        # Cancellation mid-site.start() must clean up runner instead of leaking socket.
        starts = 0
        cleanups = 0
        in_start.clear()
        release_start.clear()
        with (
            patch.object(ev_mod.web, "Application", _FakeApp),
            patch.object(ev_mod.web, "AppRunner", _FakeRunner),
            patch.object(ev_mod.web, "TCPSite", _FakeSite),
        ):
            t_cancel = asyncio.create_task(
                ev_mod._acquire_sidecar(hass, dispatcher, 3003, "e-cancel")
            )
            await asyncio.wait_for(in_start.wait(), timeout=2.0)
            t_cancel.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t_cancel

        self.assertEqual(cleanups, 1)
        self.assertNotIn(3003, hass.data[ev_mod._DATA_SIDECARS])


if __name__ == "__main__":
    unittest.main()
