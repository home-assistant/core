"""The tests for the Group Sensor platform."""

from math import prod
import statistics
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, get_fixture_path

from homeassistant import config as hass_config
from homeassistant.components.group import DOMAIN, GroupService
from homeassistant.components.group.sensor import (
    ATTR_FIRST_AVAILABLE_ENTITY_ID,
    ATTR_LAST_ENTITY_ID,
    ATTR_MAX_ENTITY_ID,
    ATTR_MIN_ENTITY_ID,
    DEFAULT_NAME,
)
from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component

VALUES = [17, 20, 15.3]

STATES_ONE_ERROR = ["17", "string", "15.3"]
STATES_ONE_MISSING = ["17", None, "15.3"]
STATES_ONE_UNKNOWN = ["17", STATE_UNKNOWN, "15.3"]
STATES_ONE_UNAVAILABLE = ["17", STATE_UNAVAILABLE, "15.3"]
STATES_ALL_ERROR = ["string", "string", "string"]
STATES_ALL_MISSING = [None, None, None]
STATES_ALL_UNKNOWN = [STATE_UNKNOWN, STATE_UNKNOWN, STATE_UNKNOWN]
STATES_ALL_UNAVAILABLE = [STATE_UNAVAILABLE, STATE_UNAVAILABLE, STATE_UNAVAILABLE]
STATES_MIX_MISSING_UNAVAILABLE_UNKNOWN = [None, STATE_UNAVAILABLE, STATE_UNKNOWN]
STATES_MIX_MISSING_UNAVAILABLE = [None, STATE_UNAVAILABLE, STATE_UNAVAILABLE]
STATES_MIX_MISSING_UNKNOWN = [None, STATE_UNKNOWN, STATE_UNKNOWN]
STATES_MIX_UNAVAILABLE_UNKNOWN = [STATE_UNAVAILABLE, STATE_UNKNOWN, STATE_UNKNOWN]

COUNT = len(VALUES)
MIN_VALUE = min(VALUES)
MAX_VALUE = max(VALUES)
MEAN = statistics.mean(VALUES)
MEDIAN = statistics.median(VALUES)
RANGE = max(VALUES) - min(VALUES)
STDEV = statistics.stdev(VALUES)
SUM_VALUE = sum(VALUES)
PRODUCT_VALUE = prod(VALUES)


def set_or_remove_state(
    hass: HomeAssistant,
    entity_id: str,
    state: str | None,
) -> None:
    """Set or remove the state of an entity."""
    if state is None:
        hass.states.async_remove(entity_id)
    else:
        hass.states.async_set(entity_id, state)


@pytest.mark.parametrize(
    ("sensor_type", "result", "attributes"),
    [
        ("min", MIN_VALUE, {ATTR_MIN_ENTITY_ID: "sensor.test_3"}),
        ("max", MAX_VALUE, {ATTR_MAX_ENTITY_ID: "sensor.test_2"}),
        ("mean", MEAN, {}),
        ("median", MEDIAN, {}),
        ("last", VALUES[2], {ATTR_LAST_ENTITY_ID: "sensor.test_3"}),
        (
            "first_available",
            VALUES[0],
            {ATTR_FIRST_AVAILABLE_ENTITY_ID: "sensor.test_1"},
        ),
        ("range", RANGE, {}),
        ("stdev", STDEV, {}),
        ("sum", SUM_VALUE, {}),
        ("product", PRODUCT_VALUE, {}),
    ],
)
async def test_sensors2(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    sensor_type: str,
    result: str,
    attributes: dict[str, Any],
) -> None:
    """Test the sensors."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": DEFAULT_NAME,
            "type": sensor_type,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id",
        }
    }

    entity_ids = config["sensor"]["entities"]

    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(
            entity_id,
            str(value),
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLUME,
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "L",
            },
        )
        await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get(f"sensor.sensor_group_{sensor_type}")

    assert float(state.state) == pytest.approx(float(result))
    assert state.attributes.get(ATTR_ENTITY_ID) == entity_ids
    for key, value in attributes.items():
        assert state.attributes.get(key) == value
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.VOLUME
    )
    assert state.attributes.get(EntityStateAttribute.ICON) is None
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == SensorStateClass.TOTAL
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == "L"

    entity = entity_registry.async_get(f"sensor.sensor_group_{sensor_type}")
    assert entity.unique_id == "very_unique_id"


async def test_sensors_attributes_defined(hass: HomeAssistant) -> None:
    """Test the sensors."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": DEFAULT_NAME,
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id",
            "device_class": SensorDeviceClass.WATER,
            "state_class": SensorStateClass.TOTAL_INCREASING,
            "unit_of_measurement": "m³",
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(
            entity_id,
            str(value),
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLUME,
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.MEASUREMENT,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "L",
            },
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.sensor_group_sum")

    # Liter to M3 = 1:0.001
    assert state.state == str(float(SUM_VALUE * 0.001))
    assert state.attributes.get(ATTR_ENTITY_ID) == entity_ids
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.WATER
    )
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == SensorStateClass.TOTAL_INCREASING
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == "m³"


