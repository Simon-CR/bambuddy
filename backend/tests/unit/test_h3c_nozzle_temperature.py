"""Unit tests for BambuMQTTClient.set_nozzle_temperature() G-code formatting.

Single-extruder printers (including H3C, P3C, and X1C) expect bare
``M104 S{target}`` without a ``T0`` selector (matching Bambu Studio's
official G-code). Dual-nozzle printers (H2D, H2D Pro, H2C, X2D) and
explicit non-zero nozzle indices keep ``M104 T{nozzle} S{target}``.
"""

import logging
from unittest.mock import MagicMock

import pytest

from backend.app.services.bambu_mqtt import BambuMQTTClient

pytestmark = pytest.mark.unit


def _connected_client(model: str) -> tuple[BambuMQTTClient, MagicMock]:
    client = BambuMQTTClient(ip_address="192.0.2.10", serial_number="SN001", access_code="12345678", model=model)
    send_gcode = MagicMock(return_value=True)
    client.send_gcode = send_gcode
    return client, send_gcode


class TestSingleNozzleTemperatureGcode:
    @pytest.mark.parametrize(
        ("model", "target", "expected_gcode"),
        [
            ("H3C", 269, "M104 S269"),
            ("N10", 269, "M104 S269"),
            ("P3C", 260, "M104 S260"),
            ("X1C", 220, "M104 S220"),
            ("H3C", 0, "M104 S0"),
        ],
    )
    def test_single_nozzle_omits_tool_index(self, model: str, target: int, expected_gcode: str, caplog):
        client, send_gcode = _connected_client(model)

        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_mqtt"):
            result = client.set_nozzle_temperature(target, nozzle=0)

        assert result is True
        send_gcode.assert_called_once_with(expected_gcode)
        assert "nozzle_target" not in client.state.temperatures
        assert any(f"Set nozzle temperature to {target}°C ({expected_gcode})" in rec.message for rec in caplog.records)


class TestDualNozzleTemperatureGcode:
    def test_h2d_right_nozzle_includes_t0(self, caplog):
        client, send_gcode = _connected_client("H2D")

        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_mqtt"):
            result = client.set_nozzle_temperature(220, nozzle=0)

        assert result is True
        send_gcode.assert_called_once_with("M104 T0 S220")
        assert "nozzle_target" not in client.state.temperatures
        assert any("Set nozzle temperature to 220°C (M104 T0 S220)" in rec.message for rec in caplog.records)

    def test_h2d_left_nozzle_includes_t1_and_tracks_local_target(self, caplog):
        client, send_gcode = _connected_client("H2D")

        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_mqtt"):
            result = client.set_nozzle_temperature(260, nozzle=1)

        assert result is True
        send_gcode.assert_called_once_with("M104 T1 S260")
        assert client.state.temperatures["nozzle_target"] == 260.0
        assert "_nozzle_target_set_time" in client.state.temperatures
        assert any("Set nozzle temperature to 260°C (M104 T1 S260)" in rec.message for rec in caplog.records)
        assert any("Tracking LEFT nozzle target locally: 260°C" in rec.message for rec in caplog.records)

    def test_h2c_includes_t0(self):
        client, send_gcode = _connected_client("H2C")

        result = client.set_nozzle_temperature(250, nozzle=0)

        assert result is True
        send_gcode.assert_called_once_with("M104 T0 S250")

    def test_runtime_detected_dual_nozzle_includes_t0(self):
        client, send_gcode = _connected_client("")
        client._is_dual_nozzle = True

        result = client.set_nozzle_temperature(230, nozzle=0)

        assert result is True
        send_gcode.assert_called_once_with("M104 T0 S230")

    def test_failed_send_does_not_track_or_log_success(self, caplog):
        client, send_gcode = _connected_client("H2D")
        send_gcode.return_value = False

        with caplog.at_level(logging.INFO, logger="backend.app.services.bambu_mqtt"):
            result = client.set_nozzle_temperature(260, nozzle=1)

        assert result is False
        send_gcode.assert_called_once_with("M104 T1 S260")
        assert "nozzle_target" not in client.state.temperatures
        assert not any("Set nozzle temperature" in rec.message for rec in caplog.records)
