"""Test pegel_online component."""

from unittest.mock import patch

from aiopegelonline.models import Station, StationMeasurements
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.pegel_online.const import CONF_STATION, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import PegelOnlineMock
from .const import (
    MOCK_CONFIG_ENTRY_DATA_DRESDEN,
    MOCK_CONFIG_ENTRY_DATA_HANAU_BRIDGE,
    MOCK_CONFIG_ENTRY_DATA_WUERZBURG,
    MOCK_STATION_DETAILS_DRESDEN,
    MOCK_STATION_DETAILS_HANAU_BRIDGE,
    MOCK_STATION_DETAILS_WUERZBURG,
    MOCK_STATION_MEASUREMENT_DRESDEN,
    MOCK_STATION_MEASUREMENT_HANAU_BRIDGE,
    MOCK_STATION_MEASUREMENT_WUERZBURG,
)


@pytest.mark.parametrize(
    (
        "mock_config_entry_data",
        "mock_station_details",
        "mock_station_measurement",
    ),
    [
        pytest.param(
            MOCK_CONFIG_ENTRY_DATA_DRESDEN,
            MOCK_STATION_DETAILS_DRESDEN,
            MOCK_STATION_MEASUREMENT_DRESDEN,
            id="dresden",
        ),
        pytest.param(
            MOCK_CONFIG_ENTRY_DATA_HANAU_BRIDGE,
            MOCK_STATION_DETAILS_HANAU_BRIDGE,
            MOCK_STATION_MEASUREMENT_HANAU_BRIDGE,
            id="hanau_bridge",
        ),
        pytest.param(
            MOCK_CONFIG_ENTRY_DATA_WUERZBURG,
            MOCK_STATION_DETAILS_WUERZBURG,
            MOCK_STATION_MEASUREMENT_WUERZBURG,
            id="wuerzburg",
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensor(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry_data: dict,
    mock_station_details: Station,
    mock_station_measurement: StationMeasurements,
) -> None:
    """Tests sensor entity."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=mock_config_entry_data,
        unique_id=mock_config_entry_data[CONF_STATION],
    )
    entry.add_to_hass(hass)
    with patch("homeassistant.components.pegel_online.PegelOnline") as pegelonline:
        pegelonline.return_value = PegelOnlineMock(
            station_details=mock_station_details,
            station_measurements=mock_station_measurement,
        )
        assert await hass.config_entries.async_setup(entry.entry_id)

    await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)
