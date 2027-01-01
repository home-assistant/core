"""Binary sensors for the Whirlpool Appliances integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import override

from whirlpool.dryer import Dryer
from whirlpool.microwave import Microwave, MicrowaveDoorStatus
from whirlpool.washer import Washer

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WhirlpoolConfigEntry
from .entity import WhirlpoolEntity

PARALLEL_UPDATES = 1
SCAN_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True, kw_only=True)
class WhirlpoolBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a Whirlpool binary sensor entity."""

    value_fn: Callable[[Washer | Dryer], bool | None]


WASHER_DRYER_SENSORS: list[WhirlpoolBinarySensorEntityDescription] = [
    WhirlpoolBinarySensorEntityDescription(
        key="door",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=lambda appliance: appliance.get_door_open(),
    )
]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: WhirlpoolConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Config flow entry for Whirlpool binary sensors."""
    appliances_manager = config_entry.runtime_data

    washer_binary_sensors = [
        WhirlpoolBinarySensor(washer, description)
        for washer in appliances_manager.washers
        for description in WASHER_DRYER_SENSORS
    ]

    dryer_binary_sensors = [
        WhirlpoolBinarySensor(dryer, description)
        for dryer in appliances_manager.dryers
        for description in WASHER_DRYER_SENSORS
    ]

    microwave_binary_sensors: list[BinarySensorEntity] = [
        WhirlpoolMicrowaveDoorSensor(microwave)
        for microwave in appliances_manager.microwaves
    ]
    microwave_binary_sensors.extend(
        WhirlpoolMicrowaveTurntableSensor(microwave)
        for microwave in appliances_manager.microwaves
    )

    async_add_entities(
        [*washer_binary_sensors, *dryer_binary_sensors, *microwave_binary_sensors]
    )


class WhirlpoolBinarySensor(WhirlpoolEntity, BinarySensorEntity):
    """A class for the Whirlpool binary sensors."""

    _appliance: Washer | Dryer

    def __init__(
        self,
        appliance: Washer | Dryer,
        description: WhirlpoolBinarySensorEntityDescription,
    ) -> None:
        """Initialize the washer sensor."""
        super().__init__(appliance, unique_id_suffix=f"-{description.key}")
        self.entity_description: WhirlpoolBinarySensorEntityDescription = description

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.value_fn(self._appliance)


class WhirlpoolMicrowaveDoorSensor(WhirlpoolEntity, BinarySensorEntity):
    """Door sensor for a Whirlpool microwave."""

    _appliance: Microwave
    _attr_device_class = BinarySensorDeviceClass.DOOR

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave door sensor."""
        super().__init__(appliance, unique_id_suffix="-door")

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the microwave door is open."""
        door_status = self._appliance.get_door_status()
        if door_status is None:
            return None
        return door_status is MicrowaveDoorStatus.Open


class WhirlpoolMicrowaveTurntableSensor(WhirlpoolEntity, BinarySensorEntity):
    """Turntable sensor for a Whirlpool microwave."""

    _appliance: Microwave
    _attr_translation_key = "microwave_turntable"

    def __init__(self, appliance: Microwave) -> None:
        """Initialize the microwave turntable sensor."""
        super().__init__(appliance, unique_id_suffix="-turntable")

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the turntable is enabled."""
        return self._appliance.get_turntable_enabled()
