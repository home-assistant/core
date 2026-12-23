"""Sensor platform for GPSD integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
import math
from typing import cast, override

from gps.aiogps import aiogps

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfLength, UnitOfSpeed
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import GPSDConfigEntry
from .const import DOMAIN, SIGNAL_UPDATE

_LOGGER = logging.getLogger(__name__)

DEFAULT_NAME = "GPS"

_MODE_VALUES = {2: "2d_fix", 3: "3d_fix"}


def count_total_satellites_fn(client: aiogps) -> int | None:
    """Count the number of total satellites."""
    if not client.satellites:
        return None
    return len(client.satellites)


def count_used_satellites_fn(client: aiogps) -> int | None:
    """Count the number of used satellites."""
    if not client.satellites:
        return None
    return sum(1 for satellite in client.satellites if satellite.used)


def latitude_fn(client: aiogps) -> float | None:
    """Return the latitude of the fix."""
    if client.fix.mode not in _MODE_VALUES:
        return None
    return cast(float, client.fix.latitude)


def longitude_fn(client: aiogps) -> float | None:
    """Return the longitude of the fix."""
    if client.fix.mode not in _MODE_VALUES:
        return None
    return cast(float, client.fix.longitude)


def elevation_fn(client: aiogps) -> float:
    """Return the elevation of the fix."""
    alt_hae = cast(float, client.fix.altHAE)
    if not math.isnan(alt_hae):
        return alt_hae
    return cast(float, client.fix.altitude)


def time_fn(client: aiogps) -> datetime | None:
    """Return the time of the fix."""
    if not isinstance(client.fix.time, str):
        return None
    return dt_util.parse_datetime(client.fix.time)


@dataclass(frozen=True, kw_only=True)
class GpsdSensorDescription(SensorEntityDescription):
    """Class describing GPSD sensor entities."""

    value_fn: Callable[[aiogps], StateType | datetime]


SENSOR_TYPES: tuple[GpsdSensorDescription, ...] = (
    GpsdSensorDescription(
        key="mode",
        translation_key="mode",
        name=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        options=list(_MODE_VALUES.values()),
        value_fn=lambda client: _MODE_VALUES.get(client.fix.mode),
    ),
    GpsdSensorDescription(
        key="latitude",
        translation_key="latitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=latitude_fn,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="longitude",
        translation_key="longitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=longitude_fn,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="elevation",
        translation_key="elevation",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.METERS,
        value_fn=elevation_fn,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="time",
        translation_key="time",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=time_fn,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="speed",
        translation_key="speed",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        value_fn=lambda client: client.fix.speed,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="climb",
        translation_key="climb",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        value_fn=lambda client: client.fix.climb,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="total_satellites",
        translation_key="total_satellites",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=count_total_satellites_fn,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="used_satellites",
        translation_key="used_satellites",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=count_used_satellites_fn,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: GPSDConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the GPSD component."""
    async_add_entities(
        [
            GpsdSensor(
                config_entry.runtime_data,
                config_entry.entry_id,
                description,
            )
            for description in SENSOR_TYPES
        ]
    )


class GpsdSensor(SensorEntity):
    """Representation of a GPS receiver available via GPSD."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    entity_description: GpsdSensorDescription

    def __init__(
        self,
        client: aiogps,
        unique_id: str,
        description: GpsdSensorDescription,
    ) -> None:
        """Initialize the GPSD sensor."""
        self.entity_description = description
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, unique_id)},
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_unique_id = f"{unique_id}-{self.entity_description.key}"

        self._client = client

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to GPSD updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        """Write the updated state."""
        self.async_write_ha_state()

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the state of GPSD."""
        value = self.entity_description.value_fn(self._client)
        if isinstance(value, float) and math.isnan(value):
            return None
        return value
