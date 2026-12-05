"""Diagnostics support for SolarEdge."""

from typing import Any

from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import DATA_MODULES_COORDINATOR
from .types import SolarEdgeConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SolarEdgeConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime_data = entry.runtime_data
    diagnostics: dict[str, Any] = {
        "web_login_configured": CONF_USERNAME in entry.data,
    }
    if coordinator := runtime_data.get("v2_coordinator"):
        state = coordinator.state
        inventory = state["inventory"]
        diagnostics["v2"] = {
            "last_update_success": coordinator.last_update_success,
            # Battery readings are keyed by serial number, so only count them.
            "readings": {
                key: reading.value
                for key, reading in (coordinator.data or {}).items()
                if "_battery_" not in key
            },
            "battery_readings": sum(
                "_battery_" in key for key in coordinator.data or {}
            ),
            "devices": (
                {key: len(devices) for key, devices in inventory.items()}
                if inventory is not None
                else None
            ),
            "permissions": state.get("permissions", {}),
            "quota_kind": state.get("quota_kind"),
            "failures": state["failures"],
        }
    if modules_coordinator := runtime_data.get(DATA_MODULES_COORDINATOR):
        diagnostics["modules_last_update_success"] = (
            modules_coordinator.last_update_success
        )
    return diagnostics
