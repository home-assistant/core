"""Test different accessory types: Thermostats."""

from typing import Any
from unittest.mock import patch

from pyhap.characteristic import Characteristic
from pyhap.connection import HAPConnectionHandle
from pyhap.const import HAP_REPR_AID, HAP_REPR_CHARS, HAP_REPR_IID, HAP_REPR_VALUE
import pytest
from pytest_homeassistant.common import (
    async_mock_service,
    setup_test_component_platform,
)

from homeassistant.components.climate import (
    DEFAULT_MAX_TEMP,
    DEFAULT_MIN_HUMIDITY,
    DEFAULT_MIN_TEMP,
    DOMAIN as CLIMATE_DOMAIN,
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_OFF,
    FAN_ON,
    SWING_BOTH,
    SWING_HORIZONTAL,
    SWING_OFF,
    ClimateEntity,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.homekit.accessories import HomeAccessory, HomeDriver
from homeassistant.components.homekit.climate_base import (
    FAN_STATE_ACTIVE,
    FAN_STATE_IDLE,
    FAN_STATE_INACTIVE,
)
from homeassistant.components.homekit.const import (
    ATTR_VALUE,
    CHAR_CURRENT_FAN_STATE,
    CHAR_ROTATION_SPEED,
    CHAR_SWING_MODE,
    CHAR_TARGET_FAN_STATE,
    DEFAULT_MAX_TEMP_WATER_HEATER,
    DEFAULT_MIN_TEMP_WATER_HEATER,
    PROP_MAX_VALUE,
    PROP_MIN_STEP,
    PROP_MIN_VALUE,
)
from homeassistant.components.homekit.type_heater_coolers import HeaterCooler
from homeassistant.components.homekit.type_thermostats import (
    HC_HEAT_COOL_AUTO,
    HC_HEAT_COOL_COOL,
    HC_HEAT_COOL_HEAT,
    HC_HEAT_COOL_OFF,
    Thermostat,
    WaterHeater,
)
from homeassistant.components.water_heater import (
    DOMAIN as WATER_HEATER_DOMAIN,
    WaterHeaterCapabilityAttribute,
    WaterHeaterEntity,
    WaterHeaterEntityFeature,
    WaterHeaterServiceArgument,
    WaterHeaterStateAttribute,
)
from homeassistant.const import (
    EVENT_HOMEASSISTANT_START,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, Event, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM


async def test_thermostat(hass: HomeAssistant, hk_driver, events: list[Event]) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.HEAT_COOL,
            HVACMode.FAN_ONLY,
            HVACMode.COOL,
            HVACMode.OFF,
            HVACMode.AUTO,
        ],
    }

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 1
    assert acc.category == 9  # Thermostat

    state = hass.states.get(entity_id)
    assert state
    assert acc.get_temperature_range(state) == (7.0, 35.0)
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 0
    assert acc.char_current_temp.value == 21.0
    assert acc.char_target_temp.value == 21.0
    assert acc.char_display_units.value == 0
    assert acc.char_cooling_thresh_temp is None
    assert acc.char_heating_thresh_temp is None
    assert acc.char_target_humidity is None
    assert acc.char_current_humidity is None

    assert acc.char_target_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_target_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_target_temp.properties[PROP_MIN_STEP] == 0.1

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.2,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 17.8,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.2
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_temp.value == 17.8
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 23.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_temp.value == 23.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.2,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 17.8,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.PREHEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.2
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_temp.value == 17.8
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.2,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 17.8,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.DEFROSTING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.2
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_temp.value == 17.8
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.FAN_ONLY,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 25.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 20.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 25.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 19.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 20.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 19.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 0
    assert acc.char_current_temp.value == 18.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 18.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 25.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 25.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 22.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.FAN_ONLY,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.FAN,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 22.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.DRY,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.DRYING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 22.0
    assert acc.char_display_units.value == 0

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")

    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]
    char_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 19.0,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert call_set_temperature
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TEMPERATURE] == 19.0
    assert acc.char_target_temp.value == 19.0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "TargetTemperature to 19.0°C"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heat_cool_iid,
                    HAP_REPR_VALUE: 2,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert not call_set_hvac_mode

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heat_cool_iid,
                    HAP_REPR_VALUE: 1,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    assert acc.char_target_heat_cool.value == 1
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "TargetHeatingCoolingState to 1"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heat_cool_iid,
                    HAP_REPR_VALUE: 3,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[1].data[TargetKey.ENTITY_ID] == entity_id
    assert (
        call_set_hvac_mode[1].data[ClimateServiceArgument.HVAC_MODE]
        == HVACMode.HEAT_COOL
    )
    assert acc.char_target_heat_cool.value == 3
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] == "TargetHeatingCoolingState to 3"


async def test_thermostat_auto(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.HEAT_COOL,
            HVACMode.FAN_ONLY,
            HVACMode.COOL,
            HVACMode.OFF,
            HVACMode.AUTO,
        ],
    }
    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 22.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 20.0
    assert acc.char_cooling_thresh_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 18.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 24.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 24.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 21.0
    assert acc.char_display_units.value == 0

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")

    char_heating_thresh_temp_iid = acc.char_heating_thresh_temp.to_HAP()[HAP_REPR_IID]
    char_cooling_thresh_temp_iid = acc.char_cooling_thresh_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heating_thresh_temp_iid,
                    HAP_REPR_VALUE: 20.0,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_cooling_thresh_temp_iid,
                    HAP_REPR_VALUE: 25.0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_temperature[0]
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 20.0
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 25.0
    assert acc.char_heating_thresh_temp.value == 20.0
    assert acc.char_cooling_thresh_temp.value == 25.0
    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE] == "CoolingThresholdTemperature to 25.0\u00b0C,"
        " HeatingThresholdTemperature to 20.0\u00b0C"
    )


