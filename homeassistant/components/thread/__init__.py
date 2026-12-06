"""The Thread integration."""

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .dataset_store import (
    DatasetAddResult,
    DatasetEntry,
    active_timestamp,
    async_add_dataset,
    async_get_dataset,
    async_get_dataset_id,
    async_get_dataset_source,
    async_get_preferred_dataset,
    async_get_store,
    async_update_dataset,
    dataset_extended_pan_id,
    datasets_equivalent,
)
from .network_change import (
    BorderRouterManager,
    BorderRoutersUnread,
    ManagedBorderRouter,
    NetworkDatasetConflict,
    async_change_channel,
    async_check_no_pending_dataset,
    async_drop_unless_landed,
    async_list_managed_networks,
    async_merge_network,
    async_move_network,
    async_newest_elsewhere,
    async_notify_network_changed,
    async_notify_network_stored,
    async_read_back_network,
    async_read_back_open_windows,
    async_register_border_router_manager,
    async_rotate_network_key,
)
from .pending_dataset import (
    DatasetChangeRefused,
    NetworkHold,
    PropagationWindows,
    after,
    async_check_not_stopping,
    async_dataset_change_lock,
    async_get_dataset_lock,
    async_get_propagation_windows,
    async_get_unconfirmed_changes,
    async_read_back_later,
    async_run_dataset_change,
    async_setup_dataset_changes,
)
from .websocket_api import async_setup as async_setup_ws_api

__all__ = [
    "DOMAIN",
    "BorderRouterManager",
    "BorderRoutersUnread",
    "DatasetAddResult",
    "DatasetChangeRefused",
    "DatasetEntry",
    "ManagedBorderRouter",
    "NetworkDatasetConflict",
    "NetworkHold",
    "PropagationWindows",
    "active_timestamp",
    "after",
    "async_add_dataset",
    "async_change_channel",
    "async_check_no_pending_dataset",
    "async_check_not_stopping",
    "async_dataset_change_lock",
    "async_drop_unless_landed",
    "async_get_dataset",
    "async_get_dataset_id",
    "async_get_dataset_lock",
    "async_get_dataset_source",
    "async_get_preferred_dataset",
    "async_get_propagation_windows",
    "async_get_store",
    "async_get_unconfirmed_changes",
    "async_list_managed_networks",
    "async_merge_network",
    "async_move_network",
    "async_newest_elsewhere",
    "async_notify_network_changed",
    "async_notify_network_stored",
    "async_read_back_later",
    "async_read_back_network",
    "async_register_border_router_manager",
    "async_rotate_network_key",
    "async_run_dataset_change",
    "async_update_dataset",
    "dataset_extended_pan_id",
    "datasets_equivalent",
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
    # A change still spreading at a restart is read back once it is through.
    hass.async_create_background_task(
        async_read_back_open_windows(hass), "thread read-back after a restart"
    )
    async_setup_ws_api(hass)
    async_setup_dataset_changes(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
