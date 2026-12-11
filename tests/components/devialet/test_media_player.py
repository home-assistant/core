"""Test the Devialet init."""

from datetime import timedelta
from unittest.mock import AsyncMock, PropertyMock, patch

from devialet import DevialetApi
from devialet.const import UrlSuffix
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator
from yarl import URL

from homeassistant.components.devialet.media_player import SUPPORT_DEVIALET
from homeassistant.components.homeassistant import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    HomeAssistantService,
)
from homeassistant.components.media_player import (
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityCapabilityAttribute,
    MediaPlayerEntityFeature,
    MediaPlayerEntityStateAttribute,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaPlayerState,
    MediaType,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    STATE_UNAVAILABLE,
    CommonServiceArgument,
    EntityStateAttribute,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from . import HOST, NAME, setup_integration

ENTITY_ID = f"{MP_DOMAIN}.{NAME.lower()}"
STREAM_URL = "http://stream.example.com/radio.mp3"

SERVICE_TO_URL = {
    MediaPlayerService.MEDIA_SEEK: [UrlSuffix.SEEK],
    MediaPlayerService.MEDIA_PLAY: [UrlSuffix.PLAY],
    MediaPlayerService.MEDIA_PAUSE: [UrlSuffix.PAUSE],
    MediaPlayerService.MEDIA_STOP: [UrlSuffix.PAUSE],
    MediaPlayerService.MEDIA_PREVIOUS_TRACK: [UrlSuffix.PREVIOUS_TRACK],
    MediaPlayerService.MEDIA_NEXT_TRACK: [UrlSuffix.NEXT_TRACK],
    MediaPlayerService.TURN_OFF: [UrlSuffix.TURN_OFF],
    MediaPlayerService.VOLUME_UP: [UrlSuffix.VOLUME_UP],
    MediaPlayerService.VOLUME_DOWN: [UrlSuffix.VOLUME_DOWN],
    MediaPlayerService.VOLUME_SET: [UrlSuffix.VOLUME_SET],
    MediaPlayerService.VOLUME_MUTE: [UrlSuffix.MUTE, UrlSuffix.UNMUTE],
    MediaPlayerService.SELECT_SOUND_MODE: [UrlSuffix.EQUALIZER, UrlSuffix.NIGHT_MODE],
    MediaPlayerService.SELECT_SOURCE: [
        str(UrlSuffix.SELECT_SOURCE).replace(
            "%SOURCE_ID%", "82834351-8255-4e2e-9ce2-b7d4da0aa3b0"
        ),
        str(UrlSuffix.SELECT_SOURCE).replace(
            "%SOURCE_ID%", "07b1bf6d-9216-4a7b-8d53-5590cee21d90"
        ),
    ],
}

SERVICE_TO_DATA = {
    MediaPlayerService.MEDIA_SEEK: [{"seek_position": 321}],
    MediaPlayerService.MEDIA_PLAY: [{}],
    MediaPlayerService.MEDIA_PAUSE: [{}],
    MediaPlayerService.MEDIA_STOP: [{}],
    MediaPlayerService.MEDIA_PREVIOUS_TRACK: [{}],
    MediaPlayerService.MEDIA_NEXT_TRACK: [{}],
    MediaPlayerService.TURN_OFF: [{}],
    MediaPlayerService.VOLUME_UP: [{}],
    MediaPlayerService.VOLUME_DOWN: [{}],
    MediaPlayerService.VOLUME_SET: [{MediaPlayerServiceArgument.VOLUME_LEVEL: 0.5}],
    MediaPlayerService.VOLUME_MUTE: [
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: True},
        {MediaPlayerServiceArgument.IS_VOLUME_MUTED: False},
    ],
    MediaPlayerService.SELECT_SOUND_MODE: [
        {MediaPlayerServiceArgument.SOUND_MODE: "Night mode"},
        {MediaPlayerServiceArgument.SOUND_MODE: "Flat"},
    ],
    MediaPlayerService.SELECT_SOURCE: [
        {MediaPlayerServiceArgument.SOURCE: "Optical left"},
        {MediaPlayerServiceArgument.SOURCE: "UPnP"},
    ],
}


