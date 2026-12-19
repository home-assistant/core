"""Tests for the todo integration."""

import asyncio
import contextlib
import copy
import dataclasses
import datetime as dt
from datetime import timedelta
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch
import zoneinfo

from freezegun.api import FrozenDateTimeFactory
import probatio
import pytest
from pytest_homeassistant.common import (
    async_fire_time_changed,
    import_and_test_deprecated_alias,
    import_and_test_deprecated_constant_enum,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import todo
from homeassistant.components.todo import (
    DOMAIN,
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
    TodoService,
    TodoServiceArgument,
    serialize_todo_item,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceNotSupported,
    ServiceValidationError,
)
from homeassistant.setup import async_setup_component

from . import MockTodoListEntity, create_mock_platform

TEST_TIMEZONE = zoneinfo.ZoneInfo("America/Regina")
TEST_OFFSET = "-06:00"

ITEM_1 = {
    "uid": "1",
    "summary": "Item #1",
    "status": "needs_action",
}
ITEM_2 = {
    "uid": "2",
    "summary": "Item #2",
    "status": "completed",
    "completed": f"2026-03-27T11:00:00{TEST_OFFSET}",
}


@pytest.fixture(name="subtask_entity")
def mock_subtask_entity(test_entity: TodoListEntity) -> TodoListEntity:
    """Fixture for an entity with subtask support where item #2 is a subtask."""
    assert test_entity._attr_supported_features is not None
    test_entity._attr_supported_features |= TodoListEntityFeature.SET_PARENT_ON_ITEM
    test_entity._attr_todo_items = [
        TodoItem(summary="Item #1", uid="1", status=TodoItemStatus.NEEDS_ACTION),
        TodoItem(
            summary="Item #2",
            uid="2",
            status=TodoItemStatus.NEEDS_ACTION,
            parent_uid="1",
        ),
        TodoItem(summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION),
    ]
    return test_entity


async def test_unload_entry(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test unloading a config entry with a todo entity."""

    config_entry = await create_mock_platform(hass, [test_entity])
    assert config_entry.state is ConfigEntryState.LOADED

    state = hass.states.get("todo.entity1")
    assert state

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    state = hass.states.get("todo.entity1")
    assert not state


async def test_list_todo_items(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
) -> None:
    """Test listing items in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    state = hass.states.get("todo.entity1")
    assert state
    assert state.state == "1"
    assert state.attributes == {EntityStateAttribute.SUPPORTED_FEATURES: 15}

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "todo/item/list", "entity_id": "todo.entity1"}
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success")
    assert resp.get("result") == {
        "items": [
            ITEM_1,
            ITEM_2,
        ]
    }


@pytest.mark.parametrize(
    ("service_data", "expected_items"),
    [
        ({}, [ITEM_1, ITEM_2]),
        (
            {
                TodoServiceArgument.STATUS: [
                    TodoItemStatus.COMPLETED,
                    TodoItemStatus.NEEDS_ACTION,
                ]
            },
            [ITEM_1, ITEM_2],
        ),
        ({TodoServiceArgument.STATUS: [TodoItemStatus.NEEDS_ACTION]}, [ITEM_1]),
        ({TodoServiceArgument.STATUS: [TodoItemStatus.COMPLETED]}, [ITEM_2]),
    ],
)
async def test_get_items_service(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
    service_data: dict[str, Any],
    expected_items: list[dict[str, Any]],
) -> None:
    """Test listing items in a To-do list from a service call."""

    await create_mock_platform(hass, [test_entity])

    state = hass.states.get("todo.entity1")
    assert state
    assert state.state == "1"
    assert state.attributes == {EntityStateAttribute.SUPPORTED_FEATURES: 15}

    result = await hass.services.async_call(
        DOMAIN,
        TodoService.GET_ITEMS,
        service_data,
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
        return_response=True,
    )
    assert result == {"todo.entity1": {"items": expected_items}}


async def test_unsupported_websocket(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test a To-do list for an entity that does not exist."""

    entity1 = TodoListEntity()
    entity1.entity_id = "todo.entity1"
    await create_mock_platform(hass, [entity1])

    client = await hass_ws_client(hass)
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/list",
            "entity_id": "todo.unknown",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("error", {}).get("code") == "not_found"


@pytest.mark.parametrize(
    ("new_item_name"),
    [
        ("New item"),
        ("New item   "),
        ("  New item"),
    ],
)
async def test_add_item_service(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    new_item_name: str,
) -> None:
    """Test adding an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.ADD_ITEM,
        {TodoServiceArgument.ITEM: new_item_name},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_create_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid is None
    assert item.summary == "New item"
    assert item.status == TodoItemStatus.NEEDS_ACTION


async def test_add_item_service_raises(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test adding an item in a To-do list that raises an error."""

    await create_mock_platform(hass, [test_entity])

    test_entity.async_create_todo_item.side_effect = HomeAssistantError("Ooops")
    with pytest.raises(HomeAssistantError, match="Ooops"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.ADD_ITEM,
            {TodoServiceArgument.ITEM: "New item"},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("item_data", "expected_exception", "expected_error"),
    [
        ({}, probatio.Invalid, "required key not provided"),
        ({TodoServiceArgument.ITEM: ""}, probatio.Invalid, "value must not be empty"),
        (
            {TodoServiceArgument.ITEM: "    "},
            probatio.Invalid,
            "value must not be empty",
        ),
        (
            {
                TodoServiceArgument.ITEM: "Submit forms",
                TodoServiceArgument.DESCRIPTION: "Submit tax forms",
            },
            ServiceValidationError,
            "does not support setting field: description",
        ),
        (
            {
                TodoServiceArgument.ITEM: "Submit forms",
                TodoServiceArgument.DUE_DATE: "2023-11-17",
            },
            ServiceValidationError,
            "does not support setting field: due_date",
        ),
        (
            {
                TodoServiceArgument.ITEM: "Submit forms",
                TodoServiceArgument.DUE_DATETIME: f"2023-11-17T17:00:00{TEST_OFFSET}",
            },
            ServiceValidationError,
            "does not support setting field: due_datetime",
        ),
        (
            {
                TodoServiceArgument.ITEM: "Submit forms",
                TodoServiceArgument.PARENT: "Unknown item",
            },
            ServiceValidationError,
            "does not support setting field: parent",
        ),
    ],
)
async def test_add_item_service_invalid_input(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    item_data: dict[str, Any],
    expected_exception: str,
    expected_error: str,
) -> None:
    """Test invalid input to the add item service."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(expected_exception) as exc:
        await hass.services.async_call(
            DOMAIN,
            TodoService.ADD_ITEM,
            item_data,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )

    assert expected_error in str(exc.value)


@pytest.mark.parametrize(
    ("supported_entity_feature", "item_data", "expected_item"),
    [
        (
            TodoListEntityFeature.SET_DUE_DATE_ON_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.DUE_DATE: "2023-11-13",
            },
            TodoItem(
                summary="New item",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.date(2023, 11, 13),
            ),
        ),
        (
            TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.DUE_DATETIME: f"2023-11-13T17:00:00{TEST_OFFSET}",
            },
            TodoItem(
                summary="New item",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.datetime(2023, 11, 13, 17, 00, 00, tzinfo=TEST_TIMEZONE),
            ),
        ),
        (
            TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.DUE_DATETIME: "2023-11-13T17:00:00+00:00",
            },
            TodoItem(
                summary="New item",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.datetime(2023, 11, 13, 11, 00, 00, tzinfo=TEST_TIMEZONE),
            ),
        ),
        (
            TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.DUE_DATETIME: "2023-11-13",
            },
            TodoItem(
                summary="New item",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.datetime(2023, 11, 13, 0, 00, 00, tzinfo=TEST_TIMEZONE),
            ),
        ),
        (
            TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.DESCRIPTION: "Submit revised draft",
            },
            TodoItem(
                summary="New item",
                status=TodoItemStatus.NEEDS_ACTION,
                description="Submit revised draft",
            ),
        ),
    ],
)
async def test_add_item_service_extended_fields(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    supported_entity_feature: int,
    item_data: dict[str, Any],
    expected_item: TodoItem,
) -> None:
    """Test adding an item in a To-do list."""

    assert test_entity._attr_supported_features is not None
    test_entity._attr_supported_features |= supported_entity_feature
    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.ADD_ITEM,
        {TodoServiceArgument.ITEM: "New item", **item_data},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_create_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item == expected_item


