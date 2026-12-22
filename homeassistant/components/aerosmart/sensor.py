"""Sensor platform for aerosmart."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast, override

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    REVOLUTIONS_PER_MINUTE,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.variance import ignore_variance

from .const import READINGS_SCAN_INTERVAL
from .coordinator import AerosmartConfigEntry, AerosmartCoordinator
from .entity import AerosmartEntity, AerosmartEntityDescription

PARALLEL_UPDATES = 0

HEAT_PUMP_STATUS_OPTIONS = {
    0: "restart_lockout",
    1: "off",
    2: "brine_pump_lead_time",
    3: "fan_lead_time",
    4: "opening_hot_gas_valve",
    5: "opening_liquid_refrigerant_valve",
    6: "starting_compressor",
    7: "minimum_runtime",
    8: "on",
    9: "pumping_down_refrigerant",
    10: "pumping_down_for_defrost",
    11: "defrosting",
    12: "draining_after_defrost",
}


@dataclass(frozen=True, kw_only=True)
class AerosmartSensorEntityDescription(
    SensorEntityDescription, AerosmartEntityDescription
):
    """Describes an aerosmart sensor entity."""

    enum_options: dict[int, str] | None = None


HEAT_PUMP_STATUS_END_DESCRIPTION = AerosmartSensorEntityDescription(
    key="heat_pump_status_end",
    translation_key="heat_pump_status_end",
    component="heat_pump",
    attribute="wp_status_restlaufzeit",
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
    device_class=SensorDeviceClass.TIMESTAMP,
)

SENSOR_DESCRIPTIONS: tuple[AerosmartSensorEntityDescription, ...] = (
    AerosmartSensorEntityDescription(
        key="active_fan_level",
        translation_key="active_fan_level",
        component="ventilation",
        attribute="aktive_luefterstufe",
    ),
    AerosmartSensorEntityDescription(
        key="extract_air_fan_output",
        translation_key="extract_air_fan_output",
        component="fans",
        attribute="drehzahl_abluftventilator",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="supply_air_fan_output",
        translation_key="supply_air_fan_output",
        component="fans",
        attribute="drehzahl_zuluftventilator",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature",
        translation_key="outdoor_air_temperature",
        component="outside_temperature",
        attribute="temp_aussenluft",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_shading",
        translation_key="outdoor_air_temperature_shading",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_beschattung",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_frost_protection",
        translation_key="outdoor_air_temperature_frost_protection",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_frostschutz",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_frost_protection_off",
        translation_key="outdoor_air_temperature_frost_protection_off",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_frostschutz_aus",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_frost_protection_on",
        translation_key="outdoor_air_temperature_frost_protection_on",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_frostschutz_ein",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_airflow_reduction_10percent",
        translation_key="outdoor_air_temperature_airflow_reduction",
        translation_placeholders={"percentage": "10"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_reduktion_luftmenge_10_percent",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_airflow_reduction_20percent",
        translation_key="outdoor_air_temperature_airflow_reduction",
        translation_placeholders={"percentage": "20"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_reduktion_luftmenge_20_percent",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_summer_mode_on",
        translation_key="outdoor_air_temperature_summer_mode_on",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_sommerautomatik_aktivieren",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_summer_mode_off",
        translation_key="outdoor_air_temperature_summer_mode_off",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_sommerautomatik_deaktivieren",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="brine_temperature_after_outdoor_air_preheating",
        translation_key="brine_temperature_after_outdoor_air_preheating",
        component="outside_temperature",
        attribute="aussenluft_temp_sole_nach_aussenluftvorwaermung",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_heating_and_cooling_threshold",
        translation_key="outdoor_air_temperature_heating_and_cooling_threshold",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="aussenluft_temp_schwelle_heizen_kuehlen",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_brine_circuit_operating_hours",
        translation_key="outdoor_air_brine_circuit_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="outside_temperature",
        attribute="betriebsstunden_sole_kreis_aussenluft",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="carbon_dioxide",
        component="carbon_dioxide",
        attribute="co2",
        native_unit_of_measurement="ppm",
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="fine_dust_filter_service_life",
        translation_key="fine_dust_filter_service_life",
        component="fine_dust_filter",
        attribute="feinstaubfilter_standzeit",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="fine_dust_filter_operating_hours",
        translation_key="fine_dust_filter_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="fine_dust_filter",
        attribute="betriebsstunden_feinstaubfilter",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="coarse_dust_filter_operating_hours",
        translation_key="coarse_dust_filter_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="coarse_dust_filter",
        attribute="betriebsstunden_grobstaubfilter",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="coarse_dust_filter_service_life",
        translation_key="coarse_dust_filter_service_life",
        component="coarse_dust_filter",
        attribute="grobstaubfilter_standzeit",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="coarse_dust_filter_maximum_conveyed_volume",
        translation_key="coarse_dust_filter_maximum_conveyed_volume",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="coarse_dust_filter",
        attribute="grobstaubfilter_max_foerdervolume",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        device_class=SensorDeviceClass.VOLUME,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_cooling_off",
        translation_key="outdoor_air_temperature_cooling_off",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="cooling",
        attribute="aussenluft_temp_kuehlung_aus",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="outdoor_air_temperature_cooling_on",
        translation_key="outdoor_air_temperature_cooling_on",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="cooling",
        attribute="aussenluft_temp_kuehlung_ein",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="fan_level_reduction",
        translation_key="fan_level_reduction",
        component="ventilation",
        attribute="absenkung_aktive_luefterstufe",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="shading_operating_hours",
        translation_key="shading_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_beschattung",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="frost_protection_operating_hours",
        translation_key="frost_protection_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_frostschutzeinrichtung",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="heating_stage_1_operating_hours",
        translation_key="heating_stage_operating_hours",
        translation_placeholders={"stage": "1"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_heizstufe1",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="heating_stage_2_operating_hours",
        translation_key="heating_stage_operating_hours",
        translation_placeholders={"stage": "2"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_heizstufe2",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="fan_level_0_operating_hours",
        translation_key="fan_level_operating_hours",
        translation_placeholders={"level": "0"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_luefterstufe0",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="fan_level_1_operating_hours",
        translation_key="fan_level_operating_hours",
        translation_placeholders={"level": "1"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_luefterstufe1",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="fan_level_2_operating_hours",
        translation_key="fan_level_operating_hours",
        translation_placeholders={"level": "2"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_luefterstufe2",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="fan_level_3_operating_hours",
        translation_key="fan_level_operating_hours",
        translation_placeholders={"level": "3"},
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="betriebsstunden_luefterstufe3",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="total_conveyed_air_volume",
        translation_key="total_conveyed_air_volume",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="befoerderte_kubikmeter",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="conveyed_air_volume_since_filter_change",
        translation_key="conveyed_air_volume_since_filter_change",
        component="ventilation",
        attribute="befoerderte_luftmenge_seit_filterwechsel",
        native_unit_of_measurement=UnitOfVolume.CUBIC_METERS,
        device_class=SensorDeviceClass.VOLUME,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="target_extract_airflow",
        translation_key="target_extract_airflow",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="soll_volumenstrom_abluft",
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="target_supply_airflow",
        translation_key="target_supply_airflow",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="ventilation",
        attribute="soll_volumenstrom_zuluft",
        native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="supply_and_extract_airflow_balance",
        translation_key="supply_and_extract_airflow_balance",
        component="ventilation",
        attribute="volumenstrombalance_zuluftabluft",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="room_air_temperature",
        translation_key="room_air_temperature",
        component="room_temperature",
        attribute="temp_raumluft",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="room_temperature_shading",
        translation_key="room_temperature_shading",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="room_temperature",
        attribute="raum_temp_beschattung",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="supply_air_fan_actual_speed",
        translation_key="supply_air_fan_actual_speed",
        component="fans",
        attribute="ist_ventilator_zuluft",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="extract_air_fan_actual_speed",
        translation_key="extract_air_fan_actual_speed",
        component="fans",
        attribute="ist_ventilator_abluft",
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="extract_air_fan_operating_hours",
        translation_key="extract_air_fan_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="fans",
        attribute="betriebsstunden_abluftventilator",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="supply_air_fan_operating_hours",
        translation_key="supply_air_fan_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="fans",
        attribute="betriebsstunden_zuluftventilator",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="maximum_permissible_extract_air_fan_speed",
        translation_key="maximum_permissible_extract_air_fan_speed",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="fans",
        attribute="max_permissible_exhaust_air_fan_speed",
        native_unit_of_measurement="1/min",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="maximum_permissible_supply_air_fan_speed",
        translation_key="maximum_permissible_supply_air_fan_speed",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="fans",
        attribute="max_permissible_supply_air_fan_speed",
        native_unit_of_measurement="1/min",
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="evaporator_coil_temperature",
        translation_key="evaporator_coil_temperature",
        component="heat_pump",
        attribute="wp_verdamperregister",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="compressor_motor_operating_hours",
        translation_key="compressor_motor_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="heat_pump",
        attribute="wp_betriebsstunden_kompressormotor",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="liquid_refrigerant_solenoid_valve_operating_hours",
        translation_key="liquid_refrigerant_solenoid_valve_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="heat_pump",
        attribute="wp_betriebsstunden_magnetventil_fluessiggas",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="hot_gas_solenoid_valve_operating_hours",
        translation_key="hot_gas_solenoid_valve_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="heat_pump",
        attribute="wp_betriebsstunden_magnetventil_heissgas",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="air_condenser_solenoid_valve_operating_hours",
        translation_key="air_condenser_solenoid_valve_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="heat_pump",
        attribute="wp_betriebsstunden_magnetventil_luftkondensator",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    AerosmartSensorEntityDescription(
        key="heat_pump_status",
        translation_key="heat_pump_status",
        component="heat_pump",
        attribute="wp_status",
        device_class=SensorDeviceClass.ENUM,
        options=list(HEAT_PUMP_STATUS_OPTIONS.values()),
        enum_options=HEAT_PUMP_STATUS_OPTIONS,
    ),
    AerosmartSensorEntityDescription(
        key="hot_water_tank_upper_temperature",
        translation_key="hot_water_tank_upper_temperature",
        component="hot_water_heat_pump",
        attribute="warmwasser_speicher_oben",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="hot_water_heat_pump_temperature",
        translation_key="hot_water_heat_pump_temperature",
        component="hot_water_heat_pump",
        attribute="warmwasser_warmepumpe",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="temporary_boiler_temperature",
        translation_key="temporary_boiler_temperature",
        component="hot_water_heat_pump",
        attribute="wp_vorruebergehende_boilertemperatur",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="domestic_hot_water_temperature_space_heating_lockout",
        translation_key="domestic_hot_water_temperature_space_heating_lockout",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="hot_water_heat_pump",
        attribute="wp_brauchwasser_temp_raumheizungssperre",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    AerosmartSensorEntityDescription(
        key="electric_heating_element_operating_hours",
        translation_key="electric_heating_element_operating_hours",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        component="hot_water_heat_pump",
        attribute="wp_betriebsstunden_elektroheizstab",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AerosmartConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up aerosmart sensors."""
    runtime = entry.runtime_data
    entities: list[SensorEntity] = [
        AerosmartSensor(runtime.coordinator_for(description.component), description)
        for description in SENSOR_DESCRIPTIONS
    ]
    entities.extend(
        (
            AerosmartHeatPumpStatusEnd(
                runtime.readings, HEAT_PUMP_STATUS_END_DESCRIPTION
            ),
        )
    )
    async_add_entities(entities)


