"""Tests for the iCloud to-do platform."""

import asyncio
from datetime import UTC, date, datetime
import logging
import threading
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from pyicloud.services.reminders.client import RemindersApiError
import pytest
from pytest_homeassistant.common import (
    AsyncMock,
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.icloud.const import CONF_INCLUDE_COMPLETED, DOMAIN
from homeassistant.components.icloud.coordinator import (
    MISSING_ZONE_SCAN_INTERVAL,
    REMINDERS_SCAN_INTERVAL,
    UNDECODED_TITLE,
    _is_zone_not_found_error,
)
from homeassistant.components.todo import (
    DOMAIN as TODO_DOMAIN,
    TodoServiceArgument,
    TodoServices,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

ENTITY_ID = "todo.test_icloud_account_groceries"


def _reminder(
    uid: str,
    title: str,
    *,
    completed: bool = False,
    parent: str | None = None,
    due: datetime | None = None,
    desc: str = "",
) -> MagicMock:
    """Build a mock pyicloud reminder."""
    reminder = MagicMock()
    reminder.id = uid
    reminder.title = title
    reminder.desc = desc
    reminder.due_date = due
    reminder.all_day = False
    reminder.completed = completed
    reminder.completed_date = datetime(2024, 1, 2, 3, 4) if completed else None
    reminder.parent_reminder_id = parent
    reminder.deleted = False
    return reminder


def _list(
    list_id: str, title: str, *, is_group: bool = False, deleted: bool = False
) -> MagicMock:
    """Build a mock pyicloud reminder list."""
    reminder_list = MagicMock()
    reminder_list.id = list_id
    reminder_list.title = title
    reminder_list.is_group = is_group
    reminder_list.deleted = deleted
    return reminder_list


def _zone_not_found_error() -> RemindersApiError:
    """Build the error pyicloud raises when the Reminders zone is missing."""
    return RemindersApiError(
        "Zone changes failed: ZONE_NOT_FOUND (Zone does not exist)",
        payload={
            "zones": [
                {
                    "zoneID": {"zoneName": "Reminders", "owner": "_defaultOwner"},
                    "serverErrorCode": "ZONE_NOT_FOUND",
                    "reason": "Zone does not exist",
                }
            ]
        },
    )


@pytest.fixture(name="reminders")
def mock_reminders(icloud_client: AsyncMock) -> MagicMock:
    """Mock the reminders service with one list."""
    service = icloud_client.api.reminders
    service.lists.return_value = [_list("list1", "Groceries")]
    service.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Milk"),
            _reminder("r2", "Bread", completed=True),
        ]
    )
    service.create.return_value = _reminder("r3", "Eggs")
    return service