async def test_thermostat_mode_and_temp_change(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory where the mode and temp change in the same call."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.HEAT_COOL,
            HVACMode.FAN_ONLY,
            HVACMode.COOL,
            HVACMode.OFF,
            HVACMode.AUTO,
        ],
    }
    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == HC_HEAT_COOL_COOL
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL
    assert acc.char_current_temp.value == 21.0
    assert acc.char_display_units.value == 0

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")

    char_heating_thresh_temp_iid = acc.char_heating_thresh_temp.to_HAP()[HAP_REPR_IID]
    char_cooling_thresh_temp_iid = acc.char_cooling_thresh_temp.to_HAP()[HAP_REPR_IID]
    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heating_thresh_temp_iid,
                    HAP_REPR_VALUE: 20.0,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_cooling_thresh_temp_iid,
                    HAP_REPR_VALUE: 25.0,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode[0]
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert (
        call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE]
        == HVACMode.HEAT_COOL
    )
    assert call_set_temperature[0]
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 20.0
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 25.0
    assert acc.char_heating_thresh_temp.value == 20.0
    assert acc.char_cooling_thresh_temp.value == 25.0
    assert len(events) == 2
    assert events[-2].data[ATTR_VALUE] == "TargetHeatingCoolingState to 3"
    assert (
        events[-1].data[ATTR_VALUE] == "TargetHeatingCoolingState to 3,"
        " CoolingThresholdTemperature to 25.0\u00b0C,"
        " HeatingThresholdTemperature to 20.0\u00b0C"
    )


async def test_thermostat_humidity(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly with humidity."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: 4,
    }
    # support_auto = True
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_humidity.value == 50
    assert acc.char_current_humidity.value == 50

    assert acc.char_target_humidity.properties[PROP_MIN_VALUE] == DEFAULT_MIN_HUMIDITY

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_HUMIDITY: 65,
            ClimateEntityStateAttribute.CURRENT_HUMIDITY: 40,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_humidity.value == 40
    assert acc.char_target_humidity.value == 65

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_HUMIDITY: 35,
            ClimateEntityStateAttribute.CURRENT_HUMIDITY: 70,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_humidity.value == 70
    assert acc.char_target_humidity.value == 35

    # Set from HomeKit
    call_set_humidity = async_mock_service(hass, CLIMATE_DOMAIN, "set_humidity")

    char_target_humidity_iid = acc.char_target_humidity.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidity_iid,
                    HAP_REPR_VALUE: 35,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_humidity[0]
    assert call_set_humidity[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_humidity[0].data[ClimateServiceArgument.HUMIDITY] == 35
    assert acc.char_target_humidity.value == 35
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "35%"


async def test_thermostat_humidity_with_target_humidity(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test accessory and HA updates with humidity without target.

    This test is for thermostats that do not support target humidity but
    have a current humidity sensor.
    """
    entity_id = "climate.test"

    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityStateAttribute.CURRENT_HUMIDITY: 40,
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 40
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityStateAttribute.CURRENT_HUMIDITY: 65,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_humidity.value == 65


async def test_thermostat_power_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: 4096,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 23.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
        ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT_COOL,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.HEAT,
            HVACMode.OFF,
        ],
    }
    # SUPPORT_ON_OFF = True
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 1

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 23.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 23.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 0

    # Set from HomeKit
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: 1,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    assert acc.char_target_heat_cool.value == 1
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "TargetHeatingCoolingState to 1"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: 2,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "TargetHeatingCoolingState to 2"
    assert acc.char_target_heat_cool.value == 2


async def test_thermostat_fahrenheit(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "climate.test"

    # support_ = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 75.2,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 68.1,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 71.6,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 73.4,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert acc.get_temperature_range(state) == (7.0, 35.0)
    assert acc.char_heating_thresh_temp.value == 20.1
    assert acc.char_cooling_thresh_temp.value == 24.0
    assert acc.char_current_temp.value == 23.0
    assert acc.char_target_temp.value == 22.0
    assert acc.char_display_units.value == 1

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")

    char_cooling_thresh_temp_iid = acc.char_cooling_thresh_temp.to_HAP()[HAP_REPR_IID]
    char_heating_thresh_temp_iid = acc.char_heating_thresh_temp.to_HAP()[HAP_REPR_IID]
    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_cooling_thresh_temp_iid,
                    HAP_REPR_VALUE: 23,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_temperature[0]
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 73.4
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 68.18
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "CoolingThresholdTemperature to 23°C"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heating_thresh_temp_iid,
                    HAP_REPR_VALUE: 22,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_temperature[1]
    assert call_set_temperature[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[1].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 73.4
    assert call_set_temperature[1].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 71.6
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "HeatingThresholdTemperature to 22°C"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 24.0,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert call_set_temperature[2]
    assert call_set_temperature[2].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[2].data[ClimateServiceArgument.TEMPERATURE] == 75.2
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] == "TargetTemperature to 24.0°C"


async def test_thermostat_fahrenheit_set_to_max_temp(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test the Home app can set a Fahrenheit thermostat to its own maximum."""
    entity_id = "climate.test"
    attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        ClimateEntityCapabilityAttribute.MIN_TEMP: 66,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 78,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 72,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
    }
    hass.states.async_set(entity_id, HVACMode.COOL, attrs)
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # 78 °F is 25.56 °C, which the Home app sends as 25.6 °C
    assert acc.char_target_temp.properties[PROP_MAX_VALUE] == 25.6
    assert acc.char_target_temp.properties[PROP_MIN_VALUE] == 18.9

    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")
    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 25.6,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()

    # 25.6 °C is 78.08 °F, which is clamped to the entity's maximum
    assert call_set_temperature
    assert call_set_temperature[0].data[ClimateServiceArgument.TEMPERATURE] == 78


async def test_thermostat_fahrenheit_range_against_max_keeps_deadband(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a range moved against a Fahrenheit maximum keeps its full deadband."""
    entity_id = "climate.test"
    attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        ClimateEntityCapabilityAttribute.MIN_TEMP: 50,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 78,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 75,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 68,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        ),
    }
    hass.states.async_set(entity_id, HVACMode.HEAT_COOL, attrs)
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == 25.6

    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")
    char_heating_thresh_temp_iid = acc.char_heating_thresh_temp.to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_heating_thresh_temp_iid,
                    HAP_REPR_VALUE: 25.6,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()

    # The low setpoint above the high one pushes the high to the maximum, and
    # the low stays a full 5 °C (9 °F) below half a degree under it, since the
    # native maximum shown as 78 °F can be up to half a degree lower.
    assert call_set_temperature
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 78
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 68.5


class NativeLimitClimate(ClimateEntity):
    """Climate entity with Celsius native limits that show rounded in °F."""

    _attr_name = "test"
    _attr_should_poll = False
    _attr_hvac_mode = HVACMode.HEAT_COOL
    _attr_hvac_modes = [HVACMode.HEAT_COOL, HVACMode.OFF]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_target_temperature_high = 24.0
    _attr_native_target_temperature_low = 20.0

    def __init__(self, min_temp: float, max_temp: float) -> None:
        """Initialize the entity with its native limits."""
        self._attr_min_temp = min_temp
        self._attr_max_temp = max_temp
        self.set_temperature_calls: list[dict[str, Any]] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Record the temperatures the action passes to the entity."""
        self.set_temperature_calls.append(kwargs)


@pytest.mark.parametrize(
    ("min_temp", "max_temp", "low", "char", "value"),
    [
        # 25.52 °C shows as 78 °F; the low setpoint is raised past the high one
        (10.0, 25.52, 20.0, "char_heating_thresh_temp", 25.6),
        # 15.58 °C shows as 60 °F; the high setpoint is lowered past the low one
        (15.58, 30.0, 20.0, "char_cooling_thresh_temp", 15.6),
        # 67.04-76.2 °F shows as 67.0-76.2 °F; the high setpoint is lowered past
        # the low one, in a range with little room for the deadband
        (19.4667, 24.5556, 24.5, "char_cooling_thresh_temp", 24.4),
    ],
)
async def test_thermostat_range_against_native_limit_keeps_deadband(
    hass: HomeAssistant,
    hk_driver,
    min_temp: float,
    max_temp: float,
    low: float,
    char: str,
    value: float,
) -> None:
    """Test a range against a rounded native limit keeps its deadband on the device."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity = NativeLimitClimate(min_temp, max_temp)
    entity._attr_native_target_temperature_low = low
    entity._attr_native_target_temperature_high = max(24.0, low + 0.1)
    # Show the limits to a tenth of a degree, as in °F with 0.1 precision
    entity._attr_precision = 0.1
    setup_test_component_platform(hass, CLIMATE_DOMAIN, [entity])
    assert await async_setup_component(
        hass, CLIMATE_DOMAIN, {CLIMATE_DOMAIN: {"platform": "test"}}
    )
    await hass.async_block_till_done()
    entity_id = entity.entity_id

    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    char_iid = getattr(acc, char).to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {HAP_REPR_AID: acc.aid, HAP_REPR_IID: char_iid, HAP_REPR_VALUE: value},
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()

    assert len(entity.set_temperature_calls) == 1
    call = entity.set_temperature_calls[0]
    high = call[ClimateServiceArgument.TARGET_TEMP_HIGH]
    low = call[ClimateServiceArgument.TARGET_TEMP_LOW]
    assert min_temp <= low < high <= max_temp
    assert high - low >= 5


async def test_thermostat_get_temperature_range(hass: HomeAssistant, hk_driver) -> None:
    """Test if temperature range is evaluated correctly."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 2, None)

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.MIN_TEMP: 20,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 25,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert acc.get_temperature_range(state) == (20, 25)

    acc._unit = UnitOfTemperature.FAHRENHEIT
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.MIN_TEMP: 60,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 70,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    # 60F is 15.56C, rounded inward to the 0.1 step so the slider cannot
    # go below the entity's own minimum
    assert acc.get_temperature_range(state) == (15.6, 21.1)

    # A range too narrow to hold a step keeps the exact limits instead
    # of expanding beyond them
    acc._unit = UnitOfTemperature.CELSIUS
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.MIN_TEMP: 20.11,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 20.14,
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert acc.get_temperature_range(state) == (20.11, 20.14)


async def test_thermostat_temperature_step_whole(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test climate device with single digit precision."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.TARGET_TEMP_STEP: 1,
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_temp.properties[PROP_MIN_STEP] == 0.1


async def test_thermostat_restore(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, hk_driver
) -> None:
    """Test setting up an entity from state in the event registry."""
    hass.set_state(CoreState.not_running)

    entity_registry.async_get_or_create(
        "climate", "generic", "1234", suggested_object_id="simple"
    )
    entity_registry.async_get_or_create(
        "climate",
        "generic",
        "9012",
        suggested_object_id="all_info_set",
        capabilities={
            ClimateEntityCapabilityAttribute.MIN_TEMP: 60,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 70,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT_COOL,
                HVACMode.OFF,
            ],
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        },
        supported_features=0,
        original_device_class="mock-device-class",
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START, {})
    await hass.async_block_till_done()

    entity_id = "climate.simple"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )

    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 2, None)
    assert acc.category == 9
    state = hass.states.get(entity_id)
    assert state
    assert acc.get_temperature_range(state) == (7, 35)
    assert set(acc.char_target_heat_cool.properties["ValidValues"].keys()) == {
        "cool",
        "heat",
        "heat_cool",
        "off",
    }

    entity_id = "climate.all_info_set"
    state = hass.states.get(entity_id)
    assert state

    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 3, None)
    assert acc.category == 9
    assert acc.get_temperature_range(state) == (60.0, 70.0)
    assert set(acc.char_target_heat_cool.properties["ValidValues"].keys()) == {
        "heat_cool",
        "off",
    }


