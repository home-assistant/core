"""Test shopping list component."""

from http import HTTPStatus
import json
from pathlib import Path

import pytest
from pytest_homeassistant.common import async_capture_events
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.shopping_list import NoMatchingShoppingListItem
from homeassistant.components.shopping_list.common import _get_shopping_data
from homeassistant.components.shopping_list.const import DOMAIN
from homeassistant.components.shopping_list.services import (
    ShoppingListService,
    ShoppingListServiceArgument,
)
from homeassistant.components.websocket_api import (
    ERR_INVALID_FORMAT,
    ERR_NOT_FOUND,
    TYPE_RESULT,
)
from homeassistant.const import ATTR_NAME, EVENT_SHOPPING_LIST_UPDATED
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import intent


def assert_shopping_list_data(hass: HomeAssistant, snapshot: SnapshotAssertion) -> None:
    """Assert shopping list data matches snapshot."""
    path = Path(hass.config.path(".shopping_list.json"))
    if not path.exists():
        assert snapshot == "<file missing>"
    else:
        shopping_list_data = json.loads(path.read_text(encoding="utf-8"))
        for item in shopping_list_data:
            if "id" not in item:
                continue
            item["id"] = "<ANY>"
        assert shopping_list_data == snapshot


async def test_add_item(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test adding an item intent."""
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)

    response = await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": " beer "}}
    )
    assert len(_get_shopping_data(hass).items) == 1
    assert _get_shopping_data(hass).items[0]["name"] == "beer"  # name was trimmed
    assert len(events) == 1
    assert events[0].data["action"] == "add"

    # Response text is now handled by default conversation agent
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert_shopping_list_data(hass, snapshot)


async def test_remove_item(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test removing list items."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "cheese"}}
    )
    assert_shopping_list_data(hass, snapshot)

    assert len(_get_shopping_data(hass).items) == 2

    # Remove a single item
    item_id = _get_shopping_data(hass).items[0]["id"]
    await _get_shopping_data(hass).async_remove(item_id)
    assert_shopping_list_data(hass, snapshot)

    assert len(_get_shopping_data(hass).items) == 1

    item = _get_shopping_data(hass).items[0]
    assert item["name"] == "cheese"

    # Trying to remove the same item twice should fail
    with pytest.raises(NoMatchingShoppingListItem):
        await _get_shopping_data(hass).async_remove(item_id)
    assert_shopping_list_data(hass, snapshot)


async def test_update_list(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test updating all list items."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "cheese"}}
    )
    assert_shopping_list_data(hass, snapshot)

    # Update a single attribute, other attributes shouldn't change
    await _get_shopping_data(hass).async_update_list({"complete": True})

    beer = _get_shopping_data(hass).items[0]
    assert beer["name"] == "beer"
    assert beer["complete"] is True

    cheese = _get_shopping_data(hass).items[1]
    assert cheese["name"] == "cheese"
    assert cheese["complete"] is True

    # Update multiple attributes
    await _get_shopping_data(hass).async_update_list(
        {"name": "dupe", "complete": False}
    )
    assert_shopping_list_data(hass, snapshot)

    beer = _get_shopping_data(hass).items[0]
    assert beer["name"] == "dupe"
    assert beer["complete"] is False

    cheese = _get_shopping_data(hass).items[1]
    assert cheese["name"] == "dupe"
    assert cheese["complete"] is False


async def test_clear_completed_items(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test clear completed list items."""
    await intent.async_handle(
        hass,
        "test",
        "HassShoppingListAddItem",
        {"item": {"value": "beer"}},
    )

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "cheese"}}
    )
    assert_shopping_list_data(hass, snapshot)

    assert len(_get_shopping_data(hass).items) == 2

    # Update a single attribute, other attributes shouldn't change
    await _get_shopping_data(hass).async_update_list({"complete": True})
    assert_shopping_list_data(hass, snapshot)

    await _get_shopping_data(hass).async_clear_completed()
    assert_shopping_list_data(hass, snapshot)

    assert len(_get_shopping_data(hass).items) == 0


