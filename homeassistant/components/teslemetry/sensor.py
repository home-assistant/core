"""Sensor platform for Teslemetry integration."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, override

from tesla_fleet_api import firmware_at_least
from tesla_fleet_api.const import Scope
from tesla_fleet_api.tesla import EnergySiteRouter
from tesla_fleet_api.tesla.charging import ChargingSession
from tesla_fleet_api.tesla.powerwall import (
    PV_STRING_STATES,
    BatteryUnit,
    BatteryUnitReadings,
    battery_unit_readings,
    component_float,
    current_power,
    pv_power,
    pv_string_current,
    pv_string_state,
    site_info,
)
from teslemetry_stream import TeslemetryStream, TeslemetryStreamVehicle
from teslemetry_stream.const import CreditsEvent

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    EntityCategory,
    Platform,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import PressureConverter
from homeassistant.util.variance import ignore_variance

from .const import CHARGE_STATES, ENERGY_HISTORY_FIELDS
from .coordinator import (
    PERIOD_START,
    WALL_CONNECTOR_TOTALS,
    TeslemetryChargingHistoryCoordinator,
)
from .entity import (
    TeslemetryChargingHistoryEntity,
    TeslemetryEnergyHistoryEntity,
    TeslemetryEnergyInfoEntity,
    TeslemetryEnergyLiveEntity,
    TeslemetryEnergyLocalComponentsEntity,
    TeslemetryEnergyLocalConfigEntity,
    TeslemetryEnergyLocalStatusEntity,
    TeslemetryEnergyLocalUnitEntity,
    TeslemetryVehiclePollingEntity,
    TeslemetryVehicleStreamEntity,
    TeslemetryWallConnectorEntity,
    TeslemetryWallConnectorTotalsEntity,
)
from .helpers import async_remove_stale_vehicle_entities
from .models import TeslemetryConfigEntry, TeslemetryEnergyData, TeslemetryVehicleData

PARALLEL_UPDATES = 0

# Tesla only reports the self-driving/mileage-since-reset fields (258-259) on HW4
# vehicles, identified by this driver-assist capability in the vehicle config.
DRIVER_ASSIST_HW4 = "TeslaAP4"


def _tires_in_warning(warnings: dict[str, Any] | None) -> int | None:
    """Count the tires flagged in a per-tire TPMS warning field."""
    return None if warnings is None else sum(bool(v) for v in warnings.values())


BMS_STATES = {
    "Standby": "standby",
    "Drive": "drive",
    "Support": "support",
    "Charge": "charge",
    "FEIM": "full_electric_in_motion",
    "ClearFault": "clear_fault",
    "Fault": "fault",
    "Weld": "weld",
    "Test": "test",
    "SNA": "system_not_available",
}

DRIVE_INVERTER_STATES = {
    "Unavailable": "not_available",
    "Standby": "standby",
    "Fault": "fault",
    "Abort": "abort",
    "Enable": "enabled",
}

SHIFT_STATES = {"P": "p", "D": "d", "R": "r", "N": "n"}

SENTRY_MODE_STATES = {
    "Off": "off",
    "Idle": "idle",
    "Armed": "armed",
    "Aware": "aware",
    "Panic": "panic",
    "Quiet": "quiet",
}

POWER_SHARE_STATES = {
    "Inactive": "inactive",
    "Handshaking": "handshaking",
    "Init": "init",
    "Enabled": "enabled",
    "EnabledReconnectingSoon": "reconnecting",
    "Stopped": "stopped",
}

POWER_SHARE_STOP_REASONS = {
    "None": "none",
    "SOCTooLow": "soc_too_low",
    "Retry": "retry",
    "Fault": "fault",
    "User": "user",
    "Reconnecting": "reconnecting",
    "Authentication": "authentication",
}

POWER_SHARE_TYPES = {
    "None": "none",
    "Load": "load",
    "Home": "home",
}

CHARGE_CABLE_TYPES = {
    "IEC": "iec",
    "SAE": "sae",
    "GB_AC": "gb_ac",
    "GB_DC": "gb_dc",
}

FORWARD_COLLISION_SENSITIVITIES = {
    "Off": "off",
    "Late": "late",
    "Average": "average",
    "Early": "early",
}

GUEST_MODE_MOBILE_ACCESS_STATES = {
    "Init": "init",
    "NotAuthenticated": "not_authenticated",
    "Authenticated": "authenticated",
    "AbortedDriving": "aborted_driving",
    "AbortedUsingRemoteStart": "aborted_using_remote_start",
    "AbortedUsingBLEKeys": "aborted_using_ble_keys",
    "AbortedValetMode": "aborted_valet_mode",
    "AbortedGuestModeOff": "aborted_guest_mode_off",
    "AbortedDriveAuthTimeExceeded": "aborted_drive_auth_time_exceeded",
    "AbortedNoDataReceived": "aborted_no_data_received",
    "RequestingFromMothership": "requesting_from_mothership",
    "RequestingFromAuthD": "requesting_from_auth_d",
    "AbortedFetchFailed": "aborted_fetch_failed",
    "AbortedBadDataReceived": "aborted_bad_data_received",
    "ShowingQRCode": "showing_qr_code",
    "SwipedAway": "swiped_away",
    "DismissedQRCodeExpired": "dismissed_qr_code_expired",
    "SucceededPairedNewBLEKey": "succeeded_paired_new_ble_key",
}

HVAC_POWER_STATES = {
    "Off": "off",
    "On": "on",
    "Precondition": "precondition",
    "OverheatProtect": "overheat_protection",
}

LANE_ASSIST_LEVELS = {
    "None": "off",
    "Warning": "warning",
    "Assist": "assist",
}

SCHEDULED_CHARGING_MODES = {
    "Off": "off",
    "StartAt": "start_at",
    "DepartBy": "depart_by",
}

SPEED_ASSIST_LEVELS = {
    "None": "none",
    "Display": "display",
    "Chime": "chime",
}

TONNEAU_TENT_MODE_STATES = {
    "Inactive": "inactive",
    "Moving": "moving",
    "Failed": "failed",
    "Active": "active",
}

TURN_SIGNAL_STATES = {
    "Off": "off",
    "Left": "left",
    "Right": "right",
    "Both": "both",
}


@dataclass(frozen=True, kw_only=True)
class TeslemetryVehicleSensorEntityDescription(SensorEntityDescription):
    """Describes Teslemetry Sensor entity."""

    polling: bool = False
    polling_value_fn: Callable[[StateType], StateType] = lambda x: x
    nullable: bool = False
    streaming_listener: (
        Callable[
            [TeslemetryStreamVehicle, Callable[[StateType], None]],
            Callable[[], None],
        ]
        | None
    ) = None
    streaming_firmware: str = "2024.26"
    requires_hw4: bool = False
    requires_location_scope: bool = False


VEHICLE_DESCRIPTIONS: tuple[TeslemetryVehicleSensorEntityDescription, ...] = (
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charging_state",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_DetailedChargeState(
            lambda value: callback(None if value is None else CHARGE_STATES.get(value))
        ),
        polling_value_fn=lambda value: CHARGE_STATES.get(str(value)),
        options=list(CHARGE_STATES.values()),
        device_class=SensorDeviceClass.ENUM,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_battery_level",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_BatteryLevel(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_usable_battery_level",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_Soc(callback),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        entity_registry_enabled_default=False,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charge_energy_added",
        polling=True,
        # Measured at the battery for AC and DC sessions; ACChargingEnergyIn is AC only
        streaming_listener=lambda vehicle, callback: vehicle.listen_DCChargingEnergyIn(
            callback
        ),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charger_power",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargerPower(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charger_voltage",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargerVoltage(
            callback
        ),
        streaming_firmware="2024.44.32",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charger_actual_current",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargeAmps(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_charge_rate",
        polling=True,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.MILES_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_conn_charge_cable",
        polling=True,
        polling_value_fn=lambda value: CHARGE_CABLE_TYPES.get(str(value)),
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargingCableType(
            lambda value: callback(
                None if value is None else CHARGE_CABLE_TYPES.get(value)
            )
        ),
        options=list(CHARGE_CABLE_TYPES.values()),
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_fast_charger_type",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_FastChargerType(
            callback
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_battery_range",
        polling=True,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_est_battery_range",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_EstBatteryRange(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_state_ideal_battery_range",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_IdealBatteryRange(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_speed",
        polling=True,
        polling_value_fn=lambda value: value or 0,
        streaming_listener=lambda vehicle, callback: vehicle.listen_VehicleSpeed(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.MILES_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_power",
        polling=True,
        polling_value_fn=lambda value: value or 0,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_shift_state",
        polling=True,
        polling_value_fn=lambda x: SHIFT_STATES.get(str(x), "p"),
        nullable=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_Gear(
            lambda value: callback("p" if value is None else value.lower())
        ),
        options=list(SHIFT_STATES.values()),
        device_class=SensorDeviceClass.ENUM,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="vehicle_state_odometer",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_Odometer(callback),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="vehicle_state_tpms_pressure_fl",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsPressureFl(
            lambda x: (
                callback(None)
                if x is None
                else callback(
                    PressureConverter.convert(x, UnitOfPressure.ATM, UnitOfPressure.BAR)
                )
            )
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.PSI,
        device_class=SensorDeviceClass.PRESSURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="vehicle_state_tpms_pressure_fr",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsPressureFr(
            lambda x: (
                callback(None)
                if x is None
                else callback(
                    PressureConverter.convert(x, UnitOfPressure.ATM, UnitOfPressure.BAR)
                )
            )
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.PSI,
        device_class=SensorDeviceClass.PRESSURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="vehicle_state_tpms_pressure_rl",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsPressureRl(
            lambda x: (
                callback(None)
                if x is None
                else callback(
                    PressureConverter.convert(x, UnitOfPressure.ATM, UnitOfPressure.BAR)
                )
            )
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.PSI,
        device_class=SensorDeviceClass.PRESSURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="vehicle_state_tpms_pressure_rr",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsPressureRr(
            lambda x: (
                callback(None)
                if x is None
                else callback(
                    PressureConverter.convert(x, UnitOfPressure.ATM, UnitOfPressure.BAR)
                )
            )
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_unit_of_measurement=UnitOfPressure.PSI,
        device_class=SensorDeviceClass.PRESSURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="climate_state_inside_temp",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_InsideTemp(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="climate_state_outside_temp",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_OutsideTemp(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="climate_state_driver_temp_setting",
        polling=True,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="climate_state_passenger_temp_setting",
        polling=True,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="hvac_left_temperature_request",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_HvacLeftTemperatureRequest(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="hvac_right_temperature_request",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_HvacRightTemperatureRequest(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_active_route_destination",
        requires_location_scope=True,
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_DestinationName(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_active_route_traffic_minutes_delay",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ActiveRouteTrafficMinutesDelay(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_active_route_energy_at_arrival",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ActiveRouteExpectedEnergyPercentAtTripArrival(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="drive_state_active_route_miles_to_arrival",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_MilesToArrival(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="ac_charging_energy_in",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ACChargingEnergyIn(
            callback
        ),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="ac_charging_power",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ACChargerPower(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="bms_state",
        streaming_listener=lambda vehicle, callback: vehicle.listen_BMSState(
            lambda value: callback(None if value is None else BMS_STATES.get(value))
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(BMS_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="brake_pedal_position",
        streaming_listener=lambda vehicle, callback: vehicle.listen_BrakePedalPos(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="brick_voltage_max",
        streaming_listener=lambda vehicle, callback: vehicle.listen_BrickVoltageMax(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="brick_voltage_min",
        streaming_listener=lambda vehicle, callback: vehicle.listen_BrickVoltageMin(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="cruise_follow_distance",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_CruiseFollowDistance(
                lambda value: callback(
                    int(value) if value and value.isdigit() else None
                )
            )
        ),
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="cruise_set_speed",
        streaming_listener=lambda vehicle, callback: vehicle.listen_CruiseSetSpeed(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.MILES_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="current_limit_mph",
        streaming_listener=lambda vehicle, callback: vehicle.listen_CurrentLimitMph(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.MILES_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="dc_charging_energy_in",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DCChargingEnergyIn(
            callback
        ),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="dc_charging_power",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DCChargingPower(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_axle_speed_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiAxleSpeedF(
            callback
        ),
        native_unit_of_measurement="rad/s",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_axle_speed_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiAxleSpeedR(
            callback
        ),
        native_unit_of_measurement="rad/s",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_axle_speed_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiAxleSpeedREL(
            callback
        ),
        native_unit_of_measurement="rad/s",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_axle_speed_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiAxleSpeedRER(
            callback
        ),
        native_unit_of_measurement="rad/s",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_heatsink_tf",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiHeatsinkTF(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_heatsink_tr",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiHeatsinkTR(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_heatsink_trel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiHeatsinkTREL(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_heatsink_trer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiHeatsinkTRER(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_inverter_tf",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiInverterTF(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_inverter_tr",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiInverterTR(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_inverter_trel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiInverterTREL(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_inverter_trer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiInverterTRER(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_motor_current_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiMotorCurrentF(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_motor_current_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiMotorCurrentR(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_motor_current_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiMotorCurrentREL(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_motor_current_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiMotorCurrentRER(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_slave_torque_cmd",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiSlaveTorqueCmd(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_state_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStateF(
            lambda value: callback(
                None if value is None else DRIVE_INVERTER_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(DRIVE_INVERTER_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_state_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStateR(
            lambda value: callback(
                None if value is None else DRIVE_INVERTER_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(DRIVE_INVERTER_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_state_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStateREL(
            lambda value: callback(
                None if value is None else DRIVE_INVERTER_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(DRIVE_INVERTER_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_state_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStateRER(
            lambda value: callback(
                None if value is None else DRIVE_INVERTER_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(DRIVE_INVERTER_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_stator_temp_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStatorTempF(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_stator_temp_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStatorTempR(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_stator_temp_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStatorTempREL(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_stator_temp_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiStatorTempRER(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_torque_actual_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiTorqueActualF(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_torque_actual_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiTorqueActualR(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_torque_actual_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiTorqueActualREL(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_torque_actual_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiTorqueActualRER(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_torquemotor",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiTorquemotor(
            callback
        ),
        native_unit_of_measurement="Nm",  # Newton-meters
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_vbat_f",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiVBatF(callback),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_vbat_r",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiVBatR(callback),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_vbat_rel",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiVBatREL(callback),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="di_vbat_rer",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DiVBatRER(callback),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="sentry_mode",
        streaming_listener=lambda vehicle, callback: vehicle.listen_SentryMode(
            lambda value: callback(
                None if value is None else SENTRY_MODE_STATES.get(value)
            )
        ),
        options=list(SENTRY_MODE_STATES.values()),
        device_class=SensorDeviceClass.ENUM,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="energy_remaining",
        streaming_listener=lambda vehicle, callback: vehicle.listen_EnergyRemaining(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="estimated_hours_to_charge_termination",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_EstimatedHoursToChargeTermination(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="forward_collision_warning",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ForwardCollisionWarning(
                lambda value: callback(
                    None
                    if value is None
                    else FORWARD_COLLISION_SENSITIVITIES.get(value)
                )
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(FORWARD_COLLISION_SENSITIVITIES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="gps_heading",
        requires_location_scope=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_GpsHeading(
            callback
        ),
        native_unit_of_measurement=DEGREE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="guest_mode_mobile_access_state",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_GuestModeMobileAccessState(
                lambda value: callback(
                    None
                    if value is None
                    else GUEST_MODE_MOBILE_ACCESS_STATES.get(value)
                )
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(GUEST_MODE_MOBILE_ACCESS_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="homelink_device_count",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HomelinkDeviceCount(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="hvac_fan_speed",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HvacFanSpeed(
            lambda x: callback(None) if x is None else callback(x * 10)
        ),
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="hvac_fan_status",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HvacFanStatus(
            lambda x: callback(None) if x is None else callback(x * 10)
        ),
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="isolation_resistance",
        # Teslemetry streams this field in kΩ; declare the unit as kΩ.
        streaming_listener=lambda vehicle, callback: vehicle.listen_IsolationResistance(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement="kΩ",
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="lane_departure_avoidance",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_LaneDepartureAvoidance(
                lambda value: callback(
                    None if value is None else LANE_ASSIST_LEVELS.get(value)
                )
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(LANE_ASSIST_LEVELS.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="lateral_acceleration",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LateralAcceleration(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="g",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="lifetime_energy_gained_regen",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_LifetimeEnergyGainedRegen(callback)
        ),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="lifetime_energy_used",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LifetimeEnergyUsed(
            callback
        ),
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="longitudinal_acceleration",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_LongitudinalAcceleration(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="g",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="miles_since_reset",
        streaming_listener=lambda vehicle, callback: vehicle.listen_MilesSinceReset(
            callback
        ),
        streaming_firmware="2025.44.25.5",
        requires_hw4=True,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="module_temp_max",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ModuleTempMax(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="module_temp_min",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ModuleTempMin(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="pack_current",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PackCurrent(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="pack_voltage",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PackVoltage(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="paired_phone_key_and_key_fob_qty",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_PairedPhoneKeyAndKeyFobQty(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="pedal_position",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PedalPosition(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="powershare_hours_left",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PowershareHoursLeft(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="powershare_instantaneous_power_kw",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_PowershareInstantaneousPowerKW(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="powershare_status",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PowershareStatus(
            lambda value: callback(
                None if value is None else POWER_SHARE_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(POWER_SHARE_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="powershare_stop_reason",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_PowershareStopReason(
                lambda value: callback(
                    None if value is None else POWER_SHARE_STOP_REASONS.get(value)
                )
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(POWER_SHARE_STOP_REASONS.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="powershare_type",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PowershareType(
            lambda value: callback(
                None if value is None else POWER_SHARE_TYPES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(POWER_SHARE_TYPES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="rated_range",
        streaming_listener=lambda vehicle, callback: vehicle.listen_RatedRange(
            callback
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="scheduled_charging_mode",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ScheduledChargingMode(
                lambda value: callback(
                    None if value is None else SCHEDULED_CHARGING_MODES.get(value)
                )
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(SCHEDULED_CHARGING_MODES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="self_driving_miles_since_reset",
        streaming_listener=(
            lambda vehicle, callback: vehicle.listen_SelfDrivingMilesSinceReset(
                callback
            )
        ),
        streaming_firmware="2025.44.25.5",
        requires_hw4=True,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfLength.MILES,
        device_class=SensorDeviceClass.DISTANCE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="software_update_expected_duration_minutes",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_SoftwareUpdateExpectedDurationMinutes(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="speed_limit_warning",
        streaming_listener=lambda vehicle, callback: vehicle.listen_SpeedLimitWarning(
            lambda value: callback(
                None if value is None else SPEED_ASSIST_LEVELS.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(SPEED_ASSIST_LEVELS.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="tonneau_tent_mode",
        streaming_listener=lambda vehicle, callback: vehicle.listen_TonneauTentMode(
            lambda value: callback(
                None if value is None else TONNEAU_TENT_MODE_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(TONNEAU_TENT_MODE_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="tpms_hard_warnings",
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsHardWarnings(
            lambda value: callback(_tires_in_warning(value))
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="tpms_soft_warnings",
        streaming_listener=lambda vehicle, callback: vehicle.listen_TpmsSoftWarnings(
            lambda value: callback(_tires_in_warning(value))
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="lights_turn_signal",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LightsTurnSignal(
            lambda value: callback(
                None if value is None else TURN_SIGNAL_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(TURN_SIGNAL_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="charge_rate_mile_per_hour",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ChargeRateMilePerHour(callback)
        ),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfSpeed.MILES_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryVehicleSensorEntityDescription(
        key="hvac_power_state",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HvacPower(
            lambda value: callback(
                None if value is None else HVAC_POWER_STATES.get(value)
            )
        ),
        device_class=SensorDeviceClass.ENUM,
        options=list(HVAC_POWER_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryTimeEntityDescription(SensorEntityDescription):
    """Describes Teslemetry Sensor entity."""

    variance: int
    streaming_listener: Callable[
        [TeslemetryStreamVehicle, Callable[[float | None], None]],
        Callable[[], None],
    ]
    streaming_firmware: str = "2024.26"
    streaming_unit: str


VEHICLE_TIME_DESCRIPTIONS: tuple[TeslemetryTimeEntityDescription, ...] = (
    TeslemetryTimeEntityDescription(
        key="charge_state_minutes_to_full_charge",
        streaming_listener=lambda vehicle, callback: vehicle.listen_TimeToFullCharge(
            callback
        ),
        streaming_unit="hours",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        variance=4,
    ),
    TeslemetryTimeEntityDescription(
        key="drive_state_active_route_minutes_to_arrival",
        streaming_listener=lambda vehicle, callback: vehicle.listen_MinutesToArrival(
            callback
        ),
        streaming_unit="minutes",
        device_class=SensorDeviceClass.TIMESTAMP,
        variance=1,
    ),
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryEnergySensorEntityDescription(SensorEntityDescription):
    """Describes Teslemetry Sensor entity."""

    value_fn: Callable[[StateType], StateType | datetime] = lambda x: x
    # The cloud live status doesn't report this, only a paired local gateway.
    local_only: bool = False


ENERGY_LIVE_DESCRIPTIONS: tuple[TeslemetryEnergySensorEntityDescription, ...] = (
    TeslemetryEnergySensorEntityDescription(
        key="solar_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="energy_left",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        local_only=True,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="total_pack_energy",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        local_only=True,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="percentage_charged",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        suggested_display_precision=2,
        value_fn=lambda value: value or 0,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="battery_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="load_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="grid_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="grid_services_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        value_fn=lambda value: value or 0,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="generator_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
    ),
    TeslemetryEnergySensorEntityDescription(
        key="island_status",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "on_grid",
            "off_grid",
            "off_grid_intentional",
            "off_grid_unintentional",
            "island_status_unknown",
        ],
    ),
)


@dataclass(frozen=True, kw_only=True)
class TeslemetrySensorEntityDescription(SensorEntityDescription):
    """Describes Teslemetry Sensor entity."""

    value_fn: Callable[[StateType], StateType] = lambda x: x


WALL_CONNECTOR_DESCRIPTIONS: tuple[TeslemetrySensorEntityDescription, ...] = (
    TeslemetrySensorEntityDescription(
        key="wall_connector_state",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetrySensorEntityDescription(
        key="wall_connector_fault_state",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetrySensorEntityDescription(
        key="wall_connector_power",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
    ),
    TeslemetrySensorEntityDescription(
        key="vin",
        value_fn=lambda vin: vin or "disconnected",
    ),
)

WALL_CONNECTOR_TOTALS_DESCRIPTION = SensorEntityDescription(
    key="wall_connector_energy",
    device_class=SensorDeviceClass.ENERGY,
    native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
    suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_display_precision=2,
    state_class=SensorStateClass.TOTAL,
)

ENERGY_INFO_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="vpp_backup_reserve_percent",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
    ),
)

ENERGY_HISTORY_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = tuple(
    SensorEntityDescription(
        key=key,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        suggested_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL,
        entity_registry_enabled_default=(
            key.startswith("total") or key == "grid_energy_imported"
        ),
    )
    for key in ENERGY_HISTORY_FIELDS
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryLocalSensorEntityDescription(SensorEntityDescription):
    """Describes a Teslemetry sensor read from the local gateway."""

    value_fn: Callable[[dict[str, Any]], StateType]


PV_STRINGS = ("A", "B", "C", "D", "E", "F")

ENERGY_LOCAL_COMPONENTS_DESCRIPTIONS: tuple[
    TeslemetryLocalSensorEntityDescription, ...
] = (
    *(
        TeslemetryLocalSensorEntityDescription(
            key=f"pv_string_{string.lower()}_voltage",
            value_fn=partial(
                component_float, kind="pch", name=f"PCH_PvVoltage{string}"
            ),
            device_class=SensorDeviceClass.VOLTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricPotential.VOLT,
            suggested_display_precision=1,
        )
        for string in PV_STRINGS
    ),
    *(
        TeslemetryLocalSensorEntityDescription(
            key=f"pv_string_{string.lower()}_current",
            # Idle strings report float noise, which the library reads as 0.
            value_fn=partial(pv_string_current, string=string),
            device_class=SensorDeviceClass.CURRENT,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
            suggested_display_precision=2,
        )
        for string in PV_STRINGS
    ),
    *(
        TeslemetryLocalSensorEntityDescription(
            key=f"pv_string_{string.lower()}_state",
            value_fn=partial(pv_string_state, string=string),
            options=list(PV_STRING_STATES),
            device_class=SensorDeviceClass.ENUM,
        )
        for string in PV_STRINGS
    ),
    TeslemetryLocalSensorEntityDescription(
        key="pv_power",
        value_fn=pv_power,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
    ),
)


def _meter_power(location: str) -> Callable[[dict[str, Any]], StateType]:
    """Return a function reading a meter location's power from the gateway status."""

    def value_fn(data: dict[str, Any]) -> StateType:
        return current_power(data).get(location)

    return value_fn


