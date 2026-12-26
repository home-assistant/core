"""Support for ecobee."""

from pyecobee import (
    ECOBEE_API_KEY,
    ECOBEE_PASSWORD,
    ECOBEE_REFRESH_TOKEN,
    ECOBEE_USERNAME,
    Ecobee,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import CONF_REFRESH_TOKEN, DOMAIN, PLATFORMS
from .coordinator import MIN_TIME_BETWEEN_UPDATES, EcobeeDataUpdateCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type EcobeeData = EcobeeDataUpdateCoordinator
type EcobeeConfigEntry = ConfigEntry[EcobeeDataUpdateCoordinator]

__all__ = [
    "CONFIG_SCHEMA",
    "ECOBEE_API_KEY",
    "ECOBEE_REFRESH_TOKEN",
    "MIN_TIME_BETWEEN_UPDATES",
    "EcobeeConfigEntry",
    "EcobeeData",
    "EcobeeDataUpdateCoordinator",
    "async_setup",
    "async_setup_entry",
    "async_unload_entry",
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the ecobee integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EcobeeConfigEntry) -> None:
    """Set up ecobee via a config entry."""
    api_key = entry.data.get(CONF_API_KEY)
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    refresh_token = entry.data[CONF_REFRESH_TOKEN]

    if api_key:
        ecobee = Ecobee(
            config={ECOBEE_API_KEY: api_key, ECOBEE_REFRESH_TOKEN: refresh_token}
        )
    elif username and password:
        ecobee = Ecobee(
            config={
                ECOBEE_USERNAME: username,
                ECOBEE_PASSWORD: password,
                ECOBEE_REFRESH_TOKEN: refresh_token,
            }
        )
    else:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="credentials_rejected",
        )

    coordinator = EcobeeDataUpdateCoordinator(hass, entry, ecobee)

    if not await coordinator.async_refresh_tokens():
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="failed_to_refresh_tokens",
        )

    await coordinator.async_config_entry_first_refresh()

    if coordinator.ecobee.thermostats is None:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="no_devices_found",
        )

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: EcobeeConfigEntry) -> None:
    """Unload the config entry and platforms."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
