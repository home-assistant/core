"""The Electra Air Conditioner integration."""

from time import monotonic

from electrasmart.api import ElectraAPI, ElectraApiError, ElectraIntruderLockoutError

from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_IMEI
from .coordinator import (
    ElectraSmartConfigEntry as ElectraSmartConfigEntry,
    ElectraSmartCoordinator,
    async_entry_state,
    async_forget_entry,
    forget_live,
    release_account_state,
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
        async_get_clientsession(hass),
        entry.data[CONF_IMEI],
        entry.data[CONF_TOKEN],
        writes=async_entry_state(hass, entry).registry,
    )
    try:
        try:
            # A write outlives the client that sent it, so the account is settled
            # before the devices are read - and the moment they are read is taken
            # before the fetch, because a command can write, and the API can catch
            # up, while it runs.
            await api.settle_pending_writes()
            read_at = monotonic()
            await api.fetch_devices()
        except ElectraIntruderLockoutError as exp:
            raise ConfigEntryAuthFailed(
                f"Electra account is locked out: {exp}"
            ) from exp
        except ElectraApiError as exp:
            raise ConfigEntryNotReady(f"Error communicating with API: {exp}") from exp

        entry.async_on_unload(entry.add_update_listener(update_listener))
        entry.runtime_data = ElectraSmartCoordinator(hass, entry, api, read_at)

        @callback
        def _forget_coordinator() -> None:
            """Drop the coordinator the entry is loaded with, and only it.

            Also runs for a setup that failed after this point, which Home
            Assistant ends by running the entry's unload callbacks: the client,
            its credentials and the devices it fetched are released here. The
            registry and the command locks are kept for the setup that follows.
            """
            forget_live(hass, entry)
            del entry.runtime_data

        entry.async_on_unload(_forget_coordinator)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except ConfigEntryNotReady:
        # Home Assistant loads this entry again, so the account's state is kept
        # for it: the attempt that follows builds its client on the registry
        # this one was given, and a write this one settled is answered for - the
        # mode it confirmed is still the account's when the entities restore,
        # rather than the older one the removed entity stored.
        raise
    except BaseException:
        # A setup that is not loaded again holds nothing: the state goes with
        # the last entry holding it, so an account added again is not kept from
        # settling its writes through the registry this one was given.
        release_account_state(hass, entry)
        raise


async def async_unload_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Unload a config entry."""
    if entry.disabled_by is not None:
        # Not loaded again on its own, so it keeps nothing once settled - and
        # what it settles is settled before the platforms go, so a mode a queued
        # command accepted is on the account while the entities write the mode
        # they carry into Home Assistant's restore state.
        await async_forget_entry(hass, entry)

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: ElectraSmartConfigEntry
) -> None:
    """Drop the state the entry kept."""
    await async_forget_entry(hass, entry)


async def update_listener(
    hass: HomeAssistant, config_entry: ElectraSmartConfigEntry
) -> None:
    """Update listener."""
    await hass.config_entries.async_reload(config_entry.entry_id)
