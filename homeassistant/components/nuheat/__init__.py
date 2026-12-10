"""Support for NuHeat thermostats."""

from chemelex_nuheat import NuHeatApiError, NuHeatAuthError, NuHeatClient

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestBaseError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
    OAuth2Session,
    async_get_config_entry_implementation,
)

from .const import CONF_SERIAL_NUMBER, DOMAIN
from .coordinator import NuHeatCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [Platform.CLIMATE]


type NuHeatConfigEntry = ConfigEntry[NuHeatCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: NuHeatConfigEntry) -> None:
    """Set up NuHeat from an OAuth config entry."""
    if CONF_TOKEN not in entry.data:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="legacy_migration_required",
        )

    try:
        implementation = await async_get_config_entry_implementation(hass, entry)
    except ImplementationUnavailableError as err:
        raise ConfigEntryNotReady(
            "NuHeat OAuth implementation temporarily unavailable"
        ) from err

    oauth_session = OAuth2Session(hass, entry, implementation)

    async def async_access_token(force_refresh: bool) -> str:
        if force_refresh:
            token = {**oauth_session.token, "expires_at": 0}
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_TOKEN: token}
            )
        try:
            await oauth_session.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError as err:
            raise NuHeatAuthError("NuHeat authorization expired") from err
        except OAuth2TokenRequestBaseError as err:
            raise NuHeatApiError("Unable to refresh NuHeat authorization") from err
        return oauth_session.token["access_token"]

    api = NuHeatClient(
        async_get_clientsession(hass), async_access_token, include_schedule_details=True
    )
    coordinator = NuHeatCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: NuHeatConfigEntry) -> None:
    """Unload NuHeat."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: NuHeatConfigEntry) -> None:
    """Migrate a legacy thermostat entry to reauthentication."""
    if entry.version == 1:
        hass.config_entries.async_update_entry(
            entry, data={CONF_SERIAL_NUMBER: entry.data[CONF_SERIAL_NUMBER]}, version=2
        )


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    config_entry: NuHeatConfigEntry,
    device_entry: dr.AnyDeviceEntry,
) -> bool:
    """Allow removal of thermostats no longer associated with the account."""
    if config_entry.state is not ConfigEntryState.LOADED:
        return False
    coordinator = config_entry.runtime_data
    return coordinator.last_update_success and not any(
        coordinator.is_thermostat_present(identifier[1])
        for identifier in device_entry.identifiers
        if identifier[0] == DOMAIN
    )
