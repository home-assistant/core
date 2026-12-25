"""Test the SmartTub climate platform."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
import smarttub
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_ECO,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import trigger_update


@pytest.fixture(autouse=True)
def platforms() -> Generator[None]:
    """Limit the loaded platforms to climate."""
    with patch("homeassistant.components.smarttub.PLATFORMS", [Platform.CLIMATE]):
        yield


async def test_thermostat_state(
    setup_entry,
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    config_entry: MockConfigEntry,
) -> None:
    """Test the thermostat entity initial state and attributes."""
    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_thermostat_hvac_action_update(
    spa, spa_state, setup_entry, hass: HomeAssistant
) -> None:
    """Test the thermostat HVAC action transitions from heating to idle."""
    entity_id = f"climate.{spa.brand}_{spa.model}_thermostat"
    state = hass.states.get(entity_id)
    assert (
        state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.HEATING
    )

    spa_state.heater = "OFF"
    await trigger_update(hass)
    state = hass.states.get(entity_id)
    assert state.attributes[ClimateEntityStateAttribute.HVAC_ACTION] == HVACAction.IDLE


async def test_thermostat_set_temperature(
    spa, setup_entry, hass: HomeAssistant
) -> None:
    """Test setting the target temperature."""
    entity_id = f"climate.{spa.brand}_{spa.model}_thermostat"
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {TargetKey.ENTITY_ID: entity_id, ClimateServiceArgument.TEMPERATURE: 37},
        blocking=True,
    )
    spa.set_temperature.assert_called_with(37)


async def test_thermostat_set_preset_mode(
    spa, spa_state, setup_entry, hass: HomeAssistant
) -> None:
    """Test setting a preset mode updates state correctly."""
    entity_id = f"climate.{spa.brand}_{spa.model}_thermostat"
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_PRESET_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.PRESET_MODE: PRESET_ECO,
        },
        blocking=True,
    )
    spa.set_heat_mode.assert_called_with(smarttub.Spa.HeatMode.ECONOMY)

    spa_state.heat_mode = smarttub.Spa.HeatMode.ECONOMY
    await trigger_update(hass)
    state = hass.states.get(entity_id)
    assert state.attributes.get(ClimateEntityStateAttribute.PRESET_MODE) == PRESET_ECO


@pytest.mark.parametrize(
    "heat_mode",
    [
        pytest.param(smarttub.Spa.HeatMode.REST, id="rest"),
        pytest.param(smarttub.Spa.HeatMode.from_api("UNKNOWN"), id="unknown"),
    ],
)
async def test_thermostat_unmapped_heat_mode(
    spa,
    spa_state,
    setup_entry,
    hass: HomeAssistant,
    heat_mode: smarttub.Spa.HeatMode,
) -> None:
    """Test a heat mode without a preset reports no preset mode."""
    entity_id = f"climate.{spa.brand}_{spa.model}_thermostat"
    spa_state.heat_mode = heat_mode
    await trigger_update(hass)
    state = hass.states.get(entity_id)
    assert state.attributes[ClimateEntityStateAttribute.PRESET_MODE] is None


async def test_thermostat_api_error(spa, setup_entry, hass: HomeAssistant) -> None:
    """Test that an API error during update does not raise."""
    spa.get_status_full.side_effect = smarttub.APIError
    await trigger_update(hass)
    # should not fail