async def test_thermostat_hvac_modes(hass: HomeAssistant, hk_driver) -> None:
    """Test if unsupported HVAC modes are deactivated in HomeKit."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [0, 1]
    assert acc.char_target_heat_cool.value == 0

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 0

    acc.char_target_heat_cool.set_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(2)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1


async def test_thermostat_hvac_modes_with_auto_heat_cool(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test we get heat cool over auto."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT_COOL,
                HVACMode.AUTO,
                HVACMode.HEAT,
                HVACMode.OFF,
            ],
        },
    )
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()

    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [0, 1, 3]
    assert acc.char_target_heat_cool.value == 0

    acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    acc.char_target_heat_cool.set_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(2)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: 3,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert (
        call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE]
        == HVACMode.HEAT_COOL
    )
    assert acc.char_target_heat_cool.value == 3


async def test_thermostat_hvac_modes_with_auto_no_heat_cool(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test we get auto when there is no heat cool."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.AUTO,
                HVACMode.HEAT,
                HVACMode.OFF,
            ],
        },
    )
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()

    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [0, 1, 3]
    assert acc.char_target_heat_cool.value == 1

    acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    acc.char_target_heat_cool.set_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(2)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: 3,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.AUTO
    assert acc.char_target_heat_cool.value == 3


async def test_thermostat_hvac_modes_with_auto_only(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if unsupported HVAC modes are deactivated in HomeKit."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.AUTO, HVACMode.OFF],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [0, 3]
    assert acc.char_target_heat_cool.value == 3

    acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(2)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_HEAT,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.AUTO


@pytest.mark.parametrize(
    ("initial_mode", "requested_mode", "expected_mode", "expected_notifications"),
    [
        pytest.param(
            HVACMode.OFF,
            1,
            HVACMode.AUTO,
            [(3, None), (3, "mock_addr")],
            id="heat-from-off",
        ),
        pytest.param(
            HVACMode.AUTO,
            1,
            HVACMode.AUTO,
            [(3, None)],
            id="heat-from-auto",
        ),
        pytest.param(
            HVACMode.OFF,
            2,
            HVACMode.AUTO,
            [(3, None), (3, "mock_addr")],
            id="cool-from-off",
        ),
        pytest.param(
            HVACMode.AUTO,
            2,
            HVACMode.AUTO,
            [(3, None)],
            id="cool-from-auto",
        ),
        pytest.param(
            HVACMode.OFF, 3, HVACMode.AUTO, [(3, "mock_addr")], id="supported-auto"
        ),
        pytest.param(
            HVACMode.AUTO, 0, HVACMode.OFF, [(0, "mock_addr")], id="supported-off"
        ),
    ],
)
async def test_thermostat_target_mode_correction_notifies_clients(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    initial_mode: HVACMode,
    requested_mode: int,
    expected_mode: HVACMode,
    expected_notifications: list[tuple[int, str | None]],
) -> None:
    """Notify the writing client when an unsupported mode is normalized."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        initial_mode,
        {ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.OFF, HVACMode.AUTO]},
    )
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    with patch.object(hk_driver, "publish") as publish:
        await hk_driver.async_set_characteristics(
            {
                HAP_REPR_CHARS: [
                    {
                        HAP_REPR_AID: acc.aid,
                        HAP_REPR_IID: acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID],
                        HAP_REPR_VALUE: requested_mode,
                    }
                ]
            },
            "mock_addr",
        )
        await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 1
    assert call_set_hvac_mode[0].data == {
        TargetKey.ENTITY_ID: entity_id,
        ClimateServiceArgument.HVAC_MODE: expected_mode,
    }
    assert [
        (
            notification.args[0][HAP_REPR_VALUE],
            notification.args[1].client_addr
            if isinstance(notification.args[1], HAPConnectionHandle)
            else notification.args[1],
        )
        for notification in publish.call_args_list
    ] == expected_notifications


