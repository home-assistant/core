"""Test the Z-Wave JS binary sensor platform."""

from collections.abc import Awaitable, Callable
import copy
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components import automation, script
from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
    EntityStateAttribute,
    Platform,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .common import (
    DISABLED_LEGACY_BINARY_SENSOR,
    ENABLED_LEGACY_BINARY_SENSOR,
    NOTIFICATION_MOTION_BINARY_SENSOR,
    PROPERTY_DOOR_STATUS_BINARY_SENSOR,
    TAMPER_SENSOR,
    NodeDataType,
)

INDICATOR_BINARY_SENSOR = "binary_sensor.this_is_a_fake_device_binary_sensor"


def _add_door_tilt_state_value(node_state: dict[str, Any]) -> dict[str, Any]:
    """Return a node state with a Door tilt state notification value added."""
    updated_state = copy.deepcopy(node_state)
    updated_state["values"].append(
        {
            "commandClass": 113,
            "commandClassName": "Notification",
            "property": "Access Control",
            "propertyKey": "Door tilt state",
            "propertyName": "Access Control",
            "propertyKeyName": "Door tilt state",
            "ccVersion": 8,
            "metadata": {
                "type": "number",
                "readable": True,
                "writeable": False,
                "label": "Door tilt state",
                "ccSpecific": {"notificationType": 6},
                "min": 0,
                "max": 255,
                "states": {
                    "0": "Window/door is not tilted",
                    "1": "Window/door is tilted",
                },
                "stateful": True,
                "secret": False,
            },
            "value": 0,
        }
    )
    return updated_state


def _add_barrier_status_value(node_state: dict[str, Any]) -> dict[str, Any]:
    """Return node state with Barrier status notification added."""
    updated_state = copy.deepcopy(node_state)
    updated_state["values"].append(
        {
            "commandClass": 113,
            "commandClassName": "Notification",
            "property": "Access Control",
            "propertyKey": "Barrier status",
            "propertyName": "Access Control",
            "propertyKeyName": "Barrier status",
            "ccVersion": 8,
            "metadata": {
                "type": "number",
                "readable": True,
                "writeable": False,
                "label": "Barrier status",
                "ccSpecific": {"notificationType": 6},
                "min": 0,
                "max": 255,
                "states": {
                    "0": "idle",
                    "64": "Barrier performing initialization process",
                    "72": "Barrier safety beam obstacle",
                },
                "stateful": True,
                "secret": False,
            },
            "value": 0,
        }
    )
    return updated_state


def _move_notification_values_to_endpoint(
    node_state: dict[str, Any], endpoint: int
) -> dict[str, Any]:
    """Return node state with Notification CC values on new endpoint."""
    updated_state = copy.deepcopy(node_state)
    for value_data in updated_state["values"]:
        if value_data.get("commandClass") == 113:
            value_data["endpoint"] = endpoint
    # Add the target endpoint to the endpoints list with the Notification CC.
    ep0 = updated_state["endpoints"][0]
    updated_state["endpoints"].append(
        {
            "nodeId": ep0["nodeId"],
            "index": endpoint,
            "deviceClass": ep0["deviceClass"],
            "commandClasses": [cc for cc in ep0["commandClasses"] if cc["id"] == 113],
        }
    )
    return updated_state


def _add_lock_state_notification_states(node_state: dict[str, Any]) -> dict[str, Any]:
    """Return a node state with Access Control lock state notification states 1-4."""
    updated_state = copy.deepcopy(node_state)
    for value_data in updated_state["values"]:
        if (
            value_data.get("commandClass") == 113
            and value_data.get("property") == "Access Control"
            and value_data.get("propertyKey") == "Lock state"
        ):
            value_data["metadata"].setdefault("states", {}).update(
                {
                    "1": "Manual lock operation",
                    "2": "Manual unlock operation",
                    "3": "RF lock operation",
                    "4": "RF unlock operation",
                }
            )
            break
    return updated_state


def _add_glass_break_notification_states(
    node_state: dict[str, Any],
) -> dict[str, Any]:
    """Return a node state with Home Security glass break notification states."""
    updated_state = copy.deepcopy(node_state)
    for value_data in updated_state["values"]:
        if (
            value_data.get("commandClass") == 113
            and value_data.get("property") == "Home Security"
        ):
            value_data["metadata"]["states"] = {
                "0": "idle",
                "5": "Glass breakage detected (location provided)",
                "6": "Glass breakage detected",
            }
            break
    return updated_state


def _add_water_valve_notification_values(node_state: NodeDataType) -> NodeDataType:
    """Return a node state with more Water Valve notification values."""
    updated_state = copy.deepcopy(node_state)
    jammed_value = next(
        value_data
        for value_data in updated_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("propertyKey") == "Valve jammed status"
    )
    for property_key, states in (
        ("Master valve operation status", {"0": "Off / Closed", "1": "On / Open"}),
        ("Valve short circuit status", {"0": "idle", "3": "Valve short circuit"}),
        (
            "Master valve short circuit status",
            {"0": "idle", "4": "Master valve short circuit"},
        ),
        # zwave-js replaces the state id with the enum values for these variables.
        (
            "Valve current alarm status",
            {
                "0": "idle",
                "1": "No data",
                "2": "Below low threshold",
                "3": "Above high threshold",
                "4": "Max",
            },
        ),
        ("Master valve current alarm status", {"0": "idle", "4": "Max"}),
        ("Custom valve status", {"0": "idle", "1": "Custom valve state"}),
    ):
        value_data = copy.deepcopy(jammed_value)
        value_data["propertyKey"] = value_data["propertyKeyName"] = property_key
        value_data["metadata"]["label"] = property_key
        value_data["metadata"]["states"] = states
        value_data["value"] = 0
        updated_state["values"].append(value_data)
    return updated_state


def _add_water_alarm_notification_values(node_state: NodeDataType) -> NodeDataType:
    """Return a node state with more Water Alarm notification values."""
    updated_state = copy.deepcopy(node_state)
    sensor_status_value = next(
        value_data
        for value_data in updated_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("property") == "Water Alarm"
        and value_data.get("propertyKey") == "Sensor status"
    )
    for property_key, states in (
        ("Maintenance status", {"0": "idle", "5": "Replace water filter"}),
        # zwave-js replaces the state id with the enum values for these variables.
        (
            "Water flow alarm status",
            {
                "0": "idle",
                "1": "No data",
                "2": "Below low threshold",
                "3": "Above high threshold",
                "4": "Max",
            },
        ),
        (
            "Water pressure alarm status",
            {
                "0": "idle",
                "1": "No data",
                "2": "Below low threshold",
                "3": "Above high threshold",
                "4": "Max",
            },
        ),
        (
            "Water temperature alarm status",
            {
                "0": "idle",
                "1": "No data",
                "2": "Below low threshold",
                "3": "Above high threshold",
            },
        ),
        (
            "Water level alarm status",
            {
                "0": "idle",
                "1": "No data",
                "2": "Below low threshold",
                "3": "Above high threshold",
            },
        ),
        (
            "Pump status",
            {"0": "idle", "10": "Sump pump active", "11": "Sump pump failure"},
        ),
        ("Custom water status", {"0": "idle", "12": "Custom water state"}),
    ):
        value_data = copy.deepcopy(sensor_status_value)
        value_data["propertyKey"] = value_data["propertyKeyName"] = property_key
        value_data["metadata"]["label"] = property_key
        value_data["metadata"]["states"] = states
        value_data["value"] = 0
        updated_state["values"].append(value_data)
    return updated_state


def _add_home_security_notification_values(node_state: NodeDataType) -> NodeDataType:
    """Return a node state with more Home Security notification values and states.

    States 4, 5, 6 and 9 are synthetic: zwave-js reports them as events.
    """
    updated_state = copy.deepcopy(node_state)
    cover_status_value = next(
        value_data
        for value_data in updated_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("property") == "Home Security"
        and value_data.get("propertyKey") == "Cover status"
    )
    for property_key, states in (
        (
            "Sensor status",
            {
                "0": "idle",
                "1": "Intrusion (location provided)",
                "2": "Intrusion",
                "5": "Glass breakage (location provided)",
                "6": "Glass breakage",
            },
        ),
        (
            "Magnetic interference status",
            {"0": "idle", "11": "Magnetic field interference detected"},
        ),
    ):
        value_data = copy.deepcopy(cover_status_value)
        value_data["propertyKey"] = value_data["propertyKeyName"] = property_key
        value_data["metadata"]["label"] = property_key
        value_data["metadata"]["states"] = states
        value_data["value"] = 0
        updated_state["values"].append(value_data)
    cover_status_value["metadata"]["states"]["4"] = "Tampering, invalid code"
    cover_status_value["metadata"]["states"]["9"] = "Tampering, product moved"
    motion_sensor_status_value = next(
        value_data
        for value_data in updated_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("property") == "Home Security"
        and value_data.get("propertyKey") == "Motion sensor status"
    )
    motion_sensor_status_value["metadata"]["states"]["7"] = (
        "Motion detection (location provided)"
    )
    return updated_state


def _add_system_emergency_siren_notification_values(
    node_state: NodeDataType,
) -> NodeDataType:
    """Return a node state with more System, Emergency Alarm and Siren values.

    System states 5 and 7 and the Emergency Alarm value are synthetic:
    zwave-js reports them as events.
    """
    updated_state = copy.deepcopy(node_state)
    hardware_status_value = next(
        value_data
        for value_data in updated_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("property") == "System"
        and value_data.get("propertyKey") == "Hardware status"
    )
    hardware_status_value["metadata"]["states"]["5"] = "Heartbeat"
    hardware_status_value["metadata"]["states"]["7"] = "Emergency shutoff"
    for property_, property_key, notification_type, states in (
        (
            "System",
            "Cover status",
            9,
            {"0": "idle", "6": "Tampering, product cover removed"},
        ),
        (
            "Emergency Alarm",
            "Alarm status",
            10,
            {
                "0": "idle",
                "1": "Contact police",
                "2": "Contact fire service",
                "3": "Contact medical service",
                "254": "Unknown event/state",
            },
        ),
        (
            "Siren",
            "Siren status",
            14,
            {"0": "idle", "1": "Siren active", "254": "Unknown siren state"},
        ),
    ):
        value_data = copy.deepcopy(hardware_status_value)
        value_data["property"] = value_data["propertyName"] = property_
        value_data["propertyKey"] = value_data["propertyKeyName"] = property_key
        value_data["metadata"]["label"] = property_key
        value_data["metadata"]["ccSpecific"]["notificationType"] = notification_type
        value_data["metadata"]["states"] = states
        value_data["value"] = 0
        updated_state["values"].append(value_data)
    return updated_state


