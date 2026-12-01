"""Test the tq_energymanager sensors."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tq_energymanager.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


@pytest.mark.parametrize(
    ("entity_id", "key", "state", "unit"),
    [
        ("purchase_active_power", "active_power_purchase", "123.4", "W"),
        ("purchase_active_energy", "active_energy_purchase", "5000.0", "Wh"),
        ("feed_in_active_power", "active_power_feedin", "0.0", "W"),
        ("feed_in_active_energy", "active_energy_feedin", "250.5", "Wh"),
        ("supply_frequency", "supply_frequency", "50.01", "Hz"),
    ],
)
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    mock_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    entity_id: str,
    key: str,
    state: str,
    unit: str,
) -> None:
    """Test the sensor states, unique ids and the device."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = f"sensor.energy_manager_300_{entity_id}"
    sensor = hass.states.get(entity_id)
    assert sensor is not None
    assert sensor.state == state
    assert sensor.attributes["unit_of_measurement"] == unit

    entry = entity_registry.async_get(entity_id)
    assert entry.unique_id == f"12345678_{key}"

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "12345678"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.manufacturer == "TQ-Automation"
    assert device.serial_number == "12345678"
