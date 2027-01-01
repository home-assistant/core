"""Support for HomematicIP Cloud sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, override

from homematicip.base.enums import FunctionalChannelType, UserRole, ValveState
from homematicip.base.functionalChannels import FunctionalChannel
from homematicip.client import Client
from homematicip.device import Device

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    LIGHT_LUX,
    EntityCategory,
    UnitOfDensity,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfPower,
    UnitOfPrecipitationDepth,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import HMIPC_HAPID
from .entity import HomematicipGenericEntity
from .hap import HomematicIPConfigEntry, HomematicipHAP
from .helpers import (
    get_channels_from_device,
    get_own_client,
    smoke_detector_channel_data_exists,
)


@dataclass(frozen=True, kw_only=True)
class HmipSmokeDetectorSensorDescription(SensorEntityDescription):
    """Describes HmIP smoke detector sensor entity."""

    value_fn: Callable[[FunctionalChannel], StateType | datetime]
    channel_field: str  # Field name in the raw channel payload


SMOKE_DETECTOR_SENSORS: tuple[HmipSmokeDetectorSensorDescription, ...] = (
    HmipSmokeDetectorSensorDescription(
        key="dirt_level",
        translation_key="smoke_detector_dirt_level",
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        channel_field="dirtLevel",
        value_fn=lambda d: (
            round(d.dirtLevel * 100, 1) if d.dirtLevel is not None else None
        ),
    ),
    HmipSmokeDetectorSensorDescription(
        key="smoke_alarm_counter",
        translation_key="smoke_detector_alarm_counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        channel_field="smokeAlarmCounter",
        value_fn=lambda d: d.smokeAlarmCounter,
    ),
    HmipSmokeDetectorSensorDescription(
        key="smoke_test_counter",
        translation_key="smoke_detector_test_counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
        channel_field="smokeTestCounter",
        value_fn=lambda d: d.smokeTestCounter,
    ),
    HmipSmokeDetectorSensorDescription(
        key="last_smoke_alarm",
        translation_key="smoke_detector_last_alarm",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        channel_field="lastSmokeAlarmTimestamp",
        value_fn=lambda d: (
            datetime.fromtimestamp(d.lastSmokeAlarmTimestamp / 1000, tz=UTC)
            if d.lastSmokeAlarmTimestamp
            else None
        ),
    ),
    HmipSmokeDetectorSensorDescription(
        key="last_smoke_test",
        translation_key="smoke_detector_last_test",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_registry_enabled_default=False,
        channel_field="lastSmokeTestTimestamp",
        value_fn=lambda d: (
            datetime.fromtimestamp(d.lastSmokeTestTimestamp / 1000, tz=UTC)
            if d.lastSmokeTestTimestamp
            else None
        ),
    ),
)


@dataclass(frozen=True, kw_only=True)
class HmipSensorDescription(SensorEntityDescription):
    """Describe a simple HomematicIP sensor on a functional channel."""

    value_fn: Callable[[FunctionalChannel], StateType]
    exists_fn: Callable[[FunctionalChannel], bool] = lambda _: True
    extra_attrs_fn: Callable[[FunctionalChannel], dict[str, Any]] | None = None
    icon_fn: Callable[[FunctionalChannel], str] | None = None
    # sensors that predate the lookup by channel type keep the fixed channel of
    # their unique id, even where the channel sits at another index
    unique_id_channel: int | None = None
    # one sensor per channel, told apart by the channel label in the name
    name_by_channel: bool = False


ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION = "acceleration_sensor_neutral_position"
ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE = "acceleration_sensor_trigger_angle"
ATTR_ACCELERATION_SENSOR_SECOND_TRIGGER_ANGLE = (
    "acceleration_sensor_second_trigger_angle"
)
ATTR_CURRENT_ILLUMINATION = "current_illumination"
ATTR_LOWEST_ILLUMINATION = "lowest_illumination"
ATTR_HIGHEST_ILLUMINATION = "highest_illumination"
ATTR_LEFT_COUNTER = "left_counter"
ATTR_RIGHT_COUNTER = "right_counter"
ATTR_TEMPERATURE_OFFSET = "temperature_offset"
ATTR_WIND_DIRECTION = "wind_direction"
ATTR_WIND_DIRECTION_VARIATION = "wind_direction_variation_in_degree"
ATTR_ESI_TYPE = "type"

CARBON_DIOXIDE_CHANNELS = (
    FunctionalChannelType.CARBON_DIOXIDE_SENSOR_CHANNEL,
    FunctionalChannelType.WALL_MOUNTED_THERMOSTAT_WITH_CARBON_CHANNEL,
)

FLOOR_TERMINAL_BLOCK_VALVE_CHANNELS = (
    FunctionalChannelType.FLOOR_TERMINAL_BLOCK_MECHANIC_CHANNEL,
    FunctionalChannelType.FLOOR_TERMINAL_BLOCK_CHANNEL,
    FunctionalChannelType.FLOOR_TERMINAL_BLOCK_LOCAL_PUMP_CHANNEL,
)

ESI_TYPE_UNKNOWN = "UNKNOWN"
ESI_CONNECTED_SENSOR_TYPE_IEC = "ES_IEC"
ESI_CONNECTED_SENSOR_TYPE_GAS = "ES_GAS"
ESI_CONNECTED_SENSOR_TYPE_LED = "ES_LED"

ESI_TYPE_CURRENT_POWER_CONSUMPTION = "CurrentPowerConsumption"
ESI_TYPE_ENERGY_COUNTER_USAGE_HIGH_TARIFF = "ENERGY_COUNTER_USAGE_HIGH_TARIFF"
ESI_TYPE_ENERGY_COUNTER_USAGE_LOW_TARIFF = "ENERGY_COUNTER_USAGE_LOW_TARIFF"
ESI_TYPE_ENERGY_COUNTER_INPUT_SINGLE_TARIFF = "ENERGY_COUNTER_INPUT_SINGLE_TARIFF"
ESI_TYPE_CURRENT_GAS_FLOW = "CurrentGasFlow"
ESI_TYPE_CURRENT_GAS_VOLUME = "GasVolume"

ILLUMINATION_DEVICE_ATTRIBUTES = {
    "currentIllumination": ATTR_CURRENT_ILLUMINATION,
    "lowestIllumination": ATTR_LOWEST_ILLUMINATION,
    "highestIllumination": ATTR_HIGHEST_ILLUMINATION,
}

TILT_STATE_VALUES = ["neutral", "tilted", "non_neutral"]
VALVE_STATE_VALUES = [valve_state.name.lower() for valve_state in ValveState]
WINDOW_STATE_VALUES = ["open", "closed", "tilted"]


def _temperature_value(channel: FunctionalChannel) -> float | None:
    if hasattr(channel, "valveActualTemperature"):
        return channel.valveActualTemperature
    return getattr(channel, "actualTemperature", None)


def _temperature_extras(channel: FunctionalChannel) -> dict[str, Any]:
    offset = getattr(channel, "temperatureOffset", None)
    if offset is not None:
        return {ATTR_TEMPERATURE_OFFSET: offset}
    return {}


def _illuminance_value(channel: FunctionalChannel) -> float | None:
    if hasattr(channel, "averageIllumination"):
        return channel.averageIllumination
    return getattr(channel, "illumination", None)


def _illuminance_extras(channel: FunctionalChannel) -> dict[str, Any]:
    return {
        attr_key: value
        for attr, attr_key in ILLUMINATION_DEVICE_ATTRIBUTES.items()
        if (value := getattr(channel, attr, None)) is not None
    }


def _absolute_humidity_value(channel: FunctionalChannel) -> float | None:
    value = getattr(channel, "vaporAmount", None)
    if value is None or value == "":
        return None
    return value


def _windspeed_extras(channel: FunctionalChannel) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    wind_direction = getattr(channel, "windDirection", None)
    if wind_direction is not None:
        extras[ATTR_WIND_DIRECTION] = _get_wind_direction(wind_direction)
    wind_direction_variation = getattr(channel, "windDirectionVariation", None)
    if wind_direction_variation is not None:
        extras[ATTR_WIND_DIRECTION_VARIATION] = wind_direction_variation
    return extras


def _heating_valve_value(channel: FunctionalChannel) -> int | None:
    if channel.valveState != ValveState.ADAPTION_DONE:
        return None
    return round(channel.valvePosition * 100)


def _heating_valve_icon(channel: FunctionalChannel) -> str:
    if channel.valveState != ValveState.ADAPTION_DONE:
        return "mdi:alert"
    return "mdi:radiator"


def _passage_counter_extras(channel: FunctionalChannel) -> dict[str, Any]:
    return {
        ATTR_LEFT_COUNTER: channel.leftCounter,
        ATTR_RIGHT_COUNTER: channel.rightCounter,
    }


TEMPERATURE_DESC = HmipSensorDescription(
    key="temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_temperature_value,
    extra_attrs_fn=_temperature_extras,
    unique_id_channel=1,
)

HUMIDITY_DESC = HmipSensorDescription(
    key="humidity",
    device_class=SensorDeviceClass.HUMIDITY,
    native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.humidity,
    unique_id_channel=1,
)

ABSOLUTE_HUMIDITY_DESC = HmipSensorDescription(
    key="absolute_humidity",
    device_class=SensorDeviceClass.ABSOLUTE_HUMIDITY,
    native_unit_of_measurement=UnitOfDensity.GRAMS_PER_CUBIC_METER,
    suggested_display_precision=1,
    suggested_unit_of_measurement=UnitOfDensity.MILLIGRAMS_PER_CUBIC_METER,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_absolute_humidity_value,
    unique_id_channel=1,
)

ILLUMINANCE_DESC = HmipSensorDescription(
    key="illuminance",
    device_class=SensorDeviceClass.ILLUMINANCE,
    native_unit_of_measurement=LIGHT_LUX,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_illuminance_value,
    extra_attrs_fn=_illuminance_extras,
    unique_id_channel=1,
)

POWER_DESC = HmipSensorDescription(
    key="power",
    device_class=SensorDeviceClass.POWER,
    native_unit_of_measurement=UnitOfPower.WATT,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.currentPowerConsumption,
)

ENERGY_DESC = HmipSensorDescription(
    key="energy",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    state_class=SensorStateClass.TOTAL_INCREASING,
    value_fn=lambda channel: channel.energyCounter,
)

WIND_SPEED_DESC = HmipSensorDescription(
    key="wind_speed",
    device_class=SensorDeviceClass.WIND_SPEED,
    native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.windSpeed,
    extra_attrs_fn=_windspeed_extras,
    unique_id_channel=1,
)

TODAY_RAIN_DESC = HmipSensorDescription(
    key="today_rain",
    translation_key="today_rain",
    device_class=SensorDeviceClass.PRECIPITATION,
    native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: round(channel.todayRainCounter, 2),
    unique_id_channel=1,
)

TEMPERATURE_EXTERNAL_CH1_DESC = HmipSensorDescription(
    key="temperature_external_ch1",
    translation_key="channel_1_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.temperatureExternalOne,
    unique_id_channel=1,
)

TEMPERATURE_EXTERNAL_CH2_DESC = HmipSensorDescription(
    key="temperature_external_ch2",
    translation_key="channel_2_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.temperatureExternalTwo,
    unique_id_channel=1,
)

TEMPERATURE_EXTERNAL_DELTA_DESC = HmipSensorDescription(
    key="temperature_external_delta",
    translation_key="delta_temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.temperatureExternalDelta,
    unique_id_channel=1,
)

DUTY_CYCLE_DESC = HmipSensorDescription(
    key="duty_cycle",
    translation_key="duty_cycle",
    native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
    state_class=SensorStateClass.MEASUREMENT,
    icon="mdi:access-point-network",
    value_fn=lambda channel: channel.dutyCycleLevel,
    unique_id_channel=0,
)

VALVE_POSITION_DESC = HmipSensorDescription(
    key="valve_position",
    translation_key="heating",
    native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
    value_fn=_heating_valve_value,
    icon_fn=_heating_valve_icon,
    unique_id_channel=1,
)

VALVE_STATE_DESC = HmipSensorDescription(
    key="ftb_valve_state",
    translation_key="valve_state",
    device_class=SensorDeviceClass.ENUM,
    entity_category=EntityCategory.DIAGNOSTIC,
    options=VALVE_STATE_VALUES,
    value_fn=lambda channel: (
        channel.valveState.name.lower() if channel.valveState is not None else None
    ),
    exists_fn=lambda channel: getattr(channel, "valveState", None) is not None,
    name_by_channel=True,
)

PASSAGE_COUNTER_DESC = HmipSensorDescription(
    key="passage_counter",
    value_fn=lambda channel: channel.leftRightCounterDelta,
    extra_attrs_fn=_passage_counter_extras,
    unique_id_channel=1,
)

TILT_ANGLE_DESC = HmipSensorDescription(
    key="tilt_angle",
    translation_key="tilt_angle",
    native_unit_of_measurement=DEGREE,
    state_class=SensorStateClass.MEASUREMENT_ANGLE,
    value_fn=lambda channel: getattr(channel, "absoluteAngle", None),
)

# Only the ELV-SH-TACO carries a temperature channel next to the tilt channel.
TILT_TEMPERATURE_DESC = HmipSensorDescription(
    key="temperature",
    device_class=SensorDeviceClass.TEMPERATURE,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=_temperature_value,
    extra_attrs_fn=_temperature_extras,
)

DISTANCE_DESC = HmipSensorDescription(
    key="distance",
    device_class=SensorDeviceClass.DISTANCE,
    native_unit_of_measurement=UnitOfLength.CENTIMETERS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.distance,
    unique_id_channel=1,
)

HEIGHT_DESC = HmipSensorDescription(
    key="height",
    translation_key="height",
    device_class=SensorDeviceClass.DISTANCE,
    native_unit_of_measurement=UnitOfLength.CENTIMETERS,
    state_class=SensorStateClass.MEASUREMENT,
    value_fn=lambda channel: channel.calculatedHeight,
    unique_id_channel=1,
)


WATER_FLOW_DESC = HmipSensorDescription(
    key="water_flow",
    translation_key="water_flow",
    device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
    native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_MINUTE,
    state_class=SensorStateClass.MEASUREMENT,
    suggested_display_precision=1,
    value_fn=lambda channel: channel.waterFlow,
)


def _supports(feature: str) -> Callable[[FunctionalChannel], bool]:
    # a water meter reports currentGasFlow as well, only the optional features
    # tell what is connected
    return lambda channel: channel.supportedOptionalFeatures.get(feature, False)


INDUCTIVE_SENSOR_DESCRIPTIONS = (
    HmipSensorDescription(
        key="gas_volume",
        translation_key="gas_volume",
        device_class=SensorDeviceClass.GAS,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda channel: channel.gasVolume,
        exists_fn=_supports("IOptionalFeatureGasVolume"),
    ),
    HmipSensorDescription(
        key="gas_flow",
        translation_key="gas_flow",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda channel: channel.currentGasFlow,
        exists_fn=_supports("IOptionalFeatureCurrentGasFlow"),
    ),
    HmipSensorDescription(
        key="water_volume",
        translation_key="water_volume",
        device_class=SensorDeviceClass.WATER,
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda channel: channel.waterVolume,
        exists_fn=_supports("IOptionalFeatureWaterVolume"),
    ),
)


# Keyed by channel type, so devices without a class in the library get these too.
SENSOR_DESCRIPTIONS_BY_CHANNEL: dict[
    FunctionalChannelType, tuple[HmipSensorDescription, ...]
] = {
    FunctionalChannelType.ACCESS_CONTROLLER_CHANNEL: (DUTY_CYCLE_DESC,),
    FunctionalChannelType.HEATING_THERMOSTAT_CHANNEL: (
        VALVE_POSITION_DESC,
        TEMPERATURE_DESC,
    ),
    FunctionalChannelType.FLOOR_TERMINAL_BLOCK_MECHANIC_CHANNEL: (VALVE_STATE_DESC,),
    FunctionalChannelType.WALL_MOUNTED_THERMOSTAT_PRO_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.WALL_MOUNTED_THERMOSTAT_WITHOUT_DISPLAY_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.WALL_MOUNTED_THERMOSTAT_WITH_CARBON_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.CLIMATE_SENSOR_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.ANALOG_ROOM_CONTROL_CHANNEL: (TEMPERATURE_DESC,),
    FunctionalChannelType.LIGHT_SENSOR_CHANNEL: (ILLUMINANCE_DESC,),
    FunctionalChannelType.MOTION_DETECTION_CHANNEL: (ILLUMINANCE_DESC,),
    FunctionalChannelType.PRESENCE_DETECTION_CHANNEL: (ILLUMINANCE_DESC,),
    FunctionalChannelType.PASSAGE_DETECTOR_CHANNEL: (PASSAGE_COUNTER_DESC,),
    FunctionalChannelType.TEMPERATURE_SENSOR_2_EXTERNAL_DELTA_CHANNEL: (
        TEMPERATURE_EXTERNAL_CH1_DESC,
        TEMPERATURE_EXTERNAL_CH2_DESC,
        TEMPERATURE_EXTERNAL_DELTA_DESC,
    ),
    FunctionalChannelType.TILT_VIBRATION_SENSOR_CHANNEL: (TILT_ANGLE_DESC,),
    FunctionalChannelType.TEMPERATURE_SENSOR_CHANNEL: (TILT_TEMPERATURE_DESC,),
    FunctionalChannelType.DISTANCE_SENSOR_CHANNEL: (DISTANCE_DESC, HEIGHT_DESC),
    FunctionalChannelType.WATER_SUPPLY_STOP_CHANNEL: (WATER_FLOW_DESC,),
    FunctionalChannelType.WEATHER_SENSOR_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ILLUMINANCE_DESC,
        WIND_SPEED_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.WEATHER_SENSOR_PLUS_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ILLUMINANCE_DESC,
        WIND_SPEED_DESC,
        TODAY_RAIN_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.WEATHER_SENSOR_PRO_CHANNEL: (
        TEMPERATURE_DESC,
        HUMIDITY_DESC,
        ILLUMINANCE_DESC,
        WIND_SPEED_DESC,
        TODAY_RAIN_DESC,
        ABSOLUTE_HUMIDITY_DESC,
    ),
    FunctionalChannelType.SWITCH_MEASURING_CHANNEL: (POWER_DESC, ENERGY_DESC),
    FunctionalChannelType.ENERGY_SENSORS_INTERFACE_INDUCTIVE_CHANNEL: (
        INDUCTIVE_SENSOR_DESCRIPTIONS
    ),
}


def _create_channel_sensors(
    hap: HomematicipHAP, device: Device, channel: FunctionalChannel
) -> list[HomematicipGenericEntity]:
    """Create the sensors of a channel that need their own class."""
    index = channel.index
    match channel.functionalChannelType:
        case FunctionalChannelType.ROTARY_HANDLE_CHANNEL:
            return [HomematicipWindowStateSensor(hap, device, index)]
        case FunctionalChannelType.TILT_VIBRATION_SENSOR_CHANNEL:
            return [HomematicipTiltStateSensor(hap, device, index)]
        case FunctionalChannelType.WATERING_ACTUATOR_CHANNEL:
            return [
                HomematicipWaterFlowSensor(
                    hap, device, channel=index, post="currentWaterFlow"
                ),
                HomematicipWaterVolumeSensor(
                    hap,
                    device,
                    channel=index,
                    post="waterVolume",
                    attribute="waterVolume",
                ),
                HomematicipWaterVolumeSinceOpenSensor(hap, device, channel=index),
            ]
        case FunctionalChannelType.ENERGY_SENSORS_INTERFACE_CHANNEL:
            return _create_energy_sensors(hap, device, channel)
        case FunctionalChannelType.SOIL_MOISTURE_SENSOR_INTERFACE_CHANNEL:
            return [
                HomematicipSoilMoistureSensor(hap, device, index),
                HomematicipSoilTemperatureSensor(hap, device, index),
            ]
    return []


def _create_energy_sensors(
    hap: HomematicipHAP, device: Device, ch: FunctionalChannel
) -> list[HomematicipGenericEntity]:
    """Create the sensors of an energy sensors interface channel."""
    index = ch.index
    result: list[HomematicipGenericEntity] = []
    if ch.connectedEnergySensorType == ESI_CONNECTED_SENSOR_TYPE_IEC:
        if ch.currentPowerConsumption is not None:
            result.append(HmipEsiIecPowerConsumption(hap, device, index))
        if ch.energyCounterOneType != ESI_TYPE_UNKNOWN:
            result.append(HmipEsiIecEnergyCounterHighTariff(hap, device, index))
        if ch.energyCounterTwoType != ESI_TYPE_UNKNOWN:
            result.append(HmipEsiIecEnergyCounterLowTariff(hap, device, index))
        if ch.energyCounterThreeType != ESI_TYPE_UNKNOWN:
            result.append(HmipEsiIecEnergyCounterInputSingleTariff(hap, device, index))

    if ch.connectedEnergySensorType == ESI_CONNECTED_SENSOR_TYPE_GAS:
        if ch.currentGasFlow is not None:
            result.append(HmipEsiGasCurrentGasFlow(hap, device, index))
        if ch.gasVolume is not None:
            result.append(HmipEsiGasGasVolume(hap, device, index))

    if ch.connectedEnergySensorType == ESI_CONNECTED_SENSOR_TYPE_LED:
        if ch.currentPowerConsumption is not None:
            result.append(HmipEsiLedCurrentPowerConsumption(hap, device, index))
        result.append(HmipEsiLedEnergyCounterHighTariff(hap, device, index))

    return result


def _create_simple_sensors(
    hap: HomematicipHAP, device: Device
) -> list[HomematicipGenericEntity]:
    """Create the described sensors for the channels of a device."""
    entities: list[HomematicipGenericEntity] = []
    keys: set[str] = set()
    for channel in sorted(device.functionalChannels, key=lambda ch: ch.index):
        for description in SENSOR_DESCRIPTIONS_BY_CHANNEL.get(
            channel.functionalChannelType, ()
        ):
            if not description.exists_fn(channel):
                continue
            # a second channel with the fixed channel would repeat its unique id
            entities.append(
                HomematicipSensor(
                    hap, device, channel, description, description.key not in keys
                )
            )
            keys.add(description.key)
    return entities


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HomematicIPConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the HomematicIP Cloud sensors from a config entry."""
    hap = config_entry.runtime_data
    entities: list[HomematicipGenericEntity] = []

    for device in hap.home.devices:
        entities.extend(_create_simple_sensors(hap, device))

    entities.extend(
        entity
        for device in hap.home.devices
        for channel in device.functionalChannels
        for entity in _create_channel_sensors(hap, device, channel)
    )

    entities.extend(
        HomematicipFloorTerminalBlockMechanicChannelValve(
            hap, device, channel=channel.index
        )
        for device in hap.home.devices
        for channel in device.functionalChannels
        if channel.functionalChannelType in FLOOR_TERMINAL_BLOCK_VALVE_CHANNELS
        and getattr(channel, "valvePosition", None) is not None
    )

    # Handle smoke detector extended sensors (e.g., HmIP-SWSD-2)
    entities.extend(
        HmipSmokeDetectorSensor(hap, device, channels[0].index, description)
        for device in hap.home.devices
        if (
            channels := get_channels_from_device(
                device, FunctionalChannelType.SMOKE_DETECTOR_CHANNEL
            )
        )
        for description in SMOKE_DETECTOR_SENSORS
        if smoke_detector_channel_data_exists(device, description.channel_field)
    )

    entities.extend(
        HomematicipCarbonDioxideSensor(hap, device, channel.index)
        for device in hap.home.devices
        for channel_type in CARBON_DIOXIDE_CHANNELS
        for channel in get_channels_from_device(device, channel_type)
        if getattr(channel, "carbonDioxideConcentration", None) is not None
    )

    if client := get_own_client(config_entry):
        entities.extend(
            HomematicipClientRoleSensor(hap, device, client)
            for device in hap.home.devices
            if device.id == config_entry.data[HMIPC_HAPID]
        )
    async_add_entities(entities)


