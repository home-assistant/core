"""The SolarEdge integration."""

from aiosolaredge.v2 import (
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
    SolarEdgeV2,
    SolarEdgeV2Error,
)

from homeassistant.const import CONF_API_KEY, CONF_TOKEN, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_entry_oauth2_flow, device_registry as dr
from homeassistant.util import dt as dt_util

from .const import CONF_SITE_ID, DATA_API_CLIENT, DATA_MODULES_COORDINATOR, DOMAIN
from .coordinator import (
    SolarEdgeAuth,
    SolarEdgeModulesCoordinator,
    SolarEdgeSite,
    seconds_until_month_reset,
)
from .types import SolarEdgeConfigEntry, SolarEdgeData

PLATFORMS = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Set up SolarEdge from a config entry."""
    entry.runtime_data = SolarEdgeData()
    site_id = entry.data[CONF_SITE_ID]

    if CONF_TOKEN in entry.data:
        implementation = (
            await config_entry_oauth2_flow.async_get_config_entry_implementation(
                hass, entry
            )
        )
        oauth_session = config_entry_oauth2_flow.OAuth2Session(
            hass, entry, implementation
        )

        client = SolarEdgeV2(SolarEdgeAuth(hass, oauth_session))
        try:
            site = await client.site(site_id)
        except (AuthenticationError, PermissionDeniedError) as ex:
            raise ConfigEntryAuthFailed from ex
        except RateLimitError as ex:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key=(
                    "monthly_credit_limit" if ex.monthly_exhausted else "rate_limit"
                ),
                # SolarEdge may not say when the monthly allowance resets.
                retry_after=(
                    seconds_until_month_reset(dt_util.now())
                    if ex.monthly_exhausted and ex.retry_after is None
                    else ex.retry_after
                ),
            ) from ex
        except (SolarEdgeV2Error, ValueError) as ex:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_retrieve_details",
            ) from ex

        if (site.activation_status or "").lower() != "active":
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="site_not_active",
            )

        api = SolarEdgeSite(client, site_id)
        api.remember("site", site)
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
    elif CONF_API_KEY in entry.data:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="oauth_migration_required",
        )

    # Setup for username/password (modules statistics)
    if CONF_USERNAME in entry.data:
        coordinator = SolarEdgeModulesCoordinator(hass, entry)
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data[DATA_MODULES_COORDINATOR] = coordinator


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeConfigEntry) -> None:
    """Unload SolarEdge config entry."""
    if DATA_API_CLIENT not in entry.runtime_data:
        return  # Nothing to unload

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: SolarEdgeConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Remove a config entry from a device."""
    return (
        CONF_API_KEY not in config_entry.data
        and CONF_TOKEN not in config_entry.data
    )


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: SolarEdgeConfigEntry
) -> None:
    """Migrate legacy API-key entries to the OAuth-capable entry version."""
    if config_entry.version == 1:
        hass.config_entries.async_update_entry(
            config_entry,
            unique_id=config_entry.unique_id or config_entry.data[CONF_SITE_ID],
            version=2,
        )
