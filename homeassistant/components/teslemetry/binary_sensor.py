"""Binary Sensor platform for Teslemetry integration."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast, override

from tesla_fleet_api import firmware_at_least
from tesla_fleet_api.const import Scope
from teslemetry_stream.vehicle import TeslemetryStreamVehicle

from homeassistant.components import bluetooth
from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import StateType

from .const import CHARGE_STATES, TeslemetryState
from .entity import (
    TeslemetryEnergyInfoEntity,
    TeslemetryEnergyLiveEntity,
    TeslemetryEnergyLocalStatusEntity,
    TeslemetryRootEntity,
    TeslemetryVehiclePollingEntity,
    TeslemetryVehicleStreamEntity,
)
from .helpers import async_remove_stale_vehicle_entities
from .models import TeslemetryConfigEntry, TeslemetryEnergyData, TeslemetryVehicleData

PARALLEL_UPDATES = 0

WINDOW_STATES = {
    "Opened": True,
    "PartiallyOpen": True,
    "Closed": False,
}


def _is_charging(value: StateType) -> bool | None:
    """Return if the battery is charging, or None for an unrecognized state."""
    state = CHARGE_STATES.get(str(value))
    return None if state is None else state == "charging"


@dataclass(frozen=True, kw_only=True)
class TeslemetryBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes Teslemetry binary sensor entity."""

    polling_value_fn: Callable[[StateType], bool | None] = bool
    polling: bool = False
    streaming_listener: (
        Callable[
            [TeslemetryStreamVehicle, Callable[[bool | None], None]],
            Callable[[], None],
        ]
        | None
    ) = None
    streaming_nullable: bool = False
    streaming_firmware: str = "2024.26"
    requires_location_scope: bool = False