async def test_not_enough_sensor_value(hass: HomeAssistant) -> None:
    """Test that there is nothing done if not enough values available."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_max",
            "type": "max",
            "ignore_non_numeric": True,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "state_class": SensorStateClass.MEASUREMENT,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(entity_ids[0], STATE_UNKNOWN)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_max")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("min_entity_id") is None
    assert state.attributes.get("max_entity_id") is None

    hass.states.async_set(entity_ids[1], str(VALUES[1]))
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_max")
    assert state.state not in [STATE_UNAVAILABLE, STATE_UNKNOWN]
    assert state.attributes.get("max_entity_id") == entity_ids[1]

    hass.states.async_set(entity_ids[2], STATE_UNKNOWN)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_max")
    assert state.state not in [STATE_UNAVAILABLE, STATE_UNKNOWN]
    assert state.attributes.get("max_entity_id") == entity_ids[1]

    hass.states.async_set(entity_ids[1], STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_max")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("min_entity_id") is None
    assert state.attributes.get("max_entity_id") is None


async def test_stdev_not_enough_sensor_values(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test the standard deviation is unknown with a single numeric value."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_stdev",
            "type": "stdev",
            "ignore_non_numeric": True,
            "entities": ["sensor.test_1", "sensor.test_2"],
            "state_class": SensorStateClass.MEASUREMENT,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(entity_ids[0], str(VALUES[0]))
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_stdev").state == STATE_UNKNOWN

    hass.states.async_set(entity_ids[1], str(VALUES[1]))
    await hass.async_block_till_done()

    assert float(hass.states.get("sensor.test_stdev").state) == pytest.approx(
        statistics.stdev(VALUES[:2])
    )

    hass.states.async_set(entity_ids[1], STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_stdev").state == STATE_UNKNOWN
    assert "Error while dispatching event" not in caplog.text


async def test_stdev_single_member(hass: HomeAssistant) -> None:
    """Test a standard deviation group with a single member sets up as unknown."""
    hass.states.async_set("sensor.test_1", str(VALUES[0]))
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_stdev",
            "type": "stdev",
            "entities": ["sensor.test_1"],
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    assert hass.states.get("sensor.test_stdev").state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "sensor_type",
    ["min", "max", "mean", "median", "last", "range", "stdev", "sum", "product"],
)
async def test_no_members(hass: HomeAssistant, sensor_type: str) -> None:
    """Test a group without members does not try to calculate a value."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "entities": [],
            "group_type": "sensor",
            "hide_members": False,
            "ignore_non_numeric": False,
            "name": "My sensor group",
            "type": sensor_type,
        },
        title="My sensor group",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.my_sensor_group")
    assert state.state == STATE_UNAVAILABLE


async def test_reload(hass: HomeAssistant) -> None:
    """Verify we can reload sensors."""
    hass.states.async_set("sensor.test_1", "12345")
    hass.states.async_set("sensor.test_2", "45678")

    await async_setup_component(
        hass,
        "sensor",
        {
            SENSOR_DOMAIN: {
                "platform": DOMAIN,
                "name": "test_sensor",
                "type": "mean",
                "entities": ["sensor.test_1", "sensor.test_2"],
                "state_class": SensorStateClass.MEASUREMENT,
            }
        },
    )
    await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 3

    assert hass.states.get("sensor.test_sensor")

    yaml_path = get_fixture_path("sensor_configuration.yaml", "group")

    with patch.object(hass_config, "YAML_CONFIG_FILE", yaml_path):
        await hass.services.async_call(
            DOMAIN,
            GroupService.RELOAD,
            {},
            blocking=True,
        )
        await hass.async_block_till_done()

    assert len(hass.states.async_all()) == 3

    assert hass.states.get("sensor.test_sensor") is None
    assert hass.states.get("sensor.second_test")


