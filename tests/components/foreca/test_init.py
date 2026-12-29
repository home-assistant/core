"""Test the Foreca integration setup."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyforeca import (
    ForecaAuthError,
    ForecaConnectionError,
    ForecaProductUnavailableError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.foreca.const import (
    CONF_STATION,
    CONF_TRACK_HOME,
    DOMAIN,
    HOME_SETTLE_TIME,
    SUBENTRY_TYPE_LOCATION,
    UPDATE_INTERVAL,
)
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntryState,
    ConfigSubentry,
    ConfigSubentryData,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    EVENT_CORE_CONFIG_UPDATE,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from . import init_integration

FOLLOWS_HOME = {CONF_TRACK_HOME: True}


@pytest.mark.usefixtures("mock_foreca_client")
async def test_load_unload_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test loading and unloading the config entry."""
    await init_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_retries_on_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the entry is retried when the API is unreachable."""
    mock_foreca_client.current.side_effect = ForecaConnectionError
    await init_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize(
    ("method", "exception"),
    [
        ("current", ForecaAuthError),
        ("current", ForecaProductUnavailableError),
    ],
)
async def test_setup_fails_on_rejected_key(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    method: str,
    exception: type[Exception],
) -> None:
    """Test a key that is rejected or lacks the forecasts starts a reauth flow."""
    getattr(mock_foreca_client, method).side_effect = exception
    await init_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_documented_request_budget(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test one update costs the six requests the documentation promises.

    The docs page quotes this number against the Freemium daily limit, so a new
    call added to the coordinator has to be a deliberate change here too.
    """
    await init_integration(hass, mock_config_entry)

    awaited = {
        name: attr.await_count
        for name in dir(mock_foreca_client)
        if not name.startswith("_")
        and isinstance(attr := getattr(mock_foreca_client, name), AsyncMock)
        and attr.await_count
    }
    assert awaited == {
        "air_quality_hourly": 1,
        "current": 1,
        "forecast_daily": 1,
        "forecast_hourly": 1,
        "observation_latest": 2,
    }
    assert sum(awaited.values()) == 6


async def test_documented_forecast_length(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the forecasts cover the seven hourly and 14 daily days the docs promise."""
    await init_integration(hass, mock_config_entry)

    assert mock_foreca_client.forecast_hourly.await_args.kwargs["periods"] == 168
    assert mock_foreca_client.forecast_daily.await_args.kwargs["periods"] == 14


async def test_daily_forecast_asks_for_the_ensemble(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test the daily forecast request asks for the ensemble percentiles."""
    await init_integration(hass, mock_config_entry)

    assert mock_foreca_client.forecast_daily.await_args.kwargs["ensemble"] is True


@pytest.mark.usefixtures("mock_foreca_client")
async def test_added_location_gets_an_entity(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test a location added after setup gets its own weather entity."""
    await init_integration(hass, mock_config_entry)
    assert len(hass.states.async_all("weather")) == 1

    hass.config_entries.async_add_subentry(
        mock_config_entry,
        ConfigSubentry(
            data={CONF_LATITUDE: 48.86, CONF_LONGITUDE: 2.35},
            subentry_type=SUBENTRY_TYPE_LOCATION,
            title="Paris",
            unique_id="48.86-2.35",
        ),
    )
    await hass.async_block_till_done()
    assert len(hass.states.async_all("weather")) == 2


@pytest.mark.usefixtures("mock_foreca_client")
async def test_removed_location_loses_its_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test removing a location removes its device and weather entity."""
    await init_integration(hass, mock_config_entry)
    subentry_id = next(iter(mock_config_entry.subentries))
    identifier = (DOMAIN, subentry_id)
    entry_id = mock_config_entry.entry_id
    assert device_registry.async_get_device_by_identifier(identifier, entry_id)

    hass.config_entries.async_remove_subentry(mock_config_entry, subentry_id)
    await hass.async_block_till_done()

    assert device_registry.async_get_device_by_identifier(identifier, entry_id) is None
    assert hass.states.async_all("weather") == []


def _requested_locations(client: MagicMock) -> set[str]:
    """Return the locations of every weather request made since the last reset."""
    return {
        call.args[0]
        for request in (
            client.current,
            client.forecast_hourly,
            client.forecast_daily,
            client.observation_latest,
            client.air_quality_hourly,
        )
        for call in request.await_args_list
    }


def _reset_requests(client: MagicMock) -> None:
    """Forget the weather requests made so far."""
    for request in (
        client.current,
        client.forecast_hourly,
        client.forecast_daily,
        client.observation_latest,
        client.air_quality_hourly,
    ):
        request.reset_mock()


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Let time pass."""
    freezer.tick(seconds)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_location_follows_home(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a location following home asks for the weather where the home is.

    After the home has moved, the weather of the new place is fetched once the
    home has settled.
    """
    await init_integration(hass, mock_config_entry)
    home = f"{hass.config.longitude},{hass.config.latitude}"
    assert _requested_locations(mock_foreca_client) == {home}
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await hass.async_block_till_done()
    assert _requested_locations(mock_foreca_client) == set()

    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}
    assert mock_foreca_client.current.await_count == 1
    assert mock_foreca_client.observation_latest.await_count == 2
    assert hass.states.get("weather.helsinki").state == "partlycloudy"


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_moving_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a home that moves while the entry sets up is still followed."""
    current = mock_foreca_client.current.return_value

    async def move_home(location: str, **kwargs: Any) -> Any:
        await hass.config.async_update(latitude=61.5, longitude=23.76)
        return current

    mock_foreca_client.current.side_effect = move_home
    await init_integration(hass, mock_config_entry)
    mock_foreca_client.current.side_effect = None
    _reset_requests(mock_foreca_client)

    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_moving_away_and_back_during_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test no data stays at a place the home only passed through during setup."""
    home = {"latitude": hass.config.latitude, "longitude": hass.config.longitude}
    current = mock_foreca_client.current.return_value
    fetch_observation = mock_foreca_client.observation_latest.side_effect

    async def move_away(location: str, **kwargs: Any) -> Any:
        await hass.config.async_update(latitude=61.5, longitude=23.76)
        return current

    async def move_back(location: str, **kwargs: Any) -> Any:
        await hass.config.async_update(**home)
        return await fetch_observation(location, **kwargs)

    mock_foreca_client.current.side_effect = move_away
    mock_foreca_client.observation_latest.side_effect = move_back
    await init_integration(hass, mock_config_entry)
    mock_foreca_client.current.side_effect = None
    mock_foreca_client.observation_latest.side_effect = fetch_observation
    _reset_requests(mock_foreca_client)

    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {
        f"{home['longitude']},{home['latitude']}"
    }


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_moving_during_an_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test one update asks for the current weather and forecasts of one place."""
    home = f"{hass.config.longitude},{hass.config.latitude}"
    current = mock_foreca_client.current.return_value

    async def move_home(location: str, **kwargs: Any) -> Any:
        await hass.config.async_update(latitude=61.5, longitude=23.76)
        return current

    await init_integration(hass, mock_config_entry)
    mock_foreca_client.current.side_effect = move_home
    await _wait(hass, freezer, UPDATE_INTERVAL.total_seconds())

    assert mock_foreca_client.current.await_args.args[0] == home
    assert mock_foreca_client.forecast_hourly.await_args.args[0] == home
    assert mock_foreca_client.forecast_daily.await_args.args[0] == home


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_moving_home_skips_data_no_entity_uses(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a settled home costs no requests for data without entities."""
    with patch("homeassistant.components.foreca.PLATFORMS", [Platform.WEATHER]):
        await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())

    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}
    assert mock_foreca_client.observation_latest.await_count == 0
    assert mock_foreca_client.air_quality_hourly.await_count == 0


