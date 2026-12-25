"""Test the Helty Flow fan platform."""

from unittest.mock import AsyncMock, patch

from pyhelty import FanMode, HeltyError
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanEntityStateAttribute,
    FanService,
    FanServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import setup_integration
from .conftest import make_data

FAN_ENTITY = "fan.vmc_soggiorno"


async def test_all_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test all entities."""
    with patch("homeassistant.components.helty.PLATFORMS", [Platform.FAN]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_fan_preset_state(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the fan reports an active preset."""
    mock_helty_client.async_get_data.return_value = make_data(fan_mode=FanMode.NIGHT)
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(FAN_ENTITY)
    assert state.attributes[FanEntityStateAttribute.PRESET_MODE] == "night"
    assert state.attributes[FanEntityStateAttribute.PERCENTAGE] is None


async def test_fan_set_preset(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting a preset mode."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {TargetKey.ENTITY_ID: FAN_ENTITY, FanServiceArgument.PRESET_MODE: "boost"},
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.BOOST)


@pytest.mark.parametrize(
    ("percentage", "expected"),
    [(25, FanMode.LOW), (50, FanMode.MEDIUM), (75, FanMode.HIGH), (100, FanMode.MAX)],
)
async def test_fan_set_percentage(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    percentage: int,
    expected: FanMode,
) -> None:
    """Test mapping a percentage to a discrete speed."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: FAN_ENTITY, FanServiceArgument.PERCENTAGE: percentage},
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(expected)


async def test_fan_set_percentage_zero_turns_off(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setting 0% turns the fan off."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: FAN_ENTITY, FanServiceArgument.PERCENTAGE: 0},
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.OFF)


async def test_fan_turn_off_and_on(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning the fan off and back on."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_OFF,
        {TargetKey.ENTITY_ID: FAN_ENTITY},
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.OFF)

    await hass.services.async_call(
        FAN_DOMAIN, FanService.TURN_ON, {TargetKey.ENTITY_ID: FAN_ENTITY}, blocking=True
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.LOW)


async def test_fan_turn_on_with_percentage(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning on with an explicit percentage."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: FAN_ENTITY, FanServiceArgument.PERCENTAGE: 100},
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.MAX)


async def test_fan_turn_on_with_preset(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test turning on with an explicit preset."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {
            TargetKey.ENTITY_ID: FAN_ENTITY,
            FanServiceArgument.PRESET_MODE: "free_cooling",
        },
        blocking=True,
    )
    mock_helty_client.async_set_fan_mode.assert_awaited_with(FanMode.FREE_COOLING)


async def test_fan_set_mode_error(
    hass: HomeAssistant,
    mock_helty_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a device failure while setting the mode raises a HomeAssistantError."""
    await setup_integration(hass, mock_config_entry)

    mock_helty_client.async_set_fan_mode.side_effect = HeltyError

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            FAN_DOMAIN,
            FanService.SET_PRESET_MODE,
            {TargetKey.ENTITY_ID: FAN_ENTITY, FanServiceArgument.PRESET_MODE: "boost"},
            blocking=True,
        )
