"""Test Matter switches."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, call

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from chip.clusters.Objects import NullValue
from matter_server.client.models.node import MatterNode
from matter_server.common import custom_clusters
from matter_server.common.errors import MatterError
from matter_server.common.helpers.util import create_attribute_path_from_attribute
import pytest
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.labs import async_update_preview_feature
from homeassistant.components.matter.const import (
    DOMAIN,
    PREVIEW_FEATURE_MATTER_OPTIMIZE,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from .common import (
    EVSE_V2X_ATTRIBUTES,
    set_node_attribute,
    snapshot_matter_entities,
    trigger_subscription_callback,
)

REVERSE_MOTOR_DIRECTION_ENTITY_ID = (
    "switch.mock_full_window_covering_reverse_motor_direction"
)


@pytest.fixture
def platform() -> Platform:
    """Return the platform under test."""
    return Platform.SWITCH


@pytest.mark.usefixtures("matter_devices")
async def test_switches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test switches."""
    snapshot_matter_entities(hass, entity_registry, snapshot, Platform.SWITCH)


@pytest.mark.parametrize("node_fixture", ["mock_on_off_plugin_unit"])
async def test_turn_on(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test turning on a switch."""
    assert await async_setup_component(hass, "labs", {})
    await hass.async_block_till_done()
    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    assert state.state == "off"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {
            "entity_id": "switch.mock_onoffpluginunit",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )

    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    assert state.state == "on"

    matter_client.send_device_command.reset_mock()
    # Test with network optimization preview feature enabled,
    # which should prevent sending a on command when the switch is already on.
    await async_update_preview_feature(
        hass, DOMAIN, PREVIEW_FEATURE_MATTER_OPTIMIZE, True
    )
    await hass.async_block_till_done()
    # Test turning on from the on state.
    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    assert state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {
            "entity_id": "switch.mock_onoffpluginunit",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 0
    assert matter_client.send_device_command.call_args is None
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize("node_fixture", ["mock_on_off_plugin_unit"])
async def test_turn_off(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test turning off a switch."""
    assert await async_setup_component(hass, "labs", {})
    await hass.async_block_till_done()
    state = hass.states.get("switch.mock_onoffpluginunit")
    await async_update_preview_feature(
        hass, DOMAIN, PREVIEW_FEATURE_MATTER_OPTIMIZE, False
    )
    assert state
    assert state.state == "off"

    await hass.async_block_till_done()
    await hass.services.async_call(
        "switch",
        "turn_off",
        {
            "entity_id": "switch.mock_onoffpluginunit",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )

    matter_client.send_device_command.reset_mock()
    # Test with network optimization preview feature enabled,
    # which should prevent sending a command when the switch is already off.
    await async_update_preview_feature(
        hass, DOMAIN, PREVIEW_FEATURE_MATTER_OPTIMIZE, True
    )
    await hass.async_block_till_done()
    # Test turning off from the off state.
    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    assert state.state == "off"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {
            "entity_id": "switch.mock_onoffpluginunit",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 0
    assert matter_client.send_device_command.call_args is None

    # Test turning off from the on state with network optimization preview feature enabled,
    # which should send a command.
    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    assert state.state == "on"
    await hass.services.async_call(
        "switch",
        "turn_off",
        {
            "entity_id": "switch.mock_onoffpluginunit",
        },
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )
    matter_client.send_device_command.reset_mock()


@pytest.mark.parametrize("node_fixture", ["mock_switch_unit"])
async def test_switch_unit(hass: HomeAssistant, matter_node: MatterNode) -> None:
    """Test switch entity discovered from any (non-light) OnOff device."""
    # A switch entity should be discovered as fallback for ANY Matter device (endpoint)
    # that has the OnOff cluster and does not fall into an explicit discovery schema
    # by another platform (e.g. light, lock etc.).
    state = hass.states.get("switch.mock_switchunit")
    assert state
    assert state.state == "off"
    assert state.attributes["friendly_name"] == "Mock SwitchUnit"


@pytest.mark.parametrize("node_fixture", ["mock_room_airconditioner"])
async def test_power_switch(hass: HomeAssistant, matter_node: MatterNode) -> None:
    """Test if a Power switch entity is created for a device that supports that."""
    state = hass.states.get("switch.room_airconditioner_power")
    assert state
    assert state.state == "off"
    assert state.attributes["friendly_name"] == "Room AirConditioner Power"


@pytest.mark.parametrize("node_fixture", ["eve_thermo_v4"])
@pytest.mark.parametrize(
    "attributes",
    [
        pytest.param({}, id="eve"),
        pytest.param({"0/40/2": 65521}, id="other_vendor"),
    ],
)
async def test_numeric_switch(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test numeric switch entity using an Eve Thermo fixture."""
    state = hass.states.get("switch.eve_thermo_20ebp1701_child_lock")
    assert state
    assert state.state == "off"
    # name should be derived from description attribute
    assert state.attributes["friendly_name"] == "Eve Thermo 20EBP1701 Child lock"
    # test attribute changes
    set_node_attribute(matter_node, 1, 516, 1, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.eve_thermo_20ebp1701_child_lock")
    assert state.state == "on"
    # any non-zero lockout level should be reported as locked, not unknown
    set_node_attribute(matter_node, 1, 516, 1, 3)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.eve_thermo_20ebp1701_child_lock")
    assert state.state == "on"
    set_node_attribute(matter_node, 1, 516, 1, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.eve_thermo_20ebp1701_child_lock")
    assert state.state == "off"
    # test switch service
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.eve_thermo_20ebp1701_child_lock"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.ThermostatUserInterfaceConfiguration.Attributes.KeypadLockout,
        ),
        value=1,
    )
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.eve_thermo_20ebp1701_child_lock"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.ThermostatUserInterfaceConfiguration.Attributes.KeypadLockout,
        ),
        value=0,
    )


@pytest.mark.parametrize("node_fixture", ["mock_on_off_plugin_unit"])
async def test_matter_exception_on_command(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test MatterError converts to HomeAssistantError for switch."""
    state = hass.states.get("switch.mock_onoffpluginunit")
    assert state
    matter_client.send_device_command.side_effect = MatterError("Boom")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {
                "entity_id": "switch.mock_onoffpluginunit",
            },
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("service", ["turn_on", "turn_off"])
async def test_matter_exception_on_generic_command(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    service: str,
) -> None:
    """Test MatterError converts to HomeAssistantError for a command switch."""
    matter_client.send_device_command.side_effect = MatterError("Boom")
    with pytest.raises(HomeAssistantError, match="Boom"):
        await hass.services.async_call(
            "switch",
            service,
            {"entity_id": "switch.evse_enable_charging"},
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_sensor(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test evse sensors."""
    state = hass.states.get("switch.evse_enable_charging")
    assert state
    assert state.state == "on"
    # test switch service
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.evse_enable_charging"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.EnergyEvse.Commands.Disable(),
        timed_request_timeout_ms=3000,
    )
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.evse_enable_charging"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_count == 2
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.EnergyEvse.Commands.EnableCharging(
            chargingEnabledUntil=NullValue,
            minimumChargeCurrent=6_000,
            maximumChargeCurrent=32_000,
        ),
        timed_request_timeout_ms=3000,
    )


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_charging_switch_circuit_capacity_below_minimum(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the minimum charge current is capped at a circuit capacity below 6 A."""
    set_node_attribute(matter_node, 1, 153, 5, 5_000)
    await trigger_subscription_callback(hass, matter_client)

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.evse_enable_charging"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.EnergyEvse.Commands.EnableCharging(
            chargingEnabledUntil=NullValue,
            minimumChargeCurrent=5_000,
            maximumChargeCurrent=5_000,
        ),
        timed_request_timeout_ms=3000,
    )


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_charging_switch_without_circuit_capacity(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test enabling charging fails when the EVSE reports no circuit capacity."""
    set_node_attribute(matter_node, 1, 153, 5, 0)
    await trigger_subscription_callback(hass, matter_client)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.evse_enable_charging"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "evse_circuit_capacity_unknown"
    assert str(exc_info.value) == (
        "Can't enable charging: the EVSE has no circuit capacity configured (it reports 0 A)"
    )
    assert matter_client.send_device_command.call_count == 0


@pytest.mark.parametrize("node_fixture", ["ikea_klippbok_water_leak"])
async def test_boolean_state_configuration_alarm_enabled_switches(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    matter_client: MagicMock,
    matter_node: MatterNode,
    snapshot: SnapshotAssertion,
) -> None:
    """Test Boolean State Configuration alarm enabled switches."""

    visual_entity_id = "switch.klippbok_water_leak_sensor_visual_alarm_enabled"
    audible_entity_id = "switch.klippbok_water_leak_sensor_audible_alarm_enabled"
    visual_entry = entity_registry.async_get(visual_entity_id)
    audible_entry = entity_registry.async_get(audible_entity_id)
    assert visual_entry
    assert audible_entry

    visual_state = hass.states.get(visual_entity_id)
    audible_state = hass.states.get(audible_entity_id)
    assert visual_state
    assert audible_state
    assert visual_entry == snapshot(name=f"{visual_entity_id}-entry")
    assert visual_state == snapshot(name=f"{visual_entity_id}-state")
    assert audible_entry == snapshot(name=f"{audible_entity_id}-entry")
    assert audible_state == snapshot(name=f"{audible_entity_id}-state")
    assert visual_state.state == "on"
    assert audible_state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": visual_entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.BooleanStateConfiguration.Commands.EnableDisableAlarm(
            alarmsToEnableDisable=2,
        ),
    )

    set_node_attribute(matter_node, 1, 128, 5, 2)
    await trigger_subscription_callback(hass, matter_client)

    visual_state = hass.states.get(visual_entity_id)
    audible_state = hass.states.get(audible_entity_id)
    assert visual_state
    assert audible_state
    assert visual_state.state == "off"
    assert audible_state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": visual_entity_id},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.BooleanStateConfiguration.Commands.EnableDisableAlarm(
            alarmsToEnableDisable=3,
        ),
    )


@pytest.mark.parametrize("node_fixture", ["ikea_klippbok_water_leak"])
async def test_boolean_state_configuration_alarm_enabled_switches_are_serialized(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test alarm switch changes to the shared bitmap are serialized."""
    visual_entity_id = "switch.klippbok_water_leak_sensor_visual_alarm_enabled"
    audible_entity_id = "switch.klippbok_water_leak_sensor_audible_alarm_enabled"
    command_started = asyncio.Event()
    allow_commands = asyncio.Event()

    async def send_device_command(*args: object, **kwargs: object) -> None:
        command_started.set()
        await allow_commands.wait()

    matter_client.send_device_command.side_effect = send_device_command
    task = hass.async_create_task(
        hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": [visual_entity_id, audible_entity_id]},
            blocking=True,
        )
    )
    await command_started.wait()
    await asyncio.sleep(0)

    assert matter_client.send_device_command.call_count == 1

    allow_commands.set()
    await task

    assert matter_client.send_device_command.call_count == 2
    assert matter_client.send_device_command.call_args_list[-1] == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.BooleanStateConfiguration.Commands.EnableDisableAlarm(
            alarmsToEnableDisable=0,
        ),
    )


@pytest.mark.parametrize("node_fixture", ["mock_speaker"])
async def test_speaker_mute_uses_onoff_commands(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test speaker mute switch uses On/Off commands instead of attribute writes."""

    state = hass.states.get("switch.mock_speaker_mute")
    assert state
    assert state.state == "off"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.mock_speaker_mute"},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 1
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.Off(),
    )

    set_node_attribute(matter_node, 1, 6, 0, False)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.mock_speaker_mute")
    assert state
    assert state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.mock_speaker_mute"},
        blocking=True,
    )

    assert matter_client.send_device_command.call_count == 2
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.OnOff.Commands.On(),
    )

    set_node_attribute(matter_node, 1, 6, 0, True)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.mock_speaker_mute")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["eve_energy_plug"])
async def test_eve_child_lock(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the Eve child lock switch entity."""
    state = hass.states.get("switch.eve_energy_plug_child_lock")
    assert state
    assert state.state == "off"
    # test attribute changes
    set_node_attribute(matter_node, 1, 319486977, 319422481, True)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.eve_energy_plug_child_lock")
    assert state.state == "on"
    set_node_attribute(matter_node, 1, 319486977, 319422481, False)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.eve_energy_plug_child_lock")
    assert state.state == "off"
    # test switch service
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.eve_energy_plug_child_lock"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.EveCluster.Attributes.ChildLock,
        ),
        value=True,
    )
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.eve_energy_plug_child_lock"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.EveCluster.Attributes.ChildLock,
        ),
        value=False,
    )


