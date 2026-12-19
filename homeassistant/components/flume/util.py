"""Utilities for Flume."""

from threading import Lock
from time import time
from typing import Any, override

import pyflume
from pyflume import FlumeDeviceList

from .const import KEY_DEVICE_LOCATION, KEY_DEVICE_LOCATION_NAME


class FlumeAuth(pyflume.FlumeAuth):
    """Handle short-lived access tokens with PyFlume 0.6.5.

    Remove once PyFlume checks expiry near the deadline and serializes refreshes.
    See https://github.com/ChrisMandich/PyFlume/pull/39 for the expiry fix.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the lock before PyFlume checks the cached token."""
        self._refresh_lock = Lock()
        self._stopped = False
        super().__init__(*args, **kwargs)

    @override
    def verify_token(self) -> None:
        """Refresh within two minutes of expiry instead of PyFlume's 12 hours."""
        # PyFlume 0.6.5 only reads the token file during initialization. Later
        # read_token_file() calls reuse the in-memory token and call this method.
        # Serialize the expiry check and refresh because refresh tokens are single-use.
        with self._refresh_lock:
            if not self._stopped and self._decoded_token["exp"] <= time() + 120:
                self.refresh_token()

    def stop_refreshing(self) -> None:
        """Wait for token persistence and prevent queued polls from refreshing."""
        with self._refresh_lock:
            self._stopped = True


def get_valid_flume_devices(flume_devices: FlumeDeviceList) -> list[dict[str, Any]]:
    """Return a list of Flume devices that have a valid location."""
    return [
        device
        for device in flume_devices.device_list
        if KEY_DEVICE_LOCATION in device
        and KEY_DEVICE_LOCATION_NAME in device[KEY_DEVICE_LOCATION]
    ]
