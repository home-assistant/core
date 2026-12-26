"""DataUpdateCoordinator for the Bring! integration."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from bring_api import (
    Bring,
    BringActivityResponse,
    BringAuthException,
    BringItemsResponse,
    BringList,
    BringParseException,
    BringRequestException,
    BringUserSettingsResponse,
    BringUsersResponse,
)
from mashumaro.mixins.orjson import DataClassORJSONMixin

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ACTIVITY_POLLING_INTERVAL,
    DOMAIN,
    POLLING_INTERVAL,
    PUSH_SAFETY_POLLING_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

type BringConfigEntry = ConfigEntry[BringCoordinators]


@dataclass
class BringCoordinators:
    """Data class holding coordinators."""

    data: BringDataUpdateCoordinator
    activity: BringActivityCoordinator


@dataclass(frozen=True)
class BringData(DataClassORJSONMixin):
    """Coordinator data class."""

    lst: BringList
    content: BringItemsResponse


@dataclass(frozen=True)
class BringActivityData(DataClassORJSONMixin):
    """Coordinator data class."""

    activity: BringActivityResponse
    users: BringUsersResponse


class BringBaseCoordinator[_DataT](DataUpdateCoordinator[_DataT]):
    """Bring base coordinator."""

    config_entry: BringConfigEntry
    lists: list[BringList]
    polling_interval: timedelta

    @callback
    def async_set_push_connected(self, connected: bool) -> None:
        """Poll only as a safety net while push is connected."""
        self.update_interval = (
            PUSH_SAFETY_POLLING_INTERVAL if connected else self.polling_interval
        )
        if self._listeners:
            self._schedule_refresh()

    @property
    def retry_after(self) -> float | None:
        """Retry a failed refresh at the polling interval while push is connected."""
        if self.update_interval == self.polling_interval:
            return None
        return self.polling_interval.total_seconds()


class BringDataUpdateCoordinator(BringBaseCoordinator[dict[str, BringData]]):
    """A Bring Data Update Coordinator."""

    user_settings: BringUserSettingsResponse
    polling_interval = POLLING_INTERVAL

    def __init__(
        self, hass: HomeAssistant, config_entry: BringConfigEntry, bring: Bring
    ) -> None:
        """Initialize the Bring data coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=POLLING_INTERVAL,
        )
        self.bring = bring
        self.previous_lists: set[str] = set()

    @override
    async def _async_update_data(self) -> dict[str, BringData]:
        """Fetch the latest data from bring."""

        try:
            self.lists = (await self.bring.load_lists()).lists
        except BringRequestException as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="setup_request_exception",
                retry_after=self.retry_after,
            ) from e
        except BringParseException as e:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="setup_parse_exception",
                retry_after=self.retry_after,
            ) from e
        except BringAuthException as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="setup_authentication_exception",
                translation_placeholders={"email": self.bring.mail},
            ) from e

        if self.previous_lists - (
            current_lists := {lst.listUuid for lst in self.lists}
        ):
            self._purge_deleted_lists()
        new_lists = current_lists - self.previous_lists
        self.previous_lists = current_lists

        list_dict: dict[str, BringData] = {}
        for lst in self.lists:
            if (
                (ctx := set(self.async_contexts()))
                and lst.listUuid not in ctx
                and lst.listUuid not in new_lists
            ):
                continue
            try:
                items = await self.bring.get_list(lst.listUuid)
            except BringRequestException as e:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="setup_request_exception",
                    retry_after=self.retry_after,
                ) from e
            except BringParseException as e:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="setup_parse_exception",
                    retry_after=self.retry_after,
                ) from e
            else:
                list_dict[lst.listUuid] = BringData(lst, items)

        return list_dict

    async def async_refresh_list(self, list_uuid: str) -> None:
        """Fetch the items of a single list instead of all lists.

        Refreshes everything for an unknown list, after errors and while the last
        refresh failed, so that errors are handled as usual.
        """
        if not self.last_update_success or list_uuid not in {
            lst.listUuid for lst in self.lists
        }:
            await self.async_refresh()
            return
        if (bring_data := self.data.get(list_uuid)) is None:
            return
        try:
            content = await self.bring.get_list(list_uuid)
        except BringRequestException, BringParseException, BringAuthException:
            await self.async_refresh()
            return
        # Not async_set_updated_data, which would postpone the next safety poll
        self.data = {**self.data, list_uuid: BringData(bring_data.lst, content)}
        self.async_update_listeners()

    @override
    async def _async_setup(self) -> None:
        """Set up coordinator."""

        try:
            await self.bring.login()
            self.user_settings = await self.bring.get_all_user_settings()
            self.lists = (await self.bring.load_lists()).lists
        except BringRequestException as e:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="setup_request_exception",
            ) from e
        except BringParseException as e:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="setup_parse_exception",
            ) from e
        except BringAuthException as e:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="setup_authentication_exception",
                translation_placeholders={"email": self.bring.mail},
            ) from e
        self._purge_deleted_lists()

    def _purge_deleted_lists(self) -> None:
        """Purge device entries of deleted lists."""

        device_reg = dr.async_get(self.hass)
        identifiers = {
            (DOMAIN, f"{self.config_entry.unique_id}_{lst.listUuid}")
            for lst in self.lists
        }
        for device in dr.async_entries_for_config_entry(
            device_reg, self.config_entry.entry_id
        ):
            if not set(device.identifiers) & identifiers:
                _LOGGER.debug("Removing obsolete device entry %s", device.name)
                device_reg.async_remove_device(device.id)


