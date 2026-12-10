"""Unit tests for multi-camera liveview parsing and switching (#3870)."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from unittest.mock import MagicMock, patch

import pytest

from backend.app.api.routes import camera
from backend.app.services.bambu_mqtt import BambuMQTTClient, PrinterState
from backend.app.services.camera_profiles import CameraProfile
from backend.app.services.printer_manager import PrinterManager, printer_state_to_dict

pytestmark = pytest.mark.unit


def _make_client(*, connected: bool = True) -> BambuMQTTClient:
    client = BambuMQTTClient(
        ip_address="192.0.2.10",
        serial_number="32X00A000000001",
        access_code="12345678",
        model="H3C",
    )
    client._client = MagicMock()
    client.state.connected = connected
    return client


class TestLiveviewIpcamParsing:
    def test_parses_h3c_p3c_ipcam_payload(self):
        client = _make_client()
        client._process_message(
            {
                "print": {
                    "ipcam": {
                        "cam_present": [1, 5, 4],
                        "current_liveview": 4,
                        "support_liveview_cams": [5, 4],
                        "support_record_cams": [5, 4],
                        "enable_record_cams": [5, 4],
                        "ipcam_record": "enable",
                        "resolution": "1080p",
                    }
                }
            }
        )

        assert client.state.ipcam is True
        assert client.state.current_liveview == 4
        # Sorted canonical order: Chamber (4) then Birdseye (5)
        assert client.state.support_liveview_cams == [4, 5]

    def test_delta_update_preserves_supported_cams_and_ipcam_flag(self):
        client = _make_client()
        client._process_message(
            {
                "print": {
                    "ipcam": {
                        "current_liveview": 4,
                        "support_liveview_cams": [5, 4],
                        "ipcam_record": "enable",
                    }
                }
            }
        )
        # Delta frame sent when Bambu Studio / Bambu Handy switches cameras
        client._process_message({"print": {"ipcam": {"current_liveview": 5}}})

        assert client.state.current_liveview == 5
        assert client.state.support_liveview_cams == [4, 5]
        assert client.state.ipcam is True

    def test_ignores_invalid_entries_and_booleans(self):
        client = _make_client()
        client._process_message(
            {
                "print": {
                    "ipcam": {
                        "current_liveview": True,
                        "support_liveview_cams": ["4", True, False, None, 5, 4, 4, {"id": 6}],
                    }
                }
            }
        )

        assert client.state.current_liveview is None
        assert client.state.support_liveview_cams == [4, 5]

    def test_single_camera_printer_keeps_defaults(self):
        client = _make_client()
        client._process_message({"print": {"ipcam": {"ipcam_record": "enable", "resolution": "1080p"}}})

        assert client.state.ipcam is True
        assert client.state.current_liveview is None
        assert client.state.support_liveview_cams == []


class TestSetLiveviewCameraPublish:
    def test_publishes_expected_mqtt_command_with_incrementing_sequence_id(self):
        client = _make_client(connected=True)

        assert client.set_liveview_camera(5) is True
        assert client.set_liveview_camera(4) is True

        assert client._client.publish.call_count == 2
        first_topic, first_raw = client._client.publish.call_args_list[0].args
        first_kwargs = client._client.publish.call_args_list[0].kwargs
        second_topic, second_raw = client._client.publish.call_args_list[1].args

        assert first_topic == "device/32X00A000000001/request"
        assert second_topic == "device/32X00A000000001/request"
        assert first_kwargs.get("qos") == 1

        first_payload = json.loads(first_raw)
        second_payload = json.loads(second_raw)

        assert first_payload == {
            "camera": {
                "camera_id": 5,
                "command": "change_liveview_cam_idx",
                "peer_name": "studio",
                "sequence_id": first_payload["camera"]["sequence_id"],
                "version": 1,
            }
        }
        assert second_payload["camera"]["camera_id"] == 4
        assert int(second_payload["camera"]["sequence_id"]) == int(first_payload["camera"]["sequence_id"]) + 1

    def test_returns_false_when_disconnected(self):
        client = _make_client(connected=False)

        assert client.set_liveview_camera(5) is False
        client._client.publish.assert_not_called()

    def test_returns_false_without_mqtt_client(self):
        client = _make_client(connected=True)
        client._client = None

        assert client.set_liveview_camera(5) is False


class TestWebSocketStatusSerialization:
    def test_printer_state_to_dict_includes_liveview_fields(self):
        state = PrinterState(connected=True, current_liveview=5, support_liveview_cams=[4, 5])
        payload = printer_state_to_dict(state, printer_id=1, model="H3C")

        assert payload["current_liveview"] == 5
        assert payload["support_liveview_cams"] == [4, 5]


# ---------------------------------------------------------------------------
# Fast post-switch RTSP stall recovery (#3870)
# ---------------------------------------------------------------------------

_SWITCH_PRINTER_ID = 3870
_SWITCH_STREAM_ID = f"{_SWITCH_PRINTER_ID}-fanout-switch"


def _jpeg(n: int) -> bytes:
    return b"\xff\xd8frame-" + str(n).encode() + b"\xff\xd9"


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class _FakeServer:
    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


class _ScriptedStdout:
    """Emit scripted frames (bytes or (dt, bytes | TimeoutError)) while advancing a fake clock."""

    def __init__(self, script, clock: _Clock) -> None:
        self._items = iter(script)
        self._clock = clock
        self.closed = False

    async def read(self, _size: int = -1) -> bytes:
        if self.closed:
            return b""
        item = next(self._items, None)
        if item is None:
            self._clock.now += 1.0
            return b""
        if isinstance(item, tuple):
            dt, payload = item
            self._clock.now += dt
        else:
            self._clock.now += 1.0
            payload = item
        if payload is TimeoutError or isinstance(payload, TimeoutError):
            raise TimeoutError
        return payload


class _FakeProc:
    _next_pid = 88000

    def __init__(self, script, clock: _Clock) -> None:
        _FakeProc._next_pid += 1
        self.pid = _FakeProc._next_pid
        self.returncode = None
        self.stdout = _ScriptedStdout(script, clock)
        self.stderr = None
        self.terminated = False

    def terminate(self) -> None:
        self.terminated = True
        self.stdout.closed = True
        self.returncode = 0

    def kill(self) -> None:
        self.stdout.closed = True
        self.returncode = -9

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


@pytest.fixture
def rtsp_switch_env(monkeypatch):
    clock = _Clock()
    sessions: list = []
    spawned: list[_FakeProc] = []
    sleep_delays: list[float] = []
    terminate_timeouts: list[float | None] = []
    read_timeouts: list[float | None] = []

    real_sleep = asyncio.sleep
    real_wait_for = asyncio.wait_for
    real_terminate = camera._terminate_ffmpeg

    async def _fake_exec(*_args, **_kwargs):
        proc = _FakeProc(sessions.pop(0) if sessions else [], clock)
        spawned.append(proc)
        return proc

    async def _fake_proxy(_ip: str, _port: int):
        return 48996, _FakeServer()

    async def _recording_sleep(seconds, *args, **kwargs):
        sleep_delays.append(seconds)
        await real_sleep(0)

    async def _spy_terminate(process, stream_id=None, *, term_timeout=None):
        terminate_timeouts.append(term_timeout)
        return await real_terminate(process, stream_id, term_timeout=term_timeout)

    async def _spy_wait_for(aw, timeout=None):
        if getattr(aw, "__qualname__", "").endswith(".read"):
            read_timeouts.append(timeout)
        return await real_wait_for(aw, timeout=timeout)

    monkeypatch.setattr(camera, "get_ffmpeg_path", lambda: "/fake/ffmpeg")
    monkeypatch.setattr(camera, "create_tls_proxy", _fake_proxy)
    monkeypatch.setattr(camera.asyncio, "create_subprocess_exec", _fake_exec)
    monkeypatch.setattr(camera.asyncio, "sleep", _recording_sleep)
    monkeypatch.setattr(camera.asyncio, "wait_for", _spy_wait_for)
    monkeypatch.setattr(camera, "_terminate_ffmpeg", _spy_terminate)
    monkeypatch.setattr(camera.time, "time", clock)
    monkeypatch.setattr(
        camera, "get_camera_profile", lambda _m: CameraProfile(rtsp_reconnect_max=3, rtsp_reconnect_delay=0.5)
    )
    yield clock, sessions, spawned, sleep_delays, terminate_timeouts, read_timeouts
    camera._release_printer_frame_state(_SWITCH_PRINTER_ID)
    camera._liveview_switch_times.pop(_SWITCH_PRINTER_ID, None)


def _switch_stream():
    return camera.generate_rtsp_mjpeg_stream(
        ip_address="192.0.2.55",
        access_code="test-code",
        model="H3C",
        fps=30,
        stream_id=_SWITCH_STREAM_ID,
        disconnect_event=asyncio.Event(),
        printer_id=_SWITCH_PRINTER_ID,
    )


class TestLiveviewSwitchRtspRecovery:
    async def test_frozen_output_after_switch_restarts_fast_without_backoff_or_still_scene(
        self, rtsp_switch_env, caplog
    ):
        clock, sessions, spawned, sleep_delays, terminate_timeouts, _read_timeouts = rtsp_switch_env
        # Session 1: 5 normal frames, then wedged duplicating frame 5 every 0.5s.
        sessions.append([_jpeg(1), _jpeg(2), _jpeg(3), _jpeg(4), _jpeg(5)] + [(0.5, _jpeg(5))] * 40)
        # Session 2: starts with same frame once (must NOT enter still_scene) then new camera frames.
        sessions.append([_jpeg(5)] + [_jpeg(100 + i) for i in range(6)])

        frames: list[bytes] = []
        switch_time = 0.0
        first_new_session_time = 0.0

        with caplog.at_level(logging.INFO, logger=camera.logger.name):
            stream = _switch_stream()
            try:
                async for chunk in stream:
                    if b"image/jpeg" not in chunk:
                        continue
                    frame = chunk.split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                    frames.append(frame)
                    if len(frames) == 5:
                        switch_time = clock.now
                        camera.notify_liveview_camera_switched(_SWITCH_PRINTER_ID)
                        assert _SWITCH_PRINTER_ID not in camera._last_frames
                    if len(spawned) == 2 and first_new_session_time == 0.0:
                        first_new_session_time = clock.now
                    if frame == _jpeg(105):
                        break
            finally:
                with suppress(Exception):
                    await stream.aclose()

        assert len(spawned) == 2
        assert spawned[0].terminated is True
        # Recovered right after 2.0s (well under the normal 20s freeze timeout).
        assert 2.0 < (first_new_session_time - switch_time) <= 4.0
        # Restarted ffmpeg with the shorter switch SIGTERM timeout and skipped backoff delay.
        assert terminate_timeouts[0] == camera._RTSP_SWITCH_TERM_TIMEOUT
        assert [d for d in sleep_delays if d != 0.1] == []
        # Logged at INFO without entering still_scene or emitting WARNING stderr spam.
        assert "RTSP stream stalled after liveview camera switch" in caplog.text
        assert "RTSP reconnecting immediately after liveview camera switch" in caplog.text
        assert "treating it as a still scene" not in caplog.text
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    async def test_inplace_switch_with_changing_frames_never_restarts(self, rtsp_switch_env):
        _clock, sessions, spawned, _sleep_delays, terminate_timeouts, _read_timeouts = rtsp_switch_env
        sessions.append([_jpeg(i) for i in range(1, 21)])

        frames: list[bytes] = []
        stream = _switch_stream()
        try:
            async for chunk in stream:
                if b"image/jpeg" not in chunk:
                    continue
                frame = chunk.split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                frames.append(frame)
                if len(frames) == 5:
                    camera.notify_liveview_camera_switched(_SWITCH_PRINTER_ID)
                if len(frames) == 20:
                    break
        finally:
            with suppress(Exception):
                await stream.aclose()

        assert len(frames) == 20
        assert len(spawned) == 1
        assert len(terminate_timeouts) == 1

    async def test_dark_still_scene_switch_waits_2s_not_immediate_and_not_300s(self, rtsp_switch_env):
        clock, sessions, spawned, sleep_delays, terminate_timeouts, _read_timeouts = rtsp_switch_env
        black = _jpeg(0)
        # Session 1 freezes after 20s -> Session 2 sees black again and enters still_scene (300s).
        sessions.append([black] * 30)
        # Session 2: 50s of black (still_scene active, last_change 50s ago), then 0.1s ticks of black.
        sessions.append([black] * 50 + [(0.1, black)] * 50)
        # Session 3: new camera frames.
        sessions.append([_jpeg(200 + i) for i in range(5)])

        switch_time = 0.0
        session2_frames = 0
        last_session2_time = 0.0
        frames_after_switch_before_restart = 0

        stream = _switch_stream()
        try:
            async for chunk in stream:
                if b"image/jpeg" not in chunk:
                    continue
                frame = chunk.split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                if len(spawned) == 2:
                    session2_frames += 1
                    last_session2_time = clock.now
                    if switch_time:
                        frames_after_switch_before_restart += 1
                    if session2_frames == 50:
                        switch_time = clock.now
                        camera.notify_liveview_camera_switched(_SWITCH_PRINTER_ID)
                if frame == _jpeg(204):
                    break
        finally:
            with suppress(Exception):
                await stream.aclose()

        assert len(spawned) == 3
        # Did NOT false-trigger at 0.1s despite last_change being ~50s old, and did NOT wait 300s.
        elapsed_to_restart = last_session2_time - switch_time
        assert 2.0 < elapsed_to_restart <= 2.3
        assert frames_after_switch_before_restart >= 20
        # Session 1 (normal freeze) used normal term timeout; Session 2 (switch) used short term timeout.
        assert terminate_timeouts[0] == camera._FFMPEG_TERM_TIMEOUT
        assert terminate_timeouts[1] == camera._RTSP_SWITCH_TERM_TIMEOUT
        # Exactly one normal backoff delay (between Session 1 and 2); zero backoff for Session 2 -> 3.
        assert [d for d in sleep_delays if d != 0.1] == [0.5]

    async def test_silent_hang_after_switch_uses_short_read_timeout_and_fast_restarts(self, rtsp_switch_env, caplog):
        _clock, sessions, spawned, sleep_delays, terminate_timeouts, read_timeouts = rtsp_switch_env
        sessions.append([_jpeg(1), _jpeg(2), _jpeg(3), (0.5, TimeoutError)])
        sessions.append([_jpeg(10), _jpeg(11)])

        frames: list[bytes] = []
        with caplog.at_level(logging.INFO, logger=camera.logger.name):
            stream = _switch_stream()
            try:
                async for chunk in stream:
                    if b"image/jpeg" not in chunk:
                        continue
                    frame = chunk.split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n")
                    frames.append(frame)
                    if len(frames) == 3:
                        camera.notify_liveview_camera_switched(_SWITCH_PRINTER_ID)
                    if frame == _jpeg(11):
                        break
            finally:
                with suppress(Exception):
                    await stream.aclose()

        assert len(spawned) == 2
        assert 30.0 in read_timeouts
        assert camera._RTSP_SWITCH_READ_TIMEOUT in read_timeouts
        assert terminate_timeouts[0] == camera._RTSP_SWITCH_TERM_TIMEOUT
        assert [d for d in sleep_delays if d != 0.1] == []
        assert "RTSP read stalled after liveview camera switch" in caplog.text
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


class TestExternalLiveviewSwitchNotification:
    def test_mqtt_liveview_change_notifies_only_on_real_switch(self):
        manager = PrinterManager()

        with patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify:
            # Initial report (None -> 4) must NOT trigger a switch notification.
            manager._track_liveview_camera_change(7, PrinterState(connected=True, current_liveview=4))
            notify.assert_not_called()

            # Repeated identical camera (4 -> 4) must NOT trigger.
            manager._track_liveview_camera_change(7, PrinterState(connected=True, current_liveview=4))
            notify.assert_not_called()

            # External switch via Bambu Studio / Bambu Handy (4 -> 5) MUST trigger.
            manager._track_liveview_camera_change(7, PrinterState(connected=True, current_liveview=5))
            notify.assert_called_once_with(7)

            # Switching back (5 -> 4) MUST trigger again.
            manager._track_liveview_camera_change(7, PrinterState(connected=True, current_liveview=4))
            assert notify.call_count == 2

            # Disconnecting clears tracked state so reconnecting (None -> 5) does NOT trigger.
            manager.disconnect_printer(7)
            manager._track_liveview_camera_change(7, PrinterState(connected=True, current_liveview=5))
            assert notify.call_count == 2