async def test_home_settling_before_the_entities_exist(
    hass: HomeAssistant,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a home that settles while another location sets up is fetched."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_API_KEY: "test-key"},
        subentries_data=[
            ConfigSubentryData(
                data=FOLLOWS_HOME,
                subentry_type=SUBENTRY_TYPE_LOCATION,
                title="Home",
                unique_id=None,
            ),
            ConfigSubentryData(
                data={CONF_LATITUDE: 48.86, CONF_LONGITUDE: 2.35},
                subentry_type=SUBENTRY_TYPE_LOCATION,
                title="Paris",
                unique_id="48.86-2.35",
            ),
        ],
    )
    current = mock_foreca_client.current.return_value

    async def slow_setup(location: str, **kwargs: Any) -> Any:
        if location == "2.35,48.86":
            freezer.tick(HOME_SETTLE_TIME)
            async_fire_time_changed(hass)
        else:
            await hass.config.async_update(latitude=61.5, longitude=23.76)
        return current

    mock_foreca_client.current.side_effect = slow_setup
    await init_integration(hass, entry)
    mock_foreca_client.current.side_effect = None
    _reset_requests(mock_foreca_client)

    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_moving_again_during_its_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a home that moves on during a refresh waits until it settles again."""
    await init_integration(hass, mock_config_entry)
    current = mock_foreca_client.current.return_value

    async def move_on(location: str, **kwargs: Any) -> Any:
        if location == "23.76,61.5":
            await hass.config.async_update(latitude=65.01, longitude=25.47)
        return current

    mock_foreca_client.current.side_effect = move_on
    _reset_requests(mock_foreca_client)
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}

    _reset_requests(mock_foreca_client)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"25.47,65.01"}
    assert mock_foreca_client.current.await_count == 1
    assert mock_foreca_client.observation_latest.await_count == 2


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_moving_home_waits_until_it_settles(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the positions a moving home passes through cost no requests."""
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)
    half = HOME_SETTLE_TIME.total_seconds() / 2

    for latitude in (61.0, 61.5, 62.0):
        await hass.config.async_update(latitude=latitude, longitude=23.76)
        await _wait(hass, freezer, half)
        assert _requested_locations(mock_foreca_client) == set()

    await _wait(hass, freezer, half)
    assert _requested_locations(mock_foreca_client) == {"23.76,62.0"}
    assert mock_foreca_client.current.await_count == 1


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_moving_home_reaches_the_regular_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the regular update uses the latest position of a home still moving."""
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    await _wait(hass, freezer, (UPDATE_INTERVAL - HOME_SETTLE_TIME / 2).total_seconds())
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds() / 2)

    assert _requested_locations(mock_foreca_client) == {"23.76,61.5"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_shifting_in_place_costs_no_requests(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the small shifts of a GPS position count only once they add up."""
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    # 0.002 degrees of latitude is about 220 meters
    for latitude in (61.502, 61.498, 61.504):
        await hass.config.async_update(latitude=latitude)
        await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
        assert _requested_locations(mock_foreca_client) == set()

    await hass.config.async_update(latitude=61.506)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.506"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_shifting_in_place_reaches_the_regular_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the regular update uses the latest position after a small shift."""
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(latitude=61.502)
    await _wait(hass, freezer, UPDATE_INTERVAL.total_seconds())

    assert _requested_locations(mock_foreca_client) == {"23.76,61.502"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_shifting_after_a_move_still_settles(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the GPS shifts of a parked home do not hold back its weather."""
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)
    quarter = HOME_SETTLE_TIME.total_seconds() / 4

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    for latitude in (61.5001, 61.4999, 61.5002):
        await _wait(hass, freezer, quarter)
        assert _requested_locations(mock_foreca_client) == set()
        await hass.config.async_update(latitude=latitude)

    await _wait(hass, freezer, quarter)
    assert _requested_locations(mock_foreca_client) == {"23.76,61.5002"}
    assert mock_foreca_client.current.await_count == 1


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_home_moving_in_small_steps_waits_until_it_settles(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test small steps that add up to a move cost no requests on the way."""
    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)
    third = HOME_SETTLE_TIME.total_seconds() / 3

    # 0.003 degrees of latitude is about 330 meters
    for step in range(1, 9):
        await hass.config.async_update(latitude=round(61.5 + step * 0.003, 3))
        await _wait(hass, freezer, third)
        assert _requested_locations(mock_foreca_client) == set()

    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    assert _requested_locations(mock_foreca_client) == {"23.76,61.524"}


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_other_core_settings_cost_no_requests(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a core setting other than the location leaves the weather alone."""
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(location_name="Mökki")
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())

    assert _requested_locations(mock_foreca_client) == set()


@pytest.mark.parametrize("expected_lingering_timers", [False])
@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
@pytest.mark.usefixtures("mock_foreca_client")
async def test_unloading_leaves_no_listener_or_timer(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test an entry unloaded before its home settles leaves nothing behind."""
    listeners = hass.bus.async_listeners().get(EVENT_CORE_CONFIG_UPDATE, 0)
    await init_integration(hass, mock_config_entry)
    assert hass.bus.async_listeners()[EVENT_CORE_CONFIG_UPDATE] == listeners + 1

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert hass.bus.async_listeners().get(EVENT_CORE_CONFIG_UPDATE, 0) == listeners


@pytest.mark.parametrize("location_data", [FOLLOWS_HOME])
async def test_unloading_stops_following_home(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unloaded entry makes no request for a home that moved."""
    await init_integration(hass, mock_config_entry)
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())
    await hass.config.async_update(latitude=62.0, longitude=23.76)
    await _wait(hass, freezer, HOME_SETTLE_TIME.total_seconds())

    assert _requested_locations(mock_foreca_client) == set()


async def test_fixed_location_stays_when_home_moves(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a location that does not follow home keeps its own coordinates."""
    await init_integration(hass, mock_config_entry)
    assert _requested_locations(mock_foreca_client) == {"24.94,60.17"}
    _reset_requests(mock_foreca_client)

    await hass.config.async_update(latitude=61.5, longitude=23.76)
    await _wait(hass, freezer, UPDATE_INTERVAL.total_seconds())

    assert _requested_locations(mock_foreca_client) == {"24.94,60.17"}


@pytest.mark.parametrize(
    "location_data",
    [{CONF_LATITUDE: 60.17, CONF_LONGITUDE: 24.94, CONF_STATION: "Helsinki Kumpula"}],
)
async def test_documented_request_budget_with_a_chosen_station(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_foreca_client: MagicMock,
) -> None:
    """Test choosing a station keeps an update at the documented six requests."""
    await init_integration(hass, mock_config_entry)

    awaited = {
        name: attr.await_count
        for name in dir(mock_foreca_client)
        if not name.startswith("_")
        and isinstance(attr := getattr(mock_foreca_client, name), AsyncMock)
        and attr.await_count
    }
    assert awaited == {
        "air_quality_hourly": 1,
        "current": 1,
        "forecast_daily": 1,
        "forecast_hourly": 1,
        "observations_latest": 2,
    }
