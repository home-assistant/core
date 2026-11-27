"""Test different accessory types: Remotes."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import async_mock_service

from homeassistant.components.homekit.accessories import HomeDriver
from homeassistant.components.homekit.const import (
    ATTR_KEY_NAME,
    ATTR_VALUE,
    EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED,
    KEY_ARROW_RIGHT,
)
from homeassistant.components.homekit.type_remotes import ActivityRemote
from homeassistant.components.remote import (
    DOMAIN as REMOTE_DOMAIN,
    RemoteEntityFeature,
    RemoteEntityStateAttribute,
    RemoteServiceArgument,
)
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_STANDBY,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError


async def test_activity_remote(
    hass: HomeAssistant, hk_driver: HomeDriver, events: list[Event]
) -> None:
    """Test if remote accessory and HA are updated accordingly."""
    entity_id = "remote.harmony"
    base_attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY,
        RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Apple TV",
        RemoteEntityStateAttribute.ACTIVITY_LIST: ["TV", "Apple TV"],
    }
    hass.states.async_set(
        entity_id,
        None,
        base_attrs,
    )
    await hass.async_block_till_done()
    acc = ActivityRemote(hass, hk_driver, "ActivityRemote", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 1

    hass.states.async_set(
        entity_id,
        STATE_ON,
        base_attrs,
    )
    await hass.async_block_till_done()
    assert acc.char_active.value == 1

    hass.states.async_set(entity_id, STATE_OFF, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0

    hass.states.async_set(entity_id, STATE_ON, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 1

    hass.states.async_set(entity_id, STATE_STANDBY, base_attrs)
    await hass.async_block_till_done()
    assert acc.char_active.value == 0

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, RemoteEntityStateAttribute.CURRENT_ACTIVITY: "TV"},
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 0

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {**base_attrs, RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Apple TV"},
    )
    await hass.async_block_till_done()
    assert acc.char_input_source.value == 1

    # Set from HomeKit
    call_turn_on = async_mock_service(hass, REMOTE_DOMAIN, "turn_on")
    call_turn_off = async_mock_service(hass, REMOTE_DOMAIN, "turn_off")

    acc.char_active.client_update_value(1)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 1
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_active.client_update_value(0)
    await hass.async_block_till_done()
    assert call_turn_off
    assert call_turn_off[0].data[TargetKey.ENTITY_ID] == entity_id
    assert len(events) == 2
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_input_source.client_update_value(1)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[1].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[1].data[RemoteServiceArgument.ACTIVITY] == "Apple TV"
    assert len(events) == 3
    assert events[-1].data[ATTR_VALUE] is None

    acc.char_input_source.client_update_value(0)
    await hass.async_block_till_done()
    assert call_turn_on
    assert call_turn_on[2].data[TargetKey.ENTITY_ID] == entity_id
    assert call_turn_on[2].data[RemoteServiceArgument.ACTIVITY] == "TV"
    assert len(events) == 4
    assert events[-1].data[ATTR_VALUE] is None

    events = []

    def listener(event):
        events.append(event)

    hass.bus.async_listen(EVENT_HOMEKIT_TV_REMOTE_KEY_PRESSED, listener)

    with pytest.raises(ValueError):
        acc.char_remote_key.client_update_value(20)

    acc.char_remote_key.client_update_value(7)
    await hass.async_block_till_done()

    assert len(events) == 1
    assert events[0].data[ATTR_KEY_NAME] == KEY_ARROW_RIGHT

    # A wild source appears - The accessory should reload itself
    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            STATE_ON,
            {
                **base_attrs,
                RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Amazon TV",
                RemoteEntityStateAttribute.ACTIVITY_LIST: [
                    "TV",
                    "Apple TV",
                    "Amazon TV",
                ],
            },
        )
        await hass.async_block_till_done()
        assert mock_reload.called


async def test_activity_remote_bad_names(
    hass: HomeAssistant,
    hk_driver,
    events: list[Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test if remote accessory with invalid names works as expected."""
    entity_id = "remote.harmony"
    hass.states.async_set(
        entity_id,
        None,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY,
            RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Apple TV",
            RemoteEntityStateAttribute.ACTIVITY_LIST: [
                "TV",
                "Apple TV",
                "[[[--Special--]]]",
                "Super",
            ],
        },
    )
    await hass.async_block_till_done()
    acc = ActivityRemote(hass, hk_driver, "ActivityRemote", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    assert acc.aid == 2
    assert acc.category == 31  # Television

    assert acc.char_active.value == 0
    assert acc.char_remote_key.value == 0
    assert acc.char_input_source.value == 1

    hass.states.async_set(
        entity_id,
        STATE_ON,
        {
            EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY,
            RemoteEntityStateAttribute.CURRENT_ACTIVITY: "[[[--Special--]]]",
            RemoteEntityStateAttribute.ACTIVITY_LIST: [
                "TV",
                "Apple TV",
                "[[[--Special--]]]",
                "Super",
            ],
        },
    )
    await hass.async_block_till_done()
    assert acc.char_active.value == 1
    assert acc.char_input_source.value == 2


async def test_activity_remote_activities_renamed_in_place(
    hass: HomeAssistant, hk_driver: HomeDriver
) -> None:
    """Test a renamed activity renames its input instead of rebuilding."""
    entity_id = "remote.harmony"
    base_attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY,
        RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Apple TV",
        RemoteEntityStateAttribute.ACTIVITY_LIST: ["TV", "Apple TV"],
    }
    hass.states.async_set(entity_id, STATE_ON, base_attrs)
    await hass.async_block_till_done()
    acc = ActivityRemote(hass, hk_driver, "ActivityRemote", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    with patch.object(acc, "async_reload") as mock_reload:
        hass.states.async_set(
            entity_id,
            STATE_ON,
            {
                **base_attrs,
                RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Movie",
                RemoteEntityStateAttribute.ACTIVITY_LIST: ["TV", "Movie"],
            },
        )
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert acc.sources == ["TV", "Movie"]
    assert acc.char_input_source.value == 1


@pytest.mark.parametrize("state", [STATE_UNAVAILABLE, STATE_UNKNOWN])
async def test_activity_remote_failed_command_keeps_activities(
    hass: HomeAssistant, hk_driver: HomeDriver, state: str
) -> None:
    """Test a failed command re-syncing a remote without activities keeps them."""
    entity_id = "remote.harmony"
    base_attrs = {
        EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY,
        RemoteEntityStateAttribute.CURRENT_ACTIVITY: "Apple TV",
        RemoteEntityStateAttribute.ACTIVITY_LIST: ["TV", "Apple TV"],
    }
    hass.states.async_set(entity_id, STATE_ON, base_attrs)
    await hass.async_block_till_done()
    acc = ActivityRemote(hass, hk_driver, "ActivityRemote", entity_id, 2, None)
    acc.run()
    await hass.async_block_till_done()

    async def _async_disconnect(call: ServiceCall) -> None:
        # A remote that is no longer available stops writing its activity list
        hass.states.async_set(
            entity_id,
            state,
            {EntityStateAttribute.SUPPORTED_FEATURES: RemoteEntityFeature.ACTIVITY},
        )
        raise HomeAssistantError("Disconnected")

    hass.services.async_register(REMOTE_DOMAIN, "turn_on", _async_disconnect)

    with patch.object(acc, "async_reload") as mock_reload:
        acc.char_input_source.client_update_value(0)
        await hass.async_block_till_done()
        hass.states.async_set(entity_id, STATE_ON, base_attrs)
        await hass.async_block_till_done()

    assert not mock_reload.called
    assert acc.sources == ["TV", "Apple TV"]
    assert acc.char_input_source.value == 1