@pytest.mark.parametrize(
    ("new_item_name"),
    [
        ("Updated item"),
        ("Updated item  "),
        ("  Updated item "),
    ],
)
async def test_update_todo_item_service_by_id(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    new_item_name: str,
) -> None:
    """Test updating an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: "1",
            TodoServiceArgument.RENAME: new_item_name,
            TodoServiceArgument.STATUS: "completed",
        },
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid == "1"
    assert item.summary == "Updated item"
    assert item.status == TodoItemStatus.COMPLETED


async def test_update_todo_item_service_by_id_status_only(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "1", TodoServiceArgument.STATUS: "completed"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid == "1"
    assert item.summary == "Item #1"
    assert item.status == TodoItemStatus.COMPLETED


async def test_update_todo_item_service_by_id_rename(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "1", "rename": "Updated item"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid == "1"
    assert item.summary == "Updated item"
    assert item.status == TodoItemStatus.NEEDS_ACTION


async def test_update_todo_item_service_raises(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list that raises an error."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: "1",
            "rename": "Updated item",
            "status": "completed",
        },
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    test_entity.async_update_todo_item.side_effect = HomeAssistantError("Ooops")
    with pytest.raises(HomeAssistantError, match="Ooops"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.UPDATE_ITEM,
            {
                TodoServiceArgument.ITEM: "1",
                "rename": "Updated item",
                "status": "completed",
            },
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_update_todo_item_service_by_summary(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list by summary."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: "Item #1",
            "rename": "Something else",
            "status": "completed",
        },
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid == "1"
    assert item.summary == "Something else"
    assert item.status == TodoItemStatus.COMPLETED


async def test_update_todo_item_service_by_summary_only_status(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list by summary."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "Item #1", "rename": "Something else"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item
    assert item.uid == "1"
    assert item.summary == "Something else"
    assert item.status == TodoItemStatus.NEEDS_ACTION


async def test_update_todo_item_service_by_summary_not_found(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test updating an item in a To-do list by summary which is not found."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(ServiceValidationError, match="Unable to find"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "Item #7", "status": "completed"},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("item_data", "expected_error"),
    [
        ({}, r"required key not provided at 'item'"),
        ({"status": "needs_action"}, r"required key not provided at 'item'"),
        ({"item": "Item #1"}, "at least one of"),
        (
            {"item": "", "status": "needs_action"},
            "value must not be empty",
        ),
    ],
)
async def test_update_item_service_invalid_input(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    item_data: dict[str, Any],
    expected_error: str,
) -> None:
    """Test invalid input to the update item service."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(probatio.Invalid, match=expected_error):
        await hass.services.async_call(
            DOMAIN,
            "update_item",
            item_data,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("update_data"),
    [
        ({TodoServiceArgument.DUE_DATETIME: f"2023-11-13T17:00:00{TEST_OFFSET}"}),
        ({TodoServiceArgument.DUE_DATE: "2023-11-13"}),
        ({TodoServiceArgument.DESCRIPTION: "Submit revised draft"}),
        ({TodoServiceArgument.PARENT: "Unknown item"}),
    ],
)
async def test_update_todo_item_field_unsupported(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    update_data: dict[str, Any],
) -> None:
    """Test updating an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(ServiceValidationError, match="does not support"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", **update_data},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


@pytest.mark.parametrize(
    ("supported_entity_feature", "update_data", "expected_update"),
    [
        (
            TodoListEntityFeature.SET_DUE_DATE_ON_ITEM,
            {"due_date": "2023-11-13"},
            TodoItem(
                uid="1",
                summary="Item #1",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.date(2023, 11, 13),
            ),
        ),
        (
            TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM,
            {"due_datetime": f"2023-11-13T17:00:00{TEST_OFFSET}"},
            TodoItem(
                uid="1",
                summary="Item #1",
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt.datetime(2023, 11, 13, 17, 0, 0, tzinfo=TEST_TIMEZONE),
            ),
        ),
        (
            TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM,
            {"description": "Submit revised draft"},
            TodoItem(
                uid="1",
                summary="Item #1",
                status=TodoItemStatus.NEEDS_ACTION,
                description="Submit revised draft",
            ),
        ),
    ],
)
async def test_update_todo_item_extended_fields(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    supported_entity_feature: int,
    update_data: dict[str, Any],
    expected_update: TodoItem,
) -> None:
    """Test updating an item in a To-do list."""

    assert test_entity._attr_supported_features is not None
    test_entity._attr_supported_features |= supported_entity_feature
    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "1", **update_data},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item == expected_update


@pytest.mark.parametrize(
    ("test_entity_items", "update_data", "expected_update"),
    [
        (
            [TodoItem(uid="1", summary="Summary", description="description")],
            {TodoServiceArgument.DESCRIPTION: "Submit revised draft"},
            TodoItem(uid="1", summary="Summary", description="Submit revised draft"),
        ),
        (
            [TodoItem(uid="1", summary="Summary", description="description")],
            {TodoServiceArgument.DESCRIPTION: ""},
            TodoItem(uid="1", summary="Summary", description=""),
        ),
        (
            [TodoItem(uid="1", summary="Summary", description="description")],
            {TodoServiceArgument.DESCRIPTION: None},
            TodoItem(uid="1", summary="Summary"),
        ),
        (
            [TodoItem(uid="1", summary="Summary", due=dt.date(2024, 1, 1))],
            {TodoServiceArgument.DUE_DATE: dt.date(2024, 1, 2)},
            TodoItem(uid="1", summary="Summary", due=dt.date(2024, 1, 2)),
        ),
        (
            [TodoItem(uid="1", summary="Summary", due=dt.date(2024, 1, 1))],
            {TodoServiceArgument.DUE_DATE: None},
            TodoItem(uid="1", summary="Summary"),
        ),
        (
            [TodoItem(uid="1", summary="Summary", due=dt.date(2024, 1, 1))],
            {TodoServiceArgument.DUE_DATETIME: dt.datetime(2024, 1, 1, 10, 0, 0)},
            TodoItem(
                uid="1",
                summary="Summary",
                due=dt.datetime(
                    2024, 1, 1, 10, 0, 0, tzinfo=zoneinfo.ZoneInfo(key="America/Regina")
                ),
            ),
        ),
        (
            [
                TodoItem(
                    uid="1",
                    summary="Summary",
                    due=dt.datetime(2024, 1, 1, 10, 0, 0),
                )
            ],
            {TodoServiceArgument.DUE_DATETIME: None},
            TodoItem(uid="1", summary="Summary"),
        ),
    ],
    ids=[
        "overwrite_description",
        "overwrite_empty_description",
        "clear_description",
        "overwrite_due_date",
        "clear_due_date",
        "overwrite_due_date_with_time",
        "clear_due_date_time",
    ],
)
async def test_update_todo_item_extended_fields_overwrite_existing_values(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    update_data: dict[str, Any],
    expected_update: TodoItem,
) -> None:
    """Test updating an item in a To-do list."""

    assert test_entity._attr_supported_features is not None
    test_entity._attr_supported_features |= (
        TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
        | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
    )
    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "1", **update_data},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_update_todo_item.call_args
    assert args
    item = args.kwargs.get("item")
    assert item == expected_update


@pytest.mark.parametrize(
    ("parent", "expected_parent_uid"),
    [
        ("3", "3"),
        (3, "3"),
        ("Item #3", "3"),
        ("", None),
        (None, None),
    ],
    ids=["by_uid", "by_uid_as_number", "by_summary", "empty", "none"],
)
async def test_add_item_service_parent(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    parent: str | int | None,
    expected_parent_uid: str | None,
) -> None:
    """Test adding an item with a parent to a To-do list."""

    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.ADD_ITEM,
        {"item": "New item", "parent": parent},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_create_todo_item.call_args
    assert args
    assert args.kwargs.get("item") == TodoItem(
        summary="New item",
        status=TodoItemStatus.NEEDS_ACTION,
        parent_uid=expected_parent_uid,
    )


@pytest.mark.parametrize(
    ("item", "parent", "expected_parent_uid"),
    [
        ("3", "1", "1"),
        ("Item #3", "Item #1", "1"),
        ("2", "3", "3"),
        ("2", "1", "1"),
        ("2", "", None),
        ("2", None, None),
        ("1", "", None),
    ],
    ids=[
        "by_uid",
        "by_summary",
        "move_to_other_parent",
        "same_parent",
        "clear_empty",
        "clear_none",
        "clear_on_parent",
    ],
)
async def test_update_todo_item_service_parent(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    item: str,
    parent: str | None,
    expected_parent_uid: str | None,
) -> None:
    """Test setting and clearing the parent of an item in a To-do list."""

    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: item, TodoServiceArgument.PARENT: parent},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    updated_item = args.kwargs.get("item")
    assert updated_item
    assert updated_item.parent_uid == expected_parent_uid


@pytest.mark.parametrize(
    ("update_data", "expected_changes"),
    [
        (
            {TodoServiceArgument.STATUS: TodoItemStatus.COMPLETED},
            {"status": TodoItemStatus.COMPLETED},
        ),
        ({TodoServiceArgument.RENAME: "Renamed"}, {"summary": "Renamed"}),
    ],
    ids=["status", "rename"],
)
async def test_update_todo_item_service_keeps_parent(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    update_data: dict[str, Any],
    expected_changes: dict[str, Any],
) -> None:
    """Test updating a subtask without the parent field keeps its parent."""

    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "2", **update_data},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    assert args.kwargs.get("item") == dataclasses.replace(
        subtask_entity.todo_items[1], **expected_changes
    )


async def test_parent_not_supported(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
) -> None:
    """Test a list with all other features rejects a parent."""
    subtask_entity._attr_supported_features = TodoListEntityFeature(127)
    await create_mock_platform(hass, [subtask_entity])

    with pytest.raises(
        ServiceValidationError, match="does not support setting field: parent"
    ):
        await hass.services.async_call(
            DOMAIN,
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "1"},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_supported_features_of_list_with_subtasks(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
) -> None:
    """Test the supported features of a list with subtasks."""
    await create_mock_platform(hass, [subtask_entity])

    state = hass.states.get("todo.entity1")
    assert state
    assert state.attributes == {EntityStateAttribute.SUPPORTED_FEATURES: 15 | 128}


@pytest.mark.parametrize(
    ("service", "service_data", "translation_key", "translation_placeholders"),
    [
        (
            TodoServices.ADD_ITEM,
            {TodoServiceArgument.ITEM: "New item", TodoServiceArgument.PARENT: "4"},
            "parent_not_found",
            {"parent": "4"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "Item #4"},
            "parent_not_found",
            {"parent": "Item #4"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "item #1"},
            "parent_not_found",
            {"parent": "item #1"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: " Item #1"},
            "parent_not_found",
            {"parent": " Item #1"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "Item #3"},
            "parent_is_self",
            {"parent": "Item #3"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", TodoServiceArgument.PARENT: "1"},
            "parent_is_self",
            {"parent": "1"},
        ),
        (
            TodoServices.ADD_ITEM,
            {TodoServiceArgument.ITEM: "New item", TodoServiceArgument.PARENT: "2"},
            "parent_is_subtask",
            {"parent": "2"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "Item #2"},
            "parent_is_subtask",
            {"parent": "Item #2"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", TodoServiceArgument.PARENT: "3"},
            "item_has_subtasks",
            {"item": "Item #1"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "2", TodoServiceArgument.PARENT: "2"},
            "parent_is_self",
            {"parent": "2"},
        ),
        (
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", TodoServiceArgument.PARENT: "2"},
            "parent_is_subtask",
            {"parent": "2"},
        ),
    ],
    ids=[
        "add_parent_not_found",
        "update_parent_not_found",
        "parent_in_other_case",
        "parent_with_space",
        "parent_is_self",
        "parent_is_self_with_subtasks",
        "add_parent_is_subtask",
        "update_parent_is_subtask",
        "item_has_subtasks",
        "subtask_is_own_parent",
        "parent_is_own_subtask",
    ],
)
async def test_parent_invalid(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    service: TodoServices,
    service_data: dict[str, Any],
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test a parent that is not found, is the item itself or would add a second level."""

    await create_mock_platform(hass, [subtask_entity])

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            service,
            service_data,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )

    assert exc.value.translation_domain == DOMAIN
    assert exc.value.translation_key == translation_key
    assert exc.value.translation_placeholders == translation_placeholders
    subtask_entity.async_create_todo_item.assert_not_called()
    subtask_entity.async_update_todo_item.assert_not_called()


