"""Tests for the Spotify media player platform."""

from dataclasses import replace
from datetime import timedelta
import json
from typing import Any
from unittest.mock import MagicMock, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
from mashumaro.exceptions import MissingField
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_object_fixture,
    snapshot_platform,
)
from spotifyaio import (
    PlaybackState,
    Playlist,
    RepeatMode as SpotifyRepeatMode,
    SpotifyAuthenticationFailedError,
    SpotifyConnectionError,
    SpotifyForbiddenError,
    SpotifyNotFoundError,
    SpotifyRateLimitError,
)
from spotifyaio.models import Devices, ProductType
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    MediaPlayerEnqueue,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
    RepeatMode,
)
from homeassistant.components.spotify import DOMAIN
from homeassistant.components.spotify.media_player import SUPPORT_SPOTIFY
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    EntityStateAttribute,
    Platform,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    OAuth2TokenRequestConnectionError,
    ServiceValidationError,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import setup_integration


@pytest.mark.usefixtures("setup_credentials")
async def test_entities(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Spotify entities."""
    freezer.move_to("2023-10-21")
    with (
        patch("secrets.token_hex", return_value="mock-token"),
        patch("homeassistant.components.spotify.PLATFORMS", [Platform.MEDIA_PLAYER]),
    ):
        await setup_integration(hass, mock_config_entry)

        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.usefixtures("setup_credentials")
async def test_podcast(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the Spotify entities while listening a podcast."""
    freezer.move_to("2023-10-21")
    mock_spotify.return_value.get_playback.return_value = PlaybackState.from_json(
        await async_load_fixture(hass, "playback_episode.json", DOMAIN)
    )
    with (
        patch("secrets.token_hex", return_value="mock-token"),
        patch("homeassistant.components.spotify.PLATFORMS", [Platform.MEDIA_PLAYER]),
    ):
        await setup_integration(hass, mock_config_entry)

        await snapshot_platform(
            hass, entity_registry, snapshot, mock_config_entry.entry_id
        )


@pytest.mark.usefixtures("setup_credentials")
async def test_restricted_device(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify entities with a restricted device."""
    mock_spotify.return_value.get_playback.return_value.device.is_restricted = True
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert (
        state.attributes["supported_features"] == MediaPlayerEntityFeature.SELECT_SOURCE
    )


@pytest.mark.usefixtures("setup_credentials")
async def test_device_without_volume_support(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test volume set is not supported when the device doesn't support volume."""
    mock_spotify.return_value.get_playback.return_value.device.supports_volume = False
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert (
        state.attributes["supported_features"]
        == SUPPORT_SPOTIFY & ~MediaPlayerEntityFeature.VOLUME_SET
    )


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("product", "supported_features", "model"),
    [
        pytest.param(
            ProductType.PREMIUM, SUPPORT_SPOTIFY, "Spotify premium", id="premium"
        ),
        pytest.param(
            ProductType.FREE, MediaPlayerEntityFeature(0), "Spotify free", id="free"
        ),
        pytest.param(None, SUPPORT_SPOTIFY, None, id="unknown"),
    ],
)
async def test_product(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    product: ProductType | None,
    supported_features: MediaPlayerEntityFeature,
    model: str | None,
) -> None:
    """Test the supported features and device model per Spotify product."""
    mock_spotify.return_value.get_current_user.return_value.product = product
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.attributes["supported_features"] == supported_features
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "1112264111"), mock_config_entry.entry_id
    )
    assert device
    assert device.model == model


