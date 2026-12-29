"""Tests for the LaCrosse config flow."""

import asyncio
from threading import Event
from unittest.mock import AsyncMock, MagicMock, patch

import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from serialx import SerialException

from homeassistant import config_entries
from homeassistant.components.lacrosse.const import (
    CONF_LEGACY_CONFIGURED_TYPES,
    CONF_LEGACY_ENTITY_KEYS,
    CONF_SENSOR_NAME,
    DOMAIN,
    sensor_device_key,
)
from homeassistant.components.lacrosse.sensor import sensor_entity_key
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)

RECEIVER_DATA = {"device": "/dev/ttyUSB0", "baud": 57600}
TEMPERATURE_SENSOR = {
    "id": 1,
    CONF_SENSOR_NAME: "Outdoor",
}
pytestmark = pytest.mark.usefixtures("mock_lacrosse", "mock_setup_entry")


@pytest.mark.parametrize(
    ("frequency", "expected_frequency"),
    [
        pytest.param(868.3, 868300, id="decimal-mhz"),
        pytest.param("868.3", 868300, id="string-mhz"),
        pytest.param(868.305, 868305, id="three-decimal-mhz"),
    ],
)
async def test_user_flow(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    frequency: float | str,
    expected_frequency: int,
) -> None:
    """Test configuring a receiver creates an entry without sensor subentries."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**RECEIVER_DATA, "frequency": frequency}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        **RECEIVER_DATA,
        "frequency": expected_frequency,
        "sensors": {},
    }
    assert type(result["data"]["frequency"]) is int
    entry = result["result"]
    assert entry.unique_id == RECEIVER_DATA["device"]
    assert not entry.subentries
    mock_setup_entry.assert_called_once()


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({}, id="omitted-optional-fields"),
        pytest.param({"led": False}, id="false-optional-field"),
    ],
)
async def test_user_flow_optional_fields(
    hass: HomeAssistant, options: dict[str, bool]
) -> None:
    """Test omitted and false optional receiver fields."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**RECEIVER_DATA, **options}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {**RECEIVER_DATA, **options, "sensors": {}}
    assert result["result"].unique_id == RECEIVER_DATA["device"]


@pytest.mark.parametrize(
    "sensor_ids",
    [
        pytest.param((4, 5), id="multiple-sensors"),
        pytest.param((4,), id="single-sensor"),
    ],
)
async def test_add_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    sensor_ids: tuple[int, ...],
) -> None:
    """Test the add-sensor flow stages one transient name."""
    original = dict(config_entry.data["sensors"])
    for sensor_id in sensor_ids:
        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "add_sensor"}
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"id": sensor_id, CONF_SENSOR_NAME: "Shared"},
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
    new_sensors = [
        sensor
        for key, sensor in config_entry.data["sensors"].items()
        if key not in original
    ]
    assert new_sensors == [
        {"id": sensor_id, CONF_SENSOR_NAME: "Shared"} for sensor_id in sensor_ids
    ]
    assert {key: config_entry.data["sensors"][key] for key in original} == original


