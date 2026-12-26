"""Support for Image Collection images."""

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
    BrowseMedia,
    async_process_play_media_url,
)
from homeassistant.components.media_source import (
    async_get_media_image,
    async_resolve_media,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.os_error import os_read_error
from homeassistant.helpers.restore_state import RestoredExtraData, RestoreEntity
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.typing import Undefined
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .media import async_collection_images

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Image Collection image entities."""
    async_add_entities([CollectionImageImageEntity(hass, entry)])


class CollectionImageImageEntity(ImageEntity, RestoreEntity):
    """Implement the image entity for Image Collection."""

    path: Path | None
    _current_image_id: str | None = None
    _image_content: bytes | None = None
    # The same image can come from more than one configured media item, so
    # navigation also tracks the index of the media item it comes from. After
    # select_image, the source is unknown.
    _current_source: int | None = None

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the entity."""
        super().__init__(hass)
        self.path = None
        self._attr_unique_id = entry.entry_id
        self._attr_name = entry.title
        self._entry = entry

    def set_unavailable(self) -> None:
        """Set the entity to unavailable state."""
        self._attr_available = False
        self.path = None
        self._image_content = None
        self._attr_image_url = Undefined
        self._cached_image = None
        self.async_write_ha_state()
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="no_images",
            translation_placeholders={"entity": self.entity_id},
        )

    async def get_valid_images(self) -> list[tuple[int, BrowseMedia]]:
        """Get all images with the index of the configured media item they come from."""

        return await async_collection_images(self.hass, self._entry)

    async def get_random_image(self) -> None:
        """Update the image entity with a random image from the source media."""

        await self._select_random_image(await self.get_valid_images())

    async def _select_random_image(
        self, filtered: list[tuple[int, BrowseMedia]]
    ) -> None:
        if not filtered:
            self.set_unavailable()

        # Don't allow random shuffle to return the same image we are currently viewing.
        if self._current_image_id:
            filtered_new = [
                (source, item)
                for source, item in filtered
                if item.media_content_id != self._current_image_id
            ]
            if filtered_new:
                filtered = filtered_new

        source, child = random.choice(filtered)
        self._attr_available = True
        await self.update_image(child.media_content_id, source)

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
        # the list.
        await self.update_image(image["media_content_id"], None)

    async def _get_image_at_position(self, position: Literal[0, -1]) -> None:
        """Get the first or last image."""

        filtered = await self.get_valid_images()
        if not filtered:
            self.set_unavailable()

        source, child = filtered[position]
        self._attr_available = True
        await self.update_image(child.media_content_id, source)

    async def _get_next_sequential_image(
        self, reverse: bool = False, wrap: bool = False
    ) -> None:
        """Get the next or previous image."""

        filtered = await self.get_valid_images()
        if not filtered:
            self.set_unavailable()

        current_index = next(
            (
                i
                for i, (source, item) in enumerate(filtered)
                if item.media_content_id == self._current_image_id
                and self._current_source in (None, source)
            ),
            None,
        )
        if current_index is None:
            new_index = -1 if reverse else 0
        else:
            new_index = current_index + (-1 if reverse else 1)
            if new_index < 0:
                new_index = -1 if wrap else 0
            elif new_index >= len(filtered):
                new_index = 0 if wrap else (len(filtered) - 1)

        source, child = filtered[new_index]
        self._attr_available = True
        await self.update_image(child.media_content_id, source)

    def _clear_image(self) -> None:
        """Clear the displayed image."""
        self._attr_image_last_updated = None
        self.path = None
        self._image_content = None
        self._attr_image_url = Undefined
        self._attr_content_type = DEFAULT_CONTENT_TYPE
        self.async_write_ha_state()

    async def update_image(
        self, image_id: str, source: int | None, *, restoring: bool = False
    ) -> None:
        """Update the entity from the image_id of the configured media at source."""

        self._cached_image = None
        try:
            # Camera and image entities resolve to a stream, so get a single
            # image from them instead.
            media_image = await async_get_media_image(self.hass, image_id)
            if media_image is None:
                resolved = await async_resolve_media(
                    self.hass, image_id, self.entity_id
                )
                # Local media URLs resolve even if the file has been deleted.
                if restoring and resolved.path is not None:
                    await self.hass.async_add_executor_job(resolved.path.stat)
        except (HomeAssistantError, OSError) as err:
            # Store the source together with the ID after the await, so
            # overlapping actions cannot mix up the two.
            self._current_image_id = image_id
            self._current_source = source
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
        self._current_source = source

        if media_image is not None:
            self.path = None
            self._image_content = media_image.content
            self._attr_image_url = Undefined
            self._attr_content_type = media_image.mime_type
            self._attr_image_last_updated = dt_util.utcnow()
            self.async_write_ha_state()
            return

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

        self._image_content = None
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

    @property
    @override
    def extra_restore_state_data(self) -> RestoredExtraData:
        """Keep the source index to distinguish duplicate images."""
        return RestoredExtraData({"source": self._current_source})

    async def _restore_image(self, images: list[tuple[int, BrowseMedia]]) -> bool:
        """Restore the selection if it is still available."""
        if (state := await self.async_get_last_state()) is None or not (
            image_id := state.attributes.get("current_media_id")
        ):
            return False

        extra = await self.async_get_last_extra_data()
        # An explicit select_image can be outside the collection.
        source = extra.as_dict()["source"] if extra else Undefined
        if source is not None:
            sources = [i for i, item in images if item.media_content_id == image_id]
            if not sources:
                return False
            if source not in sources:
                source = sources[0]

        try:
            await self.update_image(image_id, source, restoring=True)
        except HomeAssistantError:
            if not any(item.media_content_id != image_id for _, item in images):
                raise
            return False
        return True

    @override
    async def async_added_to_hass(self) -> None:
        """Load the initial image once media sources are ready."""
        await super().async_added_to_hass()

        async def load_initial_image(_hass: HomeAssistant) -> None:
            try:
                images = await self.get_valid_images()
                if not await self._restore_image(images):
                    await self._select_random_image(images)
            except HomeAssistantError:
                _LOGGER.exception("Unable to get an initial image")

        self.async_on_remove(async_at_started(self.hass, load_initial_image))

    @override
    def image(self) -> bytes | None:
        """Return bytes of image."""
        if self._image_content is not None:
            return self._image_content
        if self.path:
            try:
                return self.path.read_bytes()
            except OSError as err:
                raise os_read_error(err, str(self.path)) from err

        return None
