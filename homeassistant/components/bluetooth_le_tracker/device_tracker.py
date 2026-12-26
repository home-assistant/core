"""Tracking for bluetooth low energy devices."""

import asyncio
from datetime import datetime, timedelta
import logging
from typing import override

from bleak import BleakClient, BleakError
from bleak.backends.device import BLEDevice
import probatio

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
from homeassistant.components.device_tracker import (
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    BaseScannerEntity,
    SourceType,
)
from homeassistant.components.device_tracker.legacy import (
    ATTR_BATTERY,
    CONF_TRACK_NEW,
    YAML_DEVICES,
    AsyncSeeCallback,
    async_load_config,
)
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_SCAN_INTERVAL,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .const import (
    BATTERY_CHARACTERISTIC_UUID,
    CONF_TRACK_BATTERY,
    DOMAIN,
    MIN_SEEN_NEW,
    SIGNAL_DEVICE_ADDED,
    SUBENTRY_DEVICE,
)

_LOGGER = logging.getLogger(__name__)

CONF_TRACK_BATTERY_INTERVAL = "track_battery_interval"
DEFAULT_TRACK_BATTERY_INTERVAL = timedelta(days=1)
DATA_BLE = "BLE"
DATA_BLE_ADAPTER = "ADAPTER"
BLE_PREFIX = "BLE_"
SCAN_INTERVAL = timedelta(seconds=12)

PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        probatio.Optional(CONF_TRACK_BATTERY, default=False): cv.boolean,
        probatio.Optional(
            CONF_TRACK_BATTERY_INTERVAL, default=DEFAULT_TRACK_BATTERY_INTERVAL
        ): cv.time_period,
    }
)


