"""Tests for Motionblinds BLE covers."""

from typing import Any
from unittest.mock import Mock

from motionblindsble.const import MotionBlindType, MotionRunningType
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_integration


@pytest.mark.usefixtures("motionblinds_ble_connect")
@pytest.mark.parametrize("blind_type", [MotionBlindType.VENETIAN])
@pytest.mark.parametrize(
    ("service", "method", "kwargs"),
    [
        (CoverService.OPEN, "open", {}),
        (CoverService.CLOSE, "close", {}),
        (CoverService.OPEN_TILT, "open_tilt", {}),
        (CoverService.CLOSE_TILT, "close_tilt", {}),
        (CoverService.SET_POSITION, "position", {CoverServiceArgument.POSITION: 5}),
        (
            CoverService.SET_TILT_POSITION,
            "tilt",
            {CoverServiceArgument.TILT_POSITION: 10},
        ),
        (CoverService.STOP, "stop", {}),
        (CoverService.STOP_TILT, "stop", {}),
    ],
)
async def test_cover_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_motion_device: Mock,
    name: str,
    service: str,
    method: str,
    kwargs: dict[str, Any],
) -> None:
    """Test cover service."""

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: f"cover.{name}", **kwargs},
        blocking=True,
    )
    getattr(mock_motion_device, method).assert_called_once()


@pytest.mark.usefixtures("motionblinds_ble_connect")
@pytest.mark.parametrize(
    ("running_type", "state"),
    [
        (None, "unknown"),
        (MotionRunningType.STILL, "unknown"),
        (MotionRunningType.OPENING, CoverState.OPENING),
        (MotionRunningType.CLOSING, CoverState.CLOSING),
    ],
)
async def test_cover_update_running(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_motion_device: Mock,
    name: str,
    running_type: str | None,
    state: str,
) -> None:
    """Test updating running status."""

    await setup_integration(hass, mock_config_entry)

    async_update_running = mock_motion_device.register_running_callback.call_args[0][0]

    async_update_running(running_type)
    assert hass.states.get(f"cover.{name}").state == state


@pytest.mark.usefixtures("motionblinds_ble_connect")
@pytest.mark.parametrize(
    ("position", "tilt", "state"),
    [
        (None, None, "unknown"),
        (0, 0, CoverState.OPEN),
        (50, 90, CoverState.OPEN),
        (100, 180, CoverState.CLOSED),
    ],
)
async def test_cover_update_position(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_motion_device: Mock,
    name: str,
    position: int,
    tilt: int,
    state: str,
) -> None:
    """Test updating cover position and tilt."""

    await setup_integration(hass, mock_config_entry)

    async_update_position = mock_motion_device.register_position_callback.call_args[0][
        0
    ]

    async_update_position(position, tilt)
    assert hass.states.get(f"cover.{name}").state == state