async def test_thermostat_hvac_modes_with_heat_only(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test unsupported HVAC modes deactivated, siri calls convert to heat."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [HC_HEAT_COOL_OFF, HC_HEAT_COOL_HEAT]
    assert acc.char_target_heat_cool.allow_invalid_client_values is True
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT

    acc.char_target_heat_cool.set_value(HC_HEAT_COOL_HEAT)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(HC_HEAT_COOL_COOL)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(HC_HEAT_COOL_AUTO)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hass.async_block_till_done()
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT

    acc.char_target_heat_cool.client_update_value(HC_HEAT_COOL_OFF)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_OFF
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        },
    )
    await hass.async_block_till_done()

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT


async def test_thermostat_hvac_modes_with_cool_only(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test unsupported HVAC modes deactivated, siri calls convert to cool."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [HC_HEAT_COOL_OFF, HC_HEAT_COOL_COOL]
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    acc.char_target_heat_cool.set_value(HC_HEAT_COOL_COOL)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(HC_HEAT_COOL_AUTO)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(HC_HEAT_COOL_HEAT)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL


async def test_thermostat_hvac_modes_with_heat_cool_only(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test unsupported HVAC modes deactivated, siri converts to heat/cool."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 30,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [
        HC_HEAT_COOL_OFF,
        HC_HEAT_COOL_HEAT,
        HC_HEAT_COOL_COOL,
    ]
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    acc.char_target_heat_cool.set_value(HC_HEAT_COOL_COOL)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(HC_HEAT_COOL_AUTO)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_COOL

    acc.char_target_heat_cool.set_value(HC_HEAT_COOL_HEAT)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT
    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]
    char_target_heat_cool_iid = acc.char_target_heat_cool.to_HAP()[HAP_REPR_IID]
    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_heat_cool_iid,
                    HAP_REPR_VALUE: HC_HEAT_COOL_AUTO,
                },
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 200,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_hvac_mode
    assert call_set_hvac_mode[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT


async def test_thermostat_hvac_modes_without_off(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostat that has no off."""
    entity_id = "climate.test"

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.AUTO, HVACMode.HEAT],
        },
    )

    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    hap = acc.char_target_heat_cool.to_HAP()
    assert hap["valid-values"] == [1, 3]
    assert acc.char_target_heat_cool.value == 3

    acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 3

    acc.char_target_heat_cool.set_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(2)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(0)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1


async def test_thermostat_without_target_temp_only_range(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test a thermostat that only supports a range."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
    }

    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 22.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 20.0
    assert acc.char_cooling_thresh_temp.value == 22.0
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 18.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 24.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == 2
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 24.0
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 2
    assert acc.char_current_temp.value == 21.0
    assert acc.char_display_units.value == 0

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")

    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 17.0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_temperature[0]
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 12.0
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 17.0
    assert acc.char_target_temp.value == 17.0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "CoolingThresholdTemperature to 17.0°C"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 23.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 19.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_current_heat_cool.value == 0
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_temp.value == 21.0
    assert acc.char_display_units.value == 0

    # Set from HomeKit
    call_set_temperature = async_mock_service(hass, CLIMATE_DOMAIN, "set_temperature")

    char_target_temp_iid = acc.char_target_temp.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_temp_iid,
                    HAP_REPR_VALUE: 27.0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_temperature[0]
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 27.0
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 32.0
    assert acc.char_target_temp.value == 27.0
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "HeatingThresholdTemperature to 27.0°C"


async def test_water_heater(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 9  # Thermostat

    assert acc.char_current_heat_cool.value == 1  # Heat
    assert acc.char_target_heat_cool.value == 1  # Heat
    assert acc.char_current_temp.value == 50.0
    assert acc.char_target_temp.value == 50.0
    assert acc.char_display_units.value == 0

    assert (
        acc.char_target_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP_WATER_HEATER
    )
    assert (
        acc.char_target_temp.properties[PROP_MIN_VALUE] == DEFAULT_MIN_TEMP_WATER_HEATER
    )
    assert acc.char_target_temp.properties[PROP_MIN_STEP] == 0.1

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 56.0,
            WaterHeaterStateAttribute.CURRENT_TEMPERATURE: 35.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 56.0
    assert acc.char_current_temp.value == 35.0
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_display_units.value == 0

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1
    assert acc.char_current_heat_cool.value == 1

    # Set from HomeKit
    call_set_temperature = async_mock_service(
        hass, WATER_HEATER_DOMAIN, "set_temperature"
    )

    acc.char_target_temp.client_update_value(52.0)
    await hass.async_block_till_done()
    assert call_set_temperature
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[WaterHeaterServiceArgument.TEMPERATURE] == 52.0
    assert acc.char_target_temp.value == 52.0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == f"52.0{UnitOfTemperature.CELSIUS}"

    acc.char_target_heat_cool.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1

    with pytest.raises(ValueError):
        acc.char_target_heat_cool.set_value(3)
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == 1


async def test_water_heater_off_mode_on_off(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test water heater Off mode via ON_OFF feature."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: WaterHeaterEntityFeature.ON_OFF,
        },
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    # Verify Off is exposed as a valid mode
    valid_values = acc.char_target_heat_cool.properties.get("ValidValues", {})
    assert valid_values == {"Off": 0, "Heat": 1}

    # Set to Off from HomeKit
    call_turn_off = async_mock_service(hass, WATER_HEATER_DOMAIN, "turn_off")

    acc.char_target_heat_cool.client_update_value(0)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "off"

    # Set to Heat from HomeKit
    call_turn_on = async_mock_service(hass, WATER_HEATER_DOMAIN, "turn_on")

    acc.char_target_heat_cool.client_update_value(1)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "on"

    # Update HA state to off and verify HomeKit reflects it
    hass.states.async_set(
        entity_id,
        "off",
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: WaterHeaterEntityFeature.ON_OFF,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_OFF
    assert acc.char_current_heat_cool.value == HC_HEAT_COOL_OFF

    # Update HA state back to heat and verify HomeKit reflects it
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: WaterHeaterEntityFeature.ON_OFF,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_heat_cool.value == HC_HEAT_COOL_HEAT
    assert acc.char_current_heat_cool.value == HC_HEAT_COOL_HEAT


async def test_water_heater_off_mode_operation_mode(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test water heater Off mode via OPERATION_MODE feature."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: WaterHeaterEntityFeature.OPERATION_MODE,
            WaterHeaterCapabilityAttribute.OPERATION_LIST: ["off", "electric", "gas"],
        },
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    # Verify Off is exposed as a valid mode
    valid_values = acc.char_target_heat_cool.properties.get("ValidValues", {})
    assert valid_values == {"Off": 0, "Heat": 1}

    # Set to Off from HomeKit — should call set_operation_mode
    call_set_op = async_mock_service(hass, WATER_HEATER_DOMAIN, "set_operation_mode")

    acc.char_target_heat_cool.client_update_value(0)
    await hass.async_block_till_done()
    assert call_set_op
    assert call_set_op[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_op[0].data["operation_mode"] == "off"
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "off"

    # Set to Heat from HomeKit — should pick first non-off operation mode
    call_set_op.clear()

    acc.char_target_heat_cool.client_update_value(1)
    await hass.async_block_till_done()
    assert call_set_op
    assert call_set_op[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_op[0].data["operation_mode"] == "electric"
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "electric"


async def test_water_heater_no_off_mode(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test water heater without ON_OFF or OPERATION_MODE does not expose Off."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    valid_values = acc.char_target_heat_cool.properties.get("ValidValues", {})
    assert valid_values == {"Heat": 1}
    assert "Off" not in valid_values


async def test_water_heater_fahrenheit(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are update accordingly."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT},
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 131,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_temp.value == 55.0
    assert acc.char_current_temp.value == 50
    assert acc.char_display_units.value == 1

    # Set from HomeKit
    call_set_temperature = async_mock_service(
        hass, WATER_HEATER_DOMAIN, "set_temperature"
    )

    acc.char_target_temp.client_update_value(60)
    await hass.async_block_till_done()
    assert call_set_temperature
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[WaterHeaterServiceArgument.TEMPERATURE] == 140.0
    assert acc.char_target_temp.value == 60.0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "140.0°F"


async def test_water_heater_fahrenheit_set_to_max_temp(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test the Home app can set a Fahrenheit water heater to its own maximum."""
    entity_id = "water_heater.test"
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
            WaterHeaterCapabilityAttribute.MIN_TEMP: 110,
            WaterHeaterCapabilityAttribute.MAX_TEMP: 134,
            WaterHeaterStateAttribute.TARGET_TEMPERATURE: 120,
        },
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    # 134 °F is 56.67 °C, which the Home app sends as 56.7 °C
    assert acc.char_target_temp.properties[PROP_MAX_VALUE] == 56.7

    call_set_temperature = async_mock_service(
        hass, WATER_HEATER_DOMAIN, "set_temperature"
    )
    acc.char_target_temp.client_update_value(56.7)
    await hass.async_block_till_done()

    # 56.7 °C is 134.06 °F, which is clamped to the entity's maximum
    assert call_set_temperature
    assert call_set_temperature[0].data[WaterHeaterServiceArgument.TEMPERATURE] == 134


class NativeLimitWaterHeater(WaterHeaterEntity):
    """Water heater with Celsius native limits that show rounded in °F."""

    _attr_name = "test"
    _attr_should_poll = False
    _attr_supported_features = WaterHeaterEntityFeature.TARGET_TEMPERATURE
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_target_temperature = 50.0
    _attr_current_operation = "heat"
    _attr_operation_list = ["heat"]

    def __init__(self, min_temp: float, max_temp: float) -> None:
        """Initialize the entity with its native limits."""
        self._attr_min_temp = min_temp
        self._attr_max_temp = max_temp
        self.set_temperature_calls: list[dict[str, Any]] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Record the temperatures the action passes to the entity."""
        self.set_temperature_calls.append(kwargs)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # 65.52 °C shows as 150 °F, which the Home app sends as 65.6 °C
        (65.6, 65.52),
        # 40.02 °C shows as 104 °F, which the Home app sends as 40.0 °C
        (40.0, 40.02),
    ],
)
async def test_water_heater_set_to_native_limit(
    hass: HomeAssistant, hk_driver, value: float, expected: float
) -> None:
    """Test a write at a rounded limit stays within the water heater's native limit."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity = NativeLimitWaterHeater(40.02, 65.52)
    setup_test_component_platform(hass, WATER_HEATER_DOMAIN, [entity])
    assert await async_setup_component(
        hass, WATER_HEATER_DOMAIN, {WATER_HEATER_DOMAIN: {"platform": "test"}}
    )
    await hass.async_block_till_done()

    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity.entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.char_target_temp.properties[PROP_MIN_VALUE] == 40.0
    assert acc.char_target_temp.properties[PROP_MAX_VALUE] == 65.6

    acc.char_target_temp.client_update_value(value)
    await hass.async_block_till_done()

    assert len(entity.set_temperature_calls) == 1
    assert entity.set_temperature_calls[0][
        WaterHeaterServiceArgument.TEMPERATURE
    ] == pytest.approx(expected)


async def test_water_heater_get_temperature_range(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if temperature range is evaluated correctly."""
    entity_id = "water_heater.test"

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    await hass.async_block_till_done()
    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 2, None)

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            WaterHeaterCapabilityAttribute.MIN_TEMP: 20,
            WaterHeaterCapabilityAttribute.MAX_TEMP: 25,
        },
    )
    state = hass.states.get(entity_id)
    assert state
    await hass.async_block_till_done()
    assert acc.get_temperature_range(state) == (20, 25)

    acc._unit = UnitOfTemperature.FAHRENHEIT
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            WaterHeaterCapabilityAttribute.MIN_TEMP: 60,
            WaterHeaterCapabilityAttribute.MAX_TEMP: 70,
        },
    )
    state = hass.states.get(entity_id)
    assert state
    await hass.async_block_till_done()
    # 60F is 15.56C, rounded inward to the 0.1 step so the slider cannot
    # go below the entity's own minimum
    assert acc.get_temperature_range(state) == (15.6, 21.1)


async def test_water_heater_restore(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, hk_driver
) -> None:
    """Test setting up an entity from state in the event registry."""
    hass.set_state(CoreState.not_running)

    entity_registry.async_get_or_create(
        "water_heater", "generic", "1234", suggested_object_id="simple"
    )
    entity_registry.async_get_or_create(
        "water_heater",
        "generic",
        "9012",
        suggested_object_id="all_info_set",
        capabilities={
            WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            WaterHeaterCapabilityAttribute.MIN_TEMP: 60,
            WaterHeaterCapabilityAttribute.MAX_TEMP: 70,
        },
        supported_features=0,
        original_device_class="mock-device-class",
    )

    hass.bus.async_fire(EVENT_HOMEASSISTANT_START, {})
    await hass.async_block_till_done()

    entity_id = "water_heater.simple"
    hass.states.async_set(
        entity_id,
        "off",
        {WaterHeaterCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS},
    )
    state = hass.states.get(entity_id)
    assert state

    acc = Thermostat(hass, hk_driver, "WaterHeater", entity_id, 2, None)
    assert acc.category == 9
    assert acc.get_temperature_range(state) == (7, 35)
    assert set(acc.char_current_heat_cool.properties["ValidValues"].keys()) == {
        "Cool",
        "Heat",
        "Off",
    }

    entity_id = "water_heater.all_info_set"
    state = hass.states.get(entity_id)
    assert state

    acc = WaterHeater(hass, hk_driver, "WaterHeater", entity_id, 3, None)
    assert acc.category == 9
    assert acc.get_temperature_range(state) == (60.0, 70.0)
    assert set(acc.char_current_heat_cool.properties["ValidValues"].keys()) == {
        "Cool",
        "Heat",
        "Off",
    }


async def test_thermostat_with_no_modes_when_we_first_see(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test if a thermostat that is not ready when we first see it."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [],
    }

    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    assert acc.char_target_heat_cool.value == 0

    # Verify reload on modes changed out from under us
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            HVACMode.HEAT_COOL,
            {
                **base_attrs,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 22.0,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
                ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
                ClimateEntityCapabilityAttribute.HVAC_MODES: [
                    HVACMode.HEAT_COOL,
                    HVACMode.OFF,
                    HVACMode.AUTO,
                ],
            },
        )
        await hass.async_block_till_done()
        assert mock_reload.called


async def test_thermostat_with_no_off_after_recheck(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test thermostat without off mode discovered after recheck."""
    entity_id = "climate.test"

    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [],
    }
    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    assert acc.char_target_heat_cool.value == 2

    # Verify reload when modes change out from under us
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            HVACMode.HEAT_COOL,
            {
                **base_attrs,
                ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 22.0,
                ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
                ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
                ClimateEntityCapabilityAttribute.HVAC_MODES: [
                    HVACMode.HEAT_COOL,
                    HVACMode.AUTO,
                ],
            },
        )
        await hass.async_block_till_done()
        assert mock_reload.called


