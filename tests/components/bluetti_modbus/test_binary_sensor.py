"""Tests for the BLUETTI Modbus binary sensor entities."""

from unittest.mock import patch

from modbus_connection.mock import MockModbusUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import setup_integration

FAULT_ENTITY = "binary_sensor.balco_260_inverter_fault"
WARNING_ENTITY = "binary_sensor.balco_260_inverter_warning"
E012_ENTITY = "binary_sensor.balco_260_e012_main_relay_failure"
E013_ENTITY = "binary_sensor.balco_260_e013_grid_relay_failure"
E116_ENTITY = "binary_sensor.balco_260_e116_grid_frequency_too_low"
E130_ENTITY = "binary_sensor.balco_260_e130_iot_communication_abnormality"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_binary_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """All binary sensor entities and their states match the snapshot."""
    with patch(
        "homeassistant.components.bluetti_modbus.PLATFORMS", [Platform.BINARY_SENSOR]
    ):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_code_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Only the fault and warning summaries are enabled by default."""
    await setup_integration(hass, mock_config_entry)

    assert hass.states.get(FAULT_ENTITY) is not None
    assert hass.states.get(WARNING_ENTITY) is not None
    entry = entity_registry.async_get(E012_ENTITY)
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("registers", "expected"),
    [
        pytest.param(
            {},
            {
                FAULT_ENTITY: STATE_OFF,
                WARNING_ENTITY: STATE_OFF,
                E012_ENTITY: STATE_OFF,
                E116_ENTITY: STATE_OFF,
            },
            id="none",
        ),
        pytest.param(
            # Read while the BLUETTI app showed E012.
            {50027: 2048},
            {
                FAULT_ENTITY: STATE_ON,
                WARNING_ENTITY: STATE_OFF,
                E012_ENTITY: STATE_ON,
                E013_ENTITY: STATE_OFF,
            },
            id="fault_e012",
        ),
        pytest.param(
            # Read while the BLUETTI app showed E116.
            {50023: 8, 50024: 2},
            {
                FAULT_ENTITY: STATE_OFF,
                WARNING_ENTITY: STATE_ON,
                E116_ENTITY: STATE_ON,
                E130_ENTITY: STATE_ON,
            },
            id="warnings_e116_e130",
        ),
        pytest.param(
            # Bit 12 of 50028 is reserved in BLUETTI's table.
            {50028: 1 << 12},
            {FAULT_ENTITY: STATE_ON, E012_ENTITY: STATE_OFF},
            id="reserved_fault_bit",
        ),
    ],
)
async def test_fault_and_warning_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_modbus_unit: MockModbusUnit,
    registers: dict[int, int],
    expected: dict[str, str],
) -> None:
    """The summaries and code sensors follow the bits the device reports."""
    mock_modbus_unit.holding.update(registers)

    await setup_integration(hass, mock_config_entry)

    for entity_id, state in expected.items():
        assert hass.states.is_state(entity_id, state)