def _set_opening_state_metadata_states(
    node_state: dict[str, Any], states: dict[str, str]
) -> dict[str, Any]:
    """Return a node state with updated Opening state metadata states."""
    updated_state = copy.deepcopy(node_state)
    for value_data in updated_state["values"]:
        if (
            value_data.get("commandClass") == 113
            and value_data.get("property") == "Access Control"
            and value_data.get("propertyKey") == "Opening state"
        ):
            value_data["metadata"]["states"] = states
            break
    return updated_state


def _add_co2_and_gas_notification_values(node_state: dict[str, Any]) -> dict[str, Any]:
    """Return a node state with CO2 and Gas alarm notification values added."""
    updated_state = copy.deepcopy(node_state)
    for notification_type, property_, property_key, states in (
        (3, "CO2 Alarm", "Sensor status", {"2": "Carbon dioxide detected"}),
        (
            3,
            "CO2 Alarm",
            "Maintenance status",
            {"4": "Replacement required"},
        ),
        (3, "CO2 Alarm", "Alarm status", {"3": "Carbon dioxide test"}),
        (
            18,
            "Gas alarm",
            "Toxic gas status",
            {"4": "Toxic gas detected"},
        ),
        (18, "Gas alarm", "Maintenance status", {"6": "Replacement required"}),
        (18, "Gas alarm", "Alarm status", {"5": "Gas alarm test"}),
    ):
        updated_state["values"].append(
            {
                "commandClass": 113,
                "commandClassName": "Notification",
                "property": property_,
                "propertyKey": property_key,
                "propertyName": property_,
                "propertyKeyName": property_key,
                "ccVersion": 8,
                "metadata": {
                    "type": "number",
                    "readable": True,
                    "writeable": False,
                    "label": property_key,
                    "ccSpecific": {"notificationType": notification_type},
                    "min": 0,
                    "max": 255,
                    "states": {"0": "idle", **states},
                    "stateful": True,
                    "secret": False,
                },
                "value": 0,
            }
        )
    return updated_state


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.BINARY_SENSOR]


async def test_battery_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    ring_keypad: Node,
    integration: MockConfigEntry,
) -> None:
    """Test boolean battery binary sensors."""
    entity_id = "binary_sensor.keypad_v2_low_battery_level"
    state = hass.states.get(entity_id)

    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.BATTERY
    )

    entity_entry = entity_registry.async_get(entity_id)

    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC

    disabled_binary_sensor_battery_entities = (
        "binary_sensor.keypad_v2_battery_is_disconnected",
        "binary_sensor.keypad_v2_fluid_is_low",
        "binary_sensor.keypad_v2_overheating",
        "binary_sensor.keypad_v2_rechargeable",
        "binary_sensor.keypad_v2_used_as_backup",
    )

    for entity_id in disabled_binary_sensor_battery_entities:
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

    for entity_id in disabled_binary_sensor_battery_entities:
        state = hass.states.get(entity_id)
        assert state
        assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("entity_id", "expected_state"),
    [
        pytest.param(
            "binary_sensor.2nd_floor_sensor_battery_temperature_is_low",
            STATE_UNKNOWN,
            id="battery",
        ),
        pytest.param(
            "binary_sensor.2nd_floor_sensor_general_purpose_state",
            STATE_ON,
            id="sensor_alarm",
        ),
    ],
)
@pytest.mark.usefixtures("zooz_zse44_sensor_alarm", "integration")
async def test_generic_boolean_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    expected_state: str,
) -> None:
    """Test generic Battery CC and Sensor Alarm CC boolean binary sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert EntityStateAttribute.DEVICE_CLASS not in state.attributes

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


async def test_enabled_legacy_sensor(
    hass: HomeAssistant, ecolink_door_sensor, integration
) -> None:
    """Test enabled legacy boolean binary sensor."""
    node = ecolink_door_sensor
    # this node has Notification CC not (fully) implemented
    # so legacy binary sensor should be enabled

    state = hass.states.get(ENABLED_LEGACY_BINARY_SENSOR)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None

    # Test state updates from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 53,
            "args": {
                "commandClassName": "Binary Sensor",
                "commandClass": 48,
                "endpoint": 0,
                "property": "Any",
                "newValue": True,
                "prevValue": False,
                "propertyName": "Any",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(ENABLED_LEGACY_BINARY_SENSOR)
    assert state.state == STATE_ON

    # Test state updates from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 53,
            "args": {
                "commandClassName": "Binary Sensor",
                "commandClass": 48,
                "endpoint": 0,
                "property": "Any",
                "newValue": None,
                "prevValue": True,
                "propertyName": "Any",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(ENABLED_LEGACY_BINARY_SENSOR)
    assert state.state == STATE_UNKNOWN


async def test_disabled_legacy_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, multisensor_6, integration
) -> None:
    """Test disabled legacy boolean binary sensor."""
    # this node has Notification CC implemented so legacy binary
    # sensor should be disabled

    entity_id = DISABLED_LEGACY_BINARY_SENSOR
    state = hass.states.get(entity_id)
    assert state is None
    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.disabled
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    # Test enabling legacy entity
    updated_entry = entity_registry.async_update_entity(
        entry.entity_id, disabled_by=None
    )
    assert updated_entry != entry
    assert updated_entry.disabled is False


async def test_indicator_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    indicator_test: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Indicator CC binary sensor."""
    entity_entry = entity_registry.async_get(INDICATOR_BINARY_SENSOR)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entity_entry.original_device_class is None
    assert hass.states.get(INDICATOR_BINARY_SENSOR) is None

    entity_registry.async_update_entity(INDICATOR_BINARY_SENSOR, disabled_by=None)
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    state = hass.states.get(INDICATOR_BINARY_SENSOR)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "This is a fake device Binary Sensor"
    )

    indicator_test.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": indicator_test.node_id,
                "args": {
                    "commandClassName": "Indicator",
                    "commandClass": 135,
                    "endpoint": 0,
                    "property": "Test",
                    "propertyKey": "Binary Sensor",
                    "newValue": True,
                    "prevValue": False,
                    "propertyName": "Test",
                    "propertyKeyName": "Binary Sensor",
                },
            },
        )
    )

    state = hass.states.get(INDICATOR_BINARY_SENSOR)
    assert state
    assert state.state == STATE_ON


