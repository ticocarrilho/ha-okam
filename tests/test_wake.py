"""Offline unit tests for okam.wake and wake_store (loopback & mocked HTTP only)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import io
import json
import logging
import os
import struct
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

_INTEGRATION_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"
)
if str(_INTEGRATION_DIR) not in sys.path:
    sys.path.insert(0, str(_INTEGRATION_DIR))

from okam.wake import (  # noqa: E402
    DEFAULT_FALLBACK_REGIONS,
    DEFAULT_MASTER_HOST,
    MAX_DART_SOURCE_BYTES,
    MAX_FRAME_BYTES,
    OFFICIAL_SDK_WAKE_SUFFIX,
    LiteOsWakeClient,
    WakeCredentials,
    WakeError,
    WakeNotRegisteredError,
    WakeProtocolError,
    WakeState,
    WakeUnreachableError,
    encode_frame,
    extract_wake_credentials_from_zip,
    extract_wake_credentials_from_zip_file,
    master_host_for_region,
    parse_state_from_frame,
    read_frame,
    redact_did,
    redact_ip,
    sign_payload,
    verify_signature,
)

_SAMPLE_DART = (
    "class Demo {\n"
    "  void sign(Map data) {\n"
    "    data['AccessKey'] = 'SampleAccess1234';\n"
    "    final secretKey = 'SampleSecret5678';\n"
    "  }\n"
    "}\n"
)


def _make_sdk_zip(
    dart_text: str = _SAMPLE_DART,
    *,
    member_name: str = "SDK/" + OFFICIAL_SDK_WAKE_SUFFIX,
    extra_members: list[tuple[str, str]] | None = None,
) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(member_name, dart_text)
        for name, content in extra_members or ():
            zf.writestr(name, content)
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


async def _close_writer(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


class _FakeWakeNodeServer:
    """In-process TCP wake node simulator for offline tests."""

    def __init__(
        self,
        creds: WakeCredentials,
        *,
        initial_state: str = "sleep",
        offline_time: int | None = None,
        wake_push_delay: float | None = 0.05,
        wake_push_event: str = "online",
        wake_push_payload: dict[str, Any] | None = None,
        fragment_bytes: int | None = None,
        require_signature: bool = True,
        close_after_get_status: bool = False,
        close_immediately: bool = False,
        truncate_after_header: bool = False,
        ignore_keepalive_get_status: bool = False,
        read_timeout: float = 10.0,
    ) -> None:
        self.creds = creds
        self.state = initial_state
        self.offline_time = offline_time
        self.wake_push_delay = wake_push_delay
        self.wake_push_event = wake_push_event
        self.wake_push_payload = wake_push_payload
        self.fragment_bytes = fragment_bytes
        self.require_signature = require_signature
        self.close_after_get_status = close_after_get_status
        self.close_immediately = close_immediately
        self.truncate_after_header = truncate_after_header
        self.ignore_keepalive_get_status = ignore_keepalive_get_status
        self.read_timeout = read_timeout
        self.received_events: list[dict[str, Any]] = []
        self.bad_signatures = 0
        self.connection_count = 0
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _send_framed(self, writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
        raw = encode_frame(payload)
        if self.fragment_bytes is None:
            writer.write(raw)
            await writer.drain()
            return
        step = max(1, self.fragment_bytes)
        for idx in range(0, len(raw), step):
            writer.write(raw[idx : idx + step])
            await writer.drain()
            await asyncio.sleep(0.001)

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connection_count += 1
        wake_tasks: list[asyncio.Task[None]] = []
        get_status_seen = 0
        try:
            if self.close_immediately:
                return
            while True:
                try:
                    msg = await read_frame(reader, timeout=self.read_timeout)
                except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                    break
                if self.require_signature and not verify_signature(msg, self.creds):
                    self.bad_signatures += 1
                    break
                self.received_events.append(msg)

                ev = msg.get("event")
                did = msg.get("did", "")
                if ev == "register":
                    await self._send_framed(writer, {"event": "register", "ret": 1})
                elif ev == "toDevice":
                    await self._send_framed(writer, {"event": "toDevice", "did": did, "ret": 1})
                    if msg.get("cmd") == "wakeup" and self.wake_push_delay is not None:

                        async def _push_wake(target_did: str) -> None:
                            await asyncio.sleep(self.wake_push_delay or 0.0)
                            self.state = "activation"
                            payload = (
                                dict(self.wake_push_payload)
                                if self.wake_push_payload is not None
                                else {"event": self.wake_push_event, "did": target_did}
                            )
                            payload.setdefault("did", target_did)
                            try:
                                await self._send_framed(writer, payload)
                            except (ConnectionError, OSError):
                                pass

                        wake_tasks.append(asyncio.create_task(_push_wake(str(did))))
                elif ev == "getStatus":
                    get_status_seen += 1
                    if self.ignore_keepalive_get_status and get_status_seen > 1:
                        continue
                    if self.truncate_after_header:
                        writer.write(struct.pack(">I", 64) + b'{"event":"getS')
                        await writer.drain()
                        break
                    reply: dict[str, Any] = {
                        "event": "getStatus",
                        "did": did,
                        "status": self.state,
                    }
                    if self.offline_time is not None:
                        reply["offlineTime"] = self.offline_time
                    await self._send_framed(writer, reply)
                    if self.close_after_get_status:
                        break
        finally:
            for task in wake_tasks:
                if not task.done():
                    task.cancel()
            await _close_writer(writer)


class _FakeMasterServer:
    """In-process TCP liteos-master directory simulator for offline tests."""

    def __init__(
        self,
        creds: WakeCredentials,
        *,
        device_map: dict[str, tuple[str, int]],
        require_signature: bool = True,
        malformed_reply: dict[str, Any] | None = None,
        raw_reply: bytes | None = None,
        fragment_bytes: int | None = None,
    ) -> None:
        self.creds = creds
        self.device_map = device_map
        self.require_signature = require_signature
        self.malformed_reply = malformed_reply
        self.raw_reply = raw_reply
        self.fragment_bytes = fragment_bytes
        self.queries: list[dict[str, Any]] = []
        self.bad_signatures = 0
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            msg = await read_frame(reader, timeout=2.0)
            if self.require_signature and not verify_signature(msg, self.creds):
                self.bad_signatures += 1
                return
            self.queries.append(msg)
            if self.raw_reply is not None:
                writer.write(self.raw_reply)
                await writer.drain()
                return
            if self.malformed_reply is not None:
                raw = encode_frame(self.malformed_reply)
            else:
                did = str(msg.get("did", ""))
                if msg.get("event") == "getDeviceInfo" and did in self.device_map:
                    node_ip, node_port = self.device_map[did]
                    resp = {
                        "event": "getDeviceInfo",
                        "ret": 1,
                        "did": did,
                        "node_ip": node_ip,
                        "node_port": node_port,
                    }
                else:
                    resp = {"event": "getDeviceInfo", "ret": 0, "did": did}
                raw = encode_frame(resp)

            if self.fragment_bytes is None:
                writer.write(raw)
                await writer.drain()
            else:
                step = max(1, self.fragment_bytes)
                for idx in range(0, len(raw), step):
                    writer.write(raw[idx : idx + step])
                    await writer.drain()
                    await asyncio.sleep(0.001)
        except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            await _close_writer(writer)


class TestLiteOsWakeClient(unittest.IsolatedAsyncioTestCase):
    """Offline unit tests using in-process fake TCP master and node servers."""

    def setUp(self) -> None:
        self.creds = WakeCredentials(access_key="TestAccessKey0001", secret_key="TestSecretKey0001")

    def test_signing_canonicalization_and_frame_roundtrip(self) -> None:
        signed = sign_payload(
            {"event": "toDevice", "did": "CAM12345", "cmd": "wakeup"},
            self.creds,
            timestamp=1700000000,
            nonce=4242,
        )
        canonical = (
            "AccessKeyTestAccessKey0001"
            "cmdwakeup"
            "didCAM12345"
            "eventtoDevice"
            "sign4242"
            "timestamp1700000000"
        )
        expected = base64.b64encode(
            hmac.new(b"TestSecretKey0001", canonical.encode("utf-8"), hashlib.sha1).digest()
        ).decode("ascii")
        self.assertEqual(signed["signature"], expected)
        self.assertTrue(verify_signature(signed, self.creds))
        self.assertFalse(verify_signature({**signed, "did": "TAMPERED"}, self.creds))

        framed = encode_frame(signed)
        self.assertEqual(struct.unpack(">I", framed[:4])[0], len(framed) - 4)
        self.assertEqual(json.loads(framed[4:].decode("utf-8")), signed)

    def test_async_frame_roundtrip(self) -> None:
        payload = {"event": "getStatus", "did": "CAM12345", "status": "ULPC"}
        reader = asyncio.StreamReader()
        reader.feed_data(encode_frame(payload))
        reader.feed_eof()
        parsed = asyncio.run(read_frame(reader, timeout=1.0))
        self.assertEqual(parsed, payload)

    def test_nonce_range_and_redaction(self) -> None:
        for _ in range(50):
            signed = sign_payload({"event": "register"}, self.creds)
            self.assertGreaterEqual(signed["sign"], 1000)
            self.assertLessEqual(signed["sign"], 9998)
        self.assertNotIn("TestSecretKey0001", repr(self.creds))
        self.assertNotIn("TestAccessKey0001", repr(self.creds))
        self.assertNotIn("TestSecretKey0001", str(self.creds))
        self.assertEqual(redact_did("ABCD123456"), "ABCD***(len=10)")
        self.assertEqual(redact_did("AB"), "**")
        self.assertEqual(redact_ip("203.0.113.42"), "203.0.x.x")
        self.assertEqual(redact_ip("2001:db8::1"), "<redacted>")

    def test_did_validation_rejects_ip_and_fingerprint(self) -> None:
        for bad_did in (
            "",
            "   ",
            "A" * 257,
            "HAS SPACE",
            "127.0.0.1",
            "2001:db8::1",
            "ppp:0123456789abcdef",
            "PPP:DEADBEEF",
        ):
            with self.assertRaises(ValueError, msg=f"should reject {bad_did!r}"):
                LiteOsWakeClient._validate_did(bad_did)
        self.assertEqual(LiteOsWakeClient._validate_did("  BW4CAM001  "), "BW4CAM001")

    def test_region_host_routing(self) -> None:
        self.assertEqual(master_host_for_region(None), "liteos-master.eye4.cn")
        self.assertEqual(master_host_for_region(""), "liteos-master.eye4.cn")
        self.assertEqual(master_host_for_region(0), "liteos-master.eye4.cn")
        self.assertEqual(master_host_for_region("0"), "liteos-master.eye4.cn")
        self.assertEqual(master_host_for_region(3), "liteos-master-3.eye4.cn")
        self.assertEqual(master_host_for_region("eu"), "liteos-master-eu.eye4.cn")
        with self.assertRaises(ValueError):
            master_host_for_region("bad host!")

    def test_todevice_devicestatus_parsing_and_edge_cases(self) -> None:
        cases = [
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "activation"}, ("activation", WakeState.AWAKE, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "sleep"}, ("sleep", WakeState.SLEEPING, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "ULPC"}, ("ULPC", WakeState.DEEP_SLEEP, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "ULPC2"}, ("ULPC2", WakeState.MICRO_POWER, None)),
            (
                {"event": "toDevice", "did": "CAM1", "deviceStatus": "offline", "offlineTime": 1700001234},
                ("offline", WakeState.OFFLINE, 1700001234),
            ),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "power_off"}, ("power_off", WakeState.POWERED_OFF, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "LBS"}, ("LBS", WakeState.LOW_BATTERY_OFF, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "AOV"}, ("AOV", WakeState.AOV_SLEEP, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": "brand_new"}, ("brand_new", WakeState.UNKNOWN, None)),
            ({"event": "toDevice", "did": "CAM1", "ret": 1}, (None, WakeState.UNKNOWN, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": ""}, (None, WakeState.UNKNOWN, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": None}, (None, WakeState.UNKNOWN, None)),
            ({"event": "toDevice", "did": "CAM1", "deviceStatus": 42}, (None, WakeState.UNKNOWN, None)),
            ({"event": "register", "ret": 1}, (None, WakeState.UNKNOWN, None)),
            ({"event": "timeout"}, (None, WakeState.UNKNOWN, None)),
            ({"event": "AOV", "did": "CAM1"}, ("AOV", WakeState.AOV_SLEEP, None)),
            ({"event": "getStatus", "deviceStatus": "ULPC2"}, ("ULPC2", WakeState.MICRO_POWER, None)),
            ({"event": "getStatus", "status": "sleep", "offlineTime": True}, ("sleep", WakeState.SLEEPING, None)),
        ]
        for frame, expected in cases:
            with self.subTest(frame=frame):
                self.assertEqual(parse_state_from_frame(frame), expected)

    def test_parse_state_unhashable_events_never_crash(self) -> None:
        for bad_event in (["register"], {"nested": "register"}, 123, None, ["toDevice"], {}, [], True, False):
            with self.subTest(event=bad_event):
                raw, state, offline = parse_state_from_frame({"event": bad_event, "did": "CAM1"})
                self.assertIsNone(raw)
                self.assertEqual(state, WakeState.UNKNOWN)
                self.assertNotEqual(state, WakeState.AWAKE)
                self.assertIsNone(offline)

    def test_sdk_zip_extraction_pinning_zipslip_and_conflicts(self) -> None:
        zip_bytes, digest = _make_sdk_zip()
        creds = extract_wake_credentials_from_zip(zip_bytes, expected_sha256=digest)
        self.assertEqual(creds.access_key, "SampleAccess1234")
        self.assertEqual(creds.secret_key, "SampleSecret5678")

        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp.write(zip_bytes)
            tmp_path = tmp.name
        try:
            file_creds = extract_wake_credentials_from_zip_file(tmp_path, expected_sha256=digest)
            self.assertEqual(file_creds, creds)
        finally:
            os.unlink(tmp_path)

        with self.assertRaises(WakeProtocolError):
            extract_wake_credentials_from_zip(zip_bytes, expected_sha256="0" * 64)

        for bad_name in ("../escape.dart", "/abs/device_wakeup_server.dart", "C:/evil/a.dart"):
            evil_bytes, _ = _make_sdk_zip(member_name=bad_name)
            with self.assertRaises(WakeProtocolError):
                extract_wake_credentials_from_zip(evil_bytes)

        missing_bytes, _ = _make_sdk_zip(member_name="SDK/other.dart")
        with self.assertRaises(WakeProtocolError):
            extract_wake_credentials_from_zip(missing_bytes)

        conflict_bytes, _ = _make_sdk_zip(
            extra_members=[
                ("other/" + OFFICIAL_SDK_WAKE_SUFFIX, _SAMPLE_DART.replace("1234", "9999"))
            ]
        )
        with self.assertRaises(WakeProtocolError):
            extract_wake_credentials_from_zip(conflict_bytes)

        huge_dart = " " * (MAX_DART_SOURCE_BYTES + 1) + _SAMPLE_DART
        huge_bytes, _ = _make_sdk_zip(dart_text=huge_dart)
        with self.assertRaises(WakeProtocolError):
            extract_wake_credentials_from_zip(huge_bytes)

    async def test_passive_get_status_all_wire_states_without_waking(self) -> None:
        cases = [
            ("activation", WakeState.AWAKE, True, None),
            ("sleep", WakeState.SLEEPING, False, None),
            ("ULPC", WakeState.DEEP_SLEEP, False, None),
            ("ULPC2", WakeState.MICRO_POWER, False, None),
            ("offline", WakeState.OFFLINE, False, 1700001234),
            ("power_off", WakeState.POWERED_OFF, False, None),
            ("LBS", WakeState.LOW_BATTERY_OFF, False, 1700005678),
            ("AOV", WakeState.AOV_SLEEP, False, None),
        ]
        for wire_state, expected_state, expected_cloud_awake, offline_ts in cases:
            node = _FakeWakeNodeServer(
                self.creds,
                initial_state=wire_state,
                offline_time=offline_ts,
                fragment_bytes=3,
            )
            await node.start()
            master = _FakeMasterServer(
                self.creds,
                device_map={"BW4TEST001": ("127.0.0.1", node.port)},
                fragment_bytes=2,
            )
            await master.start()
            try:
                client = LiteOsWakeClient(
                    self.creds,
                    master_host="127.0.0.1",
                    ports=(master.port,),
                    connect_timeout=2.0,
                    read_timeout=2.0,
                )
                res = await client.get_status("BW4TEST001", timeout=3.0)
                self.assertEqual(res.state, expected_state)
                self.assertEqual(res.raw_state, wire_state)
                self.assertEqual(res.offline_time, offline_ts)
                self.assertIs(res.cloud_awake, expected_cloud_awake)
                self.assertIsNone(res.lan_reachable)
                self.assertEqual([m["event"] for m in node.received_events], ["register", "getStatus"])
                self.assertEqual(master.bad_signatures, 0)
                self.assertEqual(node.bad_signatures, 0)
            finally:
                await master.stop()
                await node.stop()

    async def test_delayed_awake_push_over_5s_uses_overall_deadline(self) -> None:
        """Genuinely fails if _node_exchange breaks on the 5s per-step read timeout."""
        node = _FakeWakeNodeServer(
            self.creds,
            initial_state="sleep",
            wake_push_delay=5.3,
            wake_push_payload={"event": "toDevice", "deviceStatus": "activation"},
        )
        await node.start()
        master = _FakeMasterServer(
            self.creds,
            device_map={"BW4SLOW001": ("127.0.0.1", node.port)},
        )
        await master.start()
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                connect_timeout=2.0,
                read_timeout=5.0,
                keepalive_interval=4.0,
            )
            res = await client.wake("BW4SLOW001", timeout=8.0, wait_for_awake=True)
            self.assertTrue(res.wake_sent)
            self.assertTrue(res.cloud_awake)
            self.assertTrue(res.awake)
            self.assertIsNone(res.lan_reachable)
            self.assertEqual(res.final_state, WakeState.AWAKE)
            self.assertIn("activation", res.raw_states)
            # Keepalive re-poll sent at ~4s while waiting for the 5.3s push.
            get_status_count = sum(1 for m in node.received_events if m.get("event") == "getStatus")
            self.assertGreaterEqual(get_status_count, 2)
        finally:
            await master.stop()
            await node.stop()

    async def test_delayed_awake_push_ignores_keepalive_uses_overall_deadline(self) -> None:
        """Must wait until overall deadline even when keepalive getStatus gets no reply."""
        node = _FakeWakeNodeServer(
            self.creds,
            initial_state="sleep",
            wake_push_delay=0.9,
            wake_push_payload={"event": "toDevice", "deviceStatus": "activation"},
            ignore_keepalive_get_status=True,
        )
        await node.start()
        master = _FakeMasterServer(
            self.creds,
            device_map={"BW4SILENT01": ("127.0.0.1", node.port)},
        )
        await master.start()
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                connect_timeout=1.0,
                read_timeout=0.5,
                keepalive_interval=0.25,
            )
            res = await client.wake("BW4SILENT01", timeout=2.5, wait_for_awake=True)
            self.assertTrue(res.wake_sent)
            self.assertTrue(res.cloud_awake)
            self.assertTrue(res.awake)
            self.assertEqual(res.final_state, WakeState.AWAKE)
            self.assertIn("activation", res.raw_states)
            get_status_count = sum(1 for m in node.received_events if m.get("event") == "getStatus")
            self.assertGreaterEqual(get_status_count, 2)
        finally:
            await master.stop()
            await node.stop()

    async def test_node_exchange_silent_node_returns_at_overall_deadline(self) -> None:
        """Silent node that ignores keepalives and delays EOF must return by overall deadline."""
        eof_delay = 5.0
        keepalives_seen = 0

        async def _silent_handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            nonlocal keepalives_seen
            try:
                end = asyncio.get_running_loop().time() + eof_delay
                while True:
                    rem = end - asyncio.get_running_loop().time()
                    if rem <= 0:
                        break
                    try:
                        msg = await read_frame(reader, timeout=rem)
                    except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if msg.get("event") == "getStatus":
                        keepalives_seen += 1
            finally:
                await _close_writer(writer)

        server = await asyncio.start_server(_silent_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        master = _FakeMasterServer(
            self.creds, device_map={"BW4SILENT02": ("127.0.0.1", port)}
        )
        await master.start()
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                connect_timeout=1.0,
                read_timeout=0.3,
                keepalive_interval=0.35,
            )
            loop = asyncio.get_running_loop()
            started = loop.time()
            res = await client.wake("BW4SILENT02", timeout=0.8, wait_for_awake=True)
            elapsed = loop.time() - started
            self.assertTrue(res.wake_sent)
            self.assertFalse(res.cloud_awake)
            self.assertEqual(res.final_state, WakeState.UNKNOWN)
            self.assertGreaterEqual(elapsed, 0.7)
            self.assertLess(elapsed, 1.05)
            # Initial getStatus + keepalives at ~0.35s and ~0.70s; no post-deadline send.
            self.assertGreaterEqual(keepalives_seen, 2)
            self.assertLessEqual(keepalives_seen, 3)
        finally:
            await master.stop()
            server.close()
            await server.wait_closed()

    async def test_node_exchange_trickling_node_returns_at_overall_deadline(self) -> None:
        """Trickling node sending partial bytes past deadline must return by overall deadline."""
        header_and_body = encode_frame({"event": "getStatus", "did": "BW4TRICK01", "status": "sleep"})
        # Pad length so a single frame cannot finish before EOF well past deadline.
        trickle_payload = struct.pack(">I", 200) + header_and_body[4:]
        get_status_seen = 0

        async def _trickle_handler(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            nonlocal get_status_seen

            async def _count_inbound() -> None:
                nonlocal get_status_seen
                while True:
                    try:
                        msg = await read_frame(reader, timeout=5.0)
                    except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if msg.get("event") == "getStatus":
                        get_status_seen += 1

            reader_task = asyncio.create_task(_count_inbound())
            try:
                # Delay the 4th header byte to ~0.55s so an unguarded read_frame
                # that resets its timeout per read would reach ~1.35s.
                writer.write(trickle_payload[:3])
                await writer.drain()
                await asyncio.sleep(0.55)
                for idx in range(3, len(trickle_payload)):
                    writer.write(trickle_payload[idx : idx + 1])
                    await writer.drain()
                    await asyncio.sleep(0.12)
                await asyncio.sleep(5.0)
            except (ConnectionError, OSError):
                pass
            finally:
                reader_task.cancel()
                await _close_writer(writer)

        server = await asyncio.start_server(_trickle_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        master = _FakeMasterServer(
            self.creds, device_map={"BW4TRICK01": ("127.0.0.1", port)}
        )
        await master.start()
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                connect_timeout=1.0,
                read_timeout=0.3,
                keepalive_interval=0.35,
            )
            loop = asyncio.get_running_loop()
            started = loop.time()
            res = await client.wake("BW4TRICK01", timeout=0.8, wait_for_awake=True)
            elapsed = loop.time() - started
            self.assertTrue(res.wake_sent)
            self.assertFalse(res.cloud_awake)
            self.assertEqual(res.final_state, WakeState.UNKNOWN)
            self.assertGreaterEqual(elapsed, 0.7)
            self.assertLess(elapsed, 1.05)
            # Initial getStatus + keepalives at ~0.35s and ~0.70s; no post-deadline send.
            self.assertGreaterEqual(get_status_seen, 2)
            self.assertLessEqual(get_status_seen, 3)
        finally:
            await master.stop()
            server.close()
            await server.wait_closed()

    async def test_get_device_info_trickle_clamped_to_overall_deadline(self) -> None:
        """Header arriving mid-window must not reset the overall read deadline."""
        async def _trickle_master(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await read_frame(reader, timeout=1.0)
                await asyncio.sleep(0.35)
                writer.write(struct.pack(">I", 64))
                await writer.drain()
                for _ in range(10):
                    await asyncio.sleep(0.15)
                    writer.write(b"{")
                    await writer.drain()
            except (TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                await _close_writer(writer)

        server = await asyncio.start_server(_trickle_master, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(port,),
                connect_timeout=1.0,
                read_timeout=5.0,
            )
            loop = asyncio.get_running_loop()
            started = loop.time()
            with self.assertRaises(WakeUnreachableError):
                await client.get_device_info("BW4TRICK02", master_port=port, timeout=0.6)
            elapsed = loop.time() - started
            # Must abort near 0.6s, NOT 0.35 + 0.6 = 0.95s or full trickle (1.85s).
            self.assertGreaterEqual(elapsed, 0.5)
            self.assertLess(elapsed, 0.85)
        finally:
            server.close()
            await server.wait_closed()

    async def test_unreachable_errors_sanitize_node_ip_on_connect_and_drain(self) -> None:
        # Allocate and immediately close a loopback port so connects fail cleanly.
        tmp_node = _FakeWakeNodeServer(self.creds)
        await tmp_node.start()
        dead_port = tmp_node.port
        await tmp_node.stop()

        fake_node_ip = "198.51.100.77"
        master = _FakeMasterServer(
            self.creds,
            device_map={"SANIT01": (fake_node_ip, 32320)},
        )
        await master.start()
        live_node = _FakeWakeNodeServer(self.creds)
        await live_node.start()
        try:
            # 1. Connect failure in _node_exchange must not leak fake_node_ip or 127.0.0.1.
            client_conn = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                node_address_override=lambda _h, _p: ("127.0.0.1", dead_port),
            )
            node_endpoint = await client_conn.get_device_info("SANIT01", master_port=master.port, timeout=1.0)
            assert node_endpoint is not None
            with self.assertRaises(WakeUnreachableError) as ctx_conn:
                await client_conn._node_exchange(
                    node_endpoint,
                    "SANIT01",
                    send_wakeup=False,
                    wait_for_awake=False,
                    timeout=1.0,
                )
            msg_conn = str(ctx_conn.exception)
            self.assertNotIn(fake_node_ip, msg_conn)
            self.assertNotIn("127.0.0.1", msg_conn)
            self.assertIn("198.51.x.x", msg_conn)

            # 2. Immediate post-accept drain failure in _node_exchange raises sanitized WakeUnreachableError.
            client_drain = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                node_address_override=lambda _h, _p: ("127.0.0.1", live_node.port),
            )
            orig_open = asyncio.open_connection

            async def _open_with_reset_drain(host: str, port: int):
                reader, writer = await orig_open(host, port)
                if port == live_node.port:
                    async def _fail_drain() -> None:
                        raise ConnectionResetError(104, f"Connection reset by {fake_node_ip} / 127.0.0.1")
                    writer.drain = _fail_drain  # type: ignore[method-assign]
                return reader, writer

            with patch("okam.wake.asyncio.open_connection", side_effect=_open_with_reset_drain):
                with self.assertRaises(WakeUnreachableError) as ctx_drain:
                    await client_drain._node_exchange(
                        node_endpoint,
                        "SANIT01",
                        send_wakeup=False,
                        wait_for_awake=False,
                        timeout=1.0,
                    )
            msg_drain = str(ctx_drain.exception)
            self.assertNotIn(fake_node_ip, msg_drain)
            self.assertNotIn("127.0.0.1", msg_drain)
            self.assertIn("ConnectionResetError", msg_drain)
            self.assertIn("errno=104", msg_drain)

            # 2b. Immediate post-accept drain timeout also wraps into WakeUnreachableError.
            async def _open_with_timeout_drain(host: str, port: int):
                reader, writer = await orig_open(host, port)
                if port == live_node.port:
                    async def _fail_drain() -> None:
                        raise TimeoutError(f"timed out to {fake_node_ip}")
                    writer.drain = _fail_drain  # type: ignore[method-assign]
                return reader, writer

            with patch("okam.wake.asyncio.open_connection", side_effect=_open_with_timeout_drain):
                with self.assertRaises(WakeUnreachableError) as ctx_drain_to:
                    await client_drain._node_exchange(
                        node_endpoint,
                        "SANIT01",
                        send_wakeup=False,
                        wait_for_awake=False,
                        timeout=1.0,
                    )
            msg_drain_to = str(ctx_drain_to.exception)
            self.assertNotIn(fake_node_ip, msg_drain_to)
            self.assertIn("TimeoutError", msg_drain_to)

            # 3. Connect and drain failures in get_device_info must not leak raw address from err.
            client_master = LiteOsWakeClient(
                self.creds,
                master_host=DEFAULT_MASTER_HOST,
                ports=(32320,),
                master_address_override=lambda _h, _p: ("127.0.0.1", dead_port),
            )
            with self.assertRaises(WakeUnreachableError) as ctx_mconn:
                await client_master.get_device_info("SANIT01", master_port=32320, timeout=1.0)
            self.assertNotIn("127.0.0.1", str(ctx_mconn.exception))

            async def _open_with_master_reset_drain(host: str, port: int):
                reader, writer = await orig_open(host, port)
                async def _fail_drain() -> None:
                    raise ConnectionResetError(104, "reset by 127.0.0.1")
                writer.drain = _fail_drain  # type: ignore[method-assign]
                return reader, writer

            client_mdrain = LiteOsWakeClient(
                self.creds,
                master_host=DEFAULT_MASTER_HOST,
                ports=(32320,),
                master_address_override=lambda _h, _p: ("127.0.0.1", master.port),
            )
            with patch("okam.wake.asyncio.open_connection", side_effect=_open_with_master_reset_drain):
                with self.assertRaises(WakeUnreachableError) as ctx_mdrain:
                    await client_mdrain.get_device_info("SANIT01", master_port=32320, timeout=1.0)
            msg_mdrain = str(ctx_mdrain.exception)
            self.assertNotIn("127.0.0.1", msg_mdrain)
            self.assertIn("ConnectionResetError", msg_mdrain)
        finally:
            await master.stop()
            await live_node.stop()

    async def test_dual_port_aggregation_preserves_errors_and_cache(self) -> None:
        node = _FakeWakeNodeServer(self.creds, initial_state="sleep")
        await node.start()
        hosts = (DEFAULT_MASTER_HOST, *(master_host_for_region(r) for r in DEFAULT_FALLBACK_REGIONS))
        servers: dict[tuple[str, int], _FakeMasterServer] = {}
        try:
            for host in hosts:
                for port in (32320, 12320):
                    dev_map = (
                        {"DUAL01": ("127.0.0.1", node.port)}
                        if host == DEFAULT_MASTER_HOST and port == 32320
                        else {}
                    )
                    srv = _FakeMasterServer(self.creds, device_map=dev_map)
                    await srv.start()
                    servers[(host, port)] = srv

            client = LiteOsWakeClient(
                self.creds,
                ports=(32320, 12320),
                master_address_override=lambda h, p: ("127.0.0.1", servers[(h, p)].port),
            )

            # Seed cache: device is registered on default host port 32320.
            seeded = await client.get_status("DUAL01", timeout=2.0)
            self.assertEqual(seeded.master_host, DEFAULT_MASTER_HOST)
            self.assertEqual(client.get_cached_host("DUAL01"), DEFAULT_MASTER_HOST)
            for host in hosts[1:]:
                self.assertEqual(len(servers[(host, 32320)].queries), 0)
                self.assertEqual(len(servers[(host, 12320)].queries), 0)

            # (a) 32320 dead (unreachable) + 12320 ret=0 => WakeUnreachableError, cache kept, no region walk.
            dead_srv = servers[(DEFAULT_MASTER_HOST, 32320)]
            dead_port = dead_srv.port
            await dead_srv.stop()
            client.invalidate_cache("DUAL01", 32320, master_host=DEFAULT_MASTER_HOST)
            client._master_address_override = lambda h, p: (
                ("127.0.0.1", dead_port)
                if (h, p) == (DEFAULT_MASTER_HOST, 32320)
                else ("127.0.0.1", servers[(h, p)].port)
            )
            with self.assertRaises(WakeUnreachableError):
                await client.get_status("DUAL01", timeout=1.0)
            self.assertEqual(client.get_cached_host("DUAL01"), DEFAULT_MASTER_HOST)
            with self.assertRaises(WakeUnreachableError):
                await client.wake("DUAL01", timeout=1.0)
            self.assertEqual(client.get_cached_host("DUAL01"), DEFAULT_MASTER_HOST)
            for host in hosts[1:]:
                self.assertEqual(len(servers[(host, 32320)].queries), 0)
                self.assertEqual(len(servers[(host, 12320)].queries), 0)

            # (c) 32320 garbage frame + 12320 ret=0 => WakeProtocolError, cache kept, no region walk.
            garbage_srv = _FakeMasterServer(
                self.creds,
                device_map={},
                raw_reply=struct.pack(">I", 4) + b"{bad",
            )
            await garbage_srv.start()
            try:
                client.invalidate_cache("DUAL01", 32320, master_host=DEFAULT_MASTER_HOST)
                client._master_address_override = lambda h, p: (
                    ("127.0.0.1", garbage_srv.port)
                    if (h, p) == (DEFAULT_MASTER_HOST, 32320)
                    else ("127.0.0.1", servers[(h, p)].port)
                )
                with self.assertRaises(WakeProtocolError):
                    await client.get_status("DUAL01", timeout=1.0)
                self.assertEqual(client.get_cached_host("DUAL01"), DEFAULT_MASTER_HOST)
                with self.assertRaises(WakeProtocolError):
                    await client.wake("DUAL01", timeout=1.0)
                self.assertEqual(client.get_cached_host("DUAL01"), DEFAULT_MASTER_HOST)
                for host in hosts[1:]:
                    self.assertEqual(len(servers[(host, 32320)].queries), 0)
                    self.assertEqual(len(servers[(host, 12320)].queries), 0)

                # Mixed 32320 garbage + 12320 ret=0 + 22320 unreachable prefers WakeProtocolError.
                client_mixed = LiteOsWakeClient(
                    self.creds,
                    ports=(22320, 32320, 12320),
                    master_address_override=lambda h, p: (
                        ("127.0.0.1", dead_port)
                        if p == 22320
                        else (
                            ("127.0.0.1", garbage_srv.port)
                            if (h, p) == (DEFAULT_MASTER_HOST, 32320)
                            else ("127.0.0.1", servers[(h, p)].port)
                        )
                    ),
                )
                with self.assertRaises(WakeProtocolError):
                    await client_mixed.get_status("DUAL01", timeout=1.0)
                with self.assertRaises(WakeProtocolError):
                    await client_mixed.wake("DUAL01", timeout=1.0)
            finally:
                await garbage_srv.stop()

            # (b) Both ports return ret=0 cleanly => WakeNotRegisteredError, cache evicted, regions walked.
            notreg_srv = _FakeMasterServer(self.creds, device_map={})
            await notreg_srv.start()
            try:
                client._master_address_override = lambda h, p: (
                    ("127.0.0.1", notreg_srv.port)
                    if (h, p) == (DEFAULT_MASTER_HOST, 32320)
                    else ("127.0.0.1", servers[(h, p)].port)
                )
                with self.assertRaises(WakeNotRegisteredError):
                    await client.get_status("DUAL01", timeout=1.0)
                self.assertIsNone(client.get_cached_host("DUAL01"))
                for host in hosts[1:]:
                    self.assertGreaterEqual(len(servers[(host, 32320)].queries), 1)
                    self.assertGreaterEqual(len(servers[(host, 12320)].queries), 1)

                # Same for wake() when all ports return ret=0.
                client._host_cache["DUAL01"] = DEFAULT_MASTER_HOST
                with self.assertRaises(WakeNotRegisteredError):
                    await client.wake("DUAL01", timeout=1.0)
                self.assertIsNone(client.get_cached_host("DUAL01"))
            finally:
                await notreg_srv.stop()

            # (d) 32320 returns ret=1 pointing to dead node + 12320 ret=0 => WakeUnreachableError, cache kept.
            stale_srv = _FakeMasterServer(self.creds, device_map={"DUAL02": ("127.0.0.1", dead_port)})
            await stale_srv.start()
            try:
                client_stale = LiteOsWakeClient(
                    self.creds,
                    ports=(32320, 12320),
                    master_address_override=lambda h, p: (
                        ("127.0.0.1", stale_srv.port)
                        if (h, p) == (DEFAULT_MASTER_HOST, 32320)
                        else ("127.0.0.1", servers[(h, p)].port)
                    ),
                )
                client_stale._host_cache["DUAL02"] = DEFAULT_MASTER_HOST
                with self.assertRaises(WakeUnreachableError):
                    await client_stale.get_status("DUAL02", timeout=1.0)
                self.assertEqual(client_stale.get_cached_host("DUAL02"), DEFAULT_MASTER_HOST)
                with self.assertRaises(WakeUnreachableError):
                    await client_stale.wake("DUAL02", timeout=1.0)
                self.assertEqual(client_stale.get_cached_host("DUAL02"), DEFAULT_MASTER_HOST)
            finally:
                await stale_srv.stop()
        finally:
            for srv in servers.values():
                await srv.stop()
            await node.stop()

    async def test_node_disconnect_mid_exchange_is_graceful(self) -> None:
        # 1. Clean close right after getStatus(sleep) while waiting for awake push.
        node1 = _FakeWakeNodeServer(
            self.creds,
            initial_state="sleep",
            wake_push_delay=None,
            close_after_get_status=True,
        )
        # 2. Truncated frame mid-body (IncompleteReadError).
        node2 = _FakeWakeNodeServer(
            self.creds,
            initial_state="sleep",
            truncate_after_header=True,
        )
        # 3. Immediate peer EOF before any frame.
        node3 = _FakeWakeNodeServer(self.creds, close_immediately=True)
        for n in (node1, node2, node3):
            await n.start()
        master = _FakeMasterServer(
            self.creds,
            device_map={
                "DISC01": ("127.0.0.1", node1.port),
                "DISC02": ("127.0.0.1", node2.port),
                "DISC03": ("127.0.0.1", node3.port),
            },
        )
        await master.start()
        try:
            client = LiteOsWakeClient(self.creds, master_host="127.0.0.1", ports=(master.port,))
            r1 = await client.wake("DISC01", timeout=2.0, wait_for_awake=True)
            self.assertTrue(r1.wake_sent)
            self.assertFalse(r1.cloud_awake)
            self.assertFalse(r1.awake)
            self.assertEqual(r1.final_state, WakeState.SLEEPING)

            r2 = await client.get_status("DISC02", timeout=2.0)
            self.assertEqual(r2.state, WakeState.UNKNOWN)
            self.assertFalse(r2.cloud_awake)

            r3 = await client.get_status("DISC03", timeout=2.0)
            self.assertEqual(r3.state, WakeState.UNKNOWN)
            self.assertFalse(r3.cloud_awake)
        finally:
            await master.stop()
            for n in (node1, node2, node3):
                await n.stop()

    async def test_region_fallback_on_not_registered_and_host_cache(self) -> None:
        node = _FakeWakeNodeServer(self.creds, initial_state="ULPC")
        await node.start()
        hosts = (DEFAULT_MASTER_HOST, *(master_host_for_region(r) for r in DEFAULT_FALLBACK_REGIONS))
        servers: dict[str, _FakeMasterServer] = {}
        try:
            for host in hosts:
                dev_map = {"BW4REG001": ("127.0.0.1", node.port)} if host == "liteos-master-2.eye4.cn" else {}
                srv = _FakeMasterServer(self.creds, device_map=dev_map)
                await srv.start()
                servers[host] = srv

            client = LiteOsWakeClient(
                self.creds,
                ports=(32320,),
                master_address_override=lambda host, _port: ("127.0.0.1", servers[host].port),
            )
            res1 = await client.get_status("BW4REG001", timeout=2.0)
            self.assertEqual(res1.state, WakeState.DEEP_SLEEP)
            self.assertEqual(res1.master_host, "liteos-master-2.eye4.cn")
            self.assertEqual(client.get_cached_host("BW4REG001"), "liteos-master-2.eye4.cn")
            self.assertEqual(len(servers[DEFAULT_MASTER_HOST].queries), 1)
            self.assertEqual(len(servers["liteos-master-1.eye4.cn"].queries), 1)
            self.assertEqual(len(servers["liteos-master-2.eye4.cn"].queries), 1)
            self.assertEqual(len(servers["liteos-master-3.eye4.cn"].queries), 0)

            # Second call goes directly to the cached matched host.
            res2 = await client.get_status("BW4REG001", timeout=2.0)
            self.assertEqual(res2.master_host, "liteos-master-2.eye4.cn")
            self.assertEqual(len(servers[DEFAULT_MASTER_HOST].queries), 1)
            self.assertEqual(len(servers["liteos-master-2.eye4.cn"].queries), 1)  # node cached too

            # Unknown device exhausts default + 1..5 and raises WakeNotRegisteredError.
            with self.assertRaises(WakeNotRegisteredError):
                await client.get_status("NOWHERE01", timeout=2.0)
            for host in hosts:
                self.assertGreaterEqual(len(servers[host].queries), 1)
        finally:
            for srv in servers.values():
                await srv.stop()
            await node.stop()

    async def test_node_cache_hit_expiry_and_eviction(self) -> None:
        now = 100.0
        node1 = _FakeWakeNodeServer(self.creds, initial_state="sleep")
        node2 = _FakeWakeNodeServer(self.creds, initial_state="activation")
        await node1.start()
        await node2.start()
        master = _FakeMasterServer(
            self.creds,
            device_map={"BW4CACHE01": ("127.0.0.1", node1.port)},
        )
        await master.start()
        try:
            client = LiteOsWakeClient(
                self.creds,
                master_host="127.0.0.1",
                ports=(master.port,),
                node_cache_ttl=1800.0,
                clock=lambda: now,
            )
            # First query hits master and caches node1.
            s1 = await client.get_status("BW4CACHE01")
            self.assertEqual(s1.state, WakeState.SLEEPING)
            self.assertEqual(len(master.queries), 1)

            # Before TTL expiry -> cache hit.
            now += 1799.0
            s2 = await client.get_status("BW4CACHE01")
            self.assertEqual(s2.state, WakeState.SLEEPING)
            self.assertEqual(len(master.queries), 1)

            # Past TTL expiry -> re-query master.
            now += 2.0
            s3 = await client.get_status("BW4CACHE01")
            self.assertEqual(s3.state, WakeState.SLEEPING)
            self.assertEqual(len(master.queries), 2)

            # Cached node dies -> evict, re-resolve once from master, succeed on node2.
            await node1.stop()
            master.device_map["BW4CACHE01"] = ("127.0.0.1", node2.port)
            s4 = await client.get_status("BW4CACHE01")
            self.assertEqual(s4.state, WakeState.AWAKE)
            self.assertTrue(s4.cloud_awake)
            self.assertEqual(len(master.queries), 3)
            self.assertEqual(s4.node.port, node2.port)
        finally:
            await master.stop()
            await node1.stop()
            await node2.stop()

    async def test_error_paths_and_read_frame_validation(self) -> None:
        bad_master = _FakeMasterServer(
            self.creds,
            device_map={},
            malformed_reply={"event": "getDeviceInfo", "ret": 1, "did": "CAM1", "node_ip": "127.0.0.1"},
        )
        huge_master = _FakeMasterServer(
            self.creds,
            device_map={},
            raw_reply=struct.pack(">I", MAX_FRAME_BYTES + 1),
        )
        strict_master = _FakeMasterServer(
            self.creds,
            device_map={"CAM1": ("127.0.0.1", 1)},
            require_signature=True,
        )
        for srv in (bad_master, huge_master, strict_master):
            await srv.start()
        try:
            with self.assertRaises(WakeProtocolError):
                await LiteOsWakeClient(self.creds, master_host="127.0.0.1", ports=(bad_master.port,)).get_status("CAM1")
            with self.assertRaises(WakeProtocolError):
                await LiteOsWakeClient(self.creds, master_host="127.0.0.1", ports=(huge_master.port,)).get_status("CAM1")
            wrong_creds = WakeCredentials("TestAccessKey0001", "WrongSecretKey999")
            with self.assertRaises(WakeUnreachableError):
                await LiteOsWakeClient(wrong_creds, master_host="127.0.0.1", ports=(strict_master.port,)).get_status("CAM1", timeout=1.0)
            self.assertEqual(strict_master.bad_signatures, 1)
        finally:
            for srv in (bad_master, huge_master, strict_master):
                await srv.stop()

        for bad_wire, exc_type in (
            (struct.pack(">I", 0), WakeProtocolError),
            (struct.pack(">I", 4) + b"{bad", WakeProtocolError),
            (struct.pack(">I", 5) + b"[1,2]", WakeProtocolError),
            (struct.pack(">I", 10) + b"short", asyncio.IncompleteReadError),
        ):
            reader = asyncio.StreamReader()
            reader.feed_data(bad_wire)
            reader.feed_eof()
            with self.assertRaises(exc_type):
                await read_frame(reader, timeout=1.0)


def _load_wake_store_module(store_backend: dict[str, Any], session_factory):
    """Import wake_store.py with minimal Home Assistant stubs (no network)."""
    ha = types.ModuleType("homeassistant")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_aio = types.ModuleType("homeassistant.helpers.aiohttp_client")
    ha_aio.async_get_clientsession = session_factory
    ha_storage = types.ModuleType("homeassistant.helpers.storage")

    class _FakeStore:
        def __init__(self, hass, version, key, *, private=False):
            self.hass = hass
            self.version = version
            self.key = key
            self.private = private
            store_backend.setdefault("instances", []).append(self)

        async def async_load(self):
            store_backend["loads"] = store_backend.get("loads", 0) + 1
            return store_backend.get("data")

        async def async_save(self, data):
            store_backend["saves"] = store_backend.get("saves", 0) + 1
            store_backend["data"] = dict(data)

    ha_storage.Store = _FakeStore

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]
    pkg_sub = types.ModuleType("custom_components.okam_local.okam")
    pkg_sub.__path__ = [str(_INTEGRATION_DIR / "okam")]

    stubs = {
        "homeassistant": ha,
        "homeassistant.core": ha_core,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.aiohttp_client": ha_aio,
        "homeassistant.helpers.storage": ha_storage,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.okam": pkg_sub,
    }
    with patch.dict(sys.modules, stubs):
        # Ensure okam.wake is loaded from the real module so WakeCredentials matches.
        wake_spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local.okam.wake", _INTEGRATION_DIR / "okam" / "wake.py"
        )
        assert wake_spec and wake_spec.loader
        wake_mod = importlib.util.module_from_spec(wake_spec)
        sys.modules["custom_components.okam_local.okam.wake"] = wake_mod
        wake_spec.loader.exec_module(wake_mod)

        ws_spec = importlib.util.spec_from_file_location(
            "custom_components.okam_local.wake_store", _INTEGRATION_DIR / "wake_store.py"
        )
        assert ws_spec and ws_spec.loader
        ws_mod = importlib.util.module_from_spec(ws_spec)
        sys.modules["custom_components.okam_local.wake_store"] = ws_mod
        ws_spec.loader.exec_module(ws_mod)
    return ws_mod, wake_mod


class _FakeHass:
    async def async_add_executor_job(self, target, *args):
        return target(*args)


class _FakeContent:
    def __init__(self, data: bytes, *, chunk_size: int = 32, delay: float = 0.0) -> None:
        self._data = data
        self._chunk_size = chunk_size
        self._delay = delay

    async def iter_chunked(self, _n: int):
        for idx in range(0, len(self._data), self._chunk_size):
            if self._delay:
                await asyncio.sleep(self._delay)
            yield self._data[idx : idx + self._chunk_size]


class _FakeResponse:
    def __init__(self, data: bytes, *, status: int = 200, delay: float = 0.0) -> None:
        self.status = status
        self.content = _FakeContent(data, delay=delay)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


class _FakeSession:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.calls: list[str] = []

    def get(self, url: str):
        self.calls.append(url)
        return self._responder(url)


class TestWakeStore(unittest.IsolatedAsyncioTestCase):
    """Offline tests for wake_store opt-in gate, pinning, coalescing, and safety."""

    async def test_opt_in_disabled_returns_none_without_io(self) -> None:
        store_backend: dict[str, Any] = {}
        session = _FakeSession(lambda _u: _FakeResponse(b""))
        ws_mod, _ = _load_wake_store_module(store_backend, lambda _h: session)
        hass = _FakeHass()

        with patch.dict(os.environ, {"OKAM_WAKE_ACCESS_KEY": "envAK", "OKAM_WAKE_SECRET_KEY": "envSK"}):
            res = await ws_mod.async_get_wake_credentials(hass, enabled=False)

        self.assertIsNone(res)
        self.assertEqual(session.calls, [])
        self.assertEqual(store_backend.get("loads", 0), 0)
        self.assertEqual(store_backend.get("saves", 0), 0)

    async def test_env_override_takes_precedence_without_network_or_cache(self) -> None:
        store_backend: dict[str, Any] = {
            "data": {"access_key": "cachedAK", "secret_key": "cachedSK", "sdk_sha256": "abc"}
        }
        session = _FakeSession(lambda _u: _FakeResponse(b""))
        ws_mod, _ = _load_wake_store_module(store_backend, lambda _h: session)
        hass = _FakeHass()

        with patch.dict(os.environ, {"OKAM_WAKE_ACCESS_KEY": "envAK", "OKAM_WAKE_SECRET_KEY": "envSK"}):
            res = await ws_mod.async_get_wake_credentials(hass, enabled=True)

        self.assertIsNotNone(res)
        self.assertEqual(res.access_key, "envAK")
        self.assertEqual(res.secret_key, "envSK")
        self.assertEqual(session.calls, [])
        self.assertEqual(store_backend.get("loads", 0), 0)

    async def test_download_caches_privately_deletes_temp_zip_and_never_logs_keys(self) -> None:
        zip_bytes, digest = _make_sdk_zip()
        store_backend: dict[str, Any] = {}
        session = _FakeSession(lambda _u: _FakeResponse(zip_bytes))
        ws_mod, _ = _load_wake_store_module(store_backend, lambda _h: session)
        hass = _FakeHass()
        created_paths: list[str] = []
        orig_create = ws_mod._create_temp_zip

        def _track_create():
            path, fh = orig_create()
            created_paths.append(path)
            return path, fh

        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(ws_mod, "_create_temp_zip", _track_create),
            self.assertLogs(ws_mod.__name__, level=logging.DEBUG) as logs,
        ):
            os.environ.pop("OKAM_WAKE_ACCESS_KEY", None)
            os.environ.pop("OKAM_WAKE_SECRET_KEY", None)
            creds = await ws_mod.async_get_wake_credentials(
                hass, enabled=True, url="https://example.invalid/sdk.zip", expected_sha256=digest
            )

        self.assertEqual(creds.access_key, "SampleAccess1234")
        self.assertEqual(creds.secret_key, "SampleSecret5678")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(len(created_paths), 1)
        self.assertFalse(os.path.exists(created_paths[0]))
        self.assertTrue(store_backend["instances"][0].private)
        self.assertEqual(
            store_backend["data"],
            {
                "access_key": "SampleAccess1234",
                "secret_key": "SampleSecret5678",
                "sdk_sha256": digest,
            },
        )
        log_blob = "\n".join(logs.output)
        self.assertNotIn("SampleAccess1234", log_blob)
        self.assertNotIn("SampleSecret5678", log_blob)

    async def test_concurrent_first_use_fetches_coalesce_to_one_download(self) -> None:
        zip_bytes, digest = _make_sdk_zip()
        store_backend: dict[str, Any] = {}
        session = _FakeSession(lambda _u: _FakeResponse(zip_bytes, delay=0.01))
        ws_mod, _ = _load_wake_store_module(store_backend, lambda _h: session)
        hass = _FakeHass()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OKAM_WAKE_ACCESS_KEY", None)
            os.environ.pop("OKAM_WAKE_SECRET_KEY", None)
            results = await asyncio.gather(
                *(
                    ws_mod.async_get_wake_credentials(
                        hass,
                        enabled=True,
                        url="https://example.invalid/sdk.zip",
                        expected_sha256=digest,
                    )
                    for _ in range(5)
                )
            )

        self.assertEqual(len(session.calls), 1)
        self.assertEqual(store_backend["saves"], 1)
        self.assertTrue(all(r.access_key == "SampleAccess1234" for r in results))

    async def test_failed_download_timeout_and_cache_preservation(self) -> None:
        zip_bytes, digest = _make_sdk_zip()
        store_backend: dict[str, Any] = {}
        hass = _FakeHass()
        created_paths: list[str] = []

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("OKAM_WAKE_ACCESS_KEY", None)
            os.environ.pop("OKAM_WAKE_SECRET_KEY", None)

            # 1. SHA-256 mismatch leaves no temp zip and no cache write.
            bad_session = _FakeSession(lambda _u: _FakeResponse(zip_bytes))
            ws_mod, wake_mod = _load_wake_store_module(store_backend, lambda _h: bad_session)
            orig_create = ws_mod._create_temp_zip

            def _track_create():
                path, fh = orig_create()
                created_paths.append(path)
                return path, fh

            with patch.object(ws_mod, "_create_temp_zip", _track_create):
                with self.assertRaises(wake_mod.WakeProtocolError):
                    await ws_mod.async_get_wake_credentials(
                        hass,
                        enabled=True,
                        url="https://example.invalid/sdk.zip",
                        expected_sha256="0" * 64,
                    )
            self.assertNotIn("data", store_backend)
            self.assertTrue(all(not os.path.exists(p) for p in created_paths))

            # 2. Slow/stalled download times out cleanly and deletes temp zip.
            slow_session = _FakeSession(lambda _u: _FakeResponse(zip_bytes, delay=0.2))
            ws_mod2, _ = _load_wake_store_module(store_backend, lambda _h: slow_session)
            orig_create2 = ws_mod2._create_temp_zip
            timeout_paths: list[str] = []

            def _track_create2():
                path, fh = orig_create2()
                timeout_paths.append(path)
                return path, fh

            with patch.object(ws_mod2, "_create_temp_zip", _track_create2):
                with self.assertRaises(TimeoutError):
                    await ws_mod2.async_get_wake_credentials(
                        hass,
                        enabled=True,
                        url="https://example.invalid/sdk.zip",
                        expected_sha256=digest,
                        timeout=0.05,
                    )
            self.assertNotIn("data", store_backend)
            self.assertTrue(all(not os.path.exists(p) for p in timeout_paths))

            # 3. Existing cached keys survive a failed refresh (HTTP 503).
            existing = {
                "access_key": "ExistingAK",
                "secret_key": "ExistingSK",
                "sdk_sha256": digest,
            }
            store_backend["data"] = dict(existing)
            store_backend["saves"] = 0
            fail_session = _FakeSession(lambda _u: _FakeResponse(b"down", status=503))
            ws_mod3, wake_mod3 = _load_wake_store_module(store_backend, lambda _h: fail_session)
            with self.assertRaises(wake_mod3.WakeError):
                await ws_mod3.async_get_wake_credentials(
                    hass,
                    enabled=True,
                    force_refresh=True,
                    url="https://example.invalid/sdk.zip",
                    expected_sha256=digest,
                )
            self.assertEqual(store_backend["saves"], 0)
            self.assertEqual(store_backend["data"], existing)
            self.assertTrue(issubclass(wake_mod3.WakeError, WakeError.__base__))


if __name__ == "__main__":
    unittest.main()
