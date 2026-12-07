"""Sensor for Shelly."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, cast, override

from aioshelly.block_device import Block
from aioshelly.const import RPC_GENERATIONS

from homeassistant.components.sensor import (
    DOMAIN as SENSOR_DOMAIN,
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorExtraStoredData,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    LIGHT_LUX,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfInformation,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
    UnitOfVolumetricFlux,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.entity_registry import RegistryEntry
from homeassistant.helpers.typing import StateType
from homeassistant.util.dt import utcnow

from .const import CONF_SLEEP_PERIOD, DRIVER_MISSING_ERROR, ROLE_GENERIC
from .coordinator import ShellyBlockCoordinator, ShellyConfigEntry, ShellyRpcCoordinator
from .entity import (
    BlockEntityDescription,
    RestEntityDescription,
    RpcEntityDescription,
    ShellyBlockAttributeEntity,
    ShellyRestAttributeEntity,
    ShellyRpcAttributeEntity,
    ShellySleepingBlockAttributeEntity,
    ShellySleepingRpcAttributeEntity,
    async_setup_entry_block,
    async_setup_entry_rest,
    async_setup_entry_rpc,
    get_entity_blu_trv_device_info,
    get_entity_rpc_device_info,
)
from .utils import (
    async_remove_orphaned_entities,
    get_device_entry_gen,
    get_shelly_air_lamp_life,
    get_virtual_component_unit,
    is_rpc_wifi_stations_disabled,
    is_view_for_platform,
    normalize_command_source,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class BlockSensorDescription(BlockEntityDescription, SensorEntityDescription):
    """Class to describe a BLOCK sensor."""


@dataclass(frozen=True, kw_only=True)
class RpcSensorDescription(RpcEntityDescription, SensorEntityDescription):
    """Class to describe a RPC sensor."""

    emeter_phase: str | None = None


@dataclass(frozen=True, kw_only=True)
class RestSensorDescription(RestEntityDescription, SensorEntityDescription):
    """Class to describe a REST sensor."""


class RpcSensor(ShellyRpcAttributeEntity, SensorEntity):
    """Represent a RPC sensor."""

    entity_description: RpcSensorDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSensorDescription,
    ) -> None:
        """Initialize select."""
        super().__init__(coordinator, key, attribute, description)

        if self.option_map:
            if description.role == ROLE_GENERIC:
                self._attr_options = list(self.option_map.values())
            else:
                self._attr_options = list(self.option_map)

        if not description.role:
            self.configure_translation_attributes()

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        attribute_value = self.attribute_value

        if not self.option_map:
            return attribute_value

        if not isinstance(attribute_value, str):
            return None

        if self.entity_description.role == ROLE_GENERIC:
            return self.option_map[attribute_value]

        return attribute_value


class RpcEnergyConsumedSensor(RpcSensor):
    """Represent a RPC energy consumed sensor."""

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        total_energy = self.status["aenergy"]["total"]

        if not isinstance(total_energy, float):
            return None

        if not isinstance(self.attribute_value, float):
            return None

        return total_energy - self.attribute_value


class RpcPresenceSensor(RpcSensor):
    """Represent a RPC presence sensor."""

    @property
    @override
    def available(self) -> bool:
        """Available."""
        available = super().available

        return available and self.coordinator.device.config[self.key]["enable"]


class RpcEmeterPhaseSensor(RpcSensor):
    """Represent a RPC energy meter phase sensor."""

    entity_description: RpcSensorDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSensorDescription,
    ) -> None:
        """Initialize select."""
        super().__init__(coordinator, key, attribute, description)

        self._attr_device_info = get_entity_rpc_device_info(
            coordinator, key, emeter_phase=description.emeter_phase
        )


class RpcBluTrvSensor(RpcSensor):
    """Represent a RPC BluTrv sensor."""

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSensorDescription,
    ) -> None:
        """Initialize."""

        super().__init__(coordinator, key, attribute, description)
        self._attr_device_info = get_entity_blu_trv_device_info(coordinator, key)


class RpcSleepingSensor(ShellySleepingRpcAttributeEntity, RestoreSensor):
    """Represent a RPC sleeping sensor."""

    entity_description: RpcSensorDescription

    def __init__(
        self,
        coordinator: ShellyRpcCoordinator,
        key: str,
        attribute: str,
        description: RpcSensorDescription,
        entry: RegistryEntry | None = None,
    ) -> None:
        """Initialize the sleeping sensor."""
        super().__init__(coordinator, key, attribute, description, entry)
        self.restored_data: SensorExtraStoredData | None = None

        if coordinator.device.initialized:
            self.configure_translation_attributes()

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self.restored_data = await self.async_get_last_sensor_data()

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return value of sensor."""
        if self.coordinator.device.initialized:
            return self.attribute_value

        if self.restored_data is None:
            return None

        return cast(StateType, self.restored_data.native_value)

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of the sensor, if any."""
        return self.entity_description.native_unit_of_measurement


class RpcLastSeenSensor(RpcSleepingSensor):
    """Represent a RPC last seen sensor for sleeping devices."""

    @property
    @override
    def available(self) -> bool:
        """The last contact time stays valid after the device stops reporting."""
        return True

    @property
    @override
    def native_value(self) -> datetime | None:
        """Return value of sensor."""
        if (last_seen := self.coordinator.last_seen) is not None:
            return last_seen

        if self.restored_data is None:
            return None

        return cast(datetime | None, self.restored_data.native_value)


BLOCK_SENSORS: dict[tuple[str, str], BlockSensorDescription] = {
    ("device", "battery"): BlockSensorDescription(
        key="device|battery",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda settings, _: settings.get("external_power") == 1,
        available=lambda block: cast(int, block.battery) != -1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("device", "deviceTemp"): BlockSensorDescription(
        key="device|deviceTemp",
        translation_key="device_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("emeter", "current"): BlockSensorDescription(
        key="emeter|current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("device", "neutralCurrent"): BlockSensorDescription(
        key="device|neutralCurrent",
        translation_key="neutral_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ("light", "power"): BlockSensorDescription(
        key="light|power",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ("device", "power"): BlockSensorDescription(
        key="device|power",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("emeter", "power"): BlockSensorDescription(
        key="emeter|power",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("device", "voltage"): BlockSensorDescription(
        key="device|voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ("emeter", "voltage"): BlockSensorDescription(
        key="emeter|voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("emeter", "powerFactor"): BlockSensorDescription(
        key="emeter|powerFactor",
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("relay", "power"): BlockSensorDescription(
        key="relay|power",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("roller", "rollerPower"): BlockSensorDescription(
        key="roller|rollerPower",
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("device", "energy"): BlockSensorDescription(
        key="device|energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda value: value / 60,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    ("emeter", "energy"): BlockSensorDescription(
        key="emeter|energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        available=lambda block: cast(int, block.energy) != -1,
    ),
    ("emeter", "energyReturned"): BlockSensorDescription(
        key="emeter|energyReturned",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        available=lambda block: cast(int, block.energyReturned) != -1,
    ),
    ("light", "energy"): BlockSensorDescription(
        key="light|energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda value: value / 60,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
    ("relay", "energy"): BlockSensorDescription(
        key="relay|energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda value: value / 60,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    ("roller", "rollerEnergy"): BlockSensorDescription(
        key="roller|rollerEnergy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda value: value / 60,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    ("sensor", "concentration"): BlockSensorDescription(
        key="sensor|concentration",
        translation_key="gas_concentration",
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("sensor", "temp"): BlockSensorDescription(
        key="sensor|temp",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("sensor", "extTemp"): BlockSensorDescription(
        key="sensor|extTemp",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        available=lambda block: (
            cast(int, block.extTemp) != 999 and not getattr(block, "sensorError", False)
        ),
    ),
    ("sensor", "humidity"): BlockSensorDescription(
        key="sensor|humidity",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        available=lambda block: (
            cast(int, block.humidity) != 999
            and not getattr(block, "sensorError", False)
        ),
    ),
    ("sensor", "luminosity"): BlockSensorDescription(
        key="sensor|luminosity",
        native_unit_of_measurement=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
        available=lambda block: cast(int, block.luminosity) != -1,
    ),
    ("sensor", "tilt"): BlockSensorDescription(
        key="sensor|tilt",
        translation_key="tilt",
        native_unit_of_measurement=DEGREE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("relay", "totalWorkTime"): BlockSensorDescription(
        key="relay|totalWorkTime",
        translation_key="lamp_life",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        value=get_shelly_air_lamp_life,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("adc", "adc"): BlockSensorDescription(
        key="adc|adc",
        translation_key="adc",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ("sensor", "sensorOp"): BlockSensorDescription(
        key="sensor|sensorOp",
        translation_key="operation",
        device_class=SensorDeviceClass.ENUM,
        options=["warmup", "normal", "fault"],
        value=lambda value: None if value == "unknown" else value,
    ),
    ("valve", "valve"): BlockSensorDescription(
        key="valve|valve",
        translation_key="valve_status",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "checking",
            "closed",
            "closing",
            "failure",
            "opened",
            "opening",
        ],
        value=lambda value: None if value == "unknown" else value,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, block: block.valve == "not_connected",
    ),
    ("sensor", "gas"): BlockSensorDescription(
        key="sensor|gas",
        translation_key="gas_detected",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "none",
            "mild",
            "heavy",
            "test",
        ],
        value=lambda value: None if value == "unknown" else value,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ("sensor", "selfTest"): BlockSensorDescription(
        key="sensor|selfTest",
        translation_key="self_test",
        device_class=SensorDeviceClass.ENUM,
        options=["not_completed", "completed", "running", "pending"],
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
}

REST_SENSORS: Final = (
    RestSensorDescription(
        key="rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        value=lambda status, _: status["wifi_sta"]["rssi"],
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    RestSensorDescription(
        key="uptime",
        value=lambda status, _: utcnow() - timedelta(seconds=status["uptime"]),
        device_class=SensorDeviceClass.UPTIME,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


RPC_SENSORS: Final = (
    RpcSensorDescription(
        key="power",
        components=("switch", "cover", "light", "pm1", "cct", "rgb", "rgbw", "rgbcct"),
        legacy_ids={
            "light": "power_light",
            "pm1": "power_pm1",
            "cct": "power_cct",
            "rgb": "power_rgb",
            "rgbw": "power_rgbw",
            "rgbcct": "power_rgbcct",
        },
        sub_key="apower",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="power_em1",
        components=("em1",),
        sub_key="act_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="a_act_power",
        components=("em",),
        sub_key="a_act_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_act_power",
        components=("em",),
        sub_key="b_act_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_act_power",
        components=("em",),
        sub_key="c_act_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="total_act_power",
        components=("em",),
        sub_key="total_act_power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="a_aprt_power",
        components=("em",),
        sub_key="a_aprt_power",
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_aprt_power",
        components=("em",),
        sub_key="b_aprt_power",
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_aprt_power",
        components=("em",),
        sub_key="c_aprt_power",
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="aprt_power_em1",
        components=("em1",),
        sub_key="aprt_power",
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="total_aprt_power",
        components=("em",),
        sub_key="total_aprt_power",
        native_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
        device_class=SensorDeviceClass.APPARENT_POWER,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="switch_pf",
        components=("switch", "cover", "em1"),
        legacy_ids={
            "em1": "pf_em1",
        },
        sub_key="pf",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="a_pf",
        components=("em",),
        sub_key="a_pf",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_pf",
        components=("em",),
        sub_key="b_pf",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_pf",
        components=("em",),
        sub_key="c_pf",
        device_class=SensorDeviceClass.POWER_FACTOR,
        state_class=SensorStateClass.MEASUREMENT,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="voltage",
        components=("switch", "cover", "em1", "light", "pm1", "cct", "rgb", "rgbw"),
        legacy_ids={
            "em1": "voltage_em1",
            "light": "voltage_light",
            "pm1": "voltage_pm1",
            "cct": "voltage_cct",
            "rgb": "voltage_rgb",
            "rgbw": "voltage_rgbw",
        },
        sub_key="voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        value=lambda status, _: None if status is None else float(status),
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="a_voltage",
        components=("em",),
        sub_key="a_voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_voltage",
        components=("em",),
        sub_key="b_voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_voltage",
        components=("em",),
        sub_key="c_voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="current",
        components=("switch", "cover", "em1", "light", "pm1", "cct", "rgb", "rgbw"),
        legacy_ids={
            "em1": "current_em1",
            "light": "current_light",
            "pm1": "current_pm1",
            "cct": "current_cct",
            "rgb": "current_rgb",
            "rgbw": "current_rgbw",
        },
        sub_key="current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value=lambda status, _: None if status is None else float(status),
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="a_current",
        components=("em",),
        sub_key="a_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_current",
        components=("em",),
        sub_key="b_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_current",
        components=("em",),
        sub_key="c_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="n_current",
        components=("em",),
        sub_key="n_current",
        translation_key="neutral_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda _, status, key: status[key].get("n_current") is None,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="total_current",
        components=("em",),
        sub_key="total_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="energy",
        components=(
            "switch",
            "cover",
            "fan",
            "light",
            "pm1",
            "cct",
            "rgb",
            "rgbw",
            "rgbcct",
        ),
        legacy_ids={
            "light": "energy_light",
            "pm1": "energy_pm1",
            "cct": "energy_cct",
            "rgb": "energy_rgb",
            "rgbw": "energy_rgbw",
            "rgbcct": "energy_rgbcct",
        },
        sub_key="aenergy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: status["total"],
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    RpcSensorDescription(
        key="ret_energy",
        components=("switch",),
        sub_key="ret_aenergy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: status["total"],
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        removal_condition=lambda _, status, key: status[key].get("ret_aenergy") is None,
    ),
    RpcSensorDescription(
        key="consumed_energy_switch",
        components=("switch",),
        sub_key="ret_aenergy",
        translation_key="energy_consumed",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: status["total"],
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        entity_class=RpcEnergyConsumedSensor,
        removal_condition=lambda _, status, key: status[key].get("ret_aenergy") is None,
    ),
    RpcSensorDescription(
        key="switch_on_time",
        components=("switch",),
        sub_key="counts",
        translation_key="total_runtime",
        # API docs state minutes, but the firmware reports seconds
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value=lambda status, _: status["on_time"],
        suggested_display_precision=1,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, status, key: "on_time" not in status[key]["counts"],
    ),
    RpcSensorDescription(
        key="switch_on_count",
        components=("switch",),
        sub_key="counts",
        translation_key="switching_cycles",
        value=lambda status, _: status["switch_on"],
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, status, key: (
            "switch_on" not in status[key]["counts"]
        ),
    ),
    RpcSensorDescription(
        key="switch_on_above_thr",
        components=("switch",),
        sub_key="counts",
        translation_key="runtime_above_power_threshold",
        # API docs state minutes, but the firmware reports seconds
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.HOURS,
        value=lambda status, _: status["on_above_thr"],
        suggested_display_precision=1,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, status, key: (
            "on_above_thr" not in status[key]["counts"]
        ),
    ),
    RpcSensorDescription(
        key="ret_energy_pm1",
        components=("pm1",),
        sub_key="ret_aenergy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: status["total"],
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    RpcSensorDescription(
        key="consumed_energy_pm1",
        components=("pm1",),
        sub_key="ret_aenergy",
        translation_key="energy_consumed",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: status["total"],
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        entity_class=RpcEnergyConsumedSensor,
    ),
    RpcSensorDescription(
        key="total_act",
        components=("emdata",),
        sub_key="total_act",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    RpcSensorDescription(
        key="total_act_energy",
        components=("em1data",),
        sub_key="total_act_energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="a_total_act_energy",
        components=("emdata",),
        sub_key="a_total_act_energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_total_act_energy",
        components=("emdata",),
        sub_key="b_total_act_energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_total_act_energy",
        components=("emdata",),
        sub_key="c_total_act_energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="total_act_ret",
        components=("emdata",),
        sub_key="total_act_ret",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    RpcSensorDescription(
        key="total_act_ret_energy",
        components=("em1data",),
        sub_key="total_act_ret_energy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="a_total_act_ret_energy",
        components=("emdata",),
        sub_key="a_total_act_ret_energy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_total_act_ret_energy",
        components=("emdata",),
        sub_key="b_total_act_ret_energy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_total_act_ret_energy",
        components=("emdata",),
        sub_key="c_total_act_ret_energy",
        translation_key="energy_returned",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="freq",
        components=("switch", "cover", "em1", "pm1"),
        legacy_ids={
            "em1": "freq_em1",
            "pm1": "freq_pm1",
        },
        sub_key="freq",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    RpcSensorDescription(
        key="a_freq",
        components=("em",),
        sub_key="a_freq",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="A",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="b_freq",
        components=("em",),
        sub_key="b_freq",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="B",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="c_freq",
        components=("em",),
        sub_key="c_freq",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        emeter_phase="C",
        entity_class=RpcEmeterPhaseSensor,
    ),
    RpcSensorDescription(
        key="illuminance",
        components=("illuminance",),
        sub_key="lux",
        native_unit_of_measurement=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    RpcSensorDescription(
        key="temperature",
        components=("switch", "cover", "light", "cct", "rgb", "rgbw"),
        legacy_ids={
            "light": "temperature_light",
            "cct": "temperature_cct",
            "rgb": "temperature_rgb",
            "rgbw": "temperature_rgbw",
        },
        sub_key="temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value=lambda status, _: status["tC"],
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        use_polling_coordinator=True,
    ),
    RpcSensorDescription(
        key="temperature_tc",
        components=("temperature",),
        sub_key="tC",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda _, status, key: (
            DRIVER_MISSING_ERROR in (status[key].get("errors") or [])
        ),
    ),
    RpcSensorDescription(
        key="rssi",
        components=("wifi",),
        sub_key="rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        removal_condition=is_rpc_wifi_stations_disabled,
        entity_category=EntityCategory.DIAGNOSTIC,
        use_polling_coordinator=True,
    ),
    RpcSensorDescription(
        key="bssid",
        components=("wifi",),
        sub_key="bssid",
        translation_key="wifi_bssid",
        # The device omits bssid while Wi-Fi is disconnected, and a device
        # on Ethernet keeps updating in that state
        value=lambda status, _: status,
        entity_registry_enabled_default=False,
        removal_condition=is_rpc_wifi_stations_disabled,
        entity_category=EntityCategory.DIAGNOSTIC,
        use_polling_coordinator=True,
    ),
    RpcSensorDescription(
        key="uptime",
        components=("sys",),
        sub_key="uptime",
        device_class=SensorDeviceClass.UPTIME,
        value=lambda status, _: utcnow() - timedelta(seconds=status),
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        use_polling_coordinator=True,
    ),
    RpcSensorDescription(
        key="last_seen",
        components=("sys",),
        sub_key="wakeup_period",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_class=RpcLastSeenSensor,
    ),
    RpcSensorDescription(
        key="humidity_rh",
        components=("humidity",),
        sub_key="rh",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda _, status, key: (
            DRIVER_MISSING_ERROR in (status[key].get("errors") or [])
        ),
    ),
    RpcSensorDescription(
        key="battery",
        components=("devicepower",),
        sub_key="battery",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        value=lambda status, _: status["percent"],
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, status, key: status[key]["battery"] is None,
    ),
    RpcSensorDescription(
        key="voltmeter",
        components=("voltmeter",),
        sub_key="voltage",
        translation_key="voltmeter",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        value=lambda status, _: float(status),
        suggested_display_precision=2,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        available=lambda status: status is not None,
    ),
    RpcSensorDescription(
        key="voltmeter_value",
        components=("voltmeter",),
        sub_key="xvoltage",
        translation_key="voltmeter_value",
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda _, status, key: status[key].get("xvoltage") is None,
        unit=lambda config: config["xvoltage"]["unit"] or None,
    ),
    RpcSensorDescription(
        key="analoginput",
        components=("input",),
        sub_key="percent",
        translation_key="analog",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda config, _, key: (
            config[key]["type"] != "analog" or config[key]["enable"] is False
        ),
    ),
    RpcSensorDescription(
        key="analoginput_xpercent",
        components=("input",),
        sub_key="xpercent",
        translation_key="analog_value",
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda config, status, key: (
            config[key]["type"] != "analog"
            or config[key]["enable"] is False
            or status[key].get("xpercent") is None
        ),
        unit=lambda config: config["xpercent"]["unit"] or None,
    ),
    RpcSensorDescription(
        key="pulse_counter",
        components=("input",),
        sub_key="counts",
        translation_key="pulse_counter",
        native_unit_of_measurement="pulse",
        state_class=SensorStateClass.TOTAL,
        value=lambda status, _: status["total"],
        removal_condition=lambda config, _, key: (
            config[key]["type"] != "count" or config[key]["enable"] is False
        ),
    ),
    RpcSensorDescription(
        key="counter_value",
        components=("input",),
        sub_key="counts",
        translation_key="pulse_counter_value",
        value=lambda status, _: status["xtotal"],
        removal_condition=lambda config, status, key: (
            config[key]["type"] != "count"
            or config[key]["enable"] is False
            or status[key]["counts"].get("xtotal") is None
        ),
        unit=lambda config: config["xcounts"]["unit"] or None,
    ),
    RpcSensorDescription(
        key="counter_frequency",
        components=("input",),
        sub_key="freq",
        translation_key="pulse_counter_frequency",
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda config, _, key: (
            config[key]["type"] != "count" or config[key]["enable"] is False
        ),
    ),
    RpcSensorDescription(
        key="counter_frequency_value",
        components=("input",),
        sub_key="xfreq",
        translation_key="pulse_counter_frequency_value",
        state_class=SensorStateClass.MEASUREMENT,
        removal_condition=lambda config, status, key: (
            config[key]["type"] != "count"
            or config[key]["enable"] is False
            or status[key].get("xfreq") is None
        ),
        unit=lambda config: config["xfreq"]["unit"] or None,
    ),
    RpcSensorDescription(
        key="text_generic",
        components=("text",),
        sub_key="value",
        removal_condition=lambda config, _, key: (
            not is_view_for_platform(config, key, SENSOR_DOMAIN)
        ),
        role=ROLE_GENERIC,
    ),
    RpcSensorDescription(
        key="number_generic",
        components=("number",),
        sub_key="value",
        removal_condition=lambda config, _, key: (
            not is_view_for_platform(config, key, SENSOR_DOMAIN)
        ),
        unit=get_virtual_component_unit,
        role=ROLE_GENERIC,
    ),
    RpcSensorDescription(
        key="enum_generic",
        components=("enum",),
        sub_key="value",
        removal_condition=lambda config, _, key: (
            not is_view_for_platform(config, key, SENSOR_DOMAIN)
        ),
        device_class=SensorDeviceClass.ENUM,
        role=ROLE_GENERIC,
    ),
    RpcSensorDescription(
        key="valve_position",
        components=("blutrv",),
        sub_key="pos",
        translation_key="valve_position",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda config, _, key: (
            config[key].get("enable", False) is False
        ),
        entity_class=RpcBluTrvSensor,
    ),
    RpcSensorDescription(
        key="blutrv_battery",
        components=("blutrv",),
        sub_key="battery",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_class=RpcBluTrvSensor,
    ),
    RpcSensorDescription(
        key="blutrv_rssi",
        components=("blutrv",),
        sub_key="rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_class=RpcBluTrvSensor,
    ),
    RpcSensorDescription(
        key="illuminance_illumination",
        components=("illuminance",),
        sub_key="illumination",
        translation_key="illuminance_level",
        device_class=SensorDeviceClass.ENUM,
        options=["dark", "twilight", "bright"],
    ),
    RpcSensorDescription(
        key="fan_light",
        components=("fan",),
        sub_key="light",
        translation_key="illuminance_level",
        device_class=SensorDeviceClass.ENUM,
        value=lambda status, _: status["level"],
        options=["dark", "twilight", "bright"],
    ),
    RpcSensorDescription(
        key="fan_hum",
        components=("fan",),
        sub_key="hum",
        translation_key="humidity_level",
        device_class=SensorDeviceClass.ENUM,
        value=lambda status, _: status["level"],
        options=["low", "medium", "high", "very_high"],
    ),
    RpcSensorDescription(
        key="number_average_temperature",
        components=("number",),
        sub_key="value",
        translation_key="average_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        role="average_temperature",
        removal_condition=lambda config, _s, _k: (
            not config.get("service:0", {}).get("weather_api", False)
        ),
    ),
    RpcSensorDescription(
        key="number_last_precipitation",
        components=("number",),
        sub_key="value",
        translation_key="rainfall",
        native_unit_of_measurement=UnitOfVolumetricFlux.MILLIMETERS_PER_DAY,
        device_class=SensorDeviceClass.PRECIPITATION_INTENSITY,
        role="last_precipitation",
        removal_condition=lambda config, _s, _k: (
            not config.get("service:0", {}).get("weather_api", False)
        ),
    ),
    RpcSensorDescription(
        key="number_current_humidity",
        components=("number",),
        sub_key="value",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        role="current_humidity",
    ),
    RpcSensorDescription(
        key="number_current_temperature",
        components=("number",),
        sub_key="value",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        role="current_temperature",
    ),
    RpcSensorDescription(
        key="number_flow_rate",
        components=("number",),
        sub_key="value",
        translation_key="water_flow_rate",
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_MINUTE,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        role="flow_rate",
    ),
    RpcSensorDescription(
        key="number_water_pressure",
        components=("number",),
        sub_key="value",
        translation_key="water_pressure",
        native_unit_of_measurement=UnitOfPressure.KPA,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        role="water_pressure",
    ),
    RpcSensorDescription(
        key="number_water_temperature",
        components=("number",),
        sub_key="value",
        translation_key="water_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        role="water_temperature",
    ),
    RpcSensorDescription(
        key="enum_work_state",
        components=("enum",),
        sub_key="value",
        translation_key="charger_state",
        device_class=SensorDeviceClass.ENUM,
        role="work_state",
    ),
    RpcSensorDescription(
        key="number_energy_charge",
        components=("number",),
        sub_key="value",
        translation_key="session_energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        role="energy_charge",
    ),
    RpcSensorDescription(
        key="number_time_charge",
        components=("number",),
        sub_key="value",
        translation_key="session_duration",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=0,
        device_class=SensorDeviceClass.DURATION,
        role="time_charge",
    ),
    RpcSensorDescription(
        key="presence_num_objects",
        components=("presence", "presencezone"),
        legacy_ids={
            "presencezone": "presencezone_num_objects",
        },
        sub_key="num_objects",
        translation_key="detected_objects",
        state_class=SensorStateClass.MEASUREMENT,
        entity_class=RpcPresenceSensor,
    ),
    RpcSensorDescription(
        key="object_water_consumption",
        components=("object",),
        sub_key="value",
        translation_key="water_consumption",
        value=lambda status, _: float(status["counter"]["total"]),
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        suggested_display_precision=3,
        device_class=SensorDeviceClass.WATER,
        state_class=SensorStateClass.TOTAL_INCREASING,
        role="water_consumption",
    ),
    RpcSensorDescription(
        key="object_energy_consumption",
        components=("object",),
        sub_key="value",
        value=lambda status, _: float(status["counter"]["total"]),
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_total_act_energy",
        components=("object",),
        sub_key="value",
        value=lambda status, _: float(status["total_act_energy"]),
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_total_power",
        components=("object",),
        sub_key="value",
        value=lambda status, _: float(status["total_power"]),
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_a_voltage",
        components=("object",),
        sub_key="value",
        translation_key="voltage_with_phase_name",
        translation_placeholders={"phase_name": "A"},
        value=lambda status, _: float(status["phase_a"]["voltage"]),
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_b_voltage",
        components=("object",),
        sub_key="value",
        translation_key="voltage_with_phase_name",
        translation_placeholders={"phase_name": "B"},
        value=lambda status, _: float(status["phase_b"]["voltage"]),
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_c_voltage",
        components=("object",),
        sub_key="value",
        translation_key="voltage_with_phase_name",
        translation_placeholders={"phase_name": "C"},
        value=lambda status, _: float(status["phase_c"]["voltage"]),
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_a_current",
        components=("object",),
        sub_key="value",
        translation_key="current_with_phase_name",
        translation_placeholders={"phase_name": "A"},
        value=lambda status, _: float(status["phase_a"]["current"]),
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_b_current",
        components=("object",),
        sub_key="value",
        translation_key="current_with_phase_name",
        translation_placeholders={"phase_name": "B"},
        value=lambda status, _: float(status["phase_b"]["current"]),
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_c_current",
        components=("object",),
        sub_key="value",
        translation_key="current_with_phase_name",
        translation_placeholders={"phase_name": "C"},
        value=lambda status, _: float(status["phase_c"]["current"]),
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_a_power",
        components=("object",),
        sub_key="value",
        translation_key="power_with_phase_name",
        translation_placeholders={"phase_name": "A"},
        value=lambda status, _: float(status["phase_a"]["power"]),
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_b_power",
        components=("object",),
        sub_key="value",
        translation_key="power_with_phase_name",
        translation_placeholders={"phase_name": "B"},
        value=lambda status, _: float(status["phase_b"]["power"]),
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="object_phase_c_power",
        components=("object",),
        sub_key="value",
        translation_key="power_with_phase_name",
        translation_placeholders={"phase_name": "C"},
        value=lambda status, _: float(status["phase_c"]["power"]),
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        role="phase_info",
    ),
    RpcSensorDescription(
        key="cury_left_level",
        components=("cury",),
        sub_key="slots",
        translation_key="left_slot_level",
        value=lambda status, _: status["left"]["vial"]["level"],
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        available=lambda status: (
            (left := status["left"]) is not None
            and left.get("vial", {}).get("level", -1) != -1
        ),
    ),
    RpcSensorDescription(
        key="cury_left_vial",
        components=("cury",),
        sub_key="slots",
        translation_key="left_slot_vial",
        value=lambda status, _: status["left"]["vial"]["name"],
        entity_category=EntityCategory.DIAGNOSTIC,
        available=lambda status: (
            (left := status["left"]) is not None
            and left.get("vial", {}).get("level", -1) != -1
        ),
    ),
    RpcSensorDescription(
        key="cury_right_level",
        components=("cury",),
        sub_key="slots",
        translation_key="right_slot_level",
        value=lambda status, _: status["right"]["vial"]["level"],
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        available=lambda status: (
            (right := status["right"]) is not None
            and right.get("vial", {}).get("level", -1) != -1
        ),
    ),
    RpcSensorDescription(
        key="cury_right_vial",
        components=("cury",),
        sub_key="slots",
        translation_key="right_slot_vial",
        value=lambda status, _: status["right"]["vial"]["name"],
        entity_category=EntityCategory.DIAGNOSTIC,
        available=lambda status: (
            (right := status["right"]) is not None
            and right.get("vial", {}).get("level", -1) != -1
        ),
    ),
    RpcSensorDescription(
        key="storage_fs_free",
        components=("storage",),
        sub_key="fs_free",
        translation_key="storage_free_space",
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        removal_condition=lambda _, status, key: not status[key]["present"],
    ),
    RpcSensorDescription(
        key="switch_source",
        components=("switch", "cover", "light", "cct", "rgb", "rgbw", "rgbcct", "cb"),
        legacy_ids={
            "light": "light_source",
            "cct": "cct_source",
            "rgb": "rgb_source",
            "rgbw": "rgbw_source",
            "rgbcct": "rgbcct_source",
            "cb": "cb_source",
        },
        sub_key="source",
        translation_key="last_command_source",
        device_class=SensorDeviceClass.ENUM,
        value=lambda status, _: normalize_command_source(status),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensor entities."""
    if get_device_entry_gen(config_entry) in RPC_GENERATIONS:
        return _async_setup_rpc_entry(hass, config_entry, async_add_entities)

    return _async_setup_block_entry(hass, config_entry, async_add_entities)


