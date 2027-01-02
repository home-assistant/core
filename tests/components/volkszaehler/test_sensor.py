"""Tests for the Volkszaehler sensor platform."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import MockConfigEntry
from volkszaehler.exceptions import VolkszaehlerApiConnectionError

from homeassistant.components.volkszaehler.const import DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity_component import async_update_entity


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


async def test_sensor_values_and_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensor values and the unavailable state after a connection error."""
    mock_api.return_value.data = {"rows": []}
    mock_api.return_value.average = 12.345
    mock_api.return_value.consumption = 1234.567
    mock_api.return_value.max = 987.654
    mock_api.return_value.min = 0.123

    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for sensor in ("average", "consumption", "max", "min"):
        freezer.tick(timedelta(minutes=1, seconds=1))
        await async_update_entity(hass, f"sensor.existing_uuid_{sensor}")

    assert mock_api.get_data.await_count == 5

    state = hass.states.get("sensor.existing_uuid_average")
    assert state is not None
    assert state.state == "12.35"
    state = hass.states.get("sensor.existing_uuid_consumption")
    assert state is not None
    assert state.state == "1234.57"
    state = hass.states.get("sensor.existing_uuid_max")
    assert state is not None
    assert state.state == "987.65"
    state = hass.states.get("sensor.existing_uuid_min")
    assert state is not None
    assert state.state == "0.12"

    mock_api.get_data.side_effect = None
    mock_api.return_value.data = None
    mock_api.return_value.average = 99.999
    freezer.tick(timedelta(minutes=1, seconds=1))
    await async_update_entity(hass, "sensor.existing_uuid_average")
    state = hass.states.get("sensor.existing_uuid_average")
    assert state is not None
    assert state.state == "12.35"

    async def get_data_with_connection_error() -> None:
        mock_api.return_value.data = None
        raise VolkszaehlerApiConnectionError

    mock_api.get_data.side_effect = get_data_with_connection_error
    freezer.tick(timedelta(minutes=1, seconds=1))
    await async_update_entity(hass, "sensor.existing_uuid_average")
    assert mock_api.get_data.await_count == 7
    state = hass.states.get("sensor.existing_uuid_average")
    assert state is not None
    assert state.state == "unavailable"
