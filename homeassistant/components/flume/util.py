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
        super().__init__(*args, **kwargs)

    @override
    def verify_token(self) -> None:
        """Refresh within two minutes of expiry instead of PyFlume's 12 hours."""
        # Coordinators share a single-use refresh token across executor threads.
        with self._refresh_lock:
            if self._decoded_token["exp"] <= time() + 120:
                self.refresh_token()


def get_valid_flume_devices(flume_devices: FlumeDeviceList) -> list[dict[str, Any]]:
    """Return a list of Flume devices that have a valid location."""
    return [
        device
        for device in flume_devices.device_list
        if KEY_DEVICE_LOCATION in device
        and KEY_DEVICE_LOCATION_NAME in device[KEY_DEVICE_LOCATION]
    ]
