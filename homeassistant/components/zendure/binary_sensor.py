"""Binary sensor platform for Zendure devices."""

from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import ZendureConfigEntry
from .entity import ZendureEntity

PARALLEL_UPDATES = 0

DEVICE_BINARY_SENSORS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="heatState",
        translation_key="battery_heating",
        device_class=BinarySensorDeviceClass.HEAT,
    ),
    BinarySensorEntityDescription(
        key="pass",
        translation_key="bypass",
    ),
    BinarySensorEntityDescription(
        key="reverseState",
        translation_key="reverse_flow",
    ),
    BinarySensorEntityDescription(
        key="socStatus",
        translation_key="soc_calibration",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZendureConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Zendure binary sensors based on a config entry."""
    coordinator = entry.runtime_data
    reported = coordinator.data.properties
    async_add_entities(
        ZendureBinarySensorEntity(coordinator, description)
        for description in DEVICE_BINARY_SENSORS
        if description.key in reported
    )


class ZendureBinarySensorEntity(ZendureEntity, BinarySensorEntity):
    """A binary sensor of the Zendure device."""

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the device reports this flag as active."""
        value = self.raw_value
        if value is None:
            return None
        return bool(value)
