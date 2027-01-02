"""Test the Z-Wave JS siren platform."""

from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion
from zwave_js_server.event import Event

from homeassistant.components.siren import (
    SirenEntityCapabilityAttribute,
    SirenServiceArgument,
)
from homeassistant.components.zwave_js.const import DOMAIN
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

SIREN_ENTITY = "siren.indoor_siren_6_play_tone_2"

TONE_ID_VALUE_ID = {
    "endpoint": 2,
    "commandClass": 121,
    "commandClassName": "Sound Switch",
    "property": "toneId",
    "propertyName": "toneId",
    "ccVersion": 1,
    "metadata": {
        "type": "number",
        "readable": True,
        "writeable": True,
        "label": "Play Tone",
        "min": 0,
        "max": 30,
        "states": {
            "0": "off",
            "1": "01DING~1 (5 sec)",
            "2": "02DING~1 (9 sec)",
            "3": "03TRAD~1 (11 sec)",
            "4": "04ELEC~1 (2 sec)",
            "5": "05WEST~1 (13 sec)",
            "6": "06CHIM~1 (7 sec)",
            "7": "07CUCK~1 (31 sec)",
            "8": "08TRAD~1 (6 sec)",
            "9": "09SMOK~1 (11 sec)",
            "10": "10SMOK~1 (6 sec)",
            "11": "11FIRE~1 (35 sec)",
            "12": "12COSE~1 (5 sec)",
            "13": "13KLAX~1 (38 sec)",
            "14": "14DEEP~1 (41 sec)",
            "15": "15WARN~1 (37 sec)",
            "16": "16TORN~1 (46 sec)",
            "17": "17ALAR~1 (35 sec)",
            "18": "18DEEP~1 (62 sec)",
            "19": "19ALAR~1 (15 sec)",
            "20": "20ALAR~1 (7 sec)",
            "21": "21DIGI~1 (8 sec)",
            "22": "22ALER~1 (64 sec)",
            "23": "23SHIP~1 (4 sec)",
            "25": "25CHRI~1 (4 sec)",
            "26": "26GONG~1 (12 sec)",
            "27": "27SING~1 (1 sec)",
            "28": "28TONA~1 (5 sec)",
            "29": "29UPWA~1 (2 sec)",
            "30": "30DOOR~1 (27 sec)",
            "255": "default",
        },
        "valueChangeOptions": ["volume"],
    },
}


@pytest.fixture
def platforms() -> list[str]:
    """Fixture to specify platforms to test."""
    return [Platform.SIREN]


@pytest.mark.usefixtures("aeotec_zw164_siren")
async def test_siren_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    integration: MockConfigEntry,
) -> None:
    """Test one siren entity per Sound Switch CC tone ID value."""
    await snapshot_platform(hass, entity_registry, snapshot, integration.entry_id)


@pytest.mark.parametrize(
    ("platforms", "entity_ids"),
    [
        pytest.param(
            [Platform.SELECT],
            [
                "select.indoor_siren_6_default_tone",
                "select.indoor_siren_6_default_tone_2",
                "select.indoor_siren_6_default_tone_3",
                "select.indoor_siren_6_default_tone_4",
                "select.indoor_siren_6_default_tone_5",
                "select.indoor_siren_6_default_tone_6",
                "select.indoor_siren_6_default_tone_7",
                "select.indoor_siren_6_default_tone_8",
            ],
            id="default_tone_select",
        ),
        pytest.param(
            [Platform.NUMBER],
            [
                "number.indoor_siren_6_default_volume",
                "number.indoor_siren_6_default_volume_2",
                "number.indoor_siren_6_default_volume_3",
                "number.indoor_siren_6_default_volume_4",
                "number.indoor_siren_6_default_volume_5",
                "number.indoor_siren_6_default_volume_6",
                "number.indoor_siren_6_default_volume_7",
                "number.indoor_siren_6_default_volume_8",
            ],
            id="default_volume_number",
        ),
    ],
)
@pytest.mark.usefixtures("aeotec_zw164_siren", "integration")
async def test_siren_default_tone_and_volume_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    entity_ids: list[str],
) -> None:
    """Test the Sound Switch CC default tone selects and volume numbers are discovered."""
    for entity_id in entity_ids:
        assert entity_registry.async_get(entity_id) == snapshot(
            name=f"{entity_id}-entry"
        )
        assert hass.states.get(entity_id) == snapshot(name=f"{entity_id}-state")


