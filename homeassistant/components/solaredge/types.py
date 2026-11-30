"""Typing for the SolarEdge Monitoring API."""

from typing import TypedDict

from homeassistant.config_entries import ConfigEntry

from .coordinator import SolarEdgeModulesCoordinator, SolarEdgeV2Coordinator

type SolarEdgeConfigEntry = ConfigEntry[SolarEdgeData]


class SolarEdgeData(TypedDict, total=False):
    """Data for the solaredge integration."""

    modules_coordinator: SolarEdgeModulesCoordinator
    v2_coordinator: SolarEdgeV2Coordinator
