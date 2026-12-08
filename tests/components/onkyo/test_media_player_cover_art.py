"""Test the Onkyo media player cover art."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

from aioonkyo import (
    Code,
    Instruction,
    Kind,
    NetArtPacket,
    NetArtType,
    NetPlaybackState,
    NetRepeatMode,
    NetShuffleMode,
    Status,
    Zone,
    status,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.media_player import DATA_COMPONENT
from homeassistant.components.onkyo.media_player import (
    QUERY_AV_INFO_DELAY,
    QUERY_NET_DELAY,
    QUERY_STATE_DELAY,
)
from homeassistant.const import ATTR_ENTITY_PICTURE, Platform
from homeassistant.core import HomeAssistant

from . import receive_messages, setup_integration

ENTITY_ID = "media_player.tx_nr7100"

ART_URL = "http://192.168.1.2/album_art.cgi"

IMAGE = b"\xff\xd8\xff\xd9"


@pytest.fixture(autouse=True)
async def auto_setup_integration(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_receiver: AsyncMock,
    writes: list[Instruction],
) -> AsyncGenerator[None]:
    """Auto setup integration."""
    with patch("homeassistant.components.onkyo.PLATFORMS", [Platform.MEDIA_PLAYER]):
        await setup_integration(hass, mock_config_entry)

        # Let the delayed queries triggered by the initial messages run
        freezer.tick(timedelta(seconds=max(QUERY_STATE_DELAY, QUERY_AV_INFO_DELAY)))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

        writes.clear()
        yield


def _net_title(text: str) -> status.NetTitle:
    return status.NetTitle(Code.from_kind_zone(Kind.NET_TITLE, Zone.MAIN), None, text)


def _net_jacket_art(url: str | None) -> status.NetJacketArt:
    code = Code.from_kind_zone(Kind.NET_JACKET_ART, Zone.MAIN)
    if url is None:
        return status.NetJacketArt(
            code,
            None,
            NetArtType.NONE,
            NetArtPacket.SINGLE,
            b"",
        )
    return status.NetJacketArt(
        code,
        None,
        NetArtType.URL,
        NetArtPacket.SINGLE,
        url.encode(),
    )


TRACK_MESSAGES: list[Status] = [
    status.NetPlayStatus(
        Code.from_kind_zone(Kind.NET_PLAY_STATUS, Zone.MAIN),
        None,
        NetPlaybackState.PLAYING,
        NetRepeatMode.OFF,
        NetShuffleMode.OFF,
    ),
    _net_title("Title"),
]


async def _play_track(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    *messages: Status,
) -> None:
    """Select a NET input and report a playing track."""
    await receive_messages(
        read_queue,
        status.InputSource(
            Code.from_kind_zone(Kind.INPUT_SOURCE, Zone.MAIN),
            None,
            status.InputSource.Param("2B"),
        ),
    )
    freezer.tick(timedelta(seconds=QUERY_NET_DELAY))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await receive_messages(read_queue, *TRACK_MESSAGES, *messages)


async def test_net_cover_art(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the cover art the receiver serves on its own address."""
    await _play_track(hass, freezer, read_queue)

    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert ATTR_ENTITY_PICTURE not in state.attributes

    await receive_messages(read_queue, _net_jacket_art(ART_URL))
    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert ATTR_ENTITY_PICTURE in state.attributes
    first_picture = state.attributes[ATTR_ENTITY_PICTURE]

    # The receiver puts header lines in front of the image, they are removed
    aioclient_mock.get(
        ART_URL,
        content=b"Content-size: 4\nContent-type: image/jpeg\n\n" + IMAGE,
    )
    player = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")

    # A new art report changes the picture address, so the old image is not reused
    await receive_messages(read_queue, _net_jacket_art(ART_URL))
    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert state.attributes[ATTR_ENTITY_PICTURE] != first_picture

    await receive_messages(read_queue, _net_jacket_art(None))
    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert ATTR_ENTITY_PICTURE not in state.attributes
    assert await player.async_get_media_image() == (None, None)


@pytest.mark.parametrize(
    "preamble",
    [
        b"Content-size: 4\nContent-type: image/png\n\n",
        b"Content-size: 4\r\nContent-type: image/png\r\n\r\n",
        b"content-size: 4\r\nCONTENT-TYPE: image/png\r\n\r\n",
        b"Content-size: 4\nContent-type: image/png; charset=UTF-8\n\n",
    ],
    ids=[
        "lf",
        "crlf",
        "mixed_case",
        "parameters",
    ],
)
async def test_net_cover_art_preamble(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    aioclient_mock: AiohttpClientMocker,
    preamble: bytes,
) -> None:
    """Test that the header lines are removed with either line ending."""
    await _play_track(hass, freezer, read_queue, _net_jacket_art(ART_URL))

    image = b"\x89PNG"
    aioclient_mock.get(ART_URL, content=preamble + image)
    player = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert await player.async_get_media_image() == (image, "image/png")


async def test_net_cover_art_unavailable(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that no image is returned when the receiver cannot be reached."""
    await _play_track(hass, freezer, read_queue, _net_jacket_art(ART_URL))

    aioclient_mock.get(ART_URL, exc=TimeoutError)
    player = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert await player.async_get_media_image() == (None, None)


@pytest.mark.parametrize(
    "content",
    [
        b"Content-size: 4\nContent-type: image/jpeg\n\n\xff\xd8",
        b"Content-size: many\nContent-type: image/jpeg\n\n\xff\xd8\xff\xd9",
        b"Content-size: 0\nContent-type: image/jpeg\n\n",
        b"Content-size: 4\nContent-type: image/jpeg",
        b"",
    ],
    ids=[
        "short",
        "invalid_size",
        "empty_image",
        "no_end_of_header",
        "empty_response",
    ],
)
async def test_net_cover_art_truncated(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    aioclient_mock: AiohttpClientMocker,
    content: bytes,
) -> None:
    """Test that an empty image, or one shorter than its stated size, is not kept."""
    await _play_track(hass, freezer, read_queue, _net_jacket_art(ART_URL))

    aioclient_mock.get(ART_URL, content=content)
    player = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)
    assert await player.async_get_media_image() == (None, None)
    assert aioclient_mock.call_count == 1

    # The next request tries the receiver again
    assert await player.async_get_media_image() == (None, None)
    assert aioclient_mock.call_count == 2


async def test_net_cover_art_cached(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    read_queue: asyncio.Queue,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that the cover art is fetched again only for a new track or art report."""
    await _play_track(hass, freezer, read_queue, _net_jacket_art(ART_URL))
    player = hass.data[DATA_COMPONENT].get_entity(ENTITY_ID)

    # A failed fetch is not kept
    aioclient_mock.get(ART_URL, exc=TimeoutError)
    assert await player.async_get_media_image() == (None, None)
    assert aioclient_mock.call_count == 1

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        ART_URL,
        content=b"Content-size: 4\nContent-type: image/jpeg\n\n" + IMAGE,
    )
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")
    assert aioclient_mock.call_count == 1

    # The same track reuses the image
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")
    assert aioclient_mock.call_count == 1

    # A new title fetches it again
    await receive_messages(read_queue, _net_title("Next"))
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")
    assert aioclient_mock.call_count == 2

    # So does a new art report for the same track
    await receive_messages(read_queue, _net_jacket_art(ART_URL))
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")
    assert aioclient_mock.call_count == 3
    assert await player.async_get_media_image() == (IMAGE, "image/jpeg")
    assert aioclient_mock.call_count == 3