@pytest.mark.parametrize(
    ("exception", "error"),
    [(SerialException, "cannot_connect"), (RuntimeError, "unknown")],
)
async def test_user_flow_receiver_error(
    hass: HomeAssistant,
    mock_lacrosse: MagicMock,
    exception: type[Exception],
    error: str,
) -> None:
    """Test recovery from a receiver connection failure."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    mock_lacrosse.side_effect = exception("unavailable")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECEIVER_DATA
    )
    assert result["errors"] == {"base": error}
    mock_lacrosse.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECEIVER_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_receiver(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test that a receiver can only be configured once."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECEIVER_DATA
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("first_source", "second_source"),
    [
        pytest.param(
            config_entries.SOURCE_USER, config_entries.SOURCE_USER, id="user-user"
        ),
        pytest.param(
            config_entries.SOURCE_USER, config_entries.SOURCE_IMPORT, id="user-import"
        ),
        pytest.param(
            config_entries.SOURCE_IMPORT, config_entries.SOURCE_USER, id="import-user"
        ),
    ],
)
async def test_overlapping_receiver_flows(
    hass: HomeAssistant,
    mock_lacrosse: MagicMock,
    first_source: str,
    second_source: str,
) -> None:
    """Test overlapping flows reserve the resolved receiver before opening it."""
    validation_started = asyncio.Event()
    validation_release = Event()
    resolved_device = "/dev/serial/by-id/receiver"
    flow_data = {**RECEIVER_DATA, "sensors": {}}

    def open_receiver() -> None:
        hass.loop.call_soon_threadsafe(validation_started.set)
        assert validation_release.wait(timeout=10)

    mock_lacrosse.return_value.open.side_effect = open_receiver
    with patch(
        "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
        return_value=resolved_device,
    ):
        first_flow = hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": first_source},
                data=dict(flow_data),
            )
        )
        try:
            await validation_started.wait()
            result = await hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": second_source},
                data={**flow_data, "device": "/dev/ttyUSB1"},
            )
            assert result["type"] is FlowResultType.ABORT
            assert result["reason"] == "already_in_progress"
            mock_lacrosse.return_value.open.assert_called_once()
        finally:
            validation_release.set()
            first_result = await first_flow

    assert first_result["type"] is FlowResultType.CREATE_ENTRY
    assert first_result["result"].unique_id == resolved_device
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize(
    ("receiver_data", "expected_device"),
    [
        pytest.param({"baud": 57600}, "/dev/ttyUSB0", id="default-device"),
        pytest.param(
            {"device": "/dev/ttyUSB1", "baud": 57600},
            "/dev/ttyUSB1",
            id="explicit-device",
        ),
    ],
)
async def test_import_flow(
    hass: HomeAssistant,
    receiver_data: dict[str, str | int],
    expected_device: str,
) -> None:
    """Test grouping YAML entities into physical sensor records."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={
            **receiver_data,
            "frequency": 868300,
            "sensors": {
                "heating": {"id": 34, "type": "humidity", "name": "Humidity name"},
                "heating_temperature": {
                    "id": 34,
                    "type": "temperature",
                    "name": "Heating",
                },
                "livingroom": {"id": 9, "type": "temperature", "name": ""},
            },
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["device"] == expected_device
    assert result["data"]["frequency"] == 868300
    assert type(result["data"]["frequency"]) is int
    entry = result["result"]
    assert entry.unique_id == expected_device
    assert not entry.subentries
    sensors = entry.data["sensors"].values()
    assert {sensor["id"] for sensor in sensors} == {34, 9}
    heating = next(sensor for sensor in sensors if sensor["id"] == 34)
    assert heating == {
        "id": 34,
        CONF_SENSOR_NAME: "Humidity name",
        CONF_LEGACY_CONFIGURED_TYPES: ["humidity", "temperature"],
        CONF_LEGACY_ENTITY_KEYS: {
            "humidity": ["heating"],
            "temperature": ["heating_temperature"],
        },
    }
    unnamed = next(sensor for sensor in sensors if sensor["id"] == 9)
    assert unnamed[CONF_SENSOR_NAME] == "LaCrosse sensor 9"


async def test_import_existing_receiver(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test importing an existing receiver does not create another entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**RECEIVER_DATA, "device": "/dev/ttyUSB1"},
        source=config_entries.SOURCE_IMPORT,
        unique_id="/dev/ttyUSB0",
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data=RECEIVER_DATA,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    mock_setup_entry.assert_not_called()


@pytest.mark.parametrize(
    ("exception", "reason"),
    [
        pytest.param(SerialException, "cannot_connect", id="cannot-connect"),
        pytest.param(RuntimeError, "unknown", id="unexpected-error"),
    ],
)
async def test_import_flow_receiver_error(
    hass: HomeAssistant,
    mock_setup_entry: AsyncMock,
    mock_lacrosse: MagicMock,
    exception: type[Exception],
    reason: str,
) -> None:
    """Test failed YAML imports abort without creating an entry."""
    mock_lacrosse.return_value.open.side_effect = exception("unavailable")
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data=RECEIVER_DATA,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)
    mock_setup_entry.assert_not_called()


