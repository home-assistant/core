"""Test the Z-Wave JS select platform."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from zwave_js_server.const import (
    CURRENT_VALUE_PROPERTY,
    TARGET_VALUE_PROPERTY,
    CommandClass,
)
from zwave_js_server.const.command_class.lock import (
    CURRENT_MODE_PROPERTY,
    TARGET_MODE_PROPERTY,
)
from zwave_js_server.const.command_class.protection import LOCAL_PROPERTY
from zwave_js_server.const.command_class.sound_switch import (
    DEFAULT_TONE_ID_PROPERTY,
    TONE_ID_PROPERTY,
    ToneID,
)
from zwave_js_server.event import Event
from zwave_js_server.model.node import Node

from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.fan import DOMAIN as FAN_DOMAIN
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.components.zwave_js.helpers import ZwaveValueMatcher
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNKNOWN, EntityCategory, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from .common import SCHLAGE_BE469_LOCK_ENTITY, replace_value_of_zwave_value

DEFAULT_TONE_SELECT_ENTITY = "select.indoor_siren_6_default_tone_2"
PROTECTION_SELECT_ENTITY = "select.family_room_combo_local_protection_state"
MULTILEVEL_SWITCH_SELECT_ENTITY = "select.outside_front_door_siren"


async def test_default_tone_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    aeotec_zw164_siren: Node,
    integration: ConfigEntry,
) -> None:
    """Test the default tone select entity."""
    node = aeotec_zw164_siren
    state = hass.states.get(DEFAULT_TONE_SELECT_ENTITY)

    assert state
    assert state.state == "17ALAR~1 (35 sec)"
    attr = state.attributes
    assert attr["options"] == [
        "01DING~1 (5 sec)",
        "02DING~1 (9 sec)",
        "03TRAD~1 (11 sec)",
        "04ELEC~1 (2 sec)",
        "05WEST~1 (13 sec)",
        "06CHIM~1 (7 sec)",
        "07CUCK~1 (31 sec)",
        "08TRAD~1 (6 sec)",
        "09SMOK~1 (11 sec)",
        "10SMOK~1 (6 sec)",
        "11FIRE~1 (35 sec)",
        "12COSE~1 (5 sec)",
        "13KLAX~1 (38 sec)",
        "14DEEP~1 (41 sec)",
        "15WARN~1 (37 sec)",
        "16TORN~1 (46 sec)",
        "17ALAR~1 (35 sec)",
        "18DEEP~1 (62 sec)",
        "19ALAR~1 (15 sec)",
        "20ALAR~1 (7 sec)",
        "21DIGI~1 (8 sec)",
        "22ALER~1 (64 sec)",
        "23SHIP~1 (4 sec)",
        "25CHRI~1 (4 sec)",
        "26GONG~1 (12 sec)",
        "27SING~1 (1 sec)",
        "28TONA~1 (5 sec)",
        "29UPWA~1 (2 sec)",
        "30DOOR~1 (27 sec)",
    ]

    entity_entry = entity_registry.async_get(DEFAULT_TONE_SELECT_ENTITY)

    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG

    # Test select option with string value
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": DEFAULT_TONE_SELECT_ENTITY, "option": "30DOOR~1 (27 sec)"},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "defaultToneId",
    }
    assert args["value"] == 30

    client.async_send_command.reset_mock()

    # Test value update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Sound Switch",
                "commandClass": 121,
                "endpoint": 2,
                "property": "defaultToneId",
                "newValue": 30,
                "prevValue": 17,
                "propertyName": "defaultToneId",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(DEFAULT_TONE_SELECT_ENTITY)
    assert state
    assert state.state == "30DOOR~1 (27 sec)"


@pytest.fixture(name="aeotec_zw164_siren_no_tone_id_endpoint_2")
def aeotec_zw164_siren_no_tone_id_endpoint_2_fixture(
    client: MagicMock, aeotec_zw164_siren_state: dict[str, Any]
) -> Node:
    """Mock an Aeotec ZW164 siren without the tone ID value on endpoint 2."""
    node = Node(client, aeotec_zw164_siren_state)
    del node.values[f"{node.node_id}-{CommandClass.SOUND_SWITCH}-2-{TONE_ID_PROPERTY}"]
    client.driver.controller.nodes[node.node_id] = node
    return node


@pytest.mark.parametrize(
    ("endpoint", "entity_id"),
    [
        pytest.param(1, "select.indoor_siren_6_default_tone", id="endpoint_1"),
        pytest.param(2, None, id="endpoint_2_no_tone_id"),
        pytest.param(8, "select.indoor_siren_6_default_tone_8", id="endpoint_8"),
    ],
)
async def test_default_tone_select_requires_tone_id(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    aeotec_zw164_siren_no_tone_id_endpoint_2: Node,
    integration: MockConfigEntry,
    endpoint: int,
    entity_id: str | None,
) -> None:
    """Test a default tone select is only created on endpoints with a tone ID value."""
    unique_id = (
        f"{client.driver.controller.home_id}"
        f".{aeotec_zw164_siren_no_tone_id_endpoint_2.node_id}"
        f"-{CommandClass.SOUND_SWITCH}-{endpoint}-{DEFAULT_TONE_ID_PROPERTY}"
    )
    assert (
        entity_registry.async_get_entity_id(SELECT_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )


async def test_protection_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    inovelli_lzw36: Node,
    integration: ConfigEntry,
) -> None:
    """Test the default tone select entity."""
    node = inovelli_lzw36
    state = hass.states.get(PROTECTION_SELECT_ENTITY)

    assert state
    assert state.state == "Unprotected"
    attr = state.attributes
    assert attr["options"] == [
        "Unprotected",
        "ProtectedBySequence",
        "NoOperationPossible",
    ]

    entity_entry = entity_registry.async_get(PROTECTION_SELECT_ENTITY)

    assert entity_entry
    assert entity_entry.entity_category is EntityCategory.CONFIG

    # Test select option with string value
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": PROTECTION_SELECT_ENTITY, "option": "ProtectedBySequence"},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 117,
        "property": "local",
    }
    assert args["value"] == 1

    client.async_send_command.reset_mock()

    # Test value update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Protection",
                "commandClass": 117,
                "endpoint": 0,
                "property": "local",
                "newValue": 1,
                "prevValue": 0,
                "propertyName": "local",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(PROTECTION_SELECT_ENTITY)
    assert state
    assert state.state == "ProtectedBySequence"

    # Test null value
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Protection",
                "commandClass": 117,
                "endpoint": 0,
                "property": "local",
                "newValue": None,
                "prevValue": 1,
                "propertyName": "local",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(PROTECTION_SELECT_ENTITY)
    assert state
    assert state.state == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("value_property", "entity_id"),
    [
        pytest.param(
            "local", "select.smart_switch_7_local_protection_state", id="local"
        ),
        pytest.param("rf", "select.smart_switch_7_rf_protection_state", id="rf"),
        pytest.param("exclusiveControlNodeId", None, id="exclusive_control_node_id"),
        pytest.param("timeout", None, id="timeout"),
    ],
)
async def test_protection_select_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    aeotec_smart_switch_7: Node,
    integration: MockConfigEntry,
    value_property: str,
    entity_id: str | None,
) -> None:
    """Test Protection CC selects are created only for the local and RF values."""
    unique_id = (
        f"{client.driver.controller.home_id}.{aeotec_smart_switch_7.node_id}"
        f"-{CommandClass.PROTECTION}-0-{value_property}"
    )
    assert (
        entity_registry.async_get_entity_id(SELECT_DOMAIN, DOMAIN, unique_id)
        == entity_id
    )


async def test_protection_select_entity(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aeotec_smart_switch_7: Node,
    integration: MockConfigEntry,
) -> None:
    """Test a Protection CC select is a config entity enabled by default."""
    entity_id = "select.smart_switch_7_rf_protection_state"
    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.disabled_by is None
    assert hass.states.get(entity_id)


@pytest.mark.parametrize(
    ("entity_id", "unique_id_suffix", "disabled_by"),
    [
        pytest.param(
            "select.connect_roller_shutter_local_protection_state",
            "117-1-local",
            None,
            id="endpoint_1_local",
        ),
        pytest.param(
            "select.connect_roller_shutter_rf_protection_state",
            "117-1-rf",
            None,
            id="endpoint_1_rf",
        ),
        pytest.param(
            "select.connect_roller_shutter_local_protection_state_2",
            "117-2-local",
            er.RegistryEntryDisabler.INTEGRATION,
            id="endpoint_2_local",
        ),
        pytest.param(
            "select.connect_roller_shutter_rf_protection_state_2",
            "117-2-rf",
            er.RegistryEntryDisabler.INTEGRATION,
            id="endpoint_2_rf",
        ),
    ],
)
async def test_merten_507801_protection_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    merten_507801: Node,
    integration: MockConfigEntry,
    entity_id: str,
    unique_id_suffix: str,
    disabled_by: er.RegistryEntryDisabler | None,
) -> None:
    """Test Merten 507801 endpoint 2 Protection selects are disabled by default."""
    entry = entity_registry.async_get(entity_id)
    assert entry
    assert entry.unique_id.endswith(f".{merten_507801.node_id}-{unique_id_suffix}")
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.disabled_by is disabled_by


async def test_multilevel_switch_select(
    hass: HomeAssistant, client, fortrezz_ssa1_siren, integration
) -> None:
    """Test Multilevel Switch CC based select entity."""
    node = fortrezz_ssa1_siren
    state = hass.states.get(MULTILEVEL_SWITCH_SELECT_ENTITY)

    assert state
    assert state.state == "Off"
    attr = state.attributes
    assert attr["options"] == [
        "Off",
        "Strobe ONLY",
        "Siren ONLY",
        "Siren & Strobe FULL Alarm",
    ]

    # Test select option with string value
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": MULTILEVEL_SWITCH_SELECT_ENTITY, "option": "Strobe ONLY"},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 38,
        "property": "targetValue",
    }
    assert args["value"] == 33

    client.async_send_command.reset_mock()

    # Test value update from value updated event
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Multilevel Switch",
                "commandClass": 38,
                "endpoint": 0,
                "property": "currentValue",
                "newValue": 33,
                "prevValue": 0,
                "propertyName": "currentValue",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(MULTILEVEL_SWITCH_SELECT_ENTITY)
    assert state.state == "Strobe ONLY"


@pytest.mark.parametrize(
    ("domain", "entity_id"),
    [
        pytest.param(SELECT_DOMAIN, MULTILEVEL_SWITCH_SELECT_ENTITY, id="select"),
        pytest.param(LIGHT_DOMAIN, None, id="light"),
        pytest.param(FAN_DOMAIN, None, id="fan"),
        pytest.param(COVER_DOMAIN, None, id="cover"),
    ],
)
async def test_multilevel_switch_select_discovery(
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    fortrezz_ssa1_siren: Node,
    integration: MockConfigEntry,
    domain: str,
    entity_id: str | None,
) -> None:
    """Test the FortrezZ siren Multilevel Switch value only gets a select entity."""
    unique_id = (
        f"{client.driver.controller.home_id}.{fortrezz_ssa1_siren.node_id}"
        f"-{CommandClass.SWITCH_MULTILEVEL}-0-{CURRENT_VALUE_PROPERTY}"
    )
    assert entity_registry.async_get_entity_id(domain, DOMAIN, unique_id) == entity_id


async def test_multilevel_switch_select_no_value(
    hass: HomeAssistant, client, fortrezz_ssa1_siren_state, integration
) -> None:
    """Test Multilevel Switch CC based select entity with primary value is None."""
    node_state = replace_value_of_zwave_value(
        fortrezz_ssa1_siren_state,
        [
            ZwaveValueMatcher(
                property_=CURRENT_VALUE_PROPERTY,
                command_class=CommandClass.SWITCH_MULTILEVEL,
            )
        ],
        None,
    )
    node = Node(client, node_state)
    client.driver.controller.emit("node added", {"node": node})
    await hass.async_block_till_done()

    state = hass.states.get(MULTILEVEL_SWITCH_SELECT_ENTITY)

    assert state
    assert state.state == STATE_UNKNOWN


async def test_config_parameter_select(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    climate_adc_t3000,
    integration,
) -> None:
    """Test config parameter select is created."""
    select_entity_id = "select.adc_t3000_hvac_system_type"
    entity_entry = entity_registry.async_get(select_entity_id)
    assert entity_entry
    assert entity_entry.disabled
    assert entity_entry.entity_category == EntityCategory.CONFIG

    updated_entry = entity_registry.async_update_entity(
        select_entity_id, disabled_by=None
    )
    assert updated_entry != entity_entry
    assert updated_entry.disabled is False

    # reload integration and check if entity is correctly there
    await hass.config_entries.async_reload(integration.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(select_entity_id)
    assert state
    assert state.state == "Normal"


async def test_lock_popp_electric_strike_lock_control_select(
    hass: HomeAssistant, client, lock_popp_electric_strike_lock_control, integration
) -> None:
    """Test that the Popp Electric Strike Lock Control select entity."""
    LOCK_SELECT_ENTITY = "select.node_62_current_lock_mode"
    state = hass.states.get(LOCK_SELECT_ENTITY)
    assert state
    assert state.state == "Unsecured"
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": LOCK_SELECT_ENTITY, "option": "UnsecuredWithTimeout"},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == lock_popp_electric_strike_lock_control.node_id
    assert args["valueId"] == {
        "endpoint": 0,
        "commandClass": 98,
        "property": "targetMode",
    }
    assert args["value"] == 1


SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY = "select.touchscreen_deadbolt_current_lock_mode"
HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY = "select.shed_door_lock_current_lock_mode"


@pytest.mark.parametrize(
    ("lock_node", "select_entity_id", "lock_entity_id"),
    [
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            SCHLAGE_BE469_LOCK_ENTITY,
            id="schlage_be469",
        ),
        pytest.param(
            "lock_august_pro",
            "select.august_smart_lock_pro_3rd_gen_current_lock_mode",
            "lock.august_smart_lock_pro_3rd_gen",
            id="august_pro",
        ),
        pytest.param(
            "lock_id_lock_as_id150",
            "select.z_wave_module_for_id_lock_150_and_101_current_lock_mode",
            "lock.z_wave_module_for_id_lock_150_and_101",
            id="id_lock_as_id150",
        ),
        pytest.param(
            "lock_popp_electric_strike_lock_control",
            "select.node_62_current_lock_mode",
            "lock.node_62",
            id="popp_electric_strike",
        ),
        pytest.param(
            "lock_home_connect_620",
            HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY,
            "lock.shed_door_lock",
            id="home_connect_620",
        ),
    ],
    indirect=["lock_node"],
)
async def test_door_lock_mode_select_count(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    lock_node: Node,
    integration: MockConfigEntry,
    select_entity_id: str,
    lock_entity_id: str,
) -> None:
    """Test each Door Lock CC node gets one current lock mode select and a lock."""
    entries = [
        entry
        for entry in entity_registry.entities.values()
        if entry.domain == SELECT_DOMAIN
        and f".{lock_node.node_id}-{CommandClass.DOOR_LOCK}-" in entry.unique_id
    ]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.entity_id == select_entity_id
    assert entry.unique_id.endswith(f".{lock_node.node_id}-98-0-currentMode")
    assert entry.original_name == "Current lock mode"
    assert entry.entity_category is EntityCategory.CONFIG
    assert entry.disabled_by is None
    assert hass.states.get(select_entity_id)

    lock_entry = entity_registry.async_get(lock_entity_id)
    assert lock_entry
    assert lock_entry.domain == LOCK_DOMAIN
    assert lock_entry.unique_id == entry.unique_id
    assert hass.states.get(lock_entity_id)


async def test_door_lock_mode_select_value_updated(
    hass: HomeAssistant,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the current lock mode select state follows value updates."""
    node = lock_schlage_be469
    state = hass.states.get(SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY)
    assert state
    assert state.state == "Unsecured"

    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": node.node_id,
            "args": {
                "commandClassName": "Door Lock",
                "commandClass": 98,
                "endpoint": 0,
                "property": "currentMode",
                "newValue": 255,
                "prevValue": 0,
                "propertyName": "currentMode",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY)
    assert state
    assert state.state == "Secured"


