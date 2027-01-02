"""Constants for the Overkiz (by Somfy) integration."""

from datetime import timedelta
from enum import StrEnum
import logging
from typing import Final

from pyoverkiz.enums import (
    MeasuredValueType,
    OverkizCommandParam,
    Server,
    UIClass,
    UIWidget,
)

from homeassistant.const import (
    DEGREE,
    LIGHT_LUX,
    Platform,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfIrradiance,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfRatio,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)

DOMAIN: Final = "overkiz"
LOGGER: logging.Logger = logging.getLogger(__package__)

# Seconds to wait before each retry of a command that did not reach its device,
# backing off so short interference is caught early and longer ones ridden out
COMMAND_RETRY_DELAYS: Final = (5, 10, 20, 40, 90)
# Spread retries so devices that failed together don't all transmit at once
COMMAND_RETRY_JITTER: Final = 0.2
# No retry is sent later than this many seconds after the original command
COMMAND_RETRY_TIMEOUT: Final = 300
# Failed commands in a row before a cover flagged on the local API is unavailable
MAX_COMMAND_FAILURES: Final = len(COMMAND_RETRY_DELAYS) + 1
# A position change beyond this while a retry waits means the cover was moved
COMMAND_RETRY_POSITION_TOLERANCE: Final = 5

CONF_API_TYPE: Final = "api_type"
CONF_HUB: Final = "hub"
CONF_GATEWAY_ID: Final = "gateway_id"
CONF_REFRESH_TOKEN: Final = "refresh_token"
CONF_SITE_OID: Final = "site_oid"
DEFAULT_SERVER: Final = Server.SOMFY
DEFAULT_HOST: Final = "gateway-xxxx-xxxx-xxxx.local:8443"

UPDATE_INTERVAL: Final = timedelta(seconds=30)
UPDATE_INTERVAL_LOCAL: Final = timedelta(seconds=5)
UPDATE_INTERVAL_ALL_ASSUMED_STATE: Final = timedelta(minutes=60)
UPDATE_INTERVAL_SAUTER_SMART_CONTROL: Final = timedelta(seconds=25)
# fetch_events allows 1 call per second, and refresh timing jitters, so leave margin.
UPDATE_INTERVAL_EXECUTION: Final = timedelta(seconds=2)
RATE_LIMIT_RETRY_AFTER: Final = timedelta(minutes=1)

# Default tilt step size (in degrees) used for RTS tilt commands
TILT_STEP_SIZE: Final = 5

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.FAN,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SCENE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SIREN,
    Platform.SWITCH,
    Platform.WATER_HEATER,
]

IGNORED_OVERKIZ_DEVICES: list[UIClass | UIWidget] = [
    UIClass.PROTOCOL_GATEWAY,
    UIClass.POD,
]

