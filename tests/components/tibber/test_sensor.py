"""Tests for the Tibber Data API sensors and coordinator."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from tibber import (
    InsufficientScopeError,
    InvalidLoginError,
    LiveMeasurement,
    LiveStreamState,
    RealTimeConsumptionDisabledError,
)
from tibber.data_api import PriceDetails, PriceInterval

from homeassistant.components.recorder import Recorder
from homeassistant.components.tibber.const import DATA_API_PRICES_SCOPE, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    EVENT_HOMEASSISTANT_STOP,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfLength,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.util import dt as dt_util

from .conftest import create_tibber_device, create_tibber_home

RT_POWER_ENTITY_ID = "sensor.tibber_pulse_home_power"
RT_VOLTAGE_ENTITY_ID = "sensor.tibber_pulse_home_voltage_phase1"


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    "active", [pytest.param(True, id="active"), pytest.param(False, id="inactive")]
)
async def test_realtime_error_recovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    tibber_mock: MagicMock,
    active: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Realtime errors make sensors unavailable until a new measurement arrives."""
    realtime_home.has_active_subscription = active
    tibber_mock.get_homes.side_effect = lambda only_active=True: (
        [] if only_active and not active else [realtime_home]
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_update = realtime_home.subscribe_live_measurements.call_args.args[0]
    on_error = realtime_home.subscribe_live_measurements.call_args.kwargs["on_error"]
    on_error(TimeoutError("Realtime connection not established"))
    await hass.async_block_till_done()
    assert hass.states.get(RT_POWER_ENTITY_ID) is None

    on_update(LiveMeasurement(device_id="pulse", power=100))
    await hass.async_block_till_done()
    state = hass.states.get(RT_POWER_ENTITY_ID)
    assert state is not None
    assert state.state == "100"

    on_error(TimeoutError("Realtime connection lost"))
    await hass.async_block_till_done()
    state = hass.states.get(RT_POWER_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    on_update(LiveMeasurement(device_id="pulse", power=200))
    await hass.async_block_till_done()
    state = hass.states.get(RT_POWER_ENTITY_ID)
    assert state is not None
    assert state.state == "200"

    caplog.clear()
    on_error(TimeoutError("Realtime measurement failed"))
    await hass.async_block_till_done()
    state = hass.states.get(RT_POWER_ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "Realtime measurement failed" in caplog.text

    on_update(LiveMeasurement(device_id="pulse", voltage_l1=230))
    await hass.async_block_till_done()
    state = hass.states.get(RT_POWER_ENTITY_ID)
    assert state is not None
    assert state.state == "200"


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_follows_the_meter_the_library_streams(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """One meter is streamed per home, and a meter that replaces it updates the same sensors."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    subscribe = realtime_home.subscribe_live_measurements.call_args
    assert subscribe.kwargs["max_devices"] == 1

    subscribe.args[0](LiveMeasurement(device_id="pulse", power=100, voltage_l1=230))
    await hass.async_block_till_done()
    subscribe.args[0](LiveMeasurement(device_id="pulse", power=200))
    await hass.async_block_till_done()

    assert (state := hass.states.get(RT_VOLTAGE_ENTITY_ID)) is not None
    assert state.state == "230"

    subscribe.args[0](LiveMeasurement(device_id="replacement", power=750))
    await hass.async_block_till_done()

    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == "750"
    # The replacement has not reported a voltage, and the old meter's is not kept.
    assert (state := hass.states.get(RT_VOLTAGE_ENTITY_ID)) is not None
    assert state.state == STATE_UNKNOWN


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    ("entity_id", "field", "first_reset", "next_day_reset"),
    [
        pytest.param(
            "sensor.tibber_pulse_home_accumulated_consumption",
            "accumulated_consumption",
            "2026-04-26T00:00:00+00:00",
            "2026-04-27T00:00:00+00:00",
            id="energy",
        ),
        pytest.param(
            "sensor.tibber_pulse_home_accumulated_cost",
            "accumulated_cost",
            None,
            "2026-04-26T12:03:00+00:00",
            id="cost",
        ),
    ],
)
@pytest.mark.parametrize(
    "next_day",
    [
        pytest.param(timedelta(hours=12, minutes=1), id="after_midnight"),
        pytest.param(timedelta(hours=21), id="next_morning"),
    ],
)
async def test_realtime_meter_replacement_starts_a_new_total(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    entity_id: str,
    field: str,
    first_reset: str | None,
    next_day_reset: str,
    next_day: timedelta,
) -> None:
    """The total of a replacement meter is not a decrease of the old meter's total."""
    await hass.config.async_set_time_zone("UTC")
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_update = realtime_home.subscribe_live_measurements.call_args.args[0]
    noon = datetime.fromisoformat("2026-04-26T12:00:00+00:00")

    # The first measurement creates the sensor, the second one sets its reset.
    for total in (9, 10):
        on_update(LiveMeasurement(device_id="pulse", timestamp=noon, **{field: total}))
        await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "10"
    assert state.attributes.get("last_reset") == first_reset

    # The replacement first reports without the total, then without a timestamp.
    on_update(
        LiveMeasurement(
            device_id="replacement", timestamp=noon + timedelta(minutes=1), power=100
        )
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNKNOWN

    on_update(LiveMeasurement(device_id="replacement", **{field: 1}))
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNKNOWN

    on_update(
        LiveMeasurement(
            device_id="replacement",
            timestamp=noon + timedelta(minutes=3),
            **{field: 1},
        )
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "1"
    assert state.attributes["last_reset"] == "2026-04-26T12:03:00+00:00"

    on_update(
        LiveMeasurement(
            device_id="replacement",
            timestamp=noon + timedelta(minutes=4),
            **{field: 1.5},
        )
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "1.5"
    assert state.attributes["last_reset"] == "2026-04-26T12:03:00+00:00"

    on_update(
        LiveMeasurement(
            device_id="replacement",
            timestamp=noon + next_day,
            **{field: 0.1},
        )
    )
    await hass.async_block_till_done()
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == "0.1"
    assert state.attributes["last_reset"] == next_day_reset


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_error_after_unload_is_ignored(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """A stream error that arrives after unload does not start reauthentication."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_error = realtime_home.subscribe_live_measurements.call_args.kwargs["on_error"]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    on_error(InsufficientScopeError(403, "Forbidden"))
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    ("error", "times", "expected_flow_sources"),
    [
        pytest.param(
            InsufficientScopeError(403, "Forbidden"),
            1,
            [SOURCE_REAUTH],
            id="missing_scope",
        ),
        pytest.param(
            InvalidLoginError(401, "Invalid token"),
            2,
            [SOURCE_REAUTH],
            id="repeated_invalid_login",
        ),
        pytest.param(
            InvalidLoginError(401, "Invalid token"), 1, [], id="first_invalid_login"
        ),
        pytest.param(TimeoutError(), 2, [], id="timeout"),
    ],
)
async def test_realtime_auth_error_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    error: Exception,
    times: int,
    expected_flow_sources: list[str],
) -> None:
    """A live stream that the token can't open asks the user to reauthenticate."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_error = realtime_home.subscribe_live_measurements.call_args.kwargs["on_error"]

    for _ in range(times):
        on_error(error)
    await hass.async_block_till_done()

    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == expected_flow_sources


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_invalid_login_after_measurement_is_a_first_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """A measurement between two rejected tokens shows that the first one was refreshed."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    subscribe = realtime_home.subscribe_live_measurements.call_args
    on_error = subscribe.kwargs["on_error"]

    on_error(InvalidLoginError(401, "Invalid token"))
    subscribe.args[0](LiveMeasurement(device_id="pulse", power=100))
    on_error(InvalidLoginError(401, "Invalid token"))
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_invalid_login_after_other_error_is_a_first_one(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """An ignored error between two rejected tokens ends the streak."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_error = realtime_home.subscribe_live_measurements.call_args.kwargs["on_error"]

    on_error(InvalidLoginError(401, "Invalid token"))
    on_error(RealTimeConsumptionDisabledError("No live devices"))
    on_error(InvalidLoginError(401, "Invalid token"))
    await hass.async_block_till_done()

    assert hass.config_entries.flow.async_progress() == []


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_missing_measurement_recovery(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """An existing sensor recovers when valid measurements resume."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_update = realtime_home.subscribe_live_measurements.call_args.args[0]

    on_update(LiveMeasurement(device_id="pulse", power=100))
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == "100"

    on_update(LiveMeasurement(device_id="pulse"))
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == STATE_UNAVAILABLE

    on_update(LiveMeasurement(device_id="pulse", power=200))
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == "200"


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_stream_closed_without_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """A stream that closes without an error does not leave a stale reading."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    subscribe = realtime_home.subscribe_live_measurements.call_args
    on_update = subscribe.args[0]
    on_update(LiveMeasurement(device_id="pulse", power=100))
    await hass.async_block_till_done()

    realtime_home.rt_subscription_running = False
    subscribe.kwargs["on_state_change"](LiveStreamState.CONNECTING)
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == STATE_UNAVAILABLE

    realtime_home.rt_subscription_running = True
    on_update(LiveMeasurement(device_id="pulse", power=200))
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert state.state == "200"


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_no_live_devices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A home can receive its first live measurement after initial discovery."""
    realtime_home.live_event_devices = []
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    subscribe = realtime_home.subscribe_live_measurements.call_args
    subscribe.kwargs["on_error"](RealTimeConsumptionDisabledError("No live devices"))
    await hass.async_block_till_done()
    assert "No live devices" not in caplog.text
    assert hass.states.get(RT_POWER_ENTITY_ID) is None

    subscribe.args[0](LiveMeasurement(device_id="pulse", power=0.0))
    await hass.async_block_till_done()
    assert (state := hass.states.get(RT_POWER_ENTITY_ID)) is not None
    assert float(state.state) == 0.0


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_meter_scope_missing(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
) -> None:
    """Price setup succeeds with a known prices-only token."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "scope": DATA_API_PRICES_SCOPE},
        },
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    realtime_home.subscribe_live_measurements.assert_not_awaited()


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_listener_cleanup_on_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Unload removes the stop listener and prevents late sensor creation."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_update = realtime_home.subscribe_live_measurements.call_args.args[0]
    stop_listeners = hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STOP]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    # The entry registers stop listeners for the connection and realtime coordinator.
    assert hass.bus.async_listeners()[EVENT_HOMEASSISTANT_STOP] == stop_listeners - 2

    on_update(LiveMeasurement(device_id="pulse", power=100))
    await hass.async_block_till_done()
    assert entity_registry.async_get(RT_POWER_ENTITY_ID) is None


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_realtime_listener_cleanup_on_stop_then_unload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Shutdown prevents late sensor creation and permits subsequent unload."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    on_update = realtime_home.subscribe_live_measurements.call_args.args[0]

    hass.bus.async_fire_internal(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    on_update(LiveMeasurement(device_id="pulse", power=100))
    await hass.async_block_till_done()
    assert entity_registry.async_get(RT_POWER_ENTITY_ID) is None

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_price_sensor_state_unit_and_attributes(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    setup_credentials: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test price sensor state and attributes."""
    home = create_tibber_home(current_price=1.25)
    tibber_mock.get_homes.return_value = [home]

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, home.home_id)
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 1.25
    assert state.attributes["unit_of_measurement"] == "NOK/kWh"
    assert state.attributes["app_nickname"] == "Home"
    assert state.attributes["grid_company"] == "GridCo"
    assert state.attributes["estimated_annual_consumption"] == 12000
    assert state.attributes["intraday_price_ranking"] == 0.4
    assert state.attributes["max_price"] == 1.8
    assert state.attributes["avg_price"] == 1.2
    assert state.attributes["min_price"] == 0.8
    assert state.attributes["off_peak_1"] == 0.9
    assert state.attributes["peak"] == 1.7
    assert state.attributes["off_peak_2"] == 1.0

    await async_update_entity(hass, entity_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 1.25
    assert state.attributes["unit_of_measurement"] == "NOK/kWh"
    assert state.attributes["app_nickname"] == "Home"
    assert state.attributes["grid_company"] == "GridCo"
    assert state.attributes["estimated_annual_consumption"] == 12000
    assert state.attributes["intraday_price_ranking"] == 0.4
    assert state.attributes["max_price"] == 1.8
    assert state.attributes["avg_price"] == 1.2
    assert state.attributes["min_price"] == 0.8
    assert state.attributes["off_peak_1"] == 0.9
    assert state.attributes["peak"] == 1.7
    assert state.attributes["off_peak_2"] == 1.0


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_price_sensor_without_prices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """The price sensor is unavailable until a day without prices gets prices."""
    home = create_tibber_home(current_price=None)
    attributes = home.current_attributes.return_value
    home.current_attributes.return_value = {}
    tibber_mock.get_homes.return_value = [home]

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, home.home_id)
    assert entity_id is not None
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNAVAILABLE

    home.current_price_data.return_value = (1.25, dt_util.utcnow(), 0.4)
    home.current_attributes.return_value = attributes
    await async_update_entity(hass, entity_id)
    await hass.async_block_till_done()

    assert (state := hass.states.get(entity_id)) is not None
    assert float(state.state) == 1.25
    assert state.attributes["max_price"] == 1.8
    assert state.attributes["off_peak_2"] == 1.0


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    ("unique_id", "first_state", "second_state"),
    [
        pytest.param("home-id_subsidized_price", "0.5", "0.6", id="subsidized"),
        pytest.param("home-id_production_price", "0.75", "0.85", id="production"),
    ],
)
async def test_price_sensors_follow_the_current_interval(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    unique_id: str,
    first_state: str,
    second_state: str,
) -> None:
    """The sensors follow the current interval and are unavailable without one."""
    now = dt_util.utcnow()
    first = PriceInterval(
        start=now,
        consumption=PriceDetails(price=1.25, subsidized_price=0.5),
        production=PriceDetails(price=0.75),
    )
    second = PriceInterval(
        start=now + timedelta(minutes=15),
        consumption=PriceDetails(price=1.35, subsidized_price=0.6),
        production=PriceDetails(price=0.85),
    )
    home = create_tibber_home(prices=[first, second], current_price_interval=first)
    tibber_mock.get_homes.return_value = [home]

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id is not None
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == first_state

    home.current_price_interval = second
    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == second_state

    home.current_price_interval = None
    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == STATE_UNAVAILABLE

    home.current_price_interval = first
    freezer.tick(timedelta(minutes=15))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (state := hass.states.get(entity_id)) is not None
    assert state.state == first_state


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_subsidized_and_production_price_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the price after subsidy and the production price of the current interval."""
    interval = PriceInterval(
        start=dt_util.utcnow(),
        consumption=PriceDetails(price=1.25, subsidized_price=0.5),
        production=PriceDetails(price=0.751234),
    )
    home = create_tibber_home(prices=[interval], current_price_interval=interval)
    tibber_mock.get_homes.return_value = [home]

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for unique_id, expected in (
        ("home-id_subsidized_price", "0.5"),
        ("home-id_production_price", "0.7512"),
    ):
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected
        assert state.attributes["unit_of_measurement"] == "NOK/kWh"


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_production_price_without_consumption_prices(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Production prices remain available when consumption prices are missing."""
    interval = PriceInterval(
        start=dt_util.utcnow(), production=PriceDetails(price=0.75)
    )
    home = create_tibber_home(prices=[interval], current_price_interval=interval)
    home.current_price_data.return_value = (None, None, None)
    home.current_attributes.return_value = {}
    tibber_mock.get_homes.return_value = [home]

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    for unique_id, expected in (
        ("home-id", STATE_UNAVAILABLE),
        ("home-id_production_price", "0.75"),
    ):
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None
        assert state.state == expected


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_subsidized_price_without_subsidy_is_the_price(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_mock: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the price after subsidy is the price when no subsidy applies.

    A home without production prices gets no production price sensor.
    """
    now = dt_util.utcnow()
    subsidized = PriceInterval(
        start=now - timedelta(hours=1),
        consumption=PriceDetails(price=2.0, subsidized_price=1.0),
    )
    current = PriceInterval(start=now, consumption=PriceDetails(price=1.25))
    home = create_tibber_home(
        prices=[subsidized, current], current_price_interval=current
    )
    tibber_mock.get_homes.return_value = [home]

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "home-id_subsidized_price"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "1.25"
    assert (
        entity_registry.async_get_entity_id(
            "sensor", DOMAIN, "home-id_production_price"
        )
        is None
    )


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
async def test_data_api_sensors_migrate_to_device_id(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    data_api_client_mock: AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    tibber_mock: MagicMock,
) -> None:
    """Test Data API sensors migrate to Tibber device IDs."""
    home = create_tibber_home()
    tibber_mock.get_homes.return_value = [home]
    home_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, home.home_id)},
    )
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "external-id")},
        name="Test Device",
    )
    orphaned_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "orphaned-external-id")},
    )
    stale_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "stale-device")},
    )
    legacy_entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "external-id_storage.stateOfCharge",
        suggested_object_id="legacy_state_of_charge",
        config_entry=config_entry,
        device_id=legacy_device.id,
    )
    orphaned_tibber_device = create_tibber_device(
        device_id="orphaned-device-id",
        external_id="orphaned-external-id",
    )
    data_api_client_mock.get_all_devices = AsyncMock(
        return_value={
            "device-id": create_tibber_device(state_of_charge=72.0),
            "orphaned-device-id": orphaned_tibber_device,
        }
    )
    data_api_client_mock.update_devices = AsyncMock(
        return_value={
            "device-id": create_tibber_device(state_of_charge=83.0),
            "orphaned-device-id": orphaned_tibber_device,
        }
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    data_api_client_mock.get_all_devices.assert_awaited_once()
    data_api_client_mock.update_devices.assert_awaited_once()

    unique_id = "device-id_storage.stateOfCharge"
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id == legacy_entity.entity_id

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "device-id"), config_entry.entry_id
    )
    assert device is not None
    assert device.id == legacy_device.id
    migrated_orphaned_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "orphaned-device-id"), config_entry.entry_id
    )
    assert migrated_orphaned_device is not None
    assert migrated_orphaned_device.id == orphaned_device.id
    assert device_registry.async_get(home_device.id) is not None
    assert device_registry.async_get(stale_device.id) is None

    state = hass.states.get(entity_id)
    assert state is not None
    assert float(state.state) == 83.0


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    "unsupported_device_name", ["Unsupported device", "Charger left"]
)
async def test_data_api_sensors_with_empty_external_ids(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    data_api_client_mock: AsyncMock,
    area_registry: ar.AreaRegistry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    unsupported_device_name: str,
) -> None:
    """Test Data API sensors migrate empty external ID registry entries."""
    area = area_registry.async_get_or_create("Outside")
    legacy_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "")},
        name="Charger left",
    )
    legacy_device = device_registry.async_update_device(
        legacy_device.id, area_id=area.id
    )
    assert legacy_device is not None

    legacy_entities = {
        sensor_id: entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"_{sensor_id}",
            suggested_object_id=f"legacy_{sensor_id}",
            config_entry=config_entry,
            device_id=legacy_device.id,
        )
        for sensor_id in (
            "charging.current.max",
            "charging.current.offlineFallback",
        )
    }
    devices = {
        "a-unsupported-device": create_tibber_device(
            device_id="a-unsupported-device",
            external_id="",
            name=unsupported_device_name,
            sensor_values={"unknown.sensor.id": None},
        ),
        **{
            device_id: create_tibber_device(
                device_id=device_id,
                external_id="",
                name=name,
                sensor_values={
                    "charging.current.max": 32.0,
                    "charging.current.offlineFallback": 16.0,
                },
            )
            for device_id, name in (
                ("charger-right", "Charger right"),
                ("charger-left", "Charger left"),
            )
        },
    }
    data_api_client_mock.get_all_devices = AsyncMock(return_value=devices)
    data_api_client_mock.update_devices = AsyncMock(return_value=devices)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    left_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "charger-left_charging.current.max"
    )
    right_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "charger-right_charging.current.max"
    )
    assert left_entity_id is not None
    assert right_entity_id is not None
    assert left_entity_id == legacy_entities["charging.current.max"].entity_id

    fallback_entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "charger-left_charging.current.offlineFallback"
    )
    assert (
        fallback_entity_id
        == legacy_entities["charging.current.offlineFallback"].entity_id
    )

    left_entity = entity_registry.async_get(left_entity_id)
    right_entity = entity_registry.async_get(right_entity_id)
    assert left_entity is not None
    assert right_entity is not None
    assert left_entity.device_id != right_entity.device_id

    left_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "charger-left"), config_entry.entry_id
    )
    assert left_device is not None
    assert left_device.id == legacy_device.id
    assert left_device.area_id == area.id


