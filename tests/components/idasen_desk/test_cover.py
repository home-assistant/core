"""Test the IKEA Idasen Desk cover."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

from bleak.exc import BleakError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.cover import (
    DOMAIN as COVER_DOMAIN,
    CoverEntityStateAttribute,
    CoverService,
    CoverServiceArgument,
    CoverState,
)
from homeassistant.const import STATE_UNAVAILABLE, EntityStateAttribute
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import UPDATE_DEBOUNCE_TIME, init_integration


async def test_cover_available(
    hass: HomeAssistant, mock_desk_api: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    """Test cover available property."""
    entity_id = "cover.test"
    await init_integration(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 60
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    mock_desk_api.connect = AsyncMock()
    mock_desk_api.is_connected = False
    mock_desk_api.trigger_update_callback(None)

    freezer.tick(UPDATE_DEBOUNCE_TIME)
    async_fire_time_changed(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("service", "service_data", "expected_state", "expected_position"),
    [
        (
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 100},
            CoverState.OPEN,
            100,
        ),
        (
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 0},
            CoverState.CLOSED,
            0,
        ),
        (CoverService.OPEN, {}, CoverState.OPEN, 100),
        (CoverService.CLOSE, {}, CoverState.CLOSED, 0),
        (CoverService.STOP, {}, CoverState.OPEN, 60),
    ],
)
async def test_cover_services(
    hass: HomeAssistant,
    mock_desk_api: MagicMock,
    service: str,
    service_data: dict[str, Any],
    expected_state: str,
    expected_position: int,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test cover services."""
    entity_id = "cover.test"
    await init_integration(hass)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == CoverState.OPEN
    assert state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 60
    await hass.services.async_call(
        COVER_DOMAIN,
        service,
        {"entity_id": entity_id, **service_data},
        blocking=True,
    )
    freezer.tick(UPDATE_DEBOUNCE_TIME)
    async_fire_time_changed(hass)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert (
        state.attributes[CoverEntityStateAttribute.CURRENT_POSITION]
        == expected_position
    )


@pytest.mark.parametrize(
    ("service", "service_data", "mock_method_name"),
    [
        (CoverService.SET_POSITION, {CoverServiceArgument.POSITION: 100}, "move_to"),
        (CoverService.OPEN, {}, "move_up"),
        (CoverService.CLOSE, {}, "move_down"),
        (CoverService.STOP, {}, "stop"),
    ],
)
async def test_cover_services_exception(
    hass: HomeAssistant,
    mock_desk_api: MagicMock,
    service: str,
    service_data: dict[str, Any],
    mock_method_name: str,
) -> None:
    """Test cover services exception handling."""
    entity_id = "cover.test"
    await init_integration(hass)
    fail_call = getattr(mock_desk_api, mock_method_name)
    fail_call.side_effect = BleakError()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            COVER_DOMAIN,
            service,
            {"entity_id": entity_id, **service_data},
            blocking=True,
        )