@pytest.mark.usefixtures("setup_credentials")
async def test_unknown_volume(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player with an unknown device volume."""
    mock_spotify.return_value.get_playback.return_value.device.volume_percent = None
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.state == MediaPlayerState.PLAYING
    assert MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL not in state.attributes


@pytest.mark.usefixtures("setup_credentials")
async def test_spotify_dj_list(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify entities with a Spotify DJ playlist."""
    mock_spotify.return_value.get_playback.return_value.context.uri = (
        "spotify:playlist:37i9dQZF1EYkqdzj48dyYq"
    )
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.attributes["media_playlist"] == "DJ"

    mock_spotify.return_value.get_playlist.assert_not_called()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.attributes["media_playlist"] == "DJ"

    mock_spotify.return_value.get_playlist.assert_not_called()


@pytest.mark.usefixtures("setup_credentials")
async def test_normal_playlist(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test normal playlist switching."""
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.attributes["media_playlist"] == "Spotify Web API Testing playlist"

    mock_spotify.return_value.get_playlist.assert_called_once_with(
        "spotify:user:rushofficial:playlist:2r35vbe6hHl6yDSMfjKgmm"
    )

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.attributes["media_playlist"] == "Spotify Web API Testing playlist"

    mock_spotify.return_value.get_playlist.assert_called_once_with(
        "spotify:user:rushofficial:playlist:2r35vbe6hHl6yDSMfjKgmm"
    )

    mock_spotify.return_value.get_playback.return_value.context.uri = (
        "spotify:playlist:123123123123123"
    )

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playlist.assert_called_with(
        "spotify:playlist:123123123123123"
    )


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    "error",
    [
        pytest.param(SpotifyConnectionError(), id="connection"),
        pytest.param(SpotifyRateLimitError(), id="rate-limit"),
        pytest.param(MissingField("name", str, Playlist), id="missing-playlist-name"),
    ],
)
async def test_fetching_playlist_does_not_fail(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    error: SpotifyConnectionError | SpotifyRateLimitError | MissingField,
) -> None:
    """Test failing fetching playlist does not fail update."""
    mock_spotify.return_value.get_playlist.side_effect = error
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert "media_playlist" not in state.attributes

    mock_spotify.return_value.get_playlist.assert_called_once()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_spotify.return_value.get_playlist.call_count == 2


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize("items_key", ["tracks", "items"])
async def test_playlist_item_schema_error_does_not_block_setup(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    items_key: str,
) -> None:
    """Test playlist deserialization failures do not block setup or playback."""
    playlist_data = await async_load_json_object_fixture(hass, "playlist.json", DOMAIN)
    playlist_items = playlist_data.pop("tracks")
    for playlist_item in playlist_items["items"]:
        playlist_item["item"] = playlist_item.pop("track")
    playlist_items["items"][0]["added_at"] = "invalid"
    playlist_data[items_key] = playlist_items
    playlist_json = json.dumps(playlist_data)

    def parse_playlist(_playlist_id: str) -> Playlist:
        """Deserialize the response during the coordinator's playlist lookup."""
        return Playlist.from_json(playlist_json)

    client = mock_spotify.return_value
    client.get_playlist.side_effect = parse_playlist
    await setup_integration(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes["media_title"] == client.get_playback.return_value.item.name
    assert "media_playlist" not in state.attributes
    client.get_playlist.assert_called_once()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert state.state == MediaPlayerState.PLAYING
    assert "media_playlist" not in state.attributes
    assert client.get_playlist.call_count == 2
    # Deserialization exceptions contain the entire playlist and must not be logged.
    assert "has invalid value" not in caplog.text

    client.get_playlist.side_effect = None
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert state.state == MediaPlayerState.PLAYING
    assert state.attributes["media_playlist"] == "Spotify Web API Testing playlist"
    assert client.get_playlist.call_count == 3


@pytest.mark.usefixtures("setup_credentials")
async def test_fetching_playlist_once(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that not being able to find a playlist doesn't retry."""
    mock_spotify.return_value.get_playlist.side_effect = SpotifyNotFoundError
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert "media_playlist" not in state.attributes

    mock_spotify.return_value.get_playlist.assert_called_once()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert "media_playlist" not in state.attributes

    mock_spotify.return_value.get_playlist.assert_called_once()


@pytest.mark.usefixtures("setup_credentials")
async def test_idle(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify entities in idle state."""
    mock_spotify.return_value.get_playback.return_value = {}
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.state == MediaPlayerState.IDLE
    assert (
        state.attributes["supported_features"] == MediaPlayerEntityFeature.SELECT_SOURCE
    )


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("service", "method"),
    [
        (MediaPlayerService.MEDIA_PLAY, "start_playback"),
        (MediaPlayerService.MEDIA_PAUSE, "pause_playback"),
        (MediaPlayerService.MEDIA_PREVIOUS_TRACK, "previous_track"),
        (MediaPlayerService.MEDIA_NEXT_TRACK, "next_track"),
    ],
)
async def test_simple_actions(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    method: str,
) -> None:
    """Test the Spotify media player."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        service,
        {TargetKey.ENTITY_ID: "media_player.spotify_spotify_1"},
        blocking=True,
    )
    getattr(mock_spotify.return_value, method).assert_called_once_with()


@pytest.mark.usefixtures("setup_credentials")
async def test_repeat_mode(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player repeat mode."""
    await setup_integration(hass, mock_config_entry)
    for mode, spotify_mode in (
        (RepeatMode.ALL, SpotifyRepeatMode.CONTEXT),
        (RepeatMode.ONE, SpotifyRepeatMode.TRACK),
        (RepeatMode.OFF, SpotifyRepeatMode.OFF),
    ):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.REPEAT_SET,
            {
                TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
                MediaPlayerServiceArgument.REPEAT: mode,
            },
            blocking=True,
        )
        mock_spotify.return_value.set_repeat.assert_called_once_with(spotify_mode)
        mock_spotify.return_value.set_repeat.reset_mock()


@pytest.mark.usefixtures("setup_credentials")
async def test_shuffle(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player shuffle."""
    await setup_integration(hass, mock_config_entry)
    for shuffle in (True, False):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.SHUFFLE_SET,
            {
                TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
                MediaPlayerServiceArgument.SHUFFLE: shuffle,
            },
            blocking=True,
        )
        mock_spotify.return_value.set_shuffle.assert_called_once_with(state=shuffle)
        mock_spotify.return_value.set_shuffle.reset_mock()


@pytest.mark.usefixtures("setup_credentials")
async def test_volume_level(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player volume level."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.VOLUME_SET,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5,
        },
        blocking=True,
    )
    mock_spotify.return_value.set_volume.assert_called_with(50)


@pytest.mark.usefixtures("setup_credentials")
async def test_seek(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player seeking."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.MEDIA_SEEK,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.SEEK_POSITION: 100,
        },
        blocking=True,
    )
    mock_spotify.return_value.seek_track.assert_called_with(100000)


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("media_type", "media_id"),
    [
        ("spotify://track", "spotify:track:3oRoMXsP2NRzm51lldj1RO"),
        ("spotify://episode", "spotify:episode:3oRoMXsP2NRzm51lldj1RO"),
        (MediaType.MUSIC, "spotify:track:3oRoMXsP2NRzm51lldj1RO"),
    ],
)
async def test_play_media_in_queue(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    media_type: str,
    media_id: str,
) -> None:
    """Test the Spotify media player play media."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
            MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
        },
        blocking=True,
    )
    mock_spotify.return_value.add_to_queue.assert_called_with(media_id, None)


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("media_type", "media_id", "called_with"),
    [
        (
            "spotify://artist",
            "spotify:artist:74Yus6IHfa3tWZzXXAYtS2",
            {"context_uri": "spotify:artist:74Yus6IHfa3tWZzXXAYtS2"},
        ),
        (
            "spotify://playlist",
            "spotify:playlist:74Yus6IHfa3tWZzXXAYtS2",
            {"context_uri": "spotify:playlist:74Yus6IHfa3tWZzXXAYtS2"},
        ),
        (
            "spotify://album",
            "spotify:album:74Yus6IHfa3tWZzXXAYtS2",
            {"context_uri": "spotify:album:74Yus6IHfa3tWZzXXAYtS2"},
        ),
        (
            "spotify://show",
            "spotify:show:74Yus6IHfa3tWZzXXAYtS2",
            {"context_uri": "spotify:show:74Yus6IHfa3tWZzXXAYtS2"},
        ),
        (
            MediaType.MUSIC,
            "spotify:track:3oRoMXsP2NRzm51lldj1RO",
            {"uris": ["spotify:track:3oRoMXsP2NRzm51lldj1RO"]},
        ),
        (
            "spotify://track",
            "spotify:track:3oRoMXsP2NRzm51lldj1RO",
            {"uris": ["spotify:track:3oRoMXsP2NRzm51lldj1RO"]},
        ),
        (
            "spotify://episode",
            "spotify:episode:3oRoMXsP2NRzm51lldj1RO",
            {"uris": ["spotify:episode:3oRoMXsP2NRzm51lldj1RO"]},
        ),
        (
            "spotify://current_user_saved_tracks",
            "spotify:user:1112264111:collection",
            {"context_uri": "spotify:user:1112264111:collection"},
        ),
    ],
)
async def test_play_media(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    media_type: str,
    media_id: str,
    called_with: dict,
) -> None:
    """Test the Spotify media player play media."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: media_type,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: media_id,
        },
        blocking=True,
    )
    mock_spotify.return_value.start_playback.assert_called_with(**called_with)


