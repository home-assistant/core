"""Test water heater trigger."""

from pytest_homeassistant.components.common import (
    TargetSupport,
    arm_trigger,
    parametrize_numerical_attribute_changed_trigger_states,
    parametrize_numerical_attribute_crossed_threshold_trigger_states,
    parametrize_trigger_states,
)
from pytest_homeassistant.components.trigger import EntityTriggerTests

from homeassistant.components.water_heater import (
    STATE_ECO,
    STATE_ELECTRIC,
    STATE_GAS,
    STATE_HEAT_PUMP,
    STATE_HIGH_DEMAND,
    STATE_PERFORMANCE,
    WaterHeaterCapabilityAttribute,
    WaterHeaterStateAttribute,
)
from homeassistant.components.water_heater.trigger import TRIGGERS
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey, UnitOfTemperature
from homeassistant.core import HomeAssistant

ALL_ON_STATES = [
    STATE_ECO,
    STATE_ELECTRIC,
    STATE_GAS,
    STATE_HEAT_PUMP,
    STATE_HIGH_DEMAND,
    STATE_ON,
    STATE_PERFORMANCE,
]

ALL_STATES = [STATE_OFF, *ALL_ON_STATES]


_WATER_HEATER_UNIT_ATTRIBUTES = {
    WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS
}
_CHANGED_THRESHOLD = {"threshold": {"type": "any"}}
_CROSSED_THRESHOLD = {
    "threshold": {
        "type": "above",
        "value": {"number": 20, "unit_of_measurement": UnitOfTemperature.CELSIUS},
    }
}


class TestWaterHeaterTriggers(EntityTriggerTests):
    """Test the water heater triggers."""

    TRIGGERS = TRIGGERS
    TARGET_SUPPORT = {
        "operation_mode_changed": TargetSupport.STANDARD,
        "target_temperature_changed": TargetSupport.STANDARD,
        "target_temperature_crossed_threshold": TargetSupport.STANDARD,
        "turned_off": TargetSupport.STANDARD,
        "turned_on": TargetSupport.STANDARD,
    }
    TRIGGER_OPTIONS = [
        ("water_heater.turned_off", {}, True, True),
        ("water_heater.turned_on", {}, True, True),
        (
            "water_heater.operation_mode_changed",
            {"operation_mode": [STATE_ECO]},
            True,
            True,
        ),
        (
            "water_heater.target_temperature_changed",
            _CHANGED_THRESHOLD,
            False,
            False,
        ),
        (
            "water_heater.target_temperature_crossed_threshold",
            _CROSSED_THRESHOLD,
            True,
            True,
        ),
    ]
    TRIGGER_STATES = {
        "water_heater": [
            *(
                param
                for mode in ALL_STATES
                for param in parametrize_trigger_states(
                    trigger="water_heater.operation_mode_changed",
                    trigger_options={"operation_mode": [mode]},
                    target_states=[mode],
                    other_states=[s for s in ALL_STATES if s != mode],
                )
            ),
            *parametrize_trigger_states(
                trigger="water_heater.operation_mode_changed",
                trigger_options={"operation_mode": [STATE_ECO, STATE_ELECTRIC]},
                target_states=[STATE_ECO, STATE_ELECTRIC],
                other_states=[
                    s for s in ALL_STATES if s not in (STATE_ECO, STATE_ELECTRIC)
                ],
            ),
            *parametrize_trigger_states(
                trigger="water_heater.turned_off",
                target_states=[STATE_OFF],
                other_states=ALL_ON_STATES,
            ),
            *parametrize_trigger_states(
                trigger="water_heater.turned_on",
                target_states=ALL_ON_STATES,
                other_states=[STATE_OFF],
            ),
            *parametrize_numerical_attribute_changed_trigger_states(
                "water_heater.target_temperature_changed",
                STATE_ECO,
                WaterHeaterStateAttribute.TARGET_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
            *parametrize_numerical_attribute_crossed_threshold_trigger_states(
                "water_heater.target_temperature_crossed_threshold",
                STATE_ECO,
                WaterHeaterStateAttribute.TARGET_TEMPERATURE,
                threshold_unit=UnitOfTemperature.CELSIUS,
                unit_attributes=_WATER_HEATER_UNIT_ATTRIBUTES,
                attribute_required=True,
            ),
        ],
    }


async def test_water_heater_target_temperature_trigger_temperature_unit(
    hass: HomeAssistant,
) -> None:
    """Test the trigger uses the temperature_unit attribute, not the system unit."""
    calls: list[str] = []
    entity_id = "water_heater.test"

    # The system unit is °C, the entity reports in °F
    hass.states.async_set(
        entity_id,
        STATE_ECO,
        {
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 70,
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()

    await arm_trigger(
        hass,
        "water_heater.target_temperature_crossed_threshold",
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
        STATE_ECO,
        {
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 72,
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 0

    # 80°F = 26.7°C, above 25°C - should trigger
    hass.states.async_set(
        entity_id,
        STATE_ECO,
        {
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 80,
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        },
    )
    await hass.async_block_till_done()
    assert len(calls) == 1
