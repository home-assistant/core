"""Typing for the SolarEdge Monitoring API."""

from typing import TypedDict

from homeassistant.config_entries import ConfigEntry

from .coordinator import (
    SolarEdgeDataService,
    SolarEdgeModulesCoordinator,
    SolarEdgeSite,
)

type SolarEdgeConfigEntry = ConfigEntry[SolarEdgeData]


class SolarEdgeData(TypedDict, total=False):
    """Data for the solaredge integration."""

    api_client: SolarEdgeSite
    modules_coordinator: SolarEdgeModulesCoordinator
    data_services: list[SolarEdgeDataService]
