"""CalDAV todo platform."""

import asyncio
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from functools import partial
import logging
from typing import Any, NamedTuple, cast, override

from caldav.calendarobjectresource import CalendarObjectResource, Todo
from caldav.collection import Calendar, SynchronizableCalendarObjectCollection
from caldav.lib import vcal
from caldav.lib.error import (
    ConsistencyError,
    DAVError,
    ETagMismatchError,
    NotFoundError,
    ScheduleTagMismatchError,
)
from caldav.lib.http_sync import requests as caldav_requests
import icalendar

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import CalDavConfigEntry
from .api import calendars_supporting, get_attr_value
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(minutes=15)
# A restored server may report no changes for a sync token it never issued
MAX_SKIPPED_UPDATES = 3
# Nextcloud Tasks and Tasks.org count X-APPLE-SORT-ORDER in seconds from 2001
SORT_ORDER_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
SORT_ORDER_GAP = 1024

SUPPORTED_COMPONENT = "VTODO"
TODO_STATUS_MAP = {
    "NEEDS-ACTION": TodoItemStatus.NEEDS_ACTION,
    "IN-PROCESS": TodoItemStatus.NEEDS_ACTION,
    "COMPLETED": TodoItemStatus.COMPLETED,
    "CANCELLED": TodoItemStatus.COMPLETED,
}
TODO_STATUS_MAP_INV: dict[TodoItemStatus, str] = {
    TodoItemStatus.NEEDS_ACTION: "NEEDS-ACTION",
    TodoItemStatus.COMPLETED: "COMPLETED",
}
WRITTEN_PROPERTIES = (
    "SUMMARY",
    "STATUS",
    "COMPLETED",
    "DUE",
    "DURATION",
    "DESCRIPTION",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CalDavConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the CalDav todo platform for a config entry."""
    calendars = calendars_supporting(entry.runtime_data.calendars, SUPPORTED_COMPONENT)
    async_add_entities(
        (
            WebDavTodoListEntity(
                calendar,
                calendar_name,
                entry.entry_id,
            )
            for calendar, calendar_name in calendars
        ),
        True,
    )


def _get_changes(calendar: Calendar, sync_token: str | None) -> tuple[bool, str | None]:
    """Return whether a calendar changed since the sync token, and the new token.

    A failed sync-collection report (RFC 6578) counts as changed.
    """
    try:
        changes = cast(
            SynchronizableCalendarObjectCollection,
            calendar.get_objects_by_sync_token(sync_token, disable_fallback=True),
        )
    except (caldav_requests.exceptions.RequestException, DAVError) as err:
        _LOGGER.debug("Cannot read the changes, reading all items: %s", err)
        return True, None
    # A token with second precision can stay the same, but the change is listed
    changed = sync_token is None or changes.sync_token != sync_token or len(changes) > 0
    return changed, changes.sync_token


class _SortedTodo(NamedTuple):
    """A todo with its position in the list."""

    resource: CalendarObjectResource
    data: str
    item: TodoItem
    position: int


def _get_todos(calendar: Calendar) -> list[_SortedTodo]:
    """Fetch and parse todo items, in list order."""
    results = cast(
        list[CalendarObjectResource],
        calendar.search(todo=True, include_completed=True),
    )
    todos = []
    for resource in results:
        data = resource.data
        if (todo_item := _todo_item(resource)) is not None:
            position = _sort_position(resource.vobject_instance.vtodo)
            todos.append(_SortedTodo(resource, data, todo_item, position))
    return sorted(todos, key=lambda todo: todo.position)


def _strong_etag(todo: CalendarObjectResource) -> str | None:
    """Return the ETag of a todo, None if it is weak."""
    # If-Match never matches a weak ETag (RFC 9110 section 13.1.1)
    if (etag := todo.etag) and not etag.startswith("W/"):
        return etag
    return None


# RFC 5545 section 3.3.11 allows no control characters in TEXT but HTAB and line breaks
_NOT_IN_TEXT = dict.fromkeys([*range(0x09), *range(0x0B, 0x20), 0x7F])


def _text(value: str) -> str:
    """Return a text as an iCalendar TEXT value can hold it."""
    return value.replace("\r\n", "\n").replace("\r", "\n").translate(_NOT_IN_TEXT)


def _comparable(value: Any) -> Any:
    """Return a property value to compare, a text with its parameters."""
    # icalendar compares a text without its parameters
    if isinstance(value, icalendar.vText):
        return value, value.params
    return value


def _written_values(data: str) -> dict[Any, list[Any]]:
    """Return the values of the properties an update writes, by occurrence in order."""
    return {
        todo.get("RECURRENCE-ID"): [
            _comparable(todo.get(name)) for name in WRITTEN_PROPERTIES
        ]
        for todo in icalendar.Calendar.from_ical(data).walk("VTODO")
    }


def _written_values_changed(shown: list[str], todos: list[Todo]) -> bool:
    """Return whether a property an update writes changed in any of the todos.

    The list is read with vobject, which reads some data icalendar can't. Such
    a todo counts as changed if its data differs.
    """
    for data, todo in zip(shown, todos, strict=True):
        if data == todo.data:
            continue
        try:
            shown_values = _written_values(data)
            values = _written_values(todo.data)
        except ValueError:
            return True
        if shown_values != values:
            return True
    return False


def _prepare_update(shown: str, todo: Todo) -> bool:
    """Return whether no property an update writes changed in the todo.

    If none did and icalendar can read the todo, the occurrence the list
    shows is moved to the front, where the update writes. A todo icalendar
    can't read counts as changed if its data differs, else it raises the error
    for an unreadable item.
    """
    try:
        shown_values = _written_values(shown)
        values = _written_values(todo.data)
    except ValueError as err:
        if shown == todo.data:
            raise _unreadable_error() from err
        return False
    if shown_values != values:
        return False
    # vobject, which the list is read with, shows the first occurrence
    _shown_first(next(iter(shown_values)), todo)
    return True


def _shown_first(shown_id: Any, todo: Todo) -> None:
    """Move the occurrence with this RECURRENCE-ID to the front."""
    components = todo.icalendar_instance.subcomponents
    indexes = [
        index
        for index, component in enumerate(components)
        if isinstance(component, icalendar.Todo)
    ]
    for index in indexes:
        if components[index].get("RECURRENCE-ID") == shown_id:
            components.insert(indexes[0], components.pop(index))
            return


def _save_todo(todo: Todo) -> tuple[str, TodoItem | None]:
    """Save a todo, and return its data as caldav reads it and its item."""
    todo.save(
        no_create=True,
        obj_type="todo",
        only_this_recurrence=False,
        precondition="etag",
    )
    # caldav passes the data of every lookup through vcal.fix()
    return vcal.fix(todo.data), _todo_item(todo)


def _changed_elsewhere_error() -> HomeAssistantError:
    """Return the error for an item changed elsewhere."""
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="item_changed")


def _unreadable_error() -> HomeAssistantError:
    """Return the error for an item icalendar can't read."""
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="item_unreadable"
    )


