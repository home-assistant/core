"""Fixtures for IamMeter tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.iammeter.const import DOMAIN

from . import MOCK_DATA, MOCK_INPUT


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a configured meter."""
    return MockConfigEntry(domain=DOMAIN, unique_id="test-meter", data=MOCK_INPUT)


@pytest.fixture
def mock_meter() -> Generator[MagicMock]:
    """Mock the library's HTTP read."""
    with patch("iammeter.client.Client.get_data", return_value=MOCK_DATA) as read:
        yield read
