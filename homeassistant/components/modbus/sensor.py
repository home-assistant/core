"""Support for Modbus Register sensors."""

from typing import Any, override

from homeassistant.components.sensor import (
    CONF_STATE_CLASS,
    RestoreSensor,
    SensorEntity,
)
from homeassistant.const import (
    CONF_DEVICE,
    CONF_DEVICE_CLASS,
    CONF_NAME,
    CONF_OFFSET,
    CONF_SENSORS,
    CONF_UNIQUE_ID,
    CONF_UNIT_OF_MEASUREMENT,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    AddEntitiesCallback,
)
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from . import ModbusConfigEntry, async_get_platform_configs, get_hub
from .const import (
    CONF_SCALE,
    CONF_SLAVE_COUNT,
    CONF_VIRTUAL_COUNT,
    DEFAULT_OFFSET,
    DEFAULT_SCALE,
    LOGGER,
)
from .entity import ModbusStructEntity
from .modbus import ModbusHub

PARALLEL_UPDATES = 1


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the Modbus sensors."""

    if discovery_info is None:
        return

    sensors: list[ModbusRegisterSensor | SlaveSensor] = []
    hub = get_hub(hass, discovery_info[CONF_NAME])
    for entry in discovery_info[CONF_SENSORS]:
        slave_count = entry.get(CONF_SLAVE_COUNT, None) or entry.get(
            CONF_VIRTUAL_COUNT, 0
        )
        sensor = ModbusRegisterSensor(hass, hub, entry, slave_count)
        if slave_count > 0:
            sensors.extend(await sensor.async_setup_slaves(hass, slave_count, entry))
        sensors.append(sensor)
    async_add_entities(sensors)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ModbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Modbus sensors from a config entry."""
    for subentry_id, config in async_get_platform_configs(
        entry, Platform.SENSOR, CONF_SENSORS
    ):
        sensors: list[ModbusRegisterSensor | SlaveSensor] = []
        slave_count = config.get(CONF_SLAVE_COUNT) or config.get(CONF_VIRTUAL_COUNT, 0)
        sensor = ModbusRegisterSensor(hass, entry.runtime_data, config, slave_count)
        if slave_count > 0:
            sensors.extend(await sensor.async_setup_slaves(hass, slave_count, config))
        sensors.append(sensor)
        async_add_entities(sensors, config_subentry_id=subentry_id)


class ModbusRegisterSensor(ModbusStructEntity, RestoreSensor, SensorEntity):
    """Modbus register sensor."""

    def __init__(
        self,
        hass: HomeAssistant,
        hub: ModbusHub,
        entry: dict[str, Any],
        slave_count: int,
    ) -> None:
        """Initialize the modbus register sensor."""
        super().__init__(hass, hub, entry)
        if slave_count:
            self._count = self._count * (slave_count + 1)
        self._coordinator: DataUpdateCoordinator[list[float | None] | None] | None = (
            None
        )
        self._scale = entry.get(CONF_SCALE, DEFAULT_SCALE)
        self._offset = entry.get(CONF_OFFSET, DEFAULT_OFFSET)
        self._attr_native_unit_of_measurement = entry.get(CONF_UNIT_OF_MEASUREMENT)
        self._attr_state_class = entry.get(CONF_STATE_CLASS)
        self._attr_device_class = entry.get(CONF_DEVICE_CLASS)
        if self._precision > 0 or self._scale != int(self._scale):
            self._value_is_int = False
        if self._precision > 0 and self._data_type not in ["string", "custom"]:
            self._attr_suggested_display_precision = self._precision

    async def async_setup_slaves(
        self, hass: HomeAssistant, slave_count: int, entry: dict[str, Any]
    ) -> list[SlaveSensor]:
        """Add slaves as needed (1 read for multiple sensors)."""

        # Add a dataCoordinator for each sensor that have slaves
        # this ensures that idx = bit position of value in result
        # polling is done with the base class
        name = self._attr_name or "modbus_sensor"
        self._coordinator = DataUpdateCoordinator(
            hass,
            LOGGER,
            config_entry=None,
            name=name,
        )

        return [
            SlaveSensor(self._coordinator, idx, entry) for idx in range(slave_count)
        ]

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await self.async_base_added_to_hass()
        state = await self.async_get_last_sensor_data()
        if state:
            self._attr_native_value = state.native_value

    @override
    async def _async_update(self) -> None:
        """Update the state of the sensor."""
        raw_result = await self._hub.async_pb_call(
            self._device_address, self._address, self._count, self._input_type
        )
        if raw_result is None:
            self._attr_available = False
            self._attr_native_value = None
            if self._coordinator:
                self._coordinator.async_set_updated_data(None)
            self.async_write_ha_state()
            return
        self._attr_available = True
        result = self.unpack_structure_result(
            raw_result.registers, self._scale, self._offset
        )
        if self._coordinator:
            result_array: list[float | None] = []
            if result:
                for i in result.split(","):
                    if i != "None":
                        result_array.append(
                            float(i) if not self._value_is_int else int(i)
                        )
                    else:
                        result_array.append(None)

                self._attr_native_value = result_array[0]
                self._coordinator.async_set_updated_data(result_array)
            else:
                self._attr_native_value = None
                result_array = (self._slave_count + 1) * [None]
                self._coordinator.async_set_updated_data(result_array)
        else:
            self._attr_native_value = result
        self.async_write_ha_state()


class SlaveSensor(
    CoordinatorEntity[DataUpdateCoordinator[list[float | None] | None]],
    RestoreSensor,
    SensorEntity,
):
    """Modbus slave register sensor."""

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[list[float | None] | None],
        idx: int,
        entry: dict[str, Any],
    ) -> None:
        """Initialize the Modbus register sensor."""
        idx += 1
        self._idx = idx
        self._attr_name = f"{entry[CONF_NAME]} {idx}"
        self._attr_unique_id = entry.get(CONF_UNIQUE_ID)
        if self._attr_unique_id:
            self._attr_unique_id = f"{self._attr_unique_id}_{idx}"
        self._attr_native_unit_of_measurement = entry.get(CONF_UNIT_OF_MEASUREMENT)
        self._attr_state_class = entry.get(CONF_STATE_CLASS)
        self._attr_device_class = entry.get(CONF_DEVICE_CLASS)
        self._attr_device_info = entry.get(CONF_DEVICE)
        self._attr_available = False
        super().__init__(coordinator)

    @property
    @override
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._attr_available

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        if state := await self.async_get_last_state():
            self._attr_native_value = state.state
        await super().async_added_to_hass()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        result = self.coordinator.data
        if not result or self._idx >= len(result):
            self._attr_native_value = None
            self._attr_available = False
        else:
            self._attr_native_value = result[self._idx]
            self._attr_available = True
        super()._handle_coordinator_update()
