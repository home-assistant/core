"""Coordinator for OPNsense device tracker updates."""

from datetime import timedelta
import logging
from typing import Any, override

from aiohttp import ClientResponseError
from aiopnsense import (
    OPNsenseBelowMinFirmware,
    OPNsenseClient,
    OPNsenseConnectionError,
    OPNsenseInvalidAuth,
    OPNsenseInvalidURL,
    OPNsensePrivilegeMissing,
    OPNsenseSSLError,
    OPNsenseTimeoutError,
    OPNsenseUnknownFirmware,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import SCAN_INTERVAL
from .types import DeviceDetailsByMAC, OPNsenseConfigEntry

_LOGGER = logging.getLogger(__name__)


class OPNsenseDeviceTrackerCoordinator(DataUpdateCoordinator[DeviceDetailsByMAC]):
    """Coordinator for OPNsense device tracker updates."""

    config_entry: OPNsenseConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: OPNsenseConfigEntry,
        client: OPNsenseClient,
        interfaces: list[str],
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="OPNsense Device Tracker",
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
        )
        self.client = client
        self.interfaces = interfaces

    def _get_mac_addrs(self, devices: tuple[object, ...]) -> DeviceDetailsByMAC:
        """Create dict with mac address keys from list of devices."""
        out_devices: DeviceDetailsByMAC = {}
        for device in devices:
            if not isinstance(device, dict):
                raise UpdateFailed("Invalid ARP entry returned by OPNsense")
            if not self.interfaces or device["intf_description"] in self.interfaces:
                formatted_mac = format_mac(device["mac"])
                out_devices[formatted_mac] = device
        return out_devices

    @override
    async def _async_update_data(self) -> DeviceDetailsByMAC:
        """Fetch data from OPNsense."""
        try:
            table = await self.client.get_arp_entries(resolve_hostnames=True)
        except (
            OPNsenseInvalidAuth,
            OPNsenseInvalidURL,
            OPNsensePrivilegeMissing,
            OPNsenseSSLError,
            OPNsenseBelowMinFirmware,
            OPNsenseUnknownFirmware,
        ) as err:
            raise ConfigEntryError(f"Error with OPNsense configuration: {err}") from err
        except (
            OPNsenseConnectionError,
            OPNsenseTimeoutError,
        ) as err:
            raise UpdateFailed(
                f"Error communicating with OPNsense router: {err}"
            ) from err

        if table is None:
            raise UpdateFailed("No ARP data returned by OPNsense")

        return self._get_mac_addrs(table.raw_rows)


class OPNsenseFirmwareCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll OPNsense for router firmware updates."""

    def __init__(
        self, hass: HomeAssistant, entry: OPNsenseConfigEntry, client: OPNsenseClient
    ) -> None:
        """Initialize the firmware coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="OPNsense firmware",
            update_interval=timedelta(hours=1),
            config_entry=entry,
        )
        self.entry = entry
        self.client = client

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch firmware status."""
        try:
            firmware_info = await self.client.get_firmware_update_info()
        except (OPNsensePrivilegeMissing, ClientResponseError) as err:
            if isinstance(err, ClientResponseError) and err.status != 403:
                raise UpdateFailed(
                    f"Error communicating with OPNsense router: {err}"
                ) from err
            self.entry.runtime_data.firmware_privilege_missing = True
            return {}
        except (OPNsenseConnectionError, OPNsenseTimeoutError) as err:
            raise UpdateFailed(
                f"Error communicating with OPNsense router: {err}"
            ) from err
        if firmware_info is None:
            raise UpdateFailed("No firmware information returned by OPNsense")
        if not firmware_info:
            if self.entry.runtime_data.firmware_privilege_missing:
                return {}
            raise UpdateFailed("No firmware information returned by OPNsense")
        self.entry.runtime_data.firmware_privilege_missing = False
        return dict(firmware_info)
