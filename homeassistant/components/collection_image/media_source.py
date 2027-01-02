"""Expose image collections in the media browser."""

from typing import override

from homeassistant.components.image import DOMAIN as IMAGE_DOMAIN
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .media import async_collection_images


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Set up the Collections media source."""
    return CollectionMediaSource(DOMAIN)


def _collection_folder(hass: HomeAssistant, entry: ConfigEntry) -> BrowseMediaSource:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(IMAGE_DOMAIN, DOMAIN, entry.entry_id)
    entity = registry.async_get(entity_id) if entity_id else None
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=entry.entry_id,
        media_class=MediaClass.DIRECTORY,
        media_content_type="",
        title=entity.name if entity and entity.name else entry.title,
        can_expand=True,
        can_play=False,
        children_media_class=MediaClass.IMAGE,
    )


class CollectionMediaSource(MediaSource):
    """Provide folders for configured image collections."""

    name = "Collections"

    @override
    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse collections or the images in a collection."""
        entries = item.hass.config_entries.async_loaded_entries(DOMAIN)
        if not item.identifier:
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=None,
                media_class=MediaClass.APP,
                media_content_type="",
                title=self.name,
                can_expand=True,
                can_play=False,
                children_media_class=MediaClass.DIRECTORY,
                children=[_collection_folder(item.hass, entry) for entry in entries],
            )

        for entry in entries:
            if entry.entry_id == item.identifier:
                folder = _collection_folder(item.hass, entry)
                folder.children = [
                    child
                    for _, child in await async_collection_images(item.hass, entry)
                ]
                return folder
        raise BrowseError(
            translation_domain=DOMAIN, translation_key="collection_not_found"
        )

    @override
    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Only the images inside a collection are playable."""
        raise Unresolvable(
            translation_domain=DOMAIN, translation_key="collection_not_playable"
        )
