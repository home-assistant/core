"""Tests for alternate calendar providers of the calendar integration."""

import datetime as dt

import pytest

from homeassistant.components.calendar import (
    AlternateCalendarProvider,
    AlternateDate,
    async_register_alternate_calendar,
)
from homeassistant.components.calendar.alternate_calendar import (
    async_get_alternate_calendars,
    async_listen_alternate_calendars,
)
from homeassistant.core import HomeAssistant


class MockProvider(AlternateCalendarProvider):
    """Alternate calendar provider returning fixed dates."""

    def __init__(
        self,
        calendar_id: str,
        name: str,
        dates: dict[dt.date, AlternateDate | None] | None = None,
    ) -> None:
        """Initialize the provider."""
        self._calendar_id = calendar_id
        self._name = name
        self._dates = dates or {}

    @property
    def calendar_id(self) -> str:
        """Return the calendar id."""
        return self._calendar_id

    @property
    def name(self) -> str:
        """Return the calendar name."""
        return self._name

    def convert_date(self, day: dt.date) -> AlternateDate | None:
        """Return the fixed date for a day."""
        return self._dates.get(day)


async def test_register_and_unregister(hass: HomeAssistant) -> None:
    """Test a provider is available until it is unregistered."""
    provider = MockProvider("hijri", "Hijri")

    unregister = async_register_alternate_calendar(hass, provider)

    assert async_get_alternate_calendars(hass) == {"hijri": provider}

    unregister()

    assert async_get_alternate_calendars(hass) == {}


async def test_register_duplicate_raises(hass: HomeAssistant) -> None:
    """Test registering the same calendar id twice is rejected."""
    async_register_alternate_calendar(hass, MockProvider("hijri", "Hijri"))

    with pytest.raises(ValueError):
        async_register_alternate_calendar(hass, MockProvider("hijri", "Other"))


async def test_stale_unregister_is_noop(hass: HomeAssistant) -> None:
    """Test an old unregister callback does not remove a newer provider."""
    first = MockProvider("hijri", "Hijri")
    second = MockProvider("hijri", "Hijri")
    unregister_first = async_register_alternate_calendar(hass, first)
    unregister_first()
    async_register_alternate_calendar(hass, second)

    unregister_first()

    assert async_get_alternate_calendars(hass) == {"hijri": second}


async def test_listeners_notified(hass: HomeAssistant) -> None:
    """Test listeners are called on register and unregister until removed."""
    calls = 0

    def listener() -> None:
        nonlocal calls
        calls += 1

    remove_listener = async_listen_alternate_calendars(hass, listener)

    unregister = async_register_alternate_calendar(hass, MockProvider("a", "A"))
    assert calls == 1

    unregister()
    assert calls == 2

    remove_listener()
    async_register_alternate_calendar(hass, MockProvider("b", "B"))
    assert calls == 2


async def test_registration_before_calendar_setup(hass: HomeAssistant) -> None:
    """Test providers can register before the calendar integration is set up."""
    assert "calendar" not in hass.config.components

    provider = MockProvider("hijri", "Hijri")
    async_register_alternate_calendar(hass, provider)

    assert async_get_alternate_calendars(hass) == {"hijri": provider}
