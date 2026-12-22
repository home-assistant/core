"""The openhardwaremonitor component."""

from pyopenhwmon import OHMError

from homeassistant.const import CONF_ENTITY_NAMESPACE, CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady

from .const import PLATFORMS
from .sensor import OpenHardwareMonitorConfigEntry, OpenHardwareMonitorData


async def async_setup_entry(
    hass: HomeAssistant, entry: OpenHardwareMonitorConfigEntry
) -> None:
    """Set up Open Hardware Monitor from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]
    namespace = entry.data.get(CONF_ENTITY_NAMESPACE)
    data = OpenHardwareMonitorData(hass, host, port, namespace)
    try:
        await data.async_initialize()
    except OHMError as err:
        if err.transient:
            raise ConfigEntryNotReady from err
        raise ConfigEntryError(f"Error communicating with {host}:{port}") from err
    entry.runtime_data = data
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: OpenHardwareMonitorConfigEntry
) -> None:
    """Unload an Open Hardware Monitor config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
