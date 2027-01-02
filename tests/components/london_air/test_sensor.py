"""The tests for the london_air platform."""

from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from pylondonair import (
    NO_SPECIES_DATA,
    Authority,
    LondonAirConnectionError,
    LondonAirData,
    LondonAirUpdateError,
    Pollutant,
    Site,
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
from homeassistant.components.london_air.sensor import SiteBandSensor, SiteIndexSensor
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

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


UPDATED = datetime(2017, 8, 3, 3, 0, 0, tzinfo=ZoneInfo("Europe/London"))


def _pollutant(code: str, quality: str, index: str) -> Pollutant:
    """Build a Pollutant."""
    return Pollutant(
        code=code,
        description=code,
        quality=quality,
        index=index,
        summary=f"{code} is {quality}",
        index_source="Trigger",
    )


def _site(site_code: str, site_name: str, pollutants: tuple[Pollutant, ...]) -> Site:
    """Build a Site."""
    return Site(
        site_code=site_code,
        site_name=site_name,
        site_type="Roadside",
        latitude="51.4161384794862",
        longitude="-0.192230805042824",
        updated=UPDATED,
        pollutants=pollutants,
        status="Low",
        number_of_pollutants=len(pollutants),
    )


def _merton_data(sites: tuple[Site, ...]) -> LondonAirData:
    """Build a LondonAirData with a custom Merton."""
    merton = Authority(
        name="Merton",
        code="24",
        centre_latitude="51.415672",
        centre_longitude="-0.191814",
        sites=sites,
        status="Low",
    )
    return LondonAirData(
        group_name="London",
        time_to_live=38,
        authorities={"Merton": merton},
    )


async def test_site_child_device(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that site sensors are on a child device under the borough device."""
    borough_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), config_entry_id=setup_entry.entry_id
    )
    assert borough_device is not None

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME2_PM10")
    assert entity_id is not None
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry is not None
    assert entity_entry.device_id is not None

    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "Merton_ME2"), config_entry_id=setup_entry.entry_id
    )
    assert site_device is not None
    assert site_device.parent_device_id == borough_device.id
    assert site_device.name == "Merton Road"
    assert entity_entry.device_id == site_device.id


@pytest.mark.usefixtures("setup_entry")
async def test_site_sensors_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that site sensors are disabled by default."""
    for unique_id in (
        "Merton_ME2_PM10",
        "Merton_ME2_PM10_band",
        "Merton_ME9_NO2",
        "Merton_ME9_NO2_band",
    ):
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None
        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("setup_entry")
async def test_site_sensor_values(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the site sensor values after enabling."""
    index_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "Merton_ME2_PM10"
    )
    band_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "Merton_ME2_PM10_band"
    )
    assert index_entity_id is not None
    assert band_entity_id is not None

    with patch("homeassistant.config_entries.RELOAD_AFTER_UPDATE_DELAY", 1):
        entity_registry.async_update_entity(index_entity_id, disabled_by=None)
        entity_registry.async_update_entity(band_entity_id, disabled_by=None)
        await hass.async_block_till_done(wait_background_tasks=True)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    index_state = hass.states.get(index_entity_id)
    assert index_state is not None
    assert index_state.state == "2.0"

    band_state = hass.states.get(band_entity_id)
    assert band_state is not None
    assert band_state.state == "low"
    assert band_state.attributes["options"] == [
        "low",
        "moderate",
        "high",
        "very_high",
    ]


@pytest.mark.usefixtures("setup_entry")
async def test_site_sensor_full_names(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that site sensors use the full pollutant names."""
    index_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "Merton_ME2_PM10"
    )
    assert index_entity_id is not None

    with patch("homeassistant.config_entries.RELOAD_AFTER_UPDATE_DELAY", 1):
        entity_registry.async_update_entity(index_entity_id, disabled_by=None)
        await hass.async_block_till_done(wait_background_tasks=True)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(index_entity_id)
    assert state is not None
    assert state.attributes["friendly_name"] == "Merton Road Particulate matter 10"


async def test_unknown_pollutant_code(
    hass: HomeAssistant,
    locations: list[str],
    mock_london_air_client: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that an unknown pollutant code falls back to the code as name."""
    mock_london_air_client.async_update.return_value = _merton_data(
        (_site("ME2", "Merton Road", (_pollutant("XYZ", "Low", "3"),)),)
    )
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

    assert "Unknown pollutant code 'XYZ'" in caplog.text
    assert "https://github.com/home-assistant/core/issues" in caplog.text

    index_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "Merton_ME2_XYZ"
    )
    assert index_entity_id is not None

    with patch("homeassistant.config_entries.RELOAD_AFTER_UPDATE_DELAY", 1):
        entity_registry.async_update_entity(index_entity_id, disabled_by=None)
        await hass.async_block_till_done(wait_background_tasks=True)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(index_entity_id)
    assert state is not None
    assert state.state == "3.0"
    assert state.attributes["friendly_name"] == "Merton Road XYZ"


async def test_dynamic_addition(
    hass: HomeAssistant,
    locations: list[str],
    mock_london_air_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that new pollutants are added dynamically."""
    mock_london_air_client.async_update.return_value = _merton_data(
        (_site("ME2", "Merton Road", (_pollutant("PM10", "Low", "2"),)),)
    )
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

    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME2_PM10")
        is not None
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME9_NO2") is None
    )

    mock_london_air_client.async_update.return_value = _merton_data(
        (
            _site("ME2", "Merton Road", (_pollutant("PM10", "Low", "2"),)),
            _site("ME9", "Morden Civic Centre 2", (_pollutant("NO2", "Low", "1"),)),
        )
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME9_NO2")
        is not None
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME9_NO2_band")
        is not None
    )


async def test_dynamic_removal(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_london_air_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that removed pollutants are removed dynamically."""
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME9_NO2")
        is not None
    )

    mock_london_air_client.async_update.return_value = _merton_data(
        (_site("ME2", "Merton Road", (_pollutant("PM10", "Low", "2"),)),)
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME9_NO2") is None
    )
    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "Merton_ME9"), config_entry_id=setup_entry.entry_id
    )
    assert site_device is None


async def test_parent_removal_cascade(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that removing the borough device removes the site child devices."""
    borough_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), config_entry_id=setup_entry.entry_id
    )
    assert borough_device is not None
    site_device = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "Merton_ME2"), config_entry_id=setup_entry.entry_id
    )
    assert site_device is not None

    device_registry.async_remove_device(borough_device.id)
    await hass.async_block_till_done()

    site_device_after = device_registry.async_get_child_device_by_identifier(
        (DOMAIN, "Merton_ME2"), config_entry_id=setup_entry.entry_id
    )
    assert site_device_after is None


