"""Coordinators for the iCloud integration."""

import asyncio
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
import logging
from typing import override

from pyicloud.base import PCS_ACCESS_ERROR
from pyicloud.exceptions import PyiCloudAPIResponseException, PyiCloudException
from pyicloud.services.calendar import CalendarService, EventObject
from pyicloud.services.reminders.client import RemindersApiError, RemindersAuthError
from pyicloud.services.reminders.service import RemindersService
from requests.exceptions import RequestException

from homeassistant.components.calendar import CalendarEvent
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.issue_registry import IssueSeverity
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .account import IcloudConfigEntry, is_auth_error
from .const import CONF_INCLUDE_COMPLETED, DEFAULT_INCLUDE_COMPLETED, DOMAIN

_LOGGER = logging.getLogger(__name__)

CALENDAR_SCAN_INTERVAL = timedelta(minutes=15)

# How much of the calendar to keep cached for the entity's current/next event.
# `async_get_events` queries iCloud directly for anything outside this window.
LOOKBACK = timedelta(days=1)
LOOKAHEAD = timedelta(days=30)

# Bound how long the coordinator waits for a fetch so a slow or unresponsive
# Apple request cannot stall the refresh indefinitely. This frees the
# coordinator, not the executor thread running the request, which is released
# only once that request itself returns. The refresh no longer runs on the
# startup path, so the bound is a generous backstop.
FETCH_TIMEOUT = 300  # seconds


@dataclass(slots=True)
class IcloudCalendarData:
    """A calendar and the events cached for it."""

    name: str
    events: list[CalendarEvent]


def localize(value: date | datetime) -> datetime:
    """Return a comparable, timezone-aware datetime for a date or datetime."""
    if isinstance(value, datetime):
        return dt_util.as_local(value)
    return dt_util.start_of_local_day(value)


class IcloudCalendarCoordinator(DataUpdateCoordinator[dict[str, IcloudCalendarData]]):
    """Keep a rolling window of events cached for the current/next lookup."""

    def __init__(self, hass: HomeAssistant, entry: IcloudConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=CALENDAR_SCAN_INTERVAL,
        )
        self.account = entry.runtime_data

    @property
    def _calendars(self) -> CalendarService:
        """Return the calendar service of the authenticated account."""
        if (api := self.account.api) is None:
            raise ConfigEntryAuthFailed("iCloud account is not authenticated")
        return api.calendar

    def fetch_events(
        self, start: datetime, end: datetime, guids: list[str] | None = None
    ) -> dict[str, list[CalendarEvent]]:
        """Return events per calendar between two points. Runs in the executor."""
        service = self._calendars

        # An explicit empty list means no calendars, not every calendar.
        if guids is not None and not guids:
            return {}

        wanted = set(guids) if guids is not None else None
        result: dict[str, list[CalendarEvent]] = {guid: [] for guid in (wanted or ())}

        # pyicloud sends both bounds as plain dates, so iCloud answers with the
        # whole of each boundary day whatever times were asked for. Keep only
        # the events that really overlap the window.
        window_start = localize(start)
        window_end = localize(end)

        for event in service.get_events(from_dt=start, to_dt=end, as_objs=True):
            if wanted is not None and event.pguid not in wanted:
                continue
            if (parsed := _as_calendar_event(event)) is None:
                continue
            if (
                localize(parsed.start) >= window_end
                or localize(parsed.end) <= window_start
            ):
                continue
            result.setdefault(event.pguid, []).append(parsed)

        for events in result.values():
            events.sort(key=lambda event: localize(event.start))
        return result

    def _fetch(self) -> dict[str, IcloudCalendarData]:
        """Fetch the calendars and their events. Runs in the executor."""
        names = {
            calendar.guid: calendar.title
            for calendar in self._calendars.get_calendars(as_objs=True)
        }
        now = dt_util.now()
        events = self.fetch_events(now - LOOKBACK, now + LOOKAHEAD, list(names))

        return {
            guid: IcloudCalendarData(name=name, events=events.get(guid, []))
            for guid, name in names.items()
        }

    @override
    async def _async_update_data(self) -> dict[str, IcloudCalendarData]:
        """Fetch calendars and their upcoming events."""
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                return await self.hass.async_add_executor_job(self._fetch)
        except PyiCloudException as err:
            raise UpdateFailed(f"Error fetching calendars: {err}") from err
        except TimeoutError as err:
            raise UpdateFailed("Timed out fetching calendars") from err


