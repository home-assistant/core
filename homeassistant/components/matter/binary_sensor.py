"""Matter binary sensors."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, override

from chip.clusters import Objects as clusters
from chip.clusters.Objects import uint
from chip.clusters.Types import Nullable, NullValue
from matter_server.client.models import device_types

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.issue_registry import (
    IssueSeverity,
    async_create_issue,
    async_delete_issue,
)

from .const import DOMAIN
from .entity import MatterEntity, MatterEntityDescription
from .helpers import MatterConfigEntry, get_deprecated_entity_issue_id
from .models import MatterDiscoverySchema


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: MatterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Matter binary sensor from Config Entry."""
    matter = config_entry.runtime_data.adapter
    matter.register_platform_handler(Platform.BINARY_SENSOR, async_add_entities)


@dataclass(frozen=True, kw_only=True)
class MatterBinarySensorEntityDescription(
    BinarySensorEntityDescription, MatterEntityDescription
):
    """Describe Matter binary sensor entities."""


class MatterBinarySensor(MatterEntity, BinarySensorEntity):
    """Representation of a Matter binary sensor."""

    entity_description: MatterBinarySensorEntityDescription

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        value: bool | uint | int | Nullable | None
        value = self.get_matter_attribute_value(self._entity_info.primary_attribute)
        if value in (None, NullValue):
            value = None
        elif value_convert := self.entity_description.device_to_ha:
            value = value_convert(value)
        if TYPE_CHECKING:
            value = cast(bool | None, value)
        self._attr_is_on = value


class MatterBatterySensor(MatterBinarySensor):
    """Representation of a Matter low battery sensor.

    Also turns on for the battery alert of a smoke/CO alarm.
    """

    @callback
    @override
    def _update_from_device(self) -> None:
        """Update from device."""
        super()._update_from_device()
        if self.get_matter_attribute_value(
            clusters.SmokeCoAlarm.Attributes.BatteryAlert
        ) in (
            clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kWarning,
            clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kCritical,
        ):
            self._attr_is_on = True


class MatterDeprecatedBatteryAlertSensor(MatterBinarySensor):
    """Battery alert of a smoke/CO alarm that also has a battery sensor."""

    @override
    async def async_added_to_hass(self) -> None:
        """Create the deprecation issue."""
        await super().async_added_to_hass()
        self._async_create_issue()

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Update the entity ID in the deprecation issue."""
        super().async_entity_id_changed(old_entity_id)
        self._async_create_issue()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Delete the deprecation issue if the entity is disabled or removed."""
        await super().async_will_remove_from_hass()
        # Deleting the issue on unload would undo the user ignoring it
        if self.registry_entry is None or self.registry_entry.disabled:
            async_delete_issue(self.hass, DOMAIN, self._issue_id)

    @property
    def _issue_id(self) -> str:
        """Return the id of the deprecation issue."""
        return get_deprecated_entity_issue_id(cast(str, self.unique_id))

    @callback
    def _async_create_issue(self) -> None:
        """Create or update the deprecation issue."""
        async_create_issue(
            self.hass,
            DOMAIN,
            self._issue_id,
            breaks_in_ha_version="2027.8.0",
            config_entry_id=cast(
                MatterConfigEntry, self.platform.config_entry
            ).entry_id,
            is_fixable=False,
            severity=IssueSeverity.WARNING,
            translation_key="deprecated_battery_alert",
            translation_placeholders={"entity_id": self.entity_id},
        )


class MatterContactSensor(MatterBinarySensor):
    """Representation of a Matter contact (door/window) sensor as the device's primary entity."""

    _platform_translation_key = "door"


_PUMP_STATUS = clusters.PumpConfigurationAndControl.Bitmaps.PumpStatusBitmap
_VALVE_FAULT = clusters.ValveConfigurationAndControl.Bitmaps.ValveFaultBitmap

