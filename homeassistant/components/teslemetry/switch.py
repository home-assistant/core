"""Switch platform for Teslemetry integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, override

from tesla_fleet_api import firmware_at_least
from tesla_fleet_api.const import AutoSeat, Scope
from tesla_fleet_api.router import VehicleRouter
from tesla_fleet_api.teslemetry import Vehicle
from teslemetry_stream import TeslemetryStreamVehicle

from homeassistant.components.switch import (
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import StateType

from .const import CHARGE_ON_SOLAR_SWITCH_KEY, STEERING_WHEEL_HEAT_UNSUPPORTED_CAR_TYPES
from .entity import (
    TeslemetryChargeOnSolarEntity,
    TeslemetryEnergyInfoEntity,
    TeslemetryRootEntity,
    TeslemetryVehiclePollingEntity,
    TeslemetryVehicleStreamEntity,
)
from .helpers import (
    async_set_charge_on_solar,
    handle_command,
    handle_config_json_command,
    handle_vehicle_command,
)
from .models import TeslemetryConfigEntry, TeslemetryEnergyData, TeslemetryVehicleData

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TeslemetrySwitchEntityDescription(SwitchEntityDescription):
    """Describes Teslemetry Switch entity."""

    polling: bool = False
    on_func: Callable[[Vehicle | VehicleRouter], Awaitable[dict[str, Any]]]
    off_func: Callable[[Vehicle | VehicleRouter], Awaitable[dict[str, Any]]]
    scopes: list[Scope]
    value_func: Callable[[StateType], bool] = bool
    streaming_listener: Callable[
        [TeslemetryStreamVehicle, Callable[[bool | None], None]],
        Callable[[], None],
    ]
    streaming_firmware: str = "2024.26"
    supported_fn: Callable[[dict], bool] = lambda _: True
    unique_id: str | None = None


VEHICLE_DESCRIPTIONS: tuple[TeslemetrySwitchEntityDescription, ...] = (
    TeslemetrySwitchEntityDescription(
        key="vehicle_state_sentry_mode",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_SentryMode(
            lambda value: callback(None if value is None else value != "Off")
        ),
        on_func=lambda api: api.set_sentry_mode(on=True),
        off_func=lambda api: api.set_sentry_mode(on=False),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="vehicle_state_valet_mode",
        polling=True,
        streaming_listener=lambda vehicle, value: vehicle.listen_ValetModeEnabled(
            value
        ),
        streaming_firmware="2024.44.25",
        on_func=lambda api: api.set_valet_mode(on=True, password=""),
        off_func=lambda api: api.set_valet_mode(on=False, password=""),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="climate_state_auto_seat_climate_left",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_AutoSeatClimateLeft(
            callback
        ),
        on_func=lambda api: api.remote_auto_seat_climate_request(
            AutoSeat.FRONT_LEFT, True
        ),
        off_func=lambda api: api.remote_auto_seat_climate_request(
            AutoSeat.FRONT_LEFT, False
        ),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="climate_state_auto_seat_climate_right",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_AutoSeatClimateRight(callback)
        ),
        on_func=lambda api: api.remote_auto_seat_climate_request(
            AutoSeat.FRONT_RIGHT, True
        ),
        off_func=lambda api: api.remote_auto_seat_climate_request(
            AutoSeat.FRONT_RIGHT, False
        ),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="climate_state_auto_steering_wheel_heat",
        polling=True,
        streaming_listener=lambda vehicle, callback: (
            vehicle.listen_HvacSteeringWheelHeatAuto(callback)
        ),
        on_func=lambda api: api.remote_auto_steering_wheel_heat_climate_request(
            on=True
        ),
        off_func=lambda api: api.remote_auto_steering_wheel_heat_climate_request(
            on=False
        ),
        # Older Model S and X reject the auto steering wheel heat command.
        supported_fn=lambda data: (
            data.get("car_type") not in STEERING_WHEEL_HEAT_UNSUPPORTED_CAR_TYPES
        ),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="climate_state_defrost_mode",
        polling=True,
        streaming_listener=lambda vehicle, callback: vehicle.listen_DefrostMode(
            lambda value: callback(
                None if value is None else value in {"Normal", "Max"}
            )
        ),
        on_func=lambda api: api.set_preconditioning_max(on=True, manual_override=False),
        off_func=lambda api: api.set_preconditioning_max(
            on=False, manual_override=False
        ),
        scopes=[Scope.VEHICLE_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="charge_state_charging_state",
        polling=True,
        unique_id="charge_state_user_charge_enable_request",
        value_func=lambda state: state in {"Starting", "Charging"},
        streaming_listener=lambda vehicle, callback: vehicle.listen_DetailedChargeState(
            lambda value: callback(
                None if value is None else value in {"Starting", "Charging"}
            )
        ),
        on_func=lambda api: api.charge_start(),
        off_func=lambda api: api.charge_stop(),
        scopes=[Scope.VEHICLE_CMDS, Scope.VEHICLE_CHARGING_CMDS],
    ),
    TeslemetrySwitchEntityDescription(
        key="guest_mode_enabled",
        unique_id="guest_mode_enabled",
        streaming_listener=lambda vehicle, callback: vehicle.listen_GuestModeEnabled(
            callback
        ),
        on_func=lambda api: api.guest_mode(True),
        off_func=lambda api: api.guest_mode(False),
        scopes=[Scope.VEHICLE_CMDS],
    ),
)

CHARGE_ON_SOLAR_SWITCH_DESCRIPTION = SwitchEntityDescription(
    key=CHARGE_ON_SOLAR_SWITCH_KEY,
    device_class=SwitchDeviceClass.SWITCH,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Teslemetry Switch platform from a config entry."""

    vehicles_metadata = entry.runtime_data.metadata_coordinator.data.get("vehicles", {})
    entities: list[SwitchEntity] = []

    for vehicle in entry.runtime_data.vehicles:
        for description in VEHICLE_DESCRIPTIONS:
            if not description.supported_fn(
                vehicles_metadata.get(vehicle.vin, {}).get("config", {})
            ):
                continue
            if vehicle.poll or not firmware_at_least(
                vehicle.firmware, description.streaming_firmware
            ):
                if description.polling:
                    entities.append(
                        TeslemetryVehiclePollingVehicleSwitchEntity(
                            vehicle, description, entry.runtime_data.scopes
                        )
                    )
            else:
                entities.append(
                    TeslemetryStreamingVehicleSwitchEntity(
                        vehicle, description, entry.runtime_data.scopes
                    )
                )

    entities.extend(
        TeslemetryChargeFromGridSwitchEntity(
            energysite,
            entry.runtime_data.scopes,
        )
        for energysite in entry.runtime_data.energysites
        if energysite.info_coordinator.data.get("components_battery")
        and energysite.info_coordinator.data.get("components_solar")
    )
    entities.extend(
        TeslemetryStormModeSwitchEntity(energysite, entry.runtime_data.scopes)
        for energysite in entry.runtime_data.energysites
        if energysite.info_coordinator.data.get("components_storm_mode_capable")
    )
    entities.extend(
        TeslemetryOnGridSolarCurtailmentSwitchEntity(
            energysite, entry.runtime_data.scopes
        )
        for energysite in entry.runtime_data.energysites
        if energysite.info_coordinator.data.get("components_solar")
        and energysite.signed_commands_available(
            entry.runtime_data.metadata_coordinator.data
        )
    )

    if (store := entry.runtime_data.charge_on_solar_store) is not None:
        entities.extend(
            TeslemetryChargeOnSolarSwitchEntity(
                vehicle,
                CHARGE_ON_SOLAR_SWITCH_DESCRIPTION,
                store,
            )
            for vehicle in entry.runtime_data.vehicles
        )

    async_add_entities(entities)


