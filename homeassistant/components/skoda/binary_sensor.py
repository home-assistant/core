"""Support for Škoda binary sensors."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from skoda_public_api.models.air_conditioning import WindowHeating
from skoda_public_api.models.enums import (
    AirConditioningState,
    AuxiliaryHeatingState,
    ChargeCareModeState,
    LockState,
    MovementState,
    OnOffState,
    OpenCloseState,
    PlugConnectionState,
    VehicleCapability,
    YesNoState,
)
from skoda_public_api.models.vehicle import VehicleObject
from skoda_public_api.models.vehicle_status import VehicleStatus

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SkodaConfigEntry, SkodaUpdateCoordinator
from .entity import SkodaEntity

PARALLEL_UPDATES = 0

_OPEN_CLOSE_MAP = {
    OpenCloseState.OPEN: True,
    OpenCloseState.CLOSED: False,
}

_ON_OFF_MAP = {
    OnOffState.ON: True,
    OnOffState.OFF: False,
}

_UNLOCKED_MAP = {
    LockState.UNLOCKED: True,
    LockState.LOCKED: False,
}

_NOT_LOCKED_MAP = {
    YesNoState.NO: True,
    YesNoState.YES: False,
}

_PLUG_CONNECTED_MAP = {
    PlugConnectionState.CONNECTED: True,
    PlugConnectionState.DISCONNECTED: False,
}

_BATTERY_CARE_MODE_MAP = {
    ChargeCareModeState.ACTIVATED: True,
    ChargeCareModeState.DEACTIVATED: False,
}

_AIR_CONDITIONING_RUNNING_MAP = {
    AirConditioningState.OFF: False,
    AirConditioningState.COMPLETED: False,
    AirConditioningState.COOLING: True,
    AirConditioningState.HEATING: True,
    AirConditioningState.HEATING_AUXILIARY: True,
    AirConditioningState.VENTILATION: True,
}

_AUXILIARY_HEATING_RUNNING_MAP = {
    AuxiliaryHeatingState.OFF: False,
    AuxiliaryHeatingState.HEATING: True,
    AuxiliaryHeatingState.HEATING_AUXILIARY: True,
    AuxiliaryHeatingState.PREHEATING: True,
    AuxiliaryHeatingState.VENTILATION: True,
}


@dataclass(frozen=True, kw_only=True)
class SkodaBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Describes a Škoda binary sensor entity."""

    is_on_fn: Callable[[VehicleObject], bool | None]
    required_capabilities: frozenset[VehicleCapability] = frozenset(
        {VehicleCapability.STATUS}
    )
    # Checked once at setup. A missing section can be temporary, so return True for it
    exists_fn: Callable[[VehicleObject], bool] = lambda _: True


def _from_status(
    fn: Callable[[VehicleStatus], bool | None],
) -> Callable[[VehicleObject], bool | None]:
    """Read the value from the vehicle status, if the vehicle reported it."""
    return lambda vehicle: None if vehicle.status is None else fn(vehicle.status)


def _charging_cable_value(vehicle: VehicleObject) -> bool | None:
    if vehicle.charging is None or vehicle.charging.status is None:
        return None
    if (plug_state := vehicle.charging.status.plug_connection_state) is None:
        return None
    return _PLUG_CONNECTED_MAP.get(plug_state)


def _charging_cable_lock_value(vehicle: VehicleObject) -> bool | None:
    if vehicle.charging is None or vehicle.charging.status is None:
        return None
    if (lock_state := vehicle.charging.status.plug_lock_state) is None:
        return None
    return _UNLOCKED_MAP.get(lock_state)


def _battery_care_mode_value(vehicle: VehicleObject) -> bool | None:
    if vehicle.charging is None or vehicle.charging.settings is None:
        return None
    if (care_mode := vehicle.charging.settings.charging_care_mode) is None:
        return None
    return _BATTERY_CARE_MODE_MAP.get(care_mode)


def _battery_care_mode_exists(vehicle: VehicleObject) -> bool:
    """Return False if the charging settings do not include the battery care mode.

    The API has no value for "not supported". Some vehicles, for example a Citigo
    and an Octavia iV, report their settings without it.
    """
    if vehicle.charging is None or vehicle.charging.settings is None:
        return True
    return vehicle.charging.settings.charging_care_mode is not None


def _air_conditioning_value(vehicle: VehicleObject) -> bool | None:
    if vehicle.air_conditioning is None:
        return None
    return _AIR_CONDITIONING_RUNNING_MAP.get(vehicle.air_conditioning.state)


def _window_heating(vehicle: VehicleObject) -> WindowHeating:
    """Return the window heating, without any values if they were not reported."""
    if vehicle.air_conditioning is None:
        return WindowHeating()
    return vehicle.air_conditioning.window_heating or WindowHeating()


def _on_off_value(state: OnOffState | None) -> bool | None:
    return None if state is None else _ON_OFF_MAP.get(state)


def _auxiliary_heating_value(vehicle: VehicleObject) -> bool | None:
    if vehicle.auxiliary_heating is None:
        return None
    return _AUXILIARY_HEATING_RUNNING_MAP.get(vehicle.auxiliary_heating.state)


def _moving_value(vehicle: VehicleObject) -> bool | None:
    if (parking_position := vehicle.parking_position) is None:
        return None
    if parking_position.state is MovementState.UNKNOWN:
        return None
    return parking_position.state is MovementState.IN_MOTION


