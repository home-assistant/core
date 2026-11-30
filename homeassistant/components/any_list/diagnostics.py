"""Diagnostics support for AnyList."""

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import AnyListConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: AnyListConfigEntry
) -> dict[str, Any]:
    """Return diagnostics without exposing account or shopping list contents."""
    coordinator = config_entry.runtime_data
    state = coordinator.data

    return {
        "last_update_success": coordinator.last_update_success,
        "last_error_type": (
            type(coordinator.last_exception).__name__
            if coordinator.last_exception is not None
            else None
        ),
        "loaded_once": state.loaded_once,
        "shopping_list_count": len(state.shopping_lists),
        "item_count": sum(
            len(shopping_list.items) for shopping_list in state.shopping_lists.values()
        ),
        "completed_item_count": sum(
            item.checked
            for shopping_list in state.shopping_lists.values()
            for item in shopping_list.items
        ),
    }
