"""Constants for weather."""

from collections.abc import Callable
from enum import IntFlag, StrEnum
from typing import TYPE_CHECKING, Final

from homeassistant.const import (
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.helpers.deprecation import EnumWithDeprecatedMembers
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

ATTR_WEATHER_HUMIDITY = "humidity"
ATTR_WEATHER_OZONE = "ozone"
ATTR_WEATHER_DEW_POINT = "dew_point"
ATTR_WEATHER_PRESSURE = "pressure"
ATTR_WEATHER_PRESSURE_UNIT = "pressure_unit"
ATTR_WEATHER_APPARENT_TEMPERATURE = "apparent_temperature"
ATTR_WEATHER_TEMPERATURE = "temperature"
ATTR_WEATHER_TEMPERATURE_UNIT = "temperature_unit"
ATTR_WEATHER_VISIBILITY = "visibility"
ATTR_WEATHER_VISIBILITY_UNIT = "visibility_unit"
ATTR_WEATHER_WIND_BEARING = "wind_bearing"
ATTR_WEATHER_WIND_GUST_SPEED = "wind_gust_speed"
ATTR_WEATHER_WIND_SPEED = "wind_speed"
ATTR_WEATHER_WIND_SPEED_UNIT = "wind_speed_unit"
ATTR_WEATHER_PRECIPITATION_UNIT = "precipitation_unit"
ATTR_WEATHER_CLOUD_COVERAGE = "cloud_coverage"
ATTR_WEATHER_UV_INDEX = "uv_index"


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

SERVICE_GET_FORECASTS: Final = "get_forecasts"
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

UNIT_CONVERSIONS: dict[str, Callable[[float, str, str], float]] = {
    WeatherEntityCapabilityAttribute.PRESSURE_UNIT: PressureConverter.convert,
    WeatherEntityCapabilityAttribute.TEMPERATURE_UNIT: TemperatureConverter.convert,
    WeatherEntityCapabilityAttribute.VISIBILITY_UNIT: DistanceConverter.convert,
    WeatherEntityCapabilityAttribute.PRECIPITATION_UNIT: DistanceConverter.convert,
    WeatherEntityCapabilityAttribute.WIND_SPEED_UNIT: SpeedConverter.convert,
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
