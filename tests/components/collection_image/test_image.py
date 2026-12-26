"""The tests for the Image Collection image platform."""

import errno
from http import HTTPStatus
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import MockConfigEntry, mock_restore_cache
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.collection_image import DOMAIN
from homeassistant.components.collection_image.services import CollectionImageService
from homeassistant.components.image import Image, async_get_image
from homeassistant.components.media_source import MediaImage, PlayMedia, Unresolvable
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    TargetKey,
)
from homeassistant.core import CoreState, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

from .conftest import MediaSourceMocks, MediaSourceState
from .const import (
    DEFAULT_ENTITY_ID,
    MOCK_MEDIA_DIR_URI_1,
    MOCK_MEDIA_DIR_URI_2,
    MOCK_MEDIA_DIR_URI_BROWSE_ERROR,
    MOCK_MEDIA_DIR_URI_EMPTY,
    MOCK_MEDIA_IMAGE_URI_1,
    MOCK_MEDIA_IMAGE_URI_2,
    MOCK_MEDIA_IMAGE_URI_3,
    MOCK_MEDIA_IMAGE_URI_4,
    TEST_IMAGE,
    TEST_IMAGE_2,
)
from .helpers import config_entry_from_uri

TEST_TIME = "2025-11-08T12:00:00+00:00"
TEST_TIME_NEXT = "2025-11-08T13:00:00+00:00"


async def _verify_path_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
):
    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    expected_data = await hass.async_add_executor_job(TEST_IMAGE.read_bytes)
    body = await resp.read()
    assert body == expected_data


@pytest.mark.usefixtures("mock_media_source")
async def test_image_from_media_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test a picked camera shows a single image instead of its stream."""
    camera_id = "media-source://camera/camera.front"
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Random Image",
        version=2,
        options={
            "media": [
                {"media_content_id": camera_id, "media_content_type": "image/jpeg"}
            ]
        },
    )
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.collection_image.image.async_get_media_image",
        return_value=MediaImage(content=b"snapshot", mime_type="image/jpeg"),
    ) as mock_get_media_image:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        client = await hass_client()
        resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")

    mock_get_media_image.assert_awaited_with(hass, camera_id)
    mock_media_source.resolve.assert_not_called()
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/jpeg"
    assert await resp.read() == b"snapshot"


@pytest.mark.usefixtures("mock_media_source")
async def test_image_from_media_image_error(hass: HomeAssistant) -> None:
    """Test a failed snapshot clears the image and moves to the picked image."""
    camera_id = "media-source://camera/camera.front"
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Random Image",
        version=2,
        options={
            "media": [
                {"media_content_id": camera_id, "media_content_type": "image/jpeg"}
            ]
        },
    )
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.collection_image.image.async_get_media_image",
        side_effect=HomeAssistantError("Unable to get image"),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == STATE_UNKNOWN
    assert state.attributes["current_media_id"] == camera_id


@pytest.mark.usefixtures("mock_media_source")
async def test_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
) -> None:
    """Test loading an image."""
    with (
        freeze_time(TEST_TIME),
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_1

    await _verify_path_image(hass, hass_client)


@pytest.mark.usefixtures("mock_media_source")
@pytest.mark.parametrize(
    ("uris", "expected_images"),
    [
        (
            [MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_DIR_URI_2],
            [
                MOCK_MEDIA_IMAGE_URI_1,
                MOCK_MEDIA_IMAGE_URI_2,
                MOCK_MEDIA_IMAGE_URI_3,
                MOCK_MEDIA_IMAGE_URI_4,
            ],
        ),
        (
            [MOCK_MEDIA_DIR_URI_2, MOCK_MEDIA_DIR_URI_1],
            [
                MOCK_MEDIA_IMAGE_URI_2,
                MOCK_MEDIA_IMAGE_URI_3,
                MOCK_MEDIA_IMAGE_URI_4,
                MOCK_MEDIA_IMAGE_URI_1,
            ],
        ),
        (
            [MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_DIR_URI_BROWSE_ERROR],
            [MOCK_MEDIA_IMAGE_URI_1],
        ),
        (
            [
                MOCK_MEDIA_DIR_URI_BROWSE_ERROR,
                MOCK_MEDIA_DIR_URI_1,
                MOCK_MEDIA_DIR_URI_EMPTY,
            ],
            [MOCK_MEDIA_IMAGE_URI_1],
        ),
        (
            [
                MOCK_MEDIA_DIR_URI_EMPTY,
                MOCK_MEDIA_DIR_URI_1,
            ],
            [MOCK_MEDIA_IMAGE_URI_1],
        ),
        (
            [MOCK_MEDIA_IMAGE_URI_2, MOCK_MEDIA_IMAGE_URI_3],
            [MOCK_MEDIA_IMAGE_URI_2, MOCK_MEDIA_IMAGE_URI_3],
        ),
        (
            [MOCK_MEDIA_IMAGE_URI_2, MOCK_MEDIA_DIR_URI_1],
            [MOCK_MEDIA_IMAGE_URI_2, MOCK_MEDIA_IMAGE_URI_1],
        ),
    ],
)
async def test_image_multi(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    uris: list[str],
    expected_images: list[str],
) -> None:
    """Test multiple media sources."""
    with (
        freeze_time(TEST_TIME),
        patch(
            "homeassistant.components.collection_image.image.random.choice",
            side_effect=lambda images: images[-1],
        ) as mock_choice,
    ):
        config_entry = config_entry_from_uri(uris)
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert [
        image.media_content_id for _, image in mock_choice.call_args.args[0]
    ] == expected_images
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == TEST_TIME
    await _verify_path_image(hass, hass_client)


async def test_image_during_startup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Test loading an image, ensuring that we don't browse until after startup is complete."""
    with freeze_time(TEST_TIME):
        hass.set_state(CoreState.starting)

        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

        mock_media_source.image_browse.assert_not_called()
        mock_media_source.resolve.assert_not_called()

        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    mock_media_source.image_browse.assert_awaited_once()
    mock_media_source.resolve.assert_awaited_once()

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME

    await _verify_path_image(hass, hass_client)


