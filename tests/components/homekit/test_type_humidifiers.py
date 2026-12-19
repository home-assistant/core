"""Test different accessory types: HumidifierDehumidifier."""

import asyncio
import math
from unittest.mock import patch

from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import (
    CATEGORY_HUMIDIFIER,
    HAP_REPR_AID,
    HAP_REPR_CHARS,
    HAP_REPR_IID,
    HAP_REPR_VALUE,
)
import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.homekit.const import (
    ATTR_VALUE,
    CONF_LINKED_CHILD_LOCK_SWITCH,
    CONF_LINKED_FAN_SPEED_NUMBER,
    CONF_LINKED_HUMIDITY_SENSOR,
    CONF_LINKED_SWING_MODE_SWITCH,
    CONF_LINKED_WATER_LEVEL_SENSOR,
    PROP_MAX_VALUE,
    PROP_MIN_STEP,
    PROP_MIN_VALUE,
    PROP_VALID_VALUES,
)
from homeassistant.components.homekit.type_humidifiers import HumidifierDehumidifier
from homeassistant.components.humidifier import (
    DEFAULT_MAX_HUMIDITY,
    DEFAULT_MIN_HUMIDITY,
    DOMAIN as HUMIDIFIER_DOMAIN,
    HumidifierAction,
    HumidifierDeviceClass,
    HumidifierEntityCapabilityAttribute,
    HumidifierEntityStateAttribute,
    HumidifierService,
    HumidifierServiceArgument,
)
from homeassistant.components.input_number import (
    InputNumberService,
    InputNumberServiceArgument,
)
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.switch import SwitchService
from homeassistant.const import (
    PERCENTAGE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError


async def test_humidifier(hass: HomeAssistant, hk_driver, events: list[Event]) -> None:
    """Test if humidifier accessory and HA are updated accordingly."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.HUMIDIFIER},
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 1
    assert acc.category == CATEGORY_HUMIDIFIER

    assert acc.char_current_humidifier_dehumidifier.value == 0
    assert acc.char_target_humidifier_dehumidifier.value == 1
    assert acc.char_current_humidity.value == 0
    assert acc.char_target_humidity.value == 45.0
    assert acc.char_active.value == 0

    assert acc.char_target_humidity.properties[PROP_MAX_VALUE] == DEFAULT_MAX_HUMIDITY
    assert acc.char_target_humidity.properties[PROP_MIN_VALUE] == DEFAULT_MIN_HUMIDITY
    assert acc.char_target_humidity.properties[PROP_MIN_STEP] == 1.0
    assert acc.char_target_humidifier_dehumidifier.properties[PROP_VALID_VALUES] == {
        "Humidifier": 1
    }
    assert acc.char_current_humidifier_dehumidifier.properties[PROP_VALID_VALUES] == {
        "Humidifying": 2,
        "Idle": 1,
        "Inactive": 0,
    }
    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            HumidifierEntityStateAttribute.HUMIDITY: 47,
            EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.HUMIDIFIER,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_humidity.value == 47.0
    assert acc.char_current_humidifier_dehumidifier.value == 2
    assert acc.char_target_humidifier_dehumidifier.value == 1
    assert acc.char_active.value == 1

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            HumidifierEntityStateAttribute.HUMIDITY: 42,
            EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.HUMIDIFIER,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_humidity.value == 42.0
    assert acc.char_current_humidifier_dehumidifier.value == 0
    assert acc.char_target_humidifier_dehumidifier.value == 1
    assert acc.char_active.value == 0

    # Set from HomeKit
    call_set_humidity = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.SET_HUMIDITY
    )

    char_target_humidity_iid = acc.char_target_humidity.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidity_iid,
                    HAP_REPR_VALUE: 39.0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_humidity) == 1
    assert call_set_humidity[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_humidity[0].data[HumidifierServiceArgument.HUMIDITY] == 39.0
    assert acc.char_target_humidity.value == 39.0
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "RelativeHumidityHumidifierThreshold to 39.0%"


async def test_dehumidifier(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if dehumidifier accessory and HA are updated accordingly."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.DEHUMIDIFIER},
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 1
    assert acc.category == CATEGORY_HUMIDIFIER

    assert acc.char_current_humidifier_dehumidifier.value == 0
    assert acc.char_target_humidifier_dehumidifier.value == 2
    assert acc.char_current_humidity.value == 0
    assert acc.char_target_humidity.value == 45.0
    assert acc.char_active.value == 0

    assert acc.char_target_humidity.properties[PROP_MAX_VALUE] == DEFAULT_MAX_HUMIDITY
    assert acc.char_target_humidity.properties[PROP_MIN_VALUE] == DEFAULT_MIN_HUMIDITY
    assert acc.char_target_humidity.properties[PROP_MIN_STEP] == 1.0
    assert acc.char_target_humidifier_dehumidifier.properties[PROP_VALID_VALUES] == {
        "Dehumidifier": 2
    }
    assert acc.char_current_humidifier_dehumidifier.properties[PROP_VALID_VALUES] == {
        "Dehumidifying": 3,
        "Idle": 1,
        "Inactive": 0,
    }

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            HumidifierEntityStateAttribute.HUMIDITY: 30,
            EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.DEHUMIDIFIER,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_humidity.value == 30.0
    assert acc.char_current_humidifier_dehumidifier.value == 3
    assert acc.char_target_humidifier_dehumidifier.value == 2
    assert acc.char_active.value == 1

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            HumidifierEntityStateAttribute.HUMIDITY: 42,
            EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.DEHUMIDIFIER,
        },
    )
    await hass.async_block_till_done()
    assert acc.char_target_humidity.value == 42.0
    assert acc.char_current_humidifier_dehumidifier.value == 0
    assert acc.char_target_humidifier_dehumidifier.value == 2
    assert acc.char_active.value == 0

    # Set from HomeKit
    call_set_humidity = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.SET_HUMIDITY
    )

    char_target_humidity_iid = acc.char_target_humidity.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidity_iid,
                    HAP_REPR_VALUE: 39.0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_set_humidity) == 1
    assert call_set_humidity[0].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_humidity[0].data[HumidifierServiceArgument.HUMIDITY] == 39.0
    assert acc.char_target_humidity.value == 39.0
    assert len(events) == 1
    assert (
        events[-1].data[ATTR_VALUE] == "RelativeHumidityDehumidifierThreshold to 39.0%"
    )


async def test_hygrostat_power_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {HumidifierEntityStateAttribute.HUMIDITY: 43},
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidifier_dehumidifier.value == 2
    assert acc.char_target_humidifier_dehumidifier.value == 1
    assert acc.char_active.value == 1

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {HumidifierEntityStateAttribute.HUMIDITY: 43},
    )
    await hass.async_block_till_done()
    assert acc.char_current_humidifier_dehumidifier.value == 0
    assert acc.char_target_humidifier_dehumidifier.value == 1
    assert acc.char_active.value == 0

    # Set from HomeKit
    call_turn_on = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.TURN_ON
    )

    char_active_iid = acc.char_active.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_active_iid,
                    HAP_REPR_VALUE: 1,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert acc.char_active.value == 1
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] == "Active to 1"

    call_turn_off = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.TURN_OFF
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_active_iid,
                    HAP_REPR_VALUE: 0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert len(call_turn_off) == 1
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert acc.char_active.value == 0
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] == "Active to 0"


async def test_hygrostat_get_humidity_range(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if humidity range is evaluated correctly."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {
            HumidifierEntityCapabilityAttribute.MIN_HUMIDITY: 40,
            HumidifierEntityCapabilityAttribute.MAX_HUMIDITY: 45,
        },
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    # Set from HomeKit
    call_set_humidity = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.SET_HUMIDITY
    )

    char_target_humidity_iid = acc.char_target_humidity.to_HAP()[HAP_REPR_IID]

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidity_iid,
                    HAP_REPR_VALUE: 12.0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_humidity[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_humidity[-1].data[HumidifierServiceArgument.HUMIDITY] == 40.0
    assert acc.char_target_humidity.value == 40.0
    assert events[-1].data[ATTR_VALUE] == "RelativeHumidityHumidifierThreshold to 12.0%"

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidity_iid,
                    HAP_REPR_VALUE: 80.0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert call_set_humidity[-1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_set_humidity[-1].data[HumidifierServiceArgument.HUMIDITY] == 45.0
    assert acc.char_target_humidity.value == 45.0
    assert events[-1].data[ATTR_VALUE] == "RelativeHumidityHumidifierThreshold to 80.0%"


async def test_humidifier_with_linked_humidity_sensor(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a humidifier with a linked humidity sensor can update."""
    humidity_sensor_entity_id = "sensor.bedroom_humidity"

    hass.states.async_set(
        humidity_sensor_entity_id,
        "42.0",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.HUMIDITY,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
        },
    )
    await hass.async_block_till_done()
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_HUMIDITY_SENSOR: humidity_sensor_entity_id},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 42.0

    hass.states.async_set(
        humidity_sensor_entity_id,
        "43.0",
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.HUMIDITY,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 43.0

    hass.states.async_set(
        humidity_sensor_entity_id,
        STATE_UNAVAILABLE,
        {
            EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.HUMIDITY,
            EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 43.0

    hass.states.async_remove(humidity_sensor_entity_id)
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 43.0


async def test_humidifier_with_a_missing_linked_humidity_sensor(
    hass: HomeAssistant, hk_driver
) -> None:
    """Test a humidifier with a configured linked motion sensor that is missing."""
    humidity_sensor_entity_id = "sensor.bedroom_humidity"
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_HUMIDITY_SENSOR: humidity_sensor_entity_id},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 0


WATER_LEVEL_SENSOR = "sensor.humidifier_water_level"


async def test_humidifier_with_linked_water_level_sensor(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a humidifier with a linked water level sensor can update."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        WATER_LEVEL_SENSOR,
        "40",
        {EntityStateAttribute.UNIT_OF_MEASUREMENT: PERCENTAGE},
    )
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_WATER_LEVEL_SENSOR: WATER_LEVEL_SENSOR},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_water_level is not None
    assert acc.char_water_level.value == 40.0

    hass.states.async_set(WATER_LEVEL_SENSOR, "12.5")
    await hass.async_block_till_done()

    assert acc.char_water_level.value == 12.5

    hass.states.async_remove(WATER_LEVEL_SENSOR)
    await hass.async_block_till_done()

    assert acc.char_water_level.value == 12.5


@pytest.mark.parametrize(
    ("sensor_state", "expected"),
    [
        pytest.param("150", 100.0, id="above_range"),
        pytest.param("-5", 0.0, id="below_range"),
        pytest.param(STATE_UNKNOWN, 30.0, id="unknown"),
        pytest.param(STATE_UNAVAILABLE, 30.0, id="unavailable"),
        pytest.param("low", 30.0, id="not_numeric"),
        pytest.param("nan", 30.0, id="nan"),
        pytest.param("inf", 30.0, id="inf"),
        pytest.param("-inf", 30.0, id="negative_inf"),
    ],
)
async def test_humidifier_linked_water_level_sensor_edge_values(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    sensor_state: str,
    expected: float,
) -> None:
    """Test out of range values are clamped and invalid states are ignored."""
    entity_id = "humidifier.test"

    hass.states.async_set(WATER_LEVEL_SENSOR, "30")
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_WATER_LEVEL_SENSOR: WATER_LEVEL_SENSOR},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(WATER_LEVEL_SENSOR, sensor_state)
    await hass.async_block_till_done()

    assert acc.char_water_level is not None
    assert acc.char_water_level.value == expected


