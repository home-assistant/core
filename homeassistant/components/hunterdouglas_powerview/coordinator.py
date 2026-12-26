"""Coordinate data for powerview devices."""

import asyncio
from collections.abc import Mapping
from copy import copy
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from aiopvapi.automations import Automations
from aiopvapi.helpers.aiorequest import AioRequest, PvApiMaintenance
from aiopvapi.hub import Hub
from aiopvapi.resources.automation import Automation
from aiopvapi.resources.shade_data import PowerviewShadeData
from aiopvapi.scenes import Scenes
from aiopvapi.shades import Shades

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import HUB_EXCEPTIONS
from .util import get_shade_ids

if TYPE_CHECKING:
    from aiopvapi.resources.scene import Scene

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

        if not shade_entries or not shade_entries.processed:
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
        initial_scenes: Mapping[str, Scene],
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
        self._scene_request = Scenes(request)
        self._scene_data: Mapping[str, Scene] | None = initial_scenes
        self._schedule_lock = asyncio.Lock()

    @override
    async def _async_update_data(self) -> dict[int, Automation]:
        """Fetch schedules and associate them with the current scenes."""
        # fetch scene data only as required then update the automation with processed results
        async with self._schedule_lock:
            try:
                data = await self._automations.get_automations(fetch_scene_data=False)
                scenes = self._scene_data
                if scenes is None:
                    scenes = (await self._scene_request.get_scenes()).processed
            except HUB_EXCEPTIONS as err:
                raise UpdateFailed(err) from err
            self._scene_data = None
        schedules: dict[int, Automation] = {}
        for schedule_id, automation in data.processed.items():
            if (scene := scenes.get(automation.scene_id)) is None:
                _LOGGER.debug(
                    "Skipping PowerView schedule %s because scene %s is missing",
                    schedule_id,
                    automation.scene_id,
                )
                continue
            automation.set_associated_scene_data(scene)
            schedules[schedule_id] = automation
        return schedules

    async def async_set_schedule_state(self, schedule_id: int, enabled: bool) -> None:
        """Set the enabled state of a schedule."""
        async with self._schedule_lock:
            if (schedule := self.data.get(schedule_id)) is None:
                raise HomeAssistantError(
                    "The PowerView schedule is no longer available"
                )
            try:
                data = await self._automations.get_automations(fetch_scene_data=False)
                if (current := data.processed.get(schedule_id)) is None:
                    raise HomeAssistantError(
                        "The PowerView schedule is no longer available"
                    )

                # The hub replaces the full schedule when changing the enabled flag.
                if current.scene_id == schedule.scene_id:
                    updated_schedule = copy(schedule)
                    updated_schedule.raw_data = current.raw_data
                else:
                    scenes = (await self._scene_request.get_scenes()).processed
                    if (scene := scenes.get(current.scene_id)) is None:
                        raise HomeAssistantError(
                            "The scene for the PowerView schedule is no longer available"
                        )
                    current.set_associated_scene_data(scene)
                    updated_schedule = current
                await updated_schedule.set_state(enabled)
            except HUB_EXCEPTIONS as err:
                raise HomeAssistantError(
                    "Could not update the PowerView schedule"
                ) from err
            self.async_set_updated_data({**self.data, schedule_id: updated_schedule})