@pytest.fixture(name="generic_boolean_node")
def generic_boolean_node_fixture(request: pytest.FixtureRequest) -> Node:
    """Load the node fixture named by the test parameter."""
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize(
    ("generic_boolean_node", "disabled_by"),
    [
        pytest.param("ecolink_door_sensor", None, id="sensor_binary_enabled"),
        pytest.param(
            "multisensor_6",
            er.RegistryEntryDisabler.INTEGRATION,
            id="sensor_binary_legacy",
        ),
        pytest.param(
            "indicator_test", er.RegistryEntryDisabler.INTEGRATION, id="indicator"
        ),
    ],
    indirect=["generic_boolean_node"],
)
async def test_sensor_binary_and_indicator_sensors_count(
    entity_registry: er.EntityRegistry,
    generic_boolean_node: Node,
    integration: MockConfigEntry,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test the number of Binary Sensor CC and Indicator CC binary sensors."""
    entries = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and any(
            f".{generic_boolean_node.node_id}-{command_class}-" in entry.unique_id
            for command_class in (48, 135)
        )
    ]
    assert len(entries) == 1
    assert entries[0].disabled_by is disabled_by


async def test_notification_sensor(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, multisensor_6, integration
) -> None:
    """Test binary sensor created from Notification CC."""
    state = hass.states.get(NOTIFICATION_MOTION_BINARY_SENSOR)

    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.MOTION
    )

    state = hass.states.get(TAMPER_SENSOR)

    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.TAMPER
    )

    entity_entry = entity_registry.async_get(TAMPER_SENSOR)

    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_glass_break_notification_sensor(
    hass: HomeAssistant,
    client: MagicMock,
    lock_schlage_be469_state: NodeDataType,
) -> None:
    """Test the glass break notification sensor device class."""
    node = Node(
        client,
        _add_glass_break_notification_states(lock_schlage_be469_state),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    glass_break_states = [
        state
        for state in hass.states.async_all(BINARY_SENSOR_DOMAIN)
        if state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.GLASS_BREAK
    ]
    assert len(glass_break_states) == 2
    assert all(state.state == STATE_OFF for state in glass_break_states)


@pytest.mark.parametrize(
    ("entity_id", "device_class"),
    [
        ("binary_sensor.keypad_v2_power_has_been_applied", None),
        (
            "binary_sensor.keypad_v2_ac_mains_re_connected",
            BinarySensorDeviceClass.PLUG,
        ),
    ],
    ids=["power_applied", "mains_re_connected"],
)
@pytest.mark.usefixtures("ring_keypad", "integration")
async def test_power_management_notification_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
) -> None:
    """Test Power Management notification sensors are diagnostic."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.usefixtures("ring_keypad", "integration")
async def test_power_management_mains_disconnected_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the deprecated AC mains disconnected sensor is disabled by default.

    State 3 (AC mains re-connected) is the PLUG sensor, with state 2 (AC mains
    disconnected) as its off state. State 2 also gets its own deprecated entity
    without a device class, kept for backwards compatibility.
    """
    assert hass.states.get(MAINS_DISCONNECTED_SENSOR) is None

    entity_entry = entity_registry.async_get(MAINS_DISCONNECTED_SENSOR)
    assert entity_entry
    assert entity_entry.unique_id == MAINS_DISCONNECTED_UNIQUE_ID
    assert entity_entry.original_name == "AC mains disconnected"
    assert entity_entry.original_device_class is None
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "ring_keypad", "integration"
)
async def test_power_management_mains_disconnected_sensor_enabled(
    hass: HomeAssistant,
) -> None:
    """Test the state of the deprecated AC mains disconnected sensor when enabled."""
    state = hass.states.get(MAINS_DISCONNECTED_SENSOR)
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None


@pytest.mark.usefixtures("zooz_zac36_titan_valve_actuator", "integration")
@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.titan_water_valve_actuator_overheat_detected",
        "binary_sensor.titan_water_valve_actuator_underheat_detected",
    ],
)
async def test_heat_notification_sensor_diagnostic(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
) -> None:
    """Test overheat/underheat is diagnostic for non-heat-relevant device classes."""
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.HEAT
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.usefixtures("climate_heatit_z_trm6", "integration")
async def test_heat_notification_sensor_primary(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test overheat/underheat is primary for heat-relevant generic device classes."""
    entity_id = "binary_sensor.floor_thermostat_overheat_detected"
    state = hass.states.get(entity_id)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.HEAT
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None


async def test_water_valve_notification_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zooz_zac36_titan_valve_actuator: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Water Valve notification sensors."""
    node = zooz_zac36_titan_valve_actuator
    entity_id = "binary_sensor.titan_water_valve_actuator_valve_jammed"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_ON
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.PROBLEM
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC

    valve_operation_entity_id = "binary_sensor.titan_water_valve_actuator_valve"
    state = hass.states.get(valve_operation_entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.OPENING
    )

    entity_entry = entity_registry.async_get(valve_operation_entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.original_name == "Valve"

    # Only the non-idle states of the two Water Valve values get an entity.
    water_valve_entries = [
        reg_entry
        for reg_entry in entity_registry.entities.values()
        if reg_entry.domain == "binary_sensor"
        and reg_entry.platform == "zwave_js"
        and "Water Valve" in reg_entry.unique_id
    ]
    assert len(water_valve_entries) == 2

    for prev_value, new_value, expected_state in ((7, 0, STATE_OFF), (0, 7, STATE_ON)):
        event = Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Water Valve",
                    "propertyKey": "Valve jammed status",
                    "newValue": new_value,
                    "prevValue": prev_value,
                    "propertyName": "Water Valve",
                    "propertyKeyName": "Valve jammed status",
                },
            },
        )
        node.receive_event(event)

        state = hass.states.get(entity_id)
        assert state
        assert state.state == expected_state


@pytest.mark.parametrize(
    ("property_key", "entity_id", "name"),
    [
        pytest.param(
            "Valve operation status",
            "binary_sensor.titan_water_valve_actuator_valve",
            "Valve",
            id="valve",
        ),
        pytest.param(
            "Master valve operation status",
            "binary_sensor.titan_water_valve_actuator_main_valve",
            "Main valve",
            id="master_valve",
        ),
    ],
)
@pytest.mark.parametrize(
    ("initial_value", "initial_state", "new_value", "expected_state"),
    [
        pytest.param(0, STATE_OFF, 1, STATE_ON, id="open"),
        pytest.param(1, STATE_ON, 0, STATE_OFF, id="closed"),
        # A value outside the metadata states, e.g. after a re-interview.
        pytest.param(1, STATE_ON, 204, STATE_UNKNOWN, id="invalid"),
        pytest.param(204, STATE_UNKNOWN, 1, STATE_ON, id="valid_after_invalid"),
    ],
)
async def test_water_valve_operation_sensor_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    zooz_zac36_titan_valve_actuator_state: NodeDataType,
    property_key: str,
    entity_id: str,
    name: str,
    initial_value: int,
    initial_state: str,
    new_value: int,
    expected_state: str,
) -> None:
    """Test the Water Valve operation sensor states."""
    node = Node(
        client,
        _add_water_valve_notification_values(zooz_zac36_titan_valve_actuator_state),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.original_name == name

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "Water Valve",
                "propertyKey": property_key,
                "newValue": initial_value,
                "prevValue": 0,
                "propertyName": "Water Valve",
                "propertyKeyName": property_key,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == initial_state

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "Water Valve",
                "propertyKey": property_key,
                "newValue": new_value,
                "prevValue": initial_value,
                "propertyName": "Water Valve",
                "propertyKeyName": property_key,
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state


@pytest.mark.parametrize(
    ("entity_id", "device_class", "entity_category"),
    [
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_valve_short_circuit",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="short_circuit",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_master_valve_short_circuit",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="master_short_circuit",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_main_valve",
            BinarySensorDeviceClass.OPENING,
            None,
            id="master_valve_operation",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_no_data",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="current_alarm_no_data",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_below_low_threshold",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="current_alarm_below_low_threshold",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_above_high_threshold",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="current_alarm_above_high_threshold",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_max",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="current_alarm_max",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_max_2",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="master_current_alarm_max",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_custom_valve_state",
            None,
            EntityCategory.DIAGNOSTIC,
            id="catch_all",
        ),
    ],
)
async def test_water_valve_notification_sensor_other_values(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    zooz_zac36_titan_valve_actuator_state: NodeDataType,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
    entity_category: EntityCategory | None,
) -> None:
    """Test Water Valve short circuit, current alarm and unknown value sensors."""
    node = Node(
        client,
        _add_water_valve_notification_values(zooz_zac36_titan_valve_actuator_state),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category == entity_category

    # Overlapping schemas would create entities with the same unique ID.
    assert "does not generate unique IDs" not in caplog.text


@pytest.mark.usefixtures("wallmote_central_scene", "integration")
async def test_power_management_battery_charging_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test Power Management battery charging notification sensor."""
    entity_id = "binary_sensor.mbr_wallmote_quad_battery_is_charging"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.BATTERY_CHARGING
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize(
    ("entity_id", "device_class"),
    [
        ("binary_sensor.mbr_wallmote_quad_battery_is_fully_charged", None),
        (
            "binary_sensor.mbr_wallmote_quad_charge_battery_soon",
            BinarySensorDeviceClass.BATTERY,
        ),
        (
            "binary_sensor.mbr_wallmote_quad_charge_battery_now",
            BinarySensorDeviceClass.BATTERY,
        ),
    ],
    ids=["fully_charged", "charge_soon", "charge_now"],
)
@pytest.mark.usefixtures("wallmote_central_scene", "integration")
async def test_power_management_battery_level_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
) -> None:
    """Test Power Management battery level notification sensors are diagnostic."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.smart_switch_7_over_current_detected",
        "binary_sensor.smart_switch_7_over_load_detected",
    ],
    ids=["over_current", "over_load"],
)
@pytest.mark.usefixtures("aeotec_smart_switch_7", "integration")
async def test_power_management_safety_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
) -> None:
    """Test Power Management power status notification sensors use safety class."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.SAFETY
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize(
    "entity_id",
    [
        "binary_sensor.touchscreen_deadbolt_replace_battery_soon",
        "binary_sensor.touchscreen_deadbolt_replace_battery_now",
    ],
    ids=["replace_soon", "replace_now"],
)
@pytest.mark.usefixtures("lock_schlage_be469", "integration")
async def test_power_management_battery_maintenance_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
) -> None:
    """Test Power Management battery maintenance notification sensors use battery class."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.BATTERY
    )

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC


async def test_notification_off_state(
    hass: HomeAssistant,
    lock_popp_electric_strike_lock_control: Node,
) -> None:
    """Test the description off_state attribute of certain notification sensors."""
    node = lock_popp_electric_strike_lock_control
    # Remove all other values except the door state value.
    node.values = {
        value_id: value
        for value_id, value in node.values.items()
        if value_id == "62-113-0-Access Control-Door state"
    }

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    door_states = [
        state
        for state in hass.states.async_all("binary_sensor")
        if state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.DOOR
    ]

    # Only one entity should be created for the Door state notification states.
    assert len(door_states) == 1

    state = door_states[0]
    assert state
    assert state.entity_id == "binary_sensor.node_62_window_door_is_open"


async def test_property_sensor_door_status(
    hass: HomeAssistant, lock_august_pro, integration
) -> None:
    """Test property binary sensor with sensor mapping (doorStatus)."""
    node = lock_august_pro

    state = hass.states.get(PROPERTY_DOOR_STATUS_BINARY_SENSOR)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )

    # open door
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "doorStatus",
                "newValue": "open",
                "prevValue": "closed",
                "propertyName": "doorStatus",
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(PROPERTY_DOOR_STATUS_BINARY_SENSOR)
    assert state
    assert state.state == STATE_ON

    # close door
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "doorStatus",
                "newValue": "closed",
                "prevValue": "open",
                "propertyName": "doorStatus",
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(PROPERTY_DOOR_STATUS_BINARY_SENSOR)
    assert state
    assert state.state == STATE_OFF

    # door state unknown
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 6,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "doorStatus",
                "newValue": None,
                "prevValue": "open",
                "propertyName": "doorStatus",
            },
        },
    )
    node.receive_event(event)
    state = hass.states.get(PROPERTY_DOOR_STATUS_BINARY_SENSOR)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.fixture(name="door_lock_node")
def door_lock_node_fixture(request: pytest.FixtureRequest) -> Node:
    """Load the node fixture named by the test parameter."""
    return request.getfixturevalue(request.param)


@pytest.mark.parametrize(
    ("door_lock_node", "entity_id", "expected_state"),
    [
        pytest.param(
            "lock_august_pro",
            PROPERTY_DOOR_STATUS_BINARY_SENSOR,
            STATE_OFF,
            id="august_asl03",
        ),
        pytest.param(
            "lock_schlage_be469",
            "binary_sensor.touchscreen_deadbolt_the_current_status_of_the_door",
            STATE_ON,
            id="schlage_be469",
        ),
        pytest.param(
            "lock_id_lock_as_id150",
            "binary_sensor.z_wave_module_for_id_lock_150_and_101_the_current_status_of_the_door",
            STATE_OFF,
            id="id_lock_as_id150",
        ),
        pytest.param(
            "lock_popp_electric_strike_lock_control",
            "binary_sensor.node_62_the_current_status_of_the_door",
            STATE_OFF,
            id="popp_electric_strike",
        ),
        pytest.param(
            "lock_home_connect_620",
            "binary_sensor.shed_door_lock_the_current_status_of_the_door",
            STATE_ON,
            id="home_connect_620",
        ),
    ],
    indirect=["door_lock_node"],
)
async def test_door_lock_door_status_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    door_lock_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    expected_state: str,
) -> None:
    """Test the Door Lock CC door status binary sensor and its count per node."""
    entries = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and f".{door_lock_node.node_id}-98-" in entry.unique_id
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.entity_id == entity_id
    assert entry.unique_id.endswith(f".{door_lock_node.node_id}-98-0-doorStatus")
    assert entry.original_device_class == BinarySensorDeviceClass.DOOR
    assert entry.entity_category is None
    assert entry.disabled_by is None
    assert entry.unit_of_measurement is None

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )


async def test_opening_state_creates_open_binary_sensor(
    hass: HomeAssistant,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test Opening state creates the Open binary sensor."""
    # The eHandle fixture has a Binary Sensor CC value for tilt, which we
    # want to ignore in the assertion below
    state = copy.deepcopy(hoppe_ehandle_connectsense_state)
    state["values"] = [
        v
        for v in state["values"]
        if v.get("commandClass") != 48  # Binary Sensor CC
    ]
    node = Node(client, state)
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    open_state = hass.states.get("binary_sensor.ehandle_connectsense")
    assert open_state is not None
    assert open_state.state == STATE_OFF
    assert (
        open_state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )

    assert hass.states.get("binary_sensor.ehandle_connectsense_tilt") is None


