"""The mill component."""

from datetime import timedelta

from aiohttp import ClientError
from mill import Mill
from mill_local import Mill as MillLocal

from homeassistant.const import CONF_IP_ADDRESS, CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, async_noop
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CLOUD, CONNECTION_TYPE, DOMAIN, LOCAL
from .coordinator import (
    MillConfigEntry,
    MillDataUpdateCoordinator,
    MillHistoricDataUpdateCoordinator,
)
from .services import async_setup_services

PLATFORMS = [Platform.CLIMATE, Platform.NUMBER, Platform.SELECT, Platform.SENSOR]

__all__ = ["CLOUD", "CONNECTION_TYPE", "DOMAIN", "LOCAL"]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Mill integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MillConfigEntry) -> None:
    """Set up the Mill heater."""
    if entry.data.get(CONNECTION_TYPE) == LOCAL:
        mill_data_connection = MillLocal(
            entry.data[CONF_IP_ADDRESS],
            websession=async_get_clientsession(hass),
        )
        update_interval = timedelta(seconds=15)
    else:
        mill_data_connection = Mill(
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            websession=async_get_clientsession(hass),
        )
        update_interval = timedelta(seconds=30)

        historic_data_coordinator = MillHistoricDataUpdateCoordinator(
            hass,
            entry,
            mill_data_connection=mill_data_connection,
        )
        historic_data_coordinator.async_add_listener(async_noop)
        await historic_data_coordinator.async_config_entry_first_refresh()
    try:
        if not await mill_data_connection.connect():
            raise ConfigEntryNotReady
    except TimeoutError as error:
        raise ConfigEntryNotReady from error
    data_coordinator = MillDataUpdateCoordinator(
        hass, entry, mill_data_connection, update_interval
    )

    await data_coordinator.async_config_entry_first_refresh()
    entry.runtime_data = data_coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MillConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: MillConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1 and entry.minor_version < 2:
        unique_id = entry.unique_id
        if entry.data.get(CONNECTION_TYPE) == LOCAL:
            # Local entries used the IP address as unique ID. The MAC address
            # stays the same when the IP address changes. Prefer the MAC address
            # in the device registry, because the IP address can belong to
            # another heater now.
            mac_address = next(
                (
                    value
                    for device in dr.async_entries_for_config_entry(
                        dr.async_get(hass), entry.entry_id
                    )
                    for connection_type, value in device.connections
                    if connection_type == dr.CONNECTION_NETWORK_MAC
                ),
                None,
            )
            if mac_address is None:
                mill_data_connection = MillLocal(
                    entry.data[CONF_IP_ADDRESS],
                    websession=async_get_clientsession(hass),
                )
                try:
                    status = await mill_data_connection.connect()
                except (ClientError, TimeoutError) as error:
                    raise ConfigEntryNotReady from error
                mac_address = status["mac_address"]
            unique_id = dr.format_mac(mac_address)
            # Core removes one of two entries with the same unique ID at startup.
            if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, unique_id):
                raise ConfigEntryError(
                    translation_domain=DOMAIN,
                    translation_key="heater_already_configured",
                )
        hass.config_entries.async_update_entry(
            entry, unique_id=unique_id, minor_version=2
        )