@pytest.mark.usefixtures("setup_credentials")
async def test_add_unsupported_media_to_queue(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player add unsupported media to queue."""
    await setup_integration(hass, mock_config_entry)
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "spotify://playlist",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify:playlist:74Yus6IHfa3tWZzXXAYtS2",
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
            },
            blocking=True,
        )
    assert exc_info.value.translation_key == "unsupported_enqueue_media_type"
    mock_spotify.return_value.add_to_queue.assert_not_called()


@pytest.mark.usefixtures("setup_credentials")
async def test_play_unsupported_media(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player play media."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.COMPOSER,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify:track:3oRoMXsP2NRzm51lldj1RO",
        },
        blocking=True,
    )
    assert mock_spotify.return_value.start_playback.call_count == 0
    assert mock_spotify.return_value.add_to_queue.call_count == 0


@pytest.mark.usefixtures("setup_credentials")
async def test_select_source(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player source select."""
    await setup_integration(hass, mock_config_entry)
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.SELECT_SOURCE,
        {
            TargetKey.ENTITY_ID: "media_player.spotify_spotify_1",
            MediaPlayerServiceArgument.SOURCE: "DESKTOP-BKC5SIK",
        },
        blocking=True,
    )
    mock_spotify.return_value.transfer_playback.assert_called_with(
        "21dac6b0e0a1f181870fdc9749b2656466557666"
    )


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("service", "service_data", "method"),
    [
        pytest.param(MediaPlayerService.MEDIA_PLAY, {}, "start_playback", id="play"),
        pytest.param(MediaPlayerService.MEDIA_PAUSE, {}, "pause_playback", id="pause"),
        pytest.param(
            MediaPlayerService.MEDIA_PREVIOUS_TRACK,
            {},
            "previous_track",
            id="previous_track",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_NEXT_TRACK, {}, "next_track", id="next_track"
        ),
        pytest.param(
            MediaPlayerService.VOLUME_SET,
            {MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5},
            "set_volume",
            id="volume_set",
        ),
        pytest.param(
            MediaPlayerService.MEDIA_SEEK,
            {MediaPlayerServiceArgument.SEEK_POSITION: 100},
            "seek_track",
            id="seek",
        ),
        pytest.param(
            MediaPlayerService.SHUFFLE_SET,
            {MediaPlayerServiceArgument.SHUFFLE: True},
            "set_shuffle",
            id="shuffle_set",
        ),
        pytest.param(
            MediaPlayerService.REPEAT_SET,
            {MediaPlayerServiceArgument.REPEAT: RepeatMode.ALL},
            "set_repeat",
            id="repeat_set",
        ),
        pytest.param(
            MediaPlayerService.SELECT_SOURCE,
            {MediaPlayerServiceArgument.SOURCE: "DESKTOP-BKC5SIK"},
            "transfer_playback",
            id="select_source",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "spotify://track",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify:track:3oRoMXsP2NRzm51lldj1RO",
            },
            "start_playback",
            id="play_media",
        ),
        pytest.param(
            MediaPlayerService.PLAY_MEDIA,
            {
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: "spotify://track",
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: "spotify:track:3oRoMXsP2NRzm51lldj1RO",
                MediaPlayerServiceArgument.ENQUEUE: MediaPlayerEnqueue.ADD,
            },
            "add_to_queue",
            id="add_to_queue",
        ),
    ],
)
async def test_action_error(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    service: MediaPlayerService,
    service_data: dict[str, Any],
    method: str,
) -> None:
    """Test every action raises a translated error when Spotify rejects it."""
    await setup_integration(hass, mock_config_entry)
    client_method = getattr(mock_spotify.return_value, method)
    client_method.side_effect = SpotifyForbiddenError
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            service,
            {TargetKey.ENTITY_ID: "media_player.spotify_spotify_1", **service_data},
            blocking=True,
        )
    assert exc_info.value.translation_key == "command_rejected"
    client_method.assert_called_once()


