"""Tests for YoLink light."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_DIMMER

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_device

ENTITY_ID = "light.device"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_dimmer_brightness(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Convert brightness between YoLink and Home Assistant scales."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_DIMMER,
        {"state": "open", "brightness": 50},
    )
    assert hass.states.get(ENTITY_ID).attributes["brightness"] == 128
    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_ON,
        {LightServiceArgument.BRIGHTNESS: 204},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["params"] == {
        "state": "open",
        "brightness": 80,
    }
    assert hass.states.get(ENTITY_ID).attributes["brightness"] == 204


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_light_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Update the light entity from a device report."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_DIMMER,
        {"state": "close"},
    )
    assert hass.states.get(ENTITY_ID).state == "off"

    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"state": "open"})
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == "on"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
@pytest.mark.parametrize(
    ("initial", "action", "expected_state"),
    [
        pytest.param("close", LightService.TURN_ON, "on", id="turn-on"),
        pytest.param("open", LightService.TURN_OFF, "off", id="turn-off"),
    ],
)
async def test_light_action(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
    initial: str,
    action: LightService,
    expected_state: str,
) -> None:
    """Send a light command and update the entity state."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_DIMMER,
        {"state": initial},
    )
    assert hass.states.get(ENTITY_ID) is not None

    await hass.services.async_call(
        LIGHT_DOMAIN, action, target={TargetKey.ENTITY_ID: ENTITY_ID}, blocking=True
    )

    client.execute.assert_awaited_once()
    assert client.execute.await_args.kwargs["bsdp"]["method"] == "Dimmer.setState"
    assert hass.states.get(ENTITY_ID).state == expected_state
