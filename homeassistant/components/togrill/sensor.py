"""Support for sensor entities."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast, override

from togrill_bluetooth.estimator import Estimate, Phase
from togrill_bluetooth.packets import (
    Packet,
    PacketA0Notify,
    PacketA1Notify,
    PacketACNotify,
)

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
from homeassistant.util.variance import ignore_variance

from .const import CONF_HAS_AMBIENT, CONF_PROBE_COUNT, MAX_PROBE_COUNT
from .coordinator import ToGrillConfigEntry, ToGrillCoordinator
from .entity import ToGrillEntity

PARALLEL_UPDATES = 0


@dataclass(kw_only=True, frozen=True)
class ToGrillSensorEntityDescription(SensorEntityDescription):
    """Description of entity."""

    packet_types: tuple[int, ...]
    packet_extract: Callable[[Packet], StateType]
    entity_supported: Callable[[Mapping[str, Any]], bool] = lambda _: True
    probe_number: int | None = None


def _get_temperature_description(probe_number: int):
    def _get(packet: Packet) -> StateType:
        if isinstance(packet, PacketACNotify):
            for probe in packet.probes:
                if probe.probe == probe_number:
                    return probe.temperature
            return None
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
        packet_types=(PacketA1Notify.type, PacketACNotify.type),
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
        packet_types=(PacketA0Notify.type,),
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
        packet_types=(PacketA1Notify.type,),
        packet_extract=_get_ambient_temperature,
        entity_supported=_ambient_supported,
    ),
)


PHASE_STATES = {
    Phase.COLLECTING: "collecting",
    Phase.STEADY: "steady",
    Phase.COOLING: "cooling",
    Phase.WARMING_UP: "warming_up",
    Phase.HEATING: "heating",
    Phase.STALL: "stall",
    Phase.DONE: "done",
}


def _estimated_done_fn() -> Callable[[Estimate], datetime | None]:
    # Estimates jitter from sample to sample
    done = ignore_variance(lambda done: done, timedelta(minutes=1))
    return lambda estimate: done(estimate.done) if estimate.done else None


@dataclass(kw_only=True, frozen=True)
class ToGrillEstimateSensorEntityDescription(SensorEntityDescription):
    """Description of a sensor based on the estimate of a probe."""

    create_value_fn: Callable[[], Callable[[Estimate], StateType | datetime]]
    """Create the value function of one entity, which may keep state."""


ESTIMATE_DESCRIPTIONS = (
    ToGrillEstimateSensorEntityDescription(
        key="estimated_done",
        translation_key="estimated_done",
        device_class=SensorDeviceClass.TIMESTAMP,
        create_value_fn=_estimated_done_fn,
    ),
    ToGrillEstimateSensorEntityDescription(
        key="cook_phase",
        translation_key="cook_phase",
        device_class=SensorDeviceClass.ENUM,
        options=list(PHASE_STATES.values()),
        create_value_fn=lambda: lambda estimate: PHASE_STATES[estimate.phase],
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ToGrillConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensor based on a config entry."""

    coordinator = entry.runtime_data

    entities: list[SensorEntity] = [
        ToGrillSensor(coordinator, entity_description)
        for entity_description in ENTITY_DESCRIPTIONS
        if entity_description.entity_supported(entry.data)
    ]
    entities.extend(
        ToGrillEstimateSensor(coordinator, entity_description, probe_number)
        for probe_number in range(1, entry.data[CONF_PROBE_COUNT] + 1)
        for entity_description in ESTIMATE_DESCRIPTIONS
    )
    async_add_entities(entities)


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
        for packet_type in self.entity_description.packet_types:
            if (packet := self.coordinator.data.get((packet_type, None))) and (
                value := self.entity_description.packet_extract(packet)
            ) is not None:
                return value
        return None


class ToGrillEstimateSensor(ToGrillEntity, SensorEntity):
    """Representation of a sensor based on the estimate of a probe."""

    entity_description: ToGrillEstimateSensorEntityDescription

    def __init__(
        self,
        coordinator: ToGrillCoordinator,
        entity_description: ToGrillEstimateSensorEntityDescription,
        probe_number: int,
    ) -> None:
        """Initialize sensor."""

        super().__init__(coordinator, probe_number)
        self.entity_description = entity_description
        self._probe_number = probe_number
        self._attr_unique_id = (
            f"{coordinator.address}_{entity_description.key}_{probe_number}"
        )
        self._value_fn = entity_description.create_value_fn()
        self._attr_native_value = self._get_value()

    def _get_value(self) -> StateType | datetime:
        value = None
        if estimate := self.coordinator.estimator.estimate(self._probe_number):
            value = self._value_fn(estimate)
        if value is None:
            # Start over, so a value after unknown is not held back
            self._value_fn = self.entity_description.create_value_fn()
        return value

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        self._attr_native_value = self._get_value()
        super()._handle_coordinator_update()
