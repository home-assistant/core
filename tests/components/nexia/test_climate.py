"""Tests for the nexia climate platform."""

from typing import Any
from unittest.mock import call

from nexia.const import (
    HOLD_PERMANENT,
    OPERATION_MODE_AUTO,
    OPERATION_MODE_COOL,
    OPERATION_MODE_HEAT,
)
from nexia.home import NexiaHome
import pytest

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.nexia.const import DOMAIN
from homeassistant.components.nexia.services import NexiaService, NexiaServiceArgument
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from .conftest import setup_integration

ENTITY_ID = "climate.nick_office_nick_office"


async def test_climate_zones(hass: HomeAssistant, patch_nexia_home: NexiaHome) -> None:
    """Test creation climate zones."""

    await setup_integration(hass, patch_nexia_home)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == HVACMode.HEAT_COOL
    expected_attributes = {
        "attribution": "Data provided by Trane Technologies",
        "current_humidity": 52.0,
        "current_temperature": 22.8,
        "dehumidify_setpoint": 45.0,
        "fan_mode": "Auto",
        "fan_modes": ["Auto", "On", "Circulate"],
        "friendly_name": "Nick Office",
        "humidity": 45.0,
        "hvac_action": "cooling",
        "hvac_modes": ["off", "auto", "heat_cool", "heat", "cool"],
        "max_humidity": 65.0,
        "max_temp": 37.2,
        "min_humidity": 35.0,
        "min_temp": 12.8,
        "preset_mode": "None",
        "preset_modes": ["None", "Home", "Away", "Sleep"],
        "supported_features": 415,
        "target_temp_high": 26.1,
        "target_temp_low": 17.2,
        "target_temp_step": 1.0,
        "temperature": None,
    }
    # Only test for a subset of attributes in case
    # HA changes the implementation and a new one appears
    for key, value in expected_attributes.items():
        assert state.attributes[key] == value, f"key = {key}"

    state = hass.states.get("climate.kitchen_kitchen")
    assert state is not None
    assert state.state == HVACMode.HEAT_COOL

    expected_attributes = {
        "attribution": "Data provided by Trane Technologies",
        "current_humidity": 36.0,
        "current_temperature": 25.0,
        "dehumidify_setpoint": 50.0,
        "fan_mode": "Auto",
        "fan_modes": ["Auto", "On", "Circulate"],
        "friendly_name": "Kitchen",
        "humidity": 50.0,
        "hvac_action": "idle",
        "hvac_modes": ["off", "auto", "heat_cool", "heat", "cool"],
        "max_humidity": 65.0,
        "max_temp": 37.2,
        "min_humidity": 35.0,
        "min_temp": 12.8,
        "preset_mode": "None",
        "preset_modes": ["None", "Home", "Away", "Sleep"],
        "supported_features": 415,
        "target_temp_high": 26.1,
        "target_temp_low": 17.2,
        "target_temp_step": 1.0,
        "temperature": None,
    }

    # Only test for a subset of attributes in case
    # HA changes the implementation and a new one appears
    for key, value in expected_attributes.items():
        assert state.attributes[key] == value, f"key = {key}"


@pytest.mark.parametrize(
    ("service_data", "expected_hold_calls", "expected_set_mode_calls"),
    [
        pytest.param(
            {NexiaServiceArgument.RUN_MODE: HOLD_PERMANENT}, 1, [], id="run_mode_only"
        ),
        pytest.param(
            {NexiaServiceArgument.HVAC_MODE: HVACMode.COOL},
            0,
            [call(mode=OPERATION_MODE_COOL)],
            id="hvac_mode_only",
        ),
        pytest.param(
            {
                NexiaServiceArgument.RUN_MODE: HOLD_PERMANENT,
                NexiaServiceArgument.HVAC_MODE: HVACMode.COOL,
            },
            1,
            [call(mode=OPERATION_MODE_COOL)],
            id="both",
        ),
    ],
)
async def test_set_hvac_run_mode(
    hass: HomeAssistant,
    patch_nexia_home: NexiaHome,
    service_data: dict[str, Any],
    expected_hold_calls: int,
    expected_set_mode_calls: list[Any],
) -> None:
    """Test the set_hvac_run_mode action with either field left out."""
    await setup_integration(hass, patch_nexia_home)
    zone = patch_nexia_home.get_thermostat_by_id(2000000).get_zone_by_id(100)

    await hass.services.async_call(
        DOMAIN,
        NexiaService.SET_HVAC_RUN_MODE,
        {TargetKey.ENTITY_ID: ENTITY_ID, **service_data},
        blocking=True,
    )

    assert zone.set_permanent_hold.call_count == expected_hold_calls
    assert zone.set_mode.call_args_list == expected_set_mode_calls


