"""The GPSD integration."""

from gps.aiogps import aiogps

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import SIGNAL_UPDATE

PLATFORMS: list[Platform] = [Platform.SENSOR]

type GPSDConfigEntry = ConfigEntry[aiogps]


async def async_setup_entry(hass: HomeAssistant, entry: GPSDConfigEntry) -> None:
    """Set up GPSD from a config entry."""
    client = aiogps(
        connection_args={
            "host": entry.data[CONF_HOST],
            "port": entry.data[CONF_PORT],
        },
        reconnect=2,
    )
    entry.runtime_data = client

    async def _async_listen() -> None:
        """Read messages from gpsd and notify the sensor entities."""
        async with client:
            async for message in client:
                if isinstance(message, str):
                    continue
                if message.get("class") in ("SKY", "TPV"):
                    async_dispatcher_send(hass, SIGNAL_UPDATE)

    entry.async_create_background_task(hass, _async_listen(), "gpsd_listener")

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GPSDConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
