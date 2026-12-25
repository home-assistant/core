"""Tests for AnyList todo entities."""

import asyncio
from operator import attrgetter
from unittest.mock import MagicMock

from aioanylist import AnyListError, AuthenticationError, Domain, TransportError
from aioanylist.proto import PB
import pytest
from pytest_homeassistant.common import MockConfigEntry, snapshot_platform
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.any_list.const import DOMAIN
from homeassistant.components.todo import (
    DOMAIN as TODO_DOMAIN,
    TodoService,
    TodoServiceArgument,
    intent as todo_intent,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, intent
from homeassistant.setup import async_setup_component

from . import setup_integration
from .conftest import ENTITY_ID, ITEM_ID, LIST_ID


async def test_todo_entity(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the AnyList shopping list entity."""
    await setup_integration(hass, mock_config_entry)

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "1"
    assert state.name == "AnyList Groceries"

    entry = entity_registry.async_get(ENTITY_ID)
    assert entry is not None
    assert entry.unique_id == f"{mock_config_entry.unique_id}_{LIST_ID}"
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_existing_list_keeps_identity_and_custom_alias(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Link an existing list without changing its ID or custom alias."""
    mock_config_entry.add_to_hass(hass)
    existing = entity_registry.async_get_or_create(
        TODO_DOMAIN,
        DOMAIN,
        f"{mock_config_entry.unique_id}_{LIST_ID}",
        config_entry=mock_config_entry,
        has_entity_name=True,
        original_name="Groceries",
        suggested_object_id="shopping",
    )
    entity_registry.async_update_entity(
        existing.entity_id, aliases=[er.COMPUTED_NAME, "Market list"]
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    (device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    assert device.entry_type is dr.DeviceEntryType.SERVICE
    assert device.identifiers == {(DOMAIN, mock_config_entry.unique_id)}
    assert (entry := entity_registry.async_get(existing.entity_id)) is not None
    assert entry.id == existing.id
    assert entry.unique_id == existing.unique_id
    assert entry.device_id == device.id
    assert hass.states.get(existing.entity_id) is not None
    assert er.async_get_entity_aliases(hass, entry) == [
        "AnyList Groceries",
        "Market list",
    ]

    assert await async_setup_component(hass, "homeassistant", {})
    await todo_intent.async_setup_intents(hass)
    response = await intent.async_handle(
        hass,
        "test",
        todo_intent.INTENT_LIST_ADD_ITEM,
        {"item": {"value": "Apples"}, "name": {"value": "Market list"}},
        assistant="conversation",
    )
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    mock_anylist_client.lists.add_item.assert_awaited_once_with(
        LIST_ID, "Apples", details=None
    )

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (entry := entity_registry.async_get(existing.entity_id)) is not None
    assert entry.id == existing.id
    assert entry.device_id == device.id
    assert entry.aliases == [er.COMPUTED_NAME, "Market list"]
    assert hass.states.get(existing.entity_id) is not None


async def test_lists_are_grouped_by_account(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Keep lists with the same remote ID on separate account devices."""
    second_entry = MockConfigEntry(
        domain=DOMAIN, unique_id="user-456", data=dict(mock_config_entry.data)
    )
    await setup_integration(hass, mock_config_entry)
    await setup_integration(hass, second_entry)

    (first_device,) = dr.async_entries_for_config_entry(
        device_registry, mock_config_entry.entry_id
    )
    (second_device,) = dr.async_entries_for_config_entry(
        device_registry, second_entry.entry_id
    )
    assert first_device.id != second_device.id
    assert (first_list := entity_registry.async_get(ENTITY_ID)) is not None
    assert first_list.device_id == first_device.id
    assert (
        second_list_id := entity_registry.async_get_entity_id(
            TODO_DOMAIN, DOMAIN, f"{second_entry.unique_id}_{LIST_ID}"
        )
    ) is not None
    assert (second_list := entity_registry.async_get(second_list_id)) is not None
    assert second_list.device_id == second_device.id


async def test_add_item(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Test adding an AnyList item through the todo service."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.ADD_ITEM,
        {
            TodoServiceArgument.ITEM: "Apples",
            TodoServiceArgument.DESCRIPTION: "Honeycrisp",
        },
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_anylist_client.lists.add_item.assert_awaited_once_with(
        LIST_ID,
        "Apples",
        details="Honeycrisp",
    )


async def test_update_item(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Test renaming, completing, and editing details on an AnyList item."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: ITEM_ID,
            TodoServiceArgument.RENAME: "Oat milk",
            TodoServiceArgument.STATUS: "completed",
            TodoServiceArgument.DESCRIPTION: "Unsweetened",
        },
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_anylist_client.lists.rename_item.assert_awaited_once_with(
        LIST_ID, ITEM_ID, "Oat milk", flush=False
    )
    mock_anylist_client.lists.set_checked.assert_awaited_once_with(
        LIST_ID, ITEM_ID, True, flush=False
    )
    mock_anylist_client.lists.set_details.assert_awaited_once_with(
        LIST_ID, ITEM_ID, "Unsweetened", flush=False
    )
    mock_anylist_client.flush.assert_awaited_once()


async def test_update_item_deleted_before_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Return a translated error if an item disappears before the write."""
    await setup_integration(hass, mock_config_entry)
    mock_anylist_client.lists.item.side_effect = None
    mock_anylist_client.lists.item.return_value = None

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoService.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: ITEM_ID, TodoServiceArgument.RENAME: "Oat milk"},
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_domain == TODO_DOMAIN
    assert err.value.translation_key == "item_not_found"
    assert err.value.translation_placeholders == {"item": ITEM_ID}
    mock_anylist_client.lists.rename_item.assert_not_awaited()
    mock_anylist_client.flush.assert_not_awaited()


async def test_delete_items(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Test deleting AnyList items through the todo service."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.REMOVE_ITEM,
        {TodoServiceArgument.ITEM: ITEM_ID},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )

    mock_anylist_client.lists.bulk_remove_items.assert_awaited_once_with(
        LIST_ID, [ITEM_ID]
    )


@pytest.mark.parametrize(
    ("intent_type", "item", "sdk_method"),
    [
        pytest.param(todo_intent.INTENT_LIST_ADD_ITEM, "apples", "add_item", id="add"),
        pytest.param(
            todo_intent.INTENT_LIST_COMPLETE_ITEM, "milk", "set_checked", id="complete"
        ),
        pytest.param(
            todo_intent.INTENT_LIST_REMOVE_ITEM,
            "milk",
            "bulk_remove_items",
            id="remove",
        ),
    ],
)
async def test_assist_waits_for_service_write(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    intent_type: str,
    item: str,
    sdk_method: str,
) -> None:
    """Assist writes wait for an in-flight todo service to finish flushing."""
    assert await async_setup_component(hass, "homeassistant", {})
    await setup_integration(hass, mock_config_entry)
    await todo_intent.async_setup_intents(hass)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_flush() -> None:
        entered.set()
        await release.wait()

    lists = mock_anylist_client.lists
    mutation = getattr(lists, sdk_method)
    mock_anylist_client.flush.side_effect = slow_flush

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(
            hass.services.async_call(
                TODO_DOMAIN,
                TodoService.UPDATE_ITEM,
                {
                    TodoServiceArgument.ITEM: ITEM_ID,
                    TodoServiceArgument.RENAME: "Oat milk",
                },
                target={TargetKey.ENTITY_ID: ENTITY_ID},
                blocking=True,
            )
        )
        async with asyncio.timeout(5):
            await entered.wait()

        # Start the intent synchronously up to its first blocking await.
        assist = tasks.create_task(
            intent.async_handle(
                hass,
                "test",
                intent_type,
                {"item": {"value": item}, "name": {"value": "AnyList Groceries"}},
                assistant="conversation",
            ),
            eager_start=True,
        )
        mutation.assert_not_awaited()
        lists.item.assert_called_once_with(LIST_ID, ITEM_ID)
        release.set()

    assert assist.result().response_type is intent.IntentResponseType.ACTION_DONE
    mutation.assert_awaited_once()


@pytest.mark.parametrize(
    ("service", "data", "method", "translation_key"),
    [
        (
            TodoService.ADD_ITEM,
            {TodoServiceArgument.ITEM: "Apples"},
            "lists.add_item",
            "add_item_failed",
        ),
        (
            TodoService.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: ITEM_ID, TodoServiceArgument.RENAME: "Oat milk"},
            "flush",
            "update_item_failed",
        ),
        (
            TodoService.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: ITEM_ID},
            "lists.bulk_remove_items",
            "delete_item_failed",
        ),
    ],
)
@pytest.mark.parametrize("error", [AnyListError(), TimeoutError()])
async def test_todo_action_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    service: str,
    data: dict[str, str],
    method: str,
    translation_key: str,
    error: Exception,
) -> None:
    """Test AnyList mutation errors are translated to Home Assistant errors."""
    await setup_integration(hass, mock_config_entry)
    attrgetter(method)(mock_anylist_client).side_effect = error

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            service,
            data,
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )

    assert err.value.translation_domain == "any_list"
    assert err.value.translation_key == translation_key


