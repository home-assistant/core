"""The Thread integration."""

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .border_router import (
    BorderRouterFeature,
    ThreadBorderRouter,
    async_change_channel,
    async_check_network_not_changing,
    async_create_network,
    async_follow_pending_dataset,
    async_merge_network,
    async_register_border_router,
    async_rotate_network_key,
    async_set_network,
    new_network_dataset_tlvs,
)
from .const import DEFAULT_CHANNEL, DOMAIN
from .dataset_change import async_get_dataset_changes
from .dataset_store import (
    DatasetAddResult,
    DatasetEntry,
    async_add_dataset,
    async_get_dataset,
    async_get_dataset_source,
    async_get_network_dataset,
    async_get_preferred_dataset,
    async_update_dataset,
    dataset_extended_pan_id,
)
from .llm_api import async_register_llm_api
from .websocket_api import async_setup as async_setup_ws_api

__all__ = [
    "DEFAULT_CHANNEL",
    "DOMAIN",
    "BorderRouterFeature",
    "DatasetAddResult",
    "DatasetEntry",
    "ThreadBorderRouter",
    "async_add_dataset",
    "async_change_channel",
    "async_check_network_not_changing",
    "async_create_network",
    "async_follow_pending_dataset",
    "async_get_dataset",
    "async_get_dataset_changes",
    "async_get_dataset_source",
    "async_get_network_dataset",
    "async_get_preferred_dataset",
    "async_merge_network",
    "async_register_border_router",
    "async_rotate_network_key",
    "async_set_network",
    "async_update_dataset",
    "dataset_extended_pan_id",
    "new_network_dataset_tlvs",
]

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the Thread integration."""
    # Stopping runs the shutdown jobs added before it started
    async_get_dataset_changes(hass)
    if not hass.config_entries.async_entries(DOMAIN):
        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN, context={"source": SOURCE_IMPORT}
            )
        )
    async_setup_ws_api(hass)
    async_register_llm_api(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up a config entry."""


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
