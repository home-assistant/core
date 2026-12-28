"""Test Lutron fan platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er


@pytest.fixture(autouse=True)
def setup_platforms():
    """Patch PLATFORMS for all tests in this file."""
    with patch("homeassistant.components.lutron.PLATFORMS", [Platform.FAN]):
        yield


async def test_fan_setup(
    hass: HomeAssistant,
    mock_lutron: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test fan setup."""
    mock_config_entry.add_to_hass(hass)

    fan = mock_lutron.areas[0].outputs[3]
    fan.level = 0
    fan.last_level.return_value = 0

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_fan_services(
    hass: HomeAssistant, mock_lutron: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test fan services."""
    mock_config_entry.add_to_hass(hass)

    fan = mock_lutron.areas[0].outputs[3]
    fan.level = 0
    fan.last_level.return_value = 0

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "fan.test_area_test_fan"

    # Turn on (defaults to medium - 67%)
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert fan.level == 67

    # Turn off
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_OFF,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )
    assert fan.level == 0

    # Set percentage
    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: entity_id, FanServiceArgument.PERCENTAGE: 33},
        blocking=True,
    )
    assert fan.level == 33


async def test_fan_update(
    hass: HomeAssistant, mock_lutron: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test fan state update."""
    mock_config_entry.add_to_hass(hass)

    fan = mock_lutron.areas[0].outputs[3]
    fan.level = 0
    fan.last_level.return_value = 0

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = "fan.test_area_test_fan"
    assert hass.states.get(entity_id).state == STATE_OFF

    # Simulate update
    fan.last_level.return_value = 100
    callback = fan.subscribe.call_args[0][0]
    callback(fan, None, None, None)
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == STATE_ON
    assert (
        hass.states.get(entity_id).attributes[FanEntityStateAttribute.PERCENTAGE] == 100
    )
