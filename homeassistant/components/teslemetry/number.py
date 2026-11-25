"""Number platform for Teslemetry integration."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from itertools import chain
from typing import Any, override

from tesla_fleet_api.const import Scope
from tesla_fleet_api.router import VehicleRouter
from tesla_fleet_api.tesla import EnergySiteRouter
from tesla_fleet_api.tesla.energysite import CONFIG_JSON_BOUNDS
from tesla_fleet_api.teslemetry import EnergySite, Vehicle
from teslemetry_stream import TeslemetryStreamVehicle

from homeassistant.components.number import (
    DEFAULT_MAX_VALUE,
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
    RestoreNumber,
)
from homeassistant.const import (
    PERCENTAGE,
    PRECISION_WHOLE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CHARGE_LIMIT_SOC_KEY, CHARGE_ON_SOLAR_LOWER_LIMIT_KEY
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
from .models import (
    TeslemetryChargeOnSolarStore,
    TeslemetryConfigEntry,
    TeslemetryEnergyData,
    TeslemetryVehicleData,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TeslemetryNumberVehicleEntityDescription(NumberEntityDescription):
    """Describes Teslemetry Number entity."""

    func: Callable[[Vehicle | VehicleRouter, int], Awaitable[Any]]
    min_key: str | None = None
    max_key: str
    native_min_value: float
    native_max_value: float
    scopes: list[Scope]
    value_listener: Callable[
        [TeslemetryStreamVehicle, Callable[[int | None], None]],
        Callable[[], None],
    ]
    max_listener: (
        Callable[
            [TeslemetryStreamVehicle, Callable[[int | None], None]], Callable[[], None]
        ]
        | None
    ) = None


VEHICLE_DESCRIPTIONS: tuple[TeslemetryNumberVehicleEntityDescription, ...] = (
    TeslemetryNumberVehicleEntityDescription(
        key="charge_state_charge_current_request",
        native_step=PRECISION_WHOLE,
        native_min_value=0,
        native_max_value=32,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=NumberDeviceClass.CURRENT,
        mode=NumberMode.AUTO,
        max_key="charge_state_charge_current_request_max",
        func=lambda api, value: api.set_charging_amps(value),
        scopes=[Scope.VEHICLE_CHARGING_CMDS, Scope.VEHICLE_CMDS],
        value_listener=lambda x, y: x.listen_ChargeCurrentRequest(y),
        max_listener=lambda x, y: x.listen_ChargeCurrentRequestMax(y),
    ),
    TeslemetryNumberVehicleEntityDescription(
        key=CHARGE_LIMIT_SOC_KEY,
        native_step=PRECISION_WHOLE,
        native_min_value=50,
        native_max_value=100,
        native_unit_of_measurement=PERCENTAGE,
        device_class=NumberDeviceClass.BATTERY,
        mode=NumberMode.AUTO,
        max_key="charge_state_charge_limit_soc_max",
        func=lambda api, value: api.set_charge_limit(value),
        scopes=[Scope.VEHICLE_CHARGING_CMDS, Scope.VEHICLE_CMDS],
        value_listener=lambda x, y: x.listen_ChargeLimitSoc(y),
    ),
)


CHARGE_ON_SOLAR_LOWER_LIMIT_DESCRIPTION = NumberEntityDescription(
    key=CHARGE_ON_SOLAR_LOWER_LIMIT_KEY,
    native_step=PRECISION_WHOLE,
    native_min_value=0,
    native_unit_of_measurement=PERCENTAGE,
    device_class=NumberDeviceClass.BATTERY,
    mode=NumberMode.AUTO,
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryNumberBatteryEntityDescription(NumberEntityDescription):
    """Describes Teslemetry Number entity."""

    func: Callable[[EnergySite | EnergySiteRouter, float], Awaitable[Any]]
    requires: str | None = None
    scopes: list[Scope]


ENERGY_INFO_DESCRIPTIONS: tuple[TeslemetryNumberBatteryEntityDescription, ...] = (
    TeslemetryNumberBatteryEntityDescription(
        key="backup_reserve_percent",
        native_step=PRECISION_WHOLE,
        native_min_value=0,
        native_max_value=100,
        device_class=NumberDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        scopes=[Scope.ENERGY_CMDS],
        func=lambda api, value: api.backup(int(value)),
        requires="components_battery",
    ),
    TeslemetryNumberBatteryEntityDescription(
        key="off_grid_vehicle_charging_reserve_percent",
        native_step=PRECISION_WHOLE,
        native_min_value=0,
        native_max_value=100,
        device_class=NumberDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        scopes=[Scope.ENERGY_CMDS],
        func=lambda api, value: api.off_grid_vehicle_charging_reserve(int(value)),
        requires="components_off_grid_vehicle_charging_reserve_supported",
    ),
)


@dataclass(frozen=True, kw_only=True)
class TeslemetryGridLimitNumberEntityDescription(NumberEntityDescription):
    """Describes a Teslemetry energy site grid limit number entity."""

    func: Callable[[EnergySite | EnergySiteRouter, float], Awaitable[Any]]
    # site_info holds the export limit as negative site-meter power.
    site_info_sign: int = 1


GRID_LIMIT_DESCRIPTIONS: tuple[TeslemetryGridLimitNumberEntityDescription, ...] = (
    TeslemetryGridLimitNumberEntityDescription(
        key="min_site_meter_power_ac",
        func=lambda api, value: api.set_export_limit(value),
        site_info_sign=-1,
    ),
    TeslemetryGridLimitNumberEntityDescription(
        key="max_site_meter_power_ac",
        func=lambda api, value: api.set_import_limit(value),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Teslemetry number platform from a config entry."""

    entities: list[NumberEntity] = list(
        chain(
            (
                TeslemetryVehiclePollingNumberEntity(
                    vehicle,
                    description,
                    entry.runtime_data.scopes,
                    entry.runtime_data.charge_on_solar_store,
                )
                if vehicle.polls_charge_limit
                else TeslemetryStreamingNumberEntity(
                    vehicle,
                    description,
                    entry.runtime_data.scopes,
                    entry.runtime_data.charge_on_solar_store,
                )
                for vehicle in entry.runtime_data.vehicles
                for description in VEHICLE_DESCRIPTIONS
            ),
            (
                TeslemetryEnergyInfoNumberSensorEntity(
                    energysite,
                    description,
                    entry.runtime_data.scopes,
                )
                for energysite in entry.runtime_data.energysites
                for description in ENERGY_INFO_DESCRIPTIONS
                if description.requires is None
                or energysite.info_coordinator.data.get(description.requires)
            ),
            (
                TeslemetryEnergyGridLimitNumberEntity(
                    energysite, description, entry.runtime_data.scopes
                )
                for energysite in entry.runtime_data.energysites
                if energysite.signed_commands_available(
                    entry.runtime_data.metadata_coordinator.data
                )
                for description in GRID_LIMIT_DESCRIPTIONS
            ),
        )
    )

    if (store := entry.runtime_data.charge_on_solar_store) is not None:
        entities.extend(
            TeslemetryChargeOnSolarLowerLimitNumberEntity(
                vehicle,
                CHARGE_ON_SOLAR_LOWER_LIMIT_DESCRIPTION,
                store,
            )
            for vehicle in entry.runtime_data.vehicles
        )

    async_add_entities(entities)