@pytest.mark.parametrize(
    "sensor_id", [pytest.param(1, id="named"), pytest.param(2, id="unnamed")]
)
async def test_update_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    sensor_id: int,
) -> None:
    """Test preselection and preservation of device and entity customizations."""
    key = f"sensor_{sensor_id}"
    sensor = config_entry.data["sensors"][key]
    sensor_name = sensor.get(CONF_SENSOR_NAME) or f"LaCrosse sensor {sensor_id}"
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, sensor_device_key(config_entry.entry_id, key))},
        name=sensor_name,
    )
    device_registry.async_update_device(device.id, name_by_user="My sensor")
    entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_{sensor_entity_key(f'sensor_{sensor_id}', 'temperature')}",
        config_entry=config_entry,
        device_id=device.id,
    )
    entity_registry.async_update_entity(
        entity.entity_id,
        name="My temperature",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    original_data = dict(sensor)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": key}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "update_sensor"
    assert {key.schema for key in result["data_schema"].schema} == {"id"}
    suggestions = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggestions["id"] == sensor_id
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"id": 7},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.data["sensors"][key] == {**original_data, "id": 7}
    updated_device = device_registry.async_get(device.id)
    assert updated_device.identifiers == {
        (DOMAIN, sensor_device_key(config_entry.entry_id, key))
    }
    assert updated_device.name_by_user == "My sensor"
    assert updated_device.name == sensor_name
    assert entity_registry.async_get(entity.entity_id).name == "My temperature"
    assert (
        entity_registry.async_get(entity.entity_id).disabled_by
        is er.RegistryEntryDisabler.USER
    )


async def test_update_sensor_validation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test invalid updates leave the sensor unchanged and allow recovery."""
    original = dict(config_entry.data["sensors"]["sensor_1"])
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": "sensor_1"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"id": 2}
    )
    assert result["errors"] == {"base": "sensor_already_configured"}
    assert config_entry.data["sensors"]["sensor_1"] == original
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"id": 1}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_update_sensor_preserves_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test updating the ID leaves every entity registry entry unchanged."""
    temperature = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_{sensor_entity_key('sensor_1', 'temperature')}",
        config_entry=config_entry,
    )
    humidity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_{sensor_entity_key('sensor_1', 'humidity')}",
        config_entry=config_entry,
    )
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": "sensor_1"}
    )
    original = dict(config_entry.data["sensors"]["sensor_1"])
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"id": 7}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.data["sensors"]["sensor_1"] == {
        **original,
        "id": 7,
    }
    assert entity_registry.async_get(humidity.entity_id) == humidity
    assert entity_registry.async_get(temperature.entity_id) == temperature


@pytest.mark.parametrize(
    ("sensor_id", "new_id"),
    [
        pytest.param(1, 7, id="named-sensor-id-changes"),
        pytest.param(2, 7, id="unnamed-sensor-id-changes"),
    ],
)
async def test_update_sensor_preserves_entity_keys(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    sensor_id: int,
    new_id: int,
) -> None:
    """Test retained keys remain stable when the sensor ID changes."""
    key = f"sensor_{sensor_id}"
    original = dict(config_entry.data["sensors"][key])
    entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{config_entry.entry_id}_{sensor_entity_key(f'sensor_{sensor_id}', 'temperature')}",
        config_entry=config_entry,
    )
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": key}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"id": new_id},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.data["sensors"][key] == {**original, "id": new_id}
    assert entity_registry.async_get(entity.entity_id) == entity


async def test_update_sensor_new_type_unique_key(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test updating a sensor does not modify another sensor's configuration."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**TEMPERATURE_SENSOR, "id": 3},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    other_sensor = next(
        sensor for sensor in config_entry.data["sensors"].values() if sensor["id"] == 3
    )
    original_data = dict(other_sensor)
    original_sensor_data = dict(config_entry.data["sensors"]["sensor_1"])

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": "sensor_1"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"id": 7},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.data["sensors"]["sensor_1"] == {
        **original_sensor_data,
        "id": 7,
    }
    assert other_sensor == original_data


