"""The GPSD integration."""

from dataclasses import dataclass

from gps.aiogps import aiogps

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import SIGNAL_UPDATE

PLATFORMS: list[Platform] = [Platform.SENSOR]


@dataclass
class GPSDData:
    """Runtime data for the GPSD integration."""

    client: aiogps
    satellites_received: bool = False


type GPSDConfigEntry = ConfigEntry[GPSDData]


async def async_setup_entry(hass: HomeAssistant, entry: GPSDConfigEntry) -> None:
    """Set up GPSD from a config entry."""
    data = GPSDData(
        client=aiogps(
            connection_args={
                "host": entry.data[CONF_HOST],
                "port": entry.data[CONF_PORT],
            },
            reconnect=2,
        )
    )
    entry.runtime_data = data

    async def _async_listen() -> None:
        """Read messages from gpsd and notify the sensor entities."""
        async with data.client:
            async for message in data.client:
                if isinstance(message, str):
                    continue
                message_class = message.get("class")
                if message_class == "SKY" and message.get("satellites") is not None:
                    data.satellites_received = True
                if message_class in ("SKY", "TPV"):
                    async_dispatcher_send(hass, f"{SIGNAL_UPDATE}-{entry.entry_id}")

    entry.async_create_background_task(hass, _async_listen(), "gpsd_listener")

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GPSDConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