@pytest.mark.parametrize("node_fixture", ["heiman_motion_sensor_m1_m"])
async def test_heiman_led_indicator(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the Heiman LED indicator switch entity."""
    state = hass.states.get("switch.smart_motion_sensor_led_indicator")
    assert state
    assert state.state == "on"
    # test attribute changes
    set_node_attribute(matter_node, 1, 302775297, 4100, 0)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.smart_motion_sensor_led_indicator")
    assert state.state == "off"
    set_node_attribute(matter_node, 1, 302775297, 4100, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get("switch.smart_motion_sensor_led_indicator")
    assert state.state == "on"
    # test switch service
    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.smart_motion_sensor_led_indicator"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args_list[0] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.HeimanCluster.Attributes.IndicatorEnable,
        ),
        value=0,
    )
    assert type(matter_client.write_attribute.call_args_list[0].kwargs["value"]) is int
    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.smart_motion_sensor_led_indicator"},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 2
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.HeimanCluster.Attributes.IndicatorEnable,
        ),
        value=1,
    )
    assert type(matter_client.write_attribute.call_args_list[1].kwargs["value"]) is int


@pytest.mark.parametrize("node_fixture", ["mock_door_lock"])
async def test_door_lock_one_touch_locking(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the DoorLock one-touch locking config switch."""
    entity_id = "switch.mock_door_lock_one_touch_locking"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    set_node_attribute(matter_node, 1, 257, 41, True)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"

    set_node_attribute(matter_node, 1, 257, 41, False)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    attribute_path = create_attribute_path_from_attribute(
        endpoint_id=1, attribute=clusters.DoorLock.Attributes.EnableOneTouchLocking
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": entity_id}, blocking=True
    )
    assert matter_client.write_attribute.call_args_list == [
        call(node_id=matter_node.node_id, attribute_path=attribute_path, value=True)
    ]

    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": entity_id}, blocking=True
    )
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id, attribute_path=attribute_path, value=False
    )
    assert matter_client.write_attribute.call_count == 2


