"""Common fixtures for the Schlage tests."""

from collections.abc import Awaitable, Callable, Generator
from typing import Any
from unittest.mock import AsyncMock, Mock, create_autospec, patch

from pyschlage.aio import Lock, Schlage
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.schlage.const import DOMAIN
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import MockSchlageConfigEntry


@pytest.fixture
def mock_config_entry() -> MockSchlageConfigEntry:
    """Mock ConfigEntry."""
    return MockConfigEntry(
        title="asdf@asdf.com",
        domain=DOMAIN,
        data={
            CONF_USERNAME: "asdf@asdf.com",
            CONF_PASSWORD: "hunter2",
        },
        unique_id="abc123",
    )


@pytest.fixture
async def mock_added_config_entry(
    mock_add_config_entry: Callable[[], Awaitable[MockSchlageConfigEntry]],
) -> MockSchlageConfigEntry:
    """Return a mock ConfigEntry that has been added to and set up in Home Assistant."""
    return await mock_add_config_entry()


@pytest.fixture
async def mock_add_config_entry(
    hass: HomeAssistant,
    mock_config_entry: MockSchlageConfigEntry,
    mock_schlage: Mock,
    mock_lock: Mock,
) -> Callable[[], Awaitable[MockSchlageConfigEntry]]:
    """Return a callable that adds and sets up the mock ConfigEntry in HA."""

    async def callback() -> MockSchlageConfigEntry:
        mock_schlage.get_locks.return_value = [mock_lock]
        mock_schlage.set_locked.return_value = mock_lock
        mock_schlage.set_beeper.return_value = mock_lock
        mock_schlage.set_lock_and_leave.return_value = mock_lock
        mock_schlage.set_auto_lock_time.return_value = mock_lock
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
        assert DOMAIN in hass.config_entries.async_domains()
        return mock_config_entry

    return callback


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.schlage.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_schlage_authenticate(mock_schlage: Mock) -> Generator[Mock]:
    """Mock pyschlage.aio.Schlage.authenticate."""
    with patch.object(
        Schlage,
        "authenticate",
        autospec=True,
        return_value=mock_schlage,
    ) as mock_auth:
        yield mock_auth


@pytest.fixture
def mock_schlage() -> Mock:
    """Mock pyschlage.aio.Schlage instance."""
    api = create_autospec(Schlage, instance=True)
    api.user_id = "abc123"
    api.get_locks.return_value = []
    api.get_logs.return_value = []
    api.get_access_codes.return_value = []
    return api


@pytest.fixture(autouse=True)
def _patch_schlage_authenticate(mock_schlage_authenticate: Mock) -> None:
    """Ensure Schlage.authenticate is patched for all tests."""


@pytest.fixture
def mock_lock_factory(mock_lock_attrs: dict[str, Any]) -> Callable[[], Mock]:
    """Return a callable that creates a configured mock Lock."""

    def factory() -> Mock:
        mock_lock = create_autospec(Lock, instance=True)
        mock_lock.configure_mock(**mock_lock_attrs)
        mock_lock.last_changed_by.return_value = "thumbturn"
        mock_lock.keypad_disabled.return_value = False
        mock_lock.auto_lock_times.return_value = (0, 15, 30, 60, 120, 240, 360, 600)
        return mock_lock

    return factory


@pytest.fixture
def mock_lock(mock_lock_factory: Callable[[], Mock]) -> Mock:
    """Mock Lock fixture."""
    return mock_lock_factory()


@pytest.fixture
def mock_lock_attrs() -> dict[str, Any]:
    """Attributes for a mock lock."""
    return {
        "device_id": "test",
        "name": "Vault Door",
        "model_name": "<model-name>",
        "is_locked": False,
        "is_jammed": False,
        "battery_level": 20,
        "battery_voltage": 5319,
        "auto_lock_time": 15,
        "firmware_version": "1.0",
        "serial_number": "d34db33f",
        "lock_and_leave_enabled": True,
        "beeper_enabled": True,
        "connected": True,
    }