async def test_humidifier_with_a_missing_linked_water_level_sensor(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a humidifier with a configured linked water level sensor that is missing."""
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_WATER_LEVEL_SENSOR: WATER_LEVEL_SENSOR},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_water_level is not None
    assert acc.char_water_level.value == 0


async def test_humidifier_without_linked_water_level_sensor(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test the water level characteristic is not exposed without a linked sensor."""
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    assert acc.char_water_level is None
    serv = acc.get_service("HumidifierDehumidifier")
    assert "WaterLevel" not in {char.display_name for char in serv.characteristics}


async def test_humidifier_as_dehumidifier(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an invalid char_target_humidifier_dehumidifier from HomeKit."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.HUMIDIFIER},
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_humidifier_dehumidifier.value == 1

    # Set from HomeKit
    char_target_humidifier_dehumidifier_iid = (
        acc.char_target_humidifier_dehumidifier.to_HAP()[HAP_REPR_IID]
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidifier_dehumidifier_iid,
                    HAP_REPR_VALUE: 0,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert "TargetHumidifierDehumidifierState is not supported" in caplog.text
    assert len(events) == 0


async def test_dehumidifier_as_humidifier(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an invalid char_target_humidifier_dehumidifier from HomeKit."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id,
        STATE_OFF,
        {EntityStateAttribute.DEVICE_CLASS: HumidifierDeviceClass.DEHUMIDIFIER},
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_target_humidifier_dehumidifier.value == 2

    # Set from HomeKit
    char_target_humidifier_dehumidifier_iid = (
        acc.char_target_humidifier_dehumidifier.to_HAP()[HAP_REPR_IID]
    )

    await hk_driver.async_set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: char_target_humidifier_dehumidifier_iid,
                    HAP_REPR_VALUE: 1,
                },
            ]
        },
        "mock_addr",
    )

    await hass.async_block_till_done()
    assert "TargetHumidifierDehumidifierState is not supported" in caplog.text
    assert len(events) == 0


