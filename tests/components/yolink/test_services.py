"""Tests for YoLink services."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yolink.const import ATTR_DEVICE_SPEAKER_HUB, ATTR_DEVICE_SWITCH

from homeassistant.components.yolink.const import DOMAIN
from homeassistant.components.yolink.services import (
    YoLinkService,
    YoLinkServiceArgument,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import setup_device


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_play(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Play a message on a registered SpeakerHub."""
    client, device_id = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SPEAKER_HUB,
        {"options": {"volume": 8}},
    )
    await hass.services.async_call(
        DOMAIN,
        YoLinkService.PLAY_ON_SPEAKER_HUB,
        {
            YoLinkServiceArgument.TARGET_DEVICE: device_id,
            YoLinkServiceArgument.MESSAGE: "hello",
            YoLinkServiceArgument.REPEAT: 2,
            YoLinkServiceArgument.VOLUME: 5,
            YoLinkServiceArgument.TONE: "alarm",
        },
        blocking=True,
    )
    client.execute.assert_awaited_once()
    request = client.execute.await_args.kwargs["bsdp"]
    assert request["method"] == "SpeakerHub.playAudio"
    assert request["params"] == {
        "message": "hello",
        "repeat": 2,
        "volume": 5,
        "tone": "Alarm",
    }


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_service_rejects_non_speaker(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_yolink_home: MagicMock
) -> None:
    """Reject a valid YoLink device that is not a speaker."""
    client, device_id = await setup_device(
        hass,
        mock_config_entry,
        mock_yolink_home,
        ATTR_DEVICE_SWITCH,
        {"state": "close"},
    )
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            YoLinkService.PLAY_ON_SPEAKER_HUB,
            {
                YoLinkServiceArgument.TARGET_DEVICE: device_id,
                YoLinkServiceArgument.MESSAGE: "hello",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_speaker_hub"
    client.execute.assert_not_awaited()


@pytest.mark.usefixtures("setup_credentials", "mock_auth_manager")
async def test_speaker_service_rejects_unloaded_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_yolink_home: MagicMock,
) -> None:
    """Reject a speaker whose config entry is not loaded."""
    _, device_id = await setup_device(
        hass, mock_config_entry, mock_yolink_home, ATTR_DEVICE_SPEAKER_HUB, {}
    )
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            YoLinkService.PLAY_ON_SPEAKER_HUB,
            {
                YoLinkServiceArgument.TARGET_DEVICE: device_id,
                YoLinkServiceArgument.MESSAGE: "hello",
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "invalid_config_entry"