class BringActivityCoordinator(BringBaseCoordinator[dict[str, BringActivityData]]):
    """A Bring Activity Data Update Coordinator."""

    user_settings: BringUserSettingsResponse
    polling_interval = ACTIVITY_POLLING_INTERVAL

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: BringConfigEntry,
        coordinator: BringDataUpdateCoordinator,
    ) -> None:
        """Initialize the Bring Activity data coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=ACTIVITY_POLLING_INTERVAL,
        )

        self.coordinator = coordinator
        self.lists = coordinator.lists

    @override
    async def _async_update_data(self) -> dict[str, BringActivityData]:
        """Fetch activity data from bring."""
        self.lists = self.coordinator.lists

        list_dict: dict[str, BringActivityData] = {}
        for lst in self.lists:
            if (
                ctx := set(self.coordinator.async_contexts())
            ) and lst.listUuid not in ctx:
                continue
            try:
                activity = await self.coordinator.bring.get_activity(lst.listUuid)
                users = await self.coordinator.bring.get_list_users(lst.listUuid)
            except BringAuthException as e:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="setup_authentication_exception",
                    translation_placeholders={"email": self.coordinator.bring.mail},
                ) from e
            except BringRequestException as e:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="setup_request_exception",
                    retry_after=self.retry_after,
                ) from e
            except BringParseException as e:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="setup_parse_exception",
                    retry_after=self.retry_after,
                ) from e
            else:
                list_dict[lst.listUuid] = BringActivityData(activity, users)

        return list_dict

    async def async_refresh_list(self, list_uuid: str) -> None:
        """Fetch the activity of a single list, and its users if it is new.

        Refreshes everything after errors and while the last refresh failed,
        so that errors are handled as usual.
        """
        if list_uuid not in self.coordinator.data:
            return
        if not self.last_update_success:
            await self.async_refresh()
            return
        bring = self.coordinator.bring
        try:
            activity = await bring.get_activity(list_uuid)
            users = (
                current.users
                if (current := self.data.get(list_uuid))
                else await bring.get_list_users(list_uuid)
            )
        except BringRequestException, BringParseException, BringAuthException:
            await self.async_refresh()
            return
        self.lists = self.coordinator.lists
        # Not async_set_updated_data, which would postpone the next safety poll
        self.data = {**self.data, list_uuid: BringActivityData(activity, users)}
        self.async_update_listeners()