@pytest.mark.parametrize(
    ("sensor_id", "expected_value", "description"),
    [
        ("storage.ratedCapacity", 10000.0, "Storage rated capacity"),
        ("storage.ratedPower", 5000.0, "Storage rated power"),
        ("storage.availableEnergy", 7500.0, "Storage available energy"),
        ("powerFlow.battery.power", 2500.0, "Battery power flow"),
        ("powerFlow.grid.power", 1500.0, "Grid power flow"),
        ("powerFlow.load.power", 4000.0, "Load power flow"),
        ("powerFlow.toGrid", 25.5, "Power flow to grid percentage"),
        ("powerFlow.toLoad", 60.0, "Power flow to load percentage"),
        ("powerFlow.fromGrid", 15.0, "Power flow from grid percentage"),
        ("powerFlow.fromLoad", 10.0, "Power flow from load percentage"),
        ("energyFlow.hour.battery.charged", 2000.0, "Hourly battery charged"),
        ("energyFlow.hour.battery.discharged", 1500.0, "Hourly battery discharged"),
        ("energyFlow.hour.grid.imported", 1000.0, "Hourly grid imported"),
        ("energyFlow.hour.grid.exported", 800.0, "Hourly grid exported"),
        ("energyFlow.hour.load.consumed", 3000.0, "Hourly load consumed"),
        ("energyFlow.hour.load.generated", 200.0, "Hourly load generated"),
        ("energyFlow.month.battery.charged", 50000.0, "Monthly battery charged"),
        ("energyFlow.month.battery.discharged", 40000.0, "Monthly battery discharged"),
        ("energyFlow.month.grid.imported", 25000.0, "Monthly grid imported"),
        ("energyFlow.month.grid.exported", 20000.0, "Monthly grid exported"),
        ("energyFlow.month.load.consumed", 60000.0, "Monthly load consumed"),
        ("energyFlow.month.load.generated", 5000.0, "Monthly load generated"),
        ("charging.current.max", 32.0, "Max charging current"),
        ("charging.current.offlineFallback", 16.0, "Offline fallback charging current"),
        ("temp.setpoint", 22.5, "Temperature setpoint"),
        ("temp.current", 21.0, "Current temperature"),
        ("temp.comfort", 20.5, "Comfort temperature"),
        ("grid.phaseCount", 3.0, "Grid phase count"),
    ],
)
async def test_new_data_api_sensor_values(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    data_api_client_mock: AsyncMock,
    setup_credentials: None,
    entity_registry: er.EntityRegistry,
    sensor_id: str,
    expected_value: float,
    description: str,
) -> None:
    """Test individual new Data API sensor values."""
    device = create_tibber_device(sensor_values={sensor_id: expected_value})
    data_api_client_mock.get_all_devices = AsyncMock(return_value={"device-id": device})
    data_api_client_mock.update_devices = AsyncMock(return_value={"device-id": device})

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    unique_id = f"device-id_{sensor_id}"
    entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id is not None, f"Entity not found for {description}"

    state = hass.states.get(entity_id)
    assert state is not None, f"State not found for {description}"
    assert float(state.state) == expected_value, (
        f"Expected {expected_value} for {description}, got {state.state}"
    )


