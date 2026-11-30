"""Tests for the Area Registry."""

from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import ANY, async_capture_events, flush_store

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import PERCENTAGE, EntityStateAttribute, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)
from homeassistant.util.dt import utcnow


@pytest.fixture
async def mock_temperature_humidity_entity(hass: HomeAssistant) -> None:
    """Mock temperature and humidity sensors."""
    hass.states.async_set(
        "sensor.mock_temperature",
        "20",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: UnitOfTemperature.CELSIUS,
        },
    )
    hass.states.async_set(
        "sensor.mock_humidity",
        "50",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.HUMIDITY,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
        },
    )


@pytest.fixture
async def mock_occupancy_entity(hass: HomeAssistant) -> None:
    """Mock occupancy and motion binary sensors."""
    hass.states.async_set(
        "binary_sensor.mock_occupancy",
        "on",
        {EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY},
    )
    hass.states.async_set(
        "binary_sensor.mock_motion",
        "off",
        {EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.MOTION},
    )


async def test_list_areas(area_registry: ar.AreaRegistry) -> None:
    """Make sure that we can read areas."""
    area_registry.async_create("mock")

    areas = area_registry.async_list_areas()

    assert len(areas) == len(area_registry.areas)


@pytest.mark.usefixtures("mock_occupancy_entity")
async def test_create_area(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    area_registry: ar.AreaRegistry,
    mock_temperature_humidity_entity: None,
) -> None:
    """Make sure that we can create an area."""
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)

    # Create area with only mandatory parameters
    area = area_registry.async_create("mock")

    assert area == ar.AreaEntry(
        aliases=set(),
        floor_id=None,
        icon=None,
        id=ANY,
        labels=set(),
        name="mock",
        occupancy_entity_id=None,
        picture=None,
        created_at=utcnow(),
        modified_at=utcnow(),
        temperature_entity_id=None,
        humidity_entity_id=None,
    )
    assert len(area_registry.areas) == 1

    freezer.tick(timedelta(minutes=5))

    await hass.async_block_till_done()

    assert len(update_events) == 1
    assert update_events[-1].data == {
        "action": "create",
        "area_id": area.id,
    }

    # Create area with all parameters
    area2 = area_registry.async_create(
        "mock 2",
        aliases={"alias_1", "alias_2"},
        labels={"label1", "label2"},
        occupancy_entity_id="binary_sensor.mock_occupancy",
        picture="/image/example.png",
        temperature_entity_id="sensor.mock_temperature",
        humidity_entity_id="sensor.mock_humidity",
    )

    assert area2 == ar.AreaEntry(
        aliases={"alias_1", "alias_2"},
        floor_id=None,
        icon=None,
        id=ANY,
        labels={"label1", "label2"},
        name="mock 2",
        occupancy_entity_id="binary_sensor.mock_occupancy",
        picture="/image/example.png",
        created_at=utcnow(),
        modified_at=utcnow(),
        temperature_entity_id="sensor.mock_temperature",
        humidity_entity_id="sensor.mock_humidity",
    )
    assert len(area_registry.areas) == 2
    assert area.created_at != area2.created_at
    assert area.modified_at != area2.modified_at

    await hass.async_block_till_done()

    assert len(update_events) == 2
    assert update_events[-1].data == {
        "action": "create",
        "area_id": area2.id,
    }


async def test_create_area_with_name_already_in_use(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """Make sure that we can't create an area with a name already in use."""
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)
    area_registry.async_create("mock")

    with pytest.raises(ValueError) as e_info:
        area_registry.async_create("mock")
    assert str(e_info.value) == "The name mock (mock) is already in use"

    await hass.async_block_till_done()

    assert len(area_registry.areas) == 1
    assert len(update_events) == 1


