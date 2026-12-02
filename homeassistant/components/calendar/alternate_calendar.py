"""Alternate calendar systems shown next to Gregorian dates."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
import datetime as dt
from types import MappingProxyType

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

from .const import DATA_ALTERNATE_CALENDARS


@dataclass(frozen=True, kw_only=True, slots=True)
class AlternateDate:
    """A date in an alternate calendar system."""

    year: int
    month: int
    """1-based position in the alternate year, like ECMAScript Temporal `month`."""
    day: int
    month_code: str
    """Stable month identity, like ECMAScript Temporal `monthCode`.

    `M01` to `M13`, with an `L` suffix for a leap month, such as `M05L` for Adar I.
    """
    month_name: str
    text: str


class AlternateCalendarProvider(ABC):
    """Converts Gregorian days to an alternate calendar system."""

    @property
    @abstractmethod
    def calendar_id(self) -> str:
        """Return the unique id of the calendar system."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Return the display name of the calendar system."""

    @abstractmethod
    def convert_date(self, day: dt.date) -> AlternateDate | None:
        """Return the alternate date of a Gregorian day, or None if unsupported.

        Called from an executor thread.
        """


@dataclass(slots=True)
class AlternateCalendarRegistry:
    """Registered alternate calendar providers and their change listeners."""

    providers: dict[str, AlternateCalendarProvider] = field(default_factory=dict)
    listeners: list[Callable[[], None]] = field(default_factory=list)

    @callback
    def async_notify(self) -> None:
        """Call every listener."""
        for listener in list(self.listeners):
            listener()


@callback
def _async_get_registry(hass: HomeAssistant) -> AlternateCalendarRegistry:
    """Return the registry, created on first use."""
    return hass.data.setdefault(DATA_ALTERNATE_CALENDARS, AlternateCalendarRegistry())


@callback
def async_register_alternate_calendar(
    hass: HomeAssistant, provider: AlternateCalendarProvider
) -> CALLBACK_TYPE:
    """Register an alternate calendar provider and return its unregister callback."""
    registry = _async_get_registry(hass)
    calendar_id = provider.calendar_id
    if calendar_id in registry.providers:
        raise ValueError(f"Alternate calendar {calendar_id} is already registered")
    registry.providers[calendar_id] = provider
    registry.async_notify()
    active = True

    @callback
    def unregister() -> None:
        nonlocal active
        # A later registration, even of the same instance, has its own callback
        if not active:
            return
        active = False
        if registry.providers.get(calendar_id) is not provider:
            return
        del registry.providers[calendar_id]
        registry.async_notify()

    return unregister


@callback
def async_get_alternate_calendars(
    hass: HomeAssistant,
) -> MappingProxyType[str, AlternateCalendarProvider]:
    """Return the registered providers by calendar id."""
    return MappingProxyType(_async_get_registry(hass).providers)


@callback
def async_listen_alternate_calendars(
    hass: HomeAssistant, listener: Callable[[], None]
) -> CALLBACK_TYPE:
    """Call a listener whenever a provider is registered or unregistered."""
    registry = _async_get_registry(hass)
    registry.listeners.append(listener)

    @callback
    def remove_listener() -> None:
        registry.listeners.remove(listener)

    return remove_listener