async def test_restore_image(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_media_source: MediaSourceMocks,
) -> None:
    """Restore the selected occurrence of an image after startup."""
    entry = config_entry_from_uri(
        [MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_IMAGE_URI_2, MOCK_MEDIA_IMAGE_URI_1]
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_LAST,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    mock_media_source.resolve.reset_mock()
    hass.set_state(CoreState.starting)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    mock_media_source.resolve.assert_not_called()

    with patch(
        "homeassistant.components.collection_image.image.random.choice",
        side_effect=lambda images: images[1],
    ) as choice:
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()

    choice.assert_not_called()
    mock_media_source.resolve.assert_awaited_once_with(
        hass, MOCK_MEDIA_IMAGE_URI_1, DEFAULT_ENTITY_ID
    )
    await _verify_path_image(hass, hass_client)

    await hass.services.async_call(
        DOMAIN,
        CollectionImageService.SELECT_PREVIOUS,
        {TargetKey.ENTITY_ID: DEFAULT_ENTITY_ID},
        blocking=True,
    )
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_2


@pytest.mark.usefixtures("mock_media_source")
@pytest.mark.parametrize(
    ("saved_id", "images"),
    [
        pytest.param(MOCK_MEDIA_IMAGE_URI_3, [MOCK_MEDIA_IMAGE_URI_1], id="removed"),
        pytest.param(
            MOCK_MEDIA_IMAGE_URI_4,
            [MOCK_MEDIA_IMAGE_URI_1, MOCK_MEDIA_IMAGE_URI_4],
            id="deleted_file",
        ),
        pytest.param(
            MOCK_MEDIA_IMAGE_URI_2,
            [MOCK_MEDIA_IMAGE_URI_1, MOCK_MEDIA_IMAGE_URI_2],
            id="unresolvable",
        ),
    ],
)
async def test_restore_image_fallback(
    hass: HomeAssistant,
    media_source_state: MediaSourceState,
    saved_id: str,
    images: list[str],
) -> None:
    """Pick another image if the saved image is missing or cannot be resolved."""
    mock_restore_cache(
        hass, [State(DEFAULT_ENTITY_ID, TEST_TIME, {"current_media_id": saved_id})]
    )
    media_source_state.resolve_exceptions[MOCK_MEDIA_IMAGE_URI_2] = Unresolvable(
        "Mock image failed to resolve"
    )
    media_source_state.resolve_results[MOCK_MEDIA_IMAGE_URI_4] = PlayMedia(
        url="/media/local/deleted.png",
        mime_type="image/png",
        path=TEST_IMAGE.with_name("deleted.png"),
    )
    entry = config_entry_from_uri(images)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_1


@pytest.mark.usefixtures("mock_media_source")
async def test_image_url(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
) -> None:
    """Test loading an image, when media resolves to a URL."""
    media_source_state.resolve_results[MOCK_MEDIA_IMAGE_URI_1] = PlayMedia(
        url="http://example.com/test.png",
        mime_type="image/png",
    )

    expected_data = await hass.async_add_executor_job(TEST_IMAGE.read_bytes)
    with (
        freeze_time(TEST_TIME),
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME

    client = await hass_client()

    with patch(
        "homeassistant.components.collection_image.image.CollectionImageImageEntity._async_load_image_from_url",
        new_callable=AsyncMock,
    ) as mock_load:
        mock_load.return_value = Image(
            content_type="image/png",
            content=expected_data,
        )
        resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")
        mock_load.assert_awaited_once_with("http://example.com/test.png")

    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    body = await resp.read()
    assert body == expected_data


@pytest.mark.usefixtures("mock_media_source")
@pytest.mark.parametrize(
    ("uris", "error_messages"),
    [
        (
            MOCK_MEDIA_DIR_URI_EMPTY,
            [f"Random Image: No valid images in {MOCK_MEDIA_DIR_URI_EMPTY}"],
        ),
        (
            [MOCK_MEDIA_DIR_URI_BROWSE_ERROR],
            ["Random Image: Mock directory failed to browse"],
        ),
        (
            [MOCK_MEDIA_DIR_URI_EMPTY, MOCK_MEDIA_DIR_URI_BROWSE_ERROR],
            [
                f"Random Image: No valid images in {MOCK_MEDIA_DIR_URI_EMPTY}",
                "Random Image: Mock directory failed to browse",
            ],
        ),
    ],
)
async def test_media_error(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    caplog: pytest.LogCaptureFixture,
    uris: str | list[str],
    error_messages: list[str],
) -> None:
    """Test various cases where media fails to browse images."""

    config_entry = config_entry_from_uri(uris)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == STATE_UNAVAILABLE

    await hass.async_block_till_done(wait_background_tasks=True)

    for err in error_messages:
        assert err in caplog.text

    assert "No image files were found in the configured media" in caplog.text

    client = await hass_client()
    resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")
    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR


@pytest.mark.parametrize(
    "saved_states",
    [
        pytest.param([], id="first_use"),
        pytest.param(
            [
                State(
                    DEFAULT_ENTITY_ID,
                    TEST_TIME,
                    {"current_media_id": MOCK_MEDIA_IMAGE_URI_1},
                )
            ],
            id="restored",
        ),
    ],
)
async def test_unresolvable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    media_source_state: MediaSourceState,
    mock_media_source: MediaSourceMocks,
    caplog: pytest.LogCaptureFixture,
    hass_client: ClientSessionGenerator,
    saved_states: list[State],
) -> None:
    """Test when resolving an image fails."""
    mock_restore_cache(hass, saved_states)
    media_source_state.resolve_exceptions[MOCK_MEDIA_IMAGE_URI_1] = Unresolvable(
        "Mock image failed to resolve"
    )

    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_media_source.image_browse.call_count == 1
    assert mock_media_source.resolve.call_count == 1

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == STATE_UNKNOWN
    assert state.attributes["current_media_id"] == MOCK_MEDIA_IMAGE_URI_1

    await hass.async_block_till_done(wait_background_tasks=True)

    assert "Mock image failed to resolve" in caplog.text

    with pytest.raises(HomeAssistantError, match="failed to resolve"):
        await hass.services.async_call(
            DOMAIN,
            "shuffle",
            {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )

    # Test we can recover by calling shuffle again when the image is resolvable
    del media_source_state.resolve_exceptions[MOCK_MEDIA_IMAGE_URI_1]

    with (
        freeze_time(TEST_TIME),
    ):
        await hass.services.async_call(
            DOMAIN,
            "shuffle",
            {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )

    assert mock_media_source.image_browse.call_count == 3
    assert mock_media_source.resolve.call_count == 3

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME

    await _verify_path_image(hass, hass_client)


@pytest.mark.parametrize(
    ("error_no", "translation_key"),
    [
        pytest.param(errno.ENOENT, "os_read_not_found", id="not_found"),
        pytest.param(errno.EACCES, "os_read_permission_denied", id="permission"),
        pytest.param(errno.EISDIR, "os_read_is_directory", id="is_directory"),
        pytest.param(errno.EIO, "os_read_error", id="fallback"),
    ],
)
@pytest.mark.usefixtures("mock_media_source")
async def test_image_file_read_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    hass_client: ClientSessionGenerator,
    error_no: int,
    translation_key: str,
) -> None:
    """Test that a file read error is surfaced when serving the image."""
    with (
        freeze_time(TEST_TIME),
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    # Browse and resolve succeeded, so the entity is available with an image.
    state = hass.states.get(DEFAULT_ENTITY_ID)
    assert state and state.state == TEST_TIME

    client = await hass_client()
    with patch.object(
        Path, "read_bytes", side_effect=OSError(error_no, os.strerror(error_no))
    ):
        with pytest.raises(HomeAssistantError) as exc_info:
            await async_get_image(hass, DEFAULT_ENTITY_ID)
        resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")

    assert exc_info.value.translation_domain == "homeassistant"
    assert exc_info.value.translation_key == translation_key
    assert exc_info.value.translation_placeholders == {"path": str(TEST_IMAGE)}
    assert resp.status == HTTPStatus.INTERNAL_SERVER_ERROR


@pytest.mark.usefixtures("mock_media_source")
async def test_multi_shuffle(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    media_source_state: MediaSourceState,
) -> None:
    """Check that shuffling random image does not return the same image."""
    media_source_state.resolve_results[MOCK_MEDIA_IMAGE_URI_4] = PlayMedia(
        url="",
        mime_type="image/png",
        path=TEST_IMAGE_2,
    )

    config_entry = config_entry_from_uri(MOCK_MEDIA_DIR_URI_2)
    with (
        freeze_time(TEST_TIME),
        patch(
            "homeassistant.components.collection_image.image.random.choice",
            return_value=(
                0,
                media_source_state.browse_results[MOCK_MEDIA_DIR_URI_2].children[1],
            ),
        ) as mock_choice,
    ):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert [image.media_content_id for _, image in mock_choice.call_args.args[0]] == [
        MOCK_MEDIA_IMAGE_URI_2,
        MOCK_MEDIA_IMAGE_URI_3,
        MOCK_MEDIA_IMAGE_URI_4,
    ]

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME

    client = await hass_client()

    resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    expected_data = await hass.async_add_executor_job(TEST_IMAGE.read_bytes)
    body = await resp.read()
    assert body == expected_data

    with (
        freeze_time(TEST_TIME_NEXT),
        patch(
            "homeassistant.components.collection_image.image.random.choice",
            return_value=(
                0,
                media_source_state.browse_results[MOCK_MEDIA_DIR_URI_2].children[2],
            ),
        ) as mock_choice,
    ):
        await hass.services.async_call(
            DOMAIN,
            "shuffle",
            {ATTR_ENTITY_ID: DEFAULT_ENTITY_ID},
            blocking=True,
        )

    # On the second call, URI_3 will not be included as it is the current image.
    assert [image.media_content_id for _, image in mock_choice.call_args.args[0]] == [
        MOCK_MEDIA_IMAGE_URI_2,
        MOCK_MEDIA_IMAGE_URI_4,
    ]

    state = hass.states.get(DEFAULT_ENTITY_ID)

    assert state and state.state == TEST_TIME_NEXT

    resp = await client.get(f"/api/image_proxy/{DEFAULT_ENTITY_ID}")
    assert resp.status == HTTPStatus.OK
    assert resp.content_type == "image/png"
    expected_data = await hass.async_add_executor_job(TEST_IMAGE_2.read_bytes)
    body = await resp.read()
    assert body == expected_data