async def test_opening_state_disables_legacy_window_door_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test Opening state disables legacy Access Control window/door sensors."""
    node = Node(
        client,
        _add_door_tilt_state_value(hoppe_ehandle_connectsense_state),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    legacy_entries = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == "binary_sensor"
        and entry.platform == "zwave_js"
        and (
            entry.original_name
            in {
                "Window/door is open",
                "Window/door is closed",
                "Window/door is open in regular position",
                "Window/door is open in tilt position",
            }
            or (
                entry.original_name == "Window/door is tilted"
                and entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            )
        )
    ]

    assert len(legacy_entries) == 7
    assert all(
        entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        for entry in legacy_entries
    )
    assert all(hass.states.get(entry.entity_id) is None for entry in legacy_entries)

    open_state = hass.states.get("binary_sensor.ehandle_connectsense")
    assert open_state is not None
    assert open_state.state == STATE_OFF
    assert (
        open_state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )


async def test_opening_state_binary_sensors_with_tilted(
    hass: HomeAssistant,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test Opening state creates Open and Tilt binary sensors when supported."""
    node = Node(
        client,
        _set_opening_state_metadata_states(
            hoppe_ehandle_connectsense_state,
            {"0": "Closed", "1": "Open", "2": "Tilted"},
        ),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    open_entity_id = "binary_sensor.ehandle_connectsense"
    tilted_entity_id = "binary_sensor.ehandle_connectsense_tilt"

    open_state = hass.states.get(open_entity_id)
    tilted_state = hass.states.get(tilted_entity_id)
    assert open_state is not None
    assert tilted_state is not None
    assert (
        open_state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )
    assert EntityStateAttribute.DEVICE_CLASS not in tilted_state.attributes
    assert open_state.state == STATE_OFF
    assert tilted_state.state == STATE_OFF

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Access Control",
                    "propertyKey": "Opening state",
                    "newValue": 1,
                    "prevValue": 0,
                    "propertyName": "Access Control",
                    "propertyKeyName": "Opening state",
                },
            },
        )
    )
    await hass.async_block_till_done()

    assert hass.states.get(open_entity_id).state == STATE_ON
    assert hass.states.get(tilted_entity_id).state == STATE_OFF

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Access Control",
                    "propertyKey": "Opening state",
                    "newValue": 2,
                    "prevValue": 1,
                    "propertyName": "Access Control",
                    "propertyKeyName": "Opening state",
                },
            },
        )
    )
    await hass.async_block_till_done()

    assert hass.states.get(open_entity_id).state == STATE_ON
    assert hass.states.get(tilted_entity_id).state == STATE_ON


async def test_opening_state_tilted_appears_via_metadata_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test tilt binary sensor is added without recreating the main entity."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    open_entity_id = "binary_sensor.ehandle_connectsense"
    tilted_entity_id = "binary_sensor.ehandle_connectsense_tilt"
    open_entry = entity_registry.async_get(open_entity_id)
    assert open_entry is not None

    assert hass.states.get(open_entity_id) is not None
    assert hass.states.get(tilted_entity_id) is None

    node.receive_event(
        Event(
            "metadata updated",
            {
                "source": "node",
                "event": "metadata updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Access Control",
                    "propertyKey": "Opening state",
                    "propertyName": "Access Control",
                    "propertyKeyName": "Opening state",
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "label": "Opening state",
                        "ccSpecific": {"notificationType": 6},
                        "min": 0,
                        "max": 255,
                        "states": {
                            "0": "Closed",
                            "1": "Open",
                            "2": "Tilted",
                        },
                        "stateful": True,
                        "secret": False,
                    },
                },
            },
        )
    )
    await hass.async_block_till_done()

    assert hass.states.get(open_entity_id) is not None
    tilted_state = hass.states.get(tilted_entity_id)
    assert tilted_state is not None
    assert entity_registry.async_get(open_entity_id) == open_entry


async def test_reenabled_legacy_door_state_entity_follows_opening_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test a re-enabled legacy Door state entity derives state from Opening state."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    legacy_entry = next(
        entry
        for entry in entity_registry.entities.values()
        if entry.platform == "zwave_js"
        and entry.original_name == "Window/door is open in tilt position"
    )

    entity_registry.async_update_entity(legacy_entry.entity_id, disabled_by=None)
    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    state = hass.states.get(legacy_entry.entity_id)
    assert state
    assert state.state == STATE_OFF

    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Access Control",
                    "propertyKey": "Opening state",
                    "newValue": 2,
                    "prevValue": 0,
                    "propertyName": "Access Control",
                    "propertyKeyName": "Opening state",
                },
            },
        )
    )

    state = hass.states.get(legacy_entry.entity_id)
    assert state
    assert state.state == STATE_ON


async def test_legacy_door_state_entities_follow_opening_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test all legacy door state entities correctly derive state from Opening state."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Re-enable all 6 legacy door state entities.
    legacy_names = {
        "Window/door is open",
        "Window/door is closed",
        "Window/door is open in regular position",
        "Window/door is open in tilt position",
    }
    legacy_entries = [
        e
        for e in entity_registry.entities.values()
        if e.domain == "binary_sensor"
        and e.platform == "zwave_js"
        and e.original_name in legacy_names
    ]
    assert len(legacy_entries) == 6
    for legacy_entry in legacy_entries:
        entity_registry.async_update_entity(legacy_entry.entity_id, disabled_by=None)

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # With Opening state = 0 (Closed), all "open" entities should be OFF and
    # all "closed" entities should be ON.
    open_entries = [
        e for e in legacy_entries if e.original_name == "Window/door is open"
    ]
    closed_entries = [
        e for e in legacy_entries if e.original_name == "Window/door is closed"
    ]
    open_regular_entries = [
        e
        for e in legacy_entries
        if e.original_name == "Window/door is open in regular position"
    ]
    open_tilt_entries = [
        e
        for e in legacy_entries
        if e.original_name == "Window/door is open in tilt position"
    ]

    for e in open_entries + open_regular_entries + open_tilt_entries:
        state = hass.states.get(e.entity_id)
        assert state, f"{e.entity_id} should have a state"
        assert state.state == STATE_OFF, (
            f"{e.entity_id} ({e.original_name}) should be OFF when Opening state=Closed"
        )
    for e in closed_entries:
        state = hass.states.get(e.entity_id)
        assert state, f"{e.entity_id} should have a state"
        assert state.state == STATE_ON, (
            f"{e.entity_id} ({e.original_name}) should be ON when Opening state=Closed"
        )

    # Update Opening state to 1 (Open).
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": "Access Control",
                    "propertyKey": "Opening state",
                    "newValue": 1,
                    "prevValue": 0,
                    "propertyName": "Access Control",
                    "propertyKeyName": "Opening state",
                },
            },
        )
    )
    await hass.async_block_till_done()

    # All "open" entities should now be ON, "closed" OFF, "tilt" OFF.
    for e in open_entries + open_regular_entries:
        state = hass.states.get(e.entity_id)
        assert state, f"{e.entity_id} should have a state"
        assert state.state == STATE_ON, (
            f"{e.entity_id} ({e.original_name}) should be ON when Opening state=Open"
        )
    for e in closed_entries + open_tilt_entries:
        state = hass.states.get(e.entity_id)
        assert state, f"{e.entity_id} should have a state"
        assert state.state == STATE_OFF, (
            f"{e.entity_id} ({e.original_name}) should be OFF when Opening state=Open"
        )