@pytest.mark.parametrize(
    ("requested_mode", "target", "expected_heat", "expected_cool"),
    [
        pytest.param(OPERATION_MODE_HEAT, 15, 59, 62, id="heat"),
        pytest.param(OPERATION_MODE_COOL, 15, 56, 59, id="cool"),
        # 14 °C is 57.2 °F, next to the 55 °F lower limit
        pytest.param(OPERATION_MODE_HEAT, 14, 57.2, 60.2, id="heat_near_min"),
        pytest.param(OPERATION_MODE_COOL, 14, 55, 58, id="cool_near_min"),
        # 37 °C is 98.6 °F, next to the 99 °F upper limit
        pytest.param(OPERATION_MODE_HEAT, 37, 96, 99, id="heat_near_max"),
        pytest.param(OPERATION_MODE_COOL, 37, 95.6, 98.6, id="cool_near_max"),
    ],
)
async def test_set_same_low_and_high_temperature_again(
    hass: HomeAssistant,
    patch_nexia_home: NexiaHome,
    requested_mode: str,
    target: float,
    expected_heat: float,
    expected_cool: float,
) -> None:
    """Test sending the same target as low and high keeps the mode's setpoint.

    The setpoint the mode uses is already at the target, as after the first
    call, so the deadband must move the other setpoint, not this one.
    """
    await setup_integration(hass, patch_nexia_home)
    zone = patch_nexia_home.get_thermostat_by_id(2000000).get_zone_by_id(100)
    zone.is_in_permanent_hold.return_value = False
    zone.get_requested_mode.return_value = requested_mode
    zone.get_heating_setpoint.return_value = expected_heat
    zone.get_cooling_setpoint.return_value = expected_cool

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TARGET_TEMP_LOW: target,
            ClimateServiceArgument.TARGET_TEMP_HIGH: target,
        },
        blocking=True,
    )

    zone.set_heat_cool_temp.assert_called_once()
    assert zone.set_heat_cool_temp.call_args.kwargs == {
        "heat_temperature": pytest.approx(expected_heat),
        "cool_temperature": pytest.approx(expected_cool),
        "set_temperature": None,
    }


@pytest.mark.parametrize(
    ("current_heat", "expected_heat", "expected_cool"),
    [
        # 20 °C is 68 °F and 21 °C is 69.8 °F, 3 °F deadband
        pytest.param(60, 68, 71, id="new_low_moves_high"),
        pytest.param(68, 66.8, 69.8, id="new_high_moves_low"),
    ],
)
async def test_set_low_and_high_temperature_within_deadband(
    hass: HomeAssistant,
    patch_nexia_home: NexiaHome,
    current_heat: float,
    expected_heat: float,
    expected_cool: float,
) -> None:
    """Test a low and high target closer than the deadband are spread apart."""
    await setup_integration(hass, patch_nexia_home)
    zone = patch_nexia_home.get_thermostat_by_id(2000000).get_zone_by_id(100)
    zone.get_heating_setpoint.return_value = current_heat
    zone.get_cooling_setpoint.return_value = 75

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 21,
        },
        blocking=True,
    )

    zone.set_heat_cool_temp.assert_called_once()
    assert zone.set_heat_cool_temp.call_args.kwargs == {
        "heat_temperature": pytest.approx(expected_heat),
        "cool_temperature": pytest.approx(expected_cool),
        "set_temperature": None,
    }


async def test_set_same_low_and_high_temperature_in_auto(
    hass: HomeAssistant, patch_nexia_home: NexiaHome
) -> None:
    """Test the same low and high target in auto keeps the existing fix-up."""
    await setup_integration(hass, patch_nexia_home)
    zone = patch_nexia_home.get_thermostat_by_id(2000000).get_zone_by_id(100)
    zone.is_in_permanent_hold.return_value = False
    zone.get_requested_mode.return_value = OPERATION_MODE_AUTO
    zone.get_heating_setpoint.return_value = 68
    zone.get_cooling_setpoint.return_value = 75

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        ClimateService.SET_TEMPERATURE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            ClimateServiceArgument.TARGET_TEMP_LOW: 20,
            ClimateServiceArgument.TARGET_TEMP_HIGH: 20,
        },
        blocking=True,
    )

    # The heat setpoint is unchanged, so the new cool setpoint wins
    zone.set_heat_cool_temp.assert_called_once()
    assert zone.set_heat_cool_temp.call_args.kwargs == {
        "heat_temperature": pytest.approx(65),
        "cool_temperature": pytest.approx(68),
        "set_temperature": None,
    }
