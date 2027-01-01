"""JustNimbus coordinators."""

from abc import ABC, abstractmethod
from collections.abc import Callable
import dataclasses
from datetime import datetime, timedelta
import logging
from typing import override

import justnimbus

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_HOST,
    CONF_PORT,
    EVENT_HOMEASSISTANT_STOP,
    MAX_LENGTH_STATE_STATE,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_ZIP_CODE, DOMAIN

_LOGGER = logging.getLogger(__name__)

# The controller publishes water pressure at ~2 Hz with ±0.01 bar ADC jitter.
WATER_PRESSURE_DEADBAND = 0.05
WATER_PRESSURE_MIN_INTERVAL = timedelta(seconds=60)

type JustNimbusModelData = justnimbus.JustNimbusModel | justnimbus.JustNimbusLocalModel
type JustNimbusDataCoordinator = JustNimbusCoordinator | JustNimbusLocalCoordinator
type JustNimbusConfigEntry = ConfigEntry[JustNimbusDataCoordinator]


class JustNimbusBaseCoordinator[_DataT: JustNimbusModelData](
    DataUpdateCoordinator[_DataT], ABC
):
    """Base coordinator exposing shared device identity and metadata."""

    config_entry: JustNimbusConfigEntry
    device_id: str

    @property
    @abstractmethod
    def device_info(self) -> DeviceInfo:
        """Return device metadata for this coordinator."""


class JustNimbusCoordinator(JustNimbusBaseCoordinator[justnimbus.JustNimbusModel]):
    """Data update coordinator for the cloud JustNimbus API."""

    def __init__(
        self, hass: HomeAssistant, config_entry: JustNimbusConfigEntry
    ) -> None:
        """Initialize the cloud coordinator."""
        self.device_id = config_entry.data[CONF_CLIENT_ID]
        self._client = justnimbus.JustNimbusClient(
            client_id=self.device_id,
            zip_code=config_entry.data[CONF_ZIP_CODE],
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device metadata for the cloud controller."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name="JustNimbus Sensor",
            manufacturer="JustNimbus",
            sw_version=self.data.api_version,
        )

    @override
    async def _async_update_data(self) -> justnimbus.JustNimbusModel:
        """Fetch the latest data from the source."""
        try:
            return await self.hass.async_add_executor_job(self._client.get_data)
        except justnimbus.JustNimbusConnectionError as err:
            raise UpdateFailed("Error communicating with JustNimbus API") from err


class JustNimbusLocalCoordinator(
    JustNimbusBaseCoordinator[justnimbus.JustNimbusLocalModel]
):
    """Push-based data update coordinator for the local JustNimbus MQTT API."""

    def __init__(
        self, hass: HomeAssistant, config_entry: JustNimbusConfigEntry
    ) -> None:
        """Initialize the local coordinator."""
        self.device_id = config_entry.entry_id
        self._client = justnimbus.JustNimbusLocalClient(
            host=config_entry.data[CONF_HOST],
            port=config_entry.data[CONF_PORT],
            max_payload_bytes=MAX_LENGTH_STATE_STATE,
        )
        self._unsubs: list[Callable[[], None]] = []
        self._unsub_stop: Callable[[], None] | None = None
        self._last_pressure: tuple[float, datetime] | None = None
        self._unsub_pressure_timer: Callable[[], None] | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=None,
        )

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return device metadata for the local controller."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name="JustNimbus",
            manufacturer="JustNimbus",
        )

    @override
    async def _async_setup(self) -> None:
        """Connect to the local MQTT broker and listen for pushed updates."""

        async def _async_stop(_: Event) -> None:
            self._unsub_stop = None
            await self.async_shutdown()

        # Register stop handling before connect() so shutdown aborts in-flight handshakes.
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, _async_stop
        )
        self._unsubs.extend(
            (
                self._client.add_listener(self._handle_state_update),
                self._client.add_connection_listener(self._handle_connection_change),
            )
        )
        try:
            await self._client.connect()
        except justnimbus.JustNimbusConnectionError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={
                    "host": self._client.host,
                    "port": str(self._client.port),
                },
            ) from err

    @override
    async def _async_update_data(self) -> justnimbus.JustNimbusLocalModel:
        """Return the latest pushed state snapshot."""
        if not self._client.connected:
            raise UpdateFailed("Not connected to JustNimbus broker")
        return self._apply_pressure_filter(self._client.state, force=True)

    @override
    async def async_shutdown(self) -> None:
        """Disconnect from the local MQTT broker and clean up listeners."""
        self._cancel_pressure_timer()
        if self._unsub_stop is not None:
            self._unsub_stop()
            self._unsub_stop = None
        while self._unsubs:
            self._unsubs.pop()()
        try:
            await self._client.disconnect()
        finally:
            await super().async_shutdown()

    @callback
    def _cancel_pressure_timer(self) -> None:
        """Cancel any pending water pressure flush timer."""
        if self._unsub_pressure_timer is not None:
            self._unsub_pressure_timer()
            self._unsub_pressure_timer = None

    @callback
    def _flush_pending_pressure(self, _now: datetime) -> None:
        """Flush a suppressed water pressure change after the throttle interval."""
        self._unsub_pressure_timer = None
        self._handle_state_update(self._client.state)

    @callback
    def _apply_pressure_filter(
        self, data: justnimbus.JustNimbusLocalModel, *, force: bool = False
    ) -> justnimbus.JustNimbusLocalModel:
        """Suppress small high-frequency water pressure jitter between refreshes."""
        pressure = data.water_pressure
        if pressure is None:
            self._cancel_pressure_timer()
            self._last_pressure = None
            return data

        now = dt_util.utcnow()
        if self._last_pressure is not None:
            last_value, last_time = self._last_pressure
            if pressure == last_value:
                self._cancel_pressure_timer()
                return data
            elapsed = max(timedelta(0), now - last_time)
            if (
                not force
                and round(abs(pressure - last_value), 6) < WATER_PRESSURE_DEADBAND
                and elapsed < WATER_PRESSURE_MIN_INTERVAL
            ):
                if self._unsub_pressure_timer is None:
                    self._unsub_pressure_timer = async_call_later(
                        self.hass,
                        WATER_PRESSURE_MIN_INTERVAL - elapsed,
                        self._flush_pending_pressure,
                    )
                return dataclasses.replace(data, water_pressure=last_value)

        self._cancel_pressure_timer()
        self._last_pressure = (pressure, now)
        return data

    @callback
    def _handle_state_update(self, data: justnimbus.JustNimbusLocalModel) -> None:
        """Push filtered state updates to entities when effective state changes."""
        filtered = self._apply_pressure_filter(data)
        if filtered == self.data:
            return
        self.async_set_updated_data(filtered)

    @callback
    def _handle_connection_change(self, connected: bool) -> None:
        """Handle broker connection state transitions."""
        if connected:
            if not self.last_update_success:
                _LOGGER.info(
                    "Reconnected to JustNimbus broker at %s:%s",
                    self._client.host,
                    self._client.port,
                )
            self.async_set_updated_data(
                self._apply_pressure_filter(self._client.state, force=True)
            )
            return

        self._cancel_pressure_timer()
        self.async_set_update_error(
            justnimbus.JustNimbusConnectionError(
                f"Disconnected from JustNimbus broker at "
                f"{self._client.host}:{self._client.port}"
            )
        )
