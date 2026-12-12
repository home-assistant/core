"""Support for image which integrates with other components."""

import asyncio
from dataclasses import dataclass
from datetime import datetime
import logging
import pathlib
from typing import Any, Self, override

import probatio

from homeassistant.components.image import (
    DOMAIN as IMAGE_DOMAIN,
    ENTITY_ID_FORMAT,
    Image,
    ImageContentTypeError,
    ImageEntity,
    ImageEntityStateAttribute,
    valid_image_content_type,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_URL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.util import dt as dt_util
from homeassistant.util.file import WriteError, write_utf8_file
from homeassistant.util.json import json_loads_object

from . import validators as tcv
from .const import CONF_PICTURE, DEFAULT_NAMES
from .coordinator import TriggerUpdateCoordinator
from .entity import AbstractTemplateEntity
from .helpers import async_setup_template_entry, async_setup_template_platform
from .image_cache import image_cache_dir
from .schemas import (
    TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA,
    make_template_entity_common_schema,
)
from .template_entity import TemplateEntity
from .trigger_entity import TriggerEntity

_LOGGER = logging.getLogger(__name__)

DEFAULT_NAME = DEFAULT_NAMES[Platform.IMAGE]

GET_IMAGE_TIMEOUT = 10

_BLOCKED_ATTRIBUTES = tcv.BlockedTemplateAttributes(
    attributes=ImageEntityStateAttribute
)

IMAGE_YAML_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): cv.template,
        probatio.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
).extend(
    make_template_entity_common_schema(
        IMAGE_DOMAIN, DEFAULT_NAME, _BLOCKED_ATTRIBUTES
    ).schema
)


IMAGE_CONFIG_ENTRY_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): cv.template,
        probatio.Optional(CONF_VERIFY_SSL, default=True): bool,
    }
).extend(TEMPLATE_ENTITY_COMMON_CONFIG_ENTRY_SCHEMA.schema)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the template image."""
    await async_setup_template_platform(
        hass,
        IMAGE_DOMAIN,
        config,
        StateImageEntity,
        TriggerImageEntity,
        async_add_entities,
        discovery_info,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Initialize config entry."""
    await async_setup_template_entry(
        hass,
        config_entry,
        async_add_entities,
        StateImageEntity,
        IMAGE_CONFIG_ENTRY_SCHEMA,
    )


@dataclass(kw_only=True)
class ImageExtraStoredData(ExtraStoredData):
    """Holds extra stored data for template image entities.

    The URL is not stored, it can contain credentials and restore state is
    included in backups.
    """

    image_last_updated: datetime | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the image data."""
        image_last_updated: datetime | dict[str, str] | None = self.image_last_updated
        if isinstance(image_last_updated, datetime):
            image_last_updated = {
                "__type": str(type(image_last_updated)),
                "isoformat": image_last_updated.isoformat(),
            }

        return {"image_last_updated": image_last_updated}

    @classmethod
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize a stored image state from a dict."""
        try:
            stored_last_updated = restored["image_last_updated"]
        except KeyError:
            return None

        image_last_updated: datetime | None = None
        if stored_last_updated is not None:
            if (
                not isinstance(stored_last_updated, dict)
                or stored_last_updated.get("__type") != str(datetime)
                or not isinstance(
                    isoformat := stored_last_updated.get("isoformat"), str
                )
            ):
                return None
            try:
                image_last_updated = dt_util.parse_datetime(isoformat)
            except ValueError:
                return None
            if image_last_updated is None:
                return None

        return cls(image_last_updated=image_last_updated)


@dataclass(frozen=True, slots=True)
class CachedImage:
    """The state of a template image saved in its cache file."""

    last_updated: datetime
    url: str | None
    image: Image | None


def _parse_cache_file(data: bytes) -> CachedImage | None:
    """Return the state saved in a cache file."""
    header, _, content = data.partition(b"\n")
    try:
        metadata = json_loads_object(header)
        content_type = metadata["content_type"]
        stored_last_updated = metadata["image_last_updated"]
        image_url = metadata["image_url"]
    except ValueError, KeyError:
        return None

    if not isinstance(stored_last_updated, str) or (
        image_url is not None and not isinstance(image_url, str)
    ):
        return None
    try:
        last_updated = dt_util.parse_datetime(stored_last_updated)
    except ValueError:
        return None
    if last_updated is None:
        return None

    if not content:
        # The image wasn't fetched before the save, it's fetched from the URL.
        if content_type is not None or image_url is None:
            return None
        return CachedImage(last_updated=last_updated, url=image_url, image=None)

    if not isinstance(content_type, str):
        return None
    try:
        content_type = valid_image_content_type(content_type)
    except ImageContentTypeError:
        return None
    return CachedImage(
        last_updated=last_updated,
        url=image_url,
        image=Image(content_type=content_type, content=content),
    )


