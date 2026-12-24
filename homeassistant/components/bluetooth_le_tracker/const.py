"""Constants for Bluetooth LE Tracker."""

from uuid import UUID

DOMAIN = "bluetooth_le_tracker"
BATTERY_SERVICE_UUID = UUID("0000180f-0000-1000-8000-00805f9b34fb")
BATTERY_CHARACTERISTIC_UUID = UUID("00002a19-0000-1000-8000-00805f9b34fb")
CONF_EXCLUDED_ADDRESSES = "excluded_addresses"
CONF_TRACK_BATTERY = "track_battery"
SUBENTRY_DEVICE = "device"
SIGNAL_DEVICE_ADDED = "bluetooth_le_tracker_device_added"
MIN_SEEN_NEW = 5