async def test_legacy_door_state_non_zero_endpoint(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test legacy door state entities work when notification values are on endpoint 1.

    Regression test for https://github.com/home-assistant/core/issues/166365.
    """
    state = _move_notification_values_to_endpoint(
        hoppe_ehandle_connectsense_state, endpoint=1
    )
    node = Node(client, state)
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Legacy door state entities should still be discovered and disabled by default
    # (because the Opening state value exists on the same endpoint).
    legacy_names = {
        "Window/door is open",
        "Window/door is closed",
        "Window/door is open in regular position",
        "Window/door is open in tilt position",
    }
    legacy_entries = [
        e
        for e in entity_registry.entities.values()
        if e.domain == "binary_sensor"
        and e.platform == "zwave_js"
        and e.original_name in legacy_names
    ]
    assert len(legacy_entries) == 6

    # Re-enable them to verify they can be initialized without errors.
    for legacy_entry in legacy_entries:
        entity_registry.async_update_entity(legacy_entry.entity_id, disabled_by=None)

    async_fire_time_changed(
        hass,
        dt_util.utcnow() + timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1),
    )
    await hass.async_block_till_done()

    # All entities should have a valid state (no assertion errors during init).
    for e in legacy_entries:
        state = hass.states.get(e.entity_id)
        assert state is not None, f"{e.entity_id} should have a state"
        assert state.state != STATE_UNKNOWN, (
            f"{e.entity_id} ({e.original_name}) should not be unknown"
        )


async def test_access_control_lock_state_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    lock_august_asl03_state,
) -> None:
    """Test Access Control lock state notification from new schemas."""
    node = Node(client, _add_lock_state_notification_states(lock_august_asl03_state))
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    lock_state_entities = [
        state
        for state in hass.states.async_all("binary_sensor")
        if state.attributes.get(EntityStateAttribute.DEVICE_CLASS)
        == BinarySensorDeviceClass.LOCK
    ]
    assert len(lock_state_entities) == 4
    assert all(state.state == STATE_OFF for state in lock_state_entities)

    jammed_entry = next(
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == "binary_sensor"
        and entry.platform == "zwave_js"
        and entry.original_name == "Lock jammed"
    )
    assert jammed_entry.original_device_class == BinarySensorDeviceClass.PROBLEM
    assert jammed_entry.entity_category == EntityCategory.DIAGNOSTIC

    jammed_state = hass.states.get(jammed_entry.entity_id)
    assert jammed_state
    assert jammed_state.state == STATE_OFF


async def test_access_control_catch_all_with_opening_state_present(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client,
    hoppe_ehandle_connectsense_state,
) -> None:
    """Test unrelated Access Control values found with Opening state."""
    node = Node(
        client,
        _add_barrier_status_value(hoppe_ehandle_connectsense_state),
    )
    client.driver.controller.nodes[node.node_id] = node

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The two non-idle barrier states should each become a diagnostic binary sensor
    barrier_entries = [
        reg_entry
        for reg_entry in entity_registry.entities.values()
        if reg_entry.domain == "binary_sensor"
        and reg_entry.platform == "zwave_js"
        and reg_entry.entity_category == EntityCategory.DIAGNOSTIC
        and reg_entry.original_name
        and "barrier" in reg_entry.original_name.lower()
    ]
    assert len(barrier_entries) == 2, (
        "Expected 2 barrier status sensors, got"
        f" {[e.original_name for e in barrier_entries]}"
    )
    for reg_entry in barrier_entries:
        state = hass.states.get(reg_entry.entity_id)
        assert state is not None
        assert state.state == STATE_OFF


async def test_config_parameter_binary_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000,
    integration,
) -> None:
    """Test config parameter binary sensor is created."""
    binary_sensor_entity_id = "binary_sensor.adc_t3000_system_configuration_override"
    entity_entry = entity_registry.async_get(binary_sensor_entity_id)
    assert entity_entry
    assert entity_entry.disabled
    assert entity_entry.entity_category == EntityCategory.DIAGNOSTIC

    updated_entry = entity_registry.async_update_entity(
        binary_sensor_entity_id, disabled_by=None
    )
    assert updated_entry != entity_entry
    assert updated_entry.disabled is False

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(binary_sensor_entity_id)
    assert state
    assert state.state == STATE_OFF


async def test_smoke_co_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    zcombo_smoke_co_alarm: Node,
    integration: MockConfigEntry,
) -> None:
    """Test smoke and CO notification sensors with diagnostic states."""
    # Test smoke alarm sensor
    smoke_sensor = "binary_sensor.zcombo_g_smoke_co_alarm_smoke_detected"
    state = hass.states.get(smoke_sensor)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.SMOKE
    )
    entity_entry = entity_registry.async_get(smoke_sensor)
    assert entity_entry
    assert entity_entry.entity_category != EntityCategory.DIAGNOSTIC

    # Test smoke alarm diagnostic sensor
    smoke_diagnostic = "binary_sensor.zcombo_g_smoke_co_alarm_smoke_alarm_test"
    state = hass.states.get(smoke_diagnostic)
    assert state
    assert state.state == STATE_OFF
    entity_entry = entity_registry.async_get(smoke_diagnostic)
    assert entity_entry
    assert entity_entry.entity_category == EntityCategory.DIAGNOSTIC

    # Test CO alarm sensor
    co_sensor = "binary_sensor.zcombo_g_smoke_co_alarm_carbon_monoxide_detected"
    state = hass.states.get(co_sensor)
    assert state
    assert state.state == STATE_OFF
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.CO
    )
    entity_entry = entity_registry.async_get(co_sensor)
    assert entity_entry
    assert entity_entry.entity_category != EntityCategory.DIAGNOSTIC

    # Test diagnostic entities
    entity_ids = [
        "binary_sensor.zcombo_g_smoke_co_alarm_smoke_alarm_test",
        "binary_sensor.zcombo_g_smoke_co_alarm_alarm_silenced",
        "binary_sensor.zcombo_g_smoke_co_alarm_replacement_required_end_of_life",
        "binary_sensor.zcombo_g_smoke_co_alarm_alarm_silenced_2",
        "binary_sensor.zcombo_g_smoke_co_alarm_system_hardware_failure",
        "binary_sensor.zcombo_g_smoke_co_alarm_low_battery_level",
    ]
    for entity_id in entity_ids:
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry
        assert entity_entry.entity_category == EntityCategory.DIAGNOSTIC

    # Test that no idle states are created as entities
    entity_id = "binary_sensor.zcombo_g_smoke_co_alarm_idle"
    state = hass.states.get(entity_id)
    assert state is None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is None

    # Test state updates for smoke alarm
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 3,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "Smoke Alarm",
                "propertyKey": "Sensor status",
                "newValue": 2,
                "prevValue": 0,
                "propertyName": "Smoke Alarm",
                "propertyKeyName": "Sensor status",
            },
        },
    )
    zcombo_smoke_co_alarm.receive_event(event)
    await hass.async_block_till_done()  # Wait for state change to be processed
    # Get a fresh state after the sleep
    state = hass.states.get(smoke_sensor)
    assert state is not None, "Smoke sensor state should not be None"
    assert state.state == STATE_ON, (
        f"Expected smoke sensor state to be 'on', got '{state.state}'"
    )

    # Test state updates for CO alarm
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 3,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "CO Alarm",
                "propertyKey": "Sensor status",
                "newValue": 2,
                "prevValue": 0,
                "propertyName": "CO Alarm",
                "propertyKeyName": "Sensor status",
            },
        },
    )
    zcombo_smoke_co_alarm.receive_event(event)
    await hass.async_block_till_done()  # Wait for state change to be processed
    # Get a fresh state after the sleep
    state = hass.states.get(co_sensor)
    assert state is not None, "CO sensor state should not be None"
    assert state.state == STATE_ON, (
        f"Expected CO sensor state to be 'on', got '{state.state}'"
    )

    # Test diagnostic state updates for smoke alarm
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": 3,
            "args": {
                "commandClassName": "Notification",
                "commandClass": 113,
                "endpoint": 0,
                "property": "Smoke Alarm",
                "propertyKey": "Alarm status",
                "newValue": 3,
                "prevValue": 0,
                "propertyName": "Smoke Alarm",
                "propertyKeyName": "Alarm status",
            },
        },
    )
    zcombo_smoke_co_alarm.receive_event(event)
    await hass.async_block_till_done()  # Wait for state change to be processed
    # Get a fresh state after the sleep
    state = hass.states.get(smoke_diagnostic)
    assert state is not None, "Smoke diagnostic state should not be None"
    assert state.state == STATE_ON, (
        f"Expected smoke diagnostic state to be 'on', got '{state.state}'"
    )


@pytest.fixture(name="zcombo_co2_gas_alarm")
def zcombo_co2_gas_alarm_fixture(
    client: MagicMock, zcombo_smoke_co_alarm_state: NodeDataType
) -> Node:
    """Load ZCombo-G Smoke/CO Alarm node with CO2 and Gas alarm values added."""
    node = Node(
        client, _add_co2_and_gas_notification_values(zcombo_smoke_co_alarm_state)
    )
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("entity_id", "device_class", "entity_category"),
    [
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_carbon_monoxide_detected",
            BinarySensorDeviceClass.CO,
            None,
            id="co_detected",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_replacement_required_end_of_life",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="co_replacement_required_end_of_life",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_alarm_silenced_2",
            None,
            EntityCategory.DIAGNOSTIC,
            id="co_alarm_silenced",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_carbon_dioxide_detected",
            BinarySensorDeviceClass.GAS,
            None,
            id="co2_detected",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_replacement_required",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="co2_replacement_required",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_carbon_dioxide_test",
            None,
            EntityCategory.DIAGNOSTIC,
            id="co2_test",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_toxic_gas_detected",
            BinarySensorDeviceClass.GAS,
            None,
            id="gas_detected",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_replacement_required_2",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="gas_replacement_required",
        ),
        pytest.param(
            "binary_sensor.zcombo_g_smoke_co_alarm_gas_alarm_test",
            None,
            EntityCategory.DIAGNOSTIC,
            id="gas_alarm_test",
        ),
    ],
)
@pytest.mark.usefixtures("zcombo_co2_gas_alarm", "integration")
async def test_co_co2_gas_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
    entity_category: EntityCategory | None,
) -> None:
    """Test CO, CO2 and Gas alarm notification sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is entity_category
    assert entity_entry.disabled_by is None


@pytest.mark.usefixtures("zcombo_co2_gas_alarm", "integration")
async def test_co_co2_gas_notification_sensors_count(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that only non-idle states create CO, CO2 and Gas alarm entities."""
    assert (
        len(
            [
                entry
                for entry in entity_registry.entities.values()
                if entry.domain == BINARY_SENSOR_DOMAIN
                and any(
                    f"-113-0-{property_}-" in entry.unique_id
                    for property_ in ("CO Alarm", "CO2 Alarm", "Gas alarm")
                )
            ]
        )
        == 9
    )


@pytest.mark.parametrize(
    ("property_", "property_key", "new_value", "entity_id"),
    [
        pytest.param(
            "CO2 Alarm",
            "Sensor status",
            2,
            "binary_sensor.zcombo_g_smoke_co_alarm_carbon_dioxide_detected",
            id="co2_detected",
        ),
        pytest.param(
            "Gas alarm",
            "Toxic gas status",
            4,
            "binary_sensor.zcombo_g_smoke_co_alarm_toxic_gas_detected",
            id="gas_detected",
        ),
    ],
)
async def test_co2_gas_notification_sensors_state_update(
    hass: HomeAssistant,
    zcombo_co2_gas_alarm: Node,
    integration: MockConfigEntry,
    property_: str,
    property_key: str,
    new_value: int,
    entity_id: str,
) -> None:
    """Test CO2 and Gas alarm notification sensors turn on for their state."""
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    zcombo_co2_gas_alarm.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": zcombo_co2_gas_alarm.node_id,
                "args": {
                    "commandClassName": "Notification",
                    "commandClass": 113,
                    "endpoint": 0,
                    "property": property_,
                    "propertyKey": property_key,
                    "newValue": new_value,
                    "prevValue": 0,
                    "propertyName": property_,
                    "propertyKeyName": property_key,
                },
            },
        )
    )
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_ON


@pytest.fixture(name="zooz_zac36_water_alarm")
def zooz_zac36_water_alarm_fixture(
    client: MagicMock, zooz_zac36_titan_valve_actuator_state: NodeDataType
) -> Node:
    """Load Zooz ZAC36 Titan valve actuator node with more Water Alarm values."""
    node = Node(
        client,
        _add_water_alarm_notification_values(zooz_zac36_titan_valve_actuator_state),
    )
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("entity_id", "device_class", "entity_category"),
    [
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_water_leak_detected",
            BinarySensorDeviceClass.MOISTURE,
            None,
            id="water_leak_detected",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_no_data",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="water_flow_alarm_no_data",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_below_low_threshold",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="water_flow_alarm_below_low_threshold",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_max_2",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="water_pressure_alarm_max",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_above_high_threshold_3",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="water_temperature_alarm_above_high_threshold",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_below_low_threshold_4",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="water_level_alarm_below_low_threshold",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_sump_pump_active",
            BinarySensorDeviceClass.RUNNING,
            None,
            id="sump_pump_active",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_sump_pump_failure",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="sump_pump_failure",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_replace_water_filter",
            None,
            EntityCategory.DIAGNOSTIC,
            id="replace_water_filter",
        ),
        pytest.param(
            "binary_sensor.titan_water_valve_actuator_custom_water_state",
            None,
            EntityCategory.DIAGNOSTIC,
            id="unknown_variable",
        ),
    ],
)
@pytest.mark.usefixtures("zooz_zac36_water_alarm", "integration")
async def test_water_alarm_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
    entity_category: EntityCategory | None,
) -> None:
    """Test Water Alarm notification sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is entity_category
    assert entity_entry.disabled_by is None


@pytest.mark.usefixtures("zooz_zac36_water_alarm", "integration")
async def test_water_alarm_notification_sensors_count(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that only non-idle states create Water Alarm entities."""
    assert (
        len(
            [
                entry
                for entry in entity_registry.entities.values()
                if entry.domain == BINARY_SENSOR_DOMAIN
                and "-113-0-Water Alarm-" in entry.unique_id
            ]
        )
        == 19
    )


@pytest.mark.parametrize(
    ("property_key", "new_value", "entity_id"),
    [
        pytest.param(
            "Sensor status",
            2,
            "binary_sensor.titan_water_valve_actuator_water_leak_detected",
            id="water_leak_detected",
        ),
        pytest.param(
            "Water pressure alarm status",
            1,
            "binary_sensor.titan_water_valve_actuator_no_data_2",
            id="water_pressure_alarm_no_data",
        ),
        pytest.param(
            "Pump status",
            11,
            "binary_sensor.titan_water_valve_actuator_sump_pump_failure",
            id="sump_pump_failure",
        ),
    ],
)
async def test_water_alarm_notification_sensors_state_update(
    hass: HomeAssistant,
    zooz_zac36_water_alarm: Node,
    integration: MockConfigEntry,
    property_key: str,
    new_value: int,
    entity_id: str,
) -> None:
    """Test Water Alarm notification sensors turn on and off for their state."""
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    for prev_value, value, expected_state in (
        (0, new_value, STATE_ON),
        (new_value, 0, STATE_OFF),
    ):
        zooz_zac36_water_alarm.receive_event(
            Event(
                type="value updated",
                data={
                    "source": "node",
                    "event": "value updated",
                    "nodeId": zooz_zac36_water_alarm.node_id,
                    "args": {
                        "commandClassName": "Notification",
                        "commandClass": 113,
                        "endpoint": 0,
                        "property": "Water Alarm",
                        "propertyKey": property_key,
                        "newValue": value,
                        "prevValue": prev_value,
                        "propertyName": "Water Alarm",
                        "propertyKeyName": property_key,
                    },
                },
            )
        )
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id))
        assert state.state == expected_state


@pytest.fixture(name="multisensor_6_home_security")
def multisensor_6_home_security_fixture(
    client: MagicMock, multisensor_6_state: NodeDataType
) -> Node:
    """Load Aeotec Multisensor 6 node with more Home Security values."""
    node = Node(client, _add_home_security_notification_values(multisensor_6_state))
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("entity_id", "device_class", "entity_category", "expected_state"),
    [
        pytest.param(
            "binary_sensor.multisensor_6_intrusion_location_provided",
            BinarySensorDeviceClass.SAFETY,
            None,
            STATE_OFF,
            id="intrusion_location_provided",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_intrusion",
            BinarySensorDeviceClass.SAFETY,
            None,
            STATE_OFF,
            id="intrusion",
        ),
        pytest.param(
            TAMPER_SENSOR,
            BinarySensorDeviceClass.TAMPER,
            EntityCategory.DIAGNOSTIC,
            STATE_OFF,
            id="tampering_product_cover_removed",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_tampering_invalid_code",
            BinarySensorDeviceClass.TAMPER,
            EntityCategory.DIAGNOSTIC,
            STATE_OFF,
            id="tampering_invalid_code",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_tampering_product_moved",
            BinarySensorDeviceClass.TAMPER,
            EntityCategory.DIAGNOSTIC,
            STATE_OFF,
            id="tampering_product_moved",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_glass_breakage_location_provided",
            BinarySensorDeviceClass.GLASS_BREAK,
            None,
            STATE_OFF,
            id="glass_breakage_location_provided",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_glass_breakage",
            BinarySensorDeviceClass.GLASS_BREAK,
            None,
            STATE_OFF,
            id="glass_breakage",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_motion_detection_location_provided",
            BinarySensorDeviceClass.MOTION,
            None,
            STATE_OFF,
            id="motion_detection_location_provided",
        ),
        pytest.param(
            NOTIFICATION_MOTION_BINARY_SENSOR,
            BinarySensorDeviceClass.MOTION,
            None,
            STATE_ON,
            id="motion_detection",
        ),
        pytest.param(
            "binary_sensor.multisensor_6_magnetic_field_interference_detected",
            None,
            None,
            STATE_OFF,
            id="magnetic_field_interference_detected",
        ),
    ],
)
@pytest.mark.usefixtures("multisensor_6_home_security", "integration")
async def test_home_security_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
    entity_category: EntityCategory | None,
    expected_state: str,
) -> None:
    """Test Home Security notification sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is entity_category
    assert entity_entry.disabled_by is None


@pytest.mark.usefixtures("multisensor_6_home_security", "integration")
async def test_home_security_notification_sensors_count(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that only non-idle states create Home Security entities."""
    assert sorted(
        entry.unique_id.rpartition("-113-0-Home Security-")[2]
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and "-113-0-Home Security-" in entry.unique_id
    ) == [
        "Cover status.3",
        "Cover status.4",
        "Cover status.9",
        "Magnetic interference status.11",
        "Motion sensor status.7",
        "Motion sensor status.8",
        "Sensor status.1",
        "Sensor status.2",
        "Sensor status.5",
        "Sensor status.6",
    ]


@pytest.mark.parametrize(
    ("property_key", "new_value", "entity_id"),
    [
        pytest.param(
            "Sensor status",
            2,
            "binary_sensor.multisensor_6_intrusion",
            id="intrusion",
        ),
        pytest.param(
            "Magnetic interference status",
            11,
            "binary_sensor.multisensor_6_magnetic_field_interference_detected",
            id="magnetic_field_interference_detected",
        ),
    ],
)
async def test_home_security_notification_sensors_state_update(
    hass: HomeAssistant,
    multisensor_6_home_security: Node,
    integration: MockConfigEntry,
    property_key: str,
    new_value: int,
    entity_id: str,
) -> None:
    """Test Home Security notification sensors turn on and off for their state."""
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    for prev_value, value, expected_state in (
        (0, new_value, STATE_ON),
        (new_value, 0, STATE_OFF),
    ):
        multisensor_6_home_security.receive_event(
            Event(
                type="value updated",
                data={
                    "source": "node",
                    "event": "value updated",
                    "nodeId": multisensor_6_home_security.node_id,
                    "args": {
                        "commandClassName": "Notification",
                        "commandClass": 113,
                        "endpoint": 0,
                        "property": "Home Security",
                        "propertyKey": property_key,
                        "newValue": value,
                        "prevValue": prev_value,
                        "propertyName": "Home Security",
                        "propertyKeyName": property_key,
                    },
                },
            )
        )
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id))
        assert state.state == expected_state


@pytest.fixture(name="climate_adc_t3000_system_emergency_siren")
def climate_adc_t3000_system_emergency_siren_fixture(
    client: MagicMock, climate_adc_t3000_state: NodeDataType
) -> Node:
    """Load ADC-T3000 node with more System, Emergency Alarm and Siren values."""
    node = Node(
        client, _add_system_emergency_siren_notification_values(climate_adc_t3000_state)
    )
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("entity_id", "device_class", "entity_category"),
    [
        pytest.param(
            "binary_sensor.adc_t3000_system_hardware_failure",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="system_hardware_failure",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_system_software_failure_with_failure_code",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="system_software_failure_with_failure_code",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_tampering_product_cover_removed",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="system_tampering_product_cover_removed",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_emergency_shutoff",
            BinarySensorDeviceClass.PROBLEM,
            EntityCategory.DIAGNOSTIC,
            id="system_emergency_shutoff",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_heartbeat",
            None,
            None,
            id="system_catch_all",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_contact_police",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="emergency_contact_police",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_contact_medical_service",
            BinarySensorDeviceClass.PROBLEM,
            None,
            id="emergency_contact_medical_service",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_unknown_event_state",
            None,
            None,
            id="emergency_catch_all",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_siren_active",
            BinarySensorDeviceClass.SOUND,
            None,
            id="siren_active",
        ),
        pytest.param(
            "binary_sensor.adc_t3000_unknown_siren_state",
            None,
            None,
            id="siren_catch_all",
        ),
    ],
)
@pytest.mark.usefixtures("climate_adc_t3000_system_emergency_siren", "integration")
async def test_system_emergency_siren_notification_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    entity_id: str,
    device_class: BinarySensorDeviceClass | None,
    entity_category: EntityCategory | None,
) -> None:
    """Test System, Emergency Alarm and Siren notification sensors."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class

    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is entity_category
    assert entity_entry.disabled_by is None


@pytest.mark.usefixtures("climate_adc_t3000_system_emergency_siren", "integration")
async def test_system_emergency_siren_notification_sensors_count(
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that only non-idle states create System, Emergency and Siren entities."""
    assert sorted(
        entry.unique_id.partition("-113-0-")[2]
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and any(
            f"-113-0-{property_}-" in entry.unique_id
            for property_ in ("System", "Emergency Alarm", "Siren")
        )
    ) == [
        "Emergency Alarm-Alarm status.1",
        "Emergency Alarm-Alarm status.2",
        "Emergency Alarm-Alarm status.254",
        "Emergency Alarm-Alarm status.3",
        "Siren-Siren status.1",
        "Siren-Siren status.254",
        "System-Cover status.6",
        "System-Hardware status.1",
        "System-Hardware status.3",
        "System-Hardware status.5",
        "System-Hardware status.7",
        "System-Software status.2",
        "System-Software status.4",
    ]


@pytest.mark.parametrize(
    ("property_", "property_key", "new_value", "entity_id"),
    [
        pytest.param(
            "System",
            "Hardware status",
            7,
            "binary_sensor.adc_t3000_emergency_shutoff",
            id="system_emergency_shutoff",
        ),
        pytest.param(
            "Emergency Alarm",
            "Alarm status",
            2,
            "binary_sensor.adc_t3000_contact_fire_service",
            id="emergency_contact_fire_service",
        ),
        pytest.param(
            "Siren",
            "Siren status",
            1,
            "binary_sensor.adc_t3000_siren_active",
            id="siren_active",
        ),
    ],
)
async def test_system_emergency_siren_notification_sensors_state_update(
    hass: HomeAssistant,
    climate_adc_t3000_system_emergency_siren: Node,
    integration: MockConfigEntry,
    property_: str,
    property_key: str,
    new_value: int,
    entity_id: str,
) -> None:
    """Test System, Emergency and Siren sensors turn on and off for their state."""
    node = climate_adc_t3000_system_emergency_siren
    assert (state := hass.states.get(entity_id))
    assert state.state == STATE_OFF

    for prev_value, value, expected_state in (
        (0, new_value, STATE_ON),
        (new_value, 0, STATE_OFF),
    ):
        node.receive_event(
            Event(
                type="value updated",
                data={
                    "source": "node",
                    "event": "value updated",
                    "nodeId": node.node_id,
                    "args": {
                        "commandClassName": "Notification",
                        "commandClass": 113,
                        "endpoint": 0,
                        "property": property_,
                        "propertyKey": property_key,
                        "newValue": value,
                        "prevValue": prev_value,
                        "propertyName": property_,
                        "propertyKeyName": property_key,
                    },
                },
            )
        )
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id))
        assert state.state == expected_state


@pytest.fixture(name="climate_adc_t3000_weather_alarm")
def climate_adc_t3000_weather_alarm_fixture(
    client: MagicMock, climate_adc_t3000_state: NodeDataType
) -> Node:
    """Load ADC-T3000 node with a Weather Alarm notification value."""
    node_state = copy.deepcopy(climate_adc_t3000_state)
    value_data = copy.deepcopy(
        next(
            value_data
            for value_data in node_state["values"]
            if value_data.get("commandClass") == 113
            and value_data.get("property") == "System"
            and value_data.get("propertyKey") == "Hardware status"
        )
    )
    value_data["property"] = value_data["propertyName"] = "Weather Alarm"
    value_data["propertyKey"] = value_data["propertyKeyName"] = "Moisture status"
    value_data["metadata"]["label"] = "Moisture status"
    value_data["metadata"]["ccSpecific"]["notificationType"] = 16
    value_data["metadata"]["states"] = {"0": "idle", "2": "Moisture alarm"}
    node_state["values"].append(value_data)
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.usefixtures("climate_adc_t3000_weather_alarm", "integration")
async def test_generic_notification_type_weather_alarm(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the generic catch-all for a notification type without own schemas."""
    entity_id = "binary_sensor.adc_t3000_moisture_alarm"
    assert [
        entry.unique_id.partition("-113-0-")[2]
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and "-113-0-Weather Alarm-" in entry.unique_id
    ] == ["Weather Alarm-Moisture status.2"]

    state = hass.states.get(entity_id)
    assert state
    assert state.state == STATE_OFF
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.entity_category is None
    assert entity_entry.disabled_by is None


GENERIC_NOTIFICATION_TYPES = {
    11: "Clock",
    12: "Appliance",
    13: "Home Health",
    16: "Weather Alarm",
    17: "Irrigation",
    19: "Pest Control",
    20: "Light Sensor",
    21: "Water Quality Monitoring",
    22: "Home Monitoring",
    # A type unknown to zwave_js_server
    23: "Unknown",
}


@pytest.fixture(name="climate_adc_t3000_generic_notifications")
def climate_adc_t3000_generic_notifications_fixture(
    client: MagicMock, climate_adc_t3000_state: NodeDataType
) -> Node:
    """Load ADC-T3000 node with a value for each notification type without schemas."""
    node_state = copy.deepcopy(climate_adc_t3000_state)
    base_value_data = next(
        value_data
        for value_data in node_state["values"]
        if value_data.get("commandClass") == 113
        and value_data.get("property") == "System"
        and value_data.get("propertyKey") == "Hardware status"
    )
    for notification_type, property_ in GENERIC_NOTIFICATION_TYPES.items():
        value_data = copy.deepcopy(base_value_data)
        value_data["property"] = value_data["propertyName"] = property_
        value_data["propertyKey"] = value_data["propertyKeyName"] = "Test status"
        value_data["metadata"]["label"] = "Test status"
        value_data["metadata"]["ccSpecific"]["notificationType"] = notification_type
        value_data["metadata"]["states"] = {
            "0": "idle",
            "2": f"{property_} state two",
            "3": f"{property_} state three",
        }
        value_data["value"] = 0
        node_state["values"].append(value_data)
    # A value without states is not a binary sensor.
    value_data = copy.deepcopy(base_value_data)
    value_data["property"] = value_data["propertyName"] = "Clock"
    value_data["propertyKey"] = value_data["propertyKeyName"] = "No states"
    value_data["metadata"]["label"] = "No states"
    value_data["metadata"]["ccSpecific"]["notificationType"] = 11
    del value_data["metadata"]["states"]
    value_data["value"] = 0
    node_state["values"].append(value_data)
    # A stateless value is an event entity, not a binary sensor.
    value_data = copy.deepcopy(base_value_data)
    value_data["property"] = value_data["propertyName"] = "Pest Control"
    value_data["propertyKey"] = value_data["propertyKeyName"] = "Stateless"
    value_data["metadata"]["label"] = "Stateless"
    value_data["metadata"]["ccSpecific"]["notificationType"] = 19
    value_data["metadata"]["states"] = {"0": "idle", "2": "Stateless event"}
    value_data["metadata"]["stateful"] = False
    value_data["value"] = None
    node_state["values"].append(value_data)
    node = Node(client, node_state)
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize("platforms", [[Platform.BINARY_SENSOR, Platform.EVENT]])
async def test_generic_notification_type_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000_generic_notifications: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the generic catch-all for every notification type without schemas."""
    node = climate_adc_t3000_generic_notifications
    for property_ in GENERIC_NOTIFICATION_TYPES.values():
        entries = sorted(
            (
                entry
                for entry in entity_registry.entities.values()
                if entry.domain == BINARY_SENSOR_DOMAIN
                and f"-113-0-{property_}-Test status." in entry.unique_id
            ),
            key=lambda entry: entry.unique_id,
        )
        # One binary sensor per state, except idle.
        assert [entry.unique_id.rpartition(".")[2] for entry in entries] == [
            "2",
            "3",
        ]
        for entry in entries:
            assert entry.original_device_class is None
            assert entry.entity_category is None
            assert entry.disabled_by is None
            assert entry.unit_of_measurement is None
            assert (state := hass.states.get(entry.entity_id))
            assert state.state == STATE_OFF
        assert [entry.original_name for entry in entries] == [
            f"{property_} state two",
            f"{property_} state three",
        ]

    assert not [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == BINARY_SENSOR_DOMAIN
        and "-113-0-Clock-No states" in entry.unique_id
    ]
    assert [
        entry.domain
        for entry in entity_registry.entities.values()
        if "-113-0-Pest Control-Stateless" in entry.unique_id
    ] == ["event"]

    entity_id_two = "binary_sensor.adc_t3000_pest_control_state_two"
    entity_id_three = "binary_sensor.adc_t3000_pest_control_state_three"
    for prev_value, value, expected_two, expected_three in (
        (0, 3, STATE_OFF, STATE_ON),
        (3, 2, STATE_ON, STATE_OFF),
        (2, 0, STATE_OFF, STATE_OFF),
    ):
        node.receive_event(
            Event(
                type="value updated",
                data={
                    "source": "node",
                    "event": "value updated",
                    "nodeId": node.node_id,
                    "args": {
                        "commandClassName": "Notification",
                        "commandClass": 113,
                        "endpoint": 0,
                        "property": "Pest Control",
                        "propertyKey": "Test status",
                        "newValue": value,
                        "prevValue": prev_value,
                        "propertyName": "Pest Control",
                        "propertyKeyName": "Test status",
                    },
                },
            )
        )
        await hass.async_block_till_done()

        assert (state := hass.states.get(entity_id_two))
        assert state.state == expected_two
        assert (state := hass.states.get(entity_id_three))
        assert state.state == expected_three


async def test_hoppe_ehandle_connectsense(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    hoppe_ehandle_connectsense: Node,
    integration: MockConfigEntry,
) -> None:
    """Test Hoppe eHandle ConnectSense tilt sensor is discovered as a window sensor."""
    entity_id = "binary_sensor.ehandle_connectsense_window_door_is_tilted"
    state = hass.states.get(entity_id)
    assert state is not None, (
        "Window/door is tilted sensor should be enabled by default"
    )
    assert state.state == STATE_OFF

    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.original_name == "Window/door is tilted"
    assert entry.original_device_class == BinarySensorDeviceClass.WINDOW
    assert entry.disabled_by is None, "Entity should be enabled by default"


async def test_legacy_door_open_state_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test an open-state legacy entity creates the open-state repair issue."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-113-0-Access Control-Door state.22",
        suggested_object_id="ehandle_connectsense_window_door_is_open",
        original_name="Window/door is open",
    )
    entity_id = entity_entry.entity_id

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is None
    )

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_legacy_door_open_state"
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_placeholders["entity_id"] == entity_id
    assert issue.translation_placeholders["entity_name"] == "Window/door is open"
    assert (
        issue.translation_placeholders["replacement_entity_id"]
        == "binary_sensor.ehandle_connectsense"
    )
    assert "test" in issue.translation_placeholders["items"]

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is None
    )


async def test_legacy_door_tilt_state_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test a tilt-state legacy entity creates the tilt-state repair issue."""
    node = Node(
        client,
        _set_opening_state_metadata_states(
            hoppe_ehandle_connectsense_state,
            {"0": "Closed", "1": "Open", "2": "Tilted"},
        ),
    )
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-113-0-Access Control-Door state.5633",
        suggested_object_id="ehandle_connectsense_window_door_is_open_in_tilt_position",
        original_name="Window/door is open in tilt position",
    )
    entity_id = entity_entry.entity_id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(
        DOMAIN, f"deprecated_legacy_door_tilt_state.{entity_id}"
    )
    assert issue is not None
    assert issue.translation_key == "deprecated_legacy_door_tilt_state"
    assert issue.translation_placeholders["entity_id"] == entity_id
    assert (
        issue.translation_placeholders["entity_name"]
        == "Window/door is open in tilt position"
    )
    assert (
        issue.translation_placeholders["replacement_entity_id"]
        == "binary_sensor.ehandle_connectsense_tilt"
    )
    assert "test" in issue.translation_placeholders["items"]


async def test_legacy_door_open_state_no_repair_issue_when_disabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test no repair issue is created when the legacy entity is disabled."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-113-0-Access Control-Door state.22",
        suggested_object_id="ehandle_connectsense_window_door_is_open",
        original_name="Window/door is open",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION,
    )
    entity_id = entity_entry.entity_id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is None
    )


async def test_legacy_closed_door_state_does_not_create_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test closed-state legacy entities are excluded from repair issues."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-113-0-Access Control-Door state.23",
        suggested_object_id="ehandle_connectsense_window_door_is_closed",
        original_name="Window/door is closed",
    )
    entity_id = entity_entry.entity_id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is None
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_tilt_state.{entity_id}"
        )
        is None
    )


