"""Sensor entities for MusicCast."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aiomusiccast.features import DeviceFeature, ZoneFeature
from aiomusiccast.musiccast_data import MusicCastData, MusicCastZoneData

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfFrequency,
    UnitOfInformation,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util.unit_conversion import FrequencyConverter

from .coordinator import MusicCastConfigEntry, MusicCastDataUpdateCoordinator
from .entity import MusicCastDeviceEntity

PARALLEL_UPDATES = 0

# Format some devices report without a signal
NO_SIGNAL = "---"


@dataclass(frozen=True, kw_only=True)
class MusicCastDeviceSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of a MusicCast device."""

    value_fn: Callable[[MusicCastData], StateType]


@dataclass(frozen=True, kw_only=True)
class MusicCastZoneSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of a MusicCast zone."""

    value_fn: Callable[[MusicCastZoneData], StateType]


def _signal_format(zone: MusicCastZoneData) -> str | None:
    """Return the audio format, None without a signal."""
    if zone.signal_info is None or zone.signal_info.format == NO_SIGNAL:
        return None
    return zone.signal_info.format


def _signal_sample_rate(zone: MusicCastZoneData) -> float | None:
    """Return the sample rate in kHz, None without a signal."""
    if zone.signal_info is None or not zone.signal_info.sample_rate:
        return None
    # The device reports it as text, e.g. "44.1 kHz"
    value, _, unit = zone.signal_info.sample_rate.partition(" ")
    try:
        return FrequencyConverter.convert(float(value), unit, UnitOfFrequency.KILOHERTZ)
    except ValueError, HomeAssistantError:
        return None


def _signal_bit_depth(zone: MusicCastZoneData) -> int | None:
    """Return the bit depth, None if the device doesn't report it."""
    if zone.signal_info is None or not zone.signal_info.bit_depth:
        return None
    # The device reports it as text, e.g. "16 bit"
    try:
        return int(zone.signal_info.bit_depth.partition(" ")[0])
    except ValueError:
        return None


def _signal_bitrate(zone: MusicCastZoneData) -> int | None:
    """Return the bitrate in kbit/s, None if the device doesn't report it."""
    if zone.signal_info is None:
        return None
    # The device reports it in kbit/s, and 0 when it is unknown
    return zone.signal_info.bitrate or None


WIFI_SIGNAL = MusicCastDeviceSensorEntityDescription(
    key="wifi_signal",
    translation_key="wifi_signal",
    native_unit_of_measurement=PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    value_fn=lambda data: data.wlan_strength,
)

SIGNAL_SENSORS: tuple[MusicCastZoneSensorEntityDescription, ...] = (
    MusicCastZoneSensorEntityDescription(
        key="signal_format",
        translation_key="signal_format",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_signal_format,
    ),
    MusicCastZoneSensorEntityDescription(
        key="signal_sample_rate",
        translation_key="signal_sample_rate",
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.KILOHERTZ,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_signal_sample_rate,
    ),
    MusicCastZoneSensorEntityDescription(
        key="signal_bit_depth",
        translation_key="signal_bit_depth",
        native_unit_of_measurement=UnitOfInformation.BITS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_signal_bit_depth,
    ),
    MusicCastZoneSensorEntityDescription(
        key="signal_bitrate",
        translation_key="signal_bitrate",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.KILOBITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_signal_bitrate,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MusicCastConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up MusicCast sensor entities based on a config entry."""
    coordinator = entry.runtime_data

    entities: list[SensorEntity] = []
    if DeviceFeature.WIRELESS_LAN in coordinator.musiccast.features:
        entities.append(MusicCastDeviceSensor(coordinator, WIFI_SIGNAL))
    entities.extend(
        MusicCastZoneSensor(coordinator, description, zone_id)
        for zone_id, zone in coordinator.data.zones.items()
        if ZoneFeature.SIGNAL_INFO in zone.features
        for description in SIGNAL_SENSORS
    )

    async_add_entities(entities)


class MusicCastDeviceSensor(MusicCastDeviceEntity, SensorEntity):
    """Representation of a sensor of a MusicCast device."""

    _attr_has_entity_name = True
    entity_description: MusicCastDeviceSensorEntityDescription

    def __init__(
        self,
        coordinator: MusicCastDataUpdateCoordinator,
        description: MusicCastDeviceSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator=coordinator,
            enabled_default=description.entity_registry_enabled_default,
        )
        self.entity_description = description
        self._attr_unique_id = f"{self.device_id}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the value of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class MusicCastZoneSensor(MusicCastDeviceEntity, SensorEntity):
    """Representation of a sensor of a MusicCast zone."""

    _attr_has_entity_name = True
    entity_description: MusicCastZoneSensorEntityDescription

    def __init__(
        self,
        coordinator: MusicCastDataUpdateCoordinator,
        description: MusicCastZoneSensorEntityDescription,
        zone_id: str,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(
            coordinator=coordinator,
            enabled_default=description.entity_registry_enabled_default,
        )
        self._zone_id = zone_id
        self.entity_description = description
        self._attr_unique_id = f"{self.device_id}_{description.key}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the value of the sensor."""
        return self.entity_description.value_fn(
            self.coordinator.data.zones[self._zone_id]
        )
