"""Sensor platform for SMHI integration."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, override

from pysmhi import SMHIFireForecast

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    PERCENTAGE,
    UnitOfSpeed,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import (
    SMHIConfigEntry,
    SMHIDataUpdateCoordinator,
    SMHIFireDataUpdateCoordinator,
)
from .entity import SmhiFireEntity, SmhiWeatherEntity

PARALLEL_UPDATES = 0

FWI_INDEX_MAP = {
    "1": "very_low",
    "2": "low",
    "3": "moderate",
    "4": "high",
    "5": "very_high",
    "6": "extreme",
}
GRASSFIRE_MAP = {
    "1": "snow_cover",
    "2": "season_over",
    "3": "low",
    "4": "moderate",
    "5": "high",
    "6": "very_high",
}
FORESTDRY_MAP = {
    "1": "very_wet",
    "2": "wet",
    "3": "moderate_wet",
    "4": "dry",
    "5": "very_dry",
    "6": "extremely_dry",
}
PRECIPITATION_CATEGORY_MAP = {
    0: "no_precipitation",
    1: "rain",
    2: "thunderstorm",
    3: "freezing_rain",
    4: "mixed_ice",
    5: "snow",
    6: "wet_snow",
    7: "rain_snow_mixed",
    8: "ice_pellets",
    9: "graupel",
    10: "hail",
    11: "drizzle",
    12: "freezing_drizzle",
}


def get_percentage_values(entity: SMHIWeatherSensor, key: str) -> int | None:
    """Return percentage values in correct range."""
    value: int | None = entity.coordinator.current.get(key)  # type: ignore[assignment]
    if value is not None and 0 <= value <= 100:
        return value
    if value is not None:
        return 0
    return None


def get_precipitation_category(entity: SMHIWeatherSensor) -> str | None:
    """Return the precipitation category."""
    value: int | None = entity.coordinator.current.get("precipitation_category")
    if value in PRECIPITATION_CATEGORY_MAP:
        return PRECIPITATION_CATEGORY_MAP[value]
    return None


def get_fire_index_value(entity: SMHIFireSensor, key: str) -> str:
    """Return index value as string."""
    value: int | None = entity.coordinator.fire_current.get(key)  # type: ignore[assignment]
    if value is not None and value > 0:
        return str(int(value))
    return "0"


def get_fire_category(value: float | None, categories: dict[str, str]) -> str | None:
    """Return the category for a fire index value."""
    if value is None or value <= 0:
        return None
    # SMHI sends index values as floats, e.g. 1.0
    return categories.get(str(int(value)))


def get_fire_metrics(forecast: SMHIFireForecast) -> dict[str, Any]:
    """Return the fire metrics of a SMHI fire forecast entry."""
    return {
        "fire_weather_index": forecast["fwi"],
        "initial_spread_index": forecast["isi"],
        "build_up_index": forecast["bui"],  # codespell:ignore bui
        "fine_fuel_moisture_code": forecast["ffmc"],
        "duff_moisture_code": forecast["dmc"],
        "drought_code": forecast["dc"],
        "rate_of_spread": forecast["rn"],
        "grassfire": get_fire_category(forecast["grassfire"], GRASSFIRE_MAP),
        "forestdry": get_fire_category(forecast["forestdry"], FORESTDRY_MAP),
    }


def create_fire_forecast(forecast: SMHIFireForecast) -> dict[str, Any]:
    """Create a fire risk forecast entry from SMHI fire data."""
    return {
        "datetime": forecast["valid_time"].isoformat(),
        "risk": get_fire_category(forecast["fwiindex"], FWI_INDEX_MAP),
        **get_fire_metrics(forecast),
    }


def get_fire_forecast(
    forecast_data: list[SMHIFireForecast], *, daily: bool
) -> list[dict[str, Any]] | None:
    """Convert SMHI fire data to a fire risk forecast."""
    if len(forecast_data) < 3:
        return None

    # The first daily entry is today, which the entity state already covers.
    forecasts = forecast_data[1:] if daily else forecast_data
    return [create_fire_forecast(forecast) for forecast in forecasts]


@dataclass(frozen=True, kw_only=True)
class SMHIWeatherEntityDescription(SensorEntityDescription):
    """Describes SMHI weather entity."""

    value_fn: Callable[[SMHIWeatherSensor], StateType | datetime]


@dataclass(frozen=True, kw_only=True)
class SMHIFireEntityDescription(SensorEntityDescription):
    """Describes SMHI fire entity."""

    value_fn: Callable[[SMHIFireSensor], StateType | datetime]


WEATHER_SENSOR_DESCRIPTIONS: tuple[SMHIWeatherEntityDescription, ...] = (
    SMHIWeatherEntityDescription(
        key="thunder",
        translation_key="thunder",
        value_fn=lambda entity: get_percentage_values(entity, "thunder"),
        native_unit_of_measurement=PERCENTAGE,
    ),
    SMHIWeatherEntityDescription(
        key="total_cloud",
        translation_key="total_cloud",
        value_fn=lambda entity: get_percentage_values(entity, "total_cloud"),
        native_unit_of_measurement=PERCENTAGE,
        entity_registry_enabled_default=False,
    ),
    SMHIWeatherEntityDescription(
        key="low_cloud",
        translation_key="low_cloud",
        value_fn=lambda entity: get_percentage_values(entity, "low_cloud"),
        native_unit_of_measurement=PERCENTAGE,
        entity_registry_enabled_default=False,
    ),
    SMHIWeatherEntityDescription(
        key="medium_cloud",
        translation_key="medium_cloud",
        value_fn=lambda entity: get_percentage_values(entity, "medium_cloud"),
        native_unit_of_measurement=PERCENTAGE,
        entity_registry_enabled_default=False,
    ),
    SMHIWeatherEntityDescription(
        key="high_cloud",
        translation_key="high_cloud",
        value_fn=lambda entity: get_percentage_values(entity, "high_cloud"),
        native_unit_of_measurement=PERCENTAGE,
        entity_registry_enabled_default=False,
    ),
    SMHIWeatherEntityDescription(
        key="precipitation_category",
        translation_key="precipitation_category",
        value_fn=get_precipitation_category,
        device_class=SensorDeviceClass.ENUM,
        options=[*PRECIPITATION_CATEGORY_MAP.values()],
    ),
    SMHIWeatherEntityDescription(
        key="frozen_precipitation",
        translation_key="frozen_precipitation",
        value_fn=lambda entity: get_percentage_values(entity, "frozen_precipitation"),
        native_unit_of_measurement=PERCENTAGE,
    ),
)
FIRE_SENSOR_DESCRIPTIONS: tuple[SMHIFireEntityDescription, ...] = (
    SMHIFireEntityDescription(
        key="fwiindex",
        translation_key="fwiindex",
        value_fn=(
            lambda entity: FWI_INDEX_MAP.get(get_fire_index_value(entity, "fwiindex"))
        ),
        device_class=SensorDeviceClass.ENUM,
        options=[*FWI_INDEX_MAP.values()],
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="fire_weather_index",
        translation_key="fire_weather_index",
        value_fn=lambda entity: entity.coordinator.fire_current.get("fwi"),
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SMHIFireEntityDescription(
        key="initial_spread_index",
        translation_key="initial_spread_index",
        value_fn=lambda entity: entity.coordinator.fire_current.get("isi"),
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="build_up_index",
        translation_key="build_up_index",
        value_fn=(
            lambda entity: entity.coordinator.fire_current.get(
                "bui"  # codespell:ignore bui
            )
        ),
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="fine_fuel_moisture_code",
        translation_key="fine_fuel_moisture_code",
        value_fn=lambda entity: entity.coordinator.fire_current.get("ffmc"),
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="duff_moisture_code",
        translation_key="duff_moisture_code",
        value_fn=lambda entity: entity.coordinator.fire_current.get("dmc"),
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="drought_code",
        translation_key="drought_code",
        value_fn=lambda entity: entity.coordinator.fire_current.get("dc"),
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="grassfire",
        translation_key="grassfire",
        value_fn=(
            lambda entity: GRASSFIRE_MAP.get(get_fire_index_value(entity, "grassfire"))
        ),
        device_class=SensorDeviceClass.ENUM,
        options=[*GRASSFIRE_MAP.values()],
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="rate_of_spread",
        translation_key="rate_of_spread",
        value_fn=lambda entity: entity.coordinator.fire_current.get("rn"),
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_MINUTE,
        entity_registry_enabled_default=False,
    ),
    SMHIFireEntityDescription(
        key="forestdry",
        translation_key="forestdry",
        value_fn=(
            lambda entity: FORESTDRY_MAP.get(get_fire_index_value(entity, "forestdry"))
        ),
        device_class=SensorDeviceClass.ENUM,
        options=[*FORESTDRY_MAP.values()],
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SMHIConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up SMHI sensor platform."""

    coordinator = entry.runtime_data[0]
    fire_coordinator = entry.runtime_data[1]
    location = entry.data
    entities: list[SMHIWeatherSensor | SMHIFireSensor | SmhiFire] = []
    entities.extend(
        SMHIWeatherSensor(
            location[CONF_LOCATION][CONF_LATITUDE],
            location[CONF_LOCATION][CONF_LONGITUDE],
            coordinator=coordinator,
            entity_description=description,
        )
        for description in WEATHER_SENSOR_DESCRIPTIONS
    )
    entities.extend(
        SMHIFireSensor(
            location[CONF_LOCATION][CONF_LATITUDE],
            location[CONF_LOCATION][CONF_LONGITUDE],
            coordinator=fire_coordinator,
            entity_description=description,
        )
        for description in FIRE_SENSOR_DESCRIPTIONS
    )
    entities.append(
        SmhiFire(
            location[CONF_LOCATION][CONF_LATITUDE],
            location[CONF_LOCATION][CONF_LONGITUDE],
            coordinator=fire_coordinator,
        )
    )

    async_add_entities(entities)


