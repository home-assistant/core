"""Coordinator for a Victron charger's paired connection."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from sensor_state_data import SensorUpdate
from victron_ble_control import Charger, ChargerData, VictronSmartError

from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothProcessorCoordinator,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# The charger accepts one connection at a time, so leave room for Victron's app
SCAN_INTERVAL = timedelta(minutes=5)

type VictronBLEConfigEntry = ConfigEntry[VictronBLERuntimeData]


@dataclass
class VictronBLERuntimeData:
    """The broadcast readings, and the paired connection if control is allowed."""

    broadcast: PassiveBluetoothProcessorCoordinator[SensorUpdate]
    control: VictronControlCoordinator | None
    platforms: list[Platform]


class VictronControlCoordinator(DataUpdateCoordinator[ChargerData]):
    """Reads the settings of one charger."""

    config_entry: VictronBLEConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: VictronBLEConfigEntry, address: str
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=SCAN_INTERVAL,
        )
        self.charger = Charger(address, entry.title)

    @override
    async def _async_update_data(self) -> ChargerData:
        """Read the charger."""
        try:
            return await self.charger.read()
        except VictronSmartError as err:
            raise UpdateFailed(str(err)) from err