async def _summaries(hass: HomeAssistant) -> list[str]:
    """Return the summaries the to-do entity currently shows."""
    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {ATTR_ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    return [item["summary"] for item in result[ENTITY_ID]["items"]]


async def _setup(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the config entry with only the to-do platform loaded."""
    config_entry.add_to_hass(hass)
    with patch("homeassistant.components.icloud.PLATFORMS", [Platform.TODO]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        # The first fetch runs as a background task of the config entry.
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test that a reminder list becomes a to-do entity with its items."""
    await _setup(hass, config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, config_entry.entry_id)


async def test_completed_reminders_excluded_by_default(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that completed reminders are not downloaded by default.

    Fetching every completed reminder ever made means paging through years of
    CloudKit records on each refresh, which is what made setup hang on large
    accounts.
    """
    await _setup(hass, config_entry)

    assert reminders.list_reminders.call_args.kwargs["include_completed"] is False


async def test_include_completed_option(
    hass: HomeAssistant, reminders: MagicMock
) -> None:
    """Test that the option brings completed reminders back."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="test_account_id",
        title="Test iCloud Account",
        data={
            "username": "test_user",
            "password": "test_pass",
            "with_family": False,
            "max_interval": 0,
            "gps_accuracy_threshold": 0,
        },
        options={CONF_INCLUDE_COMPLETED: True},
    )
    await _setup(hass, config_entry)

    assert reminders.list_reminders.call_args.kwargs["include_completed"] is True


async def test_groups_skipped(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that reminder groups do not become entities.

    A group and a list inside it can share a name, which would otherwise
    create two identically named entities, one of them always empty.
    """
    reminders.lists.return_value = [
        _list("list1", "Groceries"),
        _list("list2", "Family", is_group=True),
    ]

    await _setup(hass, config_entry)

    assert hass.states.get(ENTITY_ID) is not None
    assert hass.states.get("todo.test_icloud_account_family") is None


async def test_deleted_lists_skipped(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that a deleted list's tombstone does not become an entity.

    Sharing a list replaces its record, so every shared list leaves a
    tombstone behind. Both records keep the list's name, so the tombstone
    showed the shared list twice, once live and once always empty.
    """
    reminders.lists.return_value = [
        _list("list1", "Groceries"),
        _list("list2", "Groceries", deleted=True),
    ]

    await _setup(hass, config_entry)

    entities = er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)
    assert [entity.entity_id for entity in entities] == [ENTITY_ID]


async def test_list_entity_removed_when_list_disappears(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test that the entity of a list iCloud no longer returns is removed.

    The duplicate of a shared list is registered as an ordinary entity, so
    dropping it from the fetch has to remove that entity rather than leave an
    unavailable empty list behind.
    """
    reminders.lists.return_value = [
        _list("list1", "Groceries"),
        _list("list2", "Family"),
    ]
    await _setup(hass, config_entry)
    assert hass.states.get("todo.test_icloud_account_family") is not None

    reminders.lists.return_value = [_list("list1", "Groceries")]
    freezer.tick(REMINDERS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # The scheduled refresh runs as a background task of the config entry.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("todo.test_icloud_account_family") is None
    assert (
        entity_registry.async_get_entity_id(
            TODO_DOMAIN, DOMAIN, "test_account_id_list2"
        )
        is None
    )


async def test_subtasks_follow_their_parent(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a subtask is ordered directly after its parent."""
    reminders.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Child", parent="r2"),
            _reminder("r2", "Parent"),
            _reminder("r3", "Other"),
        ]
    )

    await _setup(hass, config_entry)

    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    summaries = [item["summary"] for item in result[ENTITY_ID]["items"]]
    assert summaries == ["Parent", "Child", "Other"]


async def test_create_item(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test creating a reminder."""
    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TodoServiceArgument.ITEM: "Eggs",
            TodoServiceArgument.DUE_DATE: date(2024, 5, 1),
            TodoServiceArgument.DESCRIPTION: "a dozen",
        },
        blocking=True,
    )

    reminders.create.assert_called_once_with(
        list_id="list1",
        title="Eggs",
        desc="a dozen",
        due_date=datetime(2024, 5, 1),
        all_day=True,
        time_zone=None,
    )


async def test_update_item(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test renaming and completing a reminder."""
    existing = _reminder("r1", "Milk")
    reminders.get.return_value = existing

    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TodoServiceArgument.ITEM: "Milk",
            TodoServiceArgument.RENAME: "Oat milk",
            TodoServiceArgument.STATUS: "completed",
        },
        blocking=True,
    )

    assert existing.title == "Oat milk"
    assert existing.completed is True
    reminders.update.assert_called_once_with(existing)


async def test_delete_item(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test deleting a reminder."""
    existing = _reminder("r1", "Milk")
    reminders.get.return_value = existing

    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.REMOVE_ITEM,
        {TargetKey.ENTITY_ID: ENTITY_ID, TodoServiceArgument.ITEM: "Milk"},
        blocking=True,
    )

    reminders.delete.assert_called_once_with(existing)


async def test_partial_delete_still_refreshes(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a batch failing halfway still refreshes the list.

    The reminders deleted before the failure are already gone in iCloud, so
    leaving them on screen until the next poll would be wrong.
    """
    reminders.list_reminders.return_value = MagicMock(
        reminders=[_reminder("r1", "Milk"), _reminder("r2", "Eggs")]
    )
    reminders.delete.side_effect = [None, RemindersApiError("boom")]

    await _setup(hass, config_entry)
    before = reminders.list_reminders.call_count

    with pytest.raises(HomeAssistantError, match="Error updating reminders"):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.REMOVE_ITEM,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                TodoServiceArgument.ITEM: ["Milk", "Eggs"],
            },
            blocking=True,
        )
    # The refresh runs as a background task of the config entry.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert reminders.delete.call_count == 2
    assert reminders.list_reminders.call_count > before


