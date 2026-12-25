"""Constants for the air_quality entity platform."""

from enum import StrEnum
from functools import partial
from typing import Final

from homeassistant.helpers.deprecation import (
    DeprecatedConstantEnum,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)

DOMAIN: Final = "air_quality"


class AirQualityEntityStateAttribute(StrEnum):
    """State attributes for air quality entities."""

    AIR_QUALITY_INDEX = "air_quality_index"
    CARBON_DIOXIDE = "carbon_dioxide"
    CARBON_MONOXIDE = "carbon_monoxide"
    NITROGEN_DIOXIDE = "nitrogen_dioxide"
    NITROGEN_MONOXIDE = "nitrogen_monoxide"
    NITROGEN_OXIDE = "nitrogen_oxide"
    OZONE = "ozone"
    PARTICULATE_MATTER_0_1 = "particulate_matter_0_1"
    PARTICULATE_MATTER_10 = "particulate_matter_10"
    PARTICULATE_MATTER_2_5 = "particulate_matter_2_5"
    SULPHUR_DIOXIDE = "sulphur_dioxide"


_DEPRECATED_ATTR_AQI = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.AIR_QUALITY_INDEX, "2028.2.0"
)
_DEPRECATED_ATTR_CO = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.CARBON_MONOXIDE, "2028.2.0"
)
_DEPRECATED_ATTR_CO2 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.CARBON_DIOXIDE, "2028.2.0"
)
_DEPRECATED_ATTR_N2O = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.NITROGEN_OXIDE, "2028.2.0"
)
_DEPRECATED_ATTR_NO = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.NITROGEN_MONOXIDE, "2028.2.0"
)
_DEPRECATED_ATTR_NO2 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.NITROGEN_DIOXIDE, "2028.2.0"
)
_DEPRECATED_ATTR_OZONE = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.OZONE, "2028.2.0"
)
_DEPRECATED_ATTR_PM_0_1 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.PARTICULATE_MATTER_0_1, "2028.2.0"
)
_DEPRECATED_ATTR_PM_10 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.PARTICULATE_MATTER_10, "2028.2.0"
)
_DEPRECATED_ATTR_PM_2_5 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.PARTICULATE_MATTER_2_5, "2028.2.0"
)
_DEPRECATED_ATTR_SO2 = DeprecatedConstantEnum(
    AirQualityEntityStateAttribute.SULPHUR_DIOXIDE, "2028.2.0"
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