@pytest.mark.parametrize("node_fixture", ["mock_window_covering_full"])
async def test_window_covering_reverse_motor_direction(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test switch entity for the WindowCovering MotorDirectionReversed mode bit."""
    state = hass.states.get(REVERSE_MOTOR_DIRECTION_ENTITY_ID)
    assert state
    assert state.state == "off"

    set_node_attribute(matter_node, 1, 258, 23, 1)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(REVERSE_MOTOR_DIRECTION_ENTITY_ID)
    assert state.state == "on"

    # only the MotorDirectionReversed bit drives the state
    set_node_attribute(matter_node, 1, 258, 23, 8)
    await trigger_subscription_callback(hass, matter_client)
    state = hass.states.get(REVERSE_MOTOR_DIRECTION_ENTITY_ID)
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["mock_window_covering_full"])
@pytest.mark.parametrize(
    ("mode", "service", "written_value"),
    [
        pytest.param(8, "turn_on", 9, id="set_keeps_led_feedback"),
        pytest.param(9, "turn_off", 8, id="clear_keeps_led_feedback"),
        # bits outside the Mode bitmap must survive the read-modify-write too
        pytest.param(0x10, "turn_on", 0x11, id="set_keeps_undeclared_bit"),
        pytest.param(0x11, "turn_off", 0x10, id="clear_keeps_undeclared_bit"),
    ],
)
async def test_window_covering_reverse_motor_direction_write(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    mode: int,
    service: str,
    written_value: int,
) -> None:
    """Test writing the mode bit preserves the other bits of the Mode bitmap."""
    set_node_attribute(matter_node, 1, 258, 23, mode)
    await trigger_subscription_callback(hass, matter_client)

    await hass.services.async_call(
        "switch",
        service,
        {"entity_id": REVERSE_MOTOR_DIRECTION_ENTITY_ID},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=clusters.WindowCovering.Attributes.Mode,
        ),
        value=written_value,
    )


def _write_response(status: int) -> list[dict[str, Any]]:
    """Build a write response as the Matter Server reports it."""
    return [
        {
            "Path": {"EndpointId": 1, "ClusterId": 258, "AttributeId": 23},
            "Status": status,
        }
    ]


@pytest.mark.parametrize("node_fixture", ["mock_window_covering_full"])
@pytest.mark.parametrize(
    ("status", "expected_error"),
    [
        pytest.param(
            clusters.Globals.Enums.status.kConstraintError,
            "does not support changing",
            id="constraint_error",
        ),
        pytest.param(
            clusters.Globals.Enums.status.kUnsupportedWrite,
            "returned status",
            id="unsupported_write",
        ),
        pytest.param(
            clusters.Globals.Enums.status.kBusy,
            "returned status",
            id="busy",
        ),
    ],
)
async def test_window_covering_reverse_motor_direction_rejected(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    status: int,
    expected_error: str,
) -> None:
    """Test a device rejecting the write raises a meaningful error."""
    matter_client.write_attribute.return_value = _write_response(status)

    with pytest.raises(HomeAssistantError, match=expected_error):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": REVERSE_MOTOR_DIRECTION_ENTITY_ID},
            blocking=True,
        )


@pytest.mark.parametrize("node_fixture", ["mock_window_covering_full"])
async def test_window_covering_reverse_motor_direction_accepted(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test a successful write response does not raise."""
    matter_client.write_attribute.return_value = _write_response(
        clusters.Globals.Enums.status.kSuccess
    )

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": REVERSE_MOTOR_DIRECTION_ENTITY_ID},
        blocking=True,
    )
    assert matter_client.write_attribute.call_count == 1


