"""Test different accessory types: HeaterCooler."""

import asyncio
from typing import Any
from unittest.mock import ANY, patch

from pyhap.connection import HAPConnectionHandle
from pyhap.const import (
    CATEGORY_AIR_CONDITIONER,
    CATEGORY_HEATER,
    HAP_REPR_AID,
    HAP_REPR_CHARS,
    HAP_REPR_IID,
    HAP_REPR_VALUE,
)
import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    FAN_MIDDLE,
    ClimateEntityCapabilityAttribute,
    ClimateEntityFeature,
    ClimateEntityStateAttribute,
    ClimateService,
    ClimateServiceArgument,
    HVACAction,
    HVACMode,
)
from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.climate_base import (
    FAN_STATE_ACTIVE,
    FAN_STATE_IDLE,
)
from homeassistant.components.homekit.const import (
    CHAR_ACTIVE,
    CHAR_COOLING_THRESHOLD_TEMPERATURE,
    CHAR_CURRENT_FAN_STATE,
    CHAR_HEATING_THRESHOLD_TEMPERATURE,
    CHAR_NAME,
    CHAR_ROTATION_SPEED,
    CHAR_SWING_MODE,
    CHAR_TARGET_FAN_STATE,
    CHAR_TARGET_HEATER_COOLER_STATE,
    PROP_MAX_VALUE,
    PROP_MIN_STEP,
    PROP_MIN_VALUE,
    SERV_HEATER_COOLER,
    SERV_HUMIDITY_SENSOR,
)
from homeassistant.components.homekit.type_heater_coolers import (
    HC_COOLING,
    HC_HEATING,
    HC_IDLE,
    HC_INACTIVE,
    HC_TARGET_AUTO,
    HC_TARGET_COOL,
    HC_TARGET_HEAT,
    HeaterCooler,
)
from homeassistant.const import (
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError


async def _write_chars(
    hk_driver: HomeDriver, acc: HeaterCooler, char_values: dict[str, float]
) -> None:
    """Write characteristic values through the HAP client path."""
    serv = acc.get_service(SERV_HEATER_COOLER)
    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: serv.get_characteristic(name).to_HAP()[HAP_REPR_IID],
                    HAP_REPR_VALUE: value,
                }
                for name, value in char_values.items()
            ]
        },
        "mock_addr",
    )


async def test_heatercooler_basic(hass: HomeAssistant, hk_driver: HomeDriver) -> None:
    """Test basic HeaterCooler functionality."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.MIN_TEMP: 10.0,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 30.0,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 1
    assert acc.category == CATEGORY_AIR_CONDITIONER

    # Check initial state (OFF)
    assert acc.char_active.value == 0
    assert acc.char_current_state.value == HC_INACTIVE  # OFF reports Inactive
    assert acc.char_target_state.value == HC_TARGET_AUTO
    assert acc.char_current_temp.value == 18.0
    assert acc.char_cool.value == 20.0
    assert acc.char_heat.value == 20.0

    # Check temperature properties
    assert acc.char_cool.properties[PROP_MIN_VALUE] == 10.0
    assert acc.char_cool.properties[PROP_MAX_VALUE] == 30.0
    assert acc.char_heat.properties[PROP_MIN_VALUE] == 10.0
    assert acc.char_heat.properties[PROP_MAX_VALUE] == 30.0

    # Control Center toggles Swing Mode instead of Active when Name is missing
    serv = acc.get_service(SERV_HEATER_COOLER)
    assert serv.get_characteristic(CHAR_NAME).value == "Climate"

    # The mode and range attributes must trigger an accessory reload so the
    # characteristic set stays in sync with the device.
    assert set(acc._reload_on_change_attrs) >= {
        ClimateEntityCapabilityAttribute.MIN_TEMP,
        ClimateEntityCapabilityAttribute.MAX_TEMP,
        ClimateEntityCapabilityAttribute.FAN_MODES,
        ClimateEntityCapabilityAttribute.SWING_MODES,
        ClimateEntityCapabilityAttribute.HVAC_MODES,
    }


async def test_heatercooler_with_fan_and_swing(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test HeaterCooler with fan and swing mode support."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: [
            FAN_LOW,
            FAN_MIDDLE,
            FAN_MEDIUM,
            FAN_HIGH,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: [
            "off",
            "vertical",
            "horizontal",
            "both",
        ],
        ClimateEntityStateAttribute.FAN_MODE: FAN_LOW,
        ClimateEntityStateAttribute.SWING_MODE: "off",
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Check that fan and swing characteristics are present
    assert hasattr(acc, "char_speed")
    assert hasattr(acc, "char_swing")
    assert acc.char_speed.value == 25  # FAN_LOW maps to 25% (index 0 of 4 speeds)
    assert acc.char_swing.value == 0  # off


@pytest.mark.parametrize(
    ("hvac_modes", "expected_auto_mode"),
    [
        pytest.param(
            [HVACMode.HEAT, HVACMode.COOL, HVACMode.AUTO, HVACMode.OFF],
            HVACMode.AUTO,
            id="auto_only",
        ),
        pytest.param(
            [HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL, HVACMode.OFF],
            HVACMode.HEAT_COOL,
            id="heat_cool_only",
        ),
        # HEAT_COOL keeps its thresholds adjustable, AUTO may follow a
        # schedule, so HEAT_COOL backs the HomeKit Auto target
        pytest.param(
            [
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.HEAT_COOL,
                HVACMode.AUTO,
                HVACMode.OFF,
            ],
            HVACMode.HEAT_COOL,
            id="heat_cool_preferred_over_auto",
        ),
    ],
)
async def test_heatercooler_auto_target_backing_mode(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    hvac_modes: list[HVACMode],
    expected_auto_mode: HVACMode,
) -> None:
    """Test which range mode backs the HomeKit Auto target."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: hvac_modes,
    }

    hass.states.async_set(entity_id, hvac_modes[0], base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc._hk_to_ha_target[HC_TARGET_AUTO] == expected_auto_mode


async def test_heatercooler_off_with_bundled_target_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a target bundled with off is remembered for the next power on."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Turning off with a new target only sends the off write
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(
        hk_driver,
        acc,
        {CHAR_ACTIVE: 0, CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT},
    )
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 1
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.OFF

    # Power on activates the mode the tile displays
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    )


async def test_heatercooler_off_with_unsupported_bundled_target(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test an unsupported target bundled with off is put back on the tile."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE)
    await _write_chars(
        hk_driver,
        acc,
        {CHAR_ACTIVE: 0, CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT},
    )
    await hass.async_block_till_done()

    assert acc.char_target_state.value == HC_TARGET_COOL


async def test_heatercooler_rejected_mode_is_not_remembered(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a rejected mode write does not become the restore mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    # The entity rejects the mode write while off
    async_mock_service(
        hass,
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        raise_exception=HomeAssistantError("mode rejected"),
    )
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL}
    )
    await hass.async_block_till_done()

    assert acc._last_known_mode == HVACMode.HEAT

    # Turning Active on retries the last accepted mode, not the rejected one
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    )