async def test_hoppe_custom_tilt_sensor_no_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test no repair issue for the custom Binary Sensor CC tilt entity."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-48-0-Tilt",
        suggested_object_id="ehandle_connectsense_window_door_is_tilted",
        original_name="Window/door is tilted",
    )
    entity_id = entity_entry.entity_id

    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_tilt_state.{entity_id}"
        )
        is None
    )


async def test_legacy_door_open_state_stale_repair_issue_cleaned_up(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    hoppe_ehandle_connectsense_state: NodeDataType,
) -> None:
    """Test stale open-state repair issues are deleted when no references remain."""
    node = Node(client, hoppe_ehandle_connectsense_state)
    client.driver.controller.nodes[node.node_id] = node
    home_id = client.driver.controller.home_id

    entity_entry = entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.20-113-0-Access Control-Door state.22",
        suggested_object_id="ehandle_connectsense_window_door_is_open",
        original_name="Window/door is open",
    )
    entity_id = entity_entry.entity_id

    async_create_issue(
        hass,
        DOMAIN,
        f"deprecated_legacy_door_open_state.{entity_id}",
        is_fixable=False,
        is_persistent=False,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_legacy_door_open_state",
        translation_placeholders={
            "entity_id": entity_id,
            "entity_name": "Window/door is open",
            "replacement_entity_id": "binary_sensor.ehandle_connectsense",
            "items": "- [test](/config/automation/edit/test_automation)",
        },
    )
    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is not None
    )

    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert (
        issue_registry.async_get_issue(
            DOMAIN, f"deprecated_legacy_door_open_state.{entity_id}"
        )
        is None
    )


