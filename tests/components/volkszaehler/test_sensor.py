"""Tests for the Volkszaehler sensor platform."""

from unittest.mock import AsyncMock

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.volkszaehler.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_sensor_device_and_entity_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the sensor is associated with its channel device and uses an entity name."""
    mock_api.return_value.data = {"rows": []}
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "existing-uuid"), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "existing-uuid"
    assert device.manufacturer == "Volkszaehler"

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "existing-uuid_average"
    )
    assert entity_id is not None
    entity = entity_registry.async_get(entity_id)
    assert entity is not None
    assert entity.device_id == device.id
    assert entity.original_name == "Average"
    assert entity.has_entity_name
