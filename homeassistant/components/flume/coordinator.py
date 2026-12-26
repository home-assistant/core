"""The Flume integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import override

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


type FlumeConfigEntry = ConfigEntry[FlumeRuntimeData]


class FlumeCoordinator[_T](DataUpdateCoordinator[_T]):
    """Honor Retry-After even for refreshes queued during entity setup."""

    config_entry: FlumeConfigEntry
    _retry_at: float = 0

    async def _async_poll[_R](self, poll: Callable[[], Awaitable[_R]]) -> _R:
        """Run a poll and translate API errors."""
        if (delay := self._retry_at - self.hass.loop.time()) > 0:
            raise UpdateFailed("Flume rate limit exceeded", retry_after=delay)
        try:
            return await poll()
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
        """Return active device and rule pairs from the newest 50 notifications."""
        client = self.config_entry.runtime_data.client
        self.notifications = await self._async_poll(
            partial(
                client.list_notifications, read=None, sort_direction="DESC", limit=50
            )
        )
        return {
            (str(item.device_id), item.extra.event_rule_name)
            for item in self.notifications
            if item.device_id is not None and item.extra and item.extra.event_rule_name
        }