@pytest.mark.usefixtures("setup_entry")
async def test_borough_sensor_enabled(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the borough sensor is enabled by default."""
    entity_entry = entity_registry.async_get("sensor.merton_air_quality")
    assert entity_entry is not None
    assert entity_entry.disabled_by is None


async def test_site_sensor_missing_pollutant_data(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
) -> None:
    """Test site sensors return None when the pollutant data is missing."""
    coordinator = setup_entry.runtime_data

    # Authority is missing from the data.
    missing_authority = SiteIndexSensor(
        coordinator, "Nonexistent", "ME2", "Merton Road", "PM10"
    )
    assert missing_authority.native_value is None

    # Pollutant code is missing from the site.
    missing_code = SiteIndexSensor(coordinator, "Merton", "ME2", "Merton Road", "XYZ")
    assert missing_code.native_value is None

    # Band sensor with a missing pollutant code.
    missing_band = SiteBandSensor(coordinator, "Merton", "ME2", "Merton Road", "XYZ")
    assert missing_band.native_value is None


@pytest.mark.usefixtures("setup_entry")
async def test_site_sensor_non_numeric_index(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_london_air_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a non-numeric index yields an unknown value."""
    mock_london_air_client.async_update.return_value = _merton_data(
        (_site("ME2", "Merton Road", (_pollutant("PM10", "Low", "N/A"),)),)
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    index_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "Merton_ME2_PM10"
    )
    assert index_entity_id is not None
    with patch("homeassistant.config_entries.RELOAD_AFTER_UPDATE_DELAY", 1):
        entity_registry.async_update_entity(index_entity_id, disabled_by=None)
        await hass.async_block_till_done(wait_background_tasks=True)

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done(wait_background_tasks=True)

    state = hass.states.get(index_entity_id)
    assert state is not None
    assert state.state == "unknown"


async def test_dynamic_addition_skipped_when_borough_device_removed(
    hass: HomeAssistant,
    locations: list[str],
    mock_london_air_client: AsyncMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that new site sensors are not added when the borough device is removed."""
    mock_london_air_client.async_update.return_value = _merton_data(
        (_site("ME2", "Merton Road", (_pollutant("PM10", "Low", "2"),)),)
    )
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

    borough_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "Merton"), config_entry_id=entry.entry_id
    )
    assert borough_device is not None
    device_registry.async_remove_device(borough_device.id)
    await hass.async_block_till_done()

    mock_london_air_client.async_update.return_value = _merton_data(
        (
            _site(
                "ME2",
                "Merton Road",
                (_pollutant("PM10", "Low", "2"), _pollutant("NO2", "Low", "1")),
            ),
        )
    )
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME2_NO2") is None
    )


async def test_setup_removes_stale_site_entities(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that site entities and devices that vanished while stopped are removed on setup."""
    await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()

    parent_device_id = dr.async_get_device_id_by_identifier(
        hass, (DOMAIN, "Merton"), config_entry_id=setup_entry.entry_id
    )

    # Simulate a site and its sensors left in the registries from a previous
    # session after the site disappeared from the API.
    stale_entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        unique_id="Merton_ME5_O3",
        config_entry=setup_entry,
    )
    stale_band_entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        unique_id="Merton_ME5_O3_band",
        config_entry=setup_entry,
    )
    stale_device = device_registry.async_get_or_create_child(
        config_entry_id=setup_entry.entry_id,
        identifiers={(DOMAIN, "Merton_ME5")},
        parent_device_id=parent_device_id,
    )

    await hass.config_entries.async_setup(setup_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(stale_entity.entity_id) is None
    assert entity_registry.async_get(stale_band_entity.entity_id) is None
    assert device_registry.async_get(stale_device.id) is None
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, "Merton_ME2_PM10")
        is not None
    )


async def test_setup_keeps_site_device_without_readings(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_london_air_client: AsyncMock,
    london_air_data: LondonAirData,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that a site device is kept when the site has no current readings."""
    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "Merton_ME2"), config_entry_id=setup_entry.entry_id
        )
        is not None
    )

    await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()

    # The API still lists ME2, but all of its readings are "No data".
    merton = london_air_data.authorities["Merton"]
    me2 = merton.sites[0]
    me2_no_readings = replace(
        me2, pollutants=(), status=NO_SPECIES_DATA, number_of_pollutants=0
    )
    new_merton = replace(merton, sites=(me2_no_readings, *merton.sites[1:]))
    mock_london_air_client.async_update.return_value = replace(
        london_air_data,
        authorities={**london_air_data.authorities, "Merton": new_merton},
    )

    await hass.config_entries.async_setup(setup_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        device_registry.async_get_child_device_by_identifier(
            (DOMAIN, "Merton_ME2"), config_entry_id=setup_entry.entry_id
        )
        is not None
    )