async def test_add_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test Add Sensor creates a sensor record under the selected hub."""
    original = dict(config_entry.data["sensors"])
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_sensor"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "add_sensor"
    fields = probatio.to_field_list(
        result["data_schema"], custom_serializer=cv.custom_serializer
    )
    assert {field["name"] for field in fields} == {"id", CONF_SENSOR_NAME}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**TEMPERATURE_SENSOR, "id": 3},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.data["sensors"]) == 3
    sensor = next(
        sensor for sensor in config_entry.data["sensors"].values() if sensor["id"] == 3
    )
    assert sensor == {"id": 3, CONF_SENSOR_NAME: "Outdoor"}
    assert {key: config_entry.data["sensors"][key] for key in original} == original
    assert not config_entry.subentries


async def test_add_multiple_sensors_to_imported_entry_stages_transient_names(
    hass: HomeAssistant,
) -> None:
    """Test adding multiple sensors to an imported entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**RECEIVER_DATA, "sensors": {}},
        source=config_entries.SOURCE_IMPORT,
    )
    entry.add_to_hass(hass)

    for sensor_id in (3, 4):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "add_sensor"}
        )
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                **TEMPERATURE_SENSOR,
                "id": sensor_id,
                CONF_SENSOR_NAME: "Outdoor",
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY

    assert {sensor["id"]: sensor for sensor in entry.data["sensors"].values()} == {
        3: {"id": 3, CONF_SENSOR_NAME: "Outdoor"},
        4: {"id": 4, CONF_SENSOR_NAME: "Outdoor"},
    }


async def test_add_sensor_validation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test adding a sensor rejects invalid input and permits recovery."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "add_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], TEMPERATURE_SENSOR
    )
    assert result["errors"] == {"base": "sensor_already_configured"}
    assert len(config_entry.data["sensors"]) == 2
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**TEMPERATURE_SENSOR, "id": 3}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(config_entry.data["sensors"]) == 3


async def test_empty_sensor_menu(hass: HomeAssistant) -> None:
    """Test a receiver with no sensors only offers adding one."""
    entry = MockConfigEntry(domain=DOMAIN, data={**RECEIVER_DATA, "sensors": {}})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["menu_options"] == ["add_sensor"]


@pytest.mark.parametrize(
    "sensor_2",
    [
        pytest.param(
            {"id": 2, CONF_SENSOR_NAME: "LaCrosse sensor 2"}, id="stored-name"
        ),
        pytest.param({"id": 2}, id="missing-name"),
    ],
)
async def test_sensor_selection_uses_custom_device_name(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    sensor_2: dict[str, int | str],
) -> None:
    """Test the sensor selector reflects the device's customized name."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "sensors": {**config_entry.data["sensors"], "sensor_2": sensor_2},
        },
    )
    device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, sensor_device_key(config_entry.entry_id, "sensor_1"))},
        name="Outdoor",
    )
    device_registry.async_update_device(device.id, name_by_user="Garden")
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["menu_options"] == ["add_sensor", "select_sensor"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    choices = next(iter(result["data_schema"].schema.values())).container
    assert choices == {"sensor_1": "Garden (1)", "sensor_2": "LaCrosse sensor 2 (2)"}


async def test_sensor_removed_before_selection(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test selection of a sensor removed while the form is open."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "sensors": {"sensor_2": config_entry.data["sensors"]["sensor_2"]},
        },
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": "sensor_1"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "sensor_not_found"


async def test_sensor_removed_before_update(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test updating a sensor removed while the form is open."""
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "select_sensor"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"sensor": "sensor_1"}
    )
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "sensors": {"sensor_2": config_entry.data["sensors"]["sensor_2"]},
        },
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"id": 7}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "sensor_not_found"