async def test_change_does_not_wait_for_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a change returns before the list has refreshed.

    Listing every reminder list can take tens of seconds on a large account,
    and voice assistants hold their reply until the action returns.
    """
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.reminders_coordinator
    release = asyncio.Event()
    refresh = AsyncMock(side_effect=release.wait)

    with patch.object(coordinator, "async_request_refresh", refresh):
        async with asyncio.timeout(1):
            await hass.services.async_call(
                TODO_DOMAIN,
                TodoServices.ADD_ITEM,
                {ATTR_ENTITY_ID: ENTITY_ID, ATTR_ITEM: "Eggs"},
                blocking=True,
            )

        reminders.create.assert_called_once()
        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    refresh.assert_awaited_once()


async def test_created_item_shown_before_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a new reminder is listed without waiting for the refresh."""
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.reminders_coordinator

    with patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.ADD_ITEM,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_ITEM: "Eggs"},
            blocking=True,
        )

        assert await _summaries(hass) == ["Milk", "Bread", "Eggs"]


async def test_sequential_updates_keep_confirmed_values(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a second update before the refresh keeps the first one.

    The to-do services fill fields an update leaves out from the item the
    entity shows, so a stale item would write the old description back.
    """
    existing = _reminder("r1", "Milk")
    reminders.get.return_value = existing
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.reminders_coordinator

    with patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {
                ATTR_ENTITY_ID: ENTITY_ID,
                ATTR_ITEM: "Milk",
                ATTR_DESCRIPTION: "Two litres",
            },
            blocking=True,
        )
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_ITEM: "r1", ATTR_STATUS: "completed"},
            blocking=True,
        )

    assert existing.desc == "Two litres"
    assert existing.completed is True
    assert reminders.update.call_count == 2


async def test_partial_delete_shown_before_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that reminders deleted before a failure leave the list at once."""
    reminders.list_reminders.return_value = MagicMock(
        reminders=[_reminder("r1", "Milk"), _reminder("r2", "Eggs")]
    )
    reminders.get.side_effect = lambda uid: _reminder(uid, uid)
    reminders.delete.side_effect = [None, RemindersApiError("boom")]
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.reminders_coordinator

    with patch.object(coordinator, "async_request_refresh", AsyncMock()):
        with pytest.raises(HomeAssistantError, match="Error updating reminders"):
            await hass.services.async_call(
                TODO_DOMAIN,
                TodoServices.REMOVE_ITEM,
                {ATTR_ENTITY_ID: ENTITY_ID, ATTR_ITEM: ["Milk", "Eggs"]},
                blocking=True,
            )

        assert await _summaries(hass) == ["Eggs"]


async def test_refresh_started_before_change_does_not_undo_it(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a poll overlapping a write keeps it and fetches again.

    The refresh the write requests is mocked out, as the debouncer drops it
    when its timer ends while the poll still holds the lock.
    """
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.reminders_coordinator

    started = threading.Event()
    release = threading.Event()
    follow_up_started = threading.Event()
    release_follow_up = threading.Event()
    stale = MagicMock(reminders=[_reminder("r1", "Milk")])
    fresh = MagicMock(
        reminders=[
            _reminder("r1", "Milk"),
            _reminder("r3", "Eggs"),
            _reminder("r4", "Tea"),
        ]
    )

    def _slow_list_reminders(**kwargs: object) -> MagicMock:
        if started.is_set():
            follow_up_started.set()
            release_follow_up.wait(5)
            return fresh
        started.set()
        release.wait(5)
        return stale

    reminders.list_reminders.side_effect = _slow_list_reminders
    freezer.tick(REMINDERS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    assert await hass.async_add_executor_job(started.wait, 5)

    with patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.ADD_ITEM,
            {ATTR_ENTITY_ID: ENTITY_ID, ATTR_ITEM: "Eggs"},
            blocking=True,
        )
        release.set()

        # The follow-up fetch only starts once the overlapping poll is done,
        # which kept the cache (with "Eggs") rather than its stale snapshot.
        assert await hass.async_add_executor_job(follow_up_started.wait, 5)
        assert await _summaries(hass) == ["Milk", "Bread", "Eggs"]

        release_follow_up.set()
        await hass.async_block_till_done(wait_background_tasks=True)

        assert await _summaries(hass) == ["Milk", "Eggs", "Tea"]


async def test_api_error_raises(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that an iCloud error surfaces as a Home Assistant error."""
    reminders.get.side_effect = RemindersApiError("boom")

    await _setup(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Error updating reminders"):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.REMOVE_ITEM,
            {TargetKey.ENTITY_ID: ENTITY_ID, TodoServiceArgument.ITEM: "Milk"},
            blocking=True,
        )


async def test_new_list_added_on_later_poll(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a list created after setup appears on a later refresh."""
    await _setup(hass, config_entry)
    assert hass.states.get("todo.test_icloud_account_travel") is None

    reminders.lists.return_value = [
        _list("list1", "Groceries"),
        _list("list2", "Travel"),
    ]
    freezer.tick(REMINDERS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # The scheduled refresh runs as a background task of the config entry.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("todo.test_icloud_account_travel") is not None


async def test_create_item_with_date_due(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a date-only due value is widened to a datetime.

    pyicloud reads tzinfo and timestamp() off the value it is given, so a
    plain date would raise AttributeError before reaching iCloud.
    """
    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TodoServiceArgument.ITEM: "Eggs",
            TodoServiceArgument.DUE_DATE: date(2024, 5, 1),
        },
        blocking=True,
    )

    assert reminders.create.call_args.kwargs["due_date"] == datetime(2024, 5, 1)
    assert reminders.create.call_args.kwargs["all_day"] is True


async def test_update_item_with_datetime_due(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a timed due value clears the all-day flag."""
    await hass.config.async_set_time_zone("UTC")
    existing = _reminder("r1", "Milk", due=datetime(2024, 5, 1, 9, 30, tzinfo=UTC))
    existing.all_day = True
    existing.time_zone = "America/New_York"
    reminders.get.return_value = existing
    reminders.list_reminders.return_value = MagicMock(reminders=[existing])

    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TodoServiceArgument.ITEM: "Milk",
            TodoServiceArgument.DUE_DATETIME: datetime(2024, 5, 1, 9, 30),
        },
        blocking=True,
    )

    assert existing.all_day is False
    # Home Assistant hands the platform a timezone-aware value.
    assert existing.due_date.tzinfo is not None
    assert existing.due_date.replace(tzinfo=None) == datetime(2024, 5, 1, 9, 30)
    assert existing.time_zone == "UTC"


@pytest.mark.parametrize(
    ("due_data", "expected_due", "all_day", "time_zone"),
    [
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: "2026-10-09T13:50:00+02:00"},
            datetime(2026, 10, 9, 11, 50, tzinfo=UTC),
            False,
            "Europe/Paris",
            id="summer",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: "2026-12-09T13:50:00+01:00"},
            datetime(2026, 12, 9, 12, 50, tzinfo=UTC),
            False,
            "Europe/Paris",
            id="winter",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: "2026-10-08T23:50:00Z"},
            datetime(2026, 10, 8, 23, 50, tzinfo=UTC),
            False,
            "Europe/Paris",
            id="utc-previous-day",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATE: "2026-10-09"},
            datetime(2026, 10, 9),
            True,
            None,
            id="all-day",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: None},
            None,
            False,
            None,
            id="no-due-date",
        ),
    ],
)
async def test_item_due_time_zone(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    due_data: dict[str, str | None],
    expected_due: datetime | None,
    all_day: bool,
    time_zone: str | None,
) -> None:
    """Test that writes pair due timestamps with the Home Assistant time zone."""
    await hass.config.async_set_time_zone("Europe/Paris")
    existing = _reminder("r1", "Milk", due=datetime(2026, 10, 1, tzinfo=UTC))
    existing.time_zone = "America/New_York"
    reminders.get.return_value = existing
    reminders.list_reminders.return_value = MagicMock(reminders=[existing])
    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TargetKey.ENTITY_ID: ENTITY_ID, TodoServiceArgument.ITEM: "Eggs", **due_data},
        blocking=True,
    )

    reminders.create.assert_called_once_with(
        list_id="list1",
        title="Eggs",
        desc="",
        due_date=expected_due,
        all_day=all_day,
        time_zone=time_zone,
    )

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TargetKey.ENTITY_ID: ENTITY_ID, TodoServiceArgument.ITEM: "Milk", **due_data},
        blocking=True,
    )

    reminders.update.assert_called_once_with(existing)
    assert existing.due_date == expected_due
    assert existing.all_day is all_day
    assert existing.time_zone == time_zone


@pytest.mark.parametrize(
    ("update_data", "due"),
    [
        pytest.param(
            {TodoServiceArgument.RENAME: "Oat milk"},
            datetime(2026, 10, 9, 11, 50, tzinfo=UTC),
            id="rename",
        ),
        pytest.param(
            {TodoServiceArgument.STATUS: "completed"},
            datetime(2026, 10, 9, 11, 50, tzinfo=UTC),
            id="status",
        ),
        pytest.param(
            {TodoServiceArgument.DESCRIPTION: "One bottle"},
            datetime(2026, 10, 9, 11, 50, tzinfo=UTC),
            id="description",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: "2026-10-09T13:50:00+02:00"},
            datetime(2026, 10, 9, 11, 50, tzinfo=UTC),
            id="same-instant-different-offset",
        ),
        pytest.param(
            {TodoServiceArgument.DUE_DATETIME: "2026-10-25T02:30:00+01:00"},
            datetime(2026, 10, 25, 1, 30, tzinfo=UTC),
            id="same-instant-dst-fallback",
        ),
    ],
)
@pytest.mark.parametrize(
    ("time_zone", "expected_time_zone"),
    [
        pytest.param("America/New_York", "America/New_York", id="preserve-zone"),
        pytest.param(None, None, id="missing-zone"),
    ],
)
async def test_update_item_with_unchanged_due_time_zone(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    update_data: dict[str, str],
    due: datetime,
    time_zone: str | None,
    expected_time_zone: str | None,
) -> None:
    """Test unchanged due values retain their original datetime and time zone."""
    await hass.config.async_set_time_zone("Europe/Paris")
    existing = _reminder("r1", "Milk", due=due)
    existing.time_zone = time_zone
    reminders.get.return_value = existing
    reminders.list_reminders.return_value = MagicMock(reminders=[existing])
    await _setup(hass, config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {
            TargetKey.ENTITY_ID: ENTITY_ID,
            TodoServiceArgument.ITEM: "Milk",
            **update_data,
        },
        blocking=True,
    )

    reminders.update.assert_called_once_with(existing)
    assert existing.due_date == due
    assert existing.due_date.tzinfo is UTC
    assert existing.all_day is False
    assert existing.time_zone == expected_time_zone


async def test_nested_subtasks_follow_their_parent(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a grandchild stays with its parent rather than sorting last."""
    reminders.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Grandchild", parent="r2"),
            _reminder("r2", "Child", parent="r3"),
            _reminder("r3", "Parent"),
            _reminder("r4", "Other"),
        ]
    )

    await _setup(hass, config_entry)

    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    summaries = [item["summary"] for item in result[ENTITY_ID]["items"]]
    assert summaries == ["Parent", "Child", "Grandchild", "Other"]