@pytest.mark.parametrize(
    ("states_list", "expected_group_state"),
    [
        (STATES_ONE_ERROR, "17.0"),
        (STATES_ONE_MISSING, "17.0"),
        (STATES_ONE_UNKNOWN, "17.0"),
        (STATES_ONE_UNAVAILABLE, "17.0"),
        (STATES_ALL_ERROR, STATE_UNKNOWN),
        (STATES_ALL_MISSING, STATE_UNAVAILABLE),
        (STATES_ALL_UNKNOWN, STATE_UNKNOWN),
        (STATES_ALL_UNAVAILABLE, STATE_UNAVAILABLE),
        (STATES_MIX_MISSING_UNAVAILABLE, STATE_UNAVAILABLE),
        (STATES_MIX_MISSING_UNKNOWN, STATE_UNKNOWN),
        (STATES_MIX_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN),
        (STATES_MIX_MISSING_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN),
    ],
)
async def test_sensor_incorrect_state_with_ignore_non_numeric(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    states_list: list[str | None],
    expected_group_state: str,
) -> None:
    """Test that non numeric values are ignored in a group."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_ignore_non_numeric",
            "type": "max",
            "ignore_non_numeric": True,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id",
            "state_class": SensorStateClass.MEASUREMENT,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    # Check that the final sensor value ignores the non numeric input
    for entity_id, value in dict(zip(entity_ids, states_list, strict=False)).items():
        set_or_remove_state(hass, entity_id, value)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_ignore_non_numeric")
    assert state.state == expected_group_state
    assert (
        "Unable to use state. Only numerical states are supported," not in caplog.text
    )

    # Check that the final sensor value with all numeric inputs
    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(entity_id, str(value))
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_ignore_non_numeric")
    assert state.state == "20.0"


@pytest.mark.parametrize(
    ("states_list", "expected_group_state", "error_count"),
    [
        (STATES_ONE_ERROR, STATE_UNKNOWN, 1),
        (STATES_ONE_MISSING, STATE_UNKNOWN, 0),
        (STATES_ONE_UNKNOWN, STATE_UNKNOWN, 1),
        (STATES_ONE_UNAVAILABLE, STATE_UNKNOWN, 1),
        (STATES_ALL_ERROR, STATE_UNKNOWN, 3),
        (STATES_ALL_MISSING, STATE_UNAVAILABLE, 0),
        (STATES_ALL_UNKNOWN, STATE_UNKNOWN, 3),
        (STATES_ALL_UNAVAILABLE, STATE_UNAVAILABLE, 3),
        (STATES_MIX_MISSING_UNAVAILABLE, STATE_UNAVAILABLE, 2),
        (STATES_MIX_MISSING_UNKNOWN, STATE_UNKNOWN, 2),
        (STATES_MIX_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN, 3),
        (STATES_MIX_MISSING_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN, 2),
    ],
)
async def test_sensor_incorrect_state_with_not_ignore_non_numeric(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    states_list: list[str | None],
    expected_group_state: str,
    error_count: int,
) -> None:
    """Test that non numeric values cause a group to be unknown."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_failure",
            "type": "max",
            "ignore_non_numeric": False,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id",
            "state_class": SensorStateClass.MEASUREMENT,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    # Check that the final sensor value is unavailable if a non numeric input exists
    for entity_id, value in dict(zip(entity_ids, states_list, strict=False)).items():
        set_or_remove_state(hass, entity_id, value)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_failure")
    assert state.state == expected_group_state
    assert (
        caplog.text.count("Unable to use state. Only numerical states are supported")
        == error_count
    )

    # Check that the final sensor value is correct with all numeric inputs
    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(entity_id, str(value))
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_failure")
    assert state.state == "20.0"