class TeslemetryVehicleSwitchEntity(TeslemetryRootEntity, SwitchEntity):
    """Base class for all Teslemetry switch entities."""

    api: Vehicle | VehicleRouter
    _attr_device_class = SwitchDeviceClass.SWITCH
    entity_description: TeslemetrySwitchEntityDescription

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the Switch."""
        self.raise_for_scope(self.entity_description.scopes[0])
        await handle_vehicle_command(
            self.hass, self.config_entry, self.entity_description.on_func(self.api)
        )
        self._attr_is_on = True
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the Switch."""
        self.raise_for_scope(self.entity_description.scopes[0])
        await handle_vehicle_command(
            self.hass, self.config_entry, self.entity_description.off_func(self.api)
        )
        self._attr_is_on = False
        self.async_write_ha_state()


class TeslemetryVehiclePollingVehicleSwitchEntity(
    TeslemetryVehiclePollingEntity, TeslemetryVehicleSwitchEntity
):
    """Base class for Teslemetry polling vehicle switch entities."""

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetrySwitchEntityDescription,
        scopes: list[Scope],
    ) -> None:
        """Initialize the Switch."""
        self.entity_description = description
        self.scoped = any(scope in scopes for scope in description.scopes)
        super().__init__(data, description.key)
        if description.unique_id:
            self._attr_unique_id = f"{data.vin}-{description.unique_id}"

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_is_on = (
            None
            if self._value is None
            else self.entity_description.value_func(self._value)
        )


