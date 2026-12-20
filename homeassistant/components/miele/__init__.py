"""The Miele integration."""

from pymiele import MieleAPI

from homeassistant.components.application_credentials import AuthImplementation
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.typing import ConfigType

from .api import AsyncConfigEntryAuth, DeviceSpecificAuth
from .const import CONF_DEVICE_SPECIFIC, DOMAIN
from .coordinator import (
    MieleAuxDataUpdateCoordinator,
    MieleConfigEntry,
    MieleDataUpdateCoordinator,
    MieleRuntimeData,
)
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.FAN,
    Platform.LIGHT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VACUUM,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up service actions."""
    async_setup_services(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: MieleConfigEntry) -> None:
    """Set up Miele from a config entry."""
    implementation = await async_get_config_entry_implementation(hass, entry)

    # Entries created before provider selection have legacy refresh tokens.
    if entry.data.get(CONF_DEVICE_SPECIFIC) and isinstance(
        implementation, AuthImplementation
    ):
        implementation = DeviceSpecificAuth(implementation)

    session = OAuth2Session(hass, entry, implementation)
    auth = AsyncConfigEntryAuth(async_get_clientsession(hass), session)
    await auth.async_get_access_token()

    # Setup MieleAPI and coordinator for data fetch
    _api = MieleAPI(auth)
    _coordinator = MieleDataUpdateCoordinator(hass, entry, _api)
    await _coordinator.async_config_entry_first_refresh()
    _aux_coordinator = MieleAuxDataUpdateCoordinator(hass, entry, _api)
    # Filling levels are optional. Their endpoint fails independently of the
    # appliance data, so a failure must not block setup of the whole entry.
    await _aux_coordinator.async_refresh()

    entry.runtime_data = MieleRuntimeData(_api, _coordinator, _aux_coordinator)

    entry.async_create_background_task(
        hass,
        entry.runtime_data.api.listen_events(
            data_callback=_coordinator.callback_update_data,
            actions_callback=_coordinator.callback_update_actions,
        ),
        "pymiele event listener",
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MieleConfigEntry) -> None:
    """Unload a config entry."""

    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: MieleConfigEntry, device_entry: dr.AnyDeviceEntry
) -> bool:
    """Remove a config entry from a device."""
    return not any(
        identifier
        for identifier in device_entry.identifiers
        if identifier[0] == DOMAIN
        and identifier[1] in config_entry.runtime_data.coordinator.data.devices
    )