@pytest.mark.parametrize(
    ("items", "service", "service_data", "translation_key", "translation_placeholders"),
    [
        (
            None,
            TodoServices.ADD_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.PARENT: "Item #1",
            },
            "parent_not_found",
            {"parent": "Item #1"},
        ),
        (
            [
                TodoItem(summary="Item #1", uid="", status=TodoItemStatus.NEEDS_ACTION),
            ],
            TodoServices.ADD_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.PARENT: "Item #1",
            },
            "parent_not_found",
            {"parent": "Item #1"},
        ),
        (
            [
                TodoItem(summary="Item #1", status=TodoItemStatus.NEEDS_ACTION),
            ],
            TodoServices.ADD_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.PARENT: "Item #1",
            },
            "parent_not_found",
            {"parent": "Item #1"},
        ),
        (
            [
                TodoItem(
                    summary="Item #1", uid="1", status=TodoItemStatus.NEEDS_ACTION
                ),
                TodoItem(
                    summary="Item #2",
                    uid="2",
                    status=TodoItemStatus.COMPLETED,
                    parent_uid="1",
                ),
                TodoItem(
                    summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION
                ),
            ],
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", TodoServiceArgument.PARENT: "3"},
            "item_has_subtasks",
            {"item": "Item #1"},
        ),
        (
            [
                TodoItem(uid="1", status=TodoItemStatus.NEEDS_ACTION),
                TodoItem(
                    summary="Item #2",
                    uid="2",
                    status=TodoItemStatus.NEEDS_ACTION,
                    parent_uid="1",
                ),
                TodoItem(
                    summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION
                ),
            ],
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "1", TodoServiceArgument.PARENT: "3"},
            "item_has_subtasks",
            {"item": "1"},
        ),
        (
            [
                TodoItem(
                    summary="Item #1", uid="1", status=TodoItemStatus.NEEDS_ACTION
                ),
                TodoItem(
                    summary="Parent",
                    uid="2",
                    status=TodoItemStatus.NEEDS_ACTION,
                    parent_uid="1",
                ),
                TodoItem(summary="Parent", uid="3", status=TodoItemStatus.NEEDS_ACTION),
            ],
            TodoServices.ADD_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
                TodoServiceArgument.PARENT: "Parent",
            },
            "parent_is_subtask",
            {"parent": "Parent"},
        ),
    ],
    ids=[
        "items_not_loaded",
        "parent_with_empty_uid",
        "parent_without_uid",
        "item_has_only_completed_subtasks",
        "item_without_summary_has_subtasks",
        "first_item_with_the_name_is_subtask",
    ],
)
async def test_parent_invalid_for_list(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    items: list[TodoItem] | None,
    service: TodoServices,
    service_data: dict[str, Any],
    translation_key: str,
    translation_placeholders: dict[str, str],
) -> None:
    """Test a parent that can't be set on a list with these items."""
    subtask_entity._attr_todo_items = items
    await create_mock_platform(hass, [subtask_entity])

    with pytest.raises(ServiceValidationError) as exc:
        await hass.services.async_call(
            DOMAIN,
            service,
            service_data,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )

    assert exc.value.translation_key == translation_key
    assert exc.value.translation_placeholders == translation_placeholders
    subtask_entity.async_create_todo_item.assert_not_called()
    subtask_entity.async_update_todo_item.assert_not_called()


