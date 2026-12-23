"""Support for INKBIRD device calibration."""

from typing import cast, override

from inkbird_ble import IAM_T1_MAX_CO2_CALIBRATION, SensorUpdate

from homeassistant.components.bluetooth.passive_update_processor import (
    PassiveBluetoothDataProcessor,
    PassiveBluetoothDataUpdate,
    PassiveBluetoothEntityKey,
    PassiveBluetoothProcessorEntity,
)
from homeassistant.components.number import NumberEntity, NumberEntityDescription
from homeassistant.const import EntityCategory, UnitOfRatio
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.sensor import sensor_device_info_to_hass_device_info

from .coordinator import INKBIRDActiveBluetoothProcessorCoordinator, INKBIRDConfigEntry

CO2_CALIBRATION = NumberEntityDescription(
    key="co2_calibration",
    translation_key="co2_calibration",
    entity_category=EntityCategory.CONFIG,
    native_max_value=IAM_T1_MAX_CO2_CALIBRATION,
    native_min_value=-IAM_T1_MAX_CO2_CALIBRATION,
    native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
)


def sensor_update_to_bluetooth_data_update(
    sensor_update: SensorUpdate,
) -> PassiveBluetoothDataUpdate:
    """Pick the CO2 calibration out of a sensor update."""
    keys = {
        PassiveBluetoothEntityKey(device_key.key, device_key.device_id): value
        for device_key, value in sensor_update.entity_values.items()
        if device_key.key == CO2_CALIBRATION.key
    }
    return PassiveBluetoothDataUpdate(
        devices={
            device_id: sensor_device_info_to_hass_device_info(device_info)
            for device_id, device_info in sensor_update.devices.items()
        },
        entity_descriptions=dict.fromkeys(keys, CO2_CALIBRATION),
        entity_data={key: value.native_value for key, value in keys.items()},
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: INKBIRDConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the INKBIRD BLE numbers."""
    processor = PassiveBluetoothDataProcessor(sensor_update_to_bluetooth_data_update)
    entry.async_on_unload(
        processor.async_add_entities_listener(
            INKBIRDCO2CalibrationNumber, async_add_entities
        )
    )
    entry.async_on_unload(
        entry.runtime_data.async_register_processor(processor, NumberEntityDescription)
    )


class INKBIRDCO2CalibrationNumber(
    PassiveBluetoothProcessorEntity[
        PassiveBluetoothDataProcessor[int | None, SensorUpdate]
    ],
    NumberEntity,
):
    """The offset the device adds to its CO2 readings, in ppm."""

    @property
    @override
    def native_value(self) -> int | None:
        """Return the offset the device last reported."""
        return self.processor.entity_data.get(self.entity_key)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set the device's CO2 offset."""
        coordinator = cast(
            INKBIRDActiveBluetoothProcessorCoordinator, self.processor.coordinator
        )
        await coordinator.async_set_co2_calibration(int(value))