# Discovery schema(s) to map Matter Attributes to HA entities
DISCOVERY_SCHEMAS = [
    # device specific: translate Hue motion to sensor to HA Motion sensor
    # instead of generic occupancy sensor
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="HueMotionSensor",
            device_class=BinarySensorDeviceClass.MOTION,
            device_to_ha=lambda x: (x & 1 == 1) if x is not None else None,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.OccupancySensing.Attributes.Occupancy,),
        vendor_id=(4107,),
        product_name=("Hue motion sensor",),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="OccupancySensor",
            device_class=BinarySensorDeviceClass.OCCUPANCY,
            # The first bit = if occupied
            device_to_ha=lambda x: (x & 1 == 1) if x is not None else None,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.OccupancySensing.Attributes.Occupancy,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ThermostatOccupancySensor",
            device_class=BinarySensorDeviceClass.OCCUPANCY,
            # The first bit = if occupied
            device_to_ha=lambda x: (x & 1 == 1) if x is not None else None,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.Thermostat.Attributes.Occupancy,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="BatteryChargeLevel",
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=lambda x: (
                x != clusters.PowerSource.Enums.BatChargeLevelEnum.kOk
            ),
        ),
        entity_class=MatterBatterySensor,
        required_attributes=(clusters.PowerSource.Attributes.BatChargeLevel,),
        optional_attributes=(clusters.SmokeCoAlarm.Attributes.BatteryAlert,),
        # the battery alert can be known while the charge level is not
        allow_none_value=True,
    ),
    # BooleanState sensors (tied to device type)
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ContactSensor",
            device_class=BinarySensorDeviceClass.DOOR,
            # value is inverted on matter to what we expect
            device_to_ha=lambda x: not x,
        ),
        entity_class=MatterContactSensor,
        required_attributes=(clusters.BooleanState.Attributes.StateValue,),
        device_type=(device_types.ContactSensor,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="WaterLeakDetector",
            translation_key="water_leak",
            device_class=BinarySensorDeviceClass.MOISTURE,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.BooleanState.Attributes.StateValue,),
        device_type=(device_types.WaterLeakDetector,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="WaterFreezeDetector",
            translation_key="water_freeze",
            device_class=BinarySensorDeviceClass.COLD,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.BooleanState.Attributes.StateValue,),
        device_type=(device_types.WaterFreezeDetector,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="RainSensor",
            translation_key="rain",
            device_class=BinarySensorDeviceClass.MOISTURE,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.BooleanState.Attributes.StateValue,),
        device_type=(device_types.RainSensor,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="LockDoorStateSensor",
            device_class=BinarySensorDeviceClass.DOOR,
            device_to_ha={
                clusters.DoorLock.Enums.DoorStateEnum.kDoorOpen: True,
                clusters.DoorLock.Enums.DoorStateEnum.kDoorJammed: True,
                clusters.DoorLock.Enums.DoorStateEnum.kDoorForcedOpen: True,
                clusters.DoorLock.Enums.DoorStateEnum.kDoorClosed: False,
            }.get,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.DoorLock.Attributes.DoorState,),
        featuremap_contains=clusters.DoorLock.Bitmaps.Feature.kDoorPositionSensor,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="LockActuatorEnabledSensor",
            translation_key="actuator",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.DoorLock.Attributes.ActuatorEnabled,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmDeviceMutedSensor",
            device_to_ha=lambda x: (
                x == clusters.SmokeCoAlarm.Enums.MuteStateEnum.kMuted
            ),
            translation_key="muted",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.DeviceMuted,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmEndfOfServiceSensor",
            device_to_ha=lambda x: (
                x == clusters.SmokeCoAlarm.Enums.EndOfServiceEnum.kExpired
            ),
            translation_key="end_of_service",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.EndOfServiceAlert,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmBatteryAlertSensor",
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
            translation_key="battery_alert",
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.BatteryAlert,),
        absent_attributes=(clusters.PowerSource.Attributes.BatChargeLevel,),
    ),
    # Deprecated in HA 2027.2, remove in 2027.8
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmBatteryAlertSensor",
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
            translation_key="battery_alert",
            device_class=BinarySensorDeviceClass.BATTERY,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterDeprecatedBatteryAlertSensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.BatteryAlert,),
        deprecated=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmTestInProgressSensor",
            translation_key="test_in_progress",
            device_class=BinarySensorDeviceClass.RUNNING,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.TestInProgress,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmHardwareFaultAlertSensor",
            translation_key="hardware_fault",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.HardwareFaultAlert,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmSmokeStateSensor",
            device_class=BinarySensorDeviceClass.SMOKE,
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.SmokeState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmCOStateSensor",
            device_class=BinarySensorDeviceClass.CO,
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.COState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmInterconnectSmokeAlarmSensor",
            device_class=BinarySensorDeviceClass.SMOKE,
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
            translation_key="interconnected_smoke_alarm",
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.InterconnectSmokeAlarm,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="SmokeCoAlarmInterconnectCOAlarmSensor",
            device_class=BinarySensorDeviceClass.CO,
            device_to_ha=lambda x: (
                x != clusters.SmokeCoAlarm.Enums.AlarmStateEnum.kNormal
            ),
            translation_key="interconnected_co_alarm",
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.SmokeCoAlarm.Attributes.InterconnectCOAlarm,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="EnergyEvseChargingStatusSensor",
            translation_key="evse_charging_status",
            device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
            device_to_ha={
                clusters.EnergyEvse.Enums.StateEnum.kNotPluggedIn: False,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInNoDemand: False,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInDemand: False,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInCharging: True,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInDischarging: False,
                clusters.EnergyEvse.Enums.StateEnum.kSessionEnding: False,
                clusters.EnergyEvse.Enums.StateEnum.kFault: False,
            }.get,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.EnergyEvse.Attributes.State,),
        allow_multi=True,  # also used for sensor entity
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="EnergyEvseDischargingStatusSensor",
            translation_key="evse_discharging_status",
            device_to_ha=lambda x: (
                x == clusters.EnergyEvse.Enums.StateEnum.kPluggedInDischarging
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.EnergyEvse.Attributes.State,),
        featuremap_contains=clusters.EnergyEvse.Bitmaps.Feature.kV2x,
        allow_multi=True,  # also used for sensor entity
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="EnergyEvsePlugStateSensor",
            translation_key="evse_plug",
            device_class=BinarySensorDeviceClass.PLUG,
            device_to_ha={
                clusters.EnergyEvse.Enums.StateEnum.kNotPluggedIn: False,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInNoDemand: True,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInDemand: True,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInCharging: True,
                clusters.EnergyEvse.Enums.StateEnum.kPluggedInDischarging: True,
                clusters.EnergyEvse.Enums.StateEnum.kSessionEnding: False,
                clusters.EnergyEvse.Enums.StateEnum.kFault: False,
            }.get,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.EnergyEvse.Attributes.State,),
        allow_multi=True,  # also used for sensor entity
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="EnergyEvseSupplyStateSensor",
            translation_key="evse_supply_state",
            device_class=BinarySensorDeviceClass.RUNNING,
            device_to_ha={
                clusters.EnergyEvse.Enums.SupplyStateEnum.kDisabled: False,
                clusters.EnergyEvse.Enums.SupplyStateEnum.kChargingEnabled: True,
                clusters.EnergyEvse.Enums.SupplyStateEnum.kDischargingEnabled: False,
                clusters.EnergyEvse.Enums.SupplyStateEnum.kDisabledError: False,
                clusters.EnergyEvse.Enums.SupplyStateEnum.kDisabledDiagnostics: False,
                clusters.EnergyEvse.Enums.SupplyStateEnum.kEnabled: True,
            }.get,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.EnergyEvse.Attributes.SupplyState,),
        allow_multi=True,  # also used for sensor entity
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="WaterHeaterManagementBoostStateSensor",
            translation_key="boost_state",
            device_to_ha=lambda x: (
                x == clusters.WaterHeaterManagement.Enums.BoostStateEnum.kActive
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.WaterHeaterManagement.Attributes.BoostState,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="PumpFault",
            translation_key="pump_fault",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            # DeviceFault or SupplyFault bit enabled
            device_to_ha=lambda x: bool(
                x & (_PUMP_STATUS.kDeviceFault | _PUMP_STATUS.kSupplyFault)
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.PumpConfigurationAndControl.Attributes.PumpStatus,
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="PumpStatusRunning",
            translation_key="pump_running",
            device_class=BinarySensorDeviceClass.RUNNING,
            device_to_ha=lambda x: bool(x & _PUMP_STATUS.kRunning),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.PumpConfigurationAndControl.Attributes.PumpStatus,
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="DishwasherAlarmInflowError",
            translation_key="dishwasher_alarm_inflow",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=lambda x: bool(
                x & clusters.DishwasherAlarm.Bitmaps.AlarmBitmap.kInflowError
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.DishwasherAlarm.Attributes.State,),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="DishwasherAlarmDoorError",
            translation_key="alarm_door",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=lambda x: bool(
                x & clusters.DishwasherAlarm.Bitmaps.AlarmBitmap.kDoorError
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.DishwasherAlarm.Attributes.State,),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ValveConfigurationAndControlValveFault_GeneralFault",
            translation_key="valve_fault_general_fault",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            # GeneralFault bit from ValveFault attribute
            device_to_ha=lambda x: bool(x & _VALVE_FAULT.kGeneralFault),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.ValveConfigurationAndControl.Attributes.ValveFault,
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ValveConfigurationAndControlValveFault_Blocked",
            translation_key="valve_fault_blocked",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            # Blocked bit from ValveFault attribute
            device_to_ha=lambda x: bool(x & _VALVE_FAULT.kBlocked),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.ValveConfigurationAndControl.Attributes.ValveFault,
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ValveConfigurationAndControlValveFault_Leaking",
            translation_key="valve_fault_leaking",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            # Leaking bit from ValveFault attribute
            device_to_ha=lambda x: bool(x & _VALVE_FAULT.kLeaking),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.ValveConfigurationAndControl.Attributes.ValveFault,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="RefrigeratorAlarmDoorOpen",
            translation_key="alarm_door",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            device_to_ha=lambda x: bool(
                x & clusters.RefrigeratorAlarm.Bitmaps.AlarmBitmap.kDoorOpen
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.RefrigeratorAlarm.Attributes.State,),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="WindowCoveringConfigStatusOperational",
            translation_key="config_status_operational",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            # unset Operational bit from ConfigStatus bitmap means problem
            device_to_ha=lambda x: (
                not bool(x & clusters.WindowCovering.Bitmaps.ConfigStatus.kOperational)
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.WindowCovering.Attributes.ConfigStatus,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ThermostatRemoteSensing_LocalTemperature",
            translation_key="thermostat_remote_sensing_local_temperature",
            entity_category=EntityCategory.DIAGNOSTIC,
            # LocalTemperature bit from RemoteSensing attribute
            device_to_ha=lambda x: bool(
                x & clusters.Thermostat.Bitmaps.RemoteSensingBitmap.kLocalTemperature
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.Thermostat.Attributes.RemoteSensing,),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ThermostatRemoteSensing_OutdoorTemperature",
            translation_key="thermostat_remote_sensing_outdoor_temperature",
            entity_category=EntityCategory.DIAGNOSTIC,
            # OutdoorTemperature bit from RemoteSensing attribute
            device_to_ha=lambda x: bool(
                x & clusters.Thermostat.Bitmaps.RemoteSensingBitmap.kOutdoorTemperature
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.Thermostat.Attributes.RemoteSensing,
            clusters.Thermostat.Attributes.OutdoorTemperature,
        ),
        allow_multi=True,
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="ThermostatRemoteSensing_Occupancy",
            translation_key="thermostat_remote_sensing_occupancy",
            entity_category=EntityCategory.DIAGNOSTIC,
            # Occupancy bit from RemoteSensing attribute
            device_to_ha=lambda x: bool(
                x & clusters.Thermostat.Bitmaps.RemoteSensingBitmap.kOccupancy
            ),
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.Thermostat.Attributes.RemoteSensing,),
        featuremap_contains=clusters.Thermostat.Bitmaps.Feature.kOccupancy,
        allow_multi=True,
    ),
    # GeneralDiagnostics active fault sensors
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="GeneralDiagnosticsActiveHardwareFaults",
            translation_key="active_hardware_faults",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            device_to_ha=bool,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.GeneralDiagnostics.Attributes.ActiveHardwareFaults,
        ),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="GeneralDiagnosticsActiveRadioFaults",
            translation_key="active_radio_faults",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            device_to_ha=bool,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(clusters.GeneralDiagnostics.Attributes.ActiveRadioFaults,),
    ),
    MatterDiscoverySchema(
        platform=Platform.BINARY_SENSOR,
        entity_description=MatterBinarySensorEntityDescription(
            key="GeneralDiagnosticsActiveNetworkFaults",
            translation_key="active_network_faults",
            device_class=BinarySensorDeviceClass.PROBLEM,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
            device_to_ha=bool,
        ),
        entity_class=MatterBinarySensor,
        required_attributes=(
            clusters.GeneralDiagnostics.Attributes.ActiveNetworkFaults,
        ),
    ),
]
