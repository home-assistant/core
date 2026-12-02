"""Test the TCL Smart Home climate platform."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.tcl_smart_home.climate import TCLClimate
from homeassistant.components.tcl_smart_home.const import DEFAULT_SCAN_INTERVAL_SECONDS
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er


async def test_climate_state_and_services(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test climate state and temperature/mode services."""
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_loaded_entry.entry_id
    )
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


async def test_climate_power_off_and_invalid_mode(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
    mock_api,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test power-off state and rejection of unsupported HVAC modes."""
    entities = er.async_entries_for_config_entry(
        entity_registry, mock_loaded_entry.entry_id
    )
    climate = next(item for item in entities if item.domain == CLIMATE_DOMAIN)
    entity_id = climate.entity_id

    mock_api.async_get_status = AsyncMock(
        return_value={
            "powerSwitch": 0,
            "workMode": "1",
            "targetTemperature": 24,
            "currentTemperature": "bad",
        }
    )
    freezer.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL_SECONDS))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == HVACMode.OFF

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            ClimateService.SET_HVAC_MODE,
            {
                TargetKey.ENTITY_ID: entity_id,
                ClimateServiceArgument.HVAC_MODE: HVACMode.HEAT_COOL,
            },
            blocking=True,
        )


async def test_climate_fan_mode_helpers(
    hass: HomeAssistant,
    mock_loaded_entry: MockConfigEntry,
) -> None:
    """Test fan mode helpers when a reviewed fan property is present."""
    fan_prop = {
        "identifier": "windSpeed",
        "accessMode": "rw",
        "dataType": {
            "mappingType": "enum",
            "type": "enum",
            "specs": {"1": "低风", "2": "中风", "3": "高风"},
        },
    }
    coordinator = mock_loaded_entry.runtime_data
    device_data = coordinator.get_device("tcl-device-1")
    assert device_data is not None
    device_data.model = {
        **device_data.model,
        "properties": [*device_data.model["properties"], fan_prop],
    }
    device_data.status = {**device_data.status, "windSpeed": "2"}

    def _climate_property(device, model_arg, role):
        mapping = {
            "power": next(
                prop
                for prop in model_arg["properties"]
                if prop["identifier"] == "powerSwitch"
            ),
            "mode": next(
                prop
                for prop in model_arg["properties"]
                if prop["identifier"] == "workMode"
            ),
            "target": next(
                prop
                for prop in model_arg["properties"]
                if prop["identifier"] == "targetTemperature"
            ),
            "fan": fan_prop,
        }
        return mapping.get(role)

    with patch(
        "homeassistant.components.tcl_smart_home.climate.climate_property",
        side_effect=_climate_property,
    ):
        entity = TCLClimate(coordinator, device_data)

    assert "中风" in entity.fan_modes
    assert entity.fan_mode == "中风"
    with patch.object(entity, "async_set_property", new_callable=AsyncMock) as mock_set:
        await entity.async_set_fan_mode("高风")
        mock_set.assert_awaited()
        await entity.async_set_fan_mode("missing")
        assert mock_set.await_count == 1
