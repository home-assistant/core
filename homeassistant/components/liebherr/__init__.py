"""The Liebherr integration."""

import asyncio
from datetime import datetime
import logging

from pyliebherrhomeapi import LiebherrClient
from pyliebherrhomeapi.exceptions import (
    LiebherrAuthenticationError,
    LiebherrConnectionError,
    LiebherrTimeoutError,
)

from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval

from .const import DEVICE_SCAN_INTERVAL, DOMAIN
from .coordinator import LiebherrConfigEntry, LiebherrCoordinator, LiebherrData

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.COVER,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: LiebherrConfigEntry) -> None:
    """Set up Liebherr from a config entry."""
    # Create shared API client
    client = LiebherrClient(
        api_key=entry.data[CONF_API_KEY],
        session=async_get_clientsession(hass),
    )

    # Fetch device list to create coordinators
    try:
        devices = await client.get_devices()
    except LiebherrAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_api_key",
        ) from err
    except (LiebherrConnectionError, LiebherrTimeoutError) as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err

    # Create a coordinator for each device (may be empty if no devices)
    data = LiebherrData(client=client)
    for device in devices:
        coordinator = LiebherrCoordinator(
            hass=hass,
            config_entry=entry,
            client=client,
            device_id=device.device_id,
        )
        data.coordinators[device.device_id] = coordinator

    await asyncio.gather(
        *(
            coordinator.async_config_entry_first_refresh()
            for coordinator in data.coordinators.values()
        )
    )

    # Store runtime data
    entry.runtime_data = data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Start SSE push streams for the initial devices
    for coordinator in data.coordinators.values():
        coordinator.async_start_stream()

    # Schedule periodic scan for new devices
    async def _async_scan_for_new_devices(_now: datetime) -> None:
        """Scan for new devices added to the account."""
        try:
            devices = await client.get_devices()
        except (
            LiebherrAuthenticationError,
            LiebherrConnectionError,
            LiebherrTimeoutError,
        ):
            _LOGGER.debug("Failed to scan for new devices")
            return
        # pylint: disable-next=home-assistant-broad-exception-caught
        except Exception:
            _LOGGER.exception("Unexpected error scanning for new devices")
            return

        # Remove stale devices no longer returned by the API
        current_device_ids = {device.device_id for device in devices}
        device_registry = dr.async_get(hass)
        for device_entry in dr.async_entries_for_config_entry(
            device_registry, entry.entry_id
        ):
            device_ids = {
                identifier[1]
                for identifier in device_entry.identifiers
                if identifier[0] == DOMAIN
            }
            if device_ids - current_device_ids:
                for device_id in device_ids:
                    if coordinator := data.coordinators.pop(device_id, None):
                        await coordinator.async_shutdown()
                device_registry.async_remove_device(device_entry.id)

        # Add new devices
        new_coordinators: list[LiebherrCoordinator] = []
        for device in devices:
            if device.device_id not in data.coordinators:
                coordinator = LiebherrCoordinator(
                    hass=hass,
                    config_entry=entry,
                    client=client,
                    device_id=device.device_id,
                )
                await coordinator.async_refresh()
                if not coordinator.last_update_success:
                    _LOGGER.debug("Failed to set up new device %s", device.device_id)
                    continue
                data.coordinators[device.device_id] = coordinator
                new_coordinators.append(coordinator)
                coordinator.async_start_stream()

        if new_coordinators:
            async_dispatcher_send(
                hass,
                f"{DOMAIN}_new_device_{entry.entry_id}",
                new_coordinators,
            )

    entry.async_on_unload(
        async_track_time_interval(
            hass, _async_scan_for_new_devices, DEVICE_SCAN_INTERVAL
        )
    )


async def async_unload_entry(hass: HomeAssistant, entry: LiebherrConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