async def test_heatercooler_modes_heat_cool_only_no_auto(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test that Auto is not offered for entities without a range mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Auto has no backing mode, so it must not be mapped or offered to HomeKit
    assert HC_TARGET_AUTO not in acc._hk_to_ha_target
    assert (
        HC_TARGET_AUTO not in acc.char_target_state.properties["ValidValues"].values()
    )
    assert acc.char_target_state.value == HC_TARGET_HEAT


async def test_heatercooler_cooling_only_no_heat_target(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a cooling-only entity does not expose the Heat target."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Heat has no backing mode, so HomeKit must not offer it
    assert HC_TARGET_HEAT not in acc._hk_to_ha_target
    valid_values = acc.char_target_state.properties["ValidValues"].values()
    assert HC_TARGET_HEAT not in valid_values
    assert HC_TARGET_AUTO not in valid_values
    assert acc.char_target_state.value == HC_TARGET_COOL


async def test_heatercooler_temperature_step(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test HeaterCooler relies on the HomeKit default temperature step."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # No explicit min step so HomeKit keeps its 0.1 default for unit precision
    assert acc.char_cool.properties[PROP_MIN_STEP] == 0.1
    assert acc.char_heat.properties[PROP_MIN_STEP] == 0.1


async def test_heatercooler_fahrenheit(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test HeaterCooler with Fahrenheit units."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.MIN_TEMP: 45.0,  # Fahrenheit
        ClimateEntityCapabilityAttribute.MAX_TEMP: 95.0,  # Fahrenheit
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68.0,  # Fahrenheit
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 65.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Target and current temperatures are converted from F to C for HomeKit
    assert acc.char_heat.value == 20.0  # 68F
    assert acc.char_cool.value == 20.0  # 68F
    assert acc.char_current_temp.value == pytest.approx(18.3, abs=0.1)  # 65F


async def test_heatercooler_fahrenheit_default_temp_range(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the Celsius default range is not reconverted in Fahrenheit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        # No min/max temp, so the Celsius defaults (7/35) are used as-is
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # The default bounds stay 7/35 C rather than being misread as Fahrenheit
    assert acc.char_cool.properties[PROP_MIN_VALUE] == 7.0
    assert acc.char_cool.properties[PROP_MAX_VALUE] == 35.0


async def test_heatercooler_state_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test state updates from Home Assistant to HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Test heating mode
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.HEATING,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 19.0,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_active.value == 1
    assert acc.char_target_state.value == HC_TARGET_HEAT
    assert acc.char_current_state.value == HC_HEATING
    assert acc.char_heat.value == 22.0
    assert acc.char_cool.value == 22.0
    assert acc.char_current_temp.value == 19.0

    # Test cooling mode
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 18.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_active.value == 1
    assert acc.char_target_state.value == HC_TARGET_COOL
    assert acc.char_current_state.value == HC_COOLING
    assert acc.char_heat.value == 18.0
    assert acc.char_cool.value == 18.0

    # Test auto mode
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_active.value == 1
    assert acc.char_target_state.value == HC_TARGET_AUTO
    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_dual_temperature_support(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test HeaterCooler with dual temperature support (TARGET_TEMP_HIGH/LOW)."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 24.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT_COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cool.value == 24.0  # TARGET_TEMP_HIGH
    assert acc.char_heat.value == 18.0  # TARGET_TEMP_LOW

    # Update temperatures
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT_COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 26.0,
            ClimateEntityStateAttribute.TARGET_TEMP_LOW: 16.0,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_cool.value == 26.0
    assert acc.char_heat.value == 16.0


async def test_heatercooler_fan_speed_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test fan speed updates."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: [
            FAN_LOW,
            FAN_MIDDLE,
            FAN_MEDIUM,
            FAN_HIGH,
        ],
        ClimateEntityStateAttribute.FAN_MODE: FAN_LOW,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Test different fan speeds
    fan_speed_tests = [
        (FAN_LOW, 25),  # low -> 25% (index 0)
        (FAN_MIDDLE, 50),  # middle -> 50% (index 1)
        (FAN_MEDIUM, 75),  # medium -> 75% (index 2)
        (FAN_HIGH, 100),  # high -> 100% (index 3)
    ]

    for fan_mode, expected_percentage in fan_speed_tests:
        hass.states.async_set(
            entity_id,
            HVACMode.COOL,
            {**base_attrs, ClimateEntityStateAttribute.FAN_MODE: fan_mode},
        )
        await hass.async_block_till_done()
        assert acc.char_speed.value == expected_percentage


async def test_heatercooler_no_swing_toggle_without_off_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the swing toggle is not exposed without an advertised off mode."""
    entity_id = "climate.test"
    # Routed through the fan speeds; the swing list has no off mode, so
    # the toggle's off write would be rejected by the entity
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.FAN_MODE
            | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: [FAN_LOW, FAN_HIGH],
        ClimateEntityCapabilityAttribute.SWING_MODES: ["vertical"],
        ClimateEntityStateAttribute.SWING_MODE: "vertical",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc.swing_on_mode is None
    serv = acc.get_service(SERV_HEATER_COOLER)
    assert serv.get_characteristic(CHAR_ROTATION_SPEED) is not None
    with pytest.raises(ValueError):
        serv.get_characteristic(CHAR_SWING_MODE)


async def test_heatercooler_swing_mode_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test swing mode updates."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: [
            "off",
            "vertical",
            "horizontal",
            "both",
        ],
        ClimateEntityStateAttribute.SWING_MODE: "off",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Test swing mode on/off
    swing_tests = [
        ("off", 0),
        ("vertical", 1),
        ("horizontal", 1),
        ("both", 1),
    ]

    for swing_mode, expected_value in swing_tests:
        hass.states.async_set(
            entity_id,
            HVACMode.COOL,
            {**base_attrs, ClimateEntityStateAttribute.SWING_MODE: swing_mode},
        )
        await hass.async_block_till_done()
        assert acc.char_swing.value == expected_value


async def test_heatercooler_unavailable_states(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test handling of unavailable and unknown states."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Test unavailable state
    hass.states.async_set(entity_id, STATE_UNAVAILABLE, base_attrs)
    await hass.async_block_till_done()

    # Manually trigger state update since the test might not automatically trigger callbacks
    unavailable_state = hass.states.get(entity_id)
    acc.async_update_state(unavailable_state)

    assert acc.char_active.value == 0

    # Test unknown state
    hass.states.async_set(entity_id, STATE_UNKNOWN, base_attrs)
    await hass.async_block_till_done()

    unknown_state = hass.states.get(entity_id)
    acc.async_update_state(unknown_state)

    assert acc.char_active.value == 0


async def test_heatercooler_action_derivation(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test action derivation when hvac_action is not provided."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0,  # 2 degrees below target
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Should derive heating action (current < target - delta)
    assert acc.char_current_state.value == HC_HEATING

    # Test cooling derivation
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0,  # 2 degrees above target
        },
    )
    await hass.async_block_till_done()

    assert acc.char_current_state.value == HC_COOLING

    # Test idle state (within delta)
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20.1,  # Within 0.25 delta
        },
    )
    await hass.async_block_till_done()

    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_set_active_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting active to off via HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # Turning off alongside a temperature write should only set the OFF mode
    await _write_chars(
        hk_driver, acc, {CHAR_ACTIVE: 0, CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0}
    )
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 1
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.OFF
    assert len(call_set_temperature) == 0


async def test_heatercooler_set_active_off_no_off_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test turning off an entity without an OFF mode issues no service call."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL],  # no OFF mode
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc._supports_off is False

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 0})
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 0
    # The rejected write must not leave HomeKit showing the unit as off
    assert acc.char_active.value == 1


async def test_heatercooler_unsupported_target_mode_write_restored(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test an unsupported target mode write restores the characteristic."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_state.value == HC_TARGET_COOL

    # Heat is not supported; the write must not reach Home Assistant and
    # the characteristic must return to the cool target
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT}
    )
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 0
    assert acc.char_target_state.value == HC_TARGET_COOL


async def test_heatercooler_unsupported_target_write_dry_only_entity(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the restore falls back to the default target for dry only entities."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.DRY, HVACMode.OFF],
    }

    hass.states.async_set(entity_id, HVACMode.DRY, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Dry has no target representation, so the last known mode cannot be
    # restored; the write must fall back to the default target instead of
    # leaving the unsupported value on the tile
    assert acc.char_target_state.value == HC_TARGET_AUTO
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT}
    )
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 0
    assert acc.char_target_state.value == HC_TARGET_AUTO


async def test_heatercooler_set_active_on(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting active to on via HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
    }

    # Start in OFF state
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Set last known mode for test
    acc._last_known_mode = HVACMode.HEAT

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )

    # Set active to 1 (on) when currently off
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 1
    assert call_set_hvac_mode[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT


async def test_heatercooler_set_active_on_heat_only(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test turning a heat-only entity on uses a supported mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Off at startup must fall back to a supported mode, not COOL
    assert acc._last_known_mode == HVACMode.HEAT

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 1
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT


async def test_heatercooler_power_on_with_thresholds_uses_activated_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test thresholds batched with Active on resolve against the new mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 24.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.0,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: None,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT_COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    # Power on restores heat cool, so the thresholds go out as a range
    # write instead of a single setpoint picked from the off state
    async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE)
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_ACTIVE: 1,
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 26.0,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 16.0,
        },
    )
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TARGET_TEMP_HIGH
    ] == pytest.approx(26.0, abs=0.1)
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TARGET_TEMP_LOW
    ] == pytest.approx(16.0, abs=0.1)


async def test_heatercooler_double_off_does_not_corrupt_mode_memory(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test repeated off writes never make off the restore mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The entity accepts the calls but reports its state late
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 0})
    await hass.async_block_till_done()
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 0})
    await hass.async_block_till_done()

    assert acc._last_known_mode == HVACMode.COOL

    # Turning back on works even though the state still reads cool, since
    # the pending off write means the entity is about to stop running
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    )


async def test_heatercooler_no_off_entity_applies_rest_of_batch(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a rejected off write does not drop the bundled writes."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [  # no off
            HVACMode.HEAT,
            HVACMode.COOL,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_ACTIVE: 0,
            CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 21.0,
        },
    )
    await hass.async_block_till_done()

    # The off is rejected, so the entity keeps running and the bundled
    # mode and setpoint writes still apply
    assert acc.char_active.value == 1
    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    )
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(21.0, abs=0.1)


async def test_heatercooler_pending_mode_does_not_mask_target_reject(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test an unsupported target is rejected while a mode is pending."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Turning on leaves heat pending; the entity reports late
    async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE)
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()

    # Cool is not supported, so the characteristic is put back on heat
    # instead of the pending mode masking the rejection
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL}
    )
    await hass.async_block_till_done()

    assert acc.char_target_state.value == HC_TARGET_HEAT


async def test_heatercooler_range_only_one_sided_entity(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a range only entity with one sided modes gets range writes."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 22.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Both sides exist so the write can carry the full range
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(hk_driver, acc, {CHAR_HEATING_THRESHOLD_TEMPERATURE: 21.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TARGET_TEMP_LOW
    ] == pytest.approx(21.0, abs=0.1)
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TARGET_TEMP_HIGH
    ] == pytest.approx(22.0, abs=0.1)
    assert ClimateServiceArgument.TEMPERATURE not in call_set_temperature[0].data


async def test_heatercooler_state_callback_during_write_wins(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a state reported during the call beats the queued mode values."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The entity normalizes the requested mode and reports it before the
    # blocking service call returns, like a synchronous integration
    async def _hvac(call: ServiceCall) -> None:
        hass.states.async_set(entity_id, HVACMode.HEAT_COOL, base_attrs)

    hass.services.async_register(CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE, _hvac)
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL}
    )
    await hass.async_block_till_done()

    # The reported mode is fresher than the queued cool, so it stays
    assert acc._pending_mode is None
    assert acc._last_known_mode == HVACMode.HEAT_COOL


async def test_heatercooler_pending_mode_bridges_slow_state_updates(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test an accepted mode stays effective until the entity reports it."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The mode service is accepted but the entity state is not updated,
    # like a push integration that reports later
    async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE)
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL}
    )
    await hass.async_block_till_done()

    # A threshold batch resolves against the accepted cool mode, not the
    # stale heat state, so the cooling side is not dropped
    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(22.0, abs=0.1)

    # A mid transition update still reporting the old mode keeps the
    # bridge, the displayed target, and the restore mode
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {**base_attrs, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 23.0},
    )
    await hass.async_block_till_done()
    assert acc._pending_mode == HVACMode.COOL
    assert acc.char_target_state.value == HC_TARGET_COOL
    assert acc._last_known_mode == HVACMode.COOL

    # Once the entity reports a mode change, its state is authoritative again
    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()
    assert acc._pending_mode is None


async def test_heatercooler_batch_resolves_after_prior_batch(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a batch sees the mode applied by the batch before it."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    gate = asyncio.Event()

    async def _slow_hvac(call: ServiceCall) -> None:
        await gate.wait()
        hass.states.async_set(
            entity_id, call.data[ClimateServiceArgument.HVAC_MODE], base_attrs
        )

    hass.services.async_register(
        CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE, _slow_hvac
    )
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # The threshold batch arrives while the mode switch is still pending;
    # it must resolve against COOL, not the stale HEAT state
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL}
    )
    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0})
    gate.set()
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(22.0, abs=0.1)


async def test_heatercooler_failed_write_aborts_batch(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a rejected mode write aborts the rest of the batch."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
        ClimateEntityStateAttribute.FAN_MODE: "low",
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    async_mock_service(
        hass,
        CLIMATE_DOMAIN,
        ClimateService.SET_HVAC_MODE,
        raise_exception=HomeAssistantError("mode rejected"),
    )
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )

    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_ACTIVE: 1,
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0,
            CHAR_ROTATION_SPEED: 100,
        },
    )
    await hass.async_block_till_done()

    # The rejected mode change stops the temperature and fan writes
    assert len(call_set_temperature) == 0
    assert len(call_set_fan_mode) == 0


async def test_heatercooler_write_batches_are_serialized(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a second batch waits for the first to finish."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    order: list[str] = []
    gate = asyncio.Event()

    async def _slow_hvac(call: ServiceCall) -> None:
        order.append(f"hvac:{call.data[ClimateServiceArgument.HVAC_MODE]}")
        if len(order) == 1:
            await gate.wait()

    async def _temp(call: ServiceCall) -> None:
        order.append("temp")

    hass.services.async_register(
        CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE, _slow_hvac
    )
    hass.services.async_register(CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE, _temp)

    # The first batch blocks in its mode write while the second arrives
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL,
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0,
        },
    )
    await _write_chars(
        hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_HEAT}
    )
    gate.set()
    await hass.async_block_till_done()

    # The first batch finishes its temperature write before the second
    # batch's mode write starts
    assert order == ["hvac:cool", "temp", "hvac:heat"]


async def test_heatercooler_set_chars_dispatch_order(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test fan writes are dispatched after the mode and temperature writes."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
        ClimateEntityStateAttribute.FAN_MODE: "low",
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    services: list[str] = []

    async def _record_and_wait(
        domain: str, service: str, data: dict[str, Any], value: Any | None = None
    ) -> bool:
        services.append(service)
        return True

    with patch.object(acc, "async_call_service_and_wait", _record_and_wait):
        # Turning on activates heat, so the heating threshold applies
        await _write_chars(
            hk_driver,
            acc,
            {
                CHAR_ACTIVE: 1,
                CHAR_HEATING_THRESHOLD_TEMPERATURE: 22.0,
                CHAR_ROTATION_SPEED: 100,
            },
        )
        await hass.async_block_till_done()

    # Fan is dispatched after both the hvac mode and the temperature write
    assert services.index(ClimateService.SET_FAN_MODE) > services.index(
        ClimateService.SET_HVAC_MODE
    )
    assert services.index(ClimateService.SET_FAN_MODE) > services.index(
        ClimateService.SET_TEMPERATURE
    )


async def test_heatercooler_set_target_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting target heater cooler state via HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )

    # Test setting different target modes
    mode_tests = [
        (HC_TARGET_HEAT, HVACMode.HEAT),
        (HC_TARGET_COOL, HVACMode.COOL),
        (HC_TARGET_AUTO, HVACMode.AUTO),
    ]

    for hk_mode, _expected_ha_mode in mode_tests:
        await _write_chars(hk_driver, acc, {CHAR_TARGET_HEATER_COOLER_STATE: hk_mode})
        await hass.async_block_till_done()

    assert len(call_set_hvac_mode) == 3
    assert call_set_hvac_mode[0].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    assert call_set_hvac_mode[1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    assert call_set_hvac_mode[2].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.AUTO


async def test_heatercooler_set_temperature_single(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting temperature for single-temperature entities."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # Set heating temperature in HEAT mode
    await _write_chars(hk_driver, acc, {CHAR_HEATING_THRESHOLD_TEMPERATURE: 22.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TEMPERATURE] == 22.0

    # Change to COOL mode and set cooling temperature
    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 18.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 2
    assert call_set_temperature[1].data[ClimateServiceArgument.TEMPERATURE] == 18.0


async def test_heatercooler_set_temperature_dual(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting temperature for dual-temperature entities."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 24.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT_COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # Set both temperatures
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 26.0,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 16.0,
        },
    )
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_HIGH] == 26.0
    assert call_set_temperature[0].data[ClimateServiceArgument.TARGET_TEMP_LOW] == 16.0


async def test_heatercooler_dual_capable_entity_in_single_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test dual capable entities in a single setpoint mode use temperature."""
    entity_id = "climate.test"
    # Entities like ecobee publish the range keys even in heat or cool
    # mode, where only the single setpoint carries a value
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: None,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: None,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The single setpoint is displayed instead of stale placeholder values
    assert acc.char_heat.value == pytest.approx(22.0, abs=0.1)

    # A threshold write in heat mode sends the single setpoint
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(hk_driver, acc, {CHAR_HEATING_THRESHOLD_TEMPERATURE: 21.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(21.0, abs=0.1)
    assert ClimateServiceArgument.TARGET_TEMP_HIGH not in call_set_temperature[0].data

    # Switching to Auto in the same batch sends a range write instead
    async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE)
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_AUTO,
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 26.0,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 16.0,
        },
    )
    await hass.async_block_till_done()

    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TARGET_TEMP_HIGH
    ] == pytest.approx(26.0, abs=0.1)
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TARGET_TEMP_LOW
    ] == pytest.approx(16.0, abs=0.1)


async def test_heatercooler_range_keys_without_range_capability(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a cool only entity reporting range keys still gets single writes."""
    entity_id = "climate.test"
    # A contradictory device config: range keys without any range mode
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 24.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 18.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Only the cooling threshold exists, so a range write is impossible
    # and the setpoint goes out as a single temperature
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 1
    assert call_set_temperature[0].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(22.0, abs=0.1)
    assert ClimateServiceArgument.TARGET_TEMP_HIGH not in call_set_temperature[0].data


async def test_heatercooler_set_fan_speed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting fan speed via HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: [
            FAN_LOW,
            FAN_MIDDLE,
            FAN_MEDIUM,
            FAN_HIGH,
        ],
        ClimateEntityStateAttribute.FAN_MODE: FAN_LOW,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )

    # A None mode means the write is ignored and dispatches no service call
    speed_tests = [
        (0, None),
        (25, FAN_LOW),
        (50, FAN_MIDDLE),
        (75, FAN_MEDIUM),
        (100, FAN_HIGH),
    ]

    for speed_percent, _ in speed_tests:
        await _write_chars(hk_driver, acc, {CHAR_ROTATION_SPEED: speed_percent})
        await hass.async_block_till_done()

    expected_calls = [mode for _, mode in speed_tests if mode is not None]
    assert len(call_set_fan_mode) == len(expected_calls)
    for call, expected_mode in zip(call_set_fan_mode, expected_calls, strict=True):
        assert call.data[ClimateServiceArgument.FAN_MODE] == expected_mode


async def test_heatercooler_set_swing_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test setting swing mode via HomeKit."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: [
            "off",
            "vertical",
            "horizontal",
            "both",
        ],
        ClimateEntityStateAttribute.SWING_MODE: "off",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )

    # Test swing on
    await _write_chars(hk_driver, acc, {CHAR_SWING_MODE: 1})
    await hass.async_block_till_done()

    assert len(call_set_swing_mode) == 1
    assert (
        call_set_swing_mode[0].data[ClimateServiceArgument.SWING_MODE] == "both"
    )  # swing_on_mode

    # Test swing off
    await _write_chars(hk_driver, acc, {CHAR_SWING_MODE: 0})
    await hass.async_block_till_done()

    assert len(call_set_swing_mode) == 2
    assert (
        call_set_swing_mode[1].data[ClimateServiceArgument.SWING_MODE] == "off"
    )  # SWING_OFF


async def test_heatercooler_capitalized_fan_modes(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test capitalized fan modes are sent back to the service unchanged."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["Auto", "Low", "Medium", "High"],
        ClimateEntityStateAttribute.FAN_MODE: "Low",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )

    # The auto mode puts the speed on the fan service; the rotation speed
    # writes must use the entity's original casing
    acc.char_speed.client_update_value(100)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "High"

    acc.char_speed.client_update_value(25)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "Low"


async def test_heatercooler_capitalized_swing_modes(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test capitalized swing modes are detected and preserved."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: ["Off", "On", "Both"],
        ClimateEntityStateAttribute.SWING_MODE: "Off",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Predefined swing modes are detected despite the capitalization
    assert acc.swing_on_mode == "On"
    assert acc.swing_off_mode == "Off"

    # On/off writes preserve the entity's original casing
    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_SWING_MODE: 1})
    await hass.async_block_till_done()
    assert call_set_swing_mode[0].data[ClimateServiceArgument.SWING_MODE] == "On"

    await _write_chars(hk_driver, acc, {CHAR_SWING_MODE: 0})
    await hass.async_block_till_done()
    assert call_set_swing_mode[1].data[ClimateServiceArgument.SWING_MODE] == "Off"

    # A capitalized current swing value still reads as on
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {**base_attrs, ClimateEntityStateAttribute.SWING_MODE: "On"},
    )
    await hass.async_block_till_done()
    assert acc.char_swing.value == 1


async def test_heatercooler_swing_mode_fallback(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test swing mode fallback when no swing modes are available."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.SWING_MODE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: [],  # Empty swing modes
        ClimateEntityStateAttribute.SWING_MODE: None,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )

    # Test setting swing mode off when no swing modes are available
    # This should not make a service call because there are no swing modes
    acc._set_swing_mode(0)
    await hass.async_block_till_done()

    assert len(call_set_swing_mode) == 0


async def test_heatercooler_fan_speed_no_fan_modes(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test fan speed handling when no fan modes are available."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        # No fan modes
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )

    # Test setting fan speed when no fan modes are available
    acc._set_fan_speed(50)
    await hass.async_block_till_done()

    # No service call should be made
    assert len(call_set_fan_mode) == 0


async def test_heatercooler_swing_mode_no_swing_attribute(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test swing mode handling when swing_on_mode attribute is not available."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        # No swing mode support
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_swing_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_SWING_MODE
    )

    # Test setting swing mode when swing_on_mode attribute is not available
    acc._set_swing_mode(1)
    await hass.async_block_till_done()

    # No service call should be made
    assert len(call_set_swing_mode) == 0


async def test_heatercooler_single_temp_no_entity_state(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test single temperature handling when entity state is not available."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # Remove entity state; a threshold write must not call the service
    hass.states.async_remove(entity_id)
    await hass.async_block_till_done()

    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0})
    await hass.async_block_till_done()

    assert len(call_set_temperature) == 0


@pytest.mark.parametrize(
    ("state", "current_temp", "chars", "expected"),
    [
        # Cool mode uses the cooling threshold; heat mode uses the heating one.
        pytest.param(
            HVACMode.COOL,
            20.0,
            {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0},
            22.0,
            id="cool_uses_cooling_threshold",
        ),
        pytest.param(
            HVACMode.HEAT,
            20.0,
            {CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0},
            18.0,
            id="heat_uses_heating_threshold",
        ),
        # HEAT_COOL with both thresholds picks the one further from the temp.
        pytest.param(
            HVACMode.HEAT_COOL,
            19.0,
            {
                CHAR_COOLING_THRESHOLD_TEMPERATURE: 25.0,
                CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0,
            },
            25.0,  # |25-19| > |18-19|
            id="heat_cool_picks_further_cooling",
        ),
        pytest.param(
            HVACMode.HEAT_COOL,
            24.0,
            {
                CHAR_COOLING_THRESHOLD_TEMPERATURE: 25.0,
                CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0,
            },
            18.0,  # |18-24| > |25-24|
            id="heat_cool_picks_further_heating",
        ),
        # AUTO behaves like HEAT_COOL for a single set point.
        pytest.param(
            HVACMode.AUTO,
            24.0,
            {
                CHAR_COOLING_THRESHOLD_TEMPERATURE: 25.0,
                CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0,
            },
            18.0,  # |18-24| > |25-24|
            id="auto_picks_further_heating",
        ),
        pytest.param(
            HVACMode.AUTO,
            19.0,
            {
                CHAR_COOLING_THRESHOLD_TEMPERATURE: 25.0,
                CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0,
            },
            25.0,  # |25-19| > |18-19|
            id="auto_picks_further_cooling",
        ),
        # HEAT_COOL with a single threshold falls back to it.
        pytest.param(
            HVACMode.HEAT_COOL,
            20.0,
            {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0},
            22.0,
            id="heat_cool_single_cooling",
        ),
        pytest.param(
            HVACMode.HEAT_COOL,
            20.0,
            {CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0},
            18.0,
            id="heat_cool_single_heating",
        ),
        # An unknown mode falls back to whichever threshold was written.
        pytest.param(
            "unknown_mode",
            20.0,
            {CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0},
            22.0,
            id="unknown_mode_cooling",
        ),
        pytest.param(
            "unknown_mode",
            20.0,
            {CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0},
            18.0,
            id="unknown_mode_heating",
        ),
    ],
)
async def test_heatercooler_complex_temperature_selection(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    state: str,
    current_temp: float,
    chars: dict[str, float],
    expected: float,
) -> None:
    """Test single set point selection driven by threshold characteristic writes."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: current_temp,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    hass.states.async_set(entity_id, state, base_attrs)
    await hass.async_block_till_done()

    await _write_chars(hk_driver, acc, chars)
    await hass.async_block_till_done()

    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(expected, abs=0.1)


@pytest.mark.parametrize(
    "state",
    [STATE_UNKNOWN, STATE_UNAVAILABLE, "invalid_mode", HVACMode.AUTO],
)
async def test_heatercooler_target_state_unchanged_for_unusable_states(
    hass: HomeAssistant, hk_driver: HomeDriver, state: str
) -> None:
    """Test the target state is left unchanged for states with no mapping."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # A known Cool target is established from the current state
    assert acc.char_target_state.value == HC_TARGET_COOL

    # Unknown, unavailable, invalid, and unsupported Auto have no mapping, so
    # the target characteristic keeps its previous value.
    hass.states.async_set(entity_id, state, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == HC_TARGET_COOL


async def test_heatercooler_derive_action_edge_case(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the derived current state for modes without a heating/cooling action."""
    entity_id = "climate.test"
    features = ClimateEntityFeature.TARGET_TEMPERATURE
    hvac_modes = [
        HVACMode.HEAT,
        HVACMode.COOL,
        HVACMode.DRY,
        HVACMode.FAN_ONLY,
        HVACMode.OFF,
    ]
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: features,
        ClimateEntityCapabilityAttribute.HVAC_MODES: hvac_modes,
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20.0,
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Dry and fan modes have no heating/cooling action, so the state is idle
    hass.states.async_set(entity_id, HVACMode.DRY, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE

    hass.states.async_set(entity_id, HVACMode.FAN_ONLY, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE

    # Cool mode without a target temperature cannot derive an action
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            EntityStateAttribute.SUPPORTED_FEATURES: features,
            ClimateEntityCapabilityAttribute.HVAC_MODES: hvac_modes,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 20.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE

    # Heat mode already at temperature is idle, not heating
    hass.states.async_set(
        entity_id,
        HVACMode.HEAT,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 20.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_heat_cool_no_current_temp_diff(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test HEAT_COOL mode temperature selection when no current temperature available."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.HEAT_COOL,
            HVACMode.OFF,
        ],
        # No current temperature
    }

    # Create entity first
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    # HEAT_COOL with both thresholds but no current temp defaults to heating
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    hass.states.async_set(entity_id, HVACMode.HEAT_COOL, base_attrs)
    await hass.async_block_till_done()

    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 22.0,
            CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0,
        },
    )
    await hass.async_block_till_done()
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(18.0, abs=0.1)


async def test_heatercooler_derive_action_auto_without_thresholds(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test auto mode action derivation without a target temperature range."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.AUTO, HVACMode.OFF],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Without any setpoint the derived state is idle
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {**base_attrs, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.1},
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE

    # A single setpoint drives both sides of the hysteresis band
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 23.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_COOLING

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 19.0,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_HEATING

    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 21.1,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_off_at_startup_activates_displayed_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test turning on an off-at-startup entity activates the displayed mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The tile shows Auto, so turning on must activate Auto, not the first mode.
    assert acc.char_target_state.value == HC_TARGET_AUTO
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()
    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.AUTO
    )


@pytest.mark.parametrize(
    "mode_sequence",
    [
        pytest.param(
            [HVACMode.COOL, HVACMode.DRY, HVACMode.OFF], id="mode_change_to_dry"
        ),
        pytest.param([HVACMode.DRY, HVACMode.OFF], id="starts_in_dry"),
    ],
)
async def test_heatercooler_unrepresentable_mode_not_restored(
    hass: HomeAssistant, hk_driver: HomeDriver, mode_sequence: list[HVACMode]
) -> None:
    """Test a mode without a HomeKit target is not restored by Active."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.COOL,
            HVACMode.DRY,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, mode_sequence[0], base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    for mode in mode_sequence[1:]:
        hass.states.async_set(entity_id, mode, base_attrs)
        await hass.async_block_till_done()

    # Dry has no HomeKit target, so the tile shows Cool and turning
    # Active on must restore Cool, not Dry.
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()
    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    )


async def test_heatercooler_power_on_restores_last_active_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test going off keeps the last mode on the tile and power-on restores it."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_state.value == HC_TARGET_HEAT

    # Going off keeps the Heat target on the tile rather than flipping to Auto.
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_target_state.value == HC_TARGET_HEAT

    # Turning back on restores the mode the tile is showing.
    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    await _write_chars(hk_driver, acc, {CHAR_ACTIVE: 1})
    await hass.async_block_till_done()
    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.HEAT
    )


async def test_heatercooler_cool_mode_ignores_heating_threshold(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a heating-threshold write is ignored for a single-setpoint cool entity."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    # Cool mode uses the cooling threshold; a heating-threshold write is ignored.
    await _write_chars(hk_driver, acc, {CHAR_HEATING_THRESHOLD_TEMPERATURE: 18.0})
    await hass.async_block_till_done()
    assert len(call_set_temperature) == 0


async def test_heatercooler_batched_mode_decides_setpoint_side(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a mode written in the same batch decides the setpoint side."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_hvac_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_HVAC_MODE
    )
    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )

    # The entity is still heating, but the batch switches to Cool, so the
    # cooling threshold is the setpoint rather than being ignored.
    await _write_chars(
        hk_driver,
        acc,
        {
            CHAR_TARGET_HEATER_COOLER_STATE: HC_TARGET_COOL,
            CHAR_COOLING_THRESHOLD_TEMPERATURE: 24.0,
        },
    )
    await hass.async_block_till_done()

    assert (
        call_set_hvac_mode[-1].data[ClimateServiceArgument.HVAC_MODE] == HVACMode.COOL
    )
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(24.0, abs=0.1)


async def test_heatercooler_fan_only_target_falls_back(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a fan-only entity maps Auto to its mode and hides the thresholds."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.FAN_ONLY, HVACMode.OFF],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
    }

    hass.states.async_set(entity_id, HVACMode.FAN_ONLY, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # No heat/cool/range mode, so Auto maps to the first supported mode
    valid_values = acc.char_target_state.properties["ValidValues"]
    assert valid_values == {HVACMode.FAN_ONLY: HC_TARGET_AUTO}
    assert acc.char_target_state.value == HC_TARGET_AUTO

    # No target temperature support, so the threshold sliders are not exposed
    assert not hasattr(acc, "char_cool")
    assert not hasattr(acc, "char_heat")
    assert acc.char_speed.value == 100


async def test_heatercooler_off_only_target_falls_back_to_off(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a degenerate off-only entity maps Auto to off, not an unsupported mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.FAN_MODE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.OFF],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
    }

    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The only mode is off, so Auto maps to off rather than an unsupported Auto
    valid_values = acc.char_target_state.properties["ValidValues"]
    assert valid_values == {HVACMode.OFF: HC_TARGET_AUTO}


async def test_heatercooler_derive_action_cooling_triggered(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test _derive_action returns COOLING for auto mode when temp is significantly higher than target."""
    entity_id = "climate.test"

    # Test entity in auto mode with current temp higher than target + delta
    # Target will be ATTR_TARGET_TEMP_HIGH (20.0), current temp should be > target + 0.25 (delta)
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.AUTO, HVACMode.OFF],
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0,  # 2°C higher than target
            ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 20.0,  # Target (becomes the target in _derive_action)
            # Note: No ATTR_HVAC_ACTION so _derive_action gets called
        },
    )
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "HeaterCooler", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Current 22°C is above target 20°C plus the hysteresis band, so the
    # derived action is cooling.
    assert acc.char_current_state.value == HC_COOLING