@pytest.mark.usefixtures("aeotec_zw164_siren")
async def test_default_tone_translated_name(
    hass: HomeAssistant, entity_registry: er.EntityRegistry, client: MagicMock
) -> None:
    """Test a translated name, and the English name if an endpoint suffix is needed."""
    hass.config.language = "sv"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"url": "ws://test.org"},
        unique_id=str(client.driver.controller.home_id),
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.entity_platform.translation.async_get_translations",
        return_value={
            "component.zwave_js.entity.select.default_tone.name": "Standardton"
        },
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "3245146787.2-121-1-defaultToneId"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.name == "Indoor Siren 6 Standardton"

    entity_id = entity_registry.async_get_entity_id(
        Platform.SELECT, DOMAIN, "3245146787.2-121-2-defaultToneId"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.name == "Indoor Siren 6 Default tone (2)"


async def test_siren(
    hass: HomeAssistant, client, aeotec_zw164_siren, integration
) -> None:
    """Test the siren entity."""
    node = aeotec_zw164_siren
    state = hass.states.get(SIREN_ENTITY)

    assert state
    assert state.state == STATE_UNKNOWN
    assert state.attributes.get(SirenEntityCapabilityAttribute.AVAILABLE_TONES) == {
        0: "off",
        1: "01DING~1 (5 sec)",
        2: "02DING~1 (9 sec)",
        3: "03TRAD~1 (11 sec)",
        4: "04ELEC~1 (2 sec)",
        5: "05WEST~1 (13 sec)",
        6: "06CHIM~1 (7 sec)",
        7: "07CUCK~1 (31 sec)",
        8: "08TRAD~1 (6 sec)",
        9: "09SMOK~1 (11 sec)",
        10: "10SMOK~1 (6 sec)",
        11: "11FIRE~1 (35 sec)",
        12: "12COSE~1 (5 sec)",
        13: "13KLAX~1 (38 sec)",
        14: "14DEEP~1 (41 sec)",
        15: "15WARN~1 (37 sec)",
        16: "16TORN~1 (46 sec)",
        17: "17ALAR~1 (35 sec)",
        18: "18DEEP~1 (62 sec)",
        19: "19ALAR~1 (15 sec)",
        20: "20ALAR~1 (7 sec)",
        21: "21DIGI~1 (8 sec)",
        22: "22ALER~1 (64 sec)",
        23: "23SHIP~1 (4 sec)",
        25: "25CHRI~1 (4 sec)",
        26: "26GONG~1 (12 sec)",
        27: "27SING~1 (1 sec)",
        28: "28TONA~1 (5 sec)",
        29: "29UPWA~1 (2 sec)",
        30: "30DOOR~1 (27 sec)",
        255: "default",
    }

    # Test turn on with default
    await hass.services.async_call(
        "siren",
        "turn_on",
        {"entity_id": SIREN_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "toneId",
    }
    assert args["value"] == 255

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
                "property": "toneId",
                "newValue": 255,
                "prevValue": None,
                "propertyName": "toneId",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(SIREN_ENTITY)
    assert state.state == STATE_ON

    # Test turn on with specific tone name and volume level
    await hass.services.async_call(
        "siren",
        "turn_on",
        {
            "entity_id": SIREN_ENTITY,
            SirenServiceArgument.TONE: "01DING~1 (5 sec)",
            SirenServiceArgument.VOLUME_LEVEL: 0.5,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "toneId",
    }
    assert args["value"] == 1
    assert args["options"] == {"volume": 50}

    client.async_send_command.reset_mock()

    # Test turn on with specific tone ID and volume level
    await hass.services.async_call(
        "siren",
        "turn_on",
        {
            "entity_id": SIREN_ENTITY,
            SirenServiceArgument.TONE: 1,
            SirenServiceArgument.VOLUME_LEVEL: 0.5,
        },
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "toneId",
    }
    assert args["value"] == 1
    assert args["options"] == {"volume": 50}

    client.async_send_command.reset_mock()

    # Test turn off
    await hass.services.async_call(
        "siren",
        "turn_off",
        {"entity_id": SIREN_ENTITY},
        blocking=True,
    )

    assert len(client.async_send_command.call_args_list) == 1
    args = client.async_send_command.call_args[0][0]
    assert args["command"] == "node.set_value"
    assert args["nodeId"] == node.node_id
    assert args["valueId"] == {
        "endpoint": 2,
        "commandClass": 121,
        "property": "toneId",
    }
    assert args["value"] == 0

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
                "property": "toneId",
                "newValue": 0,
                "prevValue": 255,
                "propertyName": "toneId",
            },
        },
    )
    node.receive_event(event)

    state = hass.states.get(SIREN_ENTITY)
    assert state.state == STATE_OFF
