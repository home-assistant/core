"""Diagnostics platform for the LED Infrared integration."""

from typing import Any

from homeassistant.core import HomeAssistant

from . import LEDIrConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: LEDIrConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""

    return dict(config_entry.data)