@callback
def _async_setup_block_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for BLOCK device."""
    if config_entry.data[CONF_SLEEP_PERIOD]:
        async_setup_entry_block(
            hass,
            config_entry,
            async_add_entities,
            BLOCK_SENSORS,
            BlockSleepingSensor,
        )
    else:
        async_setup_entry_block(
            hass,
            config_entry,
            async_add_entities,
            BLOCK_SENSORS,
            BlockSensor,
        )
        async_setup_entry_rest(
            hass, config_entry, async_add_entities, REST_SENSORS, RestSensor
        )


@callback
def _async_setup_rpc_entry(
    hass: HomeAssistant,
    config_entry: ShellyConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up entities for RPC device."""
    if config_entry.data[CONF_SLEEP_PERIOD]:
        async_setup_entry_rpc(
            hass,
            config_entry,
            async_add_entities,
            RPC_SENSORS,
            RpcSleepingSensor,
        )
    else:
        coordinator = config_entry.runtime_data.rpc
        assert coordinator

        async_setup_entry_rpc(
            hass, config_entry, async_add_entities, RPC_SENSORS, RpcSensor
        )

        async_remove_orphaned_entities(
            hass,
            config_entry.entry_id,
            coordinator.mac,
            SENSOR_DOMAIN,
            coordinator.device.status,
        )


