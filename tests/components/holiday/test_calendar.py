"""Tests for calendar platform of Holiday integration."""

from datetime import datetime, timedelta
import logging

from freezegun.api import FrozenDateTimeFactory
from holidays import CATHOLIC
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN, CalendarService
from homeassistant.components.holiday.const import (
    CONF_CATEGORIES,
    CONF_INCLUDE_SUNDAYS,
    CONF_LOCAL_ONLY,
    CONF_PROVINCE,
    DOMAIN,
)
from homeassistant.const import CONF_COUNTRY
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.mark.parametrize(
    "time_zone", ["Asia/Tokyo", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
async def test_holiday_calendar_entity(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
) -> None:
    """Test HolidayCalendarEntity functionality."""
    await hass.config.async_set_time_zone(time_zone)
    zone = await dt_util.async_get_time_zone(time_zone)
    freezer.move_to(datetime(2023, 1, 1, 0, 1, 1, tzinfo=zone))  # New Years Day

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "US", CONF_PROVINCE: "AK"},
        title="United States, AK",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await async_setup_component(hass, "calendar", {})
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.united_states_ak",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.united_states_ak": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "New Year's Day",
                    "location": "United States, AK",
                }
            ]
        }
    }

    state = hass.states.get("calendar.united_states_ak")
    assert state is not None
    assert state.state == "on"

    freezer.move_to(
        datetime(2023, 1, 2, 0, 1, 1, tzinfo=zone)
    )  # Day after New Years Day

    state = hass.states.get("calendar.united_states_ak")
    assert state is not None
    assert state.state == "on"

    # Test holidays for the next year
    freezer.move_to(datetime(2023, 12, 31, 12, tzinfo=zone))

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.united_states_ak",
            "end_date_time": dt_util.now() + timedelta(days=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.united_states_ak": {
            "events": [
                {
                    "start": "2024-01-01",
                    "end": "2024-01-02",
                    "summary": "New Year's Day",
                    "location": "United States, AK",
                }
            ]
        }
    }


@pytest.mark.parametrize(
    "time_zone", ["Asia/Tokyo", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
async def test_default_language(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
) -> None:
    """Test default language."""
    await hass.config.async_set_time_zone(time_zone)
    zone = await dt_util.async_get_time_zone(time_zone)
    freezer.move_to(datetime(2023, 1, 1, 12, tzinfo=zone))

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "FR", CONF_PROVINCE: "BL"},
        title="France, BL",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Test French calendar with English language
    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.france_bl",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.france_bl": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "New Year's Day",
                    "location": "France, BL",
                }
            ]
        }
    }

    # Test French calendar with French language
    hass.config.language = "fr"

    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.france_bl",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.france_bl": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "Jour de l'an",
                    "location": "France, BL",
                }
            ]
        }
    }


@pytest.mark.parametrize(
    "time_zone", ["Asia/Tokyo", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
async def test_no_language(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
) -> None:
    """Test language defaults to English if language not exist."""
    await hass.config.async_set_time_zone(time_zone)
    zone = await dt_util.async_get_time_zone(time_zone)
    freezer.move_to(datetime(2023, 1, 1, 12, tzinfo=zone))

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "AL"},
        title="Albania",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.albania",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.albania": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "New Year's Day",
                    "location": "Albania",
                }
            ]
        }
    }


