"""Test for todo platform of the Bring! integration."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

from bring_api import BringItemOperation, BringItemsResponse, BringRequestException
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_load_fixture,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.bring.const import DOMAIN
from homeassistant.components.todo import (
    DOMAIN as TODO_DOMAIN,
    TodoService,
    TodoServiceArgument,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .conftest import INSTALLATION_ID


@pytest.fixture(autouse=True)
def todo_only() -> Generator[None]:
    """Enable only the todo platform."""
    with patch(
        "homeassistant.components.bring.PLATFORMS",
        [Platform.TODO],
    ):
        yield


@pytest.mark.usefixtures("mock_bring_client")
async def test_todo(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_bring_client: AsyncMock,
) -> None:
    """Snapshot test states of todo platform."""
    mock_bring_client.get_list.side_effect = [
        BringItemsResponse.from_json(
            await async_load_fixture(hass, "items.json", DOMAIN)
        ),
        BringItemsResponse.from_json(
            await async_load_fixture(hass, "items2.json", DOMAIN)
        ),
    ]
    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    await snapshot_platform(
        hass, entity_registry, snapshot, bring_config_entry.entry_id
    )


@pytest.mark.usefixtures("mock_uuid")
async def test_add_item(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test add item to list."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED
    mock_bring_client.load_lists.reset_mock()
    mock_bring_client.get_list.reset_mock()

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.ADD_ITEM,
        service_data={
            TodoServiceArgument.ITEM: "Äpfel",
            TodoServiceArgument.DESCRIPTION: "rot",
        },
        target={TargetKey.ENTITY_ID: "todo.einkauf"},
        blocking=True,
    )

    # only the changed list is reloaded
    mock_bring_client.load_lists.assert_not_awaited()
    mock_bring_client.get_list.assert_awaited_once_with(
        "e542eef6-dba7-4c31-a52c-29e6ab9d83a5"
    )
    mock_bring_client.save_item.assert_called_once_with(
        "e542eef6-dba7-4c31-a52c-29e6ab9d83a5",
        "Äpfel",
        "rot",
        "b669ad23-606a-4652-b302-995d34b1cb1c",
        sender=INSTALLATION_ID,
    )


async def test_add_item_exception(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test add item to list with exception."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    mock_bring_client.save_item.side_effect = BringRequestException
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoService.ADD_ITEM,
            service_data={
                TodoServiceArgument.ITEM: "Äpfel",
                TodoServiceArgument.DESCRIPTION: "rot",
            },
            target={TargetKey.ENTITY_ID: "todo.einkauf"},
            blocking=True,
        )
    assert err.value.translation_key == "todo_save_item_failed"
    assert err.value.translation_placeholders == {"name": "Äpfel"}


@pytest.mark.usefixtures("mock_uuid")
async def test_update_item(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test update item."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.UPDATE_ITEM,
        service_data={
            TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de",
            TodoServiceArgument.RENAME: "Paprika",
            TodoServiceArgument.DESCRIPTION: "Rot",
        },
        target={TargetKey.ENTITY_ID: "todo.einkauf"},
        blocking=True,
    )

    mock_bring_client.batch_update_list.assert_called_once_with(
        "e542eef6-dba7-4c31-a52c-29e6ab9d83a5",
        {
            "itemId": "Paprika",
            "spec": "Rot",
            "uuid": "b5d0790b-5f32-4d5c-91da-e29066f167de",
        },
        BringItemOperation.ADD,
        sender=INSTALLATION_ID,
    )


async def test_update_item_exception(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test update item with exception."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    mock_bring_client.batch_update_list.side_effect = BringRequestException
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoService.UPDATE_ITEM,
            service_data={
                TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de",
                TodoServiceArgument.RENAME: "Paprika",
                TodoServiceArgument.DESCRIPTION: "Rot",
            },
            target={TargetKey.ENTITY_ID: "todo.einkauf"},
            blocking=True,
        )
    assert err.value.translation_key == "todo_update_item_failed"
    assert err.value.translation_placeholders == {"name": "Paprika"}


@pytest.mark.usefixtures("mock_uuid")
async def test_rename_item(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test rename item."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.UPDATE_ITEM,
        service_data={
            TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de",
            TodoServiceArgument.RENAME: "Gurke",
            TodoServiceArgument.DESCRIPTION: "",
        },
        target={TargetKey.ENTITY_ID: "todo.einkauf"},
        blocking=True,
    )

    mock_bring_client.batch_update_list.assert_called_once_with(
        "e542eef6-dba7-4c31-a52c-29e6ab9d83a5",
        [
            {
                "itemId": "Paprika",
                "spec": "",
                "uuid": "b5d0790b-5f32-4d5c-91da-e29066f167de",
                "operation": BringItemOperation.REMOVE,
            },
            {
                "itemId": "Gurke",
                "spec": "",
                "uuid": "b669ad23-606a-4652-b302-995d34b1cb1c",
                "operation": BringItemOperation.ADD,
            },
        ],
        sender=INSTALLATION_ID,
    )


async def test_rename_item_exception(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test rename item with exception."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    mock_bring_client.batch_update_list.side_effect = BringRequestException
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoService.UPDATE_ITEM,
            service_data={
                TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de",
                TodoServiceArgument.RENAME: "Gurke",
                TodoServiceArgument.DESCRIPTION: "",
            },
            target={TargetKey.ENTITY_ID: "todo.einkauf"},
            blocking=True,
        )
    assert err.value.translation_key == "todo_rename_item_failed"
    assert err.value.translation_placeholders == {"name": "Gurke"}


@pytest.mark.usefixtures("mock_uuid")
async def test_delete_items(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test delete item."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoService.REMOVE_ITEM,
        service_data={TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de"},
        target={TargetKey.ENTITY_ID: "todo.einkauf"},
        blocking=True,
    )

    mock_bring_client.batch_update_list.assert_called_once_with(
        "e542eef6-dba7-4c31-a52c-29e6ab9d83a5",
        [
            {
                "itemId": "b5d0790b-5f32-4d5c-91da-e29066f167de",
                "spec": "",
                "uuid": "b5d0790b-5f32-4d5c-91da-e29066f167de",
            },
        ],
        BringItemOperation.REMOVE,
        sender=INSTALLATION_ID,
    )


async def test_delete_items_exception(
    hass: HomeAssistant,
    bring_config_entry: MockConfigEntry,
    mock_bring_client: AsyncMock,
) -> None:
    """Test delete item."""

    bring_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(bring_config_entry.entry_id)
    await hass.async_block_till_done()

    assert bring_config_entry.state is ConfigEntryState.LOADED
    mock_bring_client.batch_update_list.side_effect = BringRequestException
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoService.REMOVE_ITEM,
            service_data={
                TodoServiceArgument.ITEM: "b5d0790b-5f32-4d5c-91da-e29066f167de"
            },
            target={TargetKey.ENTITY_ID: "todo.einkauf"},
            blocking=True,
        )

    assert err.value.translation_key == "todo_delete_item_failed"
    assert err.value.translation_placeholders == {"count": "1"}
