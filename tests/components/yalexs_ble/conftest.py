"""yalexs_ble session fixtures."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from yalexs_ble import (
    ConnectionInfo,
    DoorStatus,
    LockInfo,
    LockState,
    LockStatus,
    PushLock,
)

from homeassistant.components.yalexs_ble.const import (
    CONF_KEY,
    CONF_LOCAL_NAME,
    CONF_SLOT,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from . import YALE_ACCESS_LOCK_DISCOVERY_INFO


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth: None) -> None:
    """Auto mock bluetooth."""


@pytest.fixture
def mock_lock() -> MagicMock:
    """Return a lock before its first auto-lock notification."""
    push_lock = MagicMock(spec=PushLock)
    push_lock.address = YALE_ACCESS_LOCK_DISCOVERY_INFO.address
    push_lock.start = AsyncMock(return_value=MagicMock())
    push_lock.wait_for_first_update = AsyncMock()
    push_lock.lock_state = LockState(
        lock=LockStatus.LOCKED,
        door=DoorStatus.CLOSED,
        battery=None,
        auth=None,
        auto_lock=None,
        auto_lock_prev=None,
    )
    push_lock.lock_info = LockInfo(
        manufacturer="Yale/August", model="ASL-03", serial="M1012LU", firmware="2.0"
    )
    push_lock.connection_info = ConnectionInfo(rssi=-60)
    push_lock.register_callback = MagicMock(return_value=lambda: None)

    return push_lock


@pytest.fixture
def setup_lock(
    hass: HomeAssistant, mock_lock: MagicMock
) -> Callable[[], Awaitable[None]]:
    """Allow tests to customize the lock before loading the integration."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LOCAL_NAME: YALE_ACCESS_LOCK_DISCOVERY_INFO.name,
            CONF_ADDRESS: YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
            CONF_KEY: "2fd51b8621c6a139eaffbedcb846b60f",
            CONF_SLOT: 66,
        },
        unique_id=YALE_ACCESS_LOCK_DISCOVERY_INFO.address,
    )
    entry.add_to_hass(hass)

    async def _setup() -> None:
        with (
            patch(
                "homeassistant.components.yalexs_ble.close_stale_connections_by_address"
            ),
            patch(
                "homeassistant.components.yalexs_ble.PushLock", return_value=mock_lock
            ),
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED

    return _setup