async def test_recent_items_intent(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test recent items."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "soda"}}
    )
    assert_shopping_list_data(hass, snapshot)

    response = await intent.async_handle(hass, "test", "HassShoppingListLastItems")
    assert_shopping_list_data(hass, snapshot)

    assert (
        response.speech["plain"]["speech"]
        == "These are the top 3 items on your shopping list: soda, wine, beer"
    )


async def test_deprecated_api_get_all(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)

    client = await hass_client()
    resp = await client.get("/api/shopping_list")
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert len(data) == 2
    assert data[0]["name"] == "beer"
    assert not data[0]["complete"]
    assert data[1]["name"] == "wine"
    assert not data[1]["complete"]


async def test_ws_get_items(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test get shopping_list items websocket command."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)

    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)

    await client.send_json({"id": 5, "type": "shopping_list/items"})
    msg = await client.receive_json()
    assert msg["success"] is True
    assert len(events) == 0
    assert_shopping_list_data(hass, snapshot)

    assert msg["id"] == 5
    assert msg["type"] == TYPE_RESULT
    assert msg["success"]
    data = msg["result"]
    assert len(data) == 2
    assert data[0]["name"] == "beer"
    assert not data[0]["complete"]
    assert data[1]["name"] == "wine"
    assert not data[1]["complete"]


async def test_deprecated_api_update(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)

    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]

    client = await hass_client()
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    resp = await client.post(
        f"/api/shopping_list/item/{beer_id}", json={"name": "soda"}
    )
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.OK
    assert len(events) == 1
    data = await resp.json()
    assert data == {"id": beer_id, "name": "soda", "complete": False}

    resp = await client.post(
        f"/api/shopping_list/item/{wine_id}", json={"complete": True}
    )
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.OK
    assert len(events) == 2
    data = await resp.json()
    assert data == {"id": wine_id, "name": "wine", "complete": True}

    beer, wine = _get_shopping_data(hass).items
    assert beer == {"id": beer_id, "name": "soda", "complete": False}
    assert wine == {"id": wine_id, "name": "wine", "complete": True}


