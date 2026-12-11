"""Integration tests for POST /api/v1/printers/{printer_id}/camera/liveview (#3870)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from httpx import AsyncClient

from backend.app.services.bambu_mqtt import PrinterState

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _auth(jwt: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {jwt}"}


def _mock_client(*, connected: bool = True, current: int | None = 4, supported: list[int] | None = None) -> MagicMock:
    client = MagicMock()
    client.state = PrinterState(
        connected=connected,
        current_liveview=current,
        support_liveview_cams=list(supported) if supported is not None else [4, 5],
    )
    return client


async def test_switch_liveview_camera_success(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    client = _mock_client(connected=True, current=4, supported=[4, 5])

    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = client
        pm.set_liveview_camera.return_value = True
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["camera_id"] == 5
    pm.set_liveview_camera.assert_called_once_with(printer.id, 5)
    notify.assert_called_once_with(printer.id)


async def test_switch_liveview_camera_rejects_unsupported_camera(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    client = _mock_client(connected=True, current=4, supported=[4, 5])

    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = client
        # Camera 1 is internal calibration only and not in support_liveview_cams
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 1},
        )

    assert response.status_code == 400
    pm.set_liveview_camera.assert_not_called()
    notify.assert_not_called()


async def test_switch_liveview_camera_rejects_single_camera_printer(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="X1C")
    client = _mock_client(connected=True, current=None, supported=[])

    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = client
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )

    assert response.status_code == 400
    pm.set_liveview_camera.assert_not_called()
    notify.assert_not_called()


async def test_switch_liveview_camera_returns_503_when_disconnected(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")

    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = None
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )
    assert response.status_code == 503
    notify.assert_not_called()

    disconnected_client = _mock_client(connected=False, current=4, supported=[4, 5])
    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = disconnected_client
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )
    assert response.status_code == 503
    notify.assert_not_called()

    connected_client = _mock_client(connected=True, current=4, supported=[4, 5])
    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = connected_client
        pm.set_liveview_camera.return_value = False
        response = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )
    assert response.status_code == 503
    notify.assert_not_called()


async def test_switch_liveview_camera_returns_404_for_missing_printer(async_client: AsyncClient):
    response = await async_client.post(
        "/api/v1/printers/999999/camera/liveview",
        json={"camera_id": 5},
    )
    assert response.status_code == 404


async def test_printer_status_exposes_liveview_fields(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    state = PrinterState(connected=True, current_liveview=5, support_liveview_cams=[4, 5])

    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.get_status.return_value = state
        pm.is_awaiting_plate_clear.return_value = False
        pm.get_queue_preheat.return_value = None
        pm.get_drying_targets.return_value = {}
        response = await async_client.get(f"/api/v1/printers/{printer.id}/status")

    assert response.status_code == 200
    body = response.json()
    assert body["current_liveview"] == 5
    assert body["support_liveview_cams"] == [4, 5]


async def test_switch_liveview_camera_enforces_printers_control_permission(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")

    # Enable auth and create an admin
    setup = await async_client.post(
        "/api/v1/auth/setup",
        json={"auth_enabled": True, "admin_username": "camadmin", "admin_password": "AdminPass1!"},
    )
    assert setup.status_code == 200
    admin_jwt = (
        await async_client.post("/api/v1/auth/login", json={"username": "camadmin", "password": "AdminPass1!"})
    ).json()["access_token"]

    # Viewer group: camera:view + printers:read, but NO printers:control
    viewer_group = (
        await async_client.post(
            "/api/v1/groups/",
            headers=_auth(admin_jwt),
            json={"name": "CamViewers", "permissions": ["camera:view", "printers:read"]},
        )
    ).json()["id"]
    await async_client.post(
        "/api/v1/users/",
        headers=_auth(admin_jwt),
        json={"username": "camviewer", "password": "UserPass1!", "role": "user", "group_ids": [viewer_group]},
    )
    viewer_jwt = (
        await async_client.post("/api/v1/auth/login", json={"username": "camviewer", "password": "UserPass1!"})
    ).json()["access_token"]

    # Operator group: has printers:control
    op_group = (
        await async_client.post(
            "/api/v1/groups/",
            headers=_auth(admin_jwt),
            json={"name": "CamOperators", "permissions": ["camera:view", "printers:read", "printers:control"]},
        )
    ).json()["id"]
    await async_client.post(
        "/api/v1/users/",
        headers=_auth(admin_jwt),
        json={"username": "camop", "password": "UserPass1!", "role": "user", "group_ids": [op_group]},
    )
    op_jwt = (
        await async_client.post("/api/v1/auth/login", json={"username": "camop", "password": "UserPass1!"})
    ).json()["access_token"]

    client = _mock_client(connected=True, current=4, supported=[4, 5])
    with (
        patch("backend.app.services.printer_manager.printer_manager") as pm,
        patch("backend.app.api.routes.camera.notify_liveview_camera_switched") as notify,
    ):
        pm.get_client.return_value = client
        pm.set_liveview_camera.return_value = True

        # Unauthenticated -> 401
        unauth = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            json={"camera_id": 5},
        )
        assert unauth.status_code == 401
        notify.assert_not_called()

        # Viewer without printers:control -> 403
        forbidden = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            headers=_auth(viewer_jwt),
            json={"camera_id": 5},
        )
        assert forbidden.status_code == 403
        pm.set_liveview_camera.assert_not_called()
        notify.assert_not_called()

        # Operator with printers:control -> 200
        allowed = await async_client.post(
            f"/api/v1/printers/{printer.id}/camera/liveview",
            headers=_auth(op_jwt),
            json={"camera_id": 5},
        )
        assert allowed.status_code == 200
        pm.set_liveview_camera.assert_called_once_with(printer.id, 5)
        notify.assert_called_once_with(printer.id)