class BlockSensor(ShellyBlockAttributeEntity, SensorEntity):
    """Represent a block sensor."""

    entity_description: BlockSensorDescription

    def __init__(
        self,
        coordinator: ShellyBlockCoordinator,
        block: Block,
        attribute: str,
        description: BlockSensorDescription,
    ) -> None:
        """Initialize sensor."""
        super().__init__(coordinator, block, attribute, description)
        self._attr_native_unit_of_measurement = description.native_unit_of_measurement

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        return self.attribute_value


class RestSensor(ShellyRestAttributeEntity, SensorEntity):
    """Represent a REST sensor."""

    entity_description: RestSensorDescription

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        return self.attribute_value


class BlockSleepingSensor(ShellySleepingBlockAttributeEntity, RestoreSensor):
    """Represent a block sleeping sensor."""

    entity_description: BlockSensorDescription

    def __init__(
        self,
        coordinator: ShellyBlockCoordinator,
        block: Block | None,
        attribute: str,
        description: BlockSensorDescription,
        entry: RegistryEntry | None = None,
    ) -> None:
        """Initialize the sleeping sensor."""
        super().__init__(coordinator, block, attribute, description, entry)
        self.restored_data: SensorExtraStoredData | None = None

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self.restored_data = await self.async_get_last_sensor_data()

    @property
    @override
    def native_value(self) -> StateType:
        """Return value of sensor."""
        if self.block is not None:
            return self.attribute_value

        if self.restored_data is None:
            return None

        return cast(StateType, self.restored_data.native_value)

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit of measurement of the sensor, if any."""
        if self.block is not None:
            return self.entity_description.native_unit_of_measurement

        if self.restored_data is None:
            return None

        return self.restored_data.native_unit_of_measurement
