"""Test Statistics component setup process."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components import statistics
from homeassistant.components.statistics import DOMAIN
from homeassistant.components.statistics.config_flow import StatisticsConfigFlowHandler
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_entity_registry_updated_event


@pytest.fixture
def sensor_config_entry(hass: HomeAssistant) -> er.RegistryEntry:
    """Fixture to create a sensor config entry."""
    sensor_config_entry = MockConfigEntry()
    sensor_config_entry.add_to_hass(hass)
    return sensor_config_entry


@pytest.fixture
def sensor_device(
    device_registry: dr.DeviceRegistry, sensor_config_entry: ConfigEntry
) -> dr.DeviceEntry:
    """Fixture to create a sensor device."""
    return device_registry.async_get_or_create(
        config_entry_id=sensor_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:EF")},
    )


@pytest.fixture
def sensor_entity_entry(
    entity_registry: er.EntityRegistry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
) -> er.RegistryEntry:
    """Fixture to create a sensor entity entry."""
    return entity_registry.async_get_or_create(
        "sensor",
        "test",
        "unique",
        config_entry=sensor_config_entry,
        device_id=sensor_device.id,
        original_name="ABC",
    )


@pytest.fixture
def statistics_config_entry(
    hass: HomeAssistant,
    sensor_entity_entry: er.RegistryEntry,
) -> MockConfigEntry:
    """Fixture to create a statistics config entry."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My statistics",
            "entity_id": sensor_entity_entry.entity_id,
            "state_characteristic": "mean",
            "keep_last_sample": False,
            "percentile": 50.0,
            "precision": 2.0,
            "sampling_size": 20.0,
        },
        title="My statistics",
        version=StatisticsConfigFlowHandler.VERSION,
        minor_version=StatisticsConfigFlowHandler.MINOR_VERSION,
    )

    config_entry.add_to_hass(hass)

    return config_entry