@pytest.mark.parametrize("node_fixture", ["aqara_led_strip_t2"])
async def test_aqara_led_strip_t2(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test switch entities on Aqara LED Strip T2."""
    state = hass.states.get("switch.aqara_led_strip_t2_music_sync")
    assert state
    assert state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {
            "entity_id": "switch.aqara_led_strip_t2_music_sync",
        },
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=custom_clusters.AqaraLightingCluster.Attributes.EnableMusicSync,
        ),
        value=False,
    )

    set_node_attribute(matter_node, 1, 291503119, 19, False)
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get("switch.aqara_led_strip_t2_music_sync")
    assert state
    assert state.state == "off"


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
async def test_evse_discharging_switch_not_discovered_without_v2x(
    hass: HomeAssistant,
    matter_node: MatterNode,
) -> None:
    """Test the discharging switch is not created without the V2X feature."""
    assert hass.states.get("switch.evse_enable_discharging") is None


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize(
    "attributes", [{**EVSE_V2X_ATTRIBUTES, "1/153/65529": [1, 2, 5, 6, 7, 4]}]
)
@pytest.mark.usefixtures("matter_node")
async def test_evse_discharging_switch_not_discovered_without_command(
    hass: HomeAssistant,
) -> None:
    """Test the discharging switch is not created without the EnableDischarging command."""
    assert hass.states.get("switch.evse_enable_discharging") is None
    assert hass.states.get("switch.evse_enable_charging")


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [EVSE_V2X_ATTRIBUTES])
async def test_evse_discharging_switch(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test the EVSE discharging switch."""
    assert hass.states.get("switch.evse_enable_discharging").state == "on"
    assert hass.states.get("switch.evse_enable_charging").state == "off"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.evse_enable_discharging"},
        blocking=True,
    )
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.EnergyEvse.Commands.Disable(),
        timed_request_timeout_ms=3000,
    )

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": "switch.evse_enable_discharging"},
        blocking=True,
    )
    # MaximumDischargeCurrent is 0, so the circuit capacity sets the limit
    assert matter_client.send_device_command.call_args == call(
        node_id=matter_node.node_id,
        endpoint_id=1,
        command=clusters.EnergyEvse.Commands.EnableDischarging(
            dischargingEnabledUntil=NullValue,
            maximumDischargeCurrent=32_000,
        ),
        timed_request_timeout_ms=3000,
    )
    assert matter_client.send_device_command.call_count == 2


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [EVSE_V2X_ATTRIBUTES])
@pytest.mark.parametrize(
    ("supply_state", "charging", "discharging"),
    [
        pytest.param(0, "off", "off", id="disabled"),
        pytest.param(1, "on", "off", id="charging_enabled"),
        pytest.param(2, "off", "on", id="discharging_enabled"),
        pytest.param(3, "off", "off", id="disabled_error"),
        pytest.param(4, "off", "off", id="disabled_diagnostics"),
        pytest.param(5, "on", "on", id="enabled"),
    ],
)
async def test_evse_switches_supply_state(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    supply_state: int,
    charging: str,
    discharging: str,
) -> None:
    """Test the EVSE charging and discharging switches follow the supply state."""
    set_node_attribute(matter_node, 1, 153, 1, supply_state)
    await trigger_subscription_callback(hass, matter_client)

    assert hass.states.get("switch.evse_enable_charging").state == charging
    assert hass.states.get("switch.evse_enable_discharging").state == discharging


