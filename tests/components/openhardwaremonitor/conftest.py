"""Shared test helpers for the Open Hardware Monitor integration."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.openhardwaremonitor.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="localhost",
        unique_id="localhost:8085",
        data={CONF_HOST: "localhost", CONF_PORT: 8085},
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.openhardwaremonitor.async_setup_entry",
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry
