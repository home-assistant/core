"""The SMA integration."""

import logging

from pysma import SMAWebConnect

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_DEVICE_TYPE,
    CONF_GROUP,
    CONF_SERIAL,
    DEVICE_TYPE_HOMEMANAGER,
    DOMAIN,
)
from .coordinator import SMADataUpdateCoordinator, SMAHomeManagerCoordinator
from .speedwire import async_listen

PLATFORMS = [Platform.SENSOR]

_LOGGER = logging.getLogger(__name__)


type SMAConfigEntry = ConfigEntry[SMADataUpdateCoordinator | SMAHomeManagerCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: SMAConfigEntry) -> None:
    """Set up sma from a config entry."""

    if entry.data.get(CONF_DEVICE_TYPE) == DEVICE_TYPE_HOMEMANAGER:
        entry.runtime_data = await async_setup_homemanager(
            hass, entry, int(entry.data[CONF_SERIAL])
        )
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        return

    protocol = "https" if entry.data[CONF_SSL] else "http"
    url = f"{protocol}://{entry.data[CONF_HOST]}"

    sma = SMAWebConnect(
        session=async_get_clientsession(
            hass=hass, verify_ssl=entry.data[CONF_VERIFY_SSL]
        ),
        url=url,
        password=entry.data[CONF_PASSWORD],
        group=entry.data[CONF_GROUP],
    )

    coordinator = SMADataUpdateCoordinator(hass, entry, sma)
    entry.async_on_unload(coordinator.async_close_sma_session)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Ensure the SMA session closes when Home Assistant stops
    async def _async_handle_shutdown(event: Event) -> None:
        await coordinator.async_close_sma_session()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_handle_shutdown)
    )


async def async_unload_entry(hass: HomeAssistant, entry: SMAConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: SMAConfigEntry) -> None:
    """Migrate entry."""

    _LOGGER.debug("Migrating from version %s", entry.version)

    if entry.version == 1:
        if entry.minor_version == 1:
            minor_version = 2
            hass.config_entries.async_update_entry(
                entry, unique_id=str(entry.unique_id), minor_version=minor_version
            )

    _LOGGER.debug("Migration successful")


async def async_setup_homemanager(
    hass: HomeAssistant, entry: SMAConfigEntry, serial: int
) -> SMAHomeManagerCoordinator:
    """Start listening for a Home Manager 2.0 and return its coordinator."""
    coordinator = SMAHomeManagerCoordinator(hass, entry, serial)
    try:
        transport = await async_listen(hass, coordinator.async_handle_telegram)
    except OSError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_bind",
        ) from err

    @callback
    def _async_stop_listening(_event: Event | None = None) -> None:
        transport.close()
        coordinator.cancel_timeout()

    entry.async_on_unload(_async_stop_listening)
    # Shutdown does not unload config entries, so stop listening there too.
    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_listening)
    )
    return coordinator