@pytest.fixture(name="select_node")
def select_node_fixture(request: pytest.FixtureRequest) -> Node:
    """Load the node fixture named by the test parameter."""
    return request.getfixturevalue(request.param)


ALL_DOOR_LOCK_MODE_OPTIONS = [
    "Unsecured",
    "UnsecuredWithTimeout",
    "InsideUnsecured",
    "InsideUnsecuredWithTimeout",
    "OutsideUnsecured",
    "OutsideUnsecuredWithTimeout",
    "Secured",
]


@pytest.mark.parametrize(
    ("select_node", "entity_id", "expected_options"),
    [
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            ALL_DOOR_LOCK_MODE_OPTIONS,
            id="schlage_be469",
        ),
        pytest.param(
            "lock_august_pro",
            "select.august_smart_lock_pro_3rd_gen_current_lock_mode",
            ALL_DOOR_LOCK_MODE_OPTIONS,
            id="august_pro",
        ),
        pytest.param(
            "lock_id_lock_as_id150",
            "select.z_wave_module_for_id_lock_150_and_101_current_lock_mode",
            ALL_DOOR_LOCK_MODE_OPTIONS,
            id="id_lock_as_id150",
        ),
        pytest.param(
            "lock_popp_electric_strike_lock_control",
            "select.node_62_current_lock_mode",
            ALL_DOOR_LOCK_MODE_OPTIONS,
            id="popp_electric_strike",
        ),
        pytest.param(
            "lock_home_connect_620",
            HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY,
            ["Unsecured", "UnsecuredWithTimeout", "Secured"],
            id="home_connect_620",
        ),
    ],
    indirect=["select_node"],
)
async def test_door_lock_mode_select_options(
    hass: HomeAssistant,
    select_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    expected_options: list[str],
) -> None:
    """Test the lock mode select offers the settable target modes except Unknown."""
    state = hass.states.get(entity_id)
    assert state
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == expected_options


