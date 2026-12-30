"""Offline Core smoke test.

Run explicitly in a Home Assistant Core test environment (Python 3.13 with
pytest-homeassistant-custom-component installed; PyTurboJPEG is optional):

    python -m pytest -o asyncio_mode=auto tests/core_smoke.py
"""

import asyncio
import importlib.util
import sys
import types
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.json import json_bytes
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import okam_local as integration
from custom_components.okam_local.config_flow import OkamConfigFlow, QrPairingSession
from custom_components.okam_local.okam.adopt import AdoptionIdentity


class _FakeRespCM:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def read(self) -> bytes:
        return self._body


def _import_real_ha_camera_and_stream():
    """Import real HA camera and stream modules without persisting a turbojpeg stub."""
    need_stub = importlib.util.find_spec("turbojpeg") is None and "turbojpeg" not in sys.modules
    if need_stub:
        fake_tj = types.ModuleType("turbojpeg")
        fake_tj.TurboJPEG = lambda: MagicMock()
        sys.modules["turbojpeg"] = fake_tj
    try:
        import homeassistant.components.camera as ha_camera
        import homeassistant.components.camera.const as ha_camera_const
        import homeassistant.components.stream as ha_stream
    finally:
        if need_stub:
            sys.modules.pop("turbojpeg", None)

    return ha_camera, ha_camera_const, ha_stream


@pytest.mark.asyncio
async def test_recovery_survives_setup_until_core_entry_is_readable(hass, tmp_path):
    creds = integration.Credentials("192.0.2.75", "new", "1", login_token="example", vuid="cam")
    entry = MockConfigEntry(
        domain="okam_local", state=ConfigEntryState.SETUP_IN_PROGRESS, unique_id="cam",
        data=OkamConfigFlow._credential_data(creds, "video", "Hall", "", ""),
        options={"local_detection": False},
    )
    entry.add_to_hass(hass)
    recovery = integration.recovery
    with (
        patch.object(hass.config, "config_dir", str(tmp_path)),
        patch.object(integration.OkamCoordinator, "_poll", return_value=integration.coordinator.OkamData()),
        patch.object(integration, "async_register_sidebar_panel"),
        patch.object(hass.config_entries, "async_forward_entry_setups"),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True),
    ):
        path = recovery.record_path(hass, creds.host)
        await hass.async_add_executor_job(path.parent.mkdir)
        await hass.async_add_executor_job(
            recovery.stage, path, AdoptionIdentity(creds.host, device_ids=("cam",)), creds, "Hall", "video"
        )
        with patch.object(recovery, "_PROCESS", "next-process"):
            assert await integration.async_setup_entry(hass, entry)
            assert await hass.async_add_executor_job(path.exists)
            assert await integration.async_unload_entry(hass, entry)
            payload = json_bytes({"data": hass.config_entries._data_to_save()})
            await hass.async_add_executor_job(path.with_name("core.config_entries").write_bytes, payload)
            assert await integration.async_setup_entry(hass, entry)
            assert not await hass.async_add_executor_job(path.exists)
            assert await integration.async_unload_entry(hass, entry)


@pytest.mark.asyncio
async def test_real_core_forms_setup_and_unload(hass, enable_custom_integrations):
    entry = MockConfigEntry(
        domain="okam_local",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        data={"host": "192.0.2.3", "owner_password": "example", "user_id": "1"},
        unique_id="camera",
        options={"local_detection": False},
    )
    entry.add_to_hass(hass)
    flow = OkamConfigFlow()
    flow.hass = hass
    flow.context = {}
    flow._discovery_done = True
    assert (await flow.async_step_user())["step_id"] == "user"
    assert (await flow.async_step_manual())["step_id"] == "manual"
    flow._selected_host = entry.data["host"]
    assert (await flow.async_step_adopt_unbound())["step_id"] == "adopt_unbound"
    assert (await flow.async_step_have_creds())["step_id"] == "have_creds"
    flow._qr_session = QrPairingSession("test", "Camera", "example")
    flow._qr_session.candidates[entry.data["host"]] = ("", "a" * 32)
    review = await flow.async_step_qr_confirm()
    assert review["step_id"] == "qr_confirm"
    assert review["data_schema"]({})["cameras"] == []
    with (
        patch.object(integration.OkamCoordinator, "_poll", return_value=integration.coordinator.OkamData()),
        patch.object(integration, "async_register_sidebar_panel"),
        patch.object(hass.config_entries, "async_forward_entry_setups") as forward,
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True) as unload,
    ):
        assert await integration.async_setup_entry(hass, entry)
        assert entry.runtime_data.config_entry is entry
        assert await integration.async_unload_entry(hass, entry)
        unload.assert_awaited_once_with(*forward.await_args.args)
        assert entry.runtime_data._closed


