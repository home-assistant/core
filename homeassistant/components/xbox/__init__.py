"""The xbox integration."""

import asyncio
import logging

from httpx2 import HTTPStatusError, RequestError, TimeoutException
from pythonxbox.api.client import XboxLiveClient

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.httpx_client import get_async_client

from . import api
from .api import AsyncConfigEntryAuth
from .const import DOMAIN
from .coordinator import (
    XboxAchievementsCoordinator,
    XboxConfigEntry,
    XboxConsolesCoordinator,
    XboxConsoleStatusCoordinator,
    XboxCoordinators,
    XboxPresenceCoordinator,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.MEDIA_PLAYER,
    Platform.REMOTE,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: XboxConfigEntry) -> None:
    """Set up xbox from a config entry."""

    implementation = await async_get_config_entry_implementation(hass, entry)

    session = OAuth2Session(hass, entry, implementation)
    async_session = get_async_client(hass)
    auth = api.AsyncConfigEntryAuth(async_session, session)
    client = XboxLiveClient(auth)

    consoles = XboxConsolesCoordinator(hass, entry, client)
    await consoles.async_config_entry_first_refresh()

    status = XboxConsoleStatusCoordinator(hass, entry, client, consoles.data)
    presence = XboxPresenceCoordinator(hass, entry, client)
    await asyncio.gather(
        status.async_config_entry_first_refresh(),
        presence.async_config_entry_first_refresh(),
    )

    achievements = XboxAchievementsCoordinator(hass, entry, client, presence)

    entry.runtime_data = XboxCoordinators(consoles, status, presence, achievements)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Who gets polled for achievements depends on presence, so they are
    # refreshed right after it, and never hold up the setup.
    @callback
    def _async_refresh_achievements() -> None:
        entry.async_create_background_task(
            hass, achievements.async_request_refresh(), "xbox_achievements_refresh"
        )

    entry.async_on_unload(presence.async_add_listener(_async_refresh_achievements))
    _async_refresh_achievements()

    subentries = set(entry.subentries)

    async def _async_update_listener(
        hass: HomeAssistant, entry: XboxConfigEntry
    ) -> None:
        """Reload only when the subentries change, not on a token refresh."""
        if subentries != set(entry.subentries):
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))


async def async_unload_entry(hass: HomeAssistant, entry: XboxConfigEntry) -> None:
    """Unload a config entry."""

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: XboxConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a stale device from a config entry."""

    return not any(
        identifier
        for identifier in device_entry.identifiers
        if identifier[0] == DOMAIN
        and (
            (
                isinstance(device_entry, dr.DeviceEntry)
                and device_entry.entry_type == dr.DeviceEntryType.SERVICE
            )
            or identifier[1] in config_entry.runtime_data.consoles.data
        )
    )


async def async_migrate_entry(hass: HomeAssistant, entry: XboxConfigEntry) -> None:
    """Migrate config entry."""

    if entry.version == 1 and entry.minor_version < 3:
        implementation = await async_get_config_entry_implementation(hass, entry)
        session = OAuth2Session(hass, entry, implementation)
        async_session = get_async_client(hass)
        auth = AsyncConfigEntryAuth(async_session, session)
        await auth.refresh_tokens()
        client = XboxLiveClient(auth)

        if entry.minor_version < 2:
            # Migrate unique_id from `xbox` to account xuid and
            # change generic entry name to user's gamertag
            try:
                own = await client.people.get_friend_by_xuid(client.xuid)
            except TimeoutException as e:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="timeout_exception",
                ) from e
            except (RequestError, HTTPStatusError) as e:
                _LOGGER.debug("Xbox exception:", exc_info=True)
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="request_exception",
                ) from e

            hass.config_entries.async_update_entry(
                entry,
                unique_id=client.xuid,
                title=(
                    own.people[0].gamertag
                    if entry.title == "Home Assistant Cloud"
                    else entry.title
                ),
                minor_version=2,
            )
        if entry.minor_version < 3:
            # Migrate favorite friends to friend subentries
            try:
                friends = await client.people.get_friends_own()
            except TimeoutException as e:
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="timeout_exception",
                ) from e
            except (RequestError, HTTPStatusError) as e:
                _LOGGER.debug("Xbox exception:", exc_info=True)
                raise ConfigEntryNotReady(
                    translation_domain=DOMAIN,
                    translation_key="request_exception",
                ) from e

            dev_reg = dr.async_get(hass)
            for friend in friends.people:
                if not friend.is_favorite:
                    continue
                subentry = ConfigSubentry(
                    subentry_type="friend",
                    title=friend.gamertag,
                    unique_id=friend.xuid,
                    data={},  # type: ignore[arg-type]
                )
                hass.config_entries.async_add_subentry(entry, subentry)

                if device := dev_reg.async_get_device_by_identifier(
                    (DOMAIN, friend.xuid), entry.entry_id
                ):
                    dev_reg.async_update_device(
                        device.id,
                        new_config_entry_id=entry.entry_id,
                        new_config_subentry_id=subentry.subentry_id,
                    )
            if device := dev_reg.async_get_device_by_identifier(
                (DOMAIN, "xbox_live"), entry.entry_id
            ):
                dev_reg.async_update_device(
                    device.id, new_identifiers={(DOMAIN, client.xuid)}
                )
            hass.config_entries.async_update_entry(entry, minor_version=3)
            hass.config_entries.async_schedule_reload(entry.entry_id)
