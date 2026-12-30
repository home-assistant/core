"""Module for color_extractor (RGB extraction from images) component."""

import asyncio
from enum import StrEnum
from http import HTTPStatus
import io
import logging
from typing import Any

import aiohttp
from colorthief import ColorThief
from PIL import UnidentifiedImageError
import probatio

from homeassistant.components.light import (
    DOMAIN as LIGHT_DOMAIN,
    LIGHT_TURN_ON_SCHEMA,
    LightService,
    LightServiceArgument,
)
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import aiohttp_client, config_validation as cv

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class ColorExtractorService(StrEnum):
    """Store keys for Color extractor services."""

    TURN_ON = "turn_on"
    GET_COLOR = "get_color"


class ColorExtractorServiceArgument(StrEnum):
    """Store keys for Color extractor service arguments."""

    URL = "color_extract_url"
    PATH = "color_extract_path"


# Extend the existing light.turn_on service schema
TURN_ON_SERVICE_SCHEMA = probatio.All(
    probatio.AtLeastOne(
        ColorExtractorServiceArgument.URL, ColorExtractorServiceArgument.PATH
    ),
    cv.make_entity_service_schema(
        {
            **LIGHT_TURN_ON_SCHEMA,
            probatio.Exclusive(
                ColorExtractorServiceArgument.PATH, "color_extractor"
            ): cv.isfile,
            probatio.Exclusive(
                ColorExtractorServiceArgument.URL, "color_extractor"
            ): cv.url,
        }
    ),
)

GET_COLOR_SERVICE_SCHEMA = probatio.All(
    probatio.AtLeastOne(
        ColorExtractorServiceArgument.URL, ColorExtractorServiceArgument.PATH
    ),
    {
        probatio.Exclusive(
            ColorExtractorServiceArgument.PATH, "color_extractor"
        ): cv.isfile,
        probatio.Exclusive(
            ColorExtractorServiceArgument.URL, "color_extractor"
        ): cv.url,
    },
)


def _get_file(file_path: str) -> str:
    """Get a PIL acceptable input file reference.

    Allows us to mock patch during testing to make BytesIO stream.
    """
    return file_path


def _get_color(file_handler: io.BytesIO | str) -> tuple[int, int, int]:
    """Given an image file, extract the predominant color from it."""
    color_thief = ColorThief(file_handler)

    # get_color returns a SINGLE RGB value for the given image
    color = color_thief.get_color(quality=1)

    _LOGGER.debug("Extracted RGB color %s from image", color)

    return color


async def _async_extract_color_from_url(
    hass: HomeAssistant, url: str
) -> tuple[int, int, int]:
    """Handle call for URL based image."""
    # Moves to the URL download helper
    # pylint: disable-next=home-assistant-allowlist-direct-check
    if not hass.config.is_allowed_external_url(url):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="url_not_allowed",
            translation_placeholders={"url": url},
        )

    _LOGGER.debug("Getting predominant RGB from image URL '%s'", url)

    # Download the image into a buffer for ColorThief to check against
    try:
        session = aiohttp_client.async_get_clientsession(hass)

        async with asyncio.timeout(10), session.get(url) as response:
            if response.status != HTTPStatus.OK:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="http_error",
                    translation_placeholders={
                        "url": url,
                        "status": str(response.status),
                    },
                )
            content = await response.read()

    except TimeoutError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="timeout",
            translation_placeholders={"url": url},
        ) from err
    except aiohttp.ClientError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="fetch_failed",
            translation_placeholders={"url": url, "error": str(err)},
        ) from err

    with io.BytesIO(content) as _file:
        _file.name = "color_extractor.jpg"
        _file.seek(0)

        return _get_color(_file)


def _extract_color_from_path(
    hass: HomeAssistant, file_path: str
) -> tuple[int, int, int]:
    """Handle call for local file based image."""
    if not hass.config.is_allowed_path(file_path):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="path_not_allowed",
            translation_placeholders={"file_path": file_path},
        )

    _LOGGER.debug("Getting predominant RGB from file path '%s'", file_path)

    _file = _get_file(file_path)
    return _get_color(_file)


async def async_handle_service(service_call: ServiceCall) -> None:
    """Decide which color_extractor method to call based on service."""
    service_data = dict(service_call.data)

    try:
        if ColorExtractorServiceArgument.URL in service_data:
            image_type = "URL"
            image_reference = service_data.pop(ColorExtractorServiceArgument.URL)
            color = await _async_extract_color_from_url(
                service_call.hass, image_reference
            )

        elif ColorExtractorServiceArgument.PATH in service_data:
            image_type = "file path"
            image_reference = service_data.pop(ColorExtractorServiceArgument.PATH)
            color = await service_call.hass.async_add_executor_job(
                _extract_color_from_path, service_call.hass, image_reference
            )

    except UnidentifiedImageError as ex:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_image",
            translation_placeholders={
                "image_type": image_type,
                "image_reference": image_reference,
            },
        ) from ex

    service_data[LightServiceArgument.RGB_COLOR] = color

    await service_call.hass.services.async_call(
        LIGHT_DOMAIN, LightService.TURN_ON, service_data, blocking=True
    )


async def async_handle_get_color(
    service_call: ServiceCall,
) -> dict[str, Any]:
    """Handle get_color service call."""
    service_data = dict(service_call.data)

    try:
        if ColorExtractorServiceArgument.URL in service_data:
            image_type = "URL"
            image_reference = service_data.pop(ColorExtractorServiceArgument.URL)
            color = await _async_extract_color_from_url(
                service_call.hass, image_reference
            )

        elif ColorExtractorServiceArgument.PATH in service_data:
            image_type = "file path"
            image_reference = service_data.pop(ColorExtractorServiceArgument.PATH)
            color = await service_call.hass.async_add_executor_job(
                _extract_color_from_path, service_call.hass, image_reference
            )

    except UnidentifiedImageError as ex:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_image",
            translation_placeholders={
                "image_type": image_type,
                "image_reference": image_reference,
            },
        ) from ex

    return {"color": color}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the services."""

    hass.services.async_register(
        DOMAIN,
        ColorExtractorService.TURN_ON,
        async_handle_service,
        schema=TURN_ON_SERVICE_SCHEMA,
    )

    hass.services.async_register(
        DOMAIN,
        ColorExtractorService.GET_COLOR,
        async_handle_get_color,
        schema=GET_COLOR_SERVICE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
