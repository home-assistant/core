"""Tests for AnyList diagnostics."""

import json
from unittest.mock import MagicMock

from aioanylist import TransportError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from homeassistant.core import HomeAssistant

from . import setup_integration
from .conftest import ACCESS_TOKEN, EMAIL, REFRESH_TOKEN, USER_ID


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
    snapshot: SnapshotAssertion,
) -> None:
    """Include useful connection diagnostics without leaking user data."""
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics == snapshot
    assert diagnostics == {
        "sync": {
            "last_update_success": True,
            "error_type": None,
            "loaded_once": True,
            "client_ready": True,
        },
        "realtime": {"connected": True},
        "shopping_lists": {
            "count": 1,
            "pending_operations": 0,
            "item_count": 2,
            "completed_item_count": 1,
        },
    }

    serialized = json.dumps(diagnostics)
    for private_value in (
        EMAIL,
        USER_ID,
        ACCESS_TOKEN,
        REFRESH_TOKEN,
        "Groceries",
        "Milk",
        "Bread",
        "2%",
    ):
        assert private_value not in serialized


async def test_realtime_disconnection(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Distinguish an offline websocket from the last successful data sync."""
    await setup_integration(hass, mock_config_entry)
    mock_anylist_client.realtime.connected.clear()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["realtime"]["connected"] is False
    assert diagnostics["sync"]["last_update_success"] is True
    assert diagnostics["sync"]["client_ready"] is True

    mock_anylist_client.ready.clear()
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["sync"]["client_ready"] is False

    mock_anylist_client.realtime.connected.set()
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["realtime"]["connected"] is True


async def test_diagnostics_after_sync_failure_and_recovery(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Report active errors, but not stale errors after recovery."""
    await setup_integration(hass, mock_config_entry)
    sync_status_listener = mock_anylist_client.sync_status_listener
    assert sync_status_listener is not None
    sync_status_listener(TransportError(f"Failed for {EMAIL} ({ACCESS_TOKEN})"))
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["sync"]["last_update_success"] is False
    assert diagnostics["sync"]["error_type"] == "TransportError"
    serialized = json.dumps(diagnostics)
    assert EMAIL not in serialized
    assert ACCESS_TOKEN not in serialized

    sync_status_listener(None)
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["sync"]["last_update_success"] is True
    assert diagnostics["sync"]["error_type"] is None
    assert diagnostics["realtime"]["connected"] is True


async def test_pending_shopping_list_operations(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Report pending writes without disclosing their contents."""
    await setup_integration(hass, mock_config_entry)
    mock_anylist_client.lists.queue.pending_count = 2
    mock_anylist_client.lists.legacy_queue.pending_count = 1

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["shopping_lists"]["pending_operations"] == 3

    mock_anylist_client.lists = None
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["shopping_lists"]["pending_operations"] is None
