"""Tests for Intesis Modbus gateways of brands other than MHI."""

from _pytest.mark import ParameterSet
import pytest
from pytest_homeassistant.common import MockConfigEntry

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