@pytest.mark.asyncio
async def test_real_ha_go2rtc_snapshot_fallback_cold_concurrent_and_stale(hass):
    """Hardware-free regression using real HA Camera, _async_get_image, Stream, and KeyFrameConverter."""
    import time

    ha_camera, ha_camera_const, ha_stream = _import_real_ha_camera_and_stream()
    from custom_components.okam_local import camera as okam_camera

    assert okam_camera._GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS < ha_camera_const.CAMERA_IMAGE_TIMEOUT

    creds = integration.Credentials("192.0.2.80", "pw", "1", vuid="cam_rtsp")
    entry = MockConfigEntry(
        domain="okam_local",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        unique_id="cam_rtsp",
        data={"host": "192.0.2.80", "vuid": "cam_rtsp", "rtsp_password": "pw"},
        options={"go2rtc_url": "http://127.0.0.1:1984"},
    )
    entry.add_to_hass(hass)
    coord = MagicMock()
    coord.creds = creds
    coord.config_entry = entry
    coord.last_update_success = True
    coord.data.status = {"haveMotor": "1"}

    cam = okam_camera.OkamCamera(
        coord,
        entry.entry_id,
        "ptz_main",
        "Main stream",
        "192.0.2.80",
        10554,
        "av0_0",
        "pw",
        go2rtc_url="http://127.0.0.1:1984",
        go2rtc_name="okam_cam_rtsp_ptz_main",
    )
    cam.hass = hass
    cam.entity_id = "camera.cam_rtsp_main"
    assert not cam.use_stream_for_stills
    assert not hasattr(cam, "_fallback_stream_lock")
    assert await cam.stream_source() == "rtsp://admin:pw@192.0.2.80:10554/tcp/av0_0"

    create_calls = 0
    put_calls = 0
    next_frame: dict[str, object] = {
        "bytes": b"\xff\xd8COLD_KEYFRAME",
        "emit": True,
        "gate": None,
    }
    created_streams: list = []
    stream_states: list[dict[str, object]] = []

    class _FakeOutput:
        name = "hls"
        idle = False

        def cleanup(self) -> None:
            pass

    def _deliver_keyframe(stream) -> None:
        kf = stream._keyframe_converter
        kf._codec_context = MagicMock()
        kf._codec_context.decode.return_value = [MagicMock()]
        kf.stash_keyframe_packet(object())

    def _stop_fake_stream(idx: int) -> None:
        created_streams[idx]._outputs.clear()
        stream_states[idx]["started"] = False

    def _fake_create_stream(hass_obj, source, options, dynamic_stream_settings, stream_label):
        nonlocal create_calls
        create_calls += 1
        stream = ha_stream.Stream(
            hass_obj,
            source,
            pyav_options={},
            stream_settings=ha_stream.core.STREAM_SETTINGS_NON_LL_HLS,
            dynamic_stream_settings=dynamic_stream_settings,
            stream_label=stream_label,
        )
        state = {"started": False, "deliveries": 0}
        created_streams.append(stream)
        stream_states.append(state)

        # Avoid real HLS/PyAV setup; keep real Stream.async_get_image and KeyFrameConverter.
        def _fake_add_provider(fmt, timeout=None):
            stream._outputs.setdefault(fmt, _FakeOutput())
            return stream._outputs[fmt]

        async def _fake_start():
            if state["started"]:
                return
            state["started"] = True
            if not next_frame["emit"]:
                return
            state["deliveries"] = int(state["deliveries"]) + 1
            gate = next_frame["gate"]

            # Simulate worker delivering a single keyframe per start().
            async def _deliver():
                if isinstance(gate, asyncio.Event):
                    await gate.wait()
                else:
                    await asyncio.sleep(0.05)
                _deliver_keyframe(stream)

            hass_obj.async_create_task(_deliver())

        def _fake_generate(width, height):
            kf = stream._keyframe_converter
            if kf._packet is not None and kf._codec_context is not None:
                kf._packet = None
                kf._image = next_frame["bytes"]

        stream.add_provider = _fake_add_provider
        stream.start = _fake_start
        stream._keyframe_converter._generate_image = _fake_generate
        return stream

    async def _fake_dyn_settings(_hass, _entity_id):
        return ha_camera.DynamicStreamSettings()

    def _put_ok(*_a, **_kw):
        nonlocal put_calls
        put_calls += 1
        return _FakeRespCM(200)

    session_404 = types.SimpleNamespace(
        get=lambda *_a, **_kw: _FakeRespCM(404),
        put=_put_ok,
    )

    with (
        patch.object(ha_camera, "create_stream", side_effect=_fake_create_stream),
        patch.object(ha_camera, "get_dynamic_camera_stream_settings", side_effect=_fake_dyn_settings),
        patch.object(okam_camera, "async_get_clientsession", return_value=session_404),
    ):
        # 1. Cold concurrent snapshots: HA's _create_stream_lock creates 1 stream,
        # fake start() delivers 1 keyframe, background re-registration fires once,
        # and both callers receive the first keyframe.
        img_a, img_b = await asyncio.gather(
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT),
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT),
        )
        if cam._reregister_task is not None:
            await cam._reregister_task
        assert img_a.content == b"\xff\xd8COLD_KEYFRAME"
        assert img_b.content == b"\xff\xd8COLD_KEYFRAME"
        assert create_calls == 1
        assert stream_states[0]["deliveries"] == 1
        assert put_calls == 1

        # 2. Concurrent caller after HLS output is added (before first keyframe)
        # must also wait and never receive the pre-stop stale cached JPEG.
        stream = created_streams[0]
        _stop_fake_stream(0)
        stream_states[0]["deliveries"] = 0
        stream._keyframe_converter._image = b"\xff\xd8STALE"
        gate = asyncio.Event()
        next_frame["bytes"] = b"\xff\xd8FRESH_CONCURRENT"
        next_frame["emit"] = True
        next_frame["gate"] = gate

        task_a = asyncio.create_task(
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT)
        )
        for _ in range(20):
            if stream.outputs():
                break
            await asyncio.sleep(0)
        assert stream.outputs() and stream.available
        task_b = asyncio.create_task(
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT)
        )
        await asyncio.sleep(0.02)
        assert not task_a.done()
        assert not task_b.done()
        assert stream_states[0]["deliveries"] == 1
        gate.set()
        img_c, img_d = await asyncio.gather(task_a, task_b)
        assert img_c.content == b"\xff\xd8FRESH_CONCURRENT"
        assert img_d.content == b"\xff\xd8FRESH_CONCURRENT"

        # 3. Stopped stream that times out leaves outputs non-empty and available=True;
        # a second call immediately after must still wait and time out rather than
        # returning the stale cached JPEG, until a keyframe wait returns a valid JPEG.
        _stop_fake_stream(0)
        stream._keyframe_converter._image = b"\xff\xd8STALE"
        next_frame["emit"] = False
        next_frame["gate"] = None
        started = time.monotonic()
        with patch.object(okam_camera, "_GO2RTC_SNAPSHOT_TOTAL_TIMEOUT_SECONDS", 0.15):
            with pytest.raises(HomeAssistantError, match="Unable to get image"):
                await ha_camera._async_get_image(
                    cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT
                )
            assert stream.outputs() and stream.available
            with pytest.raises(HomeAssistantError, match="Unable to get image"):
                await ha_camera._async_get_image(
                    cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT
                )
        assert (time.monotonic() - started) < 1.0

        # Delivering a keyframe resolves the persisted wait requirement.
        next_frame["bytes"] = b"\xff\xd8FRESH_AFTER_TIMEOUT"
        recover_task = asyncio.create_task(
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT)
        )
        await asyncio.sleep(0.02)
        assert not recover_task.done()
        _deliver_keyframe(stream)
        img_recovered = await recover_task
        assert img_recovered.content == b"\xff\xd8FRESH_AFTER_TIMEOUT"

        # Once recovered, a subsequent warm call returns the cached JPEG immediately
        # without waiting for another keyframe.
        warm_img = await asyncio.wait_for(
            ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT),
            timeout=0.5,
        )
        assert warm_img.content == b"\xff\xd8FRESH_AFTER_TIMEOUT"


