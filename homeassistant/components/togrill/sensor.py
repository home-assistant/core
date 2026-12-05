"""Support for sensor entities."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast, override

from togrill_bluetooth.estimator import Estimate, Phase
from togrill_bluetooth.packets import Packet, PacketA0Notify, PacketA1Notify

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import CONF_HAS_AMBIENT, CONF_PROBE_COUNT, MAX_PROBE_COUNT
from .coordinator import ToGrillConfigEntry, ToGrillCoordinator
from .entity import ToGrillEntity

PARALLEL_UPDATES = 0


@dataclass(kw_only=True, frozen=True)
class ToGrillSensorEntityDescription(SensorEntityDescription):
    """Description of entity."""

    packet_type: int
    packet_extract: Callable[[Packet], StateType]
    entity_supported: Callable[[Mapping[str, Any]], bool] = lambda _: True
    probe_number: int | None = None


def _get_temperature_description(probe_number: int):
    def _get(packet: Packet) -> StateType:
        assert isinstance(packet, PacketA1Notify)
        if len(packet.temperatures) < probe_number:
            return None
        temperature = packet.temperatures[probe_number - 1]
        if temperature is None:
            return None
        return temperature

    def _supported(config: Mapping[str, Any]):
        return probe_number <= config[CONF_PROBE_COUNT]

    return ToGrillSensorEntityDescription(
        key=f"temperature_{probe_number}",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        packet_type=PacketA1Notify.type,
        packet_extract=_get,
        entity_supported=_supported,
        probe_number=probe_number,
    )


def _get_ambient_temperature(packet: Packet) -> StateType:
    """Extract ambient temperature from packet.

    The ambient temperature is the last value in the temperatures list
    when the device has an ambient sensor.
    """
    assert isinstance(packet, PacketA1Notify)
    if not packet.temperatures:
        return None
    # Ambient is always the last temperature value
    temperature = packet.temperatures[-1]
    if temperature is None:
        return None
    return temperature


def _ambient_supported(config: Mapping[str, Any]) -> bool:
    """Check if ambient sensor is supported."""
    return config.get(CONF_HAS_AMBIENT, False)


ENTITY_DESCRIPTIONS = (
    ToGrillSensorEntityDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        packet_type=PacketA0Notify.type,
        packet_extract=lambda packet: cast(PacketA0Notify, packet).battery,
    ),
    *[
        _get_temperature_description(probe_number)
        for probe_number in range(1, MAX_PROBE_COUNT + 1)
    ],
    ToGrillSensorEntityDescription(
        key="ambient_temperature",
        translation_key="ambient_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        packet_type=PacketA1Notify.type,
        packet_extract=_get_ambient_temperature,
        entity_supported=_ambient_supported,
    ),
)


@dataclass(kw_only=True, frozen=True)
class ToGrillEstimateSensorEntityDescription(SensorEntityDescription):
    """Description of an entity based on the probe estimate."""

    value_fn: Callable[[Estimate], StateType | datetime]
    probe_number: int
    min_change: timedelta | None = None


def _round_to_second(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return (value + timedelta(milliseconds=500)).replace(microsecond=0)


# Phase.UNKNOWN means the temperature is not changing, "unknown" is a reserved state
PHASE_STATES = {phase: phase.value for phase in Phase} | {Phase.UNKNOWN: "idle"}


def _get_estimate_descriptions(
    probe_number: int,
) -> tuple[ToGrillEstimateSensorEntityDescription, ...]:
    return (
        ToGrillEstimateSensorEntityDescription(
            key=f"estimated_done_{probe_number}",
            translation_key="estimated_done",
            device_class=SensorDeviceClass.TIMESTAMP,
            value_fn=lambda estimate: _round_to_second(estimate.done),
            min_change=timedelta(minutes=1),
            probe_number=probe_number,
        ),
        ToGrillEstimateSensorEntityDescription(
            key=f"cook_phase_{probe_number}",
            translation_key="cook_phase",
            device_class=SensorDeviceClass.ENUM,
            options=list(PHASE_STATES.values()),
            value_fn=lambda estimate: PHASE_STATES[estimate.phase],
            probe_number=probe_number,
        ),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ToGrillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensor based on a config entry."""

    coordinator = entry.runtime_data

    async_add_entities(
        ToGrillSensor(coordinator, entity_description)
        for entity_description in ENTITY_DESCRIPTIONS
        if entity_description.entity_supported(entry.data)
    )
    async_add_entities(
        ToGrillEstimateSensor(coordinator, entity_description)
        for probe_number in range(1, entry.data[CONF_PROBE_COUNT] + 1)
        for entity_description in _get_estimate_descriptions(probe_number)
    )


class ToGrillSensor(ToGrillEntity, SensorEntity):
    """Representation of a sensor."""

    entity_description: ToGrillSensorEntityDescription

    def __init__(
        self,
        coordinator: ToGrillCoordinator,
        entity_description: ToGrillSensorEntityDescription,
    ) -> None:
        """Initialize sensor."""

        super().__init__(coordinator, entity_description.probe_number)
        self.entity_description = entity_description
        self._attr_unique_id = f"{coordinator.address}_{entity_description.key}"

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return super().available and self.native_value is not None

    @property
    @override
    def native_value(self) -> StateType:
        """Get current value."""
        if packet := self.coordinator.data.get(
            (self.entity_description.packet_type, None)
        ):
            return self.entity_description.packet_extract(packet)
        return None


class ToGrillEstimateSensor(ToGrillEntity, SensorEntity):
    """Representation of a sensor based on the probe estimate."""

    entity_description: ToGrillEstimateSensorEntityDescription

    def __init__(
        self,
        coordinator: ToGrillCoordinator,
        entity_description: ToGrillEstimateSensorEntityDescription,
    ) -> None:
        """Initialize sensor."""

        super().__init__(coordinator, entity_description.probe_number)
        self.entity_description = entity_description
        self._attr_unique_id = f"{coordinator.address}_{entity_description.key}"
        self._attr_native_value = self._get_value()

    def _get_value(self) -> StateType | datetime:
        if estimate := self.coordinator.estimates.get(
            self.entity_description.probe_number
        ):
            return self.entity_description.value_fn(estimate)
        return None

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        value = self._get_value()
        current = self._attr_native_value
        min_change = self.entity_description.min_change
        # Estimates jitter from sample to sample, only update on a significant change
        if (
            min_change is None
            or value is None
            or current is None
            or abs(cast(datetime, value) - cast(datetime, current)) > min_change
        ):
            self._attr_native_value = value
        super()._handle_coordinator_update()
