"""Test the Collection Image config flow."""

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.collection_image.config_flow import IMAGE_MEDIA_URI
from homeassistant.components.collection_image.const import CONF_MEDIA, DOMAIN
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import slugify

from .const import (
    MOCK_MEDIA_DIR_URI_1,
    MOCK_MEDIA_DIR_URI_2,
    MOCK_MEDIA_DIR_URI_BROWSE_ERROR,
    MOCK_MEDIA_DIR_URI_EMPTY,
    MOCK_MEDIA_IMAGE_URI_1,
)
from .helpers import data_from_uri

TEST_TIME = "2026-09-12T07:12:00+00:00"
TEST_TIME_NEXT = "2026-09-12T07:30:00+00:00"
TEST_NAME = "My collection"


@pytest.mark.parametrize(
    "uris",
    [
        [MOCK_MEDIA_DIR_URI_1],
        [MOCK_MEDIA_DIR_URI_1, MOCK_MEDIA_DIR_URI_2],
        [MOCK_MEDIA_DIR_URI_2, MOCK_MEDIA_DIR_URI_1],
        [MOCK_MEDIA_IMAGE_URI_1],
        [MOCK_MEDIA_IMAGE_URI_1, MOCK_MEDIA_DIR_URI_2],
        [MOCK_MEDIA_IMAGE_URI_1, MOCK_MEDIA_DIR_URI_EMPTY],
    ],
)
@pytest.mark.usefixtures("mock_media_source")
@freeze_time(TEST_TIME)
async def test_config_flow(hass: HomeAssistant, uris: list[str]) -> None:
    """Test the config flow."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {}

    data = data_from_uri(uris)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: TEST_NAME, **data}
    )

    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result.get("title") == TEST_NAME
    assert result.get("data") == {}
    assert result.get("options") == data

    await hass.async_block_till_done()

    state = hass.states.get(f"image.{slugify(TEST_NAME)}")
    assert state and state.state == TEST_TIME


@pytest.mark.parametrize(
    ("uris", "error", "placeholders"),
    [
        (
            [MOCK_MEDIA_DIR_URI_EMPTY],
            "selected_media_no_images",
            {},
        ),
        (
            [MOCK_MEDIA_DIR_URI_EMPTY, MOCK_MEDIA_DIR_URI_EMPTY],
            "selected_media_no_images",
            {},
        ),
        (
            [MOCK_MEDIA_DIR_URI_BROWSE_ERROR],
            "failed_browse",
            {"error": "Mock directory failed to browse"},
        ),
        (
            [
                MOCK_MEDIA_DIR_URI_1,
                MOCK_MEDIA_DIR_URI_EMPTY,
                MOCK_MEDIA_DIR_URI_BROWSE_ERROR,
            ],
            "failed_browse",
            {"error": "Mock directory failed to browse"},
        ),
        (
            ["media-source://collection_image/family"],
            "invalid_selection",
            {"error": "media-source://collection_image/family"},
        ),
        (
            [MOCK_MEDIA_DIR_URI_1, IMAGE_MEDIA_URI],
            "invalid_selection",
            {"error": IMAGE_MEDIA_URI},
        ),
    ],
)
@freeze_time(TEST_TIME)
@pytest.mark.usefixtures("mock_media_source")
async def test_config_flow_error(
    hass: HomeAssistant,
    uris: list[str],
    error: str,
    placeholders: dict,
) -> None:
    """Test the config flow with an invalid media."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result.get("type") is FlowResultType.FORM
    assert result.get("errors") == {}

    data = data_from_uri(uris)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: TEST_NAME, **data}
    )
    await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.FORM
    assert result.get("title") is None
    assert result.get("data") is None

    media_key = next(
        key
        for key in result["data_schema"].schema
        if getattr(key, "schema", key) == CONF_MEDIA
    )
    for idx, uri in enumerate(uris):
        assert media_key.description["suggested_value"][idx]["media_content_id"] == uri
        assert (
            media_key.description["suggested_value"][idx]["metadata"]
            == data[CONF_MEDIA][idx]["metadata"]
        )

    assert result.get("errors") == {CONF_MEDIA: error}
    assert result.get("description_placeholders") == placeholders

    # Try again successfully to ensure we can recover from errors
    data = data_from_uri([MOCK_MEDIA_DIR_URI_1])

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: TEST_NAME, **data}
    )

    assert result.get("type") is FlowResultType.CREATE_ENTRY
    assert result.get("title") == TEST_NAME
    assert result.get("data") == {}
    assert result.get("options") == data

    await hass.async_block_till_done()

    state = hass.states.get(f"image.{slugify(TEST_NAME)}")
    assert state and state.state == TEST_TIME


@pytest.mark.parametrize(
    ("entry_data", "expected_uri"),
    [
        pytest.param(
            data_from_uri([MOCK_MEDIA_DIR_URI_1]),
            MOCK_MEDIA_DIR_URI_1,
            id="legacy-data-array",
        ),
        pytest.param(
            data_from_uri(MOCK_MEDIA_DIR_URI_1),
            MOCK_MEDIA_DIR_URI_1,
            id="legacy-data-scalar",
        ),
    ],
)
@pytest.mark.usefixtures("mock_media_source")
async def test_options_flow_migrated_entry(
    hass: HomeAssistant,
    entry_data: dict,
    expected_uri: str,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test migration and editing the media selection for an existing entry."""
    freezer.move_to(TEST_TIME)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test collection",
        data=entry_data,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("image.test_collection")
    assert state and state.state == TEST_TIME

    assert entry.version == 2
    assert entry.data == {}
    assert entry.options == data_from_uri([expected_uri])
    assert entry.supports_options

    freezer.move_to(TEST_TIME_NEXT)
    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {}

    media_key = next(
        key
        for key in result["data_schema"].schema
        if getattr(key, "schema", key) == CONF_MEDIA
    )
    assert (
        media_key.description["suggested_value"][0]["media_content_id"] == expected_uri
    )

    # First try new data with error
    new_data = data_from_uri([MOCK_MEDIA_DIR_URI_EMPTY])

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        new_data,
    )

    assert result.get("type") is FlowResultType.FORM
    assert result.get("data") is None
    assert result.get("errors") == {CONF_MEDIA: "selected_media_no_images"}

    # Now update again with a valid option, to recover
    new_data = data_from_uri([MOCK_MEDIA_DIR_URI_2])

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        new_data,
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == new_data

    await hass.async_block_till_done()

    state = hass.states.get("image.test_collection")
    assert state and state.state == TEST_TIME_NEXT


@pytest.mark.usefixtures("mock_media_source")
async def test_options_flow_rejects_own_image(hass: HomeAssistant) -> None:
    """Test the options flow rejects the image entity of the collection itself."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Test collection",
        version=2,
        options=data_from_uri([MOCK_MEDIA_DIR_URI_1]),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    own_uri = f"{IMAGE_MEDIA_URI}/image.test_collection"
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_MEDIA: [
                {
                    "media_content_id": own_uri,
                    "media_content_type": "image/jpeg",
                    "metadata": {},
                }
            ]
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_MEDIA: "invalid_selection"}
    assert result["description_placeholders"] == {"error": own_uri}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], data_from_uri([MOCK_MEDIA_DIR_URI_2])
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == data_from_uri([MOCK_MEDIA_DIR_URI_2])
