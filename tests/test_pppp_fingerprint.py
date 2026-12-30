"""Unit tests for PPPP discovery fingerprinting (synthetic payloads only).

All test payloads below are synthetic fixtures matching the observed 24-byte
``f1 41 00 14`` shape (4-byte header + 4-byte ASCII vendor tag such as ``VSTJ``,
excluded from the fingerprint + 16 bytes of synthetic padding/middle/tail).
No real device bytes or UIDs.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_DIR = ROOT / "custom_components" / "okam_local"
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from okam.cipher import P2PCipher  # noqa: E402
from okam.cloud_import import CloudCameraRecord  # noqa: E402
from okam.discovery import (  # noqa: E402
    discover,
    discover_pppp_with_fingerprints,
    discover_subnet,
    discover_subnet_with_fingerprints,
    extract_pppp_fingerprint,
    filter_unconfigured_cameras,
    filter_unconfigured_with_fingerprints,
    format_pppp_fingerprint_key,
    merge_discovery_with_fingerprints,
)
from okam.session import Credentials  # noqa: E402


def _synthetic_f141(
    tag: bytes,
    middle: bytes = b"\x01\x02\x03\x04\x05\x06",
    vendor_tag: bytes = b"VSTJ",
) -> bytes:
    """Build a synthetic 24-byte decrypted f1 41 reply (header + 4-byte tag + 16-byte body)."""
    assert len(vendor_tag) == 4
    tail = (b"\x00\x00" + middle + tag).ljust(16, b"\x00")[:16]
    assert len(tail) == 16
    return b"\xf1\x41\x00\x14" + vendor_tag + tail


FP_SYNTH_A = hashlib.sha256(_synthetic_f141(b"AAA1")[8:]).hexdigest()[:32]
FP_SYNTH_B = hashlib.sha256(
    _synthetic_f141(b"BBB2", b"\x11\x12\x13\x14\x15\x16")[8:]
).hexdigest()[:32]


class _FakeEntry:
    def __init__(
        self,
        entry_id: str,
        data: dict,
        *,
        title: str = "Cam",
        unique_id: str | None = None,
        source: str = "user",
        options: dict | None = None,
        runtime_data=None,
    ) -> None:
        self.entry_id = entry_id
        self.data = dict(data)
        self.title = title
        self.unique_id = unique_id
        self.source = source
        self.options = dict(options or {})
        self.disabled_by = None
        self.runtime_data = runtime_data


class _FakeCoordinator:
    def __init__(self, entry: _FakeEntry) -> None:
        self.entry = entry
        self.updates: list[dict] = []

    def update_entry_without_reload(self, *, data=None, options=None) -> None:
        self.updates.append({"data": data, "options": options})
        if data is not None:
            self.entry.data = dict(data)
        if options is not None:
            self.entry.options = dict(options)


def _load_init_and_cf():
    """Load __init__.py, bulk_setup.py, qr_session.py, and config_flow.py cleanly."""
    test_dir = ROOT / "tests"
    if str(test_dir) not in sys.path:
        sys.path.insert(0, str(test_dir))
    import test_fleet_discovery_and_setup as fleet_tests

    init_mod, df_mod = fleet_tests._load_init_mod()
    cf_mod, _ = fleet_tests._load_config_flow_mod()
    bulk_mod = types.SimpleNamespace(**cf_mod.BulkCameraPayload.__init__.__globals__)
    qr_mod = types.SimpleNamespace(**cf_mod.ensure_qr_session_started.__globals__)
    return init_mod, df_mod, cf_mod, bulk_mod, qr_mod


class _FakeUdpSock:
    def __init__(self, packets: list[tuple[bytes, tuple[str, int]]]) -> None:
        self._packets = list(packets)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def setsockopt(self, *_args) -> None:
        pass

    def settimeout(self, *_args) -> None:
        pass

    def setblocking(self, *_args) -> None:
        pass

    def sendto(self, _data, _addr) -> int:
        return len(_data)

    def recvfrom(self, _bufsize: int):
        if not self._packets:
            raise TimeoutError
        return self._packets.pop(0)


class TestExtractAndDiscovery(unittest.TestCase):
    def test_extract_pppp_fingerprint_empirical_guard(self) -> None:
        plain = _synthetic_f141(b"AAA1")
        self.assertEqual(len(plain), 24)
        fp = extract_pppp_fingerprint(plain)
        expected_24 = hashlib.sha256(plain[8:]).hexdigest()[:32]
        self.assertEqual(fp, expected_24)
        self.assertNotEqual(fp, plain[8:].hex())
        self.assertEqual(len(fp or ""), 32)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in fp or ""))

        # Vendor tag (bytes 4..8) is deliberately excluded from the fingerprint
        fp_vstj = extract_pppp_fingerprint(_synthetic_f141(b"AAA1", vendor_tag=b"VSTJ"))
        fp_vstc = extract_pppp_fingerprint(_synthetic_f141(b"AAA1", vendor_tag=b"VSTC"))
        fp_xxxx = extract_pppp_fingerprint(_synthetic_f141(b"AAA1", vendor_tag=b"XXXX"))
        self.assertEqual(fp_vstj, fp_vstc)
        self.assertEqual(fp_vstj, fp_xxxx)

        # Different trailing bytes MUST yield a different fingerprint
        fp_other = extract_pppp_fingerprint(
            _synthetic_f141(b"BBB2", middle=b"\x11\x12\x13\x14\x15\x16", vendor_tag=b"VSTJ")
        )
        self.assertNotEqual(fp_vstj, fp_other)

        # Reject invalid shapes
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x41\x00\x0b" + b"\x00" * 11))  # len 15 < 16
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x42\x00\x14" + b"\x00" * 20))  # wrong cmd
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x41\x01\x14" + b"\x00" * 20))  # byte 2 != 0
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x41\x00\x13" + b"\x00" * 20))  # len mismatch
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x41\x00\x14VSTJ" + b"\x00" * 16))  # all-zero body
        self.assertIsNone(extract_pppp_fingerprint(b"\xf1\x41\x00\x28VSTJ" + b"\xaa" * 36))  # len 44 > 40

        # Minimum valid shape (len == 16, byte3 == 12 -> 8 bytes after tag -> 32-char SHA-256 prefix)
        min_plain = b"\xf1\x41\x00\x0cVSTJ" + b"\xaa" * 8
        min_fp = extract_pppp_fingerprint(min_plain)
        self.assertEqual(min_fp, hashlib.sha256(b"\xaa" * 8).hexdigest()[:32])
        self.assertEqual(len(min_fp or ""), 32)
        # Maximum valid shape (len == 40, byte3 == 36 -> 32 bytes after tag -> 32-char SHA-256 prefix)
        max_plain = b"\xf1\x41\x00\x24VSTJ" + b"\xbb" * 32
        max_fp = extract_pppp_fingerprint(max_plain)
        self.assertEqual(max_fp, hashlib.sha256(b"\xbb" * 32).hexdigest()[:32])
        self.assertEqual(len(max_fp or ""), 32)

    def test_format_pppp_fingerprint_key_idempotent(self) -> None:
        self.assertEqual(format_pppp_fingerprint_key(""), "")
        self.assertEqual(format_pppp_fingerprint_key("  "), "")
        self.assertEqual(format_pppp_fingerprint_key("AABB"), "ppp:aabb")
        self.assertEqual(format_pppp_fingerprint_key("ppp:AABB"), "ppp:aabb")

    def test_broadcast_discovery_captures_first_seen_and_preserves_discover(self) -> None:
        cipher = P2PCipher()
        pkt_a1 = cipher.encrypt(_synthetic_f141(b"AAA1"))
        pkt_a2 = cipher.encrypt(_synthetic_f141(b"BBB2"))
        pkt_short = cipher.encrypt(b"\xf1\x42\x00\x00")
        packets = [
            (pkt_a1, ("198.51.100.20", 12345)),
            (pkt_a2, ("198.51.100.20", 12346)),  # differing reply from same host -> keep first
            (pkt_short, ("198.51.100.21", 12347)),
        ]
        with patch("okam.discovery.socket.socket", return_value=_FakeUdpSock(packets)):
            hosts, fps = discover_pppp_with_fingerprints(timeout=0.05)
        self.assertEqual(hosts, ["198.51.100.20", "198.51.100.21"])
        self.assertEqual(fps, {"198.51.100.20": FP_SYNTH_A})

        # Existing discover() signature and return value unchanged
        with patch(
            "okam.discovery.socket.socket",
            return_value=_FakeUdpSock([(pkt_a1, ("198.51.100.20", 12345))]),
        ):
            only_hosts = discover(timeout=0.05)
        self.assertEqual(only_hosts, ["198.51.100.20"])

    def test_subnet_discovery_captures_first_seen_and_preserves_signature(self) -> None:
        cipher = P2PCipher()
        pkt_a1 = cipher.encrypt(_synthetic_f141(b"AAA1"))
        pkt_a2 = cipher.encrypt(_synthetic_f141(b"BBB2"))
        pppp_sock = _FakeUdpSock(
            [
                (pkt_a1, ("192.168.20.10", 22222)),
                (pkt_a2, ("192.168.20.10", 22223)),
            ]
        )
        hlp2p_sock = _FakeUdpSock([(b"hlp", ("192.168.20.11", 65530))])
        socks = [pppp_sock, hlp2p_sock]
        select_calls = [0]

        def _fake_select(rlist, *_args):
            select_calls[0] += 1
            if select_calls[0] == 1:
                return ([pppp_sock], [], [])
            if select_calls[0] == 2:
                return ([pppp_sock], [], [])
            if select_calls[0] == 3:
                return ([hlp2p_sock], [], [])
            return ([], [], [])

        with (
            patch("okam.discovery.socket.socket", side_effect=socks),
            patch("okam.discovery.select.select", side_effect=_fake_select),
            patch("okam.hlp2p.decode_discovery_reply", return_value="VPTN-11"),
        ):
            hosts, uids, fps = discover_subnet_with_fingerprints(
                "192.168.20.0/24", timeout=0.05
            )
        self.assertEqual(hosts, ["192.168.20.10", "192.168.20.11"])
        self.assertEqual(uids, {"192.168.20.11": "VPTN-11"})
        self.assertEqual(fps, {"192.168.20.10": FP_SYNTH_A})

        # Existing discover_subnet() returns 2-tuple
        pppp_sock2 = _FakeUdpSock([(pkt_a1, ("192.168.20.10", 22222))])
        hlp2p_sock2 = _FakeUdpSock([])
        sent2 = [False]

        def _fake_select2(_rlist, *_args):
            if not sent2[0]:
                sent2[0] = True
                return ([pppp_sock2], [], [])
            return ([], [], [])

        with (
            patch("okam.discovery.socket.socket", side_effect=[pppp_sock2, hlp2p_sock2]),
            patch("okam.discovery.select.select", side_effect=_fake_select2),
        ):
            hosts2, uids2 = discover_subnet("192.168.20.0/24", timeout=0.05)
        self.assertEqual(hosts2, ["192.168.20.10"])
        self.assertEqual(uids2, {})


class TestMergeAndFilterFingerprints(unittest.TestCase):
    def test_merge_dedupes_and_separates_namespaces(self) -> None:
        hosts, uids, fps = merge_discovery_with_fingerprints(
            ["198.51.100.10", "198.51.100.11", "198.51.100.12"],
            {"198.51.100.12": "VPTN-12", "198.51.100.13": "VPTN-12"},
            {"198.51.100.10": FP_SYNTH_A.upper(), "198.51.100.11": FP_SYNTH_A},
        )
        self.assertEqual(hosts, ["198.51.100.10", "198.51.100.12"])
        self.assertEqual(uids, {"198.51.100.12": "VPTN-12"})
        self.assertNotIn("198.51.100.10", uids)
        self.assertEqual(fps, {"198.51.100.10": FP_SYNTH_A})

    def test_same_fingerprint_new_ip_filtered_different_fp_same_ip_kept(self) -> None:
        # Configured camera at .10 has FP_SYNTH_A
        configured_hosts = {"198.51.100.10"}
        configured_uids = {format_pppp_fingerprint_key(FP_SYNTH_A)}
        configured_host_fps = {"198.51.100.10": FP_SYNTH_A}

        # Case 1: same fingerprint at NEW IP .20 -> filtered
        hosts1, uids1, fps1 = filter_unconfigured_with_fingerprints(
            ["198.51.100.20"],
            {},
            configured_hosts,
            configured_uids,
            ppp_fingerprints={"198.51.100.20": FP_SYNTH_A},
            configured_host_fps=configured_host_fps,
        )
        self.assertEqual((hosts1, uids1, fps1), ([], {}, {}))

        # Case 2: DIFFERENT fingerprint at SAME IP .10 -> NOT filtered
        hosts2, uids2, fps2 = filter_unconfigured_with_fingerprints(
            ["198.51.100.10"],
            {},
            configured_hosts,
            configured_uids,
            ppp_fingerprints={"198.51.100.10": FP_SYNTH_B},
            configured_host_fps=configured_host_fps,
        )
        self.assertEqual(hosts2, ["198.51.100.10"])
        self.assertEqual(uids2, {})
        self.assertEqual(fps2, {"198.51.100.10": FP_SYNTH_B})

        # Case 3: legacy 4-arg filter_unconfigured_cameras unchanged
        hosts3, uids3 = filter_unconfigured_cameras(
            ["198.51.100.10", "198.51.100.30"],
            {"198.51.100.30": "VPTN-30"},
            {"198.51.100.10"},
            set(),
        )
        self.assertEqual(hosts3, ["198.51.100.30"])
        self.assertEqual(uids3, {"198.51.100.30": "VPTN-30"})


class TestIntegrationPlumbingAndPersistence(unittest.IsolatedAsyncioTestCase):
    async def test_labels_and_background_backfill_once_without_reload(self) -> None:
        init_mod, df_mod, _cf_mod, bulk_mod, _qr_mod = _load_init_and_cf()
        self.assertEqual(
            bulk_mod.format_camera_label("198.51.100.10", "VPTN-123456", FP_SYNTH_A),
            "198.51.100.10 (123456)",
        )
        suffix_a = bulk_mod.format_pppp_fingerprint_suffix(FP_SYNTH_A)
        suffix_b = bulk_mod.format_pppp_fingerprint_suffix(FP_SYNTH_B)
        # UI tag slices the first 6 chars of the stored SHA-256 fingerprint directly
        self.assertEqual(suffix_a, FP_SYNTH_A[:6])
        self.assertEqual(suffix_b, FP_SYNTH_B[:6])
        self.assertEqual(bulk_mod.format_pppp_fingerprint_suffix(""), "")
        self.assertEqual(bulk_mod.format_pppp_fingerprint_suffix(FP_SYNTH_A.upper()), FP_SYNTH_A[:6])
        self.assertEqual(bulk_mod.format_pppp_fingerprint_suffix(f"ppp:{FP_SYNTH_A}"), FP_SYNTH_A[:6])
        self.assertEqual(bulk_mod.format_pppp_fingerprint_suffix("ppp:"), "")
        self.assertNotEqual(suffix_a, "000000")
        self.assertNotEqual(suffix_b, "000000")
        self.assertNotEqual(suffix_a, suffix_b)
        self.assertEqual(
            bulk_mod.format_camera_label("198.51.100.10", "", FP_SYNTH_A),
            f"198.51.100.10 (ppp:{suffix_a})",
        )
        self.assertEqual(
            bulk_mod.format_camera_label("198.51.100.10", "", ""),
            "198.51.100.10",
        )

        # Backfill missing FP on healthy PPPP entry once; skip HLP2P, ignored,
        # disabled, unloaded, and unhealthy entries
        e_pppp = _FakeEntry("e1", {"host": "198.51.100.10", "vuid": "V-1"})
        c_pppp = _FakeCoordinator(e_pppp)
        c_pppp.last_update_success = True
        e_pppp.runtime_data = c_pppp
        e_hlp2p = _FakeEntry(
            "e2", {"host": "198.51.100.11", "transport_uid": "VPTN-11"}
        )
        e_ignored = _FakeEntry(
            "e3", {"host": "198.51.100.12"}, source="ignore"
        )
        e_disabled = _FakeEntry("e4", {"host": "198.51.100.13", "vuid": "V-4"})
        e_disabled.disabled_by = "user"
        c_disabled = _FakeCoordinator(e_disabled)
        e_disabled.runtime_data = c_disabled
        e_unhealthy = _FakeEntry("e5", {"host": "198.51.100.14", "vuid": "V-5"})
        c_unhealthy = _FakeCoordinator(e_unhealthy)
        c_unhealthy.last_update_success = False
        e_unhealthy.runtime_data = c_unhealthy
        e_unloaded = _FakeEntry("e6", {"host": "198.51.100.15", "vuid": "V-6"})
        e_sleeping = _FakeEntry("e7", {"host": "198.51.100.16", "vuid": "V-7"})
        c_sleeping = _FakeCoordinator(e_sleeping)
        c_sleeping.last_update_success = True
        c_sleeping.power_state = "sleeping"
        e_sleeping.runtime_data = c_sleeping
        e_failed_poll = _FakeEntry("e8", {"host": "198.51.100.17", "vuid": "V-8"})
        c_failed_poll = _FakeCoordinator(e_failed_poll)
        c_failed_poll.last_update_success = True
        c_failed_poll._last_poll_failed = True
        e_failed_poll.runtime_data = c_failed_poll
        entries = [
            e_pppp,
            e_hlp2p,
            e_ignored,
            e_disabled,
            e_unhealthy,
            e_unloaded,
            e_sleeping,
            e_failed_poll,
        ]
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = entries
        hass.config_entries.async_update_entry = MagicMock()

        async def _exec(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = _exec
        df_mod.async_create_flow.reset_mock()

        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(
                    [
                        "198.51.100.10",
                        "198.51.100.11",
                        "198.51.100.12",
                        "198.51.100.13",
                        "198.51.100.14",
                        "198.51.100.15",
                        "198.51.100.16",
                        "198.51.100.17",
                    ],
                    {
                        "198.51.100.10": FP_SYNTH_A,
                        "198.51.100.11": FP_SYNTH_B,
                        "198.51.100.12": FP_SYNTH_B,
                        "198.51.100.13": FP_SYNTH_B,
                        "198.51.100.14": FP_SYNTH_B,
                        "198.51.100.15": FP_SYNTH_B,
                        "198.51.100.16": FP_SYNTH_B,
                        "198.51.100.17": FP_SYNTH_B,
                    },
                    {},
                ),
            ),
            patch.object(init_mod, "discover_hlp2p", return_value={}),
        ):
            await init_mod._async_discover_cameras(hass)
            # Second scan with same FP must NOT update again
            await init_mod._async_discover_cameras(hass)

        self.assertEqual(len(c_pppp.updates), 1)
        self.assertEqual(e_pppp.data["ppp_fingerprint"], FP_SYNTH_A)
        self.assertNotIn("ppp_fingerprint", e_hlp2p.data)
        self.assertNotIn("ppp_fingerprint", e_ignored.data)
        self.assertNotIn("ppp_fingerprint", e_disabled.data)
        self.assertNotIn("ppp_fingerprint", e_unhealthy.data)
        self.assertNotIn("ppp_fingerprint", e_unloaded.data)
        self.assertNotIn("ppp_fingerprint", e_sleeping.data)
        self.assertNotIn("ppp_fingerprint", e_failed_poll.data)
        hass.config_entries.async_update_entry.assert_not_called()

        # Different FP at same IP logs warning WITHOUT fingerprint value and KEEPS stored FP
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(["198.51.100.10"], {"198.51.100.10": FP_SYNTH_B}, {}),
            ),
            patch.object(init_mod, "discover_hlp2p", return_value={}),
            self.assertLogs(init_mod._LOGGER, level="WARNING") as logs,
        ):
            await init_mod._async_discover_cameras(hass)

        self.assertEqual(len(c_pppp.updates), 1)
        self.assertEqual(e_pppp.data["ppp_fingerprint"], FP_SYNTH_A)
        joined = "\n".join(logs.output)
        self.assertIn("differs", joined.lower())
        self.assertNotIn(FP_SYNTH_B, joined)
        self.assertNotIn(FP_SYNTH_A, joined)
        # On the sighting scan with a different FP, discovery card was emitted
        self.assertEqual(df_mod.async_create_flow.call_count, 1)
        emitted_data = df_mod.async_create_flow.call_args.kwargs["data"]
        self.assertEqual(
            emitted_data,
            {"host": "198.51.100.10", "ppp_fingerprint": FP_SYNTH_B},
        )

        # Crucially, running integration_discovery with emitted_data MUST succeed
        # (not abort as already_configured) because e_pppp kept FP_SYNTH_A!
        flow = _cf_mod.OkamConfigFlow()
        flow.context = {}
        flow._async_current_entries = lambda: entries
        flow._async_in_progress = lambda: []
        flow.hass = hass

        async def _set_uid(_uid, **_kw):
            return None

        flow.async_set_unique_id = _set_uid
        flow._abort_if_unique_id_configured = lambda: None
        disc_res = await flow.async_step_integration_discovery(emitted_data)
        self.assertEqual(disc_res["step_id"], "discovery_confirm")

        # User ignores new camera B -> Scan 2 hides B while old camera A at new IP
        # .99 is STILL deduplicated by e_pppp's intact FP_SYNTH_A
        entries.append(
            _FakeEntry("e_ign_b", {}, unique_id=f"ppp:{FP_SYNTH_B}", source="ignore")
        )
        df_mod.async_create_flow.reset_mock()
        with (
            patch.object(
                init_mod,
                "discover_pppp_with_details",
                return_value=(
                    ["198.51.100.10", "198.51.100.99"],
                    {"198.51.100.10": FP_SYNTH_B, "198.51.100.99": FP_SYNTH_A},
                    {},
                ),
            ),
            patch.object(init_mod, "discover_hlp2p", return_value={}),
        ):
            await init_mod._async_discover_cameras(hass)
        self.assertEqual(df_mod.async_create_flow.call_count, 0)
        self.assertEqual(e_pppp.data["ppp_fingerprint"], FP_SYNTH_A)

    async def test_integration_discovery_keys_unique_id_by_namespaced_fp(self) -> None:
        _init_mod, _df_mod, cf_mod, _bulk_mod, _qr_mod = _load_init_and_cf()
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow._async_current_entries = lambda: []
        flow._async_in_progress = lambda: []
        flow.hass = MagicMock()
        set_uid_calls: list[str] = []

        async def _set_uid(uid, **_kwargs):
            set_uid_calls.append(uid)
            return None

        flow.async_set_unique_id = _set_uid
        flow._abort_if_unique_id_configured = lambda: None

        res = await flow.async_step_integration_discovery(
            {"host": "198.51.100.40", "ppp_fingerprint": FP_SYNTH_A}
        )
        self.assertEqual(res["step_id"], "discovery_confirm")
        self.assertEqual(set_uid_calls, [f"ppp:{FP_SYNTH_A}"])
        self.assertEqual(flow.context["ppp_fingerprint"], FP_SYNTH_A)
        self.assertNotIn("198.51.100.40", flow._hlp2p_uids)

        # Same fingerprint at NEW IP aborts as already_configured
        flow2 = cf_mod.OkamConfigFlow()
        flow2.context = {}
        flow2._async_current_entries = lambda: [
            _FakeEntry("e1", {"host": "198.51.100.40", "ppp_fingerprint": FP_SYNTH_A})
        ]
        flow2._async_in_progress = lambda: []
        flow2.async_set_unique_id = _set_uid
        flow2._abort_if_unique_id_configured = lambda: None
        res2 = await flow2.async_step_integration_discovery(
            {"host": "198.51.100.99", "ppp_fingerprint": FP_SYNTH_A}
        )
        self.assertEqual(res2["type"], "abort")
        self.assertEqual(res2["reason"], "already_configured")

        # Legacy host-keyed ignored entry (unique_id == host, empty data) also aborts
        flow3 = cf_mod.OkamConfigFlow()
        flow3.context = {}
        flow3._async_current_entries = lambda: [
            _FakeEntry("e_old_ign", {}, unique_id="198.51.100.40", source="ignore")
        ]
        flow3._async_in_progress = lambda: []
        flow3.async_set_unique_id = _set_uid
        flow3._abort_if_unique_id_configured = lambda: None
        res3 = await flow3.async_step_integration_discovery(
            {"host": "198.51.100.40", "ppp_fingerprint": FP_SYNTH_A}
        )
        self.assertEqual(res3["type"], "abort")
        self.assertEqual(res3["reason"], "already_configured")

    async def test_single_finish_and_bulk_entry_persist_and_guard_namespace(self) -> None:
        _init_mod, _df_mod, cf_mod, bulk_mod, _qr_mod = _load_init_and_cf()

        # Single finish (covers adopt_unbound / keep_app / have_creds / keep_app_cloud)
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow.hass = MagicMock()
        flow._ppp_fingerprints = {"198.51.100.50": FP_SYNTH_A}
        flow._new_creds = Credentials(
            host="198.51.100.50",
            owner_password="pw",
            user_id="123456",
            login_token="tok",
            vuid="",
            transport_uid="",
        )
        flow._camera_name = "Hall"
        flow._rtsp_password = "rtsp"
        flow._adopted_unbound = True
        set_uids: list[str] = []

        async def _set_uid(uid, **_kwargs):
            set_uids.append(uid)
            return None

        flow.async_set_unique_id = _set_uid
        res = await flow.async_step_finish()
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(set_uids, [f"ppp:{FP_SYNTH_A}"])
        self.assertEqual(res["data"]["ppp_fingerprint"], FP_SYNTH_A)
        self.assertEqual(res["data"]["transport_uid"], "")

        # Single finish removes an existing SOURCE_IGNORE entry instead of updating it
        removed_ids: list[str] = []

        async def _remove_entry(entry_id: str) -> None:
            removed_ids.append(entry_id)

        ign_flow = cf_mod.OkamConfigFlow()
        ign_flow.context = {}
        ign_flow.hass = MagicMock()
        ign_flow.hass.config_entries.async_remove = _remove_entry
        ign_flow._ppp_fingerprints = {"198.51.100.50": FP_SYNTH_A}
        ign_flow._new_creds = Credentials(
            host="198.51.100.50",
            owner_password="pw",
            user_id="123456",
            login_token="tok",
            vuid="",
            transport_uid="",
        )
        ign_flow._camera_name = "Hall"
        ign_flow._rtsp_password = "rtsp"
        ign_flow._adopted_unbound = True

        async def _set_uid_ignored(_uid, **_kwargs):
            return _FakeEntry(
                "ign_1", {}, unique_id=f"ppp:{FP_SYNTH_A}", source="ignore"
            )

        ignored = await _set_uid_ignored(None)
        ign_flow.hass.config_entries.async_entries.side_effect = lambda domain: (
            [] if removed_ids else [ignored]
        )
        async def select_ignored(*args, **kwargs):
            return ignored
        ign_flow.async_set_unique_id = select_ignored
        ign_res = await ign_flow.async_step_finish()
        self.assertEqual(ign_res["type"], "create_entry")
        self.assertEqual(removed_ids, ["ign_1"])

        # BulkCameraPayload omits ppp_fingerprint for HLP2P creds
        hlp_payload = bulk_mod.BulkCameraPayload(
            host="198.51.100.51",
            name="HLP",
            credentials=Credentials(
                host="198.51.100.51",
                owner_password="pw",
                user_id="123",
                transport_uid="VPTN-51",
            ),
            ppp_fingerprint=FP_SYNTH_A,
        )
        self.assertNotIn("ppp_fingerprint", hlp_payload.to_flow_data())

        # async_step_bulk_entry stores ppp_fingerprint for PPPP and rejects invalid hex
        bflow = cf_mod.OkamConfigFlow()
        bflow.context = {}
        bflow.hass = MagicMock()
        bflow._async_current_entries = lambda: []
        b_uids: list[str] = []

        async def _b_set_uid(uid, **_kwargs):
            b_uids.append(uid)
            return None

        bflow.async_set_unique_id = _b_set_uid
        bflow._abort_if_unique_id_configured = lambda: None
        for bad_fp in ("not-valid-hex!", FP_SYNTH_A[:6], "ab" * 15, "ab" * 32):
            bad = await bflow.async_step_bulk_entry(
                {
                    "host": "198.51.100.52",
                    "name": "Bad",
                    "owner_password": "pw",
                    "ppp_fingerprint": bad_fp,
                }
            )
            self.assertEqual(bad["type"], "abort", msg=f"expected abort for {bad_fp!r}")
            self.assertEqual(bad["reason"], "invalid_input")

        good = await bflow.async_step_bulk_entry(
            {
                "host": "198.51.100.52",
                "name": "Good",
                "owner_password": "pw",
                "ppp_fingerprint": FP_SYNTH_A,
            }
        )
        self.assertEqual(good["type"], "create_entry")
        self.assertEqual(good["data"]["ppp_fingerprint"], FP_SYNTH_A)
        self.assertEqual(b_uids[-1], f"ppp:{FP_SYNTH_A}")

        # Passing both transport_uid and ppp_fingerprint drops ppp_fingerprint
        hlp_res = await bflow.async_step_bulk_entry(
            {
                "host": "198.51.100.53",
                "name": "HLP2",
                "owner_password": "pw",
                "transport_uid": "VPTN-53",
                "ppp_fingerprint": FP_SYNTH_A,
            }
        )
        self.assertEqual(hlp_res["type"], "create_entry")
        self.assertNotIn("ppp_fingerprint", hlp_res["data"])

    async def test_cloud_matcher_never_leaks_fingerprint_into_transport_uid(self) -> None:
        _init_mod, _df_mod, cf_mod, _bulk_mod, _qr_mod = _load_init_and_cf()
        hass = MagicMock()

        async def _exec(fn, *args):
            return fn(*args)

        hass.async_add_executor_job = _exec
        # Deliberately set cloud record UID equal to the raw fingerprint to verify
        # NO direct-match shortcut fires from PPPP fingerprint.
        cams = [CloudCameraRecord(FP_SYNTH_A, "CamA", "pw-a", "u1", "tok1")]
        seen_tuids: list[str] = []

        class _FakeProbeSession:
            def __exit__(self, *exc) -> None:
                return None

        def _fake_open(host, tuid=""):
            seen_tuids.append(tuid)
            return _FakeProbeSession()

        def _fake_probe_on_session(host, cam, tuid, _session, _account):
            seen_tuids.append(tuid)
            return cf_mod._StagedCloudCamera(
                host=host,
                nickname=cam.nickname,
                cloud_uid=cam.uid,
                owner_password=cam.owner_password,
                user_id=cam.user_id,
                login_token=cam.login_token,
                transport_uid=tuid,
                live_vuid="LIVE-1",
            )

        with (
            patch.object(cf_mod, "_safe_probe_hlp2p", return_value=""),
            patch.object(cf_mod, "_open_cloud_probe_session", side_effect=_fake_open),
            patch.object(
                cf_mod,
                "_probe_cloud_candidate_on_session",
                side_effect=_fake_probe_on_session,
            ),
        ):
            matched, unmatched_cloud, unmatched_hosts, updated_uids = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["198.51.100.60"],
                    {},
                    cams,
                    ppp_fingerprints={"198.51.100.60": FP_SYNTH_A},
                )
            )
        self.assertEqual(unmatched_cloud, [])
        self.assertEqual(unmatched_hosts, [])
        self.assertEqual(updated_uids, {})
        self.assertEqual(seen_tuids, ["", ""])
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0].transport_uid, "")
        self.assertNotEqual(matched[0].transport_uid, FP_SYNTH_A)
        self.assertNotEqual(matched[0].transport_uid, f"ppp:{FP_SYNTH_A}")

        # Also check unmatched host label carries short ppp: suffix
        with (
            patch.object(cf_mod, "_safe_probe_hlp2p", return_value=""),
            patch.object(
                cf_mod, "_open_cloud_probe_session", return_value=_FakeProbeSession()
            ),
            patch.object(cf_mod, "_probe_cloud_candidate_on_session", return_value=None),
        ):
            _m, _uc, uh, uu = await cf_mod._async_match_cloud_cameras(
                hass,
                ["198.51.100.61"],
                {},
                cams,
                ppp_fingerprints={"198.51.100.61": FP_SYNTH_B},
            )
        self.assertEqual(uu, {})
        self.assertEqual(
            uh,
            [
                (
                    "198.51.100.61",
                    f"ppp:{_bulk_mod.format_pppp_fingerprint_suffix(FP_SYNTH_B)}",
                )
            ],
        )

    async def test_qr_session_persists_fingerprint_dedupes_and_backfills(self) -> None:
        _init_mod, _df_mod, _cf_mod, bulk_mod, qr_mod = _load_init_and_cf()
        created: list[dict] = []
        backfilled: list[dict[str, str]] = []
        scan_count = 0

        async def _scan_with_fps():
            nonlocal scan_count
            scan_count += 1
            if scan_count == 1:
                return (
                    ["198.51.100.70", "198.51.100.71"],
                    {},
                    {"198.51.100.70": FP_SYNTH_A, "198.51.100.71": FP_SYNTH_B},
                )
            # Second scan sees same camera FP_SYNTH_A at a NEW IP .79 -> must skip!
            return (["198.51.100.79"], {}, {"198.51.100.79": FP_SYNTH_A})

        async def _probe(host, known_tuid):
            return ("unbound", known_tuid)

        async def _adopt(host, name, known_tuid, rtsp_pwd):
            return bulk_mod.BulkCameraPayload(
                host=host,
                name=name,
                credentials=Credentials(
                    host=host,
                    owner_password="pw",
                    user_id="100",
                    transport_uid=known_tuid,
                ),
                rtsp_password=rtsp_pwd,
            )

        async def _flow_init(_domain, *, context, data):
            created.append(dict(data))
            return {"type": "create_entry"}

        session = qr_mod.QrPairingSession(
            token="tok",
            confirmed={"198.51.100.70": ("", FP_SYNTH_A)},
            name_prefix="Cam",
            rtsp_password="rtsp",
            stagger_seconds=0.0,
            scan_interval_seconds=0.01,
        )

        async def _sleep(_sec):
            if scan_count >= 2:
                session.request_stop()

        session.sleep_fn = _sleep
        configured_entries_uids = {f"ppp:{FP_SYNTH_B}"}

        await qr_mod.async_run_qr_session(
            session,
            MagicMock(),
            scan_fn=lambda: asyncio.sleep(0),
            scan_with_fingerprints_fn=_scan_with_fps,
            probe_fn=_probe,
            adopt_fn=_adopt,
            configured_identities_fn=lambda: ({"198.51.100.71"}, set(configured_entries_uids)),
            configured_host_fps_fn=lambda: {"198.51.100.71": FP_SYNTH_B},
            backfill_fn=lambda fps: backfilled.append(dict(fps)),
            existing_names_fn=lambda: [],
            flow_init_fn=_flow_init,
        )
        # Only .70 adopted; .71 filtered as configured; .79 skipped by seen ppp:<fp>
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["host"], "198.51.100.70")
        self.assertEqual(created[0]["ppp_fingerprint"], FP_SYNTH_A)
        self.assertEqual(created[0]["transport_uid"], "")
        self.assertTrue(len(backfilled) >= 1)

    async def test_wizard_bulk_and_cloud_payload_paths_persist_fingerprint(self) -> None:
        _init_mod, _df_mod, cf_mod, _bulk_mod, _qr_mod = _load_init_and_cf()

        # 1) Wizard user step backfills pre-filter entry at matching IP only when awake
        e_old = _FakeEntry("e1", {"host": "198.51.100.10", "vuid": "V-1"})
        c_old = _FakeCoordinator(e_old)
        c_old.last_update_success = True
        c_old._last_poll_failed = False
        c_old.power_state = "awake"
        e_old.runtime_data = c_old
        e_sleep = _FakeEntry("e1s", {"host": "198.51.100.11", "vuid": "V-1S"})
        c_sleep = _FakeCoordinator(e_sleep)
        c_sleep.last_update_success = True
        c_sleep._last_poll_failed = False
        c_sleep.power_state = "sleeping"
        e_sleep.runtime_data = c_sleep
        e_fail = _FakeEntry("e1f", {"host": "198.51.100.12", "vuid": "V-1F"})
        c_fail = _FakeCoordinator(e_fail)
        c_fail.last_update_success = True
        c_fail._last_poll_failed = True
        e_fail.runtime_data = c_fail
        flow = cf_mod.OkamConfigFlow()
        flow.context = {}
        flow.hass = MagicMock()

        async def _exec(fn, *args):
            return fn(*args)

        flow.hass.async_add_executor_job = _exec
        flow._async_current_entries = lambda: [e_old, e_sleep, e_fail]
        with (
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(
                    ["198.51.100.10", "198.51.100.11", "198.51.100.12"],
                    {
                        "198.51.100.10": FP_SYNTH_A,
                        "198.51.100.11": FP_SYNTH_B,
                        "198.51.100.12": FP_SYNTH_B,
                    },
                    {},
                ),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            await flow.async_step_user()
        self.assertEqual(len(c_old.updates), 1)
        self.assertEqual(e_old.data["ppp_fingerprint"], FP_SYNTH_A)
        self.assertEqual(len(c_sleep.updates), 0)
        self.assertNotIn("ppp_fingerprint", e_sleep.data)
        self.assertEqual(len(c_fail.updates), 0)
        self.assertNotIn("ppp_fingerprint", e_fail.data)

        # 2) Bulk local adopt propagates ppp_fingerprint into BulkCameraPayload
        bflow = cf_mod.OkamConfigFlow()
        bflow.context = {}
        bflow.hass = MagicMock()
        bflow.hass.async_add_executor_job = _exec
        bflow._async_current_entries = lambda: []
        bflow._bulk_targets = [("198.51.100.20", "Cam 01")]
        bflow._hlp2p_uids = {}
        bflow._ppp_fingerprints = {"198.51.100.20": FP_SYNTH_A}
        bflow._bulk_sleep_fn = asyncio.sleep
        bulk_created: list[dict] = []

        async def _bulk_init(_domain, *, context, data):
            bulk_created.append(dict(data))
            return {"type": "create_entry"}

        bflow.hass.config_entries.flow.async_init = _bulk_init
        adopt_res = SimpleAdoptionResult(
            Credentials(
                host="198.51.100.20",
                owner_password="pw",
                user_id="123",
                vuid="V-20",
                transport_uid="",
            )
        )
        with (
            patch.object(cf_mod.okam_adopt, "adopt", return_value=adopt_res),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            await bflow._async_run_bulk_adopt()
        self.assertEqual(len(bulk_created), 1)
        self.assertEqual(bulk_created[0]["ppp_fingerprint"], FP_SYNTH_A)
        self.assertEqual(bulk_created[0]["transport_uid"], "")

        # 3) Cloud bulk import carries ppp_fingerprint into BulkCameraPayload & checklist label
        cflow = cf_mod.OkamConfigFlow()
        cflow.context = {}
        cflow.hass = MagicMock()
        cflow.hass.async_add_executor_job = _exec
        cflow._async_current_entries = lambda: []
        cflow._cloud_targets = [
            cf_mod._StagedCloudCamera(
                host="198.51.100.30",
                nickname="Porch",
                cloud_uid="CLOUD-30",
                owner_password="pw",
                user_id="100",
                login_token="tok",
                transport_uid="",
                live_vuid="LIVE-30",
                ppp_fingerprint=FP_SYNTH_B,
            )
        ]
        cflow._cloud_matched = list(cflow._cloud_targets)
        cflow._cloud_sleep_fn = asyncio.sleep
        sel_form = await cflow.async_step_cloud_select()
        cam_opts = [
            k.default for k in sel_form["data_schema"].schema
            if getattr(k, "schema", None) == "cameras"
        ]
        self.assertEqual(cam_opts, [["198.51.100.30"]])
        sel_obj = [
            v for k, v in sel_form["data_schema"].schema.items()
            if getattr(k, "schema", None) == "cameras"
        ][0]
        self.assertEqual(
            sel_obj.config.options[0]["label"],
            f"Porch (198.51.100.30, ppp:{_bulk_mod.format_pppp_fingerprint_suffix(FP_SYNTH_B)})",
        )

        cloud_created: list[dict] = []

        async def _cloud_init(_domain, *, context, data):
            cloud_created.append(dict(data))
            return {"type": "create_entry"}

        cflow.hass.config_entries.flow.async_init = _cloud_init
        fake_session_ctx = MagicMock()
        fake_session_ctx.__enter__.return_value = MagicMock()
        fake_session_ctx.__exit__.return_value = None
        with (
            patch.object(cf_mod, "OkamSession", return_value=fake_session_ctx),
            patch.object(cf_mod, "OkamClient", return_value=MagicMock()),
            patch.object(
                cf_mod,
                "_read_status_and_webpwd",
                return_value=({"ExUserSwitch": "1", "realdeviceid": "LIVE-30"}, "LIVE-30", "rtsp-pw"),
            ),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            await cflow._async_run_cloud_import()
        self.assertEqual(len(cloud_created), 1)
        self.assertEqual(cloud_created[0]["ppp_fingerprint"], FP_SYNTH_B)
        self.assertEqual(cloud_created[0]["transport_uid"], "")


class SimpleAdoptionResult:
    def __init__(self, credentials: Credentials, rtsp_unlocked: bool = True) -> None:
        self.credentials = credentials
        self.rtsp_unlocked = rtsp_unlocked


if __name__ == "__main__":
    unittest.main()