async def async_setup_scanner(  # noqa: C901
    hass: HomeAssistant,
    config: ConfigType,
    async_see: AsyncSeeCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> bool:
    """Set up the Bluetooth LE Scanner."""

    if not await async_setup_component(hass, DOMAIN, {}):
        return False

    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml",
        breaks_in_ha_version="2027.5.0",
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
    )

    new_devices: dict[str, dict] = {}

    if config[CONF_TRACK_BATTERY]:
        battery_track_interval = config[CONF_TRACK_BATTERY_INTERVAL]
    else:
        battery_track_interval = timedelta(0)

    yaml_path = hass.config.path(YAML_DEVICES)
    devs_to_track: set[str] = set()
    devs_no_track: set[str] = set()
    devs_advertise_time: dict[str, float] = {}
    devs_track_battery = {}
    interval: timedelta = config.get(CONF_SCAN_INTERVAL, SCAN_INTERVAL)
    # if track new devices is true discover new devices
    # on every scan.
    track_new = config.get(CONF_TRACK_NEW)

    async def async_see_device(address, name, new_device=False, battery=None):
        """Mark a device as seen."""
        if name is not None:
            name = name.strip("\x00")

        if new_device:
            if address in new_devices:
                new_devices[address]["seen"] += 1
                if name:
                    new_devices[address]["name"] = name
                else:
                    name = new_devices[address]["name"]
                _LOGGER.debug("Seen %s %s times", address, new_devices[address]["seen"])
                if new_devices[address]["seen"] < MIN_SEEN_NEW:
                    return
                _LOGGER.debug("Adding %s to tracked devices", address)
                devs_to_track.add(address)
                if battery_track_interval > timedelta(0):
                    devs_track_battery[address] = dt_util.as_utc(
                        datetime.fromtimestamp(0)
                    )
            else:
                _LOGGER.debug("Seen %s for the first time", address)
                new_devices[address] = {"seen": 1, "name": name}
                return

        await async_see(
            mac=BLE_PREFIX + address,
            host_name=name,
            source_type=SourceType.BLUETOOTH_LE,
            battery=battery,
        )

    # Load all known devices.
    # We just need the devices so set consider_home and home range
    # to 0
    for device in await async_load_config(yaml_path, hass, timedelta(0)):
        # check if device is a valid bluetooth device
        if device.mac and device.mac[:4].upper() == BLE_PREFIX:
            address = device.mac[4:]
            if device.track:
                _LOGGER.debug("Adding %s to BLE tracker", device.mac)
                devs_to_track.add(address)
                if battery_track_interval > timedelta(0):
                    devs_track_battery[address] = dt_util.as_utc(
                        datetime.fromtimestamp(0)
                    )
            else:
                _LOGGER.debug("Adding %s to BLE do not track", device.mac)
                devs_no_track.add(address)

    if not devs_to_track and not track_new:
        _LOGGER.warning("No Bluetooth LE devices to track!")
        return False

    async def _async_see_update_ble_battery(
        mac: str,
        now: datetime,
        service_info: bluetooth.BluetoothServiceInfoBleak,
    ) -> None:
        """Lookup Bluetooth LE devices and update status."""
        battery = None
        # We need one we can connect to since the tracker will
        # accept devices from non-connectable sources
        if service_info.connectable:
            device = service_info.device
        elif connectable_device := bluetooth.async_ble_device_from_address(
            hass, service_info.device.address, True
        ):
            device = connectable_device
        else:
            # The device can be seen by a passive tracker but we
            # don't have a route to make a connection
            return
        try:
            async with BleakClient(device) as client:
                bat_char = await client.read_gatt_char(BATTERY_CHARACTERISTIC_UUID)
                battery = ord(bat_char)
        except TimeoutError:
            _LOGGER.debug(
                "Timeout when trying to get battery status for %s", service_info.name
            )
        # Bleak currently has a few places where checking dbus attributes
        # can raise when there is another error. We need to trap AttributeError
        # until bleak releases v0.15+ which resolves these.
        except (AttributeError, BleakError) as err:
            _LOGGER.debug("Could not read battery status: %s", err)
            # If the device does not offer battery information,
            # there is no point in asking again later on.
            # Remove the device from the battery-tracked
            # devices, so that their battery is not wasted
            # trying to get an unavailable information.
            del devs_track_battery[mac]
        if battery:
            await async_see_device(mac, service_info.name, battery=battery)

    @callback
    def _async_update_ble(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Update from a ble callback."""
        mac = service_info.address
        if mac in devs_to_track:
            devs_advertise_time[mac] = service_info.time
            now = dt_util.utcnow()
            hass.async_create_task(async_see_device(mac, service_info.name))
            if (
                mac in devs_track_battery
                and now > devs_track_battery[mac] + battery_track_interval
            ):
                devs_track_battery[mac] = now
                hass.async_create_background_task(
                    _async_see_update_ble_battery(mac, now, service_info),
                    "bluetooth_le_tracker.device_tracker-see_update_ble_battery",
                )

        if track_new:
            if mac not in devs_to_track and mac not in devs_no_track:
                _LOGGER.debug("Discovered Bluetooth LE device %s", mac)
                hass.async_create_task(
                    async_see_device(mac, service_info.name, new_device=True)
                )

    @callback
    def _async_refresh_ble(now: datetime) -> None:
        """Refresh BLE devices from the discovered service info."""
        # Make sure devices are seen again at the scheduled
        # interval so they do not get set to not_home when
        # there have been no callbacks because the RSSI or
        # other properties have not changed.
        for service_info in bluetooth.async_discovered_service_info(hass, False):
            # Only call _async_update_ble if the advertisement time has changed
            if service_info.time != devs_advertise_time.get(service_info.address):
                _async_update_ble(service_info, bluetooth.BluetoothChange.ADVERTISEMENT)

    cancels = [
        bluetooth.async_register_callback(
            hass,
            _async_update_ble,
            BluetoothCallbackMatcher(
                connectable=False
            ),  # We will take data from any source
            bluetooth.BluetoothScanningMode.ACTIVE,
        ),
        async_track_time_interval(hass, _async_refresh_ble, interval),
    ]

    @callback
    def _async_handle_stop(event: Event) -> None:
        """Cancel the callback."""
        for cancel in cancels:
            cancel()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_handle_stop)

    _async_refresh_ble(dt_util.now())

    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a tracker for a configured Bluetooth device."""

    @callback
    def _async_add_device(subentry: ConfigSubentry) -> None:
        async_add_entities(
            [BluetoothLETracker(entry, subentry)],
            config_subentry_id=subentry.subentry_id,
        )

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _async_add_device)
    )
    for subentry in entry.get_subentries_of_type(SUBENTRY_DEVICE):
        _async_add_device(subentry)


