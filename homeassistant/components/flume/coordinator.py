"""The Flume integration."""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from typing import Any, override

from pyflumeng import (
    AsyncFlumeClient,
    Device,
    FlumeAuthError,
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

    notifications_coordinator: FlumeNotificationDataUpdateCoordinator
    devices: list[Device]
    client: AsyncFlumeClient
    polls: set[asyncio.Task[Any]] = field(default_factory=set)
    stopping: bool = False

    async def async_shutdown(self) -> None:
        """Finish rotating tokens before Home Assistant closes its HTTP session."""
        self.stopping = True
        if self.polls:
            await asyncio.wait(self.polls)


type FlumeConfigEntry = ConfigEntry[FlumeRuntimeData]


class FlumeCoordinator[_T](DataUpdateCoordinator[_T]):
    """Honor Retry-After even for refreshes queued during entity setup."""

    config_entry: FlumeConfigEntry
    _retry_at: float = 0

    async def _async_poll[_R](self, poll: Callable[[], Coroutine[Any, Any, _R]]) -> _R:
        """Run a poll and translate API errors."""
        runtime = self.config_entry.runtime_data
        if runtime.stopping:
            raise UpdateFailed("Home Assistant is stopping")
        if (delay := self._retry_at - self.hass.loop.time()) > 0:
            raise UpdateFailed("Flume rate limit exceeded", retry_after=delay)
        # Track debounced polls too so reload waits for rotated credentials.
        task = self.config_entry.async_create_task(self.hass, poll(), "Flume poll")
        runtime.polls.add(task)
        try:
            return await task
        except FlumeAuthError as err:
            raise ConfigEntryAuthFailed from err
        except FlumeRateLimitError as err:
            if err.retry_after_seconds is not None:
                self._retry_at = self.hass.loop.time() + err.retry_after_seconds
            raise UpdateFailed(
                "Flume rate limit exceeded", retry_after=err.retry_after_seconds
            ) from err
        except FLUME_ERRORS as err:
            raise UpdateFailed(f"Error communicating with Flume API: {err}") from err
        finally:
            runtime.polls.remove(task)


class FlumeDeviceDataUpdateCoordinator(FlumeCoordinator[UsageSummary]):
    """Data update coordinator for an individual flume device."""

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
        return await self._async_poll(
            partial(
                runtime.client.get_usage_summary,
                self._device_id,
                self._device_tz,
                scan_interval=DEVICE_SCAN_INTERVAL,
            ),
        )


class FlumeDeviceConnectionUpdateCoordinator(FlumeCoordinator[dict[str, Device]]):
    """Data update coordinator to read connected status from Devices endpoint."""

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

    @staticmethod
    def _by_id(devices: list[Device]) -> dict[str, Device]:
        return {str(device.id): device for device in devices if device.id is not None}

    @override
    async def _async_update_data(self) -> dict[str, Device]:
        """Update the device list."""
        runtime = self.config_entry.runtime_data
        return self._by_id(await self._async_poll(runtime.client.list_devices))


class FlumeNotificationDataUpdateCoordinator(FlumeCoordinator[set[tuple[str, str]]]):
    """Data update coordinator for flume notifications."""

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
        """Return active device and rule pairs from the oldest 50 notifications."""
        client = self.config_entry.runtime_data.client
        self.notifications = await self._async_poll(
            partial(
                client.list_notifications, read=None, sort_direction="ASC", limit=50
            )
        )
        return {
            (str(item.device_id), item.extra.event_rule_name)
            for item in self.notifications
            if item.device_id is not None and item.extra and item.extra.event_rule_name
        }
