"""Discord platform for notify component."""

from io import BytesIO
import logging
import mimetypes
import os.path
import re
from typing import Any, cast, override

import aiohttp
import nextcord
from nextcord.abc import Messageable
from yarl import URL

from homeassistant.components.notify import (
    BaseNotificationService,
    NotifyEntity,
    NotifyEntityDescription,
    NotifyServiceArgument,
)
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_API_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.url_download import (
    DownloadError,
    DownloadOptions,
    async_download_url,
)

from . import DiscordConfigEntry
from .const import CONF_ENTRY, CONF_TARGET_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)

ATTR_EMBED = "embed"
ATTR_EMBED_AUTHOR = "author"
ATTR_EMBED_COLOR = "color"
ATTR_EMBED_DESCRIPTION = "description"
ATTR_EMBED_FIELDS = "fields"
ATTR_EMBED_FOOTER = "footer"
ATTR_EMBED_TITLE = "title"
ATTR_EMBED_THUMBNAIL = "thumbnail"
ATTR_EMBED_IMAGE = "image"
ATTR_EMBED_URL = "url"
ATTR_IMAGES = "images"
ATTR_URLS = "urls"
ATTR_VERIFY_SSL = "verify_ssl"

MAX_ALLOWED_DOWNLOAD_SIZE_BYTES = 8000000
# Used when neither Content-Disposition nor the URL path gives a file name
DEFAULT_FILENAME = "attachment"
# The end of the deprecation period for redirect targets that aren't allowlisted
URL_ALLOWLIST_BREAKS_IN_HA_VERSION = "2027.7.0"


