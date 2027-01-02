"""Test the Z-Wave JS sensor platform."""

from collections import Counter
import copy
from datetime import timedelta
import re
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from zwave_js_server.const.command_class.meter import (
    CoolingScale,
    ElectricScale,
    GasScale,
    HeatingScale,
    MeterType,
    WaterScale,
)
from zwave_js_server.const.command_class.multilevel_sensor import MultilevelSensorType
from zwave_js_server.event import Event
from zwave_js_server.exceptions import FailedZWaveCommand
from zwave_js_server.model.node import Node
from zwave_js_server.model.value import Value

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityCapabilityAttribute,
    SensorStateClass,
    async_update_suggested_units,
)
from homeassistant.components.zwave_js.const import (
    ATTR_METER_TYPE,
    ATTR_METER_TYPE_NAME,
    ATTR_VALUE,
    DOMAIN,
    ZWaveJSService,
    ZWaveJSServiceArgument,
)
from homeassistant.components.zwave_js.helpers import (
    get_device_id,
    get_valueless_base_unique_id,
)
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    LIGHT_LUX,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UV_INDEX,
    CommonServiceArgument,
    EntityCategory,
    EntityStateAttribute,
    Platform,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
)
from homeassistant.core import (
    Event as HassEvent,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from .common import (
    AIR_TEMPERATURE_SENSOR,
    BATTERY_SENSOR,
    CURRENT_SENSOR,
    ENERGY_SENSOR,
    HUMIDITY_SENSOR,
    POWER_SENSOR,
    VOLTAGE_SENSOR,
)


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.SENSOR]


