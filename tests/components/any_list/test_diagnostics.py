"""Tests for AnyList diagnostics."""

import json
from unittest.mock import MagicMock

from aioanylist import TransportError
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.core import HomeAssistant

from . import setup_integration
from .conftest import ACCESS_TOKEN, EMAIL, REFRESH_TOKEN


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Expose sync health and counts without leaking shopping data or credentials."""
    await setup_integration(hass, mock_config_entry)

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics == {
        "last_update_success": True,
        "last_error_type": None,
        "loaded_once": True,
        "shopping_list_count": 1,
        "item_count": 2,
        "completed_item_count": 1,
    }

    serialized = json.dumps(diagnostics)
    for private_value in (
        EMAIL,
        ACCESS_TOKEN,
        REFRESH_TOKEN,
        "Groceries",
        "Milk",
        "Bread",
        "2%",
    ):
        assert private_value not in serialized


async def test_diagnostics_after_sync_failure(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_anylist_client: MagicMock,
) -> None:
    """Report sync errors by type without including their potentially sensitive text."""
    await setup_integration(hass, mock_config_entry)
    sync_status_listener = mock_anylist_client.sync_status_listener
    assert sync_status_listener is not None
    sync_status_listener(TransportError(f"Failed for {EMAIL} ({ACCESS_TOKEN})"))
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )
    assert diagnostics["last_update_success"] is False
    assert diagnostics["last_error_type"] == "TransportError"
    serialized = json.dumps(diagnostics)
    assert EMAIL not in serialized
    assert ACCESS_TOKEN not in serialized
