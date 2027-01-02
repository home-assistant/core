"""Support for tracking for iCloud devices."""

from typing import Any, override

from homeassistant.components.device_tracker import TrackerEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .account import IcloudAccount, IcloudConfigEntry, IcloudDevice
from .const import (
    DEVICE_LOCATION_HORIZONTAL_ACCURACY,
    DEVICE_LOCATION_LATITUDE,
    DEVICE_LOCATION_LONGITUDE,
    DOMAIN,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IcloudConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up device tracker for iCloud component."""
    account = entry.runtime_data
    tracked = set[str]()

    @callback
    def update_account():
        """Update the values of the account."""
        add_entities(account, async_add_entities, tracked)

    account.listeners.append(
        async_dispatcher_connect(hass, account.signal_device_new, update_account)
    )

    update_account()


@callback
def add_entities(account: IcloudAccount, async_add_entities, tracked):
    """Add new tracker entities from the account."""
    # A device the account dropped can come back and needs a new entity then.
    tracked.intersection_update(account.devices)

    new_tracked = []

    for dev_id, device in account.devices.items():
        if dev_id in tracked or device.location is None:
            continue

        new_tracked.append(IcloudTrackerEntity(account, device))
        tracked.add(dev_id)

    async_add_entities(new_tracked, True)


class IcloudTrackerEntity(TrackerEntity):
    """Represent a tracked device."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, account: IcloudAccount, device: IcloudDevice) -> None:
        """Set up the iCloud tracker entity."""
        self._account = account
        self._device = device
        # The poll replaces the device's location from the executor, while a
        # state write reads it piece by piece. The entity works from a copy
        # that only the event loop changes.
        self._location = device.location
        self._unsub_dispatcher: CALLBACK_TYPE | None = None
        self._attr_unique_id = device.unique_id

    @property
    @override
    def available(self) -> bool:
        """Return False while the user has to log in to iCloud again."""
        return super().available and self._account.available

    @property
    @override
    def location_accuracy(self) -> float:
        """Return the location accuracy of the device."""
        if self._location is None:
            return 0
        return self._location[DEVICE_LOCATION_HORIZONTAL_ACCURACY]

    @property
    @override
    def latitude(self) -> float | None:
        """Return latitude value of the device."""
        if self._location is None:
            return None
        return self._location[DEVICE_LOCATION_LATITUDE]

    @property
    @override
    def longitude(self) -> float | None:
        """Return longitude value of the device."""
        if self._location is None:
            return None
        return self._location[DEVICE_LOCATION_LONGITUDE]

    @property
    @override
    def icon(self) -> str:
        """Return the icon."""
        return icon_for_icloud_device(self._device)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the device state attributes."""
        return self._device.extra_state_attributes

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the device information."""
        return DeviceInfo(
            configuration_url="https://icloud.com/",
            identifiers={(DOMAIN, self._device.unique_id)},
            manufacturer="Apple",
            model=self._device.device_model,
            name=self._device.name,
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Register state update callback."""
        self._unsub_dispatcher = async_dispatcher_connect(
            self.hass, self._account.signal_device_update, self._handle_device_update
        )

    @callback
    def _handle_device_update(self) -> None:
        """Take the device's current location and write the state."""
        self._location = self._device.location
        self.async_write_ha_state()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Clean up after entity before removal."""
        if self._unsub_dispatcher:
            self._unsub_dispatcher()


def icon_for_icloud_device(icloud_device: IcloudDevice) -> str:
    """Return an icon for the device."""
    switcher = {
        "iPad": "mdi:tablet",
        "iPhone": "mdi:cellphone",
        "iPod": "mdi:ipod",
        "iMac": "mdi:monitor",
        "MacBookPro": "mdi:laptop",
    }

    return switcher.get(icloud_device.device_class, "mdi:cellphone-link")