async def test_media_player_playing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the Devialet configuration entry loading and unloading."""
    await async_setup_component(hass, HOMEASSISTANT_DOMAIN, {})
    entry = await setup_integration(hass, aioclient_mock)

    assert entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        HOMEASSISTANT_DOMAIN,
        HomeAssistantService.UPDATE_ENTITY,
        {CommonServiceArgument.ENTITY_ID: [f"{MP_DOMAIN}.{NAME.lower()}"]},
        blocking=True,
    )

    state = hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}")
    assert state.state == MediaPlayerState.PLAYING
    assert state.name == NAME
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL] == 0.2
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_VOLUME_MUTED] is False
    assert (
        state.attributes[MediaPlayerEntityCapabilityAttribute.INPUT_SOURCE_LIST]
        is not None
    )
    assert (
        state.attributes[MediaPlayerEntityCapabilityAttribute.SOUND_MODE_LIST]
        is not None
    )
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_ARTIST] == "The Beatles"
    )
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_ALBUM_NAME]
        == "1 (Remastered)"
    )
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_TITLE]
        == "Hey Jude - Remastered 2015"
    )
    assert state.attributes[EntityStateAttribute.ENTITY_PICTURE] is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_DURATION] == 425.653
    assert state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION] == 123.102
    assert (
        state.attributes[MediaPlayerEntityStateAttribute.MEDIA_POSITION_UPDATED_AT]
        is not None
    )
    assert state.attributes[EntityStateAttribute.SUPPORTED_FEATURES] is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.INPUT_SOURCE] is not None
    assert state.attributes[MediaPlayerEntityStateAttribute.SOUND_MODE] is not None

    with patch(
        "homeassistant.components.devialet.DevialetApi.playing_state",
        new_callable=PropertyMock,
    ) as mock:
        mock.return_value = MediaPlayerState.PAUSED

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert (
            hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").state
            == MediaPlayerState.PAUSED
        )

    with patch(
        "homeassistant.components.devialet.DevialetApi.playing_state",
        new_callable=PropertyMock,
    ) as mock:
        mock.return_value = MediaPlayerState.ON

        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert (
            hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").state == MediaPlayerState.ON
        )

    with patch.object(DevialetApi, "equalizer", new_callable=PropertyMock) as mock:
        mock.return_value = None

        with patch.object(DevialetApi, "night_mode", new_callable=PropertyMock) as mock:
            mock.return_value = True

            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert (
                hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").attributes[
                    MediaPlayerEntityStateAttribute.SOUND_MODE
                ]
                == "Night mode"
            )

    with patch.object(DevialetApi, "equalizer", new_callable=PropertyMock) as mock:
        mock.return_value = "unexpected_value"

        with patch.object(DevialetApi, "night_mode", new_callable=PropertyMock) as mock:
            mock.return_value = False

            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert (
                MediaPlayerEntityStateAttribute.SOUND_MODE
                not in hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").attributes
            )

    with patch.object(DevialetApi, "equalizer", new_callable=PropertyMock) as mock:
        mock.return_value = None

        with patch.object(DevialetApi, "night_mode", new_callable=PropertyMock) as mock:
            mock.return_value = None

            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert (
                MediaPlayerEntityStateAttribute.SOUND_MODE
                not in hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").attributes
            )

    with patch.object(
        DevialetApi, "available_operations", new_callable=PropertyMock
    ) as mock:
        mock.return_value = None
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert (
            hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").attributes[
                EntityStateAttribute.SUPPORTED_FEATURES
            ]
            == SUPPORT_DEVIALET
        )

    with patch.object(DevialetApi, "source", new_callable=PropertyMock) as mock:
        mock.return_value = "someSource"
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert (
            MediaPlayerEntityStateAttribute.INPUT_SOURCE
            not in hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}").attributes
        )

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_media_player_offline(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the Devialet configuration entry loading and unloading."""
    entry = await setup_integration(hass, aioclient_mock, state=STATE_UNAVAILABLE)

    assert entry.state is ConfigEntryState.LOADED

    state = hass.states.get(f"{MP_DOMAIN}.{NAME.lower()}")
    assert state.state == STATE_UNAVAILABLE
    assert state.name == NAME

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_media_player_without_serial(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the Devialet configuration entry loading and unloading."""
    entry = await setup_integration(hass, aioclient_mock, serial=None)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id is None

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_media_player_services(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the Devialet services."""
    entry = await setup_integration(
        hass, aioclient_mock, state=MediaPlayerState.PLAYING
    )

    assert entry.state is ConfigEntryState.LOADED

    target = {TargetKey.ENTITY_ID: hass.states.get(f"{MP_DOMAIN}.{NAME}").entity_id}

    for i, (service, urls) in enumerate(SERVICE_TO_URL.items()):
        for url in urls:
            aioclient_mock.post(f"http://{HOST}{url}")

        for data_set in list(SERVICE_TO_DATA.values())[i]:
            service_data = target.copy()
            service_data.update(data_set)

            await hass.services.async_call(
                MP_DOMAIN,
                service,
                service_data=service_data,
                blocking=True,
            )
            await hass.async_block_till_done()

        for url in urls:
            call_available = False
            for item in aioclient_mock.mock_calls:
                if item[0] == "POST" and item[1] == URL(f"http://{HOST}{url}"):
                    call_available = True
                    break

            assert call_available

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_upnp_discovery_started(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_upnp_discovery: AsyncMock,
) -> None:
    """Test the UPnP renderer of the system leader is discovered."""
    await setup_integration(hass, aioclient_mock)

    mock_upnp_discovery.assert_called_once()


async def test_media_features_without_upnp(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test media playback is not offered before UPnP is discovered."""
    await setup_integration(hass, aioclient_mock)

    features = hass.states.get(ENTITY_ID).attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ]
    assert not features & MediaPlayerEntityFeature.PLAY_MEDIA
    assert not features & MediaPlayerEntityFeature.BROWSE_MEDIA


@pytest.mark.usefixtures("mock_upnp_available")
async def test_play_media_url(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_play_url_source: AsyncMock,
) -> None:
    """Test playing a URL."""
    await setup_integration(hass, aioclient_mock)

    features = hass.states.get(ENTITY_ID).attributes[
        EntityStateAttribute.SUPPORTED_FEATURES
    ]
    assert features & MediaPlayerEntityFeature.PLAY_MEDIA
    assert features & MediaPlayerEntityFeature.BROWSE_MEDIA

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: STREAM_URL,
        },
        blocking=True,
    )

    mock_play_url_source.assert_awaited_once_with(
        STREAM_URL, MediaType.MUSIC, "Home Assistant", True
    )


@pytest.mark.usefixtures("mock_upnp_available")
async def test_play_media_source(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_play_url_source: AsyncMock,
) -> None:
    """Test playing a media source item resolves it to a URL."""
    await async_process_ha_core_config(
        hass, {"internal_url": "http://homeassistant.local:8123"}
    )
    await async_setup_component(hass, "media_source", {})
    await setup_integration(hass, aioclient_mock)

    await hass.services.async_call(
        MP_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                "media-source://media_source/local/test.mp3"
            ),
        },
        blocking=True,
    )

    url, mime_type, _, _ = mock_play_url_source.await_args.args
    assert url.startswith("http://homeassistant.local:8123/media/local/test.mp3?")
    assert mime_type == "audio/mpeg"


@pytest.mark.usefixtures("mock_upnp_available")
async def test_play_media_failed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_play_url_source: AsyncMock,
) -> None:
    """Test an error is raised when the device cannot play the media."""
    mock_play_url_source.return_value = False
    await setup_integration(hass, aioclient_mock)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            MP_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: STREAM_URL,
            },
            blocking=True,
        )

    assert exc_info.value.translation_key == "play_media_failed"


@pytest.mark.usefixtures("mock_upnp_available")
async def test_browse_media(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test browsing media only returns audio."""
    await async_setup_component(hass, "media_source", {})
    await setup_integration(hass, aioclient_mock)

    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "media_player/browse_media",
            "entity_id": ENTITY_ID,
            "media_content_type": "directory",
            "media_content_id": "media-source://media_source/local/.",
        }
    )
    response = await client.receive_json()

    assert response["success"]
    content_types = {
        child["media_content_type"] for child in response["result"]["children"]
    }
    assert "audio/mpeg" in content_types
    assert not any(ct.startswith("video/") for ct in content_types)