class TeslemetryVehicleNumberEntity(TeslemetryRootEntity, NumberEntity):
    """Vehicle number entity base class."""

    api: Vehicle | VehicleRouter
    entity_description: TeslemetryNumberVehicleEntityDescription
    vehicle: TeslemetryVehicleData
    _charge_on_solar_store: TeslemetryChargeOnSolarStore | None

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        value = int(value)
        self.raise_for_scope(self.entity_description.scopes[0])
        await handle_vehicle_command(
            self.hass, self.config_entry, self.entity_description.func(self.api, value)
        )
        if self.entity_description.key == CHARGE_LIMIT_SOC_KEY:
            self.vehicle.charge_limit_soc = value
            if self._charge_on_solar_store is not None:
                self._charge_on_solar_store.async_save(self.vehicle)
        self._attr_native_value = value
        self.async_write_ha_state()


class TeslemetryVehiclePollingNumberEntity(
    TeslemetryVehiclePollingEntity, TeslemetryVehicleNumberEntity
):
    """Vehicle polling number entity."""

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryNumberVehicleEntityDescription,
        scopes: list[Scope],
        charge_on_solar_store: TeslemetryChargeOnSolarStore | None,
    ) -> None:
        """Initialize the number entity."""
        self.scoped = any(scope in scopes for scope in description.scopes)
        self._charge_on_solar_store = charge_on_solar_store
        self.entity_description = description
        super().__init__(
            data,
            description.key,
        )

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""
        self._attr_native_value = self._value

        self._attr_native_max_value = self.get_number(
            self.entity_description.max_key,
            self.entity_description.native_max_value,
        )


class TeslemetryStreamingNumberEntity(
    TeslemetryVehicleStreamEntity, TeslemetryVehicleNumberEntity, RestoreNumber
):
    """Number entity for current charge."""

    entity_description: TeslemetryNumberVehicleEntityDescription

    def __init__(
        self,
        data: TeslemetryVehicleData,
        description: TeslemetryNumberVehicleEntityDescription,
        scopes: list[Scope],
        charge_on_solar_store: TeslemetryChargeOnSolarStore | None,
    ) -> None:
        """Initialize the Number entity."""
        self.scoped = any(scope in scopes for scope in description.scopes)
        self._charge_on_solar_store = charge_on_solar_store
        self.entity_description = description
        self._attr_native_max_value = self.entity_description.native_max_value
        super().__init__(data, description.key)

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        await super().async_added_to_hass()

        # Restore state
        if (last_state := await self.async_get_last_state()) and (
            last_number_data := await self.async_get_last_number_data()
        ):
            if last_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                self._attr_native_value = last_number_data.native_value
            if last_number_data.native_max_value:
                self._attr_native_max_value = last_number_data.native_max_value
            self.async_write_ha_state()

        # Add listeners
        self.async_on_remove(
            self.entity_description.value_listener(
                self.vehicle.stream_vehicle, self._value_callback
            )
        )
        if self.entity_description.max_listener:
            self.async_on_remove(
                self.entity_description.max_listener(
                    self.vehicle.stream_vehicle, self._max_callback
                )
            )

    def _value_callback(self, value: int | None) -> None:
        """Update the value of the entity."""
        self._attr_native_value = None if value is None else value
        self.async_write_ha_state()

    def _max_callback(self, value: int | None) -> None:
        """Update the value of the entity."""
        self._attr_native_max_value = (
            self.entity_description.native_max_value if value is None else value
        )
        self.async_write_ha_state()


