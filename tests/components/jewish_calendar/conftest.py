"""Common fixtures for the jewish_calendar tests."""

from collections.abc import AsyncGenerator, Generator, Iterable
import datetime as dt
from typing import Any, NamedTuple
from unittest.mock import AsyncMock, patch

from freezegun import freeze_time
from freezegun.api import FrozenDateTimeFactory
from hdate.translator import get_language, set_language
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.calendar import (
    DOMAIN as CALENDAR_DOMAIN,
    CalendarService,
    CalendarServiceArgument,
)
from homeassistant.components.jewish_calendar.const import (
    CONF_CANDLE_LIGHT_MINUTES,
    CONF_DAILY_EVENTS,
    CONF_DIASPORA,
    CONF_HAVDALAH_OFFSET_MINUTES,
    CONF_LEARNING_SCHEDULE,
    CONF_YEARLY_EVENTS,
    DEFAULT_NAME,
    DOMAIN,
)
from homeassistant.const import CONF_LANGUAGE, CONF_TIME_ZONE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from . import GetCalendarEvents, TimeValue


class _LocationData(NamedTuple):
    timezone: str
    diaspora: bool
    lat: float
    lng: float
    candle_lighting: int


LOCATIONS = {
    "Jerusalem": _LocationData("Asia/Jerusalem", False, 31.7683, 35.2137, 40),
    "New York": _LocationData("America/New_York", True, 40.7128, -74.006, 18),
}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.jewish_calendar.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def location_data(request: pytest.FixtureRequest) -> _LocationData | None:
    """Return data based on location name."""
    if not hasattr(request, "param") or request.param is None:
        return None

    return LOCATIONS[request.param]


@pytest.fixture
def tz_info(hass: HomeAssistant, location_data: _LocationData | None) -> dt.tzinfo:
    """Return time zone info."""
    if location_data is None:
        return dt_util.get_time_zone(hass.config.time_zone)
    return dt_util.get_time_zone(location_data.timezone)


@pytest.fixture(name="test_time")
def _test_time(
    request: pytest.FixtureRequest, tz_info: dt.tzinfo
) -> dt.datetime | None:
    """Return localized test time based."""
    if not hasattr(request, "param"):
        return None

    return request.param.replace(tzinfo=tz_info)


@pytest.fixture
def results(
    request: pytest.FixtureRequest, tz_info: dt.tzinfo, language: str
) -> Generator[Iterable | None]:
    """Return localized results."""
    if not hasattr(request, "param"):
        yield None
        return

    previous_language = get_language()

    # If results are generated, by using the HDate library, we need to set the language
    set_language(language)

    if isinstance(request.param, dict):
        result = {
            key: value.replace(tzinfo=tz_info)
            if isinstance(value, dt.datetime)
            else value
            for key, value in request.param.items()
        }
        if "attr" in result and isinstance(result["attr"], dict):
            result["attr"] = {
                key: value() if callable(value) else value
                for key, value in result["attr"].items()
            }
        yield result
    else:
        yield request.param

    set_language(previous_language)


@pytest.fixture
def havdalah_offset() -> int | None:
    """Return None if default havdalah offset is not specified."""
    return None


@pytest.fixture
def language() -> str:
    """Return default language value, unless language is parametrized."""
    return "en"


@pytest.fixture
def calendar_events() -> dict[str, list[str]] | None:
    """Return default calendar events, unless calendar events are parametrized."""
    return None


@pytest.fixture
def config_entry_version() -> int:
    """Return the current config entry version, unless it is parametrized."""
    return 4


@pytest.fixture(autouse=True)
async def setup_hass(hass: HomeAssistant, location_data: _LocationData | None) -> None:
    """Set up Home Assistant for testing the jewish_calendar integration."""

    if location_data:
        await hass.config.async_set_time_zone(location_data.timezone)
        hass.config.latitude = location_data.lat
        hass.config.longitude = location_data.lng


