"""Coordinator for the Seafile integration."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import override

from aioseafile import (
    Library,
    Seafile,
    SeafileAuthenticationError,
    SeafileConnectionError,
    SeafileError,
    SeafileNotFoundError,
    SeafilePermissionError,
    SeafileTimeoutError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import (
    CONF_LIBRARY_ID,
    DOMAIN,
    ISSUE_LIBRARY_DELETED,
    LOGGER,
    SUBENTRY_TYPE_LIBRARY,
)
from .utils import handle_seafile_errors

type SeafileConfigEntry = ConfigEntry[SeafileDataUpdateCoordinator]

UPDATE_INTERVAL = timedelta(minutes=5)


@dataclass
class SeafileData:
    """Data of the libraries of a Seafile account."""

    libraries: dict[str, Library]
    file_counts: dict[str, int]
    history_limits: dict[str, int]
    auto_delete_days: dict[str, int]


class SeafileDataUpdateCoordinator(DataUpdateCoordinator[SeafileData]):
    """Fetch the libraries of a Seafile account."""

    config_entry: SeafileConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: SeafileConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = Seafile(
            config_entry.data[CONF_URL],
            config_entry.data[CONF_TOKEN],
            session=async_get_clientsession(
                hass, verify_ssl=config_entry.data[CONF_VERIFY_SSL]
            ),
        )

    @override
    async def _async_update_data(self) -> SeafileData:
        """Fetch the libraries added as subentries."""
        library_ids = [
            subentry.data[CONF_LIBRARY_ID]
            for subentry in self.config_entry.get_subentries_of_type(
                SUBENTRY_TYPE_LIBRARY
            )
        ]
        try:
            libraries = {
                library.id: library for library in await self.client.get_libraries()
            }
            # Only the details of a single library include its file count.
            details = await asyncio.gather(
                *(
                    self.client.get_library(library_id)
                    for library_id in library_ids
                    if library_id in libraries
                )
            )
            # Only the owner, or a user the library is shared with as admin,
            # can read the history setting or change the auto-delete days.
            owned_library_ids = [
                library_id
                for library_id in library_ids
                if library_id in libraries
                and (
                    libraries[library_id].type == "repo"
                    or libraries[library_id].permission == "admin"
                )
            ]
            history_limits, auto_delete_days = await asyncio.gather(
                asyncio.gather(
                    *(
                        self._async_get_history_limit(library_id)
                        for library_id in owned_library_ids
                    )
                ),
                asyncio.gather(
                    *(
                        self._async_get_auto_delete_days(library_id)
                        for library_id in owned_library_ids
                    )
                ),
            )
        except SeafileAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except SeafileTimeoutError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="timeout_connect"
            ) from err
        except SeafileConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        except SeafileError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        else:
            self._async_update_library_issues(libraries)
            return SeafileData(
                libraries=libraries,
                file_counts={detail.id: detail.file_count for detail in details},
                history_limits={
                    library_id: keep_days
                    for library_id, keep_days in zip(
                        owned_library_ids, history_limits, strict=True
                    )
                    if keep_days is not None
                },
                auto_delete_days={
                    library_id: days
                    for library_id, days in zip(
                        owned_library_ids, auto_delete_days, strict=True
                    )
                    if days is not None
                },
            )

    @callback
    def _async_update_library_issues(self, libraries: dict[str, Library]) -> None:
        """Create an issue for each library that was deleted on the server.

        Issues of libraries that are back, or whose subentry was removed, are
        deleted when the refresh ends.
        """
        entry = self.config_entry
        with ir.async_refresh_issues(
            self.hass,
            DOMAIN,
            issue_id_pattern=f"{ISSUE_LIBRARY_DELETED}_",
            config_entry_id=entry.entry_id,
        ):
            for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LIBRARY):
                if subentry.data[CONF_LIBRARY_ID] in libraries:
                    continue
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    f"{ISSUE_LIBRARY_DELETED}_{subentry.subentry_id}",
                    config_entry_id=entry.entry_id,
                    data={
                        "entry_id": entry.entry_id,
                        "subentry_id": subentry.subentry_id,
                        "name": subentry.title,
                    },
                    is_fixable=True,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key=ISSUE_LIBRARY_DELETED,
                    translation_placeholders={"name": subentry.title},
                )

    async def async_set_history_limit(self, library_id: str, keep_days: int) -> None:
        """Change the days of history a library keeps and update the entities."""
        async with handle_seafile_errors():
            keep_days = await self.client.set_library_history_limit(
                library_id, keep_days
            )
        self.data.history_limits[library_id] = keep_days
        self.async_update_listeners()

    async def async_set_auto_delete_days(self, library_id: str, days: int) -> None:
        """Change after how many days unchanged files are deleted from a library."""
        async with handle_seafile_errors():
            days = await self.client.set_library_auto_delete_days(library_id, days)
        self.data.auto_delete_days[library_id] = days
        self.async_update_listeners()

    async def _async_get_history_limit(self, library_id: str) -> int | None:
        """Return the days of history a library keeps, if the server allows it."""
        try:
            return await self.client.get_library_history_limit(library_id)
        except SeafilePermissionError:
            # Virtual libraries have no history setting.
            return None

    async def _async_get_auto_delete_days(self, library_id: str) -> int | None:
        """Return the auto-delete days of a library, if the server has the setting."""
        try:
            return await self.client.get_library_auto_delete_days(library_id)
        except SeafileNotFoundError, SeafilePermissionError:
            # The setting is optional, so it must not fail the refresh.
            return None