@pytest.mark.parametrize(
    "time_zone", ["Asia/Tokyo", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
async def test_no_next_event(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
) -> None:
    """Test if there is no next event."""
    await hass.config.async_set_time_zone(time_zone)
    zone = await dt_util.async_get_time_zone(time_zone)
    freezer.move_to(datetime(2023, 1, 1, 12, tzinfo=zone))

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE"},
        title="Germany",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    # Move time to out of reach
    freezer.move_to(datetime(dt_util.now().year + 5, 1, 1, 12, tzinfo=zone))
    async_fire_time_changed(hass)

    state = hass.states.get("calendar.germany")
    assert state is not None
    assert state.state == "off"
    assert state.attributes == {"friendly_name": "Germany"}


@pytest.mark.parametrize(
    "time_zone", ["Asia/Tokyo", "Europe/Berlin", "America/Chicago", "US/Hawaii"]
)
async def test_language_not_exist(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    time_zone: str,
) -> None:
    """Test when language doesn't exist it will fallback to country default language."""
    await hass.config.async_set_time_zone(time_zone)
    zone = await dt_util.async_get_time_zone(time_zone)

    hass.config.language = "nb"  # Norweigan language "Norks bokmål"
    hass.config.country = "NO"

    freezer.move_to(datetime(2023, 1, 1, 12, tzinfo=zone))

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "NO"},
        title="Norge",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.norge")
    assert state is not None
    assert state.state == "on"
    assert state.attributes == {
        "friendly_name": "Norge",
        "all_day": True,
        "description": "",
        "end_time": "2023-01-02 00:00:00",
        "location": "Norge",
        "message": "Første nyttårsdag",
        "start_time": "2023-01-01 00:00:00",
    }

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.norge",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.norge": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "Første nyttårsdag",
                    "location": "Norge",
                }
            ]
        }
    }

    # Test with English as exist as optional language for Norway
    hass.config.language = "en"
    hass.config.country = "NO"
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.norge",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.norge": {
            "events": [
                {
                    "start": "2023-01-01",
                    "end": "2023-01-02",
                    "summary": "New Year's Day",
                    "location": "Norge",
                }
            ]
        }
    }


async def test_categories(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test if there is no next event."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    zone = await dt_util.async_get_time_zone("Europe/Berlin")
    freezer.move_to(datetime(2025, 8, 14, 12, tzinfo=zone))

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_COUNTRY: "DE",
            CONF_PROVINCE: "BY",
        },
        options={
            CONF_CATEGORIES: [CATHOLIC],
        },
        title="Germany",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.germany",
            "end_date_time": dt_util.now() + timedelta(days=2),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.germany": {
            "events": [
                {
                    "start": "2025-08-15",
                    "end": "2025-08-16",
                    "summary": "Assumption Day",
                    "location": "Germany",
                }
            ]
        }
    }

    freezer.move_to(datetime(2025, 12, 23, 12, tzinfo=zone))
    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.germany",
            "end_date_time": dt_util.now() + timedelta(days=2),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {
        "calendar.germany": {
            "events": [
                {
                    "start": "2025-12-25",
                    "end": "2025-12-26",
                    "summary": "Christmas Day",
                    "location": "Germany",
                }
            ]
        }
    }


async def test_no_update_when_disabled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that a disabled calendar entity does not trigger updates."""
    zone = await dt_util.async_get_time_zone("US/Hawaii")
    freezer.move_to(datetime(2023, 1, 1, 0, 1, 1, tzinfo=zone))
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "US", CONF_PROVINCE: "AK"},
        title="United States, AK",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    await async_setup_component(hass, "calendar", {})
    await hass.async_block_till_done()

    entity_id = "calendar.united_states_ak"
    state = hass.states.get(entity_id)
    assert state is not None

    entity_registry.async_update_entity(
        entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    with caplog.at_level(logging.WARNING, logger="homeassistant.helpers.entity"):
        freezer.move_to(datetime(2023, 1, 2, 0, 1, 1, tzinfo=zone))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    assert (
        "incorrectly being triggered for updates while it is disabled"
        not in caplog.text
    )


@pytest.mark.parametrize(
    ("include_sundays", "expected_state", "expected_events"),
    [
        pytest.param(
            True,
            "on",
            [
                {
                    "start": "2024-11-17",
                    "end": "2024-11-18",
                    "summary": "Sunday",
                    "location": "Sweden",
                }
            ],
            id="sundays_included",
        ),
        pytest.param(False, "off", [], id="sundays_not_included"),
    ],
)
async def test_country_options(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    include_sundays: bool,
    expected_state: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test the country specific options are used for the state and the events."""
    await hass.config.async_set_time_zone("Europe/Stockholm")
    zone = await dt_util.async_get_time_zone("Europe/Stockholm")
    freezer.move_to(datetime(2024, 11, 17, 12, tzinfo=zone))  # Sunday

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "SE"},
        options={CONF_INCLUDE_SUNDAYS: include_sundays},
        title="Sweden",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.sweden")
    assert state is not None
    assert state.state == expected_state

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.sweden",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {"calendar.sweden": {"events": expected_events}}


