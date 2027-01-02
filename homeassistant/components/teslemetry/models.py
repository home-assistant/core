"""The Teslemetry integration models."""

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from tesla_fleet_api import firmware_at_least
from tesla_fleet_api.const import Scope
from tesla_fleet_api.router import VehicleRouter
from tesla_fleet_api.tesla import EnergySiteRouter
from tesla_fleet_api.tesla.powerwall import (
    BatteryUnit,
    battery_units,
    component_float,
    component_serial,
)
from tesla_fleet_api.tesla.powerwall.dispatch import (
    DispatchRoute,
    select_dispatch_route,
)
from tesla_fleet_api.tesla.vehicle.bluetooth import VehicleBluetooth
from tesla_fleet_api.teslemetry import EnergySite, Vehicle
from teslemetry_stream import TeslemetryStream, TeslemetryStreamVehicle

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.storage import Store

from .const import CHARGE_ON_SOLAR_LOWER_LIMIT_DEFAULT, DOMAIN
from .coordinator import (
    TeslemetryChargingHistoryCoordinator,
    TeslemetryEnergyHistoryCoordinator,
    TeslemetryEnergySiteInfoCoordinator,
    TeslemetryEnergySiteLiveCoordinator,
    TeslemetryLocalComponentsCoordinator,
    TeslemetryLocalConfigCoordinator,
    TeslemetryLocalStatusCoordinator,
    TeslemetryMetadataCoordinator,
    TeslemetryVehicleDataCoordinator,
    TeslemetryWallConnectorTotalsCoordinator,
)

type TeslemetryConfigEntry = ConfigEntry[TeslemetryData]

STORAGE_VERSION = 1


@dataclass
class TeslemetryData:
    """Data for the Teslemetry integration."""

    vehicles: list[TeslemetryVehicleData]
    energysites: list[TeslemetryEnergyData]
    scopes: list[Scope]
    stream: TeslemetryStream | None
    metadata_coordinator: TeslemetryMetadataCoordinator
    charge_on_solar_store: TeslemetryChargeOnSolarStore | None
    charging_history_coordinator: TeslemetryChargingHistoryCoordinator | None


@dataclass
class TeslemetryVehicleData:
    """Data for a vehicle in the Teslemetry integration."""

    api: Vehicle | VehicleRouter
    config_entry: TeslemetryConfigEntry
    coordinator: TeslemetryVehicleDataCoordinator
    poll: bool
    stream: TeslemetryStream
    stream_vehicle: TeslemetryStreamVehicle
    vin: str
    firmware: str
    device: DeviceInfo
    # Set exactly when the vehicle has a Bluetooth subentry; ble_api is
    # additionally None when the private key could not be loaded.
    ble_address: str | None
    ble_api: VehicleBluetooth | None
    wakelock: asyncio.Lock = field(default_factory=asyncio.Lock)
    charge_limit_soc: int | None = None
    charge_on_solar_lower_limit: int = CHARGE_ON_SOLAR_LOWER_LIMIT_DEFAULT
    charge_on_solar_enabled: bool | None = None
    charge_on_solar_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def polls_charge_limit(self) -> bool:
        """Whether this vehicle's charge limit comes from polling rather than the stream."""
        return self.poll or not firmware_at_least(self.firmware, "2024.26")


class TeslemetryChargeOnSolarStore:
    """Persist each vehicle's charge-on-solar settings for the config entry.

    The switch and lower limit number each send both values, and a registry-disabled
    entity's restore state expires, so the settings are stored independently of them.
    """

    def __init__(self, hass: HomeAssistant, entry: TeslemetryConfigEntry) -> None:
        """Initialize the store."""
        self._store = Store[dict[str, dict[str, Any]]](
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}.charge_on_solar.{entry.entry_id}",
            owner=entry,
        )
        self._data: dict[str, dict[str, Any]] = {}

    async def async_load(self, vehicles: list[TeslemetryVehicleData]) -> None:
        """Load the stored settings into each vehicle."""
        self._data = await self._store.async_load() or {}
        for vehicle in vehicles:
            if stored := self._data.get(vehicle.vin):
                vehicle.charge_on_solar_enabled = stored["enabled"]
                vehicle.charge_on_solar_lower_limit = stored["lower_limit"]
                vehicle.charge_limit_soc = stored["charge_limit_soc"]

    @callback
    def async_save(self, vehicle: TeslemetryVehicleData) -> None:
        """Schedule saving a vehicle's current settings if they changed."""
        settings = {
            "enabled": vehicle.charge_on_solar_enabled,
            "lower_limit": vehicle.charge_on_solar_lower_limit,
            "charge_limit_soc": vehicle.charge_limit_soc,
        }
        if self._data.get(vehicle.vin) == settings:
            return
        self._data[vehicle.vin] = settings
        self._store.async_delay_save(lambda: self._data)

    async def async_remove(self) -> None:
        """Remove the stored settings."""
        await self._store.async_remove()


