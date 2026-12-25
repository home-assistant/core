"""Fixtures for the Fast.com integration tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.fastdotcom.const import DEFAULT_NAME, DOMAIN

from . import MOCK_DATA


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=DEFAULT_NAME,
        entry_id="TEST_ENTRY_ID",
    )


@pytest.fixture
def mock_fast_com() -> Generator[MagicMock]:
    """Mock a Fast.com speed test."""
    with patch(
        "homeassistant.components.fastdotcom.coordinator.fast_com",
        return_value=MOCK_DATA,
    ) as mock:
        yield mock
