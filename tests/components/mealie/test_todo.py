"""Tests for the Mealie todo."""

from datetime import timedelta
from unittest.mock import AsyncMock, call, patch

from aiomealie import (
    Ingredient,
    IngredientConfidence,
    MealieError,
    MutateShoppingItem,
    ParsedIngredient,
    RegisteredParser,
    ShoppingListsResponse,
    Unit,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_load_fixture,
    snapshot_platform,
)
from pytest_homeassistant.typing import WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.mealie import DOMAIN
from homeassistant.components.mealie.const import (
    CONF_PARSE_TODO_EDIT,
    CONF_PARSE_TODO_NEW,
)
from homeassistant.components.todo import (
    DOMAIN as TODO_DOMAIN,
    TodoServiceArgument,
    TodoServices,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from . import setup_integration


async def test_entities(
    hass: HomeAssistant,
    snapshot: SnapshotAssertion,
    entity_registry: er.EntityRegistry,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test todo entities."""
    with patch("homeassistant.components.mealie.PLATFORMS", [Platform.TODO]):
        await setup_integration(hass, mock_config_entry)

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_food_item_uses_concise_summary(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a food item uses its name and keeps shopping and food details."""
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    shopping_item.food.plural_name = "acorn squashes"
    shopping_item.food.description = "Best roasted with olive oil"
    food_matching_display = mock_mealie_client.get_shopping_items.return_value.items[2]
    food_matching_display.food.description = "A purple variety of eggplant"

    await setup_integration(hass, mock_config_entry)

    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {},
        target={ATTR_ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
        return_response=True,
    )
    items = result["todo.mealie_supermarket"]["items"]
    item = next(item for item in items if item["uid"] == shopping_item.item_id)
    assert item["summary"] == "acorn squashes"
    assert item["description"] == "1 can acorn squash\n\nBest roasted with olive oil"

    food_without_plural = mock_mealie_client.get_shopping_items.return_value.items[3]
    item = next(item for item in items if item["uid"] == food_without_plural.item_id)
    assert item["summary"] == "flour"
    assert item["description"] == "1 US cup flour"

    item = next(item for item in items if item["uid"] == food_matching_display.item_id)
    assert item["summary"] == "aubergine"
    assert item["description"] == "A purple variety of eggplant"

    note_item = mock_mealie_client.get_shopping_items.return_value.items[0]
    item = next(item for item in items if item["uid"] == note_item.item_id)
    assert item["summary"] == "2 Apples"
    assert item.get("description") is None


async def test_complete_concise_food_item_preserves_structured_data(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test completing a concise food item does not convert it to a note."""
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    shopping_item.food.plural_name = "acorn squashes"

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ITEM: shopping_item.item_id, ATTR_STATUS: "completed"},
        target={ATTR_ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.parse_ingredient.assert_not_awaited()
    updated_item = mock_mealie_client.update_shopping_item.call_args.args[1]
    assert updated_item.food_id == shopping_item.food_id
    assert updated_item.quantity == shopping_item.quantity
    assert updated_item.unit_id == shopping_item.unit_id
    assert updated_item.checked is True


@pytest.mark.parametrize(
    ("service", "data", "method"),
    [
        (
            TodoServices.ADD_ITEM,
            {TodoServiceArgument.ITEM: "Soda"},
            "add_shopping_item",
        ),
        (
            TodoServices.UPDATE_ITEM,
            {
                TodoServiceArgument.ITEM: "aubergine",
                TodoServiceArgument.RENAME: "Eggplant",
                TodoServiceArgument.STATUS: "completed",
            },
            "update_shopping_item",
        ),
        (
            TodoServices.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: "aubergine"},
            "delete_shopping_item",
        ),
    ],
)
async def test_todo_actions(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    service: str,
    data: dict[str, str],
    method: str,
) -> None:
    """Test todo actions."""
    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        service,
        data,
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    getattr(mock_mealie_client, method).assert_called_once()


async def test_add_todo_item_parsed(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding a parsed To-do item."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={**mock_config_entry.options, "parser": RegisteredParser.BRUTE},
    )
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=1.0,
            note="",
            title="acorn squash",
            display="1 can acorn squash",
            unit=shopping_item.unit,
            food=shopping_item.food,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=1.0),
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "1 can acorn squash"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            is_food=True,
            food_id="09322430-d24c-4b1a-abb6-22b6ed3a88f5",
            unit_id="7bf539d4-fc78-48bc-b48e-c35ccccec34a",
            quantity=1.0,
        )
    )
    mock_mealie_client.parse_ingredient.assert_awaited_once_with(
        "1 can acorn squash", parser=RegisteredParser.BRUTE
    )


async def test_add_todo_item_parser_disabled(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test adding a to-do item without parsing."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_PARSE_TODO_NEW: False,
        },
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Misc Item"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.parse_ingredient.assert_not_awaited()
    mock_mealie_client.add_shopping_item.assert_called_once()


async def test_add_todo_item_parse_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test falling back when adding an item cannot be parsed."""
    mock_mealie_client.parse_ingredient.return_value = None

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Misc Item"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            note="Misc Item",
            quantity=0.0,
        )
    )


async def test_add_todo_item_low_confidence_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test falling back when parsing has low confidence."""
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=0.0,
            note="",
            title="Misc Item",
            display="Misc Item",
            unit=None,
            food=None,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=0.0),
    )

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Misc Item"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            note="Misc Item",
            quantity=0.0,
        )
    )


async def test_add_todo_item_without_food_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test falling back when parsing finds no food."""
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=1.0,
            note="",
            title="Misc Item",
            display="1 Misc Item",
            unit=None,
            food=None,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=1.0),
    )

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Misc Item"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            note="Misc Item",
            quantity=0.0,
        )
    )


