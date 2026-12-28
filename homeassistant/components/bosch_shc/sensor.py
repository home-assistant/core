"""Platform for sensor integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, override

from boschshcpy import (
    BatteryLevelService,
    CommunicationQualityMixin,
    PowerMeterMixin,
    SHCBatteryDevice,
    SHCClimateControl,
    SHCLightControl,
    SHCLightSwitchBSM,
    SHCMicromoduleShutterControl,
    SHCMotionDetector2,
    SHCOutdoorSiren,
    SHCRoomThermostat2,
    SHCSession,
    SHCShutterControl,
    SHCSmartPlug,
    SHCSmartPlugCompact,
    SHCThermostat,
    SHCTwinguard,
    SHCWallThermostat,
    TerminalConfiguration,
)
from boschshcpy.device import SHCDevice

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfRatio,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import BoschConfigEntry
from .const import DOMAIN
from .entity import SHCEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class SHCSensorEntityDescription[_DeviceT: SHCDevice](SensorEntityDescription):
    """Describes a SHC sensor.

    Never share one instance across descriptions for different device types.
    """

    value_fn: Callable[[_DeviceT], StateType | datetime]
    attributes_fn: Callable[[_DeviceT], dict[str, Any]] | None = None


type _PowerMeterDevice = (
    SHCSmartPlug | SHCLightSwitchBSM | SHCLightControl | SHCMicromoduleShutterControl
)
type _YieldDevice = PowerMeterMixin

TEMPERATURE_SENSOR = "temperature"
HUMIDITY_SENSOR = "humidity"
VALVE_TAPPET_SENSOR = "valvetappet"
VALVE_TAPPET_STATE_SENSOR = "valve_tappet_state"
PURITY_SENSOR = "purity"
AIR_QUALITY_SENSOR = "airquality"
TEMPERATURE_RATING_SENSOR = "temperature_rating"
HUMIDITY_RATING_SENSOR = "humidity_rating"
PURITY_RATING_SENSOR = "purity_rating"
POWER_SENSOR = "power"
ENERGY_SENSOR = "energy"
ENERGY_YIELD_SENSOR = "energy_yield"
COMMUNICATION_QUALITY_SENSOR = "communication_quality"
FLOOR_TEMPERATURE_SENSOR = "floor_temperature"
SIREN_BATTERY_SENSOR = "siren_battery"
SIREN_MAIN_POWER_SENSOR = "siren_main_power"
SIREN_SOLAR_CHARGING_SENSOR = "siren_solar_charging"
BATTERY_LEVEL_SENSOR = "battery_level"
REFERENCE_MOVING_TIME_TTB_SENSOR = "reference_moving_time_top_to_bottom"
REFERENCE_MOVING_TIME_BTT_SENSOR = "reference_moving_time_bottom_to_top"

_FLOOR_SENSOR_TERMINAL_TYPES = {
    TerminalConfiguration.Type.FLOOR_SENSOR_CONNECTED,
    TerminalConfiguration.Type.FLOOR_SENSOR_USED_FOR_REGULATION,
    TerminalConfiguration.Type.FLOOR_SENSOR_DISPLAYED,
    TerminalConfiguration.Type.FLOOR_SENSOR_DISPLAYED_AND_USED_FOR_REGULATION,
}


def _valve_tappet_state_value(device: SHCThermostat) -> str | None:
    """Return the valve motor status enum string, or None on unknown value."""
    try:
        return str(device.valvestate.name.lower())
    except ValueError, AttributeError:
        return None


_THERMOSTAT_TEMPERATURE_DESCRIPTION: SHCSensorEntityDescription[SHCThermostat] = (
    SHCSensorEntityDescription(
        key=TEMPERATURE_SENSOR,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda device: device.temperature,
    )
)
_MOTION_DETECTOR2_TEMPERATURE_DESCRIPTION: SHCSensorEntityDescription[
    SHCMotionDetector2
] = SHCSensorEntityDescription(
    key=TEMPERATURE_SENSOR,
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    value_fn=lambda device: device.temperature,
)
_VALVE_TAPPET_DESCRIPTION: SHCSensorEntityDescription[SHCThermostat] = (
    SHCSensorEntityDescription(
        key=VALVE_TAPPET_SENSOR,
        translation_key=VALVE_TAPPET_SENSOR,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        # Superseded by the "valve" platform's position entity; kept
        # available (opt-in) for anyone already relying on the raw percentage.
        entity_registry_enabled_default=False,
        suggested_display_precision=0,
        value_fn=lambda device: device.position,
        # Kept for anyone already reading this attribute in a template or
        # automation, even though the same value is now also a first-class
        # sensor below (_VALVE_TAPPET_STATE_DESCRIPTION).
        attributes_fn=lambda device: {"valve_tappet_state": device.valvestate.name},
    )
)
_VALVE_TAPPET_STATE_DESCRIPTION: SHCSensorEntityDescription[SHCThermostat] = (
    SHCSensorEntityDescription(
        key=VALVE_TAPPET_STATE_SENSOR,
        translation_key=VALVE_TAPPET_STATE_SENSOR,
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=[
            "valve_adaption_successful",
            "valve_adaption_in_progress",
            "valve_adaption_requested",
            "range_too_big",
            "range_too_small",
            "run_to_start_position",
            "start_position_requested",
            "in_start_position",
            "not_available",
            "no_valve_body_error",
            "no_motor_error",
            "valve_too_tight",
            "fix_motor_logic_requested",
            "fix_motor_logic_in_progress",
            "fix_motor_logic_successful",
            "error",
            "unknown",
        ],
        value_fn=_valve_tappet_state_value,
    )
)
_WALLTHERMOSTAT_TEMPERATURE_DESCRIPTION: SHCSensorEntityDescription[
    SHCWallThermostat
] = SHCSensorEntityDescription(
    key=TEMPERATURE_SENSOR,
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    value_fn=lambda device: device.temperature,
)
_WALLTHERMOSTAT_HUMIDITY_DESCRIPTION: SHCSensorEntityDescription[SHCWallThermostat] = (
    SHCSensorEntityDescription(
        key=HUMIDITY_SENSOR,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        value_fn=lambda device: device.humidity,
    )
)
_FLOOR_TEMPERATURE_DESCRIPTION: SHCSensorEntityDescription[SHCRoomThermostat2] = (
    SHCSensorEntityDescription(
        key=FLOOR_TEMPERATURE_SENSOR,
        translation_key=FLOOR_TEMPERATURE_SENSOR,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda device: device.terminal_temperature,
    )
)
_BATTERY_LEVEL_STATES: dict[BatteryLevelService.State, str] = {
    BatteryLevelService.State.OK: "ok",
    BatteryLevelService.State.LOW_BATTERY: "low_battery",
    BatteryLevelService.State.CRITICAL_LOW: "critically_low_battery",
    BatteryLevelService.State.CRITICALLY_LOW_BATTERY: "critically_low_battery",
}
_BATTERY_LEVEL_DESCRIPTION: SHCSensorEntityDescription[SHCBatteryDevice] = (
    SHCSensorEntityDescription(
        key=BATTERY_LEVEL_SENSOR,
        translation_key=BATTERY_LEVEL_SENSOR,
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        options=[
            "ok",
            "low_battery",
            "critically_low_battery",
        ],
        value_fn=lambda device: _BATTERY_LEVEL_STATES.get(device.batterylevel),
    )
)
_NEXT_SETPOINT_DESCRIPTIONS: tuple[
    SHCSensorEntityDescription[SHCClimateControl], ...
] = (
    SHCSensorEntityDescription(
        key="next_setpoint_temperature",
        translation_key="next_setpoint_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: device.next_setpoint_temperature,
    ),
    SHCSensorEntityDescription(
        key="next_setpoint_change",
        translation_key="next_setpoint_change",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: (
            dt_util.parse_datetime(change)
            if (change := device.next_setpoint_temperature_change) is not None
            else None
        ),
    ),
    SHCSensorEntityDescription(
        key="next_operation_mode",
        translation_key="next_operation_mode",
        device_class=SensorDeviceClass.ENUM,
        options=["automatic", "manual"],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: (
            mode.value.lower()
            if (mode := device.next_operation_mode) is not None
            else None
        ),
    ),
)
_TWINGUARD_TEMPERATURE_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=TEMPERATURE_SENSOR,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda device: device.temperature,
    )
)
_TWINGUARD_HUMIDITY_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=HUMIDITY_SENSOR,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        value_fn=lambda device: device.humidity,
    )
)
_PURITY_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=PURITY_SENSOR,
        translation_key=PURITY_SENSOR,
        native_unit_of_measurement=UnitOfRatio.PARTS_PER_MILLION,
        value_fn=lambda device: device.purity,
    )
)
_AIR_QUALITY_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=AIR_QUALITY_SENSOR,
        translation_key="air_quality",
        value_fn=lambda device: device.combined_rating.name,
        attributes_fn=lambda device: {
            "rating_description": device.description,
        },
    )
)
_TEMPERATURE_RATING_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=TEMPERATURE_RATING_SENSOR,
        translation_key=TEMPERATURE_RATING_SENSOR,
        value_fn=lambda device: device.temperature_rating.name,
    )
)
_HUMIDITY_RATING_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=HUMIDITY_RATING_SENSOR,
        translation_key=HUMIDITY_RATING_SENSOR,
        value_fn=lambda device: device.humidity_rating.name,
    )
)
_PURITY_RATING_DESCRIPTION: SHCSensorEntityDescription[SHCTwinguard] = (
    SHCSensorEntityDescription(
        key=PURITY_RATING_SENSOR,
        translation_key=PURITY_RATING_SENSOR,
        value_fn=lambda device: device.purity_rating.name,
    )
)
_POWER_DESCRIPTION: SHCSensorEntityDescription[_PowerMeterDevice] = (
    SHCSensorEntityDescription(
        key=POWER_SENSOR,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda device: device.powerconsumption,
    )
)
_ENERGY_DESCRIPTION: SHCSensorEntityDescription[_PowerMeterDevice] = (
    SHCSensorEntityDescription(
        key=ENERGY_SENSOR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda device: device.energyconsumption / 1000.0,
    )
)
_ENERGY_YIELD_DESCRIPTION: SHCSensorEntityDescription[_YieldDevice] = (
    SHCSensorEntityDescription(
        key=ENERGY_YIELD_SENSOR,
        translation_key=ENERGY_YIELD_SENSOR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        value_fn=lambda device: (
            None if device.energy_yield is None else device.energy_yield / 1000.0
        ),
    )
)
_COMPACT_POWER_DESCRIPTION: SHCSensorEntityDescription[SHCSmartPlugCompact] = (
    SHCSensorEntityDescription(
        key=POWER_SENSOR,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_fn=lambda device: device.powerconsumption,
    )
)
_COMPACT_ENERGY_DESCRIPTION: SHCSensorEntityDescription[SHCSmartPlugCompact] = (
    SHCSensorEntityDescription(
        key=ENERGY_SENSOR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_fn=lambda device: device.energyconsumption / 1000.0,
    )
)
_COMMUNICATION_QUALITY_DESCRIPTION: SHCSensorEntityDescription[
    CommunicationQualityMixin
] = SHCSensorEntityDescription(
    key=COMMUNICATION_QUALITY_SENSOR,
    translation_key=COMMUNICATION_QUALITY_SENSOR,
    value_fn=lambda device: device.communicationquality.name,
)


_SIREN_BATTERY_DESCRIPTION: SHCSensorEntityDescription[SHCOutdoorSiren] = (
    SHCSensorEntityDescription(
        key=SIREN_BATTERY_SENSOR,
        translation_key=SIREN_BATTERY_SENSOR,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=UnitOfRatio.PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda device: (
            device.power_supply.battery_percentage_remaining
            if device.power_supply
            else None
        ),
    )
)
_SIREN_MAIN_POWER_DESCRIPTION: SHCSensorEntityDescription[SHCOutdoorSiren] = (
    SHCSensorEntityDescription(
        key=SIREN_MAIN_POWER_SENSOR,
        translation_key=SIREN_MAIN_POWER_SENSOR,
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=["battery", "solar", "v12", "v230", "unknown"],
        value_fn=lambda device: (
            device.power_supply.main_power_supply.name.lower()
            if device.power_supply
            else None
        ),
    )
)
_SIREN_SOLAR_CHARGING_DESCRIPTION: SHCSensorEntityDescription[SHCOutdoorSiren] = (
    SHCSensorEntityDescription(
        key=SIREN_SOLAR_CHARGING_SENSOR,
        translation_key=SIREN_SOLAR_CHARGING_SENSOR,
        device_class=SensorDeviceClass.ENUM,
        entity_category=EntityCategory.DIAGNOSTIC,
        options=["bad", "medium", "good", "unknown"],
        value_fn=lambda device: (
            device.power_supply.solar_charging_score.name.lower()
            if device.power_supply
            else None
        ),
    )
)

_REFERENCE_MOVING_TIME_TTB_DESCRIPTION: SHCSensorEntityDescription[
    SHCShutterControl
] = SHCSensorEntityDescription(
    key=REFERENCE_MOVING_TIME_TTB_SENSOR,
    translation_key=REFERENCE_MOVING_TIME_TTB_SENSOR,
    device_class=SensorDeviceClass.DURATION,
    native_unit_of_measurement=UnitOfTime.SECONDS,
    entity_category=EntityCategory.DIAGNOSTIC,
    value_fn=lambda device: (
        ms / 1000
        if (ms := device.reference_moving_time_top_to_bottom_ms) is not None
        else None
    ),
)
_REFERENCE_MOVING_TIME_BTT_DESCRIPTION: SHCSensorEntityDescription[
    SHCShutterControl
] = SHCSensorEntityDescription(
    key=REFERENCE_MOVING_TIME_BTT_SENSOR,
    translation_key=REFERENCE_MOVING_TIME_BTT_SENSOR,
    device_class=SensorDeviceClass.DURATION,
    native_unit_of_measurement=UnitOfTime.SECONDS,
    entity_category=EntityCategory.DIAGNOSTIC,
    value_fn=lambda device: (
        ms / 1000
        if (ms := device.reference_moving_time_bottom_to_top_ms) is not None
        else None
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: BoschConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the SHC sensor platform."""
    session = config_entry.runtime_data

    shc_info = session.information
    if TYPE_CHECKING:
        assert shc_info is not None and shc_info.unique_id is not None

    entities: list[SensorEntity] = [
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.thermostats
        for description in (
            _THERMOSTAT_TEMPERATURE_DESCRIPTION,
            _VALVE_TAPPET_DESCRIPTION,
            _VALVE_TAPPET_STATE_DESCRIPTION,
        )
    ]

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.wallthermostats
        for description in (
            _WALLTHERMOSTAT_TEMPERATURE_DESCRIPTION,
            _WALLTHERMOSTAT_HUMIDITY_DESCRIPTION,
        )
    )

    for room_thermostat in session.device_helper.roomthermostats:
        room_thermostat_descriptions: list[SHCSensorEntityDescription[Any]] = [
            _WALLTHERMOSTAT_TEMPERATURE_DESCRIPTION
        ]
        if room_thermostat.supports_humidity:
            room_thermostat_descriptions.append(_WALLTHERMOSTAT_HUMIDITY_DESCRIPTION)
        if (
            room_thermostat.terminal_type in _FLOOR_SENSOR_TERMINAL_TYPES
            and room_thermostat.terminal_temperature is not None
        ):
            room_thermostat_descriptions.append(_FLOOR_TEMPERATURE_DESCRIPTION)
        entities.extend(
            SHCSensor(
                hass,
                room_thermostat,
                description,
                shc_info.unique_id,
                config_entry.entry_id,
            )
            for description in room_thermostat_descriptions
        )

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
            room_name=session.room(device.room_id).name,
        )
        for device in session.device_helper.climate_controls
        for description in _NEXT_SETPOINT_DESCRIPTIONS
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.twinguards
        for description in (
            _TWINGUARD_TEMPERATURE_DESCRIPTION,
            _TWINGUARD_HUMIDITY_DESCRIPTION,
            _PURITY_DESCRIPTION,
            _AIR_QUALITY_DESCRIPTION,
            _TEMPERATURE_RATING_DESCRIPTION,
            _HUMIDITY_RATING_DESCRIPTION,
            _PURITY_RATING_DESCRIPTION,
        )
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            _BATTERY_LEVEL_DESCRIPTION,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in (
            *session.device_helper.motion_detectors,
            *session.device_helper.motion_detectors2,
            *session.device_helper.shutter_contacts,
            *session.device_helper.shutter_contacts2,
            *session.device_helper.smoke_detectors,
            *session.device_helper.thermostats,
            *session.device_helper.twinguards,
            *session.device_helper.universal_switches,
            *session.device_helper.wallthermostats,
            *session.device_helper.roomthermostats,
            *session.device_helper.water_leakage_detectors,
            *session.device_helper.outdoor_sirens,
        )
        if device.supports_batterylevel
    )

    power_meter_devices: list[_PowerMeterDevice] = [
        *session.device_helper.smart_plugs,
        *session.device_helper.light_switches_bsm,
        *session.device_helper.micromodule_light_controls,
        *session.device_helper.micromodule_shutter_controls,
        *session.device_helper.micromodule_blinds,
    ]
    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in power_meter_devices
        for description in (_POWER_DESCRIPTION, _ENERGY_DESCRIPTION)
    )

    # Smart Plug [+M] in Mini-PV mode reports PV production separately.
    yield_devices: list[_YieldDevice] = [
        device
        for device in (
            *session.device_helper.smart_plugs,
            *session.device_helper.smart_plugs_compact,
        )
        if device.supports_energy_yield
    ]
    entities.extend(
        SHCSensor(
            hass,
            device,
            _ENERGY_YIELD_DESCRIPTION,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in yield_devices
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.smart_plugs_compact
        for description in (
            _COMPACT_POWER_DESCRIPTION,
            _COMPACT_ENERGY_DESCRIPTION,
        )
    )

    communication_quality_devices: list[CommunicationQualityMixin] = [
        *session.device_helper.smart_plugs_compact,
        *session.device_helper.micromodule_shutter_controls,
        *session.device_helper.micromodule_blinds,
        *session.device_helper.shutter_contacts2,
    ]
    entities.extend(
        SHCSensor(
            hass,
            device,
            _COMMUNICATION_QUALITY_DESCRIPTION,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in communication_quality_devices
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.outdoor_sirens
        if device.supports_power_supply
        for description in (
            _SIREN_BATTERY_DESCRIPTION,
            _SIREN_MAIN_POWER_DESCRIPTION,
            _SIREN_SOLAR_CHARGING_DESCRIPTION,
        )
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            _MOTION_DETECTOR2_TEMPERATURE_DESCRIPTION,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in session.device_helper.motion_detectors2
    )

    entities.extend(
        SHCSensor(
            hass,
            device,
            description,
            shc_info.unique_id,
            config_entry.entry_id,
        )
        for device in (
            *session.device_helper.shutter_controls,
            *session.device_helper.micromodule_shutter_controls,
            *session.device_helper.micromodule_blinds,
        )
        for description in (
            _REFERENCE_MOVING_TIME_TTB_DESCRIPTION,
            _REFERENCE_MOVING_TIME_BTT_DESCRIPTION,
        )
    )

    async_add_entities(entities)

    async_add_entities(
        [SHCOpenWindowsSensor(session=session, parent_id=shc_info.unique_id)],
        update_before_add=True,
    )


class SHCOpenWindowsSensor(SensorEntity):
    """Whole-home summary of open doors/windows (official OpenAPI spec).

    Not tied to one SHC device, so this does not inherit SHCEntity — it's
    scoped to the config entry and linked to the hub device directly. The
    underlying doors-windows/openwindows endpoint is a plain GET, not
    delivered by the long-poll stream, so this needs should_poll=True.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "open_windows_doors"
    _attr_should_poll = True

    def __init__(self, session: SHCSession, parent_id: str) -> None:
        """Initialize the open-windows/doors summary sensor."""
        self._session = session
        self._attr_unique_id = f"{parent_id}_open_windows_doors"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, parent_id)})
        self._open_doors: list[dict[str, Any]] = []
        self._open_windows: list[dict[str, Any]] = []
        self._open_others: list[dict[str, Any]] = []

    @property
    @override
    def native_value(self) -> int:
        """Return the total count of open doors, windows, and other openings."""
        return len(self._open_doors) + len(self._open_windows) + len(self._open_others)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, list[str]]:
        """Return the names of each currently-open door/window/other opening."""
        return {
            "open_doors": [d.get("name", "") for d in self._open_doors],
            "open_windows": [w.get("name", "") for w in self._open_windows],
            "open_others": [o.get("name", "") for o in self._open_others],
        }

    def update(self) -> None:
        """Poll the whole-home open-doors/open-windows summary."""
        data = self._session.api.get_open_windows()
        self._open_doors = data.get("openDoors", [])
        self._open_windows = data.get("openWindows", [])
        self._open_others = data.get("openOthers", [])


class SHCSensor[_DeviceT: SHCDevice](SHCEntity, SensorEntity):
    """Representation of a SHC sensor."""

    entity_description: SHCSensorEntityDescription[_DeviceT]

    def __init__(
        self,
        hass: HomeAssistant,
        device: _DeviceT,
        entity_description: SHCSensorEntityDescription[_DeviceT],
        parent_id: str,
        entry_id: str,
        room_name: str | None = None,
    ) -> None:
        """Initialize sensor."""
        super().__init__(hass, device, parent_id, entry_id)
        if room_name is not None:
            if TYPE_CHECKING:
                assert self._attr_device_info is not None
            self._attr_device_info.name = room_name
        self._device: _DeviceT = device
        self.entity_description = entity_description
        self._attr_unique_id = f"{device.serial}_{entity_description.key}"

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the state of the sensor."""
        return self.entity_description.value_fn(self._device)

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the state attributes."""
        if self.entity_description.attributes_fn is not None:
            return self.entity_description.attributes_fn(self._device)
        return None
