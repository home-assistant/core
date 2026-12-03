"""Battery sensor for Bluetooth LE Tracker."""

import asyncio
from datetime import datetime, timedelta
import logging
from typing import override

from bleak import BleakClient, BleakError
from bleak.backends.device import BLEDevice

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_ADDRESS, PERCENTAGE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import (
    BATTERY_CHARACTERISTIC_UUID,
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DOMAIN,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_DEVICE,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the optional battery sensor."""

    @callback
    def _async_add_device(subentry: ConfigSubentry) -> None:
        if subentry.data[CONF_TRACK_BATTERY]:
            async_add_entities(
                [BluetoothLEBatterySensor(entry, subentry)],
                config_subentry_id=subentry.subentry_id,
            )
        elif entity_id := er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"{subentry.data[CONF_ADDRESS]}_battery"
        ):
            er.async_get(hass).async_remove(entity_id)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _async_add_device)
    )
    for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE):
        _async_add_device(subentry)


class BluetoothLEBatterySensor(SensorEntity):
    """Read the standard Bluetooth battery characteristic."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_should_poll = False
    _attr_available = False

    def __init__(self, entry: ConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the battery sensor."""
        self._entry = entry
        self._address = subentry.data[CONF_ADDRESS]
        self._interval = timedelta(hours=subentry.data[CONF_TRACK_BATTERY_INTERVAL])
        self._task: asyncio.Task | None = None
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._attr_unique_id = f"{self._address}_battery"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, self._address)}, name=subentry.title
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Start periodic battery checks."""
        await super().async_added_to_hass()
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._async_seen,
                BluetoothCallbackMatcher(address=self._address, connectable=True),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        self.async_on_remove(self._cancel_pending)
        self._async_check()

    @callback
    def _cancel_pending(self) -> None:
        if self._task is not None:
            self._task.cancel()
        if self._cancel_timer is not None:
            self._cancel_timer()

    @callback
    def _async_seen(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        self._async_check()

    @callback
    def _async_check(self, now: datetime | None = None) -> None:
        if self._cancel_timer is not None or (
            self._task is not None and not self._task.done()
        ):
            return
        if device := bluetooth.async_ble_device_from_address(
            self.hass, self._address, connectable=True
        ):
            self._cancel_timer = async_call_later(
                self.hass, self._interval, self._async_interval_elapsed
            )
            self._task = self._entry.async_create_background_task(
                self.hass, self._async_read_battery(device), "read BLE battery"
            )

    @callback
    def _async_interval_elapsed(self, now: datetime) -> None:
        self._cancel_timer = None
        self._async_check()

    async def _async_read_battery(self, device: BLEDevice) -> None:
        try:
            async with asyncio.timeout(30), BleakClient(device) as client:
                value = await client.read_gatt_char(BATTERY_CHARACTERISTIC_UUID)
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Could not read battery for %s: %s", self._address, err)
            self._attr_available = False
            self.async_write_ha_state()
            return
        if len(value) != 1 or value[0] > 100:
            _LOGGER.warning("Invalid battery value from %s: %s", self._address, value)
            self._attr_available = False
            self.async_write_ha_state()
            return
        self._attr_available = True
        self._attr_native_value = value[0]
        self.async_write_ha_state()
