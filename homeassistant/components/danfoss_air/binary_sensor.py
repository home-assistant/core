"""Support for Danfoss Air HRV binary sensors."""

from dataclasses import dataclass

from pydanfossair.commands import ReadCommand

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import DOMAIN, DanfossAir


@dataclass(frozen=True, kw_only=True)
class DanfossAirBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describe a Danfoss Air binary sensor."""

    command: ReadCommand


BINARY_SENSORS = (
    DanfossAirBinarySensorEntityDescription(
        key="bypass_active",
        name="Danfoss Air Bypass Active",
        command=ReadCommand.bypass,
        device_class=BinarySensorDeviceClass.OPENING,
    ),
    DanfossAirBinarySensorEntityDescription(
        key="away_mode_active",
        name="Danfoss Air Away Mode Active",
        command=ReadCommand.away_mode,
    ),
)


def setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the available Danfoss Air sensors etc."""
    data = hass.data[DOMAIN]

    add_entities(
        (DanfossAirBinarySensor(data, description) for description in BINARY_SENSORS),
        True,
    )


class DanfossAirBinarySensor(BinarySensorEntity):
    """Representation of a Danfoss Air binary sensor."""

    entity_description: DanfossAirBinarySensorEntityDescription

    def __init__(
        self, data: DanfossAir, description: DanfossAirBinarySensorEntityDescription
    ) -> None:
        """Initialize the Danfoss Air binary sensor."""
        self._data = data
        self.entity_description = description

    def update(self) -> None:
        """Fetch new state data for the sensor."""
        self._data.update()
        self._attr_available = self._data.available

        self._attr_is_on = self._data.get_value(self.entity_description.command)
