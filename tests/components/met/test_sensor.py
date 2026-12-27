"""Test Met.no sensor entities."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
from http import HTTPStatus
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL as YarlURL

from homeassistant.components.met.const import CONF_TRACK_HOME, DOMAIN
from homeassistant.components.met.coordinator import URL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_ELEVATION,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

LATITUDE = "sensor.test_home_forecast_latitude"
LONGITUDE = "sensor.test_home_forecast_longitude"
RETRIEVAL = "sensor.test_home_last_forecast_retrieval"
WEATHER = "weather.test_home"

START = "2026-06-01T12:00:00+00:00"

# Longer than the randomized update interval of the coordinator
COORDINATOR_INTERVAL = timedelta(minutes=66)
# Longer than the time PyMetno serves a forecast from its cache
CACHE_INTERVAL = timedelta(hours=3, minutes=6)


class MetServer:
    """Fake Met.no server, answering for the coordinates of each request."""

    def __init__(self, aioclient_mock: AiohttpClientMocker) -> None:
        """Initialize the server."""
        self.status = HTTPStatus.OK
        self.include_geometry = True
        self.request_count = 0
        self.gates: dict[str, asyncio.Event] = {}
        aioclient_mock.get(URL, side_effect=self._respond)

    async def _respond(
        self, method: str, url: YarlURL, data: Any
    ) -> AiohttpClientMockResponse:
        """Respond with a forecast that has the latitude as temperature."""
        self.request_count += 1
        latitude = float(url.query["lat"])
        now = dt_util.utcnow()
        if gate := self.gates.get(url.query["lat"]):
            await gate.wait()
        payload: dict[str, Any] = {
            "properties": {
                "timeseries": [
                    {
                        "time": (now + timedelta(hours=hour)).strftime(
                            "%Y-%m-%dT%H:00:00Z"
                        ),
                        "data": {"instant": {"details": {"air_temperature": latitude}}},
                    }
                    for hour in range(12)
                ]
            }
        }
        if self.include_geometry:
            payload["geometry"] = {
                "type": "Point",
                "coordinates": [
                    float(url.query["lon"]),
                    latitude,
                    int(url.query["altitude"]),
                ],
            }
        return AiohttpClientMockResponse(method, url, status=self.status, json=payload)


@pytest.fixture
def met_server(aioclient_mock: AiohttpClientMocker) -> MetServer:
    """Return the fake Met.no server."""
    return MetServer(aioclient_mock)


@pytest.fixture
async def home_entry(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, met_server: MetServer
) -> MockConfigEntry:
    """Return an entry that tracks the home location."""
    freezer.move_to(START)
    await hass.config.async_update(latitude=59.9139, longitude=10.7522, elevation=23)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_TRACK_HOME: True}, version=2)
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup_home(
    hass: HomeAssistant,
    entity_registry_enabled_by_default: None,
    home_entry: MockConfigEntry,
) -> None:
    """Set up the entry that tracks the home location."""
    await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def assert_published(hass: HomeAssistant) -> Callable[[str, str, str], None]:
    """Return a check that the sensors and the weather are for one retrieval."""

    def _assert_published(latitude: str, longitude: str, retrieval: str) -> None:
        assert hass.states.get(LATITUDE).state == latitude
        assert hass.states.get(LONGITUDE).state == longitude
        assert hass.states.get(RETRIEVAL).state == retrieval
        assert hass.states.get(WEATHER).attributes["temperature"] == pytest.approx(
            float(latitude), abs=0.05
        )

    return _assert_published


async def _run_pending() -> None:
    """Let the event loop progress while a request is held by the server."""
    for _ in range(20):
        await asyncio.sleep(0)


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    """Move the time, and let the coordinator refresh."""
    freezer.tick(delta)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.usefixtures("setup_home")
async def test_initial_retrieval(
    entity_registry: er.EntityRegistry,
    home_entry: MockConfigEntry,
    assert_published: Callable[[str, str, str], None],
) -> None:
    """Test the sensors after the first successful retrieval."""
    assert_published("59.9139", "10.7522", START)
    for entity_id, key in (
        (LATITUDE, "forecast_latitude"),
        (LONGITUDE, "forecast_longitude"),
        (RETRIEVAL, "last_forecast_retrieval"),
    ):
        entity = entity_registry.async_get(entity_id)
        assert entity.entity_category is EntityCategory.DIAGNOSTIC
        assert entity.unique_id == f"{home_entry.entry_id}-{key}"


async def test_disabled_by_default(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    home_entry: MockConfigEntry,
) -> None:
    """Test the sensors are disabled by default."""
    await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(WEATHER)
    for entity_id in (LATITUDE, LONGITUDE, RETRIEVAL):
        entity = entity_registry.async_get(entity_id)
        assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_startup_before_first_retrieval(
    hass: HomeAssistant, home_entry: MockConfigEntry, met_server: MetServer
) -> None:
    """Test nothing is published when no forecast was retrieved yet."""
    met_server.status = HTTPStatus.INTERNAL_SERVER_ERROR
    await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    assert home_entry.state is ConfigEntryState.SETUP_RETRY
    assert hass.states.async_all(["sensor", "weather"]) == []


@pytest.mark.usefixtures("setup_home")
async def test_location_change(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    assert_published: Callable[[str, str, str], None],
) -> None:
    """Test the precision is the one Met.no returned the forecast for."""
    freezer.tick(timedelta(minutes=5))
    await hass.config.async_update(latitude=57.70887654, longitude=11.97456789)
    await hass.async_block_till_done()

    assert_published("57.7089", "11.9746", "2026-06-01T12:05:00+00:00")


@pytest.mark.usefixtures("setup_home")
async def test_location_change_failure_and_recovery(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    met_server: MetServer,
    assert_published: Callable[[str, str, str], None],
) -> None:
    """Test a failed retrieval does not publish the new location."""
    met_server.status = HTTPStatus.INTERNAL_SERVER_ERROR
    await hass.config.async_update(latitude=57.7089, longitude=11.9746)
    await hass.async_block_till_done()

    for entity_id in (LATITUDE, LONGITUDE, RETRIEVAL, WEATHER):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE

    met_server.status = HTTPStatus.OK
    await _tick(hass, freezer, COORDINATOR_INTERVAL)

    assert_published("57.7089", "11.9746", "2026-06-01T13:06:00+00:00")


@pytest.mark.usefixtures("setup_home")
async def test_location_change_during_request(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    met_server: MetServer,
    assert_published: Callable[[str, str, str], None],
) -> None:
    """Test the new location is not published with the response for the old one."""
    old_gate = met_server.gates["59.9139"] = asyncio.Event()
    new_gate = met_server.gates["57.7089"] = asyncio.Event()

    freezer.tick(CACHE_INTERVAL)
    async_fire_time_changed(hass)
    await _run_pending()
    await hass.config.async_update(latitude=57.7089, longitude=11.9746)
    await _run_pending()
    assert met_server.request_count == 2
    assert_published("59.9139", "10.7522", START)

    # The response for the old location is not used, so no forecast is published
    old_gate.set()
    await _run_pending()
    assert met_server.request_count == 3
    assert hass.states.get(WEATHER).state == STATE_UNKNOWN
    assert hass.states.get(LATITUDE).state == STATE_UNKNOWN
    assert hass.states.get(LONGITUDE).state == STATE_UNKNOWN
    assert hass.states.get(RETRIEVAL).state == STATE_UNKNOWN

    new_gate.set()
    await hass.async_block_till_done()
    assert_published("57.7089", "11.9746", "2026-06-01T15:06:00+00:00")


@pytest.mark.usefixtures("setup_home")
async def test_cached_forecast_is_not_a_retrieval(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    met_server: MetServer,
    assert_published: Callable[[str, str, str], None],
) -> None:
    """Test a refresh served from the cache of the library keeps the timestamp."""
    await _tick(hass, freezer, COORDINATOR_INTERVAL)
    assert met_server.request_count == 1
    assert_published("59.9139", "10.7522", START)

    await _tick(hass, freezer, CACHE_INTERVAL)
    assert met_server.request_count == 2
    assert_published("59.9139", "10.7522", "2026-06-01T16:12:00+00:00")


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_response_without_geometry(
    hass: HomeAssistant, home_entry: MockConfigEntry, met_server: MetServer
) -> None:
    """Test the weather does not depend on the coordinates in the response."""
    met_server.include_geometry = False
    await hass.config_entries.async_setup(home_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(WEATHER).attributes["temperature"] == 59.9
    assert hass.states.get(LATITUDE).state == STATE_UNKNOWN
    assert hass.states.get(LONGITUDE).state == STATE_UNKNOWN
    assert hass.states.get(RETRIEVAL).state == START


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_fixed_location(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, met_server: MetServer
) -> None:
    """Test an entry with its own location is not affected by the home location."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Cabin",
        data={
            CONF_LOCATION: {CONF_LATITUDE: 61.5, CONF_LONGITUDE: 8.25},
            CONF_ELEVATION: 900,
        },
        version=2,
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.config.async_update(latitude=57.7089, longitude=11.9746)
    await hass.async_block_till_done()

    assert met_server.request_count == 1
    assert hass.states.get("sensor.cabin_forecast_latitude").state == "61.5"
    assert hass.states.get("sensor.cabin_forecast_longitude").state == "8.25"