async def test_battery_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test numeric battery sensors."""
    entity_id = "sensor.keypad_v2_battery_level"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "100.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.BATTERY
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC

    disabled_sensor_battery_entities = (
        "sensor.keypad_v2_chargingstatus",
        "sensor.keypad_v2_maximum_capacity",
        "sensor.keypad_v2_rechargeorreplace",
        "sensor.keypad_v2_temperature",
    )

    for entity_id in disabled_sensor_battery_entities:
        state = hass.states.get(entity_id)
        assert state is None  # disabled by default

        entity_entry = entity_registry.async_get(entity_id)

        assert entity_entry
        assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
        assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

        entity_registry.async_update_entity(entity_id, disabled_by=None)

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    entity_id = "sensor.keypad_v2_chargingstatus"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Maintaining"
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes

    # a value the metadata has no state for is unknown, not an error
    ring_keypad.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": ring_keypad.node_id,
                "args": {
                    "commandClassName": "Battery",
                    "commandClass": 128,
                    "endpoint": 0,
                    "property": "chargingStatus",
                    "newValue": 7,
                    "prevValue": 2,
                    "propertyName": "chargingStatus",
                },
            },
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get("sensor.keypad_v2_chargingstatus")
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_VALUE] == 7

    entity_id = "sensor.keypad_v2_maximum_capacity"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    entity_id = "sensor.keypad_v2_rechargeorreplace"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "No"
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes

    entity_id = "sensor.keypad_v2_temperature"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )


@pytest.mark.parametrize(
    ("value_property", "entity_id"),
    [
        ("level", "sensor.keypad_v2_battery_level"),
        ("maximumCapacity", "sensor.keypad_v2_maximum_capacity"),
        ("temperature", "sensor.keypad_v2_temperature"),
        ("chargingStatus", "sensor.keypad_v2_chargingstatus"),
        ("rechargeOrReplace", "sensor.keypad_v2_rechargeorreplace"),
        ("backup", None),
        ("disconnected", None),
        ("isLow", None),
        ("lowFluid", None),
        ("overheating", None),
        ("rechargeable", None),
    ],
)
async def test_battery_sensor_discovery(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
    value_property: str,
    entity_id: str | None,
) -> None:
    """Test which Battery CC values get a sensor entity."""
    unique_id = (
        f"{client.driver.controller.home_id}.{ring_keypad.node_id}-128-0-"
        f"{value_property}"
    )
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )


def _battery_value_updated_event(
    node: Node, value_property: str, new_value: float | None
) -> Event:
    """Return a value updated event for a Battery CC value."""
    return Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Battery",
                "commandClass": 128,
                "endpoint": 0,
                "property": value_property,
                "newValue": new_value,
                "prevValue": None,
                "propertyName": value_property,
            },
        },
    )


def _battery_metadata_updated_event(
    node: Node, value_property: str, states: dict[str, str]
) -> Event:
    """Return a metadata updated event for a Battery CC value."""
    metadata: dict[str, Any] = {
        "type": "number",
        "readable": True,
        "writeable": False,
        "label": value_property,
        "min": 0,
        "max": 255,
        "states": states,
        "stateful": True,
        "secret": False,
    }
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Battery",
                "commandClass": 128,
                "endpoint": 0,
                "property": value_property,
                "propertyName": value_property,
                "metadata": metadata,
            },
        },
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    ("value_property", "entity_id", "new_value", "expected_state"),
    [
        ("maximumCapacity", "sensor.keypad_v2_maximum_capacity", 80, "80.0"),
        ("temperature", "sensor.keypad_v2_temperature", 21.5, "21.5"),
    ],
)
async def test_battery_sensor_state_update(
    hass: HomeAssistant,
    ring_keypad: Node,
    integration: MockConfigEntry,
    value_property: str,
    entity_id: str,
    new_value: float,
    expected_state: str,
) -> None:
    """Test Battery CC maximum capacity and temperature sensor state updates."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN

    ring_keypad.receive_event(
        _battery_value_updated_event(ring_keypad, value_property, new_value)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize(
    (
        "value_property",
        "entity_id",
        "initial_state",
        "new_value",
        "expected_state",
        "expected_value_attribute",
    ),
    [
        (
            "chargingStatus",
            "sensor.keypad_v2_chargingstatus",
            "Maintaining",
            1,
            "Charging",
            1,
        ),
        (
            "rechargeOrReplace",
            "sensor.keypad_v2_rechargeorreplace",
            "No",
            2,
            "Now",
            2,
        ),
        (
            "chargingStatus",
            "sensor.keypad_v2_chargingstatus",
            "Maintaining",
            None,
            STATE_UNKNOWN,
            None,
        ),
    ],
)
async def test_battery_list_sensor_state_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
    value_property: str,
    entity_id: str,
    initial_state: str,
    new_value: int | None,
    expected_state: str,
    expected_value_attribute: int | None,
) -> None:
    """Test Battery CC charging status and recharge or replace sensors."""
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entity_entry.original_device_class is SensorDeviceClass.ENUM
    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    ring_keypad.receive_event(
        _battery_value_updated_event(ring_keypad, value_property, new_value)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get(ATTR_VALUE) == expected_value_attribute


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_list_sensor_metadata_states_change(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a change of metadata states rediscovers the list sensor."""
    entity_id = "sensor.keypad_v2_chargingstatus"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "Discharging",
        "Charging",
        "Maintaining",
    ]

    states = {"0": "Discharging", "1": "Charging", "2": "Maintaining", "3": "Full"}
    ring_keypad.receive_event(
        _battery_metadata_updated_event(ring_keypad, "chargingStatus", states)
    )
    await hass.async_block_till_done()
    ring_keypad.receive_event(
        _battery_value_updated_event(ring_keypad, "chargingStatus", 3)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Full"
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "Discharging",
        "Charging",
        "Maintaining",
        "Full",
    ]
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id
    assert new_entity_entry.unique_id == entity_entry.unique_id
    assert new_entity_entry.capabilities == {
        SensorEntityCapabilityAttribute.OPTIONS: [
            "Discharging",
            "Charging",
            "Maintaining",
            "Full",
        ]
    }


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_list_sensor_state_not_in_options(
    hass: HomeAssistant,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a state the entity has no option for yet is unknown.

    This covers a value update that arrives after the metadata states changed
    but before the entity is rediscovered with the new options.
    """
    entity_id = "sensor.keypad_v2_chargingstatus"
    value = ring_keypad.values[f"{ring_keypad.node_id}-128-0-chargingStatus"]
    # The metadata states change without a metadata updated event,
    # so the entity keeps its old options.
    value.metadata.data["states"] = {**value.metadata.states, "3": "Full"}

    ring_keypad.receive_event(
        _battery_value_updated_event(ring_keypad, "chargingStatus", 3)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_VALUE] == 3


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_list_sensor_without_metadata_states(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a battery list sensor stays an enum sensor without metadata states."""
    entity_id = "sensor.keypad_v2_chargingstatus"
    ring_keypad.receive_event(
        _battery_metadata_updated_event(ring_keypad, "chargingStatus", {})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes
    assert state.attributes[ATTR_VALUE] == 2
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_battery_list_sensor_metadata_states_added(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a battery list sensor without metadata states picks up added states."""
    entity_id = "sensor.keypad_v2_chargingstatus"
    ring_keypad.receive_event(
        _battery_metadata_updated_event(ring_keypad, "chargingStatus", {})
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN

    states = {"0": "Discharging", "1": "Charging", "2": "Maintaining"}
    ring_keypad.receive_event(
        _battery_metadata_updated_event(ring_keypad, "chargingStatus", states)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Maintaining"
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "Discharging",
        "Charging",
        "Maintaining",
    ]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities == {
        SensorEntityCapabilityAttribute.OPTIONS: [
            "Discharging",
            "Charging",
            "Maintaining",
        ]
    }


async def test_numeric_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    multisensor_6,
    express_controls_ezmultipli,
    integration,
) -> None:
    """Test the numeric sensor."""
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)

    assert state
    assert state.state == "9.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get(BATTERY_SENSOR)

    assert state
    assert state.state == "100.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.BATTERY
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    entity_entry = entity_registry.async_get(BATTERY_SENSOR)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC

    state = hass.states.get(HUMIDITY_SENSOR)

    assert state
    assert state.state == "65.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.HUMIDITY
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.multisensor_6_ultraviolet")

    assert state
    assert state.state == "0.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UV_INDEX
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.multisensor_6_illuminance")

    assert state
    assert state.state == "0.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == LIGHT_LUX
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.ILLUMINANCE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    state = hass.states.get("sensor.basement_hsm200_illuminance")

    assert state
    assert state.state == "61.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == PERCENTAGE
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": express_controls_ezmultipli.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Illuminance",
                "propertyName": "Illuminance",
                "newValue": None,
                "prevValue": 61,
            },
        },
    )

    express_controls_ezmultipli.receive_event(event)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.basement_hsm200_illuminance")
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    (
        "sensor_type",
        "scale",
        "metadata_unit",
        "label",
        "entity_id",
        "device_class",
        "expected_state",
        "expected_unit",
    ),
    [
        pytest.param(
            MultilevelSensorType.CARBON_MONOXIDE_LEVEL,
            1,
            "ppm",
            "Carbon monoxide (CO) level",
            "sensor.multisensor_6_carbon_monoxide_co_level",
            SensorDeviceClass.CO,
            "12.5",
            UnitOfRatio.PARTS_PER_MILLION,
            id="co_ppm",
        ),
        pytest.param(
            MultilevelSensorType.CARBON_DIOXIDE_LEVEL,
            0,
            "ppm",
            "Carbon dioxide (CO₂) level",
            "sensor.multisensor_6_carbon_dioxide_co2_level",
            SensorDeviceClass.CO2,
            "12.5",
            UnitOfRatio.PARTS_PER_MILLION,
            id="co2_ppm",
        ),
        pytest.param(
            MultilevelSensorType.WATER_PRESSURE,
            0,
            "kPa",
            "Water pressure",
            "sensor.multisensor_6_water_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.KPA,
            id="water_pressure_kpa",
        ),
        pytest.param(
            MultilevelSensorType.SUCTION_PRESSURE,
            0,
            "kPa",
            "Suction pressure",
            "sensor.multisensor_6_suction_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.KPA,
            id="suction_pressure_kpa",
        ),
        pytest.param(
            MultilevelSensorType.DISCHARGE_PRESSURE,
            0,
            "kPa",
            "Discharge pressure",
            "sensor.multisensor_6_discharge_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.KPA,
            id="discharge_pressure_kpa",
        ),
        pytest.param(
            MultilevelSensorType.BAROMETRIC_PRESSURE,
            0,
            "kPa",
            "Barometric pressure",
            "sensor.multisensor_6_barometric_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.KPA,
            id="barometric_pressure_kpa",
        ),
        pytest.param(
            MultilevelSensorType.ATMOSPHERIC_PRESSURE,
            0,
            "kPa",
            "Atmospheric pressure",
            "sensor.multisensor_6_atmospheric_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.KPA,
            id="atmospheric_pressure_kpa",
        ),
        pytest.param(
            MultilevelSensorType.SUCTION_PRESSURE,
            1,
            "psi",
            "Suction pressure",
            "sensor.multisensor_6_suction_pressure",
            SensorDeviceClass.PRESSURE,
            "86.1844625",
            UnitOfPressure.KPA,
            id="suction_pressure_psi",
        ),
        pytest.param(
            MultilevelSensorType.DISCHARGE_PRESSURE,
            1,
            "psi",
            "Discharge pressure",
            "sensor.multisensor_6_discharge_pressure",
            SensorDeviceClass.PRESSURE,
            "86.1844625",
            UnitOfPressure.KPA,
            id="discharge_pressure_psi",
        ),
        pytest.param(
            MultilevelSensorType.BAROMETRIC_PRESSURE,
            1,
            "inHg",
            "Barometric pressure",
            "sensor.multisensor_6_barometric_pressure",
            SensorDeviceClass.PRESSURE,
            "423.298580042625",
            UnitOfPressure.HPA,
            id="barometric_pressure_inhg",
        ),
        pytest.param(
            MultilevelSensorType.ATMOSPHERIC_PRESSURE,
            1,
            "inHg",
            "Atmospheric pressure",
            "sensor.multisensor_6_atmospheric_pressure",
            SensorDeviceClass.PRESSURE,
            "423.298580042625",
            UnitOfPressure.HPA,
            id="atmospheric_pressure_inhg",
        ),
        pytest.param(
            MultilevelSensorType.BLOOD_PRESSURE,
            0,
            "mmHg",
            "Blood pressure",
            "sensor.multisensor_6_blood_pressure",
            SensorDeviceClass.PRESSURE,
            "12.5",
            UnitOfPressure.MMHG,
            id="blood_pressure_mmhg",
        ),
        pytest.param(
            MultilevelSensorType.CURRENT,
            0,
            "A",
            "Current",
            "sensor.multisensor_6_current",
            SensorDeviceClass.CURRENT,
            "12.5",
            UnitOfElectricCurrent.AMPERE,
            id="current_ampere",
        ),
        pytest.param(
            MultilevelSensorType.VOLTAGE,
            0,
            "V",
            "Voltage",
            "sensor.multisensor_6_voltage",
            SensorDeviceClass.VOLTAGE,
            "12.5",
            UnitOfElectricPotential.VOLT,
            id="voltage_volt",
        ),
        pytest.param(
            MultilevelSensorType.VOLTAGE,
            1,
            "mV",
            "Voltage",
            "sensor.multisensor_6_voltage",
            SensorDeviceClass.VOLTAGE,
            "12.5",
            UnitOfElectricPotential.MILLIVOLT,
            id="voltage_millivolt",
        ),
        pytest.param(
            MultilevelSensorType.WATER_OXIDATION_REDUCTION_POTENTIAL,
            0,
            "mV",
            "Water oxidation reduction potential",
            "sensor.multisensor_6_water_oxidation_reduction_potential",
            SensorDeviceClass.VOLTAGE,
            "12.5",
            UnitOfElectricPotential.MILLIVOLT,
            id="water_oxidation_reduction_potential_millivolt",
        ),
        pytest.param(
            MultilevelSensorType.POWER,
            0,
            "W",
            "Power",
            "sensor.multisensor_6_power",
            SensorDeviceClass.POWER,
            "12.5",
            UnitOfPower.WATT,
            id="power_watt",
        ),
        pytest.param(
            MultilevelSensorType.TARGET_TEMPERATURE,
            0,
            "°C",
            "Target temperature",
            "sensor.multisensor_6_target_temperature",
            SensorDeviceClass.TEMPERATURE,
            "12.5",
            UnitOfTemperature.CELSIUS,
            id="target_temperature_celsius",
        ),
        pytest.param(
            MultilevelSensorType.TARGET_TEMPERATURE,
            1,
            "°F",
            "Target temperature",
            "sensor.multisensor_6_target_temperature",
            SensorDeviceClass.TEMPERATURE,
            "-10.8333333333333",
            UnitOfTemperature.CELSIUS,
            id="target_temperature_fahrenheit",
        ),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_multilevel_sensor_with_device_class(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
    sensor_type: MultilevelSensorType,
    scale: int,
    metadata_unit: str,
    label: str,
    entity_id: str,
    device_class: SensorDeviceClass,
    expected_state: str,
    expected_unit: str,
) -> None:
    """Test multilevel sensors with a device class."""
    node_state = copy.deepcopy(multisensor_6_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 49 and value["property"] == "Air temperature"
    )
    value["metadata"]["label"] = label
    value["metadata"]["ccSpecific"] = {"sensorType": sensor_type, "scale": scale}
    value["metadata"]["unit"] = metadata_unit
    value["value"] = 12.5

    event = Event(
        "node added",
        {
            "source": "controller",
            "event": "node added",
            "node": node_state,
            "result": {},
        },
    )
    client.driver.controller.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    # The psi, inHg and °F cases are converted to the metric unit system.
    assert state.state == expected_state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == expected_unit
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == device_class
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


@pytest.mark.usefixtures("integration")
async def test_multilevel_sensor_signal_strength(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test a multilevel signal strength sensor with the dBm scale."""
    entity_id = "sensor.multisensor_6_rf_signal_strength"
    node_state = copy.deepcopy(multisensor_6_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 49 and value["property"] == "Air temperature"
    )
    value["metadata"]["label"] = "RF signal strength"
    value["metadata"]["ccSpecific"] = {
        "sensorType": MultilevelSensorType.RF_SIGNAL_STRENGTH,
        "scale": 1,
    }
    value["metadata"]["unit"] = "dBm"
    value["value"] = -70

    event = Event(
        "node added",
        {
            "source": "controller",
            "event": "node added",
            "node": node_state,
            "result": {},
        },
    )
    client.driver.controller.receive_event(event)
    await hass.async_block_till_done()
    node = client.driver.controller.nodes[node_state["nodeId"]]

    assert hass.states.get(entity_id) is None  # disabled by default
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.unique_id == (
        f"{client.driver.controller.home_id}.{node.node_id}-49-0-Air temperature"
    )
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.device_id
    value_unique_id_prefix = f"{client.driver.controller.home_id}.{node.node_id}-"
    value_sensor_entries = [
        entry
        for entry in er.async_entries_for_device(
            entity_registry, entity_entry.device_id, include_disabled_entities=True
        )
        if entry.domain == Platform.SENSOR
        and entry.unique_id.startswith(value_unique_id_prefix)
    ]
    assert len(value_sensor_entries) == 8

    entity_registry.async_update_entity(entity_id, disabled_by=None)
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "-70.0"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == (
        SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.SIGNAL_STRENGTH
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )

    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Air temperature",
                "newValue": -60,
                "prevValue": -70,
                "propertyName": "Air temperature",
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "-60.0"


@pytest.mark.parametrize(
    (
        "property_",
        "entity_id",
        "sensor_type",
        "old_scale",
        "old_unit",
        "old_state_class",
        "new_scale",
        "new_metadata_unit",
        "expected_unit",
        "expected_device_class",
        "expected_state",
    ),
    [
        pytest.param(
            "Humidity",
            HUMIDITY_SENSOR,
            MultilevelSensorType.HUMIDITY,
            1,
            "g/m³",
            SensorStateClass.MEASUREMENT,
            0,
            "%",
            PERCENTAGE,
            SensorDeviceClass.HUMIDITY,
            "50.0",
            id="humidity",
        ),
        pytest.param(
            "Illuminance",
            "sensor.multisensor_6_illuminance",
            MultilevelSensorType.ILLUMINANCE,
            0,
            "%",
            SensorStateClass.MEASUREMENT,
            1,
            "Lux",
            LIGHT_LUX,
            SensorDeviceClass.ILLUMINANCE,
            "50.0",
            id="illuminance",
        ),
        pytest.param(
            "Ultraviolet",
            "sensor.multisensor_6_ultraviolet",
            MultilevelSensorType.ULTRAVIOLET,
            255,
            None,
            None,
            0,
            None,
            UV_INDEX,
            None,
            "50.0",
            id="invalid_scale_to_uv_index",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.CARBON_MONOXIDE_LEVEL,
            0,
            "mol/m³",
            SensorStateClass.MEASUREMENT,
            1,
            "ppm",
            UnitOfRatio.PARTS_PER_MILLION,
            SensorDeviceClass.CO,
            "50.0",
            id="co_mol_to_ppm",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.BLOOD_PRESSURE,
            1,
            "mmHg",
            None,
            0,
            "mmHg",
            UnitOfPressure.MMHG,
            SensorDeviceClass.PRESSURE,
            "50.0",
            id="blood_pressure_diastolic_to_systolic",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.CURRENT,
            1,
            "mA",
            None,
            0,
            "A",
            UnitOfElectricCurrent.AMPERE,
            SensorDeviceClass.CURRENT,
            "50.0",
            id="current_milliampere_to_ampere",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.POWER,
            1,
            "BTU/h",
            None,
            0,
            "W",
            UnitOfPower.WATT,
            SensorDeviceClass.POWER,
            "50.0",
            id="power_btu_per_hour_to_watt",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.RF_SIGNAL_STRENGTH,
            0,
            "%",
            SensorStateClass.MEASUREMENT,
            1,
            "dBm",
            SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
            SensorDeviceClass.SIGNAL_STRENGTH,
            "50.0",
            id="signal_strength_rssi_to_dbm",
        ),
        pytest.param(
            "Air temperature",
            AIR_TEMPERATURE_SENSOR,
            MultilevelSensorType.TARGET_TEMPERATURE,
            255,
            None,
            None,
            0,
            "°C",
            UnitOfTemperature.CELSIUS,
            SensorDeviceClass.TEMPERATURE,
            "50.0",
            id="target_temperature_invalid_scale_to_celsius",
        ),
    ],
)
@pytest.mark.usefixtures("integration", "entity_registry_enabled_by_default")
async def test_fallback_multilevel_sensor_scale_change(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
    property_: str,
    entity_id: str,
    sensor_type: MultilevelSensorType,
    old_scale: int,
    old_unit: str | None,
    old_state_class: SensorStateClass | None,
    new_scale: int,
    new_metadata_unit: str | None,
    expected_unit: str,
    expected_device_class: SensorDeviceClass | None,
    expected_state: str,
) -> None:
    """Test a fallback multilevel sensor that changes to a specific scale."""
    node_state = copy.deepcopy(multisensor_6_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 49 and value["property"] == property_
    )
    value["metadata"]["ccSpecific"] = {"sensorType": sensor_type, "scale": old_scale}
    value["metadata"]["unit"] = old_unit

    event = Event(
        "node added",
        {
            "source": "controller",
            "event": "node added",
            "node": node_state,
            "result": {},
        },
    )
    client.driver.controller.receive_event(event)
    await hass.async_block_till_done()
    node = client.driver.controller.nodes[node_state["nodeId"]]

    state = hass.states.get(entity_id)
    assert state
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == old_state_class
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == old_unit
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry

    event = Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": property_,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": property_,
                    "ccSpecific": {"sensorType": sensor_type, "scale": new_scale},
                    "unit": new_metadata_unit,
                },
                "propertyName": property_,
                "nodeId": node.node_id,
            },
        },
    )
    node.receive_event(event)
    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": property_,
                "newValue": 50,
                "prevValue": value["value"],
                "propertyName": property_,
            },
        },
    )
    node.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == expected_unit
    # The entity is rediscovered by the schema of the new scale.
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == expected_device_class
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id


async def test_invalid_multilevel_sensor_scale(
    hass: HomeAssistant, client, multisensor_6_state, integration
) -> None:
    """Test a multilevel sensor with an invalid scale."""
    node_state = copy.deepcopy(multisensor_6_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 49 and value["property"] == "Air temperature"
    )
    value["metadata"]["ccSpecific"]["scale"] = -1
    value["metadata"]["unit"] = None

    event = Event(
        "node added",
        {
            "source": "controller",
            "event": "node added",
            "node": node_state,
            "result": {},
        },
    )
    client.driver.controller.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(AIR_TEMPERATURE_SENSOR)

    assert state
    assert state.state == "9.0"
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes


async def test_energy_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hank_binary_switch,
    integration,
) -> None:
    """Test power and energy sensors."""
    state = hass.states.get(POWER_SENSOR)

    assert state
    assert state.state == "0.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.POWER
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.MEASUREMENT
    )

    state = hass.states.get(ENERGY_SENSOR)

    assert state
    assert state.state == "0.164"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfEnergy.KILO_WATT_HOUR
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENERGY
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        is SensorStateClass.TOTAL_INCREASING
    )

    state = hass.states.get(VOLTAGE_SENSOR)

    assert state
    assert state.state == "122.963"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfElectricPotential.VOLT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.VOLTAGE
    )

    entity_entry = entity_registry.async_get(VOLTAGE_SENSOR)

    assert entity_entry is not None
    sensor_options = entity_entry.options.get("sensor")
    assert sensor_options is not None
    assert sensor_options["suggested_display_precision"] == 0

    state = hass.states.get(CURRENT_SENSOR)

    assert state
    assert state.state == "0.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfElectricCurrent.AMPERE
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.CURRENT
    )


async def test_basic_cc_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    basic_cc_sensor: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Basic CC sensor gets discovered correctly."""
    entity_id = "sensor.foo_basic"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "255.0"
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "foo Basic"
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None

    basic_cc_sensor.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": basic_cc_sensor.node_id,
                "args": {
                    "commandClassName": "Basic",
                    "commandClass": 32,
                    "endpoint": 0,
                    "property": "currentValue",
                    "newValue": 0,
                    "prevValue": 255,
                    "propertyName": "currentValue",
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.0"


@pytest.mark.parametrize(
    ("unique_id_suffix", "entity_id"),
    [
        pytest.param("43-135-0-Test-Sensor", None, id="indicator_read_only_number"),
        pytest.param("4-135-0-0-1", None, id="indicator_writeable_number"),
        pytest.param(
            "52-32-0-currentValue", "sensor.foo_basic", id="basic_without_target"
        ),
    ],
)
@pytest.mark.usefixtures(
    "indicator_test", "ring_keypad", "basic_cc_sensor", "integration"
)
async def test_indicator_basic_sensor_discovery(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    unique_id_suffix: str,
    entity_id: str | None,
) -> None:
    """Test which Indicator and Basic CC values get a sensor."""
    unique_id = f"{client.driver.controller.home_id}.{unique_id_suffix}"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )


@pytest.mark.usefixtures("multisensor_6", "integration")
async def test_basic_with_target_value_no_sensor(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a Basic CC value with a target value gets no sensor."""
    unique_id = f"{client.driver.controller.home_id}.52-32-0-currentValue"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id) is None
    )


@pytest.mark.parametrize(
    ("unique_id_suffix", "entity_id"),
    [
        pytest.param(
            "23-156-0-severity-0",
            "sensor.2nd_floor_sensor_general_purpose_severity",
            id="severity",
        ),
        pytest.param(
            "23-156-0-duration-0",
            "sensor.2nd_floor_sensor_general_purpose_duration",
            id="duration",
        ),
        pytest.param("23-156-0-text-0", None, id="string"),
        pytest.param("23-156-0-level-0", None, id="other_number"),
    ],
)
@pytest.mark.usefixtures("zooz_zse44_sensor_alarm", "integration")
async def test_sensor_alarm_sensor_discovery(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    unique_id_suffix: str,
    entity_id: str | None,
) -> None:
    """Test which Sensor Alarm CC values get a sensor."""
    unique_id = f"{client.driver.controller.home_id}.{unique_id_suffix}"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )


@pytest.mark.parametrize(
    ("entity_id", "friendly_name", "expected_state", "unit"),
    [
        pytest.param(
            "sensor.2nd_floor_sensor_general_purpose_severity",
            "2nd Floor Sensor General Purpose severity",
            "50.0",
            PERCENTAGE,
            id="severity",
        ),
        pytest.param(
            "sensor.2nd_floor_sensor_general_purpose_duration",
            "2nd Floor Sensor General Purpose duration",
            "30.0",
            UnitOfTime.SECONDS,
            id="duration",
        ),
    ],
)
@pytest.mark.usefixtures("zooz_zse44_sensor_alarm", "integration")
async def test_sensor_alarm_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    friendly_name: str,
    expected_state: str,
    unit: str,
) -> None:
    """Test Sensor Alarm CC severity and duration sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == friendly_name
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == unit
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None
    assert entity_entry.original_device_class is None
    assert entity_entry.capabilities is None


async def test_sensor_alarm_sensor_state_update(
    hass: HomeAssistant,
    zooz_zse44_sensor_alarm: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Sensor Alarm CC sensor state update."""
    entity_id = "sensor.2nd_floor_sensor_general_purpose_severity"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "50.0"

    zooz_zse44_sensor_alarm.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": zooz_zse44_sensor_alarm.node_id,
                "args": {
                    "commandClassName": "Alarm Sensor",
                    "commandClass": 156,
                    "endpoint": 0,
                    "property": "severity",
                    "propertyKey": 0,
                    "newValue": 75,
                    "prevValue": 50,
                    "propertyName": "severity",
                    "propertyKeyName": "General Purpose",
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "75.0"


@pytest.mark.parametrize(
    ("unique_id_suffix", "entity_id"),
    [
        pytest.param(
            "9-113-0-alarmType", "sensor.smart_switch_7_alarm_type", id="alarm_type"
        ),
        pytest.param(
            "9-113-0-alarmLevel", "sensor.smart_switch_7_alarm_level", id="alarm_level"
        ),
        pytest.param(
            "9-113-0-Power Management-Mains status",
            "sensor.smart_switch_7_mains_status",
            id="one_state",
        ),
        pytest.param(
            "9-113-0-Weather Alarm-Moisture alarm status",
            "sensor.smart_switch_7_moisture_alarm_status",
            id="idle_state",
        ),
        pytest.param(
            "9-113-0-UNKNOWN_0x99",
            "sensor.smart_switch_7_unknown_notification_0x99",
            id="no_states",
        ),
        pytest.param(
            "9-113-0-Power Management-unknown",
            "sensor.smart_switch_7_unknown",
            id="unknown_variable",
        ),
        pytest.param("9-113-0-System-Hardware status", None, id="binary_sensor"),
    ],
)
@pytest.mark.usefixtures("aeotec_smart_switch_7_notification_sensors", "integration")
async def test_notification_sensor_discovery(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    unique_id_suffix: str,
    entity_id: str | None,
) -> None:
    """Test which Notification CC values get a sensor."""
    unique_id = f"{client.driver.controller.home_id}.{unique_id_suffix}"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )


async def test_notification_sensor_count(
    client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the number of Notification CC sensors for a node."""
    device = device_registry.async_get_device_by_identifier(
        get_device_id(client.driver, aeotec_smart_switch_7_notification_sensors),
        integration.entry_id,
    )
    assert device
    # Key each entity by platform and whether its unique ID is a Notification CC
    # value ID ("-113-") or not ("").
    entities = Counter(
        (entry.domain, entry.unique_id.partition("-113-")[1])
        for entry in er.async_entries_for_device(
            entity_registry, device.id, include_disabled_entities=True
        )
    )
    assert entities[(Platform.SENSOR, "-113-")] == 6


@pytest.mark.parametrize(
    ("entity_id", "original_name"),
    [
        pytest.param("sensor.smart_switch_7_alarm_type", "Alarm Type", id="alarm_type"),
        pytest.param(
            "sensor.smart_switch_7_alarm_level", "Alarm Level", id="alarm_level"
        ),
    ],
)
@pytest.mark.usefixtures("aeotec_smart_switch_7_notification_sensors", "integration")
async def test_notification_alarm_sensor_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    original_name: str,
) -> None:
    """Test Notification CC alarmType and alarmLevel sensors are disabled."""
    assert hass.states.get(entity_id) is None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.original_name == original_name


@pytest.mark.parametrize(
    ("entity_id", "friendly_name", "expected_state"),
    [
        pytest.param(
            "sensor.smart_switch_7_alarm_type",
            "Smart Switch 7 Alarm Type",
            "22",
            id="alarm_type",
        ),
        pytest.param(
            "sensor.smart_switch_7_alarm_level",
            "Smart Switch 7 Alarm Level",
            "1",
            id="alarm_level",
        ),
    ],
)
@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default",
    "aeotec_smart_switch_7_notification_sensors",
    "integration",
)
async def test_notification_alarm_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    friendly_name: str,
    expected_state: str,
) -> None:
    """Test Notification CC alarmType and alarmLevel sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes == {EntityStateAttribute.FRIENDLY_NAME: friendly_name}

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.original_device_class is None
    assert entity_entry.unit_of_measurement is None
    assert entity_entry.capabilities is None


@pytest.mark.parametrize(
    ("entity_id", "expected_attributes"),
    [
        pytest.param(
            "sensor.smart_switch_7_mains_status",
            {
                EntityStateAttribute.FRIENDLY_NAME: "Smart Switch 7 Mains status",
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENUM,
                SensorEntityCapabilityAttribute.OPTIONS: ["AC mains disconnected"],
                ATTR_VALUE: 2,
            },
            id="one_state",
        ),
        pytest.param(
            "sensor.smart_switch_7_moisture_alarm_status",
            {
                EntityStateAttribute.FRIENDLY_NAME: (
                    "Smart Switch 7 Moisture alarm status"
                ),
                EntityStateAttribute.DEVICE_CLASS: SensorDeviceClass.ENUM,
                SensorEntityCapabilityAttribute.OPTIONS: ["idle"],
                ATTR_VALUE: 0,
            },
            id="idle_state",
        ),
        pytest.param(
            "sensor.smart_switch_7_unknown_notification_0x99",
            {
                EntityStateAttribute.FRIENDLY_NAME: (
                    "Smart Switch 7 Unknown notification (0x99)"
                ),
                ATTR_VALUE: 5,
            },
            id="no_states",
        ),
        pytest.param(
            "sensor.smart_switch_7_unknown",
            {
                EntityStateAttribute.FRIENDLY_NAME: "Smart Switch 7 unknown",
                ATTR_VALUE: 99,
            },
            id="unknown_variable",
        ),
    ],
)
@pytest.mark.usefixtures("aeotec_smart_switch_7_notification_sensors", "integration")
async def test_notification_sensor_attributes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    expected_attributes: dict[str, Any],
) -> None:
    """Test Notification CC fallback sensor attributes."""
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes == expected_attributes

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None
    assert entity_entry.unit_of_measurement is None


@pytest.mark.parametrize(
    ("entity_id", "expected_state"),
    [
        pytest.param(
            "sensor.smart_switch_7_mains_status",
            "AC mains disconnected",
            id="one_state",
        ),
        pytest.param(
            "sensor.smart_switch_7_moisture_alarm_status", "idle", id="idle_state"
        ),
        pytest.param(
            "sensor.smart_switch_7_unknown_notification_0x99", "5", id="no_states"
        ),
        pytest.param("sensor.smart_switch_7_unknown", "99", id="unknown_variable"),
    ],
)
@pytest.mark.usefixtures("aeotec_smart_switch_7_notification_sensors", "integration")
async def test_notification_sensor_state(
    hass: HomeAssistant, entity_id: str, expected_state: str
) -> None:
    """Test Notification CC fallback sensor states."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize("platforms", [[Platform.BUTTON, Platform.SENSOR]])
@pytest.mark.usefixtures("aeotec_smart_switch_7_notification_sensors", "integration")
async def test_notification_sensor_idle_button(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a value with a Notification CC sensor also gets the idle button."""
    unique_id = (
        f"{client.driver.controller.home_id}."
        "9-113-0-Weather Alarm-Moisture alarm status.notification_idle"
    )
    assert (
        entity_registry.async_get_entity_id(Platform.BUTTON, DOMAIN, unique_id)
        == "button.smart_switch_7_idle_weather_alarm_moisture_alarm_status"
    )


def _notification_value_updated_event(
    node: Node, args: dict[str, Any], new_value: int | None
) -> Event:
    """Return a value updated event for a Notification CC value."""
    return Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                **args,
                "newValue": new_value,
            },
        },
    )


@pytest.mark.parametrize(
    ("entity_id", "args", "new_value", "expected_state", "expected_value"),
    [
        pytest.param(
            "sensor.smart_switch_7_alarm_type",
            {"property": "alarmType", "propertyName": "alarmType"},
            23,
            "23",
            None,
            id="alarm_type",
        ),
        pytest.param(
            "sensor.smart_switch_7_mains_status",
            {
                "property": "Power Management",
                "propertyKey": "Mains status",
                "propertyName": "Power Management",
                "propertyKeyName": "Mains status",
            },
            3,
            STATE_UNKNOWN,
            3,
            id="enum_value_without_state",
        ),
        pytest.param(
            "sensor.smart_switch_7_unknown_notification_0x99",
            {"property": "UNKNOWN_0x99", "propertyName": "UNKNOWN_0x99"},
            7,
            "7",
            7,
            id="no_states",
        ),
        pytest.param(
            "sensor.smart_switch_7_unknown_notification_0x99",
            {"property": "UNKNOWN_0x99", "propertyName": "UNKNOWN_0x99"},
            None,
            STATE_UNKNOWN,
            None,
            id="no_value",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_notification_sensor_state_update(
    hass: HomeAssistant,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
    entity_id: str,
    args: dict[str, Any],
    new_value: int | None,
    expected_state: str,
    expected_value: int | None,
) -> None:
    """Test Notification CC sensor state updates."""
    aeotec_smart_switch_7_notification_sensors.receive_event(
        _notification_value_updated_event(
            aeotec_smart_switch_7_notification_sensors, args, new_value
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get(ATTR_VALUE) == expected_value


def _unknown_notification_metadata_updated_event(
    node: Node, states: dict[str, str]
) -> Event:
    """Return a metadata updated event for the unknown notification value."""
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "UNKNOWN_0x99",
                "propertyName": "UNKNOWN_0x99",
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Unknown notification (0x99)",
                    "ccSpecific": {"notificationType": 153},
                    "min": 0,
                    "max": 255,
                    "states": states,
                    "stateful": True,
                    "secret": False,
                },
            },
        },
    )


async def test_notification_sensor_metadata_states_added_and_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a Notification CC sensor is added again when states change."""
    node = aeotec_smart_switch_7_notification_sensors
    entity_id = "sensor.smart_switch_7_unknown_notification_0x99"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "5"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    node.receive_event(
        _unknown_notification_metadata_updated_event(node, {"5": "Five"})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Five"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == ["Five"]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities == {
        SensorEntityCapabilityAttribute.OPTIONS: ["Five"]
    }
    assert "Error handling event" not in caplog.text

    node.receive_event(_unknown_notification_metadata_updated_event(node, {}))
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "5"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities is None


async def test_notification_sensor_metadata_states_binary_sensor(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Notification CC sensor is not added again as a binary sensor value.

    With more than one state the value is represented by binary sensors.
    """
    node = aeotec_smart_switch_7_notification_sensors
    entity_id = "sensor.smart_switch_7_unknown_notification_0x99"
    assert hass.states.get(entity_id)

    node.receive_event(
        _unknown_notification_metadata_updated_event(node, {"5": "Five", "6": "Six"})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE
    unique_id = f"{client.driver.controller.home_id}.9-113-0-UNKNOWN_0x99"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )


@pytest.mark.parametrize(
    "platforms", [[Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR]]
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_notification_sensor_rediscovery_keeps_idle_button(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test rediscovery of a sensor doesn't add the idle button of the value again."""
    node = aeotec_smart_switch_7_notification_sensors
    unique_id = f"{client.driver.controller.home_id}.9-113-0-UNKNOWN_0x99"

    node.receive_event(
        _unknown_notification_metadata_updated_event(node, {"0": "idle"})
    )
    await hass.async_block_till_done()

    assert entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
    button_entity_id = entity_registry.async_get_entity_id(
        Platform.BUTTON, DOMAIN, f"{unique_id}.notification_idle"
    )
    assert button_entity_id
    button_state = hass.states.get(button_entity_id)
    assert button_state
    button_entry = entity_registry.async_get(button_entity_id)

    node.receive_event(
        _unknown_notification_metadata_updated_event(node, {"0": "idle", "5": "Five"})
    )
    await hass.async_block_till_done()

    assert "does not generate unique IDs" not in caplog.text
    assert hass.states.get(button_entity_id) is button_state
    assert entity_registry.async_get(button_entity_id) == button_entry
    assert entity_registry.async_get_entity_id(
        Platform.BINARY_SENSOR, DOMAIN, f"{unique_id}.5"
    )


async def test_notification_sensor_rediscovery_node_not_ready(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7_notification_sensors: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a sensor keeps its registry entry when discovery waits for the node."""
    node = aeotec_smart_switch_7_notification_sensors
    entity_id = "sensor.smart_switch_7_unknown_notification_0x99"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry

    node.data["ready"] = False
    node.receive_event(
        _unknown_notification_metadata_updated_event(node, {"5": "Five"})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE
    assert entity_registry.async_get(entity_id) == entity_entry


async def test_config_parameter_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000,
    lock_id_lock_as_id150,
    integration,
) -> None:
    """Test config parameter sensor is created."""
    sensor_entity_id = "sensor.adc_t3000_system_configuration_cool_stages"
    sensor_with_states_entity_id = "sensor.adc_t3000_power_source"
    for entity_id in (sensor_entity_id, sensor_with_states_entity_id):
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry
        assert entity_entry.disabled
        assert entity_entry.entity_category == EntityCategory.DIAGNOSTIC

    for entity_id in (sensor_entity_id, sensor_with_states_entity_id):
        updated_entry = entity_registry.async_update_entity(entity_id, disabled_by=None)
        assert updated_entry != entity_entry
        assert updated_entry.disabled is False

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(sensor_entity_id)
    assert state
    assert state.state == "1"

    state = hass.states.get(sensor_with_states_entity_id)
    assert state
    assert state.state == "C-Wire"

    updated_entry = entity_registry.async_update_entity(
        entity_entry.entity_id, disabled_by=None
    )
    assert updated_entry != entity_entry
    assert updated_entry.disabled is False

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_state_not_in_options(
    hass: HomeAssistant,
    climate_adc_t3000: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a config parameter enum sensor with a value that has no state."""
    entity_id = "sensor.adc_t3000_power_source"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "C-Wire"

    climate_adc_t3000.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": climate_adc_t3000.node_id,
                "args": {
                    "commandClassName": "Configuration",
                    "commandClass": 112,
                    "endpoint": 0,
                    "property": 26,
                    "propertyName": "Power Source",
                    "newValue": 2,
                    "prevValue": 1,
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_VALUE] == 2


def _cool_stages_metadata_updated_event(node: Node, states: dict[str, str]) -> Event:
    """Return a metadata updated event for the ADC-T3000 cool stages parameter."""
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 50,
                "propertyKey": 1610612736,
                "propertyName": "System configuration: Cool Stages",
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "System configuration: Cool Stages",
                    "min": 0,
                    "max": 3,
                    "states": states,
                    "valueSize": 4,
                    "format": 1,
                    "allowManualEntry": False,
                    "isFromConfig": True,
                },
            },
        },
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_metadata_states_added_and_removed(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a config parameter sensor is added again when states change.

    A config update can add or remove metadata states at runtime.
    """
    entity_id = "sensor.adc_t3000_system_configuration_cool_stages"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "1"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes

    climate_adc_t3000.receive_event(
        _cool_stages_metadata_updated_event(
            climate_adc_t3000, {"0": "None", "1": "One", "2": "Two"}
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "One"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "None",
        "One",
        "Two",
    ]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities == {
        SensorEntityCapabilityAttribute.OPTIONS: ["None", "One", "Two"]
    }
    assert "Error handling event" not in caplog.text

    climate_adc_t3000.receive_event(
        _cool_stages_metadata_updated_event(climate_adc_t3000, {})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "1"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_metadata_states_change(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a config parameter enum sensor picks up changed metadata states."""
    entity_id = "sensor.adc_t3000_power_source"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "C-Wire"
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "Battery",
        "C-Wire",
    ]

    climate_adc_t3000.receive_event(
        Event(
            "metadata updated",
            {
                "source": "node",
                "event": "metadata updated",
                "nodeId": climate_adc_t3000.node_id,
                "args": {
                    "commandClassName": "Configuration",
                    "commandClass": 112,
                    "endpoint": 0,
                    "property": 26,
                    "propertyName": "Power Source",
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "label": "Power Source",
                        "min": 0,
                        "max": 1,
                        "states": {"0": "Battery", "1": "Mains"},
                        "valueSize": 1,
                        "format": 0,
                        "allowManualEntry": False,
                        "isFromConfig": True,
                    },
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Mains"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == [
        "Battery",
        "Mains",
    ]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities == {
        SensorEntityCapabilityAttribute.OPTIONS: ["Battery", "Mains"]
    }


def _battery_voltage_metadata_updated_event(node: Node, unit: dict[str, str]) -> Event:
    """Return a metadata updated event for the ZW164 button 1 voltage parameter."""
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Configuration",
                "commandClass": 112,
                "endpoint": 0,
                "property": 52,
                "propertyKey": 4294901760,
                "propertyName": "Button 1: Battery Voltage",
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Button 1: Battery Voltage",
                    "default": 0,
                    "min": 0,
                    "max": 32767,
                    "states": {"0": "Not paired"},
                    "valueSize": 4,
                    "format": 1,
                    "allowManualEntry": False,
                    "isFromConfig": True,
                    **unit,
                },
            },
        },
    )


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_states_and_unit(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeotec_zw164_siren: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a config parameter with both states and a unit is a plain sensor."""
    entity_id = "sensor.indoor_siren_6_button_1_battery_voltage"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfElectricPotential.MILLIVOLT
    )
    assert state.attributes[ATTR_VALUE] == 0
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.capabilities is None

    aeotec_zw164_siren.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": aeotec_zw164_siren.node_id,
                "args": {
                    "commandClassName": "Configuration",
                    "commandClass": 112,
                    "endpoint": 0,
                    "property": 52,
                    "propertyKey": 4294901760,
                    "propertyName": "Button 1: Battery Voltage",
                    "newValue": 3000,
                    "prevValue": 0,
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "3000"
    assert state.attributes[ATTR_VALUE] == 3000


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_metadata_unit_removed_and_added(
    hass: HomeAssistant,
    aeotec_zw164_siren: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a config parameter sensor with states is added again on unit changes."""
    entity_id = "sensor.indoor_siren_6_button_1_battery_voltage"

    aeotec_zw164_siren.receive_event(
        _battery_voltage_metadata_updated_event(aeotec_zw164_siren, {})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "Not paired"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.ENUM
    assert state.attributes[SensorEntityCapabilityAttribute.OPTIONS] == ["Not paired"]
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes

    aeotec_zw164_siren.receive_event(
        _battery_voltage_metadata_updated_event(aeotec_zw164_siren, {"unit": "mV"})
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfElectricPotential.MILLIVOLT
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.OPTIONS not in state.attributes


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_config_parameter_sensor_states_and_unit_unchanged_metadata(
    hass: HomeAssistant,
    aeotec_zw164_siren: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a sensor with states and a unit is kept when its metadata is unchanged."""
    entity_id = "sensor.indoor_siren_6_button_1_battery_voltage"
    assert hass.states.get(entity_id)
    # Removing and adding the entity again would change its state.
    state_changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    aeotec_zw164_siren.receive_event(
        _battery_voltage_metadata_updated_event(aeotec_zw164_siren, {"unit": "mV"})
    )
    await hass.async_block_till_done()

    assert hass.states.get(entity_id)
    assert state_changes == []


async def test_controller_status_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, client, integration
) -> None:
    """Test controller status sensor updates on state changes."""
    entity_id = "sensor.z_stick_gen5_usb_controller_status"
    entity_entry = entity_registry.async_get(entity_id)

    assert not entity_entry.disabled
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "ready"

    event = Event(
        "status changed",
        data={"source": "controller", "event": "status changed", "status": 1},
    )
    client.driver.controller.receive_event(event)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unresponsive"

    # Test transitions work
    event = Event(
        "status changed",
        data={"source": "controller", "event": "status changed", "status": 2},
    )
    client.driver.controller.receive_event(event)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "jammed"

    # Disconnect the client and make sure the entity is still available
    await client.disconnect()
    assert hass.states.get(entity_id).state != STATE_UNAVAILABLE


async def test_node_status_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    lock_id_lock_as_id150,
    integration,
) -> None:
    """Test node status sensor is created and gets updated on node state changes."""
    node_status_entity_id = "sensor.z_wave_module_for_id_lock_150_and_101_node_status"
    node = lock_id_lock_as_id150
    entity_entry = entity_registry.async_get(node_status_entity_id)

    assert not entity_entry.disabled
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert hass.states.get(node_status_entity_id).state == "alive"

    # Test transitions work
    event = Event(
        "dead", data={"source": "node", "event": "dead", "nodeId": node.node_id}
    )
    node.receive_event(event)
    assert hass.states.get(node_status_entity_id).state == "dead"

    event = Event(
        "wake up", data={"source": "node", "event": "wake up", "nodeId": node.node_id}
    )
    node.receive_event(event)
    assert hass.states.get(node_status_entity_id).state == "awake"

    event = Event(
        "sleep", data={"source": "node", "event": "sleep", "nodeId": node.node_id}
    )
    node.receive_event(event)
    assert hass.states.get(node_status_entity_id).state == "asleep"

    event = Event(
        "alive", data={"source": "node", "event": "alive", "nodeId": node.node_id}
    )
    node.receive_event(event)
    assert hass.states.get(node_status_entity_id).state == "alive"

    # Disconnect the client and make sure the entity is still available
    await client.disconnect()
    assert hass.states.get(node_status_entity_id).state != STATE_UNAVAILABLE

    # Assert a node status sensor entity is not created for the controller
    driver = client.driver
    controller_node = driver.controller.nodes[1]
    assert controller_node.is_controller_node
    assert (
        entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{get_valueless_base_unique_id(driver, controller_node)}.node_status",
        )
        is None
    )

    # Assert a controller status sensor entity is not created for a node
    assert not node.is_controller_node
    assert (
        entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{get_valueless_base_unique_id(driver, node)}.controller_status",
        )
        is None
    )


async def test_node_status_sensor_not_ready(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    lock_id_lock_as_id150_not_ready,
    lock_id_lock_as_id150_state,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test node status sensor is created and available if node is not ready."""
    node_status_entity_id = "sensor.z_wave_module_for_id_lock_150_and_101_node_status"
    node = lock_id_lock_as_id150_not_ready
    assert not node.ready
    entity_entry = entity_registry.async_get(node_status_entity_id)

    assert not entity_entry.disabled
    assert hass.states.get(node_status_entity_id)
    assert hass.states.get(node_status_entity_id).state == "alive"

    # Mark node as ready
    event = Event(
        "ready",
        {
            "source": "node",
            "event": "ready",
            "nodeId": node.node_id,
            "nodeState": lock_id_lock_as_id150_state,
        },
    )
    node.receive_event(event)
    assert node.ready
    assert hass.states.get(node_status_entity_id)
    assert hass.states.get(node_status_entity_id).state == "alive"

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.REFRESH_VALUE,
        {
            CommonServiceArgument.ENTITY_ID: node_status_entity_id,
        },
        blocking=True,
    )
    await hass.async_block_till_done()
    assert f"There is no value to refresh for {node_status_entity_id}" in caplog.text


SMART_SWITCH_6_RESET_ALL = {
    "command": "node.set_value",
    "nodeId": 102,
    "valueId": {"commandClass": 50, "endpoint": 0, "property": "reset"},
    "value": True,
}


def _hem8_reset_command(*, endpoint: int, **value_id_extra: int) -> dict[str, Any]:
    """Return the expected set_value command for a Home Energy Meter 8 reset value."""
    return {
        "command": "node.set_value",
        "nodeId": 39,
        "valueId": {
            "commandClass": 50,
            "endpoint": endpoint,
            "property": "reset",
            **value_id_extra,
        },
        "value": True,
    }


async def test_reset_meter_device_target(
    hass: HomeAssistant,
    client: MagicMock,
    aeon_smart_switch_6: Node,
    integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test reset_meter sends one reset per endpoint when targeting a device."""
    client.async_send_command.return_value = {"result": {"status": 255}}
    device = device_registry.async_get_device_by_identifier(
        identifier=get_device_id(driver=client.driver, node=aeon_smart_switch_6),
        config_entry_id=integration.entry_id,
    )
    assert device

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {CommonServiceArgument.DEVICE_ID: device.id},
        blocking=True,
    )

    assert [call.args[0] for call in client.async_send_command.call_args_list] == [
        SMART_SWITCH_6_RESET_ALL
    ]
    assert client.async_send_command_no_wait.call_count == 0


@pytest.mark.parametrize(
    ("entity_ids", "expected_commands"),
    [
        pytest.param(
            ["sensor.smart_switch_6_electric_consumed_kwh"],
            [SMART_SWITCH_6_RESET_ALL],
            id="one_meter_sensor",
        ),
        pytest.param(
            [
                "sensor.smart_switch_6_electric_consumed_kwh",
                "sensor.smart_switch_6_electric_consumed_a",
                "sensor.smart_switch_6_electric_consumed_v",
                "sensor.smart_switch_6_electric_consumed_w",
            ],
            [SMART_SWITCH_6_RESET_ALL],
            id="all_meter_sensors_same_endpoint",
        ),
        pytest.param(
            [
                "sensor.smart_switch_6_electric_consumed_kwh",
                "sensor.smart_switch_6_node_status",
            ],
            [SMART_SWITCH_6_RESET_ALL],
            id="meter_and_non_meter_sensor",
        ),
        pytest.param(
            [
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh",
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kvah",
            ],
            [_hem8_reset_command(endpoint=1)],
            id="two_meter_sensors_same_endpoint",
        ),
        pytest.param(
            [
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh",
                "sensor.home_energy_meter_8_clamp_2_electric_consumption_kvah",
            ],
            [_hem8_reset_command(endpoint=1), _hem8_reset_command(endpoint=3)],
            id="two_endpoints",
        ),
    ],
)
@pytest.mark.usefixtures("aeon_smart_switch_6", "aeotec_zwa046", "integration")
async def test_reset_meter_entity_targets(
    hass: HomeAssistant,
    client: MagicMock,
    entity_ids: list[str],
    expected_commands: list[dict[str, Any]],
) -> None:
    """Test reset_meter writes the reset value once per targeted endpoint."""
    client.async_send_command.return_value = {"result": {"status": 255}}
    for entity_id in entity_ids:
        assert hass.states.get(entity_id)

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {CommonServiceArgument.ENTITY_ID: entity_ids},
        blocking=True,
    )

    assert (
        sorted(
            (call.args[0] for call in client.async_send_command.call_args_list),
            key=lambda command: command["valueId"]["endpoint"],
        )
        == expected_commands
    )
    assert client.async_send_command_no_wait.call_count == 0


async def test_reset_meter_per_meter_reset_values(
    hass: HomeAssistant,
    client: MagicMock,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
) -> None:
    """Test reset_meter writes each per-meter reset value without a reset-all value."""
    client.async_send_command.return_value = {"result": {"status": 255}}
    del aeotec_zwa046.values["39-50-1-reset"]
    del aeotec_zwa046.endpoints[1].values["39-50-1-reset"]

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {
            CommonServiceArgument.ENTITY_ID: (
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh"
            )
        },
        blocking=True,
    )

    assert sorted(
        (call.args[0] for call in client.async_send_command.call_args_list),
        key=lambda command: command["valueId"]["propertyKey"],
    ) == [
        _hem8_reset_command(endpoint=1, propertyKey=65537),
        _hem8_reset_command(endpoint=1, propertyKey=65793),
        _hem8_reset_command(endpoint=1, propertyKey=67585),
    ]
    assert client.async_send_command_no_wait.call_count == 0


async def test_reset_meter_without_reset_values(
    hass: HomeAssistant,
    client: MagicMock,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
) -> None:
    """Test reset_meter falls back to the CC API without reset values."""
    client.async_send_command.return_value = {"response": None}
    for value_id in (
        "39-50-1-reset",
        "39-50-1-reset-65537",
        "39-50-1-reset-65793",
        "39-50-1-reset-67585",
    ):
        del aeotec_zwa046.values[value_id]
        del aeotec_zwa046.endpoints[1].values[value_id]

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {
            CommonServiceArgument.ENTITY_ID: (
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh"
            )
        },
        blocking=True,
    )

    assert [call.args[0] for call in client.async_send_command.call_args_list] == [
        {
            "command": "endpoint.invoke_cc_api",
            "nodeId": 39,
            "endpoint": 1,
            "commandClass": 50,
            "methodName": "reset",
            "args": [],
        }
    ]
    assert client.async_send_command_no_wait.call_count == 0


def _hem8_cc_api_reset_command(
    *, meter_type: int, scale: int, target_value: int
) -> dict[str, Any]:
    """Return the expected CC API reset command for a Home Energy Meter 8 meter."""
    return {
        "command": "endpoint.invoke_cc_api",
        "nodeId": 39,
        "endpoint": 1,
        "commandClass": 50,
        "methodName": "reset",
        "args": [
            {
                "type": meter_type,
                "scale": scale,
                "rateType": 1,
                "targetValue": target_value,
            }
        ],
    }


async def test_reset_meter_meter_type(
    hass: HomeAssistant,
    client: MagicMock,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
) -> None:
    """Test reset_meter with a meter type writes the reset values of that type."""
    client.async_send_command.return_value = {"result": {"status": 255}}
    # Add a gas meter reset value (meter type 2) that must not be written.
    gas_reset_value_data = copy.deepcopy(
        aeotec_zwa046.values["39-50-1-reset-65537"].data
    )
    gas_reset_value_data["propertyKey"] = 131073
    gas_reset_value_data["metadata"]["ccSpecific"] = {
        "meterType": 2,
        "rateType": 1,
        "scale": 0,
    }
    gas_reset_value = Value(node=aeotec_zwa046, data=gas_reset_value_data)
    aeotec_zwa046.values[gas_reset_value.value_id] = gas_reset_value
    aeotec_zwa046.endpoints[1].values[gas_reset_value.value_id] = gas_reset_value

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {
            CommonServiceArgument.ENTITY_ID: (
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh"
            ),
            ZWaveJSServiceArgument.METER_TYPE: 1,
        },
        blocking=True,
    )

    assert sorted(
        (call.args[0] for call in client.async_send_command.call_args_list),
        key=lambda command: command["valueId"]["propertyKey"],
    ) == [
        _hem8_reset_command(endpoint=1, propertyKey=65537),
        _hem8_reset_command(endpoint=1, propertyKey=65793),
        _hem8_reset_command(endpoint=1, propertyKey=67585),
    ]
    assert client.async_send_command_no_wait.call_count == 0


@pytest.mark.parametrize(
    ("service_data", "target_value"),
    [
        pytest.param({ZWaveJSServiceArgument.VALUE: 5}, 5, id="value"),
        pytest.param(
            {ZWaveJSServiceArgument.METER_TYPE: 1, ZWaveJSServiceArgument.VALUE: 0},
            0,
            id="meter_type_and_value",
        ),
    ],
)
@pytest.mark.usefixtures("aeotec_zwa046", "integration")
async def test_reset_meter_target_value(
    hass: HomeAssistant,
    client: MagicMock,
    service_data: dict[str, int],
    target_value: int,
) -> None:
    """Test reset_meter with a target value sends the full reset options per meter."""
    client.async_send_command.return_value = {"response": None}

    await hass.services.async_call(
        DOMAIN,
        ZWaveJSService.RESET_METER,
        {
            CommonServiceArgument.ENTITY_ID: "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh",
            **service_data,
        },
        blocking=True,
    )

    assert sorted(
        (call.args[0] for call in client.async_send_command.call_args_list),
        key=lambda command: command["args"][0]["scale"],
    ) == [
        _hem8_cc_api_reset_command(meter_type=1, scale=0, target_value=target_value),
        _hem8_cc_api_reset_command(meter_type=1, scale=1, target_value=target_value),
        _hem8_cc_api_reset_command(meter_type=1, scale=8, target_value=target_value),
    ]
    assert client.async_send_command_no_wait.call_count == 0


@pytest.mark.parametrize(
    ("entity_ids", "service_data", "match"),
    [
        pytest.param(
            ["sensor.smart_switch_6_node_status"],
            {},
            "^None of the targeted entities is an available Z-Wave meter sensor$",
            id="no_meter_sensor",
        ),
        pytest.param(
            ["sensor.smart_switch_6_electric_consumed_kwh"],
            {ZWaveJSServiceArgument.METER_TYPE: 1},
            (
                "^Node 102 endpoint 0 has no meter that can be reset on its own "
                "with the given meter type or target value$"
            ),
            id="no_single_meter_reset_values",
        ),
        pytest.param(
            ["sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh"],
            {ZWaveJSServiceArgument.METER_TYPE: 2},
            (
                "^Node 39 endpoint 1 has no meter that can be reset on its own "
                "with the given meter type or target value$"
            ),
            id="no_meter_of_type",
        ),
        pytest.param(
            [
                "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh",
                "sensor.smart_switch_6_electric_consumed_kwh",
            ],
            {ZWaveJSServiceArgument.VALUE: 0},
            (
                "^Node 102 endpoint 0 has no meter that can be reset on its own "
                "with the given meter type or target value$"
            ),
            id="one_endpoint_without_single_meter_reset_values",
        ),
    ],
)
@pytest.mark.usefixtures("aeon_smart_switch_6", "aeotec_zwa046", "integration")
async def test_reset_meter_validation_error(
    hass: HomeAssistant,
    client: MagicMock,
    entity_ids: list[str],
    service_data: dict[str, int],
    match: str,
) -> None:
    """Test reset_meter validation errors send nothing."""
    for entity_id in entity_ids:
        assert hass.states.get(entity_id)

    with pytest.raises(ServiceValidationError, match=match):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.RESET_METER,
            {CommonServiceArgument.ENTITY_ID: entity_ids, **service_data},
            blocking=True,
        )

    assert client.async_send_command.call_count == 0
    assert client.async_send_command_no_wait.call_count == 0


@pytest.mark.parametrize(
    ("side_effect", "return_value", "expected_exception", "match"),
    [
        pytest.param(
            FailedZWaveCommand(
                message_id="test", zwave_error_code=1, zwave_error_message="test"
            ),
            None,
            HomeAssistantError,
            (
                r"^Failed to reset meters on node Node\(node_id=102\) endpoint 0: "
                r"zwave_error: Z-Wave error 1 - test$"
            ),
            id="failed_command",
        ),
        pytest.param(
            None,
            {"result": {"status": 2}},
            HomeAssistantError,
            r"^Failed to reset meters on node Node\(node_id=102\) endpoint 0: Fail$",
            id="failed_set_value",
        ),
        pytest.param(
            ValueError("boom"),
            None,
            ValueError,
            "^boom$",
            id="unexpected_error",
        ),
    ],
)
@pytest.mark.usefixtures("aeon_smart_switch_6", "integration")
async def test_reset_meter_error(
    hass: HomeAssistant,
    client: MagicMock,
    side_effect: Exception | None,
    return_value: dict[str, Any] | None,
    expected_exception: type[Exception],
    match: str,
) -> None:
    """Test reset_meter errors."""
    client.async_send_command.side_effect = side_effect
    client.async_send_command.return_value = return_value

    with pytest.raises(expected_exception, match=match):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.RESET_METER,
            {
                CommonServiceArgument.ENTITY_ID: "sensor.smart_switch_6_electric_consumed_kwh"
            },
            blocking=True,
        )

    assert [call.args[0] for call in client.async_send_command.call_args_list] == [
        SMART_SWITCH_6_RESET_ALL
    ]


@pytest.mark.usefixtures("aeotec_zwa046", "integration")
async def test_reset_meter_failed_multiple_endpoints(
    hass: HomeAssistant,
    client: MagicMock,
) -> None:
    """Test reset_meter reports the failure of every endpoint."""
    client.async_send_command.side_effect = FailedZWaveCommand(
        message_id="test", zwave_error_code=1, zwave_error_message="test"
    )

    with pytest.raises(
        HomeAssistantError,
        match=re.escape(
            "Failed to reset meters on node Node(node_id=39) endpoint 1: "
            "zwave_error: Z-Wave error 1 - test\n"
            "Failed to reset meters on node Node(node_id=39) endpoint 3: "
            "zwave_error: Z-Wave error 1 - test"
        ),
    ):
        await hass.services.async_call(
            DOMAIN,
            ZWaveJSService.RESET_METER,
            {
                CommonServiceArgument.ENTITY_ID: [
                    "sensor.home_energy_meter_8_clamp_2_electric_consumption_kwh",
                    "sensor.home_energy_meter_8_clamp_1_electric_consumption_kwh",
                ]
            },
            blocking=True,
        )

    assert sorted(
        (call.args[0] for call in client.async_send_command.call_args_list),
        key=lambda command: command["valueId"]["endpoint"],
    ) == [_hem8_reset_command(endpoint=1), _hem8_reset_command(endpoint=3)]


@pytest.mark.parametrize(
    ("entity_id", "expected_state", "device_class", "state_class", "unit"),
    [
        pytest.param(
            "sensor.smart_switch_6_electric_consumed_kwh",
            "659.813",
            SensorDeviceClass.ENERGY,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfEnergy.KILO_WATT_HOUR,
            id="smart_switch_6_energy_kwh",
        ),
        pytest.param(
            "sensor.smart_switch_6_electric_consumed_a",
            "9.699",
            SensorDeviceClass.CURRENT,
            SensorStateClass.MEASUREMENT,
            UnitOfElectricCurrent.AMPERE,
            id="smart_switch_6_current_ampere",
        ),
        pytest.param(
            "sensor.home_energy_meter_8_clamp_2_electric_consumption_kwh",
            "2974.697",
            SensorDeviceClass.ENERGY,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfEnergy.KILO_WATT_HOUR,
            id="home_energy_meter_8_energy_kwh",
        ),
        pytest.param(
            "sensor.home_energy_meter_8_clamp_2_electric_consumption_w",
            "6.877",
            SensorDeviceClass.POWER,
            SensorStateClass.MEASUREMENT,
            UnitOfPower.WATT,
            id="home_energy_meter_8_power_watt",
        ),
        pytest.param(
            "sensor.home_energy_meter_8_clamp_2_electric_consumption_v",
            "231.749",
            SensorDeviceClass.VOLTAGE,
            SensorStateClass.MEASUREMENT,
            UnitOfElectricPotential.VOLT,
            id="home_energy_meter_8_voltage_volt",
        ),
        pytest.param(
            "sensor.home_energy_meter_8_clamp_2_electric_consumption_power_factor",
            "0.04",
            SensorDeviceClass.POWER_FACTOR,
            SensorStateClass.MEASUREMENT,
            None,
            id="home_energy_meter_8_power_factor",
        ),
    ],
)
async def test_meter_attributes(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeon_smart_switch_6: Node,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
    entity_id: str,
    expected_state: str,
    device_class: SensorDeviceClass | None,
    state_class: SensorStateClass,
    unit: str | None,
) -> None:
    """Test meter entity attributes."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
    assert state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS] is state_class
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == unit
    assert state.attributes[ATTR_METER_TYPE] == MeterType.ELECTRIC.value
    assert state.attributes[ATTR_METER_TYPE_NAME] == MeterType.ELECTRIC.name

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


@pytest.mark.parametrize(
    ("entity_id", "property_key_name"),
    [
        ("sensor.smart_switch_6_electric_consumed_kwh", "Electric_kWh_Consumed"),
        ("sensor.smart_switch_6_electric_consumed_a", "Electric_A_Consumed"),
    ],
)
async def test_invalid_meter_scale(
    hass: HomeAssistant,
    client,
    aeon_smart_switch_6_state,
    integration,
    entity_id: str,
    property_key_name: str,
) -> None:
    """Test a meter sensor with an invalid scale."""
    node_state = copy.deepcopy(aeon_smart_switch_6_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 50
        and value["property"] == "value"
        and value["propertyKeyName"] == property_key_name
    )
    value["metadata"]["ccSpecific"]["scale"] = -1
    value["metadata"]["unit"] = None

    event = Event(
        "node added",
        {
            "source": "controller",
            "event": "node added",
            "node": node_state,
            "result": {},
        },
    )
    client.driver.controller.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[ATTR_METER_TYPE] == MeterType.ELECTRIC.value
    assert state.attributes[ATTR_METER_TYPE_NAME] == MeterType.ELECTRIC.name
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes


@pytest.mark.parametrize(
    (
        "meter_type",
        "scale",
        "metadata_unit",
        "device_class",
        "state_class",
        "unit",
    ),
    [
        pytest.param(
            MeterType.ELECTRIC,
            ElectricScale.KILOVOLT_AMPERE_HOUR,
            "kVAh",
            None,
            SensorStateClass.TOTAL_INCREASING,
            "kVAh",
            id="electric_kvah",
        ),
        pytest.param(
            MeterType.ELECTRIC,
            ElectricScale.KILOVOLT_AMPERE_REACTIVE,
            "kVar",
            None,
            SensorStateClass.MEASUREMENT,
            "kVar",
            id="electric_kvar",
        ),
        pytest.param(
            MeterType.ELECTRIC,
            ElectricScale.KILOVOLT_AMPERE_REACTIVE_HOUR,
            "kVarh",
            None,
            SensorStateClass.TOTAL_INCREASING,
            "kVarh",
            id="electric_kvarh",
        ),
        pytest.param(
            MeterType.ELECTRIC,
            ElectricScale.PULSE_COUNT,
            None,
            None,
            SensorStateClass.TOTAL_INCREASING,
            None,
            id="electric_pulse_count",
        ),
        pytest.param(
            MeterType.GAS,
            GasScale.PULSE_COUNT,
            None,
            None,
            SensorStateClass.TOTAL_INCREASING,
            None,
            id="gas_pulse_count",
        ),
        pytest.param(
            MeterType.WATER,
            WaterScale.PULSE_COUNT,
            None,
            None,
            SensorStateClass.TOTAL_INCREASING,
            None,
            id="water_pulse_count",
        ),
        pytest.param(
            MeterType.GAS,
            GasScale.CUBIC_METER,
            "m³",
            None,
            None,
            UnitOfVolume.CUBIC_METERS,
            id="gas_cubic_meters",
        ),
        pytest.param(
            MeterType.WATER,
            WaterScale.CUBIC_METER,
            "m³",
            None,
            None,
            UnitOfVolume.CUBIC_METERS,
            id="water_cubic_meters",
        ),
        pytest.param(
            MeterType.GAS,
            GasScale.CUBIC_FEET,
            "ft³",
            None,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfVolume.CUBIC_FEET,
            id="gas_cubic_feet",
        ),
        pytest.param(
            MeterType.WATER,
            WaterScale.CUBIC_FEET,
            "ft³",
            None,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfVolume.CUBIC_FEET,
            id="water_cubic_feet",
        ),
        pytest.param(
            MeterType.WATER,
            WaterScale.US_GALLON,
            "gal",
            None,
            None,
            UnitOfVolume.GALLONS,
            id="water_gallons",
        ),
        pytest.param(
            MeterType.HEATING,
            HeatingScale.KILOWATT_HOUR,
            "kWh",
            SensorDeviceClass.ENERGY,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfEnergy.KILO_WATT_HOUR,
            id="heating_kwh",
        ),
        pytest.param(
            MeterType.COOLING,
            CoolingScale.KILOWATT_HOUR,
            "kWh",
            SensorDeviceClass.ENERGY,
            SensorStateClass.TOTAL_INCREASING,
            UnitOfEnergy.KILO_WATT_HOUR,
            id="cooling_kwh",
        ),
        pytest.param(
            MeterType.GAS,
            2,
            None,
            None,
            None,
            None,
            id="gas_unknown_scale",
        ),
        pytest.param(
            MeterType.GAS,
            7,
            None,
            None,
            None,
            None,
            id="gas_unknown_scale_7",
        ),
        pytest.param(
            MeterType.HEATING,
            8,
            None,
            None,
            None,
            None,
            id="heating_unknown_scale_8",
        ),
        pytest.param(
            MeterType.WATER,
            9,
            "L",
            None,
            None,
            None,
            id="water_unknown_scale_with_metadata_unit",
        ),
    ],
)
async def test_special_meters(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeon_smart_switch_6_state: dict[str, Any],
    client: MagicMock,
    integration: MockConfigEntry,
    meter_type: MeterType,
    scale: int,
    metadata_unit: str | None,
    device_class: SensorDeviceClass | None,
    state_class: SensorStateClass | None,
    unit: str | None,
) -> None:
    """Test meters that have special handling."""
    entity_id = "sensor.smart_switch_6_special_meter_10"
    node_data = copy.deepcopy(aeon_smart_switch_6_state)
    node_data["values"].append(
        {
            "endpoint": 10,
            "commandClass": 50,
            "commandClassName": "Meter",
            "property": "value",
            "propertyKey": 65537,
            "propertyName": "value",
            "propertyKeyName": "Special_Meter",
            "ccVersion": 3,
            "metadata": {
                "type": "number",
                "readable": True,
                "writeable": False,
                "label": "Special meter",
                "unit": metadata_unit,
                "ccSpecific": {
                    "meterType": meter_type,
                    "rateType": 1,
                    "scale": scale,
                },
            },
            "value": 659.813,
        },
    )
    node_data["endpoints"].append(
        {
            "nodeId": 102,
            "index": 10,
            "installerIcon": 1792,
            "userIcon": 1792,
            "commandClasses": [
                {"id": 50, "name": "Meter", "version": 3, "isSecure": False}
            ],
        }
    )
    node = Node(client, node_data)
    event = {"node": node}
    client.driver.controller.emit("node added", event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "659.813"
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS) == state_class
    )
    assert state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == unit
    assert state.attributes[ATTR_METER_TYPE] == meter_type.value
    assert state.attributes[ATTR_METER_TYPE_NAME] == meter_type.name

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.unique_id == (
        f"{client.driver.controller.home_id}.102-50-10-value-65537"
    )
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


async def test_meter_sensor_count(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the number of meter sensors and their units for a node."""
    unique_id_prefix = f"{client.driver.controller.home_id}.{aeotec_zwa046.node_id}-50-"
    units = Counter(
        entry.unit_of_measurement
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
        if entry.domain == Platform.SENSOR
        and entry.unique_id.startswith(unique_id_prefix)
    )
    assert units == {
        UnitOfEnergy.KILO_WATT_HOUR: 10,
        UnitOfPower.WATT: 10,
        UnitOfElectricPotential.VOLT: 8,
        UnitOfElectricCurrent.AMPERE: 8,
        None: 8,
        "kVAh": 8,
        "kVar": 8,
        "kVarh": 8,
    }


async def test_meter_sensor_state_update(
    hass: HomeAssistant,
    client: MagicMock,
    aeotec_zwa046: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a meter sensor state update."""
    entity_id = "sensor.home_energy_meter_8_clamp_2_electric_consumption_kvah"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "4137.496"

    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": aeotec_zwa046.node_id,
            "args": {
                "commandClassName": "Meter",
                "commandClass": 50,
                "endpoint": 3,
                "property": "value",
                "propertyKey": 65793,
                "newValue": 4140.5,
                "prevValue": 4137.496,
                "propertyName": "value",
                "propertyKeyName": "Electric_kVAh_Consumed",
            },
        },
    )
    aeotec_zwa046.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "4140.5"


async def test_unit_change(hass: HomeAssistant, zp3111, client, integration) -> None:
    """Test unit change via metadata updated event is handled by numeric sensors."""
    entity_id = "sensor.4_in_1_sensor_air_temperature"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "21.98"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    event = Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": zp3111.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Air temperature",
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Air temperature",
                    "ccSpecific": {"sensorType": 1, "scale": 1},
                    "unit": "°F",
                },
                "propertyName": "Air temperature",
                "nodeId": zp3111.node_id,
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "21.98"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": zp3111.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Air temperature",
                "newValue": 212,
                "prevValue": 21.98,
                "propertyName": "Air temperature",
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "100.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )


