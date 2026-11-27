"""The Bring! integration."""

import logging
import uuid

from bring_api import Bring, BringException

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CONF_INSTALLATION_ID, DOMAIN
from .coordinator import (
    BringActivityCoordinator,
    BringConfigEntry,
    BringCoordinators,
    BringDataUpdateCoordinator,
)
from .push import BringPushHandler
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [Platform.EVENT, Platform.SENSOR, Platform.TODO]

_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Bring! services."""

    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BringConfigEntry) -> None:
    """Set up Bring! from a config entry."""

    session = async_get_clientsession(hass)
    bring = Bring(session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD])

    coordinator = BringDataUpdateCoordinator(hass, entry, bring)
    await coordinator.async_config_entry_first_refresh()

    activity_coordinator = BringActivityCoordinator(hass, entry, coordinator)
    await activity_coordinator.async_config_entry_first_refresh()

    entry.runtime_data = BringCoordinators(coordinator, activity_coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    BringPushHandler(hass, entry, entry.runtime_data).async_start()


async def async_unload_entry(hass: HomeAssistant, entry: BringConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BringConfigEntry) -> None:
    """Unregister the installation from push."""
    if (installation_id := entry.data.get(CONF_INSTALLATION_ID)) is None:
        return
    bring = Bring(
        async_get_clientsession(hass), entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
    )
    try:
        await bring.login()
        await bring.unregister_push_installation(installation_id)
    except BringException:
        _LOGGER.warning("Could not unregister from Bring! push", exc_info=True)


async def async_migrate_entry(hass: HomeAssistant, entry: BringConfigEntry) -> None:
    """Migrate an old config entry."""

    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_INSTALLATION_ID: str(uuid.uuid4())},
            minor_version=2,
        )
