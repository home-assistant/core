"""The tests for the Buienradar sensor platform."""

from datetime import timedelta
import json
from unittest.mock import patch

from buienradar.constants import MESSAGE, SUCCESS
from buienradar.urls import JSON_FEED_URL, json_precipitation_forecast_url
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    async_load_json_object_fixture,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.buienradar.const import DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, Platform, UnitOfLength, UnitOfSpeed
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import TEST_CFG_DATA, TEST_LATITUDE, TEST_LONGITUDE, setup_integration

CONDITIONS = {"stationname": "Eindhoven (6370)", "temperature": "8.2"}


@pytest.mark.usefixtures("mock_buienradar_feeds")
async def test_smoke_test_setup_component(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Smoke test for successfully set-up with default config."""
    mock_entry = MockConfigEntry(domain=DOMAIN, unique_id="TEST_ID", data=TEST_CFG_DATA)
    mock_entry.add_to_hass(hass)

    entity_ids = {
        cond: entity_registry.async_get_or_create(
            domain="sensor",
            platform="buienradar",
            unique_id=f"{TEST_LATITUDE:2.6f}{TEST_LONGITUDE:2.6f}{cond}",
            config_entry=mock_entry,
            original_name=f"Buienradar {cond}",
        ).entity_id
        for cond in CONDITIONS
    }

    await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    for cond, value in CONDITIONS.items():
        assert hass.states.get(entity_ids[cond]).state == value


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_buienradar_feeds")
async def test_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test all sensors."""
    with patch("homeassistant.components.buienradar.PLATFORMS", [Platform.SENSOR]):
        entry = await setup_integration(hass)

    await snapshot_platform(hass, entity_registry, snapshot, entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_sensors_not_created_for_unmeasured_quantities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test sensors are not created for quantities the station never measures."""
    feed = await async_load_json_object_fixture(hass, "feed.json", DOMAIN)
    for station in feed["actual"]["stationmeasurements"]:
        if station["stationid"] == 6370:
            station.pop("airpressure", None)
            station.pop("visibility", None)
    aioclient_mock.get(JSON_FEED_URL, text=json.dumps(feed))
    aioclient_mock.get(
        json_precipitation_forecast_url(TEST_LATITUDE, TEST_LONGITUDE),
        text=await async_load_fixture(hass, "rain.txt", DOMAIN),
    )

    # Simulate an existing install: the skipped sensors are already in the
    # entity registry from before the fix.
    entry = MockConfigEntry(domain=DOMAIN, unique_id="TEST_ID", data=TEST_CFG_DATA)
    entry.add_to_hass(hass)
    for key in (
        "pressure",
        "visibility",
        "barometerfc",
        "barometerfcname",
        "barometerfcnamenl",
    ):
        entity_registry.async_get_or_create(
            SENSOR_DOMAIN,
            DOMAIN,
            f"{TEST_LATITUDE:2.6f}{TEST_LONGITUDE:2.6f}{key}",
            config_entry=entry,
        )

    with patch("homeassistant.components.buienradar.PLATFORMS", [Platform.SENSOR]):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    def entity_id(key: str) -> str | None:
        """Return the entity id for a sensor key, or None if not created."""
        return entity_registry.async_get_entity_id(
            SENSOR_DOMAIN,
            DOMAIN,
            f"{TEST_LATITUDE:2.6f}{TEST_LONGITUDE:2.6f}{key}",
        )

    # Quantities the selected station never measures are not created.
    for key in (
        "pressure",
        "visibility",
        "barometerfc",
        "barometerfcname",
        "barometerfcnamenl",
    ):
        assert entity_id(key) is None

    # Measured quantities and derived/forecast sensors are still created.
    temperature_entity_id = entity_id("temperature")
    assert temperature_entity_id is not None
    temperature_state = hass.states.get(temperature_entity_id)
    assert temperature_state is not None
    assert temperature_state.state == "8.2"
    assert entity_id("humidity") is not None
    assert entity_id("condition") is not None
    assert entity_id("symbol") is not None
    assert entity_id("temperature_1d") is not None
    assert entity_id("precipitation_forecast_average") is not None


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_buienradar_feeds")
async def test_sensor_unavailable_and_recovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test sensors are unavailable after a failed update and recover."""
    # Outside the hour buienradar.nl updates its forecast, when failures keep the data.
    freezer.move_to("2026-01-14T12:00:00+00:00")
    with patch("homeassistant.components.buienradar.PLATFORMS", [Platform.SENSOR]):
        await setup_integration(hass)
    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, f"{TEST_LATITUDE:2.6f}{TEST_LONGITUDE:2.6f}temperature"
    )
    assert entity_id
    assert hass.states.get(entity_id).state == "8.2"

    with patch(
        "homeassistant.components.buienradar.util.parse_data",
        return_value={SUCCESS: False, MESSAGE: "no data"},
    ):
        freezer.tick(timedelta(minutes=10))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    # A failed update is retried two minutes later, with the same measurement.
    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id).state == "8.2"


@pytest.mark.parametrize(
    ("key", "unit", "expected"),
    [
        pytest.param("visibility", UnitOfLength.MILES, 14.54, id="visibility"),
        pytest.param("windspeed", UnitOfSpeed.MILES_PER_HOUR, 9.20, id="windspeed"),
        pytest.param(
            "windspeed_1d", UnitOfSpeed.MILES_PER_HOUR, 8.08, id="windspeed_forecast"
        ),
    ],
)
@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_buienradar_feeds")
async def test_unit_override(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    key: str,
    unit: str,
    expected: float,
) -> None:
    """Test values are converted once when the unit is overridden."""
    entity_id = entity_registry.async_get_or_create(
        SENSOR_DOMAIN, DOMAIN, f"{TEST_LATITUDE:2.6f}{TEST_LONGITUDE:2.6f}{key}"
    ).entity_id
    entity_registry.async_update_entity_options(
        entity_id, SENSOR_DOMAIN, {"unit_of_measurement": unit}
    )

    await setup_integration(hass)

    state = hass.states.get(entity_id)
    assert float(state.state) == pytest.approx(expected, abs=0.01)