def _air_temperature_metadata_updated_event(
    node: Node, scale: int, unit: str | None, sensor_type: int = 1
) -> Event:
    """Return a metadata updated event for the air temperature value."""
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Air temperature",
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Air temperature",
                    "ccSpecific": {"sensorType": sensor_type, "scale": scale},
                    "unit": unit,
                },
                "propertyName": "Air temperature",
                "nodeId": node.node_id,
            },
        },
    )


def _air_temperature_value_updated_event(
    node: Node, new_value: float, prev_value: float
) -> Event:
    """Return a value updated event for the air temperature value."""
    return Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Sensor",
                "commandClass": 49,
                "endpoint": 0,
                "property": "Air temperature",
                "newValue": new_value,
                "prevValue": prev_value,
                "propertyName": "Air temperature",
            },
        },
    )


@pytest.mark.parametrize(
    ("scale", "unit", "expected_state", "expected_unit"),
    [
        # The metric test unit system converts the native °F to °C: 68 °F is 20 °C.
        pytest.param(1, "°F", "20.0", UnitOfTemperature.CELSIUS, id="fahrenheit"),
        # An invalid scale makes _get_scale_type catch UnknownValueData and return
        # None, and the value is rediscovered as a numeric sensor without a unit.
        pytest.param(255, None, "68.0", None, id="invalid_scale"),
    ],
)
async def test_sensor_scale_change_rediscovers_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    multisensor_6: Node,
    integration: MockConfigEntry,
    scale: int,
    unit: str | None,
    expected_state: str,
    expected_unit: str | None,
) -> None:
    """Test a scale change rediscovers the sensor without a reload."""
    entity_id = AIR_TEMPERATURE_SENSOR
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "9.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    state_changed_events = async_capture_events(hass, EVENT_STATE_CHANGED)

    # Let a scheduled reload run, so other entities would become unavailable.
    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as mock_schedule_reload:
        multisensor_6.receive_event(
            _air_temperature_metadata_updated_event(multisensor_6, scale, unit)
        )
        await hass.async_block_till_done()
        # Rediscovery waits for the value update that follows the metadata update.
        state = hass.states.get(entity_id)
        assert state
        assert state.state == "9.0"
        multisensor_6.receive_event(
            _air_temperature_value_updated_event(multisensor_6, 68, 9)
        )
        await hass.async_block_till_done()

    mock_schedule_reload.assert_not_called()
    client.disconnect.assert_not_called()
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == expected_unit
    )
    # Neither the old value in the new scale nor the new value in the old scale
    # is reported in between.
    assert [
        event.data["new_state"].state
        for event in state_changed_events
        if event.data["entity_id"] == entity_id
    ] == [STATE_UNAVAILABLE, expected_state]
    assert not [
        event.data["entity_id"]
        for event in state_changed_events
        if event.data["entity_id"] != entity_id
        and event.data["new_state"].state == STATE_UNAVAILABLE
    ]


