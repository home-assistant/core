"""Test different accessory types: Switches."""

from datetime import timedelta
from unittest.mock import patch

from freezegun import freeze_time
from pyhap.const import HAP_REPR_AID, HAP_REPR_CHARS, HAP_REPR_IID, HAP_REPR_VALUE
import pytest
from pytest_homeassistant.common import async_fire_time_changed, async_mock_service

from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    ATTR_ENTITY_ID,
    ATTR_SERVICE,
    ATTR_VALUE,
    CHAR_CONFIGURED_NAME,
    CHAR_NAME,
    SERV_OUTLET,
    SERV_SWITCH,
    TYPE_FAUCET,
    TYPE_SHOWER,
    TYPE_SPRINKLER,
    TYPE_VALVE,
)
from homeassistant.components.homekit.type_switches import (
    LawnMower,
    MultiOutlet,
    MultiSwitch,
    Outlet,
    SelectSwitch,
    Switch,
    Vacuum,
    Valve,
    ValveSwitch,
)
from homeassistant.components.input_number import (
    DOMAIN as INPUT_NUMBER_DOMAIN,
    InputNumberService,
)
from homeassistant.components.input_select import InputSelectService
from homeassistant.components.lawn_mower import (
    DOMAIN as LAWN_MOWER_DOMAIN,
    LawnMowerActivity,
    LawnMowerEntityFeature,
    LawnMowerService,
)
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN, NumberService
from homeassistant.components.script import DOMAIN as SCRIPT_DOMAIN
from homeassistant.components.select import (
    SelectEntityCapabilityAttribute,
    SelectService,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchService
from homeassistant.components.vacuum import (
    DOMAIN as VACUUM_DOMAIN,
    VacuumActivity,
    VacuumEntityFeature,
    VacuumService,
)
from homeassistant.components.valve import ValveService
from homeassistant.const import (
    CONF_TYPE,
    STATE_CLOSED,
    STATE_OFF,
    STATE_ON,
    STATE_OPEN,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    CommonServiceArgument,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Event, HomeAssistant, split_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


async def test_outlet_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if Outlet accessory and HA are updated accordingly."""
    entity_id = "switch.outlet_test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = Outlet(hass, hk_driver, "Outlet", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 7  # Outlet

    assert acc.char_on.value is False
    assert acc.char_outlet_in_use.value is True

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert acc.char_on.value is True

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert acc.char_on.value is False

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, "switch", "turn_on")
    call_turn_off = async_mock_service(hass, "switch", "turn_off")

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_on.client_update_value(False)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


@pytest.mark.parametrize(
    ("accessory_type", "category", "service"),
    [(MultiOutlet, 7, SERV_OUTLET), (MultiSwitch, 8, SERV_SWITCH)],
)
async def test_multi_outlet(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    accessory_type: type[MultiOutlet],
    category: int,
    service: str,
) -> None:
    """Test a switch group shows one service per member and none for itself."""
    entity_id = "switch.strip"
    members = ["switch.outlet_1", "switch.outlet_2", "switch.usb_1"]

    hass.states.async_set("switch.outlet_1", STATE_ON, {"friendly_name": "Outlet 1"})
    hass.states.async_set("switch.outlet_2", STATE_OFF, {"friendly_name": "Outlet 2"})
    hass.states.async_set(entity_id, STATE_ON, {ATTR_ENTITY_ID: members})
    await hass.async_block_till_done()
    acc = accessory_type(hass, hk_driver, "MultiOutlet", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.category == category
    outlets = [serv for serv in acc.services if serv.display_name == service]
    assert [serv.get_characteristic(CHAR_NAME).value for serv in outlets] == [
        "Outlet 1",
        "Outlet 2",
        "switch.usb 1",
    ]
    assert {member: char.value for member, char in acc.member_chars.items()} == {
        "switch.outlet_1": True,
        "switch.outlet_2": False,
        "switch.usb_1": False,
    }

    # A member without a state at startup syncs once its state shows up
    hass.states.async_set("switch.usb_1", STATE_ON)
    hass.states.async_set("switch.outlet_1", STATE_OFF)
    await hass.async_block_till_done()
    assert {member: char.value for member, char in acc.member_chars.items()} == {
        "switch.outlet_1": False,
        "switch.outlet_2": False,
        "switch.usb_1": True,
    }

    call_turn_on = async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_ON)
    call_turn_off = async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_OFF)

    acc.member_chars["switch.outlet_2"].client_update_value(True)
    await hass.async_block_till_done()
    assert [call.data[TargetKey.ENTITY_ID] for call in call_turn_on] == [
        "switch.outlet_2"
    ]

    acc.member_chars["switch.usb_1"].client_update_value(False)
    await hass.async_block_till_done()
    assert [call.data[TargetKey.ENTITY_ID] for call in call_turn_off] == [
        "switch.usb_1"
    ]
    assert len(events) == 2

    # A failed toggle puts the service back to the state of its member
    async_mock_service(
        hass,
        SWITCH_DOMAIN,
        SwitchService.TURN_ON,
        raise_exception=HomeAssistantError("nope"),
    )
    acc.member_chars["switch.outlet_1"].client_update_value(True)
    await hass.async_block_till_done()
    assert acc.member_chars["switch.outlet_1"].value is False

    # Editing the group makes it unavailable before it comes back with its new members
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(entity_id, STATE_UNAVAILABLE)
        await hass.async_block_till_done()
        hass.states.async_set(entity_id, STATE_ON, {ATTR_ENTITY_ID: members[:2]})
        await hass.async_block_till_done()
    mock_reload.assert_called_once()


async def test_multi_outlet_built_while_unavailable(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a multi outlet built while unavailable reloads once it comes back."""
    hass.states.async_set("switch.strip", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 2, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.member_chars == {}

    # A switch group comes back with its members, and any other switch without them
    # A group in all mode comes back unknown while one of its members is unavailable
    for state in (STATE_ON, STATE_UNKNOWN):
        for attrs in ({ATTR_ENTITY_ID: ["switch.outlet_1"]}, {}):
            with patch.object(acc, "async_reload") as mock_reload:
                hass.states.async_set("switch.strip", STATE_UNAVAILABLE)
                await hass.async_block_till_done()
                hass.states.async_set("switch.strip", state, attrs)
                await hass.async_block_till_done()
            mock_reload.assert_called_once()


async def test_multi_outlet_member_unavailable(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a member keeps its last value while unavailable or unknown."""
    hass.states.async_set("switch.outlet_1", STATE_ON)
    hass.states.async_set(
        "switch.strip", STATE_ON, {ATTR_ENTITY_ID: ["switch.outlet_1"]}
    )
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()

    for state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        hass.states.async_set("switch.outlet_1", state)
        await hass.async_block_till_done()
        assert acc.member_chars["switch.outlet_1"].value is True

    # The group update syncs every member, which skips them the same way
    hass.states.async_set(
        "switch.strip", STATE_OFF, {ATTR_ENTITY_ID: ["switch.outlet_1"]}
    )
    await hass.async_block_till_done()
    assert acc.member_chars["switch.outlet_1"].value is True


async def test_multi_outlet_members_change_before_run(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a group whose members change before the accessory runs reloads it."""
    hass.states.async_set(
        "switch.strip", STATE_ON, {ATTR_ENTITY_ID: ["switch.outlet_1"]}
    )
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 1, None)

    hass.states.async_set(
        "switch.strip",
        STATE_ON,
        {ATTR_ENTITY_ID: ["switch.outlet_1", "switch.outlet_2"]},
    )
    await hass.async_block_till_done()
    # The real reload stops the accessory before async_reload returns
    with patch.object(acc, "async_reload", side_effect=acc.async_stop) as mock_reload:
        acc.run()
        await hass.async_block_till_done()
    mock_reload.assert_called_once()
    assert acc._subscriptions == []


async def test_multi_outlet_unknown_group_syncs_members(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a group that is unknown when the accessory runs still syncs its members."""
    hass.states.async_set("switch.outlet_1", STATE_ON)
    hass.states.async_set(
        "switch.strip", STATE_UNKNOWN, {ATTR_ENTITY_ID: ["switch.outlet_1"]}
    )
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 1, None)
    hk_driver.add_accessory(acc)

    hass.states.async_set("switch.outlet_1", STATE_OFF)
    await hass.async_block_till_done()
    acc.run()
    await hass.async_block_till_done()
    assert acc.member_chars["switch.outlet_1"].value is False


async def test_multi_outlet_write_to_unavailable_member(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a write to an unavailable member shows its last value again."""
    members = ["switch.outlet_1", "switch.outlet_2"]
    hass.states.async_set("switch.outlet_1", STATE_ON)
    hass.states.async_set("switch.outlet_2", STATE_ON)
    hass.states.async_set("switch.strip", STATE_ON, {ATTR_ENTITY_ID: members})
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_turn_off = async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_OFF)

    hass.states.async_set("switch.outlet_1", STATE_UNAVAILABLE)
    await hass.async_block_till_done()
    acc.member_chars["switch.outlet_1"].client_update_value(False)
    await hass.async_block_till_done()
    assert call_turn_off == []
    assert acc.member_chars["switch.outlet_1"].value is True


async def test_multi_outlet_repeated_member(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a member listed twice in a switch group gets one outlet."""
    hass.states.async_set("switch.outlet_1", STATE_ON)
    hass.states.async_set(
        "switch.strip",
        STATE_ON,
        {ATTR_ENTITY_ID: ["switch.outlet_1", "switch.outlet_1"]},
    )
    await hass.async_block_till_done()
    acc = MultiOutlet(hass, hk_driver, "MultiOutlet", "switch.strip", 1, None)
    hk_driver.add_accessory(acc)

    assert [serv for serv in acc.services if serv.display_name == SERV_OUTLET] == [
        acc.member_chars["switch.outlet_1"].service
    ]


@pytest.mark.parametrize(
    ("entity_id", "attrs"),
    [
        ("automation.test", {}),
        ("input_boolean.test", {}),
        ("remote.test", {}),
        ("switch.test", {}),
    ],
)
async def test_switch_set_state(
    hass: HomeAssistant, hk_driver, entity_id, attrs, events: list[Event]
) -> None:
    """Test if accessory and HA are updated accordingly."""
    domain = split_entity_id(entity_id)[0]

    hass.states.async_set(entity_id, None, attrs)
    await hass.async_block_till_done()
    acc = Switch(hass, hk_driver, "Switch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 8  # Switch

    assert acc.activate_only is False
    assert acc.char_on.value is False

    hass.states.async_set(entity_id, STATE_ON, attrs)
    await hass.async_block_till_done()
    assert acc.char_on.value is True

    hass.states.async_set(entity_id, STATE_OFF, attrs)
    await hass.async_block_till_done()
    assert acc.char_on.value is False

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, domain, "turn_on")
    call_turn_off = async_mock_service(hass, domain, "turn_off")

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_on.client_update_value(False)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


async def test_valve_switch_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if Valve accessory and HA are updated accordingly."""
    entity_id = "switch.valve_test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()

    acc = ValveSwitch(hass, hk_driver, "Valve", entity_id, 2, {CONF_TYPE: TYPE_FAUCET})
    acc.run()
    await hass.async_block_till_done()
    assert acc.category == 29  # Faucet
    assert acc.char_valve_type.value == 3  # Water faucet

    acc = ValveSwitch(hass, hk_driver, "Valve", entity_id, 3, {CONF_TYPE: TYPE_SHOWER})
    acc.run()
    await hass.async_block_till_done()
    assert acc.category == 30  # Shower
    assert acc.char_valve_type.value == 2  # Shower head

    acc = ValveSwitch(
        hass, hk_driver, "Valve", entity_id, 4, {CONF_TYPE: TYPE_SPRINKLER}
    )
    acc.run()
    await hass.async_block_till_done()
    assert acc.category == 28  # Sprinkler
    assert acc.char_valve_type.value == 1  # Irrigation

    acc = ValveSwitch(hass, hk_driver, "Valve", entity_id, 5, {CONF_TYPE: TYPE_VALVE})
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 5
    assert acc.category == 29  # Faucet

    assert acc.char_active.value == 0
    assert acc.char_in_use.value == 0
    assert acc.char_valve_type.value == 0  # Generic Valve

    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert acc.char_active.value == 1
    assert acc.char_in_use.value == 1

    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0
    assert acc.char_in_use.value == 0

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, "switch", SwitchService.TURN_ON)
    call_turn_off = async_mock_service(hass, "switch", SwitchService.TURN_OFF)

    acc.char_active.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 1
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_active.client_update_value(0)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 0
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


async def test_valve_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if Valve accessory and HA are updated accordingly."""
    entity_id = "valve.valve_test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()

    acc = Valve(hass, hk_driver, "Valve", entity_id, 5, {})
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 5
    assert acc.category == 29  # Faucet

    assert acc.char_active.value == 0
    assert acc.char_in_use.value == 0
    assert acc.char_valve_type.value == 0  # Generic Valve

    hass.states.async_set(entity_id, STATE_OPEN)
    await hass.async_block_till_done()
    assert acc.char_active.value == 1
    assert acc.char_in_use.value == 1

    hass.states.async_set(entity_id, STATE_CLOSED)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0
    assert acc.char_in_use.value == 0

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, "valve", ValveService.OPEN)
    call_turn_off = async_mock_service(hass, "valve", ValveService.CLOSE)

    acc.char_active.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 1
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_active.client_update_value(0)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 0
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


@pytest.mark.parametrize(
    ("valve_type", "category", "homekit_valve_type"),
    [
        pytest.param(TYPE_FAUCET, 29, 3, id="faucet"),
        pytest.param(TYPE_SHOWER, 30, 2, id="shower"),
        pytest.param(TYPE_SPRINKLER, 28, 1, id="sprinkler"),
        pytest.param(TYPE_VALVE, 29, 0, id="generic"),
    ],
)
async def test_valve_type(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    valve_type: str,
    category: int,
    homekit_valve_type: int,
) -> None:
    """Test native valve HomeKit type configuration."""
    entity_id = f"valve.{valve_type}"
    hass.states.async_set(entity_id, STATE_CLOSED)

    acc = Valve(
        hass,
        hk_driver,
        "Valve",
        entity_id,
        5,
        {CONF_TYPE: valve_type},
    )

    assert acc.category == category
    assert acc.char_valve_type.value == homekit_valve_type


async def test_vacuum_set_state_with_returnhome_and_start_support(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if Vacuum accessory and HA are updated accordingly."""
    entity_id = "vacuum.roomba"

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME
            | VacuumEntityFeature.START
        },
    )
    await hass.async_block_till_done()

    acc = Vacuum(hass, hk_driver, "Vacuum", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.aid == 2
    assert acc.category == 8  # Switch

    assert acc.char_on.value == 0

    hass.states.async_set(
        entity_id,
        VacuumActivity.CLEANING,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME
            | VacuumEntityFeature.START
        },
    )
    await hass.async_block_till_done()
    assert acc.char_on.value == 1

    hass.states.async_set(
        entity_id,
        VacuumActivity.DOCKED,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.RETURN_HOME
            | VacuumEntityFeature.START
        },
    )
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    # Set from HomeKit
    call_start = async_mock_service(hass, VACUUM_DOMAIN, VacuumService.START)
    call_return_to_base = async_mock_service(
        hass, VACUUM_DOMAIN, VacuumService.RETURN_TO_BASE
    )

    acc.char_on.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_on.value == 1
    assert call_start
    assert call_start[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_on.client_update_value(0)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0
    assert call_return_to_base
    assert call_return_to_base[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


async def test_vacuum_set_state_without_returnhome_support(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test a Vacuum accessory without return home support stops the vacuum."""
    entity_id = "vacuum.roomba"
    attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: VacuumEntityFeature.START
        | VacuumEntityFeature.STOP
    }

    hass.states.async_set(entity_id, VacuumActivity.IDLE, attrs)
    await hass.async_block_till_done()

    acc = Vacuum(hass, hk_driver, "Vacuum", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.aid == 2
    assert acc.category == 8  # Switch

    assert acc.char_on.value == 0

    hass.states.async_set(entity_id, VacuumActivity.CLEANING, attrs)
    await hass.async_block_till_done()
    assert acc.char_on.value == 1

    hass.states.async_set(entity_id, VacuumActivity.IDLE, attrs)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    # Set from HomeKit
    call_start = async_mock_service(hass, VACUUM_DOMAIN, VacuumService.START)
    call_stop = async_mock_service(hass, VACUUM_DOMAIN, VacuumService.STOP)

    acc.char_on.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_on.value == 1
    assert call_start
    assert call_start[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_on.client_update_value(0)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0
    assert call_stop
    assert call_stop[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


async def test_lawn_mower_set_state(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if Lawn mower accessory and HA are updated accordingly."""
    entity_id = "lawn_mower.mower"

    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK
            | LawnMowerEntityFeature.START_MOWING
        },
    )
    await hass.async_block_till_done()

    acc = LawnMower(hass, hk_driver, "LawnMower", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()
    assert acc.aid == 2
    assert acc.category == 8  # Switch

    assert acc.char_on.value == 0

    hass.states.async_set(
        entity_id,
        LawnMowerActivity.MOWING,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK
            | LawnMowerEntityFeature.START_MOWING
        },
    )
    await hass.async_block_till_done()
    assert acc.char_on.value == 1

    hass.states.async_set(
        entity_id,
        LawnMowerActivity.DOCKED,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: LawnMowerEntityFeature.DOCK
            | LawnMowerEntityFeature.START_MOWING
        },
    )
    await hass.async_block_till_done()
    assert acc.char_on.value == 0

    # Set from HomeKit
    call_turn_on = async_mock_service(
        hass, LAWN_MOWER_DOMAIN, LawnMowerService.START_MOWING
    )
    call_turn_off = async_mock_service(hass, LAWN_MOWER_DOMAIN, LawnMowerService.DOCK)

    acc.char_on.client_update_value(1)
    await hass.async_block_till_done()
    assert acc.char_on.value == 1
    assert call_turn_on
    assert call_turn_on[0].data[CommonServiceArgument.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_on.client_update_value(0)
    await hass.async_block_till_done()
    assert acc.char_on.value == 0
    assert call_turn_off
    assert call_turn_off[0].data[CommonServiceArgument.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None


async def test_reset_switch(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if switch accessory is reset correctly."""
    domain = "scene"
    entity_id = "scene.test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = Switch(hass, hk_driver, "Switch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.activate_only is True
    assert acc.char_on.value is False

    call_turn_on = async_mock_service(hass, domain, "turn_on")
    call_turn_off = async_mock_service(hass, domain, "turn_off")

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert acc.char_on.value is True
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is True

    future = dt_util.utcnow() + timedelta(seconds=10)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is False

    assert len(events) == 1
    assert not call_turn_off

    acc.char_on.client_update_value(False)
    await hass.async_block_till_done()
    assert acc.char_on.value is False
    assert len(events) == 1


async def test_script_switch(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test if script switch accessory is reset correctly."""
    domain = "script"
    entity_id = "script.test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = Switch(hass, hk_driver, "Switch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.activate_only is True
    assert acc.char_on.value is False

    call_turn_on = async_mock_service(hass, domain, "test")
    call_turn_off = async_mock_service(hass, domain, "turn_off")

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert acc.char_on.value is True
    assert call_turn_on
    assert call_turn_on[0].data == {}
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is True

    future = dt_util.utcnow() + timedelta(seconds=10)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is False

    assert len(events) == 1
    assert not call_turn_off

    acc.char_on.client_update_value(False)
    await hass.async_block_till_done()
    assert acc.char_on.value is False
    assert len(events) == 1


async def test_script_switch_renamed_entity(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    entity_registry: er.EntityRegistry,
    events: list[Event],
) -> None:
    """Test a script still runs after its entity ID was changed."""
    calls = async_mock_service(hass, "test", "script")
    assert await async_setup_component(
        hass,
        SCRIPT_DOMAIN,
        {SCRIPT_DOMAIN: {"original": {"sequence": [{"action": "test.script"}]}}},
    )
    await hass.async_block_till_done()

    entity_id = "script.renamed"
    entity_registry.async_update_entity("script.original", new_entity_id=entity_id)
    await hass.async_block_till_done()

    acc = Switch(hass, hk_driver, "Switch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert len(events) == 1
    assert events[-1].data[ATTR_ENTITY_ID] == entity_id
    assert events[-1].data[ATTR_SERVICE] == "original"


async def test_script_switch_reused_entity_id(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the right script runs when another script takes over an entity ID."""
    calls = async_mock_service(hass, "test", "script")
    assert await async_setup_component(
        hass,
        SCRIPT_DOMAIN,
        {
            SCRIPT_DOMAIN: {
                key: {"sequence": [{"action": "test.script", "data": {"key": key}}]}
                for key in ("first", "second")
            }
        },
    )
    await hass.async_block_till_done()

    before = Switch(hass, hk_driver, "Before", "script.first", 2, None)
    before.run()

    entity_registry.async_update_entity("script.first", new_entity_id="script.renamed")
    await hass.async_block_till_done()
    entity_registry.async_update_entity("script.second", new_entity_id="script.first")
    await hass.async_block_till_done()

    # An accessory from before the change still runs its own script.
    before.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert [call.data["key"] for call in calls] == ["first"]

    # An accessory created after the change runs the script that has the ID now.
    after = Switch(hass, hk_driver, "After", "script.first", 3, None)
    after.run()
    after.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert [call.data["key"] for call in calls] == ["first", "second"]


@pytest.mark.parametrize(
    ("domain", "service"),
    [
        pytest.param(
            "input_select", InputSelectService.SELECT_OPTION, id="input_select"
        ),
        pytest.param("select", SelectService.SELECT_OPTION, id="select"),
    ],
)
async def test_input_select_switch(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    domain: str,
    service: str,
) -> None:
    """Test if select switch accessory is handled correctly."""
    entity_id = f"{domain}.test"

    hass.states.async_set(
        entity_id,
        "option1",
        {SelectEntityCapabilityAttribute.OPTIONS: ["option1", "option2", "option3"]},
    )
    await hass.async_block_till_done()
    acc = SelectSwitch(hass, hk_driver, "SelectSwitch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    switch_service = acc.get_service(SERV_OUTLET)
    configured_name_char = switch_service.get_characteristic(CHAR_CONFIGURED_NAME)
    assert configured_name_char.value == "option1"

    assert acc.select_chars["option1"].value is True
    assert acc.select_chars["option2"].value is False
    assert acc.select_chars["option3"].value is False

    call_select_option = async_mock_service(hass, domain, service)
    acc.select_chars["option2"].client_update_value(True)
    await hass.async_block_till_done()

    assert call_select_option
    assert call_select_option[0].data == {"entity_id": entity_id, "option": "option2"}
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    hass.states.async_set(
        entity_id,
        "option2",
        {SelectEntityCapabilityAttribute.OPTIONS: ["option1", "option2", "option3"]},
    )
    await hass.async_block_till_done()
    assert acc.select_chars["option1"].value is False
    assert acc.select_chars["option2"].value is True
    assert acc.select_chars["option3"].value is False

    hass.states.async_set(
        entity_id,
        "option3",
        {SelectEntityCapabilityAttribute.OPTIONS: ["option1", "option2", "option3"]},
    )
    await hass.async_block_till_done()
    assert acc.select_chars["option1"].value is False
    assert acc.select_chars["option2"].value is False
    assert acc.select_chars["option3"].value is True

    hass.states.async_set(
        entity_id,
        "invalid",
        {SelectEntityCapabilityAttribute.OPTIONS: ["option1", "option2", "option3"]},
    )
    await hass.async_block_till_done()
    assert acc.select_chars["option1"].value is False
    assert acc.select_chars["option2"].value is False
    assert acc.select_chars["option3"].value is False


@pytest.mark.parametrize(
    ("domain", "service"),
    [
        pytest.param(
            "input_select", InputSelectService.SELECT_OPTION, id="input_select"
        ),
        pytest.param("select", SelectService.SELECT_OPTION, id="select"),
    ],
)
async def test_select_switch_turn_off(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    domain: str,
    service: str,
) -> None:
    """Test switching off outlets of a select does not select their options."""
    entity_id = f"{domain}.test"

    hass.states.async_set(
        entity_id,
        "option1",
        {SelectEntityCapabilityAttribute.OPTIONS: ["option1", "option2", "option3"]},
    )
    await hass.async_block_till_done()
    acc = SelectSwitch(hass, hk_driver, "SelectSwitch", entity_id, 1, None)
    hk_driver.add_accessory(acc)
    acc.run()
    await hass.async_block_till_done()
    call_select_option = async_mock_service(hass, domain, service)

    async def async_switch_outlets(values: dict[str, bool]) -> list[str]:
        """Switch outlets in one request and return the ones that are on."""
        await hk_driver.async_set_characteristics(
            {
                HAP_REPR_CHARS: [
                    {
                        HAP_REPR_AID: acc.aid,
                        HAP_REPR_IID: acc.select_chars[option].to_HAP()[HAP_REPR_IID],
                        HAP_REPR_VALUE: value,
                    }
                    for option, value in values.items()
                ]
            },
            "mock_addr",
        )
        await hass.async_block_till_done()
        return [option for option, char in acc.select_chars.items() if char.value]

    # Switching all outlets off selects nothing, the current one is switched back on
    with patch.object(acc, "publish") as publish:
        assert await async_switch_outlets(
            {"option1": False, "option2": False, "option3": False}
        ) == ["option1"]
    publish.assert_called_once_with(True, acc.select_chars["option1"], None, False)
    assert not call_select_option
    assert not events

    # Switching one outlet on and the others off selects only that option
    assert await async_switch_outlets(
        {"option1": False, "option2": True, "option3": False}
    ) == ["option2"]
    assert [call.data["option"] for call in call_select_option] == ["option2"]
    assert len(events) == 1

    # The select is still on option1, so switching option2 off shows option1 again
    assert await async_switch_outlets({"option2": False}) == ["option1"]
    assert len(call_select_option) == 1
    assert len(events) == 1


@pytest.mark.parametrize(
    ("domain", "service"),
    [
        pytest.param(
            "input_select", InputSelectService.SELECT_OPTION, id="input_select"
        ),
        pytest.param("select", SelectService.SELECT_OPTION, id="select"),
    ],
)
async def test_select_switch_with_options_needing_name_cleanup(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    domain: str,
    service: str,
) -> None:
    """Test select options altered by HomeKit name cleanup still sync state."""
    entity_id = f"{domain}.test"
    options = ["always_on", "always on"]

    hass.states.async_set(
        entity_id, "always_on", {SelectEntityCapabilityAttribute.OPTIONS: options}
    )
    await hass.async_block_till_done()
    acc = SelectSwitch(hass, hk_driver, "SelectSwitch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    outlets = [serv for serv in acc.services if serv.display_name == SERV_OUTLET]
    assert [serv.get_characteristic(CHAR_NAME).value for serv in outlets] == [
        "always on",
        "always on",
    ]
    assert [
        serv.get_characteristic(CHAR_CONFIGURED_NAME).value for serv in outlets
    ] == ["always on", "always on"]

    assert {option: char.value for option, char in acc.select_chars.items()} == {
        "always_on": True,
        "always on": False,
    }

    hass.states.async_set(
        entity_id, "always on", {SelectEntityCapabilityAttribute.OPTIONS: options}
    )
    await hass.async_block_till_done()
    assert {option: char.value for option, char in acc.select_chars.items()} == {
        "always_on": False,
        "always on": True,
    }

    call_select_option = async_mock_service(hass, domain, service)
    acc.select_chars["always_on"].client_update_value(True)
    await hass.async_block_till_done()

    assert call_select_option
    assert call_select_option[0].data == {
        "entity_id": entity_id,
        "option": "always_on",
    }
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None


@pytest.mark.parametrize(
    "domain",
    ["button", "input_button"],
)
async def test_button_switch(
    hass: HomeAssistant, hk_driver, events: list[Event], domain
) -> None:
    """Test switch accessory from a (input) button entity."""
    entity_id = f"{domain}.test"

    hass.states.async_set(entity_id, None)
    await hass.async_block_till_done()
    acc = Switch(hass, hk_driver, "Switch", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.activate_only is True
    assert acc.char_on.value is False

    call_press = async_mock_service(hass, domain, "press")

    acc.char_on.client_update_value(True)
    await hass.async_block_till_done()
    assert acc.char_on.value is True
    assert len(call_press) == 1
    assert call_press[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    future = dt_util.utcnow() + timedelta(seconds=1)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is True

    future = dt_util.utcnow() + timedelta(seconds=10)
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()
    assert acc.char_on.value is False

    assert len(events) == 1
    assert len(call_press) == 1

    acc.char_on.client_update_value(False)
    await hass.async_block_till_done()
    assert acc.char_on.value is False
    assert len(events) == 1


async def test_valve_switch_with_set_duration_characteristic(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test valve switch with set duration characteristic."""
    entity_id = "switch.sprinkler"

    hass.states.async_set(entity_id, STATE_OFF)
    hass.states.async_set("input_number.valve_duration", "0")
    await hass.async_block_till_done()

    # Mock switch services to prevent errors
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_ON)
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_OFF)

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        {"type": "sprinkler", "linked_valve_duration": "input_number.valve_duration"},
    )
    acc.run()
    await hass.async_block_till_done()

    # Assert initial state is synced
    assert acc.get_duration() == 0

    # Simulate setting duration from HomeKit
    call_set_value = async_mock_service(
        hass, INPUT_NUMBER_DOMAIN, InputNumberService.SET_VALUE
    )
    acc.char_set_duration.client_update_value(300)
    await hass.async_block_till_done()
    assert call_set_value
    assert call_set_value[0].data == {
        "entity_id": "input_number.valve_duration",
        "value": 300,
    }

    # Assert state change in Home Assistant is synced to HomeKit
    hass.states.async_set("input_number.valve_duration", "600")
    await hass.async_block_till_done()
    assert acc.get_duration() == 600

    # Test fallback if no state is set
    hass.states.async_remove("input_number.valve_duration")
    await hass.async_block_till_done()
    assert acc.get_duration() == 0

    # Test remaining duration fallback if no end time is linked
    assert acc.get_remaining_duration() == 0


async def test_valve_switch_with_remaining_duration_characteristic(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test valve switch with remaining duration characteristic."""
    entity_id = "switch.sprinkler"

    hass.states.async_set(entity_id, STATE_OFF)
    hass.states.async_set("sensor.valve_end_time", dt_util.utcnow().isoformat())
    await hass.async_block_till_done()

    # Mock switch services to prevent errors
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_ON)
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_OFF)

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        {"type": "sprinkler", "linked_valve_end_time": "sensor.valve_end_time"},
    )
    acc.run()
    await hass.async_block_till_done()

    # Assert initial state is synced
    assert acc.get_remaining_duration() == 0

    # Simulate remaining duration update from Home Assistant
    with freeze_time(dt_util.utcnow()):
        hass.states.async_set(
            "sensor.valve_end_time",
            (dt_util.utcnow() + timedelta(seconds=90)).isoformat(),
        )
        await hass.async_block_till_done()

        # Assert remaining duration is calculated correctly based on end time
        assert acc.get_remaining_duration() == 90

    # Test fallback if no state is set
    hass.states.async_remove("sensor.valve_end_time")
    await hass.async_block_till_done()
    assert acc.get_remaining_duration() == 0

    # Test get duration fallback if no duration is linked
    assert acc.get_duration() == 0


async def test_valve_switch_with_duration_characteristics(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test valve switch with set duration and remaining duration characteristics."""
    entity_id = "switch.sprinkler"

    # Test with duration and end time entities linked
    hass.states.async_set(entity_id, STATE_OFF)
    hass.states.async_set("input_number.valve_duration", "300")
    hass.states.async_set("sensor.valve_end_time", dt_util.utcnow().isoformat())
    await hass.async_block_till_done()

    # Mock switch services to prevent errors
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_ON)
    async_mock_service(hass, SWITCH_DOMAIN, SwitchService.TURN_OFF)
    # Mock input_number service for set_duration calls
    call_set_value = async_mock_service(
        hass, INPUT_NUMBER_DOMAIN, InputNumberService.SET_VALUE
    )

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        {
            "type": "sprinkler",
            "linked_valve_duration": "input_number.valve_duration",
            "linked_valve_end_time": "sensor.valve_end_time",
        },
    )
    acc.run()
    await hass.async_block_till_done()

    # Test update_duration_chars with both characteristics
    with freeze_time(dt_util.utcnow()):
        hass.states.async_set(
            "sensor.valve_end_time",
            (dt_util.utcnow() + timedelta(seconds=60)).isoformat(),
        )
        hass.states.async_set(entity_id, STATE_OFF)
        await hass.async_block_till_done()
        assert acc.char_set_duration.value == 300
        assert acc.get_remaining_duration() == 60

    # Test get_duration fallback with invalid state
    hass.states.async_set("input_number.valve_duration", "invalid")
    await hass.async_block_till_done()
    assert acc.get_duration() == 0

    # Test get_remaining_duration fallback with invalid state
    hass.states.async_set("sensor.valve_end_time", "invalid")
    await hass.async_block_till_done()
    assert acc.get_remaining_duration() == 0

    # Test get_remaining_duration with end time in the past
    hass.states.async_set(
        "sensor.valve_end_time",
        (dt_util.utcnow() - timedelta(seconds=10)).isoformat(),
    )
    await hass.async_block_till_done()
    assert acc.get_remaining_duration() == 0

    # Test set_duration with negative value
    acc.set_duration(-10)
    await hass.async_block_till_done()
    assert acc.get_duration() == 0
    # Verify the service was called with correct parameters
    assert len(call_set_value) == 1
    assert call_set_value[0].data == {
        "entity_id": "input_number.valve_duration",
        "value": -10,
    }

    # Test set_duration with negative state
    hass.states.async_set("sensor.valve_duration", -10)
    await hass.async_block_till_done()
    assert acc.get_duration() == 0


@pytest.mark.parametrize(
    ("entity_id", "state", "accessory_class", "config"),
    [
        pytest.param(
            "switch.sprinkler",
            STATE_OFF,
            ValveSwitch,
            {
                "type": "sprinkler",
                "linked_valve_duration": "number.valve_duration",
                "linked_valve_end_time": "sensor.valve_end_time",
            },
            id="switch",
        ),
        pytest.param(
            "valve.sprinkler",
            STATE_CLOSED,
            Valve,
            {
                "linked_valve_duration": "number.valve_duration",
                "linked_valve_end_time": "sensor.valve_end_time",
            },
            id="valve",
        ),
    ],
)
async def test_valve_with_duration_characteristics(
    hass: HomeAssistant,
    hk_driver: HomeDriver,
    events: list[Event],
    entity_id: str,
    state: str,
    accessory_class: type[Valve | ValveSwitch],
    config: dict[str, str],
) -> None:
    """Test valve with set duration and remaining duration characteristics."""
    # Test with duration and end time entities linked
    hass.states.async_set(entity_id, state)
    hass.states.async_set(
        "number.valve_duration",
        "900",
        {"min": 60, "max": 10800, "step": 60},
    )
    hass.states.async_set("sensor.valve_end_time", dt_util.utcnow().isoformat())
    await hass.async_block_till_done()

    acc = accessory_class(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        config,
    )
    acc.run()
    await hass.async_block_till_done()

    assert acc.char_set_duration.value == 900
    assert acc.char_set_duration.properties["minValue"] == 60
    assert acc.char_set_duration.properties["maxValue"] == 10800
    assert acc.char_set_duration.properties["minStep"] == 60

    call_set_value = async_mock_service(hass, NUMBER_DOMAIN, NumberService.SET_VALUE)
    acc.char_set_duration.client_update_value(300)
    await hass.async_block_till_done()
    assert call_set_value[0].data == {
        "entity_id": "number.valve_duration",
        "value": 300,
    }

    with freeze_time(dt_util.utcnow()):
        hass.states.async_set(
            "sensor.valve_end_time",
            (dt_util.utcnow() + timedelta(seconds=600)).isoformat(),
        )
        await hass.async_block_till_done()
        assert acc.get_duration() == 900
        assert acc.get_remaining_duration() == 600


async def test_duration_characteristic_properties(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test duration characteristic properties from linked attributes."""
    entity_id = "switch.sprinkler"
    linked_duration_entity = "input_number.valve_duration"
    linked_end_time_entity = "sensor.valve_end_time"

    # Case 1: linked input_number has min, max, step attributes
    hass.states.async_set(entity_id, STATE_OFF)
    hass.states.async_set(
        linked_duration_entity,
        "120",
        {
            "min": 10,
            "max": 900,
            "step": 5,
        },
    )
    hass.states.async_set(linked_end_time_entity, dt_util.utcnow().isoformat())
    await hass.async_block_till_done()

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        {
            "type": "sprinkler",
            "linked_valve_duration": linked_duration_entity,
            "linked_valve_end_time": linked_end_time_entity,
        },
    )
    acc.run()
    await hass.async_block_till_done()

    set_duration_props = acc.char_set_duration.properties
    assert set_duration_props["minValue"] == 10
    assert set_duration_props["maxValue"] == 900
    assert set_duration_props["minStep"] == 5

    remaining_duration_props = acc.char_remaining_duration.properties
    assert remaining_duration_props["minValue"] == 0
    assert remaining_duration_props["maxValue"] == 900
    assert remaining_duration_props["minStep"] == 1

    # Case 2: linked input_number missing attributes, should use defaults
    hass.states.async_set(
        linked_duration_entity,
        "60",
        {},  # No min, max, step
    )
    await hass.async_block_till_done()

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        6,
        {
            "type": "sprinkler",
            "linked_valve_duration": linked_duration_entity,
            "linked_valve_end_time": linked_end_time_entity,
        },
    )
    acc.run()
    await hass.async_block_till_done()

    set_duration_props = acc.char_set_duration.properties
    assert set_duration_props["minValue"] == 0
    assert set_duration_props["maxValue"] == 3600
    assert set_duration_props["minStep"] == 1

    remaining_duration_props = acc.char_remaining_duration.properties
    assert remaining_duration_props["minValue"] == 0
    assert remaining_duration_props["maxValue"] == 60 * 60 * 48
    assert remaining_duration_props["minStep"] == 1

    # Case 4: linked input_number missing attribute value, should use defaults
    hass.states.async_set(
        linked_duration_entity,
        "60",
        {
            "min": 900,
            "max": None,  # No value
        },
    )
    await hass.async_block_till_done()

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        6,
        {
            "type": "sprinkler",
            "linked_valve_duration": linked_duration_entity,
            "linked_valve_end_time": linked_end_time_entity,
        },
    )
    acc.run()
    await hass.async_block_till_done()

    set_duration_props = acc.char_set_duration.properties
    assert set_duration_props["minValue"] == 900
    assert set_duration_props["maxValue"] == 3600
    assert set_duration_props["minStep"] == 1

    remaining_duration_props = acc.char_remaining_duration.properties
    assert remaining_duration_props["minValue"] == 0
    assert remaining_duration_props["maxValue"] == 60 * 60 * 48
    assert remaining_duration_props["minStep"] == 1

    # Case 3: linked input_number missing state, should use defaults
    hass.states.async_remove(linked_duration_entity)
    await hass.async_block_till_done()

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        7,
        {
            "type": "sprinkler",
            "linked_valve_duration": linked_duration_entity,
            "linked_valve_end_time": linked_end_time_entity,
        },
    )
    acc.run()
    await hass.async_block_till_done()

    set_duration_props = acc.char_set_duration.properties
    assert set_duration_props["minValue"] == 0
    assert set_duration_props["maxValue"] == 3600
    assert set_duration_props["minStep"] == 1

    remaining_duration_props = acc.char_remaining_duration.properties
    assert remaining_duration_props["minValue"] == 0
    assert remaining_duration_props["maxValue"] == 60 * 60 * 48
    assert remaining_duration_props["minStep"] == 1

    # Case 5: Attribute is not valid
    assert acc._get_linked_duration_property("invalid_property", 1000) == 1000


async def test_remaining_duration_characteristic_fallback(
    hass: HomeAssistant, hk_driver, events: list[Event]
) -> None:
    """Test remaining duration falls back to default only if valve active."""
    entity_id = "switch.sprinkler"

    hass.states.async_set(entity_id, STATE_OFF)
    hass.states.async_set("input_number.valve_duration", "900")
    hass.states.async_set("sensor.valve_end_time", None)
    await hass.async_block_till_done()

    acc = ValveSwitch(
        hass,
        hk_driver,
        "Sprinkler",
        entity_id,
        5,
        {
            "type": "sprinkler",
            "linked_valve_duration": "input_number.valve_duration",
            "linked_valve_end_time": "sensor.valve_end_time",
        },
    )
    acc.run()
    await hass.async_block_till_done()

    # Case 1: Remaining duration should always be 0 when accessory is not in use
    hass.states.async_set(entity_id, STATE_OFF)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 0
    assert acc.get_remaining_duration() == 0

    # Case 2: Remaining duration should fall back to default duration when accessory is
    # in use
    hass.states.async_set(entity_id, STATE_ON)
    await hass.async_block_till_done()
    assert acc.char_in_use.value == 1
    assert acc.get_remaining_duration() == 900

    # Case 3: Remaining duration calculated from linked end time if state is available
    with freeze_time(dt_util.utcnow()):
        # End time is in the futue and valve is in use
        hass.states.async_set(
            "sensor.valve_end_time",
            (dt_util.utcnow() + timedelta(seconds=3600)).isoformat(),
        )
        await hass.async_block_till_done()
        assert acc.char_in_use.value == 1
        assert acc.get_remaining_duration() == 3600

        # End time is in the futue and valve is not in use
        hass.states.async_set(entity_id, STATE_OFF)
        await hass.async_block_till_done()
        assert acc.char_in_use.value == 0
        assert acc.get_remaining_duration() == 3600

        # End time is in the past and valve is in use, returning 0
        hass.states.async_set(entity_id, STATE_ON)
        hass.states.async_set(
            "sensor.valve_end_time",
            (dt_util.utcnow() - timedelta(seconds=3600)).isoformat(),
        )
        await hass.async_block_till_done()
        assert acc.char_in_use.value == 1
        assert acc.get_remaining_duration() == 0

        # End time is in the past and valve is not in use, returning 0
        hass.states.async_set(entity_id, STATE_OFF)
        await hass.async_block_till_done()
        assert acc.char_in_use.value == 0
        assert acc.get_remaining_duration() == 0
