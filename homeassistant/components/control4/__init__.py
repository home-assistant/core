"""The Control4 integration."""

from dataclasses import dataclass
from typing import Any

from aiohttp import client_exceptions
from pyControl4.account import C4Account
from pyControl4.director import C4Director
from pyControl4.error_handling import C4Exception, NotFound, Unauthorized

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    aiohttp_client,
    device_registry as dr,
    entity_registry as er,
)

from .const import (
    CLIMATE_VARIABLES,
    CONF_CONTROLLER_UNIQUE_ID,
    CONTROL4_DIMMER_VARS,
    CONTROL4_NON_DIMMER_VAR,
    COVER_VARIABLES,
    DOMAIN,
    ROOM_VARIABLES,
)
from .coordinator import Control4DataUpdateCoordinator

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
    controller_unique_id: str = config[CONF_CONTROLLER_UNIQUE_ID]
    try:
        await account.get_account_bearer_token()
        director_token_dict = await account.get_director_bearer_token(
            controller_unique_id
        )
        controller = await account.get_account_controllers()
        director_sw_version = await account.get_controller_os_version(
            controller["href"]
        )
    except Unauthorized as exception:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_credentials",
        ) from exception
    except NotFound as exception:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="controller_not_found",
        ) from exception
    except (TimeoutError, client_exceptions.ClientError, C4Exception) as exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="account_communication_error",
        ) from exception

    director_session = aiohttp_client.async_get_clientsession(hass, verify_ssl=False)
    director = C4Director(
        config[CONF_HOST], director_token_dict[CONF_TOKEN], director_session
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
    except (TimeoutError, client_exceptions.ClientError, C4Exception) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="controller_communication_error",
            translation_placeholders={"host": config[CONF_HOST]},
        ) from err

    # Check if OS version is 3 or higher to get UI configuration
    ui_configuration: dict[str, Any] | None = None
    if int(director_sw_version.split(".")[0]) >= 3:
        try:
            ui_configuration = await director.get_ui_configuration()
        except (TimeoutError, client_exceptions.ClientError, C4Exception) as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="controller_communication_error",
                translation_placeholders={"host": config[CONF_HOST]},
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