class AerosmartSensor(AerosmartEntity, SensorEntity):
    """An aerosmart sensor entity backed by a single register."""

    entity_description: AerosmartSensorEntityDescription

    @property
    @override
    def native_value(self) -> float | int | str | None:
        """Return the register's current value."""
        component = getattr(self.coordinator.device, self.entity_description.component)
        value = getattr(component, self.entity_description.attribute)
        if value is None:
            return None
        if self.entity_description.enum_options is not None:
            return self.entity_description.enum_options.get(int(value))
        return cast(
            float | int,
            value,
        )


class AerosmartHeatPumpStatusEnd(AerosmartEntity, SensorEntity):
    """Expose the expected end of the current heat-pump status."""

    entity_description: AerosmartSensorEntityDescription

    def __init__(
        self,
        coordinator: AerosmartCoordinator,
        entity_description: AerosmartSensorEntityDescription,
    ) -> None:
        """Initialize the status end sensor."""
        super().__init__(coordinator, entity_description)
        self._last_status = coordinator.device.heat_pump.wp_status
        self._reset_status_end_filter()

    @staticmethod
    def _calculate_status_end(sampled_at: datetime, seconds: int) -> datetime:
        """Calculate the expected end of the current status."""
        return sampled_at + timedelta(seconds=seconds)

    def _reset_status_end_filter(self) -> None:
        """Reset the filter after the countdown stops or becomes invalid."""
        self._get_status_end = ignore_variance(
            self._calculate_status_end,
            ignored_variance=READINGS_SCAN_INTERVAL,
        )

    @property
    @override
    def native_value(self) -> datetime | None:
        """Calculate the end from the last successful poll and its countdown."""
        sampled_at = self.coordinator.last_update_success_time
        heat_pump = self.coordinator.device.heat_pump
        status = heat_pump.wp_status
        if status != self._last_status:
            self._last_status = status
            self._reset_status_end_filter()
        seconds = heat_pump.wp_status_restlaufzeit
        if sampled_at is None or seconds is None or not 0 < seconds <= 3600:
            self._reset_status_end_filter()
            return None
        status_end = self._get_status_end(sampled_at, seconds)
        if status_end <= sampled_at:
            self._reset_status_end_filter()
            status_end = self._get_status_end(sampled_at, seconds)
        return status_end
