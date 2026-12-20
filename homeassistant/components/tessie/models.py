"""The Tessie integration models."""

from dataclasses import dataclass, field

from tesla_fleet_api.tessie import (
    EnergySite,
    TessieStream,
    TessieStreamVehicle,
    Vehicle,
)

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

    def streams_fields(self, *fields: str) -> bool:
        """Return True if Fleet Telemetry streams all given fields for this vehicle."""
        return self.stream_vehicle is not None and all(
            f in self.streamed_fields for f in fields
        )
