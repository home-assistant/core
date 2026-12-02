"""Tests for the Collection Image integration services."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import Mock, MockConfigEntry

from homeassistant.components.collection_image.const import DOMAIN
from homeassistant.components.collection_image.image import CollectionImageImageEntity
from homeassistant.components.collection_image.services import (
    CollectionImageService,
    CollectionImageServiceArgument,
)
from homeassistant.components.media_source import PlayMedia
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import MediaSourceMocks, MediaSourceState
from .const import (
    DEFAULT_ENTITY_ID,
    MOCK_MEDIA_DIR_URI_1,
    MOCK_MEDIA_DIR_URI_2,
    MOCK_MEDIA_IMAGE_URI_1,
    MOCK_MEDIA_IMAGE_URI_2,
)
from .helpers import config_entry_from_uri, directory, image


async def _setup_integration(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Set up the Collection Image integration."""
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_shuffle_action(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_media_source,
) -> None:
    """Test that shuffle calls get_random_image on the target entity."""
    await _setup_integration(hass, config_entry)

    with patch.object(
        CollectionImageImageEntity,
        "get_random_image",
        new_callable=AsyncMock,
    ) as mock_get_random_image:
        await hass.services.async_call(
            DOMAIN,
            "shuffle",
            {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )

    mock_get_random_image.assert_awaited_once()


async def test_navigation(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test first/last/next/previous actions."""

    images = [
        image("media-source://mymedia/1"),
        image("media-source://mymedia/2"),
        image("media-source://mymedia/3"),
    ]

    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(
            url="",
            mime_type="image/png",
        )
        for img in images
    }

    with patch(
        "homeassistant.components.collection_image.image.random.choice",
        new=Mock(return_value=images[1]),
    ):
        await _setup_integration(hass, config_entry)
        await hass.async_block_till_done()

    assert mock_media_source.image_browse.call_count == 1
    assert mock_media_source.resolve.call_count == 1

    def assert_resolve_index(idx: int):
        args, _kwargs = mock_media_source.resolve.call_args
        assert args[1] == images[idx].media_content_id

    assert_resolve_index(1)

    wrap = {CollectionImageServiceArgument.WRAP: True}
    steps = (
        (CollectionImageService.SELECT_FIRST, {}, 0),
        (CollectionImageService.SELECT_LAST, {}, 2),
        (CollectionImageService.SELECT_PREVIOUS, {}, 1),
        (CollectionImageService.SELECT_PREVIOUS, {}, 0),
        (CollectionImageService.SELECT_PREVIOUS, {}, 0),
        (CollectionImageService.SELECT_PREVIOUS, wrap, 2),
        (CollectionImageService.SELECT_PREVIOUS, wrap, 1),
        (CollectionImageService.SELECT_PREVIOUS, wrap, 0),
        (CollectionImageService.SELECT_NEXT, {}, 1),
        (CollectionImageService.SELECT_NEXT, {}, 2),
        (CollectionImageService.SELECT_NEXT, {}, 2),
        (CollectionImageService.SELECT_NEXT, wrap, 0),
        (CollectionImageService.SELECT_NEXT, wrap, 1),
    )

    for service, wrap, expected_index in steps:
        data = {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID, **wrap}
        await hass.services.async_call(
            DOMAIN,
            service,
            data,
            blocking=True,
        )
        assert_resolve_index(expected_index)

    # Change to new images and verify that next steps from the old position
    images = [
        image("media-source://mymedia/4"),
        image("media-source://mymedia/5"),
        image("media-source://mymedia/6"),
    ]

    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(
            url="",
            mime_type="image/png",
        )
        for img in images
    }

    data = {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID}
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_NEXT,
        data,
        blocking=True,
    )
    assert_resolve_index(2)

    # Change to new images and verify that previous steps from the old position
    images = [
        image("media-source://mymedia/7"),
        image("media-source://mymedia/8"),
        image("media-source://mymedia/9"),
    ]

    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(
            url="",
            mime_type="image/png",
        )
        for img in images
    }

    data = {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID}
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_PREVIOUS,
        data,
        blocking=True,
    )
    assert_resolve_index(1)

    # Now there are no images, go to unavailable
    media_source_state.browse_results = {MOCK_MEDIA_DIR_URI_1: directory("My pictures")}
    with pytest.raises(HomeAssistantError, match="No image files were found"):
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_NEXT,
            data,
            blocking=True,
        )

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == STATE_UNAVAILABLE


async def test_navigation_after_shuffle(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that next steps from the image that shuffle picked."""
    images = [image(f"media-source://mymedia/{idx}") for idx in range(3)]
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(url="", mime_type="image/png") for img in images
    }

    with patch(
        "homeassistant.components.collection_image.image.random.choice",
        side_effect=lambda candidates: candidates[0],
    ):
        await _setup_integration(hass, config_entry)
        # Shuffle skips the current image, so it picks the second image.
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SHUFFLE,
            {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_NEXT,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.attributes["current_media_id"] == images[2].media_content_id


async def test_previous_after_list_shrinks(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that previous steps back from a position past the end."""
    images = [image(f"media-source://mymedia/{idx}") for idx in range(4)]
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(url="", mime_type="image/png") for img in images
    }
    await _setup_integration(hass, config_entry)
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_LAST,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )

    # The last image is removed from the directory.
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images[:3])
    }
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_PREVIOUS,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.attributes["current_media_id"] == images[2].media_content_id


async def test_navigation_overlapping_actions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that the position matches the image when actions overlap."""
    images = [image(f"media-source://mymedia/{idx}") for idx in range(4)]
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(url="", mime_type="image/png") for img in images
    }
    await _setup_integration(hass, config_entry)
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_FIRST,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )

    # Next resolves its image slowly, so select_last finishes first.
    started = asyncio.Event()
    release = asyncio.Event()
    resolve = mock_media_source.resolve.side_effect

    async def slow_resolve(*args: Any) -> PlayMedia:
        if args[1] == images[1].media_content_id:
            started.set()
            await release.wait()
        return await resolve(*args)

    mock_media_source.resolve.side_effect = slow_resolve
    next_task = hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_NEXT,
            {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )
    )
    await started.wait()
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_LAST,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    release.set()
    await next_task

    # Next finished last, so the entity shows its image and continues from it.
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_NEXT,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.attributes["current_media_id"] == images[2].media_content_id


