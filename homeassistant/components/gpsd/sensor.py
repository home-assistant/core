"""Sensor platform for GPSD integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
import math
from typing import cast, override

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

from . import GPSDConfigEntry, GPSDData
from .const import DOMAIN, SIGNAL_CONNECTION_STATE, SIGNAL_UPDATE

_LOGGER = logging.getLogger(__name__)

DEFAULT_NAME = "GPS"

_MODE_VALUES = {2: "2d_fix", 3: "3d_fix"}


def count_total_satellites_fn(data: GPSDData) -> int | None:
    """Count the number of total satellites."""
    if not data.satellites_received:
        return None
    return len(data.client.satellites)


def count_used_satellites_fn(data: GPSDData) -> int | None:
    """Count the number of used satellites."""
    if not data.satellites_received:
        return None
    return sum(1 for satellite in data.client.satellites if satellite.used)


def latitude_fn(data: GPSDData) -> float | None:
    """Return the latitude of the fix."""
    if data.client.fix.mode not in _MODE_VALUES:
        return None
    return cast(float, data.client.fix.latitude)


def longitude_fn(data: GPSDData) -> float | None:
    """Return the longitude of the fix."""
    if data.client.fix.mode not in _MODE_VALUES:
        return None
    return cast(float, data.client.fix.longitude)


def elevation_fn(data: GPSDData) -> float:
    """Return the elevation of the fix."""
    alt_hae = cast(float, data.client.fix.altHAE)
    if not math.isnan(alt_hae):
        return alt_hae
    return cast(float, data.client.fix.altitude)


def time_fn(data: GPSDData) -> datetime | None:
    """Return the time of the fix."""
    if not isinstance(data.client.fix.time, str):
        return None
    return dt_util.parse_datetime(data.client.fix.time)


@dataclass(frozen=True, kw_only=True)
class GpsdSensorDescription(SensorEntityDescription):
    """Class describing GPSD sensor entities."""

    value_fn: Callable[[GPSDData], StateType | datetime]
    message_class: str


SENSOR_TYPES: tuple[GpsdSensorDescription, ...] = (
    GpsdSensorDescription(
        key="mode",
        translation_key="mode",
        name=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.ENUM,
        options=list(_MODE_VALUES.values()),
        value_fn=lambda data: _MODE_VALUES.get(data.client.fix.mode),
        message_class="TPV",
    ),
    GpsdSensorDescription(
        key="latitude",
        translation_key="latitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=latitude_fn,
        message_class="TPV",
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="longitude",
        translation_key="longitude",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=longitude_fn,
        message_class="TPV",
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="elevation",
        translation_key="elevation",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.DISTANCE,
        native_unit_of_measurement=UnitOfLength.METERS,
        value_fn=elevation_fn,
        message_class="TPV",
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="time",
        translation_key="time",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=time_fn,
        message_class="TPV",
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="speed",
        translation_key="speed",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        value_fn=lambda data: data.client.fix.speed,
        message_class="TPV",
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="climb",
        translation_key="climb",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.SPEED,
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        value_fn=lambda data: data.client.fix.climb,
        message_class="TPV",
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="total_satellites",
        translation_key="total_satellites",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=count_total_satellites_fn,
        message_class="SKY",
        entity_registry_enabled_default=False,
    ),
    GpsdSensorDescription(
        key="used_satellites",
        translation_key="used_satellites",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=count_used_satellites_fn,
        message_class="SKY",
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
        data: GPSDData,
        entry_id: str,
        description: GpsdSensorDescription,
    ) -> None:
        """Initialize the GPSD sensor."""
        self.entity_description = description
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_unique_id = f"{entry_id}-{self.entity_description.key}"

        self._data = data
        self._entry_id = entry_id
        self._last_state: tuple[StateType | datetime, bool] | None = None

    @property
    @override
    def available(self) -> bool:
        """Return whether the GPSD connection is available."""
        return self._data.available

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to GPSD updates."""
        await super().async_added_to_hass()
        entry_id = self._entry_id
        for signal in (
            f"{SIGNAL_UPDATE}-{entry_id}-{self.entity_description.message_class}",
            f"{SIGNAL_CONNECTION_STATE}-{entry_id}",
        ):
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal, self._handle_update)
            )

    def _get_state(self) -> tuple[StateType | datetime, bool]:
        """Return the native value and availability."""
        value = self.entity_description.value_fn(self._data)
        if isinstance(value, float) and math.isnan(value):
            value = None
        return value, self.available

    @callback
    def _handle_update(self) -> None:
        """Write the state if the value or availability changed."""
        state = self._get_state()
        if state == self._last_state:
            return
        self._last_state = state
        self.async_write_ha_state()

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the state of GPSD."""
        return self._get_state()[0]
