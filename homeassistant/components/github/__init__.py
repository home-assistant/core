"""The GitHub integration."""

import time
from types import MappingProxyType

from aiogithubapi import GitHubAPI

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import (
    SERVER_SOFTWARE,
    async_get_clientsession,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    DEVICE_FLOW_DEFAULT_EXPIRES_IN,
    OAuth2Session,
    async_get_config_entry_implementation,
)

from .const import CONF_REPOSITORIES, CONF_REPOSITORY, DOMAIN, SUBENTRY_TYPE_REPOSITORY
from .coordinator import (
    GithubConfigEntry,
    GitHubDataUpdateCoordinator,
    GitHubRuntimeData,
    GitHubUserDataUpdateCoordinator,
)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: GithubConfigEntry) -> None:
    """Set up GitHub from a config entry."""
    session = OAuth2Session(
        hass, entry, await async_get_config_entry_implementation(hass, entry)
    )
    await session.async_ensure_token_valid()
    client = GitHubAPI(
        token=session.token["access_token"],
        session=async_get_clientsession(hass),
        client_name=SERVER_SOFTWARE,
    )

    user_coordinator = GitHubUserDataUpdateCoordinator(
        hass=hass,
        config_entry=entry,
        client=client,
    )
    await user_coordinator.async_config_entry_first_refresh()

    repositories: dict[str, GitHubDataUpdateCoordinator] = {}
    for repository_subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_REPOSITORY):
        repository = repository_subentry.data[CONF_REPOSITORY]
        coordinator = GitHubDataUpdateCoordinator(
            hass=hass,
            config_entry=entry,
            client=client,
            repository=repository,
        )

        await coordinator.async_config_entry_first_refresh()

        if not entry.pref_disable_polling:
            await coordinator.subscribe()
            # Also runs when a later repository fails the setup
            entry.async_on_unload(coordinator.unsubscribe)

        repositories[repository_subentry.subentry_id] = coordinator

    entry.runtime_data = GitHubRuntimeData(
        user_coordinator=user_coordinator,
        repositories=repositories,
    )

    entry.async_on_unload(entry.add_update_listener(async_update_entry))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_update_entry(hass: HomeAssistant, entry: GithubConfigEntry) -> None:
    """Update entry."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: GithubConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: GithubConfigEntry) -> None:
    """Migrate old entry."""
    if entry.version == 1 and entry.minor_version == 1:
        dev_reg = dr.async_get(hass)
        # In minor version 2 we migrated repositories from entry options to
        # subentries, so we need to convert the list from
        # entry.options[CONF_REPOSITORIES] into individual subentries.
        for repository in entry.options[CONF_REPOSITORIES]:
            subentry = ConfigSubentry(
                data=MappingProxyType({CONF_REPOSITORY: repository}),
                subentry_type=SUBENTRY_TYPE_REPOSITORY,
                title=repository,
                unique_id=repository,
            )
            hass.config_entries.async_add_subentry(entry, subentry)
            if device := dev_reg.async_get_device_by_identifier(
                (DOMAIN, repository), entry.entry_id
            ):
                dev_reg.async_update_device(
                    device.id,
                    new_config_entry_id=entry.entry_id,
                    new_config_subentry_id=subentry.subentry_id,
                )
        hass.config_entries.async_update_entry(entry, minor_version=2)

    if entry.version == 1:
        # Version 2 stores an OAuth2 token, tokens of this OAuth app don't expire
        hass.config_entries.async_update_entry(
            entry,
            data={
                "auth_implementation": DOMAIN,
                "token": {
                    "access_token": entry.data[CONF_ACCESS_TOKEN],
                    "token_type": "bearer",
                    "expires_in": DEVICE_FLOW_DEFAULT_EXPIRES_IN,
                    "expires_at": time.time() + DEVICE_FLOW_DEFAULT_EXPIRES_IN,
                },
            },
            version=2,
            minor_version=1,
        )