@pytest.mark.parametrize("node_fixture", ["silabs_evse_charging"])
@pytest.mark.parametrize("attributes", [EVSE_V2X_ATTRIBUTES])
async def test_evse_discharging_switch_without_circuit_capacity(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
) -> None:
    """Test enabling discharging fails when the EVSE reports no circuit capacity."""
    set_node_attribute(matter_node, 1, 153, 5, 0)
    await trigger_subscription_callback(hass, matter_client)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.evse_enable_discharging"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "evse_discharge_circuit_capacity_unknown"
    assert matter_client.send_device_command.call_count == 0


@pytest.mark.parametrize("node_fixture", ["zimi_smarter_switch_6_gang"])
@pytest.mark.parametrize(
    ("entity_id", "attribute"),
    [
        pytest.param(
            "switch.smsw6_top_left_power_lock",
            custom_clusters.ZimiSwitchCluster.Attributes.PowerLockEnable,
            id="power_lock",
        ),
        pytest.param(
            "switch.smsw6_top_left_auto_off",
            custom_clusters.ZimiSwitchCluster.Attributes.AutoOffEnable,
            id="auto_off",
        ),
    ],
)
async def test_zimi_switches(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: type[ClusterAttributeDescriptor],
) -> None:
    """Test switch entities on the Zimi Smarter Switch."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )

    assert matter_client.write_attribute.call_count == 1
    assert matter_client.write_attribute.call_args == call(
        node_id=matter_node.node_id,
        attribute_path=create_attribute_path_from_attribute(
            endpoint_id=1,
            attribute=attribute,
        ),
        value=True,
    )

    set_node_attribute(
        matter_node, 1, attribute.cluster_id, attribute.attribute_id, True
    )
    await trigger_subscription_callback(hass, matter_client)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"


@pytest.mark.parametrize("node_fixture", ["aqara_camera_hub_g350"])
@pytest.mark.parametrize(
    ("entity_id", "attribute"),
    [
        pytest.param(
            "switch.aqara_camera_hub_g350_livestream_privacy",
            clusters.CameraAvStreamManagement.Attributes.SoftLivestreamPrivacyModeEnabled,
            id="livestream_privacy",
        ),
        pytest.param(
            "switch.aqara_camera_hub_g350_recording_privacy",
            clusters.CameraAvStreamManagement.Attributes.SoftRecordingPrivacyModeEnabled,
            id="recording_privacy",
        ),
    ],
)
async def test_camera_privacy_switches(
    hass: HomeAssistant,
    matter_client: MagicMock,
    matter_node: MatterNode,
    entity_id: str,
    attribute: type[ClusterAttributeDescriptor],
) -> None:
    """Test the CameraAvStreamManagement soft privacy switches."""
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "off"

    attribute_path = create_attribute_path_from_attribute(
        endpoint_id=2,
        attribute=attribute,
    )

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list == [
        call(node_id=matter_node.node_id, attribute_path=attribute_path, value=True)
    ]

    set_node_attribute(
        matter_node, 2, attribute.cluster_id, attribute.attribute_id, True
    )
    await trigger_subscription_callback(
        hass,
        matter_client,
        data=True,
        node_id=matter_node.node_id,
        attribute_path=attribute_path,
    )
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    assert matter_client.write_attribute.call_args_list[1] == call(
        node_id=matter_node.node_id, attribute_path=attribute_path, value=False
    )


@pytest.mark.parametrize("node_fixture", ["aqara_camera_hub_g350"])
@pytest.mark.parametrize(
    ("attributes", "privacy_entities_expected"),
    [
        pytest.param({}, True, id="privacy-feature-set"),
        pytest.param(
            {
                "2/1361/65532": 1055
                & ~int(clusters.CameraAvStreamManagement.Bitmaps.Feature.kPrivacy)
            },
            False,
            id="privacy-feature-unset",
        ),
    ],
)
async def test_camera_privacy_discovery(
    hass: HomeAssistant,
    matter_node: MatterNode,
    privacy_entities_expected: bool,
) -> None:
    """Test camera privacy switches are only discovered when kPrivacy is set."""
    for entity_id in (
        "switch.aqara_camera_hub_g350_livestream_privacy",
        "switch.aqara_camera_hub_g350_recording_privacy",
    ):
        assert (hass.states.get(entity_id) is not None) == privacy_entities_expected
