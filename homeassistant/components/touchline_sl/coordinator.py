"""Define an object to manage fetching Touchline SL data."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from aiohttp import ClientError
from pytouchlinesl import Module, OperatingMode, Zone
from pytouchlinesl.client import RothAPIError
from pytouchlinesl.client.models import GlobalScheduleModel

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

_LOGGER = logging.getLogger(__name__)


@dataclass
class TouchlineSLModuleData:
    """Provide type safe way of accessing module data from the coordinator."""

    module: Module
    zones: dict[int, Zone]
    schedules: dict[str, GlobalScheduleModel]
    operating_mode: OperatingMode | None
    writable_operating_modes: tuple[OperatingMode, ...]


type TouchlineSLConfigEntry = ConfigEntry[list[TouchlineSLModuleCoordinator]]


class TouchlineSLModuleCoordinator(DataUpdateCoordinator[TouchlineSLModuleData]):
    """A coordinator to manage the fetching of Touchline SL data."""

    config_entry: TouchlineSLConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: TouchlineSLConfigEntry, module: Module
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            logger=_LOGGER,
            config_entry=config_entry,
            name=f"Touchline SL ({module.name})",
            update_interval=timedelta(seconds=30),
        )

        self.module = module

    @override
    async def _async_update_data(self) -> TouchlineSLModuleData:
        """Fetch data from the upstream API and pre-process into the right format."""
        try:
            zones = await self.module.zones()
            schedules = await self.module.schedules()
            operating_mode = await self.module.operating_mode()
        except RothAPIError as error:
            if error.status == 401:
                # Trigger a reauthentication if the data update fails due to
                # bad authentication.
                raise ConfigEntryAuthFailed from error
            raise UpdateFailed(error) from error

        try:
            writable_operating_modes = await self.module.writable_operating_modes()
        except RothAPIError, ClientError, TimeoutError:
            # Installer-menu access is optional; keep zone data available.
            _LOGGER.debug("Could not read writable operating modes for %s", self.name)
            writable_operating_modes = ()

        return TouchlineSLModuleData(
            module=self.module,
            zones={z.id: z for z in zones},
            schedules={s.name: s for s in schedules},
            operating_mode=operating_mode,
            writable_operating_modes=writable_operating_modes,
        )