async def test_power_sensor_restores_unit_after_temporary_scale_change(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test a W power sensor uses W again after a single report in BTU/h."""
    entity_id = AIR_TEMPERATURE_SENSOR
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, MultilevelSensorType.POWER, 0, "W"
    )
    # The sensor starts in W, so this is the unit to restore
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )

    # Temporarily report the wrong unit
    node.receive_event(
        _air_temperature_metadata_updated_event(
            node, 1, "BTU/h", MultilevelSensorType.POWER
        )
    )
    node.receive_event(_air_temperature_value_updated_event(node, 0.5, 9))
    await hass.async_block_till_done()
    # The sensor has no way to tell that the report is wrong, so it shows BTU/h
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.BTU_PER_HOUR
    )

    # Report the correct unit again
    node.receive_event(
        _air_temperature_metadata_updated_event(
            node, 0, "W", MultilevelSensorType.POWER
        )
    )
    node.receive_event(_air_temperature_value_updated_event(node, 0.5, 0.5))
    await hass.async_block_till_done()

    # The value must be shown as reported, without a conversion to BTU/h
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert state.state == "0.5"
    # A leftover option would affect the unit after later scale changes
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert "sensor.private" not in entity_entry.options


async def _report_power(
    hass: HomeAssistant, node: Node, scale: int, unit: str | None, value: float
) -> None:
    """Report a power value with the given scale."""
    node.receive_event(
        _air_temperature_metadata_updated_event(
            node, scale, unit, MultilevelSensorType.POWER
        )
    )
    node.receive_event(_air_temperature_value_updated_event(node, value, 9))
    await hass.async_block_till_done()


async def test_power_sensor_restores_unit_after_reload(
    hass: HomeAssistant,
    client: MagicMock,
    multisensor_6_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test the unit is restored when the entry reloads between the scale changes."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, MultilevelSensorType.POWER, 0, "W"
    )
    # Temporarily report the wrong unit
    await _report_power(hass, node, 1, "BTU/h", 0.5)

    # Reload while the wrong unit is active
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()
    # The wrong unit must survive the reload, or there is nothing to restore
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.BTU_PER_HOUR
    )

    # Report the correct unit again
    await _report_power(hass, node, 0, "W", 0.5)

    # The sensor must return to its original unit after the reload
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert state.state == "0.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


@pytest.mark.usefixtures("integration")
async def test_power_sensor_restores_unit_after_multiple_scale_changes(
    hass: HomeAssistant,
    client: MagicMock,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test the unit is restored after two different scales without device class."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, MultilevelSensorType.POWER, 0, "W"
    )

    # Temporarily report an invalid scale
    await _report_power(hass, node, 255, None, 0.5)
    # Both wrong reports must take effect, or the test covers only one of them
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes

    # Temporarily report the wrong unit
    await _report_power(hass, node, 1, "BTU/h", 0.5)
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.BTU_PER_HOUR
    )

    # Report the correct unit again
    await _report_power(hass, node, 0, "W", 0.5)

    # The second wrong report must not prevent the return to the original unit
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert state.state == "0.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


@pytest.mark.usefixtures("integration")
async def test_power_sensor_keeps_user_unit_after_temporary_scale_change(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test a unit set by the user is used again after a report in BTU/h."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, MultilevelSensorType.POWER, 0, "W"
    )

    # Let the user pick another unit
    entity_registry.async_update_entity_options(
        AIR_TEMPERATURE_SENSOR,
        Platform.SENSOR,
        {"unit_of_measurement": UnitOfPower.KILO_WATT},
    )
    await hass.async_block_till_done()

    # Temporarily report the wrong unit
    await _report_power(hass, node, 1, "BTU/h", 500)

    # Report the correct unit again
    await _report_power(hass, node, 0, "W", 500)

    # The unit set by the user takes precedence over the original unit
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert state.state == "0.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfPower.KILO_WATT
    )
    # The user's setting itself must not be changed
    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)
    assert entity_entry
    assert (
        entity_entry.options[Platform.SENSOR]["unit_of_measurement"]
        == UnitOfPower.KILO_WATT
    )


@pytest.mark.parametrize(
    "fallback_unit",
    [
        pytest.param(None, id="without_unit"),
        pytest.param("K", id="with_unit"),
    ],
)
async def test_temperature_sensor_uses_new_unit_system_after_invalid_scale(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    multisensor_6: Node,
    integration: MockConfigEntry,
    fallback_unit: str | None,
) -> None:
    """Test a unit system change during an invalid scale is respected."""
    # Temporarily report an invalid scale
    multisensor_6.receive_event(
        _air_temperature_metadata_updated_event(multisensor_6, 255, fallback_unit)
    )
    multisensor_6.receive_event(
        _air_temperature_value_updated_event(multisensor_6, 20, 9)
    )
    await hass.async_block_till_done()
    # The sensor must use the invalid scale before the unit system changes
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == fallback_unit
    )

    # Let the user change the unit system
    hass.config.units = US_CUSTOMARY_SYSTEM
    async_update_suggested_units(hass)
    await hass.async_block_till_done()

    # Report the correct unit again
    multisensor_6.receive_event(
        _air_temperature_metadata_updated_event(multisensor_6, 0, "°C")
    )
    multisensor_6.receive_event(
        _air_temperature_value_updated_event(multisensor_6, 25, 20)
    )
    await hass.async_block_till_done()

    # The new unit system takes precedence over the original unit
    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert state.state == "77.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.FAHRENHEIT
    )
    # A leftover option would affect the unit after later scale changes
    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)
    assert entity_entry
    assert "sensor.private" not in entity_entry.options


async def test_sensor_no_rediscovery_without_scale_change(
    hass: HomeAssistant,
    multisensor_6: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the sensor is not rediscovered when the scale is unchanged."""
    entity_id = AIR_TEMPERATURE_SENSOR
    state_changed_events = async_capture_events(hass, EVENT_STATE_CHANGED)

    with patch.object(
        hass.config_entries, "async_schedule_reload"
    ) as mock_schedule_reload:
        multisensor_6.receive_event(
            _air_temperature_metadata_updated_event(multisensor_6, 0, "°C")
        )
        await hass.async_block_till_done()
        multisensor_6.receive_event(
            _air_temperature_value_updated_event(multisensor_6, 20, 9)
        )
        await hass.async_block_till_done()

    # Removing the entity for rediscovery would write an unavailable state in between.
    assert [
        event.data["new_state"].state
        for event in state_changed_events
        if event.data["entity_id"] == entity_id
    ] == ["20.0"]
    mock_schedule_reload.assert_not_called()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "20.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )


def _track_states(hass: HomeAssistant, entity_id: str) -> list[str]:
    """Return a list that records the new states of an entity."""
    states: list[str] = []

    @callback
    def _async_state_changed(event: HassEvent[EventStateChangedData]) -> None:
        """Record the new state of the entity."""
        new_state = event.data["new_state"]
        assert new_state
        states.append(new_state.state)

    async_track_state_change_event(hass, entity_id, _async_state_changed)
    return states


async def _add_multisensor_6_with_air_temperature_metadata(
    hass: HomeAssistant,
    client: MagicMock,
    multisensor_6_state: dict[str, Any],
    sensor_type: int,
    scale: int,
    unit: str | None,
) -> Node:
    """Add a multisensor 6 whose air temperature value has the given metadata."""
    node_state = copy.deepcopy(multisensor_6_state)
    value = node_state["values"][3]
    assert value["commandClass"] == 49
    assert value["property"] == "Air temperature"
    value["metadata"]["ccSpecific"] = {"sensorType": sensor_type, "scale": scale}
    value["metadata"]["unit"] = unit
    client.driver.controller.receive_event(
        Event(
            "node added",
            {
                "source": "controller",
                "event": "node added",
                "node": node_state,
                "result": {},
            },
        )
    )
    await hass.async_block_till_done()
    return client.driver.controller.nodes[node_state["nodeId"]]


@pytest.mark.parametrize(
    (
        "sensor_type",
        "scale",
        "metadata_unit",
        "expected_unit",
        "expected_state_class",
        "expected_entity_category",
    ),
    [
        pytest.param(
            MultilevelSensorType.CARBON_MONOXIDE_LEVEL,
            0,
            "mol/m³",
            "mol/m³",
            SensorStateClass.MEASUREMENT,
            None,
            id="co_mole_per_cubic_meter",
        ),
        pytest.param(
            MultilevelSensorType.BASIS_METABOLIC_RATE,
            0,
            "J",
            "J",
            SensorStateClass.MEASUREMENT,
            None,
            id="basis_metabolic_rate_joule",
        ),
        pytest.param(
            MultilevelSensorType.HUMIDITY,
            1,
            "g/m³",
            "g/m³",
            SensorStateClass.MEASUREMENT,
            None,
            id="humidity_absolute",
        ),
        # The schemas below set the unit, so a value without a metadata unit
        # still gets one.
        pytest.param(
            MultilevelSensorType.ILLUMINANCE,
            0,
            None,
            PERCENTAGE,
            SensorStateClass.MEASUREMENT,
            None,
            id="illuminance_percentage",
        ),
        pytest.param(
            MultilevelSensorType.RF_SIGNAL_STRENGTH,
            0,
            None,
            PERCENTAGE,
            SensorStateClass.MEASUREMENT,
            EntityCategory.DIAGNOSTIC,
            id="signal_strength_rssi",
        ),
        pytest.param(
            MultilevelSensorType.POWER,
            1,
            None,
            UnitOfPower.BTU_PER_HOUR,
            None,
            None,
            id="power_btu_per_hour",
        ),
        pytest.param(
            MultilevelSensorType.CURRENT,
            1,
            None,
            UnitOfElectricCurrent.MILLIAMPERE,
            None,
            None,
            id="current_milliampere",
        ),
        # The catch-all schema uses the metadata unit as it is.
        pytest.param(
            MultilevelSensorType.TIME, 0, "s", "s", None, None, id="other_sensor_type"
        ),
        pytest.param(
            MultilevelSensorType.BLOOD_PRESSURE,
            1,
            "mmHg",
            "mmHg",
            None,
            None,
            id="blood_pressure_diastolic",
        ),
        pytest.param(
            MultilevelSensorType.HUMIDITY, 77, "%", "%", None, None, id="unknown_scale"
        ),
        pytest.param(250, 0, "x", "x", None, None, id="unknown_sensor_type"),
        pytest.param(
            MultilevelSensorType.TIME, 0, None, None, None, None, id="no_unit"
        ),
    ],
)
@pytest.mark.usefixtures("integration", "entity_registry_enabled_by_default")
async def test_fallback_multilevel_sensor(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
    sensor_type: int,
    scale: int,
    metadata_unit: str | None,
    expected_unit: str | None,
    expected_state_class: SensorStateClass | None,
    expected_entity_category: EntityCategory | None,
) -> None:
    """Test Multilevel Sensor values without a device class schema."""
    await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, sensor_type, scale, metadata_unit
    )

    state = hass.states.get(AIR_TEMPERATURE_SENSOR)
    assert state
    assert state.state == "9.0"
    assert (
        state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT) == expected_unit
    )
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert (
        state.attributes.get(SensorEntityCapabilityAttribute.STATE_CLASS)
        == expected_state_class
    )
    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)
    assert entity_entry
    assert entity_entry.original_name == "Air temperature"
    assert entity_entry.entity_category == expected_entity_category