@dataclass
class TeslemetryEnergyData:
    """Data for an energy site in the Teslemetry integration."""

    api: EnergySite | EnergySiteRouter
    live_coordinator: TeslemetryEnergySiteLiveCoordinator | None
    info_coordinator: TeslemetryEnergySiteInfoCoordinator
    history_coordinator: TeslemetryEnergyHistoryCoordinator | None
    wall_connector_totals_coordinator: TeslemetryWallConnectorTotalsCoordinator | None
    id: int
    device: DeviceInfo
    # Only sites with a battery/Powerwall can pair for local TEDAPI control.
    can_local_control: bool
    subentry_id: str | None
    # Only set when the site is paired with its local gateway.
    local_status_coordinator: TeslemetryLocalStatusCoordinator | None = None
    local_components_coordinator: TeslemetryLocalComponentsCoordinator | None = None
    local_config_coordinator: TeslemetryLocalConfigCoordinator | None = None
    # Battery units by DIN, or by serial number for an expansion; None until matched.
    local_battery_units: dict[str, BatteryUnit] | None = None
    # Serial number of each battery row, and whether the row reports a capacity.
    local_battery_rows: list[tuple[str | None, bool]] | None = None

    def match_battery_units(self) -> dict[str, BatteryUnit] | None:
        """Return the battery units of a paired site, or None until they are known.

        The gateway can answer before it lists its Powerwalls or their battery
        readings, and the last known units are kept through such an answer.
        """
        status = self.local_status_coordinator
        components = self.local_components_coordinator
        if TYPE_CHECKING:
            assert status
            assert components
        if not status.data or not components.last_update_success:
            return self.local_battery_units
        data = components.data
        rows = [
            (
                component_serial(data, slot),
                (component_float(data, "bms", "BMS_nominalFullPackEnergy", slot) or 0)
                > 0,
            )
            for slot in range(len(data.get("components", {}).get("bms") or []))
        ]
        # The library logs a warning on every match that drops a phantom battery.
        if self.local_battery_units is not None and rows == self.local_battery_rows:
            return self.local_battery_units
        units = battery_units({}, status.data, data)
        if any(unit.din for unit in units) and any(
            has_energy for _, has_energy in rows
        ):
            self.local_battery_rows = rows
            self.local_battery_units = {
                unit_id: unit for unit in units if (unit_id := unit.unit_id)
            }
        return self.local_battery_units

    @property
    def battery_command_route(self) -> DispatchRoute:
        """Return where battery commands go, as gateway firmware 27.2 refuses local dispatch."""
        return select_dispatch_route(
            self.info_coordinator.data.get("version"),
            locally_paired=isinstance(self.api, EnergySiteRouter),
            remote_service_enabled=None,
        ).route

    def config_writes_available(self, metadata: dict[str, Any]) -> bool:
        """Return whether a gateway config.json write can reach the site.

        Unlike battery dispatch, local control writes it on any gateway firmware.
        """
        return isinstance(self.api, EnergySiteRouter) or self.signed_commands_available(
            metadata
        )

    def signed_commands_available(self, metadata: dict[str, Any]) -> bool:
        """Return whether commands Teslemetry signs with its own key can reach the site.

        The cloud can only route them once Teslemetry's key is verified on the
        gateway, which metadata reports as paired; null means not yet known.
        """
        return self.battery_command_route is DispatchRoute.LOCAL or bool(
            metadata["energy_sites"].get(str(self.id), {}).get("paired")
        )