class BluetoothLETracker(BaseScannerEntity):
    """Track a configured Bluetooth device."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_source_type = SourceType.BLUETOOTH_LE

    def __init__(self, entry: ConfigEntry, subentry: ConfigSubentry) -> None:
        """Initialize the tracker."""
        self._entry = entry
        self._address = subentry.data[CONF_ADDRESS]
        self._track_battery = subentry.data.get(CONF_TRACK_BATTERY, False)
        self._battery_task: asyncio.Task[None] | None = None
        self._cancel_battery_timer: CALLBACK_TYPE | None = None
        self._attr_name = subentry.title
        self._attr_extra_state_attributes = {}
        self._attr_unique_id = subentry.unique_id
        self._connected = False

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether the device is in range."""
        return self._connected

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to Bluetooth events."""
        await super().async_added_to_hass()
        self._connected = bluetooth.async_address_present(
            self.hass, self._address, connectable=False
        )
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._async_seen,
                BluetoothCallbackMatcher(address=self._address, connectable=False),
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        if self._track_battery:
            self.async_on_remove(self._cancel_pending_battery)
            self._async_check_battery()
        self.async_on_remove(
            bluetooth.async_track_unavailable(
                self.hass, self._async_unavailable, self._address, connectable=False
            )
        )

    @callback
    def _async_seen(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Mark the device present."""
        if not self._connected:
            self._connected = True
            self.async_write_ha_state()
        self._async_check_battery()

    @callback
    def _async_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        """Mark the device away."""
        self._connected = False
        self.async_write_ha_state()

    @callback
    def _cancel_pending_battery(self) -> None:
        """Cancel pending battery work."""
        if self._battery_task is not None:
            self._battery_task.cancel()
            self._battery_task = None
        if self._cancel_battery_timer is not None:
            cancel_battery_timer = self._cancel_battery_timer
            self._cancel_battery_timer = None
            cancel_battery_timer()

    @callback
    def _async_check_battery(self) -> None:
        """Start a battery read when the device is connectable."""
        if (
            not self._track_battery
            or self._cancel_battery_timer is not None
            or (self._battery_task is not None and not self._battery_task.done())
        ):
            return
        if device := bluetooth.async_ble_device_from_address(
            self.hass, self._address, connectable=True
        ):
            self._cancel_battery_timer = async_call_later(
                self.hass,
                DEFAULT_TRACK_BATTERY_INTERVAL,
                self._async_battery_interval_elapsed,
            )
            self._battery_task = self._entry.async_create_background_task(
                self.hass,
                self._async_read_battery(device),
                "read BLE battery",
            )

    @callback
    def _async_battery_interval_elapsed(self, now: datetime) -> None:
        """Check the battery after the polling interval."""
        self._cancel_battery_timer = None
        self._async_check_battery()

    async def _async_read_battery(self, device: BLEDevice) -> None:
        """Read and update the battery attribute."""
        try:
            async with asyncio.timeout(30), BleakClient(device) as client:
                value = await client.read_gatt_char(BATTERY_CHARACTERISTIC_UUID)
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("Could not read battery for %s: %s", self._address, err)
            return
        if len(value) != 1 or value[0] > 100:
            _LOGGER.warning("Invalid battery value from %s: %s", self._address, value)
            return
        self._attr_extra_state_attributes[ATTR_BATTERY] = value[0]
        self.async_write_ha_state()