async def test_add_todo_item_without_unit_id_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Preserve the original item when a parsed unit cannot be linked."""
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=1.0,
            note="",
            title="chicken",
            display="1 kg chicken",
            unit=Unit(name="kg"),
            food=shopping_item.food,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=1.0),
    )

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "1 kg chicken"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            note="1 kg chicken",
            quantity=0.0,
        )
    )


async def test_add_todo_item_parse_error_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test falling back when ingredient parsing raises an error."""
    mock_mealie_client.parse_ingredient.side_effect = MealieError

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {TodoServiceArgument.ITEM: "Misc Item"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.add_shopping_item.assert_called_once_with(
        MutateShoppingItem(
            list_id="27edbaab-2ec6-441f-8490-0283ea77585f",
            position=1,
            note="Misc Item",
            quantity=0.0,
        )
    )
    assert "Unable to parse to-do item Misc Item" in caplog.text


async def test_update_todo_item_parsed(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test updating an item with parsed data."""
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=1.0,
            note="",
            title="acorn squash",
            display="1 can acorn squash",
            unit=shopping_item.unit,
            food=shopping_item.food,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=1.0),
    )

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: "aubergine",
            TodoServiceArgument.RENAME: "1 can acorn squash",
        },
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.update_shopping_item.assert_called_once_with(
        "69913b9a-7c75-4935-abec-297cf7483f88",
        MutateShoppingItem(
            item_id="69913b9a-7c75-4935-abec-297cf7483f88",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            position=2,
            is_food=True,
            food_id="09322430-d24c-4b1a-abb6-22b6ed3a88f5",
            unit_id="7bf539d4-fc78-48bc-b48e-c35ccccec34a",
            quantity=1.0,
            checked=False,
        ),
    )


async def test_update_todo_item_parser_disabled(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test updating a to-do item without parsing."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            CONF_PARSE_TODO_EDIT: False,
        },
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "aubergine", TodoServiceArgument.RENAME: "Eggplant"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.parse_ingredient.assert_not_awaited()
    mock_mealie_client.update_shopping_item.assert_called_once()


async def test_update_todo_item_parse_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test falling back when updating an item cannot be parsed."""
    mock_mealie_client.parse_ingredient.return_value = None

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "aubergine", TodoServiceArgument.RENAME: "Eggplant"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.update_shopping_item.assert_called_once_with(
        "69913b9a-7c75-4935-abec-297cf7483f88",
        MutateShoppingItem(
            item_id="69913b9a-7c75-4935-abec-297cf7483f88",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="Eggplant",
            display="aubergine",
            quantity=0.0,
            position=2,
            is_food=False,
            disable_amount=False,
            food_id=None,
            checked=False,
        ),
    )


async def test_update_todo_item_without_unit_id_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Preserve a renamed item's unit when the parsed unit has no ID."""
    shopping_item = mock_mealie_client.get_shopping_items.return_value.items[1]
    mock_mealie_client.parse_ingredient.return_value = ParsedIngredient(
        ingredient=Ingredient(
            quantity=1.0,
            note="",
            title="chicken",
            display="1 kg chicken",
            unit=Unit(name="kg"),
            food=shopping_item.food,
            reference_id="",
        ),
        confidence=IngredientConfidence(average=1.0),
    )

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {
            TodoServiceArgument.ITEM: "aubergine",
            TodoServiceArgument.RENAME: "1 kg chicken",
        },
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.update_shopping_item.assert_called_once_with(
        "69913b9a-7c75-4935-abec-297cf7483f88",
        MutateShoppingItem(
            item_id="69913b9a-7c75-4935-abec-297cf7483f88",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="1 kg chicken",
            display="aubergine",
            quantity=0.0,
            position=2,
            is_food=False,
            disable_amount=False,
            food_id=None,
            checked=False,
        ),
    )


async def test_update_todo_item_parse_error_fallback(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test falling back when updating an item raises a parsing error."""
    mock_mealie_client.parse_ingredient.side_effect = MealieError

    await setup_integration(hass, mock_config_entry)

    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {TodoServiceArgument.ITEM: "aubergine", TodoServiceArgument.RENAME: "Eggplant"},
        target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
        blocking=True,
    )

    mock_mealie_client.update_shopping_item.assert_called_once_with(
        "69913b9a-7c75-4935-abec-297cf7483f88",
        MutateShoppingItem(
            item_id="69913b9a-7c75-4935-abec-297cf7483f88",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="Eggplant",
            display="aubergine",
            quantity=0.0,
            position=2,
            is_food=False,
            disable_amount=False,
            food_id=None,
            checked=False,
        ),
    )
    assert "Unable to parse to-do item Eggplant" in caplog.text


async def test_add_todo_list_item_error(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for failing to add a To-do Item."""
    await setup_integration(hass, mock_config_entry)

    mock_mealie_client.add_shopping_item.side_effect = MealieError

    with pytest.raises(
        HomeAssistantError, match="An error occurred adding an item to Supermarket"
    ):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.ADD_ITEM,
            {TodoServiceArgument.ITEM: "Soda"},
            target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
            blocking=True,
        )


async def test_update_todo_list_item_error(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for failing to update a To-do Item."""
    await setup_integration(hass, mock_config_entry)

    mock_mealie_client.update_shopping_item.side_effect = MealieError

    with pytest.raises(
        HomeAssistantError, match="An error occurred updating an item in Supermarket"
    ):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {
                TodoServiceArgument.ITEM: "aubergine",
                TodoServiceArgument.RENAME: "Eggplant",
                TodoServiceArgument.STATUS: "completed",
            },
            target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
            blocking=True,
        )


async def test_update_non_existent_item(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for updating a non-existent To-do Item."""
    await setup_integration(hass, mock_config_entry)

    with pytest.raises(
        ServiceValidationError, match="Unable to find to-do list item: eggplant"
    ):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {
                TodoServiceArgument.ITEM: "eggplant",
                TodoServiceArgument.RENAME: "Aubergine",
                TodoServiceArgument.STATUS: "completed",
            },
            target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
            blocking=True,
        )


async def test_delete_todo_list_item_error(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test for failing to delete a To-do Item."""
    await setup_integration(hass, mock_config_entry)

    mock_mealie_client.delete_shopping_item = AsyncMock()
    mock_mealie_client.delete_shopping_item.side_effect = MealieError

    with pytest.raises(
        HomeAssistantError, match="An error occurred deleting an item in Supermarket"
    ):
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.REMOVE_ITEM,
            {TodoServiceArgument.ITEM: "aubergine"},
            target={TargetKey.ENTITY_ID: "todo.mealie_supermarket"},
            blocking=True,
        )


async def test_moving_todo_item(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test for moving a To-do Item to place."""
    await setup_integration(hass, mock_config_entry)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.mealie_supermarket",
            "uid": "f45430f7-3edf-45a9-a50f-73bb375090be",
            "previous_uid": "84d8fd74-8eb0-402e-84b6-71f251bfb7cc",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success")
    assert resp.get("result") is None

    assert mock_mealie_client.update_shopping_item.call_count == 4
    calls = mock_mealie_client.update_shopping_item.mock_calls

    assert calls[0] == call(
        "84d8fd74-8eb0-402e-84b6-71f251bfb7cc",
        MutateShoppingItem(
            item_id="84d8fd74-8eb0-402e-84b6-71f251bfb7cc",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="",
            display=None,
            checked=False,
            position=0,
            is_food=True,
            disable_amount=None,
            quantity=1.0,
            label_id=None,
            food_id="09322430-d24c-4b1a-abb6-22b6ed3a88f5",
            unit_id="7bf539d4-fc78-48bc-b48e-c35ccccec34a",
        ),
    )

    assert calls[1] == call(
        "f45430f7-3edf-45a9-a50f-73bb375090be",
        MutateShoppingItem(
            item_id="f45430f7-3edf-45a9-a50f-73bb375090be",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="Apples",
            display=None,
            checked=False,
            position=1,
            quantity=2.0,
            label_id=None,
            food_id=None,
            unit_id=None,
        ),
    )

    assert calls[2] == call(
        "69913b9a-7c75-4935-abec-297cf7483f88",
        MutateShoppingItem(
            item_id="69913b9a-7c75-4935-abec-297cf7483f88",
            list_id="9ce096fe-ded2-4077-877d-78ba450ab13e",
            note="",
            display=None,
            checked=False,
            position=2,
            is_food=True,
            disable_amount=None,
            quantity=0.0,
            label_id=None,
            food_id="96801494-4e26-4148-849a-8155deb76327",
            unit_id=None,
        ),
    )


async def test_not_moving_todo_item(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test for moving a To-do Item to the same place."""
    await setup_integration(hass, mock_config_entry)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.mealie_supermarket",
            "uid": "f45430f7-3edf-45a9-a50f-73bb375090be",
            "previous_uid": "f45430f7-3edf-45a9-a50f-73bb375090be",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success")
    assert resp.get("result") is None

    assert mock_mealie_client.update_shopping_item.call_count == 0


async def test_moving_todo_item_invalid_uid(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test for moving a To-do Item to place with invalid UID."""
    await setup_integration(hass, mock_config_entry)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.mealie_supermarket",
            "uid": "cheese",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success") is False
    assert resp.get("result") is None
    assert resp["error"]["code"] == "failed"
    assert resp["error"]["message"] == "Item cheese not found"

    assert mock_mealie_client.update_shopping_item.call_count == 0


async def test_moving_todo_item_invalid_previous_uid(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test for moving a To-do Item to place with invalid previous UID."""
    await setup_integration(hass, mock_config_entry)

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "todo/item/move",
            "entity_id": "todo.mealie_supermarket",
            "uid": "f45430f7-3edf-45a9-a50f-73bb375090be",
            "previous_uid": "cheese",
        }
    )
    resp = await client.receive_json()
    assert resp.get("id") == 1
    assert resp.get("success") is False
    assert resp.get("result") is None
    assert resp["error"]["code"] == "failed"
    assert resp["error"]["message"] == "Item cheese not found"

    assert mock_mealie_client.update_shopping_item.call_count == 0


async def test_runtime_management(
    hass: HomeAssistant,
    mock_mealie_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test for creating and deleting shopping lists."""
    response = ShoppingListsResponse.from_json(
        await async_load_fixture(hass, "get_shopping_lists.json", DOMAIN)
    ).items
    mock_mealie_client.get_shopping_lists.return_value = ShoppingListsResponse(
        items=[response[0]]
    )
    await setup_integration(hass, mock_config_entry)
    assert hass.states.get("todo.mealie_supermarket") is not None
    assert hass.states.get("todo.mealie_special_groceries") is None

    mock_mealie_client.get_shopping_lists.return_value = ShoppingListsResponse(
        items=response[0:2]
    )
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("todo.mealie_special_groceries") is not None

    mock_mealie_client.get_shopping_lists.return_value = ShoppingListsResponse(
        items=[response[0]]
    )
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("todo.mealie_special_groceries") is None