class HomematicipClientRoleSensor(HomematicipGenericEntity, SensorEntity):
    """Role of the Home Assistant client in the HomematicIP user management."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = [role.name.lower() for role in UserRole]
    _attr_translation_key = "client_role"

    def __init__(self, hap: HomematicipHAP, device: Device, client: Client) -> None:
        """Initialize the client role sensor."""
        super().__init__(
            hap, device, feature_id="client_role", use_description_name=True
        )
        self._client = client

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        await super().async_added_to_hass()
        # a role change updates the client, not the access point
        self._client.on_update(self._async_device_changed)
        self.async_on_remove(
            lambda: self._client.remove_callback(self._async_device_changed)
        )

    @property
    @override
    def native_value(self) -> str | None:
        """Return the role of this client."""
        if self._client.userRole is None:
            return None
        return self._client.userRole.name.lower()


class HomematicipCarbonDioxideSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP carbon dioxide sensor."""

    _attr_device_class = SensorDeviceClass.CO2
    _attr_native_unit_of_measurement = UnitOfRatio.PARTS_PER_MILLION
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the carbon dioxide sensor."""
        super().__init__(
            hap,
            device,
            channel=channel,
            # the channel is not at the same index on every device
            channel_real_index=channel,
            is_multi_channel=True,
            feature_id="carbon_dioxide",
            use_description_name=True,
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state."""
        return self.get_channel_or_raise().carbonDioxideConcentration


class HomematicipWaterFlowSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP watering flow sensor."""

    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.LITERS_PER_MINUTE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, hap: HomematicipHAP, device: Device, channel: int, post: str
    ) -> None:
        """Initialize the watering flow sensor device."""
        super().__init__(
            hap,
            device,
            post=post,
            channel=channel,
            channel_real_index=channel,
            is_multi_channel=True,
            feature_id="water_flow",
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state."""
        channel = self.get_channel_or_raise()
        return channel.waterFlow


class HomematicipWaterVolumeSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP watering volume sensor."""

    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(
        self,
        hap: HomematicipHAP,
        device: Device,
        channel: int,
        post: str,
        attribute: str,
        feature_id: str = "water_volume",
    ) -> None:
        """Initialize the watering volume sensor device."""
        super().__init__(
            hap,
            device,
            post=post,
            channel=channel,
            channel_real_index=channel,
            is_multi_channel=True,
            feature_id=feature_id,
        )
        self._attribute_name = attribute

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state."""
        return getattr(self.functional_channel, self._attribute_name, None)


class HomematicipWaterVolumeSinceOpenSensor(HomematicipWaterVolumeSensor):
    """Representation of the HomematicIP watering volume since open sensor."""

    _attr_native_unit_of_measurement = UnitOfVolume.LITERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the watering flow volume since open device."""
        super().__init__(
            hap,
            device,
            channel=channel,
            post="waterVolumeSinceOpen",
            attribute="waterVolumeSinceOpen",
            feature_id="water_volume_since_open",
        )


class HomematicipTiltStateSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP tilt sensor."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = TILT_STATE_VALUES
    _attr_translation_key = "tilt_state"

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the tilt sensor device."""
        super().__init__(
            hap,
            device,
            post="Tilt State",
            feature_id="tilt_state",
            channel_real_index=channel,
        )

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state."""
        tilt_state = getattr(self.functional_channel, "tiltState", None)
        return tilt_state.lower() if tilt_state is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the tilt sensor."""
        state_attr = super().extra_state_attributes

        state_attr[ATTR_ACCELERATION_SENSOR_NEUTRAL_POSITION] = getattr(
            self.functional_channel, "accelerationSensorNeutralPosition", None
        )
        state_attr[ATTR_ACCELERATION_SENSOR_TRIGGER_ANGLE] = getattr(
            self.functional_channel, "accelerationSensorTriggerAngle", None
        )
        state_attr[ATTR_ACCELERATION_SENSOR_SECOND_TRIGGER_ANGLE] = getattr(
            self.functional_channel, "accelerationSensorSecondTriggerAngle", None
        )

        return state_attr


class HomematicipWindowStateSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP rotary handle window state sensor."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = WINDOW_STATE_VALUES
    _attr_translation_key = "window_state"

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the window state sensor."""
        super().__init__(
            hap,
            device,
            channel_real_index=channel,
            feature_id="window_state",
            use_description_name=True,
        )

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state."""
        window_state = getattr(self.functional_channel, "windowState", None)
        return window_state.lower() if window_state is not None else None


class HomematicipFloorTerminalBlockMechanicChannelValve(
    HomematicipGenericEntity, SensorEntity
):
    """Representation of the HomematicIP floor terminal block."""

    _attr_native_unit_of_measurement = UnitOfRatio.PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, hap: HomematicipHAP, device, channel, is_multi_channel=True
    ) -> None:
        """Initialize floor terminal block 12 device."""
        super().__init__(
            hap,
            device,
            channel=channel,
            is_multi_channel=is_multi_channel,
            # the channels are listed as 0, 1, 10, 11, 12, 2, ...
            channel_real_index=channel,
            # only used for channels without a label, which would share one name
            post=f"Valve Position {channel}",
            feature_id="ftb_valve_position",
        )

    @property
    @override
    def icon(self) -> str | None:
        """Return the icon."""
        if super().icon:
            return super().icon
        if self._adaption_pending():
            return "mdi:alert"
        return "mdi:heating-coil"

    @property
    @override
    def native_value(self) -> int | None:
        """Return the floor terminal block valve position."""
        if self._adaption_pending():
            return None
        if (valve_position := self._valve_channel().valvePosition) is None:
            return None
        return round(valve_position * 100)

    def _valve_channel(self) -> FunctionalChannel:
        return next(
            channel
            for channel in self._device.functionalChannels
            if channel.index == self._channel
        )

    def _adaption_pending(self) -> bool:
        # thermal actuator channels report no valveState, they need no adaption
        valve_state = getattr(self._valve_channel(), "valveState", None)
        return valve_state is not None and valve_state != ValveState.ADAPTION_DONE


