"""Matter sensors."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NamedTuple, Self, cast, override

from chip.clusters import Objects as clusters
from chip.clusters.ClusterObjects import ClusterAttributeDescriptor
from chip.clusters.Types import Nullable, NullValue
from matter_server.client.models import device_types
from matter_server.common.custom_clusters import (
    AqaraAmbientSensingConfigurationCluster,
    AqaraAmbientSensingUnionCluster,
    DraftElectricalMeasurementCluster,
    EveCluster,
    IkeaValveCalibrationCluster,
    NeoCluster,
    ThirdRealityMeteringCluster,
)

from homeassistant.components.sensor import (
    DEVICE_CLASS_UNITS,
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
    REVOLUTIONS_PER_MINUTE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    Platform,
    UnitOfApparentPower,
    UnitOfDensity,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfReactivePower,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util, slugify

from .const import (
    CONCENTRATION_BECQUERELS_PER_CUBIC_METER,
    LOGGER,
    MATTER_2000_TO_UNIX_EPOCH_OFFSET,
)
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry
from .models import MatterDiscoverySchema

# Seconds by which a new periodic energy period may overlap the counted one and
# still count as a new period. A heuristic for devices that stamp a period's end
# when they report it; it matches the longest report delay the spec allows
# (Matter 1.5.1, 2.12.6.4).
PERIODIC_ENERGY_OVERLAP_TOLERANCE = 60

# A tariff can address several numbered switches, only this one is exposed
AUXILIARY_LOAD_SWITCH_NUMBER = 1

AIR_QUALITY_MAP = {
    clusters.AirQuality.Enums.AirQualityEnum.kExtremelyPoor: "extremely_poor",
    clusters.AirQuality.Enums.AirQualityEnum.kVeryPoor: "very_poor",
    clusters.AirQuality.Enums.AirQualityEnum.kPoor: "poor",
    clusters.AirQuality.Enums.AirQualityEnum.kFair: "fair",
    clusters.AirQuality.Enums.AirQualityEnum.kGood: "good",
    clusters.AirQuality.Enums.AirQualityEnum.kModerate: "moderate",
    clusters.AirQuality.Enums.AirQualityEnum.kUnknown: None,
    clusters.AirQuality.Enums.AirQualityEnum.kUnknownEnumValue: None,
}

AUXILIARY_LOAD_SETTING_MAP = {
    clusters.CommodityTariff.Enums.AuxiliaryLoadSettingEnum.kOff: "off",
    clusters.CommodityTariff.Enums.AuxiliaryLoadSettingEnum.kOn: "on",
    clusters.CommodityTariff.Enums.AuxiliaryLoadSettingEnum.kNone: "not_required",
    clusters.CommodityTariff.Enums.AuxiliaryLoadSettingEnum.kUnknownEnumValue: None,
}

# Currency codes (ISO 4217 numeric -> alphabetic), covering all active currencies.
# See https://en.wikipedia.org/wiki/ISO_4217#Active_codes for the full list.
COMMODITY_PRICE_CURRENCY_MAP = {
    8: "ALL",
    12: "DZD",
    32: "ARS",
    36: "AUD",
    44: "BSD",
    48: "BHD",
    50: "BDT",
    51: "AMD",
    52: "BBD",
    60: "BMD",
    64: "BTN",
    68: "BOB",
    72: "BWP",
    84: "BZD",
    90: "SBD",
    96: "BND",
    104: "MMK",
    108: "BIF",
    116: "KHR",
    124: "CAD",
    132: "CVE",
    136: "KYD",
    144: "LKR",
    152: "CLP",
    156: "CNY",
    170: "COP",
    174: "KMF",
    188: "CRC",
    191: "HRK",
    192: "CUP",
    203: "CZK",
    208: "DKK",
    214: "DOP",
    222: "SVC",
    230: "ETB",
    232: "ERN",
    238: "FKP",
    242: "FJD",
    262: "DJF",
    270: "GMD",
    292: "GIP",
    320: "GTQ",
    324: "GNF",
    328: "GYD",
    332: "HTG",
    340: "HNL",
    344: "HKD",
    348: "HUF",
    352: "ISK",
    356: "INR",
    360: "IDR",
    364: "IRR",
    368: "IQD",
    376: "ILS",
    388: "JMD",
    392: "JPY",
    398: "KZT",
    400: "JOD",
    404: "KES",
    408: "KPW",
    410: "KRW",
    414: "KWD",
    417: "KGS",
    418: "LAK",
    422: "LBP",
    426: "LSL",
    430: "LRD",
    434: "LYD",
    446: "MOP",
    454: "MWK",
    458: "MYR",
    462: "MVR",
    480: "MUR",
    484: "MXN",
    496: "MNT",
    498: "MDL",
    504: "MAD",
    512: "OMR",
    516: "NAD",
    524: "NPR",
    532: "ANG",
    533: "AWG",
    548: "VUV",
    554: "NZD",
    558: "NIO",
    566: "NGN",
    578: "NOK",
    586: "PKR",
    590: "PAB",
    598: "PGK",
    600: "PYG",
    604: "PEN",
    608: "PHP",
    634: "QAR",
    643: "RUB",
    646: "RWF",
    654: "SHP",
    682: "SAR",
    690: "SCR",
    694: "SLL",
    702: "SGD",
    704: "VND",
    706: "SOS",
    710: "ZAR",  # codespell:ignore zar
    728: "SSP",
    748: "SZL",
    752: "SEK",
    756: "CHF",
    760: "SYP",
    764: "THB",
    776: "TOP",
    780: "TTD",
    784: "AED",
    788: "TND",
    800: "UGX",
    807: "MKD",
    818: "EGP",
    826: "GBP",
    834: "TZS",
    840: "USD",
    858: "UYU",
    860: "UZS",
    882: "WST",
    886: "YER",
    901: "TWD",
    925: "SLE",
    926: "VED",
    928: "VES",
    929: "MRU",
    930: "STN",
    931: "CUC",
    932: "ZWL",
    933: "BYN",
    934: "TMT",
    936: "GHS",
    938: "SDG",
    941: "RSD",
    943: "MZN",
    944: "AZN",
    946: "RON",
    949: "TRY",
    950: "XAF",
    951: "XCD",
    952: "XOF",
    953: "XPF",
    967: "ZMW",
    968: "SRD",
    969: "MGA",
    971: "AFN",
    972: "TJS",
    973: "AOA",
    975: "BGN",
    976: "CDF",
    977: "BAM",
    978: "EUR",
    980: "UAH",
    981: "GEL",
    985: "PLN",
    986: "BRL",
}

COMMODITY_PRICE_TARIFF_UNIT_MAP = {
    clusters.Globals.Enums.TariffUnitEnum.kKVAh: "kVAh",
    clusters.Globals.Enums.TariffUnitEnum.kKWh: "kWh",
    clusters.Globals.Enums.TariffUnitEnum.kUnknownEnumValue: None,
}

CONTAMINATION_STATE_MAP = {
    clusters.SmokeCoAlarm.Enums.ContaminationStateEnum.kNormal: "normal",
    clusters.SmokeCoAlarm.Enums.ContaminationStateEnum.kLow: "low",
    clusters.SmokeCoAlarm.Enums.ContaminationStateEnum.kWarning: "warning",
    clusters.SmokeCoAlarm.Enums.ContaminationStateEnum.kCritical: "critical",
}

_tvoc = clusters.TotalVolatileOrganicCompoundsConcentrationMeasurement
CONCENTRATION_LEVEL_MAP = {
    # enum with known Concentration Level values which we can translate
    _tvoc.Enums.LevelValueEnum.kUnknown: None,
    _tvoc.Enums.LevelValueEnum.kLow: "low",
    _tvoc.Enums.LevelValueEnum.kMedium: "medium",
    _tvoc.Enums.LevelValueEnum.kHigh: "high",
    _tvoc.Enums.LevelValueEnum.kCritical: "critical",
    _tvoc.Enums.LevelValueEnum.kUnknownEnumValue: None,
}

CARBON_INTENSITY_GRAMS_PER_KILOWATT_HOUR = "gCO2eq/kWh"

_carbon_level = clusters.ElectricalGridConditions.Enums.ThreeLevelEnum
CARBON_LEVEL_MAP = {
    # enum with known Carbon Level values which we can translate
    _carbon_level.kLow: "low",
    _carbon_level.kMedium: "medium",
    _carbon_level.kHigh: "high",
    _carbon_level.kUnknownEnumValue: None,
}

EVE_CLUSTER_WEATHER_MAP = {
    # enum with known Weather state values which we can translate
    1: "sunny",
    3: "cloudy",
    6: "rainy",
    14: "stormy",
}

METER_TYPE_MAP = {
    0: "utility",
    1: "private",
    2: "generic",
}

OPERATIONAL_STATE_MAP = {
    # enum with known Operation state values which we can translate
    clusters.OperationalState.Enums.OperationalStateEnum.kStopped: "stopped",
    clusters.OperationalState.Enums.OperationalStateEnum.kRunning: "running",
    clusters.OperationalState.Enums.OperationalStateEnum.kPaused: "paused",
    clusters.OperationalState.Enums.OperationalStateEnum.kError: "error",
}

_op_err = clusters.OperationalState.Enums.ErrorStateEnum
OPERATIONAL_STATE_ERROR_MAP = {
    # enum with known Error state values which we can translate
    _op_err.kNoError: "no_error",
    _op_err.kUnableToStartOrResume: "unable_to_start_or_resume",
    _op_err.kUnableToCompleteOperation: ("unable_to_complete_operation"),
    _op_err.kCommandInvalidInState: "command_invalid_in_state",
}

_rvc_op = clusters.RvcOperationalState.Enums.OperationalStateEnum
RVC_OPERATIONAL_STATE_MAP = {
    # enum with known Operation state values which we can translate
    **OPERATIONAL_STATE_MAP,
    _rvc_op.kSeekingCharger: "seeking_charger",
    _rvc_op.kCharging: "charging",
    _rvc_op.kDocked: "docked",
}

_rvc_err = clusters.RvcOperationalState.Enums.ErrorStateEnum
RVC_OPERATIONAL_STATE_ERROR_MAP = {
    # enum with known Error state values which we can translate
    _rvc_err.kNoError: "no_error",
    _rvc_err.kUnableToStartOrResume: "unable_to_start_or_resume",
    _rvc_err.kUnableToCompleteOperation: ("unable_to_complete_operation"),
    _rvc_err.kCommandInvalidInState: "command_invalid_in_state",
    _rvc_err.kFailedToFindChargingDock: ("failed_to_find_charging_dock"),
    _rvc_err.kStuck: "stuck",
    _rvc_err.kDustBinMissing: "dust_bin_missing",
    _rvc_err.kDustBinFull: "dust_bin_full",
    _rvc_err.kWaterTankEmpty: "water_tank_empty",
    _rvc_err.kWaterTankMissing: "water_tank_missing",
    _rvc_err.kWaterTankLidOpen: "water_tank_lid_open",
    _rvc_err.kMopCleaningPadMissing: "mop_cleaning_pad_missing",
    _rvc_err.kLowBattery: "low_battery",
    _rvc_err.kCannotReachTargetArea: "cannot_reach_target_area",
    _rvc_err.kDirtyWaterTankFull: "dirty_water_tank_full",
    _rvc_err.kDirtyWaterTankMissing: "dirty_water_tank_missing",
    _rvc_err.kWheelsJammed: "wheels_jammed",
    _rvc_err.kBrushJammed: "brush_jammed",
    _rvc_err.kNavigationSensorObscured: ("navigation_sensor_obscured"),
}

SETPOINT_CHANGE_SOURCE_MAP = {
    clusters.Thermostat.Enums.SetpointChangeSourceEnum.kManual: "manual",
    clusters.Thermostat.Enums.SetpointChangeSourceEnum.kSchedule: "schedule",
    clusters.Thermostat.Enums.SetpointChangeSourceEnum.kExternal: "external",
    clusters.Thermostat.Enums.SetpointChangeSourceEnum.kUnknownEnumValue: None,
}

THREAD_ROUTING_ROLE_MAP = {
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kUnspecified: "unspecified",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kUnassigned: "unassigned",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kSleepyEndDevice: "sleepy_end_device",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kEndDevice: "end_device",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kReed: "reed",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kRouter: "router",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kLeader: "leader",
    clusters.ThreadNetworkDiagnostics.Enums.RoutingRoleEnum.kUnknownEnumValue: "unknown",
}

ETHERNET_PHY_RATE_MAP = {
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate10M: "10m",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate100M: "100m",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate1G: "1g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate25g: "2_5g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate5G: "5g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate10G: "10g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate40G: "40g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate100G: "100g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate200G: "200g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kRate400G: "400g",
    clusters.EthernetNetworkDiagnostics.Enums.PHYRateEnum.kUnknownEnumValue: "unknown",
}

BOOT_REASON_MAP = {
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kUnspecified: "unspecified",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kPowerOnReboot: "power_on_reboot",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kBrownOutReset: "brown_out_reset",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kSoftwareWatchdogReset: "software_watchdog_reset",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kHardwareWatchdogReset: "hardware_watchdog_reset",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kSoftwareUpdateCompleted: "software_update_completed",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kSoftwareReset: "software_reset",
    clusters.GeneralDiagnostics.Enums.BootReasonEnum.kUnknownEnumValue: None,
}

# The client models the IKEA ValveCalibration enum8 attributes as plain integers.
IKEA_VALVE_CALIBRATION_STATUS_MAP = {
    0: "not_calibrated",
    1: "in_progress",
    2: "calibrated",
}

BOOST_STATE_MAP = {
    clusters.WaterHeaterManagement.Enums.BoostStateEnum.kInactive: "inactive",
    clusters.WaterHeaterManagement.Enums.BoostStateEnum.kActive: "active",
    clusters.WaterHeaterManagement.Enums.BoostStateEnum.kUnknownEnumValue: None,
}

CHARGE_STATE_MAP = {
    clusters.PowerSource.Enums.BatChargeStateEnum.kUnknown: None,
    clusters.PowerSource.Enums.BatChargeStateEnum.kIsNotCharging: "not_charging",
    clusters.PowerSource.Enums.BatChargeStateEnum.kIsCharging: "charging",
    clusters.PowerSource.Enums.BatChargeStateEnum.kIsAtFullCharge: "full_charge",
    clusters.PowerSource.Enums.BatChargeStateEnum.kUnknownEnumValue: None,
}

DEM_OPT_OUT_STATE_MAP = {
    clusters.DeviceEnergyManagement.Enums.OptOutStateEnum.kNoOptOut: "no_opt_out",
    clusters.DeviceEnergyManagement.Enums.OptOutStateEnum.kLocalOptOut: "local_opt_out",
    clusters.DeviceEnergyManagement.Enums.OptOutStateEnum.kGridOptOut: "grid_opt_out",
    clusters.DeviceEnergyManagement.Enums.OptOutStateEnum.kOptOut: "opt_out",
}

ESA_STATE_MAP = {
    clusters.DeviceEnergyManagement.Enums.ESAStateEnum.kOffline: "offline",
    clusters.DeviceEnergyManagement.Enums.ESAStateEnum.kOnline: "online",
    clusters.DeviceEnergyManagement.Enums.ESAStateEnum.kFault: "fault",
    clusters.DeviceEnergyManagement.Enums.ESAStateEnum.kPowerAdjustActive: (
        "power_adjust_active"
    ),
    clusters.DeviceEnergyManagement.Enums.ESAStateEnum.kPaused: "paused",
}

EVSE_FAULT_STATE_MAP = {
    clusters.EnergyEvse.Enums.FaultStateEnum.kNoError: "no_error",
    clusters.EnergyEvse.Enums.FaultStateEnum.kMeterFailure: "meter_failure",
    clusters.EnergyEvse.Enums.FaultStateEnum.kOverVoltage: "over_voltage",
    clusters.EnergyEvse.Enums.FaultStateEnum.kUnderVoltage: "under_voltage",
    clusters.EnergyEvse.Enums.FaultStateEnum.kOverCurrent: "over_current",
    clusters.EnergyEvse.Enums.FaultStateEnum.kContactWetFailure: "contact_wet_failure",
    clusters.EnergyEvse.Enums.FaultStateEnum.kContactDryFailure: "contact_dry_failure",
    clusters.EnergyEvse.Enums.FaultStateEnum.kPowerLoss: "power_loss",
    clusters.EnergyEvse.Enums.FaultStateEnum.kPowerQuality: "power_quality",
    clusters.EnergyEvse.Enums.FaultStateEnum.kPilotShortCircuit: "pilot_short_circuit",
    clusters.EnergyEvse.Enums.FaultStateEnum.kEmergencyStop: "emergency_stop",
    clusters.EnergyEvse.Enums.FaultStateEnum.kEVDisconnected: "ev_disconnected",
    clusters.EnergyEvse.Enums.FaultStateEnum.kWrongPowerSupply: "wrong_power_supply",
    clusters.EnergyEvse.Enums.FaultStateEnum.kLiveNeutralSwap: "live_neutral_swap",
    clusters.EnergyEvse.Enums.FaultStateEnum.kOverTemperature: "over_temperature",
    clusters.EnergyEvse.Enums.FaultStateEnum.kOther: "other",
}

_pump_ctrl = clusters.PumpConfigurationAndControl.Enums.ControlModeEnum
PUMP_CONTROL_MODE_MAP = {
    _pump_ctrl.kConstantSpeed: "constant_speed",
    _pump_ctrl.kConstantPressure: "constant_pressure",
    _pump_ctrl.kProportionalPressure: "proportional_pressure",
    _pump_ctrl.kConstantFlow: "constant_flow",
    _pump_ctrl.kConstantTemperature: "constant_temperature",
    _pump_ctrl.kAutomatic: "automatic",
    _pump_ctrl.kUnknownEnumValue: None,
}

type ConcentrationMeasurementCluster = (
    clusters.CarbonDioxideConcentrationMeasurement
    | clusters.CarbonMonoxideConcentrationMeasurement
    | clusters.NitrogenDioxideConcentrationMeasurement
    | clusters.OzoneConcentrationMeasurement
    | clusters.Pm1ConcentrationMeasurement
    | clusters.Pm25ConcentrationMeasurement
    | clusters.Pm10ConcentrationMeasurement
    | clusters.RadonConcentrationMeasurement
    | clusters.TotalVolatileOrganicCompoundsConcentrationMeasurement
)

# Every concentration measurement cluster defines the same MeasurementUnitEnum members.
_mu = clusters.CarbonDioxideConcentrationMeasurement.Enums.MeasurementUnitEnum
MEASUREMENT_UNIT_MAP: dict[int, str] = {
    _mu.kPpm: UnitOfRatio.PARTS_PER_MILLION,
    _mu.kPpb: UnitOfRatio.PARTS_PER_BILLION,
    # kPpt (parts per trillion) - no HA constant
    _mu.kMgm3: UnitOfDensity.MILLIGRAMS_PER_CUBIC_METER,
    _mu.kUgm3: UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
    # kNgm3 (nanograms/m³) - no HA constant
    # kPm3 (parts/m³) - deprecated HA unit, no replacement
    _mu.kBqm3: CONCENTRATION_BECQUERELS_PER_CUBIC_METER,
}

TVOC_DEVICE_CLASS_MAP: dict[int, SensorDeviceClass] = {
    _mu.kPpm: SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
    _mu.kPpb: SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
    _mu.kMgm3: SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
    _mu.kUgm3: SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS,
}

HUMIDITY_SCALING_FACTOR = 100
TEMPERATURE_SCALING_FACTOR = 100

AQARA_INSTALL_STATUS_MAP = {
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kLevelFacingUp: "level_facing_up",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kLevelTiltedFacingUp: "level_tilted_facing_up",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kLevelReverseTiltedFacingUp: "level_reverse_tilted_facing_up",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kSideFacingForward: "side_facing_forward",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kSideReverseFacingForward: "side_reverse_facing_forward",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kTopFacingDown: "top_facing_down",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kTiltedFacingDown: "tilted_facing_down",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kReverseTiltedFacingDown: "reverse_tilted_facing_down",
    AqaraAmbientSensingConfigurationCluster.Enums.InstallStatusEnum.kInvalid: "invalid",
}


def matter_epoch_seconds_to_utc(x: int | None) -> datetime | None:
    """Convert Matter epoch seconds (since 2000-01-01) to UTC datetime.

    Returns None for non-positive or None values (represents unknown/absent).
    """
    if x is None or x <= 0:
        return None
    return dt_util.utc_from_timestamp(x + MATTER_2000_TO_UNIX_EPOCH_OFFSET)


def matter_epoch_microseconds_to_utc(x: int | None) -> datetime | None:
    """Convert Matter epoch microseconds (since 2000-01-01) to UTC datetime.

    The value is in microseconds; convert to seconds before applying offset.
    Returns None for non-positive or None values.
    """
    if x is None or x <= 0:
        return None
    seconds = x // 1_000_000
    return dt_util.utc_from_timestamp(seconds + MATTER_2000_TO_UNIX_EPOCH_OFFSET)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter sensors from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.SENSOR, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterSensorEntityDescription(SensorEntityDescription, MatterEntityDescription):
    """Describe Matter sensor entities."""


@dataclass(frozen=True, kw_only=True)
class MatterListSensorEntityDescription(MatterSensorEntityDescription):
    """Describe Matter sensor entities from MatterListSensor."""

    # list attribute: the attribute descriptor to get the list
    # of values (= list of strings)
    list_attribute: type[ClusterAttributeDescriptor]


@dataclass(frozen=True, kw_only=True)
class MatterOperationalStateSensorEntityDescription(MatterSensorEntityDescription):
    """Describe Matter sensor entities from Matter OperationalState objects."""

    # list attribute: the attribute descriptor to get the list
    # of values (= list of structs)
    # needs to be set for handling OperationalState not on the
    # OperationalState cluster, but
    # on one of its derived clusters (e.g. RvcOperationalState)
    state_list_attribute: type[ClusterAttributeDescriptor] = (
        clusters.OperationalState.Attributes.OperationalStateList
    )
    state_attribute: type[ClusterAttributeDescriptor] = (
        clusters.OperationalState.Attributes.OperationalState
    )
    state_map: dict[int, str] = field(default_factory=lambda: OPERATIONAL_STATE_MAP)


class MatterSensor(MatterEntity, SensorEntity):
    """Representation of a Matter sensor."""

    entity_description: MatterSensorEntityDescription

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value: Nullable | float | None
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value in (None, NullValue):
            value = None
        elif value_convert := self.entity_description.device_to_ha:
            value = value_convert(value)
        self._attr_native_value = value


class PeriodStart(NamedTuple):
    """Start of a measurement period: UTC timestamp and/or system time."""

    timestamp: int | None
    systime: int | None

    def same_period(self, other: PeriodStart) -> bool:
        """Return if both starts are of the same period, using the fields both have."""
        if self.timestamp is not None and other.timestamp is not None:
            return self.timestamp == other.timestamp
        return self.systime is not None and self.systime == other.systime


@dataclass
class MatterPeriodicEnergyExtraStoredData(SensorExtraStoredData):
    """Extra stored data of a periodic energy sensor."""

    period_start: PeriodStart | None
    # UTC end (Matter epoch seconds) of the counted period, the latest reported
    period_end: int | None
    last_reset: datetime | None

    @override
    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored data."""
        return {
            **super().as_dict(),
            "period_start": list(self.period_start) if self.period_start else None,
            "period_end": self.period_end,
            "last_reset": self.last_reset.isoformat() if self.last_reset else None,
        }

    @classmethod
    @override
    def from_dict(cls, restored: dict[str, Any]) -> Self | None:
        """Initialize the stored data from a dict."""
        if (extra := SensorExtraStoredData.from_dict(restored)) is None:
            return None
        start = restored.get("period_start")
        end = restored.get("period_end")
        last_reset = restored.get("last_reset")
        return cls(
            extra.native_value,
            extra.native_unit_of_measurement,
            PeriodStart(*start)
            if isinstance(start, list)
            and len(start) == 2
            and all(item is None or _is_int(item) for item in start)
            else None,
            end if _is_int(end) else None,
            dt_util.parse_datetime(last_reset) if isinstance(last_reset, str) else None,
        )


