"""Tests for the HomeKit options form of an entity."""

import pytest

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.const import ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant

from .util import AppleHomeClient, async_set_up_apple_home

pytestmark = pytest.mark.usefixtures("mock_homekit_runtime")

SPEAKER = "media_player.speaker"


@pytest.mark.parametrize(
    ("features", "options"),
    [
        pytest.param(
            MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.VOLUME_MUTE,
            ["play_pause", "play_stop", "toggle_mute"],
            id="play_and_mute",
        ),
        pytest.param(
            MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF,
            ["on_off"],
            id="power_only",
        ),
    ],
)
async def test_media_player_features(
    hass: HomeAssistant,
    ws_client: AppleHomeClient,
    features: MediaPlayerEntityFeature,
    options: list[str],
) -> None:
    """Test the feature list offers only what the media player supports."""
    hass.states.async_set(SPEAKER, "on", {ATTR_SUPPORTED_FEATURES: features})
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=SPEAKER
    )
    fields = {field["name"]: field for field in result["fields"]}

    assert fields["feature_list"]["selector"]["select"]["options"] == options


async def test_media_player_without_features(
    hass: HomeAssistant, ws_client: AppleHomeClient
) -> None:
    """Test a media player that supports no feature has no feature list."""
    hass.states.async_set(SPEAKER, "on", {ATTR_SUPPORTED_FEATURES: 0})
    await async_set_up_apple_home(hass, "empty")

    result = await ws_client.command(
        type="homekit/entity_config/get", entity_id=SPEAKER
    )

    assert "feature_list" not in {field["name"] for field in result["fields"]}