# Used to map the Somfy widget and ui_class to the Home Assistant platform
OVERKIZ_DEVICE_TO_PLATFORM: dict[UIClass | UIWidget, Platform | None] = {
    UIClass.ADJUSTABLE_SLATS_ROLLER_SHUTTER: Platform.COVER,
    UIClass.AWNING: Platform.COVER,
    UIClass.CURTAIN: Platform.COVER,
    UIClass.DOOR_LOCK: Platform.LOCK,
    UIClass.EXTERIOR_SCREEN: Platform.COVER,
    UIClass.EXTERIOR_VENETIAN_BLIND: Platform.COVER,
    UIClass.GARAGE_DOOR: Platform.COVER,
    UIClass.GATE: Platform.COVER,
    UIClass.LIGHT: Platform.LIGHT,
    UIClass.ON_OFF: Platform.SWITCH,
    UIClass.OVEN: Platform.SWITCH,
    UIClass.PERGOLA: Platform.COVER,
    UIClass.ROLLER_SHUTTER: Platform.COVER,
    UIClass.SCREEN: Platform.COVER,
    UIClass.SHUTTER: Platform.COVER,
    UIClass.SIREN: Platform.SIREN,
    UIClass.SWIMMING_POOL: Platform.SWITCH,
    UIClass.SWINGING_SHUTTER: Platform.COVER,
    UIClass.VENETIAN_BLIND: Platform.COVER,
    UIClass.VENTILATION_SYSTEM: Platform.FAN,
    UIClass.WINDOW: Platform.COVER,
    UIWidget.ALARM_PANEL_CONTROLLER: Platform.ALARM_CONTROL_PANEL,
    UIWidget.ATLANTIC_ELECTRICAL_HEATER: Platform.CLIMATE,
    UIWidget.ATLANTIC_ELECTRICAL_HEATER_WITH_ADJUSTABLE_TEMPERATURE_SETPOINT: (
        Platform.CLIMATE
    ),
    UIWidget.ATLANTIC_ELECTRICAL_TOWEL_DRYER: Platform.CLIMATE,
    UIWidget.ATLANTIC_HEAT_RECOVERY_VENTILATION: Platform.CLIMATE,
    UIWidget.ATLANTIC_PASS_APC_DHW: Platform.WATER_HEATER,
    UIWidget.ATLANTIC_PASS_APC_HEAT_PUMP: Platform.CLIMATE,
    UIWidget.ATLANTIC_PASS_APC_HEATING_AND_COOLING_ZONE: Platform.CLIMATE,
    UIWidget.ATLANTIC_PASS_APC_HEATING_ZONE: Platform.CLIMATE,
    UIWidget.ATLANTIC_PASS_APC_ZONE_CONTROL: Platform.CLIMATE,
    UIWidget.DISCRETE_EXTERIOR_HEATING: Platform.SWITCH,
    UIWidget.DOMESTIC_HOT_WATER_PRODUCTION: Platform.WATER_HEATER,
    UIWidget.DOMESTIC_HOT_WATER_TANK: Platform.SWITCH,
    UIWidget.DYNAMIC_HVAC_ZONE: Platform.CLIMATE,
    UIWidget.EVO_HOME_CONTROLLER: Platform.CLIMATE,
    UIWidget.HITACHI_AIR_TO_AIR_HEAT_PUMP: Platform.CLIMATE,
    UIWidget.HITACHI_AIR_TO_WATER_HEATING_ZONE: Platform.CLIMATE,
    UIWidget.HITACHI_DHW: Platform.WATER_HEATER,
    UIWidget.MY_FOX_ALARM_CONTROLLER: Platform.ALARM_CONTROL_PANEL,
    UIWidget.MY_FOX_SECURITY_CAMERA: Platform.SWITCH,
    UIWidget.RTD_INDOOR_SIREN: Platform.SWITCH,
    UIWidget.RTD_OUTDOOR_SIREN: Platform.SWITCH,
    UIWidget.RTS_GENERIC: Platform.COVER,
    UIWidget.SIREN_STATUS: None,
    UIWidget.SOMFY_HEATING_TEMPERATURE_INTERFACE: Platform.CLIMATE,
    UIWidget.SOMFY_THERMOSTAT: Platform.CLIMATE,
    UIWidget.STATELESS_ALARM_CONTROLLER: Platform.SWITCH,
    UIWidget.STATEFUL_ALARM_CONTROLLER: Platform.ALARM_CONTROL_PANEL,
    UIWidget.STATELESS_EXTERIOR_HEATING: Platform.SWITCH,
    UIWidget.THERMOSTAT_HEATING_TEMPERATURE_INTERFACE: Platform.CLIMATE,
    UIWidget.TSK_ALARM_CONTROLLER: Platform.ALARM_CONTROL_PANEL,
    UIWidget.VALVE_HEATING_TEMPERATURE_INTERFACE: Platform.CLIMATE,
}

# Map Overkiz camelCase to Home Assistant snake_case for translation
OVERKIZ_STATE_TO_TRANSLATION: dict[str, str] = {
    OverkizCommandParam.EXTERNAL_GATEWAY: "external_gateway",
    OverkizCommandParam.LOCAL_USER: "local_user",
    OverkizCommandParam.LOW_BATTERY: "low_battery",
    OverkizCommandParam.LSC: "lsc",
    OverkizCommandParam.MAINTENANCE_REQUIRED: "maintenance_required",
    OverkizCommandParam.NO_DEFECT: "no_defect",
    OverkizCommandParam.SAAC: "saac",
    OverkizCommandParam.SFC: "sfc",
    OverkizCommandParam.UPS: "ups",
}

