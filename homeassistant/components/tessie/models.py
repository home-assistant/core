"""The Tessie integration models."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tesla_fleet_api.tessie import (
    EnergySite,
    TessieStream,
    TessieStreamVehicle,
    Vehicle,
)

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers.device_registry import DeviceInfo

from .coordinator import (
    TessieEnergyHistoryCoordinator,
    TessieEnergySiteInfoCoordinator,
    TessieEnergySiteLiveCoordinator,
    TessieStateUpdateCoordinator,
)


@dataclass
class TessieData:
    """Data for the Tessie integration."""

    vehicles: list[TessieVehicleData]
    energysites: list[TessieEnergyData]
    stream: TessieStream | None = None


@dataclass
class TessieEnergyData:
    """Data for a Energy Site in the Tessie integration."""

    api: EnergySite
    live_coordinator: TessieEnergySiteLiveCoordinator | None
    info_coordinator: TessieEnergySiteInfoCoordinator
    history_coordinator: TessieEnergyHistoryCoordinator | None
    id: int
    device: DeviceInfo


@dataclass
class TessieVehicleData:
    """Data for a Tessie vehicle."""

    api: Vehicle
    data_coordinator: TessieStateUpdateCoordinator
    device: DeviceInfo
    vin: str
    stream_vehicle: TessieStreamVehicle | None = None
    streamed_fields: frozenset[str] = field(default_factory=frozenset)
    rehydrate_listeners: list[Callable[[dict[str, Any], float], bool]] = field(
        default_factory=list
    )
    on_live_update: Callable[[], None] | None = None

    def streams_fields(self, *fields: str) -> bool:
        """Return True if Fleet Telemetry streams all given fields for this vehicle."""
        return self.stream_vehicle is not None and all(
            f in self.streamed_fields for f in fields
        )

    def add_rehydrate_listener(
        self, listener: Callable[[dict[str, Any], float], bool]
    ) -> CALLBACK_TYPE:
        """Register a callback invoked when /state refreshes after stream connect."""
        self.rehydrate_listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self.rehydrate_listeners:
                self.rehydrate_listeners.remove(listener)
                if self.on_live_update is not None:
                    self.on_live_update()

        return _remove