MAINS_DISCONNECTED_SENSOR = "binary_sensor.keypad_v2_ac_mains_disconnected"
MAINS_RE_CONNECTED_SENSOR = "binary_sensor.keypad_v2_ac_mains_re_connected"
MAINS_STATUS_VALUE_ID = "4-113-0-Power Management-Mains status"
MAINS_DISCONNECTED_UNIQUE_ID = f"3245146787.{MAINS_STATUS_VALUE_ID}.2"
MAINS_DISCONNECTED_ISSUE_ID = (
    f"deprecated_mains_disconnected.{MAINS_DISCONNECTED_SENSOR}"
)


def _set_mains_status_metadata_states(
    node_state: dict[str, Any], states: dict[str, str]
) -> dict[str, Any]:
    """Return a node state with updated Mains status metadata states."""
    updated_state = copy.deepcopy(node_state)
    for value_data in updated_state["values"]:
        if (
            value_data.get("commandClass") == 113
            and value_data.get("property") == "Power Management"
            and value_data.get("propertyKey") == "Mains status"
        ):
            value_data["metadata"]["states"] = states
            break
    return updated_state


def _register_mains_entities(
    entity_registry: er.EntityRegistry,
    entry: MockConfigEntry,
    home_id: int,
    *,
    disabled_by: er.RegistryEntryDisabler | None = None,
) -> None:
    """Register the mains entities as they exist for users upgrading."""
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.{MAINS_STATUS_VALUE_ID}.2",
        config_entry=entry,
        suggested_object_id="keypad_v2_ac_mains_disconnected",
        original_name="AC mains disconnected",
        disabled_by=disabled_by,
    )
    entity_registry.async_get_or_create(
        BINARY_SENSOR_DOMAIN,
        DOMAIN,
        f"{home_id}.{MAINS_STATUS_VALUE_ID}.3",
        config_entry=entry,
        suggested_object_id="keypad_v2_ac_mains_re_connected",
        original_name="AC mains re-connected",
    )


