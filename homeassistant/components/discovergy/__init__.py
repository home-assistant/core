"""The Discovergy integration."""

import asyncio

from pydiscovergy import Discovergy
from pydiscovergy.authentication import BasicAuth
import pydiscovergy.error as discovergyError

from homeassistant.components.recorder import DOMAIN as RECORDER_DOMAIN
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.httpx_client import create_async_httpx_client
from homeassistant.helpers.singleton import singleton
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, STATISTIC_DESCRIPTIONS
from .coordinator import (
    DiscovergyConfigEntry,
    DiscovergyStatisticsCoordinator,
    DiscovergyUpdateCoordinator,
)

PLATFORMS = [Platform.SENSOR]

_API_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_api_lock")


@singleton(_API_LOCK)
def _get_api_lock(hass: HomeAssistant) -> asyncio.Lock:
    """Return the lock shared by all requests to the inexogy API."""
    # inexogy rejects more than one concurrent connection per client IP
    return asyncio.Lock()


async def async_setup_entry(hass: HomeAssistant, entry: DiscovergyConfigEntry) -> None:
    """Set up Discovergy from a config entry."""
    client = Discovergy(
        email=entry.data[CONF_EMAIL],
        password=entry.data[CONF_PASSWORD],
        httpx_client=create_async_httpx_client(hass),
        authentication=BasicAuth(),
    )

    api_lock = _get_api_lock(hass)
    try:
        # try to get meters from api to check if credentials
        # are still valid and for later use;
        # if no exception is raised everything is fine to go
        async with api_lock:
            meters = await client.meters()
    except discovergyError.InvalidLogin as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
        ) from err
    except Exception as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect_meters_setup",
        ) from err

    # Init coordinators for meters
    coordinators = []
    for meter in meters:
        # Create coordinator for meter, set config entry and fetch initial data,
        # so we have data when entities are added
        coordinator = DiscovergyUpdateCoordinator(
            hass=hass,
            config_entry=entry,
            meter=meter,
            discovergy_client=client,
            api_lock=api_lock,
        )
        await coordinator.async_config_entry_first_refresh()
        if (
            meter.measurement_type in STATISTIC_DESCRIPTIONS
            and RECORDER_DOMAIN in hass.config.components
        ):
            statistics = DiscovergyStatisticsCoordinator(
                hass=hass,
                config_entry=entry,
                meter=meter,
                discovergy_client=client,
                api_lock=api_lock,
            )
            # No entity uses the statistics, so the coordinator needs a listener to poll
            entry.async_on_unload(statistics.async_add_listener(lambda: None))
            entry.async_create_background_task(
                hass,
                statistics.async_refresh(),
                f"discovergy statistics {meter.meter_id}",
            )
        coordinators.append(coordinator)

    entry.runtime_data = coordinators
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_reload_entry))


async def async_unload_entry(hass: HomeAssistant, entry: DiscovergyConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_reload_entry(hass: HomeAssistant, entry: DiscovergyConfigEntry) -> None:
    """Handle an options update."""
    await hass.config_entries.async_reload(entry.entry_id)