async def test_update_todo_item_service_parent_with_same_name(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
) -> None:
    """Test an item can be a subtask of another item with the same name."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary="Task", uid="1", status=TodoItemStatus.NEEDS_ACTION),
        TodoItem(summary="Task", uid="2", status=TodoItemStatus.NEEDS_ACTION),
    ]
    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "2", TodoServiceArgument.PARENT: "1"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    assert args.kwargs.get("item") == TodoItem(
        summary="Task",
        uid="2",
        status=TodoItemStatus.NEEDS_ACTION,
        parent_uid="1",
    )


async def test_parent_is_self_in_new_item_objects(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
) -> None:
    """Test a list that creates its items on every access."""
    items = subtask_entity.todo_items
    assert items
    await create_mock_platform(hass, [subtask_entity])

    with (
        patch.object(
            MockTodoListEntity,
            "todo_items",
            PropertyMock(side_effect=lambda: copy.deepcopy(items)),
        ),
        pytest.raises(ServiceValidationError) as exc,
    ):
        await hass.services.async_call(
            DOMAIN,
            TodoServices.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: "3", TodoServiceArgument.PARENT: "3"},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )

    assert exc.value.translation_key == "parent_is_self"


@pytest.mark.parametrize(
    ("item", "parent"),
    [
        (
            TodoItem(summary="Item", uid="1", status=TodoItemStatus.NEEDS_ACTION),
            TodoItem(summary="Parent", uid="2", status=TodoItemStatus.COMPLETED),
        ),
        (
            TodoItem(summary="Item", status=TodoItemStatus.NEEDS_ACTION),
            TodoItem(summary="Parent", uid="2", status=TodoItemStatus.NEEDS_ACTION),
        ),
        (
            TodoItem(summary="Item", uid="1", status=TodoItemStatus.NEEDS_ACTION),
            TodoItem(
                summary="Parent",
                uid="2",
                status=TodoItemStatus.NEEDS_ACTION,
                parent_uid="",
            ),
        ),
    ],
    ids=["completed_parent", "item_without_uid", "parent_with_empty_parent_uid"],
)
async def test_update_todo_item_service_accepted_parent(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    item: TodoItem,
    parent: TodoItem,
) -> None:
    """Test items that can be a parent or get one."""
    subtask_entity._attr_todo_items = [item, parent]
    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "Item", TodoServiceArgument.PARENT: "Parent"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    assert args.kwargs.get("item") == dataclasses.replace(item, parent_uid="2")


@pytest.mark.parametrize("item", ["1", "2"], ids=["itself", "other_item"])
async def test_parent_uid_wins_over_summary(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    item: str,
) -> None:
    """Test a parent given by uid is not mistaken for an item named like that uid."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary="3", uid="1", status=TodoItemStatus.NEEDS_ACTION),
        TodoItem(summary="Item #2", uid="2", status=TodoItemStatus.NEEDS_ACTION),
        TodoItem(summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION),
    ]
    await create_mock_platform(hass, [subtask_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: item, TodoServiceArgument.PARENT: "3"},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    updated_item = args.kwargs.get("item")
    assert updated_item
    assert updated_item.uid == item
    assert updated_item.parent_uid == "3"


def start_call(
    hass: HomeAssistant,
    service: TodoServices,
    service_data: dict[str, str],
    entity_id: str = "todo.entity1",
) -> asyncio.Task[Any]:
    """Call a service without waiting for it."""
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            service,
            service_data,
            target={TargetKey.ENTITY_ID: entity_id},
            blocking=True,
        )
    )