async def test_sensor_member_unavailable_no_unit_warning_for_valid_members(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an unavailable member does not flag the valid members' unit."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_mean",
            "type": "mean",
            "ignore_non_numeric": False,
            "entities": ["sensor.test_1", "sensor.test_2"],
            "unique_id": "very_unique_id",
        }
    }
    attributes = {
        "device_class": SensorDeviceClass.TEMPERATURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "unit_of_measurement": UnitOfTemperature.CELSIUS,
    }
    hass.states.async_set("sensor.test_1", "18", attributes)
    hass.states.async_set("sensor.test_2", "21", attributes)

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_mean")
    assert state.state == "19.5"
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS

    hass.states.async_set("sensor.test_1", STATE_UNAVAILABLE, attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_mean")
    assert state.state == STATE_UNKNOWN
    assert "entity sensor.test_1 with value unavailable excluded" in caplog.text
    assert "Only entities with correct unit of measurement" not in caplog.text

    hass.states.async_set("sensor.test_1", "18", attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_mean")
    assert state.state == "19.5"
    assert state.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS


@pytest.mark.parametrize(
    ("states_list", "expected_group_state"),
    [
        (STATES_ONE_ERROR, STATE_UNKNOWN),
        (STATES_ONE_MISSING, STATE_UNKNOWN),
        (STATES_ONE_UNKNOWN, STATE_UNKNOWN),
        (STATES_ONE_UNAVAILABLE, STATE_UNKNOWN),
        (STATES_ALL_ERROR, STATE_UNKNOWN),
        (STATES_ALL_MISSING, STATE_UNAVAILABLE),
        (STATES_ALL_UNKNOWN, STATE_UNKNOWN),
        (STATES_ALL_UNAVAILABLE, STATE_UNAVAILABLE),
        (STATES_MIX_MISSING_UNAVAILABLE, STATE_UNAVAILABLE),
        (STATES_MIX_MISSING_UNKNOWN, STATE_UNKNOWN),
        (STATES_MIX_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN),
        (STATES_MIX_MISSING_UNAVAILABLE_UNKNOWN, STATE_UNKNOWN),
    ],
)
async def test_sensor_require_all_states(
    hass: HomeAssistant, states_list: list[str | None], expected_group_state: str
) -> None:
    """Test the sum sensor with missing state require all."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "ignore_non_numeric": False,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
            "state_class": SensorStateClass.MEASUREMENT,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    for entity_id, value in dict(zip(entity_ids, states_list, strict=False)).items():
        set_or_remove_state(hass, entity_id, value)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")

    assert state.state == expected_group_state


async def test_sensor_calculated_properties(hass: HomeAssistant) -> None:
    """Test the sensor calculating device_class, state_class and unit of measurement."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "Wh",
        },
    )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum([VALUES[0], VALUES[1], VALUES[2] / 1000])))
    assert state.attributes.get("device_class") == "energy"
    assert state.attributes.get("state_class") == "total"
    assert state.attributes.get("unit_of_measurement") == "kWh"

    # Test that a change of source entity's unit of measurement
    # is converted correctly by the group sensor
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum(VALUES)))


async def test_sensor_with_uoms_but_no_device_class(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the sensor works with same uom when there is no device class."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_last_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.POWER,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "W",
        },
    )
    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.POWER,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "W",
        },
    )
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "unit_of_measurement": "W",
        },
    )

    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("state_class") is None
    assert state.attributes.get("unit_of_measurement") == "W"
    assert state.state == str(float(sum(VALUES)))

    assert not [
        issue for issue in issue_registry.issues.values() if issue.domain == DOMAIN
    ]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.POWER,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "kW",
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.test_sum")
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("state_class") is None
    assert state.attributes.get("unit_of_measurement") is None
    assert state.state == STATE_UNKNOWN

    assert (
        "Unable to use state. Only entities with correct unit"
        " of measurement is supported" in caplog.text
    )
    issue = issue_registry.async_get_issue(
        DOMAIN, "sensor.test_sum_uoms_not_matching_no_device_class"
    )
    assert issue is not None
    assert issue.config_entry_id is None

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.POWER,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "W",
        },
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.test_sum")
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("state_class") is None
    assert state.attributes.get("unit_of_measurement") == "W"
    assert state.state == str(float(sum(VALUES)))


async def test_sensor_calculated_properties_not_same(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test sensor calculating properties when not all the same."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.CURRENT,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "A",
        },
    )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum(VALUES)))
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("state_class") is None
    assert state.attributes.get("unit_of_measurement") is None

    assert issue_registry.async_get_issue(
        DOMAIN, "sensor.test_sum_uoms_not_matching_no_device_class"
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "sensor.test_sum_device_classes_not_matching"
    )
    assert issue_registry.async_get_issue(
        DOMAIN, "sensor.test_sum_state_classes_not_matching"
    )


