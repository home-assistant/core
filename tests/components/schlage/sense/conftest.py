"""Fixtures for Schlage Sense Bluetooth."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from schlage_ble.lock import State

from homeassistant.components.schlage.const import DOMAIN
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

ADDRESS = "AA:BB:CC:DD:EE:FF"


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth: None) -> None:
    """Set up Bluetooth."""


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a configured Sense."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Schlage Sense EEFF",
        data={CONF_ADDRESS: ADDRESS},
        unique_id=ADDRESS,
    )


@pytest.fixture
def mock_lock() -> Generator[AsyncMock]:
    """Mock the external library and adapter."""
    with (
        patch(
            "homeassistant.components.schlage.coordinator.bluetooth.async_ble_device_from_address"
        ),
        patch(
            "homeassistant.components.schlage.coordinator.establish_connection",
            return_value=AsyncMock(),
        ),
        patch("homeassistant.components.schlage.coordinator.owner"),
        patch(
            "homeassistant.components.schlage.coordinator.Session",
            return_value=AsyncMock(),
        ),
        patch(
            "homeassistant.components.schlage.coordinator.SenseClient",
            return_value=AsyncMock(),
        ) as lock,
    ):
        lock.return_value.state.return_value = State(True, False, 83)
        yield lock.return_value


@pytest.fixture
def mock_commission() -> Generator[AsyncMock]:
    """Simulate the library storing its owner record before returning."""

    async def commission(
        connect: MagicMock, save: AsyncMock, record: dict | None, code: str | None
    ) -> State:
        await save({"stage": "ready"})
        return State(True, False, None)

    with patch(
        "homeassistant.components.schlage.config_flow.commission",
        side_effect=commission,
    ) as mock:
        yield mock


@pytest.fixture
async def setup_lock(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_lock: AsyncMock,
    hass_storage: dict[str, Any],
) -> None:
    """Set up an existing pairing."""
    hass_storage[f"{DOMAIN}.aabbccddeeff.owner"] = {
        "version": 1,
        "data": {"stage": "ready"},
    }
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