def _is_int(value: Any) -> bool:
    """Return if a stored value is an integer (and not a bool)."""
    return isinstance(value, int) and not isinstance(value, bool)


class MatterPeriodicEnergySensor(MatterSensor, RestoreSensor):
    """Representation of a Matter periodic energy sensor.

    Each period starts a new cycle, with last_reset at the start of the period.
    A period that overlaps the counted one (Matter 1.5.1, 2.12.4.4) is ignored,
    so its energy is not counted again.
    """

    _period_start: PeriodStart | None = None
    _period_end: int | None = None

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value in (None, NullValue):
            self._attr_native_value = None
            return
        # Matter epoch 0 or less means no timestamp (as in matter_epoch_seconds_to_utc)
        start_timestamp = (
            value.startTimestamp
            if value.startTimestamp is not None and value.startTimestamp > 0
            else None
        )
        if start_timestamp is None and value.startSystime is None:
            self._attr_native_value = None
            return
        end_timestamp = _plausible_end_timestamp(value.endTimestamp)
        period_start = PeriodStart(start_timestamp, value.startSystime)
        if self._period_start is not None and period_start.same_period(
            self._period_start
        ):
            # same period: keep the start fields an earlier report gave
            period_start = PeriodStart(
                self._period_start.timestamp
                if period_start.timestamp is None
                else period_start.timestamp,
                self._period_start.systime
                if period_start.systime is None
                else period_start.systime,
            )
            if end_timestamp is not None:
                self._period_end = max(end_timestamp, self._period_end or 0)
        elif self._overlaps_counted_period(start_timestamp, end_timestamp):
            LOGGER.debug(
                "Ignoring periodic energy of %s: its period overlaps the one "
                "counted last",
                self.entity_id,
            )
            return
        else:
            self._attr_last_reset = _period_start_utc(value)
            self._period_end = end_timestamp
        self._period_start = period_start
        self._attr_native_value = value.energy

    @override
    async def async_added_to_hass(self) -> None:
        """Restore the counted period, so a restart does not count it again."""
        await super().async_added_to_hass()
        if (
            (restored := await self.async_get_last_extra_data()) is None
            or (
                data := MatterPeriodicEnergyExtraStoredData.from_dict(
                    restored.as_dict()
                )
            )
            is None
            or data.period_start is None
            or data.last_reset is None
        ):
            return
        self._period_start = data.period_start
        self._period_end = data.period_end
        self._attr_last_reset = data.last_reset
        # Kept if the device's current report overlaps the restored period
        self._attr_native_value = data.native_value
        self._update_from_device()

    @property
    @override
    def extra_restore_state_data(self) -> MatterPeriodicEnergyExtraStoredData:
        """Return the counted period for restoration."""
        return MatterPeriodicEnergyExtraStoredData(
            self.native_value,
            self.native_unit_of_measurement,
            self._period_start,
            self._period_end,
            self.last_reset,
        )

    def _overlaps_counted_period(self, start: int | None, end: int | None) -> bool:
        """Return if a new period overlaps the counted one.

        Only UTC timestamps are compared, as system times can look like an
        overlap after a reboot. A period that starts where the counted one
        ended, give or take the tolerance, doesn't overlap it.
        """
        return (
            start is not None
            and end is not None
            and self._period_start is not None
            and self._period_start.timestamp is not None
            and self._period_end is not None
            and start < self._period_end - PERIODIC_ENERGY_OVERLAP_TOLERANCE
            and end > self._period_start.timestamp + PERIODIC_ENERGY_OVERLAP_TOLERANCE
        )