async def test_push_update(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_listen: AsyncMock,
) -> None:
    """Test a push notification updates the state without polling."""
    await setup_integration(hass, aioclient_mock)
    _, on_update, _ = mock_listen.call_args.args
    calls = aioclient_mock.call_count

    with patch.object(
        DevialetApi, "volume_level", new_callable=PropertyMock, return_value=0.5
    ):
        on_update()

    assert (
        hass.states.get(ENTITY_ID).attributes[
            MediaPlayerEntityStateAttribute.MEDIA_VOLUME_LEVEL
        ]
        == 0.5
    )
    assert aioclient_mock.call_count == calls


async def test_poll_less_while_connected(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    mock_listen: AsyncMock,
) -> None:
    """Test polling slows down, but keeps going, while push notifications are received."""
    await setup_integration(hass, aioclient_mock)
    _, on_update, on_connection_change = mock_listen.call_args.args

    on_connection_change(True)
    # The poll that was already scheduled schedules the next one at the slow interval
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    calls = aioclient_mock.call_count

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    on_update()
    assert aioclient_mock.call_count == calls

    # Push notifications must not postpone the poll
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert aioclient_mock.call_count > calls


async def test_disconnect_polls_immediately(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_listen: AsyncMock,
) -> None:
    """Test losing push notifications checks the device right away."""
    await setup_integration(hass, aioclient_mock)
    _, on_update, on_connection_change = mock_listen.call_args.args
    on_connection_change(True)
    on_update()

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"http://{HOST}{UrlSuffix.GET_CURRENT_SOURCE}", exc=TimeoutError)
    on_connection_change(False)
    await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
