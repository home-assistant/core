"""The tests for the london_air platform."""

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pylondonair import (
    NO_SPECIES_DATA,
    LondonAirConnectionError,
    LondonAirData,
    LondonAirUpdateError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.london_air.const import (
    CONF_LOCATIONS,
    CONFIG_ENTRY_VERSION,
    DOMAIN,
    SCAN_INTERVAL,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

API_ERRORS = [
    pytest.param(
        LondonAirConnectionError("Request to London Air API failed"),
        id="connection-error",
    ),
    pytest.param(
        LondonAirUpdateError("Invalid JSON from London Air API"),
        id="update-error",
    ),
]


@pytest.mark.usefixtures("setup_entry")
async def test_valid_state(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test for operational london_air sensor with proper attributes."""
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"
    assert state.attributes["updated"] == "2017-08-03 03:00:00"
    assert state.attributes["sites"] == 2
    assert state.attributes["friendly_name"] == "Merton Air Quality"
    assert state.attributes["options"] == ["Low", "Moderate", "High", "Very high"]

    entity_entry = entity_registry.async_get("sensor.merton_air_quality")
    assert entity_entry is not None
    assert entity_entry == snapshot(name="entity")
    assert device_registry.async_get(entity_entry.device_id) == snapshot(name="device")

    sites = state.attributes["data"]
    assert sites is not None
    assert len(sites) == 2
    assert sites[0]["site_code"] == "ME2"
    assert sites[0]["site_type"] == "Roadside"
    assert sites[0]["site_name"] == "Merton Road"
    assert sites[0]["pollutants_status"] == "Low"

    pollutants = sites[0]["pollutants"]
    assert pollutants is not None
    assert len(pollutants) == 1
    assert pollutants[0]["code"] == "PM10"
    assert pollutants[0]["quality"] == "Low"
    assert int(pollutants[0]["index"]) == 2
    assert pollutants[0]["summary"] == "PM10 is Low"


@pytest.mark.parametrize("error", API_ERRORS)
async def test_api_failure(
    hass: HomeAssistant,
    error: LondonAirConnectionError | LondonAirUpdateError,
    locations: list[str],
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that a failed first refresh leaves the entry in setup retry."""
    mock_london_air_client.async_update.side_effect = error
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={CONF_LOCATIONS: locations},
        title="London Air",
        version=CONFIG_ENTRY_VERSION,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.get("sensor.merton_air_quality") is None


@pytest.mark.parametrize("error", API_ERRORS)
async def test_update_failure_keeps_last_data(
    hass: HomeAssistant,
    error: LondonAirConnectionError | LondonAirUpdateError,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that a failed update keeps the last good data."""
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"

    data_before = setup_entry.runtime_data.data

    mock_london_air_client.async_update.side_effect = error
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # A failed update marks the entity unavailable but keeps the last good data
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert setup_entry.runtime_data.data is data_before


async def test_connection_error_logs_unavailable_once(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a connection error logs unavailable once and recovered once."""
    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"

    mock_london_air_client.async_update.side_effect = LondonAirConnectionError(
        "Request to London Air API failed"
    )
    for _ in range(2):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert caplog.text.count("london_air is unavailable") == 1

    mock_london_air_client.async_update.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.merton_air_quality")
    assert state is not None
    assert state.state == "Low"
    assert caplog.text.count("Fetching london_air data recovered") == 1
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert caplog.text.count("Fetching london_air data recovered") == 1


@pytest.mark.parametrize(
    ("locations", "entity_id"),
    [
        pytest.param(
            ["City of London"],
            "sensor.city_of_london_air_quality",
            id="authority-without-sites",
        ),
        pytest.param(
            ["Barking and Dagenham"],
            "sensor.barking_and_dagenham_air_quality",
            id="authority-not-in-data",
        ),
    ],
)
@pytest.mark.usefixtures("setup_entry")
async def test_authority_without_site_data(hass: HomeAssistant, entity_id: str) -> None:
    """Test an authority with no usable site data."""
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["updated"] is None
    assert state.attributes["sites"] == 0


@pytest.mark.parametrize("locations", [pytest.param(["Barnet"], id="barnet")])
@pytest.mark.usefixtures("setup_entry")
async def test_site_without_pollutants(hass: HomeAssistant) -> None:
    """Test a site that reports no pollutant data."""
    state = hass.states.get("sensor.barnet_air_quality")
    assert state is not None
    assert state.state == "Low"
    site = state.attributes["data"][0]
    assert site["pollutants"] == [NO_SPECIES_DATA]
    assert site["pollutants_status"] == "no_species_data"
    assert site["number_of_pollutants"] == 0


@pytest.mark.parametrize(
    "locations",
    [pytest.param(["Sutton"], id="highest-band")],
)
@pytest.mark.usefixtures("setup_entry")
async def test_highest_band_state(hass: HomeAssistant) -> None:
    """Test that the highest band publishes without tripping the enum check."""
    state = hass.states.get("sensor.sutton_air_quality")
    assert state is not None
    assert state.state == "Very high"


@pytest.mark.parametrize(
    "locations",
    [pytest.param(["Bexley"], id="empty-status")],
)
@pytest.mark.usefixtures("setup_entry")
async def test_empty_status_publishes_unknown(hass: HomeAssistant) -> None:
    """Test that an empty status publishes unknown while keeping site attributes."""
    state = hass.states.get("sensor.bexley_air_quality")
    assert state is not None
    assert state.state == "unknown"
    assert state.attributes["sites"] == 1
    assert state.attributes["data"][0]["site_code"] == "BE1"


@pytest.mark.usefixtures("setup_entry")
async def test_update_interval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that the coordinator polls at the configured interval."""
    assert mock_london_air_client.async_update.await_count == 1
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert mock_london_air_client.async_update.await_count == 2


async def test_multiple_yaml_blocks_merge_locations(
    hass: HomeAssistant,
    london_air_data: LondonAirData,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that multiple YAML blocks merge their locations into one entry."""
    mock_london_air_client.async_update.return_value = london_air_data
    assert await async_setup_component(
        hass,
        "sensor",
        {
            "sensor": [
                {"platform": "london_air", "locations": ["Merton"]},
                {"platform": "london_air", "locations": ["Barnet"]},
            ]
        },
    )
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert set(entries[0].options[CONF_LOCATIONS]) == {"Merton", "Barnet"}

    assert hass.states.get("sensor.merton_air_quality") is not None
    assert hass.states.get("sensor.barnet_air_quality") is not None


async def test_yaml_merge_with_unmigrated_v1_entry(
    hass: HomeAssistant,
    london_air_data: LondonAirData,
    mock_london_air_client: AsyncMock,
) -> None:
    """Test that YAML merge works when the existing entry has not been migrated yet."""
    mock_london_air_client.async_update.return_value = london_air_data
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_LOCATIONS: ["Merton"]},
        version=1,
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(
        hass,
        "sensor",
        {"sensor": [{"platform": "london_air", "locations": ["Barnet"]}]},
    )
    await hass.async_block_till_done()
    assert entry.version == 2
    assert set(entry.options[CONF_LOCATIONS]) == {"Merton", "Barnet"}
