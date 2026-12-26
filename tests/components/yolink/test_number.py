"""Tests for YoLink number."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_SPEAKER_HUB

from homeassistant.components.number import (
    DOMAIN as NUMBER_DOMAIN,
    NumberService,
    NumberServiceArgument,
)
from homeassistant.const import TargetKey
from homeassistant.core import HomeAssistant

from . import setup_device

ENTITY_ID = "number.device_volume"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_volume(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Change the default SpeakerHub volume."""
    client, _ = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"online": True, "options": {"volume": 8}},
    )
    await hass.services.async_call(
        NUMBER_DOMAIN,
        NumberService.SET_VALUE,
        {NumberServiceArgument.VALUE: 5},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SpeakerHub.setOption"
    assert request["params"] == {"volume": 5}
    assert hass.states.get(ENTITY_ID).state == "5.0"


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_volume_partial_report(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Retain the speaker volume when an unrelated report omits options."""
    await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"online": True, "options": {"volume": 8}},
    )
    device = mock_yolink_home.return_value.get_devices.return_value[0]
    listener = mock_yolink_home.return_value.async_setup.await_args.args[0]
    listener.on_message(device, {"online": True})
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state == "8"