@pytest.mark.parametrize(
    ("issue_kind", "member_attributes", "fixed_attributes"),
    [
        pytest.param(
            "state_classes_not_matching",
            [
                {"state_class": SensorStateClass.TOTAL},
                {"state_class": SensorStateClass.MEASUREMENT},
            ],
            {"state_class": SensorStateClass.TOTAL},
            id="state_classes",
        ),
        pytest.param(
            "device_classes_not_matching",
            [
                {"device_class": SensorDeviceClass.ENERGY},
                {"device_class": SensorDeviceClass.GAS},
            ],
            {"device_class": SensorDeviceClass.ENERGY},
            id="device_classes",
        ),
        pytest.param(
            "uoms_not_matching_device_class",
            [
                {
                    "device_class": SensorDeviceClass.ENERGY,
                    "unit_of_measurement": "kWh",
                },
                {"device_class": SensorDeviceClass.ENERGY, "unit_of_measurement": "A"},
            ],
            {"device_class": SensorDeviceClass.ENERGY, "unit_of_measurement": "kWh"},
            id="uoms_device_class",
        ),
        pytest.param(
            "uoms_not_matching_no_device_class",
            [{"unit_of_measurement": "kWh"}, {"unit_of_measurement": "A"}],
            {"unit_of_measurement": "kWh"},
            id="uoms_no_device_class",
        ),
    ],
)
async def test_sensor_issue_deleted_when_members_match(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    issue_kind: str,
    member_attributes: list[dict[str, str]],
    fixed_attributes: dict[str, str],
) -> None:
    """Test a mismatch issue is deleted once the members match again."""
    entity_ids = ["sensor.test_1", "sensor.test_2"]
    base_attributes = {"unit_of_measurement": "kWh"}
    for entity_id, attributes in zip(entity_ids, member_attributes, strict=True):
        hass.states.async_set(entity_id, "1", base_attributes | attributes)
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": entity_ids,
        }
    }
    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()
    issue_id = f"sensor.test_sum_{issue_kind}"
    assert issue_registry.async_get_issue(DOMAIN, issue_id)

    hass.states.async_set(entity_ids[1], "2", base_attributes | fixed_attributes)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_config_entry_issues_linked_to_entry(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test issues of a config entry sensor group are removed with the entry."""
    hass.states.async_set(
        "sensor.test_1",
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        "sensor.test_2",
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.CURRENT,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": "A",
        },
    )
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "entities": ["sensor.test_1", "sensor.test_2"],
            "group_type": "sensor",
            "hide_members": False,
            "ignore_non_numeric": False,
            "name": "test_sum",
            "type": "sum",
        },
        title="test_sum",
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    issue_ids = [
        "sensor.test_sum_uoms_not_matching_no_device_class",
        "sensor.test_sum_device_classes_not_matching",
        "sensor.test_sum_state_classes_not_matching",
    ]
    for issue_id in issue_ids:
        issue = issue_registry.async_get_issue(DOMAIN, issue_id)
        assert issue is not None
        assert issue.config_entry_id == config_entry.entry_id

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    for issue_id in issue_ids:
        assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


async def test_sensor_calculated_result_fails_on_uom(hass: HomeAssistant) -> None:
    """Test the sensor calculating fails as UoM not part of device class."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "kWh",
        },
    )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum(VALUES)))
    assert state.attributes.get("device_class") == "energy"
    assert state.attributes.get("state_class") == "total"
    assert state.attributes.get("unit_of_measurement") == "kWh"

    hass.states.async_set(
        entity_ids[2],
        "12",
        {
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL,
        },
        True,
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("device_class") == "energy"
    assert state.attributes.get("state_class") == "total"
    assert state.attributes.get("unit_of_measurement") is None


async def test_sensor_calculated_properties_not_convertible_device_class(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test sensor with non-convertible device class."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    hass.states.async_set(
        entity_ids[0],
        str(VALUES[0]),
        {
            "device_class": SensorDeviceClass.HUMIDITY,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": PERCENTAGE,
        },
    )
    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.HUMIDITY,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": PERCENTAGE,
        },
    )
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.HUMIDITY,
            "state_class": SensorStateClass.MEASUREMENT,
            "unit_of_measurement": PERCENTAGE,
        },
    )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(sum(VALUES))
    assert state.attributes.get("device_class") == "humidity"
    assert state.attributes.get("state_class") == "measurement"
    assert state.attributes.get("unit_of_measurement") == "%"

    assert (
        "Unable to use state. Only entities with correct unit of measurement is"
        " supported"
    ) not in caplog.text

    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "device_class": SensorDeviceClass.HUMIDITY,
            "state_class": SensorStateClass.MEASUREMENT,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("device_class") == "humidity"
    assert state.attributes.get("state_class") == "measurement"
    assert state.attributes.get("unit_of_measurement") is None

    assert (
        "Unable to use state. Only entities with correct unit of measurement is"
        " supported, entity sensor.test_3, value 15.3 with"
        " device class humidity and unit of measurement None excluded from calculation"
        " in sensor.test_sum"
    ) in caplog.text