async def test_ws_update_item(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test update shopping_list item websocket command."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)

    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json(
        {
            "id": 5,
            "type": "shopping_list/items/update",
            "item_id": beer_id,
            "name": "soda",
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    data = msg["result"]
    assert data == {"id": beer_id, "name": "soda", "complete": False}
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    await client.send_json(
        {
            "id": 6,
            "type": "shopping_list/items/update",
            "item_id": wine_id,
            "complete": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    data = msg["result"]
    assert data == {"id": wine_id, "name": "wine", "complete": True}
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)

    beer, wine = _get_shopping_data(hass).items
    assert beer == {"id": beer_id, "name": "soda", "complete": False}
    assert wine == {"id": wine_id, "name": "wine", "complete": True}


async def test_api_update_fails(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    assert_shopping_list_data(hass, snapshot)

    client = await hass_client()
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    resp = await client.post("/api/shopping_list/non_existing", json={"name": "soda"})
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.NOT_FOUND
    assert len(events) == 0

    beer_id = _get_shopping_data(hass).items[0]["id"]
    resp = await client.post(f"/api/shopping_list/item/{beer_id}", json={"name": 123})
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.BAD_REQUEST


async def test_ws_update_item_fail(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test failure of update shopping_list item websocket command."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    assert_shopping_list_data(hass, snapshot)
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json(
        {
            "id": 5,
            "type": "shopping_list/items/update",
            "item_id": "non_existing",
            "name": "soda",
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is False
    data = msg["error"]
    assert data == {"code": "item_not_found", "message": "Item not found"}
    assert len(events) == 0
    assert_shopping_list_data(hass, snapshot)

    await client.send_json({"id": 6, "type": "shopping_list/items/update", "name": 123})
    msg = await client.receive_json()
    assert msg["success"] is False
    assert len(events) == 0
    assert_shopping_list_data(hass, snapshot)


async def test_deprecated_api_clear_completed(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)

    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]

    client = await hass_client()
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)

    # Mark beer as completed
    resp = await client.post(
        f"/api/shopping_list/item/{beer_id}", json={"complete": True}
    )
    assert resp.status == HTTPStatus.OK
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    resp = await client.post("/api/shopping_list/clear_completed")
    assert resp.status == HTTPStatus.OK
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)

    items = _get_shopping_data(hass).items
    assert len(items) == 1

    assert items[0] == {"id": wine_id, "name": "wine", "complete": False}


async def test_ws_clear_items(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test clearing shopping_list items websocket command."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    assert_shopping_list_data(hass, snapshot)
    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json(
        {
            "id": 5,
            "type": "shopping_list/items/update",
            "item_id": beer_id,
            "complete": True,
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    await client.send_json({"id": 6, "type": "shopping_list/items/clear"})
    msg = await client.receive_json()
    assert msg["success"] is True
    items = _get_shopping_data(hass).items
    assert len(items) == 1
    assert items[0] == {"id": wine_id, "name": "wine", "complete": False}
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)


async def test_deprecated_api_create(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    client = await hass_client()
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    resp = await client.post("/api/shopping_list/item", json={"name": "soda"})
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.OK
    data = await resp.json()
    assert data["name"] == "soda"
    assert data["complete"] is False
    assert len(events) == 1

    items = _get_shopping_data(hass).items
    assert len(items) == 1
    assert items[0]["name"] == "soda"
    assert items[0]["complete"] is False


async def test_deprecated_api_create_fail(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the API."""

    client = await hass_client()
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    resp = await client.post("/api/shopping_list/item", json={"name": 1234})
    assert_shopping_list_data(hass, snapshot)

    assert resp.status == HTTPStatus.BAD_REQUEST
    assert len(_get_shopping_data(hass).items) == 0
    assert len(events) == 0


async def test_ws_add_item(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding shopping_list item websocket command."""
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json({"id": 5, "type": "shopping_list/items/add", "name": "soda"})
    msg = await client.receive_json()
    assert msg["success"] is True
    data = msg["result"]
    assert data["name"] == "soda"
    assert data["complete"] is False
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    items = _get_shopping_data(hass).items
    assert len(items) == 1
    assert items[0]["name"] == "soda"
    assert items[0]["complete"] is False


async def test_ws_add_item_fail(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test adding shopping_list item failure websocket command."""
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json({"id": 5, "type": "shopping_list/items/add", "name": 123})
    msg = await client.receive_json()
    assert msg["success"] is False
    assert len(events) == 0
    assert len(_get_shopping_data(hass).items) == 0
    assert_shopping_list_data(hass, snapshot)


async def test_ws_remove_item(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test removing shopping_list item websocket command."""
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json({"id": 5, "type": "shopping_list/items/add", "name": "soda"})
    msg = await client.receive_json()
    first_item_id = msg["result"]["id"]
    await client.send_json(
        {"id": 6, "type": "shopping_list/items/add", "name": "cheese"}
    )
    msg = await client.receive_json()
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)

    items = _get_shopping_data(hass).items
    assert len(items) == 2

    await client.send_json(
        {"id": 7, "type": "shopping_list/items/remove", "item_id": first_item_id}
    )
    msg = await client.receive_json()
    assert len(events) == 3
    assert msg["success"] is True
    assert_shopping_list_data(hass, snapshot)

    items = _get_shopping_data(hass).items
    assert len(items) == 1
    assert items[0]["name"] == "cheese"


async def test_ws_remove_item_fail(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test removing shopping_list item failure websocket command."""
    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json({"id": 5, "type": "shopping_list/items/add", "name": "soda"})
    msg = await client.receive_json()
    assert_shopping_list_data(hass, snapshot)
    await client.send_json({"id": 6, "type": "shopping_list/items/remove"})
    msg = await client.receive_json()
    assert msg["success"] is False
    assert len(events) == 1
    assert len(_get_shopping_data(hass).items) == 1
    assert_shopping_list_data(hass, snapshot)


async def test_ws_reorder_items(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test reordering shopping_list items websocket command."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "apple"}}
    )
    assert_shopping_list_data(hass, snapshot)

    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]
    apple_id = _get_shopping_data(hass).items[2]["id"]

    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await client.send_json(
        {
            "id": 6,
            "type": "shopping_list/items/reorder",
            "item_ids": [wine_id, apple_id, beer_id],
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    assert len(events) == 1
    assert _get_shopping_data(hass).items[0] == {
        "id": wine_id,
        "name": "wine",
        "complete": False,
    }
    assert _get_shopping_data(hass).items[1] == {
        "id": apple_id,
        "name": "apple",
        "complete": False,
    }
    assert _get_shopping_data(hass).items[2] == {
        "id": beer_id,
        "name": "beer",
        "complete": False,
    }
    assert_shopping_list_data(hass, snapshot)

    # Mark wine as completed.
    await client.send_json(
        {
            "id": 7,
            "type": "shopping_list/items/update",
            "item_id": wine_id,
            "complete": True,
        }
    )
    _ = await client.receive_json()
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)

    await client.send_json(
        {
            "id": 8,
            "type": "shopping_list/items/reorder",
            "item_ids": [apple_id, beer_id],
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is True
    assert len(events) == 3
    assert _get_shopping_data(hass).items[0] == {
        "id": apple_id,
        "name": "apple",
        "complete": False,
    }
    assert _get_shopping_data(hass).items[1] == {
        "id": beer_id,
        "name": "beer",
        "complete": False,
    }
    assert _get_shopping_data(hass).items[2] == {
        "id": wine_id,
        "name": "wine",
        "complete": True,
    }
    assert_shopping_list_data(hass, snapshot)


async def test_ws_reorder_items_failure(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    sl_setup: None,
    snapshot: SnapshotAssertion,
) -> None:
    """Test reordering shopping_list items websocket command."""
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "beer"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "wine"}}
    )
    await intent.async_handle(
        hass, "test", "HassShoppingListAddItem", {"item": {"value": "apple"}}
    )
    assert_shopping_list_data(hass, snapshot)

    beer_id = _get_shopping_data(hass).items[0]["id"]
    wine_id = _get_shopping_data(hass).items[1]["id"]
    apple_id = _get_shopping_data(hass).items[2]["id"]

    client = await hass_ws_client(hass)
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)

    # Testing sending bad item id.
    await client.send_json(
        {
            "id": 8,
            "type": "shopping_list/items/reorder",
            "item_ids": [wine_id, apple_id, beer_id, "BAD_ID"],
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is False
    assert msg["error"]["code"] == ERR_NOT_FOUND
    assert len(events) == 0
    assert_shopping_list_data(hass, snapshot)

    # Testing not sending all unchecked item ids.
    await client.send_json(
        {
            "id": 9,
            "type": "shopping_list/items/reorder",
            "item_ids": [wine_id, apple_id],
        }
    )
    msg = await client.receive_json()
    assert msg["success"] is False
    assert msg["error"]["code"] == ERR_INVALID_FORMAT
    assert len(events) == 0
    assert_shopping_list_data(hass, snapshot)


async def test_add_item_service(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test adding shopping_list item service."""
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.ADD_ITEM,
        {ShoppingListServiceArgument.NAME: "beer"},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 1
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)


async def test_add_item_service_allows_duplicates(
    hass: HomeAssistant, sl_setup: None
) -> None:
    """Test adding duplicate items with the shopping list service."""
    for _ in range(2):
        await hass.services.async_call(
            DOMAIN,
            ShoppingListService.ADD_ITEM,
            {ShoppingListServiceArgument.NAME: "beer"},
            blocking=True,
        )

    assert len(_get_shopping_data(hass).items) == 2


async def test_complete_item_service_matches_exact_case(
    hass: HomeAssistant, sl_setup: None
) -> None:
    """Keep service calls case-sensitive when Assist ignores case."""
    data = _get_shopping_data(hass)
    title_case = await data.async_add("Oat Milk")
    lower_case = await data.async_add("oat milk")

    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.COMPLETE_ITEM,
        {ShoppingListServiceArgument.NAME: "oat milk"},
        blocking=True,
    )

    assert not title_case["complete"]
    assert lower_case["complete"]


async def test_remove_item_service(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test removing shopping_list item service."""
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.ADD_ITEM,
        {ShoppingListServiceArgument.NAME: "beer"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.ADD_ITEM,
        {ShoppingListServiceArgument.NAME: "cheese"},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 2
    assert len(events) == 2
    assert_shopping_list_data(hass, snapshot)

    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.REMOVE_ITEM,
        {ShoppingListServiceArgument.NAME: "beer"},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 1
    assert _get_shopping_data(hass).items[0]["name"] == "cheese"
    assert len(events) == 3
    assert_shopping_list_data(hass, snapshot)


@pytest.mark.parametrize(
    "service",
    [
        pytest.param(ShoppingListService.REMOVE_ITEM, id="remove_item"),
        pytest.param(ShoppingListService.COMPLETE_ITEM, id="complete_item"),
        pytest.param(ShoppingListService.INCOMPLETE_ITEM, id="incomplete_item"),
    ],
)
@pytest.mark.usefixtures("sl_setup")
async def test_item_service_item_not_found(hass: HomeAssistant, service: str) -> None:
    """Test item services raise when no item matches the name."""
    with pytest.raises(ServiceValidationError) as exc_info:
        await hass.services.async_call(
            DOMAIN,
            service,
            {ShoppingListServiceArgument.NAME: "beer"},
            blocking=True,
        )
    assert exc_info.value.translation_key == "item_not_found"
    assert exc_info.value.translation_placeholders == {"name": "beer"}


async def test_clear_completed_items_service(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test clearing completed shopping_list items service."""
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.ADD_ITEM,
        {ShoppingListServiceArgument.NAME: "beer"},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 1
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.COMPLETE_ITEM,
        {ShoppingListServiceArgument.NAME: "beer"},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 1
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)

    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.CLEAR_COMPLETED_ITEMS,
        {},
        blocking=True,
    )
    assert len(_get_shopping_data(hass).items) == 0
    assert len(events) == 1
    assert_shopping_list_data(hass, snapshot)


async def test_sort_list_service(
    hass: HomeAssistant, sl_setup: None, snapshot: SnapshotAssertion
) -> None:
    """Test sort_all service."""

    for name in ("zzz", "ddd", "aaa"):
        await hass.services.async_call(
            DOMAIN,
            ShoppingListService.ADD_ITEM,
            {ShoppingListServiceArgument.NAME: name},
            blocking=True,
        )
    assert_shopping_list_data(hass, snapshot)

    # sort ascending
    events = async_capture_events(hass, EVENT_SHOPPING_LIST_UPDATED)
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.SORT,
        {ShoppingListServiceArgument.REVERSE: False},
        blocking=True,
    )
    assert_shopping_list_data(hass, snapshot)

    assert _get_shopping_data(hass).items[0][ATTR_NAME] == "aaa"
    assert _get_shopping_data(hass).items[1][ATTR_NAME] == "ddd"
    assert _get_shopping_data(hass).items[2][ATTR_NAME] == "zzz"
    assert len(events) == 1

    # sort descending
    await hass.services.async_call(
        DOMAIN,
        ShoppingListService.SORT,
        {ShoppingListServiceArgument.REVERSE: True},
        blocking=True,
    )
    assert_shopping_list_data(hass, snapshot)

    assert _get_shopping_data(hass).items[0][ATTR_NAME] == "zzz"
    assert _get_shopping_data(hass).items[1][ATTR_NAME] == "ddd"
    assert _get_shopping_data(hass).items[2][ATTR_NAME] == "aaa"
    assert len(events) == 2