class SMHIWeatherSensor(SmhiWeatherEntity, SensorEntity):
    """Representation of a SMHI Weather Sensor."""

    entity_description: SMHIWeatherEntityDescription

    def __init__(
        self,
        latitude: str,
        longitude: str,
        coordinator: SMHIDataUpdateCoordinator,
        entity_description: SMHIWeatherEntityDescription,
    ) -> None:
        """Initiate SMHI Sensor."""
        self.entity_description = entity_description
        super().__init__(
            latitude,
            longitude,
            coordinator,
        )
        self._attr_unique_id = f"{latitude}, {longitude}-{entity_description.key}"

    @override
    def update_entity_data(self) -> None:
        """Refresh the entity data."""
        if self.coordinator.data.daily:
            self._attr_native_value = self.entity_description.value_fn(self)


class SMHIFireSensor(SmhiFireEntity, SensorEntity):
    """Representation of a SMHI Weather Sensor."""

    entity_description: SMHIFireEntityDescription

    def __init__(
        self,
        latitude: str,
        longitude: str,
        coordinator: SMHIFireDataUpdateCoordinator,
        entity_description: SMHIFireEntityDescription,
    ) -> None:
        """Initiate SMHI Sensor."""
        self.entity_description = entity_description
        super().__init__(
            latitude,
            longitude,
            coordinator,
        )
        self._attr_unique_id = f"{latitude}, {longitude}-{entity_description.key}"

    @override
    def update_entity_data(self) -> None:
        """Refresh the entity data."""
        if self.coordinator.data.fire_daily:
            self._attr_native_value = self.entity_description.value_fn(self)