class TeslemetryStreamingVehicleSwitchEntity(
    TeslemetryVehicleStreamEntity, TeslemetryVehicleSwitchEntity, RestoreEntity
):
    """Base class for Teslemetry streaming vehicle switch entities."""

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetrySwitchEntityDescription,
        scopes: list[Scope],
    ) -> None:
        """Initialize the Switch."""

        self.entity_description = description
        self.scoped = any(scope in scopes for scope in description.scopes)
        super().__init__(data, description.key)
        if description.unique_id:
            self._attr_unique_id = f"{data.vin}-{description.unique_id}"

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        # Restore previous state
        if (state := await self.async_get_last_state()) is not None:
            if state.state == "on":
                self._attr_is_on = True
            elif state.state == "off":
                self._attr_is_on = False

        # Add listener
        self.async_on_remove(
            self.entity_description.streaming_listener(
                self.vehicle.stream_vehicle, self._value_callback
            )
        )

    def _value_callback(self, value: bool | None) -> None:
        """Update the value of the entity."""
        self._attr_is_on = value
        self.async_write_ha_state()


class TeslemetryChargeFromGridSwitchEntity(TeslemetryEnergyInfoEntity, SwitchEntity):
    """Entity class for Charge From Grid switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        data: TeslemetryEnergyData,
        scopes: list[Scope],
    ) -> None:
        """Initialize the Switch."""
        self.scoped = Scope.ENERGY_CMDS in scopes
        super().__init__(
            data, "components_disallow_charge_from_grid_with_solar_installed"
        )

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""
        # When disallow_charge_from_grid_with_solar_installed is missing, its Off.
        # But this sensor is flipped to match how the Tesla app works.
        self._attr_is_on = not self.get(self.key, False)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the Switch."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_command(
            self.hass,
            self.config_entry,
            self.api.grid_import_export(
                disallow_charge_from_grid_with_solar_installed=False
            ),
        )
        self._attr_is_on = True
        self.coordinator.async_set_command_value(self.key, False)
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the Switch."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_command(
            self.hass,
            self.config_entry,
            self.api.grid_import_export(
                disallow_charge_from_grid_with_solar_installed=True
            ),
        )
        self._attr_is_on = False
        self.coordinator.async_set_command_value(self.key, True)
        self.async_write_ha_state()


class TeslemetryStormModeSwitchEntity(TeslemetryEnergyInfoEntity, SwitchEntity):
    """Entity class for Storm Mode switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        data: TeslemetryEnergyData,
        scopes: list[Scope],
    ) -> None:
        """Initialize the Switch."""
        super().__init__(data, "user_settings_storm_mode_enabled")
        self.scoped = Scope.ENERGY_CMDS in scopes

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the sensor."""
        self._attr_available = self._value is not None
        self._attr_is_on = bool(self._value)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the Switch."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_command(
            self.hass, self.config_entry, self.api.storm_mode(enabled=True)
        )
        self._attr_is_on = True
        self.coordinator.async_set_command_value(self.key, True)
        self.async_write_ha_state()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the Switch."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_command(
            self.hass, self.config_entry, self.api.storm_mode(enabled=False)
        )
        self._attr_is_on = False
        self.coordinator.async_set_command_value(self.key, False)
        self.async_write_ha_state()


class TeslemetryOnGridSolarCurtailmentSwitchEntity(
    TeslemetryEnergyInfoEntity, SwitchEntity
):
    """Entity class for the on-grid solar curtailment switch."""

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        data: TeslemetryEnergyData,
        scopes: list[Scope],
    ) -> None:
        """Initialize the Switch."""
        super().__init__(data, "on_grid_solar_curtailment_enabled")
        self.scoped = Scope.ENERGY_CMDS in scopes

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the switch."""
        # Cloud site_info does not carry this setting, so it is unknown until read locally.
        self._attr_is_on = self._value

    async def _async_set_curtailment(self, enabled: bool) -> None:
        """Allow or stop on-grid solar curtailment."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_config_json_command(
            self.hass,
            self.config_entry,
            self.api.set_on_grid_solar_curtailment(enabled),
        )
        self._attr_is_on = enabled
        self.coordinator.async_set_command_value(self.key, enabled)
        self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the Switch."""
        await self._async_set_curtailment(True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the Switch."""
        await self._async_set_curtailment(False)


class TeslemetryChargeOnSolarSwitchEntity(TeslemetryChargeOnSolarEntity, SwitchEntity):
    """Switch entity for Tesla charge-on-solar mode."""

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()
        self._attr_is_on = self.vehicle.charge_on_solar_enabled

    async def _async_set_charge_on_solar(self, enabled: bool) -> None:
        """Set charge-on-solar mode, omitting the upper bound if it isn't known yet."""
        async with self.vehicle.charge_on_solar_lock:
            await async_set_charge_on_solar(
                partial(handle_vehicle_command, self.hass, self.config_entry),
                self.api,
                enabled=enabled,
                lower_charge_limit=self.vehicle.charge_on_solar_lower_limit,
                charge_limit_soc=self.vehicle.charge_limit_soc,
            )
            self.vehicle.charge_on_solar_enabled = enabled
            self._store.async_save(self.vehicle)
            self._attr_is_on = enabled
            self.async_write_ha_state()

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on charge-on-solar mode."""
        await self._async_set_charge_on_solar(enabled=True)

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off charge-on-solar mode."""
        await self._async_set_charge_on_solar(enabled=False)
