"""Data update coordinator for WMS WebControl pro."""

import asyncio
from collections.abc import Callable, Iterable
from datetime import timedelta
import logging
from typing import override

import aiohttp
from wmspro.destination import Destination
from wmspro.webcontrol import WebControlPro

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=60)
COMMAND_REFRESH_DELAY = 5
COMMAND_REFRESH_INTERVAL = 10
COMMAND_REFRESH_MAX_READS = 12
# 1 initial delay plus 11 intervals keeps command follow-ups near 120 seconds.
AVAILABILITY_FAILURE_THRESHOLD = 3

type WebControlProCoordinatorConfigEntry = ConfigEntry[WebControlProCoordinator]


class WebControlProCoordinator(DataUpdateCoordinator[None]):
    """Coordinate WMS WebControl pro destination updates.

    Home Assistant owns the normal 60-second coordinator schedule and entity
    listener lifecycle. WMS-specific behavior is provided here for refreshing
    individual destinations, debouncing their availability, and following up on
    commands without changing the normal coordinator schedule.
    """

    config_entry: WebControlProCoordinatorConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: WebControlProCoordinatorConfigEntry,
        hub: WebControlPro,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass=hass,
            logger=_LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} coordinator",
            update_interval=SCAN_INTERVAL,
        )
        self.hub = hub
        self._destination_order: list[int] = []
        self._destination_failures: dict[int, int] = {}
        self._destination_available: dict[int, bool] = {}
        self._destination_follow_up_tasks: dict[int, asyncio.Task[None]] = {}

    @override
    async def async_shutdown(self) -> None:
        """Cancel destination follow-ups and shut down the coordinator."""
        self.async_cancel_destination_follow_ups()
        await super().async_shutdown()

    @override
    async def _async_update_data(self) -> None:
        """Handle the standard DataUpdateCoordinator polling cycle.

        The WMS API exposes one destination status request at a time, so this
        hook refreshes all destinations sequentially. Destinations which fail
        are moved behind successful destinations for the next cycle, preventing
        a repeatedly busy device from consistently delaying the others.
        """
        if not self._destination_order:
            self._destination_order = list(self.hub.dests)

        successful_destinations: list[int] = []
        pending_destinations: list[int] = []
        failed_destinations: list[int] = []
        for dest_id in self._destination_order:
            if dest_id in self._destination_follow_up_tasks:
                pending_destinations.append(dest_id)
                continue
            dest = self.hub.dests[dest_id]
            if await self.async_refresh_destination(dest):
                successful_destinations.append(dest_id)
            else:
                failed_destinations.append(dest_id)
        self._destination_order = (
            successful_destinations + pending_destinations + failed_destinations
        )

    async def async_refresh_destination(self, dest: Destination) -> bool:
        """Refresh one destination using WMS-specific retry and availability.

        A single request is intentional because the library's default retries
        can multiply the load on a busy radio. Availability is debounced across
        consecutive failures so transient busy responses do not mark the entity
        unavailable immediately.
        """
        try:
            success = await dest.refresh(retries=1)
        except aiohttp.ClientError, TimeoutError:
            success = False

        if success:
            self._destination_failures[dest.id] = 0
            self._destination_available[dest.id] = dest.available
        else:
            failures = self._destination_failures.get(dest.id, 0) + 1
            self._destination_failures[dest.id] = failures
            if failures >= AVAILABILITY_FAILURE_THRESHOLD:
                self._destination_available[dest.id] = False
                _LOGGER.warning("Failed to refresh destination %s", dest)

        return success

    def destination_available(self, dest: Destination) -> bool:
        """Return WMS-specific debounced availability for a destination."""
        # Start unavailable until the first successful read establishes state.
        return self._destination_available.get(dest.id, False)

    @callback
    def async_schedule_destination_refresh(
        self,
        dests: Destination | Iterable[Destination],
        complete: Callable[[], bool] | None = None,
        *,
        max_reads: int = COMMAND_REFRESH_MAX_READS,
    ) -> None:
        """Schedule destination-only follow-ups after a WMS command.

        This custom fast refresh path does not use ``async_request_refresh``,
        so it does not poll the whole hub or reset the regular 60-second
        schedule. A later command for any of the same destinations replaces its
        existing follow-up task.
        """
        dest_list = (dests,) if isinstance(dests, Destination) else tuple(dests)
        for dest in dest_list:
            self.async_cancel_destination_follow_up(dest)

        task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_destination_follow_up(dest_list, complete, max_reads),
            f"{DOMAIN} destination follow-up",
        )
        for dest in dest_list:
            self._destination_follow_up_tasks[dest.id] = task

        # pywmspro updates action parameters locally after a successful command.
        self.async_update_listeners()

    async def _async_destination_follow_up(
        self,
        dests: tuple[Destination, ...],
        complete: Callable[[], bool] | None,
        max_reads: int,
    ) -> None:
        """Run a WMS command follow-up until complete or read-limited.

        The first read is delayed to allow the command to reach the device;
        subsequent reads continue at the shorter command cadence. Each read
        updates coordinator listeners directly, preserving standard
        CoordinatorEntity state updates without triggering a hub-wide refresh.
        """
        try:
            delay = COMMAND_REFRESH_DELAY
            for read_number in range(max_reads):
                await asyncio.sleep(delay)
                for dest in dests:
                    await self.async_refresh_destination(dest)
                self.async_update_listeners()
                if complete is not None and complete():
                    return
                if read_number == 0:
                    delay = COMMAND_REFRESH_INTERVAL
        finally:
            current_task = asyncio.current_task()
            for dest in dests:
                if self._destination_follow_up_tasks.get(dest.id) is current_task:
                    self._destination_follow_up_tasks.pop(dest.id)

    @callback
    def async_cancel_destination_follow_up(self, dest: Destination) -> None:
        """Cancel the custom follow-up task containing a destination."""
        if task := self._destination_follow_up_tasks.pop(dest.id, None):
            # A scene schedules one shared task for all destinations in its room.
            for dest_id, pending_task in list(
                self._destination_follow_up_tasks.items()
            ):
                if pending_task is task:
                    self._destination_follow_up_tasks.pop(dest_id)
            task.cancel()

    @callback
    def async_cancel_destination_follow_ups(self) -> None:
        """Cancel all custom follow-up tasks, including on config entry unload."""
        tasks = set(self._destination_follow_up_tasks.values())
        self._destination_follow_up_tasks.clear()
        for task in tasks:
            task.cancel()
