"""Coordinator for the SMA integration."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, override

from pysma import (
    SmaAuthenticationException,
    SmaConnectionException,
    SmaReadException,
    SMAWebConnect,
)
from pysma.helpers import DeviceInfo
from pysma.sensor import Sensors

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, HOMEMANAGER_TIMEOUT, PHASES
from .speedwire import HomeManagerTelegram

if TYPE_CHECKING:
    from . import SMAConfigEntry

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class SMACoordinatorData:
    """Data class for SMA sensors."""

    sma_device_info: DeviceInfo
    sensors: Sensors


class SMADataUpdateCoordinator(DataUpdateCoordinator[SMACoordinatorData]):
    """Data Update Coordinator for SMA."""

    config_entry: SMAConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SMAConfigEntry,
        sma: SMAWebConnect,
    ) -> None:
        """Initialize the SMA Data Update Coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        self.sma = sma
        self._sma_device_info = DeviceInfo()
        self._sensors = Sensors()

    @override
    async def _async_setup(self) -> None:
        """Setup the SMA Data Update Coordinator."""
        try:
            self._sma_device_info = await self.sma.device_info()
            self._sensors = await self.sma.get_sensors()
        except (
            SmaReadException,
            SmaConnectionException,
        ) as err:
            await self.async_close_sma_session()
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except SmaAuthenticationException as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err

    @override
    async def _async_update_data(self) -> SMACoordinatorData:
        """Update the used SMA sensors."""
        try:
            await self.sma.read(self._sensors)
        except SmaConnectionException as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except SmaReadException as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except SmaAuthenticationException as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err

        return SMACoordinatorData(
            sma_device_info=self._sma_device_info,
            sensors=self._sensors,
        )

    async def async_close_sma_session(self) -> None:
        """Close the SMA session."""
        try:
            await self.sma.close_session()
        except SmaConnectionException as err:
            _LOGGER.debug("Could not close the SMA session: %s", err)
            return
        _LOGGER.debug("SMA session closed")


class SMAHomeManagerCoordinator(DataUpdateCoordinator[dict[str, float]]):
    """Receives push-based Speedwire telegrams from one Home Manager 2.0."""

    config_entry: SMAConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: SMAConfigEntry, serial: int
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            # Updates are pushed by the multicast listener, no polling.
            update_interval=None,
        )
        self.serial = serial
        self._timeout_handle: asyncio.TimerHandle | None = None
        self._publish_handle: asyncio.TimerHandle | None = None
        # Telegrams arrive about once per second. They are collected and published
        # every DEFAULT_SCAN_INTERVAL seconds, like the Webconnect polling, so the
        # recorder is not written once per second.
        self._sums: dict[str, float] = {}
        self._counts: dict[str, int] = {}
        self._latest: dict[str, float] = {}
        # Unavailable until the first telegram from this device arrives, so a
        # meter that is offline at startup does not show unknown values as available.
        self.last_update_success = False

    @override
    async def async_request_refresh(self) -> None:
        """Ignore refresh requests, the Home Manager pushes its data."""

    @callback
    def async_handle_telegram(self, telegram: HomeManagerTelegram) -> None:
        """Handle a telegram received from the multicast listener."""
        if telegram.serial != self.serial:
            return

        values = dict(telegram.values)
        if "power_import" in values and "power_export" in values:
            values["power_net"] = values["power_import"] - values["power_export"]
        for phase in PHASES:
            imp = values.get(f"{phase}_power_import")
            exp = values.get(f"{phase}_power_export")
            if imp is not None and exp is not None:
                values[f"{phase}_power_net"] = imp - exp

        self._arm_timeout()
        if self.data is None or not self.last_update_success:
            # Show the first values after startup or an outage right away.
            self._clear_window()
            self.async_set_updated_data(values)
            return

        for key, value in values.items():
            if "energy" in key:
                # Counters: averaging makes no sense, keep the latest reading.
                self._latest[key] = value
            else:
                self._sums[key] = self._sums.get(key, 0.0) + value
                self._counts[key] = self._counts.get(key, 0) + 1
        if self._publish_handle is None:
            self._publish_handle = self.hass.loop.call_later(
                DEFAULT_SCAN_INTERVAL, self._async_publish
            )

    @callback
    def _async_publish(self) -> None:
        """Publish the averages of the telegrams received since the last update."""
        self._publish_handle = None
        averages = {key: total / self._counts[key] for key, total in self._sums.items()}
        values = {**(self.data or {}), **averages, **self._latest}
        self._clear_window()
        self.async_set_updated_data(values)

    @callback
    def _clear_window(self) -> None:
        """Drop collected values and any pending publish."""
        if self._publish_handle is not None:
            self._publish_handle.cancel()
            self._publish_handle = None
        self._sums.clear()
        self._counts.clear()
        self._latest.clear()

    @callback
    def _arm_timeout(self) -> None:
        """Mark the entities unavailable if no telegram arrives for a while."""
        if self._timeout_handle is not None:
            self._timeout_handle.cancel()
        self._timeout_handle = self.hass.loop.call_later(
            HOMEMANAGER_TIMEOUT, self._async_on_timeout
        )

    @callback
    def _async_on_timeout(self) -> None:
        """Handle a missing telegram."""
        self._timeout_handle = None
        _LOGGER.debug("No telegram from Home Manager %s", self.serial)
        self.last_update_success = False
        self.async_update_listeners()

    @callback
    def cancel_timers(self) -> None:
        """Cancel the pending availability timeout and publish."""
        if self._timeout_handle is not None:
            self._timeout_handle.cancel()
            self._timeout_handle = None
        self._clear_window()
