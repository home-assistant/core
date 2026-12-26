"""The LED Infrared integration."""

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

PLATFORMS: list[Platform] = [Platform.BUTTON, Platform.EVENT, Platform.LIGHT]


@dataclass
class LEDIrRuntimeData:
    """Data shared by the entities of a config entry."""

    # The effect or color the light was last set to by Home Assistant or the
    # remote, including effects that are not offered, or None while unknown.
    effect: str | None = None


type LEDIrConfigEntry = ConfigEntry[LEDIrRuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: LEDIrConfigEntry) -> None:
    """Set up LED Infrared from a config entry."""
    entry.runtime_data = LEDIrRuntimeData()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: LEDIrConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
