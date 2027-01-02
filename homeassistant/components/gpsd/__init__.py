"""The GPSD integration."""

import asyncio
from dataclasses import dataclass
import logging

from gps.aiogps import aiogps

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import (
    RECONNECT_MAX_DELAY,
    RECONNECT_MIN_DELAY,
    RX_TIMEOUT,
    SIGNAL_CONNECTION_STATE,
    SIGNAL_UPDATE,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

# Keep the library's default TCP keepalive options, plus a read timeout so a
# silently dead connection is detected instead of hanging forever.
ALIVE_OPTS = {
    "rx_timeout": RX_TIMEOUT,
    "SO_KEEPALIVE": 1,
    "TCP_KEEPIDLE": 2,
    "TCP_KEEPINTVL": 2,
    "TCP_KEEPCNT": 3,
}

CONNECTION_ERRORS = (OSError, TimeoutError, asyncio.IncompleteReadError)


@dataclass
class GPSDData:
    """Runtime data for the GPSD integration."""

    client: aiogps
    available: bool = True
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
            reconnect=0,
            alive_opts=ALIVE_OPTS,
        )
    )
    entry.runtime_data = data

    def _mark_unavailable() -> None:
        """Mark the entities unavailable and notify them."""
        if not data.available:
            return
        data.available = False
        data.satellites_received = False
        async_dispatcher_send(hass, f"{SIGNAL_CONNECTION_STATE}-{entry.entry_id}")

    async def _async_listen() -> None:
        """Read messages from gpsd and reconnect when the connection fails."""
        retry_delay = RECONNECT_MIN_DELAY
        while True:
            try:
                async with data.client:
                    connected = False
                    async for message in data.client:
                        reconnected = False
                        if not connected:
                            connected = True
                            retry_delay = RECONNECT_MIN_DELAY
                            _LOGGER.info("Connected to GPSD")
                            if not data.available:
                                data.available = True
                                reconnected = True
                        if not isinstance(message, str):
                            message_class = message.get("class")
                            if (
                                message_class == "SKY"
                                and message.get("satellites") is not None
                            ):
                                data.satellites_received = True
                            if message_class in ("SKY", "TPV"):
                                async_dispatcher_send(
                                    hass,
                                    f"{SIGNAL_UPDATE}-{entry.entry_id}-{message_class}",
                                )
                        if reconnected:
                            async_dispatcher_send(
                                hass, f"{SIGNAL_CONNECTION_STATE}-{entry.entry_id}"
                            )
            except asyncio.CancelledError:
                raise
            except CONNECTION_ERRORS as err:
                if data.available:
                    _LOGGER.warning("Connection to GPSD failed: %s", err)
                _mark_unavailable()
            except Exception:
                _mark_unavailable()
                raise
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, RECONNECT_MAX_DELAY)

    entry.async_create_background_task(hass, _async_listen(), "gpsd_listener")

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GPSDConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
