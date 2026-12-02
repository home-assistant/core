"""Browse the images in a collection."""

import logging
from typing import Any

from homeassistant.components.media_player import BrowseError, BrowseMedia, MediaClass
from homeassistant.components.media_source import async_browse_media
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_MEDIA

_LOGGER = logging.getLogger(__name__)


def get_media_selection(entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return the media selection, including for entries awaiting migration."""
    media: list[dict[str, Any]] | dict[str, Any]
    if CONF_MEDIA in entry.options:
        media = entry.options[CONF_MEDIA]
    else:
        media = entry.data[CONF_MEDIA]
    return [media] if isinstance(media, dict) else media


async def async_collection_images(
    hass: HomeAssistant, entry: ConfigEntry
) -> list[tuple[int, BrowseMedia]]:
    """List images with the index of the configured directory they come from."""
    directories = entry.options[CONF_MEDIA]
    images: list[tuple[int, BrowseMedia]] = []
    for source, directory in enumerate(directories):
        media_id = directory["media_content_id"]
        try:
            folder = await async_browse_media(hass, media_id)
        except BrowseError as err:
            _LOGGER.warning("%s: %s", entry.title, err)
            continue

        children = [
            child
            for child in folder.children or ()
            if child.media_class == MediaClass.IMAGE
        ]
        if not children:
            _LOGGER.warning("%s: No valid images in %s", entry.title, media_id)
        images.extend((source, child) for child in children)
    return images