BINARY_SENSOR_TYPES: tuple[SkodaBinarySensorEntityDescription, ...] = (
    SkodaBinarySensorEntityDescription(
        key="lock",
        device_class=BinarySensorDeviceClass.LOCK,
        is_on_fn=_from_status(
            lambda status: (
                _UNLOCKED_MAP.get(status.overall.reliable_lock_status)
                if status.overall.reliable_lock_status is not None
                else _NOT_LOCKED_MAP.get(status.overall.locked)
            )
        ),
    ),
    SkodaBinarySensorEntityDescription(
        key="doors",
        translation_key="doors",
        device_class=BinarySensorDeviceClass.DOOR,
        is_on_fn=_from_status(lambda status: _OPEN_CLOSE_MAP.get(status.overall.doors)),
    ),
    SkodaBinarySensorEntityDescription(
        key="windows",
        translation_key="windows",
        device_class=BinarySensorDeviceClass.WINDOW,
        is_on_fn=_from_status(
            lambda status: _OPEN_CLOSE_MAP.get(status.overall.windows)
        ),
    ),
    SkodaBinarySensorEntityDescription(
        key="sunroof",
        translation_key="sunroof",
        device_class=BinarySensorDeviceClass.WINDOW,
        required_capabilities=frozenset(
            {VehicleCapability.STATUS, VehicleCapability.SUNROOF}
        ),
        is_on_fn=_from_status(
            lambda status: _OPEN_CLOSE_MAP.get(status.detail.sunroof)
        ),
    ),
    SkodaBinarySensorEntityDescription(
        key="trunk",
        translation_key="trunk",
        device_class=BinarySensorDeviceClass.OPENING,
        is_on_fn=_from_status(lambda status: _OPEN_CLOSE_MAP.get(status.detail.trunk)),
    ),
    SkodaBinarySensorEntityDescription(
        key="bonnet",
        translation_key="bonnet",
        device_class=BinarySensorDeviceClass.OPENING,
        is_on_fn=_from_status(lambda status: _OPEN_CLOSE_MAP.get(status.detail.bonnet)),
    ),
    SkodaBinarySensorEntityDescription(
        key="lights",
        translation_key="lights",
        device_class=BinarySensorDeviceClass.LIGHT,
        is_on_fn=_from_status(lambda status: _ON_OFF_MAP.get(status.overall.lights)),
    ),
    SkodaBinarySensorEntityDescription(
        key="charging_cable",
        translation_key="charging_cable",
        device_class=BinarySensorDeviceClass.PLUG,
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        is_on_fn=_charging_cable_value,
    ),
    SkodaBinarySensorEntityDescription(
        key="charging_cable_lock",
        translation_key="charging_cable_lock",
        device_class=BinarySensorDeviceClass.LOCK,
        # Can report unlocked when no cable is connected
        entity_registry_enabled_default=False,
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        is_on_fn=_charging_cable_lock_value,
    ),
    SkodaBinarySensorEntityDescription(
        key="battery_care_mode",
        translation_key="battery_care_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
        required_capabilities=frozenset({VehicleCapability.CHARGING}),
        exists_fn=_battery_care_mode_exists,
        is_on_fn=_battery_care_mode_value,
    ),
    SkodaBinarySensorEntityDescription(
        key="air_conditioning",
        translation_key="air_conditioning",
        device_class=BinarySensorDeviceClass.RUNNING,
        required_capabilities=frozenset({VehicleCapability.AIR_CONDITIONING}),
        is_on_fn=_air_conditioning_value,
    ),
    SkodaBinarySensorEntityDescription(
        key="window_heating_front",
        translation_key="window_heating_front",
        device_class=BinarySensorDeviceClass.RUNNING,
        required_capabilities=frozenset({VehicleCapability.AIR_CONDITIONING}),
        exists_fn=lambda vehicle: (
            _window_heating(vehicle).front is not OnOffState.UNSUPPORTED
        ),
        is_on_fn=lambda vehicle: _on_off_value(_window_heating(vehicle).front),
    ),
    SkodaBinarySensorEntityDescription(
        key="window_heating_rear",
        translation_key="window_heating_rear",
        device_class=BinarySensorDeviceClass.RUNNING,
        required_capabilities=frozenset({VehicleCapability.AIR_CONDITIONING}),
        exists_fn=lambda vehicle: (
            _window_heating(vehicle).rear is not OnOffState.UNSUPPORTED
        ),
        is_on_fn=lambda vehicle: _on_off_value(_window_heating(vehicle).rear),
    ),
    SkodaBinarySensorEntityDescription(
        key="auxiliary_heating",
        translation_key="auxiliary_heating",
        device_class=BinarySensorDeviceClass.RUNNING,
        required_capabilities=frozenset({VehicleCapability.AUXILIARY_HEATING}),
        is_on_fn=_auxiliary_heating_value,
    ),
    SkodaBinarySensorEntityDescription(
        key="moving",
        device_class=BinarySensorDeviceClass.MOVING,
        required_capabilities=frozenset({VehicleCapability.PARKING_POSITION}),
        is_on_fn=_moving_value,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SkodaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Škoda binary sensors from a config entry."""
    coordinator = entry.runtime_data.coordinator
    vehicle_response = coordinator.data.vehicle_response
    capabilities = vehicle_response.supported_capabilities()

    async_add_entities(
        SkodaBinarySensor(coordinator, description)
        for description in BINARY_SENSOR_TYPES
        if description.required_capabilities <= capabilities
        and description.exists_fn(vehicle_response.vehicle)
    )


class SkodaBinarySensor(SkodaEntity, BinarySensorEntity):
    """Škoda binary sensor entity, driven by its entity description."""

    entity_description: SkodaBinarySensorEntityDescription

    def __init__(
        self,
        coordinator: SkodaUpdateCoordinator,
        description: SkodaBinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        self.entity_description = description
        super().__init__(coordinator, coordinator.vin)

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the state of the binary sensor."""
        return self.entity_description.is_on_fn(self.open_api_vehicle)