def _sort_position(todo: Any) -> int:
    """Return the position of a todo, its creation time if it has none."""
    if (sort_order := get_attr_value(todo, "x_apple_sort_order")) is not None:
        with suppress(ValueError):
            return int(sort_order)
    if isinstance(created := get_attr_value(todo, "created"), datetime):
        return _seconds_since_epoch(created)
    return 0


def _seconds_since_epoch(value: datetime) -> int:
    """Return a time as a position, one without a time zone as UTC."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int((value - SORT_ORDER_EPOCH).total_seconds())


def _set_position(todo: _SortedTodo, position: int) -> None:
    """Write a position into the todo as the server sent it, not as vobject parsed it.

    vobject drops what follows a comma in some values.
    """
    todo.resource.data = todo.data
    todo.resource.icalendar_component["X-APPLE-SORT-ORDER"] = str(position)


def _move_todo(
    calendar: Calendar, uid: str, previous_uid: str | None
) -> tuple[list[TodoItem], list[CalendarObjectResource]]:
    """Give a todo a position behind another one.

    Returns the list as read, and the todos to save. The todo goes between its
    new neighbors with room left on both sides. Where they leave no room, it
    and the todos behind it are spread out up to the next todo with room, or
    at the end up to now, where new todos are added. The todos to save are
    returned from the back, so the moved todo takes its place once there is
    room.
    """
    todos = _get_todos(calendar)
    items = [todo.item for todo in todos]
    uids = [item.uid for item in items]
    for wanted in (uid, previous_uid):
        if wanted is not None and wanted not in uids:
            raise HomeAssistantError(f"Could not find To-do item {wanted}")
    moved = todos.pop(uids.index(uid))
    uids.remove(uid)
    todos.insert(0 if previous_uid is None else uids.index(previous_uid) + 1, moved)
    # Open and completed todos are ordered apart, as the to-do list card shows them
    group = [todo for todo in todos if todo.item.status == moved.item.status]
    index = group.index(moved)
    before = group[index - 1].position if index else None
    after = group[index + 1].position if index + 1 < len(group) else None
    if before is None:
        if after is None or moved.position < after:
            return items, []
        _set_position(moved, after - SORT_ORDER_GAP)
        return items, [moved.resource]
    if before < moved.position and (after is None or moved.position < after):
        return items, []
    spread = [moved]
    limit = _seconds_since_epoch(dt_util.utcnow())
    for todo in group[index + 1 :]:
        if todo.position - before > len(spread):
            limit = todo.position
            break
        spread.append(todo)
    step = max(1, min(SORT_ORDER_GAP, (limit - before) // (len(spread) + 1)))
    for count, todo in enumerate(spread, 1):
        _set_position(todo, before + step * count)
    return items, [todo.resource for todo in reversed(spread)]


def _save_todos(todos: list[CalendarObjectResource]) -> None:
    """Save todos in order, stopping at the first that fails."""
    for todo in todos:
        todo.save(increase_seqno=False, only_this_recurrence=False, precondition="etag")


def _todo_item(resource: CalendarObjectResource) -> TodoItem | None:
    """Convert a caldav Todo into a TodoItem."""
    if (
        not hasattr(resource.vobject_instance, "vtodo")
        or not (todo := resource.vobject_instance.vtodo)
        or (uid := get_attr_value(todo, "uid")) is None
        or (summary := get_attr_value(todo, "summary")) is None
    ):
        return None
    due: date | datetime | None = None
    if due_value := get_attr_value(todo, "due"):
        if isinstance(due_value, datetime):
            due = dt_util.as_local(due_value)
        elif isinstance(due_value, date):
            due = due_value
    status = TODO_STATUS_MAP.get(
        get_attr_value(todo, "status") or "",
        TodoItemStatus.NEEDS_ACTION,
    )
    completed: datetime | None = None
    if status == TodoItemStatus.COMPLETED and isinstance(
        completed_value := get_attr_value(todo, "completed"), datetime
    ):
        completed = dt_util.as_local(completed_value)
    return TodoItem(
        uid=uid,
        summary=summary,
        status=status,
        due=due,
        description=get_attr_value(todo, "description"),
        completed=completed,
    )


class WebDavTodoListEntity(TodoListEntity):
    """CalDAV To-do list entity."""

    _attr_has_entity_name = True
    _attr_supported_features = (
        TodoListEntityFeature.CREATE_TODO_ITEM
        | TodoListEntityFeature.UPDATE_TODO_ITEM
        | TodoListEntityFeature.DELETE_TODO_ITEM
        | TodoListEntityFeature.MOVE_TODO_ITEM
        | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
        | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
    )

    def __init__(
        self, calendar: Calendar, calendar_name: str | None, config_entry_id: str
    ) -> None:
        """Initialize WebDavTodoListEntity."""
        self._calendar = calendar
        self._attr_name = (calendar_name or "Unknown").capitalize()
        self._attr_unique_id = f"{config_entry_id}-{calendar.id}"
        self._sync_token: str | None = None
        self._shown: dict[str | None, str] = {}
        self._skips_left = 0
        self._writes = 0
        self._writes_seen = 0
        self._write_lock = asyncio.Lock()

    async def async_update(self) -> None:
        """Update To-do list entity state.

        A write during the update had its refresh dropped while this update
        ran, so another refresh follows once it is done, unless the full read
        came after the write. The items of a full read during a write may be
        from before the write and are not kept.
        """
        started = self._writes
        try:
            changed, sync_token = await self.hass.async_add_executor_job(
                _get_changes, self._calendar, self._sync_token
            )
            writes = self._writes
            if not changed and self._skips_left and writes == self._writes_seen:
                self._skips_left -= 1
                return
            todos = await self.hass.async_add_executor_job(_get_todos, self._calendar)
            todo_items = [todo.item for todo in todos]
            if not changed and todo_items != self._attr_todo_items:
                # The report missed a change
                sync_token = None
            if self._writes == writes:
                self._attr_todo_items = todo_items
                self._shown = {todo.item.uid: todo.data for todo in todos}
            self._sync_token = sync_token
            self._skips_left = MAX_SKIPPED_UPDATES
            self._writes_seen = writes
        finally:
            if self._writes > max(started, self._writes_seen):
                self.hass.async_create_task(
                    self.async_update_ha_state(force_refresh=True), eager_start=False
                )

    def _replace_listed(self, data: str, saved: TodoItem | None) -> None:
        """Show a todo as saved until the list is read again."""
        if saved is not None and self._attr_todo_items is not None:
            self._shown[saved.uid] = data
            self._attr_todo_items = [
                saved if item.uid == saved.uid else item
                for item in self._attr_todo_items
            ]

    def _read_again(self) -> None:
        """Read the list again, and drop the result of a read already running."""
        self._writes += 1
        self.hass.async_create_task(self.async_update_ha_state(force_refresh=True))

    @override
    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add an item to the To-do list."""
        item_data: dict[str, Any] = {"created": dt_util.utcnow()}
        if summary := item.summary:
            item_data["summary"] = _text(summary)
        if status := item.status:
            item_data["status"] = TODO_STATUS_MAP_INV.get(status, "NEEDS-ACTION")
        if due := item.due:
            item_data["due"] = due
        if description := _text(item.description or ""):
            item_data["description"] = description
        try:
            await self.hass.async_add_executor_job(
                partial(self._calendar.add_todo, **item_data),
            )
            self._writes += 1
            # refreshing async otherwise it would take too much time
            self.hass.async_create_task(self.async_update_ha_state(force_refresh=True))
        except (
            caldav_requests.exceptions.ConnectionError,
            caldav_requests.exceptions.Timeout,
            DAVError,
        ) as err:
            raise HomeAssistantError(f"CalDAV save error: {err}") from err

    @override
    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Update a To-do item."""
        uid: str = cast(str, item.uid)
        shown = self._shown[uid]
        async with self._write_lock:
            try:
                todo = cast(
                    Todo,
                    await self.hass.async_add_executor_job(
                        self._calendar.get_todo_by_uid, uid
                    ),
                )
            except NotFoundError as err:
                self._read_again()
                raise _changed_elsewhere_error() from err
            except ValueError as err:
                self._read_again()
                raise _unreadable_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                raise HomeAssistantError(f"CalDAV lookup error: {err}") from err
            if not await self.hass.async_add_executor_job(_prepare_update, shown, todo):
                self._read_again()
                raise _changed_elsewhere_error()
            vtodo = todo.icalendar_component
            vtodo["SUMMARY"] = _text(item.summary or "")
            if status := item.status:
                previous = TODO_STATUS_MAP.get(
                    vtodo.get("STATUS", ""), TodoItemStatus.NEEDS_ACTION
                )
                vtodo["STATUS"] = TODO_STATUS_MAP_INV.get(status, "NEEDS-ACTION")
                if status != TodoItemStatus.COMPLETED:
                    vtodo.pop("COMPLETED", None)
                elif previous != TodoItemStatus.COMPLETED:
                    vtodo.pop("COMPLETED", None)
                    vtodo.add("COMPLETED", dt_util.utcnow())
            if due := item.due:
                todo.set_due(due)
            else:
                vtodo.pop("DUE", None)
            if description := _text(item.description or ""):
                vtodo["DESCRIPTION"] = description
            else:
                vtodo.pop("DESCRIPTION", None)
            try:
                data, saved = await self.hass.async_add_executor_job(_save_todo, todo)
            # caldav looks the todo up again, which raises ConsistencyError if it is
            # gone by then and ValueError if icalendar can't read it
            except (
                ConsistencyError,
                ETagMismatchError,
                ScheduleTagMismatchError,
                ValueError,
            ) as err:
                self._read_again()
                raise _changed_elsewhere_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                # A save that failed may still have been applied
                self._read_again()
                raise HomeAssistantError(f"CalDAV save error: {err}") from err
            self._writes += 1
            self._replace_listed(data, saved)
            self.async_write_ha_state()
            # refreshing async otherwise it would take too much time
            self.hass.async_create_task(self.async_update_ha_state(force_refresh=True))

    @override
    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Delete To-do items."""
        uids = list(dict.fromkeys(uids))
        shown = [self._shown[uid] for uid in uids]
        async with self._write_lock:
            tasks = (
                self.hass.async_add_executor_job(self._calendar.get_todo_by_uid, uid)
                for uid in uids
            )

            try:
                items = cast(list[Todo], await asyncio.gather(*tasks))
            except NotFoundError as err:
                self._read_again()
                raise _changed_elsewhere_error() from err
            except ValueError as err:
                self._read_again()
                raise _unreadable_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                raise HomeAssistantError(f"CalDAV lookup error: {err}") from err
            if await self.hass.async_add_executor_job(
                _written_values_changed, shown, items
            ):
                self._read_again()
                raise _changed_elsewhere_error()

            deleted = 0

            def delete_items() -> None:
                """Delete the items one by one."""
                nonlocal deleted
                # Run serially as some CalDAV servers do not support concurrent changes
                for item in items:
                    item.delete(if_match=_strong_etag(item))
                    deleted += 1

            try:
                await self.hass.async_add_executor_job(delete_items)
            # caldav raises on a 404 only if the delete is conditional
            except (ETagMismatchError, NotFoundError) as err:
                self._read_again()
                raise _changed_elsewhere_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                raise HomeAssistantError(f"CalDAV delete error: {err}") from err
            finally:
                # A delete that fails part-way still changed the list
                self._writes += deleted
            # refreshing async otherwise it would take too much time
            self.hass.async_create_task(self.async_update_ha_state(force_refresh=True))

    @override
    async def async_move_todo_item(
        self, uid: str, previous_uid: str | None = None
    ) -> None:
        """Move a To-do item behind another one, or to the top.

        A list read for the move that is not the one shown, for example without
        an item deleted elsewhere, counts as changed, so the refresh reads it in
        full even if the sync report missed that change. An item the list shows
        that the server no longer has counts as changed elsewhere.
        """
        if uid == previous_uid:
            return
        listed = all(
            wanted is None or wanted in self._shown for wanted in (uid, previous_uid)
        )
        async with self._write_lock:
            try:
                items, todos = await self.hass.async_add_executor_job(
                    _move_todo, self._calendar, uid, previous_uid
                )
            except ValueError as err:
                self._read_again()
                raise _unreadable_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                raise HomeAssistantError(f"CalDAV lookup error: {err}") from err
            except HomeAssistantError as err:
                self._read_again()
                if listed:
                    raise _changed_elsewhere_error() from err
                raise
            if items != self._attr_todo_items:
                self._writes += 1
            try:
                await self.hass.async_add_executor_job(_save_todos, todos)
                if todos:
                    self._writes += 1
            except (ETagMismatchError, ScheduleTagMismatchError) as err:
                self._writes += 1
                raise _changed_elsewhere_error() from err
            except (
                caldav_requests.exceptions.ConnectionError,
                caldav_requests.exceptions.Timeout,
                DAVError,
            ) as err:
                # A save that failed may still have been applied
                self._writes += 1
                raise HomeAssistantError(f"CalDAV save error: {err}") from err
            finally:
                self.hass.async_create_task(
                    self.async_update_ha_state(force_refresh=True)
                )