async def test_orphaned_subtask_is_kept(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a subtask whose parent is absent is still listed.

    The parent may live in another list, so the subtask has no anchor here.
    It must still appear, and must not spin the ordering loop.
    """
    reminders.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Top level"),
            _reminder("r2", "Orphan", parent="missing"),
            _reminder("r3", "Orphan child", parent="r2"),
        ]
    )

    await _setup(hass, config_entry)

    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    summaries = [item["summary"] for item in result[ENTITY_ID]["items"]]
    assert summaries == ["Top level", "Orphan", "Orphan child"]


async def test_orphan_parent_returned_after_its_child(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that an orphan still comes before its own child.

    iCloud gives no ordering guarantee, so the child of a subtask whose parent
    is missing can arrive first. The subtask is the root of what is present.
    """
    reminders.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Grandchild", parent="r2"),
            _reminder("r2", "Child", parent="missing"),
        ]
    )

    await _setup(hass, config_entry)

    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    summaries = [item["summary"] for item in result[ENTITY_ID]["items"]]
    assert summaries == ["Child", "Grandchild"]


async def test_update_refused_when_title_undecrypted(
    hass: HomeAssistant,
    config_entry: MagicMock,
    reminders: MagicMock,
) -> None:
    """Test that a reminder with an undecryptable title is not written back.

    pyicloud's update() rewrites TitleDocument and NotesDocument
    unconditionally, so persisting the placeholder would destroy the real
    title and blank the notes.
    """
    existing = _reminder("r1", UNDECODED_TITLE)
    reminders.get.return_value = existing

    await _setup(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="could not be decrypted"):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {
                TargetKey.ENTITY_ID: ENTITY_ID,
                TodoServiceArgument.ITEM: "Milk",
                TodoServiceArgument.STATUS: "completed",
            },
            blocking=True,
        )

    reminders.update.assert_not_called()


