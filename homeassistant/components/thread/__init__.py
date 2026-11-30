"""The Thread integration."""

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .dataset_store import (
    DatasetAddResult,
    DatasetEntry,
    async_add_dataset,
    async_get_dataset,
    async_get_dataset_id,
    async_get_dataset_source,
    async_get_preferred_dataset,
    async_get_store,
    async_update_dataset,
)
from .network_change import (
    BorderRouterManager,
    ManagedBorderRouter,
    async_change_channel,
    async_list_managed_networks,
    async_merge_network,
    async_move_network,
    async_register_border_router_manager,
    async_rotate_network_key,
)
from .pending_dataset import (
    NetworkHold,
    PropagationWindows,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_run_dataset_change,
)
from .websocket_api import async_setup as async_setup_ws_api

__all__ = [
    "DOMAIN",
    "BorderRouterManager",
    "DatasetAddResult",
    "DatasetEntry",
    "ManagedBorderRouter",
    "NetworkHold",
    "PropagationWindows",
    "async_add_dataset",
    "async_change_channel",
    "async_get_dataset",
    "async_get_dataset_id",
    "async_get_dataset_lock",
    "async_get_dataset_source",
    "async_get_preferred_dataset",
    "async_get_propagation_windows",
    "async_get_store",
    "async_list_managed_networks",
    "async_merge_network",
    "async_move_network",
    "async_register_border_router_manager",
    "async_rotate_network_key",
    "async_run_dataset_change",
    "async_update_dataset",
]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Thread integration."""
    if not hass.config_entries.async_entries(DOMAIN):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}
            )
        )
    async_setup_ws_api(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