def _parse_apple_date(value: datetime | list[int] | None) -> datetime | None:
    """Parse the date format iCloud returns for calendar events.

    ``EventObject`` is annotated as holding ``datetime``, but pyicloud hands
    back the wire format unchanged: ``[yyyymmdd, year, month, day, hour,
    minute, minutes_since_midnight]``. Both forms are accepted so this keeps
    working if that is ever changed upstream.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if len(value) >= 6:
        try:
            _, year, month, day, hour, minute = value[:6]
            return datetime(int(year), int(month), int(day), int(hour), int(minute))
        except TypeError, ValueError:
            _LOGGER.debug("Unparsable calendar date: %r", value)
    return None


def _event_timezone(event: EventObject) -> tzinfo:
    """Return the timezone an event's wall-clock times are expressed in.

    iCloud reports naive local times alongside a `tz` field. "Floating" means
    the event has no zone of its own and should follow the viewer, so fall
    back to Home Assistant's timezone in that case.
    """
    if (name := event.tz) and name != "Floating":
        try:
            if (zone := dt_util.get_time_zone(name)) is not None:
                return zone
        except ValueError:
            # get_time_zone rejects malformed keys rather than returning None.
            _LOGGER.debug("Unknown calendar event timezone: %r", name)
    return dt_util.get_default_time_zone()


def _as_calendar_event(event: EventObject) -> CalendarEvent | None:
    """Convert a pyicloud event into a Home Assistant calendar event."""
    start = _parse_apple_date(event.local_start_date) or _parse_apple_date(
        event.start_date
    )
    if start is None:
        return None

    end = _parse_apple_date(event.local_end_date) or _parse_apple_date(event.end_date)
    if end is None:
        end = start + timedelta(hours=1)

    start_value: date | datetime
    end_value: date | datetime
    if event.all_day:
        start_value = start.date()
        end_value = end.date()
        # Home Assistant treats the end of an all-day event as exclusive.
        if end_value <= start_value:
            end_value = start_value + timedelta(days=1)
    else:
        # The wire format is a naive wall-clock time; only a `datetime` from a
        # future pyicloud can already carry a zone, and replacing it would
        # move the event to a different instant.
        zone = _event_timezone(event)
        start_value = start if start.tzinfo else start.replace(tzinfo=zone)
        end_value = end if end.tzinfo else end.replace(tzinfo=zone)
        if end_value <= start_value:
            end_value = start_value + timedelta(minutes=30)

    return CalendarEvent(
        uid=event.guid or None,
        summary=event.title or "",
        start=start_value,
        end=end_value,
        location=event.location or None,
    )


REMINDERS_SCAN_INTERVAL = timedelta(minutes=1)

# An account that has never used Reminders has no Reminders zone, which is a
# permanent state rather than a failure, so poll it gently: often enough for
# the lists to appear by themselves once the account starts using Reminders.
MISSING_ZONE_SCAN_INTERVAL = timedelta(hours=1)

# pyicloud raises these for CloudKit failures; neither subclasses
# PyiCloudException, so both have to be caught explicitly.
# `get()` raises a bare LookupError when a reminder was removed elsewhere.
REMINDERS_ERRORS = (
    PyiCloudException,
    RemindersApiError,
    RemindersAuthError,
    LookupError,
)

# pyicloud substitutes this when a reminder's title cannot be decrypted, which
# happens on Advanced Data Protection accounts whose session has no Protected
# Cloud Storage key. Such a reminder has no readable title and no notes, and
# `update()` rewrites TitleDocument and NotesDocument unconditionally, so
# writing one back would replace the real title with this placeholder and blank
# the notes. pyicloud requests that key before every Reminders access, so this
# should not happen anymore, but any such reminder is still left out of the
# to-do lists rather than risk overwriting it.
UNDECODED_TITLE = "Error Decoding Title"

# Reminders are fetched one list at a time, so keep the per-list page bounded.
RESULTS_LIMIT = 200

# Visit a small rotating window per refresh. A single slow list can otherwise
# consume the whole fetch budget and fail every to-do list at once. Lists
# outside the window keep their last known reminders.
REMINDERS_LIST_WINDOW = 1

# Bound each list separately. Cancelling one list leaves the rest of the
# snapshot untouched, so a slow CloudKit request costs only that list's
# freshness. The global FETCH_TIMEOUT remains a backstop for list discovery.
REMINDERS_LIST_TIMEOUT = 60  # seconds

# Yield briefly between lists so Apple is not hit with a tight request loop,
# but do not wait a full poll interval until every list was visited.
REMINDERS_LIST_DELAY = 2  # seconds


def _is_zone_not_found_error(err: Exception) -> bool:
    """Return True if err is a CloudKit zone-not-found error.

    pyicloud raises RemindersApiError for CloudKit failures with the raw
    response as .payload. A missing zone comes back as a zones entry with
    serverErrorCode ZONE_NOT_FOUND, meaning the account has never used
    Reminders and the zone was never created.
    """
    payload = getattr(err, "payload", None)
    if not isinstance(payload, dict):
        return False
    return any(
        isinstance(zone, dict) and zone.get("serverErrorCode") == "ZONE_NOT_FOUND"
        for zone in payload.get("zones") or ()
    )


def _is_pcs_access_error(err: Exception) -> bool:
    """Return True if pyicloud could not obtain PCS access.

    Reminders are end-to-end encrypted when Advanced Data Protection is on,
    so pyicloud needs a Protected Cloud Storage key to read them. Apple only
    grants one after the account owner approves the request on a trusted
    device, which is a consent state rather than something the integration
    can fix by asking again.
    """
    return (
        isinstance(err, PyiCloudAPIResponseException) and err.reason == PCS_ACCESS_ERROR
    )


@dataclass(slots=True)
class IcloudReminder:
    """A single reminder."""

    uid: str
    summary: str
    description: str | None
    due: date | datetime | None
    completed: bool
    completed_at: datetime | None
    # Only used to order subtasks after their parent; never exposed on the
    # to-do item, which has no notion of a parent.
    parent_uid: str | None


@dataclass(slots=True)
class IcloudReminderList:
    """A reminder list and the reminders it holds."""

    list_id: str
    name: str
    reminders: list[IcloudReminder] = field(default_factory=list)


class IcloudRemindersCoordinator(DataUpdateCoordinator[dict[str, IcloudReminderList]]):
    """Fetch reminder lists and their contents."""

    def __init__(self, hass: HomeAssistant, entry: IcloudConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=REMINDERS_SCAN_INTERVAL,
        )
        self.account = entry.runtime_data
        self._entry = entry
        self._username = entry.data[CONF_USERNAME]
        self._warned_undecoded = False
        self._skipped_undecoded = False
        self._zone_missing = False
        self._fetch_offset = 0
        self._pcs_unavailable = False
        # Fetching years of completed reminders means paging through tens of
        # thousands of CloudKit records on every refresh, which is what made
        # setup hang. The default excludes them; the option brings them back.
        self._include_completed = entry.options.get(
            CONF_INCLUDE_COMPLETED,
            entry.data.get(CONF_INCLUDE_COMPLETED, DEFAULT_INCLUDE_COMPLETED),
        )

    @property
    def at_cycle_end(self) -> bool:
        """Return whether the next list wraps back to the start of the account."""
        return self._fetch_offset == 0

    @property
    def reminders(self) -> RemindersService:
        """Return the reminders service of the authenticated account."""
        if (api := self.account.api) is None:
            raise ConfigEntryAuthFailed("iCloud account is not authenticated")
        return api.reminders

    def _discover_lists(self) -> tuple[RemindersService, list[tuple[str, str]]]:
        """Resolve the service and list its Reminders in one executor job.

        First access to ``api.reminders`` can call Apple, so it must not happen
        on the event loop.
        """
        service = self.reminders
        return service, _live_lists(service)

    def _fetch_reminders(
        self, service: RemindersService, list_id: str
    ) -> list[IcloudReminder]:
        """Fetch and decode one list's reminders. Runs in the executor."""
        batch = service.list_reminders(
            list_id=list_id,
            include_completed=self._include_completed,
            results_limit=RESULTS_LIMIT,
        )
        reminders = []
        for reminder in batch.reminders:
            if reminder.deleted:
                continue
            if reminder.title == UNDECODED_TITLE:
                self._skipped_undecoded = True
                continue
            reminders.append(_as_reminder(reminder))
        return reminders

    async def _async_fetch_lists(self) -> dict[str, IcloudReminderList]:
        """Fetch one window, keeping the last reminders for every other list."""
        service, lists = await self.hass.async_add_executor_job(self._discover_lists)
        previous = self.data or {}
        # Every live list stays in the snapshot. One that is not fetched this
        # time, or whose fetch times out, keeps its last known reminders.
        result: dict[str, IcloudReminderList] = {
            list_id: IcloudReminderList(
                list_id=list_id,
                name=name,
                reminders=previous[list_id].reminders if list_id in previous else [],
            )
            for list_id, name in lists
        }

        total = len(lists)
        if not total:
            self._fetch_offset = 0
            self._handle_available()
            self._warn_if_undecoded()
            return result

        start = self._fetch_offset % total
        window = lists[start : start + REMINDERS_LIST_WINDOW]
        # Advance before fetching so a list that fails is skipped, not retried
        # on every later poll while the rest of the account goes stale.
        self._fetch_offset = (start + len(window)) % total

        for list_id, name in window:
            try:
                async with asyncio.timeout(REMINDERS_LIST_TIMEOUT):
                    reminders = await self.hass.async_add_executor_job(
                        self._fetch_reminders, service, list_id
                    )
            except TimeoutError:
                # Cancelling the await does not stop the executor thread, but
                # its result is discarded and the snapshot keeps this list's
                # previous reminders.
                _LOGGER.debug("Timed out fetching iCloud reminders list %s", name)
                continue
            result[list_id] = IcloudReminderList(
                list_id=list_id, name=name, reminders=reminders
            )

        self._handle_available()
        self._warn_if_undecoded()
        return result

    @override
    async def _async_update_data(self) -> dict[str, IcloudReminderList]:
        """Fetch reminders from iCloud, one bounded list at a time."""
        if not self._reminders_needed():
            # Requesting the Reminders service asks Apple for PCS access,
            # which prompts the user's devices. With nothing showing the
            # lists there is no reason to ask, so keep the last snapshot.
            return self.data_or_none or {}

        previous = self.data_or_none or {}
        self._skipped_undecoded = False
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                data = await self._async_fetch_lists()
        except REMINDERS_ERRORS as err:
            if isinstance(err, PyiCloudAPIResponseException) and is_auth_error(err):
                # A rejected session is not an outage: only logging in again
                # recovers it, and the repair is raised from the reauth flow.
                raise ConfigEntryAuthFailed from err
            if _is_zone_not_found_error(err):
                self._handle_missing_zone()
                # Keep the last snapshot: returning {} here would make
                # _sync_lists() delete every to-do entity from the registry.
                return previous
            if _is_pcs_access_error(err):
                self._handle_pcs_unavailable()
                return previous
            raise UpdateFailed(f"Error fetching reminders: {err}") from err
        except TimeoutError:
            # The global backstop fired during list discovery or a stuck list.
            if previous:
                return previous
            raise UpdateFailed("Timed out fetching reminders") from None

        # Keep fetching the next list promptly until the whole account was
        # visited. A None interval means another state (such as refused PCS
        # access) stopped polling, so leave it alone.
        if self.update_interval is not None:
            self.update_interval = (
                REMINDERS_SCAN_INTERVAL
                if self.at_cycle_end
                else timedelta(seconds=REMINDERS_LIST_DELAY)
            )
        return data

    def _reminders_needed(self) -> bool:
        """Return whether an enabled to-do entity can show the reminder lists.

        A disabled to-do entity is not updated and cannot be read, so fetching
        for it only triggers the PCS access prompt on the user's Apple
        devices. Before any to-do entity exists the lists are still
        undiscovered, so the first fetch has to run.
        """
        registry = er.async_get(self.hass)
        entries = [
            entry
            for entry in er.async_entries_for_config_entry(
                registry, self._entry.entry_id
            )
            if entry.domain == TODO_DOMAIN
        ]
        return not entries or any(entry.disabled_by is None for entry in entries)

    def _handle_missing_zone(self) -> None:
        """Accept that the account has no Reminders and stop hammering the zone."""
        if not self._zone_missing:
            self._zone_missing = True
            _LOGGER.info(
                "The iCloud account for '%s' has no Reminders data; to-do lists "
                "will appear if Reminders is enabled for the account",
                self._username,
            )
        # Not an error: the user may simply not use Reminders. Poll gently so
        # the lists still appear on their own if the account starts using them.
        self.update_interval = MISSING_ZONE_SCAN_INTERVAL

    def _handle_pcs_unavailable(self) -> None:
        """Stop retrying PCS access that only the user can grant.

        Reading Reminders needs Protected Cloud Storage access, which Apple
        only grants after the owner approves a prompt on a trusted device.
        Retrying sends that prompt again, so pause polling and leave the retry
        to a reload once the user has approved access.
        """
        if not self._pcs_unavailable:
            self._pcs_unavailable = True
            _LOGGER.warning(
                "Access to iCloud Reminders for '%s' was not granted; approve "
                "web access to iCloud data on an Apple device and reload the "
                "integration to update the to-do lists",
                self._username,
            )
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"pcs_access_{self._entry.entry_id}",
                is_fixable=False,
                severity=IssueSeverity.WARNING,
                translation_key="pcs_access",
                translation_placeholders={"username": self._username},
            )
        self.update_interval = None

    def _handle_available(self) -> None:
        """Return to normal polling after a successful fetch."""
        if not self._zone_missing and not self._pcs_unavailable:
            return
        self._zone_missing = False
        if self._pcs_unavailable:
            self._pcs_unavailable = False
            ir.async_delete_issue(
                self.hass, DOMAIN, f"pcs_access_{self._entry.entry_id}"
            )
        self.update_interval = REMINDERS_SCAN_INTERVAL

    def _warn_if_undecoded(self) -> None:
        """Warn once if reminders had to be left out because of encryption.

        With Advanced Data Protection enabled, CloudKit only returns readable
        content to a session holding a Protected Cloud Storage key. pyicloud
        requests one, but if a reminder still comes back undecoded it is
        skipped rather than shown as a placeholder, so say once why a list
        looks short.
        """
        if self._warned_undecoded or not self._skipped_undecoded:
            return

        self._warned_undecoded = True
        _LOGGER.warning(
            "Some reminders could not be decrypted and have been left out of "
            "the to-do lists"
        )


