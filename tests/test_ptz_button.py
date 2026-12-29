"""Unit tests for OkamPTZMove hedged nudge and late-arrival stop protection."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_INTEGRATION_DIR = Path(__file__).resolve().parents[1] / "custom_components" / "okam_local"


class _FakeHomeAssistantError(Exception):
    pass


def _load_button_module():
    """Import custom_components.okam_local.button with minimal HA stubs."""
    ha = types.ModuleType("homeassistant")
    ha_comp = types.ModuleType("homeassistant.components")
    ha_btn = types.ModuleType("homeassistant.components.button")
    ha_btn.ButtonDeviceClass = types.SimpleNamespace(RESTART="restart")
    ha_btn.ButtonEntity = type("ButtonEntity", (), {})

    ha_ce = types.ModuleType("homeassistant.config_entries")
    ha_ce.ConfigEntry = object

    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object

    ha_exc = types.ModuleType("homeassistant.exceptions")
    ha_exc.HomeAssistantError = _FakeHomeAssistantError

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_entity = types.ModuleType("homeassistant.helpers.entity")
    ha_entity.EntityCategory = types.SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic")

    ha_util = types.ModuleType("homeassistant.util")
    ha_dt = types.ModuleType("homeassistant.util.dt")
    ha_dt.now = MagicMock()
    ha_util.dt = ha_dt

    pkg_cc = types.ModuleType("custom_components")
    pkg_okam = types.ModuleType("custom_components.okam_local")
    pkg_okam.__path__ = [str(_INTEGRATION_DIR)]

    coord_mod = types.ModuleType("custom_components.okam_local.coordinator")
    coord_mod.OkamCoordinator = object

    entity_mod = types.ModuleType("custom_components.okam_local.entity")

    class _FakeOkamEntity:
        def __init__(self, coordinator, entry_id: str, key: str) -> None:
            self.coordinator = coordinator
            self.entry_id = entry_id
            self.key = key

    entity_mod.OkamEntity = _FakeOkamEntity

    stubs = {
        "homeassistant": ha,
        "homeassistant.components": ha_comp,
        "homeassistant.components.button": ha_btn,
        "homeassistant.config_entries": ha_ce,
        "homeassistant.core": ha_core,
        "homeassistant.exceptions": ha_exc,
        "homeassistant.helpers": ha_helpers,
        "homeassistant.helpers.entity": ha_entity,
        "homeassistant.util": ha_util,
        "homeassistant.util.dt": ha_dt,
        "custom_components": pkg_cc,
        "custom_components.okam_local": pkg_okam,
        "custom_components.okam_local.coordinator": coord_mod,
        "custom_components.okam_local.entity": entity_mod,
    }
    spec = importlib.util.spec_from_file_location(
        "custom_components.okam_local.button",
        _INTEGRATION_DIR / "button.py",
    )
    assert spec and spec.loader
    with patch.dict(sys.modules, stubs):
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod


def _make_coordinator(is_coexist: bool = False) -> MagicMock:
    coord = MagicMock()
    coord.check_motor_start.side_effect = lambda **kw: not (coord.ptz_busy or coord.ptz_stops)
    coord.ptz_busy = False
    coord.ptz_stops = set()
    coord.ptz_stuck = False
    coord.async_p2p_stop = AsyncMock()
    coord.is_coexist = is_coexist
    coord.async_onvif_move = AsyncMock(return_value=True)
    coord.async_onvif_stop = AsyncMock(return_value=True)
    coord.async_command = AsyncMock(return_value=None)
    return coord


class TestOkamPTZMove(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.btn_mod = _load_button_module()

    async def test_fast_onvif_skips_p2p_hedge(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "left")

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.05),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.01),
            patch.object(btn, "_redundant_stop", new=AsyncMock()) as stop_mock,
        ):
            await btn.async_press()

        coord.async_onvif_move.assert_awaited_once_with("left", speed=0.5)
        coord.async_command.assert_not_awaited()
        stop_mock.assert_awaited_once_with("left")
        self.assertFalse(coord.ptz_busy)

    async def test_slow_onvif_hedges_with_p2p_and_restops_late_arrival(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        release_onvif = asyncio.Event()

        async def slow_onvif(direction: str, speed: float = 0.5) -> bool:
            await release_onvif.wait()
            return True

        coord.async_onvif_move = AsyncMock(side_effect=slow_onvif)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "right")

        stop_calls: list[str] = []

        async def record_stop(direction: str) -> None:
            stop_calls.append(direction)
            if len(stop_calls) == 1:
                # Simulate the stalled ONVIF move landing right after our first stop.
                release_onvif.set()

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.02),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.01),
            patch.object(btn, "_redundant_stop", new=AsyncMock(side_effect=record_stop)),
        ):
            await btn.async_press()

        coord.async_onvif_move.assert_awaited_once_with("right", speed=0.5)
        coord.async_command.assert_awaited_once()
        # First stop after hold, second stop after the late ONVIF move lands.
        self.assertEqual(stop_calls, ["right", "right"])
        self.assertFalse(coord.ptz_busy)

    async def test_busy_guard_ignores_overlapping_press(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        coord.ptz_busy = True
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "up")

        await btn.async_press()

        coord.async_onvif_move.assert_not_awaited()
        coord.async_command.assert_not_awaited()
        self.assertTrue(coord.ptz_busy)

    async def test_coexist_mode_never_calls_p2p(self) -> None:
        coord = _make_coordinator(is_coexist=True)

        async def slightly_slow_onvif(direction: str, speed: float = 0.5) -> bool:
            await asyncio.sleep(0.03)
            return True

        coord.async_onvif_move = AsyncMock(side_effect=slightly_slow_onvif)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "down")

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.01),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.01),
            patch("asyncio.sleep", wraps=asyncio.sleep),
        ):
            await btn.async_press()

        coord.async_command.assert_not_awaited()
        self.assertGreaterEqual(coord.async_onvif_stop.await_count, 2)
        self.assertFalse(coord.ptz_busy)

    async def test_all_paths_fail_raises_and_resets_busy(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        coord.async_onvif_move = AsyncMock(side_effect=RuntimeError("onvif down"))
        coord.async_command = AsyncMock(side_effect=RuntimeError("p2p down"))
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "left")

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.01),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.01),
        ):
            with self.assertRaises(_FakeHomeAssistantError):
                await btn.async_press()

        self.assertFalse(coord.ptz_busy)

    async def test_cancel_during_onvif_hedge_wait_stops_and_restops_late_arrival(
        self,
    ) -> None:
        coord = _make_coordinator(is_coexist=False)
        started = asyncio.Event()
        release_onvif = asyncio.Event()

        async def slow_onvif(direction: str, speed: float = 0.5) -> bool:
            started.set()
            await release_onvif.wait()
            return True

        coord.async_onvif_move = AsyncMock(side_effect=slow_onvif)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "left")
        stop_calls: list[str] = []

        async def record_stop(direction: str) -> None:
            stop_calls.append(direction)
            if len(stop_calls) == 1:
                release_onvif.set()

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 1.0),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.05),
            patch.object(self.btn_mod, "PTZ_LATE_WAIT", 0.5),
            patch.object(btn, "_redundant_stop", new=AsyncMock(side_effect=record_stop)),
        ):
            press_task = asyncio.create_task(btn.async_press())
            await started.wait()
            press_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await press_task

        self.assertEqual(stop_calls, ["left", "left"])
        self.assertFalse(coord.ptz_busy)

    async def test_cancel_during_p2p_hedge_wait_stops_both_and_restops_late(
        self,
    ) -> None:
        coord = _make_coordinator(is_coexist=False)
        p2p_started = asyncio.Event()
        release_moves = asyncio.Event()

        async def slow_move(*_args, **_kwargs) -> bool:
            await release_moves.wait()
            return True

        async def slow_p2p(*_args, **_kwargs) -> None:
            p2p_started.set()
            await release_moves.wait()

        coord.async_onvif_move = AsyncMock(side_effect=slow_move)
        coord.async_command = AsyncMock(side_effect=slow_p2p)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "right")
        stop_calls: list[str] = []

        async def record_stop(direction: str) -> None:
            stop_calls.append(direction)
            if len(stop_calls) == 1:
                release_moves.set()

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.01),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.05),
            patch.object(self.btn_mod, "PTZ_LATE_WAIT", 0.5),
            patch.object(btn, "_redundant_stop", new=AsyncMock(side_effect=record_stop)),
        ):
            press_task = asyncio.create_task(btn.async_press())
            await p2p_started.wait()
            press_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await press_task

        self.assertEqual(stop_calls, ["right", "right"])
        self.assertFalse(coord.ptz_busy)

    async def test_cancel_during_hold_and_double_cancel_survives_cleanup(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        stop_started = asyncio.Event()
        allow_stop_finish = asyncio.Event()
        stop_finished = asyncio.Event()
        stop_calls: list[str] = []

        async def slow_stop(direction: str) -> None:
            stop_calls.append(direction)
            stop_started.set()
            await allow_stop_finish.wait()
            stop_finished.set()

        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "up")
        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 0.05),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 1.0),
            patch.object(btn, "_redundant_stop", new=AsyncMock(side_effect=slow_stop)),
        ):
            press_task = asyncio.create_task(btn.async_press())
            await asyncio.sleep(0.02)
            # First cancel during hold
            press_task.cancel()
            await stop_started.wait()
            # Second cancel while shielded cleanup is still running
            press_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await press_task
            self.assertTrue(coord.ptz_busy)
            allow_stop_finish.set()
            await asyncio.wait_for(stop_finished.wait(), timeout=1.0)
            if self.btn_mod._PENDING_PTZ_STOPS:
                await asyncio.gather(*list(self.btn_mod._PENDING_PTZ_STOPS))

        self.assertEqual(stop_calls, ["up"])
        self.assertFalse(coord.ptz_busy)

    async def test_stuck_late_move_past_wait_timeout_still_stops_and_cleans_up(
        self,
    ) -> None:
        coord = _make_coordinator(is_coexist=False)
        never = asyncio.Event()
        started = asyncio.Event()

        async def hung_onvif(direction: str, speed: float = 0.5) -> bool:
            started.set()
            await never.wait()
            return True

        coord.async_onvif_move = AsyncMock(side_effect=hung_onvif)
        btn = self.btn_mod.OkamPTZMove(coord, "entry1", "down")
        stop_calls: list[str] = []

        async def record_stop(direction: str) -> None:
            stop_calls.append(direction)

        with (
            patch.object(self.btn_mod, "PTZ_HEDGE_AFTER", 1.0),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0.05),
            patch.object(self.btn_mod, "PTZ_LATE_WAIT", 0.02),
            patch.object(btn, "_redundant_stop", new=AsyncMock(side_effect=record_stop)),
        ):
            press_task = asyncio.create_task(btn.async_press())
            await started.wait()
            press_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await press_task

            self.assertEqual(stop_calls, ["down", "down"])
            self.assertFalse(coord.ptz_busy)
            never.set()
            await asyncio.gather(*self.btn_mod._PENDING_PTZ_MOVES)
            await asyncio.gather(*self.btn_mod._PENDING_PTZ_STOPS)
            self.assertEqual(stop_calls, ["down"] * 3)

    async def test_delayed_executor_stop_blocks_new_move_until_drained(self):
        coord = _make_coordinator(is_coexist=True)
        btn = self.btn_mod.OkamPTZMove(coord, "entry", "up")
        release = threading.Event()
        events = []

        def stop():
            release.wait(2)
            events.append("stop")

        async def slow_stop():
            await asyncio.to_thread(stop)

        coord.async_onvif_stop.side_effect = slow_stop
        coord.async_onvif_move.side_effect = lambda *a, **kw: events.append("move")
        with (
            patch.object(self.btn_mod, "PTZ_STOP_WAIT", 0.02),
            patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0),
        ):
            await asyncio.wait_for(btn.async_press(), 0.5)
            self.assertFalse(coord.ptz_busy)
            await btn.async_press()
            self.assertEqual(events, ["move"])
            release.set()
            await asyncio.gather(*coord.ptz_stops)
            await btn.async_press()
            await asyncio.gather(*coord.ptz_stops)
            self.assertEqual(events, ["move", "stop", "stop", "move", "stop", "stop"])

    async def test_all_stops_failed_warning_redacts_exception(self):
        coord = _make_coordinator(is_coexist=True)
        coord.async_onvif_stop.side_effect = RuntimeError("secret")
        btn = self.btn_mod.OkamPTZMove(coord, "entry", "up")
        with self.assertLogs(self.btn_mod._LOGGER, "WARNING") as logs:
            await btn._redundant_stop("up")
        self.assertIn("up over ONVIF", logs.output[0])
        self.assertNotIn("secret", logs.output[0])

    async def test_executor_completion_after_cancel_and_during_new_nudge(self):
        for overlap in (False, True):
            coord = _make_coordinator(is_coexist=True)
            btn = self.btn_mod.OkamPTZMove(coord, "entry", "up")
            events = []
            started = threading.Event()
            release = threading.Event()
            newer_started = asyncio.Event()
            newer_release = asyncio.Event()

            def worker():
                started.set()
                release.wait(3)
                events.append("landed")

            async def move(*args, **kwargs):
                if started.is_set():
                    newer_started.set()
                    await newer_release.wait()
                else:
                    await asyncio.to_thread(worker)

            coord.async_onvif_move = move
            btn._redundant_stop = AsyncMock(side_effect=lambda _: events.append("stop"))
            with (
                patch.object(self.btn_mod, "PTZ_LATE_WAIT", 0.01),
                patch.object(self.btn_mod, "PTZ_NUDGE_HOLD", 0),
            ):
                press = asyncio.create_task(btn.async_press())
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                press.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await press
                pending = list(self.btn_mod._PENDING_PTZ_MOVES)
                self.assertEqual(len(pending), 1)
                if overlap:
                    newer = asyncio.create_task(btn.async_press())
                    await asyncio.wait_for(newer_started.wait(), 1)
                release.set()
                await asyncio.gather(*pending)
                await asyncio.gather(*self.btn_mod._PENDING_PTZ_STOPS)
                if overlap:
                    self.assertEqual(events[-1], "landed")
                    newer_release.set()
                    await newer
                self.assertEqual(events, ["stop", "stop", "landed", "stop"])


class TestOkamResetImageSettings(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.btn_mod = _load_button_module()

    async def test_owner_only_and_coexist_absent(self) -> None:
        added_owner = []
        coord = _make_coordinator(is_coexist=False)
        coord.data = types.SimpleNamespace(status={"haveMotor": "0"}, camera_params={})
        entry = types.SimpleNamespace(entry_id="entry1", runtime_data=coord)
        await self.btn_mod.async_setup_entry(None, entry, added_owner.extend)
        by_key = {b.key: b for b in added_owner}
        self.assertIn("reset_image_settings", by_key)
        btn = by_key["reset_image_settings"]
        self.assertEqual(btn._attr_name, "Reset image settings")
        self.assertEqual(btn._attr_icon, "mdi:restore")
        self.assertEqual(btn._attr_entity_category, "config")
        self.assertFalse(btn._attr_entity_registry_enabled_default)
        self.assertFalse(self.btn_mod.OkamResetImageSettings._attr_entity_registry_enabled_default)
        self.assertFalse(self.btn_mod.OkamPresetSet._attr_entity_registry_enabled_default)
        self.assertTrue(getattr(self.btn_mod.OkamPreset, "_attr_entity_registry_enabled_default", True))
        self.assertTrue(getattr(self.btn_mod.OkamCenter, "_attr_entity_registry_enabled_default", True))

        added_coexist = []
        coord_cx = _make_coordinator(is_coexist=True)
        coord_cx.data = types.SimpleNamespace(status={"haveMotor": "1"}, camera_params={})
        entry_cx = types.SimpleNamespace(entry_id="entry2", runtime_data=coord_cx)
        await self.btn_mod.async_setup_entry(None, entry_cx, added_coexist.extend)
        self.assertNotIn("reset_image_settings", {b.key for b in added_coexist})

    async def test_press_calls_reset_and_sets_optimistic_defaults(self) -> None:
        coord = _make_coordinator(is_coexist=False)
        coord.data = types.SimpleNamespace(
            status={},
            camera_params={"vbright": "200", "vcontrast": "90", "vsaturation": "175"},
        )
        coord.async_request_heavy_refresh = AsyncMock()
        btn = self.btn_mod.OkamResetImageSettings(coord, "entry1", "reset_image_settings")
        written = []
        btn.async_write_ha_state = lambda: written.append(True)

        await btn.async_press()

        coord.async_command.assert_awaited_once()
        client = MagicMock()
        sess = MagicMock()
        coord.async_command.call_args.args[0](client, sess)
        client.reset_image_settings.assert_called_once_with(sess)
        self.assertEqual(coord.data.camera_params["vbright"], "128")
        self.assertEqual(coord.data.camera_params["vcontrast"], "128")
        self.assertEqual(coord.data.camera_params["vsaturation"], "128")
        self.assertEqual(len(written), 1)
        coord.async_update_listeners.assert_called_once()
        coord.async_request_heavy_refresh.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