async def test_heatercooler_zero_min_temp_preserved(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a reported min temperature of 0 is used, not the default floor."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.MIN_TEMP: 0.0,
        ClimateEntityCapabilityAttribute.MAX_TEMP: 30.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_cool.properties[PROP_MIN_VALUE] == 0.0


async def test_heatercooler_reports_humidity_via_linked_sensor(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a reported current humidity is exposed via a linked sensor."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["low", "high"],
        ClimateEntityStateAttribute.CURRENT_HUMIDITY: 55,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 55

    # Every service carries an explicit primary flag so the Home app shows
    # the HeaterCooler tile, not the linked humidity sensor
    serv = acc.get_service(SERV_HEATER_COOLER)
    assert serv.is_primary_service is True
    humidity_serv = acc.get_service(SERV_HUMIDITY_SENSOR)
    assert humidity_serv.is_primary_service is False
    assert humidity_serv.get_characteristic(CHAR_NAME).value == "Climate Humidity"

    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {**base_attrs, ClimateEntityStateAttribute.CURRENT_HUMIDITY: 60},
    )
    await hass.async_block_till_done()
    assert acc.char_current_humidity.value == 60


async def test_heatercooler_custom_fan_modes_no_rotation_speed(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test entities with only custom fan modes skip the rotation speed char."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        # Non-standard names that do not intersect the predefined speeds
        ClimateEntityCapabilityAttribute.FAN_MODES: ["quiet", "turbo"],
        ClimateEntityStateAttribute.FAN_MODE: "quiet",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    # This must not raise ZeroDivisionError during init
    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.ordered_fan_speeds == []
    assert not hasattr(acc, "char_speed")


async def test_heatercooler_custom_swing_modes_no_swing_char(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test entities with only custom swing modes skip the swing char."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.SWING_MODES: ["off", "custom"],
        ClimateEntityStateAttribute.SWING_MODE: "off",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.swing_on_mode is None
    assert not hasattr(acc, "char_swing")


async def test_heatercooler_derive_action_fahrenheit(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test derived action uses a unit independent hysteresis band."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        # hvac_action intentionally omitted so the action is derived
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 72.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # 72F current vs 68F target in cool mode is well past the 0.25C band
    assert acc.char_current_state.value == HC_COOLING

    # Within the hysteresis band (0.2F ~= 0.11C < 0.25C) stays idle
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 68.0,
            ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 68.2,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_derive_action_auto_with_thresholds(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test derived action in auto mode using the target temperature range."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE_RANGE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT_COOL,
            HVACMode.AUTO,
            HVACMode.OFF,
        ],
        # hvac_action intentionally omitted so the action is derived, and no
        # ATTR_TEMPERATURE so it falls back to the thresholds.
        ClimateEntityStateAttribute.TARGET_TEMP_HIGH: 24.0,
        ClimateEntityStateAttribute.TARGET_TEMP_LOW: 20.0,
        ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 26.0,
    }

    hass.states.async_set(entity_id, HVACMode.AUTO, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # 26°C is above the high threshold, so the derived action is cooling
    assert acc.char_current_state.value == HC_COOLING

    # Below the low threshold the derived action is heating
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {**base_attrs, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 18.0},
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_HEATING

    # Comfortably between the thresholds it stays idle, not heating
    hass.states.async_set(
        entity_id,
        HVACMode.AUTO,
        {**base_attrs, ClimateEntityStateAttribute.CURRENT_TEMPERATURE: 22.0},
    )
    await hass.async_block_till_done()
    assert acc.char_current_state.value == HC_IDLE


async def test_heatercooler_auto_fan_mode_linked_fan_service(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test an auto fan mode exposes the fan through a linked fan service."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["auto", "low", "high"],
        ClimateEntityStateAttribute.FAN_MODE: "auto",
        ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.COOLING,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # The rotation speed lives on the fan service, not the HeaterCooler
    assert CHAR_TARGET_FAN_STATE in acc.fan_chars
    assert CHAR_ROTATION_SPEED in acc.fan_chars
    assert CHAR_CURRENT_FAN_STATE in acc.fan_chars
    assert acc.char_target_fan_state.value == 1
    assert acc.char_current_fan_state.value == FAN_STATE_ACTIVE
    assert acc.char_fan_active.value == 1

    # Leaving auto selects the middle manual speed; re-enabling restores auto
    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    acc.char_target_fan_state.client_update_value(0)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "low"

    acc.char_target_fan_state.client_update_value(1)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "auto"

    # A manual fan mode is reflected back into the fan service chars
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            **base_attrs,
            ClimateEntityStateAttribute.FAN_MODE: "high",
            ClimateEntityStateAttribute.HVAC_ACTION: HVACAction.IDLE,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_fan_state.value == 0
    assert acc.char_speed.value == 100
    assert acc.char_current_fan_state.value == FAN_STATE_IDLE

    # Turning the unit off turns the fan inactive
    hass.states.async_set(entity_id, HVACMode.OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_fan_active.value == 0

    # An entity that is unavailable when the accessory is created starts
    # with the fan inactive; state change propagation filters unavailable
    # in the base accessory, so only the creation path sees it.
    hass.states.async_set(entity_id, STATE_UNAVAILABLE, base_attrs)
    await hass.async_block_till_done()
    acc_unavailable = HeaterCooler(hass, hk_driver, "Climate", entity_id, 2, None)
    assert acc_unavailable.char_fan_active.value == 0


@pytest.mark.parametrize(
    ("hvac_modes", "expected_category"),
    [
        pytest.param(
            [HVACMode.HEAT, HVACMode.COOL, HVACMode.OFF],
            CATEGORY_AIR_CONDITIONER,
            id="cooling_capable",
        ),
        pytest.param(
            [HVACMode.HEAT_COOL, HVACMode.OFF],
            CATEGORY_AIR_CONDITIONER,
            id="heat_cool",
        ),
        pytest.param(
            [HVACMode.HEAT, HVACMode.OFF],
            CATEGORY_HEATER,
            id="heat_only",
        ),
        pytest.param(
            [HVACMode.DRY, HVACMode.OFF],
            CATEGORY_AIR_CONDITIONER,
            id="dry_only_is_not_a_heater",
        ),
    ],
)
async def test_heatercooler_category(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    hvac_modes: list[HVACMode],
    expected_category: int,
) -> None:
    """Test the advertised category matches the device capabilities."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: hvac_modes,
    }

    hass.states.async_set(entity_id, hvac_modes[0], base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    assert acc.category == expected_category


async def test_heatercooler_auto_fan_service_without_speeds(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test auto plus on fan modes get a fan service without a speed slider."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["auto", "on"],
        ClimateEntityStateAttribute.FAN_MODE: "on",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert CHAR_TARGET_FAN_STATE in acc.fan_chars
    assert CHAR_ROTATION_SPEED not in acc.fan_chars
    assert not hasattr(acc, "char_speed")
    assert acc.char_target_fan_state.value == 0

    # Leaving auto falls back to the on mode
    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    acc.char_target_fan_state.client_update_value(0)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "on"


@pytest.mark.parametrize(
    ("state", "requested", "expected"),
    [
        pytest.param(HVACMode.COOL, 0, 1, id="running"),
        pytest.param(HVACMode.OFF, 1, 0, id="off"),
        pytest.param(STATE_UNKNOWN, 1, 0, id="unknown"),
        pytest.param(STATE_UNAVAILABLE, 1, 0, id="unavailable"),
    ],
)
async def test_heatercooler_fan_active_resets_without_off_mode(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    state: str,
    requested: int,
    expected: int,
) -> None:
    """Test rejected fan writes reflect the climate state without changing the fan mode."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["auto", "low", "high"],
        ClimateEntityStateAttribute.FAN_MODE: "low",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(entity_id, state, base_attrs)
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    with patch.object(acc, "publish") as publish:
        acc.char_fan_active.client_update_value(
            requested, HAPConnectionHandle(("127.0.0.1", 12345), 1)
        )
        await hass.async_block_till_done()

    assert len(call_set_fan_mode) == 0
    assert acc.char_fan_active.value == expected
    # The correction must also reach the controller that sent the write.
    publish.assert_any_call(expected, acc.char_fan_active, None, ANY)


async def test_heatercooler_fan_active_toggles_with_off_mode(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test the fan active toggle maps to the fan off and on modes."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [
            HVACMode.HEAT,
            HVACMode.COOL,
            HVACMode.OFF,
        ],
        ClimateEntityCapabilityAttribute.FAN_MODES: ["auto", "off", "low", "high"],
        ClimateEntityStateAttribute.FAN_MODE: "low",
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    call_set_fan_mode = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_FAN_MODE
    )
    acc.char_fan_active.client_update_value(0)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "off"

    acc.char_fan_active.client_update_value(1)
    await hass.async_block_till_done()
    assert call_set_fan_mode[-1].data[ClimateServiceArgument.FAN_MODE] == "low"


async def test_heatercooler_cool_only_single_threshold(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a cool-only entity exposes only the cooling threshold."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 22.0,
    }

    hass.states.async_set(entity_id, HVACMode.COOL, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert not hasattr(acc, "char_heat")
    assert acc.char_cool.value == pytest.approx(22.0, abs=0.1)

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 24.0})
    await hass.async_block_till_done()
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(24.0, abs=0.1)


async def test_heatercooler_heat_only_single_threshold(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a heat-only entity exposes only the heating threshold."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: ClimateEntityFeature.TARGET_TEMPERATURE,
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.HEAT, HVACMode.OFF],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 21.0,
    }

    hass.states.async_set(entity_id, HVACMode.HEAT, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    assert not hasattr(acc, "char_cool")
    assert acc.char_heat.value == pytest.approx(21.0, abs=0.1)

    call_set_temperature = async_mock_service(
        hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE
    )
    await _write_chars(hk_driver, acc, {CHAR_HEATING_THRESHOLD_TEMPERATURE: 19.0})
    await hass.async_block_till_done()
    assert call_set_temperature[-1].data[
        ClimateServiceArgument.TEMPERATURE
    ] == pytest.approx(19.0, abs=0.1)


async def test_heatercooler_dry_only_keeps_both_thresholds(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a dry-only entity with a setpoint keeps both thresholds."""
    entity_id = "climate.test"
    base_attrs = {
        ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.CELSIUS,
        EntityStateAttribute.SUPPORTED_FEATURES: (
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.SWING_MODE
        ),
        ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.DRY, HVACMode.OFF],
        ClimateEntityCapabilityAttribute.SWING_MODES: ["off", "vertical"],
        ClimateEntityStateAttribute.TARGET_TEMPERATURE: 23.0,
    }

    hass.states.async_set(entity_id, HVACMode.DRY, base_attrs)
    await hass.async_block_till_done()

    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    # Neither side is capable, so both stay to keep the setpoint controllable
    assert acc.char_cool.value == pytest.approx(23.0, abs=0.1)
    assert acc.char_heat.value == pytest.approx(23.0, abs=0.1)


async def test_heatercooler_set_temperature_within_limits(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a HomeKit setpoint is one the entity accepts."""
    entity_id = "climate.test"
    hass.states.async_set(
        entity_id,
        HVACMode.COOL,
        {
            ClimateEntityCapabilityAttribute.TEMPERATURE_UNIT: UnitOfTemperature.FAHRENHEIT,
            EntityStateAttribute.SUPPORTED_FEATURES: (
                ClimateEntityFeature.TARGET_TEMPERATURE
            ),
            ClimateEntityCapabilityAttribute.HVAC_MODES: [HVACMode.COOL, HVACMode.OFF],
            ClimateEntityCapabilityAttribute.MIN_TEMP: 66,
            ClimateEntityCapabilityAttribute.MAX_TEMP: 78,
            ClimateEntityStateAttribute.TARGET_TEMPERATURE: 70,
        },
    )
    await hass.async_block_till_done()
    acc = HeaterCooler(hass, hk_driver, "Climate", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    calls = async_mock_service(hass, CLIMATE_DOMAIN, ClimateService.SET_TEMPERATURE)

    # 78F is 25.56C, which the Home app sends as 25.6
    await _write_chars(hk_driver, acc, {CHAR_COOLING_THRESHOLD_TEMPERATURE: 25.6})
    await hass.async_block_till_done()

    assert len(calls) == 1
    assert calls[0].data[ClimateServiceArgument.TEMPERATURE] == 78