async def test_humidifier_that_reports_current_humidity(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a humidifier that provides current humidity can update."""
    entity_id = "humidifier.test"
    hass.states.async_set(
        entity_id, STATE_OFF, {HumidifierEntityStateAttribute.CURRENT_HUMIDITY: 42}
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_current_humidity.value == 42.0
    hass.states.async_set(
        entity_id, STATE_OFF, {HumidifierEntityStateAttribute.CURRENT_HUMIDITY: 43}
    )

    await hass.async_block_till_done()
    assert acc.char_current_humidity.value == 43.0


@pytest.mark.parametrize(
    ("device_class", "state", "action", "expected"),
    [
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER, STATE_ON, None, 2, id="no_action"
        ),
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER,
            STATE_ON,
            HumidifierAction.IDLE,
            1,
            id="humidifier_idle",
        ),
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER,
            STATE_ON,
            HumidifierAction.HUMIDIFYING,
            2,
            id="humidifier_humidifying",
        ),
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER,
            STATE_ON,
            HumidifierAction.OFF,
            2,
            id="humidifier_action_off",
        ),
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER,
            STATE_ON,
            HumidifierAction.DRYING,
            2,
            id="humidifier_mismatched_action",
        ),
        pytest.param(
            HumidifierDeviceClass.HUMIDIFIER,
            STATE_OFF,
            HumidifierAction.HUMIDIFYING,
            0,
            id="humidifier_off",
        ),
        pytest.param(
            HumidifierDeviceClass.DEHUMIDIFIER,
            STATE_ON,
            HumidifierAction.DRYING,
            3,
            id="dehumidifier_drying",
        ),
        pytest.param(
            HumidifierDeviceClass.DEHUMIDIFIER,
            STATE_ON,
            HumidifierAction.IDLE,
            1,
            id="dehumidifier_idle",
        ),
        pytest.param(
            HumidifierDeviceClass.DEHUMIDIFIER,
            STATE_ON,
            HumidifierAction.HUMIDIFYING,
            3,
            id="dehumidifier_mismatched_action",
        ),
    ],
)
async def test_humidifier_current_state_from_action(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    device_class: HumidifierDeviceClass,
    state: str,
    action: HumidifierAction | None,
    expected: int,
) -> None:
    """Test the current state follows the humidifier action."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        entity_id, STATE_OFF, {EntityStateAttribute.DEVICE_CLASS: device_class}
    )
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    hass.states.async_set(
        entity_id,
        state,
        {
            EntityStateAttribute.DEVICE_CLASS: device_class,
            HumidifierEntityStateAttribute.ACTION: action,
        },
    )
    await hass.async_block_till_done()

    assert acc.char_current_humidifier_dehumidifier.value == expected


