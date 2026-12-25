"""Calendar platform for Teslemetry integration."""

from collections.abc import Iterator
from datetime import datetime, timedelta, tzinfo
from typing import Any, override

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import TeslemetryEnergyInfoEntity
from .models import TeslemetryConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslemetryConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Teslemetry Calendar platform from a config entry."""

    entities_to_add: list[CalendarEntity] = []

    entities_to_add.extend(
        TeslemetryTariffSchedule(energy, "tariff_content_v2")
        for energy in entry.runtime_data.energysites
        if energy.info_coordinator.data.get("tariff_content_v2_seasons")
    )

    entities_to_add.extend(
        TeslemetryTariffSchedule(energy, "tariff_content_v2_sell_tariff")
        for energy in entry.runtime_data.energysites
        if energy.info_coordinator.data.get("tariff_content_v2_sell_tariff_seasons")
    )

    async_add_entities(entities_to_add)


def _is_day_in_range(day_of_week: int, from_day: int, to_day: int) -> bool:
    """Check if a day of week falls within a range, handling week crossing."""
    if from_day <= to_day:
        return from_day <= day_of_week <= to_day
    # Week crossing (e.g., Fri=4 to Mon=0)
    return day_of_week >= from_day or day_of_week <= to_day


def _add_days(value: datetime, days: int) -> datetime:
    """Add days, keeping the fold that datetime arithmetic drops.

    Without it, a time in the hour repeated when daylight saving ends resolves to
    the first pass, and the calendar entity keeps rescheduling a time in the past.
    """
    return (value + timedelta(days=days)).replace(fold=value.fold)


def _period_datetime(base_day: datetime, hour: int, minute: int) -> datetime:
    """Resolve a tariff hour/minute, normalising the hour-24 and minute-60 end-of-boundary encodings."""
    # Tesla marks an end of day as hour 24 and an end of hour as minute 60, both of
    # which datetime.replace rejects, so roll the overflow into the hour and day.
    day_offset, hour = divmod(hour + minute // 60, 24)
    return _add_days(
        base_day.replace(hour=hour, minute=minute % 60, second=0, microsecond=0),
        day_offset,
    )


def _parse_period_times(
    period_def: dict[str, Any],
    base_day: datetime,
) -> tuple[datetime, datetime] | None:
    """Parse a TOU period definition into start and end times.

    Returns None if the base_day's weekday doesn't match the period's day range.
    For periods crossing midnight, end_time will be on the following day.
    """
    # DaysOfWeek are from 0-6 (Monday-Sunday); Tesla omits zero values
    from_day = period_def.get("fromDayOfWeek", 0)
    to_day = period_def.get("toDayOfWeek", 0)

    if not _is_day_in_range(base_day.weekday(), from_day, to_day):
        return None

    start_time = _period_datetime(
        base_day, period_def.get("fromHour", 0), period_def.get("fromMinute", 0)
    )
    end_time = _period_datetime(
        base_day, period_def.get("toHour", 0), period_def.get("toMinute", 0)
    )

    if end_time <= start_time:
        end_time = _add_days(end_time, 1)

    return start_time, end_time


def _build_event(
    key_base: str,
    season_name: str,
    period_name: str,
    price: float | None,
    start_time: datetime,
    end_time: datetime,
) -> CalendarEvent:
    """Build a CalendarEvent for a tariff period."""
    price_str = f"{price:.2f}/kWh" if price is not None else "Unknown Price"
    return CalendarEvent(
        start=start_time,
        end=end_time,
        summary=f"{period_name.capitalize().replace('_', ' ')}: {price_str}",
        description=(
            f"Season: {season_name.capitalize()}\n"
            f"Period: {period_name.capitalize().replace('_', ' ')}\n"
            f"Price: {price_str}"
        ),
        uid=f"{key_base}_{season_name}_{period_name}_{start_time.isoformat()}",
    )


class TeslemetryTariffSchedule(TeslemetryEnergyInfoEntity, CalendarEntity):
    """Energy Site Tariff Schedule Calendar."""

    _time_zone: tzinfo

    def __init__(
        self,
        data: Any,
        key_base: str,
    ) -> None:
        """Initialize the tariff schedule calendar."""
        self.key_base: str = key_base
        self.seasons: dict[str, dict[str, Any]] = {}
        self.charges: dict[str, dict[str, Any]] = {}
        super().__init__(data, key_base)

    @override
    async def async_added_to_hass(self) -> None:
        """Resolve the site timezone the tariff is defined in."""
        name = self.coordinator.data.get("installation_time_zone")
        self._time_zone = (
            name and await dt_util.async_get_time_zone(name)
        ) or dt_util.get_default_time_zone()
        await super().async_added_to_hass()

    @property
    @override
    def event(self) -> CalendarEvent | None:
        """Return the active tariff event, or the next upcoming one."""
        now = dt_util.now(self._time_zone)

        if season_name := self._get_current_season(now):
            # Yesterday's instances cover the periods that cross midnight
            for base_day in (now, _add_days(now, -1)):
                for event in self._get_day_events(season_name, base_day):
                    if event.start <= now < event.end:
                        return event

        # The calendar entity only schedules its next state change from an event,
        # so a gap in the tariff has to expose the period that ends it. Seasons
        # recur yearly, so a year ahead reaches every period.
        for days in range(367):
            base_day = _add_days(now, days)
            if not (season_name := self._get_current_season(base_day)):
                continue
            upcoming = [
                event
                for event in self._get_day_events(season_name, base_day)
                if event.start > now
            ]
            if upcoming:
                return min(upcoming, key=lambda event: event.start)

        return None

    @override
    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Return calendar events (tariff periods) within a datetime range."""
        events: list[CalendarEvent] = []

        start_date = start_date.astimezone(self._time_zone)
        end_date = end_date.astimezone(self._time_zone)

        # Start one day earlier to catch TOU periods that cross midnight
        # from the previous evening into the query range.
        current_day = start_date.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=1)
        while current_day < end_date:
            if season_name := self._get_current_season(current_day):
                events.extend(
                    event
                    for event in self._get_day_events(season_name, current_day)
                    if event.start < end_date and event.end > start_date
                )
            current_day += timedelta(days=1)

        events.sort(key=lambda x: x.start)
        return events

    def _get_day_events(
        self, season_name: str, base_day: datetime
    ) -> Iterator[CalendarEvent]:
        """Yield the season's tariff periods that start on the given day."""
        # Time of use (TOU) periods define the tariff schedule within a season
        tou_periods = self.seasons[season_name].get("tou_periods", {})
        for period_name, period_group in tou_periods.items():
            for period_def in period_group.get("periods", []):
                if (times := _parse_period_times(period_def, base_day)) is None:
                    continue
                # A clock change can make a period end before it starts in Home
                # Assistant's time zone, which CalendarEvent rejects
                if dt_util.as_local(times[0]) >= dt_util.as_local(times[1]):
                    continue
                yield _build_event(
                    self.key_base,
                    season_name,
                    period_name,
                    self._get_price_for_period(season_name, period_name),
                    *times,
                )

    def _get_current_season(self, date_to_check: datetime) -> str | None:
        """Determine the active season for a given date."""
        local_date = date_to_check.astimezone(self._time_zone)
        year = local_date.year

        for season_name, season_data in self.seasons.items():
            if not season_data:
                continue

            try:
                from_month = season_data["fromMonth"]
                from_day = season_data["fromDay"]
                to_month = season_data["toMonth"]
                to_day = season_data["toDay"]

                # Handle seasons that cross year boundaries
                start_year = year
                end_year = year

                # Season crosses year boundary (e.g., Oct-Mar)
                if from_month > to_month or (
                    from_month == to_month and from_day > to_day
                ):
                    if local_date.month > from_month or (
                        local_date.month == from_month and local_date.day >= from_day
                    ):
                        end_year = year + 1
                    else:
                        start_year = year - 1

                season_start = local_date.replace(
                    year=start_year,
                    month=from_month,
                    day=from_day,
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
                season_end = local_date.replace(
                    year=end_year,
                    month=to_month,
                    day=to_day,
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                ) + timedelta(days=1)

                if season_start <= local_date < season_end:
                    return season_name
            except KeyError, ValueError:
                continue

        return None

    def _get_price_for_period(self, season_name: str, period_name: str) -> float | None:
        """Get the price for a specific season and period name."""
        try:
            season_charges = self.charges.get(season_name, self.charges.get("ALL", {}))
            rates = season_charges.get("rates", {})
            price = rates.get(period_name, rates.get("ALL"))
            return float(price) if price is not None else None
        except KeyError, ValueError, TypeError:
            return None

    @override
    def _async_update_attrs(self) -> None:
        """Update the Calendar attributes from coordinator data."""
        self.seasons = self.coordinator.data.get(f"{self.key_base}_seasons", {})
        self.charges = self.coordinator.data.get(f"{self.key_base}_energy_charges", {})
        self._attr_available = bool(self.seasons and self.charges)
