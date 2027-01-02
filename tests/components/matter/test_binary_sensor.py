"""Test Matter binary sensors."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from chip.clusters import Objects as clusters
from matter_server.client.models.node import MatterNode
from matter_server.common.models import EventType
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.matter import DOMAIN
from homeassistant.components.matter.binary_sensor import (
    DISCOVERY_SCHEMAS as BINARY_SENSOR_SCHEMAS,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
    EntityCategory,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

from .common import (
    EVSE_V2X_ATTRIBUTES,
    set_node_attribute,
    set_node_attribute_and_notify,
    snapshot_matter_entities,
    trigger_subscription_callback,
)

BATTERY_ALERT_ENTITY_ID = "binary_sensor.smoke_sensor_battery_alert"
BATTERY_ALERT_UNIQUE_ID = (
    "00000000000004D2-000000000000000B-MatterNodeDevice-1-"
    "SmokeCoAlarmBatteryAlertSensor-92-3"
)
BATTERY_ALERT_ISSUE_ID = f"deprecated_entity_{BATTERY_ALERT_UNIQUE_ID}"
BRIDGED_BATTERY_ALERT_UNIQUE_ID = (
    "00000000000004D2-000000000000000B-1-1-SmokeCoAlarmBatteryAlertSensor-92-3"
)
BRIDGED_BATTERY_ALERT_ISSUE_ID = f"deprecated_entity_{BRIDGED_BATTERY_ALERT_UNIQUE_ID}"


@pytest.fixture(autouse=True)
def binary_sensor_platform() -> Generator[None]:
    """Load only the binary sensor platform."""
    with patch(
        "homeassistant.components.matter.discovery.DISCOVERY_SCHEMAS",
        new={
            Platform.BINARY_SENSOR: BINARY_SENSOR_SCHEMAS,
        },
    ):
        yield


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.BINARY_SENSOR


@pytest.mark.usefixtures("matter_devices")
async def test_binary_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test binary sensors."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.BINARY_SENSOR)


@pytest.mark.parametrize("node_fixture", ["mock_occupancy_sensor"])
async def test_occupancy_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test occupancy sensor."""
    state = hass.states.get("binary_sensor.mock_occupancy_sensor_occupancy")
    assert state
    assert state.state == "on"

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=1030,
        attribute_id=0,
        value=0,
    )

    state = hass.states.get("binary_sensor.mock_occupancy_sensor_occupancy")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize(
    ("node_fixture", "entity_id"),
    [
        ("eve_contact_sensor", "binary_sensor.eve_door"),
        ("mock_leak_sensor", "binary_sensor.water_leak_detector_water_leak"),
    ],
)
async def test_boolean_state_sensors(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
) -> None:
    """Test if binary sensors get created from devices with Boolean State cluster."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"

    # invert the value
    cur_attr_value = matter_node.get_attribute_value(1, 69, 0)
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=69,
        attribute_id=0,
        value=not cur_attr_value,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_battery_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test battery sensor."""
    entity_id = "binary_sensor.mock_door_lock_battery"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=47,
        attribute_id=14,
        value=1,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_actuator_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test actuator enabled sensor."""
    entity_id = "binary_sensor.mock_door_lock_actuator"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"

    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=257,
        attribute_id=2,
        value=False,
    )

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_optional_sensor_from_featuremap(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test discovery of optional doorsensor in doorlock featuremap."""
    entity_id = "binary_sensor.mock_door_lock_door"
    state = hass.states.get(entity_id)
    assert state is None

    # update the feature map to include the optional door sensor feature
    # and fire a node updated event
    set_node_attribute(matter_node, 1, 257, 65532, 32)
    await trigger_subscription_callback(
        hass, matter_client, event=EventType.NODE_UPDATED, data=matter_node
    )
    # this should result in a new binary sensor entity being discovered
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"
    # now test the reverse, by removing the feature from the feature map
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=257,
        attribute_id=65532,
        value=0,
    )
    state = hass.states.get(entity_id)
    assert state is None


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test evse sensors."""
    # Test StateEnum value with binary_sensor.evse_charging_status
    entity_id = "binary_sensor.evse_charging_status"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    # switch to PluggedInDemand state
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=153,
        attribute_id=0,
        value=2,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    # Test StateEnum value with binary_sensor.evse_plug_state
    entity_id = "binary_sensor.evse_plug_state"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    # switch to NotPluggedIn state
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=153,
        attribute_id=0,
        value=0,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    # Test SupplyStateEnum value with binary_sensor.evse_charger_supply_state
    entity_id = "binary_sensor.evse_charger_supply_state"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    # switch to Disabled state
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=153,
        attribute_id=1,
        value=0,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [EVSE_V2X_ATTRIBUTES])
async def test_evse_v2x_binary_sensors(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test EVSE binary sensors with the V2X feature."""
    assert hass.states.get("binary_sensor.evse_discharging_status").state == "on"
    assert hass.states.get("binary_sensor.evse_charging_status").state == "off"
    assert hass.states.get("binary_sensor.evse_plug_state").state == "on"
    assert hass.states.get("binary_sensor.evse_charger_supply_state").state == "off"

    # charging and discharging both enabled, EV charging
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=153,
        attribute_id=1,
        value=5,
    )
    await set_node_attribute_and_notify(
        hass,
        matter_client,
        matter_node,
        endpoint=1,
        cluster_id=153,
        attribute_id=0,
        value=3,
    )
    assert hass.states.get("binary_sensor.evse_discharging_status").state == "off"
    assert hass.states.get("binary_sensor.evse_charging_status").state == "on"
    assert hass.states.get("binary_sensor.evse_charger_supply_state").state == "on"


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_discharging_status_not_discovered_without_v2x(
    hass: HomeAssistant,
    matter_node: MatterNode,
) -> None:
    """Test the discharging status is not created without the V2X feature."""
    assert hass.states.get("binary_sensor.evse_discharging_status") is None


