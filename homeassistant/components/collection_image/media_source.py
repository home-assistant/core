"""Expose image collections in the media browser."""

from typing import override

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

from .const import DOMAIN
from .media import async_collection_images


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Set up the Collections media source."""
    return CollectionMediaSource(DOMAIN)


def _collection_folder(entry: ConfigEntry) -> BrowseMediaSource:
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=entry.entry_id,
        media_class=MediaClass.DIRECTORY,
        media_content_type="",
        title=entry.title,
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
                children=[_collection_folder(entry) for entry in entries],
            )

        for entry in entries:
            if entry.entry_id == item.identifier:
                folder = _collection_folder(entry)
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
