"""The Flume integration."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, override

from pyflumeng import (
    Device,
    FlumeAuthError,
    FlumeClient,
    FlumeRateLimitError,
    Notification,
    UsageSummary,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DEVICE_CONNECTION_SCAN_INTERVAL,
    DEVICE_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    NOTIFICATION_SCAN_INTERVAL,
)
from .util import FLUME_ERRORS


@dataclass
class FlumeRuntimeData:
    """Runtime data for the Flume config entry."""

    devices: list[Device]
    client: FlumeClient
    notifications_coordinator: FlumeNotificationDataUpdateCoordinator
    _stopped: bool = field(default=False, init=False)
    _polls: set[asyncio.Future[Any]] = field(default_factory=set, init=False)

    async def async_poll[_T](self, hass: HomeAssistant, poll: Callable[[], _T]) -> _T:
        """Track executor work that can rotate the single-use refresh token."""
        if self._stopped:
            raise UpdateFailed("Flume is unloading")
        job = hass.async_add_executor_job(poll)
        self._polls.add(job)
        job.add_done_callback(self._polls.discard)
        try:
            return await asyncio.shield(job)
        except FlumeAuthError as err:
            raise ConfigEntryAuthFailed from err
        except FlumeRateLimitError as err:
            raise UpdateFailed(
                "Flume rate limit exceeded", retry_after=err.retry_after_seconds
            ) from err
        except FLUME_ERRORS as err:
            raise UpdateFailed(f"Error communicating with Flume API: {err}") from err

    async def async_wait_for_polls(self) -> None:
        """Let in-flight requests save rotated credentials before reloading."""
        self._stopped = True
        if self._polls:
            await asyncio.wait(self._polls)


type FlumeConfigEntry = ConfigEntry[FlumeRuntimeData]


class FlumeDeviceDataUpdateCoordinator(DataUpdateCoordinator[UsageSummary]):
    """Data update coordinator for an individual flume device."""

    config_entry: FlumeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: FlumeConfigEntry,
        device_id: str,
        device_tz: str | None,
    ) -> None:
        """Initialize the Coordinator."""
        super().__init__(
            hass,
            config_entry=config_entry,
            name=DOMAIN,
            logger=LOGGER,
            update_interval=DEVICE_SCAN_INTERVAL,
        )

        self._device_id = device_id
        self._device_tz = device_tz

    @override
    async def _async_update_data(self) -> UsageSummary:
        """Get the latest usage totals from Flume."""
        runtime = self.config_entry.runtime_data
        return await runtime.async_poll(
            self.hass,
            partial(
                runtime.client.get_usage_summary,
                self._device_id,
                self._device_tz,
                scan_interval=DEVICE_SCAN_INTERVAL,
            ),
        )


class FlumeDeviceConnectionUpdateCoordinator(DataUpdateCoordinator[dict[str, Device]]):
    """Data update coordinator to read connected status from Devices endpoint."""

    config_entry: FlumeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: FlumeConfigEntry,
    ) -> None:
        """Initialize the Coordinator."""
        super().__init__(
            hass,
            config_entry=config_entry,
            name=DOMAIN,
            logger=LOGGER,
            update_interval=DEVICE_CONNECTION_SCAN_INTERVAL,
        )

        self.data = self._by_id(config_entry.runtime_data.devices)

    @staticmethod
    def _by_id(devices: list[Device]) -> dict[str, Device]:
        return {str(device.id): device for device in devices if device.id is not None}

    @override
    async def _async_update_data(self) -> dict[str, Device]:
        """Update the device list."""
        runtime = self.config_entry.runtime_data
        return self._by_id(
            await runtime.async_poll(self.hass, runtime.client.list_devices)
        )


class FlumeNotificationDataUpdateCoordinator(
    DataUpdateCoordinator[set[tuple[str, str]]]
):
    """Data update coordinator for flume notifications."""

    config_entry: FlumeConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: FlumeConfigEntry) -> None:
        """Initialize the Coordinator."""
        super().__init__(
            hass,
            config_entry=config_entry,
            name=DOMAIN,
            logger=LOGGER,
            update_interval=NOTIFICATION_SCAN_INTERVAL,
        )
        self.notifications: list[Notification] = []

    @override
    async def _async_update_data(self) -> set[tuple[str, str]]:
        """Return active device and rule pairs until the user deletes the alert."""
        runtime = self.config_entry.runtime_data
        self.notifications = await runtime.async_poll(
            self.hass, partial(runtime.client.list_notifications, read=None, limit=50)
        )
        return {
            (str(item.device_id), item.extra.event_rule_name)
            for item in self.notifications
            if item.device_id is not None and item.extra and item.extra.event_rule_name
        }
