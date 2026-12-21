"""Diagnostics support for AnyList."""

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import AnyListConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: AnyListConfigEntry
) -> dict[str, Any]:
    """Return connection and list diagnostics without exposing private data."""
    coordinator = config_entry.runtime_data
    client = coordinator.client
    state = coordinator.data
    lists = client.lists

    return {
        "sync": {
            "last_update_success": coordinator.last_update_success,
            "error_type": (
                type(coordinator.last_exception).__name__
                if not coordinator.last_update_success
                and coordinator.last_exception is not None
                else None
            ),
            "loaded_once": state.loaded_once,
            "client_ready": client.ready.is_set(),
        },
        "realtime": {"connected": client.realtime.connected.is_set()},
        "shopping_lists": {
            "count": len(state.shopping_lists),
            "pending_operations": (
                lists.queue.pending_count + lists.legacy_queue.pending_count
                if lists is not None
                else None
            ),
            "item_count": sum(
                len(shopping_list.items)
                for shopping_list in state.shopping_lists.values()
            ),
            "completed_item_count": sum(
                item.checked
                for shopping_list in state.shopping_lists.values()
                for item in shopping_list.items
            ),
        },
    }
