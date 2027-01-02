"""Test ESPHome buttones."""

from unittest.mock import call

from aioesphomeapi import APIClient, ButtonInfo

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, ButtonService
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, TargetKey
from homeassistant.core import HomeAssistant

from .conftest import reconnect_with_updated_entity_info


async def test_button_generic_entity(
    hass: HomeAssistant, mock_client: APIClient, mock_esphome_device
) -> None:
    """Test a generic button entity."""
    entity_info = [
        ButtonInfo(
            object_id="mybutton",
            key=1,
            name="my button",
        )
    ]
    states = []
    user_service = []
    mock_device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=entity_info,
        user_service=user_service,
        states=states,
    )
    state = hass.states.get("button.test_my_button")
    assert state is not None
    assert state.state == STATE_UNKNOWN

    await hass.services.async_call(
        BUTTON_DOMAIN,
        ButtonService.PRESS,
        {TargetKey.ENTITY_ID: "button.test_my_button"},
        blocking=True,
    )
    mock_client.button_command.assert_has_calls([call(1, device_id=0)])
    state = hass.states.get("button.test_my_button")
    assert state is not None
    assert state.state != STATE_UNKNOWN

    await mock_device.mock_disconnect(False)
    state = hass.states.get("button.test_my_button")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE


async def test_button_name_updates_on_reconnect(
    hass: HomeAssistant, mock_client: APIClient, mock_esphome_device
) -> None:
    """Test a button takes a new name from changed static info on reconnect."""
    device = await mock_esphome_device(
        mock_client=mock_client,
        entity_info=[ButtonInfo(object_id="mybutton", key=1, name="my button")],
    )
    state = hass.states.get("button.test_my_button")
    assert state is not None
    assert state.attributes["friendly_name"] == "Test my button"

    await reconnect_with_updated_entity_info(
        hass,
        device,
        [ButtonInfo(object_id="mybutton", key=1, name="new name")],
    )

    state = hass.states.get("button.test_my_button")
    assert state is not None
    assert state.state == STATE_UNKNOWN
    assert state.attributes["friendly_name"] == "Test new name"