def _read_cache_file(image_path: pathlib.Path) -> bytes:
    """Read a cache file."""
    return image_path.read_bytes()


def _write_cache_file(image_path: pathlib.Path, payload: bytes) -> None:
    """Write a cache file only Home Assistant can read, the URL can hold credentials."""
    image_path.parent.mkdir(parents=True, exist_ok=True)
    write_utf8_file(str(image_path), payload, private=True, mode="wb")


class AbstractTemplateImage(AbstractTemplateEntity, ImageEntity, RestoreEntity):
    """Representation of a template image features."""

    _entity_id_format = ENTITY_ID_FORMAT
    _attr_image_url: str | None = None
    _blocked_attributes = _BLOCKED_ATTRIBUTES
    _restore_state_extra_data = ImageExtraStoredData
    _restore_state_properties = ("_attr_image_last_updated",)

    # The super init is not called because TemplateEntity
    # and TriggerEntity will call
    # AbstractTemplateEntity.__init__. This ensures that
    # the __init__ on AbstractTemplateEntity is not
    # called twice.
    def __init__(self, hass: HomeAssistant, config: dict[str, Any]) -> None:  # pylint: disable=super-init-not-called
        """Initialize the features."""
        ImageEntity.__init__(self, hass, config[CONF_VERIFY_SSL])
        self._has_picture_template = CONF_PICTURE in config
        # Removal and shutdown can both save the cache, the last state must win.
        self._cache_lock = asyncio.Lock()
        self._cache_deleted = False
        # What the cache file holds, an unchanged state isn't written again.
        self._cache_saved: tuple[str | None, datetime, Image | None] | None = None
        # Counts URL renders, including None, timestamps can repeat.
        self._url_generation = 0
        # Only applied once the cache file it belongs to is read.
        self._restored_last_updated: datetime | None = None
        self._unsub_stop: CALLBACK_TYPE | None = None

        self.setup_template(CONF_URL, "_url", None, self._update_url)

    def _update_url(self, result: Any) -> None:
        self._url_generation += 1
        if result is None:
            self._attr_image_url = None
            return

        self._attr_image_last_updated = dt_util.utcnow()
        self._cached_image = None
        self._attr_image_url = result

    @override
    async def async_image(self) -> bytes | None:
        """Return bytes of image."""
        # The image proxy reads the content type right after this returns.
        if self._cached_image:
            self._attr_content_type = self._cached_image.content_type
            return self._cached_image.content
        if not (url := self._attr_image_url):
            return None
        generation = self._url_generation
        if (image := await self._async_load_image_from_url(url)) is None:
            return None
        # A download for a previous URL must not replace the current image.
        if self._url_generation == generation:
            self._cached_image = image
        self._attr_content_type = image.content_type
        return image.content

    @property
    @override
    def extra_restore_state_data(self) -> ImageExtraStoredData:
        """Return image specific state data to be restored."""
        return ImageExtraStoredData(image_last_updated=self._attr_image_last_updated)

    @override
    def restore_extra_data(self, extra_data: ImageExtraStoredData) -> None:
        """Hold the restored timestamp until its cache file is read."""
        self._restored_last_updated = extra_data.image_last_updated

    @override
    async def async_restore_last_state(self) -> None:
        """Restore the last state together with its cached image."""
        await super().async_restore_last_state()
        if (last_updated := self._restored_last_updated) is None:
            return
        self._restored_last_updated = None
        generation = self._url_generation
        # A render during the read, even of None, must not be overwritten.
        if (
            cached := await self._async_read_cache(last_updated)
        ) is None or self._url_generation != generation:
            return
        self._attr_image_last_updated = last_updated
        self._attr_image_url = cached.url
        if (image := cached.image) is not None:
            self._cached_image = image
            self._attr_content_type = image.content_type

    @override
    async def async_added_to_hass(self) -> None:
        """Save the image at shutdown."""
        await super().async_added_to_hass()
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_dump_cache_at_stop
        )

    async def _async_dump_cache_at_stop(self, _: Event) -> None:
        # A once listener removes itself, removing it again logs an error.
        self._unsub_stop = None
        await self._async_dump_cache_locked()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Save the image when the entity is removed."""
        await super().async_will_remove_from_hass()
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        await self._async_dump_cache_locked()

    def _cache_path(self) -> pathlib.Path:
        # Restore state follows the registry ID across entity_id changes.
        key = self.registry_entry.id if self.registry_entry else self.entity_id
        return image_cache_dir(self.hass) / f"{key}.bin"

    def _legacy_cache_path(self) -> pathlib.Path | None:
        """Return the path used before the entity had a unique_id."""
        if self.registry_entry is None:
            return None
        return image_cache_dir(self.hass) / f"{self.entity_id}.bin"

    async def _async_dump_cache_locked(self) -> None:
        async with self._cache_lock:
            await self._async_dump_cache()

    @override
    async def async_removed_from_registry(self) -> None:
        """Delete the cached image of a deleted entity."""
        await super().async_removed_from_registry()
        async with self._cache_lock:
            # The removal that follows would otherwise save it under the entity_id.
            self._cache_deleted = True
            await self._async_remove_cache_file(self._cache_path())
            if legacy_path := self._legacy_cache_path():
                await self._async_remove_cache_file(legacy_path)

    async def _async_remove_cache_file(self, image_path: pathlib.Path) -> None:
        try:
            await self.hass.async_add_executor_job(image_path.unlink)
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOGGER.warning(
                "%s: Unable to remove image cache %s: %s",
                self.entity_id,
                image_path,
                err,
            )

    async def _async_dump_cache(self) -> None:
        if self._cache_deleted:
            return

        image_path = self._cache_path()
        url = self._attr_image_url
        image = self._cached_image
        if (last_updated := self._attr_image_last_updated) is None or (
            url is None and image is None
        ):
            await self._async_remove_cache_file(image_path)
            self._cache_saved = None
            return

        if (state := (url, last_updated, image)) == self._cache_saved:
            return

        # A single-line JSON header ties the bytes to the state they belong to.
        # Built before awaiting so a concurrent update can't mix metadata and content.
        payload = (
            json_bytes(
                {
                    "image_url": url,
                    "image_last_updated": last_updated.isoformat(),
                    "content_type": image.content_type if image else None,
                }
            )
            + b"\n"
            + (image.content if image else b"")
        )
        try:
            await self.hass.async_add_executor_job(
                _write_cache_file, image_path, payload
            )
        except (OSError, WriteError) as err:
            _LOGGER.warning(
                "%s: Unable to save image cache %s: %s", self.entity_id, image_path, err
            )
            return
        self._cache_saved = state

    async def _async_read_cache(self, last_updated: datetime) -> CachedImage | None:
        cache_path = self._cache_path()
        paths = [cache_path]
        if legacy_path := self._legacy_cache_path():
            # Restore state moves to the registry ID when a unique_id is added.
            paths.append(legacy_path)
        for image_path in paths:
            try:
                data = await self.hass.async_add_executor_job(
                    _read_cache_file, image_path
                )
            except FileNotFoundError:
                continue
            except OSError as err:
                _LOGGER.warning(
                    "%s: Unable to read image cache %s: %s",
                    self.entity_id,
                    image_path,
                    err,
                )
                return None
            if (
                cached := _parse_cache_file(data)
            ) is None or cached.last_updated != last_updated:
                return None
            if image_path != cache_path:
                # Migrate it, so removing the entity also removes the file.
                try:
                    await self.hass.async_add_executor_job(
                        image_path.replace, cache_path
                    )
                except OSError as err:
                    _LOGGER.debug(
                        "%s: Unable to migrate image cache %s: %s",
                        self.entity_id,
                        image_path,
                        err,
                    )
                    return cached
            self._cache_saved = (cached.url, cached.last_updated, cached.image)
            return cached
        return None


class StateImageEntity(TemplateEntity, AbstractTemplateImage):
    """Representation of a template image."""

    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        unique_id: str | None,
    ) -> None:
        """Initialize the image."""
        TemplateEntity.__init__(self, hass, config, unique_id)
        AbstractTemplateImage.__init__(self, hass, config)

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return entity picture."""
        if self._has_picture_template:
            return TemplateEntity.entity_picture.__get__(self)
        # mypy doesn't know about fget: https://github.com/python/mypy/issues/6185
        return ImageEntity.entity_picture.fget(self)  # type: ignore[attr-defined]


class TriggerImageEntity(TriggerEntity, AbstractTemplateImage):
    """Image entity based on trigger data."""

    domain = IMAGE_DOMAIN

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: TriggerUpdateCoordinator,
        config: dict,
    ) -> None:
        """Initialize the entity."""
        TriggerEntity.__init__(self, hass, coordinator, config)
        AbstractTemplateImage.__init__(self, hass, config)

    @property
    @override
    def entity_picture(self) -> str | None:
        """Return entity picture."""
        if self._has_picture_template:
            return TriggerEntity.entity_picture.__get__(self)
        # mypy doesn't know about fget: https://github.com/python/mypy/issues/6185
        return ImageEntity.entity_picture.fget(self)  # type: ignore[attr-defined]