async def test_thermostat_with_temp_clamps(hass: HomeAssistant, hk_driver) -> None:
    """Test that temperatures are clamped to valid values to prevent homekit crash."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT_COOL,
            HVACMode.AUTO,
        ],
        ClimateEntityCapabilityAttribute.MAX_TEMP: 100,
        ClimateEntityCapabilityAttribute.MIN_TEMP: 50,
    }
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 50
    assert acc.char_heating_thresh_temp.value == 50

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == 100
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 50
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == 100
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 50
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1

    assert acc.char_target_heat_cool.value == 3

    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 822.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 9918.0,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_heating_thresh_temp.value == 50.0
    assert acc.char_cooling_thresh_temp.value == 100.0
    assert acc.char_current_heat_cool.value == 1
    assert acc.char_target_heat_cool.value == 3
    assert acc.char_current_temp.value == 100
    assert acc.char_display_units.value == 0


async def test_thermostat_with_fan_modes_with_auto(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostate with fan modes with an auto fan mode."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [
                FAN_AUTO,
                FAN_LOW,
                FAN_MEDIUM,
                FAN_HIGH,
            ],
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.ordered_fan_speeds == [FAN_LOW, FAN_MEDIUM, FAN_HIGH]
    assert CHAR_ROTATION_SPEED in acc.fan_chars
    assert CHAR_TARGET_FAN_STATE in acc.fan_chars
    assert CHAR_SWING_MODE in acc.fan_chars
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars
    assert acc.char_speed.value == 100

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [
                FAN_AUTO,
                FAN_LOW,
                FAN_MEDIUM,
                FAN_HIGH,
            ],
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_LOW,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_speed.value == pytest.approx(100 / 3)

    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )
    char_swing_iid = acc.char_swing.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_swing_iid,
                    HAP_REPR_VALUE: 0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_swing_mode) == 1
    assert call_set_swing_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_swing_mode[-1].data[ClimateServiceArgument.SWING_MODE] == SWING_OFF

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_swing_iid,
                    HAP_REPR_VALUE: 1,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_swing_mode) == 2
    assert call_set_swing_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_swing_mode[-1].data[ClimateServiceArgument.SWING_MODE] == SWING_BOTH

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    char_rotation_speed_iid = acc.char_speed.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_rotation_speed_iid,
                    HAP_REPR_VALUE: 100,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 1
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_HIGH

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_rotation_speed_iid,
                    HAP_REPR_VALUE: 100 / 3,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 2
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_LOW

    char_fan_active_iid = acc.char_fan_active.to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_fan_active_iid,
                    HAP_REPR_VALUE: 0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert acc.char_fan_active.value == 1

    char_target_fan_state_iid = acc.char_target_fan_state.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_fan_state_iid,
                    HAP_REPR_VALUE: 1,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 3
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_AUTO

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_fan_state_iid,
                    HAP_REPR_VALUE: 0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 4
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_MEDIUM


async def test_thermostat_with_fan_modes_with_off(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostate with fan modes that can turn off."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_ON, FAN_OFF],
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_ON,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.ordered_fan_speeds == []
    assert CHAR_ROTATION_SPEED not in acc.fan_chars
    assert CHAR_TARGET_FAN_STATE not in acc.fan_chars
    assert CHAR_SWING_MODE in acc.fan_chars
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars
    assert acc.char_fan_active.value == 1

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_ON, FAN_OFF],
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_OFF,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_fan_active.value == 0

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    char_fan_active_iid = acc.char_fan_active.to_HAP()[HAP_REPR_IID]
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_fan_active_iid,
                    HAP_REPR_VALUE: 1,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 1
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_ON

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_fan_active_iid,
                    HAP_REPR_VALUE: 0,
                }
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 2
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == FAN_OFF


async def test_thermostat_with_fan_modes_set_to_none(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostate with fan modes set to None."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: None,
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.ordered_fan_speeds == []
    assert CHAR_ROTATION_SPEED not in acc.fan_chars
    assert CHAR_TARGET_FAN_STATE not in acc.fan_chars
    assert CHAR_SWING_MODE in acc.fan_chars
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars


async def test_thermostat_with_fan_modes_set_to_none_not_supported(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostate with fan modes set to None and supported feature missing."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.SWING_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: None,
            ClimateEntityCapabilityAttribute.SWING_MODES: [
                SWING_BOTH,
                SWING_OFF,
                SWING_HORIZONTAL,
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityStateAttribute.SWING_MODE: SWING_BOTH,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.HEAT_COOL,
                HVACMode.FAN_ONLY,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0
    assert acc.ordered_fan_speeds == []
    assert CHAR_ROTATION_SPEED not in acc.fan_chars
    assert CHAR_TARGET_FAN_STATE not in acc.fan_chars
    assert CHAR_SWING_MODE in acc.fan_chars
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars


async def test_thermostat_with_supported_features_target_temp_but_fan_mode_set(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a thermostate with fan mode and supported feature missing."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
            ClimateEntityCapabilityAttribute.MIN_TEMP: 44.6,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 95,
            ClimateEntityCapabilityAttribute.PRESET_MODES: ["home", "away"],
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 67,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: None,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: None,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.FAN_MODES: None,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.PRESET_MODE: "home",
            EntityStateAttribute.FRIENDLY_NAME: "Rec Room",
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.OFF,
                HVACMode.HEAT,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.ordered_fan_speeds == []
    assert not acc.fan_chars


async def test_thermostat_fan_state_with_preheating_and_defrosting(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test thermostat fan state mappings for preheating and defrosting actions."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_AUTO, FAN_LOW, FAN_HIGH],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Verify fan state characteristics are available
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars
    assert hasattr(acc, "char_current_fan_state")

    # Test PREHEATING action maps to FAN_STATE_IDLE
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_AUTO, FAN_LOW, FAN_HIGH],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.PREHEATING,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_fan_state.value == FAN_STATE_IDLE

    # Test DEFROSTING action maps to FAN_STATE_IDLE
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_AUTO, FAN_LOW, FAN_HIGH],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.DEFROSTING,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_fan_state.value == FAN_STATE_IDLE

    # Test other actions for comparison
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_AUTO, FAN_LOW, FAN_HIGH],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_fan_state.value == FAN_STATE_ACTIVE

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_AUTO, FAN_LOW, FAN_HIGH],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.OFF,
            ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_fan_state.value == FAN_STATE_INACTIVE


async def test_thermostat_handles_unknown_state(hass: HomeAssistant, hk_driver) -> None:
    """Test a thermostat can handle unknown state."""
    entity_id = "climate.test"
    attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.MIN_TEMP: 44.6,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 95,
        ClimateEntityCapabilityAttribute.PRESET_MODES: ["home", "away"],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 67,
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: None,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: None,
        ClimateEntityStateAttribute.FAN_MODE: FAN_AUTO,
        ClimateEntityCapabilityAttribute.FAN_MODES: None,
        ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        ClimateEntityStateAttribute.PRESET_MODE: "home",
        EntityStateAttribute.FRIENDLY_NAME: "Rec Room",
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.OFF,
            HVACMode.HEAT,
        ],
    }

    call_set_hvac_mode = async_mock_service(hass, CLIMATE_DOMAIN, "set_hvac_mode")
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()
    heat_cool_char: Characteristic = acc.char_target_heat_cool

    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is True
    hass.states.async_set(
        entity_id,
        STATE_UNKNOWN,
        attrs,
    )
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is True

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        attrs,
    )
    await hass.async_block_till_done()
    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is True

    hass.states.async_set(
        entity_id,
        STATE_UNAVAILABLE,
        attrs,
    )
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is False

    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        attrs,
    )
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is True
    hass.states.async_set(
        entity_id,
        STATE_UNAVAILABLE,
        attrs,
    )
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_OFF
    assert acc.available is False

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: heat_cool_char.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: HC_HEAT_COOL_HEAT,
                }
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_HEAT
    assert acc.available is False
    assert call_set_hvac_mode
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT

    hass.states.async_set(
        entity_id,
        STATE_UNKNOWN,
        attrs,
    )
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_HEAT
    assert acc.available is True

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: heat_cool_char.to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: HC_HEAT_COOL_HEAT,
                }
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    await hass.async_block_till_done()

    assert heat_cool_char.value == HC_HEAT_COOL_HEAT
    assert acc.available is True
    assert call_set_hvac_mode
    assert call_set_hvac_mode[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT


async def test_thermostat_reversed_min_max(hass: HomeAssistant, hk_driver) -> None:
    """Test reversed min/max temperatures."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.HEAT_COOL,
            HVACMode.FAN_ONLY,
            HVACMode.COOL,
            HVACMode.OFF,
            HVACMode.AUTO,
        ],
        ClimateEntityCapabilityAttribute.MAX_TEMP: DEFAULT_MAX_TEMP,
        ClimateEntityCapabilityAttribute.MIN_TEMP: DEFAULT_MIN_TEMP,
    }
    # support_auto = True
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cooling_thresh_temp.value == 23.0
    assert acc.char_heating_thresh_temp.value == 19.0

    assert acc.char_cooling_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cooling_thresh_temp.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heating_thresh_temp.properties[PROP_MAX_VALUE] == DEFAULT_MAX_TEMP
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_heating_thresh_temp.properties[PROP_MIN_STEP] == 0.1


