"""Test climate trigger."""

from contextlib import AbstractContextManager, nullcontext as does_not_raise
from typing import Any

import probatio
import pytest
from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    other_states,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.climate.const import (
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate.trigger import CONF_HVAC_MODE, TRIGGERS
from homeassistant.const import CONF_OPTIONS, CONF_TARGET, TargetKey, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.trigger import async_validate_trigger_config

_CLIMATE_UNIT_ATTRIBUTES = {
    ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS
}
_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_HUMIDITY_CROSSED_THRESHOLD = {"threshold": {"type": "above", "value": {"number": 50}}}
_TEMPERATURE_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 20, "unit_of_measurement": UnitOfTemperature.CELSIUS},
    }
}


@pytest.mark.parametrize(
    ("trigger", "trigger_options", "expected_result"),
    [
        # Test validating climate.hvac_mode_changed
        # Valid configurations
        (
            "climate.hvac_mode_changed",
            {CONF_HVAC_MODE: ["heat", "cool"]},
            does_not_raise(),
        ),
        (
            "climate.hvac_mode_changed",
            {CONF_HVAC_MODE: "heat"},
            does_not_raise(),
        ),
        # Invalid configurations
        (
            "climate.hvac_mode_changed",
            # Empty hvac_mode list
            {CONF_HVAC_MODE: []},
            pytest.raises(probatio.Invalid),
        ),
        (
            "climate.hvac_mode_changed",
            # Missing CONF_HVAC_MODE
            {},
            pytest.raises(probatio.Invalid),
        ),
        (
            "climate.hvac_mode_changed",
            {CONF_HVAC_MODE: ["invalid_mode"]},
            pytest.raises(probatio.Invalid),
        ),
    ],
)
async def test_climate_trigger_validation(
    hass: HomeAssistant,
    trigger: str,
    trigger_options: dict[str, Any],
    expected_result: AbstractContextManager,
) -> None:
    """Test climate trigger config validation."""
    with expected_result:
        await async_validate_trigger_config(
            hass,
            [
                {
                    "platform": trigger,
                    CONF_TARGET: {TargetKey.ENTITY_ID: "climate.test_climate"},
                    CONF_OPTIONS: trigger_options,
                }
            ],
        )


class TestClimateTriggers(EntityTriggerTests):
    """Test the climate triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "hvac_mode_changed": TargetSupport.STANDARD,
        "started_cooling": TargetSupport.STANDARD,
        "started_drying": TargetSupport.STANDARD,
        "target_humidity_changed": TargetSupport.STANDARD,
        "target_humidity_crossed_threshold": TargetSupport.STANDARD,
        "target_temperature_changed": TargetSupport.STANDARD,
        "target_temperature_crossed_threshold": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
        "turned_on": TargetSupport.STANDARD,
        "started_heating": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("climate.started_cooling", {}, True, True),
        ("climate.started_drying", {}, True, True),
        ("climate.started_heating", {}, True, True),
        ("climate.turned_off", {}, True, True),
        ("climate.turned_on", {}, True, True),
        ("climate.hvac_mode_changed", {"hvac_mode": [HVACMode.HEAT]}, True, True),
        ("climate.target_humidity_changed", _CHANGED_THRESHOLD, False, False),
        (
            "climate.target_humidity_crossed_threshold",
            _HUMIDITY_CROSSED_THRESHOLD,
            True,
            True,
        ),
        ("climate.target_temperature_changed", _CHANGED_THRESHOLD, False, False),
        (
            "climate.target_temperature_crossed_threshold",
            _TEMPERATURE_CROSSED_THRESHOLD,
            True,
            True,
        ),
    ]
    TRIGGER_STATES = {
        "climate": [
            *parametrize_trigger_states(
                trigger="climate.hvac_mode_changed",
                trigger_options={CONF_HVAC_MODE: ["heat", "cool"]},
                target_states=[HVACMode.HEAT, HVACMode.COOL],
                other_states=other_states([HVACMode.HEAT, HVACMode.COOL]),
            ),
            *parametrize_trigger_states(
                trigger="climate.turned_off",
                target_states=[HVACMode.OFF],
                other_states=other_states(HVACMode.OFF),
            ),
            *parametrize_trigger_states(
                trigger="climate.turned_on",
                target_states=[
                    HVACMode.AUTO,
                    HVACMode.COOL,
                    HVACMode.DRY,
                    HVACMode.FAN_ONLY,
                    HVACMode.HEAT,
                    HVACMode.HEAT_COOL,
                ],
                other_states=[
                    HVACMode.OFF,
                ],
            ),
            *parametrize_numerical_attribute_changed_trigger_states(
                "climate.target_humidity_changed",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.TARGET_HUMIDITY,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_changed_trigger_states(
                "climate.target_temperature_changed",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.TARGET_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "climate.target_humidity_crossed_threshold",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.TARGET_HUMIDITY,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "climate.target_temperature_crossed_threshold",
                HVACMode.AUTO,
                ClimateEntityStateAttribute.TARGET_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_CLIMATE_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_trigger_states(
                trigger="climate.started_cooling",
                target_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING},
                    )
                ],
                other_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE},
                    )
                ],
            ),
            *parametrize_trigger_states(
                trigger="climate.started_drying",
                target_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.DRYING},
                    )
                ],
                other_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE},
                    )
                ],
            ),
            *parametrize_trigger_states(
                trigger="climate.started_heating",
                target_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING},
                    )
                ],
                other_states=[
                    (
                        HVACMode.AUTO,
                        {ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE},
                    )
                ],
            ),
        ],
    }


async def test_climate_target_temperature_trigger_temperature_unit(
    hass: HomeAssistant,
) -> None:
    """Test the trigger uses the temperature_unit attribute, not the system unit."""
    calls: list[str] = []
    entity_id = "climate.test"

    # The system unit is °C, the entity reports in °F
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 70,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "climate.target_temperature_crossed_threshold",
        {
            "threshold": {
                "type": "above",
                "value": {"number": 25, "unit_of_measurement": "°C"},
            }
        },
        {TargetKey.ENTITY_ID: [entity_id]},
        calls,
    )

    # 72°F = 22.2°C, below 25°C - should NOT trigger
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 72,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 80°F = 26.7°C, above 25°C - should trigger
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 80,
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
