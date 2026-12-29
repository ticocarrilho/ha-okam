"""Unit tests for cloud account bulk import.

All network/cloud/camera I/O is mocked (no live traffic, no real sleeps).
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_ROOT = Path(__file__).resolve().parents[1]
_INTEGRATION_DIR = _ROOT / "custom_components" / "okam_local"
sys.path.insert(0, str(_INTEGRATION_DIR))
sys.path.insert(0, str(_ROOT / "tests"))

from okam.cloud_import import CloudCameraRecord  # noqa: E402
from okam.session import OkamError  # noqa: E402
from test_bulk_setup import (  # noqa: E402
    _FakeEntry,
    _load_modules,
    _make_fake_hass,
    _schema_field,
)


def _make_fake_camera_io(
    cam_specs: dict[str, dict],
    *,
    error_cls=OkamError,
    events: list[str] | None = None,
    concurrency_tracker: dict[str, int] | None = None,
):
    """Build recording fake OkamSession + OkamClient classes for read-only/apply tests.

    `cam_specs` maps host -> {
        "accept_pwd": str,
        "accept_tuid": str | None,  # None accepts any tuid; "" accepts PPPP only
        "vuid": str,
        "ex_user_switch": str,      # "1" enabled, "0" disabled
        "web_pwd": str,
        "fail_enable": bool,
        "fail_status_on_call": int | None,
        "delay": float,
    }
    """
    calls: list[tuple[str, str, dict]] = []
    lock = threading.Lock()
    status_counts: dict[str, int] = {}

    class _FakeSession:
        def __init__(self, creds, config=None) -> None:
            self.creds = creds
            self.config = config

        def __enter__(self):
            spec = cam_specs.get(self.creds.host)
            if spec is None:
                raise error_cls(f"no discovery response from {self.creds.host}")
            accept_tuid = spec.get("accept_tuid")
            if accept_tuid is not None and self.creds.transport_uid != accept_tuid:
                raise error_cls(f"no discovery response from {self.creds.host}")
            return self

        def __exit__(self, *exc) -> None:
            return None

    class _FakeClient:
        def __init__(self, creds) -> None:
            self.creds = creds

        def _enter_track(self) -> None:
            if concurrency_tracker is None:
                return
            with lock:
                concurrency_tracker["active"] += 1
                concurrency_tracker["peak"] = max(
                    concurrency_tracker["peak"], concurrency_tracker["active"]
                )

        def _exit_track(self) -> None:
            if concurrency_tracker is None:
                return
            with lock:
                concurrency_tracker["active"] -= 1

        def get_status(self, _session):
            spec = cam_specs[self.creds.host]
            delay = float(spec.get("delay", 0.0))
            self._enter_track()
            try:
                if delay > 0:
                    time.sleep(delay)
                with lock:
                    calls.append((self.creds.host, "get_status", {
                        "pwd": self.creds.owner_password,
                        "tuid": self.creds.transport_uid,
                    }))
                    status_counts[self.creds.host] = (
                        status_counts.get(self.creds.host, 0) + 1
                    )
                    call_num = status_counts[self.creds.host]
                    if events is not None:
                        events.append(f"status:{self.creds.host}")
                fail_on = spec.get("fail_status_on_call")
                if fail_on is not None and call_num == fail_on:
                    raise error_cls("camera rejected request (result=-1)")
                if self.creds.owner_password != spec["accept_pwd"]:
                    return types.SimpleNamespace(raw={"result": "-1"})
                return types.SimpleNamespace(
                    raw={
                        "result": "0",
                        "realdeviceid": spec["vuid"],
                        "deviceid": spec.get("deviceid", ""),
                        "ExUserSwitch": spec.get("ex_user_switch", "1"),
                    }
                )
            finally:
                self._exit_track()

        def request(self, _session, path: str, params, expect: str = "result="):
            spec = cam_specs[self.creds.host]
            with lock:
                calls.append((self.creds.host, path, {"params": list(params)}))
            if path == "get_params.cgi":
                return {"result": "0", "WebPwd": spec.get("web_pwd", "")}
            raise AssertionError(f"Unexpected CGI call {path!r} on {self.creds.host}")

        def enable_rtsp_onvif(self, _session, rtsp_password: str = "888888"):
            spec = cam_specs[self.creds.host]
            with lock:
                calls.append((
                    self.creds.host,
                    "enable_rtsp_onvif",
                    {"rtsp_password": rtsp_password},
                ))
                if events is not None:
                    events.append(f"enable:{self.creds.host}:{rtsp_password}")
            if spec.get("fail_enable"):
                raise error_cls("enable failed")

    return _FakeSession, _FakeClient, calls


def _no_sleep_coro(_s: float):
    async def _inner():
        return None

    return _inner()


async def _run_cloud_match_progress(flow, login_res):
    """Drive cloud_match_progress to completion and invoke the routed next step."""
    assert login_res["type"] == "progress"
    assert login_res["step_id"] == "cloud_match_progress"
    assert login_res["progress_action"] == "cloud_matching"
    task = login_res["progress_task"]
    assert task is not None
    await task
    done_res = await flow.async_step_cloud_match_progress()
    assert done_res["type"] == "progress_done"
    nxt = done_res["next_step_id"]
    if nxt == "cloud_select":
        return await flow.async_step_cloud_select()
    return await flow.async_step_cloud_none_matched()


class TestCloudBulkEntryPointsAndLogin(unittest.IsolatedAsyncioTestCase):
    async def test_user_and_bulk_none_unbound_route_to_cloud_login(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        with (
            patch.object(cf_mod, "_safe_discover", return_value=["198.51.100.10"]),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            user_form = await flow.async_step_user()
            user_choices = _schema_field(user_form["data_schema"], "host")[1]
            self.assertIn("__cloud_import__", user_choices)
            login_form = await flow.async_step_user({"host": "__cloud_import__"})
            self.assertEqual(login_form["step_id"], "cloud_login")

        # bulk_none_unbound defaults to cloud_import when paired cameras exist
        flow._bulk_owned = ["198.51.100.10"]
        flow._bulk_unreachable = ["198.51.100.11"]
        none_form = await flow.async_step_bulk_none_unbound()
        self.assertEqual(none_form["step_id"], "bulk_none_unbound")
        next_key, next_choices = _schema_field(none_form["data_schema"], "next_step")
        self.assertEqual(next_key.default, "cloud_import")
        self.assertIn("cloud_import", next_choices)
        self.assertIn("back", next_choices)

        routed_login = await flow.async_step_bulk_none_unbound(
            {"next_step": "cloud_import"}
        )
        self.assertEqual(routed_login["step_id"], "cloud_login")

        # bulk_none_unbound restored flow without next_step does not raise KeyError
        routed_missing = await flow.async_step_bulk_none_unbound({})
        self.assertEqual(routed_missing["step_id"], "user")

        # When no paired cameras exist, default is back
        flow._bulk_owned = []
        none_form_empty = await flow.async_step_bulk_none_unbound()
        self.assertEqual(
            _schema_field(none_form_empty["data_schema"], "next_step")[0].default,
            "back",
        )
        routed_back = await flow.async_step_bulk_none_unbound({"next_step": "back"})
        self.assertEqual(routed_back["step_id"], "user")

    async def test_login_fetch_once_401_no_retry_subnet_validation_and_no_password_leak(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass_data = {
            cf_mod._SESSION_DEFAULTS_KEY: {"manual_target": "192.168.20.0/24"}
        }
        hass, _, _ = _make_fake_hass(cf_mod, hass_data=hass_data)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        # Prefills subnet from session manual_target when it looks like a subnet
        form = await flow.async_step_cloud_login()
        self.assertEqual(
            _schema_field(form["data_schema"], "subnet")[0].default,
            "192.168.20.0/24",
        )

        # Single IP in manual_target is NOT prefilled into the subnet field
        hass_data[cf_mod._SESSION_DEFAULTS_KEY]["manual_target"] = "192.168.1.50"
        form2 = await flow.async_step_cloud_login()
        self.assertEqual(
            _schema_field(form2["data_schema"], "subnet")[0].default,
            "",
        )

        secret_pw = "ultra-secret-cloud-pw-99"
        # Invalid subnet fails before calling fetch_cloud_cameras
        with patch.object(cf_mod, "fetch_cloud_cameras") as mock_fetch:
            bad_sub = await flow.async_step_cloud_login(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": secret_pw,
                    "subnet": "not-a-subnet/99",
                }
            )
            self.assertEqual(bad_sub["errors"], {"subnet": "invalid_subnet"})
            mock_fetch.assert_not_called()

        # 401 stops immediately: fetch called once, no scan, password never stored
        with (
            patch.object(
                cf_mod,
                "fetch_cloud_cameras",
                side_effect=cf_mod.OkamCloudAuthError("401"),
            ) as mock_fetch,
            patch.object(cf_mod, "_safe_discover") as mock_disc,
            patch.object(cf_mod._LOGGER, "warning") as mock_warn,
        ):
            err_form = await flow.async_step_cloud_login(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": secret_pw,
                    "subnet": "192.168.20.0/24",
                }
            )
        self.assertEqual(err_form["step_id"], "cloud_login")
        self.assertEqual(err_form["errors"], {"base": "cloud_auth_failed"})
        mock_fetch.assert_called_once_with("user@example.com", secret_pw)
        mock_disc.assert_not_called()
        self.assertEqual(
            hass_data[cf_mod._SESSION_DEFAULTS_KEY]["manual_target"],
            "192.168.20.0/24",
        )
        self.assertNotIn(secret_pw, json.dumps(hass_data))
        self.assertNotIn(secret_pw, repr(flow.__dict__))
        self.assertFalse(
            any(secret_pw in str(c) for c in mock_warn.call_args_list)
        )


class TestCloudBulkMatchingAndZeroGuidance(unittest.IsolatedAsyncioTestCase):
    async def test_tiered_readonly_matching_concurrency_and_no_mutation(self) -> None:
        _, cf_mod = _load_modules()
        existing = _FakeEntry(
            "e-old",
            "Already Added",
            {
                "host": "198.51.100.10",
                "vuid": "VUID-OLD",
                "transport_uid": "TUID-OLD",
            },
            unique_id="VUID-OLD",
        )
        hass, _, _ = _make_fake_hass(cf_mod, entries=[existing])
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        # Cloud records:
        # - OLD: already configured -> excluded from unmatched_cloud
        # - T1..T5: match hosts .11-.15 (mix of direct tuid with whitespace, probe_hlp2p, auth fallback)
        # - GHOST: never found on LAN -> unmatched_cloud
        cams = [
            CloudCameraRecord("VUID-OLD", "Old Cam", "pw-old", "u1", "tok1"),
            CloudCameraRecord("UID-11", "Porch", "pw-11", "u1", "tok1"),
            CloudCameraRecord("UID-12", "Garage", "pw-12", "u1", "tok1"),
            CloudCameraRecord("UID-13", "Yard", "pw-13", "u1", "tok1"),
            CloudCameraRecord("UID-14", "Gate", "pw-14", "u1", "tok1"),
            CloudCameraRecord("UID-15", "Deck", "pw-15", "u1", "tok1"),
            CloudCameraRecord("UID-GHOST", "Attic Cam", "pw-ghost", "u1", "tok1"),
        ]

        # .10 already configured (filtered)
        # .11 direct tuid match (with surrounding whitespace) -> single probe, HLP2P
        # .12 missing tuid -> probe_hlp2p discovers "UID-12" -> direct match
        # .13 has misleading tuid "UID-14" whose auth fails, real camera accepts pw-13 (ground truth!)
        # .14 HLP2P camera matching UID-14 (probed in Pass 2 after .13 fails direct)
        # .15 classic PPPP (probe_hlp2p returns "") -> Pass 2 fallback matches UID-15
        # .16 rogue camera that matches nothing -> unmatched_hosts with tuid suffix
        cam_specs = {
            "198.51.100.11": {
                "accept_pwd": "pw-11",
                "accept_tuid": "UID-11",
                "vuid": "V-11",
                "ex_user_switch": "0",
                "web_pwd": "wp-11",
                "delay": 0.02,
            },
            "198.51.100.12": {
                "accept_pwd": "pw-12",
                "accept_tuid": "UID-12",
                "vuid": "V-12",
                "ex_user_switch": "1",
                "web_pwd": "wp-12",
                "delay": 0.02,
            },
            "198.51.100.13": {
                "accept_pwd": "pw-13",
                "accept_tuid": "UID-14",
                "vuid": "V-13",
                "ex_user_switch": "0",
                "web_pwd": "",
                "delay": 0.02,
            },
            "198.51.100.14": {
                "accept_pwd": "pw-14",
                "accept_tuid": "TUID-OTHER14",
                "vuid": "V-14",
                "ex_user_switch": "1",
                "web_pwd": "wp-14",
                "delay": 0.02,
            },
            "198.51.100.15": {
                "accept_pwd": "pw-15",
                "accept_tuid": "",
                "vuid": "V-15",
                "ex_user_switch": "0",
                "web_pwd": "wp-15",
                "delay": 0.02,
            },
            "198.51.100.16": {
                "accept_pwd": "pw-unknown",
                "accept_tuid": "VPTN-999ABC123",
                "vuid": "V-16",
                "ex_user_switch": "1",
                "web_pwd": "",
                "delay": 0.02,
            },
        }
        tracker = {"active": 0, "peak": 0}
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError, concurrency_tracker=tracker
        )
        probed_hlp2p: list[str] = []

        def _fake_probe_hlp2p(host: str, timeout: float = 1.5) -> str:
            probed_hlp2p.append(host)
            if host == "198.51.100.12":
                return " UID-12 "
            return ""

        async def _threaded_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        hass.async_add_executor_job = _threaded_exec

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams) as mock_fetch,
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.15", "198.51.100.10", "198.51.100.12"], {}, {}),
            ),
            patch.object(
                cf_mod,
                "_safe_discover_hlp2p",
                return_value={
                    "198.51.100.11": " UID-11 ",
                    "198.51.100.13": "UID-14",
                    "198.51.100.16": "VPTN-999ABC123",
                },
            ),
            patch.object(
                cf_mod,
                "_safe_discover_subnet_with_details",
                return_value=(
                    ["198.51.100.14"],
                    {"198.51.100.14": "TUID-OTHER14"},
                    {},
                    {},
                ),
            ) as mock_sub,
            patch.object(cf_mod, "probe_hlp2p", side_effect=_fake_probe_hlp2p),
            patch.object(cf_mod, "local_primary_subnet", return_value="198.51.100.0/24"),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            login_res = await flow.async_step_cloud_login(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": "secret-login-pw",
                    "subnet": "192.168.20.0/24",
                }
            )
            self.assertEqual(login_res["type"], "progress")
            self.assertEqual(login_res["step_id"], "cloud_match_progress")
            self.assertNotIn("secret-login-pw", repr(flow.__dict__))
            sel_form = await _run_cloud_match_progress(flow, login_res)

        mock_fetch.assert_called_once()
        mock_sub.assert_called_once_with("192.168.20.0/24", 1.5)
        self.assertEqual(sel_form["step_id"], "cloud_select")

        # Bounded concurrency observed (semaphore 4)
        self.assertLessEqual(tracker["peak"], 4)
        self.assertGreaterEqual(tracker["peak"], 2)

        # probe_hlp2p called ONLY for hosts missing known tuid (.12 and .15)
        self.assertEqual(sorted(probed_hlp2p), ["198.51.100.12", "198.51.100.15"])

        # ZERO mutating calls during read-only matching
        self.assertFalse(
            any(
                path == "enable_rtsp_onvif" or path.startswith("set_")
                for _host, path, _meta in calls
            )
        )
        # Direct match .11 authenticated in a single get_status call
        p11_status = [c for c in calls if c[0] == "198.51.100.11" and c[1] == "get_status"]
        self.assertEqual(len(p11_status), 1)
        self.assertEqual(p11_status[0][2]["pwd"], "pw-11")

        # Deterministic sorted host order, labels = nickname (IP), pre-checked
        cam_key, cam_sel = _schema_field(sel_form["data_schema"], "cameras")
        expected_hosts = [
            "198.51.100.11",
            "198.51.100.12",
            "198.51.100.13",
            "198.51.100.14",
            "198.51.100.15",
        ]
        self.assertEqual(cam_key.default, expected_hosts)
        self.assertEqual(
            [o["value"] for o in cam_sel.config.options], expected_hosts
        )
        labels = {o["value"]: o["label"] for o in cam_sel.config.options}
        self.assertEqual(labels["198.51.100.11"], "Porch (198.51.100.11)")
        self.assertEqual(labels["198.51.100.13"], "Yard (198.51.100.13)")

        # Already-configured excluded, unmatched cloud nicknames & host count surfaced
        ph = sel_form["description_placeholders"]
        self.assertIn("1", ph["already_note"])
        self.assertIn("Attic Cam", ph["unmatched_cloud_note"])
        self.assertNotIn("Old Cam", ph["unmatched_cloud_note"])
        self.assertIn("1", ph["unmatched_hosts_note"])
        self.assertEqual(flow._cloud_unmatched_hosts, [("198.51.100.16", "ABC123")])

    async def test_zero_matched_shows_guidance_and_routes(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        cams = [CloudCameraRecord("UID-1", "Front", "pw-1", "u1", "tok1")]
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )
            none_form = await _run_cloud_match_progress(flow, login_res)
        self.assertEqual(none_form["step_id"], "cloud_none_matched")
        self.assertIn("Front", none_form["description_placeholders"]["unmatched_cloud_note"])

        # Routes back cleanly to cloud_login, manual, and user
        retry = await flow.async_step_cloud_none_matched({"next_step": "retry_login"})
        self.assertEqual(retry["step_id"], "cloud_login")
        manual = await flow.async_step_cloud_none_matched({"next_step": "manual"})
        self.assertEqual(manual["step_id"], "manual")
        with (
            patch.object(cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            user = await flow.async_step_cloud_none_matched({"next_step": "user"})
        self.assertEqual(user["step_id"], "user")


class TestCloudBulkChecklistAndApply(unittest.IsolatedAsyncioTestCase):
    async def test_checklist_defaults_apply_only_selected_sidebar_first_success_and_summary(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass_data = {
            cf_mod._SESSION_DEFAULTS_KEY: {
                "rtsp_password": "cached-session-rtsp",
                "motion_alerts": "home_assistant",
            }
        }
        hass, stored, events = _make_fake_hass(cf_mod, hass_data=hass_data)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._cloud_sleep_fn = _no_sleep_coro
        flow._cloud_matched = [
            cf_mod._StagedCloudCamera(
                host="198.51.100.21",
                nickname="Failing Cam",
                cloud_uid="UID-21",
                owner_password="pw-21",
                user_id="u1",
                login_token="tok-secret-21",
                transport_uid="UID-21",
                live_vuid="V-21",
                detected_rtsp_password="",
            ),
            cf_mod._StagedCloudCamera(
                host="198.51.100.22",
                nickname="Living Room",
                cloud_uid="UID-22",
                owner_password="pw-22",
                user_id="u1",
                login_token="tok-secret-22",
                transport_uid="UID-22",
                live_vuid="V-22",
                detected_rtsp_password="wp-22",
            ),
            cf_mod._StagedCloudCamera(
                host="198.51.100.23",
                nickname="Backyard",
                cloud_uid="UID-23",
                owner_password="pw-23",
                user_id="u1",
                login_token="tok-secret-23",
                transport_uid="UID-23",
                live_vuid="V-23",
                detected_rtsp_password="",
            ),
            cf_mod._StagedCloudCamera(
                host="198.51.100.24",
                nickname="Skipped Cam",
                cloud_uid="UID-24",
                owner_password="pw-24",
                user_id="u1",
                login_token="tok-secret-24",
                transport_uid="UID-24",
                live_vuid="V-24",
                detected_rtsp_password="",
            ),
        ]

        # Checklist defaults: motion defaults to O-KAM app (not session HA),
        # rtsp_password_override is blank (never prefilled), sidebar_panel False
        sel_form = await flow.async_step_cloud_select()
        self.assertEqual(
            _schema_field(sel_form["data_schema"], "motion_alerts")[0].default,
            "o_kam_app",
        )
        self.assertEqual(
            _schema_field(sel_form["data_schema"], "rtsp_password_override")[0].default,
            "",
        )
        self.assertFalse(
            _schema_field(sel_form["data_schema"], "sidebar_panel")[0].default
        )

        # Validation error preserves selection
        err_form = await flow.async_step_cloud_select({"cameras": []})
        self.assertEqual(err_form["errors"], {"cameras": "select_at_least_one"})

        # Select .21 (fails status), .22 (already enabled), .23 (needs enable -> fails enable -> pending)
        # Skip .24 entirely. Leave rtsp_password_override blank!
        cam_specs = {
            "198.51.100.21": {
                "accept_pwd": "pw-21",
                "accept_tuid": "UID-21",
                "vuid": "V-21",
                "ex_user_switch": "0",
                "web_pwd": "",
                "fail_status_on_call": 1,
            },
            "198.51.100.22": {
                "accept_pwd": "pw-22",
                "accept_tuid": "UID-22",
                "vuid": "V-22",
                "ex_user_switch": "1",
                "web_pwd": "wp-22",
            },
            "198.51.100.23": {
                "accept_pwd": "pw-23",
                "accept_tuid": "UID-23",
                "vuid": "V-23",
                "ex_user_switch": "0",
                "web_pwd": "",
                "fail_enable": True,
            },
            "198.51.100.24": {
                "accept_pwd": "pw-24",
                "accept_tuid": "UID-24",
                "vuid": "V-24",
                "ex_user_switch": "0",
                "web_pwd": "",
            },
        }
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError, events=events
        )

        with (
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            prog = await flow.async_step_cloud_select(
                {
                    "cameras": ["198.51.100.21", "198.51.100.22", "198.51.100.23"],
                    "motion_alerts": "o_kam_app",
                    "rtsp_password_override": "",
                    "sidebar_panel": True,
                }
            )
            self.assertEqual(prog["type"], "progress")
            self.assertEqual(prog["step_id"], "cloud_progress")
            self.assertEqual(prog["progress_action"], "cloud_importing")
            # Unselected staged credentials dropped immediately
            self.assertEqual(flow._cloud_matched, [])
            await flow._cloud_task
            done = await flow.async_step_cloud_progress()
            self.assertEqual(done["next_step_id"], "cloud_summary")

        # Blank override did NOT overwrite cached session default
        self.assertEqual(
            hass_data[cf_mod._SESSION_DEFAULTS_KEY]["rtsp_password"],
            "cached-session-rtsp",
        )
        # Skipped .24 was NEVER contacted
        self.assertFalse(any(h == "198.51.100.24" for h, _, _ in calls))
        # Already-enabled .22 did NOT call enable_rtsp_onvif
        self.assertFalse(
            any(h == "198.51.100.22" and p == "enable_rtsp_onvif" for h, p, _ in calls)
        )
        # Disabled .23 DID call enable_rtsp_onvif with default 888888
        enables_23 = [
            meta for h, p, meta in calls if h == "198.51.100.23" and p == "enable_rtsp_onvif"
        ]
        self.assertEqual(enables_23, [{"rtsp_password": "888888"}])

        # Entry .22 persisted before .23 started (concurrency 1)
        self.assertLess(
            events.index("create:198.51.100.22"),
            events.index("status:198.51.100.23"),
        )
        # Failed .21 did NOT consume sidebar slot; .22 got it; .23 did not
        by_host = {e.data["host"]: e for e in stored}
        self.assertNotIn("198.51.100.21", by_host)
        self.assertEqual(by_host["198.51.100.22"].title, "Living Room")
        self.assertEqual(by_host["198.51.100.22"].data["rtsp_password"], "wp-22")
        self.assertEqual(by_host["198.51.100.22"].options["local_detection"], False)
        self.assertTrue(by_host["198.51.100.22"].options.get("sidebar_panel"))
        self.assertEqual(by_host["198.51.100.23"].title, "Backyard")
        self.assertEqual(by_host["198.51.100.23"].data["rtsp_password"], "888888")
        self.assertFalse(by_host["198.51.100.23"].options.get("sidebar_panel", False))

        # Staged credentials cleared after task completion
        self.assertEqual(flow._cloud_targets, [])
        self.assertEqual(flow._cloud_rtsp_override, "")

        # Summary contents include nicknames and rtsp-pending hint
        summary = await flow.async_step_cloud_summary()
        ph = summary["description_placeholders"]
        self.assertEqual(ph["added_count"], "2")
        self.assertEqual(ph["rtsp_pending_count"], "1")
        self.assertEqual(ph["failed_count"], "1")
        self.assertIn("Living Room", ph["details"])
        self.assertIn("Backyard", ph["details"])
        self.assertIn("Failing Cam", ph["details"])
        self.assertIn("live video pending", ph["details"])
        self.assertIn("Enable RTSP / ONVIF", ph["pending_hint"])

        end = await flow.async_step_cloud_summary({})
        self.assertEqual(end["type"], "abort")
        self.assertEqual(end["reason"], "cloud_import_done")

    async def test_rtsp_override_saved_to_session_and_cancel_clears_staged_creds(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass_data: dict = {}
        hass, _, _ = _make_fake_hass(cf_mod, hass_data=hass_data)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._cloud_sleep_fn = _no_sleep_coro
        flow._cloud_matched = [
            cf_mod._StagedCloudCamera(
                host="198.51.100.31",
                nickname="Kitchen",
                cloud_uid="UID-31",
                owner_password="pw-31",
                user_id="u1",
                login_token="tok-31",
                transport_uid="UID-31",
                live_vuid="V-31",
                detected_rtsp_password="old-wp",
            )
        ]

        started = asyncio.Event()
        release = asyncio.Event()

        async def _blocking_engine(*args, **kwargs):
            started.set()
            await release.wait()
            return []

        with patch.object(cf_mod, "async_run_bulk_engine", side_effect=_blocking_engine):
            await flow.async_step_cloud_select(
                {
                    "cameras": ["198.51.100.31"],
                    "motion_alerts": "home_assistant",
                    "rtsp_password_override": "custom-fleet-rtsp",
                    "sidebar_panel": False,
                }
            )
            await started.wait()
            flow._cloud_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await flow._cloud_task

        # Explicit typed override stored to session allowlist
        self.assertEqual(
            hass_data[cf_mod._SESSION_DEFAULTS_KEY]["rtsp_password"],
            "custom-fleet-rtsp",
        )
        # Cancel cleared staged cloud credentials
        self.assertEqual(flow._cloud_matched, [])
        self.assertEqual(flow._cloud_targets, [])
        self.assertEqual(flow._cloud_rtsp_override, "")


class TestSingleKeepAppCloudUnchangedAndStrings(unittest.IsolatedAsyncioTestCase):
    async def test_single_keep_app_cloud_unchanged(self) -> None:
        _, cf_mod = _load_modules()
        hass_data: dict = {}
        hass, _, _ = _make_fake_hass(cf_mod, hass_data=hass_data)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "198.51.100.40"

        cams = [CloudCameraRecord("UID-40", "Study", "pw-40", "u40", "tok-40")]
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            {
                "198.51.100.40": {
                    "accept_pwd": "pw-40",
                    "accept_tuid": "",
                    "vuid": "V-40",
                    "ex_user_switch": "0",
                    "web_pwd": "",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            res = await flow.async_step_keep_app_cloud(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": "single-secret-password",
                }
            )
        self.assertEqual(res["step_id"], "local_motion")
        self.assertEqual(
            _schema_field(res["data_schema"], "motion_alerts")[0].default,
            "o_kam_app",
        )
        self.assertTrue(
            any(p == "enable_rtsp_onvif" for _h, p, _m in calls)
        )
        self.assertNotIn("single-secret-password", json.dumps(hass_data))

    def test_cloud_strings_have_no_urls_and_en_matches(self) -> None:
        strings_raw = (_INTEGRATION_DIR / "strings.json").read_bytes()
        en_raw = (_INTEGRATION_DIR / "translations" / "en.json").read_bytes()
        self.assertEqual(strings_raw, en_raw)
        strings = json.loads(strings_raw)
        steps = {
            k: v
            for k, v in strings["config"]["step"].items()
            if k.startswith("cloud_") or k == "bulk_none_unbound"
        }
        serialized = json.dumps(steps)
        self.assertNotIn("http://", serialized)
        self.assertNotIn("https://", serialized)
        self.assertIn("cloud_importing", strings["config"]["progress"])
        self.assertIn("cloud_matching", strings["config"]["progress"])
        self.assertIn("cloud_import_done", strings["config"]["abort"])
        match_desc = strings["config"]["step"]["cloud_match_progress"]["description"]
        self.assertNotIn("{done}", match_desc)
        self.assertNotIn("{total}", match_desc)
        self.assertNotIn("{percent}", match_desc)


class TestCloudBulkReviewEdgeCases(unittest.IsolatedAsyncioTestCase):
    async def test_pass2_collision_retry_and_crashing_host_isolation(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)

        # Two cameras share the same owner password, plus a third host crashes probe_hlp2p.
        cams = [
            CloudCameraRecord("UID-A", "Cam A", "shared-pw", "u1", "tok1"),
            CloudCameraRecord("UID-B", "Cam B", "shared-pw", "u1", "tok1"),
        ]
        cam_specs = {
            "198.51.100.51": {
                "accept_pwd": "shared-pw",
                "accept_tuid": "",
                "vuid": "V-51",
                "ex_user_switch": "1",
                "web_pwd": "wp-51",
            },
            "198.51.100.52": {
                "accept_pwd": "shared-pw",
                "accept_tuid": "",
                "vuid": "V-52",
                "ex_user_switch": "1",
                "web_pwd": "wp-52",
            },
        }
        FakeSession, FakeClient, _calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError
        )

        def _crashing_probe(host: str, timeout: float = 1.5) -> str:
            if host == "198.51.100.53":
                raise RuntimeError("corrupt discovery packet")
            return ""

        with (
            patch.object(cf_mod, "probe_hlp2p", side_effect=_crashing_probe),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            matched, unmatched_cloud, unmatched_hosts, _uids = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["198.51.100.53", "198.51.100.52", "198.51.100.51"],
                    {},
                    cams,
                )
            )

        # Deterministic sorted host order; collision resolved cleanly; .53 isolated.
        self.assertEqual([m.host for m in matched], ["198.51.100.51", "198.51.100.52"])
        self.assertCountEqual([m.cloud_uid for m in matched], ["UID-A", "UID-B"])
        self.assertEqual(unmatched_cloud, [])
        self.assertEqual(unmatched_hosts, [("198.51.100.53", "")])

    async def test_already_count_distinct_entries_and_moved_ip_filtering(self) -> None:
        _, cf_mod = _load_modules()
        local_only = _FakeEntry(
            "e-local",
            "Local Cam",
            {"host": "198.51.100.60", "vuid": "V-LOCAL", "transport_uid": ""},
            unique_id="V-LOCAL",
        )
        offline_cloud = _FakeEntry(
            "e-offline",
            "Offline Cloud Cam",
            {"host": "198.51.100.61", "vuid": "UID-OFFLINE", "transport_uid": ""},
            unique_id="UID-OFFLINE",
        )
        moved_cloud = _FakeEntry(
            "e-moved",
            "Moved Cloud Cam",
            {"host": "198.51.100.62", "vuid": "V-MOVED", "transport_uid": ""},
            unique_id="V-MOVED",
        )
        hass, _, _ = _make_fake_hass(
            cf_mod, entries=[local_only, offline_cloud, moved_cloud]
        )
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        # UID-OFFLINE is offline; UID-MOVED moved to .69 (different IP, cloud_uid != live_vuid);
        # UID-NEW is a brand-new camera at .63.
        cams = [
            CloudCameraRecord("UID-OFFLINE", "Offline Cloud Cam", "pw-off", "u1", "tok1"),
            CloudCameraRecord("UID-MOVED", "Moved Cloud Cam", "pw-moved", "u1", "tok1"),
            CloudCameraRecord("UID-NEW", "New Cam", "pw-new", "u1", "tok1"),
        ]
        cam_specs = {
            "198.51.100.69": {
                "accept_pwd": "pw-moved",
                "accept_tuid": "",
                "vuid": "V-MOVED",
                "ex_user_switch": "1",
                "web_pwd": "wp-moved",
            },
            "198.51.100.63": {
                "accept_pwd": "pw-new",
                "accept_tuid": "",
                "vuid": "V-NEW",
                "ex_user_switch": "1",
                "web_pwd": "wp-new",
            },
        }
        FakeSession, FakeClient, _calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.60", "198.51.100.63", "198.51.100.69"], {}, {}),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf_mod, "local_primary_subnet", return_value="198.51.100.0/24"),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )
            sel_form = await _run_cloud_match_progress(flow, login_res)

        self.assertEqual(sel_form["step_id"], "cloud_select")
        # Only genuinely new .63 appears; moved .69 is excluded post-match.
        cam_key, _ = _schema_field(sel_form["data_schema"], "cameras")
        self.assertEqual(cam_key.default, ["198.51.100.63"])
        # All 3 distinct configured entries (local .60, offline cloud, moved .69) counted.
        self.assertEqual(flow._cloud_already_count, 3)
        self.assertIn("**3**", sel_form["description_placeholders"]["already_note"])

    async def test_rtsp_override_preserves_enabled_webpwd_sanitizes_name_and_hides_repr_secrets(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, stored, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._cloud_sleep_fn = _no_sleep_coro

        long_dirty_name = "Front\nDoor\t" + ("X" * 80)
        cams = [
            CloudCameraRecord("UID-71", long_dirty_name, "pw-71", "u1", "tok-secret-71"),
            CloudCameraRecord("UID-72", "Enabled Blank WebPwd", "pw-72", "u1", "tok-secret-72"),
            CloudCameraRecord("UID-73", "Needs Enable", "pw-73", "u1", "tok-secret-73"),
        ]
        cam_specs = {
            "198.51.100.71": {
                "accept_pwd": "pw-71",
                "accept_tuid": "",
                "vuid": "V-71",
                "ex_user_switch": "1",
                "web_pwd": "existing-cam-pwd",
            },
            "198.51.100.72": {
                "accept_pwd": "pw-72",
                "accept_tuid": "",
                "vuid": "V-72",
                "ex_user_switch": "1",
                "web_pwd": "",
            },
            "198.51.100.73": {
                "accept_pwd": "pw-73",
                "accept_tuid": "",
                "vuid": "V-73",
                "ex_user_switch": "0",
                "web_pwd": "",
            },
        }
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.71", "198.51.100.72", "198.51.100.73"], {}, {}),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
            patch.object(cf_mod, "BULK_ADOPT_STAGGER_SECONDS", 0.0),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )
            sel_form = await _run_cloud_match_progress(flow, login_res)
            self.assertEqual(sel_form["step_id"], "cloud_select")
            # Secrets must not leak via repr() of staged dataclasses.
            staged_repr = repr(flow._cloud_matched)
            self.assertNotIn("pw-71", staged_repr)
            self.assertNotIn("tok-secret-71", staged_repr)
            self.assertNotIn("existing-cam-pwd", staged_repr)

            await flow.async_step_cloud_select(
                {
                    "cameras": ["198.51.100.71", "198.51.100.72", "198.51.100.73"],
                    "motion_alerts": "o_kam_app",
                    "rtsp_password_override": "new-fleet-rtsp",
                    "sidebar_panel": False,
                }
            )
            await flow._cloud_task

        by_host = {e.data["host"]: e for e in stored}
        # .71 had ExUserSwitch==1 and detected WebPwd -> kept existing-cam-pwd (not broken!)
        self.assertEqual(by_host["198.51.100.71"].data["rtsp_password"], "existing-cam-pwd")
        self.assertLessEqual(len(by_host["198.51.100.71"].title), cf_mod.MAX_NAME_CHARS)
        self.assertNotIn("\n", by_host["198.51.100.71"].title)
        self.assertFalse(
            any(h == "198.51.100.71" and p == "enable_rtsp_onvif" for h, p, _ in calls)
        )
        # .72 had ExUserSwitch==1 and empty WebPwd -> fell back to typed override
        self.assertEqual(by_host["198.51.100.72"].data["rtsp_password"], "new-fleet-rtsp")
        # .73 had ExUserSwitch==0 -> enabled with typed override and saved it
        self.assertEqual(by_host["198.51.100.73"].data["rtsp_password"], "new-fleet-rtsp")
        self.assertIn(
            ("198.51.100.73", "enable_rtsp_onvif", {"rtsp_password": "new-fleet-rtsp"}),
            calls,
        )

    async def test_single_keep_app_cloud_preserves_detected_rtsp_and_canonical_hlp2p_uid_match(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "198.51.100.80"
        flow._hlp2p_uids["198.51.100.80"] = "VPTN-000123"

        # Cloud returns full checksummed UID after an unrelated record; canonical
        # HLP2P prefix+num matching must hit VPTN-000123-ABCDE on the first probe
        # and keep its existing WebPwd when ExUserSwitch == "1".
        cams = [
            CloudCameraRecord("VPTN-999999-ZZZZZ", "Other", "pw-other", "u80", "tok-80"),
            CloudCameraRecord("VPTN-000123-ABCDE", "Patio", "pw-80", "u80", "tok-80"),
        ]
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            {
                "198.51.100.80": {
                    "accept_pwd": "pw-80",
                    "accept_tuid": "VPTN-000123",
                    "vuid": "VPTN-000123-ABCDE",
                    "ex_user_switch": "1",
                    "web_pwd": "existing-rtsp-80",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            res = await flow.async_step_keep_app_cloud(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": "secret",
                    "rtsp_password": "typed-override",
                }
            )
        self.assertEqual(res["step_id"], "local_motion")
        # Kept existing camera WebPwd instead of saving mismatched override.
        self.assertEqual(flow._rtsp_password, "existing-rtsp-80")
        # Matched on first probe via canonical HLP2P UID without trying pw-other.
        status_calls = [c for c in calls if c[1] == "get_status"]
        self.assertEqual(len(status_calls), 1)
        self.assertEqual(status_calls[0][2]["pwd"], "pw-80")

        # Bulk matcher Pass 1 also directly matches full-format cloud UID to short discovery UID.
        FakeSession2, FakeClient2, calls2 = _make_fake_camera_io(
            {
                "198.51.100.80": {
                    "accept_pwd": "pw-80",
                    "accept_tuid": "VPTN-000123",
                    "vuid": "VPTN-000123-ABCDE",
                    "ex_user_switch": "1",
                    "web_pwd": "existing-rtsp-80",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "OkamSession", FakeSession2),
            patch.object(cf_mod, "OkamClient", FakeClient2),
        ):
            matched, unmatched_cloud, unmatched_hosts, _ = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["198.51.100.80"],
                    {"198.51.100.80": "VPTN-000123"},
                    cams,
                )
            )
        self.assertEqual([m.host for m in matched], ["198.51.100.80"])
        self.assertEqual(unmatched_cloud, ["Other"])
        self.assertEqual(unmatched_hosts, [])
        status_calls2 = [c for c in calls2 if c[1] == "get_status"]
        self.assertEqual(len(status_calls2), 1)
        self.assertEqual(status_calls2[0][2]["pwd"], "pw-80")

    async def test_cloud_match_progress_cancel_clears_creds_progress_cb_and_retries_one(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        seen_retries: list[int] = []

        class _RecordingSession:
            def __init__(self, _creds, config=None) -> None:
                seen_retries.append(config.retries if config is not None else -1)

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

        class _OkClient:
            def __init__(self, _creds) -> None:
                pass

            def get_status(self, _session):
                return types.SimpleNamespace(raw={"result": "0", "realdeviceid": "V-1"})

            def request(self, _session, _path, _params, expect="result="):
                return {"result": "0", "WebPwd": "wp"}

        progress_ticks: list[tuple[int, int]] = []
        with (
            patch.object(cf_mod, "OkamSession", _RecordingSession),
            patch.object(cf_mod, "OkamClient", _OkClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            await cf_mod._async_match_cloud_cameras(
                hass,
                ["198.51.100.91", "198.51.100.92"],
                {},
                [CloudCameraRecord("UID-91", "Cam 91", "pw-91", "u1", "tok-91")],
                progress_cb=lambda d, t: progress_ticks.append((d, t)),
            )
        self.assertTrue(seen_retries)
        self.assertTrue(all(r == 1 for r in seen_retries))
        self.assertEqual(progress_ticks[0], (0, 2))
        self.assertEqual(progress_ticks[-1], (2, 2))

        # Cancelling cloud_match_progress clears all staged cloud credentials.
        started = asyncio.Event()

        async def _blocking_discover(*_args, **_kwargs):
            started.set()
            await asyncio.sleep(30)
            return [], {}, {}, {}

        secret_rec = CloudCameraRecord("UID-99", "Secret Cam", "SUPER-SECRET-PW", "u1", "tok-99")
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=[secret_rec]) as mock_fetch,
            patch.object(
                cf_mod,
                "_async_discover_merged_with_details",
                side_effect=_blocking_discover,
            ),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "u@example.com", "cloud_password": "login-pw-once"}
            )
            self.assertEqual(login_res["step_id"], "cloud_match_progress")
            mock_fetch.assert_called_once()
            self.assertNotIn("login-pw-once", repr(flow.__dict__))
            await asyncio.wait_for(started.wait(), timeout=2.0)
            task = login_res["progress_task"]
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            done_res = await flow.async_step_cloud_match_progress()
            self.assertEqual(done_res["type"], "progress_done")
            self.assertEqual(done_res["next_step_id"], "cloud_none_matched")

        self.assertEqual(flow._cloud_match_candidates, [])
        self.assertEqual(flow._cloud_match_subnet, "")
        self.assertEqual(flow._cloud_matched, [])
        self.assertEqual(flow._cloud_targets, [])
        self.assertEqual(flow._cloud_rtsp_override, "")
        self.assertNotIn("SUPER-SECRET-PW", repr(flow.__dict__))

        # Zero cloud records returned -> completes immediately without hanging.
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=[]),
            patch.object(cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            empty_login = await flow.async_step_cloud_login(
                {"cloud_account": "u@example.com", "cloud_password": "pw"}
            )
            empty_res = await _run_cloud_match_progress(flow, empty_login)
        self.assertEqual(empty_res["step_id"], "cloud_none_matched")


class TestCloudMatcherEfficiency(unittest.IsolatedAsyncioTestCase):
    async def test_dynamic_claimed_pruning_skips_in_same_round(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord("UID-1", "Cam 1", "pw-1", "u1", "tok1"),
            CloudCameraRecord("UID-2", "Cam 2", "pw-2", "u1", "tok2"),
        ]
        host_a_claimed = asyncio.Event()
        attempts: dict[str, list[str]] = {"198.51.100.1": [], "198.51.100.2": []}

        class _StubSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

        async def _exec(fn, *args):
            name = getattr(fn, "__name__", "")
            if name == "_safe_probe_hlp2p":
                return ""
            if name == "_open_cloud_probe_session":
                host = args[0]
                if host == "198.51.100.2":
                    # Wait until host .1 has claimed UID-1 before opening/probing .2.
                    await asyncio.wait_for(host_a_claimed.wait(), timeout=2.0)
                return _StubSession(None)
            if name == "_probe_cloud_candidate_on_session":
                host, cam, _tuid, _sess, _candidates = args
                attempts[host].append(cam.uid)
                if host == "198.51.100.1" and cam.uid == "UID-1":
                    return cf_mod._StagedCloudCamera(
                        host=host,
                        nickname=cam.nickname,
                        cloud_uid=cam.uid,
                        owner_password=cam.owner_password,
                        user_id=cam.user_id,
                        login_token=cam.login_token,
                        transport_uid="",
                        live_vuid="LIVE-1",
                    )
                if host == "198.51.100.2" and cam.uid == "UID-2":
                    return cf_mod._StagedCloudCamera(
                        host=host,
                        nickname=cam.nickname,
                        cloud_uid=cam.uid,
                        owner_password=cam.owner_password,
                        user_id=cam.user_id,
                        login_token=cam.login_token,
                        transport_uid="",
                        live_vuid="LIVE-2",
                    )
                return None
            return fn(*args)

        hass.async_add_executor_job = _exec
        orig_progress_cb = []

        def _on_progress(done: int, _total: int) -> None:
            orig_progress_cb.append(done)
            if done >= 1:
                host_a_claimed.set()

        matched, unmatched_cloud, unmatched_hosts, _ = (
            await cf_mod._async_match_cloud_cameras(
                hass,
                ["198.51.100.1", "198.51.100.2"],
                {},
                cams,
                progress_cb=_on_progress,
            )
        )
        self.assertEqual([m.cloud_uid for m in matched], ["UID-1", "UID-2"])
        self.assertEqual(unmatched_cloud, [])
        self.assertEqual(unmatched_hosts, [])
        self.assertEqual(attempts["198.51.100.1"], ["UID-1"])
        # Host .2 pruned UID-1 immediately and never attempted it.
        self.assertEqual(attempts["198.51.100.2"], ["UID-2"])

    async def test_dead_transport_skip_vs_auth_rejection(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord("UID-A", "Cam A", "pw-a", "u1", "tok1"),
            CloudCameraRecord("UID-B", "Cam B", "pw-b", "u1", "tok2"),
            CloudCameraRecord("UID-C", "Cam C", "pw-c", "u1", "tok3"),
        ]
        session_opens: dict[str, int] = {}
        status_calls: dict[str, int] = {}

        class _SelectiveSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                key = f"{creds.host}:{creds.transport_uid}"
                session_opens[key] = session_opens.get(key, 0) + 1

            def __enter__(self):
                if self.creds.host == "198.51.100.20" and self.creds.transport_uid == "":
                    raise cf_mod.OkamError(f"no discovery response from {self.creds.host}")
                return self

            def __exit__(self, *exc) -> None:
                return None

        class _SelectiveClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                key = f"{self.creds.host}:{self.creds.transport_uid}"
                status_calls[key] = status_calls.get(key, 0) + 1
                if self.creds.host == "198.51.100.20":
                    raise cf_mod.OkamError("camera rejected request (result=-1)")
                return types.SimpleNamespace(raw={"result": "-1"})

            def request(self, _session, _path, _params, expect="result="):
                return {"result": "0"}

        with (
            patch.object(cf_mod, "OkamSession", _SelectiveSession),
            patch.object(cf_mod, "OkamClient", _SelectiveClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched, _uc, unmatched_hosts, _ = await cf_mod._async_match_cloud_cameras(
                hass,
                ["198.51.100.20"],
                {"198.51.100.20": "VPTN-DEADPP"},
                cams,
            )

        self.assertEqual(matched, [])
        self.assertEqual(len(unmatched_hosts), 1)
        # HLP2P returned auth rejections (result=-1) -> NOT dead, tried all 3 candidates.
        self.assertEqual(status_calls.get("198.51.100.20:VPTN-DEADPP"), 3)
        # PPPP returned no discovery response -> marked dead after 1 attempt, 0 get_status calls.
        self.assertEqual(session_opens.get("198.51.100.20:"), 1)
        self.assertEqual(status_calls.get("198.51.100.20:", 0), 0)

    async def test_pppp_session_reuse_defers_eye4_auth_and_result_minus_2_fallback(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord("UID-1", "Wrong 1", "pw-1", "u1", "tok-1"),
            CloudCameraRecord("UID-2", "Wrong 2", "pw-2", "u1", "tok-2"),
            CloudCameraRecord("UID-3", "Wrong 3", "pw-3", "u1", "tok-3"),
            CloudCameraRecord("UID-4", "Match 4", "pw-4", "u1", "tok-4"),
        ]
        events: list[str] = []
        opened_sessions: list[object] = []

        class _ReuseSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                self.config = config
                self.closed = False
                opened_sessions.append(creds)
                events.append(
                    f"session_open:uid={creds.user_id}:tok={creds.login_token}"
                )

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                self.closed = True
                events.append("session_close")

            def authenticate_eye4(self, creds=None) -> None:
                target = creds or self.creds
                events.append(f"eye4_auth:{target.owner_password}")

        class _ReuseClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                events.append(f"get_status:{self.creds.owner_password}")
                if self.creds.owner_password == "pw-4":
                    return types.SimpleNamespace(raw={"result": "0", "realdeviceid": "V-4"})
                raise cf_mod.OkamError("camera rejected request (result=-1)")

            def request(self, _session, path, _params, expect="result="):
                events.append(f"{path}:{self.creds.owner_password}")
                return {"result": "0", "WebPwd": "wp-4"}

        with (
            patch.object(cf_mod, "OkamSession", _ReuseSession),
            patch.object(cf_mod, "OkamClient", _ReuseClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched, unmatched_cloud, unmatched_hosts, _ = (
                await cf_mod._async_match_cloud_cameras(
                    hass, ["198.51.100.30"], {}, cams
                )
            )

        self.assertEqual([m.cloud_uid for m in matched], ["UID-4"])
        self.assertEqual(matched[0].detected_rtsp_password, "wp-4")
        self.assertEqual(unmatched_cloud, ["Wrong 1", "Wrong 2", "Wrong 3"])
        self.assertEqual(unmatched_hosts, [])
        # Exactly one PPPP session opened with empty auth creds; eye4_auth deferred until pw-4 matched.
        self.assertEqual(len(opened_sessions), 1)
        self.assertEqual(
            events,
            [
                "session_open:uid=:tok=",
                "get_status:pw-1",
                "get_status:pw-2",
                "get_status:pw-3",
                "get_status:pw-4",
                "eye4_auth:pw-4",
                "get_params.cgi:pw-4",
                "session_close",
            ],
        )

        # Fallback: result=-2 on unauthenticated session retries that candidate
        # with a dedicated authenticated session.
        fallback_sessions: list[tuple[str, str]] = []

        class _AuthRequiredSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                fallback_sessions.append((creds.user_id, creds.login_token))

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

        class _AuthRequiredClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, session):
                if not session.creds.login_token:
                    raise cf_mod.OkamError(
                        "camera rejected request (result=-2; login_token / eye4_authentication required)"
                    )
                return types.SimpleNamespace(raw={"result": "0", "realdeviceid": "V-4"})

            def request(self, _session, _path, _params, expect="result="):
                return {"result": "0", "WebPwd": "wp-fallback"}

        with (
            patch.object(cf_mod, "OkamSession", _AuthRequiredSession),
            patch.object(cf_mod, "OkamClient", _AuthRequiredClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched_fb, _, _, _ = await cf_mod._async_match_cloud_cameras(
                hass, ["198.51.100.31"], {}, [cams[3]]
            )
        self.assertEqual([m.cloud_uid for m in matched_fb], ["UID-4"])
        self.assertEqual(matched_fb[0].detected_rtsp_password, "wp-fallback")
        self.assertEqual(fallback_sessions, [("", ""), ("u1", "tok-4")])

    async def test_pppp_mid_session_drop_reopens_and_result_minus_2_closes_before_fallback(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord("UID-1", "Wrong 1", "pw-1", "u1", "tok-1"),
            CloudCameraRecord("UID-2", "Match 2", "pw-2", "u1", "tok-2"),
            CloudCameraRecord("UID-3", "Match 3", "pw-3", "u1", "tok-3"),
        ]

        # 1) Mid-session 'no response frames received' drops & reopens PPPP session
        # instead of blacklisting PPPP as dead.
        reopen_events: list[str] = []
        drop_once = {"dropped": False}

        class _DropSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds

            def __enter__(self):
                reopen_events.append("open")
                return self

            def __exit__(self, *exc) -> None:
                reopen_events.append("close")

            def authenticate_eye4(self, creds=None) -> None:
                return None

        class _DropClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                reopen_events.append(f"status:{self.creds.owner_password}")
                if self.creds.owner_password == "pw-1":
                    raise cf_mod.OkamError("camera rejected request (result=-1)")
                if self.creds.owner_password == "pw-2" and not drop_once["dropped"]:
                    drop_once["dropped"] = True
                    raise cf_mod.OkamError(
                        "request failed after 1 attempts: no response frames received"
                    )
                if self.creds.owner_password == "pw-2":
                    return types.SimpleNamespace(raw={"result": "0", "realdeviceid": "V-2"})
                raise cf_mod.OkamError("camera rejected request (result=-1)")

            def request(self, _session, _path, _params, expect="result="):
                return {"result": "0", "WebPwd": "wp-2"}

        with (
            patch.object(cf_mod, "OkamSession", _DropSession),
            patch.object(cf_mod, "OkamClient", _DropClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched, _, _, _ = await cf_mod._async_match_cloud_cameras(
                hass, ["198.51.100.32"], {}, cams
            )
        self.assertEqual([m.cloud_uid for m in matched], ["UID-2"])
        self.assertEqual(
            reopen_events,
            ["open", "status:pw-1", "status:pw-2", "close", "open", "status:pw-2", "close"],
        )

        # 2) result=-2 closes the unauthenticated session BEFORE opening the dedicated
        # fallback (never >1 active slot) and stays dedicated for subsequent candidates.
        active_slots = 0
        peak_slots = 0
        fb_opens: list[str] = []

        class _SlotTrackingSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds

            def __enter__(self):
                nonlocal active_slots, peak_slots
                active_slots += 1
                peak_slots = max(peak_slots, active_slots)
                fb_opens.append(self.creds.login_token or "unauth")
                return self

            def __exit__(self, *exc) -> None:
                nonlocal active_slots
                active_slots -= 1

        class _AlwaysEye4Client:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, session):
                if not session.creds.login_token:
                    raise cf_mod.OkamError(
                        "camera rejected request (result=-2; eye4 required)"
                    )
                if self.creds.owner_password == "pw-3":
                    return types.SimpleNamespace(raw={"result": "0", "realdeviceid": "V-3"})
                raise cf_mod.OkamError("camera rejected request (result=-1)")

            def request(self, _session, _path, _params, expect="result="):
                return {"result": "0", "WebPwd": "wp-3"}

        with (
            patch.object(cf_mod, "OkamSession", _SlotTrackingSession),
            patch.object(cf_mod, "OkamClient", _AlwaysEye4Client),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched2, _, _, _ = await cf_mod._async_match_cloud_cameras(
                hass, ["198.51.100.33"], {}, cams
            )
        self.assertEqual([m.cloud_uid for m in matched2], ["UID-3"])
        self.assertEqual(peak_slots, 1)
        self.assertEqual(active_slots, 0)
        self.assertEqual(fb_opens, ["unauth", "tok-1", "tok-2", "tok-3"])

    async def test_duplicate_uid_across_regions_tries_both_user_ids_and_dedupes_unmatched(
        self,
    ) -> None:
        """Same physical UID in two regional accounts tries both credential sets
        and never duplicates offline cameras in unmatched_cloud."""
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)

        cams = [
            # HLP2P camera: region-2 record has stale password, region-4 has live password.
            CloudCameraRecord("UID-HLP", "Porch Old", "stale-hlp", "200", "tok-2"),
            CloudCameraRecord("UID-HLP", "Porch Live", "live-hlp", "400", "tok-4"),
            # PPPP camera: region-2 record has stale password, region-4 has live password.
            CloudCameraRecord("UID-PPP", "Yard Old", "stale-ppp", "200", "tok-2"),
            CloudCameraRecord("UID-PPP", "Yard Live", "live-ppp", "400", "tok-4"),
            # Offline camera present in both regions -> must appear once in unmatched_cloud.
            CloudCameraRecord("UID-OFF", "Attic", "pw-off-2", "200", "tok-2"),
            CloudCameraRecord("UID-OFF", "Attic", "pw-off-4", "400", "tok-4"),
            # Two distinct offline cameras sharing the same nickname -> both kept.
            CloudCameraRecord("UID-D1", "Camera", "pw-d1", "200", "tok-2"),
            CloudCameraRecord("UID-D2", "Camera", "pw-d2", "400", "tok-4"),
        ]
        cam_specs = {
            "198.51.100.51": {
                "accept_pwd": "live-hlp",
                "accept_tuid": "UID-HLP",
                "vuid": "V-HLP",
                "ex_user_switch": "1",
                "web_pwd": "wp-hlp",
            },
            "198.51.100.52": {
                "accept_pwd": "live-ppp",
                "accept_tuid": "",
                "vuid": "V-PPP",
                "ex_user_switch": "1",
                "web_pwd": "wp-ppp",
            },
        }
        FakeSession, FakeClient, _calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError
        )

        with (
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
        ):
            matched, unmatched_cloud, unmatched_hosts, _ = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["198.51.100.51", "198.51.100.52"],
                    {"198.51.100.51": "UID-HLP"},
                    cams,
                )
            )

        self.assertEqual(unmatched_hosts, [])
        self.assertEqual(
            [(m.host, m.cloud_uid, m.user_id, m.owner_password, m.nickname) for m in matched],
            [
                ("198.51.100.51", "UID-HLP", "400", "live-hlp", "Porch Live"),
                ("198.51.100.52", "UID-PPP", "400", "live-ppp", "Yard Live"),
            ],
        )
        # Claimed UIDs suppressed completely; duplicate offline UID deduped once;
        # distinct offline UIDs with same nickname both preserved.
        self.assertEqual(unmatched_cloud, ["Attic", "Camera", "Camera"])

        # Fast-path with zero discovered LAN hosts also deduplicates by UID.
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )
            await _run_cloud_match_progress(flow, login_res)
        self.assertEqual(
            flow._cloud_unmatched_cloud,
            ["Porch Old", "Yard Old", "Attic", "Camera", "Camera"],
        )


class TestCloudLearnedSubnetAutoScan(unittest.IsolatedAsyncioTestCase):
    def test_derive_learned_subnets_unique_sorted_invalid_excluded_and_capped(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hosts = [
            "198.18.30.21",
            "198.18.30.11",
            "198.18.30.11",  # duplicate IP must not double-count population
            " 198.18.10.5 ",
            "198.18.2.99",
            "198.18.40.7",
            "198.18.50.8",
            "not-an-ip",
            "camera.local",
            "::1",
            "2001:db8::1",
            "127.0.0.1",
            "0.0.0.0",
            "169.254.1.2",
            "224.0.0.1",
            "240.0.0.1",
            "",
        ]
        # Default cap is 3: populated .30 (2 unique hosts) first, then numeric tie-break (.2 before .10).
        self.assertEqual(
            cf_mod._derive_learned_subnets(hosts),
            ["198.18.30.0/24", "198.18.2.0/24", "198.18.10.0/24"],
        )
        # Excluded /24 subnets (wildcard or non-canonical CIDR) do not consume cap slots;
        # narrower excludes (raw IP /32 or /25) do not suppress scanning the full /24.
        self.assertEqual(
            cf_mod._derive_learned_subnets(
                hosts,
                exclude_subnets=[
                    "198.18.2.*",
                    "198.18.10.42/24",
                    "198.18.30.21",
                    "198.18.40.0/25",
                    "invalid",
                ],
            ),
            ["198.18.30.0/24", "198.18.40.0/24", "198.18.50.0/24"],
        )
        # Duplicate identical IP alone does not outrank a subnet with 2 distinct hosts.
        self.assertEqual(
            cf_mod._derive_learned_subnets(
                ["198.18.5.10", "198.18.5.10", "198.18.5.10", "198.18.9.1", "198.18.9.2"],
                max_subnets=1,
            ),
            ["198.18.9.0/24"],
        )
        self.assertEqual(cf_mod._derive_learned_subnets([]), [])
        self.assertEqual(
            cf_mod._derive_learned_subnets(hosts, max_subnets=0),
            [],
        )

    async def test_learned_subnet_merged_when_raw_subnet_blank(self) -> None:
        _, cf_mod = _load_modules()
        existing_entries = [
            _FakeEntry(
                "e-1",
                "Cam 1",
                {"host": "198.18.30.21", "vuid": "V-21", "transport_uid": ""},
                unique_id="V-21",
            ),
            _FakeEntry(
                "e-2",
                "Cam 2",
                {"host": "198.18.30.11", "vuid": "V-11", "transport_uid": ""},
                unique_id="V-11",
            ),
            _FakeEntry(
                "e-ignored",
                "Ignored Cam",
                {"host": "198.18.99.5", "vuid": "V-IGN", "transport_uid": ""},
                unique_id="V-IGN",
                source="ignore",
            ),
        ]
        hass, _, _ = _make_fake_hass(cf_mod, entries=existing_entries)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        cams = [
            CloudCameraRecord("V-21", "Cam 1", "pw-21", "u1", "tok1"),
            CloudCameraRecord("V-11", "Cam 2", "pw-11", "u1", "tok1"),
            CloudCameraRecord("UID-GARAGE", "Garage Cam", "pw-garage", "u1", "tok1"),
        ]
        cam_specs = {
            "198.18.30.42": {
                "accept_pwd": "pw-garage",
                "accept_tuid": "",
                "vuid": "V-GARAGE",
                "ex_user_switch": "1",
                "web_pwd": "wp-garage",
            }
        }
        FakeSession, FakeClient, _calls = _make_fake_camera_io(
            cam_specs, error_cls=cf_mod.OkamError
        )
        subnet_calls: list[tuple[str, float]] = []

        def _fake_subnet_scan(cidr: str, timeout: float = 1.5):
            subnet_calls.append((cidr, timeout))
            if cidr == "198.18.30.0/24":
                return (
                    ["198.18.30.11", "198.18.30.21", "198.18.30.42"],
                    {},
                    {"198.18.30.21": "b" * 32, "198.18.30.42": "a" * 32},
                    {},
                )
            return [], {}, {}, {}

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            # HA broadcast on 198.51.100.0/24 only sees already-configured host (with broadcast fp).
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.18.30.21"], {"198.18.30.21": "c" * 32}, {}),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf_mod, "local_primary_subnet", return_value="198.51.100.0/24"),
            patch.object(
                cf_mod,
                "_safe_discover_subnet_with_details",
                side_effect=_fake_subnet_scan,
            ),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw", "subnet": ""}
            )
            sel_form = await _run_cloud_match_progress(flow, login_res)

        # Ignored entry on .99 was NOT scanned; .30 learned from .21/.11 scanned once.
        self.assertEqual(subnet_calls, [("198.18.30.0/24", 1.5)])
        self.assertEqual(sel_form["step_id"], "cloud_select")
        cam_key, cam_sel = _schema_field(sel_form["data_schema"], "cameras")
        self.assertEqual(cam_key.default, ["198.18.30.42"])
        labels = {o["value"]: o["label"] for o in cam_sel.config.options}
        self.assertIn("Garage Cam", labels["198.18.30.42"])
        self.assertEqual(flow._cloud_already_count, 2)
        # First-seen broadcast fingerprint preserved over learned scan for the same host.
        self.assertEqual(flow._ppp_fingerprints["198.18.30.21"], "c" * 32)
        self.assertEqual(flow._ppp_fingerprints["198.18.30.42"], "a" * 32)

    async def test_learned_scan_skips_raw_subnet_primary_and_enforces_cap(self) -> None:
        _, cf_mod = _load_modules()
        existing_entries = [
            _FakeEntry("e-p", "Primary", {"host": "198.51.100.10", "vuid": "V-P"}, unique_id="V-P"),
            _FakeEntry("e-r", "User", {"host": "198.18.20.10", "vuid": "V-R"}, unique_id="V-R"),
            _FakeEntry("e-a", "A", {"host": "198.18.30.10", "vuid": "V-A"}, unique_id="V-A"),
            _FakeEntry("e-b", "B", {"host": "198.18.40.10", "vuid": "V-B"}, unique_id="V-B"),
            _FakeEntry("e-c", "C", {"host": "198.18.50.10", "vuid": "V-C"}, unique_id="V-C"),
            _FakeEntry("e-d1", "D1", {"host": "198.18.60.10", "vuid": "V-D1"}, unique_id="V-D1"),
            _FakeEntry("e-d2", "D2", {"host": "198.18.60.11", "vuid": "V-D2"}, unique_id="V-D2"),
        ]
        hass, _, _ = _make_fake_hass(cf_mod, entries=existing_entries)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        cams = [CloudCameraRecord("UID-NEW", "New", "pw-new", "u1", "tok1")]
        subnet_calls: list[str] = []

        def _fake_subnet_scan(cidr: str, timeout: float = 1.5):
            subnet_calls.append(cidr)
            return [], {}, {}, {}

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(
                cf_mod,
                "_safe_discover_pppp_with_details",
                return_value=(["198.51.100.99"], {}, {}),
            ),
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}),
            patch.object(cf_mod, "local_primary_subnet", return_value="198.51.100.0/24"),
            patch.object(
                cf_mod,
                "_safe_discover_subnet_with_details",
                side_effect=_fake_subnet_scan,
            ),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(
                cf_mod,
                "_async_match_cloud_cameras",
                return_value=([], ["New"], [("198.51.100.99", "")], {}),
            ) as mock_match,
        ):
            login_res = await flow.async_step_cloud_login(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": "pw",
                    "subnet": "198.18.20.*",
                }
            )
            res = await _run_cloud_match_progress(flow, login_res)

        # User subnet scanned first (as typed), primary skipped, user .20 not rescanned;
        # populated .60 (2 hosts) wins first slot, followed by .30 and .40 (not .50).
        self.assertEqual(
            subnet_calls,
            ["198.18.20.*", "198.18.60.0/24", "198.18.30.0/24", "198.18.40.0/24"],
        )
        # Broadcast result preserved when learned scans find nothing.
        self.assertEqual(res["step_id"], "cloud_none_matched")
        self.assertEqual(mock_match.call_args.args[1], ["198.51.100.99"])

    async def test_zero_entries_skips_learned_scan_and_primary_lookup(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod, entries=[])
        executor_fns: list[object] = []
        orig_exec = hass.async_add_executor_job

        async def _tracking_exec(fn, *args):
            executor_fns.append(fn)
            return await orig_exec(fn, *args)

        hass.async_add_executor_job = _tracking_exec
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}

        cams = [CloudCameraRecord("UID-1", "Front", "pw-1", "u1", "tok1")]
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams) as mock_fetch,
            patch.object(
                cf_mod, "_safe_discover_pppp_with_details", return_value=([], {}, {})
            ) as mock_pppp,
            patch.object(cf_mod, "_safe_discover_hlp2p", return_value={}) as mock_hlp2p,
            patch.object(cf_mod, "local_primary_subnet") as mock_primary,
            patch.object(cf_mod, "_safe_discover_subnet_with_details") as mock_sub,
        ):
            login_res = await flow.async_step_cloud_login(
                {"cloud_account": "user@example.com", "cloud_password": "pw", "subnet": ""}
            )
            res = await _run_cloud_match_progress(flow, login_res)

        self.assertEqual(res["step_id"], "cloud_none_matched")
        mock_primary.assert_not_called()
        mock_sub.assert_not_called()
        self.assertEqual(executor_fns, [mock_fetch, mock_pppp, mock_hlp2p])


class TestBw4AccountMatchingFixes(unittest.IsolatedAsyncioTestCase):
    _BW4_STATUS_BODY = (
        "result= 0;\r\n"
        'var result="ok";\r\n'
        "var support_vuid=1;\r\n"
        'var realdeviceid="VQ1234567ABCD";\r\n'
        'var deviceid="VQ1234567ABCD";\r\n'
        "var support_Plaintext_Pwd=0;\r\n"
    )

    def test_read_status_and_status_matches_vuid_accept_bw4_result_ok(self) -> None:
        from okam.session import parse_vars

        _, cf_mod = _load_modules()
        parsed = parse_vars(self._BW4_STATUS_BODY)
        self.assertEqual(parsed["result"], "ok")
        self.assertTrue(cf_mod._status_matches_vuid(parsed, "VQ1234567ABCD"))
        self.assertFalse(cf_mod._status_matches_vuid(parsed, "VQ9999999ZZZZ"))
        self.assertFalse(
            cf_mod._status_matches_vuid(
                {"result": "-1", "realdeviceid": "VQ1234567ABCD"}, "VQ1234567ABCD"
            )
        )
        self.assertFalse(
            cf_mod._status_matches_vuid(
                {"result": "fail", "realdeviceid": "VQ1234567ABCD"}, "VQ1234567ABCD"
            )
        )

        class _FakeClient:
            def __init__(self, body: str) -> None:
                self._body = body

            def get_status(self, _session):
                return types.SimpleNamespace(raw=parse_vars(self._body))

            def request(self, _session, path: str, _params, expect: str = "result="):
                if path == "get_params.cgi":
                    return parse_vars('result= 0;\r\nvar result="ok";\r\n')
                raise AssertionError(f"unexpected {path}")

        res = cf_mod._read_status_and_webpwd(
            _FakeClient(self._BW4_STATUS_BODY), types.SimpleNamespace(), "VQ1234567ABCD"
        )
        self.assertIsNotNone(res)
        assert res is not None
        status_vars, live_vuid, detected_rtsp = res
        self.assertEqual(status_vars["result"], "ok")
        self.assertEqual(live_vuid, "VQ1234567ABCD")
        self.assertEqual(detected_rtsp, "")

        for bad_body in (
            'result=-1;\r\nvar realdeviceid="VQ1234567ABCD";\r\n',
            'var result="fail";\r\nvar realdeviceid="VQ1234567ABCD";\r\n',
            'var realdeviceid="VQ1234567ABCD";\r\n',
        ):
            self.assertIsNone(
                cf_mod._read_status_and_webpwd(
                    _FakeClient(bad_body), types.SimpleNamespace(), "VQ1234567ABCD"
                )
            )

    async def test_single_bw4_pppp_first_skips_hlp2p_and_rtsp_unlock(self) -> None:
        from okam.session import parse_vars

        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "192.0.2.77"
        flow._ppp_keys["192.0.2.77"] = "vstarcam2018"

        cams = [
            CloudCameraRecord(
                "VQ1234567ABCD",
                "Battery Cam",
                "stale_derived",
                "u77",
                "tok-77",
                p2p_key="vstarcam2018",
                password_candidates=("stale_derived", "live_item_pwd"),
            )
        ]
        events: list[str] = []
        opened_keys: list[str] = []

        class _FakeBw4Session:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                self.p2p_key = creds.p2p_key
                opened_keys.append(creds.p2p_key)

            def __enter__(self):
                events.append(f"open:{self.creds.owner_password or 'unauth'}")
                return self

            def __exit__(self, *exc) -> None:
                return None

            def authenticate_eye4(self, creds) -> None:
                events.append(f"eye4_auth:{creds.owner_password}")

        class _FakeBw4Client:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                events.append(f"get_status:{self.creds.owner_password}")
                if self.creds.owner_password != "live_item_pwd":
                    raise cf_mod.OkamError("camera rejected request (result=-1)")
                return types.SimpleNamespace(
                    raw=parse_vars(TestBw4AccountMatchingFixes._BW4_STATUS_BODY)
                )

            def request(self, _session, path: str, _params, expect: str = "result="):
                events.append(f"req:{path}")
                return parse_vars('result= 0;\r\nvar result="ok";\r\n')

            def enable_rtsp_onvif(self, _session, rtsp_password: str = "888888"):
                events.append("enable_rtsp_onvif")

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(
                cf_mod,
                "probe_hlp2p",
                side_effect=AssertionError("probe_hlp2p must not run before PPPP"),
            ),
            patch.object(cf_mod, "OkamSession", _FakeBw4Session),
            patch.object(cf_mod, "OkamClient", _FakeBw4Client),
        ):
            res = await flow.async_step_keep_app_cloud(
                {
                    "cloud_account": "user@example.com",
                    "cloud_password": "pw",
                }
            )

        self.assertEqual(res["step_id"], "local_motion")
        self.assertEqual(flow._new_creds.owner_password, "live_item_pwd")
        self.assertEqual(flow._new_creds.p2p_key, "vstarcam2018")
        self.assertEqual(opened_keys, ["vstarcam2018"])
        self.assertEqual(
            events,
            [
                "open:unauth",
                "get_status:stale_derived",
                "get_status:live_item_pwd",
                "eye4_auth:live_item_pwd",
                "req:get_params.cgi",
            ],
        )

    async def test_single_result_minus_2_falls_back_to_dedicated_session(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "192.0.2.78"
        flow._ppp_keys["192.0.2.78"] = "vstarcam2019"

        cams = [CloudCameraRecord("UID-78", "Mains", "pw-78", "u78", "tok-78")]
        events: list[str] = []

        class _FakeMainsSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                self.p2p_key = creds.p2p_key

            def __enter__(self):
                events.append(f"open:{self.creds.owner_password or 'unauth'}")
                if self.creds.login_token and self.creds.user_id:
                    events.append("eye4_auth:enter")
                return self

            def __exit__(self, *exc) -> None:
                return None

        class _FakeMainsClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, session):
                if not session.creds.login_token:
                    events.append("get_status:unauth:-2")
                    raise cf_mod.OkamError(
                        "camera rejected request (result=-2; login_token required)"
                    )
                events.append("get_status:dedicated:ok")
                return types.SimpleNamespace(
                    raw={
                        "result": "0",
                        "realdeviceid": "V-78",
                        "ExUserSwitch": "1",
                    }
                )

            def request(self, _session, path: str, _params, expect: str = "result="):
                return {"result": "0", "WebPwd": "existing_rtsp"}

            def enable_rtsp_onvif(self, _session, rtsp_password: str = "888888"):
                events.append("enable_rtsp_onvif")

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", _FakeMainsSession),
            patch.object(cf_mod, "OkamClient", _FakeMainsClient),
        ):
            res = await flow.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )

        self.assertEqual(res["step_id"], "local_motion")
        self.assertEqual(flow._rtsp_password, "existing_rtsp")
        self.assertEqual(
            events,
            [
                "open:unauth",
                "get_status:unauth:-2",
                "open:pw-78",
                "eye4_auth:enter",
                "get_status:dedicated:ok",
            ],
        )

    async def test_bulk_bw4_skips_hlp2p_probe_seeds_key_and_saves_winning_password(
        self,
    ) -> None:
        from okam.session import parse_vars

        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord(
                "VQ1234567ABCD",
                "Battery Bulk",
                "wrong_derived",
                "u1",
                "tok-1",
                p2p_key="vstarcam2018",
                password_candidates=("wrong_derived", "live_pwd"),
            )
        ]
        status_calls: list[str] = []
        opened_keys: list[str] = []
        enable_calls: list[str] = []
        progress_updates: list[tuple[int, int]] = []

        class _FakeBulkBw4Session:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                self.p2p_key = creds.p2p_key
                opened_keys.append(creds.p2p_key)

            def __enter__(self):
                return self

            def __exit__(self, *exc) -> None:
                return None

            def authenticate_eye4(self, _creds) -> None:
                return None

        class _FakeBulkBw4Client:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                status_calls.append(self.creds.owner_password)
                if self.creds.owner_password != "live_pwd":
                    raise cf_mod.OkamError("camera rejected request (result=-1)")
                return types.SimpleNamespace(
                    raw=parse_vars(TestBw4AccountMatchingFixes._BW4_STATUS_BODY)
                )

            def request(self, _session, _path: str, _params, expect: str = "result="):
                return parse_vars('result= 0;\r\nvar result="ok";\r\n')

            def enable_rtsp_onvif(self, _session, rtsp_password: str = "888888"):
                enable_calls.append(rtsp_password)

        with (
            patch.object(
                cf_mod,
                "_safe_probe_hlp2p",
                side_effect=AssertionError("must skip HLP2P when ppp_keys latched"),
            ),
            patch.object(cf_mod, "OkamSession", _FakeBulkBw4Session),
            patch.object(cf_mod, "OkamClient", _FakeBulkBw4Client),
        ):
            matched, unmatched_cloud, unmatched_hosts, _ = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["192.0.2.88"],
                    {},
                    cams,
                    progress_cb=lambda done, total: progress_updates.append(
                        (done, total)
                    ),
                    ppp_keys={"192.0.2.88": "vstarcam2018"},
                )
            )

        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0].owner_password, "live_pwd")
        self.assertEqual(matched[0].p2p_key, "vstarcam2018")
        self.assertEqual(unmatched_cloud, [])
        self.assertEqual(unmatched_hosts, [])
        self.assertEqual(status_calls, ["wrong_derived", "live_pwd"])
        self.assertEqual(opened_keys, ["vstarcam2018"])
        self.assertEqual(progress_updates[0], (0, 1))
        self.assertEqual(progress_updates[-1], (1, 1))

        # Apply phase skips enable_rtsp_onvif when support_Plaintext_Pwd == 0
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._cloud_targets = matched
        flow._cloud_motion_alerts = "o_kam_app"
        flow._cloud_sleep_fn = _no_sleep_coro
        flow._ppp_keys = {"192.0.2.88": "vstarcam2018"}
        with (
            patch.object(cf_mod, "OkamSession", _FakeBulkBw4Session),
            patch.object(cf_mod, "OkamClient", _FakeBulkBw4Client),
        ):
            await flow._async_run_cloud_import()
        self.assertEqual(enable_calls, [])
        self.assertEqual(len(flow._cloud_results), 1)
        self.assertEqual(flow._cloud_results[0].status, cf_mod.STATUS_ADDED)

        # When host ppp_key is empty, _try_pppp_candidates seeds from candidate p2p_key
        opened_keys.clear()
        with (
            patch.object(cf_mod, "_safe_probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", _FakeBulkBw4Session),
            patch.object(cf_mod, "OkamClient", _FakeBulkBw4Client),
        ):
            matched2, _, _, _ = await cf_mod._async_match_cloud_cameras(
                hass, ["192.0.2.89"], {}, cams, ppp_keys={}
            )
        self.assertEqual(len(matched2), 1)
        self.assertEqual(opened_keys, ["vstarcam2018"])

    async def test_bulk_stale_ppp_key_falls_back_to_hlp2p_in_pass2(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord(
                "VPTN-000123",
                "Reused IP HLP2P",
                "wrong_first",
                "u1",
                "tok-1",
                transport_uid="VPTN-000123",
                password_candidates=("wrong_first", "live_hlp2p_pwd"),
            )
        ]
        probe_calls: list[str] = []
        status_attempts: list[tuple[str, str]] = []

        class _FakeReusedSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                self.p2p_key = creds.p2p_key

            def __enter__(self):
                if not self.creds.transport_uid:
                    raise cf_mod.OkamError(
                        f"no discovery response from {self.creds.host}"
                    )
                return self

            def __exit__(self, *exc) -> None:
                return None

        class _FakeReusedClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                status_attempts.append(
                    (self.creds.transport_uid, self.creds.owner_password)
                )
                # Dedicated HLP2P candidate 1 returns result=-2; must still try candidate 2
                if self.creds.owner_password != "live_hlp2p_pwd":
                    raise cf_mod.OkamError("camera rejected request (result=-2)")
                return types.SimpleNamespace(
                    raw={"result": "0", "realdeviceid": "VPTN-000123"}
                )

            def request(self, _session, _path: str, _params, expect: str = "result="):
                return {"result": "0", "WebPwd": "rtsp-hlp"}

        def _fake_probe_hlp2p(host: str, _timeout: float = 1.5) -> str:
            probe_calls.append(host)
            return "VPTN-000123"

        with (
            patch.object(cf_mod, "_safe_probe_hlp2p", side_effect=_fake_probe_hlp2p),
            patch.object(cf_mod, "OkamSession", _FakeReusedSession),
            patch.object(cf_mod, "OkamClient", _FakeReusedClient),
        ):
            matched, unmatched_cloud, unmatched_hosts, updated_uids = (
                await cf_mod._async_match_cloud_cameras(
                    hass,
                    ["192.0.2.90"],
                    {},
                    cams,
                    ppp_keys={"192.0.2.90": "vstarcam2018"},
                )
            )

        self.assertEqual(probe_calls, ["192.0.2.90"])
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0].transport_uid, "VPTN-000123")
        self.assertEqual(matched[0].owner_password, "live_hlp2p_pwd")
        self.assertEqual(updated_uids.get("192.0.2.90"), "VPTN-000123")
        self.assertEqual(unmatched_cloud, [])
        self.assertEqual(unmatched_hosts, [])
        self.assertEqual(
            status_attempts,
            [("VPTN-000123", "wrong_first"), ("VPTN-000123", "live_hlp2p_pwd")],
        )

    async def test_single_mid_session_drop_retries_and_syncs_reused_ip_key(self) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "192.0.2.91"
        # Stale key before DHCP IP reuse; actual camera now answers on DEFAULT_P2P_KEY
        flow._ppp_keys["192.0.2.91"] = "vstarcam2018"

        cams = [
            CloudCameraRecord(
                "UID-91",
                "Reused PPPP",
                "pw-1",
                "u91",
                "tok-91",
                password_candidates=("pw-1", "pw-2"),
            )
        ]
        events: list[str] = []
        dropped = {"done": False}

        class _FakeDropSingleSession:
            def __init__(self, creds, config=None) -> None:
                self.creds = creds
                # Camera actually answers on default vstarcam2019 after fallback
                self.p2p_key = "vstarcam2019"

            def __enter__(self):
                events.append("open")
                return self

            def __exit__(self, *exc) -> None:
                events.append("close")

            def authenticate_eye4(self, _creds=None) -> None:
                return None

        class _FakeDropSingleClient:
            def __init__(self, creds) -> None:
                self.creds = creds

            def get_status(self, _session):
                events.append(f"status:{self.creds.owner_password}")
                if self.creds.owner_password == "pw-1":
                    raise cf_mod.OkamError("camera rejected request (result=-1)")
                if self.creds.owner_password == "pw-2" and not dropped["done"]:
                    dropped["done"] = True
                    raise cf_mod.OkamError("no response frames received")
                return types.SimpleNamespace(
                    raw={
                        "result": "0",
                        "realdeviceid": "V-91",
                        "ExUserSwitch": "1",
                    }
                )

            def request(self, _session, _path: str, _params, expect: str = "result="):
                return {"result": "0", "WebPwd": "rtsp-91"}

        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", _FakeDropSingleSession),
            patch.object(cf_mod, "OkamClient", _FakeDropSingleClient),
        ):
            res = await flow.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )

        self.assertEqual(res["step_id"], "local_motion")
        self.assertEqual(flow._new_creds.owner_password, "pw-2")
        self.assertEqual(flow._new_creds.p2p_key, "vstarcam2019")
        self.assertEqual(flow._ppp_keys["192.0.2.91"], "vstarcam2019")
        # Finish entry data must not persist the stale vstarcam2018 key
        self.assertNotIn("p2p_key", flow._entry_data)
        self.assertEqual(
            events,
            ["open", "status:pw-1", "status:pw-2", "close", "open", "status:pw-2", "close"],
        )


class TestSafetyFixes(unittest.IsolatedAsyncioTestCase):
    async def test_single_empty_status_ids_never_enable_streaming(self):
        _, cf = _load_modules()
        flow = cf.OkamConfigFlow()
        flow.hass, created, _ = _make_fake_hass(cf)
        flow.context = {}
        host = flow._selected_host = "192.0.2.29"
        session, client, calls = _make_fake_camera_io({
            host: {"vuid": "", "accept_pwd": "pw", "accept_tuid": "",
                   "ex_user_switch": "0", "web_pwd": ""}
        }, error_cls=cf.OkamError)
        cam = CloudCameraRecord("DEV-A", "A", "pw", "1", "tok")
        with (
            patch.object(cf, "OkamSession", session),
            patch.object(cf, "OkamClient", client),
            patch.object(cf, "probe_hlp2p", return_value=""),
            patch.object(cf, "fetch_cloud_cameras", return_value=[cam]),
        ):
            result = await flow.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "pw"}
            )
        self.assertEqual(result["errors"]["base"], "identity_unavailable")
        self.assertFalse(created)
        self.assertIsNone(flow._new_creds)
        self.assertFalse(any(c[1] == "enable_rtsp_onvif" for c in calls))

    async def test_manual_switch_through_picker_and_direct_probe(self):
        host, fp = "192.0.2.42", "ab" * 16
        for mode in ("interactive", "cancel", "conflict"):
            _, cf = _load_modules()
            entry = _FakeEntry("original", "Old", {
                "host": host, "vuid": "camera", "ppp_fingerprint": fp, "owner_password": "old",
                "event_token": "t" * 32, "detection_baseline": {"motion_armed": 1},
                "detection_restore_pending": True,
            }, unique_id="camera")
            hass, stored, _ = _make_fake_hass(cf, [entry])
            hass.config_entries.async_reload = AsyncMock()
            hass.config_entries.async_update_entry = lambda e, **kw: vars(e).update(kw)
            flow = cf.OkamConfigFlow()
            flow.hass = hass
            flow.context = {}
            with patch.object(cf, "_async_discover_merged_with_details", return_value=(
                [host], {}, {host: fp}, {}
            )):
                await flow.async_step_user()
            self.assertNotIn(host, flow._ppp_fingerprints)
            self.assertEqual((await flow.async_step_user({"host": "__manual__"}))["step_id"], "manual")
            session = MagicMock(ppp_fingerprint=fp if mode != "conflict" else "c" * 32)
            session.__enter__.return_value = session
            session.request.return_value = 'result=0;realdeviceid="camera";'
            with patch.object(cf, "OkamSession", return_value=session):
                form = await flow.async_step_manual({"host": host})
            self.assertEqual(form["step_id"], "adopt_unbound")
            started, release = threading.Event(), threading.Event()

            def rotate(*args):
                self.assertEqual(args[8].fingerprint, fp)
                self.assertEqual(args[8].device_ids, ("camera",))
                started.set()
                release.wait(2)
                return cf.okam_adopt.AdoptionResult(cf.Credentials(host, "fresh", "1", vuid="camera"))

            hass.async_add_executor_job = asyncio.to_thread
            with patch.object(cf.okam_adopt, "adopt", side_effect=rotate) as adopt:
                task = asyncio.create_task(flow.async_step_adopt_unbound({"name": "Hall"}))
                if mode == "conflict":
                    self.assertEqual((await task)["reason"], "camera_identity_conflict")
                    adopt.assert_not_called()
                    self.assertEqual(entry.data["owner_password"], "old")
                    continue
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                if mode == "cancel":
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                release.set()
                if mode == "interactive":
                    self.assertEqual((await task)["reason"], "reconfigured")
                await asyncio.gather(*cf._IN_FLIGHT_ADOPTIONS)
            self.assertEqual(stored, [entry])
            self.assertEqual(entry.data["owner_password"], "fresh")
            self.assertEqual(entry.data["ppp_fingerprint"], fp)
            self.assertEqual(entry.data["event_token"], "t" * 32)
            self.assertTrue(entry.data["detection_restore_pending"])
            self.assertEqual(entry.data["detection_baseline"], {"motion_armed": 1})

    async def test_manual_id_must_match_live_camera_before_entry_lookup(self):
        _, cf = _load_modules()
        entries = [_FakeEntry(k, k, {"host": host, "vuid": k}, unique_id=k)
                   for k, host in (("A", "192.0.2.1"), ("B", "192.0.2.2"))]
        flow = cf.OkamConfigFlow()
        flow.hass, _, _ = _make_fake_hass(cf, entries)
        flow._selected_host = "192.0.2.2"
        flow.async_set_unique_id = AsyncMock()
        for response, error in (('result=0;deviceid="B";', "identity_mismatch"),
                                ("result=0;", "identity_unavailable")):
            with patch.object(cf, "OkamSession") as session:
                session.return_value.__enter__.return_value.request.return_value = response
                result = await flow.async_step_have_creds({
                    "name": "Hall", "user_id": "1", "owner_password": "example", "vuid": "A",
                })
            self.assertEqual(result["errors"]["base"], error)
            flow.async_set_unique_id.assert_not_called()
            self.assertIsNone(flow._new_creds)

    async def test_interactive_identity_and_reactivation(self):
        from okam.session import Credentials

        _, cf = _load_modules()
        host = "192.0.2.19"
        fp = "a" * 32
        entry = _FakeEntry("existing", "Old", {
            "host": host, "ppp_fingerprint": fp, "transport_uid": "unexpected",
        }, unique_id="ppp:" + fp, options={"login_token": "stale"})
        entry.disabled_by = "user"
        hass, _, _ = _make_fake_hass(cf, entries=[entry])
        flow = cf.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._ppp_fingerprints[host] = fp
        flow._new_creds = Credentials(host, "pw", "1", login_token="fresh")
        flow._camera_name = "Hall"
        flow._adopted_unbound = True
        for key in ("transport_uid", "vuid"):
            entry.data[key] = "unexpected"
            self.assertEqual((await flow.async_step_finish())["reason"], "camera_identity_conflict")
            del entry.data[key]

        def update(target, **values):
            self.assertEqual(target.disabled_by, "user")
            vars(target).update(values)

        async def enable(entry_id, disabled_by):
            self.assertEqual(entry.data["login_token"], "fresh")
            self.assertNotIn("login_token", entry.options)
            entry.disabled_by = disabled_by

        hass.config_entries.async_update_entry = update
        hass.config_entries.async_set_disabled_by = enable
        self.assertEqual((await flow.async_step_finish())["reason"], "reconfigured")
        self.assertIsNone(entry.disabled_by)

    async def test_adopt_unbound_cancel_after_rotation_persists_once(self):
        await self._cancel_and_save("create")

    async def test_partial_creation_disables_only_returned_id(self):
        await self._cancel_and_save("partial_create")

    async def test_finish_failure_recovers_rotation(self):
        await self._cancel_and_save("finish_error")

    async def test_update_exceptions_and_identity_change(self):
        _, cf = _load_modules()
        for mode in ("retry", "twice", "identity"):
            original = _FakeEntry("original", "Old", {})
            other = _FakeEntry("other", "Other", {})
            hass, _, _ = _make_fake_hass(cf, entries=[original, other])
            calls = []

            def update(entry, **values):
                self.assertIs(entry, original)
                calls.append(entry)
                if mode == "identity":
                    entry.data["vuid"] = "changed"
                if mode != "retry" or len(calls) == 1:
                    raise OSError("secret")
                vars(entry).update(values)

            async def disable(entry_id, value):
                self.assertEqual(entry_id, "original")
                original.disabled_by = value

            async def reload(entry_id):
                self.assertEqual(entry_id, "original")

            hass.config_entries.async_update_entry = update
            hass.config_entries.async_set_disabled_by = disable
            hass.config_entries.async_reload = reload
            save = cf._save_credentials(
                hass, original, lambda: other if original.data.get("vuid") else original,
                "New", {"login_token": "fresh"}, {},
            )
            if mode == "retry":
                await save
                self.assertEqual(original.data["login_token"], "fresh")
            else:
                with self.assertLogs(cf._LOGGER, "WARNING") as logs, self.assertRaisesRegex(
                    RuntimeError, "Check entry storage"
                ):
                    await save
                self.assertIn("confirmed disabled", str(logs.output))
                self.assertNotIn("secret", str(logs.output))
            self.assertEqual(len(calls), 1 if mode == "identity" else 2)
            self.assertEqual(other.data, {})

    async def test_detached_duplicate_race_updates_real_entry(self):
        await self._cancel_and_save("duplicate")

    async def test_detached_failed_save_retries_and_logs_safely(self):
        await self._cancel_and_save("failed")

    async def test_detached_recovery_identity_and_persistence(self):
        for outcome in ("transport", "fingerprint", "unique", "multiple", "legacy",
                        "stale", "unreadable", "disabled", "repair"):
            with self.subTest(outcome=outcome):
                await self._cancel_and_save(outcome)

    async def _cancel_and_save(self, outcome):
        from okam.adopt import AdoptionResult
        from okam.session import Credentials

        _, cf_mod = _load_modules()
        hass, created, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "198.51.100.44"
        flow._hlp2p_uids["198.51.100.44"] = "VPTN-44"

        init = hass.config_entries.flow.async_init
        attempts = []
        events = []
        if outcome == "fingerprint":
            flow._hlp2p_uids.clear()
            flow._ppp_fingerprints[flow._selected_host] = "a" * 32
        if outcome in ("transport", "fingerprint", "unique", "multiple", "legacy", "stale", "disabled", "repair"):
            data = {"host": flow._selected_host, "vuid": "VUID-44"}
            unique = "VUID-44"
            if outcome == "transport":
                data["transport_uid"] = "VPTN-45"
            if outcome == "fingerprint":
                data["ppp_fingerprint"] = "b" * 32
            if outcome == "unique":
                unique = "VUID-45"
            if outcome == "legacy":
                del data["vuid"]
                unique = flow._selected_host
            for idx in range(2 if outcome == "multiple" else 1):
                created.append(_FakeEntry(str(idx), "Old", data,
                    options={"login_token": "stale", "rtsp_password": "old"}, unique_id=unique))
            if outcome == "disabled":
                created[0].disabled_by = "user"

        # A competing entry appears after preflight, during the rotation.
        concurrent = list(created)
        created.clear()

        async def enable(entry_id, disabled_by):
            if disabled_by:
                events.append("disable")
                created[0].disabled_by = disabled_by
                return
            events.append("enable")
            created[0].disabled_by = disabled_by
            await reload(entry_id)

        async def reload(entry_id):
            self.assertNotIn("login_token", created[0].options)
            self.assertEqual(created[0].data["login_token"], "rotated-token")
            events.append("reload")

        hass.config_entries.async_set_disabled_by = enable
        hass.config_entries.async_reload = reload

        async def race(*args, **kwargs):
            attempts.append(outcome)
            if outcome == "failed":
                return {"type": "abort", "reason": "invalid_input"}
            if outcome == "duplicate":
                created.append(_FakeEntry(
                    "race", "Old", {"host": flow._selected_host, "transport_uid": "VPTN-44"},
                    options={"login_token": "stale"}, unique_id="VPTN-44",
                ))
            result = await init(*args, **kwargs)
            if outcome == "partial_create":
                result["result"] = created[0]
                created[0].data = {"host": "192.0.2.20", "vuid": "different"}
                created[0].unique_id = "different"
                created.append(_FakeEntry("other", "Other", {"host": flow._selected_host}))
            if outcome == "unreadable":
                created[0].options["login_token"] = "stale"
            return result

        def update(entry, *, title, data, options):
            events.append("update")
            entry.title, entry.data = title, data
            if outcome != "stale" and not (outcome == "repair" and events == ["update"]):
                entry.options = options

        hass.config_entries.flow.async_init = race
        hass.config_entries.async_update_entry = update
        rotated_event = threading.Event()
        release_event = threading.Event()
        rotated_creds = Credentials(
            host="198.51.100.44",
            owner_password="rotated-owner-password",
            user_id="444555666",
            login_token="rotated-token",
            device_password="888888",
            vuid="VUID-44",
            transport_uid="" if outcome == "fingerprint" else "VPTN-44",
        )

        def _slow_adopt(*_args, **_kwargs):
            rotated_event.set()
            release_event.wait(timeout=2.0)
            return AdoptionResult(credentials=rotated_creds, rtsp_unlocked=True)

        async def _threaded_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        hass.async_add_executor_job = _threaded_exec

        with (
            patch.object(cf_mod.okam_adopt, "adopt", side_effect=_slow_adopt),
            patch.object(cf_mod._LOGGER, "error") as error,
        ):
            task = asyncio.create_task(
                flow.async_step_adopt_unbound(
                    {"name": "Driveway", "rtsp_password": "rtsp-44"}
                )
            )
            self.assertTrue(await asyncio.to_thread(rotated_event.wait, 2))
            created.extend(concurrent)
            if outcome == "finish_error":
                with patch.object(flow, "async_step_finish", side_effect=RuntimeError("finish")):
                    release_event.set()
                    with self.assertRaisesRegex(RuntimeError, "finish"):
                        await task
            else:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                release_event.set()
            while cf_mod._IN_FLIGHT_ADOPTIONS:
                await asyncio.sleep(0)
                await asyncio.gather(*list(cf_mod._IN_FLIGHT_ADOPTIONS))

        if outcome == "partial_create":
            error.assert_called_once()
            self.assertEqual(events, ["disable"])
            self.assertEqual(created[1].data, {"host": flow._selected_host})
            return
        if outcome in ("transport", "fingerprint", "unique", "multiple", "stale"):
            error.assert_called_once()
            self.assertNotIn("rotated-token", str(error.call_args))
            self.assertEqual(events, ["update", "update", "disable"] if outcome == "stale" else [])
            self.assertEqual(attempts, [outcome] if outcome == "unreadable" else [])
            return
        if outcome == "repair":
            self.assertEqual(events, ["update", "update", "reload"])
        if outcome == "disabled":
            self.assertEqual(events, ["update", "enable", "reload"])
        if outcome == "failed":
            self.assertEqual(len(attempts), 2)
            self.assertEqual(created, [])
            error.assert_called_once()
            self.assertIn("Check the camera entry", str(error.call_args))
            self.assertNotIn("rotated-token", str(error.call_args))
            self.assertNotIn("rotated-owner-password", str(error.call_args))
            return
        error.assert_not_called()
        self.assertEqual(len(created), 1)
        self.assertEqual(attempts, [] if outcome in ("legacy", "disabled", "repair") else [outcome])
        self.assertEqual(created[0].data["owner_password"], "rotated-owner-password")
        self.assertEqual(created[0].data["login_token"], "rotated-token")
        self.assertEqual(created[0].data["vuid"], "VUID-44")
        self.assertEqual(created[0].options, {"local_detection": True})

    async def test_adopt_unbound_cancel_updates_existing_entry_once(self) -> None:
        from okam.adopt import AdoptionResult
        from okam.session import Credentials

        _, cf_mod = _load_modules()
        existing = _FakeEntry(
            "e-45",
            "Driveway",
            {"host": "198.51.100.45", "user_id": ""},
            options={"rtsp_password": "stale", "login_token": "old-tok"},
            unique_id="VUID-45",
        )
        hass, created, _ = _make_fake_hass(cf_mod, entries=[existing])
        updated: list[dict] = []
        reloaded: list[str] = []

        def _update_entry(entry, *, title=None, data=None, options=None):
            entry.data = dict(data)
            entry.options = dict(options)
            updated.append({"title": title, "data": dict(data), "options": dict(options)})

        async def _reload(entry_id: str):
            reloaded.append(entry_id)

        hass.config_entries.async_update_entry = _update_entry
        hass.config_entries.async_reload = _reload

        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = flow._manual_host = "198.51.100.45"
        flow._observations[flow._selected_host] = cf_mod.okam_adopt.AdoptionIdentity(
            flow._selected_host, device_ids=("VUID-45",)
        )

        rotated_event = threading.Event()
        release_event = threading.Event()
        rotated_creds = Credentials(
            host="198.51.100.45",
            owner_password="new-owner-45",
            user_id="454545454",
            login_token="new-token-45",
            device_password="888888",
            vuid="VUID-45",
        )

        def _slow_adopt(*_args, **_kwargs):
            rotated_event.set()
            release_event.wait(timeout=2.0)
            return AdoptionResult(credentials=rotated_creds, rtsp_unlocked=True)

        async def _threaded_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        hass.async_add_executor_job = _threaded_exec

        with patch.object(cf_mod.okam_adopt, "adopt", side_effect=_slow_adopt):
            task = asyncio.create_task(
                flow.async_step_adopt_unbound(
                    {"name": "Gate 45", "rtsp_password": "rtsp-45"}
                )
            )
            self.assertTrue(await asyncio.to_thread(rotated_event.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            release_event.set()
            while cf_mod._IN_FLIGHT_ADOPTIONS:
                await asyncio.gather(*list(cf_mod._IN_FLIGHT_ADOPTIONS))

        # `created` is the backing store that already contained `existing`.
        self.assertEqual(len(created), 1)
        self.assertIs(created[0], existing)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["data"]["owner_password"], "new-owner-45")
        self.assertEqual(updated[0]["options"], {"local_detection": True})
        self.assertEqual(reloaded, ["e-45"])

    async def test_adopt_unbound_finish_ignores_in_progress_unique_id(self) -> None:
        from okam.session import Credentials

        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._adopted_unbound = True
        flow._camera_name = "Side Door"
        flow._rtsp_password = "pw"
        flow._new_creds = Credentials(
            host="198.51.100.46",
            owner_password="rot-46",
            user_id="123123123",
            login_token="tok-46",
            vuid="VUID-46",
        )
        seen_raise_on_progress: list[bool] = []

        async def _check_unique_id(uid: str, *, raise_on_progress: bool = True):
            seen_raise_on_progress.append(raise_on_progress)
            if raise_on_progress:
                raise RuntimeError("already_in_progress")
            flow._unique_id = uid
            return None

        flow.async_set_unique_id = _check_unique_id
        res = await flow.async_step_finish()
        self.assertEqual(seen_raise_on_progress, [False])
        self.assertEqual(res["type"], "create_entry")
        self.assertEqual(res["data"]["owner_password"], "rot-46")

    async def test_cloud_identity_conflict_skips_wrong_record_and_blocks_enable(
        self,
    ) -> None:
        _, cf_mod = _load_modules()
        hass, _, _ = _make_fake_hass(cf_mod)
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._selected_host = "198.51.100.55"

        # Two records share the same password; host reports realdeviceid DEV-B.
        cams = [
            CloudCameraRecord("DEV-A", "Cam A", "shared-pw", "u1", "tok-a"),
            CloudCameraRecord("DEV-B", "Cam B", "shared-pw", "u1", "tok-b"),
        ]
        FakeSession, FakeClient, calls = _make_fake_camera_io(
            {
                "198.51.100.55": {
                    "accept_pwd": "shared-pw",
                    "accept_tuid": "",
                    "vuid": "DEV-B",
                    "ex_user_switch": "0",
                    "web_pwd": "",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=cams),
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            res = await flow.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "secret"}
            )
        self.assertEqual(res["step_id"], "local_motion")
        self.assertEqual(flow._camera_name, "Cam B")
        self.assertEqual(flow._new_creds.login_token, "tok-b")
        # enable_rtsp_onvif ran only once (on verified Cam B, never on Cam A).
        enables = [c for c in calls if c[1] == "enable_rtsp_onvif"]
        self.assertEqual(len(enables), 1)

        # Unresolved transport UID conflict: refuses to bind or enable RTSP/ONVIF.
        flow2 = cf_mod.OkamConfigFlow()
        flow2.hass = hass
        flow2.context = {}
        flow2._selected_host = "198.51.100.56"
        flow2._hlp2p_uids["198.51.100.56"] = "VPTN-222222"
        conflicting_cams = [
            CloudCameraRecord(
                "VPTN-111111-AAAAA",
                "Wrong Cam",
                "shared-pw",
                "u1",
                "tok-wrong",
                transport_uid="VPTN-111111-AAAAA",
            )
        ]
        FakeSession2, FakeClient2, calls2 = _make_fake_camera_io(
            {
                "198.51.100.56": {
                    "accept_pwd": "shared-pw",
                    "accept_tuid": "VPTN-222222",
                    "vuid": "VPTN-222222-BBBBB",
                    "ex_user_switch": "0",
                    "web_pwd": "",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "fetch_cloud_cameras", return_value=conflicting_cams),
            patch.object(cf_mod, "OkamSession", FakeSession2),
            patch.object(cf_mod, "OkamClient", FakeClient2),
        ):
            res2 = await flow2.async_step_keep_app_cloud(
                {"cloud_account": "user@example.com", "cloud_password": "secret"}
            )
        self.assertEqual(res2["type"], "form")
        self.assertEqual(res2["errors"], {"base": "cloud_camera_not_matched"})
        self.assertFalse(any(c[1] == "enable_rtsp_onvif" for c in calls2))

    async def test_mixed_ids_block_shared_auth_but_unlinked_ids_are_compatible(self):
        _, cf = _load_modules()
        hass, _, _ = _make_fake_hass(cf)
        a = CloudCameraRecord("DEV-A", "A", "pw", "u", "tok")
        b = CloudCameraRecord("DEV-B", "B", "pw", "u", "tok")
        host = "198.51.100.67"
        for secondary, accepted in (("DEV-B", False), ("UNLINKED", True)):
            session, client, calls = _make_fake_camera_io({
                host: {"vuid": "DEV-A", "deviceid": secondary, "accept_pwd": "pw",
                       "accept_tuid": ""}
            }, error_cls=cf.OkamError)
            with (
                patch.object(cf, "OkamSession", session),
                patch.object(cf, "OkamClient", client),
                patch.object(cf, "probe_hlp2p", return_value=""),
            ):
                hits, *_ = await cf._async_match_cloud_cameras(
                    hass, [host], {}, [a], account_records=[a, b]
                )
            self.assertEqual(bool(hits), accepted)
            self.assertEqual(any(c[1] == "get_params.cgi" for c in calls), accepted)
        self.assertEqual(cf._assess_cloud_match_identity(
            a, "", {"realdeviceid": "OTHER", "deviceid": "UNLINKED"}, [a, b]
        ), "compatible")

    async def test_ambiguous_empty_ids_and_transport_suffixes(self):
        _, cf = _load_modules()
        a = CloudCameraRecord("VPTN-000123-AAAAA", "A", "pw", "u", "tok")
        b = CloudCameraRecord("VPTN-000123-BBBBB", "B", "pw", "u", "tok")
        assess = cf._assess_cloud_match_identity
        self.assertEqual(assess(a, "", {}, [a, b]), "conflict")
        self.assertEqual(assess(a, "", {}, [a]), "compatible")
        self.assertEqual(assess(a, a.uid, {"deviceid": a.uid}, [a, b]), "verified")
        self.assertEqual(assess(a, a.uid, {"deviceid": b.uid}, [a, b]), "conflict")
        self.assertEqual(assess(a, a.uid, {}, [a, b]), "verified")
        self.assertEqual(assess(a, "VPTN-000123", {}, [a, b]), "conflict")
        for live, verified, accepted in (("", False, False), ("", True, True),
                                            ("UNLINKED", False, True)):
            hass, created, _ = _make_fake_hass(cf)
            flow = cf.OkamConfigFlow()
            flow.hass = hass
            flow.context = {}
            flow._cloud_sleep_fn = _no_sleep_coro
            host = "198.51.100.66"
            flow._cloud_targets = [cf._StagedCloudCamera(
                host, "A", a.uid, "pw", "u", "tok", live_vuid=live or a.uid,
                live_device_ids=(live,) if live else (), verified_transport=verified,
                transport_uid=a.uid if verified else "",
            )]
            session, client, calls = _make_fake_camera_io({
                host: {"vuid": live, "accept_pwd": "pw", "accept_tuid": a.uid if verified else "",
                       "ex_user_switch": "0", "web_pwd": ""}
            }, error_cls=cf.OkamError)
            with (
                patch.object(cf, "OkamSession", session),
                patch.object(cf, "OkamClient", client),
                patch.object(cf, "probe_hlp2p", return_value=a.uid),
            ):
                await flow._async_run_cloud_import()
            self.assertEqual(bool(created), accepted)
            self.assertEqual(any(c[1] == "enable_rtsp_onvif" for c in calls), accepted)

    async def test_bulk_cloud_identity_conflict_and_post_match_drift(self) -> None:
        _, cf_mod = _load_modules()
        hass, created, _ = _make_fake_hass(cf_mod)
        cams = [
            CloudCameraRecord("DEV-A", "Cam A", "shared-pw", "u1", "tok-a"),
            CloudCameraRecord("DEV-B", "Cam B", "shared-pw", "u1", "tok-b"),
        ]
        FakeSession, FakeClient, _ = _make_fake_camera_io(
            {
                "198.51.100.65": {
                    "accept_pwd": "shared-pw",
                    "accept_tuid": "",
                    "vuid": "DEV-B",
                    "ex_user_switch": "1",
                    "web_pwd": "wp-b",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "probe_hlp2p", return_value=""),
            patch.object(cf_mod, "OkamSession", FakeSession),
            patch.object(cf_mod, "OkamClient", FakeClient),
        ):
            matched, unmatched_cloud, unmatched_hosts, _ = (
                await cf_mod._async_match_cloud_cameras(
                    hass, ["198.51.100.65"], {}, cams
                )
            )
        self.assertEqual([m.cloud_uid for m in matched], ["DEV-B"])
        self.assertEqual(unmatched_cloud, ["Cam A"])
        self.assertEqual(unmatched_hosts, [])

        # Post-match identity drift during apply blocks enable_rtsp_onvif and save.
        flow = cf_mod.OkamConfigFlow()
        flow.hass = hass
        flow.context = {}
        flow._cloud_sleep_fn = _no_sleep_coro
        flow._cloud_targets = [
            cf_mod._StagedCloudCamera(
                host="198.51.100.66",
                nickname="Staged A",
                cloud_uid="DEV-A",
                owner_password="pw-a",
                user_id="u1",
                login_token="tok-a",
                transport_uid="",
                live_vuid="V-ORIG",
                live_device_ids=("V-ORIG", "V-SECOND"),
            )
        ]
        FakeSession2, FakeClient2, calls2 = _make_fake_camera_io(
            {
                "198.51.100.66": {
                    "accept_pwd": "pw-a",
                    "accept_tuid": "",
                    "vuid": "V-ORIG",
                    "deviceid": "V-DRIFTED",
                    "ex_user_switch": "0",
                    "web_pwd": "",
                }
            },
            error_cls=cf_mod.OkamError,
        )
        with (
            patch.object(cf_mod, "OkamSession", FakeSession2),
            patch.object(cf_mod, "OkamClient", FakeClient2),
        ):
            await flow._async_run_cloud_import()

        self.assertEqual(len(created), 0)
        self.assertEqual(len(flow._cloud_results), 1)
        self.assertEqual(flow._cloud_results[0].status, "failed")
        self.assertEqual(
            flow._cloud_results[0].reason, "camera identity changed since scan"
        )
        self.assertFalse(any(c[1] == "enable_rtsp_onvif" for c in calls2))

    async def test_bulk_setup_parallel_cancel_shields_started_items(self) -> None:
        from okam.session import Credentials

        bulk_mod, _ = _load_modules()
        _IN_FLIGHT_BULK_COMMITS = bulk_mod._IN_FLIGHT_BULK_COMMITS
        BulkCameraPayload = bulk_mod.BulkCameraPayload
        async_run_bulk_engine = bulk_mod.async_run_bulk_engine

        started_items: list[str] = []
        both_started = asyncio.Event()
        release = asyncio.Event()
        persisted: list[str] = []

        async def _prepare(host: str) -> BulkCameraPayload:
            started_items.append(host)
            if len(started_items) >= 2:
                both_started.set()
            await release.wait()
            return BulkCameraPayload(
                host=host,
                name=f"Cam {host}",
                credentials=Credentials(
                    host=host,
                    owner_password=f"rot-{host}",
                    user_id="100",
                    login_token=f"tok-{host}",
                    vuid=f"V-{host}",
                ),
            )

        async def _flow_init(_domain, *, context, data):
            persisted.append(data["host"])
            return {"type": "create_entry"}

        run_task = asyncio.create_task(
            async_run_bulk_engine(
                None,
                ["198.51.100.1", "198.51.100.2", "198.51.100.3"],
                prepare_fn=_prepare,
                host_fn=lambda h: h,
                name_fn=lambda h: h,
                stagger_seconds=0.0,
                max_concurrency=2,
                flow_init_fn=_flow_init,
            )
        )
        await both_started.wait()
        run_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run_task
        release.set()
        while _IN_FLIGHT_BULK_COMMITS:
            await asyncio.gather(*list(_IN_FLIGHT_BULK_COMMITS))

        self.assertEqual(sorted(started_items), ["198.51.100.1", "198.51.100.2"])
        self.assertEqual(sorted(persisted), ["198.51.100.1", "198.51.100.2"])


if __name__ == "__main__":
    unittest.main()