def track_entity_registry_actions(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Track entity registry actions for an entity."""
    events = []

    @callback
    def add_event(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Add entity registry updated event to the list."""
        events.append(event.data["action"])

    async_track_entity_registry_updated_event(hass, entity_id, add_event)

    return events


async def test_unload_entry(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Test unload an entry."""

    assert loaded_entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED


async def test_async_handle_source_entity_changes_source_entity_removed(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    statistics_config_entry: MockConfigEntry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the statistics config entry is removed when the source entity is removed."""
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    events = track_entity_registry_actions(hass, statistics_entity_entry.entity_id)

    # Remove the source device, this removes the source sensor
    with patch(
        "homeassistant.components.statistics.async_unload_entry",
        wraps=statistics.async_unload_entry,
    ) as mock_unload_entry:
        device_registry.async_remove_device(sensor_device.id)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the helper entity is removed
    assert not entity_registry.async_get("sensor.mock_title_my_statistics")

    # Check that the device is removed
    assert not device_registry.async_get(sensor_device.id)

    # Check that the statistics config entry is removed
    assert statistics_config_entry.entry_id not in hass.config_entries.async_entry_ids()

    # Check we got the expected events: the helper entity's device link is
    # cleared when the source device is removed (the helper entity belongs to
    # the statistics config entry, not the removed source device's config entry), then
    # the helper entity is removed when the statistics config entry is removed.
    # Both registry actions are observed in fire order.
    assert events == ["update", "remove"]


async def test_async_handle_source_entity_changes_source_entity_removed_shared_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    statistics_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the source entity is removed but the source device is not removed."""
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    events = track_entity_registry_actions(hass, statistics_entity_entry.entity_id)

    # Remove the source entity, this does not remove the source device
    with patch(
        "homeassistant.components.statistics.async_unload_entry",
        wraps=statistics.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_remove(sensor_entity_entry.entity_id)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the helper entity is removed
    assert not entity_registry.async_get("sensor.mock_title_my_statistics")

    # Check that the source device is not removed
    assert device_registry.async_get(sensor_device.id) is not None

    # Check that the statistics config entry is not in the device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    # Check that the statistics config entry is removed
    assert statistics_config_entry.entry_id not in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    assert events == ["remove"]


async def test_async_handle_source_entity_changes_source_entity_removed_from_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    statistics_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the source entity removed from the source device."""
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    events = track_entity_registry_actions(hass, statistics_entity_entry.entity_id)

    # Remove the source sensor from the device
    with patch(
        "homeassistant.components.statistics.async_unload_entry",
        wraps=statistics.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, device_id=None
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the entity is no longer linked to the source device
    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id is None

    # Check that the statistics config entry is not in the device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    # Check that the statistics config entry is not removed
    assert statistics_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    assert events == ["update"]


async def test_async_handle_source_entity_changes_source_entity_moved_other_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    statistics_config_entry: MockConfigEntry,
    sensor_config_entry: ConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the source entity is moved to another device."""
    sensor_device_2 = device_registry.async_get_or_create(
        config_entry_id=sensor_config_entry.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "12:34:56:AB:CD:FF")},
    )

    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id
    sensor_device_2 = device_registry.async_get(sensor_device_2.id)
    assert sensor_device_2.config_entry_id != statistics_config_entry.entry_id

    events = track_entity_registry_actions(hass, statistics_entity_entry.entity_id)

    # Move the source sensor to another device
    with patch(
        "homeassistant.components.statistics.async_unload_entry",
        wraps=statistics.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, device_id=sensor_device_2.id
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the entity is linked to the other device
    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_device_2.id

    # Check that the history_stats config entry is not in any of the devices
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id
    sensor_device_2 = device_registry.async_get(sensor_device_2.id)
    assert sensor_device_2.config_entry_id != statistics_config_entry.entry_id

    # Check that the statistics config entry is not removed
    assert statistics_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    assert events == ["update"]


async def test_async_handle_source_entity_new_entity_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    statistics_config_entry: MockConfigEntry,
    sensor_device: dr.DeviceEntry,
    sensor_entity_entry: er.RegistryEntry,
) -> None:
    """Test the source entity's entity ID is changed."""
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    events = track_entity_registry_actions(hass, statistics_entity_entry.entity_id)

    # Change the source entity's entity ID
    with patch(
        "homeassistant.components.statistics.async_unload_entry",
        wraps=statistics.async_unload_entry,
    ) as mock_unload_entry:
        entity_registry.async_update_entity(
            sensor_entity_entry.entity_id, new_entity_id="sensor.new_entity_id"
        )
        await hass.async_block_till_done()
    mock_unload_entry.assert_called_once()

    # Check that the statistics config entry is updated with the new entity ID
    assert statistics_config_entry.options["entity_id"] == "sensor.new_entity_id"

    # Check that the helper config is not in the device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id

    # Check that the statistics config entry is not removed
    assert statistics_config_entry.entry_id in hass.config_entries.async_entry_ids()

    # Check we got the expected events
    assert events == []


async def test_buffer_kept_when_source_renamed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensor_entity_entry: er.RegistryEntry,
    statistics_config_entry: MockConfigEntry,
) -> None:
    """Test the buffer is kept when a rename of the source reloads the helper."""
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()
    (statistics_entity,) = er.async_entries_for_config_entry(
        entity_registry, statistics_config_entry.entry_id
    )
    for value in ("10", "20"):
        hass.states.async_set(sensor_entity_entry.entity_id, value)
        await hass.async_block_till_done()
    assert hass.states.get(statistics_entity.entity_id).state == "15.0"

    entity_registry.async_update_entity(
        sensor_entity_entry.entity_id, new_entity_id="sensor.new_entity_id"
    )
    await hass.async_block_till_done()

    assert statistics_config_entry.options["entity_id"] == "sensor.new_entity_id"
    assert hass.states.get(statistics_entity.entity_id).state == "15.0"


async def test_buffer_kept_when_source_registered_then_renamed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the buffer is kept when the source is registered after setup and renamed."""
    statistics_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My statistics",
            "entity_id": "sensor.source",
            "state_characteristic": "mean",
            "keep_last_sample": False,
            "percentile": 50.0,
            "precision": 2.0,
            "sampling_size": 20.0,
        },
        title="My statistics",
        version=StatisticsConfigFlowHandler.VERSION,
        minor_version=StatisticsConfigFlowHandler.MINOR_VERSION,
    )
    statistics_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()
    (statistics_entity,) = er.async_entries_for_config_entry(
        entity_registry, statistics_config_entry.entry_id
    )
    for value in ("10", "20"):
        hass.states.async_set("sensor.source", value)
        await hass.async_block_till_done()
    assert hass.states.get(statistics_entity.entity_id).state == "15.0"

    # The source is removed and added again with a unique ID
    hass.states.async_remove("sensor.source")
    entity_registry.async_get_or_create(
        "sensor", "test", "unique", suggested_object_id="source"
    )
    await hass.async_block_till_done()
    entity_registry.async_update_entity(
        "sensor.source", new_entity_id="sensor.new_entity_id"
    )
    await hass.async_block_till_done()

    assert statistics_config_entry.options["entity_id"] == "sensor.new_entity_id"
    assert hass.states.get(statistics_entity.entity_id).state == "15.0"


async def test_migration_1_1(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    sensor_entity_entry: er.RegistryEntry,
    sensor_device: dr.DeviceEntry,
) -> None:
    """Test migration from v1.1 keeps the helper entity linked to the source device."""

    statistics_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My statistics",
            "entity_id": sensor_entity_entry.entity_id,
            "state_characteristic": "mean",
            "keep_last_sample": False,
            "percentile": 50.0,
            "precision": 2.0,
            "sampling_size": 20.0,
        },
        title="My statistics",
        version=1,
        minor_version=1,
    )
    statistics_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    assert statistics_config_entry.state is ConfigEntryState.LOADED

    # Check that the helper config entry is not in the device and the helper entity
    # is linked to the source device
    sensor_device = device_registry.async_get(sensor_device.id)
    assert sensor_device.config_entry_id != statistics_config_entry.entry_id
    statistics_entity_entry = entity_registry.async_get(
        "sensor.mock_title_my_statistics"
    )
    assert statistics_entity_entry.device_id == sensor_entity_entry.device_id

    assert statistics_config_entry.version == 1
    assert statistics_config_entry.minor_version == 3


async def test_migration_1_2_removes_zero_sampling_size(
    hass: HomeAssistant,
) -> None:
    """Test migration from v1.2 removes a sampling size of 0 from the options."""
    statistics_config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My statistics",
            "entity_id": "sensor.test",
            "state_characteristic": "mean",
            "keep_last_sample": False,
            "percentile": 50.0,
            "precision": 2.0,
            "sampling_size": 0.0,
            "max_age": {"hours": 1, "minutes": 0, "seconds": 0},
        },
        title="My statistics",
        version=1,
        minor_version=2,
    )
    statistics_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(statistics_config_entry.entry_id)
    await hass.async_block_till_done()

    # The invalid sampling size of 0 must be removed and the entry migrated.
    assert "sampling_size" not in statistics_config_entry.options
    assert statistics_config_entry.version == 1
    assert statistics_config_entry.minor_version == 3


async def test_migration_from_future_version(
    hass: HomeAssistant,
) -> None:
    """Test migration from future version."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "name": "My statistics",
            "entity_id": "sensor.test",
            "state_characteristic": "mean",
            "keep_last_sample": False,
            "percentile": 50.0,
            "precision": 2.0,
            "sampling_size": 20.0,
        },
        title="My statistics",
        version=2,
        minor_version=1,
    )
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.MIGRATION_ERROR
