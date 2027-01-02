"""Tests for Intesis Modbus gateways of brands other than MHI."""

import json
from pathlib import Path
from typing import Any

from _pytest.mark import ParameterSet
from intesis_gw_modbus import FanSpeed, VanePosition
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    FAN_AUTO,
    FAN_HIGH,
    FAN_LOW,
    FAN_MEDIUM,
    ClimateEntityCapabilityAttribute,
    ClimateEntityStateAttribute,
    HVACMode,
)
from homeassistant.components.intesis_modbus.const import (
    CONF_MODEL,
    CONF_TEMPERATURE_FORMAT,
    DOMAIN,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import DAIKIN_REGISTERS, HITACHI_REGISTERS, MOCK_ENTRY_DATA, brand_registers

DAIKIN_ENTRY_DATA = {
    **MOCK_ENTRY_DATA,
    CONF_MODEL: "INMBSDAI001R000",
    CONF_TEMPERATURE_FORMAT: "celsius",
}
HITACHI_ENTRY_DATA = {**MOCK_ENTRY_DATA, CONF_MODEL: "INMBSHIT001R000"}

STRINGS = (
    Path(__file__).parents[3] / "homeassistant/components/intesis_modbus/strings.json"
)

# What every gateway has, whatever the brand of its air conditioner
COMMON_ENTITIES = {
    "binary_sensor.{}_air_conditioner_alarm",
    "button.{}_air_conditioner_clear_external_temperature_reference",
    "climate.{}_air_conditioner",
    "number.{}_air_conditioner_external_temperature_reference",
    "number.{}_air_conditioner_open_window_timeout",
    "sensor.{}_air_conditioner_applied_setpoint",
    "sensor.{}_air_conditioner_error_code",
    "sensor.{}_air_conditioner_operation_time",
    "sensor.{}_error",
    "switch.{}_air_conditioner_remote_controller_lock",
    "switch.{}_air_conditioner_window_contact",
    "switch.{}_gateway_disabled",
}
DAIKIN_ENTITIES = {"sensor.{}_undervoltage_time"}
HITACHI_ENTITIES = {
    "binary_sensor.{}_air_conditioner_window",
    "button.{}_air_conditioner_reset_error",
    "button.{}_restart",
    "sensor.{}_air_conditioner_return_path_temperature",
    "switch.{}_bus_master",
}
PANASONIC_ENTITIES = {
    "binary_sensor.{}_air_conditioner_window",
    "button.{}_restart",
    "sensor.{}_air_conditioner_input_reference_temperature",
    "sensor.{}_air_conditioner_return_path_temperature",
}
SAMSUNG_ENTITIES = {
    "button.{}_restart",
    "sensor.{}_air_conditioner_return_path_temperature",
    "switch.{}_bus_master",
}
LG_ENTITIES = {
    "binary_sensor.{}_air_conditioner_window",
    "button.{}_restart",
    "sensor.{}_air_conditioner_input_reference_temperature",
    "switch.{}_bus_master",
}


def _entities_param(
    model: str, own_entities: set[str], manufacturer: str
) -> ParameterSet:
    """A gateway of a model seeded with what its manual documents."""
    return pytest.param(
        {**MOCK_ENTRY_DATA, CONF_MODEL: model},
        brand_registers(model),
        own_entities,
        manufacturer,
        id=manufacturer.lower().replace(" ", "_"),
    )


def _positions(count: int) -> list[str]:
    return [f"position_{position}" for position in range(1, count + 1)]


def _climate_param(
    model: str,
    registers: dict[int, int],
    fan_modes: list[str],
    swing_modes: list[str],
    limits: tuple[float, float],
    **entry_data: Any,
) -> ParameterSet:
    """A gateway of a model and what its climate entity must offer."""
    return pytest.param(
        {**MOCK_ENTRY_DATA, CONF_MODEL: model, **entry_data},
        brand_registers(model) | registers,
        fan_modes,
        swing_modes,
        limits,
        id=model,
    )


@pytest.mark.parametrize(
    ("entry_data", "gateway_registers", "fan_modes", "swing_modes", "limits"),
    [
        pytest.param(
            DAIKIN_ENTRY_DATA,
            DAIKIN_REGISTERS,
            ["auto", "low", "medium", "high"],
            [*_positions(5), "swing"],
            (16, 31),
            id="INMBSDAI001R000",
        ),
        pytest.param(
            HITACHI_ENTRY_DATA,
            HITACHI_REGISTERS,
            ["auto", "low", "medium", "high", "powerful"],
            [*_positions(7), "swing"],
            (17, 32),
            id="INMBSHIT001R000",
        ),
        _climate_param(
            "INMBSPAN001R000",
            {2: 3, 3: 0},
            ["auto", "low", "medium", "high"],
            ["auto", *_positions(5), "swing"],
            (16, 30),
        ),
        _climate_param(
            "INMBSTOS001R000",
            {2: 3, 3: 7},
            ["auto", "low", "medium", "high"],
            [*_positions(7), "swing"],
            (16, 32),
        ),
        _climate_param(
            "INMBSSAM001R000",
            {2: 3, 3: 0},
            ["auto", "low", "medium", "high"],
            ["auto", "swing"],
            (18, 30),
        ),
        _climate_param(
            "INMBSHIS001R000",
            {2: 4, 3: 7},
            ["auto", "low", "medium", "high", "powerful"],
            [*_positions(7), "swing"],
            (16, 30),
        ),
        _climate_param(
            "INMBSMIT001I000",
            {2: 3, 3: 0},
            ["auto", "low", "medium_1", "medium_2", "high"],
            ["auto", *_positions(5), "swing"],
            (16, 32),
        ),
        _climate_param(
            "INMBSLGE001R000",
            {2: 7, 3: 11},
            ["auto", *(f"speed_{speed}" for speed in range(1, 8))],
            ["no_swing", *_positions(4), "swing", "swirl"],
            (16, 30),
        ),
    ],
)
@pytest.mark.usefixtures("init_integration")
async def test_climate_offers_what_the_brand_has(
    hass: HomeAssistant,
    entry_data: dict[str, Any],
    gateway_registers: dict[int, int],
    fan_modes: list[str],
    swing_modes: list[str],
    limits: tuple[float, float],
) -> None:
    """The fan speeds, vane positions and setpoint range are the brand's own."""
    model = entry_data[CONF_MODEL].lower()
    state = hass.states.get(f"climate.{model}_air_conditioner")
    assert state is not None
    assert state.state in (HVACMode.HEAT, HVACMode.COOL)
    assert state.attributes[ClimateEntityCapabilityAttribute.FAN_MODES] == fan_modes
    assert (
        state.attributes[ClimateEntityStateAttribute.FAN_MODE]
        == fan_modes[gateway_registers[2]]
    )
    assert state.attributes[ClimateEntityCapabilityAttribute.SWING_MODES] == swing_modes
    assert state.attributes[ClimateEntityStateAttribute.SWING_MODE] in swing_modes
    assert (
        state.attributes[ClimateEntityCapabilityAttribute.MIN_TEMP],
        state.attributes[ClimateEntityCapabilityAttribute.MAX_TEMP],
    ) == limits


def test_every_mode_a_gateway_can_report_has_a_name() -> None:
    """A fan speed or vane position without a translation would show its key."""
    attributes = json.loads(STRINGS.read_text())["entity"]["climate"][
        "air_conditioner"
    ]["state_attributes"]
    built_in = {FAN_AUTO, FAN_LOW, FAN_MEDIUM, FAN_HIGH}
    assert set(attributes["fan_mode"]["state"]) == set(FanSpeed) - built_in
    assert set(attributes["swing_mode"]["state"]) == set(VanePosition)


@pytest.mark.parametrize(
    ("entry_data", "gateway_registers", "own_entities", "manufacturer"),
    [
        pytest.param(
            DAIKIN_ENTRY_DATA,
            DAIKIN_REGISTERS,
            DAIKIN_ENTITIES,
            "Daikin",
            id="daikin",
        ),
        pytest.param(
            HITACHI_ENTRY_DATA,
            HITACHI_REGISTERS,
            HITACHI_ENTITIES,
            "Hitachi",
            id="hitachi",
        ),
        _entities_param("INMBSPAN001R000", PANASONIC_ENTITIES, "Panasonic"),
        _entities_param("INMBSTOS001R000", set(), "Toshiba"),
        _entities_param("INMBSSAM001R000", SAMSUNG_ENTITIES, "Samsung"),
        _entities_param("INMBSHIS001R000", HITACHI_ENTITIES, "Hisense"),
        _entities_param("INMBSMIT001I000", set(), "Mitsubishi Electric"),
        _entities_param("INMBSLGE001R000", LG_ENTITIES, "LG"),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_gateway_only_gets_the_entities_it_has_registers_for(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    init_integration: MockConfigEntry,
    own_entities: set[str],
    manufacturer: str,
) -> None:
    """An entity on a register the brand's gateway lacks is not created."""
    prefix = init_integration.title.lower()
    entity_ids = {
        entity.entity_id
        for entity in er.async_entries_for_config_entry(
            entity_registry, init_integration.entry_id
        )
    }
    assert entity_ids == {
        entity_id.format(prefix) for entity_id in COMMON_ENTITIES | own_entities
    }
    # None of them is left without a value because its register is missing
    for entity_id in entity_ids:
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state != "unavailable"
    unit = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{init_integration.entry_id}_unit"), init_integration.entry_id
    )
    assert unit is not None
    assert unit.manufacturer == manufacturer