def _set_from_homekit(
    hk_driver: AccessoryDriver,
    acc: HumidifierDehumidifier,
    char_name: str,
    value: float,
) -> None:
    """Write a characteristic of the humidifier service like the Home app does."""
    _set_many_from_homekit(hk_driver, acc, {char_name: value})


def _set_many_from_homekit(
    hk_driver: AccessoryDriver,
    acc: HumidifierDehumidifier,
    values: dict[str, float],
) -> None:
    """Write several characteristics of the humidifier service in one request."""
    service = acc.get_service("HumidifierDehumidifier")
    hk_driver.set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: service.get_characteristic(char_name).to_HAP()[
                        HAP_REPR_IID
                    ],
                    HAP_REPR_VALUE: value,
                }
                for char_name, value in values.items()
            ]
        },
        "mock_addr",
    )


@pytest.mark.parametrize(
    ("conf_key", "char_name", "linked_entity_id"),
    [
        pytest.param(
            CONF_LINKED_CHILD_LOCK_SWITCH,
            "LockPhysicalControls",
            "switch.humidifier_child_lock",
            id="child_lock_switch",
        ),
        pytest.param(
            CONF_LINKED_CHILD_LOCK_SWITCH,
            "LockPhysicalControls",
            "input_boolean.humidifier_child_lock",
            id="child_lock_input_boolean",
        ),
        pytest.param(
            CONF_LINKED_SWING_MODE_SWITCH,
            "SwingMode",
            "switch.humidifier_swing",
            id="swing_mode_switch",
        ),
    ],
)
async def test_humidifier_with_linked_switch(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    conf_key: str,
    char_name: str,
    linked_entity_id: str,
) -> None:
    """Test a humidifier with a linked child lock or swing mode switch."""
    entity_id = "humidifier.test"
    domain = linked_entity_id.split(".", maxsplit=1)[0]

    hass.states.async_set(linked_entity_id, STATE_ON)
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {conf_key: linked_entity_id},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    char = acc.char_linked_switches[char_name]
    assert char.value == 1

    hass.states.async_set(linked_entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert char.value == 0

    hass.states.async_set(linked_entity_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert char.value == 0

    call_turn_on = async_mock_service(hass, domain, SERVICE_TURN_ON)
    call_turn_off = async_mock_service(hass, domain, SERVICE_TURN_OFF)

    _set_from_homekit(hk_driver, acc, char_name, 1)
    await hass.async_block_till_done()
    assert len(call_turn_on) == 1
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == linked_entity_id

    _set_from_homekit(hk_driver, acc, char_name, 0)
    await hass.async_block_till_done()
    assert len(call_turn_off) == 1
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == linked_entity_id


FAN_SPEED_NUMBER = "input_number.humidifier_fan_speed"


async def test_humidifier_with_linked_fan_speed_number(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a humidifier with a linked fan speed number with three levels."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "2", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.properties[PROP_MIN_STEP] == pytest.approx(100 / 3)
    assert acc.char_rotation_speed.value == pytest.approx(200 / 3)

    hass.states.async_set(FAN_SPEED_NUMBER, "3", {"min": 1, "max": 3, "step": 1})
    await hass.async_block_till_done()
    assert acc.char_rotation_speed.value == 100

    hass.states.async_set(FAN_SPEED_NUMBER, STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    assert acc.char_rotation_speed.value == 100


@pytest.mark.parametrize(
    ("number_attributes", "percentage", "expected_value"),
    [
        pytest.param({"min": 1, "max": 3, "step": 1}, 100 / 3, 1, id="level_1"),
        pytest.param({"min": 1, "max": 3, "step": 1}, 200 / 3, 2, id="level_2"),
        pytest.param({"min": 1, "max": 3, "step": 1}, 100, 3, id="level_3"),
        pytest.param({"min": 1, "max": 3, "step": 1}, 50, 2, id="between_levels"),
        pytest.param({"min": 0, "max": 100, "step": 1}, 50, 50, id="percentage"),
        pytest.param({"min": 1, "max": 3, "step": 1}, 67, 2, id="rounded_level_2"),
        pytest.param({"min": 1, "max": 3, "step": 1}, 33, 1, id="rounded_level_1"),
        pytest.param({"min": 0, "max": 100, "step": 1}, 1, 1, id="percentage_low"),
        pytest.param({"min": 0, "max": 100, "step": 1}, 5, 5, id="percentage_5"),
        pytest.param({"min": 0, "max": 100, "step": 1}, 0.2, 1, id="never_zero"),
        pytest.param({"min": 0, "max": 3, "step": 1}, 100 / 3, 1, id="zero_based"),
        pytest.param(
            {"min": 1, "max": 255, "step": 1}, 100 / 255, 1, id="many_levels_lowest"
        ),
        pytest.param({"min": 10, "max": 50, "step": 10}, 60, 30, id="step"),
        pytest.param(
            {"min": 0, "max": 11, "step": 3}, 100, 9, id="max_not_reachable_by_step"
        ),
        pytest.param({"min": 0.1, "max": 0.3, "step": 0.1}, 100, 0.3, id="float_step"),
        pytest.param({"min": 5, "max": 5, "step": 1}, 100, 5, id="single_level"),
    ],
)
@pytest.mark.parametrize(
    "fan_speed_entity_id",
    ["input_number.humidifier_fan_speed", "number.humidifier_fan_speed"],
)
async def test_humidifier_set_linked_fan_speed_number(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    number_attributes: dict[str, float],
    percentage: float,
    expected_value: float,
    fan_speed_entity_id: str,
) -> None:
    """Test setting the linked fan speed number from HomeKit."""
    entity_id = "humidifier.test"

    hass.states.async_set(
        fan_speed_entity_id, str(number_attributes["min"]), number_attributes
    )
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: fan_speed_entity_id},
    )
    hk_driver.add_accessory(acc)
    call_set_value = async_mock_service(
        hass, fan_speed_entity_id.split(".", maxsplit=1)[0], "set_value"
    )

    _set_from_homekit(hk_driver, acc, "RotationSpeed", percentage)
    await hass.async_block_till_done()

    assert len(call_set_value) == 1
    assert call_set_value[0].data[TargetKey.ENTITY_ID] == fan_speed_entity_id
    assert call_set_value[0].data["value"] == expected_value


async def test_humidifier_set_linked_fan_speed_number_zero(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test turning off from HomeKit keeps the linked number and shown speed."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "2", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)
    call_set_value = async_mock_service(
        hass, "input_number", InputNumberService.SET_VALUE
    )

    call_turn_off = async_mock_service(
        hass, HUMIDIFIER_DOMAIN, HumidifierService.TURN_OFF
    )
    serv = acc.get_service("HumidifierDehumidifier")
    hk_driver.set_characteristics(
        {
            HAP_REPR_CHARS: [
                {
                    HAP_REPR_AID: acc.aid,
                    HAP_REPR_IID: serv.get_characteristic(char_name).to_HAP()[
                        HAP_REPR_IID
                    ],
                    HAP_REPR_VALUE: 0,
                }
                for char_name in ("Active", "RotationSpeed")
            ]
        },
        "mock_addr",
    )
    await hass.async_block_till_done()

    assert call_set_value == []
    assert len(call_turn_off) == 1
    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.value == pytest.approx(200 / 3)


async def test_humidifier_with_missing_linked_entities(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a humidifier whose linked switch and fan speed entities are missing."""
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {
            CONF_LINKED_CHILD_LOCK_SWITCH: "switch.humidifier_child_lock",
            CONF_LINKED_SWING_MODE_SWITCH: "switch.humidifier_swing",
            CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER,
        },
    )
    hk_driver.add_accessory(acc)
    call_set_value = async_mock_service(
        hass, "input_number", InputNumberService.SET_VALUE
    )

    acc.run()
    await hass.async_block_till_done()

    assert acc.char_linked_switches["LockPhysicalControls"].value == 0
    assert acc.char_linked_switches["SwingMode"].value == 0
    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.value == 0

    _set_from_homekit(hk_driver, acc, "RotationSpeed", 50)
    await hass.async_block_till_done()
    assert call_set_value == []


async def test_humidifier_without_linked_entities(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test the optional characteristics are not exposed without linked entities."""
    entity_id = "humidifier.test"

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, None
    )
    hk_driver.add_accessory(acc)

    serv = acc.get_service("HumidifierDehumidifier")
    assert {char.display_name for char in serv.characteristics}.isdisjoint(
        {"LockPhysicalControls", "SwingMode", "RotationSpeed", "WaterLevel"}
    )


@pytest.mark.parametrize(
    ("config", "domain", "service", "char_name", "value", "expected"),
    [
        pytest.param(
            {CONF_LINKED_CHILD_LOCK_SWITCH: "switch.humidifier_child_lock"},
            "switch",
            SwitchService.TURN_ON,
            "LockPhysicalControls",
            1,
            0,
            id="child_lock",
        ),
        pytest.param(
            {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
            "input_number",
            InputNumberService.SET_VALUE,
            "RotationSpeed",
            100,
            pytest.approx(100 / 3),
            id="fan_speed",
        ),
    ],
)
async def test_humidifier_linked_entity_service_failure_resyncs(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    config: dict[str, str],
    domain: str,
    service: str,
    char_name: str,
    value: float,
    expected: float,
) -> None:
    """Test a failed service call on a linked entity resyncs HomeKit."""
    entity_id = "humidifier.test"

    hass.states.async_set("switch.humidifier_child_lock", STATE_OFF)
    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass, hk_driver, "HumidifierDehumidifier", entity_id, 1, config
    )
    hk_driver.add_accessory(acc)

    async def _fail(call: ServiceCall) -> None:
        raise HomeAssistantError("device offline")

    hass.services.async_register(domain, service, _fail)

    _set_from_homekit(hk_driver, acc, char_name, value)
    await hass.async_block_till_done()

    char = acc.get_service("HumidifierDehumidifier").get_characteristic(char_name)
    assert char.value == expected


async def test_humidifier_linked_fan_speed_range_change_reloads(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a change of the linked number range reloads the accessory."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    acc.run()
    await hass.async_block_till_done()

    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(FAN_SPEED_NUMBER, "2", {"min": 1, "max": 3, "step": 1})
        await hass.async_block_till_done()
        assert not mock_reload.called

        # Same number of levels, so minStep does not change
        hass.states.async_set(FAN_SPEED_NUMBER, "3", {"min": 2, "max": 4, "step": 1})
        await hass.async_block_till_done()
        assert not mock_reload.called

        hass.states.async_set(FAN_SPEED_NUMBER, "2", {"min": 1, "max": 5, "step": 1})
        await hass.async_block_till_done()
        assert mock_reload.called


@pytest.mark.parametrize(
    ("number_attributes", "number_state", "expected", "min_step"),
    [
        pytest.param(
            {"min": 1, "max": 80, "step": 1}, "3", 3.75, 100 / 80, id="80_levels"
        ),
        pytest.param(
            {"min": 1, "max": 255, "step": 1},
            "1",
            100 / 255,
            100 / 255,
            id="255_levels_lowest",
        ),
        pytest.param({"min": 0, "max": 100, "step": 1}, "50", 50, 1, id="0_100"),
        pytest.param({"min": 0, "max": 3, "step": 1}, "0", 0, 100 / 3, id="0_3_off"),
    ],
)
async def test_humidifier_linked_fan_speed_number_percentage(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    number_attributes: dict[str, float],
    number_state: str,
    expected: float,
    min_step: float,
) -> None:
    """Test the shown speed matches the level exactly, also with many levels."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, number_state, number_attributes)
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.properties[PROP_MIN_STEP] == pytest.approx(min_step)
    assert acc.char_rotation_speed.value == pytest.approx(expected)


async def test_humidifier_set_low_fan_speed_shows_level(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a low speed that pyhap snaps to 0 still shows the chosen level."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)
    call_set_value = async_mock_service(
        hass, "input_number", InputNumberService.SET_VALUE
    )

    _set_from_homekit(hk_driver, acc, "RotationSpeed", 10)
    await hass.async_block_till_done()

    assert call_set_value[0].data[InputNumberServiceArgument.VALUE] == 1
    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.value == pytest.approx(100 / 3)


async def test_humidifier_turn_on_before_fan_speed(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test the humidifier is turned on before the linked fan speed is set."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)
    calls: list[str] = []

    async def _record(call: ServiceCall) -> None:
        calls.append(f"{call.domain}.{call.service}")

    hass.services.async_register(HUMIDIFIER_DOMAIN, HumidifierService.TURN_ON, _record)
    hass.services.async_register("input_number", InputNumberService.SET_VALUE, _record)

    _set_many_from_homekit(hk_driver, acc, {"RotationSpeed": 100, "Active": 1})
    await hass.async_block_till_done()

    assert calls == ["humidifier.turn_on", "input_number.set_value"]


async def test_humidifier_waits_for_turn_on_before_setting_fan_speed(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test the linked speed is set after turn_on completes."""
    entity_id = "humidifier.test"
    turn_on_started = asyncio.Event()
    release_turn_on = asyncio.Event()

    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    async def _turn_on(call: ServiceCall) -> None:
        turn_on_started.set()
        await release_turn_on.wait()

    hass.services.async_register(HUMIDIFIER_DOMAIN, HumidifierService.TURN_ON, _turn_on)
    call_set_value = async_mock_service(
        hass, "input_number", InputNumberService.SET_VALUE
    )

    try:
        _set_many_from_homekit(hk_driver, acc, {"Active": 1, "RotationSpeed": 100})
        await turn_on_started.wait()
        assert call_set_value == []
    finally:
        release_turn_on.set()

    await hass.async_block_till_done()
    assert len(call_set_value) == 1
    assert call_set_value[0].data[TargetKey.ENTITY_ID] == FAN_SPEED_NUMBER
    assert call_set_value[0].data[InputNumberServiceArgument.VALUE] == 3


async def test_humidifier_turn_on_failure_does_not_set_fan_speed(
    hass: HomeAssistant, hk_driver: AccessoryDriver
) -> None:
    """Test a failed turn_on restores the linked speed without setting it."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, "1", {"min": 1, "max": 3, "step": 1})
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    async def _fail(call: ServiceCall) -> None:
        raise HomeAssistantError("device offline")

    hass.services.async_register(HUMIDIFIER_DOMAIN, HumidifierService.TURN_ON, _fail)
    call_set_value = async_mock_service(
        hass, "input_number", InputNumberService.SET_VALUE
    )

    _set_many_from_homekit(hk_driver, acc, {"Active": 1, "RotationSpeed": 100})
    await hass.async_block_till_done()

    assert call_set_value == []
    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.value == pytest.approx(100 / 3)


@pytest.mark.parametrize(
    ("number_state", "number_attributes"),
    [
        pytest.param("nan", {"min": 1, "max": 3, "step": 1}, id="nan_state"),
        pytest.param("inf", {"min": 1, "max": 3, "step": 1}, id="inf_state"),
        pytest.param("1", {"min": math.nan, "max": 3, "step": 1}, id="nan_min"),
        pytest.param("1", {"min": 1, "max": math.inf, "step": 1}, id="inf_max"),
        pytest.param(
            "1", {"min": -1e308, "max": 1e308, "step": 1}, id="overflowing_range"
        ),
    ],
)
async def test_humidifier_linked_fan_speed_non_finite(
    hass: HomeAssistant,
    hk_driver: AccessoryDriver,
    number_state: str,
    number_attributes: dict[str, float],
) -> None:
    """Test non-finite number values are ignored."""
    entity_id = "humidifier.test"

    hass.states.async_set(FAN_SPEED_NUMBER, number_state, number_attributes)
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    acc = HumidifierDehumidifier(
        hass,
        hk_driver,
        "HumidifierDehumidifier",
        entity_id,
        1,
        {CONF_LINKED_FAN_SPEED_NUMBER: FAN_SPEED_NUMBER},
    )
    hk_driver.add_accessory(acc)

    assert acc.char_rotation_speed is not None
    assert acc.char_rotation_speed.value == 0