@pytest.mark.parametrize(
    ("service", "data", "method"),
    [
        pytest.param(
            TodoService.ADD_ITEM,
            {TodoServiceArgument.ITEM: "Apples"},
            "lists.add_item",
            id="add",
        ),
        pytest.param(
            TodoService.UPDATE_ITEM,
            {TodoServiceArgument.ITEM: ITEM_ID, TodoServiceArgument.RENAME: "Oat milk"},
            "flush",
            id="update",
        ),
        pytest.param(
            TodoService.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: ITEM_ID},
            "lists.bulk_remove_items",
            id="remove",
        ),
    ],
)
async def test_todo_action_auth_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    service: str,
    data: dict[str, str],
    method: str,
) -> None:
    """Test an authentication error in an action starts a reauth flow."""
    await setup_integration(hass, mock_config_entry)
    attrgetter(method)(mock_anylist_client).side_effect = AuthenticationError()

    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            service,
            data,
            target={TargetKey.ENTITY_ID: ENTITY_ID},
            blocking=True,
        )
    await hass.async_block_till_done()

    assert err.value.translation_domain == "any_list"
    assert err.value.translation_key == "authentication_failed"
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == mock_config_entry.entry_id


async def test_stale_list_entity_removed_on_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test a list deleted while Home Assistant was offline is removed on startup."""
    mock_config_entry.add_to_hass(hass)
    stale_unique_id = f"{mock_config_entry.unique_id}_deleted-list"
    stale = entity_registry.async_get_or_create(
        TODO_DOMAIN,
        "any_list",
        stale_unique_id,
        config_entry=mock_config_entry,
        suggested_object_id="deleted_list",
    )
    assert entity_registry.async_get(stale.entity_id) is not None

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert (
        entity_registry.async_get_entity_id(TODO_DOMAIN, "any_list", stale_unique_id)
        is None
    )


async def test_realtime_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Test a realtime AnyList sync updates the todo entity without polling."""
    await setup_integration(hass, mock_config_entry)
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "1"

    item = mock_anylist_client.state.get_item(LIST_ID, ITEM_ID)
    assert item is not None
    item.checked = True

    await mock_anylist_client.sync_listener({Domain.SHOPPING_LISTS})
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == "0"
    mock_anylist_client.refresh.assert_not_awaited()


