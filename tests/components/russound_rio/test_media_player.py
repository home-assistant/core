"""Tests for the Russound RIO media player."""

from unittest.mock import AsyncMock

from aiorussound.const import FeatureFlag
from aiorussound.exceptions import CommandError
from aiorussound.rio.models import PlayStatus
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
)
from homeassistant.components.russound_rio.const import CONF_ZONE_SOURCE_EXCLUSION
from homeassistant.const import (
    STATE_BUFFERING,
    STATE_IDLE,
    STATE_OFF,
    STATE_ON,
    STATE_PAUSED,
    STATE_PLAYING,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from . import mock_state_update, setup_integration
from .const import ENTITY_ID_ZONE_1


@pytest.mark.parametrize(
    ("zone_status", "source_play_status", "media_player_state"),
    [
        (True, None, STATE_ON),
        (True, PlayStatus.PLAYING, STATE_PLAYING),
        (True, PlayStatus.PAUSED, STATE_PAUSED),
        (True, PlayStatus.TRANSITIONING, STATE_BUFFERING),
        (True, PlayStatus.STOPPED, STATE_IDLE),
        (False, None, STATE_OFF),
        (False, PlayStatus.STOPPED, STATE_OFF),
    ],
)
async def test_entity_state(
    hass: HomeAssistant,
    mock_russound_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    zone_status: bool,
    source_play_status: PlayStatus | None,
    media_player_state: str,
) -> None:
    """Test media player state."""
    await setup_integration(hass, mock_config_entry)
    mock_russound_client.controllers[1].zones[1].status = zone_status
    mock_russound_client.sources[1].play_status = source_play_status
    await mock_state_update(mock_russound_client)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID_ZONE_1)
    assert state.state == media_player_state


async def test_media_volume(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test volume service."""
    await setup_integration(hass, mock_config_entry)

    # Test volume up
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_UP,
        {TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1},
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].volume_up.assert_called_once()

    # Test volume down
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_DOWN,
        {TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1},
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].volume_down.assert_called_once()

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.30,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].set_volume.assert_called_once_with(
        "15"
    )


async def test_volume_mute(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test mute service."""
    await setup_integration(hass, mock_config_entry)

    # Test mute (w/ toggle mute support)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].toggle_mute.assert_called_once()
    mock_russound_client.controllers[1].zones[1].toggle_mute.reset_mock()

    mock_russound_client.controllers[1].zones[1].is_mute = True

    # Test mute when already muted (w/ toggle mute support)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].toggle_mute.assert_not_called()
    mock_russound_client.supported_features = [FeatureFlag.COMMANDS_ZONE_MUTE_OFF_ON]

    # Test mute (w/ dedicated commands)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: True,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].mute.assert_called_once()

    # Test unmute (w/ dedicated commands)
    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.VOLUME_MUTE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.IS_VOLUME_MUTED: False,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].unmute.assert_called_once()


@pytest.mark.parametrize(
    ("source_name", "source_id"),
    [
        ("Aux", 1),
        ("Spotify", 2),
    ],
)
async def test_source_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
    source_name: str,
    source_id: int,
) -> None:
    """Test source service."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.SOURCE: source_name,
        },
        blocking=True,
    )

    mock_russound_client.controllers[1].zones[1].select_source.assert_called_once_with(
        source_id
    )


async def test_invalid_source_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test source service with invalid source ID."""
    await setup_integration(hass, mock_config_entry)

    mock_russound_client.controllers[1].zones[
        1
    ].select_source.side_effect = CommandError

    with pytest.raises(
        HomeAssistantError,
        match="Error executing async_select_source on entity media_player.backyard_backyard",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.SELECT_SOURCE,
            {
                TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
                MediaPlayerServiceArgument.SOURCE: "Aux",
            },
            blocking=True,
        )


async def test_power_service(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test power service."""
    await setup_integration(hass, mock_config_entry)

    data = {TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1}

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_ON, data, blocking=True
    )

    mock_russound_client.controllers[1].zones[1].zone_on.assert_called_once()

    await hass.services.async_call(
        MP_DOMAIN, MediaPlayerService.TURN_OFF, data, blocking=True
    )

    mock_russound_client.controllers[1].zones[1].zone_off.assert_called_once()


async def test_media_seek(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test media seek service."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.SEEK_POSITION: 100,
        },
    )

    mock_russound_client.controllers[1].zones[1].set_seek_time.assert_called_once_with(
        100
    )


async def test_play_media_preset_item_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test playing media with a preset item id."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "preset",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "1",
        },
        blocking=True,
    )
    mock_russound_client.controllers[1].zones[1].restore_preset.assert_called_once_with(
        1
    )

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "preset",
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "1,2",
        },
        blocking=True,
    )
    mock_russound_client.controllers[1].zones[1].select_source.assert_called_once_with(
        1
    )
    mock_russound_client.controllers[1].zones[1].restore_preset.assert_called_with(2)

    with pytest.raises(
        ServiceValidationError,
        match="The specified preset is not available for this source: 10",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "preset",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "10",
            },
            blocking=True,
        )

    with pytest.raises(
        ServiceValidationError, match="Preset must be an integer, got: UNKNOWN_PRESET"
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "preset",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "UNKNOWN_PRESET",
            },
            blocking=True,
        )


async def test_play_media_unknown_type(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
) -> None:
    """Test playing media with an unsupported content type."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(
        HomeAssistantError,
        match="Unsupported media type for Russound zone: unsupported_content_type",
    ):
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID_ZONE_1,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "unsupported_content_type",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "1",
            },
            blocking=True,
        )


@pytest.mark.parametrize(
    ("rio_version", "enable_exclusion", "expected_sources"),
    [
        ("1.06.00", True, ["Aux", "Spotify"]),
        ("1.07.00", False, ["Aux", "Spotify"]),
        ("1.07.00", True, ["Aux"]),
    ],
)
async def test_source_list_exclusion(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_russound_client: AsyncMock,
    rio_version: str,
    enable_exclusion: bool,
    expected_sources: list[str],
) -> None:
    """Test zone source exclusion based on version and configuration."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            CONF_ZONE_SOURCE_EXCLUSION: enable_exclusion,
        },
    )

    mock_russound_client.rio_version = rio_version
    mock_russound_client.controllers[1].zones[1].enabled_sources = [1]

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID_ZONE_1)
    assert state is not None
    assert (
        state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST]
        == expected_sources
    )
