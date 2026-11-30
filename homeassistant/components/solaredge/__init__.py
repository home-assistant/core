"""The SolarEdge integration."""

import socket

from aiohttp import ClientError
from aiosolaredge import SolarEdge

from homeassistant.const import CONF_API_KEY, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)

from .const import CONF_SITE_ID, DATA_API_CLIENT, DATA_MODULES_COORDINATOR, DOMAIN
from .coordinator import SolarEdgeModulesCoordinator, SolarEdgeV2Coordinator
from .types import SolarEdgeConfigEntry, SolarEdgeData

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Set up SolarEdge from a config entry."""
    entry.runtime_data = SolarEdgeData()
    site_id = entry.data[CONF_SITE_ID]

    if entry.data.get("api_version") == 2:
        implementation = await async_get_config_entry_implementation(hass, entry)
        v2_coordinator = SolarEdgeV2Coordinator(
            hass, entry, OAuth2Session(hass, entry, implementation)
        )
        await v2_coordinator.async_config_entry_first_refresh()
        entry.runtime_data["v2_coordinator"] = v2_coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Setup for API key (sensors)
    if CONF_API_KEY in entry.data:
        session = async_get_clientsession(hass)
        api = SolarEdge(entry.data[CONF_API_KEY], session)

        try:
            response = await api.get_details(site_id)
        except (TimeoutError, ClientError, socket.gaierror) as ex:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_retrieve_details",
            ) from ex

        if "details" not in response:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="missing_details",
            )

        if response["details"].get("status", "").lower() != "active":
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="site_not_active",
            )

        entry.runtime_data[DATA_API_CLIENT] = api

        # Register the site device up front so per-battery devices can resolve it
        # as their via_device when their entities are created.
        device_registry = dr.async_get(hass)
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, site_id)},
            manufacturer="SolarEdge",
        )

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Setup for username/password (modules statistics)
    if CONF_USERNAME in entry.data:
        coordinator = SolarEdgeModulesCoordinator(hass, entry)
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data[DATA_MODULES_COORDINATOR] = coordinator


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Unload SolarEdge config entry."""
    if (
        DATA_API_CLIENT not in entry.runtime_data
        and "v2_coordinator" not in entry.runtime_data
    ):
        return  # Nothing to unload

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SolarEdgeConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    return CONF_API_KEY not in config_entry.data