async def test_create_area_with_id_already_in_use(
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure that we can't create an area with a name already in use."""
    area1 = area_registry.async_create("mock")

    updated_area1 = area_registry.async_update(area1.id, name="New Name")
    assert updated_area1.id == area1.id

    area2 = area_registry.async_create("mock")
    assert area2.id == "mock_2"


async def test_delete_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure that we can delete an area."""
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)
    area = area_registry.async_create("mock")

    area_registry.async_delete(area.id)

    assert not area_registry.areas

    await hass.async_block_till_done()

    assert len(update_events) == 2
    assert update_events[0].data == {
        "action": "create",
        "area_id": area.id,
    }
    assert update_events[1].data == {
        "action": "remove",
        "area_id": area.id,
    }


async def test_delete_non_existing_area(area_registry: ar.AreaRegistry) -> None:
    """Make sure that we can't delete an area that doesn't exist."""
    area_registry.async_create("mock")

    with pytest.raises(KeyError):
        await area_registry.async_delete("")

    assert len(area_registry.areas) == 1


@pytest.mark.usefixtures("mock_occupancy_entity")
async def test_update_area(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    label_registry: lr.LabelRegistry,
    freezer: FrozenDateTimeFactory,
    mock_temperature_humidity_entity: None,
) -> None:
    """Make sure that we can read areas."""
    created_at = datetime.fromisoformat("2024-01-01T01:00:00+00:00")
    freezer.move_to(created_at)
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)
    floor_registry.async_create("first")
    area = area_registry.async_create("mock")
    assert area.modified_at == created_at

    modified_at = datetime.fromisoformat("2024-02-01T01:00:00+00:00")
    freezer.move_to(modified_at)

    updated_area = area_registry.async_update(
        area.id,
        aliases={"alias_1", "alias_2"},
        floor_id="first",
        icon="mdi:garage",
        labels={"label1", "label2"},
        name="mock1",
        occupancy_entity_id="binary_sensor.mock_motion",
        picture="/image/example.png",
        temperature_entity_id="sensor.mock_temperature",
        humidity_entity_id="sensor.mock_humidity",
    )

    assert updated_area != area
    assert updated_area == ar.AreaEntry(
        aliases={"alias_1", "alias_2"},
        floor_id="first",
        icon="mdi:garage",
        id=ANY,
        labels={"label1", "label2"},
        name="mock1",
        occupancy_entity_id="binary_sensor.mock_motion",
        picture="/image/example.png",
        created_at=created_at,
        modified_at=modified_at,
        temperature_entity_id="sensor.mock_temperature",
        humidity_entity_id="sensor.mock_humidity",
    )
    assert len(area_registry.areas) == 1

    await hass.async_block_till_done()

    assert len(update_events) == 2
    assert update_events[0].data == {
        "action": "create",
        "area_id": area.id,
    }
    assert update_events[1].data == {
        "action": "update",
        "area_id": area.id,
    }


async def test_update_area_with_same_name(area_registry: ar.AreaRegistry) -> None:
    """Make sure that we can reapply the same name to the area."""
    area = area_registry.async_create("mock")

    updated_area = area_registry.async_update(area.id, name="mock")

    assert updated_area == area
    assert len(area_registry.areas) == 1


async def test_update_area_with_same_name_change_case(
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure that we can reapply the same name with a different case to the area."""
    area = area_registry.async_create("mock")

    updated_area = area_registry.async_update(area.id, name="Mock")

    assert updated_area.name == "Mock"
    assert updated_area.id == area.id
    assert updated_area.normalized_name == area.normalized_name
    assert len(area_registry.areas) == 1


async def test_update_area_with_name_already_in_use(
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Make sure that we can't update an area with a name already in use."""
    floor = floor_registry.async_create("mock")
    floor_id = floor.floor_id
    area1 = area_registry.async_create("mock1", floor_id=floor_id)
    area2 = area_registry.async_create("mock2")

    with pytest.raises(ValueError) as e_info:
        area_registry.async_update(area1.id, name="mock2")
    assert str(e_info.value) == "The name mock2 (mock2) is already in use"

    assert area1.name == "mock1"
    assert area2.name == "mock2"
    assert len(area_registry.areas) == 2

    assert area_registry.areas.get_areas_for_floor(floor_id) == [area1]


async def test_update_area_with_normalized_name_already_in_use(
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure that we can't update an area with a normalized name already in use."""
    area1 = area_registry.async_create("mock1")
    area2 = area_registry.async_create("Moc k2")

    with pytest.raises(ValueError) as e_info:
        area_registry.async_update(area1.id, name="mock2")
    assert str(e_info.value) == "The name mock2 (mock2) is already in use"

    assert area1.name == "mock1"
    assert area2.name == "Moc k2"
    assert len(area_registry.areas) == 2


@pytest.mark.parametrize(
    ("create_kwargs", "error_message"),
    [
        (
            {"temperature_entity_id": "sensor.invalid"},
            "Entity sensor.invalid does not exist",
        ),
        (
            {"temperature_entity_id": "light.kitchen"},
            "Entity light.kitchen is not a temperature sensor",
        ),
        (
            {"temperature_entity_id": "sensor.random"},
            "Entity sensor.random is not a temperature sensor",
        ),
        (
            {"humidity_entity_id": "sensor.invalid"},
            "Entity sensor.invalid does not exist",
        ),
        (
            {"humidity_entity_id": "light.kitchen"},
            "Entity light.kitchen is not a humidity sensor",
        ),
        (
            {"humidity_entity_id": "sensor.random"},
            "Entity sensor.random is not a humidity sensor",
        ),
        (
            {"occupancy_entity_id": "binary_sensor.invalid"},
            "Entity binary_sensor.invalid does not exist",
        ),
        (
            {"occupancy_entity_id": "light.kitchen"},
            "Entity light.kitchen is not a motion or occupancy sensor",
        ),
        (
            {"occupancy_entity_id": "binary_sensor.door"},
            "Entity binary_sensor.door is not a motion or occupancy sensor",
        ),
        (
            {"occupancy_entity_id": "binary_sensor.random"},
            "Entity binary_sensor.random is not a motion or occupancy sensor",
        ),
    ],
)
@pytest.mark.usefixtures("mock_occupancy_entity")
async def test_update_area_entity_validation(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    mock_temperature_humidity_entity: None,
    create_kwargs: dict[str, Any],
    error_message: str,
) -> None:
    """Make sure that we can't update an area with an invalid entity."""
    area = area_registry.async_create("mock")
    hass.states.async_set("light.kitchen", "on", {})
    hass.states.async_set("sensor.random", "3", {})
    hass.states.async_set("binary_sensor.random", "on", {})
    hass.states.async_set(
        "binary_sensor.door",
        "on",
        {EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.DOOR},
    )

    with pytest.raises(ValueError) as e_info:
        area_registry.async_update(area.id, **create_kwargs)
    assert str(e_info.value) == error_message

    assert area.temperature_entity_id is None
    assert area.humidity_entity_id is None
    assert area.occupancy_entity_id is None


async def test_load_area(hass: HomeAssistant, area_registry: ar.AreaRegistry) -> None:
    """Make sure that we can load/save data correctly."""
    area1 = area_registry.async_create("mock1")
    area2 = area_registry.async_create("mock2")

    assert len(area_registry.areas) == 2

    registry2 = ar.AreaRegistry(hass)
    await flush_store(area_registry._store)
    await registry2.async_load()

    assert list(area_registry.areas) == list(registry2.areas)

    area1_registry2 = registry2.async_get_or_create("mock1")
    assert area1_registry2.id == area1.id
    area2_registry2 = registry2.async_get_or_create("mock2")
    assert area2_registry2.id == area2.id


@pytest.mark.parametrize("load_registries", [False])
async def test_loading_area_from_storage(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test loading stored areas on start."""
    created_at = datetime.fromisoformat("2024-01-01T01:00:00+00:00")
    modified_at = datetime.fromisoformat("2024-02-01T01:00:00+00:00")
    hass_storage[ar.STORAGE_KEY] = {
        "version": ar.STORAGE_VERSION_MAJOR,
        "minor_version": ar.STORAGE_VERSION_MINOR,
        "data": {
            "areas": [
                {
                    "aliases": ["alias_1", "alias_2"],
                    "floor_id": "first_floor",
                    "id": "12345A",
                    "icon": "mdi:garage",
                    "labels": ["mock-label1", "mock-label2"],
                    "name": "mock",
                    "occupancy_entity_id": "binary_sensor.mock_occupancy",
                    "picture": "blah",
                    "created_at": created_at.isoformat(),
                    "modified_at": modified_at.isoformat(),
                    "temperature_entity_id": "sensor.mock_temperature",
                    "humidity_entity_id": "sensor.mock_humidity",
                }
            ]
        },
    }

    await ar.async_load(hass)
    registry = ar.async_get(hass)

    assert len(registry.areas) == 1
    area = registry.areas["12345A"]
    assert area == ar.AreaEntry(
        aliases={"alias_1", "alias_2"},
        floor_id="first_floor",
        icon="mdi:garage",
        id="12345A",
        labels={"mock-label1", "mock-label2"},
        name="mock",
        occupancy_entity_id="binary_sensor.mock_occupancy",
        picture="blah",
        created_at=created_at,
        modified_at=modified_at,
        temperature_entity_id="sensor.mock_temperature",
        humidity_entity_id="sensor.mock_humidity",
    )


@pytest.mark.parametrize("load_registries", [False])
async def test_migration_from_1_1(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test migration from version 1.1."""
    hass_storage[ar.STORAGE_KEY] = {
        "version": 1,
        "data": {
            "areas": [
                {"id": "12345A", "name": "AAA"},
                {"id": "12345B", "name": "CCC"},
                {"id": "12345C", "name": "bbb"},
            ]
        },
    }

    await ar.async_load(hass)
    registry = ar.async_get(hass)

    # Test data was loaded
    entry = registry.async_get_or_create("AAA")
    assert entry.id == "12345A"

    # Check sort order
    assert list(registry.async_list_areas()) == [
        ar.AreaEntry(
            name="AAA",
            created_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            modified_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            aliases=set(),
            floor_id=None,
            humidity_entity_id=None,
            icon=None,
            id="12345A",
            labels=set(),
            occupancy_entity_id=None,
            picture=None,
            temperature_entity_id=None,
        ),
        ar.AreaEntry(
            name="bbb",
            created_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            modified_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            aliases=set(),
            floor_id=None,
            humidity_entity_id=None,
            icon=None,
            id="12345C",
            labels=set(),
            occupancy_entity_id=None,
            picture=None,
            temperature_entity_id=None,
        ),
        ar.AreaEntry(
            name="CCC",
            created_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            modified_at=datetime(1970, 1, 1, 0, 0, tzinfo=UTC),
            aliases=set(),
            floor_id=None,
            humidity_entity_id=None,
            icon=None,
            id="12345B",
            labels=set(),
            occupancy_entity_id=None,
            picture=None,
            temperature_entity_id=None,
        ),
    ]

    # Check we store migrated data
    await flush_store(registry._store)
    assert hass_storage[ar.STORAGE_KEY] == {
        "version": ar.STORAGE_VERSION_MAJOR,
        "minor_version": ar.STORAGE_VERSION_MINOR,
        "key": ar.STORAGE_KEY,
        "data": {
            "areas": [
                {
                    "aliases": [],
                    "created_at": "1970-01-01T00:00:00+00:00",
                    "floor_id": None,
                    "humidity_entity_id": None,
                    "icon": None,
                    "id": "12345A",
                    "labels": [],
                    "modified_at": "1970-01-01T00:00:00+00:00",
                    "name": "AAA",
                    "occupancy_entity_id": None,
                    "picture": None,
                    "temperature_entity_id": None,
                },
                {
                    "aliases": [],
                    "created_at": "1970-01-01T00:00:00+00:00",
                    "floor_id": None,
                    "humidity_entity_id": None,
                    "icon": None,
                    "id": "12345C",
                    "labels": [],
                    "modified_at": "1970-01-01T00:00:00+00:00",
                    "name": "bbb",
                    "occupancy_entity_id": None,
                    "picture": None,
                    "temperature_entity_id": None,
                },
                {
                    "aliases": [],
                    "created_at": "1970-01-01T00:00:00+00:00",
                    "floor_id": None,
                    "humidity_entity_id": None,
                    "icon": None,
                    "id": "12345B",
                    "labels": [],
                    "modified_at": "1970-01-01T00:00:00+00:00",
                    "name": "CCC",
                    "occupancy_entity_id": None,
                    "picture": None,
                    "temperature_entity_id": None,
                },
            ]
        },
    }


@pytest.mark.parametrize("load_registries", [False])
async def test_migration_from_1_9(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Test migration from version 1.9 adds occupancy_entity_id."""
    area_data = {
        "aliases": ["alias_1"],
        "created_at": "2024-01-01T01:00:00+00:00",
        "floor_id": None,
        "humidity_entity_id": "sensor.mock_humidity",
        "icon": None,
        "id": "12345A",
        "labels": [],
        "modified_at": "2024-02-01T01:00:00+00:00",
        "name": "mock",
        "picture": None,
        "temperature_entity_id": "sensor.mock_temperature",
    }
    hass_storage[ar.STORAGE_KEY] = {
        "version": 1,
        "minor_version": 9,
        "data": {"areas": [area_data]},
    }

    await ar.async_load(hass)
    registry = ar.async_get(hass)

    area = registry.async_get_area("12345A")
    assert area.occupancy_entity_id is None
    assert area.temperature_entity_id == "sensor.mock_temperature"
    assert area.humidity_entity_id == "sensor.mock_humidity"

    await flush_store(registry._store)
    assert hass_storage[ar.STORAGE_KEY] == {
        "version": ar.STORAGE_VERSION_MAJOR,
        "minor_version": ar.STORAGE_VERSION_MINOR,
        "key": ar.STORAGE_KEY,
        "data": {"areas": [area_data | {"occupancy_entity_id": None}]},
    }


async def test_async_get_or_create(area_registry: ar.AreaRegistry) -> None:
    """Make sure we can get the area by name."""
    area = area_registry.async_get_or_create("Mock1")
    area2 = area_registry.async_get_or_create("mock1")
    area3 = area_registry.async_get_or_create("mock   1")

    assert area == area2
    assert area == area3
    assert area2 == area3


async def test_async_get_area_by_name(area_registry: ar.AreaRegistry) -> None:
    """Make sure we can get the area by name."""
    area_registry.async_create("Mock1")

    assert len(area_registry.areas) == 1

    assert area_registry.async_get_area_by_name("M o c k 1").normalized_name == "mock1"


async def test_async_get_areas_by_alias(
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure we can get the areas by alias."""
    area1 = area_registry.async_create("Mock1", aliases=("alias_1", "alias_2"))
    area2 = area_registry.async_create("Mock2", aliases=("alias_1", "alias_3"))

    assert len(area_registry.areas) == 2

    assert area_registry.async_get_areas_by_alias("A l i a s_1") == [area1, area2]
    assert area_registry.async_get_areas_by_alias("A l i a s_2") == [area1]
    assert area_registry.async_get_areas_by_alias("A l i a s_3")


async def test_async_get_areas_by_alias_collisions(
    area_registry: ar.AreaRegistry,
) -> None:
    """Make sure we can get the areas by alias when the aliases have collisions."""
    area = area_registry.async_create("Mock1")
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == []

    # Add an alias
    updated_area = area_registry.async_update(area.id, aliases={"alias1"})
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == [updated_area]

    # Add a colliding alias
    updated_area = area_registry.async_update(area.id, aliases={"alias1", "alias  1"})
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == [updated_area]

    # Add a colliding alias
    updated_area = area_registry.async_update(
        area.id, aliases={"alias1", "alias 1", "alias  1"}
    )
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == [updated_area]

    # Remove a colliding alias
    updated_area = area_registry.async_update(area.id, aliases={"alias1", "alias  1"})
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == [updated_area]

    # Remove a colliding alias
    updated_area = area_registry.async_update(area.id, aliases={"alias1"})
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == [updated_area]

    # Remove all aliases
    updated_area = area_registry.async_update(area.id, aliases={})
    assert area_registry.async_get_areas_by_alias("A l i a s 1") == []


async def test_async_get_area_by_name_not_found(area_registry: ar.AreaRegistry) -> None:
    """Make sure we return None for non-existent areas."""
    area_registry.async_create("Mock1")

    assert len(area_registry.areas) == 1

    assert area_registry.async_get_area_by_name("non_exist") is None


async def test_async_get_area(area_registry: ar.AreaRegistry) -> None:
    """Make sure we can get the area by id."""
    area = area_registry.async_create("Mock1")

    assert len(area_registry.areas) == 1

    assert area_registry.async_get_area(area.id).normalized_name == "mock1"


async def test_removing_floors(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Make sure we can clear floors."""
    first_floor = floor_registry.async_create("First floor")
    second_floor = floor_registry.async_create("Second floor")

    kitchen = area_registry.async_create("Kitchen")
    kitchen = area_registry.async_update(kitchen.id, floor_id=first_floor.floor_id)
    bedroom = area_registry.async_create("Bedroom")
    bedroom = area_registry.async_update(bedroom.id, floor_id=second_floor.floor_id)

    floor_registry.async_delete(first_floor.floor_id)
    await hass.async_block_till_done()
    assert area_registry.async_get_area(kitchen.id).floor_id is None
    assert area_registry.async_get_area(bedroom.id).floor_id == second_floor.floor_id

    floor_registry.async_delete(second_floor.floor_id)
    await hass.async_block_till_done()
    assert area_registry.async_get_area(kitchen.id).floor_id is None
    assert area_registry.async_get_area(bedroom.id).floor_id is None


@pytest.mark.usefixtures("hass")
async def test_entries_for_floor(
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test getting area entries by floor."""
    first_floor = floor_registry.async_create("First floor")
    second_floor = floor_registry.async_create("Second floor")

    kitchen = area_registry.async_create("Kitchen")
    kitchen = area_registry.async_update(kitchen.id, floor_id=first_floor.floor_id)
    living_room = area_registry.async_create("Living room")
    living_room = area_registry.async_update(
        living_room.id, floor_id=first_floor.floor_id
    )
    bedroom = area_registry.async_create("Bedroom")
    bedroom = area_registry.async_update(bedroom.id, floor_id=second_floor.floor_id)

    entries = ar.async_entries_for_floor(area_registry, first_floor.floor_id)
    assert len(entries) == 2
    assert entries == [kitchen, living_room]

    entries = ar.async_entries_for_floor(area_registry, second_floor.floor_id)
    assert len(entries) == 1
    assert entries == [bedroom]

    assert not ar.async_entries_for_floor(area_registry, "unknown")
    assert not ar.async_entries_for_floor(area_registry, "")


async def test_removing_labels(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Make sure we can clear labels."""
    label1 = label_registry.async_create("Label 1")
    label2 = label_registry.async_create("Label 2")

    kitchen = area_registry.async_create("Kitchen")
    kitchen = area_registry.async_update(
        kitchen.id, labels={label1.label_id, label2.label_id}
    )

    bedroom = area_registry.async_create("Bedroom")
    bedroom = area_registry.async_update(bedroom.id, labels={label2.label_id})

    assert area_registry.async_get_area(kitchen.id).labels == {
        label1.label_id,
        label2.label_id,
    }
    assert area_registry.async_get_area(bedroom.id).labels == {label2.label_id}

    label_registry.async_delete(label1.label_id)
    await hass.async_block_till_done()

    assert area_registry.async_get_area(kitchen.id).labels == {label2.label_id}
    assert area_registry.async_get_area(bedroom.id).labels == {label2.label_id}

    label_registry.async_delete(label2.label_id)
    await hass.async_block_till_done()

    assert not area_registry.async_get_area(kitchen.id).labels
    assert not area_registry.async_get_area(bedroom.id).labels


@pytest.mark.parametrize(
    ("domain", "attribute", "device_class"),
    [
        pytest.param(
            "sensor",
            "temperature_entity_id",
            SensorDeviceClass.TEMPERATURE,
            id="temperature",
        ),
        pytest.param(
            "sensor", "humidity_entity_id", SensorDeviceClass.HUMIDITY, id="humidity"
        ),
        pytest.param(
            "binary_sensor",
            "occupancy_entity_id",
            BinarySensorDeviceClass.OCCUPANCY,
            id="occupancy",
        ),
    ],
)
async def test_entity_renamed(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
    domain: str,
    attribute: str,
    device_class: SensorDeviceClass | BinarySensorDeviceClass,
) -> None:
    """Test area sensor references follow entity_id renames."""
    entry = entity_registry.async_get_or_create(domain, "test", "1234")
    hass.states.async_set(
        entry.entity_id, "20", {EntityStateAttribute.DEVICE_CLASS: device_class}
    )
    kitchen = area_registry.async_create("Kitchen", **{attribute: entry.entity_id})
    bedroom = area_registry.async_create("Bedroom")
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)

    entity_registry.async_update_entity(
        entry.entity_id, new_entity_id=f"{domain}.renamed"
    )
    await hass.async_block_till_done()

    assert getattr(area_registry.async_get_area(kitchen.id), attribute) == (
        f"{domain}.renamed"
    )
    assert getattr(area_registry.async_get_area(bedroom.id), attribute) is None
    assert [event.data for event in update_events] == [
        {"action": "update", "area_id": kitchen.id}
    ]


async def test_entity_removed_or_unrelated_entity_renamed(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test area sensor references are kept on removal and unrelated renames."""
    referenced = entity_registry.async_get_or_create("sensor", "test", "1")
    unrelated = entity_registry.async_get_or_create("sensor", "test", "2")
    hass.states.async_set(
        referenced.entity_id,
        "20",
        {EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.TEMPERATURE},
    )
    kitchen = area_registry.async_create(
        "Kitchen", temperature_entity_id=referenced.entity_id
    )
    update_events = async_capture_events(hass, ar.EVENT_AREA_REGISTRY_UPDATED)

    entity_registry.async_update_entity(unrelated.entity_id, new_entity_id="sensor.new")
    entity_registry.async_remove(referenced.entity_id)
    await hass.async_block_till_done()

    assert area_registry.async_get_area(kitchen.id) == kitchen
    assert not update_events


@pytest.mark.parametrize(
    ("kitchen_state", "bedroom_state", "expected"),
    [
        pytest.param("on", "off", True, id="one_on"),
        pytest.param("on", "unavailable", True, id="on_and_unavailable"),
        pytest.param("off", "off", False, id="all_off"),
        pytest.param("off", "unknown", False, id="off_and_unknown"),
        pytest.param("unavailable", "unknown", None, id="no_known_state"),
    ],
)
async def test_async_get_floor_occupancy(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
    kitchen_state: str,
    bedroom_state: str,
    expected: bool | None,
) -> None:
    """Test a floor is occupied if any area on it is occupied."""
    ground = floor_registry.async_create("Ground floor")
    first = floor_registry.async_create("First floor")
    for entity_id in (
        "binary_sensor.kitchen",
        "binary_sensor.bedroom",
        "binary_sensor.attic",
    ):
        hass.states.async_set(
            entity_id,
            "off",
            {EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY},
        )
    area_registry.async_create(
        "Kitchen",
        floor_id=ground.floor_id,
        occupancy_entity_id="binary_sensor.kitchen",
    )
    area_registry.async_create(
        "Bedroom",
        floor_id=ground.floor_id,
        occupancy_entity_id="binary_sensor.bedroom",
    )
    area_registry.async_create("Hallway", floor_id=ground.floor_id)
    area_registry.async_create(
        "Attic", floor_id=first.floor_id, occupancy_entity_id="binary_sensor.attic"
    )

    hass.states.async_set("binary_sensor.kitchen", kitchen_state)
    hass.states.async_set("binary_sensor.bedroom", bedroom_state)
    # An occupied area on another floor does not count
    hass.states.async_set("binary_sensor.attic", "on")

    assert ar.async_get_floor_occupancy(hass, ground.floor_id) is expected


async def test_async_get_floor_occupancy_without_known_entities(
    hass: HomeAssistant,
    area_registry: ar.AreaRegistry,
    floor_registry: fr.FloorRegistry,
) -> None:
    """Test floor occupancy is None without an occupancy entity that has a state."""
    floor = floor_registry.async_create("Ground floor")
    assert ar.async_get_floor_occupancy(hass, floor.floor_id) is None
    assert ar.async_get_floor_occupancy(hass, "unknown_floor") is None

    area_registry.async_create("Hallway", floor_id=floor.floor_id)
    assert ar.async_get_floor_occupancy(hass, floor.floor_id) is None

    hass.states.async_set(
        "binary_sensor.kitchen",
        "on",
        {EntityStateAttribute.DEVICE_CLASS: BinarySensorDeviceClass.OCCUPANCY},
    )
    area_registry.async_create(
        "Kitchen", floor_id=floor.floor_id, occupancy_entity_id="binary_sensor.kitchen"
    )
    assert ar.async_get_floor_occupancy(hass, floor.floor_id) is True

    hass.states.async_remove("binary_sensor.kitchen")
    assert ar.async_get_floor_occupancy(hass, floor.floor_id) is None


@pytest.mark.usefixtures("hass")
async def test_entries_for_label(
    area_registry: ar.AreaRegistry, label_registry: lr.LabelRegistry
) -> None:
    """Test getting area entries by label."""
    label1 = label_registry.async_create("Label 1")
    label2 = label_registry.async_create("Label 2")

    kitchen = area_registry.async_create("Kitchen")
    kitchen = area_registry.async_update(
        kitchen.id, labels={label1.label_id, label2.label_id}
    )
    living_room = area_registry.async_create("Living room")
    living_room = area_registry.async_update(living_room.id, labels={label1.label_id})
    bedroom = area_registry.async_create("Bedroom")
    bedroom = area_registry.async_update(bedroom.id, labels={label2.label_id})

    entries = ar.async_entries_for_label(area_registry, label1.label_id)
    assert len(entries) == 2
    assert entries == [kitchen, living_room]

    entries = ar.async_entries_for_label(area_registry, label2.label_id)
    assert len(entries) == 2
    assert entries == [kitchen, bedroom]

    assert not ar.async_entries_for_label(area_registry, "unknown")
    assert not ar.async_entries_for_label(area_registry, "")


async def test_async_get_or_create_thread_checks(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """We raise when trying to create in the wrong thread."""
    with pytest.raises(
        RuntimeError,
        match="Detected code that calls area_registry.async_create from a thread.",
    ):
        await hass.async_add_executor_job(area_registry.async_create, "Mock1")


async def test_async_update_thread_checks(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """We raise when trying to update in the wrong thread."""
    area = area_registry.async_create("Mock1")
    with pytest.raises(
        RuntimeError,
        match="Detected code that calls area_registry.async_update from a thread.",
    ):
        await hass.async_add_executor_job(
            partial(area_registry.async_update, area.id, name="Mock2")
        )


async def test_async_delete_thread_checks(
    hass: HomeAssistant, area_registry: ar.AreaRegistry
) -> None:
    """We raise when trying to delete in the wrong thread."""
    area = area_registry.async_create("Mock1")
    with pytest.raises(
        RuntimeError,
        match="Detected code that calls area_registry.async_delete from a thread.",
    ):
        await hass.async_add_executor_job(area_registry.async_delete, area.id)
