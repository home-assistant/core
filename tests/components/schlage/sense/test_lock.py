"""Test Sense lock actions."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator
from schlage_ble.lock import State
from schlage_ble.session import Declined

from homeassistant.components.lock import DOMAIN as LOCK_DOMAIN
from homeassistant.components.schlage.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_LOCK,
    SERVICE_UNLOCK,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

ENTITY = "lock.schlage_sense_eeff"


@pytest.mark.usefixtures("setup_lock")
async def test_control(
    hass: HomeAssistant, mock_lock: AsyncMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test bolt control and unload."""
    assert hass.states.get(ENTITY).state == "locked"
    mock_lock.set_locked.return_value = State(False, False, None)
    await hass.services.async_call(
        LOCK_DOMAIN, SERVICE_UNLOCK, {ATTR_ENTITY_ID: ENTITY}, blocking=True
    )
    mock_lock.set_locked.assert_awaited_once_with(False)
    assert hass.states.get(ENTITY).state == "unlocked"
    mock_lock.set_locked.return_value = State(True, False, None)
    await hass.services.async_call(
        LOCK_DOMAIN, SERVICE_LOCK, {ATTR_ENTITY_ID: ENTITY}, blocking=True
    )
    mock_lock.set_locked.assert_awaited_with(True)
    assert hass.states.get(ENTITY).state == "locked"
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)


@pytest.mark.usefixtures("setup_lock")
async def test_timeout(hass: HomeAssistant, mock_lock: AsyncMock) -> None:
    """Test an unlock timeout."""
    mock_lock.set_locked.side_effect = TimeoutError()
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LOCK_DOMAIN, SERVICE_UNLOCK, {ATTR_ENTITY_ID: ENTITY}, blocking=True
        )
    assert hass.states.get(ENTITY).state == STATE_UNAVAILABLE


async def test_unknown(
    hass: HomeAssistant,
    mock_lock: AsyncMock,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Test an unknown bolt position."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": "ready"},
    }
    mock_lock.state.return_value = State(None, False, None)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == STATE_UNKNOWN


@pytest.mark.parametrize("stage", ["claiming", "ready", None])
async def test_invalid_pairing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    stage: str | None,
) -> None:
    """Invalid pairings cannot be repaired by retrying setup."""
    if stage:
        hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
            "version": 1,
            "data": {"stage": stage},
        }
    mock_config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert hass.states.get(ENTITY) is None


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (Declined(7), ConfigEntryState.SETUP_ERROR),
        (TimeoutError(), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_authentication_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lock: AsyncMock,
    hass_storage: dict[str, Any],
    error: Exception,
    state: ConfigEntryState,
) -> None:
    """Only connection failures should retry."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": "ready"},
    }
    mock_config_entry.add_to_hass(hass)
    with patch("homeassistant.components.schlage.coordinator.Session") as session:
        session.return_value.authenticate = AsyncMock(side_effect=error)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is state


@pytest.mark.usefixtures("setup_lock")
async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Sense diagnostics exclude owner credentials and keypad data."""
    assert await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    ) == {
        "connection": "bluetooth",
        "available": True,
    }
