"""Tests for color_extractor component service calls."""

import base64
import io
from typing import Any
from unittest.mock import Mock, mock_open, patch

import aiohttp
from PIL import UnidentifiedImageError
from probatio.error import MultipleInvalid
import pytest
from pytest_homeassistant.common import async_load_fixture, load_fixture
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.components.color_extractor.const import DOMAIN
from homeassistant.components.color_extractor.services import (
    ColorExtractorService,
    ColorExtractorServiceArgument,
)
from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LightEntityStateAttribute,
    LightService,
    LightServiceArgument,
)
from homeassistant.const import STATE_OFF, STATE_ON, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.setup import async_setup_component
from homeassistant.util import color as color_util

LIGHT_ENTITY = "light.kitchen_lights"
CLOSE_THRESHOLD = 10
EXPECTED_FILE_COLOR = (25, 75, 125)


@pytest.fixture(autouse=True)
async def setup_homeassistant(hass: HomeAssistant):
    """Set up the homeassistant integration."""
    await async_setup_component(hass, "homeassistant", {})


def _close_enough(actual_rgb, testing_rgb):
    """Validate the given RGB value is in acceptable tolerance."""
    # Convert the given RGB values to hue / saturation and then back again
    # as it wasn't reading the same RGB value set against it.
    actual_hs = color_util.color_RGB_to_hs(*actual_rgb)
    actual_rgb = color_util.color_hs_to_RGB(*actual_hs)

    testing_hs = color_util.color_RGB_to_hs(*testing_rgb)
    testing_rgb = color_util.color_hs_to_RGB(*testing_hs)

    actual_red, actual_green, actual_blue = actual_rgb
    testing_red, testing_green, testing_blue = testing_rgb

    r_diff = abs(actual_red - testing_red)
    g_diff = abs(actual_green - testing_green)
    b_diff = abs(actual_blue - testing_blue)

    return (
        r_diff <= CLOSE_THRESHOLD
        and g_diff <= CLOSE_THRESHOLD
        and b_diff <= CLOSE_THRESHOLD
    )


@pytest.fixture(autouse=True)
async def setup_light(hass: HomeAssistant):
    """Configure our light component to work against for testing."""
    assert await async_setup_component(
        hass, LIGHT_DOMAIN, {LIGHT_DOMAIN: {"platform": "demo"}}
    )
    await hass.async_block_till_done()

    state = hass.states.get(LIGHT_ENTITY)
    assert state

    # Validate starting values
    assert state.state == STATE_ON
    assert state.attributes.get(LightEntityStateAttribute.BRIGHTNESS) == 180
    assert state.attributes.get(LightEntityStateAttribute.RGB_COLOR) == (255, 64, 112)

    await hass.services.async_call(
        LIGHT_DOMAIN,
        LightService.TURN_OFF,
        {TargetKey.ENTITY_ID: LIGHT_ENTITY},
        blocking=True,
    )
    await hass.async_block_till_done()

    state = hass.states.get(LIGHT_ENTITY)

    assert state
    assert state.state == STATE_OFF


async def test_missing_url_and_path(hass: HomeAssistant, setup_integration) -> None:
    """Test that nothing happens when url and path are missing."""

    # Validate pre service call
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF

    # Missing url and path attributes, should cause error log
    service_data = {
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
    }

    with pytest.raises(MultipleInvalid):
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    # check light is still off, unchanged due to bad parameters on service call
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF


async def _async_execute_service(hass: HomeAssistant, service_data: dict[str, Any]):
    # Validate pre service call
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF

    # Call the shared service, our above mock should return
    # the base64 decoded fixture 1x1 pixel
    await hass.services.async_call(
        DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
    )

    await hass.async_block_till_done()


async def test_url_success(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, setup_integration
) -> None:
    """Test that a successful image GET translate to light RGB."""
    service_data = {
        ColorExtractorServiceArgument.URL: "http://example.com/images/logo.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
        # Standard light service data which we pass
        LightServiceArgument.BRIGHTNESS_PCT: 50,
    }

    # Mock the HTTP Response with a base64 encoded 1x1 pixel
    aioclient_mock.get(
        url=service_data[ColorExtractorServiceArgument.URL],
        content=base64.b64decode(
            await async_load_fixture(hass, "color_extractor_url.txt", DOMAIN)
        ),
    )

    # Allow access to this URL using the proper mechanism
    hass.config.allowlist_external_urls.add("http://example.com/images/")

    await _async_execute_service(hass, service_data)

    state = hass.states.get(LIGHT_ENTITY)
    assert state

    # Ensure we turned it on
    assert state.state == STATE_ON

    # Brightness has changed, optional service call field
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 128

    # Ensure the RGB values are correct
    assert _close_enough(
        state.attributes[LightEntityStateAttribute.RGB_COLOR], (50, 100, 150)
    )


