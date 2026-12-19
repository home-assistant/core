"""Coordinator for the SensorPush Bluetooth integration."""

from datetime import datetime, timedelta
import logging
from typing import override

from bluetooth_data_tools import monotonic_time_coarse
from sensorpush_ble import (
    DeviceKey,
    SensorPushBluetoothDeviceData,
    SensorUpdate,
    SensorValue,
)

from homeassistant.components.bluetooth import BluetoothScanningMode
from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothProcessorCoordinator,
)
from homeassistant.core import HomeAssistant, callback

_LOGGER = logging.getLogger(__name__)

STALE_CHECK_INTERVAL = timedelta(minutes=5)
# After a power loss an HT1 keeps advertising but sends no readings until its
# clock is set. Healthy sensors never went 82 minutes without a new reading.
STALE_AFTER = timedelta(hours=3)

_SIGNAL_STRENGTH_KEY = "signal_strength"

type _Readings = dict[DeviceKey, SensorValue]


class SensorPushCoordinator(PassiveBluetoothProcessorCoordinator[SensorUpdate]):
    """Coordinator that also goes unavailable when the readings stop changing."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            address=address,
            mode=BluetoothScanningMode.PASSIVE,
            update_method=SensorPushBluetoothDeviceData().update,
        )
        # Counted from setup, so restored values stay available after a restart.
        self._last_reading = monotonic_time_coarse()
        self._readings: _Readings = {}
        self._stale = False
        # An HT1's local name is "s", so log the name the parser builds instead.
        self._device_name: str | None = None

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available and its readings are fresh."""
        return super().available and not self._stale

    @override
    def _process_update(
        self, update: SensorUpdate, was_available: bool | None = None
    ) -> None:
        """Note when the device's readings last changed."""
        if (device := update.devices.get(None)) and device.name:
            self._device_name = device.name
        # entity_values holds every value seen so far, not just this update's.
        readings: _Readings = {
            device_key: value
            for device_key, value in update.entity_values.items()
            if device_key.key != _SIGNAL_STRENGTH_KEY
        }
        if readings != self._readings:
            self._readings = readings
            self._last_reading = monotonic_time_coarse()
            if self._stale:
                self._stale = False
                self.logger.info("%s is sending readings again", self._log_name)
                # Make every entity write its state, not only the changed ones.
                was_available = False
        super()._process_update(update, was_available)

    @property
    def _log_name(self) -> str:
        """Return the name to use in log messages."""
        return self._device_name or self.name

    @callback
    def async_check_stale(self, _now: datetime | None = None) -> None:
        """Mark the device unavailable if its readings have stopped changing."""
        if (
            self._stale
            or not super().available
            or monotonic_time_coarse() - self._last_reading
            < STALE_AFTER.total_seconds()
        ):
            return
        self._stale = True
        self.logger.info(
            "%s is still advertising but its readings haven't changed for %s;"
            " marking it unavailable",
            self._log_name,
            STALE_AFTER,
        )
        for processor in self._processors:
            processor.async_handle_unavailable()