@pytest.fixture
def config_entry(
    location_data: _LocationData | None,
    language: str,
    havdalah_offset: int | None,
    calendar_events: dict[str, list[str]] | None,
    config_entry_version: int,
) -> MockConfigEntry:
    """Set up the jewish_calendar integration for testing."""
    param_data = {}
    param_options = {}

    if location_data:
        param_data = {
            CONF_DIASPORA: location_data.diaspora,
            CONF_TIME_ZONE: location_data.timezone,
        }
        param_options[CONF_CANDLE_LIGHT_MINUTES] = location_data.candle_lighting

    if havdalah_offset:
        param_options[CONF_HAVDALAH_OFFSET_MINUTES] = havdalah_offset

    if calendar_events is not None:
        # Merge calendar events config for all three calendars
        if CONF_DAILY_EVENTS in calendar_events:
            param_options[CONF_DAILY_EVENTS] = calendar_events[CONF_DAILY_EVENTS]
        if CONF_LEARNING_SCHEDULE in calendar_events:
            param_options[CONF_LEARNING_SCHEDULE] = calendar_events[
                CONF_LEARNING_SCHEDULE
            ]
        if CONF_YEARLY_EVENTS in calendar_events:
            param_options[CONF_YEARLY_EVENTS] = calendar_events[CONF_YEARLY_EVENTS]

    return MockConfigEntry(
        title=DEFAULT_NAME,
        domain=DOMAIN,
        entry_id="01JJJJJJJJJJJJJJJJJJJJJJJJ",
        data={CONF_LANGUAGE: language, **param_data},
        options=param_options,
        version=config_entry_version,
    )


@pytest.fixture
async def setup_at_time(
    test_time: dt.datetime, hass: HomeAssistant, config_entry: MockConfigEntry
) -> AsyncGenerator[None]:
    """Set up the jewish_calendar integration at a specific time."""
    with freeze_time(test_time):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        yield


@pytest.fixture
async def setup(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the jewish_calendar integration."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def get_calendar_events() -> GetCalendarEvents:
    """Fixture that returns a function to get calendar events for a date range."""

    async def _get_events(
        hass: HomeAssistant,
        entity_id: str,
        start_date: dt.datetime,
        end_date: dt.datetime | None = None,
    ) -> list[dict[str, str]]:
        """Get calendar events for a date range."""
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=dt_util.UTC)
        if end_date is None:
            end_date = dt.datetime.combine(
                start_date, dt.time.max, tzinfo=start_date.tzinfo
            )
        if end_date.tzinfo is None:
            end_date = end_date.replace(tzinfo=dt_util.UTC)
        response = await hass.services.async_call(
            CALENDAR_DOMAIN,
            CalendarService.GET_EVENTS,
            {
                TargetKey.ENTITY_ID: entity_id,
                CalendarServiceArgument.START_DATE_TIME: start_date.isoformat(),
                CalendarServiceArgument.END_DATE_TIME: end_date.isoformat(),
            },
            blocking=True,
            return_response=True,
        )

        return response[entity_id]["events"]  # type: ignore[return-value]

    return _get_events


@pytest.fixture
async def test_sequence(
    request: pytest.FixtureRequest,
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    tz_info: dt.tzinfo,
) -> None:
    """Set up time sequence testing fixture.

    This fixture:
    1. Sets up the integration at the first time point
    2. Yields the expected state value for each time point
    3. Then moves through each time point, yielding the expected state

    The test should compare the yielded expected state with the actual entity state.
    """
    # We expect a sequence of TimeStatePoint objects
    if not hasattr(request, "param") or not request.param:
        raise ValueError("time_sequence fixture requires parameters")

    sequence: list[TimeValue] = request.param.cases

    async def _time_sequence() -> AsyncGenerator[Any]:
        # Setup at the initial time
        with freeze_time(sequence[0].time.replace(tzinfo=tz_info)):
            config_entry.add_to_hass(hass)
            await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()

            # Yield the expected state
            yield sequence[0].expected

        # Move through subsequent time points
        for data_point in sequence[1:]:
            freezer.move_to(data_point.time.replace(tzinfo=tz_info))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()

            # Yield the expected state
            yield data_point.expected

    return _time_sequence
