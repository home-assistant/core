"""Test KNX sensor."""

import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.knx.const import (
    ATTR_SOURCE,
    CONF_STATE_ADDRESS,
    CONF_SYNC_STATE,
)
from homeassistant.components.knx.schema import SensorSchema
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_NAME,
    CONF_TYPE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from . import KnxEntityGenerator
from .conftest import KNXTestKit

_HVAC_MODE_OPTIONS = ["auto", "comfort", "standby", "economy", "building_protection"]


async def test_sensor(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test simple KNX sensor."""

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "1/1/1",
                CONF_TYPE: "current",  # 2 byte unsigned int
            }
        }
    )
    state = hass.states.get("sensor.test")
    assert state.state is STATE_UNKNOWN

    # StateUpdater initialize state
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", (0, 40))
    knx.assert_state(
        "sensor.test",
        "40",
        # default values for DPT type "current"
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        unit_of_measurement="mA",
    )

    # update from KNX
    await knx.receive_write("1/1/1", (0x03, 0xE8))
    knx.assert_state("sensor.test", "1000")

    # don't answer to GroupValueRead requests
    await knx.receive_read("1/1/1")
    await knx.assert_no_telegram()


async def test_sensor_restore(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test restoring KNX sensor state."""
    ADDRESS = "2/2/2"
    RAW_FLOAT_21_0 = (0x0C, 0x1A)
    RESTORED_STATE = "21.0"
    RESTORED_STATE_ATTRIBUTES = {ATTR_SOURCE: knx.INDIVIDUAL_ADDRESS}
    fake_state = State(
        "sensor.test", "ignored in favour of native_value", RESTORED_STATE_ATTRIBUTES
    )
    extra_data = {"native_value": RESTORED_STATE, "native_unit_of_measurement": "°C"}
    mock_restore_cache_with_extra_data(hass, [(fake_state, extra_data)])

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: [
                {
                    CONF_NAME: "test",
                    CONF_STATE_ADDRESS: ADDRESS,
                    CONF_TYPE: "temperature",  # 2 byte float
                    CONF_SYNC_STATE: False,
                },
            ]
        }
    )

    # restored state - no read-response due to sync_state False
    knx.assert_state("sensor.test", RESTORED_STATE, **RESTORED_STATE_ATTRIBUTES)
    await knx.assert_telegram_count(0)

    # receiving the restored value from restored source does not
    # trigger state_changed event
    events = async_capture_events(hass, "state_changed")
    await knx.receive_write(ADDRESS, RAW_FLOAT_21_0)
    assert not events


async def test_sensor_restore_ignores_stale_attributes(
    hass: HomeAssistant, knx: KNXTestKit
) -> None:
    """Test that restoring doesn't reapply attributes the entity doesn't provide."""
    fake_state = State(
        "sensor.test",
        "ignored in favour of native_value",
        {
            ATTR_SOURCE: knx.INDIVIDUAL_ADDRESS,
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.POWER,
            SensorEntityCapabilityAttribute.STATE_CLASS: SensorStateClass.TOTAL_INCREASING,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: "W",
        },
    )
    extra_data = {"native_value": "42", "native_unit_of_measurement": None}
    mock_restore_cache_with_extra_data(hass, [(fake_state, extra_data)])

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: [
                {
                    CONF_NAME: "test",
                    CONF_STATE_ADDRESS: "2/2/2",
                    CONF_TYPE: "2byte_unsigned",  # no unit or device class
                    CONF_SYNC_STATE: False,
                },
            ]
        }
    )

    knx.assert_state(
        "sensor.test",
        "42",
        **{ATTR_SOURCE: knx.INDIVIDUAL_ADDRESS},
        device_class=None,
        state_class=SensorStateClass.MEASUREMENT,
        unit_of_measurement=None,
    )
    # a new telegram doesn't reintroduce the stale attributes either
    await knx.receive_write("2/2/2", (0x00, 0x07))
    knx.assert_state(
        "sensor.test",
        "7",
        device_class=None,
        state_class=SensorStateClass.MEASUREMENT,
        unit_of_measurement=None,
    )