def _live_lists(service: RemindersService) -> list[tuple[str, str]]:
    """Return the ``(list_id, name)`` pairs that should become todo entities.

    ``lists()`` yields every List record in the CloudKit zone, which includes
    groups: a folder holding other lists rather than reminders. A group and a
    list inside it can share a name, so leaving groups in shows that name
    twice, once as a permanently empty list.

    Deleted lists leave tombstones that still carry the list's name while
    holding no reminders. Sharing a list replaces its record, so every shared
    list leaves one behind: leaving them in showed a second, always empty,
    entity next to the live list.
    """
    return [
        (reminder_list.id, reminder_list.title)
        for reminder_list in service.lists()
        if not reminder_list.is_group and not reminder_list.deleted
    ]


def _as_reminder(reminder) -> IcloudReminder:
    """Convert a pyicloud reminder into the coordinator's model."""
    due = reminder.due_date
    if due is not None and reminder.all_day and isinstance(due, datetime):
        due = due.date()

    return IcloudReminder(
        uid=reminder.id,
        summary=reminder.title,
        description=reminder.desc or None,
        due=due,
        completed=reminder.completed,
        completed_at=reminder.completed_date,
        parent_uid=reminder.parent_reminder_id,
    )


@dataclass(slots=True)
class IcloudStorageData:
    """A snapshot of iCloud storage usage in bytes."""

    total: int
    used: int
    media: dict[str, int | None]
    labels: dict[str, str]

    @property
    def free(self) -> int:
        """Return remaining storage."""
        return self.total - self.used

    @property
    def percentage(self) -> float | None:
        """Return utilization when capacity is greater than zero."""
        if not self.total:
            return None
        return self.used / self.total * 100


