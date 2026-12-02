"""Support for Collection Image image."""

import logging
from pathlib import Path
import random
from typing import Any, Literal, override

from homeassistant.components.image import (
    DEFAULT_CONTENT_TYPE,
    ImageContentTypeError,
    ImageEntity,
    valid_image_content_type,
)
from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    async_process_play_media_url,
)
from homeassistant.components.media_source import (
    Unresolvable,
    async_browse_media,
    async_resolve_media,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.os_error import os_read_error
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import Undefined
from homeassistant.util import dt as dt_util

from .const import CONF_MEDIA, DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Collection Image image entities."""
    media = entry.data[CONF_MEDIA]
    if isinstance(media, dict):
        content_ids = [media["media_content_id"]]
    else:
        content_ids = [item["media_content_id"] for item in media]
    async_add_entities(
        [
            CollectionImageImageEntity(
                name=entry.title,
                media_content_ids=content_ids,
                unique_id=entry.entry_id,
                hass=hass,
            )
        ]
    )


class CollectionImageImageEntity(ImageEntity):
    """Implement the image entity for Collection Image."""

    path: Path | None
    _current_image_id: str | None = None
    # The same image can be in the list more than once, so navigation tracks
    # the position. After select_image, the position is unknown, and next and
    # previous look up the image ID.
    _current_index: int | None = None

    def __init__(
        self,
        name: str,
        media_content_ids: list[str],
        unique_id: str,
        hass: HomeAssistant,
    ) -> None:
        """Initialize the entity."""
        super().__init__(hass)
        self.path = None
        self._attr_unique_id = unique_id
        self._attr_name = name
        self.media_content_ids = media_content_ids

    def set_unavailable(self) -> None:
        """Set the entity to unavailable state."""
        self._attr_available = False
        self.path = None
        self._attr_image_url = Undefined
        self._cached_image = None
        self.async_write_ha_state()
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="no_images",
            translation_placeholders={"entity": self.entity_id},
        )

    async def get_valid_images(self) -> list[BrowseMedia]:
        """Given the configured media directory for the entity, get a list of all child images."""

        images: list[BrowseMedia] = []

        for media_content_id in self.media_content_ids:
            try:
                media = await async_browse_media(self.hass, media_content_id)
            except BrowseError as err:
                _LOGGER.warning("%s: %s", self.entity_id, str(err))
                continue

            directory_images = [
                item
                for item in (media.children or [])
                if item.media_class == MediaClass.IMAGE
            ]
            if directory_images:
                images.extend(directory_images)
            else:
                _LOGGER.warning(
                    "%s: No valid images in %s",
                    self.entity_id,
                    media_content_id,
                )

        return images

    async def get_random_image(self) -> None:
        """Update the image entity with a random image from the source media."""

        images = await self.get_valid_images()
        if not images:
            self.set_unavailable()

        # Don't allow random shuffle to return the same image we are currently viewing.
        filtered = images
        if self._current_image_id:
            filtered_new = [
                item
                for item in images
                if item.media_content_id != self._current_image_id
            ]
            if filtered_new:
                filtered = filtered_new

        child = random.choice(filtered)
        self._attr_available = True
        await self.update_image(child.media_content_id, images.index(child))

    async def get_first_image(self) -> None:
        """Get the first image."""
        await self._get_image_at_position(0)

    async def get_last_image(self) -> None:
        """Get the last image."""
        await self._get_image_at_position(-1)

    async def get_next_image(self, wrap: bool = False) -> None:
        """Get the next image."""
        await self._get_next_sequential_image(False, wrap)

    async def get_previous_image(self, wrap: bool = False) -> None:
        """Get the previous image."""
        await self._get_next_sequential_image(True, wrap)

    async def select_image(self, image: dict[str, Any]) -> None:
        """Select a specific image."""
        # The selected image overrides the list, so it does not have to be in
        # the list. Next and previous find its position.
        await self.update_image(image["media_content_id"], None)

    async def _get_image_at_position(self, position: Literal[0, -1]) -> None:
        """Get the first or last image."""

        filtered = await self.get_valid_images()
        if not filtered:
            self.set_unavailable()

        index = position % len(filtered)
        self._attr_available = True
        await self.update_image(filtered[index].media_content_id, index)

    async def _get_next_sequential_image(
        self, reverse: bool = False, wrap: bool = False
    ) -> None:
        """Get the next or previous image."""

        filtered = await self.get_valid_images()
        if not filtered:
            self.set_unavailable()

        last_index = len(filtered) - 1
        current_index = self._current_index
        if current_index is None:
            current_index = next(
                (
                    i
                    for i, item in enumerate(filtered)
                    if item.media_content_id == self._current_image_id
                ),
                None,
            )
        if current_index is None:
            new_index = last_index if reverse else 0
        else:
            new_index = current_index + (-1 if reverse else 1)
            if new_index < 0:
                new_index = last_index if wrap else 0
            elif new_index > last_index:
                # The list can shrink when a directory changes, so previous
                # can also step to a position past the end.
                new_index = 0 if wrap and not reverse else last_index

        self._attr_available = True
        await self.update_image(filtered[new_index].media_content_id, new_index)

    def _clear_image(self) -> None:
        """Clear the displayed image."""
        self._attr_image_last_updated = None
        self.path = None
        self._attr_image_url = Undefined
        self._attr_content_type = DEFAULT_CONTENT_TYPE
        self.async_write_ha_state()

    async def update_image(self, image_id: str, index: int | None) -> None:
        """Update the entity from the image_id at index in the image list."""

        self._cached_image = None
        try:
            resolved = await async_resolve_media(self.hass, image_id, self.entity_id)
        except Unresolvable as err:
            # Store the position together with the ID after the await, so
            # overlapping actions cannot mix up the two.
            self._current_image_id = image_id
            self._current_index = index
            self._clear_image()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unresolvable",
                translation_placeholders={
                    "entity": self.entity_id,
                    "id": image_id,
                },
            ) from err
        self._current_image_id = image_id
        self._current_index = index

        try:
            valid_image_content_type(resolved.mime_type)
        except ImageContentTypeError as err:
            self._clear_image()
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_media_type",
                translation_placeholders={
                    "entity": self.entity_id,
                    "id": image_id,
                    "mime_type": resolved.mime_type,
                },
            ) from err

        if resolved.url:
            self.path = None
            self._attr_image_url = async_process_play_media_url(self.hass, resolved.url)
        else:
            self.path = resolved.path
            self._attr_image_url = Undefined

        self._attr_content_type = resolved.mime_type
        self._attr_image_last_updated = dt_util.utcnow()
        self.async_write_ha_state()

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        return {"current_media_id": self._current_image_id}

    @override
    async def async_added_to_hass(self) -> None:
        """Initialize the first image after entity has been created."""

        async def get_random_image_on_start(_hass: HomeAssistant) -> None:
            try:
                await self.get_random_image()
            except HomeAssistantError:
                _LOGGER.exception(
                    "Unable to get an initial image",
                )

        self.async_on_remove(async_at_started(self.hass, get_random_image_on_start))

    @override
    def image(self) -> bytes | None:
        """Return bytes of image."""
        if self.path:
            try:
                return self.path.read_bytes()
            except OSError as err:
                raise os_read_error(err, str(self.path)) from err

        return None