class TeslemetryEnergyInfoNumberSensorEntity(TeslemetryEnergyInfoEntity, NumberEntity):
    """Energy info number entity base class."""

    entity_description: TeslemetryNumberBatteryEntityDescription
    _attr_native_step = PRECISION_WHOLE
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_device_class = NumberDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryNumberBatteryEntityDescription,
        scopes: list[Scope],
    ) -> None:
        """Initialize the number entity."""
        self.scoped = Scope.ENERGY_CMDS in scopes
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""
        self._attr_native_value = self._value

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        value = int(value)
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_command(
            self.hass, self.config_entry, self.entity_description.func(self.api, value)
        )
        self._attr_native_value = value
        self.coordinator.async_set_command_value(self.key, value)
        self.async_write_ha_state()


class TeslemetryEnergyGridLimitNumberEntity(TeslemetryEnergyInfoEntity, NumberEntity):
    """Number entity for an energy site grid power limit."""

    entity_description: TeslemetryGridLimitNumberEntityDescription
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_native_min_value = 0
    _attr_native_max_value = CONFIG_JSON_BOUNDS["max_site_meter_power_ac"][1]
    _attr_native_step = 0.1
    _attr_mode = NumberMode.BOX

    def __init__(
        self,
        data: TeslemetryEnergyData,
        description: TeslemetryGridLimitNumberEntityDescription,
        scopes: list[Scope],
    ) -> None:
        """Initialize the number entity."""
        self.scoped = Scope.ENERGY_CMDS in scopes
        self.entity_description = description
        super().__init__(data, description.key)

    @override
    def _async_update_attrs(self) -> None:
        """Update the attributes of the entity."""
        # site_info reports +/-1000000000 when no limit is set
        if self._value is None or abs(self._value) > self.native_max_value:
            self._attr_native_value = None
        else:
            self._attr_native_value = abs(self._value)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        self.raise_for_scope(Scope.ENERGY_CMDS)
        await handle_config_json_command(
            self.hass, self.config_entry, self.entity_description.func(self.api, value)
        )
        self._attr_native_value = value
        self.coordinator.async_set_command_value(
            self.key, value * self.entity_description.site_info_sign
        )
        self.async_write_ha_state()


class TeslemetryChargeOnSolarLowerLimitNumberEntity(
    TeslemetryChargeOnSolarEntity, NumberEntity
):
    """Number entity for the lower charge limit of Tesla's charge-on-solar mode."""

    @property
    @override
    def native_max_value(self) -> float:
        """Bound the lower limit by the charge limit."""
        value = self.vehicle.charge_limit_soc
        return value if value is not None else DEFAULT_MAX_VALUE

    @override
    async def async_added_to_hass(self) -> None:
        """Handle entity which will be added."""
        self._attr_native_value = self.vehicle.charge_on_solar_lower_limit
        await super().async_added_to_hass()

    @callback
    @override
    def _async_handle_charge_limit_soc(self, value: int | None) -> None:
        """Store the latest charge limit and cap the lower limit to it."""
        super()._async_handle_charge_limit_soc(value)
        upper_limit = int(self.native_max_value)
        if self.vehicle.charge_on_solar_lower_limit > upper_limit:
            self._async_store_lower_limit(upper_limit)
        self.async_write_ha_state()

    def _async_store_lower_limit(self, value: int) -> None:
        """Share the lower limit with the switch and persist it."""
        self._attr_native_value = value
        self.vehicle.charge_on_solar_lower_limit = value
        self._store.async_save(self.vehicle)

    @override
    async def async_set_native_value(self, value: float) -> None:
        """Set new value."""
        value = int(value)

        async with self.vehicle.charge_on_solar_lock:
            if not self.vehicle.charge_on_solar_enabled:
                self._async_store_lower_limit(value)
                self.async_write_ha_state()
                return

            sent_value = await async_set_charge_on_solar(
                partial(handle_vehicle_command, self.hass, self.config_entry),
                self.api,
                enabled=True,
                lower_charge_limit=value,
                charge_limit_soc=self.vehicle.charge_limit_soc,
            )
            self._async_store_lower_limit(sent_value)
            self.async_write_ha_state()