@pytest.mark.usefixtures("setup_credentials")
@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (SpotifyForbiddenError, "command_rejected"),
        (SpotifyNotFoundError, "resource_not_found"),
        (SpotifyRateLimitError, "rate_limit_exceeded"),
        (SpotifyConnectionError, "communication_error"),
        (SpotifyAuthenticationFailedError, "communication_error"),
        (ClientError, "communication_error"),
        (TimeoutError, "communication_error"),
        pytest.param(
            OAuth2TokenRequestConnectionError(domain=DOMAIN),
            "oauth2_helper_refresh_transient",
            id="token_refresh_error",
        ),
    ],
)
async def test_action_error_translations(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    error: Exception | type[Exception],
    translation_key: str,
) -> None:
    """Test the error message depends on the reason of the failure."""
    await setup_integration(hass, mock_config_entry)
    mock_spotify.return_value.pause_playback.side_effect = error
    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.MEDIA_PAUSE,
            {TargetKey.ENTITY_ID: "media_player.spotify_spotify_1"},
            blocking=True,
        )
    assert exc_info.value.translation_key == translation_key


@pytest.mark.usefixtures("setup_credentials")
async def test_source_devices(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify media player available source devices."""
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")

    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "DESKTOP-BKC5SIK"
    ]

    mock_spotify.return_value.get_devices.side_effect = SpotifyConnectionError
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.state != STATE_UNAVAILABLE
    assert state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST] == [
        "DESKTOP-BKC5SIK"
    ]


@pytest.mark.usefixtures("setup_credentials")
async def test_paused_playback(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player with paused playback."""
    mock_spotify.return_value.get_playback.return_value.is_playing = False
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert state.state == MediaPlayerState.PAUSED


@pytest.mark.usefixtures("setup_credentials")
async def test_fallback_show_image(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player with a fallback image."""
    playback = PlaybackState.from_json(
        await async_load_fixture(hass, "playback_episode.json", DOMAIN)
    )
    playback.item.images = []
    mock_spotify.return_value.get_playback.return_value = playback
    with patch("secrets.token_hex", return_value="mock-token"):
        await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert (
        state.attributes[EntityStateAttribute.ENTITY_PICTURE]
        == "/api/media_player_proxy/media_player.spotify_spotify_1"
        "?token=mock-token&cache=16ff384dbae94fea"
    )


@pytest.mark.usefixtures("setup_credentials")
async def test_no_episode_images(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player with no episode images."""
    playback = PlaybackState.from_json(
        await async_load_fixture(hass, "playback_episode.json", DOMAIN)
    )
    playback.item.images = []
    playback.item.show.images = []
    mock_spotify.return_value.get_playback.return_value = playback
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert EntityStateAttribute.ENTITY_PICTURE not in state.attributes


@pytest.mark.usefixtures("setup_credentials")
async def test_no_album_images(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the Spotify media player with no album images."""
    mock_spotify.return_value.get_playback.return_value.item.album.images = []
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get("media_player.spotify_spotify_1")
    assert state
    assert EntityStateAttribute.ENTITY_PICTURE not in state.attributes


@pytest.mark.usefixtures("setup_credentials")
async def test_normal_polling_interval(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify media player polling interval."""
    await setup_integration(hass, mock_config_entry)

    assert mock_spotify.return_value.get_playback.return_value.is_playing is True
    assert (
        mock_spotify.return_value.get_playback.return_value.progress_ms
        - mock_spotify.return_value.get_playback.return_value.item.duration_ms
        < 30000
    )

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()


@pytest.mark.usefixtures("setup_credentials")
async def test_smart_polling_interval(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify media player polling interval."""
    freezer.move_to("2023-10-21")
    mock_spotify.return_value.get_playback.return_value.progress_ms = 10000
    mock_spotify.return_value.get_playback.return_value.item.duration_ms = 30000

    await setup_integration(hass, mock_config_entry)

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=20))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_not_called()

    mock_spotify.return_value.get_playback.return_value.progress_ms = 10000
    mock_spotify.return_value.get_playback.return_value.item.duration_ms = 50000

    freezer.tick(timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=21))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_not_called()

    freezer.tick(timedelta(seconds=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()


@pytest.mark.usefixtures("setup_credentials")
async def test_smart_polling_interval_handles_errors(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify media player polling interval."""
    mock_spotify.return_value.get_playback.return_value.progress_ms = 10000
    mock_spotify.return_value.get_playback.return_value.item.duration_ms = 30000

    await setup_integration(hass, mock_config_entry)

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    mock_spotify.return_value.get_playback.side_effect = SpotifyConnectionError

    freezer.tick(timedelta(seconds=21))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=21))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_not_called()

    freezer.tick(timedelta(seconds=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()


@pytest.mark.usefixtures("setup_credentials")
async def test_smart_polling_interval_handles_paused(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the Spotify media player polling interval."""
    mock_spotify.return_value.get_playback.return_value.progress_ms = 10000
    mock_spotify.return_value.get_playback.return_value.item.duration_ms = 30000
    mock_spotify.return_value.get_playback.return_value.is_playing = False

    await setup_integration(hass, mock_config_entry)

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=21))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_not_called()

    freezer.tick(timedelta(seconds=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()


@pytest.mark.usefixtures("setup_credentials")
async def test_playing_without_item(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test playback that is reported as playing without an item."""
    mock_spotify.return_value.get_playback.return_value.item = None

    await setup_integration(hass, mock_config_entry)

    assert mock_spotify.return_value.get_playback.return_value.is_playing is True
    assert mock_spotify.return_value.get_playback.return_value.progress_ms is not None

    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert state.state == MediaPlayerState.PLAYING

    mock_spotify.return_value.get_playback.assert_called_once()
    mock_spotify.return_value.get_playback.reset_mock()

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    mock_spotify.return_value.get_playback.assert_called_once()
    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert state.state == MediaPlayerState.PLAYING


@pytest.mark.usefixtures("setup_credentials")
async def test_source_list_is_stable(
    hass: HomeAssistant,
    mock_spotify: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the source list does not change when Spotify reorders the devices."""
    devices = Devices.from_json(
        await async_load_fixture(hass, "devices.json", DOMAIN)
    ).devices
    second_device = replace(devices[0], device_id="second-device", name="Kitchen")
    mock_spotify.return_value.get_devices.return_value = [devices[0], second_device]

    await setup_integration(hass, mock_config_entry)

    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    source_list = state.attributes[
        MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST
    ]
    assert set(source_list) == {"DESKTOP-BKC5SIK", "Kitchen"}

    # The Spotify API does not guarantee an order, so the same devices can come
    # back the other way around on the next poll.
    mock_spotify.return_value.get_devices.return_value = [second_device, devices[0]]
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (state := hass.states.get("media_player.spotify_spotify_1"))
    assert (
        state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST]
        == source_list
    )
