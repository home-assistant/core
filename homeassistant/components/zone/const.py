"""Constants for the zone component."""

from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from . import ZoneData

CONF_PASSIVE = "passive"
DOMAIN = "zone"
HOME_ZONE = "home"

DATA_ZONE: HassKey[ZoneData] = HassKey(DOMAIN)

# Revisit the known limitations listed in
# https://github.com/home-assistant/core/pull/188768 before promoting this out of labs
PREVIEW_FEATURE_IMPROVED_PRESENCE_DETECTION = "improved_presence_detection"


class ZoneRelation(StrEnum):
    """Relation between a location's accuracy circle and a zone."""

    CONTAINED = "contained"
    """The accuracy circle fits fully inside the zone."""
    OVERLAPPING = "overlapping"
    """The accuracy circle overlaps the zone."""
    SEPARATED = "separated"
    """The accuracy circle does not overlap the zone."""


class ZoneEntityStateAttribute(StrEnum):
    """State attributes for zone entities."""

    RADIUS = "radius"
    PASSIVE = "passive"
    PERSONS = "persons"
    DEVICE_TRACKERS = "device_trackers"
    EDITABLE = "editable"


_DEPRECATED_ATTR_PASSIVE = DeprecatedConstantEnum(
    ZoneEntityStateAttribute.PASSIVE, "2028.2.0"
)
_DEPRECATED_ATTR_RADIUS = DeprecatedConstantEnum(
    ZoneEntityStateAttribute.RADIUS, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