@pytest.mark.parametrize(
    ("select_node", "entity_id", "option", "expected_value"),
    [
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            "InsideUnsecured",
            16,
            id="schlage_be469",
        ),
        pytest.param(
            "lock_home_connect_620",
            HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY,
            "Secured",
            255,
            id="home_connect_620",
        ),
    ],
    indirect=["select_node"],
)
async def test_door_lock_mode_select_option(
    hass: HomeAssistant,
    client: MagicMock,
    select_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    option: str,
    expected_value: int,
) -> None:
    """Test selecting a lock mode sets the target mode key."""
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: entity_id, SelectServiceArgument.OPTION: option},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == select_node.node_id
    assert args["valueId"] == {
        "commandClass": CommandClass.DOOR_LOCK,
        "endpoint": 0,
        "property": TARGET_MODE_PROPERTY,
    }
    assert args["value"] == expected_value


async def test_door_lock_mode_select_target_metadata_updated(
    hass: HomeAssistant,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
) -> None:
    """Test the lock mode options follow target mode metadata updates."""
    node = lock_schlage_be469
    node.receive_event(
        Event(
            "metadata updated",
            {
                "source": "node",
                "event": "metadata updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Door Lock",
                    "commandClass": CommandClass.DOOR_LOCK,
                    "endpoint": 0,
                    "property": TARGET_MODE_PROPERTY,
                    "propertyName": TARGET_MODE_PROPERTY,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": True,
                        "label": "Target lock mode",
                        "min": 0,
                        "max": 255,
                        "states": {
                            "0": "Unsecured",
                            "1": "UnsecuredWithTimeout",
                            "255": "Secured",
                        },
                    },
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY)
    assert state
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == [
        "Unsecured",
        "UnsecuredWithTimeout",
        "Secured",
    ]

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
                SelectServiceArgument.OPTION: "InsideUnsecured",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "not_valid_option"
    client.async_send_command.assert_not_called()


async def test_door_lock_mode_select_current_metadata_updated(
    hass: HomeAssistant,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
) -> None:
    """Test current mode metadata updates don't change the lock mode options."""
    node = lock_schlage_be469
    node.receive_event(
        Event(
            "metadata updated",
            {
                "source": "node",
                "event": "metadata updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClassName": "Door Lock",
                    "commandClass": CommandClass.DOOR_LOCK,
                    "endpoint": 0,
                    "property": CURRENT_MODE_PROPERTY,
                    "propertyName": CURRENT_MODE_PROPERTY,
                    "metadata": {
                        "type": "number",
                        "readable": True,
                        "writeable": False,
                        "label": "Current lock mode",
                        "min": 0,
                        "max": 255,
                        "states": {
                            "0": "Unsecured",
                            "255": "Secured",
                        },
                    },
                },
            },
        )
    )
    await hass.async_block_till_done()

    state = hass.states.get(SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY)
    assert state
    assert (
        state.attributes[SelectEntityCapabilityAttribute.OPTIONS]
        == ALL_DOOR_LOCK_MODE_OPTIONS
    )