@pytest.mark.parametrize(
    ("first", "second", "translation_key"),
    [
        (
            (TodoServices.UPDATE_ITEM, {"item": "1", "parent": "3"}),
            (TodoServices.UPDATE_ITEM, {"item": "3", "parent": "1"}),
            "parent_is_subtask",
        ),
        (
            (TodoServices.UPDATE_ITEM, {"item": "1", "parent": "3"}),
            (TodoServices.UPDATE_ITEM, {"item": "3", "parent": "4"}),
            "item_has_subtasks",
        ),
        (
            (TodoServices.UPDATE_ITEM, {"item": "3", "parent": "1"}),
            (TodoServices.ADD_ITEM, {"item": "New item", "parent": "3"}),
            "parent_is_subtask",
        ),
        (
            (TodoServices.ADD_ITEM, {"item": "New item", "parent": "3"}),
            (TodoServices.UPDATE_ITEM, {"item": "3", "parent": "1"}),
            "item_has_subtasks",
        ),
    ],
    ids=[
        "cycle",
        "move_new_parent",
        "add_below_new_subtask",
        "move_parent_of_added_item",
    ],
)
async def test_parent_conflicts_with_item_being_saved(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    first: tuple[TodoServices, dict[str, str]],
    second: tuple[TodoServices, dict[str, str]],
    translation_key: str,
) -> None:
    """Test a parent is checked against the items other calls are saving."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary=f"Item #{uid}", uid=uid, status=TodoItemStatus.NEEDS_ACTION)
        for uid in ("1", "3", "4")
    ]
    other_list = MockTodoListEntity(list(subtask_entity.todo_items or []))
    other_list.entity_id = "todo.entity2"
    other_list._attr_supported_features = subtask_entity.supported_features
    saved = asyncio.Event()

    async def save(item: TodoItem) -> None:
        item.uid = item.parent_uid = "changed by the entity"
        await saved.wait()

    subtask_entity.async_create_todo_item.side_effect = save
    subtask_entity.async_update_todo_item.side_effect = save
    await create_mock_platform(hass, [subtask_entity, other_list])

    saving = start_call(hass, *first)
    subtask_entity.async_create_todo_item.side_effect = None
    subtask_entity.async_update_todo_item.side_effect = None

    async with asyncio.timeout(1):
        with pytest.raises(ServiceValidationError) as exc:
            await start_call(hass, *second)
        assert exc.value.translation_key == translation_key
        assert not saving.done()

        await start_call(hass, *second, entity_id="todo.entity2")

    saved.set()
    await saving


@pytest.mark.parametrize(
    ("service_data", "parent_uid"),
    [
        ({"item": "2", "rename": "Renamed"}, None),
        ({"item": "2", "parent": ""}, "1"),
    ],
    ids=["old_parent_written_back", "parent_being_cleared"],
)
async def test_parent_conflicts_with_old_parent(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    service_data: dict[str, str],
    parent_uid: str | None,
) -> None:
    """Test an item is a subtask if todo_items or a running call has its parent."""
    assert subtask_entity.todo_items
    saved = asyncio.Event()

    async def save(item: TodoItem) -> None:
        await saved.wait()

    subtask_entity.async_update_todo_item.side_effect = save
    await create_mock_platform(hass, [subtask_entity])

    saving = start_call(hass, TodoServices.UPDATE_ITEM, service_data)
    subtask_entity.async_update_todo_item.side_effect = None
    subtask_entity._attr_todo_items[1] = dataclasses.replace(
        subtask_entity.todo_items[1], parent_uid=parent_uid
    )

    async with asyncio.timeout(1):
        with pytest.raises(ServiceValidationError) as exc:
            await start_call(
                hass, TodoServices.UPDATE_ITEM, {"item": "3", "parent": "2"}
            )
    assert exc.value.translation_key == "parent_is_subtask"

    saved.set()
    await saving


@pytest.mark.parametrize("order", [[0, 1, 2], [2, 1, 0]])
async def test_parent_conflicts_with_last_of_items_being_saved(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    order: list[int],
) -> None:
    """Test a call that is done doesn't hide the ones that are still running."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary=f"Item #{uid}", uid=uid, status=TodoItemStatus.NEEDS_ACTION)
        for uid in ("1", "3", "4", "5")
    ]
    saved = [asyncio.Event() for _ in order]
    calls: dict[int, asyncio.Task[Any]] = {}
    await create_mock_platform(hass, [subtask_entity])

    for index in order:

        async def save(item: TodoItem, saved: asyncio.Event = saved[index]) -> None:
            await saved.wait()

        subtask_entity.async_update_todo_item.side_effect = save
        calls[index] = start_call(
            hass,
            TodoServices.UPDATE_ITEM,
            [
                {"item": "4", "parent": "5"},
                {"item": "1", "parent": "3"},
                {"item": "1", "parent": "3"},
            ][index],
        )
    subtask_entity.async_update_todo_item.side_effect = None

    async with asyncio.timeout(1):
        for index in (0, 1):
            saved[index].set()
            await calls[index]
            with pytest.raises(ServiceValidationError) as exc:
                await start_call(
                    hass, TodoServices.UPDATE_ITEM, {"item": "3", "parent": "5"}
                )
            assert exc.value.translation_key == "item_has_subtasks"

        saved[2].set()
        await calls[2]
        await start_call(hass, TodoServices.UPDATE_ITEM, {"item": "3", "parent": "5"})


