"""Expose Seafile libraries as a media source."""

from dataclasses import dataclass
import mimetypes
from typing import Self, override

from aioseafile import DirentType, SeafileError, SeafileNotFoundError

from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    MEDIA_CLASS_MAP,
    MEDIA_MIME_TYPES,
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant

from .const import CONF_LIBRARY_ID, DOMAIN, SUBENTRY_TYPE_LIBRARY
from .coordinator import SeafileConfigEntry


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Set up the Seafile media source."""
    return SeafileMediaSource(hass)


@dataclass(frozen=True)
class SeafileMediaIdentifier:
    """Media identifier in the form <account>/<library id>/<path>."""

    account: str
    library_id: str | None = None
    path: str = "/"

    @classmethod
    def parse(cls, identifier: str) -> Self:
        """Parse an identifier; file and directory names cannot contain a slash."""
        account, separator, remainder = identifier.partition("/")
        library_id, _, path = remainder.partition("/")
        return cls(account, library_id if separator else None, f"/{path}")

    def child(self, name: str) -> Self:
        """Return the identifier of an entry in this directory."""
        return type(self)(
            self.account, self.library_id, f"{self.path.rstrip('/')}/{name}"
        )

    @override
    def __str__(self) -> str:
        """Serialize the identifier."""
        if self.library_id is None:
            return self.account
        return f"{self.account}/{self.library_id}{self.path.rstrip('/')}"


def _media_mime_type(name: str) -> str | None:
    """Return the mime type of an audio, video or image file."""
    mime_type = mimetypes.guess_type(name)[0]
    if mime_type is None or mime_type.split("/")[0] not in MEDIA_MIME_TYPES:
        return None
    return mime_type


class SeafileMediaSource(MediaSource):
    """Provide the libraries of Seafile accounts as media sources."""

    name = "Seafile"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the Seafile media source."""
        super().__init__(DOMAIN)
        self.hass = hass

    @override
    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve a file to a short-lived download link."""
        identifier = SeafileMediaIdentifier.parse(item.identifier)
        if (mime_type := _media_mime_type(identifier.path)) is None:
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="not_a_media_file",
                translation_placeholders={"identifier": item.identifier},
            )
        entry = self._get_entry(identifier.account, Unresolvable)
        library = self._get_library(entry, identifier.library_id, Unresolvable)
        try:
            # Players may request the file more than once, for example to seek.
            link = await entry.runtime_data.client.get_download_link(
                library.data[CONF_LIBRARY_ID], identifier.path, reuse=True
            )
        except SeafileNotFoundError as err:
            raise Unresolvable(
                translation_domain=DOMAIN,
                translation_key="media_not_found",
                translation_placeholders={"path": identifier.path},
            ) from err
        except SeafileError as err:
            raise Unresolvable(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err
        return PlayMedia(str(link), mime_type)

    @override
    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse accounts, libraries and directories."""
        if not item.identifier:
            entries = self.hass.config_entries.async_loaded_entries(DOMAIN)
            if len(entries) == 1:
                return self._build_account(entries[0], title=self.name)
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=None,
                media_class=MediaClass.DIRECTORY,
                media_content_type="",
                title=self.name,
                can_play=False,
                can_expand=True,
                children=[
                    _build_directory(str(entry.unique_id), entry.title)
                    for entry in entries
                ],
            )

        identifier = SeafileMediaIdentifier.parse(item.identifier)
        entry = self._get_entry(identifier.account, BrowseError)
        if identifier.library_id is None:
            return self._build_account(entry, title=entry.title)
        library = self._get_library(entry, identifier.library_id, BrowseError)
        return await self._async_build_directory(entry, library, identifier)

    def _get_entry(
        self, account: str, error: type[BrowseError | Unresolvable]
    ) -> SeafileConfigEntry:
        """Return the loaded config entry of an account."""
        entry: SeafileConfigEntry | None = (
            self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, account)
        )
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            raise error(
                translation_domain=DOMAIN,
                translation_key="account_not_loaded",
                translation_placeholders={"account": account},
            )
        return entry

    def _get_library(
        self,
        entry: SeafileConfigEntry,
        library_id: str | None,
        error: type[BrowseError | Unresolvable],
    ) -> ConfigSubentry:
        """Return the subentry of a library added to the account."""
        for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LIBRARY):
            if subentry.data[CONF_LIBRARY_ID] == library_id:
                return subentry
        raise error(
            translation_domain=DOMAIN,
            translation_key="library_not_configured",
            translation_placeholders={"library_id": str(library_id)},
        )

    def _build_account(
        self, entry: SeafileConfigEntry, *, title: str
    ) -> BrowseMediaSource:
        """Return the libraries of an account that still exist on the server."""
        libraries = entry.runtime_data.data.libraries
        account = SeafileMediaIdentifier(str(entry.unique_id))
        source = _build_directory(str(account), title)
        source.children = [
            _build_directory(
                str(SeafileMediaIdentifier(account.account, library_id)),
                subentry.title,
            )
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LIBRARY)
            if (library_id := subentry.data[CONF_LIBRARY_ID]) in libraries
        ]
        return source

    async def _async_build_directory(
        self,
        entry: SeafileConfigEntry,
        library: ConfigSubentry,
        identifier: SeafileMediaIdentifier,
    ) -> BrowseMediaSource:
        """Return the subdirectories and media files of a directory."""
        try:
            listing = await entry.runtime_data.client.get_directory(
                library.data[CONF_LIBRARY_ID], identifier.path
            )
        except SeafileNotFoundError as err:
            raise BrowseError(
                translation_domain=DOMAIN,
                translation_key="media_not_found",
                translation_placeholders={"path": identifier.path},
            ) from err
        except SeafileError as err:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="api_error"
            ) from err

        source = _build_directory(
            str(identifier),
            identifier.path.rpartition("/")[2] or library.title,
        )
        source.children = []
        for dirent in listing.entries:
            if dirent.name.startswith("."):
                continue
            child = str(identifier.child(dirent.name))
            if dirent.type is DirentType.DIR:
                source.children.append(_build_directory(child, dirent.name))
            elif mime_type := _media_mime_type(dirent.name):
                source.children.append(
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=child,
                        media_class=MEDIA_CLASS_MAP[mime_type.split("/")[0]],
                        media_content_type=mime_type,
                        title=dirent.name,
                        can_play=True,
                        can_expand=False,
                    )
                )
        source.children.sort(key=lambda child: (child.can_play, child.title))
        return source


def _build_directory(identifier: str, title: str) -> BrowseMediaSource:
    """Return an expandable directory."""
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        media_class=MediaClass.DIRECTORY,
        media_content_type="",
        title=title,
        can_play=False,
        can_expand=True,
    )
