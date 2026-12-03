"""The Electra Air Conditioner integration."""

import time

from electrasmart.api import ElectraAPI, ElectraApiError, ElectraIntruderLockoutError

from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_IMEI
from .coordinator import (
    ElectraSmartConfigEntry as ElectraSmartConfigEntry,
    ElectraSmartCoordinator,
    async_forget_write_states,
)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SENSOR,
]


async def async_setup_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Set up Electra Smart Air Conditioner from a config entry."""
    api = ElectraAPI(
        async_get_clientsession(hass), entry.data[CONF_IMEI], entry.data[CONF_TOKEN]
    )
    # The devices are read from now on, so a write that goes out after this
    # cannot be in what they carry: the coordinator reconciles the ACs whose
    # write overlapped it.
    devices_fetched_at = time.monotonic()
    try:
        await api.fetch_devices()
    except ElectraIntruderLockoutError as exp:
        raise ConfigEntryAuthFailed(f"Electra account is locked out: {exp}") from exp
    except ElectraApiError as exp:
        raise ConfigEntryNotReady(f"Error communicating with API: {exp}") from exp

    entry.async_on_unload(entry.add_update_listener(update_listener))
    entry.runtime_data = ElectraSmartCoordinator(hass, entry, api, devices_fetched_at)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Drop the write state the entry kept."""
    async_forget_write_states(hass, entry.entry_id)


async def update_listener(
    hass: HomeAssistant, config_entry: ElectraSmartConfigEntry
) -> None:
    """Update listener."""
    await hass.config_entries.async_reload(config_entry.entry_id)
