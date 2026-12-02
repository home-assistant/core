"""Test the TCL Smart Home climate platform."""

from unittest.mock import AsyncMock

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry


async def test_climate_state_and_services(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
) -> None:
    """Test climate state and temperature/mode services."""
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, mock_loaded_entry.entry_id)
    climate = next(item for item in entities if item.domain == CLIMATE_DOMAIN)
    entity_id = climate.entity_id

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == HVACMode.COOL
    assert state.attributes.get(ATTR_TEMPERATURE) == 24

    mock_api.async_control = AsyncMock(return_value={})
    mock_api.async_get_status = AsyncMock(
        return_value={
            "powerSwitch": 1,
            "workMode": "4",
            "targetTemperature": 22,
            "currentTemperature": 25,
        }
    )

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.TEMPERATURE: 22,
            ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT,
        },
        blocking=True,
    )
    assert mock_api.async_control.await_count >= 1

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        {
            TargetKey.ENTITY_ID: entity_id,
            ClimateServiceArgument.HVAC_MODE: HVACMode.OFF,
        },
        blocking=True,
    )
    assert mock_api.async_control.await_count >= 2