async def test_navigation_duplicate_image(
    hass: HomeAssistant,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that next and previous show an image once per list entry."""
    images = [image("media-source://mymedia/1"), image("media-source://mymedia/2")]
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("One picture", images[0]),
        MOCK_MEDIA_DIR_URI_2: directory("Other picture", images[1]),
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(url="", mime_type="image/png") for img in images
    }
    # The same directory twice puts its image in the list twice in a row.
    await _setup_integration(
        hass,
        config_entry_from_uri(
            [MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_DIR_URI_2]
        ),
    )

    def current_image() -> str:
        state = hass.states.get(DEFAULT_ENTITY_ID)
        assert state
        return state.attributes["current_media_id"]

    wrap = {CollectionImageServiceArgument.WRAP: True}
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_FIRST,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    seen = [current_image()]
    for _ in range(4):
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_NEXT,
            {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID, **wrap},
            blocking=True,
        )
        seen.append(current_image())
    for _ in range(4):
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_PREVIOUS,
            {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID, **wrap},
            blocking=True,
        )
        seen.append(current_image())

    first, second = (img.media_content_id for img in images)
    assert seen == [first, first, second, first, first, first, second, first, first]

    # After select_image, next finds the position by the image ID.
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_IMAGE,
        {
            TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID,
            CollectionImageServiceArgument.IMAGE: {
                "media_content_id": second,
                "media_content_type": "image/png",
            },
        },
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_NEXT,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID, **wrap},
        blocking=True,
    )
    assert current_image() == first


async def test_first_unavailable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Check that calling first on empty directory sets unavailable."""
    images = [
        image("media-source://mymedia/1"),
    ]
    media_source_state.browse_results = {
        MOCK_MEDIA_DIR_URI_1: directory("My pictures", *images)
    }
    media_source_state.resolve_results = {
        img.media_content_id: PlayMedia(
            url="",
            mime_type="image/png",
        )
        for img in images
    }
    await _setup_integration(hass, config_entry)
    await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state != STATE_UNAVAILABLE

    media_source_state.browse_results = {MOCK_MEDIA_DIR_URI_1: directory("My pictures")}
    with pytest.raises(HomeAssistantError, match="No image files were found"):
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_FIRST,
            {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == STATE_UNAVAILABLE


async def test_select_image(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that select_image updates the entity with the selected image."""
    await _setup_integration(hass, config_entry)

    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_IMAGE,
        {
            TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID,
            CollectionImageServiceArgument.IMAGE: {
                "media_content_id": MOCK_MEDIA_IMAGE_URI_2,
                "media_content_type": "image/png",
            },
        },
        blocking=True,
    )

    args, _kwargs = mock_media_source.resolve.call_args
    assert args[1] == MOCK_MEDIA_IMAGE_URI_2
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_2


async def test_select_image_not_in_list(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test select_image with an image that is not in the list."""
    await _setup_integration(hass, config_entry)

    async def select_image() -> None:
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_IMAGE,
            {
                TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID,
                CollectionImageServiceArgument.IMAGE: {
                    "media_content_id": MOCK_MEDIA_IMAGE_URI_2,
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    # Next starts at the first image.
    await select_image()
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_NEXT,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_1

    # The selected image overrides the list, so an empty list is fine.
    media_source_state.browse_results[MOCK_MEDIA_DIR_URI_1] = directory("Empty")
    await select_image()
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_2


async def test_select_image_invalid_media_type(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test that select_image rejects media that is not an image."""
    media_source_state.resolve_results[MOCK_MEDIA_IMAGE_URI_2] = PlayMedia(
        url="",
        mime_type="audio/mpeg",
    )
    await _setup_integration(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="which is not an image"):
        await hass.services.async_call(
            DOMAIN,
            CollectionImageService.SELECT_IMAGE,
            {
                TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID,
                CollectionImageServiceArgument.IMAGE: {
                    "media_content_id": MOCK_MEDIA_IMAGE_URI_2,
                    "media_content_type": "image/png",
                },
            },
            blocking=True,
        )

    args, _kwargs = mock_media_source.resolve.call_args
    assert args[1] == MOCK_MEDIA_IMAGE_URI_2
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == STATE_UNKNOWN
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_2