@pytest.mark.parametrize("node_fixture", ["silabs_water_heater"])
async def test_water_heater(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test water heater sensor."""
    # BoostState
    state = hass.states.get("binary_sensor.water_heater_boost_state")
    assert state
    assert state.state == "off"

    set_node_attribute(matter_node, 2, 148, 5, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.water_heater_boost_state")
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["mock_pump"])
async def test_pump(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test pump sensors."""
    # PumpStatus
    state = hass.states.get("binary_sensor.mock_pump_running")
    assert state
    assert state.state == "on"

    set_node_attribute(matter_node, 1, 512, 16, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_pump_running")
    assert state
    assert state.state == "off"

    # Initial state: kRunning bit only (no fault bits) should be off
    state = hass.states.get("binary_sensor.mock_pump_problem")
    assert state
    assert state.state == "off"

    # Set DeviceFault bit
    set_node_attribute(matter_node, 1, 512, 16, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_pump_problem")
    assert state
    assert state.state == "on"

    # Clear all bits - problem sensor should be off
    set_node_attribute(matter_node, 1, 512, 16, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("binary_sensor.mock_pump_problem")
    assert state
    assert state.state == "off"

    # Set SupplyFault bit
    set_node_attribute(matter_node, 1, 512, 16, 2)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_pump_problem")
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["silabs_dishwasher"])
async def test_dishwasher_alarm(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test dishwasher alarm sensors."""
    state = hass.states.get("binary_sensor.dishwasher_door_alarm")
    assert state

    # set DoorAlarm alarm
    set_node_attribute(matter_node, 1, 93, 2, 4)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.dishwasher_door_alarm")
    assert state
    assert state.state == "on"

    # clear DoorAlarm alarm
    set_node_attribute(matter_node, 1, 93, 2, 0)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.dishwasher_inflow_alarm")
    assert state
    assert state.state == "off"

    # set InflowError alarm
    set_node_attribute(matter_node, 1, 93, 2, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.dishwasher_inflow_alarm")
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["mock_valve"])
async def test_water_valve(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test valve alarms."""
    # ValveFault default state
    state = hass.states.get("binary_sensor.mock_valve_general_fault")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_blocked")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_leaking")
    assert state
    assert state.state == "off"

    # ValveFault general_fault test (bit 0)
    set_node_attribute(matter_node, 1, 129, 9, 1)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_valve_general_fault")
    assert state
    assert state.state == "on"

    state = hass.states.get("binary_sensor.mock_valve_valve_blocked")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_leaking")
    assert state
    assert state.state == "off"

    # ValveFault valve_blocked test (bit 1)
    set_node_attribute(matter_node, 1, 129, 9, 2)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_valve_general_fault")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_blocked")
    assert state
    assert state.state == "on"

    state = hass.states.get("binary_sensor.mock_valve_valve_leaking")
    assert state
    assert state.state == "off"

    # ValveFault valve_leaking test (bit 2)
    set_node_attribute(matter_node, 1, 129, 9, 4)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_valve_general_fault")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_blocked")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_leaking")
    assert state
    assert state.state == "on"

    # ValveFault multiple faults test (bits 0 and 2)
    set_node_attribute(matter_node, 1, 129, 9, 5)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.mock_valve_general_fault")
    assert state
    assert state.state == "on"

    state = hass.states.get("binary_sensor.mock_valve_valve_blocked")
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_valve_valve_leaking")
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["longan_link_thermostat"])
async def test_thermostat_occupancy(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test thermostat occupancy."""
    state = hass.states.get("binary_sensor.longan_link_hvac_occupancy")
    assert state
    assert state.state == "on"

    # Test Occupancy attribute change
    occupancy_attribute = clusters.Thermostat.Attributes.Occupancy

    set_node_attribute(
        matter_node,
        1,
        occupancy_attribute.cluster_id,
        occupancy_attribute.attribute_id,
        0,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.longan_link_hvac_occupancy")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["eve_shutter"])
async def test_shutter_problem(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test shutter problem."""
    # Eve Shutter default state (ConfigStatus = 9)
    state = hass.states.get(
        "binary_sensor.eve_shutter_switch_20eci1701_configuration_status"
    )
    assert state
    assert state.state == "off"

    # Eve Shutter ConfigStatus Operational bit not set
    set_node_attribute(matter_node, 1, 258, 7, 8)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.eve_shutter_switch_20eci1701_configuration_status"
    )
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["mock_thermostat"])
async def test_thermostat_remote_sensing(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test thermostat remote sensing binary sensors."""
    remote_sensing_attribute = clusters.Thermostat.Attributes.RemoteSensing

    # Test initial state (RemoteSensing = 0, all bits off)
    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "off"

    # Set LocalTemperature bit (bit 0)
    set_node_attribute(
        matter_node,
        1,
        remote_sensing_attribute.cluster_id,
        remote_sensing_attribute.attribute_id,
        1,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "on"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "off"

    # Set OutdoorTemperature bit (bit 1)
    set_node_attribute(
        matter_node,
        1,
        remote_sensing_attribute.cluster_id,
        remote_sensing_attribute.attribute_id,
        2,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "on"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "off"

    # Set Occupancy bit (bit 2)
    set_node_attribute(
        matter_node,
        1,
        remote_sensing_attribute.cluster_id,
        remote_sensing_attribute.attribute_id,
        4,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "on"

    # Set multiple bits (bits 0 and 2 = value 5)
    set_node_attribute(
        matter_node,
        1,
        remote_sensing_attribute.cluster_id,
        remote_sensing_attribute.attribute_id,
        5,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "on"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "off"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "on"

    # Set all bits (value 7)
    set_node_attribute(
        matter_node,
        1,
        remote_sensing_attribute.cluster_id,
        remote_sensing_attribute.attribute_id,
        7,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(
        "binary_sensor.mock_thermostat_local_temperature_remote_sensing"
    )
    assert state
    assert state.state == "on"

    state = hass.states.get(
        "binary_sensor.mock_thermostat_outdoor_temperature_remote_sensing"
    )
    assert state
    assert state.state == "on"

    state = hass.states.get("binary_sensor.mock_thermostat_occupancy_remote_sensing")
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_smoke_detector(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test smoke detector sensor."""
    smoke_state_attribute = clusters.SmokeCoAlarm.Attributes.SmokeState

    # Test initial state (SmokeState = 0, kNormal)
    state = hass.states.get("binary_sensor.smoke_sensor_smoke")
    assert state
    assert state.state == "off"

    # Set SmokeState to kWarning (value 1)
    set_node_attribute(
        matter_node,
        1,
        smoke_state_attribute.cluster_id,
        smoke_state_attribute.attribute_id,
        1,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smoke_sensor_smoke")
    assert state
    assert state.state == "on"

    # Set SmokeState to kCritical (value 2)
    set_node_attribute(
        matter_node,
        1,
        smoke_state_attribute.cluster_id,
        smoke_state_attribute.attribute_id,
        2,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smoke_sensor_smoke")
    assert state
    assert state.state == "on"

    # Set SmokeState back to kNormal (value 0)
    set_node_attribute(
        matter_node,
        1,
        smoke_state_attribute.cluster_id,
        smoke_state_attribute.attribute_id,
        0,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smoke_sensor_smoke")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["heiman_co_sensor"])
async def test_co_detector(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test CO detector sensor."""
    co_state_attribute = clusters.SmokeCoAlarm.Attributes.COState

    # Test initial state (COState = 0, kNormal)
    state = hass.states.get("binary_sensor.smart_co_sensor_carbon_monoxide")
    assert state
    assert state.state == "off"

    # Set COState to kWarning (value 1)
    set_node_attribute(
        matter_node,
        1,
        co_state_attribute.cluster_id,
        co_state_attribute.attribute_id,
        1,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smart_co_sensor_carbon_monoxide")
    assert state
    assert state.state == "on"

    # Set COState to kCritical (value 2)
    set_node_attribute(
        matter_node,
        1,
        co_state_attribute.cluster_id,
        co_state_attribute.attribute_id,
        2,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smart_co_sensor_carbon_monoxide")
    assert state
    assert state.state == "on"

    # Set COState back to kNormal (value 0)
    set_node_attribute(
        matter_node,
        1,
        co_state_attribute.cluster_id,
        co_state_attribute.attribute_id,
        0,
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smart_co_sensor_carbon_monoxide")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["heiman_co_sensor"])
async def test_battery_binary_sensor_with_percent_attribute(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test that battery binary sensor is created even when BatPercentRemaining exists."""
    # This fixture has both BatChargeLevel (14) and BatPercentRemaining (12) attributes
    # Previously, the binary sensor would not be created if BatPercentRemaining was present.
    # Now they should coexist.

    # Verify the binary sensor from BatChargeLevel exists
    binary_state = hass.states.get("binary_sensor.smart_co_sensor_battery")
    assert binary_state
    assert binary_state.state == "off"  # BatChargeLevel = 0 (Ok state)

    # Test that BatChargeLevel changes update the binary sensor state
    bat_charge_level_attribute = clusters.PowerSource.Attributes.BatChargeLevel
    # Set BatChargeLevel to kWarning (value 1)
    set_node_attribute(
        matter_node,
        1,
        bat_charge_level_attribute.cluster_id,
        bat_charge_level_attribute.attribute_id,
        1,
    )
    await trigger_subscription_callback(hass, matter_client)

    binary_state = hass.states.get("binary_sensor.smart_co_sensor_battery")
    assert binary_state
    assert binary_state.state == "on"  # BatChargeLevel != Ok

    # Set BatChargeLevel back to kOk (value 0)
    set_node_attribute(
        matter_node,
        1,
        bat_charge_level_attribute.cluster_id,
        bat_charge_level_attribute.attribute_id,
        0,
    )
    await trigger_subscription_callback(hass, matter_client)

    binary_state = hass.states.get("binary_sensor.smart_co_sensor_battery")
    assert binary_state
    assert binary_state.state == "off"  # BatChargeLevel = Ok


@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
@pytest.mark.parametrize(
    ("charge_level", "battery_alert", "expected_state"),
    [
        pytest.param(0, 0, STATE_OFF, id="both-normal"),
        pytest.param(1, 0, STATE_ON, id="charge-level-warning"),
        pytest.param(0, 1, STATE_ON, id="battery-alert-warning"),
        pytest.param(0, 2, STATE_ON, id="battery-alert-critical"),
        pytest.param(2, 2, STATE_ON, id="both-critical"),
        pytest.param(0, None, STATE_OFF, id="battery-alert-unknown"),
    ],
)
async def test_battery_sensor_combines_battery_alert(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    charge_level: int,
    battery_alert: int | None,
    expected_state: str,
) -> None:
    """Test the battery sensor turns on for a low charge level or a battery alert."""
    set_node_attribute(matter_node, 1, 47, 14, charge_level)
    set_node_attribute(matter_node, 1, 92, 3, battery_alert)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.smoke_sensor_battery")
    assert state
    assert state.state == expected_state


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
@pytest.mark.parametrize(
    ("attributes", "expected_state"),
    [
        pytest.param({"1/47/14": None, "1/92/3": 0}, STATE_UNKNOWN, id="normal"),
        pytest.param({"1/47/14": None, "1/92/3": 1}, STATE_ON, id="warning"),
    ],
)
async def test_battery_sensor_discovered_without_known_charge_level(
    hass: HomeAssistant,
    expected_state: str,
) -> None:
    """Test the battery sensor is set up if the charge level is null."""
    state = hass.states.get("binary_sensor.smoke_sensor_battery")
    assert state
    assert state.state == expected_state


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_battery_sensor_subscribes_to_battery_alert(
    matter_client: MagicMock,
) -> None:
    """Test the battery sensor is updated when only the battery alert changes."""
    assert "1/92/3" in {
        call.kwargs.get("attr_path_filter")
        for call in matter_client.subscribe_events.call_args_list
    }


@pytest.fixture
def battery_alert_disabled_by() -> er.RegistryEntryDisabler | None:
    """Return what disabled the existing battery alert sensor."""
    return None


@pytest.fixture
def battery_alert_unique_id() -> str:
    """Return the unique ID of the existing battery alert sensor."""
    return BATTERY_ALERT_UNIQUE_ID


@pytest.fixture
def existing_battery_alert(
    entity_registry: er.EntityRegistry,
    battery_alert_unique_id: str,
    battery_alert_disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Register the battery alert sensor as an existing installation would have."""
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        battery_alert_unique_id,
        suggested_object_id="smoke_sensor_battery_alert",
        disabled_by=battery_alert_disabled_by,
    )


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_not_created_for_new_devices(
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the deprecated battery alert sensor is not created for new devices."""
    assert entity_registry.async_get(BATTERY_ALERT_ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_kept_for_existing_devices(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an existing battery alert sensor has an issue until it is disabled."""
    state = hass.states.get(BATTERY_ALERT_ENTITY_ID)
    assert state
    assert state.state == STATE_OFF
    issue = issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    assert issue
    assert issue.translation_placeholders == {"entity_id": BATTERY_ALERT_ENTITY_ID}

    entity_registry.async_update_entity(
        BATTERY_ALERT_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert hass.states.get(BATTERY_ALERT_ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_issue_follows_rename(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue shows the current entity ID after a rename."""
    new_entity_id = "binary_sensor.renamed_battery_alert"
    entity_registry.async_update_entity(
        BATTERY_ALERT_ENTITY_ID, new_entity_id=new_entity_id
    )
    await hass.async_block_till_done()

    issue = issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    assert issue
    assert issue.translation_placeholders == {"entity_id": new_entity_id}


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_issue_stays_ignored_on_reload(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test an ignored issue stays ignored when the integration reloads."""
    ir.async_ignore_issue(hass, DOMAIN, BATTERY_ALERT_ISSUE_ID, True)
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(BATTERY_ALERT_ENTITY_ID)
    issue = issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    assert issue
    assert issue.dismissed_version is not None


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_issue_deleted_with_config_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is deleted when the config entry is removed."""
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]

    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_disabled_while_unloaded(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is deleted on setup if the entity was disabled meanwhile."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    entity_registry.async_update_entity(
        BATTERY_ALERT_ENTITY_ID, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
async def test_deprecated_battery_alert_device_disabled_while_unloaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is deleted on setup if the device was disabled meanwhile."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID)
    entity_entry = entity_registry.async_get(BATTERY_ALERT_ENTITY_ID)
    assert entity_entry
    assert entity_entry.device_id
    device_registry.async_update_device(
        entity_entry.device_id, disabled_by=dr.DeviceEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None
    assert entity_registry.async_get(BATTERY_ALERT_ENTITY_ID)


@pytest.mark.usefixtures("existing_battery_alert")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
@pytest.mark.parametrize("battery_alert_unique_id", [BRIDGED_BATTERY_ALERT_UNIQUE_ID])
@pytest.mark.parametrize(
    "attributes",
    [
        {
            "0/29/0": [{"0": 22, "1": 2}, {"0": 14, "1": 1}],
            "1/29/0": [{"0": 118, "1": 1}, {"0": 19, "1": 1}],
            "1/29/1": [3, 29, 47, 57, 92],
            "1/57/5": "Bridged smoke sensor",
            "1/57/17": True,
        }
    ],
)
async def test_deprecated_battery_alert_bridged_device_gone_while_unloaded(
    hass: HomeAssistant,
    matter_node: MatterNode,
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test the issue is deleted on setup if the bridged device is gone."""
    config_entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert entity_registry.async_get(BATTERY_ALERT_ENTITY_ID)
    assert issue_registry.async_get_issue(DOMAIN, BRIDGED_BATTERY_ALERT_ISSUE_ID)
    matter_node.endpoints.pop(1)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(BATTERY_ALERT_ENTITY_ID) is None
    assert (
        issue_registry.async_get_issue(DOMAIN, BRIDGED_BATTERY_ALERT_ISSUE_ID) is None
    )


@pytest.mark.usefixtures("existing_battery_alert", "matter_node")
@pytest.mark.parametrize("node_fixture", ["heiman_smoke_detector"])
@pytest.mark.parametrize("battery_alert_disabled_by", [er.RegistryEntryDisabler.USER])
async def test_deprecated_battery_alert_removed_when_disabled(
    entity_registry: er.EntityRegistry,
    issue_registry: ir.IssueRegistry,
) -> None:
    """Test a battery alert sensor disabled by the user is removed on setup."""
    assert entity_registry.async_get(BATTERY_ALERT_ENTITY_ID) is None
    assert issue_registry.async_get_issue(DOMAIN, BATTERY_ALERT_ISSUE_ID) is None


@pytest.mark.usefixtures("matter_node")
@pytest.mark.parametrize("node_fixture", ["mock_temperature_sensor"])
@pytest.mark.parametrize("attributes", [{"1/92/3": 1}])
async def test_battery_alert_without_charge_level(
    hass: HomeAssistant, issue_registry: ir.IssueRegistry
) -> None:
    """Test the battery alert sensor is kept if it is the only battery information."""
    state = hass.states.get("binary_sensor.mock_temperature_sensor_battery_alert")
    assert state
    assert state.state == STATE_ON
    assert not issue_registry.issues


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_general_diagnostics_fault_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test GeneralDiagnostics active fault binary sensors."""
    # ActiveHardwareFaults (cluster 51, attr 5) = [] (no faults)
    entity_id = "binary_sensor.m5stamp_lighting_app_hardware_faults"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.entity_category is EntityCategory.DIAGNOSTIC

    # Simulate hardware fault
    set_node_attribute(matter_node, 0, 51, 5, [1])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"

    # Clear faults
    set_node_attribute(matter_node, 0, 51, 5, [])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    # ActiveRadioFaults (cluster 51, attr 6) = [] (no faults)
    state = hass.states.get("binary_sensor.m5stamp_lighting_app_radio_faults")
    assert state
    assert state.state == "off"

    set_node_attribute(matter_node, 0, 51, 6, [1])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.m5stamp_lighting_app_radio_faults")
    assert state
    assert state.state == "on"

    set_node_attribute(matter_node, 0, 51, 6, [])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.m5stamp_lighting_app_radio_faults")
    assert state
    assert state.state == "off"

    # ActiveNetworkFaults (cluster 51, attr 7) = [] (no faults)
    state = hass.states.get("binary_sensor.m5stamp_lighting_app_network_faults")
    assert state
    assert state.state == "off"

    set_node_attribute(matter_node, 0, 51, 7, [1])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.m5stamp_lighting_app_network_faults")
    assert state
    assert state.state == "on"

    set_node_attribute(matter_node, 0, 51, 7, [])
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("binary_sensor.m5stamp_lighting_app_network_faults")
    assert state
    assert state.state == "off"

    entry = entity_registry.async_get(
        "binary_sensor.m5stamp_lighting_app_hardware_faults"
    )
    assert entry
    assert entry.entity_category is EntityCategory.DIAGNOSTIC


@pytest.mark.parametrize("node_fixture", ["device_diagnostics"])
async def test_general_diagnostics_fault_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test GeneralDiagnostics fault binary sensors are disabled by default."""
    for entity_id in (
        "binary_sensor.m5stamp_lighting_app_hardware_faults",
        "binary_sensor.m5stamp_lighting_app_radio_faults",
        "binary_sensor.m5stamp_lighting_app_network_faults",
    ):
        entry = entity_registry.async_get(entity_id)
        assert entry, f"Expected {entity_id} to be registered"
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
