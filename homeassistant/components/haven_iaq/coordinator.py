"""Coordinator for HAVEN local API polling."""

from datetime import timedelta
from typing import override

from haveniaq import DeviceInfo, HavenApiError, HavenClient, SensorData

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER

UPDATE_INTERVAL = timedelta(minutes=1)

type HavenConfigEntry = ConfigEntry[
    HavenMonitorCoordinator | HavenControllerCoordinator
]


class HavenDataUpdateCoordinator[T](DataUpdateCoordinator[T]):
    """Coordinate sequential polling of a HAVEN device."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HavenConfigEntry,
        client: HavenClient,
        info: DeviceInfo,
    ) -> None:
        """Initialize the coordinator."""
        host = entry.data[CONF_HOST]
        super().__init__(
            hass,
            logger=LOGGER,
            name=f"{DOMAIN}_{host}",
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.client = client
        self.info = info


class HavenMonitorCoordinator(HavenDataUpdateCoordinator[SensorData]):
    """Poll air-quality readings for a HAVEN monitor."""

    @override
    async def _async_update_data(self) -> SensorData:
        try:
            return await self.client.get_sensors()
        except HavenApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_error",
            ) from err


class HavenControllerCoordinator(HavenDataUpdateCoordinator[dict[int, bool]]):
    """Poll relay states for a HAVEN Controller."""

    @override
    async def _async_update_data(self) -> dict[int, bool]:
        try:
            data = await self.client.get_controller()
        except HavenApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_error",
            ) from err
        return {relay.relay_id: relay.state for relay in data.relays}