@pytest.mark.parametrize(
    ("value_type", "payload", "expected_state", "device_class"),
    [
        (
            "datetime",
            # 2024-06-15 12:30:45 local time (US/Pacific in tests)
            (0x7C, 0x06, 0x0F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
            "2024-06-15T19:30:45+00:00",
            SensorDeviceClass.TIMESTAMP,
        ),
        (
            "19.001",
            (0x7C, 0x06, 0x0F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
            "2024-06-15T19:30:45+00:00",
            SensorDeviceClass.TIMESTAMP,
        ),
        ("date", (0x0F, 0x06, 0x18), "2024-06-15", SensorDeviceClass.DATE),
        ("11.001", (0x0F, 0x06, 0x18), "2024-06-15", SensorDeviceClass.DATE),
    ],
)
async def test_sensor_date_datetime(
    hass: HomeAssistant,
    knx: KNXTestKit,
    value_type: str,
    payload: tuple[int, ...],
    expected_state: str,
    device_class: SensorDeviceClass,
) -> None:
    """Test date and datetime KNX sensors."""
    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "1/1/1",
                CONF_TYPE: value_type,
            }
        }
    )
    knx.assert_state("sensor.test", STATE_UNKNOWN)
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", payload)
    knx.assert_state("sensor.test", expected_state, device_class=device_class)
    state = hass.states.get("sensor.test")
    assert state is not None
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes


@pytest.mark.parametrize(
    ("value_type", "valid_payload", "invalid_payload"),
    [
        (
            "datetime",
            (0x7C, 0x06, 0x0F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
            # time fields flagged as invalid
            (0x7C, 0x06, 0x0F, 0xC0, 0x00, 0x00, 0x02, 0x00),
        ),
        (
            "datetime",
            (0x7C, 0x06, 0x0F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
            (0x7C, 0x02, 0x1F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
        ),
        ("date", (0x0F, 0x06, 0x18), (0x1F, 0x02, 0x18)),  # 31st of February
    ],
)
async def test_sensor_date_datetime_invalid_value(
    knx: KNXTestKit,
    value_type: str,
    valid_payload: tuple[int, ...],
    invalid_payload: tuple[int, ...],
) -> None:
    """Test values not resolving to a date or point in time yield unknown state."""
    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "1/1/1",
                CONF_TYPE: value_type,
            }
        }
    )
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", valid_payload)
    assert knx.hass.states.get("sensor.test").state != STATE_UNKNOWN
    await knx.receive_write("1/1/1", invalid_payload)
    knx.assert_state("sensor.test", STATE_UNKNOWN)


@pytest.mark.parametrize(
    ("value_type", "native_value", "expected_state"),
    [
        (
            "datetime",
            {
                "__type": "<class 'datetime.datetime'>",
                "isoformat": "2024-06-15T19:30:45+00:00",
            },
            "2024-06-15T19:30:45+00:00",
        ),
        (
            "date",
            {"__type": "<class 'datetime.date'>", "isoformat": "2024-06-15"},
            "2024-06-15",
        ),
    ],
)
async def test_sensor_date_datetime_restore(
    hass: HomeAssistant,
    knx: KNXTestKit,
    value_type: str,
    native_value: dict[str, str],
    expected_state: str,
) -> None:
    """Test restoring date and datetime KNX sensor state."""
    fake_state = State("sensor.test", "ignored in favour of native_value")
    extra_data = {"native_value": native_value, "native_unit_of_measurement": None}
    mock_restore_cache_with_extra_data(hass, [(fake_state, extra_data)])

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "2/2/2",
                CONF_TYPE: value_type,
                CONF_SYNC_STATE: False,
            }
        }
    )
    knx.assert_state("sensor.test", expected_state)


