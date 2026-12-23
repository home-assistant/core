"""Arcam component."""

import asyncio
from asyncio import timeout
from contextlib import AsyncExitStack
import logging

from arcam.fmj.client import Client
from arcam.fmj.errors import ConnectionFailed
from arcam.fmj.packets import AmxDuetResponse

from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import CONF_AMXDUET, DEFAULT_SCAN_INTERVAL
from .coordinator import (
    ArcamFmjConfigEntry,
    ArcamFmjCoordinator,
    ArcamFmjRuntimeData,
    async_store_amxduet,
)

_LOGGER = logging.getLogger(__name__)


PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: ArcamFmjConfigEntry) -> None:
    """Set up config entry."""
    client = Client(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        amxduet=entry.data.get(CONF_AMXDUET),
    )

    coordinators: dict[int, ArcamFmjCoordinator] = {}
    for zone in (1, 2):
        coordinator = ArcamFmjCoordinator(hass, entry, client, zone)
        coordinators[zone] = coordinator

    # Register the zone 1 device before forwarding platforms so the other zones'
    # entities can link to it via via_device_id.
    device_registry = dr.async_get(hass)
    zone1_device = device_registry.async_get_or_create_from_info(
        config_entry_id=entry.entry_id,
        device_info=coordinators[1].device_info,
    )
    for zone, coordinator in coordinators.items():
        if zone != 1:
            coordinator.device_info.via_device_id = zone1_device.id

    entry.runtime_data = ArcamFmjRuntimeData(client, coordinators)

    entry.async_create_background_task(
        hass,
        _run_client(hass, entry, DEFAULT_SCAN_INTERVAL),
        "arcam_fmj",
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ArcamFmjConfigEntry) -> None:
    """Cleanup before removing config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def _run_client(
    hass: HomeAssistant,
    entry: ArcamFmjConfigEntry,
    interval: float,
) -> None:
    client = entry.runtime_data.client
    coordinators = entry.runtime_data.coordinators

    @callback
    def _async_packet_received(packet: object) -> None:
        # The client asks the device for its AMX data on every connection.
        if isinstance(packet, AmxDuetResponse):
            async_store_amxduet(hass, entry, packet)

    while True:
        try:
            async with AsyncExitStack() as stack:
                async with timeout(interval):
                    await client.start()
                stack.push_async_callback(client.stop)
                stack.enter_context(client.listen(_async_packet_received))

                _LOGGER.debug("Client connected %s", client.host)

                try:
                    for coordinator in coordinators.values():
                        await stack.enter_async_context(
                            coordinator.async_monitor_client()
                        )

                    await client.process()
                finally:
                    _LOGGER.debug("Client disconnected %s", client.host)

        except ConnectionFailed:
            pass
        except TimeoutError:
            continue
        except Exception:
            _LOGGER.exception("Unexpected exception, aborting arcam client")
            return

        await asyncio.sleep(interval)
