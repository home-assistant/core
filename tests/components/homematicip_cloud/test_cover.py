"""Tests for HomematicIP Cloud cover."""

import json

from homematicip.base.enums import DoorCommand, DoorState
from homematicip.device import BaseDevice, FullFlushShutter

from homeassistant.components.cover import CoverEntityStateAttribute, CoverState
from homeassistant.components.homematicip_cloud.entity import (
    ATTR_GROUP_MEMBER_UNREACHABLE,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .helper import (
    FIXTURE_DATA,
    HomeFactory,
    async_manipulate_test_data,
    get_and_check_entity_basics,
)


async def test_hmip_cover_shutter(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverShutte."""
    entity_id = "cover.broll_1"
    entity_name = "BROLL_1"
    device_model = "HmIP-BROLL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "closed"
    assert ha_state.attributes["current_position"] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_set_shutter_level"
    assert channel.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": "50"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_shutter_level"
    assert channel.mock_calls[-1][1] == (0.5,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_shutter_level"
    assert channel.mock_calls[-1][1] == (1,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 4
    assert channel.mock_calls[-1][0] == "async_set_shutter_stop"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_cover_slats(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverSlats."""
    entity_id = "cover.sofa_links"
    entity_name = "Sofa links"
    device_model = "HmIP-FBL"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "cover", "open_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 0}
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": "50"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 0.5}
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50

    await hass.services.async_call(
        "cover", "close_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 1}
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 4
    assert channel.mock_calls[-1][0] == "async_set_shutter_stop"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", None)
    ha_state = hass.states.get(entity_id)
    assert not ha_state.attributes.get(CoverEntityStateAttribute.CURRENT_TILT_POSITION)

    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_multi_cover_slats(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverSlats."""
    entity_id = "cover.jalousieaktor_1_fur_hutschienenmontage_4_fach_wohnzimmer_fenster"
    entity_name = "Jalousieaktor 1 für Hutschienenmontage – 4-fach Wohnzimmer Fenster"
    device_model = "HmIP-DRBLI4"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Jalousieaktor 1 für Hutschienenmontage – 4-fach"]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 1, channel=4)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 1, channel=4)
    ha_state = hass.states.get(entity_id)

    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    channel = hmip_device.functionalChannels[4]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "cover", "open_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 0}
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0, channel=4)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0, channel=4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": "50"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 2
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 0.5}
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0.5, channel=4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50

    await hass.services.async_call(
        "cover", "close_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 3
    assert channel.mock_calls[-1][0] == "async_set_slats_level"
    assert channel.mock_calls[-1][2] == {"slatsLevel": 1}
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 1, channel=4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 4
    assert channel.mock_calls[-1][0] == "async_set_shutter_stop"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", None, channel=4)
    ha_state = hass.states.get(entity_id)
    assert not ha_state.attributes.get(CoverEntityStateAttribute.CURRENT_TILT_POSITION)

    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", None, channel=4)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_blind_module(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipBlindModule."""
    entity_id = "cover.sonnenschutz_balkontur"
    entity_name = "Sonnenschutz Balkontür"
    device_model = "HmIP-HDM1"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 5
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100
    channel = hmip_device.functionalChannels[1]
    service_call_counter = len(channel.mock_calls)

    await hass.services.async_call(
        "cover", "open_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 1
    assert channel.mock_calls[-1][0] == "async_set_secondary_shading_level"
    assert channel.mock_calls[-1][2] == {
        "primaryShadingLevel": 0.94956,
        "secondaryShadingLevel": 0,
    }

    await async_manipulate_test_data(hass, hmip_device, "primaryShadingLevel", 0)
    await async_manipulate_test_data(hass, hmip_device, "secondaryShadingLevel", 0)
    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 2

    assert channel.mock_calls[-1][0] == "async_set_primary_shading_level"
    assert channel.mock_calls[-1][2] == {"primaryShadingLevel": 0}

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    await async_manipulate_test_data(hass, hmip_device, "primaryShadingLevel", 0.5)
    await async_manipulate_test_data(hass, hmip_device, "secondaryShadingLevel", 0.5)
    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": "50"},
        blocking=True,
    )
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": "50"},
        blocking=True,
    )
    assert len(channel.mock_calls) == service_call_counter + 4

    assert channel.mock_calls[-1][0] == "async_set_primary_shading_level"
    assert channel.mock_calls[-1][2] == {"primaryShadingLevel": 0.5}
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50

    await async_manipulate_test_data(hass, hmip_device, "primaryShadingLevel", 1)
    await async_manipulate_test_data(hass, hmip_device, "secondaryShadingLevel", 1)
    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": entity_id}, blocking=True
    )
    await hass.services.async_call(
        "cover", "close_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 6

    assert channel.mock_calls[-1][0] == "async_set_secondary_shading_level"
    assert channel.mock_calls[-1][2] == {
        "primaryShadingLevel": 1,
        "secondaryShadingLevel": 1,
    }

    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 7
    assert channel.mock_calls[-1][0] == "async_set_shutter_stop"
    assert channel.mock_calls[-1][1] == ()

    await hass.services.async_call(
        "cover", "stop_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(channel.mock_calls) == service_call_counter + 8
    assert channel.mock_calls[-1][0] == "async_set_shutter_stop"
    assert channel.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "secondaryShadingLevel", None)
    ha_state = hass.states.get(entity_id)
    assert not ha_state.attributes.get(CoverEntityStateAttribute.CURRENT_TILT_POSITION)

    await async_manipulate_test_data(hass, hmip_device, "primaryShadingLevel", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_garage_door_tormatic(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverShutte."""
    entity_id = "cover.garage_door_module"
    entity_name = "Garage Door Module"
    device_model = "HmIP-MOD-TM"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "closed"
    assert ha_state.attributes["current_position"] == 0
    service_call_counter = len(hmip_device.functionalChannels[1].mock_calls)

    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 1
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.OPEN,)
    await async_manipulate_test_data(hass, hmip_device, "doorState", DoorState.OPEN)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 2
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.CLOSE,)
    await async_manipulate_test_data(hass, hmip_device, "doorState", DoorState.CLOSED)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 3
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.STOP,)


async def test_hmip_garage_door_hoermann(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverShutte."""
    entity_id = "cover.garage_door"
    entity_name = "Garage door"
    device_model = "HmIP-MOD-HO"
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=[entity_name]
    )

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "closed"
    assert ha_state.attributes["current_position"] == 0
    service_call_counter = len(hmip_device.functionalChannels[1].mock_calls)

    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 1
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.OPEN,)
    await async_manipulate_test_data(hass, hmip_device, "doorState", DoorState.OPEN)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 2
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.CLOSE,)
    await async_manipulate_test_data(hass, hmip_device, "doorState", DoorState.CLOSED)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.functionalChannels[1].mock_calls) == service_call_counter + 3
    assert (
        hmip_device.functionalChannels[1].mock_calls[-1][0] == "async_send_door_command"
    )
    assert hmip_device.functionalChannels[1].mock_calls[-1][1] == (DoorCommand.STOP,)


async def test_hmip_cover_shutter_group(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test HomematicipCoverShutteGroup."""
    entity_id = "cover.rollos_shuttergroup"
    entity_name = "Rollos ShutterGroup"
    device_model = None
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_groups=["Rollos"])

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state == "closed"
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    service_call_counter = len(hmip_device.mock_calls)

    await hass.services.async_call(
        "cover", "open_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 1
    assert hmip_device.mock_calls[-1][0] == "set_shutter_level_async"
    assert hmip_device.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": "50"},
        blocking=True,
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 3
    assert hmip_device.mock_calls[-1][0] == "set_shutter_level_async"
    assert hmip_device.mock_calls[-1][1] == (0.5,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50

    await hass.services.async_call(
        "cover", "close_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 5
    assert hmip_device.mock_calls[-1][0] == "set_slats_level_async"
    assert hmip_device.mock_calls[-1][2] == {"slatsLevel": 1, "shutterLevel": 1}
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    # set_cover_position with position=0 must route through the same
    # slats-safe call as close_cover, otherwise the FBL slats regression
    # (#114266) would still hit users moving the slider to fully closed.
    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": "0"},
        blocking=True,
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 7
    assert hmip_device.mock_calls[-1][0] == "set_slats_level_async"
    assert hmip_device.mock_calls[-1][2] == {"slatsLevel": 1, "shutterLevel": 1}
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 9
    assert hmip_device.mock_calls[-1][0] == "set_shutter_stop_async"
    assert hmip_device.mock_calls[-1][1] == ()

    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", None)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == STATE_UNKNOWN


async def test_hmip_cover_slats_group(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test slats with HomematicipCoverShutteGroup."""
    entity_id = "cover.rollos_shuttergroup"
    entity_name = "Rollos ShutterGroup"
    device_model = None
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_groups=["Rollos"])

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 1)
    ha_state = hass.states.get(entity_id)

    assert ha_state.state == CoverState.CLOSED
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 0
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0
    service_call_counter = len(hmip_device.mock_calls)

    await hass.services.async_call(
        "cover",
        "set_cover_position",
        {"entity_id": entity_id, "position": "50"},
        blocking=True,
    )
    await hass.services.async_call(
        "cover", "open_cover_tilt", {"entity_id": entity_id}, blocking=True
    )

    assert len(hmip_device.mock_calls) == service_call_counter + 2
    assert hmip_device.mock_calls[-1][0] == "set_slats_level_async"
    assert hmip_device.mock_calls[-1][1] == (0,)
    await async_manipulate_test_data(hass, hmip_device, "shutterLevel", 0.5)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 100

    await hass.services.async_call(
        "cover",
        "set_cover_tilt_position",
        {"entity_id": entity_id, "tilt_position": "50"},
        blocking=True,
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 5
    assert hmip_device.mock_calls[-1][0] == "set_slats_level_async"
    assert hmip_device.mock_calls[-1][1] == (0.5,)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 0.5)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 50

    await hass.services.async_call(
        "cover", "close_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 7
    assert hmip_device.mock_calls[-1][0] == "set_slats_level_async"
    assert hmip_device.mock_calls[-1][1] == (1,)
    await async_manipulate_test_data(hass, hmip_device, "slatsLevel", 1)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state == CoverState.OPEN
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_POSITION] == 50
    assert ha_state.attributes[CoverEntityStateAttribute.CURRENT_TILT_POSITION] == 0

    await hass.services.async_call(
        "cover", "stop_cover_tilt", {"entity_id": entity_id}, blocking=True
    )
    assert len(hmip_device.mock_calls) == service_call_counter + 9
    assert hmip_device.mock_calls[-1][0] == "set_shutter_stop_async"
    assert hmip_device.mock_calls[-1][1] == ()


