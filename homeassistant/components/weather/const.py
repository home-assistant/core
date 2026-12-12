"""Constants for weather."""

from enum import IntFlag, StrEnum
from functools import partial
from typing import TYPE_CHECKING, Final

from homeassistant.const import (
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.helpers.deprecation import (
    DeprecatedConstant,
    DeprecatedConstantEnum,
    EnumWithDeprecatedMembers,
    all_with_deprecated_constants,
    check_if_deprecated_constant,
    dir_with_deprecated_constants,
)
from homeassistant.util.hass_dict import HassKey
from homeassistant.util.unit_conversion import (
    DistanceConverter,
    PressureConverter,
    SpeedConverter,
    TemperatureConverter,
)

if TYPE_CHECKING:
    from homeassistant.helpers.entity_component import EntityComponent

    from .entity import WeatherEntity


class WeatherEntityFeature(IntFlag):
    """Supported features of the update entity."""

    FORECAST_DAILY = 1
    FORECAST_HOURLY = 2
    FORECAST_TWICE_DAILY = 4


ATTR_CONDITION_CLASS = "condition_class"
ATTR_CONDITION_CLEAR_NIGHT = "clear-night"
ATTR_CONDITION_CLOUDY = "cloudy"
ATTR_CONDITION_EXCEPTIONAL = "exceptional"
ATTR_CONDITION_FOG = "fog"
ATTR_CONDITION_HAIL = "hail"
ATTR_CONDITION_LIGHTNING = "lightning"
ATTR_CONDITION_LIGHTNING_RAINY = "lightning-rainy"
ATTR_CONDITION_PARTLYCLOUDY = "partlycloudy"
ATTR_CONDITION_POURING = "pouring"
ATTR_CONDITION_RAINY = "rainy"
ATTR_CONDITION_SNOWY = "snowy"
ATTR_CONDITION_SNOWY_RAINY = "snowy-rainy"
ATTR_CONDITION_SUNNY = "sunny"
ATTR_CONDITION_WINDY = "windy"
ATTR_CONDITION_WINDY_VARIANT = "windy-variant"

ALL_CONDITIONS: Final = (
    ATTR_CONDITION_CLEAR_NIGHT,
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_EXCEPTIONAL,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_HAIL,
    ATTR_CONDITION_LIGHTNING,
    ATTR_CONDITION_LIGHTNING_RAINY,
    ATTR_CONDITION_PARTLYCLOUDY,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SNOWY_RAINY,
    ATTR_CONDITION_SUNNY,
    ATTR_CONDITION_WINDY,
    ATTR_CONDITION_WINDY_VARIANT,
)

# Conditions involving rain, matched by the started_raining/stopped_raining
# triggers. Includes snowy-rainy, unlike the frontend's rainStates (used only
# for icon coloring), so that rain mixed with snow still counts as rain here.
RAIN_CONDITIONS: Final = frozenset(
    {
        ATTR_CONDITION_HAIL,
        ATTR_CONDITION_RAINY,
        ATTR_CONDITION_POURING,
        ATTR_CONDITION_LIGHTNING_RAINY,
        ATTR_CONDITION_SNOWY_RAINY,
    }
)

ATTR_FORECAST_IS_DAYTIME: Final = "is_daytime"
ATTR_FORECAST_CONDITION: Final = "condition"
ATTR_FORECAST_HUMIDITY: Final = "humidity"
ATTR_FORECAST_NATIVE_PRECIPITATION: Final = "native_precipitation"
ATTR_FORECAST_PRECIPITATION: Final = "precipitation"
ATTR_FORECAST_PRECIPITATION_PROBABILITY: Final = "precipitation_probability"
ATTR_FORECAST_NATIVE_PRESSURE: Final = "native_pressure"
ATTR_FORECAST_PRESSURE: Final = "pressure"
ATTR_FORECAST_NATIVE_APPARENT_TEMP: Final = "native_apparent_temperature"
ATTR_FORECAST_APPARENT_TEMP: Final = "apparent_temperature"
ATTR_FORECAST_NATIVE_TEMP: Final = "native_temperature"
ATTR_FORECAST_TEMP: Final = "temperature"
ATTR_FORECAST_NATIVE_TEMP_LOW: Final = "native_templow"
ATTR_FORECAST_TEMP_LOW: Final = "templow"
ATTR_FORECAST_TIME: Final = "datetime"
ATTR_FORECAST_WIND_BEARING: Final = "wind_bearing"
ATTR_FORECAST_NATIVE_WIND_GUST_SPEED: Final = "native_wind_gust_speed"
ATTR_FORECAST_WIND_GUST_SPEED: Final = "wind_gust_speed"
ATTR_FORECAST_NATIVE_WIND_SPEED: Final = "native_wind_speed"
ATTR_FORECAST_WIND_SPEED: Final = "wind_speed"
ATTR_FORECAST_NATIVE_DEW_POINT: Final = "native_dew_point"
ATTR_FORECAST_DEW_POINT: Final = "dew_point"
ATTR_FORECAST_CLOUD_COVERAGE: Final = "cloud_coverage"
ATTR_FORECAST_UV_INDEX: Final = "uv_index"

ROUNDING_PRECISION = 2


class WeatherEntityCapabilityAttribute(StrEnum):
    """Capability attributes for weather entities."""

    TEMPERATURE_UNIT = "temperature_unit"
    PRESSURE_UNIT = "pressure_unit"
    WIND_SPEED_UNIT = "wind_speed_unit"
    VISIBILITY_UNIT = "visibility_unit"
    PRECIPITATION_UNIT = "precipitation_unit"


class WeatherEntityStateAttribute(
    StrEnum,
    metaclass=EnumWithDeprecatedMembers,
    deprecated={
        "TEMPERATURE_UNIT": (
            "WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT",
            "2027.6.0",
        ),
        "PRESSURE_UNIT": ("WeatherEntityCapabilityAttribute.PRESSURE_UNIT", "2027.6.0"),
        "WIND_SPEED_UNIT": (
            "WeatherEntityCapabilityAttribute.WIND_SPEED_UNIT",
            "2027.6.0",
        ),
        "VISIBILITY_UNIT": (
            "WeatherEntityCapabilityAttribute.VISIBILITY_UNIT",
            "2027.6.0",
        ),
        "PRECIPITATION_UNIT": (
            "WeatherEntityCapabilityAttribute.PRECIPITATION_UNIT",
            "2027.6.0",
        ),
    },
):
    """State attributes for weather entities."""

    TEMPERATURE = "temperature"
    APPARENT_TEMPERATURE = "apparent_temperature"
    DEW_POINT = "dew_point"
    TEMPERATURE_UNIT = "temperature_unit"  # Deprecated, moved to capability attributes
    HUMIDITY = "humidity"
    OZONE = "ozone"
    CLOUD_COVERAGE = "cloud_coverage"
    UV_INDEX = "uv_index"
    PRESSURE = "pressure"
    PRESSURE_UNIT = "pressure_unit"  # Deprecated, moved to capability attributes
    WIND_BEARING = "wind_bearing"
    WIND_GUST_SPEED = "wind_gust_speed"
    WIND_SPEED = "wind_speed"
    WIND_SPEED_UNIT = "wind_speed_unit"  # Deprecated, moved to capability attributes
    VISIBILITY = "visibility"
    VISIBILITY_UNIT = "visibility_unit"  # Deprecated, moved to capability attributes
    PRECIPITATION_UNIT = (
        "precipitation_unit"  # Deprecated, moved to capability attributes
    )


DOMAIN: Final = "weather"

DATA_COMPONENT: HassKey[EntityComponent[WeatherEntity]] = HassKey(DOMAIN)

INTENT_GET_WEATHER = "HassGetWeather"

VALID_UNITS_PRESSURE: set[str] = {
    UnitOfPressure.HPA,
    UnitOfPressure.KPA,
    UnitOfPressure.MBAR,
    UnitOfPressure.INHG,
    UnitOfPressure.MMHG,
}
VALID_UNITS_TEMPERATURE: set[str] = {
    UnitOfTemperature.CELSIUS,
    UnitOfTemperature.FAHRENHEIT,
}
VALID_UNITS_PRECIPITATION: set[str] = {
    UnitOfPrecipitationDepth.MILLIMETERS,
    UnitOfPrecipitationDepth.INCHES,
}
VALID_UNITS_VISIBILITY: set[str] = {
    UnitOfLength.KILOMETERS,
    UnitOfLength.MILES,
}
VALID_UNITS_WIND_SPEED: set[str] = {
    UnitOfSpeed.BEAUFORT,
    UnitOfSpeed.FEET_PER_SECOND,
    UnitOfSpeed.KILOMETERS_PER_HOUR,
    UnitOfSpeed.KNOTS,
    UnitOfSpeed.METERS_PER_SECOND,
    UnitOfSpeed.MILES_PER_HOUR,
}

VALID_UNITS: dict[str, set[str]] = {
    WeatherEntityCapabilityAttribute.PRESSURE_UNIT: VALID_UNITS_PRESSURE,
    WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: VALID_UNITS_TEMPERATURE,
    WeatherEntityCapabilityAttribute.VISIBILITY_UNIT: VALID_UNITS_VISIBILITY,
    WeatherEntityCapabilityAttribute.PRECIPITATION_UNIT: VALID_UNITS_PRECIPITATION,
    WeatherEntityCapabilityAttribute.WIND_SPEED_UNIT: VALID_UNITS_WIND_SPEED,
}


class WeatherService(StrEnum):
    """Store keys for weather services."""

    GET_FORECASTS = "get_forecasts"


class WeatherServiceArgument(StrEnum):
    """Store keys for weather service arguments."""

    TYPE = "type"


_DEPRECATED_ATTR_WEATHER_APPARENT_TEMPERATURE = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.APPARENT_TEMPERATURE, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_CLOUD_COVERAGE = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.CLOUD_COVERAGE, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_DEW_POINT = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.DEW_POINT, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_HUMIDITY = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.HUMIDITY, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_OZONE = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.OZONE, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_PRECIPITATION_UNIT = DeprecatedConstantEnum(
    WeatherEntityCapabilityAttribute.PRECIPITATION_UNIT, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_PRESSURE = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.PRESSURE, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_PRESSURE_UNIT = DeprecatedConstantEnum(
    WeatherEntityCapabilityAttribute.PRESSURE_UNIT, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_TEMPERATURE = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.TEMPERATURE, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_TEMPERATURE_UNIT = DeprecatedConstantEnum(
    WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_UV_INDEX = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.UV_INDEX, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_VISIBILITY = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.VISIBILITY, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_VISIBILITY_UNIT = DeprecatedConstantEnum(
    WeatherEntityCapabilityAttribute.VISIBILITY_UNIT, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_WIND_BEARING = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.WIND_BEARING, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_WIND_GUST_SPEED = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.WIND_GUST_SPEED, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_WIND_SPEED = DeprecatedConstantEnum(
    WeatherEntityStateAttribute.WIND_SPEED, "2028.2.0"
)
_DEPRECATED_ATTR_WEATHER_WIND_SPEED_UNIT = DeprecatedConstantEnum(
    WeatherEntityCapabilityAttribute.WIND_SPEED_UNIT, "2028.2.0"
)
_DEPRECATED_SERVICE_GET_FORECASTS = DeprecatedConstantEnum(
    WeatherService.GET_FORECASTS, "2028.2.0"
)
_DEPRECATED_UNIT_CONVERSIONS = DeprecatedConstant(
    {
        WeatherEntityCapabilityAttribute.PRESSURE_UNIT: PressureConverter.convert,
        WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: TemperatureConverter.convert,
        WeatherEntityCapabilityAttribute.VISIBILITY_UNIT: DistanceConverter.convert,
        WeatherEntityCapabilityAttribute.PRECIPITATION_UNIT: DistanceConverter.convert,
        WeatherEntityCapabilityAttribute.WIND_SPEED_UNIT: SpeedConverter.convert,
    },
    "the converters in homeassistant.util.unit_conversion",
    "2028.2.0",
)

__getattr__ = partial(check_if_deprecated_constant, module_globals=globals())
__dir__ = partial(
    dir_with_deprecated_constants, module_globals_keys=[*globals().keys()]
)
__all__ = all_with_deprecated_constants(globals())