def _plausible_end_timestamp(end: int | None) -> int | None:
    """Return a period's EndTimestamp, or None if it is missing or in the future.

    A future end would make every later period look like an overlap.
    """
    if (end_utc := matter_epoch_seconds_to_utc(end)) is None or (
        end_utc
        > dt_util.utcnow() + timedelta(seconds=PERIODIC_ENERGY_OVERLAP_TOLERANCE)
    ):
        return None
    return end


def _period_start_utc(
    value: clusters.ElectricalEnergyMeasurement.Structs.EnergyMeasurementStruct,
) -> datetime:
    """Return the start of a period in UTC.

    Without a StartTimestamp, it is the end (EndTimestamp, else now) minus the
    length of the period in system time.
    """
    if (start := matter_epoch_seconds_to_utc(value.startTimestamp)) is not None:
        return start
    end = (
        matter_epoch_seconds_to_utc(_plausible_end_timestamp(value.endTimestamp))
        or dt_util.utcnow()
    )
    if value.startSystime is not None and value.endSystime is not None:
        end -= timedelta(milliseconds=value.endSystime - value.startSystime)
    return end


class MatterCommodityPriceSensor(MatterSensor):
    """Representation of a Matter Commodity Price sensor."""

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update commodity price from device."""
        current_price = self.get_matter_attribute_value(
            clusters.CommodityPrice.Attributes.CurrentPrice
        )
        currency = self.get_matter_attribute_value(
            clusters.CommodityPrice.Attributes.Currency
        )
        tariff_unit = self.get_matter_attribute_value(
            clusters.CommodityPrice.Attributes.TariffUnit
        )

        # Currency contains the decimal scaling information.
        # Without it, the price cannot be converted reliably.
        if currency in (None, NullValue):
            self._attr_native_value = None
            self._attr_native_unit_of_measurement = None
            return

        currency_name = COMMODITY_PRICE_CURRENCY_MAP.get(currency.currency)
        tariff_name = COMMODITY_PRICE_TARIFF_UNIT_MAP.get(tariff_unit)

        # Only expose a unit when both mappings are known.
        self._attr_native_unit_of_measurement = (
            f"{currency_name}/{tariff_name}"
            if currency_name is not None and tariff_name is not None
            else None
        )

        # A null CurrentPrice, or one without Price, means the current price
        # is unknown or cannot be determined (Matter spec §9.9.6.3).
        if current_price in (None, NullValue) or current_price.price is None:
            self._attr_native_value = None
            return

        self._attr_native_value = current_price.price / (10**currency.decimalPoints)


class MatterAuxiliaryLoadSensor(MatterSensor):
    """Representation of the state a tariff requires for an auxiliary load switch."""

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update required auxiliary load state from device."""
        self._attr_native_value = None
        components = self.get_matter_attribute_value(
            clusters.CommodityTariff.Attributes.CurrentTariffComponents
        )
        if components in (None, NullValue):
            return
        required_states = {
            component.auxiliaryLoad.requiredState
            for component in components
            if component.auxiliaryLoad is not None
            and component.auxiliaryLoad.number == AUXILIARY_LOAD_SWITCH_NUMBER
        }
        # Components that apply at different consumption thresholds can disagree
        if len(required_states) == 1:
            self._attr_native_value = AUXILIARY_LOAD_SETTING_MAP.get(
                required_states.pop()
            )


