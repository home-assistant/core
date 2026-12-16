"""Set up FortiOS from a config entry."""

from aiofortiosapi import FortiOSAuthenticationError, FortiOSError

from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)

from .client import FortiOSClient, UnsupportedVersion
from .const import DOMAIN
from .coordinator import FortiOSConfigEntry, FortiOSCoordinator

PLATFORMS = [Platform.DEVICE_TRACKER]


async def async_setup_entry(hass: HomeAssistant, entry: FortiOSConfigEntry) -> None:
    """Set up FortiOS and its shared coordinator."""
    try:
        client = FortiOSClient(hass, dict(entry.data))
        serial = await client.connect()
    except FortiOSAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except UnsupportedVersion as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="unsupported_version"
        ) from err
    except FortiOSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from err
    if serial != entry.unique_id:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="unique_id_mismatch",
            translation_placeholders={"host": entry.data[CONF_HOST]},
        )
    coordinator = FortiOSCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: FortiOSConfigEntry) -> None:
    """Unload the tracker platform."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)

