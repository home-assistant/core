"""Tests for the WeatherFlow diagnostics."""

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from pyweatherflowudp.aioudp import LocalEndpoint
from syrupy.assertion import SnapshotAssertion
from syrupy.filters import props

from homeassistant.core import HomeAssistant

from . import setup_integration

ALL_DEVICE_PACKETS = (
    "hub_status.json",
    "device.json",
    "obs_st.json",
    "air_status.json",
    "obs_air.json",
    "sky_status.json",
    "obs_sky.json",
)


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_udp_endpoint: LocalEndpoint,
) -> None:
    """Test config entry diagnostics for every device type."""
    await setup_integration(
        hass, mock_config_entry, mock_udp_endpoint, ALL_DEVICE_PACKETS
    )

    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == snapshot(exclude=props("created_at", "modified_at", "entry_id"))
