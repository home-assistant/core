"""Integration-style tests for Prana fans."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.fan import (
    DOMAIN as FAN_DOMAIN,
    FanService,
    FanServiceArgument,
)
from homeassistant.components.prana.fan import PRANA_SPEED_MULTIPLIER
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util.percentage import percentage_to_ranged_value

from . import NEO_FIXTURES, async_init_integration

FAN_TEST_CASES = [
    ("supply", False, "supply"),
    ("extract", False, "extract"),
    ("supply", True, "bounded"),
    ("extract", True, "bounded"),
]


async def _async_setup_fan_entity(
    hass: HomeAssistant,
    mock_prana_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    type_key: str,
    is_bound_mode: bool,
) -> tuple[str, Any]:
    """Set up a Prana fan entity for service tests."""
    mock_prana_api.get_state.return_value.bound = is_bound_mode
    fan_mock_state = getattr(
        mock_prana_api.get_state.return_value,
        "bounded" if is_bound_mode else type_key,
    )

    await async_init_integration(hass, mock_config_entry)

    unique_id = f"{mock_config_entry.unique_id}_{type_key}"
    target = entity_registry.async_get_entity_id(FAN_DOMAIN, "prana", unique_id)

    assert target, f"Entity with unique_id {unique_id} not found"

    return target, fan_mock_state


async def test_fans(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    mock_prana_api: AsyncMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Prana fans snapshot."""
    with patch("homeassistant.components.prana.PLATFORMS", [Platform.FAN]):
        await async_init_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.parametrize(
    ("type_key", "is_bound_mode", "expected_api_key"),
    FAN_TEST_CASES,
)
async def test_fans_turn_on_off(
    hass: HomeAssistant,
    mock_prana_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    type_key: str,
    is_bound_mode: bool,
    expected_api_key: str,
) -> None:
    """Test turning Prana fans on and off."""
    target, fan_mock_state = await _async_setup_fan_entity(
        hass,
        mock_prana_api,
        mock_config_entry,
        entity_registry,
        type_key,
        is_bound_mode,
    )

    fan_mock_state.is_on = True
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_OFF,
        {TargetKey.ENTITY_ID: target},
        blocking=True,
    )
    mock_prana_api.set_speed_is_on.assert_called_with(False, expected_api_key)
    mock_prana_api.reset_mock()

    fan_mock_state.is_on = False
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.TURN_ON,
        {TargetKey.ENTITY_ID: target},
        blocking=True,
    )
    mock_prana_api.set_speed_is_on.assert_called_with(True, expected_api_key)


@pytest.mark.parametrize(
    ("type_key", "is_bound_mode", "expected_api_key"),
    FAN_TEST_CASES,
)
async def test_fans_set_percentage(
    hass: HomeAssistant,
    mock_prana_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    type_key: str,
    is_bound_mode: bool,
    expected_api_key: str,
) -> None:
    """Test setting the Prana fan percentage."""
    target, fan_mock_state = await _async_setup_fan_entity(
        hass,
        mock_prana_api,
        mock_config_entry,
        entity_registry,
        type_key,
        is_bound_mode,
    )

    fan_mock_state.is_on = True
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: target, FanServiceArgument.PERCENTAGE: 50},
        blocking=True,
    )
    expected_speed = (
        round(percentage_to_ranged_value((1, fan_mock_state.max_speed), 50))
        * PRANA_SPEED_MULTIPLIER
    )
    mock_prana_api.set_speed.assert_called_once_with(
        expected_speed,
        expected_api_key,
    )
    mock_prana_api.reset_mock()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: target, FanServiceArgument.PERCENTAGE: 0},
        blocking=True,
    )
    mock_prana_api.set_speed_is_on.assert_called_with(False, expected_api_key)


@pytest.mark.parametrize(
    ("percentage", "expected_step"),
    [
        (1, 1),  # any non-zero percentage turns the fan on at least at step 1
        (16, 1),
        (17, 1),  # UI-displayed value for step 1 of 6 (16.67% rounded up)
        (33, 2),
        (50, 3),
        (66, 4),
        (67, 4),  # UI-displayed value for step 4 of 6 (66.67% rounded up)
        (83, 5),
        (100, 6),
    ],
)
async def test_fans_percentage_maps_to_nearest_step(
    hass: HomeAssistant,
    mock_prana_api: AsyncMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    percentage: int,
    expected_step: int,
) -> None:
    """Test that displayed percentages map back to the same speed step.

    A 6-step fan reports step 4 as 66.67%, which the UI displays as 67%.
    Sending that displayed value back must select step 4 again, not step 5.
    """
    mock_prana_api.get_state.return_value.supply.max_speed = 6
    target, fan_mock_state = await _async_setup_fan_entity(
        hass,
        mock_prana_api,
        mock_config_entry,
        entity_registry,
        "supply",
        False,
    )

    fan_mock_state.is_on = True
    await hass.async_block_till_done()

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PERCENTAGE,
        {TargetKey.ENTITY_ID: target, FanServiceArgument.PERCENTAGE: percentage},
        blocking=True,
    )
    mock_prana_api.set_speed.assert_called_once_with(
        expected_step * PRANA_SPEED_MULTIPLIER,
        "supply",
    )


@pytest.mark.parametrize(
    ("type_key", "is_bound_mode", "expected_api_key"),
    FAN_TEST_CASES,
)
async def test_fans_set_preset_mode(
    hass: HomeAssistant,
    mock_prana_api: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    type_key: str,
    is_bound_mode: bool,
    expected_api_key: str,
) -> None:
    """Test setting the Prana fan preset mode."""
    target, _ = await _async_setup_fan_entity(
        hass,
        mock_prana_api,
        mock_config_entry,
        entity_registry,
        type_key,
        is_bound_mode,
    )

    await hass.services.async_call(
        FAN_DOMAIN,
        FanService.SET_PRESET_MODE,
        {TargetKey.ENTITY_ID: target, FanServiceArgument.PRESET_MODE: "night"},
        blocking=True,
    )
    mock_prana_api.set_switch.assert_called_with("night", True)


async def test_fan_percentage_clamped_above_max_speed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_prana_api: AsyncMock,
) -> None:
    """Test a motor reporting a speed above its max is shown as 100%."""
    state = mock_prana_api.get_state.return_value
    state.bound = False
    state.supply.speed = state.supply.max_speed + 1

    with patch("homeassistant.components.prana.PLATFORMS", [Platform.FAN]):
        await async_init_integration(hass, mock_config_entry)

    supply_fan = hass.states.get("fan.prana_recuperator_supply_fan")
    assert supply_fan.attributes["percentage"] == 100


@NEO_FIXTURES
async def test_fan_neo_has_no_boost_preset(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_prana_api: AsyncMock,
) -> None:
    """Test Prana Neo fans only offer the night preset (no boost)."""
    with patch("homeassistant.components.prana.PLATFORMS", [Platform.FAN]):
        await async_init_integration(hass, mock_config_entry)

    for entity_id in ("fan.prana_neo_supply_fan", "fan.prana_neo_extract_fan"):
        assert hass.states.get(entity_id).attributes["preset_modes"] == ["night"]
