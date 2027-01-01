"""The Control4 integration."""

from dataclasses import dataclass
import logging
from typing import Any

from aiohttp import client_exceptions
from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import BadCredentials

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    aiohttp_client,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    API_RETRY_TIMES,
    CLIMATE_VARIABLES,
    CONF_CONTROLLER_UNIQUE_ID,
    CONTROL4_DIMMER_VARS,
    CONTROL4_NON_DIMMER_VAR,
    COVER_VARIABLES,
    DOMAIN,
    ROOM_VARIABLES,
)
from .coordinator import Control4DataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
]


@dataclass
class Control4RuntimeData:
    """Control4 runtime data."""

    account: C4Account
    controller_unique_id: str
    director: C4Director
    director_all_items: list[dict[str, Any]]
    director_model: str
    director_sw_version: str
    ui_configuration: dict[str, Any] | None
    climate_coordinator: Control4DataUpdateCoordinator
    cover_coordinator: Control4DataUpdateCoordinator
    dimmer_coordinator: Control4DataUpdateCoordinator
    non_dimmer_coordinator: Control4DataUpdateCoordinator
    room_coordinator: Control4DataUpdateCoordinator


type Control4ConfigEntry = ConfigEntry[Control4RuntimeData]


async def call_c4_api_retry(func, *func_args):
    """Call C4 API function and retry on failure."""
    exc = None
    for i in range(API_RETRY_TIMES):
        try:
            return await func(*func_args)
        except client_exceptions.ClientError as exception:
            _LOGGER.debug(
                "Attempt %d/%d failed connecting to Control4 account API: %s",
                i + 1,
                API_RETRY_TIMES,
                exception,
            )
            exc = exception

    raise ConfigEntryNotReady(
        "Failed to connect to Control4 account API after"
        f" {API_RETRY_TIMES} attempts: {exc}"
    ) from exc


async def async_migrate_entry(hass: HomeAssistant, entry: Control4ConfigEntry) -> None:
    """Migrate old config entries."""
    if entry.minor_version < 2:

        @callback
        def add_controller_id(entity_entry: er.RegistryEntry) -> dict[str, str] | None:
            # Sensors already include the controller ID
            if not entity_entry.unique_id.isdecimal():
                return None
            return {
                "new_unique_id": (
                    f"{entry.data[CONF_CONTROLLER_UNIQUE_ID]}_{entity_entry.unique_id}"
                )
            }

        await er.async_migrate_entries(hass, entry.entry_id, add_controller_id)
        hass.config_entries.async_update_entry(entry, minor_version=2)


async def async_setup_entry(hass: HomeAssistant, entry: Control4ConfigEntry) -> None:
    """Set up Control4 from a config entry."""
    account_session = aiohttp_client.async_get_clientsession(hass)

    config = entry.data
    account = C4Account(config[CONF_USERNAME], config[CONF_PASSWORD], account_session)
    try:
        await account.get_account_bearer_token()
    except client_exceptions.ClientError as exception:
        raise ConfigEntryNotReady(
            f"Error connecting to Control4 account API to get bearer token: {exception}"
        ) from exception
    except BadCredentials as exception:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_credentials",
        ) from exception

    controller_unique_id: str = config[CONF_CONTROLLER_UNIQUE_ID]

    director_token_dict = await call_c4_api_retry(
        account.get_director_bearer_token, controller_unique_id
    )

    director_session = aiohttp_client.async_get_clientsession(hass, verify_ssl=False)
    director = C4Director(
        config[CONF_HOST], director_token_dict[CONF_TOKEN], director_session
    )

    controller_href = (await call_c4_api_retry(account.get_account_controllers))["href"]
    director_sw_version = await call_c4_api_retry(
        account.get_controller_os_version, controller_href
    )

    _, model, mac_address = controller_unique_id.split("_", 3)
    director_model = model.upper()

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, controller_unique_id)},
        connections={(dr.CONNECTION_NETWORK_MAC, mac_address)},
        manufacturer="Control4",
        name=controller_unique_id,
        model=director_model,
        sw_version=director_sw_version,
    )

    # Store all items found on controller for platforms to use
    try:
        director_all_items: list[dict[str, Any]] = await director.get_all_item_info()
    except (TimeoutError, client_exceptions.ClientError) as err:
        raise ConfigEntryNotReady(
            f"Timeout connecting to Control4 controller at {config[CONF_HOST]}"
        ) from err

    # Check if OS version is 3 or higher to get UI configuration
    ui_configuration: dict[str, Any] | None = None
    if int(director_sw_version.split(".")[0]) >= 3:
        try:
            ui_configuration = await director.get_ui_configuration()
        except (TimeoutError, client_exceptions.ClientError) as err:
            raise ConfigEntryNotReady(
                "Timeout getting UI configuration from"
                f" Control4 controller at {config[CONF_HOST]}"
            ) from err

    climate_coordinator = Control4DataUpdateCoordinator(
        hass, entry, "climate", CLIMATE_VARIABLES
    )
    cover_coordinator = Control4DataUpdateCoordinator(
        hass, entry, "cover", COVER_VARIABLES
    )
    dimmer_coordinator = Control4DataUpdateCoordinator(
        hass, entry, "dimmer light", {*CONTROL4_DIMMER_VARS}
    )
    non_dimmer_coordinator = Control4DataUpdateCoordinator(
        hass, entry, "non-dimmer light", {CONTROL4_NON_DIMMER_VAR}
    )
    room_coordinator = Control4DataUpdateCoordinator(
        hass, entry, "room", ROOM_VARIABLES
    )

    entry.runtime_data = Control4RuntimeData(
        account=account,
        controller_unique_id=controller_unique_id,
        director=director,
        director_all_items=director_all_items,
        director_model=director_model,
        director_sw_version=director_sw_version,
        ui_configuration=ui_configuration,
        climate_coordinator=climate_coordinator,
        cover_coordinator=cover_coordinator,
        dimmer_coordinator=dimmer_coordinator,
        non_dimmer_coordinator=non_dimmer_coordinator,
        room_coordinator=room_coordinator,
    )

    for coordinator in (
        climate_coordinator,
        cover_coordinator,
        dimmer_coordinator,
        non_dimmer_coordinator,
        room_coordinator,
    ):
        await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: Control4ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def get_items_of_category(
    hass: HomeAssistant, entry: Control4ConfigEntry, category: str
):
    """Return a list of all Control4 items with the specified category."""
    return [
        item
        for item in entry.runtime_data.director_all_items
        if "categories" in item and category in item["categories"]
    ]