class HmipEsiSensorEntity(HomematicipGenericEntity, SensorEntity):
    """EntityDescription for HmIP-ESI Sensors."""

    def __init__(
        self,
        hap: HomematicipHAP,
        device: HomematicipGenericEntity,
        key: str,
        value_fn: Callable[[FunctionalChannel], StateType],
        type_fn: Callable[[FunctionalChannel], str],
        feature_id: str,
        channel: int,
    ) -> None:
        """Initialize Sensor Entity."""
        super().__init__(
            hap=hap,
            device=device,
            channel=channel,
            channel_real_index=channel,
            post=key,
            is_multi_channel=False,
            feature_id=feature_id,
        )

        self._value_fn = value_fn
        self._type_fn = type_fn

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the esi sensor."""
        state_attr = super().extra_state_attributes
        state_attr[ATTR_ESI_TYPE] = self._type_fn(self.functional_channel)

        return state_attr

    @property
    @override
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        return str(self._value_fn(self.functional_channel))


class HmipEsiIecPowerConsumption(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI IEC currentPowerConsumption sensor."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the  device."""
        super().__init__(
            hap,
            device,
            key="CurrentPowerConsumption",
            value_fn=lambda channel: channel.currentPowerConsumption,
            type_fn=lambda channel: "CurrentPowerConsumption",
            feature_id="esi_iec_power",
            channel=channel,
        )