async def test_door_lock_mode_select_previous_from_not_settable_mode(
    hass: HomeAssistant,
    client: MagicMock,
    lock_home_connect_620: Node,
    integration: MockConfigEntry,
) -> None:
    """Test select previous from a mode that can't be set picks the last option."""
    node = lock_home_connect_620
    node.receive_event(
        Event(
            type="value updated",
            data={
                "source": "node",
                "event": "value updated",
                "nodeId": node.node_id,
                "args": {
                    "commandClass": CommandClass.DOOR_LOCK,
                    "endpoint": 0,
                    "property": CURRENT_MODE_PROPERTY,
                    "newValue": 16,
                    "propertyName": CURRENT_MODE_PROPERTY,
                },
            },
        )
    )

    state = hass.states.get(HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY)
    assert state
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_PREVIOUS,
        {
            TargetKey.ENTITY_ID: HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY,
            SelectServiceArgument.CYCLE: False,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "commandClass": CommandClass.DOOR_LOCK,
        "endpoint": 0,
        "property": TARGET_MODE_PROPERTY,
    }
    assert args["value"] == 255


async def test_door_lock_mode_select_unknown_option(
    hass: HomeAssistant,
    client: MagicMock,
    lock_schlage_be469: Node,
    integration: MockConfigEntry,
) -> None:
    """Test selecting the Unknown lock mode is rejected and sends no command."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            SELECT_DOMAIN,
            SelectService.SELECT_OPTION,
            {
                TargetKey.ENTITY_ID: SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
                SelectServiceArgument.OPTION: "Unknown",
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "not_valid_option"
    client.async_send_command.assert_not_called()


@pytest.mark.parametrize(
    (
        "select_node",
        "entity_id",
        "command_class",
        "endpoint",
        "property_",
        "new_value",
        "expected_state",
        "target_property",
        "expected_next_value",
    ),
    [
        pytest.param(
            "inovelli_lzw36",
            PROTECTION_SELECT_ENTITY,
            CommandClass.PROTECTION,
            0,
            LOCAL_PROPERTY,
            5,
            STATE_UNKNOWN,
            LOCAL_PROPERTY,
            0,
            id="protection_unknown",
        ),
        pytest.param(
            "inovelli_lzw36",
            PROTECTION_SELECT_ENTITY,
            CommandClass.PROTECTION,
            0,
            LOCAL_PROPERTY,
            1,
            "ProtectedBySequence",
            LOCAL_PROPERTY,
            2,
            id="protection_known",
        ),
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            CommandClass.DOOR_LOCK,
            0,
            CURRENT_MODE_PROPERTY,
            3,
            STATE_UNKNOWN,
            TARGET_MODE_PROPERTY,
            0,
            id="door_lock_mode_unknown",
        ),
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            CommandClass.DOOR_LOCK,
            0,
            CURRENT_MODE_PROPERTY,
            254,
            STATE_UNKNOWN,
            TARGET_MODE_PROPERTY,
            0,
            id="door_lock_mode_unknown_mode",
        ),
        pytest.param(
            "lock_home_connect_620",
            HOME_CONNECT_620_LOCK_MODE_SELECT_ENTITY,
            CommandClass.DOOR_LOCK,
            0,
            CURRENT_MODE_PROPERTY,
            16,
            STATE_UNKNOWN,
            TARGET_MODE_PROPERTY,
            0,
            id="door_lock_mode_not_settable",
        ),
        pytest.param(
            "lock_schlage_be469",
            SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY,
            CommandClass.DOOR_LOCK,
            0,
            CURRENT_MODE_PROPERTY,
            16,
            "InsideUnsecured",
            TARGET_MODE_PROPERTY,
            17,
            id="door_lock_mode_known",
        ),
        pytest.param(
            "fortrezz_ssa1_siren",
            MULTILEVEL_SWITCH_SELECT_ENTITY,
            CommandClass.SWITCH_MULTILEVEL,
            0,
            CURRENT_VALUE_PROPERTY,
            50,
            STATE_UNKNOWN,
            TARGET_VALUE_PROPERTY,
            0,
            id="multilevel_switch_unknown",
        ),
        pytest.param(
            "fortrezz_ssa1_siren",
            MULTILEVEL_SWITCH_SELECT_ENTITY,
            CommandClass.SWITCH_MULTILEVEL,
            0,
            CURRENT_VALUE_PROPERTY,
            66,
            "Siren ONLY",
            TARGET_VALUE_PROPERTY,
            99,
            id="multilevel_switch_known",
        ),
        pytest.param(
            "aeotec_zw164_siren",
            DEFAULT_TONE_SELECT_ENTITY,
            CommandClass.SOUND_SWITCH,
            2,
            DEFAULT_TONE_ID_PROPERTY,
            None,
            STATE_UNKNOWN,
            DEFAULT_TONE_ID_PROPERTY,
            1,
            id="default_tone_none",
        ),
        pytest.param(
            "aeotec_zw164_siren",
            DEFAULT_TONE_SELECT_ENTITY,
            CommandClass.SOUND_SWITCH,
            2,
            DEFAULT_TONE_ID_PROPERTY,
            100,
            STATE_UNKNOWN,
            DEFAULT_TONE_ID_PROPERTY,
            1,
            id="default_tone_unknown",
        ),
        pytest.param(
            "aeotec_zw164_siren",
            DEFAULT_TONE_SELECT_ENTITY,
            CommandClass.SOUND_SWITCH,
            2,
            DEFAULT_TONE_ID_PROPERTY,
            ToneID.OFF,
            STATE_UNKNOWN,
            DEFAULT_TONE_ID_PROPERTY,
            1,
            id="default_tone_off",
        ),
        pytest.param(
            "aeotec_zw164_siren",
            DEFAULT_TONE_SELECT_ENTITY,
            CommandClass.SOUND_SWITCH,
            2,
            DEFAULT_TONE_ID_PROPERTY,
            ToneID.DEFAULT,
            STATE_UNKNOWN,
            DEFAULT_TONE_ID_PROPERTY,
            1,
            id="default_tone_default",
        ),
        pytest.param(
            "aeotec_zw164_siren",
            DEFAULT_TONE_SELECT_ENTITY,
            CommandClass.SOUND_SWITCH,
            2,
            DEFAULT_TONE_ID_PROPERTY,
            29,
            "29UPWA~1 (2 sec)",
            DEFAULT_TONE_ID_PROPERTY,
            30,
            id="default_tone_known",
        ),
    ],
    indirect=["select_node"],
)
async def test_select_next_from_value(
    hass: HomeAssistant,
    client: MagicMock,
    select_node: Node,
    integration: MockConfigEntry,
    entity_id: str,
    command_class: CommandClass,
    endpoint: int,
    property_: str,
    new_value: int | None,
    expected_state: str,
    target_property: str,
    expected_next_value: int,
) -> None:
    """Test state and select next for known values and values without an option.

    A value without an option has no current option, so select next picks the
    first option.
    """
    event = Event(
        type="value updated",
        data={
            "source": "node",
            "event": "value updated",
            "nodeId": select_node.node_id,
            "args": {
                "commandClass": command_class,
                "endpoint": endpoint,
                "property": property_,
                "newValue": new_value,
                "propertyName": property_,
            },
        },
    )
    select_node.receive_event(event)

    state = hass.states.get(entity_id)
    assert state
    assert state.state == expected_state

    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_NEXT,
        {TargetKey.ENTITY_ID: entity_id},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == select_node.node_id
    assert args["valueId"] == {
        "commandClass": command_class,
        "endpoint": endpoint,
        "property": target_property,
    }
    assert args["value"] == expected_next_value


@pytest.fixture(name="lock_schlage_be469_no_target_mode")
def lock_schlage_be469_no_target_mode_fixture(
    client: MagicMock, lock_schlage_be469_state: dict[str, Any]
) -> Node:
    """Mock a Schlage BE469 lock without the Door Lock CC target mode value."""
    node = Node(client, lock_schlage_be469_state)
    del node.values[f"{node.node_id}-{CommandClass.DOOR_LOCK}-0-{TARGET_MODE_PROPERTY}"]
    client.driver.controller.nodes[node.node_id] = node
    return node


async def test_door_lock_mode_select_requires_target_mode(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    client: MagicMock,
    lock_schlage_be469_no_target_mode: Node,
    integration: MockConfigEntry,
) -> None:
    """Test no current lock mode select is created without a target mode value."""
    unique_id = (
        f"{client.driver.controller.home_id}"
        f".{lock_schlage_be469_no_target_mode.node_id}"
        f"-{CommandClass.DOOR_LOCK}-0-{CURRENT_MODE_PROPERTY}"
    )
    assert entity_registry.async_get_entity_id(SELECT_DOMAIN, DOMAIN, unique_id) is None
    assert hass.states.get(SCHLAGE_BE469_LOCK_MODE_SELECT_ENTITY) is None
    assert (
        entity_registry.async_get_entity_id(LOCK_DOMAIN, DOMAIN, unique_id)
        == SCHLAGE_BE469_LOCK_ENTITY
    )
    assert hass.states.get(SCHLAGE_BE469_LOCK_ENTITY)
