"""Device tracker constants."""

from datetime import timedelta
from enum import StrEnum
from functools import partial
import logging
from typing import Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    EnumWithDeprecatedMembers,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)

DOMAIN: Final = "device_tracker"

LOGGER: Final = logging.getLogger(__package__)

ENTITY_ID_FORMAT: Final = DOMAIN + ".{}"


class SourceType(StrEnum):
    """Source type for device trackers."""

    GPS = "gps"
    ROUTER = "router"
    BLUETOOTH = "bluetooth"
    BLUETOOTH_LE = "bluetooth_le"


class TrackingType(StrEnum):
    """Tracking type for device trackers.

    Describes how the tracker determines presence: by the device's geographic
    position (e.g. GPS) or by its connection to a known endpoint (e.g. a router
    or beacon associated with a zone).
    """

    CONNECTION = "connection"
    POSITION = "position"


class DeviceTrackerEntityCapabilityAttribute(StrEnum):
    """Capability attributes for device tracker entities."""

    TRACKING_TYPE = "tracking_type"


class DeviceTrackerEntityStateAttribute(StrEnum):
    """State attributes common to device tracker entities."""

    SOURCE_TYPE = "source_type"
    IN_ZONES = "in_zones"


class TrackerEntityStateAttribute(
    StrEnum,
    metaclass=EnumWithDeprecatedMembers,
    deprecated={
        "LATITUDE": ("EntityStateAttribute.LATITUDE", "2027.2.0"),
        "LONGITUDE": ("EntityStateAttribute.LONGITUDE", "2027.2.0"),
    },
):
    """State attributes set by TrackerEntity."""

    LATITUDE = "latitude"  # Deprecated, replaced with EntityStateAttribute.LATITUDE
    LONGITUDE = "longitude"  # Deprecated, replaced with EntityStateAttribute.LONGITUDE
    GPS_ACCURACY = "gps_accuracy"


class ScannerEntityStateAttribute(StrEnum):
    """State attributes set by ScannerEntity."""

    IP = "ip"
    MAC = "mac"
    HOST_NAME = "host_name"


SCAN_INTERVAL: Final = timedelta(seconds=12)

CONF_CONSIDER_HOME: Final = "consider_home"
DEFAULT_CONSIDER_HOME: Final = timedelta(seconds=180)

CONF_ASSOCIATED_ZONE: Final = "associated_zone"

_DEPRECATED_ATTR_HOST_NAME = DeprecatedConstantEnum(
    ScannerEntityStateAttribute.HOST_NAME, "2028.2.0"
)
_DEPRECATED_ATTR_IN_ZONES = DeprecatedConstantEnum(
    DeviceTrackerEntityStateAttribute.IN_ZONES, "2028.2.0"
)
_DEPRECATED_ATTR_IP = DeprecatedConstantEnum(ScannerEntityStateAttribute.IP, "2028.2.0")
_DEPRECATED_ATTR_MAC = DeprecatedConstantEnum(
    ScannerEntityStateAttribute.MAC, "2028.2.0"
)
_DEPRECATED_ATTR_SOURCE_TYPE = DeprecatedConstantEnum(
    DeviceTrackerEntityStateAttribute.SOURCE_TYPE, "2028.2.0"
)
_DEPRECATED_ATTR_TRACKING_TYPE = DeprecatedConstantEnum(
    DeviceTrackerEntityCapabilityAttribute.TRACKING_TYPE, "2028.2.0"
)

# Constants of the legacy platform, removed together with it
_DEPRECATED_ATTR_ATTRIBUTES = DeprecatedConstant("attributes", None, "2027.5.0")
_DEPRECATED_ATTR_BATTERY = DeprecatedConstant("battery", None, "2027.5.0")
_DEPRECATED_ATTR_CONSIDER_HOME = DeprecatedConstant("consider_home", None, "2027.5.0")
_DEPRECATED_ATTR_DEV_ID = DeprecatedConstant("dev_id", None, "2027.5.0")
_DEPRECATED_ATTR_GPS = DeprecatedConstant("gps", None, "2027.5.0")
_DEPRECATED_ATTR_LOCATION_NAME = DeprecatedConstant("location_name", None, "2027.5.0")
_DEPRECATED_CONF_NEW_DEVICE_DEFAULTS = DeprecatedConstant(
    "new_device_defaults", None, "2027.5.0"
)
_DEPRECATED_CONF_SCAN_INTERVAL = DeprecatedConstant(
    "interval_seconds", None, "2027.5.0"
)
_DEPRECATED_CONF_TRACK_NEW = DeprecatedConstant("track_new_devices", None, "2027.5.0")
_DEPRECATED_DEFAULT_TRACK_NEW = DeprecatedConstant(True, None, "2027.5.0")
_DEPRECATED_PLATFORM_TYPE_ENTITY = DeprecatedConstant(
    "entity_platform", None, "2027.5.0"
)
_DEPRECATED_PLATFORM_TYPE_LEGACY = DeprecatedConstant("legacy", None, "2027.5.0")

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
