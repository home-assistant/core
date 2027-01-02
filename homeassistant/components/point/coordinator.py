"""Define a data update coordinator for Point."""

from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
import logging
from typing import Any, override

from aiohttp import ClientResponseError
from pypoint import Device, PointSession

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import parse_datetime

from .const import DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type PointConfigEntry = ConfigEntry[PointDataUpdateCoordinator]


class PointDataUpdateCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Class to manage fetching Point data from the API."""

    config_entry: PointConfigEntry

    def __init__(
        self, hass: HomeAssistant, point: PointSession, config_entry: PointConfigEntry
    ) -> None:
        """Initialize."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            config_entry=config_entry,
        )
        self.point = point
        self.device_updates: dict[str, datetime] = {}
        self._known_devices: set[str] = set()
        self._known_homes: set[str] = set()
        self.new_home_callback: Callable[[str], None] | None = None
        self.new_device_callbacks: list[Callable[[str], None]] = []
        self.data: dict[str, dict[str, Any]] = {}

    @override
    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        if not await self.point.update():
            raise UpdateFailed("Failed to fetch data from Point")

        if new_homes := set(self.point.homes) - self._known_homes:
            _LOGGER.debug("Found new homes: %s", new_homes)
            device_registry = dr.async_get(self.hass)
            for home_id in new_homes:
                # Register the home before its child devices so they can resolve
                # it as their via_device parent when their entities are created.
                device_registry.async_get_or_create(
                    config_entry_id=self.config_entry.entry_id,
                    identifiers={(DOMAIN, home_id)},
                    manufacturer="Minut",
                    name=self.point.homes[home_id]["name"],
                )
                if self.new_home_callback:
                    self.new_home_callback(home_id)
            self._known_homes.update(new_homes)

        device_ids = {device.device_id for device in self.point.devices}
        if new_devices := device_ids - self._known_devices:
            _LOGGER.debug("Found new devices: %s", new_devices)
            for device_id in new_devices:
                for callback in self.new_device_callbacks:
                    callback(device_id)
            self._known_devices.update(new_devices)

        for device in self.point.devices:
            last_updated = parse_datetime(device.last_update)
            if (
                not last_updated
                or device.device_id not in self.device_updates
                or self.device_updates[device.device_id] < last_updated
            ):
                self.device_updates[device.device_id] = (
                    last_updated or datetime.fromtimestamp(0)
                )
                self.data[device.device_id] = {
                    k: await self._async_read_sensor(device, k)
                    for k in ("temperature", "humidity", "sound_pressure")
                }
        return self.data

    async def _async_read_sensor(self, device: Device, sensor_type: str) -> Any:
        """Read a sensor value, returning None if the device has no such sensor."""
        try:
            return await device.sensor(sensor_type)
        except ClientResponseError as err:
            if err.status == HTTPStatus.NOT_FOUND:
                return None
            raise