async def test_sensor_calculated_properties_device_class_without_unit_table(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test sensor with a device class that has no unit table, like monetary."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_mean",
            "type": "mean",
            "entities": ["sensor.test_1", "sensor.test_2"],
            "unique_id": "very_unique_id_mean_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    for entity_id, value in zip(entity_ids, VALUES, strict=False):
        hass.states.async_set(
            entity_id,
            str(value),
            {
                "device_class": SensorDeviceClass.MONETARY,
                "state_class": SensorStateClass.TOTAL,
                "unit_of_measurement": "EUR",
            },
        )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_mean")
    assert state.state == str(statistics.mean(VALUES[:2]))
    assert state.attributes.get("device_class") == "monetary"
    assert state.attributes.get("state_class") == "total"
    assert state.attributes.get("unit_of_measurement") == "EUR"
    assert not issue_registry.async_get_issue(
        DOMAIN, "sensor.test_mean_uoms_not_matching_device_class"
    )

    hass.states.async_set(
        entity_ids[1],
        str(VALUES[1]),
        {
            "device_class": SensorDeviceClass.MONETARY,
            "state_class": SensorStateClass.TOTAL,
            "unit_of_measurement": "USD",
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_mean")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("unit_of_measurement") is None
    assert issue_registry.async_get_issue(
        DOMAIN, "sensor.test_mean_uoms_not_matching_device_class"
    )
    assert (
        "Unable to use state. Only entities with correct unit of measurement is"
        " supported, entity sensor.test_2, value 20 with"
        " device class monetary and unit of measurement USD excluded from calculation"
        " in sensor.test_mean"
    ) in caplog.text


@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param(
            {
                "device_class": SensorDeviceClass.MONETARY,
                "state_class": SensorStateClass.TOTAL,
                "unit_of_measurement": "EUR",
            },
            id="monetary",
        ),
        pytest.param(
            {
                "state_class": SensorStateClass.TOTAL,
                "unit_of_measurement": "custom",
            },
            id="no_device_class",
        ),
    ],
)
async def test_sensor_convertible_device_class_changes_to_not_convertible(
    hass: HomeAssistant, attributes: dict[str, str]
) -> None:
    """Test members changing from a convertible device class to a unit without converter."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "ignore_non_numeric": True,
            "entities": ["sensor.test_1", "sensor.test_2"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    for entity_id, value in zip(entity_ids, VALUES, strict=False):
        hass.states.async_set(
            entity_id,
            str(value),
            {
                "device_class": SensorDeviceClass.ENERGY,
                "state_class": SensorStateClass.TOTAL,
                "unit_of_measurement": "kWh",
            },
        )
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum(VALUES[:2])))
    assert state.attributes.get("unit_of_measurement") == "kWh"

    for entity_id, value in zip(entity_ids, VALUES, strict=False):
        hass.states.async_set(entity_id, str(value), attributes)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(float(sum(VALUES[:2])))
    assert (
        state.attributes.get("unit_of_measurement")
        == (attributes["unit_of_measurement"])
    )


async def test_last_sensor(hass: HomeAssistant) -> None:
    """Test the last sensor."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_last",
            "type": "last",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_last_sensor",
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    for entity_id in entity_ids[1:]:
        hass.states.async_set(entity_id, "0.0")
        await hass.async_block_till_done()
        state = hass.states.get("sensor.test_last")
        assert state.state == STATE_UNKNOWN

    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(entity_id, str(value))
        await hass.async_block_till_done()
        state = hass.states.get("sensor.test_last")
        assert state.state == str(float(value))
        assert state.attributes.get("last_entity_id") == entity_id


async def test_first_available_sensor(hass: HomeAssistant) -> None:
    """Test the first available sensor."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_first_available",
            "type": "first_available",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_first_available_sensor",
            "ignore_non_numeric": True,
        }
    }

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    entity_ids = config["sensor"]["entities"]

    # Ensure that while sensor states are being set
    # the group will always point to the first available sensor.

    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(entity_id, value)
        await hass.async_block_till_done()
        state = hass.states.get("sensor.test_first_available")
        assert str(float(VALUES[0])) == state.state
        assert entity_ids[0] == state.attributes.get("first_available_entity_id")

    # If the second sensor of the group becomes unavailable
    # then the first one should still be taken.

    hass.states.async_set(entity_ids[1], STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.test_first_available")
    assert str(float(VALUES[0])) == state.state
    assert entity_ids[0] == state.attributes.get("first_available_entity_id")

    # If the first sensor of the group becomes now unavailable
    # then the third one should be taken.

    hass.states.async_set(entity_ids[0], STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.test_first_available")
    assert str(float(VALUES[2])) == state.state
    assert entity_ids[2] == state.attributes.get("first_available_entity_id")

    # If all sensors of the group become unavailable
    # then the group should also be unavailable.

    hass.states.async_set(entity_ids[2], STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.test_first_available")
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes.get("first_available_entity_id") is None


async def test_sensors_attributes_added_when_entity_info_available(
    hass: HomeAssistant,
) -> None:
    """Test sensor calculates attributes once all entities are available."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": DEFAULT_NAME,
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id",
        }
    }

    entity_ids = config["sensor"]["entities"]

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.sensor_group_sum")

    assert state.state == STATE_UNAVAILABLE
    assert state.attributes.get(ATTR_ENTITY_ID) is None
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None
    assert state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS) is None
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) is None

    for entity_id, value in dict(zip(entity_ids, VALUES, strict=False)).items():
        hass.states.async_set(
            entity_id,
            str(value),
            {
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.VOLUME,
                SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL,
                EntityStateAttribute.UNIT_OF_MEASUREMENT: "L",
            },
        )
        await hass.async_block_till_done()

    state = hass.states.get("sensor.sensor_group_sum")

    assert float(state.state) == pytest.approx(float(SUM_VALUE))
    assert state.attributes.get(ATTR_ENTITY_ID) == entity_ids
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == SensorDeviceClass.VOLUME
    )
    assert state.attributes.get(EntityStateAttribute.ICON) is None
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == SensorStateClass.TOTAL
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == "L"