@pytest.mark.parametrize(
    ("value_type", "translation_key", "payload", "expected_state", "options"),
    [
        ("hvac_mode", "hvac_mode", (0x01,), "comfort", _HVAC_MODE_OPTIONS),
        ("20.102", "hvac_mode", (0x04,), "building_protection", _HVAC_MODE_OPTIONS),
        (
            "20.105",
            "hvac_controller_mode",
            (0x14,),
            "nodem",
            [
                "auto",
                "heat",
                "morning_warmup",
                "cool",
                "night_purge",
                "precool",
                "off",
                "test",
                "emergency_heat",
                "fan_only",
                "free_cool",
                "ice",
                "maximum_heating_mode",
                "economic_heat_cool_mode",
                "dehumidification",
                "calibration_mode",
                "emergency_cool_mode",
                "emergency_steam_mode",
                "nodem",
            ],
        ),
        (
            "changeover_mode",
            "changeover_mode",
            (0x02,),
            "heating_only",
            ["auto", "cooling_only", "heating_only"],
        ),
        (
            "enable_hc_stage",
            "enable_hc_stage",
            (0x03,),
            "both_stages",
            ["disabled", "stage_a", "stage_b", "both_stages"],
        ),
    ],
)
async def test_sensor_enum(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    knx: KNXTestKit,
    value_type: str,
    translation_key: str,
    payload: tuple[int, ...],
    expected_state: str,
    options: list[str],
) -> None:
    """Test enum KNX sensors."""
    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "1/1/1",
                CONF_TYPE: value_type,
            }
        }
    )
    knx.assert_state("sensor.test", STATE_UNKNOWN)
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", payload)
    knx.assert_state(
        "sensor.test",
        expected_state,
        device_class=SensorDeviceClass.ENUM,
        friendly_name="test",
        options=options,
    )
    state = hass.states.get("sensor.test")
    assert state is not None
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    entity_entry = entity_registry.async_get("sensor.test")
    assert entity_entry is not None
    # state translations are provided per DPT
    assert entity_entry.translation_key == translation_key


async def test_sensor_enum_invalid_value(knx: KNXTestKit) -> None:
    """Test values not defined in an enum DPT do not update the state."""
    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "1/1/1",
                CONF_TYPE: "hvac_mode",
            }
        }
    )
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", (0x01,))
    knx.assert_state("sensor.test", "comfort")
    await knx.receive_write("1/1/1", (0xFF,))
    knx.assert_state("sensor.test", "comfort")


@pytest.mark.parametrize(
    ("native_value", "expected_state"),
    [
        pytest.param("economy", "economy", id="valid_option"),
        pytest.param("ECONOMY", STATE_UNKNOWN, id="not_in_options"),
        pytest.param(21.0, STATE_UNKNOWN, id="numeric_value"),
    ],
)
async def test_sensor_enum_restore(
    hass: HomeAssistant,
    knx: KNXTestKit,
    native_value: str | float,
    expected_state: str,
) -> None:
    """Test restoring enum KNX sensor state only if it is a valid option."""
    fake_state = State("sensor.test", "ignored in favour of native_value")
    extra_data = {"native_value": native_value, "native_unit_of_measurement": None}
    mock_restore_cache_with_extra_data(hass, [(fake_state, extra_data)])

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: {
                CONF_NAME: "test",
                CONF_STATE_ADDRESS: "2/2/2",
                CONF_TYPE: "hvac_mode",
                CONF_SYNC_STATE: False,
            }
        }
    )
    knx.assert_state("sensor.test", expected_state, options=_HVAC_MODE_OPTIONS)


