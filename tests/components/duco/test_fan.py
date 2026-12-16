"""Tests for the Duco fan platform."""

from unittest.mock import AsyncMock

from duco_connectivity import DucoConnectionError, DucoError, DucoRateLimitError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import async_fire_coordinator_update, setup_platform_integration

_FAN_ENTITY = "fan.living"


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_duco_client: AsyncMock,
) -> MockConfigEntry:
    """Set up only the fan platform for testing."""
    return await setup_platform_integration(hass, mock_config_entry, [Platform.FAN])


@pytest.mark.usefixtures("init_integration")
async def test_fan_entity_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that the fan entity is created with the correct state."""
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("service", "service_data", "expected_duco_state"),
    [
        (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 0}, "AUTO"),
        (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 33}, "CNT1"),
        (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 66}, "CNT2"),
        (FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 100}, "CNT3"),
        (FanService.SET_PRESET_MODE, {FanServiceArgument.PRESET_MODE: "auto"}, "AUTO"),
    ],
)
async def test_fan_set_state(
    hass: HomeAssistant,
    mock_duco_client: AsyncMock,
    service: str,
    service_data: dict,
    expected_duco_state: str,
) -> None:
    """Test that fan service calls map to the correct Duco ventilation state."""
    await hass.services.async_call(
        FAN_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: _FAN_ENTITY, **service_data},
        blocking=True,
    )

    mock_duco_client.async_set_ventilation_state.assert_awaited_once_with(
        1, expected_duco_state
    )
    mock_duco_client.async_get_node_info.assert_awaited_once_with(1)
    assert mock_duco_client.async_get_nodes.await_count == 1


@pytest.mark.usefixtures("init_integration")
@pytest.mark.parametrize(
    ("exception", "match"),
    [
        (DucoConnectionError("Connection refused"), "Failed to set ventilation state"),
        (DucoError("Unexpected error"), "Failed to set ventilation state"),
        (DucoRateLimitError(), "daily write limit"),
    ],
)
async def test_fan_set_state_error(
    hass: HomeAssistant,
    mock_duco_client: AsyncMock,
    exception: Exception,
    match: str,
) -> None:
    """Test that a HomeAssistantError is raised on API failure."""
    mock_duco_client.async_set_ventilation_state = AsyncMock(side_effect=exception)

    with pytest.raises(HomeAssistantError, match=match):
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.SET_PERCENTAGE,
            {TargetKey.ENTITY_ID: _FAN_ENTITY, FanServiceArgument.PERCENTAGE: 100},
            blocking=True,
        )


@pytest.mark.usefixtures("init_integration")
async def test_coordinator_update_marks_unavailable(
    hass: HomeAssistant,
    mock_duco_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that entities become unavailable when the coordinator fails."""
    mock_duco_client.async_get_nodes = AsyncMock(
        side_effect=DucoConnectionError("offline")
    )

    await async_fire_coordinator_update(hass, freezer)

    state = hass.states.get(_FAN_ENTITY)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
