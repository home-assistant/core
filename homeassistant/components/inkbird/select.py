"""Support for INKBIRD device settings."""

from typing import cast, override

from inkbird_ble import IAM_T1_SAMPLING_INTERVALS, SensorUpdate

from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothDataProcessor,
    PassiveBluetoothDataUpdate,
    PassiveBluetoothEntityKey,
    PassiveBluetoothProcessorEntity,
)
from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.sensor import sensor_device_info_to_hass_device_info

from .coordinator import INKBIRDActiveBluetoothProcessorCoordinator, INKBIRDConfigEntry

SAMPLING_INTERVAL = SelectEntityDescription(
    key="sampling_interval",
    translation_key="sampling_interval",
    entity_category=EntityCategory.CONFIG,
    options=[str(minutes) for minutes in IAM_T1_SAMPLING_INTERVALS.values()],
)


def sensor_update_to_bluetooth_data_update(
    sensor_update: SensorUpdate,
) -> PassiveBluetoothDataUpdate:
    """Pick the sampling interval out of a sensor update."""
    keys = {
        PassiveBluetoothEntityKey(device_key.key, device_key.device_id): value
        for device_key, value in sensor_update.entity_values.items()
        if device_key.key == SAMPLING_INTERVAL.key
    }
    return PassiveBluetoothDataUpdate(
        devices={
            device_id: sensor_device_info_to_hass_device_info(device_info)
            for device_id, device_info in sensor_update.devices.items()
        },
        entity_descriptions=dict.fromkeys(keys, SAMPLING_INTERVAL),
        entity_data={key: value.native_value for key, value in keys.items()},
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: INKBIRDConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the INKBIRD BLE selects."""
    processor = PassiveBluetoothDataProcessor(sensor_update_to_bluetooth_data_update)
    entry.async_on_unload(
        processor.async_add_entities_listener(
            INKBIRDSamplingIntervalSelect, async_add_entities
        )
    )
    entry.async_on_unload(
        entry.runtime_data.async_register_processor(processor, SelectEntityDescription)
    )


class INKBIRDSamplingIntervalSelect(
    PassiveBluetoothProcessorEntity[
        PassiveBluetoothDataProcessor[int | None, SensorUpdate]
    ],
    SelectEntity,
):
    """How often the device measures, in minutes."""

    @property
    @override
    def current_option(self) -> str | None:
        """Return the interval the device last reported."""
        minutes = self.processor.entity_data.get(self.entity_key)
        return None if minutes is None else str(minutes)

    @override
    async def async_select_option(self, option: str) -> None:
        """Set the device's sampling interval."""
        coordinator = cast(
            INKBIRDActiveBluetoothProcessorCoordinator, self.processor.coordinator
        )
        await coordinator.async_set_sampling_interval(int(option))
