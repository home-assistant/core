"""Coordinator for SleepIQ."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import logging
from typing import override

from asyncsleepiq import (
    AsyncSleepIQ,
    SleepIQAPIException,
    SleepIQSleeper,
    SleepIQTimeoutException,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=60)
LONGER_UPDATE_INTERVAL = timedelta(minutes=5)
SLEEP_DATA_UPDATE_INTERVAL = timedelta(hours=1)  # Sleep data doesn't change frequently

type SleepIQConfigEntry = ConfigEntry[SleepIQData]


class SleepIQDataUpdateCoordinator(DataUpdateCoordinator[None]):
    """SleepIQ data update coordinator."""

    config_entry: SleepIQConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SleepIQConfigEntry,
        client: AsyncSleepIQ,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.data[CONF_USERNAME]}@SleepIQ",
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client

    @override
    async def _async_update_data(self) -> None:
        tasks = [self.client.fetch_bed_statuses()] + [
            bed.foundation.update_foundation_status()
            for bed in self.client.beds.values()
        ]
        try:
            await asyncio.gather(*tasks)
        except SleepIQTimeoutException as err:
            raise UpdateFailedUnreachable(
                f"Timed out fetching SleepIQ data: {err}"
            ) from err
        except SleepIQAPIException as err:
            if err.code == HTTPStatus.UNAUTHORIZED:
                raise ConfigEntryAuthFailed from err
            raise UpdateFailed(f"Failed to fetch SleepIQ data: {err}") from err


class SleepIQPauseUpdateCoordinator(DataUpdateCoordinator[None]):
    """SleepIQ pause mode, favorite firmness and Responsive Air update coordinator."""

    config_entry: SleepIQConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SleepIQConfigEntry,
        client: AsyncSleepIQ,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.data[CONF_USERNAME]}@SleepIQPause",
            update_interval=LONGER_UPDATE_INTERVAL,
        )
        self.client = client
        self.responsive_air_sleepers: list[SleepIQSleeper] = []
        self.favorite_firmness_sleepers: list[SleepIQSleeper] = []

    @override
    async def _async_setup(self) -> None:
        sleepers = [
            sleeper for bed in self.client.beds.values() for sleeper in bed.sleepers
        ]
        # Checked once: polling an unsupported endpoint makes the library log in again.
        try:
            supported = await asyncio.gather(
                *[sleeper.has_responsive_air() for sleeper in sleepers]
            )
            # Not gathered with the above: a 404 here makes the library log in again,
            # which could fail a concurrent Responsive Air check.
            favorite_supported = await asyncio.gather(
                *[self._async_has_favorite_firmness(sleeper) for sleeper in sleepers]
            )
        except SleepIQTimeoutException as err:
            raise UpdateFailedUnreachable(
                f"Timed out checking SleepIQ feature support: {err}"
            ) from err
        self.responsive_air_sleepers = [
            sleeper
            for sleeper, available in zip(sleepers, supported, strict=True)
            if available
        ]
        self.favorite_firmness_sleepers = [
            sleeper
            for sleeper, available in zip(sleepers, favorite_supported, strict=True)
            if available
        ]

    async def _async_has_favorite_firmness(self, sleeper: SleepIQSleeper) -> bool:
        """Return whether the bed supports favorite firmness."""
        try:
            await sleeper.fetch_favsleepnumber()
        except SleepIQAPIException as err:
            # Other errors are left for the first refresh to report.
            if err.code == HTTPStatus.NOT_FOUND:
                return False
        return True

    @override
    async def _async_update_data(self) -> None:
        try:
            await asyncio.gather(
                *[bed.fetch_pause_mode() for bed in self.client.beds.values()],
                *[
                    sleeper.fetch_favsleepnumber()
                    for sleeper in self.favorite_firmness_sleepers
                ],
                *[
                    sleeper.fetch_responsive_air()
                    for sleeper in self.responsive_air_sleepers
                ],
            )
        except SleepIQTimeoutException as err:
            raise UpdateFailedUnreachable(
                f"Timed out fetching SleepIQ pause, favorite and Responsive Air data: {err}"
            ) from err
        except SleepIQAPIException as err:
            if err.code == HTTPStatus.UNAUTHORIZED:
                raise ConfigEntryAuthFailed from err
            raise UpdateFailed(
                f"Failed to fetch SleepIQ pause, favorite and Responsive Air data: {err}"
            ) from err


class SleepIQSleepDataCoordinator(DataUpdateCoordinator[None]):
    """SleepIQ sleep health data coordinator."""

    config_entry: SleepIQConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SleepIQConfigEntry,
        client: AsyncSleepIQ,
    ) -> None:
        """Initialize coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.data[CONF_USERNAME]}@SleepIQSleepData",
            update_interval=SLEEP_DATA_UPDATE_INTERVAL,
        )
        self.client = client

    @override
    async def _async_update_data(self) -> None:
        """Fetch sleep health data from API via asyncsleepiq library."""
        try:
            await asyncio.gather(
                *[
                    sleeper.fetch_sleep_data()
                    for bed in self.client.beds.values()
                    for sleeper in bed.sleepers
                ]
            )
        except SleepIQTimeoutException as err:
            raise UpdateFailedUnreachable(
                f"Timed out fetching SleepIQ sleep data: {err}"
            ) from err
        except SleepIQAPIException as err:
            if err.code == HTTPStatus.UNAUTHORIZED:
                raise ConfigEntryAuthFailed from err
            raise UpdateFailed(f"Failed to fetch SleepIQ sleep data: {err}") from err


@dataclass
class SleepIQData:
    """Data for the sleepiq integration."""

    data_coordinator: SleepIQDataUpdateCoordinator
    pause_coordinator: SleepIQPauseUpdateCoordinator
    sleep_data_coordinator: SleepIQSleepDataCoordinator
    client: AsyncSleepIQ
