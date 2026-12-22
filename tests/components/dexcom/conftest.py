"""Fixtures for the Dexcom integration tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.dexcom.const import DOMAIN

from . import CONFIG, GLUCOSE_READING, TEST_ACCOUNT_ID


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a Dexcom config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="test_username",
        unique_id="test_username",
        data=CONFIG,
    )


@pytest.fixture
def mock_dexcom() -> Generator[MagicMock]:
    """Mock the Dexcom client."""
    with patch(
        "homeassistant.components.dexcom.Dexcom", autospec=True
    ) as mock_dexcom_class:
        client = mock_dexcom_class.return_value
        client.account_id = TEST_ACCOUNT_ID
        client.get_current_glucose_reading.return_value = GLUCOSE_READING
        yield client