@pytest.mark.parametrize(
    ("local_only", "expected_state", "expected_events"),
    [
        pytest.param(
            True,
            "off",
            [
                {
                    "start": "2025-01-06",
                    "end": "2025-01-07",
                    "summary": "Epiphany",
                    "location": "Germany, BW",
                }
            ],
            id="local_holidays",
        ),
        pytest.param(
            False,
            "on",
            [
                {
                    "start": "2025-01-01",
                    "end": "2025-01-02",
                    "summary": "New Year's Day",
                    "location": "Germany, BW",
                },
                {
                    "start": "2025-01-06",
                    "end": "2025-01-07",
                    "summary": "Epiphany",
                    "location": "Germany, BW",
                },
            ],
            id="all_holidays",
        ),
    ],
)
async def test_local_only(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    local_only: bool,
    expected_state: str,
    expected_events: list[dict[str, str]],
) -> None:
    """Test national holidays are left out of the state and the events."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    zone = await dt_util.async_get_time_zone("Europe/Berlin")
    freezer.move_to(datetime(2025, 1, 1, 12, tzinfo=zone))  # New Year's Day

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options={CONF_LOCAL_ONLY: local_only},
        title="Germany, BW",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.germany_bw")
    assert state is not None
    assert state.state == expected_state

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.germany_bw",
            "end_date_time": dt_util.now() + timedelta(days=7),
        },
        blocking=True,
        return_response=True,
    )
    assert response == {"calendar.germany_bw": {"events": expected_events}}


@pytest.mark.parametrize(
    ("country", "province", "holiday", "expected_summary"),
    [
        pytest.param(
            "IT",
            "BO",
            datetime(2026, 10, 4, 12),
            "Saint Petronius's Day",
            id="local_holiday_on_national_holiday",
        ),
        pytest.param(
            "US",
            "AL",
            datetime(2026, 1, 19, 12),
            "Martin Luther King, Jr & Robert E. Lee's Birthday",
            id="national_holiday_renamed_by_region",
        ),
    ],
)
async def test_local_only_date_of_national_holiday(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    country: str,
    province: str,
    holiday: datetime,
    expected_summary: str,
) -> None:
    """Test the local names are kept on the date of a national holiday."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to(holiday)

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: country, CONF_PROVINCE: province},
        options={CONF_LOCAL_ONLY: True},
        title="Local",
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.local")
    assert state is not None
    assert state.state == "on"

    response = await hass.services.async_call(
        CALENDAR_DOMAIN,
        CalendarService.GET_EVENTS,
        {
            "entity_id": "calendar.local",
            "end_date_time": dt_util.now() + timedelta(hours=1),
        },
        blocking=True,
        return_response=True,
    )
    events = response["calendar.local"]["events"]
    assert [event["summary"] for event in events] == [expected_summary]


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({}, id="no_options"),
        pytest.param({CONF_CATEGORIES: [CATHOLIC]}, id="no_local_only"),
    ],
)
async def test_options_saved_by_older_version(
    hass: HomeAssistant, options: dict[str, list[str]]
) -> None:
    """Test a migrated entry is set up when a downgrade removed its options."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE", CONF_PROVINCE: "BW"},
        options=options,
        title="Germany, BW",
        version=1,
        minor_version=3,
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("calendar.germany_bw")


async def test_local_only_saved_without_province(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    """Test the national holidays are kept when an older version removed the province."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to(datetime(2025, 1, 1, 12))  # New Year's Day

    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_COUNTRY: "DE"},
        options={CONF_CATEGORIES: [], CONF_LOCAL_ONLY: True},
        title="Germany",
        version=1,
        minor_version=3,
    )
    config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("calendar.germany")
    assert state is not None
    assert state.state == "on"
