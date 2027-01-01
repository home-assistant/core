"""Tests for the iCloud component."""

from typing import Any


class MockAppleDevice:
    """Mock Apple device implementing .status() used by the account."""

    def __init__(self, status_dict) -> None:
        """Set status."""
        self._status = status_dict

    def status(self, key):
        """Return current status."""
        return self._status

    def __getitem__(self, key):
        """Allow indexing to proxy into the raw status dict."""
        return self._status.get(key)


class MockCachedDevices:
    """Expose a mutable test device list like pyicloud's cached devices dict."""

    def __init__(self, devices: list[Any]) -> None:
        """Keep the test's device list."""
        self._devices = devices

    def values(self) -> list[Any]:
        """Return the cached devices."""
        return list(self._devices)

    def append(self, device: Any) -> None:
        """Add a device to the cache."""
        self._devices.append(device)


class MockDevicesContainer:
    """Mock devices container, iterable and indexable."""

    def __init__(self, userinfo, devices) -> None:
        """Initialize with userinfo and list of device objects."""
        self.user_info = userinfo
        self.devices = MockCachedDevices(devices)
        self.refresh_calls: list[bool] = []
        self.is_alive = True

    def refresh(self, locate: bool = False) -> None:
        """Record refresh calls made by the account."""
        self.refresh_calls.append(locate)

    def __iter__(self):
        """Iterate returns device objects, refreshing when the cache is stale."""
        if not self.is_alive:
            self.refresh(locate=True)
        return iter(self._devices())

    def __len__(self):
        """Return number of devices, refreshing when the cache is stale."""
        if not self.is_alive:
            self.refresh(locate=True)
        return len(self._devices())

    def _devices(self):
        """Return device objects (each must have .status(...))."""
        return [
            device if hasattr(device, "status") else MockAppleDevice(device)
            for device in self.devices.values()
        ]

    def __getitem__(self, idx):
        """Indexing returns device object (which must have .status(...))."""
        dev = self.devices.values()[idx]
        if hasattr(dev, "status"):
            return dev.status(None)
        return dev