async def test_thermostat_with_capitalized_fan_modes(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test fan modes are sent back with their original casing."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.OFF,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
            | ClimateEntityFeature.FAN_MODE,
            ClimateEntityCapabilityAttribute.FAN_MODES: [
                "Auto",
                "Low",
                "Medium",
                "High",
            ],
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.FAN_MODE: "Auto",
            ClimateEntityCapabilityAttribute.HVAC_MODES: [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
                HVACMode.AUTO,
            ],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # ordered_fan_speeds tracks the lowercased keys, but the value sent back to
    # the climate entity must use the entity's original casing.
    assert acc.ordered_fan_speeds == [FAN_LOW, FAN_MEDIUM, FAN_HIGH]

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    char_rotation_speed_iid = acc.char_speed.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_rotation_speed_iid,
                    HAP_REPR_VALUE: 100,
                }
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 1
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "High"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_rotation_speed_iid,
                    HAP_REPR_VALUE: 100 / 3,
                }
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()
    assert len(call_set_fan_mode) == 2
    assert call_set_fan_mode[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "Low"


async def test_climate_base_fan_swing_guards(hass: HomeAssistant, hk_driver) -> None:
    """Test the shared fan and swing setters no-op without predefined modes."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        },
    )
    await hass.async_block_till_done()
    acc = Thermostat(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )

    # No predefined fan speeds, so a fan speed write is ignored.
    acc._set_fan_speed(50)
    # No swing mode, so a swing write is ignored.
    acc._set_swing_mode(1)
    await hass.async_block_till_done()

    assert len(call_set_fan_mode) == 0
    assert len(call_set_swing_mode) == 0


_RELOAD_TEST_ATTRS = {
    ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
    ClimateEntityCapabilityAttribute.MIN_TEMP: 50,
    ClimateEntityCapabilityAttribute.MAX_TEMP: 90,
}


@pytest.mark.parametrize(
    ("accessory_cls", "entity_id"),
    [
        pytest.param(Thermostat, "climate.test", id="thermostat"),
        pytest.param(HeaterCooler, "climate.test", id="heater_cooler"),
        pytest.param(WaterHeater, "water_heater.test", id="water_heater"),
    ],
)
async def test_reload_on_temperature_unit_change(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    accessory_cls: type[HomeAccessory],
    entity_id: str,
) -> None:
    """Test the accessory reloads when the entity's temperature unit changes."""
    hass.states.async_set(entity_id, HVACMode.HEAT, _RELOAD_TEST_ATTRS)
    await hass.async_block_till_done()
    acc = accessory_cls(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            HVACMode.HEAT,
            {**_RELOAD_TEST_ATTRS, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20},
        )
        await hass.async_block_till_done()
        mock_reload.assert_not_called()

        hass.states.async_set(
            entity_id,
            HVACMode.HEAT,
            {
                **_RELOAD_TEST_ATTRS,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: (
                    UnitOfTemperature.FAHRENHEIT
                ),
                ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20,
            },
        )
        await hass.async_block_till_done()
        mock_reload.assert_called_once()


@pytest.mark.parametrize(
    ("accessory_cls", "entity_id"),
    [
        pytest.param(Thermostat, "climate.test", id="thermostat"),
        pytest.param(HeaterCooler, "climate.test", id="heater_cooler"),
        pytest.param(WaterHeater, "water_heater.test", id="water_heater"),
    ],
)
async def test_reload_on_temperature_unit_change_while_unavailable(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    accessory_cls: type[HomeAccessory],
    entity_id: str,
) -> None:
    """Test the accessory reloads when the unit changed while it was unavailable."""
    hass.states.async_set(entity_id, HVACMode.HEAT, _RELOAD_TEST_ATTRS)
    await hass.async_block_till_done()
    acc = accessory_cls(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(entity_id, STATE_UNAVAILABLE, _RELOAD_TEST_ATTRS)
        await hass.async_block_till_done()
        mock_reload.assert_not_called()

        hass.states.async_set(
            entity_id,
            HVACMode.HEAT,
            {
                **_RELOAD_TEST_ATTRS,
                ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: (
                    UnitOfTemperature.FAHRENHEIT
                ),
            },
        )
        await hass.async_block_till_done()
        mock_reload.assert_called_once()


@pytest.mark.parametrize(
    ("accessory_cls", "entity_id"),
    [
        pytest.param(Thermostat, "climate.test", id="thermostat"),
        pytest.param(HeaterCooler, "climate.test", id="heater_cooler"),
        pytest.param(WaterHeater, "water_heater.test", id="water_heater"),
    ],
)
async def test_temperature_unit_missing(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    accessory_cls: type[HomeAccessory],
    entity_id: str,
) -> None:
    """Test a state without a temperature unit, like one restored from an old entry."""
    attributes = {
        ClimateEntityCapabilityAttribute.MIN_TEMP: 50,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 90,
    }
    hass.states.async_set(entity_id, HVACMode.HEAT, attributes)
    await hass.async_block_till_done()
    acc = accessory_cls(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc._unit == hass.config.units.temperature_unit

    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            HVACMode.HEAT,
            {**attributes, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20},
        )
        await hass.async_block_till_done()
        mock_reload.assert_not_called()
