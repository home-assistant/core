"""The Honeywell Lyric integration."""

from aiolyric import Lyric

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    aiohttp_client,
    config_entry_oauth2_flow,
    config_validation as cv,
    device_registry as dr,
)
from homeassistant.helpers.typing import ConfigType

from .api import (
    ConfigEntryLyricClient,
    LyricLocalOAuth2Implementation,
    OAuth2SessionLyric,
    get_account_id,
)
from .const import DOMAIN
from .coordinator import LyricConfigEntry, LyricDataUpdateCoordinator
from .entity import create_thermostat_device_info
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Honeywell Lyric integration."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LyricConfigEntry) -> None:
    """Set up Honeywell Lyric from a config entry."""
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, entry
        )
    )
    if not isinstance(implementation, LyricLocalOAuth2Implementation):
        raise TypeError("Unexpected auth implementation; can't find oauth client id")

    session = aiohttp_client.async_get_clientsession(hass)
    oauth_session = OAuth2SessionLyric(hass, entry, implementation)

    client = ConfigEntryLyricClient(session, oauth_session)

    client_id = implementation.client_id
    lyric = Lyric(client, client_id)

    coordinator = LyricDataUpdateCoordinator(
        hass,
        config_entry=entry,
        oauth_session=oauth_session,
        lyric=lyric,
    )

    # Fetch initial data so we have data when entities subscribe
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Entries used to share the domain as their unique ID
    if (
        entry.unique_id == DOMAIN
        and (account_id := get_account_id(coordinator.data)) is not None
        and not hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, account_id)
    ):
        hass.config_entries.async_update_entry(entry, unique_id=account_id)

    # Register the thermostat devices up front so the accessory (room sensor)
    # entities can resolve them as their via_device parent regardless of the
    # order the platforms are set up in.
    device_registry = dr.async_get(hass)
    for location in coordinator.data.locations:
        for device in location.devices:
            if device.device_class != "Thermostat":
                continue
            device_registry.async_get_or_create_from_info(
                config_entry_id=entry.entry_id,
                device_info=create_thermostat_device_info(device),
            )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: LyricConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: LyricConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Allow removing devices that Lyric reports as not being a thermostat."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    return any(
        device.device_class != "Thermostat"
        and (dr.CONNECTION_NETWORK_MAC, device.mac_id) in device_entry.identifiers
        for location in entry.runtime_data.data.locations
        for device in location.devices
    )