async def _setup_automation(hass: HomeAssistant, entity_id: str) -> None:
    """Set up an automation that references the entity."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "id": "test_automation",
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {
                    "action": "automation.turn_on",
                    "target": {"entity_id": "automation.test_automation"},
                },
            }
        },
    )


async def _setup_no_reference(hass: HomeAssistant, entity_id: str) -> None:
    """Set up nothing that references the entity."""


async def _setup_automation_without_id(hass: HomeAssistant, entity_id: str) -> None:
    """Set up an automation without an ID, so it has no registry entry."""
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": "test",
                "trigger": {"platform": "state", "entity_id": entity_id},
                "action": {"delay": 0},
            }
        },
    )


async def _setup_script(hass: HomeAssistant, entity_id: str) -> None:
    """Set up a script that references the entity."""
    assert await async_setup_component(
        hass,
        script.DOMAIN,
        {
            script.DOMAIN: {
                "test_script": {
                    "alias": "test script",
                    "sequence": [
                        {
                            "condition": "state",
                            "entity_id": entity_id,
                            "state": "on",
                        }
                    ],
                }
            }
        },
    )


def _add_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add the Z-Wave JS config entry."""
    entry = MockConfigEntry(domain=DOMAIN, data={"url": "ws://test.org"})
    entry.add_to_hass(hass)
    return entry


async def _setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the Z-Wave JS config entry."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("setup_reference", "expected_items"),
    [
        pytest.param(
            _setup_automation,
            "- [test](/config/automation/edit/test_automation)",
            id="automation",
        ),
        pytest.param(
            _setup_automation_without_id,
            "- automation.test",
            id="automation_without_id",
        ),
        pytest.param(
            _setup_script,
            "- [test script](/config/script/edit/test_script)",
            id="script",
        ),
    ],
)
async def test_mains_disconnected_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    ring_keypad_state: NodeDataType,
    setup_reference: Callable[[HomeAssistant, str], Awaitable[None]],
    expected_items: str,
) -> None:
    """Test a used mains disconnected entity creates a repair issue."""
    node = Node(client, ring_keypad_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = _add_entry(hass)
    _register_mains_entities(entity_registry, entry, client.driver.controller.home_id)
    await setup_reference(hass, MAINS_DISCONNECTED_SENSOR)

    await _setup_entry(hass, entry)

    state = hass.states.get(MAINS_DISCONNECTED_SENSOR)
    assert state
    assert state.state == STATE_ON
    issue = issue_registry.async_get_issue(DOMAIN, MAINS_DISCONNECTED_ISSUE_ID)
    assert issue is not None
    assert issue.severity is IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.is_persistent is False
    assert issue.breaks_in_ha_version == "2027.7.0"
    assert issue.translation_key == "deprecated_mains_disconnected"
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_placeholders == {
        "entity_id": MAINS_DISCONNECTED_SENSOR,
        "entity_name": "AC mains disconnected",
        "replacement_entity_id": MAINS_RE_CONNECTED_SENSOR,
        "items": expected_items,
    }


@pytest.mark.parametrize(
    ("disabled_by", "setup_reference"),
    [
        pytest.param(er.RegistryEntryDisabler.USER, _setup_automation, id="disabled"),
        pytest.param(None, _setup_no_reference, id="not_referenced"),
    ],
)
async def test_mains_disconnected_no_repair_issue(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    ring_keypad_state: NodeDataType,
    disabled_by: er.RegistryEntryDisabler | None,
    setup_reference: Callable[[HomeAssistant, str], Awaitable[None]],
) -> None:
    """Test no repair issue is created when the entity is disabled or unused."""
    node = Node(client, ring_keypad_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = _add_entry(hass)
    _register_mains_entities(
        entity_registry,
        entry,
        client.driver.controller.home_id,
        disabled_by=disabled_by,
    )
    await setup_reference(hass, MAINS_DISCONNECTED_SENSOR)

    await _setup_entry(hass, entry)

    assert issue_registry.async_get_issue(DOMAIN, MAINS_DISCONNECTED_ISSUE_ID) is None


async def test_mains_disconnected_no_repair_issue_without_replacement(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    ring_keypad_state: NodeDataType,
) -> None:
    """Test no repair issue is created when the replacement entity is gone."""
    node = Node(client, ring_keypad_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = _add_entry(hass)
    _register_mains_entities(entity_registry, entry, client.driver.controller.home_id)
    await _setup_automation(hass, MAINS_DISCONNECTED_SENSOR)
    hass.set_state(CoreState.not_running)

    await _setup_entry(hass, entry)
    # The check runs once Home Assistant has started.
    entity_registry.async_remove(MAINS_RE_CONNECTED_SENSOR)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, MAINS_DISCONNECTED_ISSUE_ID) is None


@pytest.mark.parametrize(
    ("disabled_by", "setup_reference"),
    [
        pytest.param(er.RegistryEntryDisabler.USER, _setup_automation, id="disabled"),
        pytest.param(None, _setup_no_reference, id="reference_removed"),
    ],
)
async def test_mains_disconnected_stale_repair_issue_deleted(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    ring_keypad_state: NodeDataType,
    disabled_by: er.RegistryEntryDisabler | None,
    setup_reference: Callable[[HomeAssistant, str], Awaitable[None]],
) -> None:
    """Test a stale repair issue is deleted on the next start."""
    node = Node(client, ring_keypad_state)
    client.driver.controller.nodes[node.node_id] = node
    entry = _add_entry(hass)
    _register_mains_entities(
        entity_registry,
        entry,
        client.driver.controller.home_id,
        disabled_by=disabled_by,
    )
    await setup_reference(hass, MAINS_DISCONNECTED_SENSOR)
    async_create_issue(
        hass,
        DOMAIN,
        MAINS_DISCONNECTED_ISSUE_ID,
        is_fixable=False,
        is_persistent=False,
        severity=IssueSeverity.WARNING,
        translation_key="deprecated_mains_disconnected",
        translation_placeholders={
            "entity_id": MAINS_DISCONNECTED_SENSOR,
            "entity_name": "AC mains disconnected",
            "replacement_entity_id": MAINS_RE_CONNECTED_SENSOR,
            "items": "- [test](/config/automation/edit/test_automation)",
        },
    )

    await _setup_entry(hass, entry)

    assert issue_registry.async_get_issue(DOMAIN, MAINS_DISCONNECTED_ISSUE_ID) is None


async def test_mains_disconnected_without_re_connected_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
    client: MagicMock,
    ring_keypad_state: NodeDataType,
) -> None:
    """Test the mains disconnected entity is not deprecated without state 3."""
    node = Node(
        client,
        _set_mains_status_metadata_states(
            ring_keypad_state,
            {"2": "AC mains disconnected", "4": "Surge detected"},
        ),
    )
    client.driver.controller.nodes[node.node_id] = node
    await _setup_automation(hass, MAINS_DISCONNECTED_SENSOR)

    await _setup_entry(hass, _add_entry(hass))

    state = hass.states.get(MAINS_DISCONNECTED_SENSOR)
    assert state
    assert state.state == STATE_ON
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) is None
    entity_entry = entity_registry.async_get(MAINS_DISCONNECTED_SENSOR)
    assert entity_entry
    assert entity_entry.unique_id == MAINS_DISCONNECTED_UNIQUE_ID
    assert entity_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert entity_entry.disabled_by is None
    assert hass.states.get(MAINS_RE_CONNECTED_SENSOR) is None
    assert issue_registry.async_get_issue(DOMAIN, MAINS_DISCONNECTED_ISSUE_ID) is None


ZSE43_VIBRATION_SENSOR = "binary_sensor.tilt_shock_xs_sensor_vibration"


@pytest.mark.usefixtures("zooz_zse43", "integration")
async def test_zooz_zse43_vibration_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the ZSE43 cover-removed notification is exposed as a vibration sensor."""
    state = hass.states.get(ZSE43_VIBRATION_SENSOR)
    assert state
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.VIBRATION
    )
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Tilt Shock XS Sensor Vibration"
    )

    entity_entry = entity_registry.async_get(ZSE43_VIBRATION_SENSOR)
    assert entity_entry
    assert entity_entry.original_name == "Vibration"
    assert entity_entry.entity_category is None
