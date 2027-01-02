"""Local storage for the Local Calendar integration."""

import asyncio
from pathlib import Path

from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.compat import CompatOptions, with_compat_options

from homeassistant.core import HomeAssistant
from homeassistant.helpers.os_error import os_write_error

STORAGE_PATH = ".storage/{key}.ics"

PRODID = "-//homeassistant.io//local_calendar 1.0//EN"

_ICS_COMPAT_OPTIONS = CompatOptions(
    inverted_dtend=True,
    allow_nonstandard_attendees=True,
)


def parse_calendar(ics: str) -> Calendar:
    """Parse ICS content with legacy compatibility enabled."""
    with with_compat_options(_ICS_COMPAT_OPTIONS):
        calendar = IcsCalendarStream.calendar_from_ics(ics)
        calendar.prodid = PRODID
        return calendar


def serialize_calendar(calendar: Calendar) -> str:
    """Serialize a Calendar to ICS with legacy compatibility enabled."""
    with with_compat_options(_ICS_COMPAT_OPTIONS):
        return IcsCalendarStream.calendar_to_ics(calendar)


class LocalCalendarStore:
    """Local calendar storage."""

    def __init__(self, hass: HomeAssistant, path: Path) -> None:
        """Initialize LocalCalendarStore."""
        self._hass = hass
        self._path = path
        self._lock = asyncio.Lock()

    async def async_load(self) -> str:
        """Load the calendar from disk."""
        async with self._lock:
            return await self._hass.async_add_executor_job(self._load)

    def _load(self) -> str:
        """Load the calendar from disk."""
        if not self._path.exists():
            return ""
        return self._path.read_text()

    async def async_store(self, ics_content: str) -> None:
        """Persist the calendar to storage."""
        async with self._lock:
            try:
                await self._hass.async_add_executor_job(self._store, ics_content)
            except OSError as err:
                raise os_write_error(err, str(self._path)) from err

    def _store(self, ics_content: str) -> None:
        """Persist the calendar to storage."""
        self._path.write_text(ics_content)