async def test_range_remaining_sensor_unit_conversion(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    data_api_client_mock: AsyncMock,
    setup_credentials: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the remaining range is stored in meters, as the API reports it, but shown in km."""
    device = create_tibber_device(sensor_values={"range.remaining": 205000.0})
    data_api_client_mock.get_all_devices = AsyncMock(return_value={"device-id": device})
    data_api_client_mock.update_devices = AsyncMock(return_value={"device-id": device})

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        "sensor", DOMAIN, "device-id_range.remaining"
    )
    assert entity_id is not None

    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["unit_of_measurement"] == UnitOfLength.KILOMETERS
    assert float(state.state) == 205.0


async def test_new_data_api_sensors_with_disabled_by_default(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    data_api_client_mock: AsyncMock,
    setup_credentials: None,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that sensors with entity_registry_enabled_default=False are disabled."""
    sensor_values = {
        "cellular.rssi": -75.0,
        "energyFlow.hour.battery.source.grid": 500.0,
        "energyFlow.hour.battery.source.load": 300.0,
        "energyFlow.hour.load.source.battery": 700.0,
        "energyFlow.hour.load.source.grid": 500.0,
        "energyFlow.month.battery.source.grid": 10000.0,
        "energyFlow.month.battery.source.battery": 5000.0,
        "energyFlow.month.battery.source.load": 8000.0,
        "energyFlow.month.grid.source.battery": 3000.0,
        "energyFlow.month.grid.source.grid": 1000.0,
        "energyFlow.month.grid.source.load": 2000.0,
        "energyFlow.month.load.source.battery": 15000.0,
        "energyFlow.month.load.source.grid": 10000.0,
    }

    device = create_tibber_device(sensor_values=sensor_values)
    data_api_client_mock.get_all_devices = AsyncMock(return_value={"device-id": device})
    data_api_client_mock.update_devices = AsyncMock(return_value={"device-id": device})

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    disabled_sensors = [
        "cellular.rssi",
        "energyFlow.hour.battery.source.grid",
        "energyFlow.hour.battery.source.load",
        "energyFlow.hour.load.source.battery",
        "energyFlow.hour.load.source.grid",
        "energyFlow.month.battery.source.grid",
        "energyFlow.month.battery.source.battery",
        "energyFlow.month.battery.source.load",
        "energyFlow.month.grid.source.battery",
        "energyFlow.month.grid.source.grid",
        "energyFlow.month.grid.source.load",
        "energyFlow.month.load.source.battery",
        "energyFlow.month.load.source.grid",
    ]

    for sensor_id in disabled_sensors:
        unique_id = f"device-id_{sensor_id}"
        entity_id = entity_registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert entity_id is not None, f"Entity not found for sensor {sensor_id}"

        entity_entry = entity_registry.async_get(entity_id)
        assert entity_entry is not None
        assert entity_entry.disabled, (
            f"Sensor {sensor_id} should be disabled by default"
        )
