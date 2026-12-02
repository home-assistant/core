"""Browse the images in a collection."""

import logging

from homeassistant.components.media_player import BrowseError, BrowseMedia, MediaClass
from homeassistant.components.media_source import async_browse_media
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_MEDIA

_LOGGER = logging.getLogger(__name__)


async def async_collection_images(
    hass: HomeAssistant, entry: ConfigEntry
) -> list[BrowseMedia]:
    """List images in the order of the configured directories and images."""
    media = entry.data[CONF_MEDIA]
    directories = [media] if isinstance(media, dict) else media
    images: list[BrowseMedia] = []
    for directory in directories:
        media_id = directory["media_content_id"]
        media_type = directory.get("media_content_type", "")
        # Media sources cannot browse a single image.
        if media_type.startswith("image/"):
            images.append(
                BrowseMedia(
                    media_class=MediaClass.IMAGE,
                    media_content_id=media_id,
                    media_content_type=media_type,
                    title=media_id,
                    can_play=True,
                    can_expand=False,
                )
            )
            continue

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
        images.extend(children)
    return images
