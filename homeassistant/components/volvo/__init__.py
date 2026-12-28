"""The Volvo integration."""

import asyncio

from volvocarsapi.api import VolvoCarsApi
from volvocarsapi.auth import VOLVOID_MIGRATION_URL, is_legacy_client
from volvocarsapi.models import VolvoApiException, VolvoAuthException, VolvoCarsVehicle

from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2BaseImplementation,
    LocalOAuth2Implementation,
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from .api import VolvoAuth, VolvoOAuth2RefreshWrapper
from .const import CONF_VIN, DATA_REFRESH_FORBIDDEN, DOMAIN, PLATFORMS
from .coordinator import (
    VolvoConfigEntry,
    VolvoContext,
    VolvoFastIntervalCoordinator,
    VolvoMediumIntervalCoordinator,
    VolvoRuntimeData,
    VolvoSlowIntervalCoordinator,
    VolvoVerySlowIntervalCoordinator,
)
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Volvo integration."""

    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VolvoConfigEntry) -> None:
    """Set up Volvo from a config entry."""

    api = await _async_auth_and_create_api(hass, entry)
    context = await _async_create_context(api)

    # Different interval coordinators are in place to keep the number
    # of requests under 10000 per day.
    fast_coordinator = VolvoFastIntervalCoordinator(hass, entry, context)
    medium_coordinator = VolvoMediumIntervalCoordinator(hass, entry, context)
    slow_coordinator = VolvoSlowIntervalCoordinator(hass, entry, context)
    very_slow_coordinator = VolvoVerySlowIntervalCoordinator(hass, entry, context)

    await asyncio.gather(
        *(
            c.async_config_entry_first_refresh()
            for c in (
                fast_coordinator,
                medium_coordinator,
                slow_coordinator,
                very_slow_coordinator,
            )
        )
    )

    entry.runtime_data = VolvoRuntimeData(
        fast_coordinator,
        medium_coordinator,
        slow_coordinator,
        very_slow_coordinator,
        context,
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: VolvoConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: VolvoConfigEntry) -> None:
    """Remove a config entry."""
    hass.data.get(DATA_REFRESH_FORBIDDEN, {}).pop(entry.entry_id, None)


async def _async_auth_and_create_api(
    hass: HomeAssistant, entry: VolvoConfigEntry
) -> VolvoCarsApi:
    implementation = await async_get_config_entry_implementation(hass, entry)
    _async_check_volvoid_migration(hass, entry, implementation)

    oauth_session = OAuth2Session(
        hass, entry, VolvoOAuth2RefreshWrapper(hass, entry.entry_id, implementation)
    )
    web_session = async_get_clientsession(hass)
    auth = VolvoAuth(web_session, oauth_session)
    api = VolvoCarsApi(
        web_session,
        auth,
        entry.data[CONF_API_KEY],
        entry.data[CONF_VIN],
    )

    try:
        await api.async_get_access_token()
    except VolvoAuthException as err:
        raise ConfigEntryAuthFailed from err
    except VolvoApiException as err:
        raise ConfigEntryNotReady from err

    return api


async def _async_create_context(api: VolvoCarsApi) -> VolvoContext:
    vehicle = await _async_load_vehicle(api)
    supported_commands = await _async_load_supported_commands(api)
    return VolvoContext(api, vehicle, supported_commands)


async def _async_load_vehicle(api: VolvoCarsApi) -> VolvoCarsVehicle:
    try:
        vehicle = await api.async_get_vehicle_details()
    except VolvoAuthException as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="unauthorized",
            translation_placeholders={"message": ex.message},
        ) from ex
    except VolvoApiException as err:
        raise ConfigEntryNotReady from err

    if vehicle is None:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="no_vehicle")

    return vehicle


async def _async_load_supported_commands(api: VolvoCarsApi) -> list[str]:
    try:
        commands = await api.async_get_commands()
    except VolvoAuthException as ex:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="unauthorized",
            translation_placeholders={"message": ex.message},
        ) from ex
    except VolvoApiException as err:
        raise ConfigEntryNotReady from err

    return [c.command for c in commands if c is not None]


@callback
def _async_check_volvoid_migration(
    hass: HomeAssistant,
    entry: VolvoConfigEntry,
    implementation: AbstractOAuth2BaseImplementation,
) -> None:
    issue_id = f"volvoid_migration_{entry.entry_id}"

    if isinstance(implementation, LocalOAuth2Implementation) and is_legacy_client(
        implementation.client_id
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            config_entry_id=entry.entry_id,
            is_fixable=True,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="volvoid_migration",
            translation_placeholders={"name": entry.title},
            learn_more_url=VOLVOID_MIGRATION_URL,
            data={"entry_id": entry.entry_id},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