class HmipEsiIecEnergyCounterHighTariff(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI IEC energyCounterOne sensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the  device."""
        super().__init__(
            hap,
            device,
            key=ESI_TYPE_ENERGY_COUNTER_USAGE_HIGH_TARIFF,
            value_fn=lambda channel: channel.energyCounterOne,
            type_fn=lambda channel: channel.energyCounterOneType,
            feature_id="esi_iec_energy_high",
            channel=channel,
        )


class HmipEsiIecEnergyCounterLowTariff(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI IEC energyCounterTwo sensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the  device."""
        super().__init__(
            hap,
            device,
            key=ESI_TYPE_ENERGY_COUNTER_USAGE_LOW_TARIFF,
            value_fn=lambda channel: channel.energyCounterTwo,
            type_fn=lambda channel: channel.energyCounterTwoType,
            feature_id="esi_iec_energy_low",
            channel=channel,
        )


class HmipEsiIecEnergyCounterInputSingleTariff(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI IEC energyCounterThree sensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the device."""
        super().__init__(
            hap,
            device,
            key=ESI_TYPE_ENERGY_COUNTER_INPUT_SINGLE_TARIFF,
            value_fn=lambda channel: channel.energyCounterThree,
            type_fn=lambda channel: channel.energyCounterThreeType,
            feature_id="esi_iec_energy_input",
            channel=channel,
        )


class HmipEsiGasCurrentGasFlow(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI Gas currentGasFlow sensor."""

    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the device."""
        super().__init__(
            hap,
            device,
            key="CurrentGasFlow",
            value_fn=lambda channel: channel.currentGasFlow,
            type_fn=lambda channel: "CurrentGasFlow",
            feature_id="esi_gas_flow",
            channel=channel,
        )


class HmipEsiGasGasVolume(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI Gas gasVolume sensor."""

    _attr_device_class = SensorDeviceClass.GAS
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the device."""
        super().__init__(
            hap,
            device,
            key="GasVolume",
            value_fn=lambda channel: channel.gasVolume,
            type_fn=lambda channel: "GasVolume",
            feature_id="esi_gas_volume",
            channel=channel,
        )


class HmipEsiLedCurrentPowerConsumption(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI LED currentPowerConsumption sensor."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the device."""
        super().__init__(
            hap,
            device,
            key="CurrentPowerConsumption",
            value_fn=lambda channel: channel.currentPowerConsumption,
            type_fn=lambda channel: "CurrentPowerConsumption",
            feature_id="esi_led_power",
            channel=channel,
        )


class HmipEsiLedEnergyCounterHighTariff(HmipEsiSensorEntity):
    """Representation of the Hmip-ESI LED energyCounterOne sensor."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hap: HomematicipHAP, device, channel: int) -> None:
        """Initialize the device."""
        super().__init__(
            hap,
            device,
            key=ESI_TYPE_ENERGY_COUNTER_USAGE_HIGH_TARIFF,
            value_fn=lambda channel: channel.energyCounterOne,
            type_fn=lambda channel: ESI_TYPE_ENERGY_COUNTER_USAGE_HIGH_TARIFF,
            feature_id="esi_led_energy_high",
            channel=channel,
        )


class HmipSmokeDetectorSensor(HomematicipGenericEntity, SensorEntity):
    """Sensor for HomematicIP smoke detector extended properties."""

    entity_description: HmipSmokeDetectorSensorDescription

    def __init__(
        self,
        hap: HomematicipHAP,
        device: Device,
        channel: int,
        description: HmipSmokeDetectorSensorDescription,
    ) -> None:
        """Initialize the smoke detector sensor."""
        super().__init__(
            hap,
            device,
            channel_real_index=channel,
            feature_id="smoke_detector_sensor",
        )
        self.entity_description = description
        self._sensor_unique_id = f"{device.id}_{description.key}"

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        return self._sensor_unique_id

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the sensor value."""
        channel = self.functional_channel
        return self.entity_description.value_fn(channel) if channel else None


class HomematicipSensor(HomematicipGenericEntity, SensorEntity):
    """A description-driven HomematicIP sensor."""

    entity_description: HmipSensorDescription

    def __init__(
        self,
        hap: HomematicipHAP,
        device: Device,
        channel: FunctionalChannel,
        description: HmipSensorDescription,
        keep_unique_id_channel: bool = True,
    ) -> None:
        """Initialize the described sensor."""
        super().__init__(
            hap,
            device,
            channel=channel.index,
            channel_real_index=channel.index,
            feature_id=description.key,
            use_description_name=True,
        )
        self.entity_description = description
        self._unique_id_channel = (
            description.unique_id_channel if keep_unique_id_channel else None
        )
        if description.name_by_channel:
            self._attr_translation_placeholders = {
                "channel": channel.label or str(channel.index)
            }

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        if self._unique_id_channel is None:
            return super().unique_id
        return f"{self._device.id}_{self._unique_id_channel}_{self._feature_id}"

    @property
    @override
    def native_value(self) -> StateType:
        """Return the sensor value."""
        channel = self.functional_channel
        return self.entity_description.value_fn(channel) if channel else None

    @property
    @override
    def icon(self) -> str | None:
        """Return the icon."""
        if (parent_icon := super().icon) is not None:
            return parent_icon
        if self.entity_description.icon_fn is not None and (
            channel := self.functional_channel
        ):
            return self.entity_description.icon_fn(channel)
        return self.entity_description.icon

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes of the sensor."""
        state_attr = super().extra_state_attributes
        if self.entity_description.extra_attrs_fn is not None and (
            channel := self.functional_channel
        ):
            state_attr.update(self.entity_description.extra_attrs_fn(channel))
        return state_attr


class HomematicipSoilMoistureSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP soil moisture sensor."""

    _attr_device_class = SensorDeviceClass.MOISTURE
    _attr_native_unit_of_measurement = UnitOfRatio.PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the soil moisture sensor device."""
        super().__init__(
            hap,
            device,
            post="Soil Moisture",
            channel=channel,
            channel_real_index=channel,
            is_multi_channel=True,
            feature_id="soil_moisture",
        )

    @property
    @override
    def native_value(self) -> int | None:
        """Return the state."""
        if self.functional_channel is None:
            return None
        return self.functional_channel.soilMoisture


class HomematicipSoilTemperatureSensor(HomematicipGenericEntity, SensorEntity):
    """Representation of the HomematicIP soil temperature sensor."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hap: HomematicipHAP, device: Device, channel: int) -> None:
        """Initialize the soil temperature sensor device."""
        super().__init__(
            hap,
            device,
            post="Soil Temperature",
            channel=channel,
            channel_real_index=channel,
            is_multi_channel=True,
            feature_id="soil_temperature",
        )

    @property
    @override
    def native_value(self) -> float | None:
        """Return the state."""
        if self.functional_channel is None:
            return None
        return self.functional_channel.soilTemperature


def _get_wind_direction(wind_direction_degree: float) -> str:
    """Convert wind direction degree to named direction."""
    if 11.25 <= wind_direction_degree < 33.75:
        return "NNE"
    if 33.75 <= wind_direction_degree < 56.25:
        return "NE"
    if 56.25 <= wind_direction_degree < 78.75:
        return "ENE"
    if 78.75 <= wind_direction_degree < 101.25:
        return "E"
    if 101.25 <= wind_direction_degree < 123.75:
        return "ESE"
    if 123.75 <= wind_direction_degree < 146.25:
        return "SE"
    if 146.25 <= wind_direction_degree < 168.75:
        return "SSE"
    if 168.75 <= wind_direction_degree < 191.25:
        return "S"
    if 191.25 <= wind_direction_degree < 213.75:
        return "SSW"
    if 213.75 <= wind_direction_degree < 236.25:
        return "SW"
    if 236.25 <= wind_direction_degree < 258.75:
        return "WSW"
    if 258.75 <= wind_direction_degree < 281.25:
        return "W"
    if 281.25 <= wind_direction_degree < 303.75:
        return "WNW"
    if 303.75 <= wind_direction_degree < 326.25:
        return "NW"
    if 326.25 <= wind_direction_degree < 348.75:
        return "NNW"
    return "N"