OVERKIZ_UNIT_TO_HA: dict[str, str] = {
    MeasuredValueType.ABSOLUTE_VALUE: "",
    MeasuredValueType.ANGLE_IN_DEGREES: DEGREE,
    MeasuredValueType.ANGULAR_SPEED_IN_DEGREES_PER_SECOND: (
        f"{DEGREE}/{UnitOfTime.SECONDS}"
    ),
    MeasuredValueType.ELECTRICAL_ENERGY_IN_KWH: UnitOfEnergy.KILO_WATT_HOUR,
    MeasuredValueType.ELECTRICAL_ENERGY_IN_WH: UnitOfEnergy.WATT_HOUR,
    MeasuredValueType.ELECTRICAL_POWER_IN_KW: UnitOfPower.KILO_WATT,
    MeasuredValueType.ELECTRICAL_POWER_IN_W: UnitOfPower.WATT,
    MeasuredValueType.ELECTRIC_CURRENT_IN_AMPERE: UnitOfElectricCurrent.AMPERE,
    MeasuredValueType.ELECTRIC_CURRENT_IN_MILLI_AMPERE: (
        UnitOfElectricCurrent.MILLIAMPERE
    ),
    MeasuredValueType.ENERGY_IN_CAL: UnitOfEnergy.CALORIE,
    MeasuredValueType.ENERGY_IN_KCAL: UnitOfEnergy.KILO_CALORIE,
    MeasuredValueType.FLOW_IN_LITRE_PER_SECOND: (
        f"{UnitOfVolume.LITERS}/{UnitOfTime.SECONDS}"
    ),
    MeasuredValueType.FLOW_IN_METER_CUBE_PER_HOUR: (
        UnitOfVolumeFlowRate.CUBIC_METERS_PER_HOUR
    ),
    MeasuredValueType.FLOW_IN_METER_CUBE_PER_SECOND: (
        f"{UnitOfVolume.CUBIC_METERS}/{UnitOfTime.SECONDS}"
    ),
    MeasuredValueType.FOSSIL_ENERGY_IN_WH: UnitOfEnergy.WATT_HOUR,
    MeasuredValueType.GRADIENT_IN_PERCENTAGE_PER_SECOND: (
        f"{UnitOfRatio.PERCENTAGE}/{UnitOfTime.SECONDS}"
    ),
    MeasuredValueType.LENGTH_IN_METER: UnitOfLength.METERS,
    MeasuredValueType.LINEAR_SPEED_IN_METER_PER_SECOND: UnitOfSpeed.METERS_PER_SECOND,
    MeasuredValueType.LUMINANCE_IN_LUX: LIGHT_LUX,
    MeasuredValueType.PARTS_PER_BILLION: UnitOfRatio.PARTS_PER_BILLION,
    MeasuredValueType.PARTS_PER_MILLION: UnitOfRatio.PARTS_PER_MILLION,
    MeasuredValueType.PARTS_PER_QUADRILLION: "ppq",
    MeasuredValueType.PARTS_PER_TRILLION: "ppt",
    MeasuredValueType.POWER_PER_SQUARE_METER: UnitOfIrradiance.WATTS_PER_SQUARE_METER,
    MeasuredValueType.PRESSURE_IN_HPA: UnitOfPressure.HPA,
    MeasuredValueType.PRESSURE_IN_MILLI_BAR: UnitOfPressure.MBAR,
    MeasuredValueType.RELATIVE_VALUE_IN_PERCENTAGE: UnitOfRatio.PERCENTAGE,
    MeasuredValueType.TEMPERATURE_IN_CELCIUS: UnitOfTemperature.CELSIUS,
    MeasuredValueType.TEMPERATURE_IN_KELVIN: UnitOfTemperature.KELVIN,
    MeasuredValueType.TIME_IN_SECOND: UnitOfTime.SECONDS,
    # MeasuredValueType.VECTOR_COORDINATE: "",
    MeasuredValueType.VOLTAGE_IN_MILLI_VOLT: UnitOfElectricPotential.MILLIVOLT,
    MeasuredValueType.VOLTAGE_IN_VOLT: UnitOfElectricPotential.VOLT,
    MeasuredValueType.VOLUME_IN_CUBIC_METER: UnitOfVolume.CUBIC_METERS,
    MeasuredValueType.VOLUME_IN_GALLON: UnitOfVolume.GALLONS,
    MeasuredValueType.VOLUME_IN_LITER: UnitOfVolume.LITERS,
}


class OverkizService(StrEnum):
    """Store keys for Overkiz services."""

    SET_COVER_POSITION_AND_TILT = "set_cover_position_and_tilt"


class OverkizServiceArgument(StrEnum):
    """Store keys for Overkiz service arguments."""

    POSITION = "position"
    TILT_POSITION = "tilt_position"
