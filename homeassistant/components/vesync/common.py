"""Common utilities for VeSync Component."""

import logging
from typing import Any, TypeGuard

from pyvesync.base_devices import VeSyncHumidifier
from pyvesync.base_devices.fan_base import VeSyncFanBase
from pyvesync.base_devices.fryer_base import VeSyncFryer
from pyvesync.base_devices.outlet_base import VeSyncOutlet
from pyvesync.base_devices.purifier_base import VeSyncPurifier
from pyvesync.base_devices.vesyncbasedevice import VeSyncBaseDevice
from pyvesync.const import ProductTypes
from pyvesync.devices.vesyncfan import VeSyncPedestalFan
from pyvesync.devices.vesyncswitch import VeSyncWallSwitch

_LOGGER = logging.getLogger(__name__)


def rgetattr(obj: object, attr: str) -> object | str | None:
    """Return nested attribute from a dotted path string."""
    _this_func = rgetattr
    sp = attr.split(".", 1)
    if len(sp) == 1:
        left, right = sp[0], ""
    else:
        left, right = sp

    if isinstance(obj, dict):
        obj = obj.get(left)
    elif hasattr(obj, left):
        obj = getattr(obj, left)
    else:
        return None

    if right:
        obj = _this_func(obj, right)

    return obj


def device_id(device: VeSyncBaseDevice[Any]) -> str:
    """Return the ID that identifies a VeSync device in the device registry."""
    if isinstance(device.sub_device_no, int):
        return f"{device.cid}{device.sub_device_no!s}"
    return device.cid


def fryer_chambers(device: VeSyncFryer) -> tuple[int, ...]:
    """Return the baskets of a fryer."""
    return (1, 2) if device.is_dual_chamber else (1,)


def is_humidifier(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncHumidifier]:
    """Check if the device represents a humidifier."""

    return device.product_type == ProductTypes.HUMIDIFIER


def is_fan(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncFanBase]:
    """Check if the device represents a fan."""

    return device.product_type == ProductTypes.FAN


def is_outlet(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncOutlet]:
    """Check if the device represents an outlet."""

    return device.product_type == ProductTypes.OUTLET


def is_pedestal_fan(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncPedestalFan]:
    """Check if the device represents a pedestal fan."""

    return isinstance(device, VeSyncPedestalFan)


def is_wall_switch(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncWallSwitch]:
    """Check if the device represents a wall switch."""
    if device.product_type != ProductTypes.SWITCH:
        return False

    return getattr(device, "supports_dimmable", False) is False


def is_purifier(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncPurifier]:
    """Check if the device represents an air purifier."""

    return device.product_type == ProductTypes.PURIFIER


def is_air_fryer(device: VeSyncBaseDevice[Any]) -> TypeGuard[VeSyncFryer]:
    """Check if the device represents an air fryer."""

    return device.product_type == ProductTypes.AIR_FRYER