class MatterConcentrationSensor(MatterSensor):
    """Representation of a Matter concentration measurement sensor."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize the entity."""
        super().__init__(*args, **kwargs)
        # MeasurementUnit has Fixed quality in the Matter spec.
        if (unit_value := self.matter_measurement_unit) is not None:
            self._apply_measurement_unit(unit_value)

    def _apply_measurement_unit(self, unit_value: int) -> None:
        """Set the unit of measurement from the reported MeasurementUnit."""
        if (mapped_unit := MEASUREMENT_UNIT_MAP.get(unit_value)) is None:
            return
        device_class = self.device_class
        allowed_units = (
            DEVICE_CLASS_UNITS.get(device_class) if device_class is not None else None
        )
        # A device class accepts only the units DEVICE_CLASS_UNITS lists for it.
        if allowed_units is not None and mapped_unit not in allowed_units:
            return
        self._attr_native_unit_of_measurement = mapped_unit

    @property
    def matter_measurement_unit(self) -> int | None:
        """Return the MeasurementUnit value from the device, if reported."""
        cluster: ConcentrationMeasurementCluster = self._endpoint.get_cluster(
            self._entity_info.primary_attribute.cluster_id
        )
        value: int | Nullable | None = cluster.measurementUnit
        if value in (None, NullValue):
            return None
        return value


class MatterTVOCConcentrationSensor(MatterConcentrationSensor):
    """Representation of a Matter TVOC concentration sensor."""

    @override
    def _apply_measurement_unit(self, unit_value: int) -> None:
        """Set the device class and unit from the reported MeasurementUnit."""
        # super() validates the unit against the device class.
        if (dc := TVOC_DEVICE_CLASS_MAP.get(unit_value)) is not None:
            self._attr_device_class = dc
        super()._apply_measurement_unit(unit_value)


class MatterDraftElectricalMeasurementSensor(MatterEntity, SensorEntity):
    """Matter sensor for 1.0 draft ElectricalMeasurement cluster."""

    entity_description: MatterSensorEntityDescription

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        raw_value: Nullable | float | None
        divisor: Nullable | float | None
        multiplier: Nullable | float | None

        raw_value, divisor, multiplier = (
            self.get_matter_attribute_value(self._entity_info.attributes_to_watch[0]),
            self.get_matter_attribute_value(self._entity_info.attributes_to_watch[1]),
            self.get_matter_attribute_value(self._entity_info.attributes_to_watch[2]),
        )

        for value in (divisor, multiplier):
            if value in (None, NullValue, 0):
                self._attr_native_value = None
                return

        if raw_value in (None, NullValue):
            self._attr_native_value = None
        else:
            self._attr_native_value = round(raw_value / divisor * multiplier, 2)