@pytest.mark.asyncio
async def test_real_ha_removal_and_preloaded_stream_teardown(hass):
    """Real HA _async_get_image caller safety and preloaded Stream teardown regression."""
    import threading

    ha_camera, ha_camera_const, ha_stream = _import_real_ha_camera_and_stream()
    from custom_components.okam_local import camera as okam_camera

    # Confirm real HA 2026.2.3 Stream API surface.
    assert not hasattr(ha_stream.Stream, "keepalive")
    assert hasattr(ha_stream.Stream, "outputs")
    assert hasattr(ha_stream.Stream, "remove_provider")
    assert hasattr(ha_stream.Stream, "stop")

    creds = integration.Credentials("192.0.2.81", "pw", "1", vuid="cam_rm")
    entry = MockConfigEntry(
        domain="okam_local",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        unique_id="cam_rm",
        data={"host": "192.0.2.81", "vuid": "cam_rm", "rtsp_password": "pw"},
        options={"go2rtc_url": "http://127.0.0.1:1984"},
    )
    entry.add_to_hass(hass)
    coord = MagicMock()
    coord.creds = creds
    coord.config_entry = entry
    coord.last_update_success = True
    coord.data.status = {"haveMotor": "1"}

    cam = okam_camera.OkamCamera(
        coord,
        entry.entry_id,
        "ptz_main",
        "Main stream",
        "192.0.2.81",
        10554,
        "av0_0",
        "pw",
        go2rtc_url="http://127.0.0.1:1984",
        go2rtc_name="okam_cam_rm_ptz_main",
    )
    cam.hass = hass
    cam.entity_id = "camera.cam_rm_main"

    get_entered = asyncio.Event()

    class _HangingGetCM:
        async def __aenter__(self):
            get_entered.set()
            await asyncio.sleep(60)
            return _FakeRespCM(200)

        async def __aexit__(self, *_args):
            return False

    session_hang = types.SimpleNamespace(
        get=lambda *_a, **_kw: _HangingGetCM(),
        put=lambda *_a, **_kw: _FakeRespCM(200),
    )

    # 1. Real HA _async_get_image suppresses CancelledError and raises HomeAssistantError.
    # Removal must cancel only the entity-owned child task, complete unload immediately,
    # and leave the caller uncancelled with cancelling() == 0 so it can continue.
    caller_continued = asyncio.Event()
    release_caller = asyncio.Event()
    caught_ha_error = False

    async def _caller_continues():
        nonlocal caught_ha_error
        try:
            await ha_camera._async_get_image(cam, ha_camera_const.CAMERA_IMAGE_TIMEOUT)
        except HomeAssistantError:
            caught_ha_error = True
        assert asyncio.current_task().cancelling() == 0
        caller_continued.set()
        await release_caller.wait()
        assert asyncio.current_task().cancelling() == 0
        return "caller-alive"

    with patch.object(okam_camera, "async_get_clientsession", return_value=session_hang):
        caller = asyncio.create_task(_caller_continues())
        await asyncio.wait_for(get_entered.wait(), timeout=1.0)
        assert len(cam._snapshot_tasks) == 1
        child = next(iter(cam._snapshot_tasks))
        assert child is not caller

        await asyncio.wait_for(cam.async_will_remove_from_hass(), timeout=1.0)
        await asyncio.wait_for(caller_continued.wait(), timeout=1.0)
        assert caught_ha_error
        assert not caller.done()
        assert caller.cancelling() == 0
        release_caller.set()
        assert await asyncio.wait_for(caller, timeout=1.0) == "caller-alive"
        assert child.cancelled() or child.done()
        assert not cam._snapshot_tasks
        assert not cam._removal_cancelled_tasks

    # 2. Direct caller cancellation propagates CancelledError and cancels the child task.
    cam_ext = okam_camera.OkamCamera(
        coord,
        entry.entry_id,
        "ptz_sub",
        "Sub stream",
        "192.0.2.81",
        10554,
        "av0_1",
        "pw",
        go2rtc_url="http://127.0.0.1:1984",
        go2rtc_name="okam_cam_rm_ptz_sub",
    )
    cam_ext.hass = hass
    cam_ext.entity_id = "camera.cam_rm_sub"
    get_entered_ext = asyncio.Event()

    class _HangingGetExtCM:
        async def __aenter__(self):
            get_entered_ext.set()
            await asyncio.sleep(60)
            return _FakeRespCM(200)

        async def __aexit__(self, *_args):
            return False

    with patch.object(
        okam_camera,
        "async_get_clientsession",
        return_value=types.SimpleNamespace(
            get=lambda *_a, **_kw: _HangingGetExtCM(),
            put=lambda *_a, **_kw: _FakeRespCM(200),
        ),
    ):
        direct_caller = asyncio.create_task(cam_ext.async_camera_image())
        await asyncio.wait_for(get_entered_ext.wait(), timeout=1.0)
        direct_child = next(iter(cam_ext._snapshot_tasks))
        assert direct_child is not direct_caller
        direct_caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await direct_caller
        await asyncio.sleep(0)
        assert direct_child.cancelled() or direct_child.done()
        assert not cam_ext._snapshot_tasks

    # 3. Preloaded real HA Stream teardown stops only the removed camera's worker,
    # cleans its providers, and preserves shared CameraPreferences across reload.
    from homeassistant.components.camera.prefs import CameraPreferences

    prefs = CameraPreferences(hass)
    await prefs.async_load()
    hass.data[ha_camera.DATA_CAMERA_PREFS] = prefs
    await prefs.async_update(cam_ext.entity_id, preload_stream=True)
    shared_settings = await ha_camera.get_dynamic_camera_stream_settings(
        hass, cam_ext.entity_id
    )
    shared_settings.orientation = ha_camera.Orientation.ROTATE_180
    assert shared_settings.preload_stream is True

    other_entity_id = "camera.other_unrelated_camera"
    await prefs.async_update(other_entity_id, preload_stream=True)
    other_settings = await ha_camera.get_dynamic_camera_stream_settings(
        hass, other_entity_id
    )

    worker_started: dict[str, threading.Event] = {}

    class _FakeWorkerState:
        def __init__(self, _hass, _outputs_cb, _diagnostics) -> None:
            pass

        def discontinuity(self) -> None:
            pass

    def _fake_stream_worker(
        source, _pyav_options, _settings, _state, _kf, quit_event
    ) -> None:
        ev = worker_started.setdefault(source, threading.Event())
        ev.set()
        quit_event.wait(timeout=5.0)

    fake_worker_mod = types.ModuleType("homeassistant.components.stream.worker")
    fake_worker_mod.StreamState = _FakeWorkerState
    fake_worker_mod.stream_worker = _fake_stream_worker

    cleanup_calls: list[str] = []

    class _SpyOutput:
        def __init__(self, name: str) -> None:
            self.name = name
            self.idle = False

        def cleanup(self) -> None:
            cleanup_calls.append(self.name)

    removed_source = "rtsp://admin:pw@192.0.2.81:10554/tcp/av0_1"
    other_source = "rtsp://admin:pw@192.0.2.82:10554/tcp/av0_0"
    removed_stream = ha_stream.Stream(
        hass,
        removed_source,
        pyav_options={},
        stream_settings=ha_stream.core.STREAM_SETTINGS_NON_LL_HLS,
        dynamic_stream_settings=shared_settings,
        stream_label=cam_ext.entity_id,
    )
    other_stream = ha_stream.Stream(
        hass,
        other_source,
        pyav_options={},
        stream_settings=ha_stream.core.STREAM_SETTINGS_NON_LL_HLS,
        dynamic_stream_settings=other_settings,
        stream_label=other_entity_id,
    )
    removed_stream._outputs["hls"] = _SpyOutput("hls")
    other_stream._outputs["hls"] = _SpyOutput("other_hls")
    cam_ext.stream = removed_stream

    with patch.dict(sys.modules, {"homeassistant.components.stream.worker": fake_worker_mod}):
        await removed_stream.start()
        await other_stream.start()
        await hass.async_add_executor_job(
            worker_started[removed_source].wait, 2.0
        )
        await hass.async_add_executor_job(
            worker_started[other_source].wait, 2.0
        )
        removed_thread = removed_stream._thread
        other_thread = other_stream._thread
        assert removed_thread is not None and removed_thread.is_alive()
        assert other_thread is not None and other_thread.is_alive()

        try:
            await asyncio.wait_for(cam_ext.async_will_remove_from_hass(), timeout=2.0)

            assert cam_ext.stream is None
            assert removed_stream._thread is None
            assert not removed_thread.is_alive()
            assert not removed_stream.outputs()
            assert cleanup_calls == ["hls"]
            assert removed_stream.dynamic_stream_settings is not shared_settings
            assert removed_stream.dynamic_stream_settings.preload_stream is False

            # Shared CameraPreferences preserved across reload.
            reloaded_settings = await ha_camera.get_dynamic_camera_stream_settings(
                hass, cam_ext.entity_id
            )
            assert reloaded_settings is shared_settings
            assert reloaded_settings.preload_stream is True
            assert reloaded_settings.orientation == ha_camera.Orientation.ROTATE_180

            # Unrelated camera's preloaded stream is untouched.
            assert other_stream._thread is other_thread
            assert other_thread.is_alive()
            assert "hls" in other_stream.outputs()
            assert other_stream.dynamic_stream_settings.preload_stream is True
        finally:
            other_stream.dynamic_stream_settings = (
                ha_camera.DynamicStreamSettings(preload_stream=False)
            )
            await other_stream.stop()
            assert not other_thread.is_alive()