class IcloudStorageCoordinator(DataUpdateCoordinator[IcloudStorageData]):
    """Fetch account storage independently of device location updates."""

    def __init__(self, hass: HomeAssistant, entry: IcloudConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} storage",
            update_interval=timedelta(hours=1),
            always_update=False,
        )
        self.account = entry.runtime_data

    def _fetch(self) -> IcloudStorageData:
        """Fetch a fresh storage snapshot in the executor."""
        if (api := self.account.api) is None:
            raise UpdateFailed("iCloud account is not authenticated")
        storage = api.account.refresh_storage()
        return IcloudStorageData(
            total=storage.usage.total_storage_in_bytes,
            used=storage.usage.used_storage_in_bytes,
            media={
                key: media.usage_data.get("usageInBytes")
                for key, media in storage.usages_by_media.items()
            },
            labels={
                key: media.usage_data.get("displayLabel") or key
                for key, media in storage.usages_by_media.items()
            },
        )

    @override
    async def _async_update_data(self) -> IcloudStorageData:
        """Fetch storage without affecting the other iCloud platforms."""
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                return await self.hass.async_add_executor_job(self._fetch)
        except (KeyError, PyiCloudException, RequestException, ValueError) as err:
            raise UpdateFailed(f"Error fetching storage: {err}") from err
        except TimeoutError as err:
            raise UpdateFailed("Timed out fetching storage") from err