async def test_url_not_allowed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, setup_integration
) -> None:
    """Test that a not allowed external URL raises and doesn't turn light on."""
    service_data = {
        ColorExtractorServiceArgument.URL: "http://denied.com/images/logo.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
    }

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "url_not_allowed"
    assert exc_info.value.translation_placeholders == {
        "url": "http://denied.com/images/logo.png"
    }

    # Light has not been modified due to failure
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("exc", "translation_key", "placeholder_keys"),
    [
        pytest.param(
            aiohttp.ClientError, "fetch_failed", {"url", "error"}, id="client_error"
        ),
        pytest.param(TimeoutError, "timeout", {"url"}, id="timeout"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_url_exception(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    exc: type[Exception],
    translation_key: str,
    placeholder_keys: set[str],
) -> None:
    """Test that a failed image download raises and doesn't turn light on."""
    service_data = {
        ColorExtractorServiceArgument.URL: "http://example.com/images/logo.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
    }

    # Don't let the URL not being allowed sway our exception test
    hass.config.allowlist_external_urls.add("http://example.com/images/")

    aioclient_mock.get(url=service_data[ColorExtractorServiceArgument.URL], exc=exc)

    with pytest.raises(HomeAssistantError) as exc_info:
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == translation_key
    placeholders = exc_info.value.translation_placeholders
    assert placeholders is not None
    assert set(placeholders) == placeholder_keys
    assert placeholders["url"] == service_data[ColorExtractorServiceArgument.URL]

    # Light has not been modified due to failure
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(400, id="bad_request"),
        pytest.param(304, id="not_modified"),
    ],
)
@pytest.mark.usefixtures("setup_integration")
async def test_url_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test that a non-OK HTTP status raises and doesn't turn light on."""
    service_data = {
        ColorExtractorServiceArgument.URL: "http://example.com/images/logo.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
    }

    # Don't let the URL not being allowed sway our exception test
    hass.config.allowlist_external_urls.add("http://example.com/images/")

    aioclient_mock.get(
        url=service_data[ColorExtractorServiceArgument.URL], status=status
    )

    # The body of a non-OK response must not be downloaded at all
    with (
        patch(
            "pytest_homeassistant.test_util.aiohttp.AiohttpClientMockResponse.read",
            side_effect=AssertionError("body read for a non-OK response"),
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "http_error"
    assert exc_info.value.translation_placeholders == {
        "url": service_data[ColorExtractorServiceArgument.URL],
        "status": str(status),
    }

    # Light has not been modified due to failure
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF


@patch(
    "builtins.open",
    mock_open(
        read_data=base64.b64decode(load_fixture("color_extractor_file.txt", DOMAIN))
    ),
    create=True,
)
def _get_file_mock(file_path):
    """Convert file to BytesIO for testing due to PIL UnidentifiedImageError."""
    _file = None

    with open(file_path, encoding="utf8") as file_handler:
        _file = io.BytesIO(file_handler.read())

    _file.name = "color_extractor.jpg"
    _file.seek(0)

    return _file


@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_file(hass: HomeAssistant, setup_integration) -> None:
    """Test that the file only service reads a file and translates to light RGB."""
    service_data = {
        ColorExtractorServiceArgument.PATH: "/opt/image.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
        # Standard light service data which we pass
        LightServiceArgument.BRIGHTNESS_PCT: 100,
    }

    # Add our /opt/ path to the allowed list of paths
    hass.config.allowlist_external_dirs.add("/opt/")

    # Verify pre service check
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF

    # Mock the file handler read with our 1x1 base64 encoded fixture image
    with patch(
        "homeassistant.components.color_extractor.services._get_file", _get_file_mock
    ):
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data
        )
        await hass.async_block_till_done()

    state = hass.states.get(LIGHT_ENTITY)

    assert state

    # Ensure we turned it on
    assert state.state == STATE_ON

    # And set the brightness
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 255

    # Ensure the RGB values are correct
    assert _close_enough(
        state.attributes[LightEntityStateAttribute.RGB_COLOR], EXPECTED_FILE_COLOR
    )


@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_file_denied_dir(hass: HomeAssistant, setup_integration) -> None:
    """Test file service raises for images in disallowed dirs."""
    service_data = {
        ColorExtractorServiceArgument.PATH: "/path/to/a/dir/not/allowed/image.png",
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
        # Standard light service data which we pass
        LightServiceArgument.BRIGHTNESS_PCT: 100,
    }

    # Verify pre service check
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "path_not_allowed"
    assert exc_info.value.translation_placeholders == {
        "file_path": "/path/to/a/dir/not/allowed/image.png"
    }

    state = hass.states.get(LIGHT_ENTITY)

    assert state

    # Ensure it's still off due to access error (dir not explicitly allowed)
    assert state.state == STATE_OFF


@pytest.mark.parametrize(
    ("image_attr", "image_reference", "image_type"),
    [
        pytest.param(
            ColorExtractorServiceArgument.PATH,
            "/opt/not_an_image.txt",
            "file path",
            id="file_path",
        ),
        pytest.param(
            ColorExtractorServiceArgument.URL,
            "http://example.com/images/not_an_image.txt",
            "URL",
            id="url",
        ),
    ],
)
@pytest.mark.usefixtures("setup_integration")
@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_turn_on_invalid_image(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    image_attr: str,
    image_reference: str,
    image_type: str,
) -> None:
    """Test that the turn_on service raises a ServiceValidationError when given an invalid image."""
    service_data = {
        image_attr: image_reference,
        TargetKey.ENTITY_ID: LIGHT_ENTITY,
    }

    hass.config.allowlist_external_dirs.add("/opt/")
    hass.config.allowlist_external_urls.add("http://example.com/images/")
    aioclient_mock.get(
        url="http://example.com/images/not_an_image.txt", content=b"not an image"
    )

    with (
        patch(
            "homeassistant.components.color_extractor.services._get_file",
            Mock(return_value=io.BytesIO(b"not an image")),
        ),
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN, ColorExtractorService.TURN_ON, service_data, blocking=True
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "invalid_image"
    assert exc_info.value.translation_placeholders == {
        "image_type": image_type,
        "image_reference": image_reference,
    }

    # The light must stay untouched when the image cannot be read
    state = hass.states.get(LIGHT_ENTITY)
    assert state
    assert state.state == STATE_OFF


@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_get_color_service(hass: HomeAssistant, setup_integration) -> None:
    """Test that the get_color service returns the expected RGB color."""
    service_data = {
        ColorExtractorServiceArgument.PATH: "/opt/image.png",
    }

    # Add our /opt/ path to the allowed list of paths
    hass.config.allowlist_external_dirs.add("/opt/")

    with patch(
        "homeassistant.components.color_extractor.services._get_file", _get_file_mock
    ):
        result = await hass.services.async_call(
            DOMAIN,
            ColorExtractorService.GET_COLOR,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert result is not None
    assert "color" in result
    assert _close_enough(result["color"], EXPECTED_FILE_COLOR)


@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_get_color_service_invalid_image(
    hass: HomeAssistant, setup_integration
) -> None:
    """Test that the get_color service raises a ServiceValidationError when given an invalid image."""
    service_data = {
        ColorExtractorServiceArgument.PATH: "/opt/not_an_image.txt",
    }

    # Add our /opt/ path to the allowed list of paths
    hass.config.allowlist_external_dirs.add("/opt/")

    with (
        patch(
            "homeassistant.components.color_extractor.services._get_file",
            Mock(side_effect=UnidentifiedImageError("Cannot identify image file")),
        ),
        pytest.raises(ServiceValidationError) as exc_info,
    ):
        await hass.services.async_call(
            DOMAIN,
            ColorExtractorService.GET_COLOR,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert exc_info.value.translation_key == "invalid_image"
    assert exc_info.value.translation_placeholders == {
        "image_type": "file path",
        "image_reference": "/opt/not_an_image.txt",
    }


@patch("os.path.isfile", Mock(return_value=True))
@patch("os.access", Mock(return_value=True))
async def test_get_color_service_not_allowed_path(
    hass: HomeAssistant, setup_integration
) -> None:
    """Test that the get_color service raises a ServiceValidationError when given an image from a path that is not allowed."""
    service_data = {
        ColorExtractorServiceArgument.PATH: "/opt/not_an_image.txt",
    }

    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            ColorExtractorService.GET_COLOR,
            service_data,
            blocking=True,
            return_response=True,
        )

    assert exc_info.value.translation_domain == DOMAIN
    assert exc_info.value.translation_key == "path_not_allowed"
    assert exc_info.value.translation_placeholders == {
        "file_path": "/opt/not_an_image.txt",
    }
