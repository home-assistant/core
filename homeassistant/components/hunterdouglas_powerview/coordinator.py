"""Coordinate data for powerview devices."""

import asyncio
from collections.abc import Collection
from copy import copy
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from aiopvapi.automations import Automations
from aiopvapi.helpers.aiorequest import AioRequest, PvApiMaintenance
from aiopvapi.hub import Hub
from aiopvapi.resources.automation import Automation
from aiopvapi.resources.shade_data import PowerviewShadeData
from aiopvapi.shades import Shades

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import HUB_EXCEPTIONS
from .util import get_shade_ids

if TYPE_CHECKING:
    from .model import PowerviewConfigEntry

_LOGGER = logging.getLogger(__name__)


class PowerviewShadeUpdateCoordinator(DataUpdateCoordinator[PowerviewShadeData]):
    """DataUpdateCoordinator to gather data from a powerview hub."""

    config_entry: PowerviewConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: PowerviewConfigEntry,
        shades: Shades,
        hub: Hub,
    ) -> None:
        """Initialize DataUpdateCoordinator to gather data for specific Hub."""
        self.shades = shades
        self.hub = hub

        # The hub tends to crash if there are multiple radio operations at the same time
        # but it seems to handle all other requests that do not use RF without issue
        # so we have a lock to prevent multiple radio operations at the same time
        self.radio_operation_lock = asyncio.Lock()
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"powerview hub {hub.hub_address}",
            update_interval=timedelta(seconds=60),
        )

    @override
    async def _async_update_data(self) -> PowerviewShadeData:
        """Fetch data from shade endpoint."""

        try:
            shade_entries = await self.shades.get_shades()
        except PvApiMaintenance as error:
            # hub is undergoing maintenance, pause polling
            raise UpdateFailed(error) from error
        except HUB_EXCEPTIONS as error:
            raise UpdateFailed(
                f"Powerview Hub {self.hub.hub_address} did not return any data: {error}"
            ) from error

        if not shade_entries:
            raise UpdateFailed("No new shade data was returned")

        # only update if shade_entries is valid
        self.data.store_group_data(shade_entries)

        self.async_remove_stale_devices(
            {str(shade_id) for shade_id in shade_entries.processed}
        )

        return self.data

    @callback
    def async_remove_stale_devices(self, current_shade_ids: set[str]) -> None:
        """Remove shade devices the hub no longer reports."""
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if device.via_device_id is None:
                continue
            if not get_shade_ids(device) & current_shade_ids:
                _LOGGER.debug("removing stale shade device %s", device.name)
                device_registry.async_remove_device(device.id)


class PowerviewScheduleUpdateCoordinator(DataUpdateCoordinator[dict[int, Automation]]):
    """Fetch scheduled events from a Gen 1 or Gen 2 hub."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: PowerviewConfigEntry,
        request: AioRequest,
        hub: Hub,
        scene_ids: Collection[str],
    ) -> None:
        """Initialize the schedule coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"PowerView schedules at {hub.hub_address}",
            update_interval=timedelta(seconds=60),
        )
        self.hub = hub
        self._automations = Automations(request)
        self._scene_ids = scene_ids
        self._schedule_lock = asyncio.Lock()

    @override
    async def _async_update_data(self) -> dict[int, Automation]:
        """Fetch schedules and resolve new scene associations."""
        schedules: dict[int, Automation] = {}
        async with self._schedule_lock:
            previous = self.data or {}
            try:
                data = await self._automations.get_automations(fetch_scene_data=False)
                for schedule_id, automation in data.processed.items():
                    if automation.scene_id not in self._scene_ids:
                        continue
                    existing = previous.get(schedule_id)
                    if (
                        existing is not None
                        and existing.scene_id == automation.scene_id
                    ):
                        schedule = copy(existing)
                        schedule.raw_data = automation.raw_data
                    else:
                        await automation.fetch_associated_scene_data()
                        schedule = automation
                    schedules[schedule_id] = schedule
            except HUB_EXCEPTIONS as err:
                raise UpdateFailed(err) from err
        return schedules

    async def async_set_schedule_state(self, schedule_id: int, enabled: bool) -> None:
        """Set the enabled state of a schedule."""
        async with self._schedule_lock:
            if (schedule := self.data.get(schedule_id)) is None:
                raise HomeAssistantError(
                    "The PowerView schedule is no longer available"
                )
            # The library changes the enabled flag before sending the request.
            updated_schedule = copy(schedule)
            updated_schedule.raw_data = schedule.raw_data
            try:
                await updated_schedule.set_state(enabled)
            except HUB_EXCEPTIONS as err:
                raise HomeAssistantError(
                    "Could not update the PowerView schedule"
                ) from err
            self.async_set_updated_data({**self.data, schedule_id: updated_schedule})