ENERGY_LOCAL_STATUS_DESCRIPTIONS: tuple[TeslemetryLocalSensorEntityDescription, ...] = (
    TeslemetryLocalSensorEntityDescription(
        key="solar_rgm_power",
        value_fn=_meter_power("SOLAR_RGM"),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalSensorEntityDescription(
        key="conductor_power",
        value_fn=_meter_power("CONDUCTOR"),
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        device_class=SensorDeviceClass.POWER,
        entity_registry_enabled_default=False,
    ),
)


ENERGY_LOCAL_CONFIG_DESCRIPTIONS: tuple[TeslemetryLocalSensorEntityDescription, ...] = (
    TeslemetryLocalSensorEntityDescription(
        key="grid_code",
        value_fn=lambda data: site_info(data).grid_code,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalSensorEntityDescription(
        key="country",
        value_fn=lambda data: site_info(data).country,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalSensorEntityDescription(
        key="distributor",
        value_fn=lambda data: site_info(data).distributor,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryLocalUnitSensorEntityDescription(SensorEntityDescription):
    """Describes a Teslemetry sensor of one battery unit read from the local gateway."""

    value_fn: Callable[[BatteryUnitReadings], StateType]


ENERGY_LOCAL_UNIT_DESCRIPTIONS: tuple[
    TeslemetryLocalUnitSensorEntityDescription, ...
] = (
    TeslemetryLocalUnitSensorEntityDescription(
        key="energy_remaining",
        value_fn=lambda readings: readings.energy_remaining,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="full_pack_energy",
        value_fn=lambda readings: readings.full_pack_energy,
        device_class=SensorDeviceClass.ENERGY_STORAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="percentage_charged",
        value_fn=lambda readings: readings.percentage_charged,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="battery_power",
        value_fn=lambda readings: readings.battery_power,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="ac_power",
        value_fn=lambda readings: readings.ac_power,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        suggested_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="ac_voltage_ab",
        value_fn=lambda readings: readings.ac_voltage_ab,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="ac_voltage_an",
        value_fn=lambda readings: readings.ac_voltage_an,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="ac_voltage_bn",
        value_fn=lambda readings: readings.ac_voltage_bn,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=1,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="ac_frequency",
        value_fn=lambda readings: readings.ac_frequency,
        device_class=SensorDeviceClass.FREQUENCY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_display_precision=2,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="pch_firmware",
        value_fn=lambda readings: readings.pch_firmware,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryLocalUnitSensorEntityDescription(
        key="pws_firmware",
        value_fn=lambda readings: readings.pws_firmware,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


def _total(values: Iterable[float | None]) -> float:
    """Return the exact decimal sum of the known values."""
    return float(sum(Decimal(str(value)) for value in values if value is not None))


def _only_cost(session: ChargingSession) -> tuple[str, float] | tuple[None, None]:
    """Return the currency and cost of a session billed in exactly one currency."""
    return (
        next(iter(session.costs.items())) if len(session.costs) == 1 else (None, None)
    )


@dataclass(frozen=True, kw_only=True)
class TeslemetryLastSuperchargerSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor of the most recent Supercharger session."""

    value_fn: Callable[[ChargingSession], StateType | datetime]
    unit_fn: Callable[[ChargingSession], str | None] | None = None


SUPERCHARGER_COST_PREFIX = "supercharger_cost_"
SUPERCHARGER_ENERGY_DESCRIPTION = SensorEntityDescription(
    key="supercharger_energy",
    device_class=SensorDeviceClass.ENERGY,
    # A corrected invoice can lower the total.
    state_class=SensorStateClass.TOTAL,
    native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    suggested_display_precision=2,
)
LAST_SUPERCHARGER_DESCRIPTIONS: tuple[
    TeslemetryLastSuperchargerSensorEntityDescription, ...
] = (
    TeslemetryLastSuperchargerSensorEntityDescription(
        key="last_supercharger_session",
        # Tesla's times are UTC when they carry no offset.
        value_fn=lambda session: (
            stop.replace(tzinfo=stop.tzinfo or dt_util.UTC)
            if (stop := session.charge_stop_date_time)
            else None
        ),
        device_class=SensorDeviceClass.TIMESTAMP,
    ),
    TeslemetryLastSuperchargerSensorEntityDescription(
        key="last_supercharger_energy",
        value_fn=lambda session: session.energy,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
    ),
    TeslemetryLastSuperchargerSensorEntityDescription(
        key="last_supercharger_cost",
        value_fn=lambda session: _only_cost(session)[1],
        unit_fn=lambda session: _only_cost(session)[0],
        device_class=SensorDeviceClass.MONETARY,
        suggested_display_precision=2,
    ),
    TeslemetryLastSuperchargerSensorEntityDescription(
        key="last_supercharger_location",
        value_fn=lambda session: session.site_location_name,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Teslemetry sensor platform from a config entry."""

    location_scope = Scope.VEHICLE_LOCATION in entry.runtime_data.scopes
    # Streaming vehicles are never polled, so their vehicle_config comes from metadata
    vehicles_metadata = entry.runtime_data.metadata_coordinator.data["vehicles"]
    entities: list[SensorEntity] = []
    for vehicle in entry.runtime_data.vehicles:
        hw4 = (
            vehicles_metadata[vehicle.vin].get("config", {}).get("driver_assist")
            == DRIVER_ASSIST_HW4
        )
        for description in VEHICLE_DESCRIPTIONS:
            if description.requires_location_scope and not location_scope:
                continue
            if (
                not vehicle.poll
                and description.streaming_listener
                and firmware_at_least(vehicle.firmware, description.streaming_firmware)
                and (not description.requires_hw4 or hw4)
            ):
                entities.append(TeslemetryStreamSensorEntity(vehicle, description))
            elif description.polling and vehicle.poll is not False:
                # poll may be None (unknown); only an explicit False is stream-only
                entities.append(TeslemetryVehicleSensorEntity(vehicle, description))

        for time_description in VEHICLE_TIME_DESCRIPTIONS:
            if not vehicle.poll and firmware_at_least(
                vehicle.firmware, time_description.streaming_firmware
            ):
                entities.append(
                    TeslemetryStreamTimeSensorEntity(vehicle, time_description)
                )
            else:
                entities.append(
                    TeslemetryVehicleTimeSensorEntity(vehicle, time_description)
                )

    entities.extend(
        TeslemetryEnergyLiveSensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if energysite.live_coordinator
        for description in ENERGY_LIVE_DESCRIPTIONS
        if description.key in energysite.live_coordinator.data
        or (
            description.key == "percentage_charged"
            and energysite.info_coordinator.data.get("components_battery")
        )
        or (
            description.key == "grid_services_power"
            and energysite.info_coordinator.data.get("components_grid_services_enabled")
        )
        or (description.local_only and isinstance(energysite.api, EnergySiteRouter))
    )

    entities.extend(
        TeslemetryEnergyLocalStatusSensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if (status_coordinator := energysite.local_status_coordinator)
        for description in ENERGY_LOCAL_STATUS_DESCRIPTIONS
        # Without a first status, add every sensor so they recover with the gateway.
        if status_coordinator.data is None
        or description.value_fn(status_coordinator.data) is not None
    )

    entities.extend(
        TeslemetryWallConnectorSensorEntity(energysite, din, description)
        for energysite in entry.runtime_data.energysites
        if energysite.live_coordinator
        for din in energysite.live_coordinator.data.get("wall_connectors", {})
        for description in WALL_CONNECTOR_DESCRIPTIONS
    )

    entities.extend(
        TeslemetryWallConnectorTotalsSensorEntity(
            energysite, din, WALL_CONNECTOR_TOTALS_DESCRIPTION
        )
        for energysite in entry.runtime_data.energysites
        if energysite.live_coordinator
        and energysite.wall_connector_totals_coordinator is not None
        for din in energysite.live_coordinator.data.get("wall_connectors", {})
    )

    entities.extend(
        TeslemetryEnergyInfoSensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        for description in ENERGY_INFO_DESCRIPTIONS
        if description.key in energysite.info_coordinator.data
    )

    entities.extend(
        TeslemetryEnergyHistorySensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        for description in ENERGY_HISTORY_DESCRIPTIONS
        if energysite.history_coordinator is not None
        and (
            "battery" not in description.key
            or energysite.info_coordinator.data.get("components_battery")
        )
        and (
            "solar" not in description.key
            or energysite.info_coordinator.data.get("components_solar")
        )
    )

    entities.extend(
        TeslemetryEnergyLocalSensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if (coordinator := energysite.local_components_coordinator)
        for description in ENERGY_LOCAL_COMPONENTS_DESCRIPTIONS
        # Without a first refresh, add every sensor so they recover with the gateway.
        if coordinator.data is None
        or description.value_fn(coordinator.data) is not None
    )

    entities.extend(
        TeslemetryEnergyLocalConfigSensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if (config_coordinator := energysite.local_config_coordinator)
        for description in ENERGY_LOCAL_CONFIG_DESCRIPTIONS
        # Without a first config, add every sensor so they recover with the gateway.
        if config_coordinator.data is None
        or description.value_fn(config_coordinator.data) is not None
    )

    # A paired site keeps its subentry while its gateway is unreachable.
    unpaired_unique_ids = {
        f"{energysite.id}-{description.key}"
        for energysite in entry.runtime_data.energysites
        if energysite.subentry_id is None
        for description in ENERGY_LOCAL_CONFIG_DESCRIPTIONS
    }
    entity_registry = er.async_get(hass)
    # Another account's entry can own the sensors of a site they share.
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if entity.domain == Platform.SENSOR and entity.unique_id in unpaired_unique_ids:
            entity_registry.async_remove(entity.entity_id)

    for energysite in entry.runtime_data.energysites:
        if energysite.local_components_coordinator is not None:
            _async_add_local_unit_sensors(entry, energysite, async_add_entities)

    if entry.runtime_data.stream is not None:
        entities.extend(
            (
                TeslemetryCreditBalanceSensor(
                    entry.unique_id or entry.entry_id, entry.runtime_data.stream
                ),
                TeslemetryCreditQuotaSensor(
                    entry.unique_id or entry.entry_id, entry.runtime_data.stream
                ),
            )
        )

    history_coordinator = entry.runtime_data.charging_history_coordinator
    if history_coordinator is not None:
        entities.extend(
            _async_setup_supercharger_sensors(
                hass, entry, history_coordinator, async_add_entities
            )
        )

    async_remove_stale_vehicle_entities(
        hass,
        entry.entry_id,
        Platform.SENSOR,
        {vehicle.vin for vehicle in entry.runtime_data.vehicles},
        {entity.unique_id for entity in entities if entity.unique_id},
    )
    async_add_entities(entities)


def _supercharger_sensors(
    vehicle: TeslemetryVehicleData,
    coordinator: TeslemetryChargingHistoryCoordinator,
    currencies: set[str],
    seed_zero: bool = False,
) -> list[SensorEntity]:
    """Return every Supercharger sensor of a vehicle billed in these currencies."""
    return [
        TeslemetrySuperchargerEnergySensorEntity(vehicle, coordinator),
        *(
            TeslemetryLastSuperchargerSensorEntity(vehicle, coordinator, description)
            for description in LAST_SUPERCHARGER_DESCRIPTIONS
        ),
        *(
            TeslemetrySuperchargerCostSensorEntity(
                vehicle, coordinator, currency, seed_zero
            )
            for currency in sorted(currencies)
        ),
    ]


@callback
def _async_setup_supercharger_sensors(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    coordinator: TeslemetryChargingHistoryCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> list[SensorEntity]:
    """Return the registered Supercharger sensors, and add others as reads reveal them."""
    vehicles = entry.runtime_data.vehicles
    registered = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.domain == Platform.SENSOR
    }
    known: list[SensorEntity] = []
    for vehicle in vehicles:
        cost_prefix = f"{vehicle.vin}-{SUPERCHARGER_COST_PREFIX}"
        currencies = {
            unique_id.removeprefix(cost_prefix)
            for unique_id in registered
            if unique_id.startswith(cost_prefix)
        }
        known.extend(
            sensor
            for sensor in _supercharger_sensors(vehicle, coordinator, currencies)
            if sensor.unique_id in registered
        )
    added = {sensor.unique_id for sensor in known}

    @callback
    def add_sensors() -> None:
        if coordinator.data is None:
            return
        sensors: list[SensorEntity] = []
        for vehicle in vehicles:
            # Existing history is a starting point, but the first cost of a vehicle
            # that is already tracked counts from zero.
            tracked = f"{vehicle.vin}-{SUPERCHARGER_ENERGY_DESCRIPTION.key}" in added
            if sessions := coordinator.data[vehicle.vin]:
                sensors.extend(
                    _supercharger_sensors(
                        vehicle,
                        coordinator,
                        {
                            currency
                            for session in sessions
                            for currency in session.costs
                        },
                        seed_zero=tracked,
                    )
                )
            else:
                sensors.append(
                    TeslemetrySuperchargerEnergySensorEntity(vehicle, coordinator)
                )
        new = [sensor for sensor in sensors if sensor.unique_id not in added]
        added.update(sensor.unique_id for sensor in new)
        if new:
            async_add_entities(new)

    # This also keeps the coordinator polling while no sensor exists yet.
    entry.async_on_unload(coordinator.async_add_listener(add_sensors))
    return known


class TeslemetrySuperchargerEnergySensorEntity(
    TeslemetryChargingHistoryEntity, SensorEntity
):
    """Lifetime energy billed in kWh at Superchargers for a vehicle."""

    entity_description = SUPERCHARGER_ENERGY_DESCRIPTION

    def __init__(
        self,
        data: TeslemetryVehicleData,
        coordinator: TeslemetryChargingHistoryCoordinator,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(data, coordinator, self.entity_description.key)

    @property
    @override
    def native_value(self) -> float:
        """Return the energy of all sessions."""
        return _total(session.energy for session in self.sessions)


class TeslemetrySuperchargerCostSensorEntity(
    TeslemetryChargingHistoryEntity, SensorEntity
):
    """Lifetime Supercharger cost in one currency for a vehicle."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_suggested_display_precision = 2

    def __init__(
        self,
        data: TeslemetryVehicleData,
        coordinator: TeslemetryChargingHistoryCoordinator,
        currency: str,
        seed_zero: bool,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(
            data, coordinator, f"{SUPERCHARGER_COST_PREFIX}{currency.lower()}"
        )
        self._currency = currency.upper()
        self._seed_zero = seed_zero
        self._attr_translation_key = "supercharger_cost"
        self._attr_translation_placeholders = {"currency": self._currency}
        self._attr_native_unit_of_measurement = self._currency

    @override
    async def async_added_to_hass(self) -> None:
        """Replace a seeded zero once it has been written as the first state."""
        await super().async_added_to_hass()
        if self._seed_zero:
            # Statistics count from the first state, so without a zero they would
            # miss the first session billed in this currency.
            handle = self.hass.loop.call_soon(self._async_finish_seed)
            self.async_on_remove(handle.cancel)

    @callback
    def _async_finish_seed(self) -> None:
        """Write the cost over the seeded zero."""
        self._seed_zero = False
        self.async_write_ha_state()

    @property
    @override
    def native_value(self) -> float:
        """Return the cost of all sessions billed in this currency."""
        if self._seed_zero:
            return 0.0
        return _total(session.costs.get(self._currency) for session in self.sessions)


class TeslemetryLastSuperchargerSensorEntity(
    TeslemetryChargingHistoryEntity, SensorEntity
):
    """A value of the most recent Supercharger session of a vehicle."""

    entity_description: TeslemetryLastSuperchargerSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        coordinator: TeslemetryChargingHistoryCoordinator,
        description: TeslemetryLastSuperchargerSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, coordinator, description.key)

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the value of the most recent session."""
        if not self.sessions:
            return None
        return self.entity_description.value_fn(self.sessions[0])

    @property
    @override
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit, which is the currency of the session for a cost."""
        if self.entity_description.unit_fn is None:
            return self.entity_description.native_unit_of_measurement
        return (
            self.entity_description.unit_fn(self.sessions[0]) if self.sessions else None
        )


class TeslemetryStreamSensorEntity(TeslemetryVehicleStreamEntity, RestoreSensor):
    """Base class for Teslemetry vehicle streaming sensors."""

    entity_description: TeslemetryVehicleSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryVehicleSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value

        if self.entity_description.streaming_listener is not None:
            self.async_on_remove(
                self.entity_description.streaming_listener(
                    self.vehicle.stream_vehicle, self._async_value_from_stream
                )
            )

    def _async_value_from_stream(self, value: StateType) -> None:
        """Update the value of the entity."""
        self._attr_native_value = value
        self.async_write_ha_state()


class TeslemetryVehicleSensorEntity(TeslemetryVehiclePollingEntity, SensorEntity):
    """Base class for Teslemetry vehicle metric sensors."""

    entity_description: TeslemetryVehicleSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryVehicleSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        if self.entity_description.nullable or self._value is not None:
            self._attr_available = True
            self._attr_native_value = self.entity_description.polling_value_fn(
                self._value
            )
        else:
            self._attr_available = False
            self._attr_native_value = None


class TeslemetryStreamTimeSensorEntity(TeslemetryVehicleStreamEntity, SensorEntity):
    """Base class for Teslemetry vehicle streaming sensors."""

    entity_description: TeslemetryTimeEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryTimeEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._get_timestamp = ignore_variance(
            func=lambda value: (
                dt_util.now()
                + timedelta(**{self.entity_description.streaming_unit: value})
            ),
            ignored_variance=timedelta(minutes=description.variance),
        )
        super().__init__(data, description.key)

    @override
    async def async_added_to_hass(self) -> None:
        """When entity is added to hass."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.entity_description.streaming_listener(
                self.vehicle.stream_vehicle, self._value_callback
            )
        )

    def _value_callback(self, value: float | None) -> None:
        """Update the value of the entity."""
        if value is None:
            self._attr_native_value = None
        else:
            self._attr_native_value = self._get_timestamp(value)
        self.async_write_ha_state()


class TeslemetryVehicleTimeSensorEntity(TeslemetryVehiclePollingEntity, SensorEntity):
    """Base class for Teslemetry vehicle time sensors."""

    entity_description: TeslemetryTimeEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryTimeEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._get_timestamp = ignore_variance(
            func=lambda value: dt_util.now() + timedelta(minutes=value),
            ignored_variance=timedelta(minutes=description.variance),
        )

        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_available = isinstance(self._value, int | float) and self._value > 0
        if self._attr_available:
            self._attr_native_value = self._get_timestamp(self._value)


class TeslemetryEnergyLiveSensorEntity(TeslemetryEnergyLiveEntity, SensorEntity):
    """Base class for Teslemetry energy site metric sensors."""

    entity_description: TeslemetryEnergySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryEnergySensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @property
    @override
    def available(self) -> bool:
        """Return if the sensor is available."""
        # Only the gateway serves local-only values, so the cloud stream's health
        # does not apply to them.
        if self.entity_description.local_only:
            return self.coordinator.local_live_available
        return super().available

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_available = not self.is_none
        self._attr_native_value = self.entity_description.value_fn(self._value)


class TeslemetryEnergyLocalStatusSensorEntity(
    TeslemetryEnergyLocalStatusEntity, SensorEntity
):
    """Teslemetry energy sensor read from the local gateway status."""

    entity_description: TeslemetryLocalSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryLocalSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class TeslemetryWallConnectorSensorEntity(TeslemetryWallConnectorEntity, SensorEntity):
    """Base class for Teslemetry energy site metric sensors."""

    entity_description: TeslemetrySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        din: str,
        description: TeslemetrySensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(
            data,
            din,
            description.key,
        )

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_native_value = self.entity_description.value_fn(self._value)


class TeslemetryEnergyInfoSensorEntity(TeslemetryEnergyInfoEntity, SensorEntity):
    """Base class for Teslemetry energy site metric sensors."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_available = not self.is_none
        self._attr_native_value = self._value


class TeslemetryEnergyLocalConfigSensorEntity(
    TeslemetryEnergyLocalConfigEntity, SensorEntity
):
    """Teslemetry energy sensor read from the local gateway configuration."""

    entity_description: TeslemetryLocalSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryLocalSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


class TeslemetryEnergyHistorySensorEntity(TeslemetryEnergyHistoryEntity, SensorEntity):
    """Base class for Tesla Fleet energy site metric sensors."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_native_value = self._value
        self._attr_last_reset = self.coordinator.data.get(PERIOD_START)


class TeslemetryWallConnectorTotalsSensorEntity(
    TeslemetryWallConnectorTotalsEntity, SensorEntity
):
    """Daily energy delivered by a Wall Connector."""

    entity_description: SensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        din: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, din, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        if PERIOD_START not in self.coordinator.data:
            self._attr_native_value = None
            self._attr_last_reset = None
            return
        # A Wall Connector with no session that day is absent from the totals.
        self._attr_native_value = self.coordinator.data[WALL_CONNECTOR_TOTALS].get(
            self.din, 0
        )
        self._attr_last_reset = self.coordinator.data[PERIOD_START]


class TeslemetryEnergyLocalSensorEntity(
    TeslemetryEnergyLocalComponentsEntity, SensorEntity
):
    """Teslemetry energy sensor read from the local gateway."""

    entity_description: TeslemetryLocalSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryLocalSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data)


@callback
def _async_add_local_unit_sensors(
    entry: TeslemetryConfigEntry,
    energysite: TeslemetryEnergyData,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of each battery unit as the local gateway reports them."""
    status = energysite.local_status_coordinator
    components = energysite.local_components_coordinator
    if TYPE_CHECKING:
        assert status
        assert components
    added: set[tuple[str, str]] = set()
    unsubscribes: list[CALLBACK_TYPE] = []

    @callback
    def stop_status_polling() -> None:
        while unsubscribes:
            unsubscribes.pop()()

    @callback
    def add_sensors() -> None:
        if (
            not components.last_update_success
            or (units := energysite.match_battery_units()) is None
        ):
            return
        stop_status_polling()
        sensors: list[TeslemetryEnergyLocalUnitSensorEntity] = []
        for unit_id, unit in units.items():
            readings = battery_unit_readings(components.data, unit)
            for description in ENERGY_LOCAL_UNIT_DESCRIPTIONS:
                key = (unit_id, description.key)
                if key not in added and description.value_fn(readings) is not None:
                    added.add(key)
                    sensors.append(
                        TeslemetryEnergyLocalUnitSensorEntity(
                            energysite, unit_id, unit, description
                        )
                    )
        if sensors:
            async_add_entities(sensors, config_subentry_id=energysite.subentry_id)

    # Listeners run in the order they were added, and the sensors must read a new
    # order of units only once it is matched.
    entry.async_on_unload(components.async_add_listener(add_sensors))
    add_sensors()
    if energysite.local_battery_units is None:
        # A coordinator only polls while it has listeners, and the status sensors
        # are disabled by default.
        unsubscribes.append(status.async_add_listener(add_sensors))
        entry.async_on_unload(stop_status_polling)


class TeslemetryEnergyLocalUnitSensorEntity(
    TeslemetryEnergyLocalUnitEntity, SensorEntity
):
    """Teslemetry sensor of one battery unit read from the local gateway."""

    entity_description: TeslemetryLocalUnitSensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        unit_id: str,
        unit: BatteryUnit,
        description: TeslemetryLocalUnitSensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self._energysite = data
        self._unit_id = unit_id
        super().__init__(data, unit_id, unit, description.key)

    @property
    @override
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        # A unit's position in the gateway's lists can change when a battery is added.
        units = self._energysite.local_battery_units
        if units is None or (unit := units.get(self._unit_id)) is None:
            return None
        return self.entity_description.value_fn(
            battery_unit_readings(self.coordinator.data, unit)
        )


class TeslemetryCreditBalanceSensor(RestoreSensor):
    """Entity for Teslemetry Credit balance."""

    _attr_has_entity_name = True
    stream: TeslemetryStream
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(self, uid: str, stream: TeslemetryStream) -> None:
        """Initialize common aspects of a Teslemetry entity."""

        self._attr_translation_key = "credit_balance"
        self._attr_unique_id = f"{uid}_credit_balance"
        self.stream = stream

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value

        self.async_on_remove(self.stream.listen_Balance(self._async_update))

    def _async_update(self, value: int) -> None:
        """Handle updated data from the coordinator."""
        self._attr_native_value = value
        self.async_write_ha_state()


class TeslemetryCreditQuotaSensor(RestoreSensor):
    """Entity for Teslemetry credit quota usage."""

    _attr_has_entity_name = True
    stream: TeslemetryStream
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, uid: str, stream: TeslemetryStream) -> None:
        """Initialize common aspects of a Teslemetry entity."""

        self._attr_translation_key = "credit_quota"
        self._attr_unique_id = f"{uid}_credit_quota"
        self.stream = stream

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        if (sensor_data := await self.async_get_last_sensor_data()) is not None:
            self._attr_native_value = sensor_data.native_value

        self.async_on_remove(self.stream.listen_Credits(self._async_update))

    def _async_update(self, credits: CreditsEvent) -> None:
        """Handle updated data from the stream."""
        fraction = credits.quota.get("fraction")
        if not isinstance(fraction, (float, int)) or isinstance(fraction, bool):
            return

        self._attr_native_value = fraction * 100
        self.async_write_ha_state()