async def test_dynamic_lists(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test shopping lists added and removed remotely update entities dynamically."""
    await setup_integration(hass, mock_config_entry)

    second_list = PB.ShoppingList(identifier="list-2", name="Hardware")
    mock_anylist_client.state.shopping_lists["list-2"] = second_list
    await mock_anylist_client.sync_listener({Domain.SHOPPING_LISTS})
    await hass.async_block_till_done()
    assert hass.states.get("todo.anylist_hardware") is not None
    assert (first := entity_registry.async_get(ENTITY_ID)) is not None
    assert (second := entity_registry.async_get("todo.anylist_hardware")) is not None
    assert first.device_id is not None
    assert second.device_id == first.device_id

    del mock_anylist_client.state.shopping_lists["list-2"]
    await mock_anylist_client.sync_listener({Domain.SHOPPING_LISTS})
    await hass.async_block_till_done()
    assert hass.states.get("todo.anylist_hardware") is None


async def test_list_rename(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Test a remotely renamed shopping list updates the entity name."""
    await setup_integration(hass, mock_config_entry)
    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert state.name == "AnyList Groceries"

    mock_anylist_client.state.shopping_lists[LIST_ID].name = "Weekly shop"
    await mock_anylist_client.sync_listener({Domain.SHOPPING_LISTS})
    await hass.async_block_till_done()

    assert (state := hass.states.get(ENTITY_ID)) is not None
    assert state.name == "AnyList Weekly shop"


async def test_inflight_write_preserves_outage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Completing a write after a disconnect cannot restore availability."""
    await setup_integration(hass, mock_config_entry)

    async def add_item(*args: object, **kwargs: object) -> None:
        mock_anylist_client.realtime.connected.clear()
        mock_anylist_client.realtime_error_listener(TransportError())
        assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_anylist_client.lists.add_item.side_effect = add_item
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Apples"},
        target={TargetKey.ENTITY_ID: ENTITY_ID},
        blocking=True,
    )
    await hass.async_block_till_done()
    mock_anylist_client.lists.add_item.assert_awaited_once()
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    mock_anylist_client.realtime.connected.set()
    mock_anylist_client.sync_status_listener(None)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY_ID).state != STATE_UNAVAILABLE
