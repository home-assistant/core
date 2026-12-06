"""The Hisense ConnectLife integration."""

import logging

from aiohttp import ClientError, ClientResponseError
from connectlife_cloud import HisenseApiClient

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from .config_flow import OAuth2FlowHandler
from .const import DOMAIN
from .coordinator import HisenseConnectLifeConfigEntry, HisenseDataUpdateCoordinator
from .oauth2 import HisenseOAuth2Implementation

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [Platform.CLIMATE]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Hisense ConnectLife component."""
    OAuth2FlowHandler.async_register_implementation(
        hass,
        HisenseOAuth2Implementation(hass),
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: HisenseConnectLifeConfigEntry
) -> None:
    """Set up Hisense ConnectLife from a config entry."""
    try:
        implementation = await async_get_config_entry_implementation(hass, entry)
    except ImplementationUnavailableError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="oauth_implementation_unavailable",
        ) from err

    oauth_session = OAuth2Session(hass, entry, implementation)
    try:
        await oauth_session.async_ensure_token_valid()
    except ClientResponseError as err:
        if 400 <= err.status < 500:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="config_entry_auth_failed",
            ) from err
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_ready",
        ) from err
    except ClientError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_ready",
        ) from err

    async def async_token_getter() -> str:
        await oauth_session.async_ensure_token_valid()
        return oauth_session.token["access_token"]

    api_client = HisenseApiClient(
        token=async_token_getter,
        session=async_get_clientsession(hass),
    )
    coordinator = HisenseDataUpdateCoordinator(hass, entry, api_client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed, ConfigEntryNotReady:
        await api_client.async_cleanup()
        raise

    await coordinator.async_setup_websocket()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: HisenseConnectLifeConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.async_shutdown()
