"""Component providing support for OpenEMS sensors."""

from datetime import time
from typing import TYPE_CHECKING, override

from openems_client.model import ChannelKind, Quantity
from openems_client.openems import OpenEMSComponent, OpenEMSDataHandler

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import OpenEMSChannelEntity, channel_description_fields
from .helpers import OpenEMSConfigEntry, component_device

PARALLEL_UPDATES = 0

DEVICE_CLASSES: dict[Quantity, SensorDeviceClass] = {
    Quantity.APPARENT_POWER: SensorDeviceClass.APPARENT_POWER,
    Quantity.CURRENT: SensorDeviceClass.CURRENT,
    Quantity.DURATION: SensorDeviceClass.DURATION,
    Quantity.ENERGY: SensorDeviceClass.ENERGY,
    Quantity.ENERGY_STORAGE: SensorDeviceClass.ENERGY_STORAGE,
    Quantity.FREQUENCY: SensorDeviceClass.FREQUENCY,
    Quantity.POWER: SensorDeviceClass.POWER,
    Quantity.PRESSURE: SensorDeviceClass.PRESSURE,
    Quantity.REACTIVE_POWER: SensorDeviceClass.REACTIVE_POWER,
    Quantity.STATE_OF_CHARGE: SensorDeviceClass.BATTERY,
    Quantity.TEMPERATURE: SensorDeviceClass.TEMPERATURE,
    Quantity.VOLTAGE: SensorDeviceClass.VOLTAGE,
}


def _state_class(channel: OpenEMSDataHandler) -> SensorStateClass | None:
    if channel.cumulative:
        return SensorStateClass.TOTAL_INCREASING
    if channel.measurement:
        return SensorStateClass.MEASUREMENT
    # codes, IDs, settings and energy values which are no counter have no statistics
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OpenEMSConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up OpenEMS sensor entities."""

    def _create_sensor_entities(
        component: OpenEMSComponent,
    ) -> list[OpenEMSSensorEntity]:
        """Create sensor entities from channel list."""
        device = component_device(entry.runtime_data.edge_device_id, component)

        entities: list[OpenEMSSensorEntity] = [
            OpenEMSSensorEntity(
                channel,
                SensorEntityDescription(
                    **channel_description_fields(channel),
                    device_class=SensorDeviceClass.ENUM,
                    options=channel.option_keys,
                ),
                device,
            )
            for channel in component.channels_of(ChannelKind.ENUM_SENSOR)
        ]
        entities.extend(
            OpenEMSSensorEntity(
                channel,
                SensorEntityDescription(
                    **channel_description_fields(channel),
                    device_class=DEVICE_CLASSES.get(channel.quantity)
                    if channel.quantity
                    else None,
                    state_class=_state_class(channel),
                    native_unit_of_measurement=channel.unit,
                ),
                device,
            )
            for channel in component.channels_of(ChannelKind.SENSOR)
        )
        entities.extend(
            OpenEMSSensorEntity(
                channel,
                SensorEntityDescription(
                    **channel_description_fields(channel),
                    # text channels describe the devices, eg versions and serial numbers
                    entity_category=EntityCategory.DIAGNOSTIC,
                ),
                device,
            )
            for channel in component.channels_of(ChannelKind.TEXT_SENSOR)
        )
        return entities

    async_add_entities(
        entity
        for component in entry.runtime_data.enabled_components
        for entity in _create_sensor_entities(component)
    )


class OpenEMSSensorEntity(OpenEMSChannelEntity[OpenEMSDataHandler], SensorEntity):
    """Representation of a sensor."""

    @property
    @override
    def native_value(self) -> str | float | int | None:
        """Return the value of the sensor."""
        val = self._channel.value
        if TYPE_CHECKING:
            # time values only come from time properties, not from sensor channels
            assert not isinstance(val, time)
        return val