class MatterOperationalStateSensor(MatterSensor):
    """Representation of a sensor for Matter Operational State."""

    entity_description: MatterOperationalStateSensorEntityDescription
    states_map: dict[int, str]

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        # the operational state list is a list of the possible operational states
        # this is a dynamic list and is condition, device and manufacturer specific
        # therefore it is not possible to provide a fixed list of options
        # or to provide a mapping to a translateable string for all options
        operational_state_list = self.get_matter_attribute_value(
            self.entity_description.state_list_attribute
        )
        if TYPE_CHECKING:
            operational_state_list = cast(
                # cast to the generic OperationalStateStruct type just to help typing
                list[clusters.OperationalState.Structs.OperationalStateStruct],
                operational_state_list,
            )
        states_map: dict[int, str] = {}
        for state in operational_state_list:
            # prefer translateable (known) state from mapping,
            # fallback to the raw state label as given by the device/manufacturer
            states_map[state.operationalStateID] = (
                self.entity_description.state_map.get(
                    state.operationalStateID, slugify(state.operationalStateLabel)
                )
            )
        self.states_map = states_map
        self._attr_options = list(states_map.values())
        self._attr_native_value = states_map.get(
            self.get_matter_attribute_value(self.entity_description.state_attribute)
        )


class MatterListSensor(MatterSensor):
    """Representation of a sensor entity from Matter list from Cluster attribute(s)."""

    entity_description: MatterListSensorEntityDescription
    _attr_device_class = SensorDeviceClass.ENUM

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        self._attr_options = list_values = (
            cast(
                list[str] | None,
                self.get_matter_attribute_value(self.entity_description.list_attribute),
            )
            or []
        )
        current_value: int | None = self.get_matter_attribute_value(
            self._entity_info.primary_attribute
        )
        if current_value is None:
            self._attr_native_value = None
            return
        try:
            self._attr_native_value = list_values[current_value]
        except IndexError:
            self._attr_native_value = None


# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="TemperatureSensor",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            device_to_ha=lambda x: x / TEMPERATURE_SCALING_FACTOR,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.TemperatureMeasurement.Attributes.MeasuredValue,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PressureSensor",
            native_unit_of_measurement=UnitOfPressure.KPA,
            device_class=SensorDeviceClass.PRESSURE,
            device_to_ha=lambda x: x / 10,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PressureMeasurement.Attributes.MeasuredValue,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="FlowSensor",
            native_unit_of_measurement=UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR,
            translation_key="flow",
            device_to_ha=lambda x: x / 10,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.FlowMeasurement.Attributes.MeasuredValue,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="HumiditySensor",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            device_class=SensorDeviceClass.HUMIDITY,
            device_to_ha=lambda x: x / HUMIDITY_SCALING_FACTOR,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.RelativeHumidityMeasurement.Attributes.MeasuredValue,
        ),
        allow_multi=True,  # also used for climate entity
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="SoilMoistureSensor",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            device_class=SensorDeviceClass.MOISTURE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.SoilMeasurement.Attributes.SoilMoistureMeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="LightSensor",
            native_unit_of_measurement=LIGHT_LUX,
            device_class=SensorDeviceClass.ILLUMINANCE,
            device_to_ha=lambda x: round(pow(10, ((x - 1) / 10000)), 1),
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.IlluminanceMeasurement.Attributes.MeasuredValue,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSource",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            device_class=SensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
            # value has double precision
            device_to_ha=lambda x: int(x / 2),
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatPercentRemaining,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatVoltage",
            translation_key="battery_voltage",
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            # Battery voltages are low-voltage diagnostics; use 2 decimals in volts
            # to provide finer granularity than mains-level voltage sensors.
            suggested_display_precision=2,
            suggested_unit_of_measurement=UnitOfElectricPotential.VOLT,
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatVoltage,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatTimeRemaining",
            translation_key="battery_time_remaining",
            native_unit_of_measurement=UnitOfTime.SECONDS,
            suggested_unit_of_measurement=UnitOfTime.MINUTES,
            device_class=SensorDeviceClass.DURATION,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatTimeRemaining,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatChargeState",
            translation_key="battery_charge_state",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=[state for state in CHARGE_STATE_MAP.values() if state is not None],
            device_to_ha=CHARGE_STATE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatChargeState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatTimeToFullCharge",
            translation_key="battery_time_to_full_charge",
            native_unit_of_measurement=UnitOfTime.SECONDS,
            suggested_unit_of_measurement=UnitOfTime.MINUTES,
            device_class=SensorDeviceClass.DURATION,
            entity_category=EntityCategory.DIAGNOSTIC,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatTimeToFullCharge,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatReplacementDescription",
            translation_key="battery_replacement_description",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.PowerSource.Attributes.BatReplacementDescription,
        ),
        # Some manufacturers returns an empty string
        value_is_not="",
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PowerSourceBatQuantity",
            translation_key="battery_quantity",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PowerSource.Attributes.BatQuantity,),
        # Some devices report 0 when the value is not filled in
        value_is_not=0,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveEnergySensorWatt",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.Watt,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveEnergySensorVoltage",
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.Voltage,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveEnergySensorWattAccumulated",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.WattAccumulated,),
        absent_clusters=(clusters.ElectricalEnergyMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveEnergySensorWattCurrent",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.Current,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveThermoValvePosition",
            translation_key="valve_position",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.ValvePosition,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveWeatherPressure",
            device_class=SensorDeviceClass.PRESSURE,
            native_unit_of_measurement=UnitOfPressure.HPA,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.Pressure,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EveWeatherWeatherTrend",
            translation_key="eve_weather_trend",
            device_class=SensorDeviceClass.ENUM,
            options=[x for x in EVE_CLUSTER_WEATHER_MAP.values() if x is not None],
            device_to_ha=EVE_CLUSTER_WEATHER_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(EveCluster.Attributes.WeatherTrend,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="CarbonDioxideSensor",
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            device_class=SensorDeviceClass.CO2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.CarbonDioxideConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="TotalVolatileOrganicCompoundsSensor",
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterTVOCConcentrationSensor,
        required_attributes=(
            clusters.TotalVolatileOrganicCompoundsConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="TotalVolatileOrganicCompoundsSensorLevel",
            device_class=SensorDeviceClass.ENUM,
            translation_key="tvoc_level",
            options=[x for x in CONCENTRATION_LEVEL_MAP.values() if x is not None],
            device_to_ha=CONCENTRATION_LEVEL_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.TotalVolatileOrganicCompoundsConcentrationMeasurement.Attributes.LevelValue,
        ),
        featuremap_contains=clusters.TotalVolatileOrganicCompoundsConcentrationMeasurement.Bitmaps.Feature.kLevelIndication,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PM1Sensor",
            native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            device_class=SensorDeviceClass.PM1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.Pm1ConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PM25Sensor",
            native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            device_class=SensorDeviceClass.PM25,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.Pm25ConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PM10Sensor",
            native_unit_of_measurement=UnitOfDensity.MICROGRAMS_PER_CUBIC_METER,
            device_class=SensorDeviceClass.PM10,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.Pm10ConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="AirQuality",
            translation_key="air_quality",
            device_class=SensorDeviceClass.ENUM,
            options=[x for x in AIR_QUALITY_MAP.values() if x is not None],
            device_to_ha=AIR_QUALITY_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.AirQuality.Attributes.AirQuality,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="CarbonMonoxideSensor",
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            device_class=SensorDeviceClass.CO,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.CarbonMonoxideConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="NitrogenDioxideSensor",
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            device_class=SensorDeviceClass.NITROGEN_DIOXIDE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.NitrogenDioxideConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="OzoneConcentrationSensor",
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
            device_class=SensorDeviceClass.OZONE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.OzoneConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="RadonSensor",
            native_unit_of_measurement=CONCENTRATION_BECQUERELS_PER_CUBIC_METER,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="radon_concentration",
        ),
        entity_class=MatterConcentrationSensor,
        required_attributes=(
            clusters.RadonConcentrationMeasurement.Attributes.MeasuredValue,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="HepaFilterCondition",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="hepa_filter_condition",
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.HepaFilterMonitoring.Attributes.Condition,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ActivatedCarbonFilterCondition",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="activated_carbon_filter_condition",
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ActivatedCarbonFilterMonitoring.Attributes.Condition,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThirdRealityEnergySensorWatt",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
            device_to_ha=lambda x: x / 1000,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            ThirdRealityMeteringCluster.Attributes.InstantaneousDemand,
        ),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThirdRealityEnergySensorWattAccumulated",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
            device_to_ha=lambda x: x / 1000,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            ThirdRealityMeteringCluster.Attributes.CurrentSummationDelivered,
        ),
        absent_clusters=(clusters.ElectricalEnergyMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="NeoEnergySensorWatt",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
            device_to_ha=lambda x: x / 10,
        ),
        entity_class=MatterSensor,
        required_attributes=(NeoCluster.Attributes.Watt,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="NeoEnergySensorWattAccumulated",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            suggested_display_precision=1,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(NeoCluster.Attributes.WattAccumulated,),
        absent_clusters=(clusters.ElectricalEnergyMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="NeoEnergySensorVoltage",
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
            device_to_ha=lambda x: x / 10,
        ),
        entity_class=MatterSensor,
        required_attributes=(NeoCluster.Attributes.Voltage,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="NeoEnergySensorWattCurrent",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(NeoCluster.Attributes.Current,),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="IkeaValveCalibrationStatus",
            translation_key="valve_calibration_status",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(IKEA_VALVE_CALIBRATION_STATUS_MAP.values()),
            device_to_ha=IKEA_VALVE_CALIBRATION_STATUS_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(IkeaValveCalibrationCluster.Attributes.CalibrationStatus,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="SwitchCurrentPosition",
            state_class=SensorStateClass.MEASUREMENT,
            translation_key="switch_current_position",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.Switch.Attributes.CurrentPosition,),
        allow_multi=True,  # also used for event entity
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementWatt",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.MILLIWATT,
            suggested_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ActivePower,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementApparentPower",
            device_class=SensorDeviceClass.APPARENT_POWER,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfApparentPower.MILLIVOLT_AMPERE,
            suggested_unit_of_measurement=UnitOfApparentPower.VOLT_AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ApparentPower,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementReactivePower",
            device_class=SensorDeviceClass.REACTIVE_POWER,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfReactivePower.MILLIVOLT_AMPERE_REACTIVE,
            suggested_unit_of_measurement=UnitOfReactivePower.VOLT_AMPERE_REACTIVE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ReactivePower,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementVoltage",
            translation_key="voltage",
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            suggested_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ElectricalPowerMeasurement.Attributes.Voltage,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementRMSVoltage",
            translation_key="rms_voltage",
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
            suggested_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.RMSVoltage,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementApparentCurrent",
            translation_key="apparent_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ApparentCurrent,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementActiveCurrent",
            translation_key="active_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ActiveCurrent,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementReactiveCurrent",
            translation_key="reactive_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.ReactiveCurrent,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementRMSCurrent",
            translation_key="rms_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.RMSCurrent,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementFrequency",
            translation_key="frequency",
            device_class=SensorDeviceClass.FREQUENCY,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfFrequency.MILLIHERTZ,
            suggested_unit_of_measurement=UnitOfFrequency.HERTZ,
            suggested_display_precision=1,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ElectricalPowerMeasurement.Attributes.Frequency,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalPowerMeasurementPowerFactor",
            translation_key="power_factor",
            device_class=SensorDeviceClass.POWER_FACTOR,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
            # PowerFactor is reported as -10000 to 10000, representing -100% to 100%
            device_to_ha=lambda x: x / 100,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.ElectricalPowerMeasurement.Attributes.PowerFactor,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalEnergyMeasurementCumulativeEnergyImported",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
            # id 0 of the EnergyMeasurementStruct is the cumulative energy (in mWh)
            device_to_ha=lambda x: x.energy,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        required_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyImported,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalEnergyMeasurementCumulativeEnergyExported",
            translation_key="energy_exported",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
            # id 0 of the EnergyMeasurementStruct is the cumulative energy (in mWh)
            device_to_ha=lambda x: x.energy,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        required_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyExported,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalGridConditionsGridCarbonIntensity",
            translation_key="grid_carbon_intensity",
            native_unit_of_measurement=CARBON_INTENSITY_GRAMS_PER_KILOWATT_HOUR,
            state_class=SensorStateClass.MEASUREMENT,
            device_to_ha=lambda x: x.gridCarbonIntensity,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        allow_multi=True,
        required_attributes=(
            clusters.ElectricalGridConditions.Attributes.CurrentConditions,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalGridConditionsGridCarbonLevel",
            translation_key="grid_carbon_level",
            device_class=SensorDeviceClass.ENUM,
            options=[x for x in CARBON_LEVEL_MAP.values() if x is not None],
            device_to_ha=lambda x: CARBON_LEVEL_MAP.get(x.gridCarbonLevel),
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        allow_multi=True,
        required_attributes=(
            clusters.ElectricalGridConditions.Attributes.CurrentConditions,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalGridConditionsLocalCarbonIntensity",
            translation_key="local_carbon_intensity",
            native_unit_of_measurement=CARBON_INTENSITY_GRAMS_PER_KILOWATT_HOUR,
            state_class=SensorStateClass.MEASUREMENT,
            entity_registry_enabled_default=False,
            device_to_ha=lambda x: x.localCarbonIntensity,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        allow_multi=True,
        required_attributes=(
            clusters.ElectricalGridConditions.Attributes.CurrentConditions,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalGridConditionsLocalCarbonLevel",
            translation_key="local_carbon_level",
            device_class=SensorDeviceClass.ENUM,
            options=[x for x in CARBON_LEVEL_MAP.values() if x is not None],
            entity_registry_enabled_default=False,
            device_to_ha=lambda x: CARBON_LEVEL_MAP.get(x.localCarbonLevel),
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        allow_multi=True,
        required_attributes=(
            clusters.ElectricalGridConditions.Attributes.CurrentConditions,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalEnergyMeasurementPeriodicEnergyImported",
            translation_key="energy_periodic",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL,
        ),
        entity_class=MatterPeriodicEnergySensor,
        allow_none_value=True,
        required_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.PeriodicEnergyImported,
        ),
        # for devices that report periodic energy only (CUME and PERE are O.b+)
        absent_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyImported,
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyExported,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalEnergyMeasurementPeriodicEnergyExported",
            translation_key="energy_periodic_exported",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL,
        ),
        entity_class=MatterPeriodicEnergySensor,
        allow_none_value=True,
        required_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.PeriodicEnergyExported,
        ),
        absent_attributes=(
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyImported,
            clusters.ElectricalEnergyMeasurement.Attributes.CumulativeEnergyExported,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalMeasurementActivePower",
            device_class=SensorDeviceClass.POWER,
            native_unit_of_measurement=UnitOfPower.WATT,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterDraftElectricalMeasurementSensor,
        required_attributes=(
            DraftElectricalMeasurementCluster.Attributes.ActivePower,
            DraftElectricalMeasurementCluster.Attributes.AcPowerDivisor,
            DraftElectricalMeasurementCluster.Attributes.AcPowerMultiplier,
        ),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalMeasurementRmsVoltage",
            device_class=SensorDeviceClass.VOLTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=0,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterDraftElectricalMeasurementSensor,
        required_attributes=(
            DraftElectricalMeasurementCluster.Attributes.RmsVoltage,
            DraftElectricalMeasurementCluster.Attributes.AcVoltageDivisor,
            DraftElectricalMeasurementCluster.Attributes.AcVoltageMultiplier,
        ),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ElectricalMeasurementRmsCurrent",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterDraftElectricalMeasurementSensor,
        required_attributes=(
            DraftElectricalMeasurementCluster.Attributes.RmsCurrent,
            DraftElectricalMeasurementCluster.Attributes.AcCurrentDivisor,
            DraftElectricalMeasurementCluster.Attributes.AcCurrentMultiplier,
        ),
        absent_clusters=(clusters.ElectricalPowerMeasurement,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="SmokeCOAlarmContaminationState",
            translation_key="contamination_state",
            device_class=SensorDeviceClass.ENUM,
            options=list(CONTAMINATION_STATE_MAP.values()),
            device_to_ha=CONTAMINATION_STATE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.ContaminationState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="SmokeCOAlarmExpiryDate",
            translation_key="expiry_date",
            device_class=SensorDeviceClass.TIMESTAMP,
            # raw value is epoch seconds
            device_to_ha=datetime.fromtimestamp,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.ExpiryDate,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterOperationalStateSensorEntityDescription(
            key="OperationalState",
            device_class=SensorDeviceClass.ENUM,
            translation_key="operational_state",
        ),
        entity_class=MatterOperationalStateSensor,
        required_attributes=(
            clusters.OperationalState.Attributes.OperationalState,
            clusters.OperationalState.Attributes.OperationalStateList,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="OperationalStateCountdownTime",
            translation_key="estimated_end_time",
            device_class=SensorDeviceClass.TIMESTAMP,
            device_to_ha=(
                lambda x: dt_util.utcnow() + timedelta(seconds=x) if x > 0 else None
            ),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.OperationalState.Attributes.CountdownTime,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterListSensorEntityDescription(
            key="OperationalStateCurrentPhase",
            translation_key="current_phase",
            list_attribute=clusters.OperationalState.Attributes.PhaseList,
        ),
        entity_class=MatterListSensor,
        required_attributes=(
            clusters.OperationalState.Attributes.CurrentPhase,
            clusters.OperationalState.Attributes.PhaseList,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="OperationalStateOperationalError",
            translation_key="operational_error",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(OPERATIONAL_STATE_ERROR_MAP.values()),
            device_to_ha=lambda x: OPERATIONAL_STATE_ERROR_MAP.get(x.errorStateID),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.OperationalState.Attributes.OperationalError,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterListSensorEntityDescription(
            key="RvcOperationalStateCurrentPhase",
            translation_key="current_phase",
            list_attribute=clusters.RvcOperationalState.Attributes.PhaseList,
        ),
        entity_class=MatterListSensor,
        required_attributes=(
            clusters.RvcOperationalState.Attributes.CurrentPhase,
            clusters.RvcOperationalState.Attributes.PhaseList,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterListSensorEntityDescription(
            key="OvenCavityOperationalStateCurrentPhase",
            translation_key="current_phase",
            list_attribute=clusters.OvenCavityOperationalState.Attributes.PhaseList,
        ),
        entity_class=MatterListSensor,
        required_attributes=(
            clusters.OvenCavityOperationalState.Attributes.CurrentPhase,
            clusters.OvenCavityOperationalState.Attributes.PhaseList,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatLocalTemperature",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            device_class=SensorDeviceClass.TEMPERATURE,
            device_to_ha=lambda x: x / TEMPERATURE_SCALING_FACTOR,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.Thermostat.Attributes.LocalTemperature,),
        device_type=(device_types.Thermostat,),
        allow_multi=True,  # also used for climate entity
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatPIHeatingDemand",
            translation_key="pi_heating_demand",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.Thermostat.Attributes.PIHeatingDemand,),
        device_type=(device_types.Thermostat,),
        featuremap_contains=clusters.Thermostat.Bitmaps.Feature.kHeating,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatOutdoorTemperature",
            translation_key="outdoor_temperature",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            suggested_display_precision=1,
            device_class=SensorDeviceClass.TEMPERATURE,
            device_to_ha=lambda x: (
                None if x is None else x / TEMPERATURE_SCALING_FACTOR
            ),
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.Thermostat.Attributes.OutdoorTemperature,),
        device_type=(device_types.Thermostat, device_types.RoomAirConditioner),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatSetpointChangeSource",
            translation_key="setpoint_change_source",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=[x for x in SETPOINT_CHANGE_SOURCE_MAP.values() if x is not None],
            device_to_ha=SETPOINT_CHANGE_SOURCE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.Thermostat.Attributes.SetpointChangeSource,
            clusters.Thermostat.Attributes.SetpointChangeSourceTimestamp,
        ),
        device_type=(device_types.Thermostat, device_types.RoomAirConditioner),
        allow_multi=True,  # also required by the other SetpointChange* schemas
        # skip until a setpoint change has actually been recorded (0 = never)
        secondary_value_is_not=0,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatSetpointChangeSourceTimestamp",
            translation_key="setpoint_change_timestamp",
            device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=matter_epoch_seconds_to_utc,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.Thermostat.Attributes.SetpointChangeSourceTimestamp,
        ),
        device_type=(device_types.Thermostat, device_types.RoomAirConditioner),
        allow_multi=True,  # also required by the other SetpointChange* schemas
        # skip until a setpoint change has actually been recorded (0 = never)
        value_is_not=0,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThermostatSetpointChangeAmount",
            translation_key="setpoint_change_amount",
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            suggested_display_precision=1,
            device_class=SensorDeviceClass.TEMPERATURE_DELTA,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=lambda x: x / TEMPERATURE_SCALING_FACTOR,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.Thermostat.Attributes.SetpointChangeAmount,
            clusters.Thermostat.Attributes.SetpointChangeSourceTimestamp,
        ),
        device_type=(device_types.Thermostat, device_types.RoomAirConditioner),
        allow_multi=True,  # also required by the other SetpointChange* schemas
        # the attribute's spec fallback value is null (previous setpoint unknown)
        allow_none_value=True,
        # skip until a setpoint change has actually been recorded (0 = never)
        secondary_value_is_not=0,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterOperationalStateSensorEntityDescription(
            key="RvcOperationalState",
            device_class=SensorDeviceClass.ENUM,
            translation_key="operational_state",
            state_list_attribute=clusters.RvcOperationalState.Attributes.OperationalStateList,
            state_attribute=clusters.RvcOperationalState.Attributes.OperationalState,
            state_map=RVC_OPERATIONAL_STATE_MAP,
        ),
        entity_class=MatterOperationalStateSensor,
        required_attributes=(
            clusters.RvcOperationalState.Attributes.OperationalState,
            clusters.RvcOperationalState.Attributes.OperationalStateList,
        ),
        allow_multi=True,  # also used for vacuum entity
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="RvcOperationalStateOperationalError",
            translation_key="operational_error",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(RVC_OPERATIONAL_STATE_ERROR_MAP.values()),
            device_to_ha=lambda x: RVC_OPERATIONAL_STATE_ERROR_MAP.get(x.errorStateID),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.RvcOperationalState.Attributes.OperationalError,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterOperationalStateSensorEntityDescription(
            key="OvenCavityOperationalState",
            device_class=SensorDeviceClass.ENUM,
            translation_key="operational_state",
            state_list_attribute=clusters.OvenCavityOperationalState.Attributes.OperationalStateList,
            state_attribute=clusters.OvenCavityOperationalState.Attributes.OperationalState,
        ),
        entity_class=MatterOperationalStateSensor,
        required_attributes=(
            clusters.OvenCavityOperationalState.Attributes.OperationalState,
            clusters.OvenCavityOperationalState.Attributes.OperationalStateList,
        ),
        # don't discover this entry if the supported state list is empty
        secondary_value_is_not=[],
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="TargetPositionLiftPercent100ths",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            translation_key="window_covering_target_position",
            device_to_ha=lambda x: round((10000 - x) / 100),
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.WindowCovering.Attributes.TargetPositionLiftPercent100ths,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseFaultState",
            translation_key="evse_fault_state",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(EVSE_FAULT_STATE_MAP.values()),
            device_to_ha=EVSE_FAULT_STATE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.FaultState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseCircuitCapacity",
            translation_key="evse_circuit_capacity",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.CircuitCapacity,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseMinimumChargeCurrent",
            translation_key="evse_min_charge_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.MinimumChargeCurrent,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseMaximumChargeCurrent",
            translation_key="evse_max_charge_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.MaximumChargeCurrent,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseUserMaximumChargeCurrent",
            translation_key="evse_user_max_charge_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.UserMaximumChargeCurrent,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseMaximumDischargeCurrent",
            translation_key="evse_max_discharge_current",
            device_class=SensorDeviceClass.CURRENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
            suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.MaximumDischargeCurrent,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseSessionEnergyDischarged",
            translation_key="evse_session_energy_discharged",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.SessionEnergyDischarged,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseStateOfCharge",
            translation_key="evse_soc",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            device_class=SensorDeviceClass.BATTERY,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EnergyEvse.Attributes.StateOfCharge,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseSessionDuration",
            translation_key="evse_session_duration",
            device_class=SensorDeviceClass.DURATION,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            suggested_unit_of_measurement=UnitOfTime.MINUTES,
            entity_registry_enabled_default=False,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        required_attributes=(clusters.EnergyEvse.Attributes.SessionDuration,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EnergyEvseSessionEnergyCharged",
            translation_key="evse_session_energy_charged",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        allow_none_value=True,
        required_attributes=(clusters.EnergyEvse.Attributes.SessionEnergyCharged,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="WaterHeaterManagementTankVolume",
            translation_key="tank_volume",
            device_class=SensorDeviceClass.VOLUME_STORAGE,
            native_unit_of_measurement=UnitOfVolume.LITERS,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.WaterHeaterManagement.Attributes.TankVolume,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="WaterHeaterManagementTankPercentage",
            translation_key="tank_percentage",
            native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.WaterHeaterManagement.Attributes.TankPercentage,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="WaterHeaterManagementEstimatedHeatRequired",
            translation_key="estimated_heat_required",
            device_class=SensorDeviceClass.ENERGY,
            entity_category=EntityCategory.DIAGNOSTIC,
            native_unit_of_measurement=UnitOfEnergy.MILLIWATT_HOUR,
            suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            suggested_display_precision=3,
            state_class=SensorStateClass.TOTAL,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.WaterHeaterManagement.Attributes.EstimatedHeatRequired,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ESAState",
            translation_key="esa_state",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(ESA_STATE_MAP.values()),
            device_to_ha=ESA_STATE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.DeviceEnergyManagement.Attributes.ESAState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ESAOptOutState",
            translation_key="esa_opt_out_state",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(DEM_OPT_OUT_STATE_MAP.values()),
            device_to_ha=DEM_OPT_OUT_STATE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.DeviceEnergyManagement.Attributes.OptOutState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PumpControlMode",
            translation_key="pump_control_mode",
            device_class=SensorDeviceClass.ENUM,
            options=[
                mode for mode in PUMP_CONTROL_MODE_MAP.values() if mode is not None
            ],
            device_to_ha=PUMP_CONTROL_MODE_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.PumpConfigurationAndControl.Attributes.ControlMode,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="PumpSpeed",
            translation_key="pump_speed",
            native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.PumpConfigurationAndControl.Attributes.Speed,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ValveConfigurationAndControlAutoCloseTime",
            translation_key="auto_close_time",
            device_class=SensorDeviceClass.TIMESTAMP,
            device_to_ha=matter_epoch_microseconds_to_utc,
        ),
        entity_class=MatterSensor,
        featuremap_contains=clusters.ValveConfigurationAndControl.Bitmaps.Feature.kTimeSync,
        required_attributes=(
            clusters.ValveConfigurationAndControl.Attributes.AutoCloseTime,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ServiceAreaEstimatedEndTime",
            translation_key="estimated_end_time",
            device_class=SensorDeviceClass.TIMESTAMP,
            device_to_ha=matter_epoch_seconds_to_utc,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ServiceArea.Attributes.EstimatedEndTime,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="DoorLockDoorOpenEvents",
            translation_key="door_open_events",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.DoorLock.Attributes.DoorOpenEvents,),
        featuremap_contains=clusters.DoorLock.Bitmaps.Feature.kDoorPositionSensor,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="DoorLockDoorClosedEvents",
            translation_key="door_closed_events",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.DoorLock.Attributes.DoorClosedEvents,),
        featuremap_contains=clusters.DoorLock.Bitmaps.Feature.kDoorPositionSensor,
    ),
    # WiFiNetworkDiagnostics cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="WiFiDiagnosticsRssi",
            translation_key="wifi_rssi",
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
            device_class=SensorDeviceClass.SIGNAL_STRENGTH,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.WiFiNetworkDiagnostics.Attributes.Rssi,),
    ),
    # ThreadNetworkDiagnostics cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThreadDiagnosticsChannel",
            translation_key="thread_channel",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ThreadNetworkDiagnostics.Attributes.Channel,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThreadDiagnosticsRoutingRole",
            translation_key="thread_routing_role",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            options=list(THREAD_ROUTING_ROLE_MAP.values()),
            device_to_ha=lambda value: THREAD_ROUTING_ROLE_MAP.get(value, "unknown"),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ThreadNetworkDiagnostics.Attributes.RoutingRole,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThreadDiagnosticsNetworkName",
            translation_key="thread_network_name",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ThreadNetworkDiagnostics.Attributes.NetworkName,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThreadDiagnosticsPanId",
            translation_key="thread_pan_id",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            # An identifier, conventionally written as hex, not a measurement.
            device_to_ha=lambda value: f"0x{value:04X}",
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ThreadNetworkDiagnostics.Attributes.PanId,),
        # Null until the device has attached to a Thread network.
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="ThreadDiagnosticsPartitionId",
            translation_key="thread_partition_id",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.ThreadNetworkDiagnostics.Attributes.PartitionId,),
        # Null until the device has attached to a Thread network.
        allow_none_value=True,
    ),
    # EthernetNetworkDiagnostics cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsPHYRate",
            translation_key="ethernet_phy_rate",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            options=list(ETHERNET_PHY_RATE_MAP.values()),
            device_to_ha=lambda value: ETHERNET_PHY_RATE_MAP.get(value, "unknown"),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.EthernetNetworkDiagnostics.Attributes.PHYRate,),
        # Null until the link has been negotiated.
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsPacketRxCount",
            translation_key="ethernet_packet_rx_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.PacketRxCount,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsPacketTxCount",
            translation_key="ethernet_packet_tx_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.PacketTxCount,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsTxErrCount",
            translation_key="ethernet_tx_error_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.TxErrCount,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsCollisionCount",
            translation_key="ethernet_collision_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.CollisionCount,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsOverrunCount",
            translation_key="ethernet_overrun_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.OverrunCount,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="EthernetDiagnosticsTimeSinceReset",
            translation_key="ethernet_time_since_reset",
            # Minutes since the interface, and with it its counters, was
            # reset: report the instant, as the uptime sensor does.
            device_class=SensorDeviceClass.UPTIME,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            device_to_ha=lambda value: dt_util.utcnow() - timedelta(minutes=value),
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.EthernetNetworkDiagnostics.Attributes.TimeSinceReset,
        ),
    ),
    # GeneralDiagnostics cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="GeneralDiagnosticsRebootCount",
            translation_key="reboot_count",
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.GeneralDiagnostics.Attributes.RebootCount,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="GeneralDiagnosticsUpTime",
            translation_key="uptime",
            device_class=SensorDeviceClass.UPTIME,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            device_to_ha=lambda uptime: dt_util.utcnow() - timedelta(seconds=uptime),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.GeneralDiagnostics.Attributes.UpTime,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="GeneralDiagnosticsBootReason",
            translation_key="boot_reason",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            options=[
                reason for reason in BOOT_REASON_MAP.values() if reason is not None
            ],
            device_to_ha=BOOT_REASON_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.GeneralDiagnostics.Attributes.BootReason,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="MeterIdentificationMeterSerialNumber",
            translation_key="meter_serial_number",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            clusters.MeterIdentification.Attributes.MeterSerialNumber,
        ),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="MeterIdentificationMeterType",
            translation_key="meter_type",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(METER_TYPE_MAP.values()),
            device_to_ha=lambda value: METER_TYPE_MAP.get(int(value)),
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.MeterIdentification.Attributes.MeterType,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="MeterIdentificationPointOfDelivery",
            translation_key="point_of_delivery",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.MeterIdentification.Attributes.PointOfDelivery,),
        allow_none_value=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="MeterIdentificationProtocolVersion",
            translation_key="meter_protocol_version",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(clusters.MeterIdentification.Attributes.ProtocolVersion,),
        allow_none_value=True,
    ),
    # CommodityPrice cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="CommodityPriceCurrentPrice",
            translation_key="commodity_price",
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterCommodityPriceSensor,
        required_attributes=(
            clusters.CommodityPrice.Attributes.CurrentPrice,
            clusters.CommodityPrice.Attributes.Currency,
            clusters.CommodityPrice.Attributes.TariffUnit,
        ),
        allow_none_value=True,
    ),
    # CommodityTariff cluster sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="CommodityTariffAuxiliaryLoad",
            translation_key="auxiliary_load_required_state",
            device_class=SensorDeviceClass.ENUM,
            options=[x for x in AUXILIARY_LOAD_SETTING_MAP.values() if x is not None],
        ),
        entity_class=MatterAuxiliaryLoadSensor,
        required_attributes=(
            clusters.CommodityTariff.Attributes.CurrentTariffComponents,
        ),
        featuremap_contains=clusters.CommodityTariff.Bitmaps.Feature.kAuxiliaryLoad,
        allow_none_value=True,
    ),
    # Aqara ambient sensing / radar sensors
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="AqaraRadarSensingCurrentHumanCount",
            translation_key="human_count",
            state_class=SensorStateClass.MEASUREMENT,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            AqaraAmbientSensingUnionCluster.Attributes.CurrentHumanCount,
        ),
        # Exclude child zone endpoints, which carry ZoneID
        absent_attributes=(AqaraAmbientSensingUnionCluster.Attributes.ZoneID,),
        allow_none_value=True,
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="AqaraAmbientSensingInstallAngle",
            translation_key="mounting_angle",
            native_unit_of_measurement=DEGREE,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            AqaraAmbientSensingConfigurationCluster.Attributes.InstallAngle,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="AqaraAmbientSensingInstallStatus",
            translation_key="mounting_orientation",
            device_class=SensorDeviceClass.ENUM,
            entity_category=EntityCategory.DIAGNOSTIC,
            options=list(AQARA_INSTALL_STATUS_MAP.values()),
            device_to_ha=AQARA_INSTALL_STATUS_MAP.get,
        ),
        entity_class=MatterSensor,
        required_attributes=(
            AqaraAmbientSensingConfigurationCluster.Attributes.InstallStatus,
        ),
        vendor_id=(4447,),
    ),
    MatterDiscoverySchema(
        platform=Platform.SENSOR,
        entity_description=MatterSensorEntityDescription(
            key="AqaraAmbientSensingZones",
            translation_key="detection_zones",
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=len,
        ),
        entity_class=MatterSensor,
        required_attributes=(AqaraAmbientSensingConfigurationCluster.Attributes.Zones,),
        vendor_id=(4447,),
    ),
]