async def async_get_service(
    hass: HomeAssistant,
    config: ConfigType,
    discovery_info: DiscoveryInfoType | None = None,
) -> DiscordNotificationService | None:
    """Get the Discord notification service."""
    if discovery_info is None:
        return None
    service = DiscordNotificationService(hass, discovery_info[CONF_API_TOKEN])
    discovery_info[CONF_ENTRY].async_on_unload(service.async_unregister_services)
    return service


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: DiscordConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Discord notification entities from target subentries."""
    bot_device_id = dr.async_get_device_id_by_identifier(
        hass, (DOMAIN, config_entry.entry_id), config_entry_id=config_entry.entry_id
    )
    for subentry_id, subentry in config_entry.subentries.items():
        async_add_entities(
            [DiscordNotifyEntity(config_entry, subentry, bot_device_id)],
            config_subentry_id=subentry_id,
        )


def _attachment_filename(
    url: str, filename: str | None, content_type: str | None
) -> str:
    """Return the file name for an attachment.

    Prefer the name in the requested URL, since an embed can refer to it. Discord
    needs an extension to show an image, so use the name from the download if the
    requested name has no extension. If that name has none either, add the extension
    of the media type.
    """
    requested = ""
    if URL(url).name:
        # As written in the URL, neither encoded nor decoded, without the query
        requested = os.path.basename(re.split(r"[?#]", url, maxsplit=1)[0])
    if os.path.splitext(requested)[1]:
        return requested
    name = filename or requested or DEFAULT_FILENAME
    if (
        not os.path.splitext(name)[1]
        and content_type is not None
        and content_type.startswith(("image/", "video/", "audio/"))
    ):
        name += mimetypes.guess_extension(content_type, strict=False) or ""
    return name


class DiscordNotificationService(BaseNotificationService):
    """Implement the notification service for Discord."""

    def __init__(self, hass: HomeAssistant, token: str) -> None:
        """Initialize the service."""
        self.token = token
        self.hass = hass

    def file_exists(self, filename: str) -> bool:
        """Check if a file exists on disk and is in authorized path."""
        if not self.hass.config.is_allowed_path(filename):
            _LOGGER.warning("Path not allowed: %s", filename)
            return False
        if not os.path.isfile(filename):
            _LOGGER.warning("Not a file: %s", filename)
            return False
        return True

    def _get_existing_images(self, images: list[str]) -> list[tuple[str, str]]:
        """Return the path and filename of each image that exists on disk."""
        return [
            (image, os.path.basename(image))
            for image in images
            if self.file_exists(image)
        ]

    def _open_files(self, images: list[tuple[str | bytes, str]]) -> list[nextcord.File]:
        """Open a file for each image, from its path or its downloaded content."""
        return [
            nextcord.File(image if isinstance(image, str) else BytesIO(image), filename)
            for image, filename in images
        ]

    async def _async_download_urls(
        self, urls: list[str], verify_ssl: bool | None
    ) -> list[tuple[bytes, str]]:
        """Download the files of the URLs and skip the ones that fail."""
        files: list[tuple[bytes, str]] = []
        # A dict keeps the order and drops duplicates
        not_allowed_origins: dict[str, None] = {}
        for url in urls:
            try:
                # The helper matches the allowlist without the credentials in the URL
                is_allowed = any(
                    self.hass.config.is_allowed_external_url(allowlist_url)
                    for allowlist_url in (url, str(URL(url).with_user(None)))
                )
            except ValueError:
                # The helper rejects a malformed URL with a translated error
                is_allowed = False
            options = DownloadOptions(
                max_size=MAX_ALLOWED_DOWNLOAD_SIZE_BYTES,
                # Only an explicit False turns off the verification
                verify_ssl=verify_ssl is not False,
                max_redirects=10,
                # An allowlisted URL gets a deprecation period for redirect targets
                # that aren't allowlisted. The helper rejects any other URL.
                allowlist_warn_only=is_allowed,
            )
            try:
                result = await async_download_url(self.hass, url, options)
            except DownloadError as err:
                _LOGGER.error("Skipping attachment: %s", err)
                continue
            not_allowed_origins.update(dict.fromkeys(result.not_allowed_origins))
            filename = _attachment_filename(url, result.filename, result.content_type)
            files.append((result.content, filename))
        if not_allowed_origins:
            self._async_warn_url_not_allowed(list(not_allowed_origins))
        return files

    @callback
    def _async_warn_url_not_allowed(self, origins: list[str]) -> None:
        """Warn that downloads from origins stop working after the deprecation."""
        origins_text = ", ".join(origins)
        _LOGGER.warning(
            "Downloaded attachments from %s, which is not in"
            " allowlist_external_urls. This stops working in Home Assistant %s."
            " Add it to allowlist_external_urls",
            origins_text,
            URL_ALLOWLIST_BREAKS_IN_HA_VERSION,
        )
        # One issue, as redirect targets can change with every download
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            "url_not_allowed",
            breaks_in_ha_version=URL_ALLOWLIST_BREAKS_IN_HA_VERSION,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="url_not_allowed",
            translation_placeholders={
                "origins": origins_text,
                "breaks_in_ha_version": URL_ALLOWLIST_BREAKS_IN_HA_VERSION,
            },
        )

    @override
    async def async_send_message(self, message: str, **kwargs: Any) -> None:
        """Login to Discord, send message to channel(s) and log out."""
        nextcord.VoiceClient.warn_nacl = False
        discord_bot = nextcord.Client()
        images: list[tuple[str | bytes, str]] = []
        embedding = None

        if NotifyServiceArgument.TARGET not in kwargs:
            _LOGGER.error("No target specified")
            return

        data = kwargs.get(NotifyServiceArgument.DATA) or {}

        embeds: list[nextcord.Embed] = []
        if ATTR_EMBED in data:
            embedding = data[ATTR_EMBED]
            title = embedding.get(ATTR_EMBED_TITLE)
            description = embedding.get(ATTR_EMBED_DESCRIPTION)
            color = embedding.get(ATTR_EMBED_COLOR)
            url = embedding.get(ATTR_EMBED_URL)
            fields = embedding.get(ATTR_EMBED_FIELDS) or []

            if embedding:
                embed = nextcord.Embed(
                    title=title, description=description, color=color, url=url
                )
                for field in fields:
                    embed.add_field(**field)
                if ATTR_EMBED_FOOTER in embedding:
                    embed.set_footer(**embedding[ATTR_EMBED_FOOTER])
                if ATTR_EMBED_AUTHOR in embedding:
                    embed.set_author(**embedding[ATTR_EMBED_AUTHOR])
                if ATTR_EMBED_THUMBNAIL in embedding:
                    embed.set_thumbnail(**embedding[ATTR_EMBED_THUMBNAIL])
                if ATTR_EMBED_IMAGE in embedding:
                    embed.set_image(**embedding[ATTR_EMBED_IMAGE])
                embeds.append(embed)

        if ATTR_IMAGES in data:
            images.extend(
                await self.hass.async_add_executor_job(
                    self._get_existing_images, data.get(ATTR_IMAGES, [])
                )
            )

        if ATTR_URLS in data:
            images.extend(
                await self._async_download_urls(
                    data.get(ATTR_URLS, []), data.get(ATTR_VERIFY_SSL, True)
                )
            )

        await discord_bot.login(self.token)

        try:
            for channelid in kwargs[NotifyServiceArgument.TARGET]:
                channelid = int(channelid)
                try:
                    channel = cast(
                        Messageable, await discord_bot.fetch_channel(channelid)
                    )
                except nextcord.NotFound:
                    try:
                        channel = await discord_bot.fetch_user(channelid)
                    except nextcord.NotFound:
                        _LOGGER.warning("Channel not found for ID: %s", channelid)
                        continue
                # Sending consumes the files, so each channel needs its own.
                files = (
                    await self.hass.async_add_executor_job(self._open_files, images)
                    if images
                    else []
                )
                try:
                    await channel.send(message, files=files, embeds=embeds)
                finally:
                    for opened_file in files:
                        opened_file.close()
        except (nextcord.HTTPException, nextcord.NotFound) as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="communication_error",
            ) from error
        finally:
            await discord_bot.close()


class DiscordNotifyEntity(NotifyEntity):
    """Representation of a Discord notification entity for a single target."""

    _attr_has_entity_name = True
    _attr_name = None
    entity_description = NotifyEntityDescription(key="send_message")

    def __init__(
        self,
        config_entry: DiscordConfigEntry,
        subentry: ConfigSubentry,
        bot_device_id: str,
    ) -> None:
        """Initialize the notification entity."""
        self._token = config_entry.data[CONF_API_TOKEN]
        self._target_id = subentry.data[CONF_TARGET_ID]
        self._attr_unique_id = f"{config_entry.entry_id}_{self._target_id}"
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, f"{config_entry.entry_id}_{self._target_id}")},
            entry_type=dr.DeviceEntryType.SERVICE,
            manufacturer="Discord",
            name=subentry.title,
            via_device_id=bot_device_id,
        )

    @override
    async def async_send_message(
        self, message: str, title: str | None = None, **kwargs: Any
    ) -> None:
        """Send a message to the configured Discord target."""
        nextcord.VoiceClient.warn_nacl = False
        target = int(self._target_id)
        discord_bot = nextcord.Client()
        try:
            try:
                await discord_bot.login(self._token)
                try:
                    channel = cast(Messageable, await discord_bot.fetch_channel(target))
                except nextcord.NotFound:
                    channel = await discord_bot.fetch_user(target)
                await channel.send(message)
            except nextcord.NotFound as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="target_not_found",
                    translation_placeholders={"target": self._target_id},
                ) from err
            except (aiohttp.ClientConnectorError, nextcord.DiscordException) as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="communication_error",
                ) from err
        finally:
            await discord_bot.close()