async def test_hmip_cover_shutter_group_availability(
    hass: HomeAssistant, default_mock_hap_factory: HomeFactory
) -> None:
    """Test cover shutter group stays available when group member is unreachable."""
    entity_id = "cover.rollos_shuttergroup"
    entity_name = "Rollos ShutterGroup"
    device_model = None
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(test_groups=["Rollos"])

    ha_state, hmip_device = get_and_check_entity_basics(
        hass, mock_hap, entity_id, entity_name, device_model
    )

    assert ha_state.state != STATE_UNAVAILABLE
    assert not ha_state.attributes.get(ATTR_GROUP_MEMBER_UNREACHABLE)

    await async_manipulate_test_data(hass, hmip_device, "unreach", True)
    ha_state = hass.states.get(entity_id)
    assert ha_state.state != STATE_UNAVAILABLE
    assert ha_state.attributes[ATTR_GROUP_MEMBER_UNREACHABLE]


async def test_hmip_cover_unique_ids(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that every cover channel keeps its unique id."""
    await default_mock_hap_factory.async_get_mock_hap(
        test_devices=None, test_groups=None
    )

    assert {
        entry.entity_id: entry.unique_id
        for entry in entity_registry.entities.values()
        if entry.domain == "cover"
    } == {
        "cover.broll_1": "3014F711ACBCDABCADCA66_1_shutter",
        "cover.garage_door": "3014F7110000000HOERMANN_1_garage_door",
        "cover.garage_door_module": "3014F0000000000000FAF9B4_1_garage_door",
        "cover.jalousie_schiebetur": "3014F71100000000000BBL24_1_slats",
        "cover.jalousieaktor_1_fur_hutschienenmontage_4_fach_badezimmer": "3014F7110000000000022311_1_slats",
        "cover.jalousieaktor_1_fur_hutschienenmontage_4_fach_schlafzimmer": "3014F7110000000000022311_2_slats",
        "cover.jalousieaktor_1_fur_hutschienenmontage_4_fach_wohnzimmer_fenster": "3014F7110000000000022311_4_slats",
        "cover.jalousieaktor_1_fur_hutschienenmontage_4_fach_wohnzimmer_tur": "3014F7110000000000022311_3_slats",
        "cover.rollos_shuttergroup": "00000000-0000-0000-0000-000000000050_shutter",
        "cover.sofa_links": "3014F711BADCAFE000000001_1_slats",
        "cover.sonnenschutz_balkontur": "3014F71100BLIND_MODULE00_1_blind",
        "cover.wired_jalousieaktor_4_fach_arbeitszimmer_rollo": "3014F71100000000000DRBL4_1_slats",
        "cover.wired_jalousieaktor_4_fach_badezimmer_rollo": "3014F71100000000000DRBL4_4_slats",
        "cover.wired_jalousieaktor_4_fach_schlafzimmer_rollo": "3014F71100000000000DRBL4_3_slats",
        "cover.wired_jalousieaktor_4_fach_schlafzimmer_rollo_oberlicht": "3014F71100000000000DRBL4_2_slats",
    }


async def test_hmip_cover_unknown_device_type(
    hass: HomeAssistant,
    default_mock_hap_factory: HomeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a device type the library does not know is controlled by its channels."""
    device_data = json.loads(FIXTURE_DATA)["devices"]["3014F711ACBCDABCADCA66"]
    device_data.update(
        id="3014F711000000000000UNKN", label="Unknown shutter", type="NEW_SHUTTER"
    )
    # channel indices 2 and 3 at list positions 1 and 2
    shutter_channel = device_data["functionalChannels"].pop("1")
    for index, label in ((2, "Left"), (3, "Right")):
        device_data["functionalChannels"][str(index)] = {
            **shutter_channel,
            "index": index,
            "label": label,
        }
    mock_hap = await default_mock_hap_factory.async_get_mock_hap(
        test_devices=["Unknown shutter"], extra_devices=[device_data]
    )
    hmip_device = mock_hap.hmip_device_by_entity_id["cover.unknown_shutter_left"]
    assert isinstance(hmip_device, BaseDevice)
    assert not isinstance(hmip_device, FullFlushShutter)

    for entity_id, position, index in (
        ("cover.unknown_shutter_left", 1, 2),
        ("cover.unknown_shutter_right", 2, 3),
    ):
        assert (
            entity_registry.async_get(entity_id).unique_id
            == f"3014F711000000000000UNKN_{index}_shutter"
        )
        channel = hmip_device.functionalChannels[position]
        await hass.services.async_call(
            "cover", "open_cover", {"entity_id": entity_id}, blocking=True
        )
        assert channel.mock_calls[-1][0] == "async_set_shutter_level"
        assert channel.mock_calls[-1][1] == (0,)