async def test_missing_reminder_raises_service_error(
    hass: HomeAssistant,
    config_entry: MagicMock,
    reminders: MagicMock,
) -> None:
    """Test that a reminder deleted elsewhere surfaces as a service error."""
    reminders.get.side_effect = LookupError("Reminder not found: r1")

    await _setup(hass, config_entry)

    with pytest.raises(HomeAssistantError, match="Error updating reminders"):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.REMOVE_ITEM,
            {TargetKey.ENTITY_ID: ENTITY_ID, TodoServiceArgument.ITEM: "Milk"},
            blocking=True,
        )


async def test_undecryptable_reminders_are_left_out(
    hass: HomeAssistant,
    config_entry: MagicMock,
    reminders: MagicMock,
) -> None:
    """Test that reminders which cannot be decrypted are skipped.

    On an Advanced Data Protection account pyicloud returns a placeholder
    title and no notes, which is worse than useless in a to-do list, and
    writing such a reminder back would destroy its real content.
    """
    reminders.list_reminders.return_value = MagicMock(
        reminders=[
            _reminder("r1", "Milk"),
            _reminder("r2", UNDECODED_TITLE),
        ]
    )

    await _setup(hass, config_entry)

    items = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    summaries = [item["summary"] for item in items[ENTITY_ID]["items"]]
    assert summaries == ["Milk"]