@pytest.mark.parametrize(
    ("sensor_type", "scale", "expected_disabled_by"),
    [
        pytest.param(
            MultilevelSensorType.RF_SIGNAL_STRENGTH,
            0,
            er.RegistryEntryDisabler.INTEGRATION,
            id="signal_strength_rssi",
        ),
        pytest.param(MultilevelSensorType.TIME, 0, None, id="other_sensor_type"),
    ],
)
@pytest.mark.usefixtures("integration")
async def test_fallback_multilevel_sensor_disabled_by_default(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
    sensor_type: int,
    scale: int,
    expected_disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test which fallback Multilevel Sensor values are disabled by default."""
    await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, sensor_type, scale, None
    )

    entity_entry = entity_registry.async_get(AIR_TEMPERATURE_SENSOR)
    assert entity_entry
    assert entity_entry.disabled_by is expected_disabled_by


@pytest.mark.parametrize(
    ("unique_id_suffix", "entity_id", "device_class"),
    [
        pytest.param(
            "74-49-2-Air temperature",
            "sensor.floor_thermostat_air_temperature",
            SensorDeviceClass.TEMPERATURE,
            id="air_temperature",
        ),
        pytest.param("74-49-3-Time", "sensor.floor_thermostat_time", None, id="time"),
        pytest.param(
            "74-49-2-UNKNOWN (0x00)",
            "sensor.floor_thermostat_unknown_0x00",
            None,
            id="unknown_sensor_type",
        ),
        pytest.param(
            "74-49-3-UNKNOWN (0x00)",
            "sensor.floor_thermostat_unknown_0x00_3",
            None,
            id="unknown_sensor_type_endpoint_3",
        ),
    ],
)
@pytest.mark.usefixtures("climate_heatit_z_trm3_no_value", "integration")
async def test_fallback_multilevel_sensor_discovery(
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    unique_id_suffix: str,
    entity_id: str,
    device_class: SensorDeviceClass | None,
) -> None:
    """Test which Multilevel Sensor values of a node get which sensor."""
    unique_id = f"{client.driver.controller.home_id}.{unique_id_suffix}"
    assert (
        entity_registry.async_get_entity_id(Platform.SENSOR, DOMAIN, unique_id)
        == entity_id
    )
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.original_device_class == device_class


@pytest.mark.usefixtures("climate_heatit_z_trm3_no_value")
async def test_fallback_multilevel_sensor_count(
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
) -> None:
    """Test the number of entities for a node with fallback sensors."""
    # A schema that matches too much or too little changes the number of entities.
    # The node has six Multilevel Sensor sensors: three air temperature sensors,
    # the time sensor and two sensors of unknown type.
    assert (
        len(er.async_entries_for_config_entry(entity_registry, integration.entry_id))
        == 36
    )


async def test_fallback_multilevel_sensor_state_update(
    hass: HomeAssistant,
    climate_heatit_z_trm3_no_value: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a fallback Multilevel Sensor state update."""
    node = climate_heatit_z_trm3_no_value
    entity_id = "sensor.floor_thermostat_time"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "3.2"
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "s"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    node.receive_event(
        Event(
            "value updated",
            {
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Multilevel Sensor",
                    "commandClass": 49,
                    "endpoint": 3,
                    "property": "Time",
                    "newValue": 5,
                    "prevValue": 3.2,
                    "propertyName": "Time",
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "5.0"


@pytest.mark.usefixtures("integration")
async def test_fallback_multilevel_sensor_scale_change_to_fallback(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test a fallback sensor rediscovered with another fallback scale."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, MultilevelSensorType.DISTANCE, 1, "cm"
    )
    entity_id = AIR_TEMPERATURE_SENSOR
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "cm"
    states = _track_states(hass, entity_id)

    node.receive_event(
        _air_temperature_metadata_updated_event(
            node, 0, "m", MultilevelSensorType.DISTANCE
        )
    )
    await hass.async_block_till_done()
    node.receive_event(_air_temperature_value_updated_event(node, 2, 9))
    await hass.async_block_till_done()

    assert states == [STATE_UNAVAILABLE, "2.0"]
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "m"
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes


async def _assert_invalid_scale_sensor_rediscovered_on_valid_scale(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    node: Node,
    prev_value: float,
) -> None:
    """Assert an invalid scale sensor gets its device class with a valid scale."""
    entity_id = AIR_TEMPERATURE_SENSOR
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    state = hass.states.get(entity_id)
    assert state
    old_state = state.state
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes
    states = _track_states(hass, entity_id)

    with patch.object(
        hass.config_entries,
        "async_schedule_reload",
        wraps=hass.config_entries.async_schedule_reload,
    ) as mock_schedule_reload:
        node.receive_event(_air_temperature_metadata_updated_event(node, 0, "°C"))
        await hass.async_block_till_done()
        # Rediscovery waits for the value update that follows the metadata update.
        state = hass.states.get(entity_id)
        assert state
        assert state.state == old_state
        node.receive_event(_air_temperature_value_updated_event(node, 20, prev_value))
        await hass.async_block_till_done()

    mock_schedule_reload.assert_not_called()
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "20.0"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT]
        == UnitOfTemperature.CELSIUS
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.TEMPERATURE
    )
    assert (
        state.attributes[SensorEntityCapabilityAttribute.STATE_CLASS]
        == SensorStateClass.MEASUREMENT
    )
    assert states == [STATE_UNAVAILABLE, "20.0"]


@pytest.mark.usefixtures("integration")
async def test_invalid_scale_added_sensor_rediscovered_on_valid_scale(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test a sensor added with an invalid scale gets a valid scale."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, 1, -1, None
    )

    await _assert_invalid_scale_sensor_rediscovered_on_valid_scale(
        hass, entity_registry, node, 9
    )


async def test_invalid_scale_changed_sensor_rediscovered_on_valid_scale(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    multisensor_6: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a sensor that changed to an invalid scale gets a valid scale again."""
    multisensor_6.receive_event(
        _air_temperature_metadata_updated_event(multisensor_6, 255, None)
    )
    await hass.async_block_till_done()
    multisensor_6.receive_event(
        _air_temperature_value_updated_event(multisensor_6, 68, 9)
    )
    await hass.async_block_till_done()

    await _assert_invalid_scale_sensor_rediscovered_on_valid_scale(
        hass, entity_registry, multisensor_6, 68
    )


@pytest.mark.usefixtures("integration")
async def test_invalid_scale_sensor_no_rediscovery_without_scale_change(
    hass: HomeAssistant,
    client: MagicMock,
    multisensor_6_state: dict[str, Any],
) -> None:
    """Test the invalid scale sensor is not rediscovered for an unchanged scale."""
    node = await _add_multisensor_6_with_air_temperature_metadata(
        hass, client, multisensor_6_state, 1, -1, None
    )
    entity_id = AIR_TEMPERATURE_SENSOR
    states = _track_states(hass, entity_id)

    node.receive_event(_air_temperature_metadata_updated_event(node, -1, None))
    await hass.async_block_till_done()
    node.receive_event(_air_temperature_value_updated_event(node, 20, 9))
    await hass.async_block_till_done()

    # Removing the entity for rediscovery would write an unavailable state in between.
    assert states == ["20.0"]
    state = hass.states.get(entity_id)
    assert state
    assert EntityStateAttribute.UNIT_OF_MEASUREMENT not in state.attributes


CONTROLLER_STATISTICS_ENTITY_PREFIX = "sensor.z_stick_gen5_usb_controller_"
# controller statistics with initial state of 0
CONTROLLER_STATISTICS_SUFFIXES = {
    "successful_messages_tx": 1,
    "successful_messages_rx": 2,
    "messages_dropped_tx": 3,
    "messages_dropped_rx": 4,
    "messages_not_accepted": 5,
    "collisions": 6,
    "missing_acks": 7,
    "timed_out_responses": 8,
    "timed_out_callbacks": 9,
}
# controller statistics with initial state of unknown
CONTROLLER_STATISTICS_SUFFIXES_UNKNOWN = {
    "signal_noise_channel_0": -1,
    "avg_signal_noise_channel_0": -2,
    "signal_noise_channel_1": -3,
    "avg_signal_noise_channel_1": -4,
    "signal_noise_channel_2": -5,
    "avg_signal_noise_channel_2": -6,
    "signal_noise_channel_3": STATE_UNKNOWN,
    "avg_signal_noise_channel_3": STATE_UNKNOWN,
}
NODE_STATISTICS_ENTITY_PREFIX = "sensor.4_in_1_sensor_"
# node statistics with initial state of 0
NODE_STATISTICS_SUFFIXES = {
    "successful_commands_tx": 1,
    "successful_commands_rx": 2,
    "commands_dropped_tx": 3,
    "commands_dropped_rx": 4,
    "timed_out_responses": 5,
}
# node statistics with initial state of unknown
NODE_STATISTICS_SUFFIXES_UNKNOWN = {
    "round_trip_time": 6,
    "signal_strength": 7,
}


async def test_statistics_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zp3111,
    client,
    integration,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test statistics sensors."""

    for prefix, suffixes in (
        (CONTROLLER_STATISTICS_ENTITY_PREFIX, CONTROLLER_STATISTICS_SUFFIXES),
        (CONTROLLER_STATISTICS_ENTITY_PREFIX, CONTROLLER_STATISTICS_SUFFIXES_UNKNOWN),
        (NODE_STATISTICS_ENTITY_PREFIX, NODE_STATISTICS_SUFFIXES),
        (NODE_STATISTICS_ENTITY_PREFIX, NODE_STATISTICS_SUFFIXES_UNKNOWN),
    ):
        for suffix_key in suffixes:
            entry = entity_registry.async_get(f"{prefix}{suffix_key}")
            assert entry, f"Entity {prefix}{suffix_key} not found"
            assert entry.disabled
            assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

            entity_registry.async_update_entity(entry.entity_id, disabled_by=None)

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    for prefix, suffixes, initial_state in (
        (CONTROLLER_STATISTICS_ENTITY_PREFIX, CONTROLLER_STATISTICS_SUFFIXES, "0"),
        (
            CONTROLLER_STATISTICS_ENTITY_PREFIX,
            CONTROLLER_STATISTICS_SUFFIXES_UNKNOWN,
            STATE_UNKNOWN,
        ),
        (NODE_STATISTICS_ENTITY_PREFIX, NODE_STATISTICS_SUFFIXES, "0"),
        (
            NODE_STATISTICS_ENTITY_PREFIX,
            NODE_STATISTICS_SUFFIXES_UNKNOWN,
            STATE_UNKNOWN,
        ),
    ):
        for suffix_key in suffixes:
            entry = entity_registry.async_get(f"{prefix}{suffix_key}")
            assert entry, f"Entity {prefix}{suffix_key} not found"
            assert not entry.disabled
            assert entry.disabled_by is None

            state = hass.states.get(entry.entity_id)
            assert state, f"State for {entry.entity_id} not found"
            assert state.state == initial_state

    # Fire statistics updated for controller
    event = Event(
        "statistics updated",
        {
            "source": "controller",
            "event": "statistics updated",
            "statistics": {
                "messagesTX": 1,
                "messagesRX": 2,
                "messagesDroppedTX": 3,
                "messagesDroppedRX": 4,
                "NAK": 5,
                "CAN": 6,
                "timeoutACK": 7,
                "timeoutResponse": 8,
                "timeoutCallback": 9,
                "backgroundRSSI": {
                    "channel0": {
                        "current": -1,
                        "average": -2,
                    },
                    "channel1": {
                        "current": -3,
                        "average": -4,
                    },
                    "channel2": {
                        "current": -5,
                        "average": -6,
                    },
                    "timestamp": 1681967176510,
                },
            },
        },
    )
    client.driver.controller.receive_event(event)

    # Fire statistics updated event for node
    event = Event(
        "statistics updated",
        {
            "source": "node",
            "event": "statistics updated",
            "nodeId": zp3111.node_id,
            "statistics": {
                "commandsTX": 1,
                "commandsRX": 2,
                "commandsDroppedTX": 3,
                "commandsDroppedRX": 4,
                "timeoutResponse": 5,
                "rtt": 6,
                "rssi": 7,
                "lwr": {
                    "protocolDataRate": 1,
                    "rssi": 1,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "nlwr": {
                    "protocolDataRate": 2,
                    "rssi": 2,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "lastSeen": "2024-01-01T00:00:00+0000",
            },
        },
    )
    zp3111.receive_event(event)

    # Check that states match the statistics from the updates
    for prefix, suffixes in (
        (CONTROLLER_STATISTICS_ENTITY_PREFIX, CONTROLLER_STATISTICS_SUFFIXES),
        (CONTROLLER_STATISTICS_ENTITY_PREFIX, CONTROLLER_STATISTICS_SUFFIXES_UNKNOWN),
        (NODE_STATISTICS_ENTITY_PREFIX, NODE_STATISTICS_SUFFIXES),
        (NODE_STATISTICS_ENTITY_PREFIX, NODE_STATISTICS_SUFFIXES_UNKNOWN),
    ):
        for suffix_key, val in suffixes.items():
            entity_id = f"{prefix}{suffix_key}"
            state = hass.states.get(entity_id)
            assert state
            assert state.state == str(val)

            await hass.services.async_call(
                DOMAIN,
                ZWaveJSService.REFRESH_VALUE,
                {CommonServiceArgument.ENTITY_ID: entity_id},
                blocking=True,
            )
    await hass.async_block_till_done()
    assert caplog.text.count("There is no value to refresh for") == len(
        [
            *CONTROLLER_STATISTICS_SUFFIXES,
            *CONTROLLER_STATISTICS_SUFFIXES_UNKNOWN,
            *NODE_STATISTICS_SUFFIXES,
            *NODE_STATISTICS_SUFFIXES_UNKNOWN,
        ]
    )


async def test_last_seen_statistics_sensors(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, zp3111, client, integration
) -> None:
    """Test last_seen statistics sensors."""
    entity_id = f"{NODE_STATISTICS_ENTITY_PREFIX}last_seen"
    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.disabled
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None  # disabled by default

    entity_registry.async_update_entity(entity_id, disabled_by=None)
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "2024-01-01T12:00:00+00:00"


async def test_rssi_sensor_error(
    hass: HomeAssistant,
    zp3111: Node,
    integration: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test rssi sensor error."""
    entity_id = "sensor.4_in_1_sensor_signal_strength"

    entity_registry.async_update_entity(entity_id, disabled_by=None)

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"

    # Fire statistics updated event for node
    event = Event(
        "statistics updated",
        {
            "source": "node",
            "event": "statistics updated",
            "nodeId": zp3111.node_id,
            "statistics": {
                "commandsTX": 1,
                "commandsRX": 2,
                "commandsDroppedTX": 3,
                "commandsDroppedRX": 4,
                "timeoutResponse": 5,
                "rtt": 6,
                "rssi": 7,  # baseline
                "lwr": {
                    "protocolDataRate": 1,
                    "rssi": 1,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "nlwr": {
                    "protocolDataRate": 2,
                    "rssi": 2,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "lastSeen": "2024-01-01T00:00:00+0000",
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "7"

    event = Event(
        "statistics updated",
        {
            "source": "node",
            "event": "statistics updated",
            "nodeId": zp3111.node_id,
            "statistics": {
                "commandsTX": 1,
                "commandsRX": 2,
                "commandsDroppedTX": 3,
                "commandsDroppedRX": 4,
                "timeoutResponse": 5,
                "rtt": 6,
                "rssi": 125,  # no signal detected
                "lwr": {
                    "protocolDataRate": 1,
                    "rssi": 1,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "nlwr": {
                    "protocolDataRate": 2,
                    "rssi": 2,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "lastSeen": "2024-01-01T00:00:00+0000",
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"

    event = Event(
        "statistics updated",
        {
            "source": "node",
            "event": "statistics updated",
            "nodeId": zp3111.node_id,
            "statistics": {
                "commandsTX": 1,
                "commandsRX": 2,
                "commandsDroppedTX": 3,
                "commandsDroppedRX": 4,
                "timeoutResponse": 5,
                "rtt": 6,
                "rssi": 127,  # not available
                "lwr": {
                    "protocolDataRate": 1,
                    "rssi": 1,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "nlwr": {
                    "protocolDataRate": 2,
                    "rssi": 2,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "lastSeen": "2024-01-01T00:00:00+0000",
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unavailable"

    event = Event(
        "statistics updated",
        {
            "source": "node",
            "event": "statistics updated",
            "nodeId": zp3111.node_id,
            "statistics": {
                "commandsTX": 1,
                "commandsRX": 2,
                "commandsDroppedTX": 3,
                "commandsDroppedRX": 4,
                "timeoutResponse": 5,
                "rtt": 6,
                "rssi": 126,  # receiver saturated
                "lwr": {
                    "protocolDataRate": 1,
                    "rssi": 1,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "nlwr": {
                    "protocolDataRate": 2,
                    "rssi": 2,
                    "repeaters": [],
                    "repeaterRSSI": [],
                    "routeFailedBetween": [],
                },
                "lastSeen": "2024-01-01T00:00:00+0000",
            },
        },
    )
    zp3111.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "unknown"


ENERGY_PRODUCTION_ENTITY_MAP = {
    "energy_production_power": {
        "state": 1.23,
        "attributes": {
            "unit_of_measurement": UnitOfPower.WATT,
            "device_class": SensorDeviceClass.POWER,
            "state_class": SensorStateClass.MEASUREMENT,
        },
    },
    "energy_production_total": {
        "state": 1234.56,
        "attributes": {
            "unit_of_measurement": UnitOfEnergy.WATT_HOUR,
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL_INCREASING,
        },
    },
    "energy_production_today": {
        "state": 123.45,
        "attributes": {
            "unit_of_measurement": UnitOfEnergy.WATT_HOUR,
            "device_class": SensorDeviceClass.ENERGY,
            "state_class": SensorStateClass.TOTAL_INCREASING,
        },
    },
    "energy_production_time": {
        "state": 123456.0,
        "attributes": {
            "unit_of_measurement": UnitOfTime.SECONDS,
            "device_class": SensorDeviceClass.DURATION,
        },
        "missing_attributes": ["state_class"],
    },
}


async def test_energy_production_sensors(
    hass: HomeAssistant, energy_production, client, integration
) -> None:
    """Test sensors for Energy Production CC."""
    for entity_id_suffix, state_data in ENERGY_PRODUCTION_ENTITY_MAP.items():
        state = hass.states.get(f"sensor.node_2_{entity_id_suffix}")
        assert state
        assert state.state == str(state_data["state"])
        for attr, val in state_data["attributes"].items():
            assert state.attributes[attr] == val

        for attr in state_data.get("missing_attributes", []):
            assert attr not in state.attributes


async def test_energy_production_sensor_count(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    energy_production: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the number of Energy Production sensors and their units for a node."""
    unique_id_prefix = (
        f"{client.driver.controller.home_id}.{energy_production.node_id}-144-"
    )
    units = Counter(
        entry.unit_of_measurement
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
        if entry.domain == Platform.SENSOR
        and entry.unique_id.startswith(unique_id_prefix)
    )
    assert units == {
        UnitOfPower.WATT: 1,
        UnitOfEnergy.WATT_HOUR: 2,
        UnitOfTime.SECONDS: 1,
    }


async def test_energy_production_sensor_state_update(
    hass: HomeAssistant,
    energy_production: Node,
    integration: MockConfigEntry,
) -> None:
    """Test an Energy Production sensor state update."""
    entity_id = "sensor.node_2_energy_production_today"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "123.45"

    event = Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": energy_production.node_id,
            "args": {
                "commandClassName": "Energy Production",
                "commandClass": 144,
                "endpoint": 0,
                "property": "value",
                "propertyKey": 2,
                "newValue": 150.5,
                "prevValue": 123.45,
                "propertyName": "value",
                "propertyKeyName": "2",
            },
        },
    )
    energy_production.receive_event(event)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "150.5"


def _energy_production_power_metadata_updated_event(
    node: Node, scale: int, unit: str
) -> Event:
    """Return a metadata updated event for the Energy Production power value."""
    return Event(
        "metadata updated",
        {
            "source": "node",
            "event": "metadata updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Energy Production",
                "commandClass": 144,
                "endpoint": 0,
                "property": "value",
                "propertyKey": 0,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": "Power",
                    "ccSpecific": {"parameter": 0, "scale": scale},
                    "unit": unit,
                },
                "propertyName": "value",
                "propertyKeyName": "0",
                "nodeId": node.node_id,
            },
        },
    )


def _energy_production_power_value_updated_event(
    node: Node, new_value: float, prev_value: float
) -> Event:
    """Return a value updated event for the Energy Production power value."""
    return Event(
        "value updated",
        {
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Energy Production",
                "commandClass": 144,
                "endpoint": 0,
                "property": "value",
                "propertyKey": 0,
                "newValue": new_value,
                "prevValue": prev_value,
                "propertyName": "value",
                "propertyKeyName": "0",
            },
        },
    )


async def test_energy_production_sensor_rediscovered_on_known_scale(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    energy_production: Node,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a sensor removed for an unknown scale comes back with a known scale."""
    entity_id = "sensor.node_2_energy_production_power"
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "1.23"
    states = _track_states(hass, entity_id)

    # No schema matches the unknown scale, so the entity is removed.
    energy_production.receive_event(
        _energy_production_power_metadata_updated_event(energy_production, 1, "unknown")
    )
    await hass.async_block_till_done()
    energy_production.receive_event(
        _energy_production_power_value_updated_event(energy_production, 5, 1.23)
    )
    await hass.async_block_till_done()
    # More updates with the unknown scale don't add an entity.
    energy_production.receive_event(
        _energy_production_power_value_updated_event(energy_production, 6, 5)
    )
    await hass.async_block_till_done()

    assert states == [STATE_UNAVAILABLE]

    energy_production.receive_event(
        _energy_production_power_metadata_updated_event(energy_production, 0, "W")
    )
    await hass.async_block_till_done()
    energy_production.receive_event(
        _energy_production_power_value_updated_event(energy_production, 7.5, 6)
    )
    await hass.async_block_till_done()

    assert states == [STATE_UNAVAILABLE, "7.5"]
    new_entity_entry = entity_registry.async_get(entity_id)
    assert new_entity_entry
    assert new_entity_entry.id == entity_entry.id
    assert new_entity_entry.unique_id == entity_entry.unique_id
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS] == SensorDeviceClass.POWER
    )
    assert "ERROR" not in caplog.text


async def test_energy_production_sensor_rediscovered_after_reinterview(
    hass: HomeAssistant,
    energy_production: Node,
    energy_production_state: dict[str, Any],
    integration: MockConfigEntry,
) -> None:
    """Test a sensor comes back when the scale was unknown during a re-interview."""
    entity_id = "sensor.node_2_energy_production_power"
    energy_production.receive_event(
        _energy_production_power_metadata_updated_event(energy_production, 1, "unknown")
    )
    energy_production.receive_event(
        _energy_production_power_value_updated_event(energy_production, 5, 1.23)
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    energy_production.receive_event(
        Event(
            "interview started",
            {
                "source": "node",
                "event": "interview started",
                "nodeId": energy_production.node_id,
            },
        )
    )
    await hass.async_block_till_done()
    new_state = copy.deepcopy(energy_production_state)
    # The ready event model requires string name and location.
    new_state["name"] = ""
    new_state["location"] = ""
    power_value = new_state["values"][3]
    assert power_value["metadata"]["label"] == "Power"
    power_value["value"] = 5
    power_value["metadata"]["ccSpecific"]["scale"] = 1
    power_value["metadata"]["unit"] = "unknown"
    energy_production.receive_event(
        Event(
            "ready",
            {
                "source": "node",
                "event": "ready",
                "nodeId": energy_production.node_id,
                "nodeState": new_state,
            },
        )
    )
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_UNAVAILABLE

    energy_production.receive_event(
        _energy_production_power_metadata_updated_event(energy_production, 0, "W")
    )
    energy_production.receive_event(
        _energy_production_power_value_updated_event(energy_production, 7.5, 5)
    )
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "7.5"
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfPower.WATT
    )


@pytest.fixture(name="energy_production_hours")
def energy_production_hours_fixture(
    client: MagicMock, energy_production_state: dict[str, Any]
) -> Node:
    """Load the Energy Production node with the total time value in hours."""
    node_state = copy.deepcopy(energy_production_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 144 and value["propertyKey"] == 3
    )
    value["metadata"]["ccSpecific"]["scale"] = 1
    value["metadata"]["unit"] = "hours"
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


async def test_energy_production_time_hours(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    energy_production_hours: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the Energy Production total time sensor with the hours scale."""
    # The hours description has no name, so the entity is named after the value.
    entity_id = "sensor.node_2_total_time"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "123456.0"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == SensorDeviceClass.DURATION
    )
    assert (
        state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == UnitOfTime.HOURS
    )
    assert SensorEntityCapabilityAttribute.STATE_CLASS not in state.attributes

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.unique_id == (
        f"{client.driver.controller.home_id}.2-144-0-value-3"
    )
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


@pytest.fixture(name="energy_production_unknown")
def energy_production_unknown_fixture(
    client: MagicMock,
    energy_production_state: dict[str, Any],
    request: pytest.FixtureRequest,
) -> Node:
    """Load the Energy Production node with an unknown total time scale or parameter."""
    key, unknown = request.param
    node_state = copy.deepcopy(energy_production_state)
    value = next(
        value
        for value in node_state["values"]
        if value["commandClass"] == 144 and value["propertyKey"] == 3
    )
    value["metadata"]["ccSpecific"][key] = unknown
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    "energy_production_unknown",
    [
        pytest.param(("scale", 2), id="unknown_scale"),
        pytest.param(("parameter", 9), id="unknown_parameter"),
    ],
    indirect=True,
)
async def test_energy_production_unknown_scale_or_parameter(
    hass: HomeAssistant,
    client: MagicMock,
    entity_registry: er.EntityRegistry,
    energy_production_unknown: Node,
    integration: MockConfigEntry,
) -> None:
    """Test an unknown scale or parameter gets no entity and logs no error."""
    assert not entity_registry.async_get_entity_id(
        Platform.SENSOR,
        DOMAIN,
        f"{client.driver.controller.home_id}.2-144-0-value-3",
    )