async def test_last_reported(
    hass: HomeAssistant,
    knx: KNXTestKit,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test KNX sensor properly sets last_reported."""

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: [
                {
                    CONF_NAME: "test",
                    CONF_STATE_ADDRESS: "1/1/1",
                    CONF_SYNC_STATE: False,
                    CONF_TYPE: "percentU8",
                },
            ]
        }
    )
    events = async_capture_events(hass, "state_changed")

    # receive initial telegram
    await knx.receive_write("1/1/1", (0x42,))
    first_reported = hass.states.get("sensor.test").last_reported
    assert len(events) == 1

    # receive second telegram with identical payload
    freezer.tick(1)
    async_fire_time_changed(hass)
    await knx.receive_write("1/1/1", (0x42,))

    assert first_reported != hass.states.get("sensor.test").last_reported
    assert len(events) == 1, events  # last_reported shall not fire state_changed


async def test_always_callback(hass: HomeAssistant, knx: KNXTestKit) -> None:
    """Test KNX sensor with always_callback."""

    await knx.setup_integration(
        {
            SensorSchema.PLATFORM: [
                {
                    CONF_NAME: "test_normal",
                    CONF_STATE_ADDRESS: "1/1/1",
                    CONF_SYNC_STATE: False,
                    CONF_TYPE: "percentU8",
                },
                {
                    CONF_NAME: "test_always",
                    CONF_STATE_ADDRESS: "2/2/2",
                    SensorSchema.CONF_ALWAYS_CALLBACK: True,
                    CONF_SYNC_STATE: False,
                    CONF_TYPE: "percentU8",
                },
            ]
        }
    )
    events = async_capture_events(hass, "state_changed")

    # receive initial telegram
    await knx.receive_write("1/1/1", (0x42,))
    await knx.receive_write("2/2/2", (0x42,))
    assert len(events) == 2

    # receive second telegram with identical payload
    # always_callback shall force state_changed event
    await knx.receive_write("1/1/1", (0x42,))
    await knx.receive_write("2/2/2", (0x42,))
    assert len(events) == 3

    # receive telegram with different payload
    await knx.receive_write("1/1/1", (0xFA,))
    await knx.receive_write("2/2/2", (0xFA,))
    assert len(events) == 5

    # receive telegram with second payload again
    # always_callback shall force state_changed event
    await knx.receive_write("1/1/1", (0xFA,))
    await knx.receive_write("2/2/2", (0xFA,))
    assert len(events) == 6


@pytest.mark.parametrize(
    "attribute_config",
    [
        {"state_class": "total_increasing"},  # invalid for temperature DPT
        {"unit_of_measurement": "invalid"},
        {"device_class": "energy", "unit_of_measurement": "invalid"},
        {"entity_category": "config"},  # sensors can not be added as config entities
        # attributes of enum sensors can not be overridden
        {CONF_TYPE: "hvac_mode", "device_class": "temperature"},
        {CONF_TYPE: "20.105", "state_class": "measurement"},
        {CONF_TYPE: "changeover_mode", "unit_of_measurement": "mode"},
        {CONF_TYPE: "switch"},  # 1-bit enum DPTs are not supported for sensors
        # attributes of date and datetime sensors can not be overridden
        {CONF_TYPE: "datetime", "device_class": "date"},
        {CONF_TYPE: "datetime", "state_class": "measurement"},
        {CONF_TYPE: "date", "unit_of_measurement": "d"},
        {CONF_TYPE: "time"},  # time of day is not supported for sensors
        {CONF_TYPE: "color_rgb"},  # other complex DPTs are not supported
    ],
)
async def test_sensor_yaml_attribute_validation(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    knx: KNXTestKit,
    attribute_config: dict[str, Any],
) -> None:
    """Test creating a sensor with invalid attributes."""
    with caplog.at_level(logging.ERROR):
        await knx.setup_integration(
            {
                SensorSchema.PLATFORM: {
                    CONF_NAME: "test",
                    CONF_STATE_ADDRESS: "1/1/1",
                    CONF_TYPE: "9.001",  # temperature 2 byte float
                    **attribute_config,
                }
            }
        )
    assert len(caplog.messages) == 2
    record = caplog.records[0]
    assert record.levelname == "ERROR"
    assert "Invalid config for 'knx': " in record.message

    record = caplog.records[1]
    assert record.levelname == "ERROR"
    assert "Setup failed for 'knx': Invalid config." in record.message

    assert hass.states.get("sensor.test") is None


@pytest.mark.parametrize(
    ("knx_config", "response_payload", "expected_state"),
    [
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "9.001",  # temperature 2 byte float
                },
            },
            (0, 0),
            {
                "state": "0.0",
                "device_class": SensorDeviceClass.TEMPERATURE,
                "state_class": SensorStateClass.MEASUREMENT,
                "unit_of_measurement": "°C",
            },
        ),
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "12",  # generic 4byte uint
                },
                "state_class": "total_increasing",
                "device_class": "energy",
                "unit_of_measurement": "Mcal",
                "sync_state": True,
            },
            (1, 2, 3, 4),
            {
                "state": "16909060",
                "device_class": SensorDeviceClass.ENERGY,
                "state_class": SensorStateClass.TOTAL_INCREASING,
            },
        ),
        (
            {"ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "20.102"}},
            (0x03,),
            {
                "state": "economy",
                "device_class": SensorDeviceClass.ENUM,
                "options": _HVAC_MODE_OPTIONS,
            },
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "20.107"},
                "device_class": "enum",  # default may be set explicitly
            },
            (0x01,),
            {
                "state": "cooling_only",
                "device_class": SensorDeviceClass.ENUM,
                "options": ["auto", "cooling_only", "heating_only"],
            },
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "19.001"},
                "device_class": "timestamp",  # default may be set explicitly
            },
            (0x7C, 0x06, 0x0F, 0xCC, 0x1E, 0x2D, 0x00, 0x00),
            {
                "state": "2024-06-15T19:30:45+00:00",
                "device_class": SensorDeviceClass.TIMESTAMP,
            },
        ),
        (
            {"ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "11.001"}},
            (0x0F, 0x06, 0x18),
            {"state": "2024-06-15", "device_class": SensorDeviceClass.DATE},
        ),
    ],
)
async def test_sensor_ui_create(
    hass: HomeAssistant,
    knx: KNXTestKit,
    create_ui_entity: KnxEntityGenerator,
    knx_config: dict[str, Any],
    response_payload: tuple[int, ...],
    expected_state: dict[str, Any],
) -> None:
    """Test creating a sensor."""
    await knx.setup_integration()
    await create_ui_entity(
        platform=Platform.SENSOR,
        entity_data={"name": "test"},
        knx_data=knx_config,
    )
    # created entity sends read-request to KNX bus
    await knx.assert_read("1/1/1")
    await knx.receive_response("1/1/1", response_payload)
    knx.assert_state("sensor.test", **expected_state)


async def test_sensor_ui_load(knx: KNXTestKit) -> None:
    """Test loading a sensor from storage."""
    await knx.setup_integration(config_store_fixture="config_store_sensor.json")

    await knx.assert_read("1/1/1", response=(0, 0), ignore_order=True)
    knx.assert_state(
        "sensor.test",
        "0",
        device_class=None,  # 7.600 color temperature has no sensor device class
        state_class="measurement",
        unit_of_measurement="K",
    )


@pytest.mark.parametrize(
    "knx_config",
    [
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "9.001",  # temperature 2 byte float
                },
                "state_class": "totoal_increasing",  # invalid for temperature
            }
        ),
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "12",  # generic 4byte uint
                },
                "state_class": "total_increasing",
                "device_class": "energy",  # requires unit_of_measurement
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "9.001",  # temperature 2 byte float
                },
                "state_class": "measurement_angle",  # requires degree unit
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {
                    "state": "1/1/1",
                    "passive": [],
                    "dpt": "9.001",  # temperature 2 byte float
                },
                "device_class": "enum",  # options can not be configured
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "20.102"},
                "device_class": "temperature",  # can not be overridden for enum
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "20.105"},
                "state_class": "measurement",  # can not be set for enum
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "19.001"},
                "device_class": "date",  # can not be overridden for datetime
                "sync_state": True,
            }
        ),
        (
            {
                "ga_sensor": {"state": "1/1/1", "passive": [], "dpt": "11.001"},
                "unit_of_measurement": "d",  # can not be set for date
                "sync_state": True,
            }
        ),
    ],
)
async def test_sensor_ui_create_attribute_validation(
    hass: HomeAssistant,
    knx: KNXTestKit,
    hass_ws_client: WebSocketGenerator,
    knx_config: dict[str, Any],
) -> None:
    """Test creating a sensor with invalid unit, state_class or device_class."""
    await knx.setup_integration()
    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "knx/create_entity",
            "platform": Platform.SENSOR,
            "data": {
                "entity": {"name": "test"},
                "knx": knx_config,
            },
        }
    )
    res = await client.receive_json()
    assert res["success"], res
    assert res["result"]["success"] is False
    assert res["result"]["error_base"]
    assert res["result"]["errors"][0]["path"]