class SmhiFire(SmhiFireEntity, SensorEntity):
    """Representation of the SMHI fire risk and its forecast."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [*FWI_INDEX_MAP.values()]
    _attr_translation_key = "fire_risk"
    # Forecasts are only useful live and would bloat the recorder database.
    _unrecorded_attributes = frozenset({"forecast", "hourly_forecast"})

    def __init__(
        self,
        latitude: str,
        longitude: str,
        coordinator: SMHIFireDataUpdateCoordinator,
    ) -> None:
        """Initialize the fire risk entity."""
        super().__init__(latitude, longitude, coordinator)
        self._attr_unique_id = f"{latitude}, {longitude}-fire-risk"
        self._latitude = float(latitude)
        self._longitude = float(longitude)

    @override
    def update_entity_data(self) -> None:
        """Refresh the current fire risk."""
        if fire_data := self.coordinator.data.fire_daily:
            self._attr_native_value = get_fire_category(
                fire_data[0]["fwiindex"], FWI_INDEX_MAP
            )

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the current fire metrics and the fire risk forecasts."""
        attributes: dict[str, Any] = {
            "latitude": self._latitude,
            "longitude": self._longitude,
        }
        if fire_daily := self.coordinator.data.fire_daily:
            attributes.update(
                {
                    **get_fire_metrics(fire_daily[0]),
                    "forecast": get_fire_forecast(fire_daily, daily=True),
                    "hourly_forecast": get_fire_forecast(
                        self.coordinator.data.fire_hourly, daily=False
                    ),
                }
            )
        return attributes
