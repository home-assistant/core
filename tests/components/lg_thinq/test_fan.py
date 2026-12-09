"""Tests for the LG ThinQ fan platform."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

HOOD_FAN_ENTITY_ID = "fan.test_hood_hood"


@pytest.mark.parametrize("device_fixture", ["hood"])
async def test_fan_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    devices: AsyncMock,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.FAN]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("device_fixture", "service", "service_data", "expected_value"),
    [
        ("hood", FanService.TURN_ON, {}, 1),
        ("hood", FanService.TURN_OFF, {}, 0),
        ("hood", FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 100}, 5),
        ("hood", FanService.TURN_ON, {FanServiceArgument.PERCENTAGE: 60}, 3),
        ("hood", FanService.SET_PERCENTAGE, {FanServiceArgument.PERCENTAGE: 0}, 0),
    ],
)
async def test_fan_service_calls(
    hass: HomeAssistant,
    devices: AsyncMock,
    mock_thinq_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    service_data: dict,
    expected_value: int,
) -> None:
    """Test hood fan service calls post the correct speed values."""
    with patch("homeassistant.components.lg_thinq.PLATFORMS", [Platform.FAN]):
        await setup_integration(hass, mock_config_entry)

    coordinator = next(iter(mock_config_entry.runtime_data.coordinators.values()))
    coordinator.api.post = AsyncMock()

    await hass.services.async_call(
        FAN_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: HOOD_FAN_ENTITY_ID, **service_data},
        blocking=True,
    )

    coordinator.api.post.assert_awaited_once_with("fan_speed", expected_value)