@pytest.mark.parametrize(
    ("service", "service_data"),
    [
        (TodoServices.UPDATE_ITEM, {"item": "1", "parent": "3"}),
        (TodoServices.UPDATE_ITEM, {"item": "4", "parent": "3"}),
        (TodoServices.UPDATE_ITEM, {"item": "1", "parent": ""}),
        (TodoServices.UPDATE_ITEM, {"item": "3", "rename": "Renamed"}),
        (TodoServices.ADD_ITEM, {"item": "New item", "parent": "3"}),
        (TodoServices.ADD_ITEM, {"item": "New item"}),
    ],
    ids=["same", "update", "clear", "rename", "add_subtask", "add"],
)
async def test_call_runs_while_item_is_saved(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    service: TodoServices,
    service_data: dict[str, str],
) -> None:
    """Test a call without a conflict neither fails nor waits for another one."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary=f"Item #{uid}", uid=uid, status=TodoItemStatus.NEEDS_ACTION)
        for uid in ("1", "3", "4")
    ]
    saved = asyncio.Event()

    async def save(item: TodoItem) -> None:
        await saved.wait()

    subtask_entity.async_update_todo_item.side_effect = save
    await create_mock_platform(hass, [subtask_entity])

    saving = start_call(hass, TodoServices.UPDATE_ITEM, {"item": "1", "parent": "3"})
    subtask_entity.async_update_todo_item.side_effect = None

    async with asyncio.timeout(1):
        await start_call(hass, service, service_data)
    assert not saving.done()

    saved.set()
    await saving


@pytest.mark.parametrize(
    "first",
    [
        (TodoServices.UPDATE_ITEM, {"item": "1", "parent": "3"}),
        (TodoServices.ADD_ITEM, {"item": "New item", "parent": "3"}),
    ],
    ids=["update", "add"],
)
@pytest.mark.parametrize(
    ("side_effect", "expectation"),
    [
        (None, contextlib.nullcontext()),
        (HomeAssistantError, pytest.raises(HomeAssistantError)),
        (asyncio.CancelledError, pytest.raises(asyncio.CancelledError)),
    ],
    ids=["saved", "failed", "cancelled"],
)
async def test_parent_set_after_item_was_saved(
    hass: HomeAssistant,
    subtask_entity: TodoListEntity,
    first: tuple[TodoServices, dict[str, str]],
    side_effect: type[BaseException] | None,
    expectation: contextlib.AbstractContextManager,
) -> None:
    """Test only todo_items counts after a call."""
    subtask_entity._attr_todo_items = [
        TodoItem(summary=f"Item #{uid}", uid=uid, status=TodoItemStatus.NEEDS_ACTION)
        for uid in ("1", "3")
    ]
    subtask_entity.async_create_todo_item = AsyncMock(side_effect=side_effect)
    subtask_entity.async_update_todo_item = AsyncMock(side_effect=side_effect)
    await create_mock_platform(hass, [subtask_entity])

    with expectation:
        await start_call(hass, *first)

    subtask_entity.async_update_todo_item.side_effect = None
    await start_call(hass, TodoServices.UPDATE_ITEM, {"item": "3", "parent": "1"})

    args = subtask_entity.async_update_todo_item.call_args
    assert args
    assert args.kwargs.get("item") == TodoItem(
        summary="Item #3",
        uid="3",
        status=TodoItemStatus.NEEDS_ACTION,
        parent_uid="1",
    )


async def test_remove_todo_item_service_by_id(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test removing an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.REMOVE_ITEM,
        {TodoServiceArgument.ITEM: ["1", "2"]},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_delete_todo_items.call_args
    assert args
    assert args.kwargs.get("uids") == ["1", "2"]


async def test_remove_todo_item_service_raises(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test removing an item in a To-do list that raises an error."""

    await create_mock_platform(hass, [test_entity])

    test_entity.async_delete_todo_items.side_effect = HomeAssistantError("Ooops")
    with pytest.raises(HomeAssistantError, match="Ooops"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: ["1", "2"]},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_remove_todo_item_service_invalid_input(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test invalid input to the remove item service."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(probatio.Invalid, match=r"required key not provided at 'item'"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.REMOVE_ITEM,
            {},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_remove_todo_item_service_by_summary(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test removing an item in a To-do list by summary."""

    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.REMOVE_ITEM,
        {TodoServiceArgument.ITEM: ["Item #1"]},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_delete_todo_items.call_args
    assert args
    assert args.kwargs.get("uids") == ["1"]


async def test_remove_todo_item_service_by_summary_not_found(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test removing an item in a To-do list by summary which is not found."""

    await create_mock_platform(hass, [test_entity])

    with pytest.raises(ServiceValidationError, match="Unable to find"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: ["Item #7"]},
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_move_todo_item_service_by_id(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test moving an item in a To-do list."""

    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.entity1",
            "uid": "item-1",
            "previous_uid": "item-2",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success")

    args = test_entity.async_move_todo_item.call_args
    assert args
    assert args.kwargs.get("uid") == "item-1"
    assert args.kwargs.get("previous_uid") == "item-2"


async def test_move_todo_item_service_raises(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test moving an item in a To-do list that raises an error."""

    await create_mock_platform(hass, [test_entity])

    test_entity.async_move_todo_item.side_effect = HomeAssistantError("Ooops")
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.entity1",
            "uid": "item-1",
            "previous_uid": "item-2",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("error", {}).get("code") == "failed"
    assert resp.get("error", {}).get("message") == "Ooops"


@pytest.mark.parametrize(
    ("item_data", "expected_status", "expected_error"),
    [
        (
            {"entity_id": "todo.unknown", "uid": "item-1"},
            "not_found",
            "Entity not found",
        ),
        ({"entity_id": "todo.entity1"}, "invalid_format", "required key not provided"),
        (
            {"entity_id": "todo.entity1", "previous_uid": "item-2"},
            "invalid_format",
            "required key not provided",
        ),
    ],
)
async def test_move_todo_item_service_invalid_input(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
    hass_ws_client: WebSocketGenerator,
    item_data: dict[str, Any],
    expected_status: str,
    expected_error: str,
) -> None:
    """Test invalid input for the move item service."""

    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            **item_data,
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("error", {}).get("code") == expected_status
    assert expected_error in resp.get("error", {}).get("message")


@pytest.mark.parametrize(
    ("service_name", "payload"),
    [
        (
            TodoService.ADD_ITEM,
            {
                TodoServiceArgument.ITEM: "New item",
            },
        ),
        (
            TodoService.REMOVE_ITEM,
            {
                TodoServiceArgument.ITEM: ["1"],
            },
        ),
        (
            TodoService.UPDATE_ITEM,
            {
                TodoServiceArgument.ITEM: "1",
                TodoServiceArgument.RENAME: "Updated item",
            },
        ),
        (
            TodoService.REMOVE_COMPLETED_ITEMS,
            None,
        ),
    ],
)
async def test_unsupported_service(
    hass: HomeAssistant,
    service_name: str,
    payload: dict[str, Any] | None,
) -> None:
    """Test a To-do list that does not support features."""
    # Fetch translations
    await async_setup_component(hass, "homeassistant", "")
    entity1 = TodoListEntity()
    entity1.entity_id = "todo.entity1"
    await create_mock_platform(hass, [entity1])

    with pytest.raises(
        ServiceNotSupported,
        match=f"Entity todo.entity1 does not support action {DOMAIN}.{service_name}",
    ):
        await hass.services.async_call(
            DOMAIN,
            service_name,
            payload,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_move_item_unsupported(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test invalid input for the move item service."""

    entity1 = TodoListEntity()
    entity1.entity_id = "todo.entity1"
    await create_mock_platform(hass, [entity1])

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.entity1",
            "uid": "item-1",
            "previous_uid": "item-2",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("error", {}).get("code") == "not_supported"


async def test_remove_completed_items_service(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test remove completed todo items service."""
    await create_mock_platform(hass, [test_entity])

    await hass.services.async_call(
        DOMAIN,
        TodoService.REMOVE_COMPLETED_ITEMS,
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )

    args = test_entity.async_delete_todo_items.call_args
    assert args
    assert args.kwargs.get("uids") == ["2"]

    test_entity.async_delete_todo_items.reset_mock()

    # calling service multiple times will not call the entity method
    await hass.services.async_call(
        DOMAIN,
        TodoService.REMOVE_COMPLETED_ITEMS,
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
    )
    test_entity.async_delete_todo_items.assert_not_called()


async def test_remove_completed_items_service_raises(
    hass: HomeAssistant,
    test_entity: TodoListEntity,
) -> None:
    """Test removing all completed item from a To-do list that raises an error."""

    await create_mock_platform(hass, [test_entity])

    test_entity.async_delete_todo_items.side_effect = HomeAssistantError("Ooops")
    with pytest.raises(HomeAssistantError, match="Ooops"):
        await hass.services.async_call(
            DOMAIN,
            TodoService.REMOVE_COMPLETED_ITEMS,
            target={TargetKey.ENTITY_ID: "todo.entity1"},
            blocking=True,
        )


async def test_subscribe(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
) -> None:
    """Test subscribing to todo updates."""

    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "todo/item/subscribe",
            "entity_id": test_entity.entity_id,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    assert msg["result"] is None
    subscription_id = msg["id"]

    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["type"] == "event"
    event_message = msg["event"]
    assert event_message == {
        "items": [
            {
                "summary": "Item #1",
                "uid": "1",
                "status": "needs_action",
                "due": None,
                "description": None,
                "completed": None,
                "parent_uid": None,
            },
            {
                "summary": "Item #2",
                "uid": "2",
                "status": "completed",
                "due": None,
                "description": None,
                "completed": f"2026-03-27T11:00:00{TEST_OFFSET}",
                "parent_uid": None,
            },
        ]
    }
    test_entity._attr_todo_items = [
        *test_entity._attr_todo_items,
        TodoItem(
            summary="Item #3",
            uid="3",
            status=TodoItemStatus.NEEDS_ACTION,
            parent_uid="1",
        ),
    ]

    test_entity.async_write_ha_state()
    msg = await client.receive_json()
    event_message = msg["event"]
    assert event_message == {
        "items": [
            {
                "summary": "Item #1",
                "uid": "1",
                "status": "needs_action",
                "due": None,
                "description": None,
                "completed": None,
                "parent_uid": None,
            },
            {
                "summary": "Item #2",
                "uid": "2",
                "status": "completed",
                "due": None,
                "description": None,
                "completed": f"2026-03-27T11:00:00{TEST_OFFSET}",
                "parent_uid": None,
            },
            {
                "summary": "Item #3",
                "uid": "3",
                "status": "needs_action",
                "due": None,
                "description": None,
                "completed": None,
                "parent_uid": "1",
            },
        ]
    }

    test_entity._attr_todo_items = None
    test_entity.async_write_ha_state()
    msg = await client.receive_json()
    event_message = msg["event"]
    assert event_message == {
        "items": [],
    }


async def test_subscribe_new_subscriber_does_not_notify_existing(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
) -> None:
    """Test a new subscriber does not push an update to existing subscribers."""

    await create_mock_platform(hass, [test_entity])

    client1 = await hass_ws_client(hass)
    await client1.send_json_auto_id(
        {
            "type": "todo/item/subscribe",
            "entity_id": test_entity.entity_id,
        }
    )
    msg = await client1.receive_json()
    assert msg["success"]
    # Initial push to the first subscriber
    msg = await client1.receive_json()
    assert msg["type"] == "event"

    # A second client subscribes and receives its own initial push
    client2 = await hass_ws_client(hass)
    await client2.send_json_auto_id(
        {
            "type": "todo/item/subscribe",
            "entity_id": test_entity.entity_id,
        }
    )
    msg = await client2.receive_json()
    assert msg["success"]
    msg = await client2.receive_json()
    assert msg["type"] == "event"

    # The first client must not receive a leaked event from the second
    # subscription; the next message it gets is the pong for its own ping.
    await client1.send_json_auto_id({"type": "ping"})
    msg = await client1.receive_json()
    assert msg["type"] == "pong"


async def test_subscribe_entity_does_not_exist(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
) -> None:
    """Test failure to subscribe to an entity that does not exist."""

    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "todo/item/subscribe",
            "entity_id": "todo.unknown",
        }
    )
    msg = await client.receive_json()
    assert not msg["success"]
    assert msg["error"] == {
        "code": "invalid_entity_id",
        "message": "To-do list entity not found: todo.unknown",
    }


def test_serialize_todo_item_matches_asdict() -> None:
    """Test the shallow serialization is equivalent to dataclasses.asdict.

    The websocket subscriber path uses the cheaper shallow serialize_todo_item
    instead of dataclasses.asdict. This equivalence only holds while TodoItem
    stays a flat dataclass of immutable values.
    """
    item = TodoItem(
        summary="Item #1",
        uid="1",
        status=TodoItemStatus.COMPLETED,
        due=dt.date(2023, 11, 17),
        description="A description",
        completed=dt.datetime(2023, 11, 17, 17, 0, 0, tzinfo=TEST_TIMEZONE),
        parent_uid="2",
    )
    assert serialize_todo_item(item) == dataclasses.asdict(item)


def test_todo_item_fields(snapshot: SnapshotAssertion) -> None:
    """Guard the TodoItem fields and their types against changes.

    A change here means the flat-immutable-dataclass assumption behind
    serialize_todo_item must be re-checked (see test_serialize_todo_item_matches_asdict).
    """
    assert {
        field.name: str(field.type) for field in dataclasses.fields(TodoItem)
    } == snapshot


@pytest.mark.parametrize(
    ("item_data", "expected_item_data"),
    [
        ({"due": dt.date(2023, 11, 17)}, {"due": "2023-11-17"}),
        (
            {"due": dt.datetime(2023, 11, 17, 17, 0, 0, tzinfo=TEST_TIMEZONE)},
            {"due": f"2023-11-17T17:00:00{TEST_OFFSET}"},
        ),
        ({"description": "Some description"}, {"description": "Some description"}),
        ({"parent_uid": "2"}, {"parent_uid": "2"}),
    ],
)
async def test_list_todo_items_extended_fields(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
    item_data: dict[str, Any],
    expected_item_data: dict[str, Any],
) -> None:
    """Test listing items in a To-do list with extended fields."""

    test_entity._attr_todo_items = [
        TodoItem(
            **ITEM_1,
            **item_data,
        ),
    ]
    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "todo/item/list", "entity_id": "todo.entity1"}
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success")
    assert resp.get("result") == {
        "items": [
            {
                **ITEM_1,
                **expected_item_data,
            },
        ]
    }

    result = await hass.services.async_call(
        DOMAIN,
        "get_items",
        {},
        target={TargetKey.ENTITY_ID: "todo.entity1"},
        blocking=True,
        return_response=True,
    )
    assert result == {
        "todo.entity1": {
            "items": [
                {
                    **ITEM_1,
                    **expected_item_data,
                },
            ]
        }
    }


async def test_async_subscribe_updates(
    hass: HomeAssistant, test_entity: TodoListEntity
) -> None:
    """Test async_subscribe_updates delivers list updates to listeners."""
    test_entity._attr_todo_items = []
    await create_mock_platform(hass, [test_entity])

    received_updates: list[list[TodoItem] | None] = []

    def listener(items: list[TodoItem] | None) -> None:
        received_updates.append(items)

    unsub = test_entity.async_subscribe_updates(listener)

    # Trigger an update
    test_entity._attr_todo_items = [
        TodoItem(summary="Item #1", uid="1", status=TodoItemStatus.NEEDS_ACTION),
        TodoItem(summary="Item #2", uid="2", status=TodoItemStatus.COMPLETED),
    ]
    test_entity.async_write_ha_state()

    assert len(received_updates) == 1
    items = received_updates[0]
    assert items is not None
    assert len(items) == 2
    assert isinstance(items[0], TodoItem)
    assert items[0].summary == "Item #1"
    assert items[0].uid == "1"
    assert items[0].status == TodoItemStatus.NEEDS_ACTION
    assert isinstance(items[1], TodoItem)
    assert items[1].summary == "Item #2"
    assert items[1].uid == "2"
    assert items[1].status == TodoItemStatus.COMPLETED

    # Verify items are copies (not the same objects)
    assert items[0] is not test_entity.todo_items[0]
    assert items[1] is not test_entity.todo_items[1]

    # Add a new item and trigger update
    test_entity._attr_todo_items = [
        *test_entity._attr_todo_items,
        TodoItem(summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION),
    ]
    test_entity.async_write_ha_state()

    assert len(received_updates) == 2
    items = received_updates[1]
    assert len(items) == 3
    assert items[2].summary == "Item #3"

    # Set items to None and trigger update
    test_entity._attr_todo_items = None
    test_entity.async_write_ha_state()
    assert len(received_updates) == 3
    assert received_updates[2] is None

    # Add a new item to make it available again and trigger update
    test_entity._attr_todo_items = [
        TodoItem(summary="New item", uid="4", status=TodoItemStatus.NEEDS_ACTION)
    ]
    test_entity.async_write_ha_state()
    assert len(received_updates) == 4
    items = received_updates[3]
    assert len(items) == 1
    assert items[0].summary == "New item"
    assert items[0].uid == "4"
    assert items[0].status == TodoItemStatus.NEEDS_ACTION

    # Unsubscribe and verify no more updates
    unsub()
    test_entity._attr_todo_items = []
    test_entity.async_write_ha_state()
    assert len(received_updates) == 4


async def test_subscribe_duplicate_state_write_does_not_broadcast(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    test_entity: TodoListEntity,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test that unchanged items on update interval do not broadcast duplicates."""
    await create_mock_platform(hass, [test_entity])

    client = await hass_ws_client(hass)

    await client.send_json_auto_id(
        {
            "type": "todo/item/subscribe",
            "entity_id": test_entity.entity_id,
        }
    )
    msg = await client.receive_json()
    assert msg["success"]
    subscription_id = msg["id"]

    # Initial update
    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["type"] == "event"
    assert len(msg["event"]["items"]) == 2

    # Advance time to trigger the entity platform's polling update interval (60s)
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # The update interval ran, but items did not change: no broadcast should occur.
    # The next message received should be the pong for our ping.
    await client.send_json_auto_id({"type": "ping"})
    msg = await client.receive_json()
    assert msg["type"] == "pong"

    # Now update items and advance time again
    assert test_entity.todo_items is not None
    test_entity._attr_todo_items = [
        *test_entity.todo_items,
        TodoItem(summary="Item #3", uid="3", status=TodoItemStatus.NEEDS_ACTION),
    ]
    freezer.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Items changed, so a broadcast should now occur
    msg = await client.receive_json()
    assert msg["id"] == subscription_id
    assert msg["type"] == "event"
    assert len(msg["event"]["items"]) == 3


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(todo, id="todo"),
        pytest.param(todo.const, id="todo.const"),
    ],
)
@pytest.mark.parametrize(
    "replacement",
    [
        pytest.param(TodoServiceArgument.DESCRIPTION, id="ATTR_DESCRIPTION"),
        pytest.param(TodoServiceArgument.DUE_DATE, id="ATTR_DUE_DATE"),
        pytest.param(TodoServiceArgument.DUE_DATETIME, id="ATTR_DUE_DATETIME"),
        pytest.param(TodoServiceArgument.ITEM, id="ATTR_ITEM"),
        pytest.param(TodoServiceArgument.RENAME, id="ATTR_RENAME"),
        pytest.param(TodoServiceArgument.STATUS, id="ATTR_STATUS"),
    ],
)
def test_deprecated_constants(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
    replacement: TodoServiceArgument,
) -> None:
    """Test deprecated constants."""
    import_and_test_deprecated_constant_enum(
        caplog, module, replacement, "ATTR_", "2028.2.0"
    )


@pytest.mark.parametrize(
    "module",
    [
        pytest.param(todo, id="todo"),
        pytest.param(todo.const, id="todo.const"),
    ],
)
def test_deprecated_todo_services_alias(
    caplog: pytest.LogCaptureFixture,
    module: ModuleType,
) -> None:
    """Test the deprecated TodoServices alias."""
    import_and_test_deprecated_alias(
        caplog,
        module,
        "TodoServices",
        TodoService,
        "2028.2.0",
        replacement_name="homeassistant.components.todo.TodoService",
    )