VEHICLE_DESCRIPTIONS: tuple[TeslemetryBinarySensorEntityDescription, ...] = (
    TeslemetryBinarySensorEntityDescription(
        key="state",
        polling=True,
        polling_value_fn=lambda value: value == TeslemetryState.ONLINE,
        streaming_listener=lambda vehicle, callback: vehicle.listen_State(callback),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="cellular",
        streaming_listener=lambda vehicle, callback: vehicle.listen_Cellular(callback),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="wifi",
        streaming_listener=lambda vehicle, callback: vehicle.listen_Wifi(callback),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_battery_heater_on",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_BatteryHeaterOn(
            callback
        ),
        device_class=BinarySensorDeviceClass.HEAT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_charger_phases",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargerPhases(
            lambda value: callback(None if value is None else value > 1)
        ),
        polling_value_fn=lambda x: cast(int, x) > 1,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_preconditioning_enabled",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_PreconditioningEnabled(callback)
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="climate_state_is_preconditioning",
        polling=True,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_scheduled_charging_pending",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ScheduledChargingPending(callback)
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_trip_charging",
        polling=True,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_charging_state",
        polling=True,
        polling_value_fn=_is_charging,
        streaming_listener=lambda vehicle, callback: vehicle.listen_DetailedChargeState(
            lambda value: callback(_is_charging(value))
        ),
        streaming_nullable=True,
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_state_conn_charge_cable",
        polling=True,
        polling_value_fn=lambda x: x != "<invalid>",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DetailedChargeState(
            lambda value: callback(None if value is None else value != "Disconnected")
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="climate_state_cabin_overheat_protection_actively_cooling",
        polling=True,
        device_class=BinarySensorDeviceClass.HEAT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="climate_state_is_rear_defroster_on",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_RearDefrostEnabled(
            callback
        ),
        device_class=BinarySensorDeviceClass.HEAT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_dashcam_state",
        polling=True,
        device_class=BinarySensorDeviceClass.RUNNING,
        polling_value_fn=lambda x: x == "Recording",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_is_user_present",
        polling=True,
        device_class=BinarySensorDeviceClass.PRESENCE,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_tpms_soft_warning_fl",
        polling=True,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_tpms_soft_warning_fr",
        polling=True,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_tpms_soft_warning_rl",
        polling=True,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_tpms_soft_warning_rr",
        polling=True,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_fd_window",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_FrontDriverWindow(
            lambda value: callback(None if value is None else WINDOW_STATES.get(value))
        ),
        device_class=BinarySensorDeviceClass.WINDOW,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_fp_window",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_FrontPassengerWindow(
                lambda value: callback(
                    None if value is None else WINDOW_STATES.get(value)
                )
            )
        ),
        device_class=BinarySensorDeviceClass.WINDOW,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_rd_window",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_RearDriverWindow(
            lambda value: callback(None if value is None else WINDOW_STATES.get(value))
        ),
        device_class=BinarySensorDeviceClass.WINDOW,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_rp_window",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_RearPassengerWindow(
            lambda value: callback(None if value is None else WINDOW_STATES.get(value))
        ),
        device_class=BinarySensorDeviceClass.WINDOW,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_df",
        polling=True,
        device_class=BinarySensorDeviceClass.DOOR,
        streaming_listener=lambda vehicle, callback: vehicle.listen_FrontDriverDoor(
            callback
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_dr",
        polling=True,
        device_class=BinarySensorDeviceClass.DOOR,
        streaming_listener=lambda vehicle, callback: vehicle.listen_RearDriverDoor(
            callback
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_pf",
        polling=True,
        device_class=BinarySensorDeviceClass.DOOR,
        streaming_listener=lambda vehicle, callback: vehicle.listen_FrontPassengerDoor(
            callback
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="vehicle_state_pr",
        polling=True,
        device_class=BinarySensorDeviceClass.DOOR,
        streaming_listener=lambda vehicle, callback: vehicle.listen_RearPassengerDoor(
            callback
        ),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="automatic_blind_spot_camera",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_AutomaticBlindSpotCamera(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="automatic_emergency_braking_off",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_AutomaticEmergencyBrakingOff(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="blind_spot_collision_warning_chime",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_BlindSpotCollisionWarningChime(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="bms_full_charge_complete",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_BmsFullchargecomplete(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="brake_pedal",
        streaming_listener=lambda vehicle, callback: vehicle.listen_BrakePedal(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_port_cold_weather_mode",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_ChargePortColdWeatherMode(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="service_mode",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ServiceMode(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="pin_to_drive_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_PinToDriveEnabled(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="drive_rail",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DriveRail(callback),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="driver_seat_belt",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DriverSeatBelt(
            callback
        ),
        device_class=BinarySensorDeviceClass.SAFETY,
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="driver_seat_occupied",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DriverSeatOccupied(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="fast_charger_present",
        streaming_listener=lambda vehicle, callback: vehicle.listen_FastChargerPresent(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="gps_state",
        requires_location_scope=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_GpsState(callback),
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="guest_mode_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_GuestModeEnabled(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="dc_dc_enable",
        streaming_listener=lambda vehicle, callback: vehicle.listen_DCDCEnable(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="emergency_lane_departure_avoidance",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_EmergencyLaneDepartureAvoidance(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="supercharger_session_trip_planner",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_SuperchargerSessionTripPlanner(callback)
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="wiper_heat_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_WiperHeatEnabled(
            callback
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="rear_display_hvac_enabled",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_RearDisplayHvacEnabled(callback)
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="offroad_lightbar_present",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_OffroadLightbarPresent(callback)
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="homelink_nearby",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HomelinkNearby(
            callback
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="europe_vehicle",
        streaming_listener=lambda vehicle, callback: vehicle.listen_EuropeVehicle(
            callback
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="right_hand_drive",
        streaming_listener=lambda vehicle, callback: vehicle.listen_RightHandDrive(
            callback
        ),
        streaming_firmware="2024.44.25",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="located_at_home",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LocatedAtHome(
            callback
        ),
        streaming_firmware="2024.44.32",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="located_at_work",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LocatedAtWork(
            callback
        ),
        streaming_firmware="2024.44.32",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="located_at_favorite",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LocatedAtFavorite(
            callback
        ),
        streaming_firmware="2024.44.32",
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="charge_enable_request",
        streaming_listener=lambda vehicle, callback: vehicle.listen_ChargeEnableRequest(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="defrost_for_preconditioning",
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_DefrostForPreconditioning(callback)
        ),
        entity_registry_enabled_default=False,
        streaming_firmware="2024.44.25",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="lights_hazards_active",
        streaming_listener=lambda x, y: x.listen_LightsHazardsActive(y),
        entity_registry_enabled_default=False,
        streaming_firmware="2025.2.6",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="lights_high_beams",
        streaming_listener=lambda vehicle, callback: vehicle.listen_LightsHighBeams(
            callback
        ),
        entity_registry_enabled_default=False,
        streaming_firmware="2025.2.6",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="seat_vent_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_SeatVentEnabled(
            callback
        ),
        entity_registry_enabled_default=False,
        streaming_firmware="2025.2.6",
    ),
    TeslemetryBinarySensorEntityDescription(
        key="speed_limit_mode",
        streaming_listener=lambda vehicle, callback: vehicle.listen_SpeedLimitMode(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="remote_start_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_RemoteStartEnabled(
            callback
        ),
        entity_registry_enabled_default=False,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="hvil",
        streaming_listener=lambda vehicle, callback: vehicle.listen_Hvil(
            lambda value: callback(None if value is None else value == "Fault")
        ),
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_registry_enabled_default=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="hvac_auto_mode",
        streaming_listener=lambda vehicle, callback: vehicle.listen_HvacAutoMode(
            lambda value: callback(None if value is None else value == "On")
        ),
        entity_registry_enabled_default=False,
    ),
)


ENERGY_LIVE_DESCRIPTIONS: tuple[TeslemetryBinarySensorEntityDescription, ...] = (
    TeslemetryBinarySensorEntityDescription(
        key="grid_status",
        polling_value_fn=lambda value: value == "Active",
        device_class=BinarySensorDeviceClass.POWER,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryBinarySensorEntityDescription(
        key="backup_capable", entity_category=EntityCategory.DIAGNOSTIC
    ),
    TeslemetryBinarySensorEntityDescription(
        key="grid_services_active", entity_category=EntityCategory.DIAGNOSTIC
    ),
    TeslemetryBinarySensorEntityDescription(key="storm_mode_active"),
)


ENERGY_INFO_DESCRIPTIONS: tuple[TeslemetryBinarySensorEntityDescription, ...] = (
    TeslemetryBinarySensorEntityDescription(
        key="components_grid_services_enabled",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

BLUETOOTH_PRESENCE_DESCRIPTION = TeslemetryBinarySensorEntityDescription(
    key="bluetooth",
    translation_key="bluetooth",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)

BLUETOOTH_SESSION_DESCRIPTION = TeslemetryBinarySensorEntityDescription(
    key="bluetooth_session",
    translation_key="bluetooth_session",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
    entity_registry_enabled_default=False,
)


def _status_bool(*path: str) -> Callable[[dict[str, Any]], bool | None]:
    """Return a function reading a boolean at a path in the gateway status."""

    def value_fn(data: dict[str, Any]) -> bool | None:
        value: Any = data
        for key in path:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value if isinstance(value, bool) else None

    return value_fn


@dataclass(frozen=True, kw_only=True)
class TeslemetryLocalBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a Teslemetry binary sensor read from the local gateway."""

    value_fn: Callable[[dict[str, Any]], bool | None]


_site_shut_down = _status_bool("control", "siteShutdown", "isShutDown")


def _site_running(data: dict[str, Any]) -> bool | None:
    """Return if the site is running, which the gateway reports as shut down."""
    shut_down = _site_shut_down(data)
    return None if shut_down is None else not shut_down


ENERGY_LOCAL_STATUS_DESCRIPTIONS: tuple[
    TeslemetryLocalBinarySensorEntityDescription, ...
] = (
    TeslemetryLocalBinarySensorEntityDescription(
        key="grid_ok",
        value_fn=_status_bool("control", "islanding", "gridOK"),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="microgrid_ok",
        value_fn=_status_bool("control", "islanding", "microGridOK"),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="contactor_closed",
        value_fn=_status_bool("control", "islanding", "contactorClosed"),
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="site_running",
        value_fn=_site_running,
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="site_manager_running",
        value_fn=_status_bool("system", "sitemanagerStatus", "isRunning"),
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="escan_firmware_updating",
        value_fn=_status_bool("esCan", "firmwareUpdate", "isUpdating"),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    TeslemetryLocalBinarySensorEntityDescription(
        key="pw3can_firmware_updating",
        value_fn=_status_bool("pw3Can", "firmwareUpdate", "isUpdating"),
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Teslemetry binary sensor platform from a config entry."""

    location_scope = Scope.VEHICLE_LOCATION in entry.runtime_data.scopes
    entities: list[BinarySensorEntity] = []
    for vehicle in entry.runtime_data.vehicles:
        for description in VEHICLE_DESCRIPTIONS:
            if description.requires_location_scope and not location_scope:
                continue
            if (
                not vehicle.poll
                and description.streaming_listener
                and firmware_at_least(vehicle.firmware, description.streaming_firmware)
            ):
                entities.append(
                    TeslemetryVehicleStreamingBinarySensorEntity(vehicle, description)
                )
            elif description.polling and vehicle.poll is not False:
                # poll may be None (unknown); only an explicit False is stream-only
                entities.append(
                    TeslemetryVehiclePollingBinarySensorEntity(vehicle, description)
                )
        if vehicle.ble_address:
            entities.append(
                TeslemetryVehicleBluetoothPresenceBinarySensorEntity(
                    vehicle, BLUETOOTH_PRESENCE_DESCRIPTION, vehicle.ble_address
                )
            )
            entities.append(
                TeslemetryVehicleBluetoothSessionBinarySensorEntity(
                    vehicle, BLUETOOTH_SESSION_DESCRIPTION
                )
            )

    entities.extend(
        TeslemetryEnergyLiveBinarySensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if energysite.live_coordinator
        for description in ENERGY_LIVE_DESCRIPTIONS
        if description.key in energysite.live_coordinator.data
    )
    entities.extend(
        TeslemetryEnergyInfoBinarySensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        for description in ENERGY_INFO_DESCRIPTIONS
        if description.key in energysite.info_coordinator.data
    )
    entities.extend(
        TeslemetryEnergyLocalBinarySensorEntity(energysite, description)
        for energysite in entry.runtime_data.energysites
        if (coordinator := energysite.local_status_coordinator)
        for description in ENERGY_LOCAL_STATUS_DESCRIPTIONS
        # Without a first status, add every sensor so they recover with the gateway.
        if coordinator.data is None
        or description.value_fn(coordinator.data) is not None
    )

    async_remove_stale_vehicle_entities(
        hass,
        entry.entry_id,
        Platform.BINARY_SENSOR,
        {vehicle.vin for vehicle in entry.runtime_data.vehicles},
        {entity.unique_id for entity in entities if entity.unique_id},
    )
    async_add_entities(entities)


class TeslemetryVehiclePollingBinarySensorEntity(
    TeslemetryVehiclePollingEntity, BinarySensorEntity
):
    """Base class for Teslemetry vehicle binary sensors."""

    entity_description: TeslemetryBinarySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the binary sensor."""

        self._attr_available = self._value is not None
        if self._attr_available:
            assert self._value is not None
            self._attr_is_on = self.entity_description.polling_value_fn(self._value)


class TeslemetryVehicleStreamingBinarySensorEntity(
    TeslemetryVehicleStreamEntity, BinarySensorEntity, RestoreEntity
):
    """Base class for Teslemetry vehicle streaming sensors."""

    entity_description: TeslemetryBinarySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        if (state := await self.async_get_last_state()) is not None:
            if state.state == STATE_ON:
                self._attr_is_on = True
            elif state.state == STATE_OFF:
                self._attr_is_on = False

        assert self.entity_description.streaming_listener
        self.async_on_remove(
            self.entity_description.streaming_listener(
                self.vehicle.stream_vehicle, self._async_value_from_stream
            )
        )

    def _async_value_from_stream(self, value: bool | None) -> None:
        """Update the value of the entity."""
        self._attr_available = (
            value is not None or self.entity_description.streaming_nullable
        )
        self._attr_is_on = value
        self.async_write_ha_state()


class TeslemetryEnergyLiveBinarySensorEntity(
    TeslemetryEnergyLiveEntity, BinarySensorEntity
):
    """Base class for Teslemetry energy live binary sensors."""

    entity_description: TeslemetryBinarySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the binary sensor."""
        self._attr_is_on = self.entity_description.polling_value_fn(self._value)


class TeslemetryEnergyInfoBinarySensorEntity(
    TeslemetryEnergyInfoEntity, BinarySensorEntity
):
    """Base class for Teslemetry energy info binary sensors."""

    entity_description: TeslemetryBinarySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the binary sensor."""
        self._attr_is_on = self.entity_description.polling_value_fn(self._value)


class TeslemetryVehicleBluetoothBinarySensorEntity(
    TeslemetryRootEntity, BinarySensorEntity
):
    """Base class for Teslemetry vehicle Bluetooth binary sensors."""

    entity_description: TeslemetryBinarySensorEntityDescription
    _attr_should_poll = False

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the Bluetooth binary sensor."""
        self.entity_description = description
        self._attr_unique_id = f"{data.vin}-{description.key}"
        self._attr_device_info = data.device


class TeslemetryVehicleBluetoothPresenceBinarySensorEntity(
    TeslemetryVehicleBluetoothBinarySensorEntity
):
    """Binary sensor for a vehicle being visible to the Bluetooth stack."""

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryBinarySensorEntityDescription,
        address: str,
    ) -> None:
        """Initialize the Bluetooth presence binary sensor."""
        self._address = address
        super().__init__(data, description)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the Bluetooth stack's own presence history for the address."""
        await super().async_added_to_hass()
        self._attr_is_on = bluetooth.async_address_present(self.hass, self._address)
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._async_advertisement,
                bluetooth.BluetoothCallbackMatcher(address=self._address),
                # Any other mode would ask scanners to actively probe the vehicle.
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        self.async_on_remove(
            bluetooth.async_track_unavailable(
                self.hass, self._async_unavailable, self._address
            )
        )

    @callback
    def _async_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """Handle an advertisement broadcast by the vehicle."""
        self._attr_is_on = True
        self.async_write_ha_state()

    @callback
    def _async_unavailable(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> None:
        """Handle the vehicle falling out of the stack's presence history."""
        self._attr_is_on = False
        self.async_write_ha_state()


class TeslemetryVehicleBluetoothSessionBinarySensorEntity(
    TeslemetryVehicleBluetoothBinarySensorEntity
):
    """Binary sensor for Home Assistant's own Bluetooth link to a vehicle."""

    # Links are opened per command and never kept alive, so there is no session
    # until the library reports one.
    _attr_is_on = False

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryBinarySensorEntityDescription,
    ) -> None:
        """Initialize the Bluetooth session binary sensor."""
        # A vehicle whose key failed to load can never hold a link to report on,
        # but the entity must still exist so its registry entry survives.
        self._ble_api = data.ble_api
        self._attr_available = data.ble_api is not None
        super().__init__(data, description)

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to the library's connect and disconnect events."""
        await super().async_added_to_hass()
        if self._ble_api is not None:
            self.async_on_remove(
                self._ble_api.listen_connection_status(self._async_connection_status)
            )

    @callback
    def _async_connection_status(self, connected: bool) -> None:
        """Handle the Bluetooth session being established or lost."""
        self._attr_is_on = connected
        self.async_write_ha_state()


class TeslemetryEnergyLocalBinarySensorEntity(
    TeslemetryEnergyLocalStatusEntity, BinarySensorEntity
):
    """Teslemetry energy binary sensor read from the local gateway."""

    entity_description: TeslemetryLocalBinarySensorEntityDescription

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryLocalBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(data, description.key)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state of the binary sensor."""
        return self.entity_description.value_fn(self.coordinator.data)
