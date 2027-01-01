"""The Schlage integration."""

from pyschlage.aio import Schlage

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import API_ERRORS, AUTH_ERRORS, DOMAIN
from .coordinator import SchlageConfigEntry, SchlageDataUpdateCoordinator
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.LOCK,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Schlage component."""
    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: SchlageConfigEntry) -> None:
    """Set up Schlage from a config entry."""
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    try:
        api = await Schlage.authenticate(
            username, password, session=async_get_clientsession(hass)
        )
    except AUTH_ERRORS as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="schlage_auth_failed"
        ) from ex
    except API_ERRORS as ex:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="schlage_refresh_failed"
        ) from ex

    coordinator = SchlageDataUpdateCoordinator(hass, entry, username, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: SchlageConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