async def test_sensor_state_class_no_uom_not_available(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test when input sensors drops unit of measurement."""

    # If we have a valid unit of measurement from all input sensors
    # the group sensor will go unknown in the case any input sensor
    # drops the unit of measurement and log a warning.

    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    input_attributes = {
        "state_class": SensorStateClass.MEASUREMENT,
        "unit_of_measurement": PERCENTAGE,
    }

    hass.states.async_set(entity_ids[0], str(VALUES[0]), input_attributes)
    hass.states.async_set(entity_ids[1], str(VALUES[1]), input_attributes)
    hass.states.async_set(entity_ids[2], str(VALUES[2]), input_attributes)
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == str(sum(VALUES))
    assert state.attributes.get("state_class") == "measurement"
    assert state.attributes.get("unit_of_measurement") == "%"

    assert (
        "Unable to use state. Only entities with correct unit of measurement is"
        " supported"
    ) not in caplog.text

    # sensor.test_3 drops the unit of measurement
    hass.states.async_set(
        entity_ids[2],
        str(VALUES[2]),
        {
            "state_class": SensorStateClass.MEASUREMENT,
        },
    )
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get("state_class") == "measurement"
    assert state.attributes.get("unit_of_measurement") is None

    assert (
        "Unable to use state. Only entities with correct unit of measurement is"
        " supported, entity sensor.test_3, value 15.3 with"
        " device class None and unit of measurement None excluded from calculation"
        " in sensor.test_sum"
    ) in caplog.text


async def test_sensor_different_attributes_ignore_non_numeric(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the sensor handles calculating attributes when using ignore_non_numeric."""
    config = {
        SENSOR_DOMAIN: {
            "platform": DOMAIN,
            "name": "test_sum",
            "type": "sum",
            "ignore_non_numeric": True,
            "entities": ["sensor.test_1", "sensor.test_2", "sensor.test_3"],
            "unique_id": "very_unique_id_sum_sensor",
        }
    }

    entity_ids = config["sensor"]["entities"]

    assert await async_setup_component(hass, "sensor", config)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.test_sum")
    assert state.state == STATE_UNAVAILABLE
    assert state.attributes.get("state_class") is None
    assert state.attributes.get("device_class") is None
    assert state.attributes.get("unit_of_measurement") is None

    test_cases = [
        {
            "entity": entity_ids[0],
            "value": str(VALUES[0]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
                "unit_of_measurement": PERCENTAGE,
            },
            "expected_state": str(float(VALUES[0])),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            "expected_device_class": None,
            "expected_unit_of_measurement": PERCENTAGE,
        },
        {
            "entity": entity_ids[1],
            "value": str(VALUES[1]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
                "device_class": SensorDeviceClass.HUMIDITY,
                "unit_of_measurement": PERCENTAGE,
            },
            "expected_state": str(float(sum([VALUES[0], VALUES[1]]))),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            "expected_device_class": None,
            "expected_unit_of_measurement": PERCENTAGE,
        },
        {
            "entity": entity_ids[2],
            "value": str(VALUES[2]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
                "device_class": SensorDeviceClass.TEMPERATURE,
                "unit_of_measurement": UnitOfTemperature.CELSIUS,
            },
            "expected_state": str(float(sum(VALUES))),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            "expected_device_class": None,
            "expected_unit_of_measurement": None,
        },
        {
            "entity": entity_ids[2],
            "value": str(VALUES[2]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
                "device_class": SensorDeviceClass.HUMIDITY,
                "unit_of_measurement": PERCENTAGE,
            },
            "expected_state": str(float(sum(VALUES))),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            # One sensor does not have a device class
            "expected_device_class": None,
            "expected_unit_of_measurement": PERCENTAGE,
        },
        {
            "entity": entity_ids[0],
            "value": str(VALUES[0]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
                "device_class": SensorDeviceClass.HUMIDITY,
                "unit_of_measurement": PERCENTAGE,
            },
            "expected_state": str(float(sum(VALUES))),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            # First sensor now has a device class
            "expected_device_class": SensorDeviceClass.HUMIDITY,
            "expected_unit_of_measurement": PERCENTAGE,
        },
        {
            "entity": entity_ids[0],
            "value": str(VALUES[0]),
            "attributes": {
                "state_class": SensorStateClass.MEASUREMENT,
            },
            "expected_state": str(float(sum(VALUES))),
            "expected_state_class": SensorStateClass.MEASUREMENT,
            "expected_device_class": None,
            "expected_unit_of_measurement": None,
        },
    ]

    for test_case in test_cases:
        hass.states.async_set(
            test_case["entity"],
            test_case["value"],
            test_case["attributes"],
        )
        await hass.async_block_till_done()
        state = hass.states.get("sensor.test_sum")
        assert state.state == test_case["expected_state"]
        assert state.attributes.get("state_class") == test_case["expected_state_class"]
        assert (
            state.attributes.get("device_class") == test_case["expected_device_class"]
        )
        assert (
            state.attributes.get("unit_of_measurement")
            == test_case["expected_unit_of_measurement"]
        )


async def test_config_entry_without_ignore_non_numeric(hass: HomeAssistant) -> None:
    """Test a group without the option does not ignore non-numeric members."""
    config_entry = MockConfigEntry(
        data={},
        domain=DOMAIN,
        options={
            "entities": ["sensor.test_1", "sensor.test_2"],
            "group_type": "sensor",
            "hide_members": False,
            "name": "test_sum",
            "type": "sum",
        },
        title="test_sum",
        version=1,
        minor_version=2,
    )
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    hass.states.async_set("sensor.test_1", "10")
    hass.states.async_set("sensor.test_2", "20")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test_sum").state == "30.0"

    hass.states.async_set("sensor.test_2", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test_sum").state == STATE_UNKNOWN
