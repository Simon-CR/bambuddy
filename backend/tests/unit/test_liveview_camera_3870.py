"""Unit tests for multi-camera liveview parsing and switching (#3870)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient, PrinterState
from backend.app.services.printer_manager import printer_state_to_dict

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
