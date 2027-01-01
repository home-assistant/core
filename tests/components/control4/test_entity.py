"""Test Control4 entity commands."""

from typing import Any
from unittest.mock import MagicMock

from aiohttp import ClientError
from pyControl4.error_handling import C4CorruptResponse, C4Exception
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.climate import (
    ClimateService,
    ClimateServiceArgument,
    HVACMode,
)
from homeassistant.components.cover import CoverService, CoverServiceArgument
from homeassistant.components.light import LightService
from homeassistant.components.media_player import (
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import mock_director_variables, setup_integration


@pytest.fixture
def platforms() -> list[Platform]:
    """Platforms which should be loaded during the test."""
    return [Platform.CLIMATE, Platform.COVER, Platform.LIGHT, Platform.MEDIA_PLAYER]


@pytest.mark.usefixtures("mock_c4_account")
@pytest.mark.parametrize(
    ("exception", "message"),
    [
        (TimeoutError(), "Error communicating with the Control4 controller"),
        (ClientError(), "Error communicating with the Control4 controller"),
        (
            C4CorruptResponse("error"),
            "Error communicating with the Control4 controller",
        ),
        (
            C4Exception("error"),
            "The Control4 controller did not accept the command for {entity_id}",
        ),
    ],
)
@pytest.mark.parametrize(
    ("domain", "service", "data"),
    [
        (
            Platform.CLIMATE,
            ClimateService.SET_HVAC_MODE,
            {ClimateServiceArgument.HVAC_MODE: HVACMode.COOL},
        ),
        (
            Platform.CLIMATE,
            ClimateService.SET_TEMPERATURE,
            {ClimateServiceArgument.TEMPERATURE: 20},
        ),
        (
            Platform.CLIMATE,
            ClimateService.SET_FAN_MODE,
            {ClimateServiceArgument.FAN_MODE: "on"},
        ),
        (Platform.COVER, CoverService.OPEN, {}),
        (Platform.COVER, CoverService.CLOSE, {}),
        (Platform.COVER, CoverService.STOP, {}),
        (
            Platform.COVER,
            CoverService.SET_POSITION,
            {CoverServiceArgument.POSITION: 50},
        ),
        (Platform.LIGHT, LightService.TURN_ON, {}),
        (Platform.LIGHT, LightService.TURN_OFF, {}),
        (
            Platform.MEDIA_PLAYER,
            MediaPlayerService.SELECT_SOURCE,
            {MediaPlayerServiceArgument.SOURCE: "TV"},
        ),
        (Platform.MEDIA_PLAYER, MediaPlayerService.TURN_ON, {}),
        (Platform.MEDIA_PLAYER, MediaPlayerService.TURN_OFF, {}),
        (
            Platform.MEDIA_PLAYER,
            MediaPlayerService.VOLUME_MUTE,
            {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
        ),
        (
            Platform.MEDIA_PLAYER,
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
        ),
        (Platform.MEDIA_PLAYER, MediaPlayerService.VOLUME_UP, {}),
        (Platform.MEDIA_PLAYER, MediaPlayerService.VOLUME_DOWN, {}),
        (Platform.MEDIA_PLAYER, MediaPlayerService.MEDIA_PAUSE, {}),
        (Platform.MEDIA_PLAYER, MediaPlayerService.MEDIA_PLAY, {}),
        (Platform.MEDIA_PLAYER, MediaPlayerService.MEDIA_STOP, {}),
    ],
)
async def test_command_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_c4_director: MagicMock,
    domain: Platform,
    service: str,
    data: dict[str, Any],
    exception: Exception,
    message: str,
) -> None:
    """Test a failed command raises a readable error."""
    mock_c4_director.get_all_item_info.return_value.append(
        {
            "id": 345,
            "name": "Kitchen Light",
            "type": 7,
            "parentId": 567,
            "categories": ["lights"],
        }
    )
    mock_director_variables(
        mock_c4_director,
        {
            1: {
                "POWER_STATE": True,
                "CURRENT_VOLUME": 50,
                "IS_MUTED": False,
                "CURRENT_VIDEO_DEVICE": 100,
                "CURRENT MEDIA INFO": {},
            },
            123: {"HVAC_MODE": "Heat", "FAN_MODES_LIST": "Auto,On"},
            234: {"Level": 50},
            345: {"LIGHT_LEVEL": 100},
        },
    )
    await setup_integration(hass, mock_config_entry)
    [entity_id] = hass.states.async_entity_ids(domain)
    mock_c4_director.send_post_request.side_effect = exception

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            domain, service, {TargetKey.ENTITY_ID: entity_id, **data}, blocking=True
        )

    assert str(err.value) == message.format(entity_id=entity_id)
