"""Coordinator for myUplink."""

import asyncio.timeouts
from dataclasses import dataclass, field
from datetime import timedelta
import logging
from typing import override

from aiohttp import ClientError
from myuplink import Device, DevicePoint, MyUplinkAPI, System

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

SMART_HOME_MODE_TIMEOUT = 10  # seconds


@dataclass
class CoordinatorData:
    """Represent coordinator data."""

    systems: list[System]
    devices: dict[str, Device]
    points: dict[str, dict[str, DevicePoint]]
    smart_home_modes: dict[str, str | None] = field(default_factory=dict)


type MyUplinkConfigEntry = ConfigEntry[MyUplinkDataCoordinator]


class MyUplinkDataCoordinator(DataUpdateCoordinator[CoordinatorData]):
    """Coordinator for myUplink data."""

    config_entry: MyUplinkConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: MyUplinkConfigEntry, api: MyUplinkAPI
    ) -> None:
        """Initialize myUplink coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name="myuplink",
            update_interval=timedelta(seconds=60),
        )
        self.api = api
        # Platform of the entity that replaces a deprecated sensor, by unique ID,
        # as chosen when the entities were created
        self.deprecated_sensor_replacements: dict[str, Platform] = {}
        # Systems whose smart home mode can't be read, to log only the changes.
        self._smart_home_mode_failing: set[str] = set()

    @override
    async def _async_update_data(self) -> CoordinatorData:
        """Fetch data from the myUplink API."""
        async with asyncio.timeout(45):
            # Get systems
            systems = await self.api.async_get_systems()

            devices: dict[str, Device] = {}
            points: dict[str, dict[str, DevicePoint]] = {}
            device_ids = [
                device.deviceId for system in systems for device in system.devices
            ]
            for device_id in device_ids:
                # Get device info
                api_device_info = await self.api.async_get_device(device_id)
                devices[device_id] = api_device_info

                # Get device points (data)
                api_device_points = await self.api.async_get_device_points(device_id)
                point_info: dict[str, DevicePoint] = {}
                for point in api_device_points:
                    point_info[point.parameter_id] = point

                points[device_id] = point_info

        # Optional per system: a failed or slow read mustn't fail the update.
        smart_home_modes: dict[str, str | None] = {}
        for system in systems:
            try:
                async with asyncio.timeout(SMART_HOME_MODE_TIMEOUT):
                    mode = await self.api.async_get_smart_home_mode(system.id)
            except (ClientError, TimeoutError) as err:
                if system.id not in self._smart_home_mode_failing:
                    self._smart_home_mode_failing.add(system.id)
                    _LOGGER.info(
                        "Smart home mode unavailable for system %s: %r", system.id, err
                    )
                smart_home_modes[system.id] = None
            else:
                if system.id in self._smart_home_mode_failing:
                    self._smart_home_mode_failing.discard(system.id)
                    _LOGGER.info(
                        "Smart home mode available again for system %s", system.id
                    )
                smart_home_modes[system.id] = mode.get("smartHomeMode")

        return CoordinatorData(
            systems=systems,
            devices=devices,
            points=points,
            smart_home_modes=smart_home_modes,
        )
