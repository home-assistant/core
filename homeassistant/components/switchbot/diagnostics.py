"""Diagnostics support for switchbot integration."""

from typing import Any

from switchbot import SwitchbotModel

from homeassistant.components import bluetooth
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import CONF_ENCRYPTION_KEY, CONF_KEY_ID
from .coordinator import SwitchbotConfigEntry

TO_REDACT = [CONF_KEY_ID, CONF_ENCRYPTION_KEY]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: SwitchbotConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data

    service_info = bluetooth.async_last_service_info(
        hass, coordinator.ble_device.address, connectable=coordinator.connectable
    )

    diagnostics: dict[str, Any] = {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "service_info": service_info,
    }
    if coordinator.model is SwitchbotModel.LOCK_ULTRA:
        # Includes the raw config byte, which carries bits that are not decoded.
        settings = coordinator.quick_key_settings
        if settings is not None and (function := settings["function"]) is not None:
            settings = settings | {"function": function.name.lower()}
        diagnostics["quick_key_settings"] = settings
    return diagnostics