async def test_warns_once_when_titles_undecrypted(
    hass: HomeAssistant,
    config_entry: MagicMock,
    reminders: MagicMock,
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that encrypted reminders are explained once, not on every poll."""
    reminders.list_reminders.return_value = MagicMock(
        reminders=[_reminder("r1", UNDECODED_TITLE)]
    )

    await _setup(hass, config_entry)
    assert "could not be decrypted" in caplog.text

    caplog.clear()
    freezer.tick(REMINDERS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    # The scheduled refresh runs as a background task of the config entry.
    await hass.async_block_till_done(wait_background_tasks=True)

    assert "could not be decrypted" not in caplog.text


async def test_entry_loads_when_reminders_fail(
    hass: HomeAssistant,
    config_entry: MagicMock,
    reminders: MagicMock,
) -> None:
    """Test that a Reminders outage does not stop the entry loading.

    The coordinator is refreshed before the platforms are forwarded, but
    without raising: the rest of the integration, and the reauth flow for a
    failed login, must keep working regardless of Reminders.
    """
    reminders.lists.side_effect = RemindersApiError("boom")

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None


async def test_zone_not_found_is_tolerated(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that an account with no Reminders zone is not an error.

    The account has simply never used Reminders, so there is nothing to
    fetch and nothing to repair: the entry loads without to-do entities
    and the state is reported once at info level.
    """
    caplog.set_level(logging.INFO)
    reminders.lists.side_effect = _zone_not_found_error()

    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get(ENTITY_ID) is None
    assert "Error fetching" not in caplog.text
    assert "has no Reminders data" in caplog.text


async def test_zone_not_found_logged_once(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that the missing zone is reported once, not on every poll."""
    caplog.set_level(logging.INFO)
    reminders.lists.side_effect = _zone_not_found_error()

    await _setup(hass, config_entry)
    assert caplog.text.count("has no Reminders data") == 1

    freezer.tick(MISSING_ZONE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert caplog.text.count("has no Reminders data") == 1


async def test_zone_not_found_backs_off_polling(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
) -> None:
    """Test that a missing zone slows the polls down instead of failing."""
    reminders.lists.side_effect = _zone_not_found_error()

    await _setup(hass, config_entry)

    coordinator = config_entry.runtime_data.reminders_coordinator
    assert coordinator is not None
    assert coordinator.update_interval == MISSING_ZONE_SCAN_INTERVAL


async def test_zone_not_found_recovers(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that lists appear by themselves once Reminders is enabled."""
    reminders.lists.side_effect = _zone_not_found_error()

    await _setup(hass, config_entry)
    assert hass.states.get(ENTITY_ID) is None

    reminders.lists.side_effect = None
    freezer.tick(MISSING_ZONE_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator = config_entry.runtime_data.reminders_coordinator
    assert coordinator is not None
    assert coordinator.update_interval == REMINDERS_SCAN_INTERVAL
    assert hass.states.get(ENTITY_ID) is not None


async def test_zone_not_found_keeps_existing_entities(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    reminders: MagicMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that a missing zone never removes lists that already exist."""
    await _setup(hass, config_entry)
    assert hass.states.get(ENTITY_ID) is not None

    reminders.lists.side_effect = _zone_not_found_error()
    freezer.tick(REMINDERS_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entity_registry.async_get_entity_id(
        TODO_DOMAIN, DOMAIN, f"{config_entry.unique_id}_list1"
    )
    assert hass.states.get(ENTITY_ID) is not None

    items = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
        return_response=True,
    )
    assert [item["summary"] for item in items[ENTITY_ID]["items"]] == [
        "Milk",
        "Bread",
    ]


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        pytest.param(
            RemindersApiError(
                "Zone changes failed: ZONE_NOT_FOUND (Zone does not exist)",
                payload={
                    "zones": [
                        {
                            "zoneID": {"zoneName": "Reminders"},
                            "serverErrorCode": "ZONE_NOT_FOUND",
                            "reason": "Zone does not exist",
                        }
                    ]
                },
            ),
            True,
            id="zone_not_found",
        ),
        pytest.param(
            RemindersApiError(
                "Zone changes failed: THROTTLED",
                payload={"zones": [{"serverErrorCode": "THROTTLED"}]},
            ),
            False,
            id="other_zone_error",
        ),
        pytest.param(
            RemindersApiError("HTTP 429: rate limited", payload={"retry_after": 30}),
            False,
            id="rate_limited",
        ),
        pytest.param(
            RemindersApiError(
                "Fetch reminder lists failed for 1 record(s)",
                payload=[{"recordName": "r1", "serverErrorCode": "BAD_REQUEST"}],
            ),
            False,
            id="record_errors",
        ),
        pytest.param(RemindersApiError("no payload"), False, id="none_payload"),
        pytest.param(LookupError("gone"), False, id="no_payload_attribute"),
    ],
)
def test_zone_not_found_payload_detection(err: Exception, expected: bool) -> None:
    """Test that only the zone-not-found payload is reclassified."""
    assert _is_zone_not_found_error(err) is expected
